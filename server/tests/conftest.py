import os
import sys
import tempfile
from pathlib import Path

# Isolated data directory for every test run: never touches the real database or sheets.
_TMP = tempfile.mkdtemp(prefix="nobel-test-")
os.environ["DATA_DIR"] = _TMP
os.environ["SEED_DEMO"] = "1"
os.environ["ALLOW_SIGNUP"] = "1"
os.environ["ADMIN_EMAILS"] = "elmir@stormtakeoff.com"
os.environ["OCR_DISABLED"] = "1"
os.environ["MAX_USERS"] = "0"  # the suite registers many accounts; the limit has its own test
os.environ.setdefault("SECRET_KEY", "test-secret-key")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Tests use a throwaway SQLite database, never DATABASE_URL (which may be production).
# TEST_DATABASE_URL runs the same suite against a scratch Postgres; its public schema is wiped first.
os.environ.pop("DATABASE_URL", None)
if os.getenv("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    import psycopg  # noqa: E402

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as _c:
        _c.execute("DROP SCHEMA IF EXISTS nobel CASCADE")
        _c.execute("DROP SCHEMA public CASCADE")
        _c.execute("CREATE SCHEMA public")

import pymupdf  # noqa: E402
import pytest  # noqa: E402


_FONT = pymupdf.Font("cjk")  # bundled fallback font that covers Azerbaijani letters (ə, ğ, ı, ş)


def add_unicode_font(page):
    page.insert_font(fontname="U", fontbuffer=_FONT.buffer)


def make_pdf(pages, rotation=0, size=(1190, 842)):
    """pages: list of lists of (x, y, text, fontsize). Coordinates are in the page as displayed."""
    doc = pymupdf.open()
    for items in pages:
        # A rotated sheet as CAD exports it: the page carries /Rotate and the text is drawn
        # counter-rotated, so it reads upright on screen at the given displayed coordinates.
        w, h = size if not rotation % 180 else (size[1], size[0])
        page = doc.new_page(width=w, height=h)
        add_unicode_font(page)
        if rotation:
            page.set_rotation(rotation)
        for x, y, text, fs in items:
            pt = pymupdf.Point(x, y) * page.derotation_matrix
            page.insert_text(pt, text, fontsize=fs, fontname="U", rotate=rotation)
    return doc.tobytes()


@pytest.fixture
def pdf_factory():
    return make_pdf


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    import app as app_module
    with TestClient(app_module.app, raise_server_exceptions=False) as c:
        yield c


def auth_headers(client, email="elmir@stormtakeoff.com", password="demo"):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def new_user(client, email, password="Correct-horse-9"):
    """A fresh account with its own empty workspace."""
    r = client.post("/api/auth/register", json={"email": email, "password": password})
    if r.status_code == 409:
        return auth_headers(client, email, password)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def wait_job(client, headers, job_id, timeout=120):
    import time
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}", headers=headers).json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def sheet_url(project, sheet):
    return f"/sheets/{sheet['img']}.webp?t={project['sheet_token']}"
