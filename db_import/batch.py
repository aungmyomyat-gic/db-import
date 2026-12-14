import re
import os


# ── Batch job trigger (derived from the uploaded file name) ────────────────────
BATCH_BASE_URL = os.environ.get("BATCH_BASE_URL", "http://localhost:8080")
BATCH_NAME_RE = re.compile(r"(day|month)[\s_-]*job[\s_-]*(\d+)", re.IGNORECASE)


def derive_batch_job(filename):
    """
    Map an uploaded file name to the batch endpoint it should trigger.
    'day_job_20.xlsx' / 'DayJob20.xlsx'   -> day-job20   / "Call DayJob20"
    'Month Job-1.xlsx' / 'monthjob1.xlsx' -> month-job1  / "Call Month Job-1"
    """
    if not filename:
        return None
    m = BATCH_NAME_RE.search(filename)
    if not m:
        return None
    kind, num = m.group(1).lower(), m.group(2)
    slug = f"{kind}-job{num}"
    label = f"Call DayJob{num}" if kind == "day" else f"Call Month Job-{num}"
    return {"slug": slug, "label": label}
