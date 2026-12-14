import csv
import io
import re
from pathlib import Path

from db_import.text import normalize_cell


# ── CSV helpers ───────────────────────────────────────────────────────────────
# A CSV upload holds ONE table: the table name comes from the file name
# (MDNNOP.csv, "MDNNOP (1).csv" -> MDNNOP). If the first row holds the table's
# column names it is a header row and columns are matched by name; otherwise
# every row is data and columns are matched to the DB table's columns by position.

CSV_TABLE_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]*")
CSV_ENCODINGS = ("utf-8-sig", "cp932")   # UTF-8 (with/without BOM), then Shift-JIS


def is_csv_filename(filename):
    return bool(filename) and filename.lower().endswith(".csv")


def csv_table_name(filename):
    stem = normalize_cell(Path(filename or "").stem).upper()
    m = CSV_TABLE_NAME_RE.match(stem)
    return m.group(0) if m else None


def is_tsv_filename(filename):
    return bool(filename) and filename.lower().endswith(".tsv")


def delimiter_for(filename):
    """The value separator by file extension: "," (.csv), tab (.tsv), None otherwise."""
    if is_csv_filename(filename):
        return ","
    if is_tsv_filename(filename):
        return "\t"
    return None


def parse_delimited(raw, delimiter=","):
    """Decode CSV/TSV bytes; return [(line_number, cells)] for every non-blank row.

    Quoting works the same for both: a value in double quotes may hold the
    separator ("a,b" in a CSV, "a<TAB>b" in a TSV) and the quotes are removed.
    """
    for encoding in CSV_ENCODINGS:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("File is not UTF-8 or Shift-JIS text")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    return [(reader.line_num, row) for row in reader if any(cell.strip() for cell in row)]


def read_csv_rows(path, delimiter=","):
    """Read every non-blank row; short rows are padded so all rows have the same width."""
    rows = [row for _, row in parse_delimited(Path(path).read_bytes(), delimiter)]
    width = max((len(row) for row in rows), default=0)
    return [row + [""] * (width - len(row)) for row in rows], width


HEADER_MODES = ("auto", "yes", "no")


def check_header(first_row, column_names):
    """
    Compare a file's first row with the table's column names.

    status: "header"  every non-blank cell is a column name
            "none"    no cell is a column name (the row is data)
            "partial" some cells match: shown as a warning, the user decides
    header: the automatic choice; for "partial" it is True when more than half
            of the cells match (e.g. a header with a few typos).
    """
    by_upper = {str(name).upper(): str(name) for name in column_names}
    cells = [normalize_cell(cell) for cell in first_row]
    cells = [cell for cell in cells if cell]
    matched = [cell for cell in cells if cell.upper() in by_upper]
    unknown = [cell for cell in cells if cell.upper() not in by_upper]
    if not matched:
        status = "none"
    elif not unknown:
        status = "header"
    else:
        status = "partial"
    seen, duplicates = set(), []
    for cell in matched:
        if cell.upper() in seen and cell not in duplicates:
            duplicates.append(cell)
        seen.add(cell.upper())
    percent = len(matched) * 100 // len(cells) if cells else 0
    if status == "partial":
        percent = min(99, max(1, percent))   # never show 0% / 100% for a partial match
    return {
        "status": status,
        "header": status == "header" or (status == "partial" and len(matched) * 2 > len(cells)),
        "matched": len(matched),
        "cells": len(cells),
        "percent": percent,
        "unknown": unknown,
        "missing": [name for up, name in by_upper.items() if up not in seen],
        "duplicates": duplicates,
    }


def resolve_header(check, mode="auto"):
    """The header decision: the user's choice ("yes"/"no") or the automatic one."""
    if mode == "yes":
        return True
    if mode == "no":
        return False
    return check["header"]


def csv_has_header(first_row, column_names):
    """True when most non-blank cells of first_row are column names of the table."""
    return check_header(first_row, column_names)["header"]


def first_file_row(raw, delimiter=","):
    """The first non-blank row of a CSV/TSV, or [] for an empty file."""
    rows = parse_delimited(raw, delimiter)
    return rows[0][1] if rows else []


def _csv_preview(table_name, rows, width, has_header=False):
    """has_header: True / False, or None when it could not be checked (no DB)."""
    records = len(rows) - 1 if has_header and rows else len(rows)
    first = 2 if has_header else 1
    return {
        "name": table_name,
        "columns": width,
        "records": records,
        "header": has_header,
        "col_range": "Header row" if has_header else "No header" if has_header is False
                     else "Checked at import",
        "row_range": f"{first}:{len(rows)}" if records else "-",
    }


# ── Comma CSV → TSV for tables with file-name columns ─────────────────────────
# Some systems write CSV without quoting, so a file name such as a,b,c.pdf
# becomes three cells. The user names the table's file-name columns (e.g.
# SHKTRM, SHKFL1, SHKFL2, SHKFL3 for MSHHKP). A line with exactly one cell per table column (after dropping empty
# cells at the end of the line) is used as is. Otherwise the cells are taken
# column by column; in a file-name column, a cell that is neither blank nor
# ending in one of FILE_EXTENSIONS is joined with the next cell until a cell
# with an extension is reached. The result is written as TSV, so only
# the commas inside those file names remain.


def parse_column_list(text):
    """'SHKTRM, SHKFL1 SHKFL2、SHKFL3' -> ['SHKTRM', 'SHKFL1', 'SHKFL2', 'SHKFL3'].

    Commas (also full-width), Japanese commas and spaces separate names;
    duplicates are dropped and the order is kept.
    """
    names = []
    for name in re.split(r"[,\s、]+", normalize_cell(text or "")):
        if name and name.upper() not in {n.upper() for n in names}:
            names.append(name)
    return names
# Only these count (any letter case), so text such as "JN75 0.35GR" or "2014.11"
# is not taken for the end of a file name. They are every extension found in
# the MSHHKP export; a file with another extension shows up as an error row.
FILE_EXTENSIONS = ("pdf", "docx", "xlsx", "jpg", "xls", "doc", "png", "txt", "tif", "jpeg",
                   "pptx", "gif", "ppt")
FILE_EXTENSION_RE = re.compile(r"\.(?:" + "|".join(FILE_EXTENSIONS) + r")$", re.IGNORECASE)


def _ends_file_name(cell):
    cell = cell.strip()
    return cell == "" or bool(FILE_EXTENSION_RE.search(cell))


def _split_comma_row(cells, column_names, file_positions):
    """Return (values, joined, None) with one value per column, or (None, False, reason)."""
    width = len(column_names)
    trimmed = list(cells)
    while len(trimmed) > width and trimmed[-1] == "":
        trimmed.pop()   # empty cells after the last column (",,,," at the end of the line)
    if len(trimmed) == width:
        return trimmed, False, None
    values, i, joined = [], 0, False
    for position, name in enumerate(column_names):
        if i >= len(cells):
            return None, False, (f"{len(cells)} cells: ran out at column {position + 1} {name}, "
                                 f"table has {len(column_names)} columns")
        start = i
        if position in file_positions:
            while not _ends_file_name(cells[i]):
                i += 1
                if i == len(cells):
                    return None, False, (f"{name}: no file extension found in "
                                         f"{','.join(cells[start:])!r}")
        values.append(",".join(cells[start:i + 1]))
        joined = joined or i > start
        i += 1
    if any(cell != "" for cell in cells[i:]):
        return None, False, (f"{len(cells)} cells: {len(cells) - i} left over after the last "
                             f"column, table has {len(column_names)} columns")
    return values, joined, None


def _tsv_line(values):
    """One TSV line. A value holding a tab or a double quote is written in double
    quotes ("a<TAB>b", a quote inside doubled), like CSV quoting, so it stays one
    value; TSV import removes the quotes again."""
    buffer = io.StringIO()
    csv.writer(buffer, delimiter="\t", lineterminator="").writerow(values)
    return buffer.getvalue()


def comma_csv_to_tsv(raw, column_names, file_columns):
    """Convert unquoted comma CSV bytes to TSV bytes in the same encoding.

    Rows that do not come out to exactly one value per column are left out and
    listed in report["errors"] with their line number, for fixing by hand.
    report["quoted_lines"] lists the lines with a value written in quotes
    because it contains a tab. report["error_csv"] holds the error lines exactly
    as they were (plus the header row, if any), in the input's encoding and line
    endings, so they can be fixed and converted again.
    """
    for encoding in CSV_ENCODINGS:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("CSV is not UTF-8 or Shift-JIS text")
    if encoding == "utf-8-sig" and not raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8"   # keep "no BOM" when the input had none
    wanted = {name.upper() for name in file_columns}
    file_positions = {i for i, name in enumerate(column_names) if name.upper() in wanted}
    newline = "\r\n" if "\r\n" in text else "\n"
    out, errors = [], []
    quoted_lines = []
    report = {"header": False, "rows": 0, "written": 0, "joined": 0, "errors": errors,
              "quoted_lines": quoted_lines,
              "encoding": "Shift-JIS" if encoding == "cp932" else "UTF-8"}
    first = True
    header_line = None
    for line_number, line in enumerate(text.split("\n"), 1):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        cells = line.split(",")
        if first:
            first = False
            if csv_has_header(cells, column_names):
                report["header"] = True
                header_line = line
                out.append(_tsv_line(cells))
                continue
        report["rows"] += 1
        values, joined, reason = _split_comma_row(cells, column_names, file_positions)
        if values is None:
            errors.append({"line": line_number, "reason": reason, "text": line})
            continue
        out.append(_tsv_line(values))
        if any("\t" in value for value in values):
            quoted_lines.append(line_number)
        report["written"] += 1
        report["joined"] += joined
    tsv = (newline.join(out) + newline) if out else ""
    error_lines = ([header_line] if header_line is not None else []) + [e["text"] for e in errors]
    report["error_csv"] = ((newline.join(error_lines) + newline).encode(encoding)
                           if errors else b"")
    return tsv.encode(encoding, errors="strict"), report
