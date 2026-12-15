"""An email whose load failed partway is loaded again; a refused file is not."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import extract_aging
import extract_sales
import gmail_load_guard as guard
import main
from pipeline_notifier import PipelineOutcome
from transform import SnapshotRefused

ET = ZoneInfo("America/New_York")
RECEIVED = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)
CASES = [
    (extract_sales, "run_sales_pipeline", "parse_sales_excel", "transform_sales_for_run", "raw_sales_detail"),
    (extract_aging, "run_aging_pipeline", "parse_aging_excel", "transform_ar_aging_for_run", "raw_ar_aging"),
]


class FakeDB:
    """Keeps raw rows and run statuses, and applies the guard's rules to them."""

    def __init__(self):
        self.raw, self.runs = [], {}

    def unfinished(self, run_id):
        run = self.runs.get(run_id)
        return bool(run) and run["status"] in ("failed", "running") and "failure" not in run["metadata"]

    def fetchval(self, sql, *args):
        assert "count(*)" in sql
        return sum(1 for r in self.runs.values() if r["status"] == "failed"
                   and r["metadata"].get("email_received_date") == args[1].isoformat())

    def fetch(self, sql, *args):
        if "gave_up" in sql:
            return [{"email_received_date": datetime.fromisoformat(r["metadata"]["email_received_date"])}
                    for r in self.runs.values() if r["metadata"].get("failure") == "gave_up"]
        if "raw_" in sql:
            return [{"email_received_date": ts} for run_id, ts in self.raw if not self.unfinished(run_id)]
        return []

    def execute(self, sql, *args):
        if sql.startswith("INSERT"):
            self.runs[args[0]] = {"status": args[2], "metadata": dict(args[4])}
        elif sql.startswith("DELETE"):
            self.raw = [r for r in self.raw if not (r[1] == args[0] and self.unfinished(r[0]))]
        elif "SET metadata" in sql:
            self.runs[args[1]]["metadata"].update(args[0])
        elif "SET status" in sql:
            self.runs[args[4]]["status"] = args[0]
        else:
            raise AssertionError(sql)

    def executemany(self, sql, rows):
        self.raw += [(r[0], r[2]) for r in rows]


@pytest.fixture(params=CASES, ids=["sales", "aging"])
def pipe(request, monkeypatch, tmp_path):
    """(run, db, set_transform) with Gmail and the parser faked; two rows per file."""
    mod, run_name, parser, transform_name, _ = request.param
    db = FakeDB()
    for m in (mod, guard):
        monkeypatch.setattr(m, "retry_db", lambda fn, description=None: fn())
    monkeypatch.setattr(mod, "get_db", lambda: db)
    monkeypatch.setattr(mod, "authenticate", lambda: object())
    monkeypatch.setattr(mod, "search_messages", lambda svc, q, max_results=100: [{"id": "m1"}])
    monkeypatch.setattr(mod, "get_message_details", lambda svc, mid: {
        "id": mid, "received_date": RECEIVED, "subject": "s", "parts": []})
    monkeypatch.setattr(mod, "download_attachment", lambda *a: str(tmp_path / "file.xlsx"))
    monkeypatch.setattr(mod, parser, lambda path: ("2026-12-11", [{"n": 1}, {"n": 2}]))

    def set_transform(error=None):
        def fake(db, run_id):
            if error:
                raise error
        monkeypatch.setattr(mod, transform_name, fake)

    return getattr(mod, run_name), db, set_transform


def test_failed_load_is_retried_without_doubling_raw_rows(pipe):
    run, db, set_transform = pipe
    set_transform(RuntimeError("connection lost"))
    first = run()
    assert first["processed"] == [] and len(first["load_failures"]) == 1
    assert len(db.raw) == 2

    set_transform()
    second = run()
    assert len(second["processed"]) == 1 and second["problems"] == []
    assert len(db.raw) == 2

    assert run()["processed"] == []  # finished: not loaded a third time


@pytest.mark.parametrize("raw_saved", [True, False])
def test_load_that_always_fails_is_given_up(pipe, raw_saved):
    run, db, set_transform = pipe
    set_transform(ValueError("bad value"))
    if not raw_saved:
        def refuse(sql, rows):
            raise ValueError("bad value")
        db.executemany = refuse
    alerts = [run()["problems"] for _ in range(guard.MAX_LOAD_ATTEMPTS + 2)]
    assert all(len(a) == 1 for a in alerts[:guard.MAX_LOAD_ATTEMPTS])
    assert "will retry" in alerts[0][0]
    assert "gave up" in alerts[guard.MAX_LOAD_ATTEMPTS - 1][0]
    assert alerts[guard.MAX_LOAD_ATTEMPTS:] == [[], []]


def test_run_that_died_while_running_is_loaded_again(pipe):
    run, db, set_transform = pipe
    db.runs["dead"] = {"status": "running", "metadata": {}}
    db.raw = [("dead", RECEIVED)]
    set_transform()
    assert len(run()["processed"]) == 1
    assert len(db.raw) == 2 and all(run_id != "dead" for run_id, _ in db.raw)


def test_raw_rows_without_a_run_record_count_as_loaded(pipe):
    run, db, set_transform = pipe
    db.raw = [("old", RECEIVED)]
    set_transform()
    assert run()["processed"] == []
    assert db.raw == [("old", RECEIVED)]


def test_older_email_does_not_replace_a_newer_one_of_the_same_day(pipe):
    run, db, set_transform = pipe
    db.raw = [("newer", RECEIVED + timedelta(hours=2))]
    set_transform()
    assert run()["processed"] == []
    assert len(db.raw) == 1


def test_refused_aging_file_is_reported_once_and_not_retried(monkeypatch):
    db = FakeDB()
    for m in (extract_aging, guard):
        monkeypatch.setattr(m, "retry_db", lambda fn, description=None: fn())
    monkeypatch.setattr(extract_aging, "get_db", lambda: db)
    monkeypatch.setattr(extract_aging, "authenticate", lambda: object())
    monkeypatch.setattr(extract_aging, "search_messages", lambda svc, q, max_results=100: [{"id": "m1"}])
    monkeypatch.setattr(extract_aging, "get_message_details", lambda svc, mid: {
        "id": mid, "received_date": RECEIVED, "subject": "s"})
    monkeypatch.setattr(extract_aging, "download_attachment", lambda *a: "file.xlsx")
    monkeypatch.setattr(extract_aging, "parse_aging_excel", lambda p: ("2026-12-11", [{"n": 1}]))

    def refuse(db, run_id):
        raise SnapshotRefused("date already taken")

    monkeypatch.setattr(extract_aging, "transform_ar_aging_for_run", refuse)
    first = extract_aging.run_aging_pipeline()
    assert len(first["problems"]) == 1 and first["load_failures"] == []
    assert extract_aging.run_aging_pipeline()["problems"] == []


def test_same_day_is_the_eastern_day():
    late = datetime(2026, 12, 15, 4, 0, tzinfo=timezone.utc)   # 11 PM ET, Dec 14
    next_day = {"2026-12-15 06:00:00"}                         # 1 AM ET, Dec 15
    assert not guard.newer_email_loaded(late, next_day, ET)
    assert guard.newer_email_loaded(RECEIVED, {"2026-12-15 04:00:00"}, ET)


def _results(monkeypatch, *results):
    waits, queue = [], list(results)
    monkeypatch.setattr(guard.time, "sleep", waits.append)
    return waits, lambda: queue.pop(0)


def test_second_attempt_clears_the_failure_but_keeps_other_problems(monkeypatch):
    waits, run = _results(
        monkeypatch,
        {"processed": [], "problems": ["no file", "load x"], "load_failures": ["load x"]},
        {"processed": ["d"], "problems": [], "load_failures": []})
    assert guard.run_with_load_retry(run)["problems"] == ["no file"]
    assert waits == [guard.RETRY_WAIT_SECONDS]


def test_crash_in_the_second_attempt_keeps_the_first_alerts(monkeypatch):
    monkeypatch.setattr(guard.time, "sleep", lambda s: None)
    first = {"processed": [], "problems": ["no file", "load x"], "load_failures": ["load x"]}
    passes = [lambda: first, lambda: 1 / 0]
    result = guard.run_with_load_retry(lambda: passes.pop(0)())
    assert result["problems"][:2] == ["no file", "load x"]
    assert "retry crashed" in result["problems"][2]


def test_clean_run_does_not_wait(monkeypatch):
    waits, run = _results(monkeypatch, {"processed": ["d"], "problems": [], "load_failures": []})
    guard.run_with_load_retry(run)
    assert waits == []


@pytest.mark.parametrize("mod, name, full", [
    (extract_sales, "run_sales_pipeline", main.run_sales_pipeline_full),
    (extract_aging, "run_aging_pipeline", main.run_aging_pipeline_full),
])
def test_run_turns_red_when_the_retry_fails_too(monkeypatch, mod, name, full):
    bad = {"processed": [], "problems": ["load x"], "load_failures": ["load x"]}
    _, run = _results(monkeypatch, dict(bad), dict(bad))
    monkeypatch.setattr(mod, name, run)
    out = full()
    assert isinstance(out, PipelineOutcome)
    assert out.detail.count("load x") == 1
