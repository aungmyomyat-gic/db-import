import base64
from pathlib import Path

from flask import Blueprint, request, jsonify, session
import pyodbc

from db_import.config import load_config
from db_import.db import _build_conn_str
from db_import.datacheck import _datacheck_table_columns, _datacheck_file_issues
from db_import.delimited import (
    is_csv_filename,
    csv_table_name,
    delimiter_for,
    parse_delimited,
    check_header,
    resolve_header,
    first_file_row,
    parse_column_list,
    comma_csv_to_tsv,
)
from db_import.routes.common import header_mode_arg, trim_trailing_spaces_arg, RouteError, _saved_config, _db_table_columns

bp = Blueprint("csv_tools", __name__)


@bp.route("/convert/comma-csv-to-tsv", methods=["POST"])
def convert_comma_csv_to_tsv():
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file selected."}), 400
    if not is_csv_filename(file.filename):
        return jsonify({"error": "Please choose a .csv file."}), 400
    table_name = csv_table_name(file.filename)
    if not table_name:
        return jsonify({"error": "CSV file name must start with the table name, e.g. MSHHKP.csv."}), 400
    file_columns = parse_column_list(request.form.get("file_columns", ""))
    if not file_columns:
        return jsonify({"error": "Enter the file-name columns, e.g. SHKTRM, SHKFL1, SHKFL2, SHKFL3."}), 400
    schema = request.form.get("schema", "").strip()
    try:
        column_names = _db_table_columns(_saved_config(), schema, table_name)
    except RouteError as e:
        return jsonify({"error": e.message}), e.status
    by_upper = {c.upper(): c for c in column_names}
    missing = [name for name in file_columns if name.upper() not in by_upper]
    if missing:
        return jsonify({"error": f"{schema}.{table_name} has no column {', '.join(missing)}."}), 400
    file_columns = [by_upper[name.upper()] for name in file_columns]   # the table's spelling
    try:
        tsv, report = comma_csv_to_tsv(file.read(), column_names, file_columns)
    except (ValueError, UnicodeError) as e:
        return jsonify({"error": f"Cannot convert file: {e}"}), 400
    error_csv = report.pop("error_csv")
    return jsonify({
        **report,
        # Every error line, for fixing by hand; "MSHHKP (errors).csv" still names the table.
        "error_csv_base64": base64.b64encode(error_csv).decode("ascii"),
        "error_csv_filename": f"{table_name} (errors).csv",
        "errors": report["errors"][:2000],
        "error_count": len(report["errors"]),
        "quoted_count": len(report["quoted_lines"]),
        "quoted_lines": report["quoted_lines"][:200],
        "filename": file.filename, "schema": schema, "table": table_name,
        "columns": len(column_names), "file_columns": list(file_columns),
        "tsv_filename": Path(file.filename).stem + ".tsv",
        "tsv_base64": base64.b64encode(tsv).decode("ascii"),
    })


@bp.route("/data/check", methods=["POST"])
def data_check():
    """Check every value of a CSV / TSV against its table's columns. Nothing is imported."""
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file selected."}), 400
    delimiter = delimiter_for(file.filename)
    if not delimiter:
        return jsonify({"error": "Please choose a .csv or .tsv file."}), 400
    fmt = "tsv" if delimiter == "\t" else "csv"
    table_name = csv_table_name(file.filename)
    if not table_name:
        return jsonify({"error": f"{fmt.upper()} file name must start with the table name, "
                                 f"e.g. MDNNOP.{fmt}."}), 400
    schema = request.form.get("schema", "").strip()
    if not schema:
        return jsonify({"error": "Schema is required."}), 400
    try:
        trim_trailing_spaces = trim_trailing_spaces_arg(request.form.get("text_spaces"))
    except RouteError as e:
        return jsonify({"error": e.message}), e.status
    cfg = load_config()
    if not cfg:
        return jsonify({"error": "No DB connection saved."}), 400
    conn_str, err = _build_conn_str(
        cfg["host"], cfg["port"], cfg["database"], cfg["username"], cfg["password"]
    )
    if err:
        return jsonify({"error": err}), 500
    try:
        conn = pyodbc.connect(conn_str, timeout=10)
        try:
            columns = _datacheck_table_columns(conn.cursor(), schema, table_name)
        finally:
            conn.close()
    except pyodbc.Error as e:
        return jsonify({"error": f"Could not read table columns: {e}"}), 400
    if not columns:
        return jsonify({"error": f"Table {schema}.{table_name} not found."}), 404
    raw = file.read()
    try:
        rows_checked, issues, header = _datacheck_file_issues(
            raw, columns, delimiter, trim_trailing_spaces=trim_trailing_spaces,
        )
        first_row = first_file_row(raw, delimiter)
    except Exception as e:
        return jsonify({"error": f"Cannot read file: {e}"}), 400
    return jsonify({
        "filename": file.filename, "format": fmt, "schema": schema, "table": table_name,
        # Same header check as the import; "partial" is shown as a warning.
        "header_check": check_header(first_row, [c["name"] for c in columns]),
        "columns": [{"name": c["name"], "type": c["label"]} for c in columns],
        "header": header is not None,
        "unknown_header_columns": [h for h in (header or [])
                                   if h and h.upper() not in {c["name"].upper() for c in columns}],
        "rows_checked": rows_checked,
        "bad_rows": len({i["row"] for i in issues if i["severity"] == "error"}),
        "error_count": sum(i["severity"] == "error" for i in issues),
        "warning_count": sum(i["severity"] == "warning" for i in issues),
        "issue_count": len(issues),
        "issues": issues[:2000],
    })


@bp.route("/csv/header-check", methods=["POST"])
def csv_header_check():
    """
    Fetch the table's columns in the chosen schema and compare the first row of
    the uploaded CSV / TSV. With the header decision (automatic or the user's
    choice) it also lists the rows that do not have the expected number of values.
    """
    tmp_path = session.get("tmp_path")
    table_name = session.get("csv_table")
    if session.get("file_kind") != "csv" or not tmp_path or not Path(tmp_path).exists():
        return jsonify({"error": "Session expired — please re-upload the file."}), 400
    payload = request.json or {}
    schema = str(payload.get("schema", "")).strip()
    try:
        header_mode = header_mode_arg(payload.get("header"))
        columns = _db_table_columns(_saved_config(), schema, table_name)
        rows = parse_delimited(Path(tmp_path).read_bytes(), session.get("delimiter", ","))
    except RouteError as e:
        return jsonify({"error": e.message}), e.status
    except ValueError as e:
        return jsonify({"error": f"Cannot read file: {e}"}), 400
    report = _header_check_report(schema, table_name, columns, rows)
    header = bool(rows) and resolve_header(report["check"], header_mode)
    data = rows[1:] if header else rows
    expected = len(rows[0][1]) if header else len(columns)
    mismatched = [{"line": line, "cells": len(cells), "first": cells[0] if cells else ""}
                  for line, cells in data if len(cells) != expected]
    return jsonify({
        **report,
        "format": "tsv" if session.get("delimiter") == "\t" else "csv",
        "header_mode": header_mode, "header": header,
        "records": len(data), "expected": expected,
        "mismatched_count": len(mismatched), "mismatched": mismatched[:200],
    })


def _header_check_report(schema, table_name, columns, rows):
    """Header check plus the counts the preview shows; rows = parse_delimited() output."""
    first = rows[0][1] if rows else []
    check = check_header(first, columns)
    return {
        "schema": schema, "table": table_name, "table_columns": len(columns),
        "file_values": max((len(cells) for _, cells in rows), default=0),
        "rows": len(rows), "check": check,
    }
