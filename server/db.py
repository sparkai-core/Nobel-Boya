"""Storage. Every project query is scoped to the owning user's id.

Two databases are supported with the same SQL:
- Postgres (Supabase) when DATABASE_URL is set: a connection pool, writes serialised with a
  transaction-scoped advisory lock so a read-modify-write cannot interleave with another one;
- SQLite in DATA_DIR otherwise (local runs and tests), writes with BEGIN IMMEDIATE.

Queries use "?" placeholders; they are rewritten for Postgres. The schema is created and upgraded
by numbered migrations (table schema_version) on startup.
"""
import atexit
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import estimate

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).parent))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "tutulan.db"
UPLOADS_DIR = DATA_DIR / "uploads"
QOBU_JSON_PATH = Path(__file__).resolve().parents[1] / "app" / "src" / "data" / "qobu.json"

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
# Supabase publishes the "public" schema through its Data API; the app's tables live in their own
# schema, which the Data API does not expose.
DB_SCHEMA = re.sub(r"[^a-z0-9_]", "", os.getenv("DB_SCHEMA", "nobel").lower()) or "nobel"
# insertion order of rows: SQLite's rowid, a serial column in Postgres
ORD = "seq" if IS_PG else "rowid"
_WRITE_LOCK_KEY = 7310_2026

PBKDF2_ITERATIONS = 310_000


def get_db():
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


class _PgConn:
    """A psycopg connection that accepts the "?" placeholders used throughout this module."""

    def __init__(self, conn):
        self._c = conn

    def execute(self, sql: str, params=()):
        if not params:
            return self._c.execute(sql)  # no placeholder parsing: lets DO blocks use format('%I')
        return self._c.execute(sql.replace("?", "%s"), params)


_pool = None
_pool_lock = threading.Lock()


def _pg_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool

                from psycopg import errors

                def configure(c):
                    try:
                        c.execute(f"CREATE SCHEMA IF NOT EXISTS {DB_SCHEMA}")
                        c.commit()
                    except errors.UniqueViolation:  # another connection created it at the same moment
                        c.rollback()
                    c.execute(f"SET search_path TO {DB_SCHEMA}")
                    c.commit()

                # prepare_threshold=None: no server-side prepared statements, which poolers in
                # transaction mode do not support
                _pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=int(os.getenv("DB_POOL_SIZE", "8")),
                                       kwargs={"row_factory": dict_row, "prepare_threshold": None},
                                       configure=configure, timeout=30, open=True)
    return _pool


def close_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


atexit.register(close_pool)


@contextmanager
def connection():
    if IS_PG:
        with _pg_pool().connection() as c:
            yield _PgConn(c)
        return
    conn = get_db()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_tx():
    """A write transaction that holds the database's write lock for its whole duration,
    so a read-modify-write cannot interleave with another one."""
    if IS_PG:
        with _pg_pool().connection() as c:
            with c.transaction():
                c.execute("SELECT pg_advisory_xact_lock(%s)", (_WRITE_LOCK_KEY,))
                yield _PgConn(c)
        return
    conn = get_db()
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def ping() -> bool:
    try:
        with connection() as conn:
            conn.execute("SELECT 1").fetchone()
        return True
    except Exception:
        return False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ------------------------------------------------------------------ passwords

def hash_pw(pw: str) -> str:
    """Salted PBKDF2-SHA256, stored as pbkdf2_sha256$iterations$salt$hash."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("ascii"), PBKDF2_ITERATIONS).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${digest}"


def check_pw(stored_hash: str, raw_pw: str) -> bool:
    if not stored_hash or raw_pw is None:
        return False
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            _, iters, salt, digest = stored_hash.split("$", 3)
            calc = hashlib.pbkdf2_hmac("sha256", raw_pw.encode("utf-8"), salt.encode("ascii"), int(iters)).hex()
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(calc, digest)
    # legacy unsalted sha256 hashes from earlier versions; upgraded on the next successful login
    legacy = hashlib.sha256(raw_pw.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy, stored_hash)


def needs_rehash(stored_hash: str) -> bool:
    return not (stored_hash or "").startswith(f"pbkdf2_sha256${PBKDF2_ITERATIONS}$")


def set_password(user_id: str, raw_pw: str) -> None:
    with write_tx() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_pw(raw_pw), user_id))


# ------------------------------------------------------------------- schema

def _cols(conn, table: str) -> set:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _m1_base(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        name TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'Quantity Surveyor',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        code TEXT NOT NULL,
        title TEXT NOT NULL,
        title_en TEXT,
        client TEXT,
        designer TEXT,
        issued TEXT,
        place TEXT,
        status TEXT NOT NULL DEFAULT 'ready',
        data_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS user_rates (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        rate_key TEXT NOT NULL,
        group_name TEXT,
        desc_az TEXT,
        desc_en TEXT,
        unit TEXT NOT NULL,
        rate REAL NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS boq_comparisons (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        filename TEXT NOT NULL,
        comparison_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_projects_user ON projects(user_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_cmp_project ON boq_comparisons(project_id, user_id, created_at);
    """)
    if "asset_dir" not in _cols(conn, "projects"):
        conn.execute("ALTER TABLE projects ADD COLUMN asset_dir TEXT")


def _m2_accounts_and_usage(conn):
    cols = _cols(conn, "users")
    if "last_login_at" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_login_at TEXT")
    if "disabled" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
    if "is_admin" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS usage_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT,
        kind TEXT NOT NULL,
        project_id TEXT,
        meta_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_usage_user ON usage_events(user_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_usage_time ON usage_events(created_at);
    CREATE TABLE IF NOT EXISTS usage_daily (
        user_id TEXT NOT NULL,
        day TEXT NOT NULL,
        requests INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, day)
    );
    """)


def _m3_estimate(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS adjustments (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        value_json TEXT NOT NULL DEFAULT '{}',
        reason TEXT NOT NULL DEFAULT '',
        user_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (project_id, kind, target),
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS adjustment_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        action TEXT NOT NULL,
        value_json TEXT NOT NULL DEFAULT '{}',
        reason TEXT NOT NULL DEFAULT '',
        user_id TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS markups (
        project_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        key TEXT NOT NULL,
        label TEXT NOT NULL,
        rate TEXT NOT NULL,
        base TEXT NOT NULL DEFAULT 'running',
        updated_at TEXT NOT NULL,
        user_id TEXT,
        PRIMARY KEY (project_id, key),
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS estimate_versions (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        number INTEGER NOT NULL,
        label TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        total TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        user_id TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (project_id, number),
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_adj_project ON adjustments(project_id);
    """)


def _m4_documents_and_jobs(conn):
    if "error" not in _cols(conn, "projects"):
        conn.execute("ALTER TABLE projects ADD COLUMN error TEXT")
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS documents (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        code TEXT NOT NULL,
        file TEXT NOT NULL,
        building_id TEXT NOT NULL,
        building_label TEXT NOT NULL,
        discipline TEXT NOT NULL DEFAULT '',
        pages INTEGER NOT NULL DEFAULT 0,
        size INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'queued',
        error TEXT,
        path TEXT NOT NULL,
        result_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (project_id, code),
        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        total_pages INTEGER NOT NULL DEFAULT 0,
        done_pages INTEGER NOT NULL DEFAULT 0,
        current_file TEXT,
        error TEXT,
        warnings_json TEXT NOT NULL DEFAULT '[]',
        params_json TEXT NOT NULL DEFAULT '{}',
        upload_key TEXT,
        cancel INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_upload_key ON jobs(user_id, upload_key) WHERE upload_key IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
    CREATE INDEX IF NOT EXISTS idx_docs_project ON documents(project_id);
    """)


MIGRATIONS = [_m1_base, _m2_accounts_and_usage, _m3_estimate, _m4_documents_and_jobs]


def _pg_m1_schema(conn):
    """The whole schema for Postgres, equal to SQLite migrations 1 to 4. Tables whose row order
    matters carry a serial `seq` column in place of SQLite's rowid."""
    conn.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        name TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'Quantity Surveyor',
        created_at TEXT NOT NULL,
        last_login_at TEXT,
        disabled INTEGER NOT NULL DEFAULT 0,
        is_admin INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        code TEXT NOT NULL,
        title TEXT NOT NULL,
        title_en TEXT,
        client TEXT,
        designer TEXT,
        issued TEXT,
        place TEXT,
        status TEXT NOT NULL DEFAULT 'ready',
        data_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        asset_dir TEXT,
        error TEXT
    );
    CREATE TABLE IF NOT EXISTS user_rates (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        rate_key TEXT NOT NULL,
        group_name TEXT,
        desc_az TEXT,
        desc_en TEXT,
        unit TEXT NOT NULL,
        rate DOUBLE PRECISION NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS boq_comparisons (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        filename TEXT NOT NULL,
        comparison_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS usage_events (
        id BIGSERIAL PRIMARY KEY,
        user_id TEXT,
        kind TEXT NOT NULL,
        project_id TEXT,
        meta_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS usage_daily (
        user_id TEXT NOT NULL,
        day TEXT NOT NULL,
        requests INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, day)
    );
    CREATE TABLE IF NOT EXISTS adjustments (
        id TEXT PRIMARY KEY,
        seq BIGSERIAL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        value_json TEXT NOT NULL DEFAULT '{}',
        reason TEXT NOT NULL DEFAULT '',
        user_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (project_id, kind, target)
    );
    CREATE TABLE IF NOT EXISTS adjustment_log (
        id BIGSERIAL PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        action TEXT NOT NULL,
        value_json TEXT NOT NULL DEFAULT '{}',
        reason TEXT NOT NULL DEFAULT '',
        user_id TEXT,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS markups (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        key TEXT NOT NULL,
        label TEXT NOT NULL,
        rate TEXT NOT NULL,
        base TEXT NOT NULL DEFAULT 'running',
        updated_at TEXT NOT NULL,
        user_id TEXT,
        PRIMARY KEY (project_id, key)
    );
    CREATE TABLE IF NOT EXISTS estimate_versions (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        label TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        total TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        user_id TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (project_id, number)
    );
    CREATE TABLE IF NOT EXISTS documents (
        id TEXT PRIMARY KEY,
        seq BIGSERIAL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        code TEXT NOT NULL,
        file TEXT NOT NULL,
        building_id TEXT NOT NULL,
        building_label TEXT NOT NULL,
        discipline TEXT NOT NULL DEFAULT '',
        pages INTEGER NOT NULL DEFAULT 0,
        size BIGINT NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'queued',
        error TEXT,
        path TEXT NOT NULL,
        result_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (project_id, code)
    );
    CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY,
        seq BIGSERIAL,
        project_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        total_pages INTEGER NOT NULL DEFAULT 0,
        done_pages INTEGER NOT NULL DEFAULT 0,
        current_file TEXT,
        error TEXT,
        warnings_json TEXT NOT NULL DEFAULT '[]',
        params_json TEXT NOT NULL DEFAULT '{}',
        upload_key TEXT,
        cancel INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_projects_user ON projects(user_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_cmp_project ON boq_comparisons(project_id, user_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_usage_user ON usage_events(user_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_usage_time ON usage_events(created_at);
    CREATE INDEX IF NOT EXISTS idx_adj_project ON adjustments(project_id);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_upload_key ON jobs(user_id, upload_key) WHERE upload_key IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
    CREATE INDEX IF NOT EXISTS idx_docs_project ON documents(project_id);
    CREATE INDEX IF NOT EXISTS idx_projects_asset ON projects(asset_dir);
    """)


PG_TABLES = ["users", "projects", "user_rates", "boq_comparisons", "usage_events", "usage_daily", "adjustments",
             "adjustment_log", "markups", "estimate_versions", "documents", "jobs", "schema_version"]


def _pg_m2_lock_down(conn):
    """Defence in depth on Supabase: only the server's own role reaches these tables. Row level
    security without policies refuses every other role (the table owner is not affected), and the
    Data API roles get no privileges even if the schema is ever exposed."""
    for t in PG_TABLES:
        conn.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
    conn.execute("""DO $$
    DECLARE r text;
    BEGIN
      FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
          EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM %I', current_schema(), r);
          EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM %I', current_schema(), r);
          EXECUTE format('REVOKE USAGE ON SCHEMA %I FROM %I', current_schema(), r);
        END IF;
      END LOOP;
    END $$""")


PG_MIGRATIONS = [_pg_m1_schema, _pg_m2_lock_down]


def migrate(conn) -> int:
    """Apply the migrations not yet recorded in schema_version. Postgres runs them inside the
    caller's write transaction; SQLite commits after each step."""
    steps = PG_MIGRATIONS if IS_PG else MIGRATIONS
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    current = row["version"] if row else 0
    if not row:
        conn.execute("INSERT INTO schema_version (version) VALUES (0)")
    for n, step in enumerate(steps, 1):
        if n > current:
            step(conn)
            conn.execute("UPDATE schema_version SET version = ?", (n,))
            if not IS_PG:
                conn.commit()
    return len(steps)


def init_db():
    if IS_PG:
        with write_tx() as conn:
            migrate(conn)
        if os.getenv("SEED_DEMO", "0") == "1":
            with write_tx() as conn:
                _seed_demo(conn)
    else:
        conn = get_db()
        try:
            migrate(conn)
            conn.commit()
            if os.getenv("SEED_DEMO", "0") == "1":
                _seed_demo(conn)
                conn.commit()
        finally:
            conn.close()
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)


DEMO_USERS = [
    ("user_elmir_001", "elmir@stormtakeoff.com", "Elmir Məmmədov", "Lead Quantity Surveyor"),
    ("user_rashad_002", "rashad@stormtakeoff.com", "Rəşad Əliyev", "Senior Quantity Surveyor"),
    ("user_demo_003", "demo@nobel.az", "Demo User", "Quantity Surveyor"),
]


def _seed_demo(conn):
    """Demo accounts (password 'demo') each get their own copy of the sample project. Only with SEED_DEMO=1."""
    qobu_data = QOBU_JSON_PATH.read_text(encoding="utf-8") if QOBU_JSON_PATH.exists() else None
    for uid, email, name, role in DEMO_USERS:
        row = conn.execute("SELECT id FROM users WHERE lower(email) = lower(?)", (email,)).fetchone()
        if row:
            uid = row["id"]
        else:
            conn.execute("INSERT INTO users (id, email, password_hash, name, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (uid, email, hash_pw("demo"), name, role, _now()))
        if qobu_data is None or email == "rashad@stormtakeoff.com":
            continue  # rashad keeps an empty workspace to show isolation
        pid = "proj_qobu" if email == "elmir@stormtakeoff.com" else f"proj_qobu_{uid[-3:]}"
        if conn.execute("SELECT id FROM projects WHERE id = ?", (pid,)).fetchone():
            continue
        p = json.loads(qobu_data).get("project", {})
        now = _now()
        conn.execute("""
            INSERT INTO projects (id, user_id, code, title, title_en, client, designer, issued, place, status, data_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (pid, uid, "qobu", p.get("name", "Qobu"), p.get("nameEn", "Qobu"), p.get("client", ""), p.get("designer", ""),
                      p.get("issued", ""), p.get("place", ""), "ready", qobu_data, now, now))


# -------------------------------------------------------------------- users

def admin_emails() -> set:
    return {e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()}


def is_admin(user: Dict[str, Any]) -> bool:
    return bool(user.get("is_admin")) or (user.get("email") or "").lower() in admin_emails()


def find_user_by_email(email: str):
    with connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE lower(email) = lower(?)", ((email or "").strip(),)).fetchone()
    return dict(row) if row else None


def find_user_by_id(user_id: str):
    with connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


class LimitReached(Exception):
    """Every account place allowed by MAX_USERS is taken."""


def max_members() -> int:
    """How many active accounts besides the admins may exist; 0 means no limit."""
    try:
        return max(0, int(os.getenv("MAX_USERS", "4") or 0))
    except ValueError:
        return 4


def _members(conn) -> int:
    admins = admin_emails()
    rows = conn.execute("SELECT email FROM users WHERE disabled = 0 AND is_admin = 0").fetchall()
    return sum(1 for r in rows if r["email"].lower() not in admins)


def count_members() -> int:
    with connection() as conn:
        return _members(conn)


def _check_place(conn, email: str) -> None:
    limit = max_members()
    if limit and email.lower() not in admin_emails() and _members(conn) >= limit:
        raise LimitReached(limit)


def create_user(email: str, password: str, name: str, role: str = "Quantity Surveyor", admin: bool = False,
                enforce_limit: bool = False) -> Dict[str, Any]:
    uid = f"user_{uuid.uuid4().hex[:12]}"
    email = email.strip().lower()
    with write_tx() as conn:
        if enforce_limit and not admin:
            _check_place(conn, email)
        conn.execute("INSERT INTO users (id, email, password_hash, name, role, created_at, is_admin) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (uid, email, hash_pw(password), name, role, _now(), 1 if admin else 0))
    return find_user_by_id(uid)


def set_user_flags(user_id: str, *, disabled: Optional[bool] = None, admin: Optional[bool] = None,
                   enforce_limit: bool = False) -> None:
    with write_tx() as conn:
        if enforce_limit and disabled is False:
            row = conn.execute("SELECT email, disabled, is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
            if row and row["disabled"] and not row["is_admin"]:
                _check_place(conn, row["email"])
        if disabled is not None:
            conn.execute("UPDATE users SET disabled = ? WHERE id = ?", (1 if disabled else 0, user_id))
        if admin is not None:
            conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (1 if admin else 0, user_id))


def record_login(user_id: str) -> None:
    with write_tx() as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_now(), user_id))


def list_users() -> List[Dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute("SELECT id, email, name, role, created_at, last_login_at, disabled, is_admin FROM users ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


# -------------------------------------------------------------------- usage

USAGE_KINDS = {
    "login", "login_failed", "project_created", "takeoff_failed", "project_opened", "project_deleted",
    "files_added", "rates_uploaded", "rate_edited", "comparison_uploaded", "export", "print",
    "adjustment", "markups_changed", "version_issued",
}


def record_event(user_id: Optional[str], kind: str, project_id: Optional[str] = None, meta: Optional[Dict[str, Any]] = None) -> None:
    if kind not in USAGE_KINDS:
        return
    with write_tx() as conn:
        conn.execute("INSERT INTO usage_events (user_id, kind, project_id, meta_json, created_at) VALUES (?, ?, ?, ?, ?)",
                     (user_id, kind, project_id, json.dumps(meta or {}, ensure_ascii=False), _now()))


def count_request(user_id: str) -> None:
    with write_tx() as conn:
        conn.execute("""INSERT INTO usage_daily (user_id, day, requests) VALUES (?, ?, 1)
                        ON CONFLICT(user_id, day) DO UPDATE SET requests = usage_daily.requests + 1""", (user_id, _today()))


def usage_summary(days: int = 30, recent: int = 100) -> Dict[str, Any]:
    """Who uses the platform: per account activity, a daily series and the latest events."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    since7 = (now - timedelta(days=7)).isoformat(timespec="seconds")
    day30 = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    day7 = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    with connection() as conn:
        users = [dict(r) for r in conn.execute(
            "SELECT id, email, name, role, created_at, last_login_at, disabled, is_admin FROM users ORDER BY created_at").fetchall()]
        ev = conn.execute("""SELECT user_id, kind,
                                    SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS n7,
                                    COUNT(*) AS n30, MAX(created_at) AS last
                             FROM usage_events WHERE created_at >= ? GROUP BY user_id, kind""", (since7, since)).fetchall()
        daily = conn.execute("SELECT user_id, day, requests FROM usage_daily WHERE day >= ?", (day30,)).fetchall()
        projects = conn.execute("SELECT user_id, COUNT(*) AS n, SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END) AS ready FROM projects GROUP BY user_id").fetchall()
        pages = conn.execute("""SELECT p.user_id, COALESCE(SUM(d.pages), 0) AS pages, COUNT(d.id) AS files
                                FROM documents d JOIN projects p ON p.id = d.project_id WHERE d.status = 'done' GROUP BY p.user_id""").fetchall()
        last_ev = conn.execute("SELECT user_id, MAX(created_at) AS last FROM usage_events GROUP BY user_id").fetchall()
        recent_rows = conn.execute("""SELECT e.created_at, e.kind, e.meta_json, e.project_id, u.email, p.title
                                      FROM usage_events e LEFT JOIN users u ON u.id = e.user_id
                                      LEFT JOIN projects p ON p.id = e.project_id
                                      ORDER BY e.id DESC LIMIT ?""", (recent,)).fetchall()
        events_by_day = conn.execute("""SELECT substr(created_at, 1, 10) AS day, kind, COUNT(*) AS n FROM usage_events
                                        WHERE created_at >= ? GROUP BY day, kind""", (since,)).fetchall()

    per: Dict[str, Dict[str, Any]] = {u["id"]: {
        **u, "disabled": bool(u["disabled"]), "is_admin": is_admin(u),
        "logins_7d": 0, "logins_30d": 0, "active_days_7d": 0, "active_days_30d": 0, "requests_30d": 0,
        "projects": 0, "projects_ready": 0, "files_processed": 0, "pages_processed": 0,
        "exports_30d": 0, "uploads_30d": 0, "edits_30d": 0, "last_activity": u["last_login_at"],
    } for u in users}
    for r in ev:
        p = per.get(r["user_id"])
        if not p:
            continue
        if r["kind"] == "login":
            p["logins_7d"], p["logins_30d"] = r["n7"], r["n30"]
        elif r["kind"] in ("export", "print"):
            p["exports_30d"] += r["n30"]
        elif r["kind"] in ("project_created", "files_added", "rates_uploaded", "comparison_uploaded"):
            p["uploads_30d"] += r["n30"]
        elif r["kind"] in ("adjustment", "rate_edited", "markups_changed", "version_issued"):
            p["edits_30d"] += r["n30"]
    for r in daily:
        p = per.get(r["user_id"])
        if not p or not r["requests"]:
            continue
        p["requests_30d"] += r["requests"]
        p["active_days_30d"] += 1
        if r["day"] >= day7:
            p["active_days_7d"] += 1
        if not p["last_activity"] or r["day"] > (p["last_activity"] or "")[:10]:
            p["last_activity"] = r["day"]
    for r in projects:
        if r["user_id"] in per:
            per[r["user_id"]]["projects"] = r["n"]
            per[r["user_id"]]["projects_ready"] = r["ready"] or 0
    for r in pages:
        if r["user_id"] in per:
            per[r["user_id"]]["pages_processed"] = r["pages"]
            per[r["user_id"]]["files_processed"] = r["files"]
    for r in last_ev:
        p = per.get(r["user_id"])
        if p and r["last"] and (not p["last_activity"] or r["last"] > p["last_activity"]):
            p["last_activity"] = r["last"]

    series: Dict[str, Dict[str, Any]] = {}
    for i in range(days):
        d = (now - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d")
        series[d] = {"day": d, "active_users": 0, "requests": 0, "logins": 0, "uploads": 0, "exports": 0}
    for r in daily:
        if r["day"] in series and r["requests"]:
            series[r["day"]]["active_users"] += 1
            series[r["day"]]["requests"] += r["requests"]
    for r in events_by_day:
        s = series.get(r["day"])
        if not s:
            continue
        if r["kind"] == "login":
            s["logins"] += r["n"]
        elif r["kind"] in ("project_created", "files_added"):
            s["uploads"] += r["n"]
        elif r["kind"] in ("export", "print"):
            s["exports"] += r["n"]

    accounts = sorted(per.values(), key=lambda p: p["last_activity"] or "", reverse=True)
    for a in accounts:
        a.pop("password_hash", None)
    totals = {
        "accounts": len(users),
        "active_7d": sum(1 for a in accounts if a["active_days_7d"] or a["logins_7d"]),
        "active_30d": sum(1 for a in accounts if a["active_days_30d"] or a["logins_30d"]),
        "projects": sum(a["projects"] for a in accounts),
        "pages_processed": sum(a["pages_processed"] for a in accounts),
        "exports_30d": sum(a["exports_30d"] for a in accounts),
    }
    return {
        "days": days,
        "generated_at": _now(),
        "totals": totals,
        "accounts": accounts,
        "daily": list(series.values()),
        "recent": [{"at": r["created_at"], "kind": r["kind"], "email": r["email"], "project": r["title"],
                    "meta": json.loads(r["meta_json"] or "{}")} for r in recent_rows],
    }


# ----------------------------------------------------------------- projects

def _load_estimate_inputs(conn, project_id: str):
    adj = [_adjustment_row(r) for r in conn.execute(
        f"SELECT * FROM adjustments WHERE project_id = ? ORDER BY created_at, {ORD}", (project_id,)).fetchall()]
    mk = conn.execute("SELECT * FROM markups WHERE project_id = ? ORDER BY position", (project_id,)).fetchall()
    markups = [{"key": r["key"], "label": r["label"], "rate": float(r["rate"]), "base": r["base"]}
               for r in mk if r["key"] != "__none__"] if mk else None
    return adj, markups


def _adjustment_row(r) -> Dict[str, Any]:
    return {"kind": r["kind"], "target": r["target"], "value": json.loads(r["value_json"] or "{}"),
            "reason": r["reason"], "user": r["user_id"], "updated_at": r["updated_at"]}


def list_user_projects(user_id: str):
    with connection() as conn:
        rows = conn.execute("""
            SELECT id, code, title, title_en, client, designer, issued, place, status, error, data_json, created_at, updated_at, asset_dir
            FROM projects WHERE user_id = ? ORDER BY created_at DESC""", (user_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            raw_json = d.pop("data_json", "{}")
            try:
                p_data = json.loads(raw_json)
            except json.JSONDecodeError:
                p_data = {}
            sheets = p_data.get("sheets", []) or []
            d["cover_sheets"] = [s.get("id") for s in sheets[:4] if s.get("id")]
            d["cover_images"] = [s.get("img") or s.get("id") for s in sheets[:4] if s.get("id")]
            d["sheets_count"] = len(sheets)
            d["items_count"] = len(p_data.get("items", []) or [])
            d["documents_count"] = len(p_data.get("documents", []) or [])
            d["documents"] = p_data.get("documents", []) or []
            if d["status"] == "ready" and p_data.get("items") is not None:
                adj, markups = _load_estimate_inputs(conn, d["id"])
                res = estimate.compute(p_data, adj, markups)
                d["total_amount"] = res["total"]
                d["unpriced"] = res["unpriced"]
            else:
                d["total_amount"] = 0.0
                d["unpriced"] = 0
            job = conn.execute("SELECT id, status, total_pages, done_pages FROM jobs WHERE project_id = ? ORDER BY created_at DESC LIMIT 1",
                               (d["id"],)).fetchone()
            d["job"] = dict(job) if job else None
            out.append(d)
    return out


def get_project_for_user(project_id: str, user_id: str):
    with connection() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user_id)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["data"] = json.loads(d.pop("data_json"))
        adj, markups = _load_estimate_inputs(conn, project_id)
    d["adjustments"] = adj
    d["markups"] = markups or [dict(m) for m in estimate.DEFAULT_MARKUPS]
    d["markups_custom"] = markups is not None
    return d


def get_project_row(project_id: str) -> Optional[Dict[str, Any]]:
    """Project row without an owner check. For the background worker only."""
    with connection() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    return dict(row) if row else None


def project_buildings(project_id: str) -> List[Dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(f"""SELECT building_id, MIN(building_label) AS building_label, MIN({ORD}) AS first
                                FROM documents WHERE project_id = ? GROUP BY building_id ORDER BY first""", (project_id,)).fetchall()
    return [{"id": r["building_id"], "az": r["building_label"], "en": r["building_label"], "short": r["building_label"][:24]} for r in rows]


def project_owned(project_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT id, user_id, status, asset_dir, title FROM projects WHERE id = ? AND user_id = ?",
                           (project_id, user_id)).fetchone()
    return dict(row) if row else None


def owner_of_asset_dir(asset_dir: str) -> Optional[str]:
    with connection() as conn:
        row = conn.execute("SELECT user_id FROM projects WHERE asset_dir = ?", (asset_dir,)).fetchone()
    return row["user_id"] if row else None


def save_project_for_user(user_id: str, code: str, title: str, client: str, designer: str, place: str,
                          data_dict: dict, project_id: Optional[str] = None, asset_dir: Optional[str] = None,
                          status: str = "ready"):
    now = _now()
    pid = project_id or f"proj_{uuid.uuid4().hex[:12]}"
    with write_tx() as conn:
        conn.execute("""
            INSERT INTO projects (id, user_id, code, title, title_en, client, designer, issued, place, status, data_json, created_at, updated_at, asset_dir)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (pid, user_id, code, title, data_dict.get("project", {}).get("nameEn", title), client, designer,
                      data_dict.get("project", {}).get("issued", datetime.now().strftime("%d.%m.%Y")), place, status,
                      json.dumps(data_dict, ensure_ascii=False), now, now, asset_dir))
    return pid


def update_project_data(project_id: str, user_id: str, data_dict: dict):
    with write_tx() as conn:
        conn.execute("UPDATE projects SET data_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (json.dumps(data_dict, ensure_ascii=False), _now(), project_id, user_id))


def mutate_project_data(project_id: str, user_id: str, fn: Callable[[dict], Any]) -> Any:
    """Read, change and write the project dataset inside one write transaction.
    `fn` edits the dict in place and returns a result; nothing is written if it raises."""
    with write_tx() as conn:
        row = conn.execute("SELECT data_json FROM projects WHERE id = ? AND user_id = ?", (project_id, user_id)).fetchone()
        if not row:
            raise KeyError(project_id)
        data = json.loads(row["data_json"])
        result = fn(data)
        conn.execute("UPDATE projects SET data_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (json.dumps(data, ensure_ascii=False), _now(), project_id, user_id))
    return result


def set_project_status(project_id: str, status: str, error: Optional[str] = None, data: Optional[dict] = None) -> bool:
    with write_tx() as conn:
        if data is not None:
            cur = conn.execute("UPDATE projects SET status = ?, error = ?, data_json = ?, updated_at = ? WHERE id = ?",
                               (status, error, json.dumps(data, ensure_ascii=False), _now(), project_id))
        else:
            cur = conn.execute("UPDATE projects SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                               (status, error, _now(), project_id))
    return cur.rowcount > 0


def delete_project(project_id: str, user_id: str) -> bool:
    with write_tx() as conn:
        conn.execute("UPDATE jobs SET cancel = 1 WHERE project_id = ? AND status IN ('queued', 'running')", (project_id,))
        conn.execute("UPDATE jobs SET status = 'cancelled', finished_at = ? WHERE project_id = ? AND status = 'queued'", (_now(), project_id))
        cur = conn.execute("DELETE FROM projects WHERE id = ? AND user_id = ?", (project_id, user_id))
    return cur.rowcount > 0


def save_boq_comparison(user_id: str, project_id: str, filename: str, comparison_dict: dict):
    cid = f"cmp_{uuid.uuid4().hex[:12]}"
    with write_tx() as conn:
        conn.execute("""
            INSERT INTO boq_comparisons (id, user_id, project_id, filename, comparison_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)""", (cid, user_id, project_id, filename, json.dumps(comparison_dict, ensure_ascii=False), _now()))
    return cid


def get_latest_boq_comparison(project_id: str, user_id: str):
    with connection() as conn:
        row = conn.execute("""
            SELECT * FROM boq_comparisons WHERE project_id = ? AND user_id = ?
            ORDER BY created_at DESC LIMIT 1""", (project_id, user_id)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["comparison"] = json.loads(d["comparison_json"])
    return d


# -------------------------------------------------------------- estimate edits

def upsert_adjustment(project_id: str, user_id: str, kind: str, target: str, value: Dict[str, Any], reason: str) -> None:
    now = _now()
    with write_tx() as conn:
        conn.execute("""INSERT INTO adjustments (id, project_id, kind, target, value_json, reason, user_id, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(project_id, kind, target) DO UPDATE SET
                          value_json = excluded.value_json, reason = excluded.reason, user_id = excluded.user_id, updated_at = excluded.updated_at""",
                     (f"adj_{uuid.uuid4().hex[:12]}", project_id, kind, target, json.dumps(value, ensure_ascii=False), reason, user_id, now, now))
        conn.execute("""INSERT INTO adjustment_log (project_id, kind, target, action, value_json, reason, user_id, created_at)
                        VALUES (?, ?, ?, 'set', ?, ?, ?, ?)""",
                     (project_id, kind, target, json.dumps(value, ensure_ascii=False), reason, user_id, now))


def delete_adjustment(project_id: str, user_id: str, kind: str, target: str) -> bool:
    with write_tx() as conn:
        cur = conn.execute("DELETE FROM adjustments WHERE project_id = ? AND kind = ? AND target = ?", (project_id, kind, target))
        if cur.rowcount:
            conn.execute("""INSERT INTO adjustment_log (project_id, kind, target, action, user_id, created_at)
                            VALUES (?, ?, ?, 'removed', ?, ?)""", (project_id, kind, target, user_id, _now()))
    return cur.rowcount > 0


def adjustment_history(project_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute("""SELECT l.*, u.email FROM adjustment_log l LEFT JOIN users u ON u.id = l.user_id
                               WHERE l.project_id = ? ORDER BY l.id DESC LIMIT ?""", (project_id, limit)).fetchall()
    return [{"kind": r["kind"], "target": r["target"], "action": r["action"], "value": json.loads(r["value_json"] or "{}"),
             "reason": r["reason"], "user": r["email"], "at": r["created_at"]} for r in rows]


def save_markups(project_id: str, user_id: str, markups: List[Dict[str, Any]]) -> None:
    now = _now()
    with write_tx() as conn:
        conn.execute("DELETE FROM markups WHERE project_id = ?", (project_id,))
        for i, m in enumerate(markups):
            conn.execute("""INSERT INTO markups (project_id, position, key, label, rate, base, updated_at, user_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                         (project_id, i, m["key"], m["label"], repr(float(m["rate"])), m["base"], now, user_id))
        if not markups:
            # an explicit empty list: store a marker row so "no mark-ups" is not read as "defaults"
            conn.execute("""INSERT INTO markups (project_id, position, key, label, rate, base, updated_at, user_id)
                            VALUES (?, -1, '__none__', '', '0', 'running', ?, ?)""", (project_id, now, user_id))


def estimate_inputs(project_id: str):
    with connection() as conn:
        return _load_estimate_inputs(conn, project_id)


def create_version(project_id: str, user_id: str, label: str, note: str, snapshot: Dict[str, Any], total: float) -> Dict[str, Any]:
    vid = f"ver_{uuid.uuid4().hex[:12]}"
    now = _now()
    with write_tx() as conn:
        n = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 AS n FROM estimate_versions WHERE project_id = ?", (project_id,)).fetchone()["n"]
        conn.execute("""INSERT INTO estimate_versions (id, project_id, number, label, note, total, snapshot_json, user_id, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (vid, project_id, n, label or f"Version {n}", note, repr(float(total)), json.dumps(snapshot, ensure_ascii=False), user_id, now))
    return {"id": vid, "number": n, "label": label or f"Version {n}", "note": note, "total": total, "created_at": now}


def list_versions(project_id: str) -> List[Dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute("""SELECT v.id, v.number, v.label, v.note, v.total, v.created_at, u.email FROM estimate_versions v
                               LEFT JOIN users u ON u.id = v.user_id WHERE v.project_id = ? ORDER BY v.number DESC""", (project_id,)).fetchall()
    return [{"id": r["id"], "number": r["number"], "label": r["label"], "note": r["note"], "total": float(r["total"]),
             "created_at": r["created_at"], "by": r["email"]} for r in rows]


def get_version(project_id: str, version_id: str) -> Optional[Dict[str, Any]]:
    with connection() as conn:
        r = conn.execute("""SELECT v.*, u.email FROM estimate_versions v LEFT JOIN users u ON u.id = v.user_id
                            WHERE v.project_id = ? AND v.id = ?""", (project_id, version_id)).fetchone()
    if not r:
        return None
    return {"id": r["id"], "number": r["number"], "label": r["label"], "note": r["note"], "total": float(r["total"]),
            "created_at": r["created_at"], "by": r["email"], "snapshot": json.loads(r["snapshot_json"])}


# ------------------------------------------------------------ documents and jobs

def project_documents(project_id: str) -> List[Dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(f"""SELECT id, code, file, building_id, building_label, discipline, pages, size, status, error, created_at
                                FROM documents WHERE project_id = ? ORDER BY created_at, {ORD}""", (project_id,)).fetchall()
    return [dict(r) for r in rows]


def document_results(project_id: str) -> List[Dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(f"""SELECT result_json FROM documents WHERE project_id = ? AND status = 'done' AND result_json IS NOT NULL
                                ORDER BY created_at, {ORD}""", (project_id,)).fetchall()
    return [json.loads(r["result_json"]) for r in rows]


def building_ids(project_id: str) -> Dict[str, str]:
    """Building label (case-insensitive) to building id for a project."""
    with connection() as conn:
        rows = conn.execute("SELECT DISTINCT building_id, building_label FROM documents WHERE project_id = ?", (project_id,)).fetchall()
    return {r["building_label"].strip().lower(): r["building_id"] for r in rows}


def add_documents_and_job(project_id: str, user_id: str, docs: List[Dict[str, Any]], params: Dict[str, Any],
                          upload_key: Optional[str]) -> str:
    """Insert the uploaded files as queued documents and queue one job that reads them."""
    jid = f"job_{uuid.uuid4().hex[:12]}"
    now = _now()
    with write_tx() as conn:
        for d in docs:
            conn.execute("""INSERT INTO documents (id, project_id, code, file, building_id, building_label, discipline, pages, size,
                                                   status, path, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)""",
                         (d["id"], project_id, d["code"], d["file"], d["building_id"], d["building_label"], d["discipline"],
                          d["pages"], d["size"], d["path"], now, now))
        params = {**params, "document_ids": [d["id"] for d in docs]}
        conn.execute("""INSERT INTO jobs (id, project_id, user_id, status, total_pages, params_json, upload_key, created_at)
                        VALUES (?, ?, ?, 'queued', ?, ?, ?, ?)""",
                     (jid, project_id, user_id, sum(d["pages"] for d in docs), json.dumps(params, ensure_ascii=False), upload_key, now))
        conn.execute("UPDATE projects SET status = CASE WHEN status = 'ready' THEN 'ready' ELSE 'processing' END, updated_at = ? WHERE id = ?",
                     (now, project_id))
    return jid


def job_by_upload_key(user_id: str, upload_key: str) -> Optional[Dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE user_id = ? AND upload_key = ?", (user_id, upload_key)).fetchone()
    return dict(row) if row else None


def get_job(job_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with connection() as conn:
        if user_id is None:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        else:
            row = conn.execute("SELECT * FROM jobs WHERE id = ? AND user_id = ?", (job_id, user_id)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["queue_position"] = 0
        if d["status"] == "queued":
            d["queue_position"] = conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE status IN ('queued', 'running') AND created_at <= ? AND id != ?",
                (d["created_at"], job_id)).fetchone()["n"] + 1
        params = json.loads(d["params_json"] or "{}")
        ids = [str(i) for i in params.get("document_ids", [])]
        docs = conn.execute(f"""SELECT code, file, building_label, pages, status, error FROM documents
                                WHERE id IN ({", ".join("?" for _ in ids)}) ORDER BY created_at, {ORD}""", tuple(ids)).fetchall() if ids else []
    d["documents"] = [dict(r) for r in docs]
    d["warnings"] = json.loads(d.pop("warnings_json") or "[]")
    d["result"] = params.get("result")
    d["adding"] = bool(params.get("adding"))
    d.pop("params_json", None)
    d.pop("upload_key", None)
    return d


def claim_next_job() -> Optional[Dict[str, Any]]:
    with write_tx() as conn:
        row = conn.execute(f"SELECT * FROM jobs WHERE status = 'queued' AND cancel = 0 ORDER BY created_at, {ORD} LIMIT 1").fetchone()
        if not row:
            return None
        conn.execute("UPDATE jobs SET status = 'running', started_at = ? WHERE id = ?", (_now(), row["id"]))
    d = dict(row)
    d["params"] = json.loads(d.pop("params_json") or "{}")
    return d


def update_job(job_id: str, **fields) -> None:
    if not fields:
        return
    if "warnings" in fields:
        fields["warnings_json"] = json.dumps(fields.pop("warnings"), ensure_ascii=False)
    cols = ", ".join(f"{k} = ?" for k in fields)
    with write_tx() as conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id = ?", (*fields.values(), job_id))


def job_cancelled(job_id: str) -> bool:
    with connection() as conn:
        row = conn.execute("SELECT cancel FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return not row or bool(row["cancel"])


def get_document(doc_id: str) -> Optional[Dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    return dict(row) if row else None


def update_document(doc_id: str, **fields) -> None:
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k} = ?" for k in fields)
    with write_tx() as conn:
        conn.execute(f"UPDATE documents SET {cols} WHERE id = ?", (*fields.values(), doc_id))


def fail_interrupted_jobs() -> int:
    """After a restart nothing is running: jobs left 'running' were interrupted."""
    msg = "The server restarted while these drawings were being read. Press Retry to read them again."
    with write_tx() as conn:
        rows = conn.execute("SELECT id, project_id FROM jobs WHERE status = 'running'").fetchall()
        for r in rows:
            conn.execute("UPDATE jobs SET status = 'failed', error = ?, finished_at = ? WHERE id = ?", (msg, _now(), r["id"]))
            conn.execute("UPDATE documents SET status = 'failed', error = ? WHERE project_id = ? AND status IN ('queued', 'running')",
                         (msg, r["project_id"]))
            conn.execute("UPDATE projects SET status = CASE WHEN status = 'processing' THEN 'failed' ELSE status END, error = ? WHERE id = ?",
                         (msg, r["project_id"]))
    return len(rows)


def requeue_job(job_id: str, user_id: str) -> bool:
    with write_tx() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ? AND user_id = ? AND status = 'failed'", (job_id, user_id)).fetchone()
        if not row:
            return False
        ids = json.loads(row["params_json"] or "{}").get("document_ids", [])
        conn.execute("UPDATE jobs SET status = 'queued', error = NULL, done_pages = 0, started_at = NULL, finished_at = NULL, created_at = ? WHERE id = ?",
                     (_now(), job_id))
        for i in ids:
            conn.execute("UPDATE documents SET status = 'queued', error = NULL WHERE id = ? AND status = 'failed'", (i,))
        conn.execute("UPDATE projects SET status = CASE WHEN status = 'failed' THEN 'processing' ELSE status END, error = NULL WHERE id = ?",
                     (row["project_id"],))
    return True


SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


if __name__ == "__main__":
    init_db()
    print("Database initialized at:", DB_PATH)
