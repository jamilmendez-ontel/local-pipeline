#!/usr/bin/env python3
"""Roster gap watcher — detect people missing from the employee reference,
self-heal what the data supports, and ping Jamil on Google Chat for the rest.

What it does each run:
    1. Finds emp_ids that SUBMITTED daily reports recently but have no
       reference.ref_employees row (new hires nobody added to the roster sheet).
    2. For each, infers what the warehouse supports — display name (from the
       task asset name), timer email, hire date (first timer entry / first
       submitted work date), carrier group (from approver-group routing) —
       and APPENDS a row to the roster Google Sheet, then runs the employee
       sync so ref_employees picks it up immediately. Fields it cannot infer
       (position, legal name, employment status, ...) are left blank for HR;
       filling them in the sheet flows to the DB on the next sync.
    3. Finds recent timer emails that match no roster email (identity
       mismatches like ronald@ vs ton@). These cannot be fixed automatically.
    4. Posts one Google Chat message summarizing 2+3 and asking for the
       missing info (same Chat REST API pattern as the Open Items report;
       posts as the notifier user). Silent when there is nothing to report.

Usage:
    python roster_gap_watcher.py            # dry run: print, change nothing
    python roster_gap_watcher.py --apply    # append + sync + chat
    python roster_gap_watcher.py --apply --no-chat
    ROSTER_WATCH_CHAT_SPACE=spaces/XXX ...  # target space (dormant if unset)
"""

import argparse
import os
import pickle
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from googleapiclient.discovery import build

from config import get_logger, get_db, close_db, retry_db, setup_logging
from sync_employees import SHEET_ID, read_sheet, sync
from sheets_client import authenticate_sheets, get_modified_time

# Only sync once the HR sheet's edits have settled this many minutes, so we never act
# on a mid-edit state (e.g. a row momentarily deleted while HR reorganizes).
SETTLE_MINUTES = 5

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

setup_logging()
logger = get_logger("roster_gap_watcher")

_BASE_DIR = Path(__file__).parent
CREDENTIALS_DIR = _BASE_DIR / "gmail_credentials"
SHEETS_RW_TOKEN = CREDENTIALS_DIR / "sheets_rw_token.pickle"
CHAT_TOKEN = CREDENTIALS_DIR / "chat_token.pickle"

LOOKBACK_DAYS = 14

# Sheet column order (must match the roster sheet header row).
SHEET_COLUMNS = [
    "emp_id", "last_name", "first_name", "middle_name", "full_name",
    "nickname", "email", "position", "role2", "carrier", "carrier_group",
    "cluster", "division", "sub_division", "work_schedule", "shift_schedule",
    "employment_status", "hire_date", "is_active", "resignation_date",
    "effective_date", "change_reason",
]

# Approver-group routing -> roster carrier_group values.
CARRIER_GROUP_BY_APPROVER = {
    "CG1": "CG1 - Verizon",
    "CG2": "CG2 - AT&T/DISH",
    "CG3": "CG3 - TMO/USCC",
}


def _load_token(path: Path):
    # Safe: these pickles are OAuth tokens we minted ourselves; same convention
    # as every other token in gmail_credentials/.
    with open(path, "rb") as f:
        return pickle.load(f)


def find_missing_reporters(db):
    """emp_ids with recently submitted reports but no ref_employees row."""
    return retry_db(lambda: db.fetch(
        """
        SELECT t.emp_id,
               MAX(t.asset_name) AS asset_name,
               (SELECT MIN(s.work_date) FROM data_staging.stg_daily_reports s
                WHERE s.emp_id = t.emp_id AND s.submitted_on IS NOT NULL) AS first_submitted_wd,
               MAX(t.submitted_on) AS last_submitted,
               COUNT(*) FILTER (WHERE t.submitted_on IS NOT NULL) AS submitted_count
        FROM data_staging.stg_daily_reports t
        LEFT JOIN reference.ref_employees e ON e.emp_id = t.emp_id
        WHERE e.emp_id IS NULL
          AND t.emp_id IS NOT NULL
          AND t.submitted_on >= now() - ($1 || ' days')::interval
        GROUP BY t.emp_id
        ORDER BY t.emp_id
        """,
        str(LOOKBACK_DAYS),
    ))


# OnPoint users who filed a daily report recently but whose email matches no roster
# email. Their reports cannot be tied to an employee, so DRMC does not show them.
# OnPoint has no employee ID, so these are reported for HR to add, never appended.
UNMAPPED_ONPOINT_FILERS_SQL = """
SELECT u.email, u.name AS user_name, count(*) AS reports, max(r.report_date) AS last_report
FROM data_staging.stg_onpoint_daily_reports r
JOIN data_staging.stg_onpoint_users u ON u.user_id = r.user_id
WHERE r.report_date >= current_date - ($1 || ' days')::interval
  AND (r.self_reported_hours IS NOT NULL OR r.submitted_at IS NOT NULL)
  AND NOT EXISTS (SELECT 1 FROM reference.ref_employee_emails ea WHERE lower(ea.email) = u.email)
  AND NOT EXISTS (SELECT 1 FROM reference.ref_employees re WHERE lower(re.email) = u.email)
GROUP BY u.email, u.name
ORDER BY max(r.report_date) DESC, u.email
"""


def find_unmapped_onpoint_filers(db):
    """OnPoint users filing reports with no roster email (see UNMAPPED_ONPOINT_FILERS_SQL)."""
    return retry_db(lambda: db.fetch(UNMAPPED_ONPOINT_FILERS_SQL, str(LOOKBACK_DAYS)))


def find_orphan_timer_emails(db):
    """Recent timer emails that match no roster email (identity mismatches)."""
    return retry_db(lambda: db.fetch(
        """
        WITH current_emp AS (
            SELECT DISTINCT ON (emp_id) lower(email) AS email
            FROM reference.ref_employees
            ORDER BY emp_id, effective_date DESC
        )
        SELECT lower(t.user_email) AS email,
               MAX(t.user_name) AS user_name,
               COUNT(*) AS entries,
               MIN(t.start_time)::date AS first_entry,
               MAX(t.start_time)::date AS last_entry
        FROM data_staging.stg_timer_activities_clean t
        WHERE t.start_time >= now() - ($1 || ' days')::interval
          AND t.user_email LIKE '%@%'
          AND lower(t.user_email) NOT IN
              (SELECT email FROM current_emp WHERE email IS NOT NULL)
        GROUP BY lower(t.user_email)
        ORDER BY last_entry DESC
        """,
        str(LOOKBACK_DAYS),
    ))


def infer_carrier_group(db, emp_id: str):
    """Carrier group from 'Daily Report Approvers - CGx' routing, if any."""
    row = retry_db(lambda: db.fetchrow(
        """
        SELECT assigned_approver, COUNT(*) AS n
        FROM data_staging.stg_daily_reports
        WHERE emp_id = $1 AND assigned_approver LIKE 'Daily Report Approvers - CG%'
        GROUP BY assigned_approver ORDER BY n DESC LIMIT 1
        """,
        emp_id,
    ))
    if not row:
        return ""
    code = row["assigned_approver"].rsplit(" ", 1)[-1]  # "CG3"
    return CARRIER_GROUP_BY_APPROVER.get(code, "")


def display_name_from_asset(asset_name: str, emp_id: str) -> str:
    """Mirror the analytics view's fallback: '<Name>_<emp_id>' -> '<Name>'."""
    if asset_name and emp_id and asset_name.endswith(f"_{emp_id}"):
        return asset_name[: -(len(emp_id) + 1)]
    return ""


def match_timer_identity(db, display_name: str):
    """Find a timer email whose user_name equals the display name (exact,
    case-insensitive). Returns (email, first_entry_date) or ("", None)."""
    if not display_name:
        return "", None
    row = retry_db(lambda: db.fetchrow(
        """
        SELECT lower(user_email) AS email, MIN(start_time)::date AS first_entry
        FROM data_staging.stg_timer_activities_clean
        WHERE lower(trim(user_name)) = lower(trim($1))
          AND user_email LIKE '%@%'
        GROUP BY lower(user_email)
        ORDER BY MAX(start_time) DESC
        LIMIT 1
        """,
        display_name,
    ))
    if not row:
        return "", None
    return row["email"], row["first_entry"]


def build_sheet_row(db, gap) -> dict:
    """Assemble a best-effort roster row for one missing reporter."""
    emp_id = gap["emp_id"]
    name = display_name_from_asset(gap["asset_name"] or "", emp_id)
    email, first_timer = match_timer_identity(db, name)

    hire_candidates = [d for d in (first_timer, gap["first_submitted_wd"]) if d]
    hire = min(hire_candidates) if hire_candidates else None
    hire_str = f"{hire.month}/{hire.day}/{hire.year}" if hire else ""

    parts = name.split()
    row = {c: "" for c in SHEET_COLUMNS}
    row.update({
        "emp_id": emp_id,
        "last_name": parts[-1] if len(parts) > 1 else "",
        "first_name": " ".join(parts[:-1]) if len(parts) > 1 else name,
        "full_name": name or f"Unknown ({emp_id})",
        "nickname": parts[0] if parts else "",
        "email": email,
        "carrier_group": infer_carrier_group(db, emp_id),
        "hire_date": hire_str,
        "is_active": "TRUE",
        "effective_date": hire_str,
        "change_reason": f"Auto-added by roster watcher {date.today().isoformat()} - needs HR completion",
    })
    return row


def append_rows_to_sheet(rows: list) -> None:
    """Append roster rows to the sheet via the Sheets API (RW token)."""
    creds = _load_token(SHEETS_RW_TOKEN)
    svc = build("sheets", "v4", credentials=creds)
    values = [[r[c] for c in SHEET_COLUMNS] for r in rows]
    svc.spreadsheets().values().append(
        spreadsheetId=SHEET_ID,
        range="A1",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": values},
    ).execute()
    logger.info(f"Appended {len(values)} row(s) to roster sheet")


def _chat_safe(value, limit: int = 80) -> str:
    """Names and emails come from people (roster sheet, OnPoint profile, timers). Google Chat
    turns <url|text> into a link and *_~` into formatting, so strip those and cap the length."""
    text = " ".join(str(value or "").split())
    text = "".join(ch for ch in text if ch not in "<>|*_~`")
    return text[:limit]


def _chat_email(value) -> str:
    """An email exactly as typed (underscores kept: HR must copy it), in Chat code style so _ cannot
    become italics. Only address characters are kept, so it cannot carry a link or leave the code span."""
    text = "".join(ch for ch in str(value or "") if ch.isalnum() or ch in "._%+-@")[:120]
    return f"`{text}`" if text else ""


def build_chat_text(gaps: list, mismatches: list, resigned: list = None, onpoint_unmapped: list = None) -> str:
    resigned = resigned or []
    onpoint_unmapped = onpoint_unmapped or []
    lines = ["*Roster watcher*"]
    if gaps:
        lines.append("")
        lines.append(f"{len(gaps)} employee(s) submitting reports but MISSING from the HR "
                     f"roster — please add them to the roster sheet so they sync:")
        for r in gaps:
            known = ", ".join(filter(None, [
                _chat_email(r["email"]) or None,
                _chat_safe(r["carrier_group"]) or None,
                f"hired {r['hire_date']}" if r["hire_date"] else None,
            ]))
            lines.append(f"- {_chat_safe(r['full_name'])} ({_chat_safe(r['emp_id'])})" + (f" | {known}" if known else ""))
    if resigned:
        lines.append("")
        lines.append(f"{len(resigned)} employee(s) set INACTIVE (removed from the HR active roster):")
        for e in resigned:
            lines.append(f"- {_chat_safe(e.get('full_name', ''))} ({_chat_safe(e.get('emp_id', ''))})"
                         + (f" ({_chat_email(e.get('email'))})" if e.get('email') else ""))
    if onpoint_unmapped:
        lines.append("")
        lines.append(f"{len(onpoint_unmapped)} OnPoint user(s) filing daily reports with an email on no roster row "
                     f"(add them to the roster sheet, or fix the email, so DRMC shows their reports):")
        for o in onpoint_unmapped:
            lines.append(f"- {_chat_safe(o['user_name'] or o['email'])} ({_chat_email(o['email'])}) | {o['reports']} report(s), last {o['last_report']}")
    if mismatches:
        lines.append("")
        lines.append("Timer emails that match no roster email (fix the roster sheet email):")
        for m in mismatches:
            lines.append(
                f"- {_chat_safe(m['user_name'])} ({_chat_email(m['email'])}) | {m['entries']} entries, last {m['last_entry']}"
            )
    return "\n".join(lines)


def post_chat(text: str) -> None:
    space = os.environ.get("ROSTER_WATCH_CHAT_SPACE", "").strip()
    if not space:
        logger.info("ROSTER_WATCH_CHAT_SPACE unset; skipping chat")
        return
    creds = _load_token(CHAT_TOKEN)
    chat = build("chat", "v1", credentials=creds)
    chat.spaces().messages().create(parent=space, body={"text": text}).execute()
    logger.info(f"Posted chat to {space}")


def roster_changed_since_last_sync(db):
    """Return (should_sync, modified_time, reason). Only sync when the HR sheet was
    modified since our last sync AND edits have settled (> SETTLE_MINUTES old)."""
    creds = authenticate_sheets()
    mt_str = get_modified_time(creds, SHEET_ID)
    if not mt_str:
        return True, None, "could not read sheet modifiedTime; syncing to be safe"
    mt = datetime.fromisoformat(mt_str.replace("Z", "+00:00"))
    age_min = (datetime.now(timezone.utc) - mt).total_seconds() / 60
    if age_min < SETTLE_MINUTES:
        return False, mt, (f"sheet edited {age_min:.1f}m ago (<{SETTLE_MINUTES}m); "
                           "waiting for edits to settle")
    rows = retry_db(
        lambda: db.fetch(
            "SELECT last_modified_time FROM pipeline.sheet_sync_state WHERE sheet_id=$1",
            SHEET_ID,
        ),
        description="read sheet sync watermark",
    ) or []
    last = rows[0]["last_modified_time"] if rows else None
    if last and mt <= last:
        return False, mt, "no roster changes since last sync"
    return True, mt, "roster changed since last sync"


def update_sync_watermark(db, modified_time):
    retry_db(
        lambda: db.execute(
            "INSERT INTO pipeline.sheet_sync_state (sheet_id, last_modified_time, last_synced_at, updated_at) "
            "VALUES ($1,$2,NOW(),NOW()) "
            "ON CONFLICT (sheet_id) DO UPDATE SET last_modified_time=EXCLUDED.last_modified_time, "
            "last_synced_at=NOW(), updated_at=NOW()",
            SHEET_ID, modified_time,
        ),
        description="update sheet sync watermark",
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                    help="Append to sheet, run sync, and post chat (default: dry run)")
    ap.add_argument("--no-chat", action="store_true", help="Skip the chat post")
    args = ap.parse_args()

    db = get_db()
    try:
        gaps = find_missing_reporters(db)
        rows = [build_sheet_row(db, g) for g in gaps]
        mismatches = find_orphan_timer_emails(db)
        # Emails the appends will absorb are not mismatches.
        absorbed = {r["email"] for r in rows if r["email"]}
        mismatches = [m for m in mismatches if m["email"] not in absorbed]

        print(f"Missing reporters (last {LOOKBACK_DAYS}d): {len(rows)}")
        for r in rows:
            print(f"  {r['emp_id']} | {r['full_name']} | {r['email'] or 'no email'}"
                  f" | {r['carrier_group'] or 'no CG'} | hired {r['hire_date'] or '?'}")
        onpoint_unmapped = find_unmapped_onpoint_filers(db)
        print(f"OnPoint filers with no roster email (last {LOOKBACK_DAYS}d): {len(onpoint_unmapped)}")
        for o in onpoint_unmapped:
            print(f"  {o['user_name']} <{o['email']}> {o['reports']} report(s), last {o['last_report']}")
        print(f"Orphan timer emails: {len(mismatches)}")
        for m in mismatches:
            print(f"  {m['user_name']} <{m['email']}> last {m['last_entry']}")

        # HR owns the authoritative "Active Employee Information" roster now, so we
        # report gaps for HR to add (rather than writing to their sheet) and sync their
        # adds/edits and departures (absent from the active roster -> is_active=false)
        # into the DB. The sync is change-gated on the sheet's Drive modifiedTime, so a
        # daily run is a cheap no-op when nothing changed and never acts mid-edit.
        should_sync, modified_time, reason = roster_changed_since_last_sync(db)
        print(f"Roster sheet check: {reason}")

        resigned = []
        if not args.apply:
            print("\nDry run; use --apply to sync the HR roster -> DB.")
            sync(db, read_sheet(), effective_date=date.today(), apply=False)
            return

        if should_sync:
            summary = sync(db, read_sheet(), effective_date=date.today(), apply=True)
            resigned = summary.get("resigned", []) if summary else []
            update_sync_watermark(db, modified_time)

        if not rows and not mismatches and not resigned and not onpoint_unmapped:
            print("No gaps, mismatches, or departures; nothing to report.")
            return

        if not args.no_chat:
            post_chat(build_chat_text(rows, mismatches, resigned, onpoint_unmapped))
    finally:
        close_db()


if __name__ == "__main__":
    main()
