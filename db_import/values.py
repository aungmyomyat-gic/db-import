def _csv_value(value, dtype, *, trim_trailing_spaces=True):
    """CSV text -> insert value. Blank becomes NULL (NOT NULL columns get a default later)."""
    if dtype not in STRING_TYPES:
        value = value.strip()
    elif trim_trailing_spaces:
        # Trim trailing half-width and full-width (U+3000) spaces only; keep tabs and line breaks.
        value = value.rstrip(" \u3000")
    return None if value == "" else value


STRING_TYPES = {"char", "varchar", "nchar", "nvarchar", "text", "ntext"}


def _type_default(dtype: str):
    """A safe non-NULL default for a SQL Server column type."""
    numeric = {
        "int", "bigint", "smallint", "tinyint", "bit",
        "decimal", "numeric", "money", "smallmoney", "float", "real",
    }
    dates = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset"}
    if dtype in numeric:
        return 0
    if dtype == "time":
        return "00:00:00"
    if dtype in dates:
        return "1900-01-01"
    return ""   # char / varchar / nchar / nvarchar / text → empty string
