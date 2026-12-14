"""A project the extract did not load in full keeps its staging rows."""

import inspect

import pytest

import extract_asset_tasks
import transform


class FakeDB:
    def __init__(self, kept, assets=()):
        self.kept, self.assets = kept, list(assets)
        self.calls = []

    def fetchval(self, sql, *args):
        assert "kept_project_dids" in sql
        return self.kept

    def fetch(self, sql, *args, **kw):
        self.calls.append("aggregate")
        return self.assets

    def execute(self, sql, *args):
        self.calls.append("delete")
        self.delete = (sql, args)

    def executemany(self, sql, rows):
        self.calls.append("insert")
        self.rows = rows


def _asset(project):
    return {"project_did": project, "asset_did": f"{project}-a1"}


def test_assets_of_a_kept_project_are_neither_deleted_nor_replaced():
    db = FakeDB(["-ts20"], [_asset("-ts19"), _asset("-ts20")])
    assert transform.transform_assets(db, "run") == 1
    sql, args = db.delete
    assert "project_did <> ALL($1::text[])" in sql and args == (["-ts20"],)
    assert [r[0] for r in db.rows] == ["-ts19"]


def test_assets_are_cleared_only_after_the_aggregation():
    db = FakeDB(None, [_asset("-ts19")])
    transform.transform_assets(db, "run")
    assert db.calls == ["aggregate", "delete", "insert"]
    assert db.delete[1] == ([],)


def test_empty_aggregation_leaves_assets_untouched():
    db = FakeDB([])
    with pytest.raises(RuntimeError):
        transform.transform_assets(db, "run")
    assert db.calls == ["aggregate"]


def test_task_merge_skips_kept_projects_everywhere():
    sql = transform.ASSET_TASKS_MERGE_SQL
    # read from raw, deleted from staging, counted as raw rows
    assert sql.count("<> ALL($2::text[])") == 3
    assert "$2::text[]" in transform.ASSET_TASKS_RAW_DISTINCT_SQL


def test_full_run_saves_the_kept_projects():
    src = inspect.getsource(extract_asset_tasks.run_asset_task_pipeline)
    assert "project_counts=saved_counts" in src
    assert "kept_project_dids=[did_by_name[n] for n in kept]" in src


def _run(rows, failed, baseline):
    ok = {n: c for n, c in rows.items() if n not in failed}
    abnormal = extract_asset_tasks.detect_abnormal_counts(ok, baseline)
    kept, saved = extract_asset_tasks.plan_kept_projects(rows, failed, abnormal, baseline)
    return kept, saved, abnormal


def test_failed_project_is_kept_and_keeps_its_baseline():
    kept, saved, _ = _run({"TS19": 100, "TS20": 0}, ["TS20"], {"TS19": 100, "TS20": 50})
    assert kept == {"TS20"} and saved == {"TS19": 100, "TS20": 50}


def test_real_drop_is_held_one_run_then_accepted():
    kept, saved, abnormal = _run({"TS20": 60}, [], {"TS20": 100})
    assert kept == {"TS20"} and abnormal == ["TS20"]
    kept, _, abnormal = _run({"TS20": 60}, [], saved)
    assert kept == set() and abnormal == []


def test_project_that_stays_empty_alarms_every_run():
    saved = {"TS20": 100}
    for _ in range(3):
        kept, saved, abnormal = _run({"TS20": 0}, [], saved)
        assert kept == {"TS20"} and abnormal == ["TS20"]


def test_new_empty_project_does_not_alarm():
    _, saved, abnormal = _run({"TS21": 0}, [], {})
    assert abnormal == []
    assert _run({"TS21": 500}, [], saved)[0] == set()


class RecoveryExtractor:
    """One-project recovery with a fixed Swift answer."""
    new_rows = 0

    def __init__(self):
        self.db, self.completed, self.run_id = self, [], None
        self.sql = []

    def authenticate(self): pass
    def get_project_dids(self, n): return [{"project_name": "TECH-OPS: TS20", "project_did": "-ts20"}]
    def ensure_partitions_exist(self, p): pass
    def extract_and_load_project(self, did, name): return self.new_rows
    def get_previous_project_counts(self): return {"TECH-OPS: TS20": 1000}, 1000
    def complete_pipeline_run(self, status, records, error=None): self.completed.append(error)
    def execute(self, sql, *args): self.sql.append(sql)

    def fetchrow(self, sql, *args):
        if "COUNT(*)" in sql:
            return {"cnt": 0}
        return {"run_id": "00000000-0000-0000-0000-000000000001", "records_extracted": 10}


@pytest.mark.parametrize("new_rows, released", [(0, False), (500, False), (990, True)])
def test_recovery_releases_the_project_only_when_it_loaded(monkeypatch, new_rows, released):
    ext = RecoveryExtractor()
    ext.new_rows = new_rows
    monkeypatch.setattr(extract_asset_tasks, "AssetTaskExtractor", lambda: ext)
    monkeypatch.setattr(extract_asset_tasks, "retry_db", lambda fn, description=None: fn())
    outcome = extract_asset_tasks.run_asset_task_pipeline(project_filter="TS20")
    assert outcome.is_clean() is released
    assert (ext.completed[-1] is None) is released
    assert ("project_counts" in ext.sql[-1]) is released
