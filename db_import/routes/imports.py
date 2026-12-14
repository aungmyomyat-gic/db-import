import threading
import time
import tempfile
import uuid
from pathlib import Path

from flask import Blueprint, request, jsonify, session, send_file, current_app

from db_import.config import load_config
from db_import.db import _build_conn_str
from db_import.delimited import (
    is_csv_filename,
    csv_table_name,
    is_tsv_filename,
    parse_delimited,
)
from db_import.import_jobs import (
    IMPORT_JOB_TTL_SECONDS,
    IMPORT_JOBS,
    IMPORT_JOBS_LOCK,
    _new_import_job,
    _job_snapshot,
)
from db_import.routes.common import header_mode_arg, trim_trailing_spaces_arg, RouteError, _saved_config
from db_import.import_runner import _run_sql_generate_job, _run_import_job

bp = Blueprint("imports", __name__)


@bp.route("/import", methods=["POST"])
def do_import():
    """Start a background import job and return its initial status."""
    cfg = load_config()
    if not cfg:
        return jsonify({"error": "No DB connection saved. Please set it up first."}), 400

    tmp_path   = session.get("tmp_path")
    payload = request.json or {}

    # Only import the tables the user ticked (None = all, for backward compat).
    selected = payload.get("tables")
    selected_names = None
    if selected is not None:
        selected_names = [str(name) for name in selected if str(name).strip()]
    if selected_names is not None and not selected_names:
        return jsonify({"error": "No tables selected."}), 400

    if not tmp_path or not Path(tmp_path).exists():
        return jsonify({"error": "Session expired — please re-upload the file."}), 400
    if session.get("file_kind") != "csv":
        return jsonify({"error": "Session expired — please re-upload the file."}), 400

    conn_str, err = _build_conn_str(
        cfg["host"], cfg["port"], cfg["database"], cfg["username"], cfg["password"]
    )
    if err:
        return jsonify({"error": err}), 500

    # Each table can target its own schema (per-row dropdown in the UI);
    # anything not listed falls back to saved config, then default.
    preferred_schema = str(payload.get("schema", "")).strip() \
        or cfg.get("schema") or "lvapdbf"
    raw_schemas = payload.get("schemas")
    table_schemas = {}
    if isinstance(raw_schemas, dict):
        table_schemas = {str(name): str(schema).strip()
                         for name, schema in raw_schemas.items() if str(schema).strip()}
    try:
        header_mode = header_mode_arg(payload.get("header"))   # CSV only
        trim_trailing_spaces = trim_trailing_spaces_arg(payload.get("text_spaces"))
    except RouteError as e:
        return jsonify({"error": e.message}), e.status

    _cleanup_import_jobs()
    job_id = uuid.uuid4().hex
    job = _new_import_job(job_id, selected_names or [])
    job["owner"] = session.setdefault("import_owner", uuid.uuid4().hex)
    with IMPORT_JOBS_LOCK:
        IMPORT_JOBS[job_id] = job
        snapshot = _job_snapshot(job)

    worker = threading.Thread(
        target=_run_import_job,
        args=(job_id, cfg, str(tmp_path), selected_names, preferred_schema, table_schemas,
              session.get("csv_table"),
              session.get("delimiter", ","), header_mode),
        kwargs={"trim_trailing_spaces": trim_trailing_spaces},
        daemon=True,
    )
    worker.start()
    return jsonify(snapshot), 202


@bp.route("/import/status/<job_id>", methods=["GET"])
def import_status(job_id):
    _cleanup_import_jobs()
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job or not job.get("owner") or job["owner"] != session.get("import_owner"):
            return jsonify({"error": "Import job not found."}), 404
        return jsonify(_job_snapshot(job))


@bp.route("/import/sql/<job_id>", methods=["GET"])
def download_import_sql(job_id):
    _cleanup_import_jobs()
    with IMPORT_JOBS_LOCK:
        job = IMPORT_JOBS.get(job_id)
        if not job or not job.get("owner") or job["owner"] != session.get("import_owner"):
            return jsonify({"error": "Import job not found."}), 404
        if job["state"] != "done" or not job.get("sql_path"):
            return jsonify({"error": "SQL is available only after the file is processed successfully."}), 409
        if not Path(job["sql_path"]).is_file():
            return jsonify({"error": "SQL download expired. Please process the file again."}), 404
        return send_file(job["sql_path"], as_attachment=True, download_name=job["sql_filename"],
                         mimetype="application/sql", conditional=False, max_age=0)


# ── SQL Generate ──────────────────────────────────────────────────────────────
# Turns a CSV/TSV into a SQL file (DELETE + INSERTs), with optional trailing
# space trimming. Poll /import/status/<job_id> and download from /import/sql/<job_id>.

@bp.route("/sql/generate", methods=["POST"])
def sql_generate():
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file selected."}), 400
    if is_csv_filename(file.filename):
        delimiter, suffix = ",", ".csv"
    elif is_tsv_filename(file.filename):
        delimiter, suffix = "\t", ".tsv"
    else:
        return jsonify({"error": "Please choose a .csv or .tsv file."}), 400
    table_name = csv_table_name(file.filename)
    if not table_name:
        return jsonify({"error": "File name must start with the table name, e.g. MDNNOP.csv."}), 400
    schema = request.form.get("schema", "").strip()
    try:
        header_mode = header_mode_arg(request.form.get("header"))
        trim_trailing_spaces = trim_trailing_spaces_arg(request.form.get("text_spaces"))
        cfg = _saved_config()
        if not schema:
            raise RouteError("Schema is required.")
    except RouteError as e:
        return jsonify({"error": e.message}), e.status

    tmp = Path(tempfile.gettempdir()) / f"{uuid.uuid4()}{suffix}"
    file.save(tmp)
    try:
        parse_delimited(tmp.read_bytes(), delimiter)
    except ValueError as e:
        tmp.unlink(missing_ok=True)
        return jsonify({"error": f"Cannot read file: {e}"}), 400

    _cleanup_import_jobs()
    job_id = uuid.uuid4().hex
    job = _new_import_job(job_id, [table_name])
    job["owner"] = session.setdefault("import_owner", uuid.uuid4().hex)
    with IMPORT_JOBS_LOCK:
        IMPORT_JOBS[job_id] = job
        snapshot = _job_snapshot(job)
    threading.Thread(target=_run_sql_generate_job,
                     args=(job_id, cfg, str(tmp), table_name, schema, delimiter, header_mode),
                     kwargs={"trim_trailing_spaces": trim_trailing_spaces},
                     daemon=True).start()
    return jsonify(snapshot), 202


def _cleanup_import_jobs():
    cutoff = time.time() - IMPORT_JOB_TTL_SECONDS
    with IMPORT_JOBS_LOCK:
        for job_id, job in list(IMPORT_JOBS.items()):
            if job["state"] in {"done", "failed"} and job["updated_at"] < cutoff:
                if job.get("sql_path"):
                    try:
                        Path(job["sql_path"]).unlink(missing_ok=True)
                    except OSError:
                        current_app.logger.warning("Could not remove an expired SQL export.")
                del IMPORT_JOBS[job_id]
