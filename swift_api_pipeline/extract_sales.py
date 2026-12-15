#!/usr/bin/env python3
"""
Sales by Product/Service Pipeline -- Gmail to Database

Extracts Sales by Product/Service Detail attachments from "Daily Revenue Report" emails,
parses the QuickBooks Excel format, and loads into database.

Each day's file is a snapshot identified by `as_of_date`.
Dedup check: skips emails whose received date already exists in raw_sales_detail
(received date, not as_of_date, because the same as_of_date can appear on consecutive days).

Accepts the "Sales by Product/Service Detail" export, or "Sales by Date Detail" when that
is the only one attached. An email with neither is reported once (red run email).

Usage:
    python extract_sales.py                    # Process all unloaded emails
    python extract_sales.py --max-emails 5     # Limit to 5 most recent
    python extract_sales.py --reprocess        # Re-process even if as_of_date exists
"""

import os
import re
import json
import uuid
import tempfile
import argparse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from config import (
    SCHEMA_RAW, SCHEMA_STAGING, SCHEMA_PIPELINE,
    get_logger, get_db, retry_db
)
from gmail_client import authenticate, search_messages, get_message_details, download_attachment
from gmail_load_guard import (
    clear_unfinished_rows, loaded_email_timestamps, newer_email_loaded, record_load_failure
)
from parse_sales import parse_sales_excel

logger = get_logger("sales_detail")

ET_TZ = ZoneInfo("America/New_York")
LOAD_BATCH_SIZE = 1000
GMAIL_QUERY = 'subject:"Daily Revenue Report" has:attachment'
# In order of preference. Both QuickBooks exports hold the same invoice lines and the
# columns we load; only `balance` differs (running per product vs. over the whole day).
ATTACHMENT_PATTERNS = ("Sales+by++ProductService", "Sales+by+Date")

# Every run re-reads the last 100 emails, so only recent ones may raise the missing-file
# or unreadable-file alert; otherwise one bad email would turn every run red for months.
ALERT_MAX_AGE_DAYS = 3

# Monthly summary files have just "Month YYYY" (no day number) — skip these
# Daily files have "Month DD, YYYY" or "M.DD.YYYY" etc.
_MONTHLY_SUMMARY_RE = re.compile(
    r'(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\.xlsx$',
    re.IGNORECASE,
)


def get_existing_received_timestamps(db) -> set:
    """Get all email received timestamps already loaded into raw_sales_detail.
    Uses full timestamp (not just date) so multiple emails on the same day are each loaded.
    """
    return loaded_email_timestamps(db, "raw_sales_detail", "sales_detail_extract")


def get_reported_timestamps(db) -> set:
    """Email timestamps already reported as having no usable sales file (alert once)."""
    rows = db.fetch(
        f"SELECT DISTINCT to_char((metadata->>'email_received_date')::timestamptz AT TIME ZONE 'UTC', "
        f"'YYYY-MM-DD HH24:MI:SS') AS ts "
        f"FROM {SCHEMA_PIPELINE}.pipeline_runs "
        f"WHERE pipeline_name = 'sales_detail_extract' "
        f"AND metadata->>'skip_reason' IN ('no_sales_attachment', 'parse_error', 'no_rows')"
    )
    return {row["ts"] for row in rows}


def download_sales_attachment(service, msg_id: str, output_dir: str):
    """Download the preferred sales attachment, or None if the email has neither export."""
    for pattern in ATTACHMENT_PATTERNS:
        filepath = download_attachment(service, msg_id, pattern, output_dir)
        if filepath:
            return filepath
    return None


def start_pipeline_run(db, run_id: str, metadata: dict = None):
    """Record pipeline run start."""
    retry_db(
        lambda: db.execute(
            f'INSERT INTO {SCHEMA_PIPELINE}.pipeline_runs (run_id, pipeline_name, status, started_at, metadata) '
            f'VALUES ($1, $2, $3, $4, $5)',
            run_id, "sales_detail_extract", "running", datetime.now(timezone.utc), metadata
        ),
        description="insert pipeline_runs"
    )


def complete_pipeline_run(db, run_id: str, status: str, records: int = None, error: str = None):
    """Update pipeline run status."""
    retry_db(
        lambda: db.execute(
            f'UPDATE {SCHEMA_PIPELINE}.pipeline_runs '
            f'SET status = $1, completed_at = $2, records_extracted = $3, error_message = $4 '
            f'WHERE run_id = $5',
            status, datetime.now(timezone.utc), records, error, run_id
        ),
        description="update pipeline_runs"
    )


def record_unusable_email(db, received_date, reason: str, filenames: list):
    """Record an email without a usable sales file so it is reported only once."""
    run_id = str(uuid.uuid4())
    start_pipeline_run(db, run_id, metadata={
        "email_received_date": received_date.isoformat(),
        "skip_reason": reason,
        "attachments": filenames,
    })
    complete_pipeline_run(db, run_id, "skipped", records=0)


def load_raw_batch(db, rows: list):
    """Insert a batch of raw sales detail records."""
    tuples = [
        (row["run_id"], row["as_of_date"], row.get("email_received_date"),
         row.get("source_file"), row["data"])
        for row in rows
    ]
    retry_db(
        lambda: db.executemany(
            f'INSERT INTO {SCHEMA_RAW}.raw_sales_detail (run_id, as_of_date, email_received_date, source_file, data) '
            f'VALUES ($1, $2, $3, $4, $5)',
            tuples
        ),
        description="insert raw_sales_detail"
    )


def transform_sales_for_run(db, run_id: str):
    """Transform raw -> staging for a single run_id (inline transform)."""
    from transform import transform_sales_detail
    transform_sales_detail(db, run_id)


def run_sales_pipeline(max_emails: int = 100, reprocess: bool = False):
    """Main Sales by Product/Service pipeline."""
    logger.info(f"\n{'='*60}")
    logger.info(f"Sales by Product/Service Extraction Pipeline")
    logger.info(f"Started: {datetime.now():%Y-%m-%d %H:%M:%S}")
    logger.info(f"{'='*60}\n")

    db = get_db()

    # Get existing received timestamps for dedup
    existing_timestamps = set() if reprocess else get_existing_received_timestamps(db)
    if existing_timestamps:
        logger.info(f"Found {len(existing_timestamps)} existing received timestamps in raw_sales_detail")

    reported = get_reported_timestamps(db)
    alert_cutoff = datetime.now(timezone.utc) - timedelta(days=ALERT_MAX_AGE_DAYS)

    # Gmail authentication
    logger.info("Authenticating with Gmail...")
    service = authenticate()
    logger.info("Gmail authenticated successfully")

    # Search for emails
    logger.info(f"Searching: {GMAIL_QUERY}")
    messages = search_messages(service, GMAIL_QUERY, max_results=max_emails)
    logger.info(f"Found {len(messages)} matching emails")

    if not messages:
        logger.info("No emails found. Nothing to process.")
        return None

    # Process emails (oldest first for chronological loading)
    message_details = []
    for msg in messages:
        details = get_message_details(service, msg["id"])
        message_details.append(details)

    message_details.sort(key=lambda d: d["received_date"])

    total_loaded = 0
    total_skipped = 0
    total_errors = 0
    processed_dates = []
    problems = []
    load_failures = []

    def report_once(received_date, ts: str, reason: str, message: str, filenames: list):
        """Turn the run red for a recent email with no usable file, once per email."""
        if received_date < alert_cutoff or ts in reported:
            return
        problems.append(f"{ts} UTC: {message}")
        try:
            record_unusable_email(db, received_date, reason, filenames)
        except Exception as rec_err:
            logger.error(f"  Could not record the problem (will report again): {rec_err}")

    with tempfile.TemporaryDirectory() as tmp_dir:
        for details in message_details:
            msg_id = details["id"]
            received_date = details["received_date"]
            subject = details["subject"]
            received_ts_str = received_date.strftime("%Y-%m-%d %H:%M:%S")

            logger.info(f"\nProcessing: {subject}")
            logger.info(f"  Received: {received_date:%Y-%m-%d %H:%M:%S UTC}")

            filepath = download_sales_attachment(service, msg_id, tmp_dir)

            if not filepath:
                logger.warning("  No sales attachment found -- skipping")
                total_skipped += 1
                filenames = [p["filename"] for p in details["parts"]]
                report_once(
                    received_date, received_ts_str, "no_sales_attachment",
                    f"no Sales by Product/Service or Sales by Date file attached "
                    f"(found: {', '.join(filenames) or 'none'})", filenames)
                continue

            filename = os.path.basename(filepath)
            logger.info(f"  Downloaded: {filename}")

            # Skip monthly summary files (e.g. "...Detail February 2026.xlsx")
            if _MONTHLY_SUMMARY_RE.search(filename):
                logger.info(f"  SKIPPED -- monthly summary file (not a daily report)")
                total_skipped += 1
                # Record a skipped pipeline run so the scheduler watermark advances
                skip_run_id = str(uuid.uuid4())
                start_pipeline_run(db, skip_run_id, metadata={
                    "source_file": filename,
                    "email_received_date": received_date.isoformat(),
                    "skip_reason": "monthly_summary",
                })
                complete_pipeline_run(db, skip_run_id, "skipped", records=0)
                try:
                    os.remove(filepath)
                except OSError:
                    pass
                continue

            try:
                as_of_date, rows = parse_sales_excel(filepath)
            except Exception as e:
                logger.error(f"  Parse error: {e}")
                report_once(received_date, received_ts_str, "parse_error",
                            f"{filename}: parse error: {e}", [filename])
                total_errors += 1
                continue

            logger.info(f"  As of date: {as_of_date}")
            logger.info(f"  Parsed rows: {len(rows)}")

            if received_ts_str in existing_timestamps:
                logger.info(f"  SKIPPED -- received timestamp {received_ts_str} already loaded (as_of_date={as_of_date})")
                total_skipped += 1
                continue

            if newer_email_loaded(received_date, existing_timestamps, ET_TZ):
                logger.info("  SKIPPED -- a later email of the same day is already loaded")
                total_skipped += 1
                continue

            if not rows:
                logger.error("  No sales rows found in the file -- nothing loaded")
                total_errors += 1
                report_once(received_date, received_ts_str, "no_rows",
                            f"{filename}: no sales rows found (layout changed, or a day without sales)",
                            [filename])
                continue

            run_id = str(uuid.uuid4())
            logger.info(f"  Run ID: {run_id}")

            start_pipeline_run(db, run_id, metadata={
                "as_of_date": str(as_of_date),
                "source_file": filename,
                "email_received_date": received_date.isoformat(),
                "row_count": len(rows),
            })

            try:
                clear_unfinished_rows(db, "raw_sales_detail", received_date)
                for i in range(0, len(rows), LOAD_BATCH_SIZE):
                    batch = rows[i:i + LOAD_BATCH_SIZE]
                    raw_rows = [
                        {
                            "run_id": run_id,
                            "as_of_date": as_of_date,
                            "email_received_date": received_date,
                            "source_file": filename,
                            "data": record,
                        }
                        for record in batch
                    ]
                    load_raw_batch(db, raw_rows)

                logger.info(f"  Loaded {len(rows)} raw records")
                total_loaded += len(rows)

                transform_sales_for_run(db, run_id)

                complete_pipeline_run(db, run_id, "success", records=len(rows))
                existing_timestamps.add(received_ts_str)
                processed_dates.append(f"{received_ts_str} (as_of={as_of_date})")

            except Exception as e:
                logger.error(f"  Load/transform error: {e}")
                complete_pipeline_run(db, run_id, "failed", error=str(e))
                next_step = record_load_failure(db, run_id, "sales_detail_extract", received_date)
                failure = f"{received_ts_str} UTC {filename}: load/transform error, {next_step}: {e}"
                load_failures.append(failure)
                problems.append(failure)
                total_errors += 1

            try:
                os.remove(filepath)
            except OSError:
                pass

    logger.info(f"\n{'='*60}")
    logger.info(f"Sales Detail Pipeline Complete")
    logger.info(f"  Emails processed: {len(message_details)}")
    logger.info(f"  Dates loaded: {len(processed_dates)}")
    logger.info(f"  Total raw records: {total_loaded:,}")
    logger.info(f"  Skipped (dedup): {total_skipped}")
    logger.info(f"  Errors: {total_errors}")
    if processed_dates:
        logger.info(f"  Dates: {', '.join(sorted(processed_dates))}")
    logger.info(f"{'='*60}\n")

    return {"processed": processed_dates, "problems": problems, "load_failures": load_failures}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Extract Sales Detail from Gmail")
    parser.add_argument("--max-emails", type=int, default=100, help="Maximum emails to process (default: 100)")
    parser.add_argument("--reprocess", action="store_true", help="Re-process even if as_of_date already exists")
    args = parser.parse_args()

    run_sales_pipeline(max_emails=args.max_emails, reprocess=args.reprocess)
