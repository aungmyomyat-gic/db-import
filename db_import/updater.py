import re
import os
import json
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path


# ── Version / update check ────────────────────────────────────────────────────
# version.json is baked into the image, so it is the version this copy runs.
# `update_url` (or the UPDATE_CHECK_URL env var) points at a published copy of
# the latest version.json; leaving it empty disables the check.
# The project root is one level above db_import/.
VERSION_PATH = Path(__file__).resolve().parent.parent / "version.json"
UPDATE_CACHE_SECONDS = 5 * 60
_update_cache = {"at": 0.0, "data": None}


def _load_version_info() -> dict:
    try:
        return json.loads(VERSION_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": "0.0.0"}


def _version_tuple(version: str) -> tuple:
    parts = [int(n) for n in re.findall(r"\d+", str(version))[:3]]
    return tuple(parts + [0] * (3 - len(parts)))


def _fetch_latest_version(url: str) -> dict:
    # GitHub's raw CDN keeps serving an old Gist for a few minutes after an
    # edit; a changing query string makes it return the current content.
    url += ("&" if "?" in url else "?") + f"t={int(time.time())}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ── Self-update (git pull inside the container) ───────────────────────────────
# docker-compose.yml mounts the project folder at /app, so pulling there
# updates the user's own clone; Flask debug mode reloads the code.
# The project root is one level above db_import/.
APP_DIR = Path(__file__).resolve().parent.parent
DEFAULT_REPO_URL = "https://github.com/aungmyomyat-gic/db-import.git"
UPDATE_BRANCH = "main"
REBUILD_FILES = {"Dockerfile", "requirements.txt"}
_update_lock = threading.Lock()


def _git(*args, timeout=30):
    # Run git as the owner of the project folder so pulled files aren't left
    # owned by root on the host (Linux / WSL bind mounts).
    owner = (APP_DIR / ".git").stat()
    kwargs = {}
    if os.geteuid() == 0 and owner.st_uid != 0:
        kwargs = {"user": owner.st_uid, "group": owner.st_gid}
    env = {**os.environ, "HOME": "/tmp", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", "-c", f"safe.directory={APP_DIR}", "-C", str(APP_DIR), *args],
        capture_output=True, text=True, timeout=timeout, env=env, **kwargs,
    )


def _self_update_status():
    """Return (ok, reason) — whether the in-app Update button can work here."""
    if not shutil.which("git"):
        return False, "git is not installed in the container — rebuild once with docker compose up -d --build"
    if not (APP_DIR / ".git").exists():
        return False, "the app folder is not a git clone"
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    if branch.returncode != 0:
        return False, branch.stderr.strip() or "could not read the git branch"
    if branch.stdout.strip() != UPDATE_BRANCH:
        return False, f"this copy is on branch '{branch.stdout.strip()}', updates only apply to '{UPDATE_BRANCH}'"
    return True, ""
