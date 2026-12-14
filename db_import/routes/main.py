import os
import subprocess
import time
import urllib.error
from pathlib import Path

from flask import Blueprint, render_template, request, jsonify

from db_import.updater import (
    UPDATE_CACHE_SECONDS,
    _update_cache,
    _load_version_info,
    _version_tuple,
    _fetch_latest_version,
    DEFAULT_REPO_URL,
    UPDATE_BRANCH,
    REBUILD_FILES,
    _update_lock,
    _git,
    _self_update_status,
)

bp = Blueprint("main", __name__)


# ── Routes ────────────────────────────────────────────────────────────────────

@bp.route("/")
def index():
    return render_template("index.html")


@bp.after_app_request
def disable_browser_cache(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@bp.route("/update", methods=["POST"])
def run_self_update():
    # JSON-only so a plain cross-site form post can't trigger it
    if not request.is_json:
        return jsonify({"error": "Invalid update request."}), 400
    ok, reason = _self_update_status()
    if not ok:
        return jsonify({"error": f"Update is not available: {reason}."}), 400
    if not _update_lock.acquire(blocking=False):
        return jsonify({"error": "An update is already running."}), 409
    try:
        before = _git("rev-parse", "HEAD").stdout.strip()
        repo_url = _load_version_info().get("repo_url") or DEFAULT_REPO_URL
        pull = _git("pull", "--ff-only", repo_url, UPDATE_BRANCH, timeout=120)
        output = (pull.stdout + pull.stderr).strip()
        if pull.returncode != 0:
            return jsonify({"error": "git pull failed.", "output": output}), 400
        after = _git("rev-parse", "HEAD").stdout.strip()
        changed = []
        if before != after:
            diff = _git("diff", "--name-only", before, after)
            changed = [line for line in diff.stdout.splitlines() if line]
        return jsonify({
            "ok": True, "updated": before != after, "output": output,
            "version": _load_version_info().get("version"),
            "needs_rebuild": any(Path(f).name in REBUILD_FILES for f in changed),
        })
    except (OSError, subprocess.SubprocessError) as e:
        return jsonify({"error": f"Update failed: {e}"}), 500
    finally:
        _update_lock.release()


@bp.route("/version", methods=["GET"])
def get_version():
    local = _load_version_info()
    can_update, update_reason = _self_update_status()
    result = {
        "current": local.get("version", "0.0.0"), "date": local.get("date"), "notes": local.get("notes", []),
        "can_self_update": can_update, "self_update_reason": update_reason,
    }
    url = os.environ.get("UPDATE_CHECK_URL") or local.get("update_url") or ""
    if not url:
        return jsonify({**result, "check": "disabled"})

    now = time.time()
    force = request.args.get("force") == "1"
    if force or _update_cache["data"] is None or now - _update_cache["at"] > UPDATE_CACHE_SECONDS:
        try:
            _update_cache["data"] = _fetch_latest_version(url)
            _update_cache["at"] = now
        except (OSError, ValueError, urllib.error.URLError) as e:
            return jsonify({**result, "check": "failed", "error": str(e)})
    latest = _update_cache["data"] or {}
    latest_version = str(latest.get("version", "0.0.0"))
    return jsonify({
        **result, "check": "ok", "latest": latest_version,
        "latest_date": latest.get("date"), "latest_notes": latest.get("notes", []),
        "update_available": _version_tuple(latest_version) > _version_tuple(result["current"]),
    })
