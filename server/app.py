"""Nobel BOQ API: accounts, drawing takeoff, the bill calculation, rates, comparison and usage.

Every project endpoint requires a signed bearer token and only touches projects owned by
that user; another user's project answers 404. Sheet images of uploaded projects need a
short-lived signed link token.
"""
import json
import logging
import math
import os
import re
import secrets
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import db
import estimate
import jobs
import takeoff_engine
from auth import issue_sheet_token, issue_token, password_problem, throttle, validate_email, verify_sheet_token, verify_token
from boq_comparator import compare_boqs, parse_client_boq_report
from rates_parser import merge_rates, parse_rate_rows
from tabular import SUPPORTED_EXTENSIONS, TableError

log = logging.getLogger("nobel")
logging.basicConfig(level=logging.INFO)

MAX_PDF_BYTES = int(os.getenv("MAX_PDF_MB", "200")) * 1024 * 1024
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_TOTAL_MB", "1000")) * 1024 * 1024
MAX_TABLE_BYTES = int(os.getenv("MAX_TABLE_MB", "20")) * 1024 * 1024
MAX_PAGES = int(os.getenv("MAX_PDF_PAGES", "500"))
MAX_FILES = int(os.getenv("MAX_FILES_PER_UPLOAD", "40"))
MAX_RATE = 10_000_000.0
MAX_QTY = 1_000_000_000.0
MAX_COUNT = 100_000
MAX_MANUAL_LINES = 500
MAX_MARKUPS = 10
ALLOW_SIGNUP = os.getenv("ALLOW_SIGNUP", "0") == "1"
DISCIPLINES = {"", "Structure", "Architecture", "Services", "Electrical", "Mechanical", "Plumbing", "Master plan", "Landscape", "Other"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    interrupted = db.fail_interrupted_jobs()
    if interrupted:
        log.warning("%d job(s) were interrupted by a restart and marked failed", interrupted)
    jobs.start_workers()
    yield
    db.close_pool()


app = FastAPI(title="Nobel BOQ API", version="4.0.0", lifespan=lifespan)

_origins = [o.strip().rstrip("/") for o in os.getenv(
    "CORS_ORIGINS",
    "http://localhost:5173,http://localhost:5190,http://127.0.0.1:5173,http://127.0.0.1:5190",
).split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=False,  # bearer tokens, no cookies
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Upload-Id"],
    max_age=600,
)


@app.middleware("http")
async def security_and_usage(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    path = request.url.path
    auth = request.headers.get("authorization") or ""
    if path.startswith("/api/") and auth.startswith("Bearer ") and response.status_code < 400 and request.method != "OPTIONS":
        uid = verify_token(auth[7:].strip())
        if uid:
            try:
                await run_in_threadpool(db.count_request, uid)
            except Exception:
                log.exception("Could not count the request")
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Something went wrong on the server. The error has been logged."})


# ------------------------------------------------------------------ sheet images

SHEET_DIRS = [takeoff_engine.SHEETS_DIR,
              Path(__file__).resolve().parents[1] / "app" / "dist" / "sheets",
              Path(__file__).resolve().parents[1] / "app" / "public" / "sheets"]
takeoff_engine.SHEETS_DIR.mkdir(parents=True, exist_ok=True)
SHEET_PATH = re.compile(r"(?:([A-Za-z0-9_-]{1,64})/)?([A-Za-z0-9_.-]{1,80}\.webp)")


@app.get("/sheets/{path:path}")
def sheet_image(path: str, t: Optional[str] = Query(None)):
    """Bundled sample sheets are public. Sheets of an uploaded project need ?t=<link token>."""
    m = SHEET_PATH.fullmatch(path)
    if not m or ".." in path:
        raise HTTPException(status_code=404, detail="Not found")
    folder = m.group(1)
    if folder:
        uid = verify_sheet_token(t or "", folder)
        user = db.find_user_by_id(uid) if uid else None
        if not user or user.get("disabled") or db.owner_of_asset_dir(folder) != uid:
            raise HTTPException(status_code=404, detail="Not found")
        f = (takeoff_engine.SHEETS_DIR / path).resolve()
        if f.is_file() and takeoff_engine.SHEETS_DIR.resolve() in f.parents:
            return FileResponse(f, media_type="image/webp", headers={"Cache-Control": "private, max-age=3600"})
        raise HTTPException(status_code=404, detail="Not found")
    for base in SHEET_DIRS[1:]:
        f = (base / path).resolve()
        if f.is_file() and base.resolve() in f.parents:
            return FileResponse(f, media_type="image/webp", headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Not found")


@app.get("/api/health")
def health():
    db_ok = db.ping()
    body = {"ok": db_ok, "db": "postgres" if db.IS_PG else "sqlite", "ocr": takeoff_engine.ocr_available()}
    return body if db_ok else JSONResponse(status_code=503, content=body)


@app.get("/api/config")
def config():
    return {"allow_signup": ALLOW_SIGNUP, "max_pdf_mb": MAX_PDF_BYTES // (1024 * 1024), "max_pages": MAX_PAGES,
            "max_files": MAX_FILES, "disciplines": sorted(d for d in DISCIPLINES if d)}


# --------------------------------------------------------------------- auth

def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    uid = verify_token(authorization[7:].strip())
    user = db.find_user_by_id(uid) if uid else None
    if not user:
        raise HTTPException(status_code=401, detail="Your session has expired. Sign in again.")
    if user.get("disabled"):
        raise HTTPException(status_code=401, detail="This account has been disabled.")
    return user


def require_admin(user: dict = Depends(get_current_user)):
    if not db.is_admin(user):
        raise HTTPException(status_code=404, detail="Not found")
    return user


def _public_user(u: dict) -> dict:
    return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"], "is_admin": db.is_admin(u)}


def _session(user: dict) -> dict:
    token, exp = issue_token(user["id"])
    return {"token": token, "expires_at": exp, "user": _public_user(user)}


@app.post("/api/auth/login")
def login(payload: dict, request: Request):
    email = str(payload.get("email", "")).strip().lower()
    pw = str(payload.get("password", ""))
    if not email or not pw:
        raise HTTPException(status_code=400, detail="Enter your email and password.")
    ip = request.client.host if request.client else "?"
    wait = throttle.blocked(email, ip)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {math.ceil(wait / 60)} minutes.")
    user = db.find_user_by_email(email)
    if not user or not db.check_pw(user["password_hash"], pw):
        throttle.fail(email, ip)
        if user:
            db.record_event(user["id"], "login_failed", None, {"reason": "password"})
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    if user.get("disabled"):
        db.record_event(user["id"], "login_failed", None, {"reason": "disabled"})
        raise HTTPException(status_code=403, detail="This account has been disabled. Contact the administrator.")
    throttle.success(email)
    if db.needs_rehash(user["password_hash"]):
        db.set_password(user["id"], pw)
    db.record_login(user["id"])
    db.record_event(user["id"], "login")
    return _session(user)


@app.post("/api/auth/register")
def register(payload: dict, request: Request):
    if not ALLOW_SIGNUP:
        raise HTTPException(status_code=403, detail="New accounts are created by an administrator.")
    email = str(payload.get("email", "")).strip().lower()
    pw = str(payload.get("password", ""))
    name = str(payload.get("name", "")).strip()[:80] or email.split("@")[0].replace(".", " ").title()
    if not validate_email(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    problem = password_problem(pw)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    ip = request.client.host if request.client else "?"
    if throttle.blocked(email, ip):
        raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")
    if db.find_user_by_email(email):
        throttle.fail(email, ip)
        raise HTTPException(status_code=409, detail="An account with this email already exists. Sign in instead.")
    try:
        user = db.create_user(email, pw, name, enforce_limit=True)
    except db.LimitReached:
        raise HTTPException(status_code=403, detail="No more accounts can be created. Contact the administrator.")
    db.record_login(user["id"])
    db.record_event(user["id"], "login", None, {"registered": True})
    return _session(user)


@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)):
    return _public_user(user)


@app.post("/api/auth/password")
def change_password(payload: dict, user: dict = Depends(get_current_user)):
    if not db.check_pw(user["password_hash"], str(payload.get("current", ""))):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    problem = password_problem(str(payload.get("new", "")))
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    db.set_password(user["id"], str(payload["new"]))
    return {"success": True}


# ----------------------------------------------------------------- helpers

def _check_table_name(name: Optional[str], what: str) -> str:
    fn = (name or "").strip()
    if not fn.lower().endswith(SUPPORTED_EXTENSIONS):
        raise HTTPException(status_code=400, detail=f"The {what} must be .csv, .xlsx or .xls.")
    return Path(fn).name[:200]


def _clean(s: Any, n: int = 200) -> str:
    return re.sub(r"[\x00-\x1f]", "", str(s or "")).strip()[:n]


async def _read_upload(f: UploadFile, limit: int, what: str) -> bytes:
    chunks, size = [], 0
    while True:
        chunk = await f.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise HTTPException(status_code=413, detail=f"The {what} is larger than {limit // (1024 * 1024)} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


async def _save_pdf(f: UploadFile, dest: Path, budget: List[int]) -> int:
    """Copy an uploaded PDF to disk in chunks, enforcing the per-file and per-upload limits."""
    size = 0
    first = b""
    with open(dest, "wb") as out:
        while True:
            chunk = await f.read(1024 * 1024)
            if not chunk:
                break
            if not first:
                first = chunk[:5]
            size += len(chunk)
            budget[0] += len(chunk)
            if size > MAX_PDF_BYTES:
                raise HTTPException(status_code=413, detail=f"{f.filename} is larger than {MAX_PDF_BYTES // (1024 * 1024)} MB.")
            if budget[0] > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail=f"The upload is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB in total.")
            out.write(chunk)
    if not first.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail=f"{f.filename} is not a valid PDF.")
    return size


def _pdf_pages(path: Path, name: str) -> int:
    import pymupdf
    try:
        with pymupdf.open(str(path)) as d:
            if d.needs_pass:
                raise HTTPException(status_code=400, detail=f"{name} is password-protected. Upload an unlocked copy.")
            n = len(d)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail=f"{name} could not be opened. It may be damaged.")
    if n == 0:
        raise HTTPException(status_code=400, detail=f"{name} has no pages.")
    if n > MAX_PAGES:
        raise HTTPException(status_code=400, detail=f"{name} has {n} pages; the limit is {MAX_PAGES} per file.")
    return n


def _owned(project_id: str, user: dict, ready: bool = True) -> dict:
    proj = db.get_project_for_user(project_id, user["id"])
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    if ready and proj["status"] != "ready":
        raise HTTPException(status_code=409, detail="The drawings of this project are still being read." if proj["status"] == "processing"
                            else "This project has no bill yet: its drawings could not be read.")
    return proj


def _sheet_token(proj: dict, user: dict) -> Dict[str, Any]:
    if not proj.get("asset_dir"):
        return {"sheet_token": None, "sheet_token_expires": None}
    tok, exp = issue_sheet_token(user["id"], proj["asset_dir"])
    return {"sheet_token": tok, "sheet_token_expires": exp}


def _totals(proj: dict) -> Dict[str, Any]:
    res = estimate.compute(proj["data"], proj["adjustments"], proj["markups"])
    return {"works": res["works"], "manual": res["manual"]["total"], "subtotal": res["subtotal"], "total": res["total"],
            "unpriced": res["unpriced"]}


def _recent_open(user_id: str, project_id: str) -> bool:
    since = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(timespec="seconds")
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM usage_events WHERE user_id = ? AND project_id = ? AND kind = 'project_opened' AND created_at >= ? LIMIT 1",
                            (user_id, project_id, since)).fetchone() is not None


# ----------------------------------------------------------------- projects

@app.get("/api/projects")
def get_projects(user: dict = Depends(get_current_user)):
    projects = db.list_user_projects(user["id"])
    for p in projects:
        p["sheet_token"] = _sheet_token(p, user)["sheet_token"]
    return {"projects": projects}


@app.get("/api/projects/{project_id}")
def get_project(project_id: str, user: dict = Depends(get_current_user)):
    proj = db.get_project_for_user(project_id, user["id"])
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    out = {k: v for k, v in proj.items() if k not in ("user_id",)}
    out.update(_sheet_token(proj, user))
    out["documents_status"] = db.project_documents(project_id)
    out["versions"] = db.list_versions(project_id)
    with db.connection() as conn:
        job = conn.execute("SELECT id FROM jobs WHERE project_id = ? ORDER BY created_at DESC LIMIT 1", (project_id,)).fetchone()
    out["job"] = db.get_job(job["id"]) if job else None
    out["totals"] = _totals(proj) if proj["status"] == "ready" else None
    if proj["status"] == "ready" and not _recent_open(user["id"], project_id):
        db.record_event(user["id"], "project_opened", project_id)
    return out


@app.get("/api/projects/{project_id}/sheet-token")
def sheet_token(project_id: str, user: dict = Depends(get_current_user)):
    proj = db.project_owned(project_id, user["id"])
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    return _sheet_token(proj, user)


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str, user: dict = Depends(get_current_user)):
    proj = db.project_owned(project_id, user["id"])
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    db.delete_project(project_id, user["id"])
    if proj.get("asset_dir"):
        shutil.rmtree(takeoff_engine.SHEETS_DIR / proj["asset_dir"], ignore_errors=True)
    shutil.rmtree(db.UPLOADS_DIR / project_id, ignore_errors=True)
    db.record_event(user["id"], "project_deleted", None, {"title": proj["title"]})
    return {"success": True}


def _files_meta(raw: Optional[str], n: int, default_building: str) -> List[Dict[str, str]]:
    try:
        meta = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="The file labels could not be read.")
    if not isinstance(meta, list):
        meta = []
    out = []
    for i in range(n):
        m = meta[i] if i < len(meta) and isinstance(meta[i], dict) else {}
        building = _clean(m.get("building"), 60) or default_building
        discipline = _clean(m.get("discipline"), 40)
        if discipline not in DISCIPLINES:
            discipline = "Other"
        out.append({"building": building, "discipline": discipline})
    return out


async def _queue_files(project_id: str, user: dict, files: List[UploadFile], meta: List[Dict[str, str]], params: Dict[str, Any],
                       upload_key: Optional[str]) -> str:
    folder = db.UPLOADS_DIR / project_id
    folder.mkdir(parents=True, exist_ok=True)
    labels = db.building_ids(project_id)
    taken = [d["code"] for d in db.project_documents(project_id)]
    docs, budget, saved = [], [0], []
    try:
        for f, m in zip(files, meta):
            name = Path(f.filename or "drawing.pdf").name[:200]
            if not name.lower().endswith(".pdf"):
                raise HTTPException(status_code=400, detail=f"{name} is not a PDF. Drawing sets must be PDF files.")
            code = takeoff_engine.doc_code_for(name, taken)
            taken.append(code)
            dest = folder / f"{code}.pdf"
            saved.append(dest)
            size = await _save_pdf(f, dest, budget)
            pages = await run_in_threadpool(_pdf_pages, dest, name)
            key = m["building"].strip().lower()
            if key not in labels:
                labels[key] = f"B{len(set(labels.values())) + 1}"
            docs.append({"id": f"doc_{uuid.uuid4().hex[:12]}", "code": code, "file": name, "building_id": labels[key],
                         "building_label": m["building"], "discipline": m["discipline"], "pages": pages, "size": size,
                         "path": str(dest)})
    except BaseException:
        for p in saved:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    job_id = db.add_documents_and_job(project_id, user["id"], docs, params, upload_key)
    jobs.wake()
    return job_id


async def _rates_params(rates_file: Optional[UploadFile]) -> Dict[str, Any]:
    if rates_file is None or not rates_file.filename:
        return {}
    name = _check_table_name(rates_file.filename, "rate file")
    content = await _read_upload(rates_file, MAX_TABLE_BYTES, "rate file")
    try:
        rows, report = parse_rate_rows(content, name)
    except TableError as e:
        raise HTTPException(status_code=400, detail=f"Rate file: {e}")
    if not rows:
        raise HTTPException(status_code=400, detail="Rate file: no usable rate rows were found.")
    return {"rate_rows": rows, "rates_report": report, "rates_name": name}


async def _boq_params(boq_file: Optional[UploadFile]) -> Dict[str, Any]:
    if boq_file is None or not boq_file.filename:
        return {}
    name = _check_table_name(boq_file.filename, "client bill")
    content = await _read_upload(boq_file, MAX_TABLE_BYTES, "client bill")
    try:
        lines, report = parse_client_boq_report(content, name)
    except TableError as e:
        raise HTTPException(status_code=400, detail=f"Client bill: {e}")
    if not lines:
        raise HTTPException(status_code=400, detail="Client bill: no lines with a description and a quantity were found.")
    return {"boq_lines": lines, "boq_report": report, "boq_name": name}


def _collect_files(drawing_files: Optional[List[UploadFile]], drawing_file: Optional[UploadFile]) -> List[UploadFile]:
    files = [f for f in (drawing_files or []) if f is not None and f.filename]
    if drawing_file is not None and drawing_file.filename:
        files.append(drawing_file)
    if not files:
        raise HTTPException(status_code=400, detail="Add at least one drawing PDF.")
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=400, detail=f"Upload at most {MAX_FILES} files at a time.")
    return files


@app.post("/api/projects")
async def create_new_project(
    title: str = Form(...),
    client: str = Form(""),
    designer: str = Form(""),
    place: str = Form(""),
    files_meta: Optional[str] = Form(None),
    drawing_files: Optional[List[UploadFile]] = File(None),
    drawing_file: Optional[UploadFile] = File(None),
    rates_file: Optional[UploadFile] = File(None),
    boq_file: Optional[UploadFile] = File(None),
    x_upload_id: Optional[str] = Header(None),
    user: dict = Depends(get_current_user),
):
    upload_key = _clean(x_upload_id, 64) or None
    if upload_key:
        existing = db.job_by_upload_key(user["id"], upload_key)
        if existing:
            return {"success": True, "project_id": existing["project_id"], "job_id": existing["id"], "duplicate": True}
    title, client, designer, place = _clean(title, 120), _clean(client), _clean(designer), _clean(place)
    if not title:
        raise HTTPException(status_code=400, detail="Give the project a name.")
    files = _collect_files(drawing_files, drawing_file)
    meta = _files_meta(files_meta, len(files), title)
    params = {**await _rates_params(rates_file), **await _boq_params(boq_file)}

    asset_dir = uuid.uuid4().hex
    placeholder = takeoff_engine.assemble_project({"title": title, "client": client, "designer": designer, "place": place}, [], [], None)
    code_slug = re.sub(r"[^a-zA-Z0-9]", "", title.lower())[:12] or "proj"
    project_id = db.save_project_for_user(user["id"], code_slug, title, client, designer, place, placeholder,
                                          asset_dir=asset_dir, status="processing")
    try:
        job_id = await _queue_files(project_id, user, files, meta, params, upload_key)
    except BaseException:
        db.delete_project(project_id, user["id"])
        shutil.rmtree(db.UPLOADS_DIR / project_id, ignore_errors=True)
        raise
    return {"success": True, "project_id": project_id, "job_id": job_id}


@app.post("/api/projects/{project_id}/files")
async def add_project_files(
    project_id: str,
    files_meta: Optional[str] = Form(None),
    drawing_files: Optional[List[UploadFile]] = File(None),
    x_upload_id: Optional[str] = Header(None),
    user: dict = Depends(get_current_user),
):
    proj = db.project_owned(project_id, user["id"])
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    upload_key = _clean(x_upload_id, 64) or None
    if upload_key:
        existing = db.job_by_upload_key(user["id"], upload_key)
        if existing:
            return {"success": True, "project_id": project_id, "job_id": existing["id"], "duplicate": True}
    if proj["status"] == "processing":
        raise HTTPException(status_code=409, detail="Wait until the files already uploaded have been read.")
    if not proj.get("asset_dir"):
        raise HTTPException(status_code=400, detail="Files cannot be added to the sample project.")
    files = _collect_files(drawing_files, None)
    meta = _files_meta(files_meta, len(files), proj["title"])
    job_id = await _queue_files(project_id, user, files, meta, {"adding": True}, upload_key)
    return {"success": True, "project_id": project_id, "job_id": job_id}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str, user: dict = Depends(get_current_user)):
    job = db.get_job(job_id, user["id"])
    if not job:
        raise HTTPException(status_code=404, detail="Not found")
    job.pop("cancel", None)
    return job


@app.post("/api/jobs/{job_id}/retry")
def job_retry(job_id: str, user: dict = Depends(get_current_user)):
    if not db.requeue_job(job_id, user["id"]):
        raise HTTPException(status_code=404, detail="There is no failed upload to retry.")
    jobs.wake()
    return db.get_job(job_id, user["id"])


# ---------------------------------------------------------------- the bill

def _num(v: Any, what: str, lo: float, hi: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{what} must be a number.")
    if not math.isfinite(f) or f < lo or f > hi:
        raise HTTPException(status_code=400, detail=f"{what} must be between {lo:g} and {hi:g}.")
    return f


def _estimate_state(project_id: str, user: dict) -> Dict[str, Any]:
    proj = _owned(project_id, user)
    return {"adjustments": proj["adjustments"], "markups": proj["markups"], "markups_custom": proj["markups_custom"],
            "totals": _totals(proj)}


@app.get("/api/projects/{project_id}/estimate")
def get_estimate(project_id: str, user: dict = Depends(get_current_user)):
    proj = _owned(project_id, user)
    return estimate.compute(proj["data"], proj["adjustments"], proj["markups"])


@app.put("/api/projects/{project_id}/adjustments")
def put_adjustment(project_id: str, payload: dict, user: dict = Depends(get_current_user)):
    proj = _owned(project_id, user)
    data = proj["data"]
    kind = str(payload.get("kind") or "")
    target = _clean(payload.get("target"), 80)
    value = payload.get("value") if isinstance(payload.get("value"), dict) else {}
    reason = _clean(payload.get("reason"), 300)
    items = {i["id"]: i for i in data.get("items") or []}
    if kind == "qty_override":
        if target not in items:
            raise HTTPException(status_code=400, detail="That line is not in this project.")
        if not reason:
            raise HTTPException(status_code=400, detail="Give a reason for changing the quantity.")
        clean = {"qty": _num(value.get("qty"), "The quantity", 0, MAX_QTY)}
    elif kind == "count":
        if target not in items:
            raise HTTPException(status_code=400, detail="That line is not in this project.")
        c = _num(value.get("count"), "The count", 1, MAX_COUNT)
        if c != int(c):
            raise HTTPException(status_code=400, detail="The count must be a whole number.")
        if not reason:
            raise HTTPException(status_code=400, detail="Give a reason for the count.")
        clean = {"count": int(c)}
    elif kind == "fix_accepted":
        check = next((c for c in data.get("checks") or [] if c.get("id") == target), None)
        if not check or not check.get("fix"):
            raise HTTPException(status_code=400, detail="That check has no correction to accept.")
        clean = {}
    elif kind == "manual_line":
        manual = [a for a in proj["adjustments"] if a["kind"] == "manual_line"]
        if not target:
            if len(manual) >= MAX_MANUAL_LINES:
                raise HTTPException(status_code=400, detail=f"A project can have at most {MAX_MANUAL_LINES} manual lines.")
            target = f"M-{uuid.uuid4().hex[:8]}"
        elif not any(a["target"] == target for a in manual):
            raise HTTPException(status_code=400, detail="That manual line is not in this project.")
        desc = _clean(value.get("en") or value.get("az"), 200)
        if not desc:
            raise HTTPException(status_code=400, detail="Describe the manual line.")
        if not reason:
            raise HTTPException(status_code=400, detail="Give a reason for the manual line, for example where the quantity comes from.")
        unit = _clean(value.get("unit"), 12)
        if not unit:
            raise HTTPException(status_code=400, detail="Give the unit of the manual line.")
        sections = {s["id"] for s in data.get("sections") or []} | {"other"}
        section = _clean(value.get("section"), 20) or "other"
        if section not in sections:
            section = "other"
        buildings = {b["id"] for b in data.get("buildings") or []}
        building = _clean(value.get("building"), 20)
        if building and building not in buildings:
            building = ""
        clean = {"en": desc, "az": _clean(value.get("az"), 200) or desc, "unit": unit, "section": section, "building": building,
                 "qty": _num(value.get("qty"), "The quantity", 0, MAX_QTY), "rate": _num(value.get("rate"), "The rate", 0, MAX_RATE)}
    else:
        raise HTTPException(status_code=400, detail="Unknown kind of change.")
    db.upsert_adjustment(project_id, user["id"], kind, target, clean, reason)
    db.record_event(user["id"], "adjustment", project_id, {"kind": kind})
    return {**_estimate_state(project_id, user), "target": target}


@app.delete("/api/projects/{project_id}/adjustments")
def remove_adjustment(project_id: str, kind: str = Query(...), target: str = Query(...), user: dict = Depends(get_current_user)):
    _owned(project_id, user)
    if kind not in estimate.ADJUSTMENT_KINDS:
        raise HTTPException(status_code=400, detail="Unknown kind of change.")
    db.delete_adjustment(project_id, user["id"], kind, target)
    db.record_event(user["id"], "adjustment", project_id, {"kind": kind, "removed": True})
    return _estimate_state(project_id, user)


@app.get("/api/projects/{project_id}/adjustments/history")
def adjustments_history(project_id: str, user: dict = Depends(get_current_user)):
    _owned(project_id, user, ready=False)
    return {"history": db.adjustment_history(project_id)}


@app.put("/api/projects/{project_id}/markups")
def put_markups(project_id: str, payload: dict, user: dict = Depends(get_current_user)):
    _owned(project_id, user)
    rows = payload.get("markups")
    if rows == "default":
        with db.write_tx() as conn:
            conn.execute("DELETE FROM markups WHERE project_id = ?", (project_id,))
        db.record_event(user["id"], "markups_changed", project_id, {"default": True})
        return _estimate_state(project_id, user)
    if not isinstance(rows, list) or len(rows) > MAX_MARKUPS:
        raise HTTPException(status_code=400, detail=f"Give up to {MAX_MARKUPS} mark-ups.")
    clean, keys = [], set()
    for i, m in enumerate(rows):
        if not isinstance(m, dict):
            raise HTTPException(status_code=400, detail="Each mark-up needs a name, a rate and a base.")
        label = _clean(m.get("label"), 60)
        if not label:
            raise HTTPException(status_code=400, detail=f"Mark-up {i + 1} needs a name.")
        key = re.sub(r"[^a-z0-9_]+", "_", _clean(m.get("key"), 40).lower()).strip("_") or re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40] or f"m{i + 1}"
        if key in keys or key == "__none__":
            key = f"{key}_{i + 1}"
        keys.add(key)
        base = m.get("base") if m.get("base") in ("running", "works") else "running"
        clean.append({"key": key, "label": label, "rate": _num(m.get("rate"), f"The rate of {label}", 0, 1), "base": base})
    db.save_markups(project_id, user["id"], clean)
    db.record_event(user["id"], "markups_changed", project_id, {"count": len(clean)})
    return _estimate_state(project_id, user)


@app.get("/api/projects/{project_id}/versions")
def versions(project_id: str, user: dict = Depends(get_current_user)):
    _owned(project_id, user, ready=False)
    return {"versions": db.list_versions(project_id)}


@app.post("/api/projects/{project_id}/versions")
def issue_version(project_id: str, payload: dict, user: dict = Depends(get_current_user)):
    proj = _owned(project_id, user)
    result = estimate.compute(proj["data"], proj["adjustments"], proj["markups"])
    snapshot = {
        "result": result,
        "inputs": {"rates": proj["data"].get("rates") or {}, "adjustments": proj["adjustments"], "markups": proj["markups"]},
        "project": proj["data"].get("project") or {},
        "item_ids": [i["id"] for i in proj["data"].get("items") or []],
        "issued_by": user["email"],
    }
    v = db.create_version(project_id, user["id"], _clean(payload.get("label"), 80), _clean(payload.get("note"), 500), snapshot, result["total"])
    db.record_event(user["id"], "version_issued", project_id, {"number": v["number"], "total": result["total"]})
    return v


@app.get("/api/projects/{project_id}/versions/{version_id}")
def get_version(project_id: str, version_id: str, user: dict = Depends(get_current_user)):
    _owned(project_id, user, ready=False)
    v = db.get_version(project_id, version_id)
    if not v:
        raise HTTPException(status_code=404, detail="Not found")
    return v


# --------------------------------------------------------- rates & comparison

@app.post("/api/projects/{project_id}/rates")
async def upload_project_rates(project_id: str, rates_file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    _owned(project_id, user)
    name = _check_table_name(rates_file.filename, "rate file")
    content = await _read_upload(rates_file, MAX_TABLE_BYTES, "rate file")
    try:
        rows, report = parse_rate_rows(content, name)
    except TableError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not rows:
        raise HTTPException(status_code=400, detail="No usable rate rows were found in the file." +
                            (f" {len(report['skipped'])} row(s) were skipped; the first: row {report['skipped'][0]['row']}, {report['skipped'][0]['reason']}." if report["skipped"] else ""))

    def apply(data):
        merged, merge_report = merge_rates(data.get("rates", {}) or {}, rows, source_name=name)
        data["rates"] = merged
        return merged, merge_report

    merged, merge_report = db.mutate_project_data(project_id, user["id"], apply)
    report.update(merge_report)
    db.record_event(user["id"], "rates_uploaded", project_id, {"updated": len(merge_report["updated"]), "added": len(merge_report["added"])})
    return {
        "success": True,
        "updated_rates_count": len(merge_report["updated"]) + len(merge_report["added"]),
        "report": report,
        "rates": merged,
        "totals": _totals(_owned(project_id, user)),
    }


@app.post("/api/projects/{project_id}/rates/manual")
def update_or_add_manual_rate(project_id: str, payload: dict, user: dict = Depends(get_current_user)):
    _owned(project_id, user)
    try:
        rate_val = float(payload.get("rate"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="The rate must be a number.")
    if not math.isfinite(rate_val) or rate_val < 0 or rate_val > MAX_RATE:
        raise HTTPException(status_code=400, detail="The rate must be zero or a positive number.")

    en = _clean(payload.get("en"), 200)
    key = _clean(payload.get("key"), 80)
    if not key:
        key = re.sub(r"[^a-z0-9]+", "_", en.lower()).strip("_")[:60] or f"rate_{uuid.uuid4().hex[:6]}"

    def apply(data):
        rates = data.get("rates", {}) or {}
        existing = rates.get(key) if isinstance(rates.get(key), dict) else {}
        item = {
            **existing,
            "rate": round(rate_val, 4),
            "unit": _clean(payload.get("unit"), 12) or existing.get("unit") or "m³",
            "en": en or existing.get("en") or key,
            "az": _clean(payload.get("az"), 200) or existing.get("az") or en or existing.get("en") or key,
            "group": _clean(payload.get("group"), 60) or existing.get("group") or "Custom rates",
            "source": "manual",
        }
        rates[key] = item
        data["rates"] = rates
        return item, rates

    item, rates = db.mutate_project_data(project_id, user["id"], apply)
    db.record_event(user["id"], "rate_edited", project_id, {"key": key})
    return {"success": True, "key": key, "rate": item, "all_rates": rates, "totals": _totals(_owned(project_id, user))}


@app.post("/api/projects/{project_id}/compare")
async def upload_comparison_boq(project_id: str, boq_file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    proj = _owned(project_id, user)
    name = _check_table_name(boq_file.filename, "client bill")
    content = await _read_upload(boq_file, MAX_TABLE_BYTES, "client bill")
    try:
        lines, report = parse_client_boq_report(content, name)
    except TableError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not lines:
        raise HTTPException(status_code=400, detail="No bill lines with a description and a quantity were found.")
    cmp_data = compare_boqs(lines, estimate.effective_dataset(proj["data"], proj["adjustments"]))
    cmp_data["report"] = report
    db.save_boq_comparison(user["id"], project_id, name, cmp_data)
    db.record_event(user["id"], "comparison_uploaded", project_id, {"lines": len(lines)})
    return {"success": True, "filename": name, "summary": cmp_data["summary"], "lines": cmp_data["lines"], "report": report}


@app.get("/api/projects/{project_id}/comparison")
def get_comparison(project_id: str, user: dict = Depends(get_current_user)):
    _owned(project_id, user, ready=False)
    res = db.get_latest_boq_comparison(project_id, user["id"])
    if not res:
        return {"has_comparison": False, "summary": None, "lines": []}
    return {
        "has_comparison": True,
        "filename": res.get("filename"),
        "created_at": res.get("created_at"),
        "summary": res["comparison"].get("summary"),
        "lines": res["comparison"].get("lines", []),
    }


# --------------------------------------------------------------- usage & admin

@app.post("/api/usage")
def report_usage(payload: dict, user: dict = Depends(get_current_user)):
    """Actions that happen only in the browser (Excel export, printing)."""
    kind = str(payload.get("kind") or "")
    if kind not in ("export", "print"):
        raise HTTPException(status_code=400, detail="Unknown event.")
    pid = _clean(payload.get("project_id"), 40) or None
    if pid and not db.project_owned(pid, user["id"]):
        pid = None
    meta = {k: _clean(v, 80) for k, v in (payload.get("meta") or {}).items() if k in ("format", "version")} if isinstance(payload.get("meta"), dict) else {}
    db.record_event(user["id"], kind, pid, meta)
    return {"success": True}


@app.get("/api/admin/usage")
def admin_usage(days: int = Query(30, ge=1, le=365), _admin: dict = Depends(require_admin)):
    return db.usage_summary(days=days)


def _places() -> dict:
    return {"limit": db.max_members(), "used": db.count_members()}


def _limit_error() -> HTTPException:
    return HTTPException(status_code=409, detail=f"All {db.max_members()} accounts are in use. Disable an account to free a place.")


def _new_password(payload: dict) -> tuple[str, bool]:
    """The password the admin typed, or a generated one that is shown once."""
    pw = str(payload.get("password") or "")
    if not pw:
        return secrets.token_urlsafe(12), True
    problem = password_problem(pw)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    return pw, False


def _admin_user(u: dict) -> dict:
    return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"], "created_at": u["created_at"],
            "last_login_at": u.get("last_login_at"), "disabled": bool(u.get("disabled")), "is_admin": db.is_admin(u)}


def _target_user(user_id: str) -> dict:
    u = db.find_user_by_id(user_id)
    if not u:
        raise HTTPException(status_code=404, detail="No such account.")
    return u


@app.get("/api/admin/users")
def admin_users(_admin: dict = Depends(require_admin)):
    return {"users": [_admin_user(u) for u in db.list_users()], **_places()}


@app.post("/api/admin/users")
def admin_create_user(payload: dict, _admin: dict = Depends(require_admin)):
    email = str(payload.get("email", "")).strip().lower()
    if not validate_email(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if db.find_user_by_email(email):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    name = _clean(payload.get("name"), 80) or email.split("@")[0].replace(".", " ").title()
    role = _clean(payload.get("role"), 80) or "Quantity Surveyor"
    pw, generated = _new_password(payload)
    try:
        user = db.create_user(email, pw, name, role, enforce_limit=True)
    except db.LimitReached:
        raise _limit_error()
    log.info("Admin %s created the account %s", _admin["email"], email)
    return {"user": _admin_user(user), "password": pw if generated else None, **_places()}


@app.post("/api/admin/users/{user_id}/password")
def admin_reset_password(user_id: str, payload: dict, _admin: dict = Depends(require_admin)):
    u = _target_user(user_id)
    pw, generated = _new_password(payload)
    db.set_password(u["id"], pw)
    log.info("Admin %s set a new password for %s", _admin["email"], u["email"])
    return {"password": pw if generated else None}


@app.post("/api/admin/users/{user_id}/access")
def admin_set_access(user_id: str, payload: dict, _admin: dict = Depends(require_admin)):
    u = _target_user(user_id)
    disabled = bool(payload.get("disabled"))
    if disabled and u["id"] == _admin["id"]:
        raise HTTPException(status_code=400, detail="You cannot disable your own account.")
    try:
        db.set_user_flags(u["id"], disabled=disabled, enforce_limit=True)
    except db.LimitReached:
        raise _limit_error()
    log.info("Admin %s %s the account %s", _admin["email"], "disabled" if disabled else "enabled", u["email"])
    return {"user": _admin_user(db.find_user_by_id(u["id"])), **_places()}


# Built frontend for single-server deployments (Docker, VPS). On Render the app is served by Vercel.
DIST_DIR = Path(__file__).resolve().parents[1] / "app" / "dist"
if DIST_DIR.exists():
    app.mount("/", StaticFiles(directory=str(DIST_DIR), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=os.getenv("RELOAD", "0") == "1")
