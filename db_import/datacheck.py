import csv
import io
import re
from pathlib import Path

from db_import.values import STRING_TYPES, _csv_value
from db_import.text import normalize_cell
from db_import.delimited import CSV_ENCODINGS, csv_has_header


# ── Data check against table columns ─────────────────────────────────────────
# Compares each value of a CSV / TSV with the column it will be imported into
# (matched by name with a header row, otherwise by position, like the import)
# using the column types, lengths and precision from INFORMATION_SCHEMA. Used
# by the "Data Check" tab, and printed to the container log on every CSV / TSV
# import.
_DATACHECK_INT_RANGES = {
    "tinyint": (0, 255),
    "smallint": (-2**15, 2**15 - 1),
    "int": (-2**31, 2**31 - 1),
    "bigint": (-2**63, 2**63 - 1),
}
_DATACHECK_INT_RE = re.compile(r"[+-]?[0-9]+")
_DATACHECK_DECIMAL_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
_DATACHECK_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _datacheck_table_columns(cursor, schema, table_name):
    cursor.execute(
        "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, "
        "NUMERIC_SCALE, IS_NULLABLE FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? ORDER BY ORDINAL_POSITION",
        schema, table_name,
    )
    columns = []
    for name, dtype, max_len, precision, scale, nullable in cursor.fetchall():
        dtype = (dtype or "").lower()
        if dtype in ("decimal", "numeric"):
            label = f"{dtype}({precision},{scale})"
        elif dtype in STRING_TYPES and dtype not in ("text", "ntext"):
            label = f"{dtype}({'max' if max_len == -1 else max_len})"
        else:
            label = dtype
        columns.append({"name": name, "type": dtype, "label": label,
                        "max_len": max_len, "precision": precision, "scale": scale,
                        "nullable": nullable == "YES"})
    return columns


def _datacheck_value_problem(value, col, *, trim_trailing_spaces=True):
    """Return (severity, reason) when value does not fit col, else None."""
    dtype = col["type"]
    value = _csv_value(value, dtype, trim_trailing_spaces=trim_trailing_spaces)
    if value is None:
        return None   # blank -> NULL, or the type default for NOT NULL columns
    if dtype in _DATACHECK_INT_RANGES:
        if not _DATACHECK_INT_RE.fullmatch(value):
            return "error", "Not an integer"
        low, high = _DATACHECK_INT_RANGES[dtype]
        if not low <= int(value) <= high:
            return "error", f"Out of range for {dtype} ({low} to {high})"
    elif dtype == "bit":
        if value.lower() not in ("0", "1", "true", "false"):
            return "error", "Not 0/1/true/false"
    elif dtype in ("decimal", "numeric"):
        if not _DATACHECK_DECIMAL_RE.fullmatch(value):
            return "error", "Not a number"
        whole, _, frac = value.lstrip("+-").partition(".")
        whole = whole.lstrip("0")
        precision, scale = col["precision"] or 18, col["scale"] or 0
        if len(whole) > precision - scale:
            return "error", (f"Too many digits: {len(whole)} before the decimal point, "
                             f"{col['label']} allows {precision - scale}")
        if len(frac.rstrip("0")) > scale:
            return "warning", f"{len(frac.rstrip('0'))} decimals, {col['label']} keeps {scale} (rounded)"
    elif dtype in ("money", "smallmoney", "float", "real"):
        if not _DATACHECK_FLOAT_RE.fullmatch(value):
            return "error", "Not a number"
    elif dtype in ("char", "varchar", "nchar", "nvarchar") and col["max_len"] not in (None, -1):
        if dtype in ("nchar", "nvarchar"):
            size, unit = len(value.encode("utf-16-le")) // 2, "characters"
        else:
            size, unit = len(value.encode("cp932", errors="replace")), "bytes (Shift-JIS)"
        if size > col["max_len"]:
            return "error", f"Too long: {size} {unit}, {col['label']} allows {col['max_len']}"
    return None


def _datacheck_file_issues(raw, columns, delimiter=",", *, trim_trailing_spaces=True):
    """Return (rows_checked, issues, header) for CSV / TSV bytes checked against table columns."""
    for encoding in CSV_ENCODINGS:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("File is not UTF-8 or Shift-JIS text")
    issues = []
    rows_checked = 0
    header = None   # set when the first row is a header: columns are matched by name
    by_name = {c["name"].upper(): c for c in columns}
    positional = columns
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    for row in reader:
        if not any(cell.strip() for cell in row):
            continue   # the import skips blank lines too
        if header is None and rows_checked == 0 and csv_has_header(row, list(by_name)):
            header = [normalize_cell(cell) for cell in row]
            positional = [by_name.get(h.upper()) for h in header]
            continue
        rows_checked += 1
        base = {"row": rows_checked, "line": reader.line_num,
                "record_id": row[0] if row else "", "full_row": row}
        expected = len(header) if header else len(columns)
        if len(row) != expected:
            more = len(row) > expected
            what = "header has" if header else "table has"
            issues.append({**base, "column": None, "type": None, "position": None, "value": None,
                           "severity": "warning",
                           "reason": f"{len(row)} columns, {what} {expected}"
                                     + (" (extra columns are skipped)" if more
                                        else " (missing columns become NULL/default)")})
        for index, (value, col) in enumerate(zip(row, positional)):
            if col is None:
                continue   # header column that is not in the table: the import skips it
            problem = _datacheck_value_problem(value, col, trim_trailing_spaces=trim_trailing_spaces)
            if problem:
                issues.append({**base, "column": col["name"], "type": col["label"],
                               "position": index + 1, "value": value,
                               "severity": problem[0], "reason": problem[1]})
    return rows_checked, issues, header


def _datacheck_log(conn, path, schema, table_name, delimiter=",", *, trim_trailing_spaces=True):
    columns = _datacheck_table_columns(conn.cursor(), schema, table_name)
    if not columns:
        return
    _, issues, _ = _datacheck_file_issues(
        Path(path).read_bytes(), columns, delimiter, trim_trailing_spaces=trim_trailing_spaces,
    )
    print(f"[DATA CHECK] {schema}.{table_name}: {len(issues)} problems", flush=True)
    for i in issues:
        if i["column"] is None:
            print(f"Row {i['row']} (line {i['line']}): {i['reason']}", flush=True)
            continue
        print(f"{i['severity'].upper()} ROW: {i['row']}\n"
              f"LINE: {i['line']}\n"
              f"Record ID: {i['record_id']}\n"
              f"Column: {i['column']} {i['type']}\n"
              f"Column position: {i['position']}\n"
              f"Invalid value: {i['value']!r}\n"
              f"Problem: {i['reason']}\n"
              f"Full row: {i['full_row']}\n" + "-" * 60, flush=True)
    print(f"[DATA CHECK] {schema}.{table_name}: done", flush=True)
