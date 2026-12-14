import os

import pyodbc

from db_import.sql_export import _sql_identifier, _write_import_sql, _values_for_insert
from db_import.values import _csv_value, _type_default
from db_import.text import normalize_cell
from db_import.delimited import check_header, resolve_header

IMPORT_BATCH_SIZE = int(os.environ.get("IMPORT_BATCH_SIZE", "5000"))


def _insert_batch(cursor, insert_sql, batch, error_samples):
    cursor.execute("SAVE TRANSACTION import_batch")
    try:
        cursor.fast_executemany = True
        cursor.executemany(insert_sql, batch)
        return len(batch), 0
    except pyodbc.Error:
        cursor.fast_executemany = False
        cursor.execute("ROLLBACK TRANSACTION import_batch")

    inserted = errors = 0
    for values in batch:
        try:
            cursor.execute(insert_sql, values)
            inserted += 1
        except pyodbc.Error as e:
            errors += 1
            if len(error_samples) < 2:
                error_samples.append(str(e))
    return inserted, errors


class SkipTable(Exception):
    """The table cannot be imported (not found, no matching columns); not an error."""


def _prepare_import(cursor, table_name, headers, rows, schema, header_mode="auto",
                    *, trim_trailing_spaces=True):
    """
    Read-only: match the rows to the table's columns. headers=None means a CSV:
    when its first row holds the table's column names it is a header (columns
    matched by name), otherwise the row values are matched to the table's
    columns by position. Raises SkipTable.
    """
    # Resolve the actual schema (e.g. 'lvapdbf'), not the login default ('dbo').
    cursor.execute(
        "SELECT TABLE_SCHEMA FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = ?",
        table_name,
    )
    schemas = [r[0] for r in cursor.fetchall()]
    if not schemas:
        raise SkipTable("Table not found in DB")
    # Import into the chosen schema; if the table doesn't exist there, skip it.
    if schema not in schemas:
        raise SkipTable(f"Not in schema '{schema}' (found in: {', '.join(schemas)})")

    # Full column metadata: type + nullability + whether it has a DB default.
    cursor.execute(
        "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT "
        "FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME = ? AND TABLE_SCHEMA = ? ORDER BY ORDINAL_POSITION",
        table_name, schema,
    )
    db_cols = {}
    for name, dtype, nullable, default in cursor.fetchall():
        db_cols[name.upper()] = {
            "name": name,
            "type": (dtype or "").lower(),
            "nullable": nullable == "YES",
            "has_default": default is not None,
        }

    extra_csv_cols = 0
    is_csv = headers is None
    csv_header = False
    check = None
    if is_csv:
        if rows:
            check = check_header(rows[0], [info["name"] for info in db_cols.values()])
        if check and resolve_header(check, header_mode):
            csv_header = True
            headers = [normalize_cell(cell) for cell in rows[0]]
            rows = rows[1:]
            types = [db_cols[h.upper()]["type"] if h.upper() in db_cols else None for h in headers]
        else:
            width = max((len(row) for row in rows), default=0)
            ordered = list(db_cols.values())
            headers = [info["name"] for info in ordered[:width]]
            extra_csv_cols = max(0, width - len(ordered))
            types = [info["type"] for info in ordered[:width]]
        rows = [
            [_csv_value(value, dtype, trim_trailing_spaces=trim_trailing_spaces)
             for value, dtype in zip(row, types)]
            for row in rows
        ]

    # Which sheet header maps to which DB column?
    sheet_idx = {h.upper(): i for i, h in enumerate(headers) if h.upper() in db_cols}
    if not sheet_idx:
        raise SkipTable("No matching columns")

    # Build the column list to INSERT:
    #  • sheet columns      → take the cell value (NULL→default if NOT NULL)
    #  • missing NOT NULL    → supply a type default (unless the DB has its own default)
    #  • everything else     → omit (let DB default / NULL apply)
    plan = []   # (db_col_name, source)  source = ("sheet", idx) | ("fill", value)
    filled_cols = []
    for up, info in db_cols.items():
        if up in sheet_idx:
            plan.append((info["name"], ("sheet", sheet_idx[up])))
        elif not info["nullable"] and not info["has_default"]:
            plan.append((info["name"], ("fill", _type_default(info["type"]))))
            filled_cols.append(info["name"])

    # Blank header cells (padding past the last named column) are not counted.
    unmapped = sum(1 for h in headers if h and h.upper() not in db_cols)
    suffix = ""
    if check and check["status"] == "partial":
        suffix += (f" (⚠ first row: {check['matched']} of {check['cells']} values are column names "
                   f"({check['percent']}%) — {'used as header' if csv_header else 'imported as data'})")
    if filled_cols:
        suffix += f" ({len(filled_cols)} required cols auto-filled: {', '.join(filled_cols)})"
    if csv_header:
        suffix += " (header row found — columns matched by name)"
    if unmapped:
        suffix += f" ({unmapped} {'CSV' if is_csv else 'sheet'} cols skipped — not in table)"
    if extra_csv_cols:
        suffix += f" ({extra_csv_cols} CSV cols skipped — table has only {len(db_cols)} columns)"
    return {"rows": rows, "db_cols": db_cols, "plan": plan, "message_suffix": suffix}


def _import_one(conn, table_name, headers, rows, preferred_schema="lvapdbf", progress_cb=None,
                sql_export_path=None, header_mode="auto", *, trim_trailing_spaces=True):
    """Replace the table's rows (see _prepare_import for how rows map to columns)."""
    cursor = conn.cursor()
    schema = preferred_schema
    try:
        prepared = _prepare_import(cursor, table_name, headers, rows, schema, header_mode,
                                   trim_trailing_spaces=trim_trailing_spaces)
    except SkipTable as e:
        return {"name": table_name, "status": "skip", "message": str(e)}
    rows, db_cols, plan = prepared["rows"], prepared["db_cols"], prepared["plan"]
    qualified = f"{_sql_identifier(schema)}.{_sql_identifier(table_name)}"

    # TRUNCATE is minimally logged and skips per-row delete cost; fall back to
    # DELETE only if it's blocked (e.g. a foreign key references this table).
    clear_sql = f"TRUNCATE TABLE {qualified}"
    try:
        cursor.execute(clear_sql)
    except pyodbc.Error:
        conn.rollback()
        clear_sql = f"DELETE FROM {qualified}"
        cursor.execute(clear_sql)

    if sql_export_path is not None:
        _write_import_sql(sql_export_path, schema, table_name, plan, rows, db_cols)

    cols_sql     = ", ".join(_sql_identifier(c) for c, _ in plan)
    placeholders = ", ".join("?" for _ in plan)
    insert_sql   = f"INSERT INTO {qualified} ({cols_sql}) VALUES ({placeholders})"

    total_rows = len(rows)
    inserted = errors = 0
    error_samples = []
    batch = []
    if progress_cb:
        progress_cb(0, total_rows)
    for row in rows:
        batch.append(_values_for_insert(row, plan, db_cols))
        if len(batch) >= IMPORT_BATCH_SIZE:
            batch_inserted, batch_errors = _insert_batch(cursor, insert_sql, batch, error_samples)
            inserted += batch_inserted
            errors += batch_errors
            batch = []
            if progress_cb:
                progress_cb(inserted + errors, total_rows)
    if batch:
        batch_inserted, batch_errors = _insert_batch(cursor, insert_sql, batch, error_samples)
        inserted += batch_inserted
        errors += batch_errors

    conn.commit()
    if progress_cb:
        progress_cb(inserted + errors, total_rows)
    msg = f"{inserted} rows inserted"
    if errors:
        msg += f", {errors} errors"
    msg += prepared["message_suffix"]

    return {
        "name": table_name,
        "status": "ok" if not errors else "warn",
        "message": msg,
        "records": total_rows,
        "inserted": inserted,
        "errors": error_samples,
    }
