import threading
import time
import tempfile
from datetime import datetime

IMPORT_JOB_TTL_SECONDS = 3600
IMPORT_JOBS = {}
IMPORT_JOBS_LOCK = threading.Lock()
# Export files live only for this process and follow the import-job expiry.
SQL_EXPORT_DIR = tempfile.TemporaryDirectory(prefix="db-import-sql-")


def _publish_sql(job_id, sql_path, table_name):
    """Attach a written SQL file to its job for download; False if the job is gone."""
    if not sql_path.is_file():
        return False
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job:
            return False
        job["sql_path"] = str(sql_path)
        job["sql_filename"] = f"{table_name}_{datetime.now():%Y%m%d_%H%M%S}.sql"
        return True


def _new_import_job(job_id, table_names):
    now = time.time()
    return {
        "id": job_id,
        "state": "queued",
        "total": len(table_names),
        "completed": 0,
        "results": [
            {"name": name, "status": "queued", "message": "Waiting", "errors": [],
             "progress": {"done": 0, "total": 0}}
            for name in table_names
        ],
        "error": None,
        "created_at": now,
        "updated_at": now,
    }


def _job_snapshot(job):
    snapshot = {
        "job_id": job["id"],
        "state": job["state"],
        "total": job["total"],
        "completed": job["completed"],
        "results": [dict(result) for result in job["results"]],
        "error": job.get("error"),
    }
    if job["state"] == "done" and job.get("sql_path"):
        snapshot["sql_download_url"] = f"/import/sql/{job['id']}"
        snapshot["sql_filename"] = job["sql_filename"]
    return snapshot


def _replace_job_queue(job_id, table_names):
    now = time.time()
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job:
            return
        job["total"] = len(table_names)
        job["completed"] = 0
        job["results"] = [
            {"name": name, "status": "queued", "message": "Waiting", "errors": [],
             "progress": {"done": 0, "total": 0}}
            for name in table_names
        ]
        job["updated_at"] = now


def _set_job_state(job_id, state, error=None):
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job:
            return
        job["state"] = state
        job["error"] = error
        job["updated_at"] = time.time()


def _mark_job_table(job_id, table_name, status, message, errors=None, schema=None, stats=None):
    """stats: optional extra result fields, e.g. {"records": 120, "elapsed_ms": 845}."""
    final_statuses = {"ok", "warn", "skip", "failed"}
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job:
            return
        existing = next((r for r in job["results"] if r["name"] == table_name), None)
        if existing is None:
            existing = {"name": table_name, "status": "queued", "message": "Waiting", "errors": [],
                        "progress": {"done": 0, "total": 0}}
            job["results"].append(existing)
            job["total"] = max(job["total"], len(job["results"]))

        was_final = existing["status"] in final_statuses
        existing.update({
            "status": status,
            "message": message,
            "errors": errors or [],
        })
        if schema:
            existing["schema"] = schema
        if stats:
            existing.update(stats)
        if status in final_statuses and not was_final:
            job["completed"] += 1
        job["updated_at"] = time.time()


def _mark_job_progress(job_id, table_name, done, total):
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job:
            return
        existing = next((r for r in job["results"] if r["name"] == table_name), None)
        if existing is None:
            return
        existing["progress"] = {"done": done, "total": total}
        job["updated_at"] = time.time()


def _finish_import_job(job_id):
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job:
            return
        if job["state"] != "failed":
            job["state"] = "done"
        job["updated_at"] = time.time()


def _fail_import_job(job_id, message):
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job:
            return
        final_statuses = {"ok", "warn", "skip", "failed"}
        for result in job["results"]:
            if result["status"] not in final_statuses:
                result["status"] = "failed"
                result["message"] = message
                result["errors"] = []
                job["completed"] += 1
        job["state"] = "failed"
        job["error"] = message
        job["updated_at"] = time.time()
