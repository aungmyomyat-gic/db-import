import time
from pathlib import Path

import openpyxl
import pyodbc

from db_import.db import _build_conn_str
from db_import.datacheck import _datacheck_log
from db_import.excel_reader import scan_tables, extract_table
from db_import.delimited import read_csv_rows
from db_import.sql_export import _write_import_sql
from db_import.import_jobs import (
    SQL_EXPORT_DIR,
    _publish_sql,
    _replace_job_queue,
    _set_job_state,
    _mark_job_table,
    _mark_job_progress,
    _finish_import_job,
    _fail_import_job,
)
from db_import.importer import SkipTable, _prepare_import, _import_one


def _run_sql_generate_job(job_id, cfg, tmp_path, table_name, schema, delimiter, header_mode="auto",
                          *, trim_trailing_spaces=True):
    conn = None
    sql_path = Path(SQL_EXPORT_DIR.name) / f"{job_id}.sql"
    try:
        _set_job_state(job_id, "running")
        conn_str, err = _build_conn_str(
            cfg["host"], cfg["port"], cfg["database"], cfg["username"], cfg["password"]
        )
        if err:
            _fail_import_job(job_id, err)
            return
        conn = pyodbc.connect(conn_str, timeout=10)
        _mark_job_table(job_id, table_name, "running", "Generating SQL", schema=schema)
        try:
            rows, _ = read_csv_rows(tmp_path, delimiter)
            prepared = _prepare_import(
                conn.cursor(), table_name, None, rows, schema, header_mode,
                trim_trailing_spaces=trim_trailing_spaces,
            )
            progress_cb = lambda done, total: _mark_job_progress(job_id, table_name, done, total)
            _write_import_sql(sql_path, schema, table_name, prepared["plan"], prepared["rows"],
                              prepared["db_cols"], progress_cb)
            result = {"status": "ok", "errors": [],
                      "message": f"SQL generated for {len(prepared['rows'])} rows" + prepared["message_suffix"]}
        except SkipTable as e:
            result = {"status": "skip", "message": str(e), "errors": []}
        except Exception as e:
            result = {"status": "failed", "message": f"Failed: {e}", "errors": []}
        if result["status"] != "ok" or not _publish_sql(job_id, sql_path, table_name):
            sql_path.unlink(missing_ok=True)
        _mark_job_table(job_id, table_name, result["status"], result["message"],
                        result["errors"], schema=schema)
        _finish_import_job(job_id)
    except Exception as e:
        sql_path.unlink(missing_ok=True)
        _fail_import_job(job_id, f"SQL generation failed: {e}")
    finally:
        Path(tmp_path).unlink(missing_ok=True)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _run_import_job(job_id, cfg, tmp_path, sheet_name, selected_names, preferred_schema,
                    table_schemas=None, csv_table=None, delimiter=",", header_mode="auto",
                    *, trim_trailing_spaces=True):
    table_schemas = table_schemas or {}
    conn = None
    wb = None
    try:
        _set_job_state(job_id, "running")
        conn_str, err = _build_conn_str(
            cfg["host"], cfg["port"], cfg["database"], cfg["username"], cfg["password"]
        )
        if err:
            _fail_import_job(job_id, err)
            return
        conn = pyodbc.connect(conn_str, timeout=10)

        if csv_table:
            _run_csv_import(job_id, conn, tmp_path, csv_table, selected_names,
                            table_schemas.get(csv_table) or preferred_schema, delimiter, header_mode,
                            trim_trailing_spaces=trim_trailing_spaces)
            _finish_import_job(job_id)
            return

        wb = openpyxl.load_workbook(tmp_path, data_only=True, read_only=True)
        if sheet_name not in wb.sheetnames:
            _fail_import_job(job_id, f"Sheet '{sheet_name}' not found.")
            return

        ws = wb[sheet_name]
        metas = scan_tables(ws)
        if selected_names is None:
            selected_names = [meta["name"] for meta in metas]
            _replace_job_queue(job_id, selected_names)

        selected_set = set(selected_names)
        pending = set(selected_names)
        for meta in metas:
            table_name = meta["name"]
            if table_name not in selected_set:
                continue
            pending.discard(table_name)
            schema = table_schemas.get(table_name) or preferred_schema
            _mark_job_table(job_id, table_name, "running", "Importing", schema=schema)
            try:
                headers, rows = extract_table(ws, meta)
                if not headers:
                    result = {"name": table_name, "status": "skip", "message": "Header row empty", "errors": []}
                else:
                    progress_cb = lambda done, total, tn=table_name: _mark_job_progress(job_id, tn, done, total)
                    result = _import_one(conn, table_name, headers, rows, schema, progress_cb)
            except Exception as e:
                try:
                    conn.rollback()
                except Exception:
                    pass
                result = {"name": table_name, "status": "failed", "message": f"Failed: {e}", "errors": []}
            _mark_job_table(
                job_id,
                table_name,
                result.get("status", "failed"),
                result.get("message", ""),
                result.get("errors", []),
                schema=schema,
            )

        for table_name in pending:
            _mark_job_table(job_id, table_name, "skip", "Table not found in sheet", [])
        _finish_import_job(job_id)
    except Exception as e:
        _fail_import_job(job_id, f"Import failed: {e}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass


def _run_csv_import(job_id, conn, tmp_path, table_name, selected_names, schema, delimiter=",",
                    header_mode="auto", *, trim_trailing_spaces=True):
    if selected_names is None:
        _replace_job_queue(job_id, [table_name])
    elif table_name not in selected_names:
        for name in selected_names:
            _mark_job_table(job_id, name, "skip", "Table not found in file", [])
        return
    _mark_job_table(job_id, table_name, "running", "Importing", schema=schema)
    sql_path = Path(SQL_EXPORT_DIR.name) / f"{job_id}.sql"
    try:   # also logs the data check to the container log
        _datacheck_log(conn, tmp_path, schema, table_name, delimiter,
                       trim_trailing_spaces=trim_trailing_spaces)
    except Exception as e:
        print(f"[DATA CHECK] failed: {e}", flush=True)
    started = time.perf_counter()   # times reading the file + writing it to the table
    try:
        rows, _ = read_csv_rows(tmp_path, delimiter)
        progress_cb = lambda done, total: _mark_job_progress(job_id, table_name, done, total)
        result = _import_one(conn, table_name, None, rows, schema, progress_cb,
                             sql_export_path=sql_path, header_mode=header_mode,
                             trim_trailing_spaces=trim_trailing_spaces)
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        result = {"name": table_name, "status": "failed", "message": f"Failed: {e}", "errors": []}
    stats = {"elapsed_ms": round((time.perf_counter() - started) * 1000)}
    if "records" in result:
        stats["records"] = result["records"]
    if result.get("status") != "ok" or not _publish_sql(job_id, sql_path, table_name):
        sql_path.unlink(missing_ok=True)
    _mark_job_table(job_id, table_name, result.get("status", "failed"), result.get("message", ""),
                    result.get("errors", []), schema=schema, stats=stats)
