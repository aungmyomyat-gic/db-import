import os
from pathlib import Path

from flask import Flask


PROJECT_ROOT = Path(__file__).resolve().parent.parent  # project root, one level above db_import/


def create_app():
    app = Flask(__name__, template_folder=str(PROJECT_ROOT / "templates"))
    app.secret_key = os.urandom(24)

    from db_import.routes import register_blueprints

    register_blueprints(app)
    return app
