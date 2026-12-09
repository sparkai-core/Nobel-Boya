"""Account administration and usage, run from the Render Shell (or locally).

    python server/admin.py create-user --email boya@nobel.az --name "Boya" [--admin] [--ask]
    python server/admin.py reset-password --email boya@nobel.az [--ask]
    python server/admin.py disable-user --email someone@example.com
    python server/admin.py enable-user --email someone@example.com
    python server/admin.py make-admin --email you@example.com
    python server/admin.py list-users
    python server/admin.py usage [--days 30]

Without --ask (or --password), a strong password is generated and printed once.
MAX_USERS (default 4, 0 for no limit) caps the active accounts besides the admins.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _run_as_data_owner() -> None:
    """The Render Shell runs as root and the server as an unprivileged user that owns DATA_DIR.
    Switch to that user first, so database files written here stay writable by the server."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    data_dir = Path(os.getenv("DATA_DIR", Path(__file__).parent))
    if not data_dir.exists():
        return
    st = data_dir.stat()
    if st.st_uid != 0:
        import pwd
        os.setgid(st.st_gid)
        os.setuid(st.st_uid)
        try:
            os.environ["HOME"] = pwd.getpwuid(st.st_uid).pw_dir  # libpq reads ~/.postgresql
        except KeyError:
            os.environ["HOME"] = "/tmp"


_run_as_data_owner()

import db  # noqa: E402
from auth import password_problem, validate_email  # noqa: E402


def _password(given: str | None, ask: bool = False) -> tuple[str, bool]:
    if ask:
        import getpass
        while True:
            pw = getpass.getpass("Password: ")
            problem = password_problem(pw)
            if problem:
                print(problem)
                continue
            if getpass.getpass("Repeat password: ") != pw:
                print("The two passwords differ. Try again.")
                continue
            return pw, False
    if given:
        problem = password_problem(given)
        if problem:
            sys.exit(f"Password not accepted: {problem}")
        return given, False
    return secrets.token_urlsafe(12), True


def _user(email: str) -> dict:
    u = db.find_user_by_email(email)
    if not u:
        sys.exit(f"No account with the email {email}.")
    return u


def _fmt(v) -> str:
    return "-" if v in (None, "") else str(v)[:19].replace("T", " ")


def cmd_create(a) -> None:
    email = a.email.strip().lower()
    if not validate_email(email):
        sys.exit("That is not a valid email address.")
    if db.find_user_by_email(email):
        sys.exit("An account with this email already exists. Use reset-password to set a new password.")
    pw, generated = _password(a.password, a.ask)
    name = (a.name or email.split("@")[0].replace(".", " ").title())[:80]
    try:
        db.create_user(email, pw, name, a.role, admin=a.admin, enforce_limit=True)
    except db.LimitReached:
        sys.exit(f"All {db.max_members()} account places (MAX_USERS) are in use. Disable an account first.")
    print(f"Created {email} ({name}){' as admin' if a.admin else ''}.")
    if generated:
        print(f"Password: {pw}")
        print("Give it to the user over a private channel. It is not stored anywhere in readable form.")


def cmd_reset(a) -> None:
    u = _user(a.email)
    pw, generated = _password(a.password, a.ask)
    db.set_password(u["id"], pw)
    print(f"New password set for {u['email']}.")
    if generated:
        print(f"Password: {pw}")


def cmd_flag(a, **flags) -> None:
    u = _user(a.email)
    try:
        db.set_user_flags(u["id"], enforce_limit=True, **flags)
    except db.LimitReached:
        sys.exit(f"All {db.max_members()} account places (MAX_USERS) are in use. Disable another account first.")
    print(f"{u['email']}: {', '.join(f'{k}={v}' for k, v in flags.items())}")


def cmd_list(_a) -> None:
    rows = db.list_users()
    print(f"{'Email':36} {'Name':22} {'Created':19} {'Last sign-in':19} State")
    for u in rows:
        state = "disabled" if u["disabled"] else ("admin" if db.is_admin(u) else "active")
        print(f"{u['email'][:36]:36} {u['name'][:22]:22} {_fmt(u['created_at']):19} {_fmt(u['last_login_at']):19} {state}")
    print(f"{len(rows)} account(s)")


def cmd_usage(a) -> None:
    s = db.usage_summary(days=a.days, recent=a.recent)
    t = s["totals"]
    print(f"Last {s['days']} days: {t['accounts']} accounts, {t['active_7d']} active in 7 days, {t['active_30d']} active in {s['days']} days, "
          f"{t['projects']} projects, {t['pages_processed']} pages read, {t['exports_30d']} exports")
    print()
    print(f"{'Email':32} {'Last sign-in':19} {'Last activity':19} {'Sign-ins 7/30':>13} {'Days 7/30':>9} {'Projects':>8} {'Pages':>6} {'Exports':>7}")
    for u in s["accounts"]:
        print(f"{u['email'][:32]:32} {_fmt(u['last_login_at']):19} {_fmt(u['last_activity']):19} "
              f"{str(u['logins_7d']) + '/' + str(u['logins_30d']):>13} {str(u['active_days_7d']) + '/' + str(u['active_days_30d']):>9} "
              f"{u['projects']:>8} {u['pages_processed']:>6} {u['exports_30d']:>7}")
    if a.recent:
        print()
        print("Latest events")
        for e in s["recent"]:
            print(f"  {_fmt(e['at'])}  {_fmt(e['email']):30} {e['kind']:20} {_fmt(e['project'])}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Nobel BOQ accounts and usage")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("--email", required=True)
    c.add_argument("--name")
    c.add_argument("--role", default="Quantity Surveyor")
    c.add_argument("--password")
    c.add_argument("--ask", action="store_true", help="type the password (hidden) instead of generating one")
    c.add_argument("--admin", action="store_true")
    r = sub.add_parser("reset-password")
    r.add_argument("--email", required=True)
    r.add_argument("--password")
    r.add_argument("--ask", action="store_true", help="type the password (hidden) instead of generating one")
    for name in ("disable-user", "enable-user", "make-admin", "remove-admin"):
        sub.add_parser(name).add_argument("--email", required=True)
    sub.add_parser("list-users")
    u = sub.add_parser("usage")
    u.add_argument("--days", type=int, default=30)
    u.add_argument("--recent", type=int, default=20)
    a = p.parse_args(argv)

    db.init_db()
    if a.cmd == "create-user":
        cmd_create(a)
    elif a.cmd == "reset-password":
        cmd_reset(a)
    elif a.cmd == "disable-user":
        cmd_flag(a, disabled=True)
    elif a.cmd == "enable-user":
        cmd_flag(a, disabled=False)
    elif a.cmd == "make-admin":
        cmd_flag(a, admin=True)
    elif a.cmd == "remove-admin":
        cmd_flag(a, admin=False)
    elif a.cmd == "list-users":
        cmd_list(a)
    elif a.cmd == "usage":
        cmd_usage(a)


if __name__ == "__main__":
    main()
