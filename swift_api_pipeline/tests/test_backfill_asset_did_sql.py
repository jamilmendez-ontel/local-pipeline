"""Contract tests for migration 306 (backfill_asset_did() fills QA forms only).

stg_timer_activities is the frozen v1 timer copy: this function may not write to it. The QA half and the
result columns must stay exactly as migration 104 left them, because transform.py reads both.
"""
import hashlib
import os
import re

MIGRATIONS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "migrations")


def _read(name):
    with open(os.path.join(MIGRATIONS, name), encoding="utf-8") as f:
        return f.read()


FORWARD = _read("306_backfill_asset_did_qa_only.sql")
ROLLBACK = _read("306_backfill_asset_did_qa_only_ROLLBACK.sql")
MIGRATION_104 = _read("104_asset_did_combined_key_no_project_scope.sql")


def _body(sql):
    return sql.split("$function$")[1]


def _qa_half(sql):
    body = _body(sql)
    return body[body.index("-- QA FORM: Pass A"):body.index("v_qa := v_qa + v_rows;", body.index("-- QA FORM: Pass B"))]


def _qa_statements(sql):
    return re.sub(r"\s+", " ", re.sub(r"--.*", "", _qa_half(sql))).strip()


def _guard_md5(sql):
    return re.search(r"<> '([0-9a-f]{32})'", sql).group(1)


def test_function_does_not_touch_the_frozen_timer_table():
    assert "stg_timer_activities" not in _body(FORWARD)
    assert _body(FORWARD).count("UPDATE data_staging.stg_qa_form") == 2


def test_qa_half_is_unchanged():
    assert _qa_half(FORWARD) == _qa_half(ROLLBACK)
    assert _qa_statements(FORWARD) == _qa_statements(MIGRATION_104)


def test_each_file_runs_as_one_transaction():
    for sql in (FORWARD, ROLLBACK):
        statements = re.sub(r"--.*", "", sql).strip()
        assert statements.startswith("BEGIN;") and statements.endswith("COMMIT;")


def test_result_columns_are_unchanged():
    signature = "RETURNS TABLE(timer_updated bigint, qa_form_updated bigint)"
    assert signature in FORWARD and signature in ROLLBACK


def test_each_file_guards_on_the_other_version():
    assert _guard_md5(FORWARD) == hashlib.md5(_body(ROLLBACK).encode()).hexdigest()
    assert _guard_md5(ROLLBACK) == hashlib.md5(_body(FORWARD).encode()).hexdigest()


def test_nothing_is_dropped():
    assert not re.search(r"\b(DROP|TRUNCATE|DELETE)\b", re.sub(r"--.*", "", FORWARD))
