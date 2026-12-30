# swift_api_pipeline/tests/test_january_onpoint_sources.py
"""Swift's daily report rows end 2026-12-31. These jobs must also read OnPoint (offline, no DB)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def test_last_working_day_reads_onpoint_approvals_too():
    import sync_employees as m
    assert "data_staging.stg_daily_reports" in m.LAST_APPROVED_DAY_SQL
    assert "analytics.v_onpoint_daily_reports" in m.LAST_APPROVED_DAY_SQL
    assert "onpoint_status = 'approved'" in m.LAST_APPROVED_DAY_SQL


def test_period_check_counts_filed_reports_from_both_sources():
    import run_daily_reports as m
    sql = m.PERIOD_STATUS_SQL
    assert "analytics.v_daily_report_approvals" in sql and "stg_daily_reports" not in sql
    assert "source = 'onpoint' OR task_status <> 'pending'" in sql


def test_roster_chat_lists_onpoint_filers_with_no_roster_email():
    import roster_gap_watcher as m
    text = m.build_chat_text([], [], [], [{"user_name": "New Hire", "email": "new.hire@ontel.co", "reports": 3, "last_report": "2027-01-05"}])
    assert "1 OnPoint user(s) filing daily reports" in text
    assert "New Hire (`new.hire@ontel.co`) | 3 report(s), last 2027-01-05" in text
    assert m.build_chat_text([], [], []) == "*Roster watcher*"


def test_chat_text_cannot_carry_links_or_formatting_from_a_name():
    import roster_gap_watcher as m
    text = m.build_chat_text([], [], [], [{"user_name": "<https://evil.example|Click> *me*\nnext", "email": "x@ontel.co", "reports": 1, "last_report": "2027-01-05"}])
    line = text.splitlines()[-1]
    assert "<" not in line and ">" not in line and "*" not in line and "|" not in line.split(" | ")[0]
    assert "https://evil.example" in line and "\n" not in line


def test_chat_keeps_underscores_in_emails_and_shows_them_as_code():
    import roster_gap_watcher as m
    text = m.build_chat_text([], [{"user_name": "First Last", "email": "first_last@ontel.co", "entries": 2, "last_entry": "2027-01-04"}], [],
                             [{"user_name": "New_Hire", "email": "new_hire@ontel.co", "reports": 1, "last_report": "2027-01-05"}])
    assert "(`first_last@ontel.co`)" in text and "(`new_hire@ontel.co`)" in text
    assert "NewHire" in text  # names still lose _


def test_an_email_cannot_carry_a_link_or_break_out_of_code():
    import roster_gap_watcher as m
    assert m._chat_email("<https://evil.example|x>`*@ontel.co") == "`httpsevil.examplex@ontel.co`"
    assert m._chat_email(None) == ""
