"""Background reading of uploaded drawing sets.

An upload is saved to DATA_DIR/uploads/<project>/ and queued as a job; worker threads
(MAX_CONCURRENT_TAKEOFFS of them) read the PDFs one page at a time, report progress, then
assemble the project dataset. Originals are kept so a failed job can be retried and a
project can be re-read later. Deleting the project cancels its job at the next page.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from typing import Any, Dict, List

import db
import estimate
import takeoff_engine
from boq_comparator import compare_boqs
from rates_parser import merge_rates

log = logging.getLogger("nobel.jobs")

WORKERS = max(1, int(os.getenv("MAX_CONCURRENT_TAKEOFFS", "1")))
_wake = threading.Event()
_started: List[threading.Thread] = []
_start_lock = threading.Lock()


class Cancelled(Exception):
    pass


def wake() -> None:
    _wake.set()


def start_workers() -> None:
    with _start_lock:
        if _started:
            return
        for n in range(WORKERS):
            t = threading.Thread(target=_loop, name=f"takeoff-worker-{n + 1}", daemon=True)
            t.start()
            _started.append(t)


def _loop() -> None:
    while True:
        try:
            job = db.claim_next_job()
        except Exception:
            log.exception("Could not read the job queue")
            job = None
        if not job:
            _wake.wait(2.0)
            _wake.clear()
            continue
        try:
            run_job(job)
        except Exception:
            log.exception("Job %s failed", job["id"])
            db.update_job(job["id"], status="failed", finished_at=db._now(),
                          error="The drawings could not be processed. The error has been logged.")
            if _still_processing(job["project_id"]):
                db.set_project_status(job["project_id"], "failed", "The drawings could not be processed.")


def _still_processing(project_id: str) -> bool:
    row = db.get_project_row(project_id)
    return bool(row and row["status"] == "processing")


def _cleanup_deleted(project_id: str, asset_dir: str | None) -> None:
    if asset_dir:
        shutil.rmtree(takeoff_engine.SHEETS_DIR / asset_dir, ignore_errors=True)
    shutil.rmtree(db.UPLOADS_DIR / project_id, ignore_errors=True)


def run_job(job: Dict[str, Any]) -> None:
    jid, pid = job["id"], job["project_id"]
    params = job.get("params") or {}
    started = time.time()
    project = db.get_project_row(pid)
    if not project:
        db.update_job(jid, status="cancelled", finished_at=db._now())
        return
    asset_dir = project["asset_dir"]
    warnings: List[str] = []
    done_before = 0
    files_read = 0
    pages_read = 0

    for doc_id in params.get("document_ids", []):
        doc = db.get_document(doc_id)
        if not doc:
            continue
        if doc["status"] == "done":
            done_before += doc["pages"]
            continue
        db.update_document(doc_id, status="running", error=None)
        db.update_job(jid, current_file=doc["file"], done_pages=done_before)
        last = [0.0]

        def progress(done: int, total: int, _base=done_before) -> None:
            if db.job_cancelled(jid):
                raise Cancelled()
            now = time.time()
            if now - last[0] >= 0.5 or done == total:
                last[0] = now
                db.update_job(jid, done_pages=_base + done)

        try:
            res = takeoff_engine.read_document(doc["path"], doc["file"], doc["code"], doc["building_id"], asset_dir,
                                               progress, doc["discipline"])
        except Cancelled:
            db.update_job(jid, status="cancelled", finished_at=db._now())
            if not db.get_project_row(pid):
                _cleanup_deleted(pid, asset_dir)
            return
        except Exception:
            log.exception("Reading %s failed", doc["file"])
            msg = "This file could not be read. It may be damaged, or not a drawing PDF."
            db.update_document(doc_id, status="failed", error=msg)
            warnings.append(f"{doc['file']}: {msg}")
            done_before += doc["pages"]
            continue
        res["document"]["building_label"] = doc["building_label"]
        db.update_document(doc_id, status="done", pages=len(res["sheets"]), result_json=json.dumps(res, ensure_ascii=False))
        done_before += doc["pages"]
        files_read += 1
        pages_read += len(res["sheets"])
        if res.get("image_only_sheets"):
            warnings.append(f"{doc['file']}: {res['image_only_sheets']} sheet(s) are images only and need measuring by hand.")

    if db.job_cancelled(jid):
        db.update_job(jid, status="cancelled", finished_at=db._now())
        if not db.get_project_row(pid):
            _cleanup_deleted(pid, asset_dir)
        return

    project = db.get_project_row(pid)
    if not project:
        _cleanup_deleted(pid, asset_dir)
        db.update_job(jid, status="cancelled", finished_at=db._now())
        return

    results = db.document_results(pid)
    if not results:
        msg = "None of the files could be read. Check that they are drawing PDFs and upload them again."
        db.set_project_status(pid, "failed", msg)
        db.update_job(jid, status="failed", error=msg, finished_at=db._now(), warnings=warnings)
        db.record_event(job["user_id"], "takeoff_failed", pid, {"files": len(params.get("document_ids", []))})
        return

    old = None
    if project["status"] == "ready":
        try:
            old = json.loads(project["data_json"])
        except json.JSONDecodeError:
            old = None
    base_rates = old.get("rates") if old else None
    meta = {"title": project["title"], "client": project["client"], "designer": project["designer"],
            "place": project["place"], "issued": project["issued"]}
    data = takeoff_engine.assemble_project(meta, results, db.project_buildings(pid), base_rates)

    rates_report = None
    if params.get("rate_rows"):
        merged, merge_report = merge_rates(data["rates"], params["rate_rows"], source_name=params.get("rates_name") or "Uploaded rates")
        data["rates"] = merged
        rates_report = {**(params.get("rates_report") or {}), **merge_report}
        if not merge_report["updated"] and not merge_report["added"]:
            warnings.append("The rate file was read, but no rate in it matched or added anything.")

    if not db.set_project_status(pid, "ready", None, data):
        _cleanup_deleted(pid, asset_dir)
        db.update_job(jid, status="cancelled", finished_at=db._now())
        return

    comparison = None
    if params.get("boq_lines"):
        adj, _ = db.estimate_inputs(pid)
        cmp_data = compare_boqs(params["boq_lines"], estimate.effective_dataset(data, adj))
        cmp_data["report"] = params.get("boq_report") or {}
        db.save_boq_comparison(job["user_id"], pid, params.get("boq_name") or "client-bill", cmp_data)
        comparison = cmp_data["summary"]

    total = sum(r["document"]["pages"] for r in results)
    db.update_job(jid, status="done", done_pages=max(done_before, total), finished_at=db._now(), current_file=None,
                  warnings=warnings, error=None)
    db.update_job(jid, params_json=json.dumps({**params, "result": {
        "items_count": len(data["items"]), "sheets_count": len(data["sheets"]), "checks_count": len(data["checks"]),
        "rates_report": rates_report, "comparison": comparison}}, ensure_ascii=False))
    kind = "files_added" if params.get("adding") else "project_created"
    db.record_event(job["user_id"], kind, pid, {"files": files_read, "pages": pages_read, "items": len(data["items"]),
                                                "seconds": round(time.time() - started, 1)})
