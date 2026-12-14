"""Shared rules for the Gmail pipelines (AR aging, sales): what counts as loaded, and retries.

Raw rows are saved before the staging transform, so raw rows alone do not prove an email
was loaded. An email whose run failed or never finished is loaded again, and the leftover
raw rows of that run are deleted first. A run refused on purpose carries metadata.failure
and is not retried.
"""

import time
from datetime import datetime, timezone

from config import SCHEMA_PIPELINE, SCHEMA_RAW, get_logger, retry_db

logger = get_logger("gmail_load_guard")

RETRY_WAIT_SECONDS = 120

# 'running' = the process died before it could record a result. The workflow's concurrency
# group allows one Gmail run at a time, so it is never a live neighbour.
_UNFINISHED_RUN = (
    f"EXISTS (SELECT 1 FROM {SCHEMA_PIPELINE}.pipeline_runs p WHERE p.run_id = r.run_id "
    f"AND p.status IN ('failed', 'running') AND p.metadata->>'failure' IS NULL)"
)


def loaded_email_timestamps(db, table: str) -> set:
    """UTC received timestamps of the emails already loaded into this raw table."""
    rows = db.fetch(
        f"SELECT DISTINCT r.email_received_date FROM {SCHEMA_RAW}.{table} r "
        f"WHERE r.email_received_date IS NOT NULL AND NOT {_UNFINISHED_RUN}"
    )
    return {row["email_received_date"].strftime("%Y-%m-%d %H:%M:%S") for row in rows}


def clear_unfinished_rows(db, table: str, received_date):
    """Delete raw rows an earlier unfinished run left for this email."""
    retry_db(
        lambda: db.execute(
            f"DELETE FROM {SCHEMA_RAW}.{table} r "
            f"WHERE r.email_received_date = $1 AND {_UNFINISHED_RUN}",
            received_date
        ),
        description=f"clear unfinished {table}"
    )


def mark_refused(db, run_id: str):
    """Flag a failed run as refused on purpose, so later runs do not retry it."""
    retry_db(
        lambda: db.execute(
            f"UPDATE {SCHEMA_PIPELINE}.pipeline_runs "
            f"SET metadata = COALESCE(metadata, '{{}}'::jsonb) || $1 WHERE run_id = $2",
            {"failure": "refused"}, run_id
        ),
        description="mark run refused"
    )


def newer_email_loaded(received_date, loaded: set, tz) -> bool:
    """True when a later email of the same local day is already loaded.

    Staging keeps one snapshot per day, so loading the older email would replace the newer.
    """
    day = received_date.astimezone(tz).date()
    for ts in loaded:
        other = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        if other > received_date and other.astimezone(tz).date() == day:
            return True
    return False


def run_with_load_retry(run):
    """Run a Gmail pipeline; if a load failed, wait and run it once more."""
    result = run()
    if not (result or {}).get("load_failures"):
        return result
    logger.warning(f"Load failed, retrying in {RETRY_WAIT_SECONDS}s")
    time.sleep(RETRY_WAIT_SECONDS)
    retried = run()
    if retried is None:
        return result
    # Problems already reported once (and recorded) do not come back on the second pass.
    kept = [p for p in result["problems"] if p not in result["load_failures"]]
    retried["problems"] = kept + [p for p in retried["problems"] if p not in kept]
    return retried
