import pyodbc

from db_import.config import load_config
from db_import.db import _build_conn_str
from db_import.delimited import HEADER_MODES


def header_mode_arg(value):
    value = str(value or "auto").strip().lower()
    if value not in HEADER_MODES:
        raise RouteError("header must be auto, yes or no.")
    return value


def trim_trailing_spaces_arg(value):
    if value is not None and value not in ("trim", "keep"):
        raise RouteError("text_spaces must be trim or keep.")
    return value != "keep"


class RouteError(Exception):
    """A request problem to answer with {"error": message} and an HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _saved_config():
    cfg = load_config()
    if not cfg:
        raise RouteError("No DB connection saved. Please set it up first.")
    return cfg


def _db_table_columns(cfg, schema, table_name):
    """Column names of schema.table_name in table order."""
    if not schema:
        raise RouteError("Schema is required.")
    conn_str, err = _build_conn_str(
        cfg["host"], cfg["port"], cfg["database"], cfg["username"], cfg["password"]
    )
    if err:
        raise RouteError(err, 500)
    try:
        conn = pyodbc.connect(conn_str, timeout=10)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? ORDER BY ORDINAL_POSITION",
                schema, table_name,
            )
            names = [row[0] for row in cursor.fetchall()]
        finally:
            conn.close()
    except pyodbc.Error as e:
        raise RouteError(f"Could not read table columns: {e}")
    if not names:
        raise RouteError(f"Table {schema}.{table_name} not found.", 404)
    return names
