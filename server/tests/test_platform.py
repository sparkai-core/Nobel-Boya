"""Accounts, usage tracking, isolation, saved edits, versions, multi-file uploads and the job queue."""
import json
import shutil
from pathlib import Path

import pytest

import app as app_module
import db
import estimate
from conftest import auth_headers, new_user, sheet_url, wait_job
from test_engine import CONSUMPTION, ENGLISH_SPEC

ROOT = Path(__file__).resolve().parents[2]
QOBU = json.loads((ROOT / "app" / "src" / "data" / "qobu.json").read_text(encoding="utf-8"))


def _upload(client, h, pdf_factory, title, files=None, meta=None, key=None):
    files = files or [("A.pdf", pdf_factory([ENGLISH_SPEC, CONSUMPTION]))]
    headers = {**h, **({"X-Upload-Id": key} if key else {})}
    data = {"title": title}
    if meta is not None:
        data["files_meta"] = json.dumps(meta)
    r = client.post("/api/projects", headers=headers, data=data,
                    files=[("drawing_files", (n, b, "application/pdf")) for n, b in files])
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ the bill

def test_golden_qobu_total_is_exact():
    res = estimate.compute(QOBU)
    # 554.55 m x 27.50 = 15,250.125 exactly, which rounds half up to 15,250.13 (float gave .12)
    kerb = next(l for l in res["lines"] if l["id"] == "wh-carb")
    assert kerb["amount"] == 15250.13
    assert res["works"] == 841932.65
    assert res["total"] == 1194203.34
    assert [c["running"] for c in res["chain"]] == [841932.65, 909287.26, 963844.50, 1012036.73, 1194203.34]
    assert len(res["lines"]) == 313 and res["unpriced"] == 0


def test_effective_quantity_order():
    adj = [
        {"kind": "count", "target": "wh-sr2", "value": {"count": 3}},
        {"kind": "fix_accepted", "target": "C-01", "value": {}},
    ]
    base = estimate.compute(QOBU)
    with_fix = estimate.compute(QOBU, adj)
    line = next(l for l in with_fix["lines"] if "wh-sr2" in l["itemIds"])
    assert line["qty"] == 549.4 and line["adjusted"] == "fix"  # an accepted correction beats a count
    assert round(base["works"] - with_fix["works"], 2) == 1860.00  # (949.4 - 549.4) x 4.65
    adj.append({"kind": "qty_override", "target": "wh-sr2", "value": {"qty": 100}})
    line = next(l for l in estimate.compute(QOBU, adj)["lines"] if "wh-sr2" in l["itemIds"])
    assert line["qty"] == 100 and line["adjusted"] == "override"  # an override beats everything
    only_count = estimate.compute(QOBU, adj[:1])
    line = next(l for l in only_count["lines"] if "wh-sr2" in l["itemIds"])
    assert line["qty"] == round(949.4 * 3, 3) and line["count"] == 3


def test_markups_and_manual_lines():
    manual = [{"kind": "manual_line", "target": "M-1", "value": {"en": "Excavation", "unit": "m³", "qty": 120.5, "rate": 8.25}, "reason": "Measured from KS-4"}]
    mk = [{"key": "oh", "label": "Overheads", "rate": 0.1, "base": "works"},
          {"key": "vat", "label": "VAT", "rate": 0.18, "base": "running"}]
    r = estimate.compute(QOBU, manual, mk)
    assert r["manual"]["total"] == 994.13  # 120.5 x 8.25 = 994.125
    sub = r["works"] + r["manual"]["total"]
    assert r["subtotal"] == round(sub, 2)
    oh = next(c for c in r["chain"] if c["key"] == "oh")
    assert oh["base"] == r["subtotal"] and oh["amount"] == float(estimate.q2(estimate.dec(r["subtotal"]) * estimate.dec(0.1)))
    assert estimate.compute(QOBU, [], [])["total"] == estimate.compute(QOBU)["works"]


# ------------------------------------------------------------- accounts & usage

def test_admin_usage_is_admin_only_and_tracks_activity(client):
    admin = auth_headers(client)  # elmir is in ADMIN_EMAILS
    assert client.get("/api/auth/me", headers=admin).json()["is_admin"] is True
    other = new_user(client, "plain.user@example.com")
    assert client.get("/api/auth/me", headers=other).json()["is_admin"] is False
    assert client.get("/api/admin/usage", headers=other).status_code == 404
    assert client.get("/api/admin/usage").status_code == 401
    client.get("/api/projects", headers=other)
    assert client.post("/api/usage", headers=other, json={"kind": "export", "meta": {"format": "xlsx"}}).status_code == 200
    assert client.post("/api/usage", headers=other, json={"kind": "delete-everything"}).status_code == 400
    s = client.get("/api/admin/usage", headers=admin).json()
    me = next(a for a in s["accounts"] if a["email"] == "plain.user@example.com")
    assert me["logins_30d"] >= 1 and me["last_login_at"] and me["exports_30d"] == 1 and me["requests_30d"] >= 1
    assert me["active_days_7d"] == 1
    assert "password_hash" not in json.dumps(s)
    assert any(e["kind"] == "export" and e["email"] == "plain.user@example.com" for e in s["recent"])
    assert len(s["daily"]) == 30 and s["daily"][-1]["active_users"] >= 1


def test_disabled_account_is_locked_out(client):
    h = new_user(client, "leaver@example.com")
    u = db.find_user_by_email("leaver@example.com")
    db.set_user_flags(u["id"], disabled=True)
    assert client.get("/api/projects", headers=h).status_code == 401
    r = client.post("/api/auth/login", json={"email": "leaver@example.com", "password": "Correct-horse-9"})
    assert r.status_code == 403
    db.set_user_flags(u["id"], disabled=False)
    assert client.post("/api/auth/login", json={"email": "leaver@example.com", "password": "Correct-horse-9"}).status_code == 200


def test_signup_can_be_switched_off(client, monkeypatch):
    monkeypatch.setattr(app_module, "ALLOW_SIGNUP", False)
    assert client.get("/api/config").json()["allow_signup"] is False
    assert client.post("/api/auth/register", json={"email": "x@example.com", "password": "Correct-horse-9"}).status_code == 403


def test_admin_manages_accounts_within_the_limit(client, monkeypatch):
    admin = auth_headers(client)
    plain = new_user(client, "not.an.admin@example.com")
    monkeypatch.setenv("MAX_USERS", str(db.count_members() + 2))
    assert client.get("/api/admin/users", headers=plain).status_code == 404
    assert client.post("/api/admin/users", headers=plain, json={"email": "sneaky@example.com"}).status_code == 404

    r = client.post("/api/admin/users", headers=admin, json={"email": "Team.One@example.com", "name": "Team One"})
    assert r.status_code == 200, r.text
    one = r.json()
    assert one["user"]["email"] == "team.one@example.com" and one["password"] and one["used"] == one["limit"] - 1
    assert client.post("/api/auth/login", json={"email": "team.one@example.com", "password": one["password"]}).status_code == 200
    assert client.post("/api/admin/users", headers=admin, json={"email": "team.one@example.com"}).status_code == 409
    assert client.post("/api/admin/users", headers=admin, json={"email": "weak@example.com", "password": "short"}).status_code == 400

    two = client.post("/api/admin/users", headers=admin, json={"email": "team.two@example.com", "password": "Correct-horse-9"}).json()
    assert two["password"] is None and two["used"] == two["limit"]
    full = client.post("/api/admin/users", headers=admin, json={"email": "team.three@example.com"})
    assert full.status_code == 409 and "in use" in full.json()["detail"]
    assert db.find_user_by_email("team.three@example.com") is None
    assert client.post("/api/auth/register", json={"email": "self.signup@example.com", "password": "Correct-horse-9"}).status_code == 403

    uid = one["user"]["id"]
    off = client.post(f"/api/admin/users/{uid}/access", headers=admin, json={"disabled": True}).json()
    assert off["user"]["disabled"] is True and off["used"] == off["limit"] - 1
    assert client.post("/api/auth/login", json={"email": "team.one@example.com", "password": one["password"]}).status_code == 403
    assert client.post("/api/admin/users", headers=admin, json={"email": "team.three@example.com"}).status_code == 200
    assert client.post(f"/api/admin/users/{uid}/access", headers=admin, json={"disabled": False}).status_code == 409

    me = client.get("/api/auth/me", headers=admin).json()
    assert client.post(f"/api/admin/users/{me['id']}/access", headers=admin, json={"disabled": True}).status_code == 400
    two_id = two["user"]["id"]
    reset = client.post(f"/api/admin/users/{two_id}/password", headers=admin, json={}).json()
    assert client.post("/api/auth/login", json={"email": "team.two@example.com", "password": reset["password"]}).status_code == 200
    assert client.post("/api/admin/users/user_nobody/password", headers=admin, json={}).status_code == 404
    listing = client.get("/api/admin/users", headers=admin).json()
    assert {"team.one@example.com", "team.two@example.com", "team.three@example.com"} <= {u["email"] for u in listing["users"]}
    assert "password_hash" not in json.dumps(listing)


def test_admin_cli_creates_accounts(capsys):
    import admin
    admin.main(["create-user", "--email", "cli.user@example.com", "--name", "Cli User"])
    out = capsys.readouterr().out
    assert "Password:" in out
    pw = out.split("Password:")[1].split()[0]
    u = db.find_user_by_email("cli.user@example.com")
    assert u and db.check_pw(u["password_hash"], pw)
    admin.main(["disable-user", "--email", "cli.user@example.com"])
    assert db.find_user_by_email("cli.user@example.com")["disabled"] == 1
    admin.main(["usage", "--days", "7"])
    assert "cli.user@example.com" in capsys.readouterr().out


# ------------------------------------------------------------------ isolation

def test_another_user_reaches_nothing(client, pdf_factory):
    a = new_user(client, "owner.a@example.com")
    b = new_user(client, "intruder.b@example.com")
    body = _upload(client, a, pdf_factory, "Private A")
    assert wait_job(client, a, body["job_id"])["status"] == "done"
    pid, jid = body["project_id"], body["job_id"]
    full = client.get(f"/api/projects/{pid}", headers=a).json()
    sheet = full["data"]["sheets"][0]
    assert client.get(sheet_url(full, sheet)).status_code == 200

    calls = [
        ("get", f"/api/projects/{pid}", None), ("get", f"/api/projects/{pid}/sheet-token", None),
        ("get", f"/api/projects/{pid}/estimate", None), ("get", f"/api/projects/{pid}/comparison", None),
        ("get", f"/api/projects/{pid}/versions", None), ("get", f"/api/projects/{pid}/adjustments/history", None),
        ("put", f"/api/projects/{pid}/adjustments", {"kind": "count", "target": "x", "value": {"count": 2}, "reason": "r"}),
        ("delete", f"/api/projects/{pid}/adjustments?kind=count&target=x", None),
        ("put", f"/api/projects/{pid}/markups", {"markups": []}),
        ("post", f"/api/projects/{pid}/versions", {"label": "v"}),
        ("post", f"/api/projects/{pid}/rates/manual", {"key": "conc_col", "rate": 1}),
        ("get", f"/api/jobs/{jid}", None), ("post", f"/api/jobs/{jid}/retry", None),
        ("delete", f"/api/projects/{pid}", None),
    ]
    for method, path, payload in calls:
        r = getattr(client, method)(path, headers=b, **({"json": payload} if payload is not None else {}))
        assert r.status_code == 404, (method, path, r.status_code)
    assert client.post(f"/api/projects/{pid}/rates", headers=b, files={"rates_file": ("r.csv", b"Code,Rate\nconc_col,1\n")}).status_code == 404
    assert client.post(f"/api/projects/{pid}/compare", headers=b, files={"boq_file": ("b.csv", b"Description,Qty\nx,1\n")}).status_code == 404
    assert client.post(f"/api/projects/{pid}/files", headers=b, files=[("drawing_files", ("x.pdf", pdf_factory([ENGLISH_SPEC]), "application/pdf"))]).status_code == 404
    assert pid not in [p["id"] for p in client.get("/api/projects", headers=b).json()["projects"]]

    # B's own link token does not open A's images, and A's token stops working once A is disabled
    from auth import issue_sheet_token
    folder = sheet["img"].split("/")[0]
    b_id = db.find_user_by_email("intruder.b@example.com")["id"]
    forged, _ = issue_sheet_token(b_id, folder)
    assert client.get(f"/sheets/{sheet['img']}.webp?t={forged}").status_code == 404
    assert client.get(f"/sheets/{sheet['img']}.webp?t={full['sheet_token']}x").status_code == 404
    a_user = db.find_user_by_email("owner.a@example.com")
    db.set_user_flags(a_user["id"], disabled=True)
    assert client.get(sheet_url(full, sheet)).status_code == 404
    db.set_user_flags(a_user["id"], disabled=False)
    # A still has everything
    assert client.get(f"/api/projects/{pid}", headers=a).status_code == 200


# ---------------------------------------------------------- edits and versions

def test_saved_edits_versions_and_comparison(client):
    h = auth_headers(client)
    pid = "proj_qobu"
    est = client.get(f"/api/projects/{pid}/estimate", headers=h).json()
    base_total = est["total"]
    # reasons are required, numbers are validated
    assert client.put(f"/api/projects/{pid}/adjustments", headers=h, json={"kind": "qty_override", "target": "wh-sr2", "value": {"qty": 5}}).status_code == 400
    for bad in (-1, "abc", 1e12, None):
        r = client.put(f"/api/projects/{pid}/adjustments", headers=h, json={"kind": "qty_override", "target": "wh-sr2", "value": {"qty": bad}, "reason": "r"})
        assert r.status_code == 400, bad
    assert client.put(f"/api/projects/{pid}/adjustments", headers=h, json={"kind": "count", "target": "wh-sr2", "value": {"count": 2.5}, "reason": "r"}).status_code == 400
    assert client.put(f"/api/projects/{pid}/adjustments", headers=h, json={"kind": "fix_accepted", "target": "C-02"}).status_code == 400
    assert client.put(f"/api/projects/{pid}/adjustments", headers=h, json={"kind": "qty_override", "target": "nope", "value": {"qty": 1}, "reason": "r"}).status_code == 400

    r = client.put(f"/api/projects/{pid}/adjustments", headers=h, json={"kind": "fix_accepted", "target": "C-01"})
    assert r.status_code == 200
    assert round(base_total - r.json()["totals"]["total"], 2) > 0
    r = client.put(f"/api/projects/{pid}/adjustments", headers=h,
                   json={"kind": "manual_line", "value": {"en": "Excavation", "unit": "m³", "qty": 100, "rate": 8}, "reason": "Measured from KS-4"})
    assert r.status_code == 200
    manual_id = r.json()["target"]
    assert r.json()["totals"]["manual"] == 800.0
    # the saved state survives a fresh load, and the server total matches the shared calculation
    proj = client.get(f"/api/projects/{pid}", headers=h).json()
    assert {(a["kind"], a["target"]) for a in proj["adjustments"]} >= {("fix_accepted", "C-01"), ("manual_line", manual_id)}
    expect = estimate.compute(proj["data"], proj["adjustments"], proj["markups"])
    assert proj["totals"]["total"] == expect["total"]
    listed = next(p for p in client.get("/api/projects", headers=h).json()["projects"] if p["id"] == pid)
    assert listed["total_amount"] == expect["total"]

    # issue a version, then change the bill: the version stays as issued
    v = client.post(f"/api/projects/{pid}/versions", headers=h, json={"label": "Tender issue"}).json()
    assert v["number"] >= 1 and v["total"] == expect["total"]
    mk = client.put(f"/api/projects/{pid}/markups", headers=h, json={"markups": [{"label": "VAT", "rate": 0.18, "base": "works"}]})
    assert mk.status_code == 200 and mk.json()["markups"][0]["key"] == "vat"
    assert client.put(f"/api/projects/{pid}/markups", headers=h, json={"markups": [{"label": "Bad", "rate": 2}]}).status_code == 400
    frozen = client.get(f"/api/projects/{pid}/versions/{v['id']}", headers=h).json()
    assert frozen["snapshot"]["result"]["total"] == expect["total"]
    assert client.get(f"/api/projects/{pid}/estimate", headers=h).json()["total"] != expect["total"]
    assert client.put(f"/api/projects/{pid}/markups", headers=h, json={"markups": "default"}).json()["markups_custom"] is False

    # the client bill comparison sees the bill as it is: corrected quantities and manual lines
    eff = estimate.effective_dataset(proj["data"], proj["adjustments"])
    assert next(i for i in eff["items"] if i["id"] == "wh-sr2")["qty"] == 549.4
    boq = "Description,Unit,Qty\nExcavation,m3,100\n".encode()
    cmp = client.post(f"/api/projects/{pid}/compare", headers=h, files={"boq_file": ("b.csv", boq)}).json()
    line = cmp["lines"][0]
    assert line["matched_items"] == [manual_id] and line["generated_qty"] == 100.0 and line["status"] == "match"

    history = client.get(f"/api/projects/{pid}/adjustments/history", headers=h).json()["history"]
    assert history and history[0]["user"] == "elmir@stormtakeoff.com"
    assert client.delete(f"/api/projects/{pid}/adjustments?kind=manual_line&target={manual_id}", headers=h).json()["totals"]["manual"] == 0.0
    client.delete(f"/api/projects/{pid}/adjustments?kind=fix_accepted&target=C-01", headers=h)
    assert client.get(f"/api/projects/{pid}/estimate", headers=h).json()["total"] == base_total


# --------------------------------------------------------- uploads and the queue

def test_multi_file_upload_merges_only_within_a_building(client, pdf_factory):
    h = new_user(client, "multi@example.com")
    pdf = pdf_factory([ENGLISH_SPEC])
    same = _upload(client, h, pdf_factory, "Same building", files=[("S1.pdf", pdf), ("S2.pdf", pdf)],
                   meta=[{"building": "Warehouse", "discipline": "Services"}, {"building": "Warehouse", "discipline": "Services"}])
    split = _upload(client, h, pdf_factory, "Two buildings", files=[("S1.pdf", pdf), ("S2.pdf", pdf)],
                    meta=[{"building": "Warehouse"}, {"building": "Admin block"}])
    for body in (same, split):
        assert wait_job(client, h, body["job_id"])["status"] == "done"
    d_same = client.get(f"/api/projects/{same['project_id']}", headers=h).json()["data"]
    d_split = client.get(f"/api/projects/{split['project_id']}", headers=h).json()["data"]
    assert len(d_split["items"]) == 2 * len(d_same["items"])  # never merged across buildings
    assert {b["en"] for b in d_split["buildings"]} == {"Warehouse", "Admin block"}
    repeated = [i for i in d_same["items"] if any(s.get("role") == "repeat" for s in i["src"])]
    assert repeated and all({s["sheet"].split("-")[0] for s in i["src"]} == {"S1", "S2"} for i in repeated)
    ids = [i["id"] for i in d_split["items"]]
    assert len(ids) == len(set(ids)) and all(i.startswith(("S1-it-", "S2-it-")) for i in ids)
    assert len({c["id"] for c in d_split["checks"]}) == len(d_split["checks"])
    # counting each sheet separately is a count on the merged line
    it = repeated[0]
    r = client.put(f"/api/projects/{same['project_id']}/adjustments", headers=h,
                   json={"kind": "count", "target": it["id"], "value": {"count": 2}, "reason": "Counted each of 2 sheets separately"})
    assert r.status_code == 200


def test_adding_files_keeps_item_ids_and_edits(client, pdf_factory):
    h = new_user(client, "adder@example.com")
    body = _upload(client, h, pdf_factory, "Grows", files=[("KS.pdf", pdf_factory([CONSUMPTION]))])
    assert wait_job(client, h, body["job_id"])["status"] == "done"
    pid = body["project_id"]
    first = client.get(f"/api/projects/{pid}", headers=h).json()["data"]
    target = first["items"][0]["id"]
    client.put(f"/api/projects/{pid}/adjustments", headers=h, json={"kind": "qty_override", "target": target, "value": {"qty": 1}, "reason": "check"})
    client.post(f"/api/projects/{pid}/rates/manual", headers=h, json={"key": first["items"][0]["rate"], "rate": 123.45})
    r = client.post(f"/api/projects/{pid}/files", headers=h, data={"files_meta": json.dumps([{"building": "Grows"}])},
                    files=[("drawing_files", ("AR.pdf", pdf_factory([ENGLISH_SPEC]), "application/pdf"))])
    assert r.status_code == 200, r.text
    assert wait_job(client, h, r.json()["job_id"])["status"] == "done"
    after = client.get(f"/api/projects/{pid}", headers=h).json()
    ids = {i["id"] for i in after["data"]["items"]}
    assert {i["id"] for i in first["items"]} <= ids and len(ids) > len(first["items"])
    assert after["data"]["rates"][first["items"][0]["rate"]]["rate"] == 123.45  # edited rate kept
    line = next(l for l in client.get(f"/api/projects/{pid}/estimate", headers=h).json()["lines"] if target in l["itemIds"])
    assert line["adjusted"] == "override"
    assert len(after["documents_status"]) == 2


def test_duplicate_submit_returns_the_same_job(client, pdf_factory):
    h = new_user(client, "double@example.com")
    one = _upload(client, h, pdf_factory, "Once", key="upload-123")
    two = _upload(client, h, pdf_factory, "Once", key="upload-123")
    assert one["job_id"] == two["job_id"] and two.get("duplicate")
    wait_job(client, h, one["job_id"])
    assert sum(p["title"] == "Once" for p in client.get("/api/projects", headers=h).json()["projects"]) == 1


def test_delete_while_processing_cleans_up(client, pdf_factory):
    h = new_user(client, "deleter@example.com")
    big = pdf_factory([ENGLISH_SPEC] * 30)
    body = _upload(client, h, pdf_factory, "Gone", files=[("BIG.pdf", big)])
    pid = body["project_id"]
    assert client.delete(f"/api/projects/{pid}", headers=h).status_code == 200
    job = db.get_job(body["job_id"])
    import time
    end = time.time() + 60
    while job["status"] in ("queued", "running") and time.time() < end:
        time.sleep(0.2)
        job = db.get_job(body["job_id"])
    assert job["status"] in ("cancelled", "done")
    time.sleep(0.3)
    assert db.get_project_row(pid) is None
    assert not (db.UPLOADS_DIR / pid).exists()


def test_restart_marks_running_jobs_failed_and_retry_reads_again(client, pdf_factory):
    h = new_user(client, "restart@example.com")
    body = _upload(client, h, pdf_factory, "Interrupted")
    assert wait_job(client, h, body["job_id"])["status"] == "done"
    # simulate a restart in the middle of reading a second upload
    r = client.post(f"/api/projects/{body['project_id']}/files", headers=h,
                    files=[("drawing_files", ("B.pdf", pdf_factory([ENGLISH_SPEC]), "application/pdf"))])
    jid = r.json()["job_id"]
    wait_job(client, h, jid)
    db.update_job(jid, status="running")
    assert db.fail_interrupted_jobs() == 1
    j = client.get(f"/api/jobs/{jid}", headers=h).json()
    assert j["status"] == "failed" and "restarted" in j["error"]
    assert client.post(f"/api/jobs/{jid}/retry", headers=h).status_code == 200
    assert wait_job(client, h, jid)["status"] == "done"
    assert client.get(f"/api/projects/{body['project_id']}", headers=h).json()["status"] == "ready"


def test_unreadable_files_fail_cleanly(client, pdf_factory):
    import pymupdf
    h = new_user(client, "edge@example.com")
    blank = pymupdf.open()
    blank.new_page()
    body = _upload(client, h, pdf_factory, "Empty", files=[("BLANK.pdf", blank.tobytes())])
    job = wait_job(client, h, body["job_id"])
    assert job["status"] == "done"
    data = client.get(f"/api/projects/{body['project_id']}", headers=h).json()["data"]
    assert data["items"] == [] and any(g["en"] == "No quantities found" for g in data["gaps"])
    assert client.get(f"/api/projects/{body['project_id']}/estimate", headers=h).json()["total"] == 0.0
    # a password-protected PDF is refused at upload
    enc = pymupdf.open()
    enc.new_page()
    locked = enc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    r = client.post("/api/projects", headers=h, data={"title": "Locked"}, files=[("drawing_files", ("L.pdf", locked, "application/pdf"))])
    assert r.status_code == 400 and "password" in r.json()["detail"]
    # a rate file with no usable columns is refused before anything is queued
    r = client.post("/api/projects", headers=h, data={"title": "Bad rates"},
                    files=[("drawing_files", ("A.pdf", pdf_factory([ENGLISH_SPEC]), "application/pdf")), ("rates_file", ("r.csv", b"Foo,Bar\n1,2\n"))])
    assert r.status_code == 400
    assert "Bad rates" not in [p["title"] for p in client.get("/api/projects", headers=h).json()["projects"]]
