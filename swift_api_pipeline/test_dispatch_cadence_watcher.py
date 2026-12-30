# swift_api_pipeline/test_dispatch_cadence_watcher.py
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import dispatch_cadence_watcher as watcher
from dispatch_cadence_watcher import (
    ANY_DISPATCH,
    CHECK_TITLE_MARKERS,
    CHECKS,
    OWN_WORKFLOW,
    WATCHER_TRIGGER,
    build_email,
    decide,
    evaluate,
    load_state,
    newest_matching,
    parse_ts,
    save_state,
)

NOW = datetime(2026, 10, 26, 12, 0, 0, tzinfo=timezone.utc)
DR = "Pipeline: Daily Reports (Rolling)"
UP = "Pipeline: User Priorities"
OPR = "Pipeline: OnPoint Daily Reports"


def newest(any_min, dr_min, up_min):
    def ts(m):
        return None if m is None else NOW - timedelta(minutes=m)
    return {ANY_DISPATCH: ts(any_min), DR: ts(dr_min), UP: ts(up_min)}


# --- evaluate --------------------------------------------------------------

def test_parse_ts_handles_github_z_suffix():
    assert parse_ts("2026-10-26T05:52:59Z") == datetime(2026, 10, 26, 5, 52, 59, tzinfo=timezone.utc)
    assert parse_ts(None) is None


def test_normal_cadence_is_green():
    # Worst normal gaps seen in 30 days: 5.6 min overall, 10 min per heartbeat.
    ages, breaches = evaluate(newest(5.6, 10, 10), NOW)
    assert breaches == []
    assert round(ages[ANY_DISPATCH], 1) == 5.6


def test_threshold_is_strict():
    assert evaluate(newest(30, 30, 30), NOW)[1] == []
    assert evaluate(newest(30.1, 1, 1), NOW)[1] == [ANY_DISPATCH]


def test_full_outage_breaches_every_check():
    # 2026-09-30 shape: the PAT died everywhere at once.
    _, breaches = evaluate(newest(1330, 1330, 1334), NOW)
    assert breaches == sorted([ANY_DISPATCH, DR, UP])


def test_partial_outage_caught_by_heartbeat_only():
    # One Apps Script project's token dead, the other still dispatching:
    # the any-dispatch check stays green but the heartbeat does not.
    _, breaches = evaluate(newest(2, 95, 2), NOW)
    assert breaches == [DR]


def test_no_runs_at_all_is_a_breach():
    ages, breaches = evaluate(newest(None, 3, 3), NOW)
    assert breaches == [ANY_DISPATCH] and ages[ANY_DISPATCH] is None


def test_custom_threshold():
    assert evaluate(newest(12, 1, 1), NOW, threshold_min=10)[1] == [ANY_DISPATCH]


# --- OnPoint Daily Reports (45-min check) ---------------------------------

def with_opr(opr_min, base=(2, 2, 2)):
    nw = newest(*base)
    nw[OPR] = None if opr_min is None else NOW - timedelta(minutes=opr_min)
    return nw


def test_opr_is_watched_on_its_own_workflow():
    assert CHECKS[OPR] == "onpoint-daily-reports.yml"


def test_opr_normal_and_seen_outliers_stay_green():
    # 2026-11-30..12-11: normal 15-20 min, outliers 33.4 and 35.0 min.
    for m in (15, 20, 33.4, 35.0, 45):
        assert evaluate(with_opr(m), NOW)[1] == [], m


def test_opr_dec2_gap_breaches_while_heartbeats_green():
    # 2026-12-02: 68.3 min with no OnPoint dispatch, Rolling still dispatching.
    ages, breaches = evaluate(with_opr(46), NOW)
    assert breaches == [OPR]
    assert evaluate(with_opr(68.3), NOW)[1] == [OPR]


def test_opr_missing_runs_is_a_breach():
    assert evaluate(with_opr(None), NOW)[1] == [OPR]


def test_opr_keeps_its_floor_at_a_lower_manual_threshold():
    # threshold_min=10 tightens the heartbeats, not OnPoint's normal 15-35 min gaps.
    assert evaluate(with_opr(35), NOW, threshold_min=10)[1] == []
    assert evaluate(with_opr(46), NOW, threshold_min=10)[1] == [OPR]
    # A higher manual threshold still raises it.
    assert evaluate(with_opr(50), NOW, threshold_min=60)[1] == []
    assert evaluate(with_opr(61), NOW, threshold_min=60)[1] == [OPR]


def test_opr_runbook_only_when_opr_is_breached():
    nw = with_opr(2, base=(2, 31, 2))
    ages, breaches = evaluate(nw, NOW)
    assert breaches == [DR]
    body = build_email("alert", ages, nw, breaches, NOW)[1]
    assert "ONPOINT_LAST_DISPATCH_MS" not in body
    assert "Rotation map" in body


def test_zero_threshold_applies_to_every_check():
    # threshold_min=0 is the workflow's "exercise the email path" input.
    assert evaluate(with_opr(1), NOW, threshold_min=0)[1] == sorted([ANY_DISPATCH, DR, UP, OPR])
    # Heartbeats keep their 30 min at the default.
    assert evaluate(with_opr(1, base=(2, 31, 2)), NOW)[1] == [DR]


def test_opr_alert_email_names_its_threshold_and_runbook():
    nw = with_opr(68.3)
    ages, breaches = evaluate(nw, NOW)
    subject, body = build_email("alert", ages, nw, breaches, NOW)
    assert "1 check(s)" in subject
    assert f"{OPR} (45 min)" in body
    assert f"[BREACHED] {OPR}: newest run 68 minutes ago" in body
    assert "ONPOINT_LAST_DISPATCH_MS" in body


# --- Watcher trigger (pg_cron, migration 302) ------------------------------

def test_watcher_trigger_is_its_own_workflow():
    assert CHECKS[WATCHER_TRIGGER] == "dispatch-cadence-watch.yml"


def test_any_dispatch_ignores_the_watchers_own_runs():
    # pg_cron starts the watcher by repository_dispatch too. Counted, those runs would keep
    # "any dispatch" green through a full Apps Script outage.
    own = {"path": ".github/workflows/dispatch-cadence-watch.yml",
           "display_title": "Watch: Dispatch Cadence (pg_cron)", "created_at": "2026-10-26T11:59:00Z"}
    other = {"path": ".github/workflows/pipeline-priorities.yml",
             "display_title": "x", "created_at": "2026-10-26T10:00:00Z"}
    ten = datetime(2026, 10, 26, 10, 0, tzinfo=timezone.utc)
    assert newest_matching([own, other], exclude_workflow=OWN_WORKFLOW) == ten
    assert newest_matching([own], exclude_workflow=OWN_WORKFLOW) is None  # none left = breached
    assert newest_matching([own, other], "(pg_cron)") == datetime(2026, 10, 26, 11, 59, tzinfo=timezone.utc)


def test_api_queries(monkeypatch):
    # The all-workflows query looks past the watcher's own runs; one workflow's query does not need to.
    urls = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"workflow_runs": [
            {"path": ".github/workflows/dispatch-cadence-watch.yml", "display_title": "(pg_cron)",
             "created_at": "2026-10-26T11:59:00Z"},
            {"path": ".github/workflows/x.yml", "display_title": "x",
             "created_at": "2026-10-26T10:00:00Z"}]}).encode()

    monkeypatch.setattr(watcher.urllib.request, "urlopen",
                        lambda req, timeout: urls.append(req.full_url) or Resp())
    assert watcher.newest_dispatch_run("o/r", None, "t").hour == 10
    assert watcher.newest_dispatch_run("o/r", OWN_WORKFLOW, "t", "(pg_cron)").hour == 11
    assert all("event=repository_dispatch" in u for u in urls)
    assert "/actions/runs?" in urls[0] and "per_page=30" in urls[0]
    assert "/workflows/dispatch-cadence-watch.yml/runs?" in urls[1]


def test_workflow_and_cron_job_agree():
    root = Path(__file__).resolve().parent
    wf = (root.parent / ".github" / "workflows" / OWN_WORKFLOW).read_text(encoding="utf-8")
    sql = (root / "migrations" / "308_dispatch_cadence_watch_repository_dispatch.sql").read_text(encoding="utf-8")
    assert "types: [dispatch-cadence-watch]" in wf
    assert "github.event.client_payload.source" in wf
    assert '"event_type":"dispatch-cadence-watch"' in sql and '"source":"pg_cron"' in sql
    assert "local-pipeline/dispatches'" in sql


def test_dead_watcher_trigger_is_reported_with_its_runbook():
    nw = newest(2, 2, 2)
    nw[WATCHER_TRIGGER] = NOW - timedelta(minutes=45)
    assert evaluate(nw, NOW)[1] == []
    nw[WATCHER_TRIGGER] = NOW - timedelta(minutes=46)
    ages, breaches = evaluate(nw, NOW)
    assert breaches == [WATCHER_TRIGGER]
    body = build_email("alert", ages, nw, breaches, NOW)[1]
    assert "If Watcher trigger (pg_cron) is breached" in body
    assert "OntelDB Vault secret github_cadence_watch_token" in body  # rotation map
    assert "ONPOINT_LAST_DISPATCH_MS" not in body


def test_trigger_only_breach_does_not_blame_the_apps_script_pat():
    nw = newest(2, 2, 2)
    nw[WATCHER_TRIGGER] = NOW - timedelta(minutes=90)
    ages, breaches = evaluate(nw, NOW)
    subject, body = build_email("alert", ages, nw, breaches, NOW)
    assert subject == "Dispatch cadence: watcher trigger (pg_cron) STOPPED"
    assert "No repository_dispatch run" not in body
    assert "Most likely cause: the GitHub PAT in the Apps Script" not in body
    assert "has not started this watcher within 45 min" in body


def test_dispatch_and_trigger_breach_names_both():
    nw = newest(40, 40, 40)
    nw[WATCHER_TRIGGER] = NOW - timedelta(minutes=90)
    ages, breaches = evaluate(nw, NOW)
    subject, body = build_email("alert", ages, nw, breaches, NOW)
    assert "repository_dispatch runs STOPPED" in subject
    assert "No repository_dispatch run" in body
    assert "Watcher trigger (pg_cron) (45 min)" not in body.split("\n")[1]
    assert "pg_cron trigger of this watcher has stopped too" in body
    assert "Most likely cause: the GitHub PAT in the Apps Script" in body


def test_manual_runs_do_not_count_for_the_trigger():
    assert CHECK_TITLE_MARKERS == {WATCHER_TRIGGER: "(pg_cron)"}
    runs = [
        {"display_title": "Watch: Dispatch Cadence (manual)", "created_at": "2026-10-26T11:59:00Z"},
        {"display_title": "Watch: Dispatch Cadence (pg_cron)", "created_at": "2026-10-26T11:10:00Z"},
    ]
    assert newest_matching(runs, "(pg_cron)") == datetime(2026, 10, 26, 11, 10, tzinfo=timezone.utc)
    assert newest_matching(runs) == datetime(2026, 10, 26, 11, 59, tzinfo=timezone.utc)
    assert newest_matching(runs[:1], "(pg_cron)") is None


# --- decide (no email storm) -----------------------------------------------

def test_healthy_without_state_does_nothing():
    action, state = decide({}, [], NOW)
    assert action == "none" and state == {}


def test_first_breach_alerts_once_then_stays_quiet():
    action, s1 = decide({}, [ANY_DISPATCH], NOW)
    assert action == "alert" and s1["alerting"] and s1["last_email_at"] == NOW.isoformat()
    for minutes in (15, 30, 60, 5 * 60 + 59):
        action, s = decide(s1, [ANY_DISPATCH], NOW + timedelta(minutes=minutes))
        assert action == "none"
        assert s["last_email_at"] == s1["last_email_at"]


def test_reminder_after_six_hours():
    _, s1 = decide({}, [ANY_DISPATCH], NOW)
    later = NOW + timedelta(hours=6)
    action, s2 = decide(s1, [ANY_DISPATCH], later)
    assert action == "remind" and s2["last_email_at"] == later.isoformat()
    action, _ = decide(s2, [ANY_DISPATCH], later + timedelta(minutes=15))
    assert action == "none"


def test_new_check_joining_the_breach_alerts_again():
    _, s1 = decide({}, [DR], NOW)
    action, s2 = decide(s1, sorted([ANY_DISPATCH, DR, UP]), NOW + timedelta(minutes=15))
    assert action == "alert"
    # Shrinking (partial recovery) is quiet, and keeps the alerting state.
    action, s3 = decide(s2, [DR], NOW + timedelta(minutes=30))
    assert action == "none" and s3["alerting"] and s3["breached"] == [DR]


def test_recovery_sends_one_email_then_silence():
    _, s1 = decide({}, [ANY_DISPATCH], NOW)
    action, s2 = decide(s1, [], NOW + timedelta(hours=1))
    assert action == "recover" and s2["alerting"] is False
    action, s3 = decide(s2, [], NOW + timedelta(hours=1, minutes=15))
    assert action == "none" and s3 == s2


def test_breach_after_recovery_alerts_again():
    _, s1 = decide({}, [ANY_DISPATCH], NOW)
    _, s2 = decide(s1, [], NOW + timedelta(hours=1))
    action, _ = decide(s2, [ANY_DISPATCH], NOW + timedelta(hours=1, minutes=15))
    assert action == "alert"


# --- email + state file ----------------------------------------------------

def test_alert_email_names_breaches_and_converts_to_et():
    nw = newest(1330, 1330, 2)
    ages, breaches = evaluate(nw, NOW)
    subject, body = build_email("alert", ages, nw, breaches, NOW)
    assert "STOPPED" in subject and "2 check(s)" in subject
    assert "[BREACHED] Any dispatch-triggered workflow" in body
    assert f"[ok] {UP}" in body
    assert "22.2 hours ago" in body
    assert "08:00 AM ET" in body  # 12:00 UTC on 2026-10-26 = 08:00 EDT
    assert "GITHUB_TOKEN" in body


def test_recovery_email_has_no_runbook():
    nw = newest(2, 2, 2)
    ages, breaches = evaluate(nw, NOW)
    subject, body = build_email("recover", ages, nw, breaches, NOW)
    assert "recovered" in subject and "RECOVERED" in body
    assert "Rotation map" not in body


def test_state_round_trip_and_missing_or_corrupt_file(tmp_path):
    p = tmp_path / "sub" / "state.json"
    assert load_state(str(p)) == {}
    state = {"alerting": True, "breached": [DR], "last_email_at": NOW.isoformat()}
    save_state(str(p), state)
    assert load_state(str(p)) == state
    p.write_text("{not json", encoding="utf-8")
    assert load_state(str(p)) == {}
    assert load_state(None) == {}
    json.dumps(state)  # state stays JSON-serialisable
