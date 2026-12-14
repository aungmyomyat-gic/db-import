import tempfile
import uuid
from pathlib import Path

from flask import Blueprint, request, jsonify, session

from db_import.delimited import (
    csv_table_name,
    delimiter_for,
    read_csv_rows,
    _csv_preview,
)

bp = Blueprint("files", __name__)


@bp.route("/upload", methods=["POST"])
def upload():
    """Save a CSV/TSV upload and return table metadata."""
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file selected."}), 400

    delimiter = delimiter_for(file.filename)
    if delimiter is None:
        return jsonify({"error": "Please choose a .csv or .tsv file."}), 400
    fmt = "tsv" if delimiter == "\t" else "csv"
    table_name = csv_table_name(file.filename)
    if not table_name:
        return jsonify({"error": f"{fmt.upper()} file name must start with the table name, "
                                 f"e.g. MDNNOP.{fmt}."}), 400

    tmp = Path(tempfile.gettempdir()) / f"{uuid.uuid4()}.{fmt}"
    file.save(tmp)

    try:
        read_csv_rows(tmp, delimiter)
        sheets = [table_name]   # a CSV / TSV is one "sheet" holding one table
    except Exception as e:
        tmp.unlink(missing_ok=True)
        return jsonify({"error": f"Cannot open file: {e}"}), 400

    # Clean up previous temp file
    old = session.get("tmp_path")
    if old:
        Path(old).unlink(missing_ok=True)

    session["tmp_path"] = str(tmp)
    session["orig_filename"] = file.filename
    session["file_kind"] = "csv"   # "csv" = any delimited file (.csv / .tsv)
    session["delimiter"] = delimiter or ","
    session["csv_table"] = table_name
    return jsonify({
        "sheets": sheets,
        "kind": session["file_kind"],
        "format": fmt,
        "table": table_name,
    })


@bp.route("/scan", methods=["POST"])
def scan():
    """Scan a sheet and return table preview."""
    payload = request.json or {}
    sheet_name = payload.get("sheet", "").strip()
    tmp_path = session.get("tmp_path")

    if not tmp_path or not Path(tmp_path).exists():
        return jsonify({"error": "Session expired — please re-upload the file."}), 400
    if session.get("file_kind") != "csv":
        return jsonify({"error": "Session expired — please re-upload the file."}), 400
    if not sheet_name:
        return jsonify({"error": "Sheet name is required."}), 400

    try:
        rows, width = read_csv_rows(tmp_path, session.get("delimiter", ","))
    except Exception as e:
        return jsonify({"error": f"Cannot open file: {e}"}), 400

    session["sheet_name"] = sheet_name
    table_name = session.get("csv_table")
    # The header is checked against the chosen schema's table by /csv/header-check.
    return jsonify({"tables": [_csv_preview(table_name, rows, width, None)], "kind": "csv",
                    "format": "tsv" if session.get("delimiter") == "\t" else "csv"})
