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


def test_full_run_passes_failed_empty_and_abnormal_projects():
    src = inspect.getsource(extract_asset_tasks.run_asset_task_pipeline)
    assert "kept.update(failed_projects, abnormal_projects)" in src
    assert "kept_project_dids=[did_by_name[n] for n in kept]" in src
