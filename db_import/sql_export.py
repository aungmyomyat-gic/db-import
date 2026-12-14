import re
from datetime import date, time as datetime_time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from db_import.values import _type_default


def _sql_identifier(value):
    return "[" + str(value).replace("]", "]]") + "]"


SQL_RESERVED_WORDS = frozenset("""
ADD ALL ALTER AND ANY AS ASC AUTHORIZATION BACKUP BEGIN BETWEEN BREAK BROWSE BULK BY
CASCADE CASE CHECK CHECKPOINT CLOSE CLUSTERED COALESCE COLLATE COLUMN COMMIT COMPUTE
CONSTRAINT CONTAINS CONTAINSTABLE CONTINUE CONVERT CREATE CROSS CURRENT CURRENT_DATE
CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER CURSOR DATABASE DBCC DEALLOCATE DECLARE
DEFAULT DELETE DENY DESC DISK DISTINCT DISTRIBUTED DOUBLE DROP DUMP ELSE END ERRLVL
ESCAPE EXCEPT EXEC EXECUTE EXISTS EXIT EXTERNAL FETCH FILE FILLFACTOR FOR FOREIGN
FREETEXT FREETEXTTABLE FROM FULL FUNCTION GOTO GRANT GROUP HAVING HOLDLOCK IDENTITY
IDENTITY_INSERT IDENTITYCOL IF IN INDEX INNER INSERT INTERSECT INTO IS JOIN KEY KILL
LEFT LIKE LINENO LOAD MERGE NATIONAL NOCHECK NONCLUSTERED NOT NULL NULLIF OF OFF
OFFSETS ON OPEN OPENDATASOURCE OPENQUERY OPENROWSET OPENXML OPTION OR ORDER OUTER
OVER PERCENT PIVOT PLAN PRECISION PRIMARY PRINT PROC PROCEDURE PUBLIC RAISERROR READ
READTEXT RECONFIGURE REFERENCES REPLICATION RESTORE RESTRICT RETURN REVERT REVOKE
RIGHT ROLLBACK ROWCOUNT ROWGUIDCOL RULE SAVE SCHEMA SECURITYAUDIT SELECT
SEMANTICKEYPHRASETABLE SEMANTICSIMILARITYDETAILSTABLE SEMANTICSIMILARITYTABLE
SESSION_USER SET SETUSER SHUTDOWN SOME STATISTICS SYSTEM_USER TABLE TABLESAMPLE
TEXTSIZE THEN TO TOP TRAN TRANSACTION TRIGGER TRUNCATE TRY_CONVERT TSEQUAL UNION
UNIQUE UNPIVOT UPDATE UPDATETEXT USE USER VALUES VARYING VIEW WAITFOR WHEN WHERE
WHILE WITH WITHIN WRITETEXT
""".split())
SQL_NUMERIC_TYPES = {
    "int", "bigint", "smallint", "tinyint", "bit", "decimal", "numeric", "money",
    "smallmoney", "float", "real",
}


def _export_identifier(value):
    # Keep ordinary names readable, e.g. lvapdbf.MSHBRP. Delimit special names
    # and SQL keywords so the generated script still works for those tables.
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) and value.upper() not in SQL_RESERVED_WORDS:
        return value
    return _sql_identifier(value)


def _sql_literal(value, dtype=None):
    """Use the destination column type to distinguish numbers from text.

    Control characters become NCHAR expressions to keep client batch separators
    such as GO out of standalone lines in the generated script.
    """
    if value is None:
        return "NULL"
    if isinstance(value, str) and dtype in SQL_NUMERIC_TYPES:
        text = value.strip()
        if dtype == "bit" and text.lower() in {"true", "false"}:
            return "1" if text.lower() == "true" else "0"
        if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
            try:
                number = Decimal(text)
            except InvalidOperation:
                number = None
            if number is not None and dtype in {"float", "real"}:
                # Scientific literals keep a multi-row float column from being
                # inferred as int/decimal before it reaches the target table.
                return format(number, "E")
            # Keep extreme inputs as strings for SQL Server to validate, without
            # expanding an arbitrary exponent into a very large Python string.
            if number is not None and -38 <= number.as_tuple().exponent <= 38 and number.adjusted() <= 38:
                return format(number, "f")
        # Invalid numeric inputs retain the importer's existing error handling.
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Cannot export a non-finite SQL number.")
        return format(value, "f")
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("Cannot export a non-finite SQL number.")
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex().upper()
    if isinstance(value, (date, datetime_time)):
        value = value.isoformat()
    text = str(value)
    if re.search(r"[\x00-\x1f]", text):
        parts = re.split(r"([\x00-\x1f])", text)
        expressions = [f"NCHAR({ord(part)})" if len(part) == 1 and ord(part) < 32
                       else "N'" + part.replace("'", "''") + "'" for part in parts]
        # A max-length seed avoids truncation when concatenating long cells.
        return "(CAST(N'' AS nvarchar(max)) + " + " + ".join(expressions) + ")"
    return "N'" + text.replace("'", "''") + "'"


def _write_import_sql(path, schema, table_name, plan, rows, db_cols, progress_cb=None):
    """Write DELETE followed by multi-row INSERTs in table column order."""
    qualified = f"{_export_identifier(schema)}.{_export_identifier(table_name)}"
    insert_sql = f"INSERT INTO {qualified}"
    # Full-width CSVs use the user's column-free format. A partial mapping needs
    # a column list so omitted columns still receive their database defaults.
    if [column.upper() for column, _ in plan] != list(db_cols):
        columns = ", ".join(_export_identifier(column) for column, _ in plan)
        insert_sql += f" ({columns})"
    types = [db_cols[column.upper()]["type"] for column, _ in plan]
    with Path(path).open("w", encoding="utf-8-sig", newline="\n") as script:
        script.write(f"DELETE FROM {qualified};\n")
        # SQL Server permits at most 1,000 rows in each INSERT ... VALUES.
        for offset in range(0, len(rows), 1000):
            batch = rows[offset:offset + 1000]
            script.write(f"{insert_sql}\nVALUES\n")
            for index, row in enumerate(batch):
                values = ", ".join(_sql_literal(value, dtype) for value, dtype in
                                   zip(_values_for_insert(row, plan, db_cols), types))
                ending = ";\n" if index == len(batch) - 1 else ",\n"
                script.write(f"({values}){ending}")
            if offset + len(batch) < len(rows):
                script.write("\n")
            if progress_cb:
                progress_cb(offset + len(batch), len(rows))


def _values_for_insert(row, plan, db_cols):
    values = []
    for col_name, src in plan:
        if src[0] == "sheet":
            v = row[src[1]]
            if v is None and not db_cols[col_name.upper()]["nullable"]:
                v = _type_default(db_cols[col_name.upper()]["type"])
            values.append(v)
        else:  # "fill"
            values.append(src[1])
    return tuple(values)
