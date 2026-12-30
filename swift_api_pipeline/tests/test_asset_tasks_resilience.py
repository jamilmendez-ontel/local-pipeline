# swift_api_pipeline/tests/test_asset_tasks_resilience.py
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from pipeline_notifier import PipelineOutcome
from extract_asset_tasks import detect_abnormal_counts, ABNORMAL_DROP_PCT, MAX_RETRY_ROUNDS
from base_extractor import BaseExtractor


def test_outcome_clean_when_no_problems():
    o = PipelineOutcome(run_id="r1")
    assert o.is_clean() is True
    assert o.email_status() == "SUCCESS"


def test_outcome_partial_takes_precedence_over_abnormal():
    o = PipelineOutcome(run_id="r1", failed_projects=["TS19"], abnormal_projects=["TS13"])
    assert o.is_clean() is False
    assert o.email_status() == "PARTIAL FAILURE"


def test_outcome_abnormal_when_only_counts_off():
    o = PipelineOutcome(run_id="r1", abnormal_projects=["TS13"])
    assert o.is_clean() is False
    assert o.email_status() == "ABNORMAL ROW COUNT"


def test_new_project_zero_rows_with_no_baseline_is_clean():
    # A brand-new project (e.g. TS20 on 2026-08-11) legitimately has no tasks
    # yet; without a baseline there is nothing to have "lost".
    assert detect_abnormal_counts({"TS20": 0}, {}) == []


def test_zero_rows_with_positive_baseline_is_abnormal():
    # A project that HAD rows and now returns 0 is the real alarm.
    assert detect_abnormal_counts({"TS13": 0}, {"TS13": 1000}) == ["TS13"]


def test_zero_rows_with_zero_baseline_is_clean():
    # New project still empty on later runs (baseline persisted as 0).
    assert detect_abnormal_counts({"TS20": 0}, {"TS20": 0}) == []


def test_no_baseline_nonzero_is_skipped():
    assert detect_abnormal_counts({"TS13": 100}, {}) == []


def test_drop_beyond_tolerance_is_abnormal():
    # baseline 1000, current 850 -> 15% drop > 10%
    assert detect_abnormal_counts({"TS13": 850}, {"TS13": 1000}) == ["TS13"]


def test_small_dip_within_tolerance_is_clean():
    # baseline 1000, current 950 -> 5% drop <= 10%
    assert detect_abnormal_counts({"TS13": 950}, {"TS13": 1000}) == []


def test_exact_threshold_boundary_is_clean():
    # baseline 1000, current 900 == exactly 10% drop; strict "<" means NOT abnormal
    assert detect_abnormal_counts({"TS13": 900}, {"TS13": 1000}) == []


def test_growth_is_clean():
    assert detect_abnormal_counts({"TS13": 1200}, {"TS13": 1000}) == []


def test_multiple_projects_sorted():
    cur = {"TS19": 0, "TS13": 100, "TS16": 50}
    base = {"TS19": 500, "TS13": 100, "TS16": 1000}
    # TS19 zero -> abnormal; TS16 50 vs 1000 -> abnormal; TS13 flat -> clean
    assert detect_abnormal_counts(cur, base) == ["TS16", "TS19"]


def test_constants():
    assert MAX_RETRY_ROUNDS == 3
    assert ABNORMAL_DROP_PCT == 0.10


# ---------------------------------------------------------------------------
# Task 3: persist per-project counts to pipeline_runs.metadata + baseline reader
# ---------------------------------------------------------------------------

class _FakeDB:
    def __init__(self, prev_row=None):
        self.executed = []          # list of (sql, params)
        self.executed_fetchrow = [] # list of (sql, params)
        self._prev_row = prev_row

    def execute(self, sql, *params):
        self.executed.append((sql, params))

    def fetchrow(self, sql, *params):
        self.executed_fetchrow.append((sql, params))
        return self._prev_row


def _make_extractor(fake_db):
    ex = BaseExtractor.__new__(BaseExtractor)   # bypass __init__/network
    ex.db = fake_db
    ex._pipeline_name = "asset_tasks_extract"
    ex.run_id = "run-current"
    return ex


def test_complete_pipeline_run_merges_project_counts_into_metadata():
    db = _FakeDB()
    ex = _make_extractor(db)
    ex.complete_pipeline_run("success", 100, error=None, project_counts={"TS13": 100})
    sql, params = db.executed[-1]
    assert "metadata" in sql and "::jsonb" in sql
    assert "WHERE run_id = $6" in sql
    assert len(params) == 6
    # A dict: the jsonb codec encodes it. A json string was encoded twice, which turned
    # metadata into an array and silenced the drop alarm.
    assert params[4] == {"project_counts": {"TS13": 100}, "kept_project_dids": []}
    assert params[5] == "run-current"


def test_complete_pipeline_run_records_the_kept_projects():
    db = _FakeDB()
    _make_extractor(db).complete_pipeline_run(
        "success", 100, project_counts={"TS13": 100}, kept_project_dids=["-b", "-a"])
    assert db.executed[-1][1][4]["kept_project_dids"] == ["-a", "-b"]


def test_get_previous_project_counts_parses_metadata():
    db = _FakeDB(prev_row={"records_extracted": 900,
                           "project_counts": {"TS13": 500, "TS16": 400}})
    ex = _make_extractor(db)
    counts, total = ex.get_previous_project_counts()
    assert counts == {"TS13": 500, "TS16": 400}
    assert total == 900
    fsql, fparams = db.executed_fetchrow[-1]
    assert "status = 'success'" in fsql
    assert "run_id <> $2" in fsql
    assert fparams[0] == "asset_tasks_extract"
    assert fparams[1] == "run-current"


def test_get_previous_project_counts_handles_no_prior_run():
    ex = _make_extractor(_FakeDB(prev_row=None))
    assert ex.get_previous_project_counts() == ({}, 0)


# ---------------------------------------------------------------------------
# Task 4: _retry_loop — 3-round retry with rest between rounds
# ---------------------------------------------------------------------------
from extract_asset_tasks import _retry_loop


def test_retry_loop_recovers_in_round_two():
    calls = []
    def retry_once(failed):
        calls.append(list(failed))
        return [] if len(calls) >= 2 else list(failed)  # all recover on round 2
    still = _retry_loop(retry_once, ["TS19"], max_rounds=3, wait_seconds=0, sleep=lambda s: None)
    assert still == []
    assert len(calls) == 2  # stopped early, did not run round 3


def test_retry_loop_exhausts_rounds_when_never_recovers():
    calls = []
    def retry_once(failed):
        calls.append(list(failed))
        return list(failed)  # never recovers
    still = _retry_loop(retry_once, ["TS19"], max_rounds=3, wait_seconds=0, sleep=lambda s: None)
    assert still == ["TS19"]
    assert len(calls) == 3  # all 3 rounds run, no more, no fewer


def test_retry_loop_no_failures_does_nothing():
    def retry_once(failed):
        raise AssertionError("should not be called")
    assert _retry_loop(retry_once, [], wait_seconds=0, sleep=lambda s: None) == []


# ---------------------------------------------------------------------------
# Task 5: run_asset_task_pipeline returns PipelineOutcome (not bare run-id string)
# ---------------------------------------------------------------------------
import inspect
import extract_asset_tasks as eat


def test_extract_returns_pipeline_outcome_contract():
    # Source-level guard: the success and partial paths must return a PipelineOutcome,
    # not a bare run-id string, so the notifier can classify the run.
    src = inspect.getsource(eat.run_asset_task_pipeline)
    assert "PipelineOutcome(" in src
    assert "return str(extractor.run_id)" not in src


# ---------------------------------------------------------------------------
# Task 6: three-way run_pipeline_with_notification
# ---------------------------------------------------------------------------
import importlib


def _patch_notify(monkeypatch):
    main = importlib.import_module("main")
    sent = {}
    monkeypatch.setattr(main, "snapshot_row_counts", lambda tables=None, **kwargs: {})
    def fake_send(**kwargs):
        sent["overall_status"] = kwargs.get("overall_status")
    monkeypatch.setattr(main, "send_pipeline_email", fake_send)
    return main, sent


def test_degraded_outcome_sends_partial_email_and_does_not_raise(monkeypatch):
    main, sent = _patch_notify(monkeypatch)
    from pipeline_notifier import PipelineOutcome
    def func():
        return PipelineOutcome(run_id="r1", failed_projects=["TS19"])
    result = main.run_pipeline_with_notification(func, "asset_tasks", send_email=True,
                                                 email_on_success=True)
    assert result is True
    assert sent["overall_status"] == "PARTIAL FAILURE"


def test_clean_outcome_sends_success(monkeypatch):
    main, sent = _patch_notify(monkeypatch)
    from pipeline_notifier import PipelineOutcome
    def func():
        return PipelineOutcome(run_id="r1")
    main.run_pipeline_with_notification(func, "asset_tasks", send_email=True)
    assert sent["overall_status"] == "SUCCESS"


def test_legacy_none_return_still_success(monkeypatch):
    main, sent = _patch_notify(monkeypatch)
    main.run_pipeline_with_notification(lambda: None, "some_pipeline", send_email=True)
    assert sent["overall_status"] == "SUCCESS"


def test_degraded_outcome_no_email_when_send_email_false(monkeypatch):
    main, sent = _patch_notify(monkeypatch)
    from pipeline_notifier import PipelineOutcome
    def func():
        return PipelineOutcome(run_id="r1", failed_projects=["TS19"])
    result = main.run_pipeline_with_notification(func, "asset_tasks", send_email=False)
    assert result is True
    assert "overall_status" not in sent  # email must not fire


def test_abnormal_outcome_sends_abnormal_email_and_does_not_raise(monkeypatch):
    main, sent = _patch_notify(monkeypatch)
    from pipeline_notifier import PipelineOutcome
    def func():
        return PipelineOutcome(run_id="r1", abnormal_projects=["TS19"])
    result = main.run_pipeline_with_notification(func, "asset_tasks", send_email=True)
    assert result is True
    assert sent["overall_status"] == "ABNORMAL ROW COUNT"


def test_clean_outcome_no_email_when_email_on_success_false(monkeypatch):
    main, sent = _patch_notify(monkeypatch)
    from pipeline_notifier import PipelineOutcome
    def func():
        return PipelineOutcome(run_id="r1")
    main.run_pipeline_with_notification(func, "asset_tasks", send_email=True, email_on_success=False)
    assert "overall_status" not in sent  # clean SUCCESS suppressed when email_on_success=False


# ---------------------------------------------------------------------------
# clear_old_raw_data: one guarded DELETE per project (2026-12-09 Disk IO review)

from extract_asset_tasks import AssetTaskExtractor, _status_rowcount


class _GuardDB:
    """Fake db whose execute_guarded mimics the transaction: the accept
    callback sees 'DELETE <old_rows>' and the call reports commit/rollback."""
    def __init__(self, old_rows_by_did):
        self.old = dict(old_rows_by_did)
        self.calls = []        # (sql, params, committed)
        self.counts = 0        # any separate COUNT(*) would land in fetchval

    def execute_guarded(self, sql, *params, accept, statement_timeout=None):
        status = f"DELETE {self.old.get(params[0], 0)}"
        ok = bool(accept(status))
        if ok:
            self.old[params[0]] = 0
        self.calls.append((sql, params, ok))
        return ok, status

    def fetchval(self, *a, **k):
        self.counts += 1
        raise AssertionError("cleanup must not run a separate COUNT(*)")


def _cleanup_extractor(db):
    ex = AssetTaskExtractor.__new__(AssetTaskExtractor)
    ex.db = db
    ex.run_id = "run-current"
    return ex


PROJECTS = [{"project_name": "TS13", "project_did": "d13"},
            {"project_name": "TS14", "project_did": "d14"}]


def test_status_rowcount_parses_and_fails_safe():
    assert _status_rowcount("DELETE 41234") == 41234
    assert _status_rowcount("DELETE 0") == 0
    assert _status_rowcount(None) == -1
    assert _status_rowcount("garbage") == -1


def test_cleanup_commits_when_new_meets_threshold():
    db = _GuardDB({"d13": 1000})
    skipped = _cleanup_extractor(db).clear_old_raw_data(PROJECTS[:1], {"TS13": 900}, [])
    assert skipped == []
    sql, params, ok = db.calls[0]
    assert ok and params == ("d13", "run-current")
    assert sql.startswith("DELETE FROM") and "run_id != $2" in sql
    assert db.counts == 0


def test_cleanup_rolls_back_below_threshold_and_keeps_old_rows():
    db = _GuardDB({"d13": 1000})
    skipped = _cleanup_extractor(db).clear_old_raw_data(PROJECTS[:1], {"TS13": 899}, [])
    assert db.calls[0][2] is False
    assert db.old["d13"] == 1000                       # rolled back
    assert skipped == [("TS13", "below threshold (899/1000)", 899)]


def test_cleanup_with_no_old_rows_commits():
    db = _GuardDB({})
    assert _cleanup_extractor(db).clear_old_raw_data(PROJECTS[:1], {"TS13": 5}, []) == []
    assert db.calls[0][2] is True


def test_cleanup_unreadable_status_never_commits():
    ex = _cleanup_extractor(_GuardDB({}))
    assert ex._cleanup_allowed(10, -1) is False


def test_cleanup_each_project_judged_on_its_own():
    db = _GuardDB({"d13": 1000, "d14": 1000})
    skipped = _cleanup_extractor(db).clear_old_raw_data(PROJECTS, {"TS13": 950, "TS14": 100}, [])
    assert [c[2] for c in db.calls] == [True, False]
    assert [s[0] for s in skipped] == ["TS14"]


def test_cleanup_skips_failed_and_zero_row_projects_without_touching_db():
    db = _GuardDB({"d13": 1000, "d14": 1000})
    skipped = _cleanup_extractor(db).clear_old_raw_data(PROJECTS, {"TS13": 950, "TS14": 0}, ["TS13"])
    assert db.calls == []
    assert {s[0] for s in skipped} == {"TS13", "TS14"}
