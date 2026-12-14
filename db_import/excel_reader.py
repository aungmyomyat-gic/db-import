import re

from openpyxl.utils import get_column_letter

from db_import.text import normalize_cell


# A table name MUST be followed by a "(description)" — e.g. MZAIHP(倉庫在庫マスタ).
# This distinguishes table-name cells from header cells (DFRNKN, DFRGNO …),
# which are bare uppercase codes with no parentheses.
TABLE_NAME_RE = re.compile(r"^([A-Z][A-Z0-9]{3,9})\s*[\(（]")
HEADER_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,30}$")

# ── Excel helpers ─────────────────────────────────────────────────────────────

TARGET_SECTION = "実施前テストデータ"   # only import tables under this "■" section
MARKER_SCAN_WIDTH = 8

def is_one_line_marker_row(ws, row_num, start_col):
    values = []
    end_col = min(ws.max_column, start_col + MARKER_SCAN_WIDTH - 1)
    for col in range(start_col, end_col + 1):
        val = ws.cell(row=row_num, column=col).value
        if val is None:
            continue
        text = normalize_cell(str(val))
        if text:
            values.append(text)
            if len(values) > 1:
                return False
    return len(values) == 1 and not HEADER_CODE_RE.fullmatch(values[0])


def resolve_header_row(ws, meta):
    hrow = int(meta["header_row"])
    start_col = int(meta["start_col"])
    marker_skipped = is_one_line_marker_row(ws, hrow, start_col)
    return hrow + 1 if marker_skipped else hrow, marker_skipped


def scan_tables(ws):
    """
    Collect table blocks ONLY while inside the "■ 実施前テストデータ" section.
    Any other "■" section ("予想結果", "バッチ", …) is skipped entirely.
    If the sheet has no "■" markers at all, the whole sheet is scanned.
    """
    found, seen = [], set()
    in_target = None   # None = no marker seen yet (scan everything)
    seen_target = False
    for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        # A section marker is any cell beginning with "■"
        marker = next(
            (normalize_cell(value) for value in row
             if isinstance(value, str) and normalize_cell(value).startswith("■")),
            None,
        )
        if marker is not None:
            is_target = TARGET_SECTION in marker
            if seen_target and not is_target:
                break
            in_target = is_target
            seen_target = seen_target or is_target
            continue                 # skip the marker row itself

        if in_target is False:       # inside an excluded section → skip
            continue

        for col_idx, value in enumerate(row, start=1):
            if not value or not isinstance(value, str):
                continue
            m = TABLE_NAME_RE.match(normalize_cell(value))
            if not m:
                continue
            name = m.group(1)
            if name in seen:
                continue
            seen.add(name)
            found.append({
                "name": name,
                "name_row": row_idx,
                "start_col": col_idx,
                "header_row": row_idx + 1,
            })
    return found


def _row_value(row, col_num):
    idx = col_num - 1
    return row[idx] if idx < len(row) else None


def _is_one_line_marker_values(row, start_col):
    values = []
    end_col = start_col + MARKER_SCAN_WIDTH - 1
    for col in range(start_col, end_col + 1):
        val = _row_value(row, col)
        if val is None:
            continue
        text = normalize_cell(str(val))
        if text:
            values.append(text)
            if len(values) > 1:
                return False
    return len(values) == 1 and not HEADER_CODE_RE.fullmatch(values[0])


def _headers_from_values(row, start_col):
    headers, col = [], start_col
    while col <= len(row):
        val = _row_value(row, col)
        if val is None:
            break
        headers.append(normalize_cell(str(val)))
        col += 1
    return headers


def _preview_from_headers(meta, hrow, headers, marker_skipped):
    start_col = int(meta["start_col"])
    data_start_row = hrow + 1
    end_col = start_col + len(headers) - 1 if headers else start_col
    start_letter = get_column_letter(start_col)
    end_letter = get_column_letter(end_col)
    return {
        "name": meta["name"],
        "columns": len(headers),
        "records": 0,
        "name_row": int(meta["name_row"]),
        "header_row": hrow,
        "data_start_row": data_start_row,
        "data_end_row": None,
        "start_col": start_col,
        "end_col": end_col,
        "start_col_letter": start_letter,
        "end_col_letter": end_letter,
        "col_range": f"{start_letter}:{end_letter}",
        "row_range": "-",
        "cell_range": f"{start_letter}{hrow}:{end_letter}...",
        "marker_skipped": marker_skipped,
    }


def _count_active_preview_rows(active_tables, row, row_idx):
    still_active = []
    for table in active_tables:
        n_cols = table["columns"]
        start_col = table["start_col"]
        row_vals = [_row_value(row, start_col + i) for i in range(n_cols)]
        if all(v is None for v in row_vals):
            continue
        table["records"] += 1
        table["data_end_row"] = row_idx
        table["row_range"] = f"{table['data_start_row']}:{row_idx}"
        still_active.append(table)
    return still_active


def scan_table_previews(ws):
    """
    Stream the sheet once and build preview rows with real record counts.
    This avoids slow random access on read-only worksheets during preview.
    """
    tables, active, waiting = [], [], []
    seen = set()
    in_target = None
    seen_target = False

    for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        active = _count_active_preview_rows(active, row, row_idx)

        next_waiting = []
        for item in waiting:
            meta = item["meta"]
            start_col = int(meta["start_col"])
            if row_idx == int(meta["header_row"]) and _is_one_line_marker_values(row, start_col):
                item["meta"] = {**meta, "header_row": row_idx + 1}
                item["marker_skipped"] = True
                next_waiting.append(item)
                continue

            headers = _headers_from_values(row, start_col)
            table = _preview_from_headers(meta, row_idx, headers, item["marker_skipped"])
            tables.append(table)
            if headers:
                active.append(table)
        waiting = next_waiting

        marker = next(
            (normalize_cell(value) for value in row
             if isinstance(value, str) and normalize_cell(value).startswith("■")),
            None,
        )
        if marker is not None:
            is_target = TARGET_SECTION in marker
            if seen_target and not is_target:
                break
            in_target = is_target
            seen_target = seen_target or is_target
            continue

        if in_target is False:
            continue

        for col_idx, value in enumerate(row, start=1):
            if not value or not isinstance(value, str):
                continue
            m = TABLE_NAME_RE.match(normalize_cell(value))
            if not m:
                continue
            name = m.group(1)
            if name in seen:
                continue
            seen.add(name)
            waiting.append({
                "meta": {
                    "name": name,
                    "name_row": row_idx,
                    "start_col": col_idx,
                    "header_row": row_idx + 1,
                },
                "marker_skipped": False,
            })

    return tables


def extract_headers(ws, meta):
    hrow, _ = resolve_header_row(ws, meta)
    start_col = int(meta["start_col"])

    headers, col = [], start_col
    while col <= ws.max_column:
        val = ws.cell(row=hrow, column=col).value
        if val is None:
            break
        # Normalize header codes (may be full-width) so they match DB columns.
        headers.append(normalize_cell(str(val)))
        col += 1
    end_col = start_col + len(headers) - 1 if headers else start_col
    return hrow, headers, end_col


def extract_table(ws, meta):
    hrow, headers, _ = extract_headers(ws, meta)
    start_col = int(meta["start_col"])
    if not headers:
        return [], []
    n_cols = len(headers)
    end_col = start_col + n_cols - 1
    rows = []
    # Sequential iter_rows() instead of per-cell ws.cell() lookups: on a
    # read_only workbook, random-access ws.cell() re-walks the sheet's XML
    # from the top on every call, making per-cell extraction O(rows^2).
    for row_vals in ws.iter_rows(
        min_row=hrow + 1, max_row=ws.max_row,
        min_col=start_col, max_col=end_col,
        values_only=True,
    ):
        if all(v is None for v in row_vals):
            break
        rows.append(row_vals)
    return headers, rows
