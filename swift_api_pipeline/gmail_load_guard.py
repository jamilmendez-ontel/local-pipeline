"""Shared rules for the Gmail pipelines (AR aging, sales): what counts as loaded, and retries.

Raw rows are saved before the staging transform, so raw rows alone do not prove an email
was loaded. An email whose run failed or never finished is loaded again, and the leftover
raw rows of that run are deleted first. A run carrying metadata.failure is final: the file
was refused on purpose, or its load failed MAX_LOAD_ATTEMPTS times. --reprocess retries it.
"""

import time
from datetime import datetime, timezone

from config import SCHEMA_PIPELINE, SCHEMA_RAW, get_logger, retry_db

logger = get_logger("gmail_load_guard")

RETRY_WAIT_SECONDS = 120
MAX_LOAD_ATTEMPTS = 6  # two per run, so three runs

# 'running' = the process died before it could record a result. The workflow's concurrency
# group allows one Gmail run at a time, so it is never a live neighbour.
_UNFINISHED_RUN = (
    f"EXISTS (SELECT 1 FROM {SCHEMA_PIPELINE}.pipeline_runs p WHERE p.run_id = r.run_id "
    f"AND p.status IN ('failed', 'running') AND p.metadata->>'failure' IS NULL)"
)


def loaded_email_timestamps(db, table: str, pipeline_name: str) -> set:
    """UTC received timestamps of the emails already loaded, or given up on."""
    rows = db.fetch(
        f"SELECT DISTINCT r.email_received_date FROM {SCHEMA_RAW}.{table} r "
        f"WHERE r.email_received_date IS NOT NULL AND NOT {_UNFINISHED_RUN}"
    )
    # Looked up by run, not by raw rows: the failure may be in saving the raw rows.
    given_up = db.fetch(
        f"SELECT DISTINCT (metadata->>'email_received_date')::timestamptz AS email_received_date "
        f"FROM {SCHEMA_PIPELINE}.pipeline_runs "
        f"WHERE pipeline_name = $1 AND metadata->>'failure' = 'gave_up'",
        pipeline_name
    )
    return {row["email_received_date"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            for row in [*rows, *given_up]}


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


def record_load_failure(db, run_id: str, pipeline_name: str, received_date) -> str:
    """After a failed run is recorded: give up on the email once it failed too often.

    Returns what happens next, for the alert. Without a limit, one file that can never
    load would turn every run red until it left the last 100 emails.
    """
    attempts = db.fetchval(
        f"SELECT count(*) FROM {SCHEMA_PIPELINE}.pipeline_runs "
        f"WHERE pipeline_name = $1 AND status = 'failed' "
        f"AND (metadata->>'email_received_date')::timestamptz = $2",
        pipeline_name, received_date
    )
    if attempts < MAX_LOAD_ATTEMPTS:
        return "will retry"
    mark_final(db, run_id, "gave_up")
    return f"gave up after {attempts} attempts, use --reprocess once fixed"


def mark_final(db, run_id: str, reason: str):
    """Flag a failed run as final ('refused' or 'gave_up'), so later runs do not retry it."""
    retry_db(
        lambda: db.execute(
            f"UPDATE {SCHEMA_PIPELINE}.pipeline_runs "
            f"SET metadata = COALESCE(metadata, '{{}}'::jsonb) || $1 WHERE run_id = $2",
            {"failure": reason}, run_id
        ),
        description="mark run final"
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
    try:
        retried = run()
    except Exception as e:
        # The first pass may hold problems already recorded as reported: send them now.
        logger.error(f"Retry crashed: {type(e).__name__}: {e}")
        result["problems"].append(f"retry crashed: {type(e).__name__}: {e}")
        return result
    if retried is None:
        return result
    # Problems already reported once (and recorded) do not come back on the second pass.
    kept = [p for p in result["problems"] if p not in result["load_failures"]]
    retried["problems"] = kept + [p for p in retried["problems"] if p not in kept]
    return retried
