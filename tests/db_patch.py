import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pyodbc

import db_import.config as config_module


CONFIG_DIR = tempfile.TemporaryDirectory(prefix="db-import-test-config-")


def db_patches(config, connection):
    """Patch config and ODBC boundaries so tests work wherever callers live."""
    path = Path(CONFIG_DIR.name) / f"{uuid4().hex}.json"
    if config:
        path.write_text(json.dumps(config), encoding="utf-8")
    return (patch.object(config_module, "CONFIG_PATH", path),
            patch.object(pyodbc, "drivers", return_value=["ODBC Driver 18 for SQL Server"]),
            patch.object(pyodbc, "connect", return_value=connection))
