"""Sales attachment choice (Product/Service first, by Date as fallback) and the missing-file alert."""

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

import extract_sales
import main
from pipeline_notifier import PipelineOutcome

PRODUCT = "ONTEL+LLC_Sales+by++ProductService+Detail - December 11, 2026.xlsx"
BY_DATE = "ONTEL+LLC_Sales+by+Date+Detail for the 12.13.2026.xlsx"
AGING = "ONTEL+LLC_AR+Aging+Detail As of 12.13.2026.xlsx"
INVOICE = "Inv - 12.11.2026.xlsx"


def _ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _sales_file(path):
    heads = ["Date", "Transaction Type", "Num", "Customer", "Memo/Description", "Qty",
             "Sales Price", "Amount", "Balance", "Product/Service", "P.O. Number", "Service Date"]
    blank = [None] * (len(heads) + 1)
    sheet = [["ONTEL LLC"] + blank[1:], ["Sales by Date Detail"] + blank[1:],
             ["December 11, 2026"] + blank[1:], list(blank), [None] + heads,
             [None, "12/11/2026", "Invoice", "1001", "Customer A", "Site 1", 1, 450, 450, 450,
              "Product X", None, "12/11/2026"],
             [None, "12/11/2026", "Invoice", "1002", "Customer B", "Site 2", 1, 150, 150, 600,
              "Product Y", "PO-7", "12/11/2026"],
             ["TOTAL", None, None, None, None, None, 2, None, 600] + [None] * 4,
             ["Sunday, Dec 13, 2026 09:57:55 PM GMT-8 - Accrual Basis"] + blank[1:]]
    pd.DataFrame(sheet).to_excel(path, header=False, index=False)


class FakeDB:
    def __init__(self, loaded=(), reported=()):
        self.loaded, self.reported = loaded, reported
        self.executed = []

    def fetch(self, sql, *args):
        if "raw_sales_detail" in sql:
            return [{"email_received_date": d} for d in self.loaded]
        if "gave_up" in sql:
            return []
        if "pipeline_runs" in sql:
            return [{"ts": _ts(d)} for d in self.reported]
        raise AssertionError(sql)

    def execute(self, sql, *args):
        self.executed.append((sql, args))

    def executemany(self, sql, rows):
        self.executed.append((sql, rows))

    def raw_rows(self):
        return [r for s, rows in self.executed
                if s.startswith("INSERT") and "raw_sales_detail" in s for r in rows]

    def run_inserts(self):
        return [a for s, a in self.executed if s.startswith("INSERT INTO") and "pipeline_runs" in s]


@pytest.fixture
def run(monkeypatch):
    """run(db, received, filenames) -> result of run_sales_pipeline for one email."""
    def _run(db, received, filenames):
        monkeypatch.setattr(extract_sales, "get_db", lambda: db)
        monkeypatch.setattr(extract_sales, "retry_db", lambda fn, description=None: fn())
        monkeypatch.setattr(extract_sales, "authenticate", lambda: object())
        monkeypatch.setattr(extract_sales, "transform_sales_for_run", lambda db, run_id: None)
        monkeypatch.setattr(extract_sales, "search_messages",
                            lambda svc, q, max_results=100: [{"id": "m1"}])
        monkeypatch.setattr(extract_sales, "get_message_details", lambda svc, mid: {
            "id": mid, "received_date": received, "subject": "Re: Daily Revenue Report",
            "parts": [{"filename": f} for f in filenames]})

        def fake_download(svc, mid, pattern, tmp_dir):
            for f in filenames:
                if pattern in f:
                    path = f"{tmp_dir}/{f}"
                    _sales_file(path)
                    return path
            return None

        monkeypatch.setattr(extract_sales, "download_attachment", fake_download)
        return extract_sales.run_sales_pipeline()
    return _run


def _recent():
    return datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)


def test_by_date_file_is_loaded_when_product_service_is_absent(run):
    db = FakeDB()
    result = run(db, _recent(), [INVOICE, BY_DATE, AGING])
    assert result["problems"] == []
    assert len(result["processed"]) == 1
    rows = db.raw_rows()
    assert [r[4]["num"] for r in rows] == ["1001", "1002"]
    assert sum(r[4]["amount"] for r in rows) == 600
    assert {r[3] for r in rows} == {BY_DATE}


def test_product_service_file_wins_when_both_are_attached(run):
    db = FakeDB()
    run(db, _recent(), [BY_DATE, PRODUCT])
    assert {r[3] for r in db.raw_rows()} == {PRODUCT}


def test_email_already_loaded_is_not_loaded_again(run):
    received = _recent()
    db = FakeDB(loaded=[received])
    result = run(db, received, [BY_DATE])
    assert result == {"processed": [], "problems": [], "load_failures": []}
    assert db.executed == []


def test_missing_sales_file_is_reported_and_recorded(run):
    received = _recent()
    db = FakeDB()
    result = run(db, received, [INVOICE, AGING])
    assert len(result["problems"]) == 1
    assert INVOICE in result["problems"][0] and AGING in result["problems"][0]
    assert db.raw_rows() == []
    (insert,) = db.run_inserts()
    assert insert[4]["skip_reason"] == "no_sales_attachment"
    assert insert[4]["email_received_date"] == received.isoformat()


def test_missing_sales_file_is_reported_only_once(run):
    received = _recent()
    db = FakeDB(reported=[received])
    assert run(db, received, [AGING])["problems"] == []
    assert db.executed == []


def test_old_email_without_sales_file_stays_quiet(run):
    db = FakeDB()
    old = _recent() - timedelta(days=extract_sales.ALERT_MAX_AGE_DAYS + 1)
    assert run(db, old, [AGING])["problems"] == []
    assert db.executed == []


def test_unreadable_sales_file_is_reported(run, monkeypatch):
    def boom(path):
        raise ValueError("no date")
    monkeypatch.setattr(extract_sales, "parse_sales_excel", boom)
    result = run(FakeDB(), _recent(), [PRODUCT])
    assert len(result["problems"]) == 1
    assert "no date" in result["problems"][0]

    old = _recent() - timedelta(days=extract_sales.ALERT_MAX_AGE_DAYS + 1)
    assert run(FakeDB(), old, [PRODUCT])["problems"] == []

    received = _recent()
    db = FakeDB()
    run(db, received, [PRODUCT])
    assert db.run_inserts()[0][4]["skip_reason"] == "parse_error"
    assert run(FakeDB(reported=[received]), received, [PRODUCT])["problems"] == []


def test_file_with_no_rows_is_a_problem_not_a_success(run, monkeypatch):
    monkeypatch.setattr(extract_sales, "parse_sales_excel", lambda path: ("2026-12-11", []))
    received = _recent()
    db = FakeDB()
    result = run(db, received, [BY_DATE])
    assert result["processed"] == [] and len(result["problems"]) == 1
    (insert,) = db.run_inserts()
    assert insert[4]["skip_reason"] == "no_rows"
    assert run(FakeDB(reported=[received]), received, [BY_DATE])["problems"] == []


def test_failure_to_record_does_not_stop_the_run(run, monkeypatch):
    def fail(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(extract_sales, "record_unusable_email", fail)
    assert len(run(FakeDB(), _recent(), [AGING])["problems"]) == 1


def test_full_run_turns_red_on_problems(monkeypatch):
    monkeypatch.setattr(extract_sales, "run_sales_pipeline",
                        lambda: {"processed": [], "problems": ["no sales file"]})
    out = main.run_sales_pipeline_full()
    assert isinstance(out, PipelineOutcome)
    assert out.email_status() == "PARTIAL FAILURE"
    assert "no sales file" in out.detail

    for clean in ({"processed": ["d"], "problems": []}, None):
        monkeypatch.setattr(extract_sales, "run_sales_pipeline", lambda r=clean: r)
        assert main.run_sales_pipeline_full() is True


def test_attachment_names_are_escaped_in_the_alert_email():
    from pipeline_notifier import PipelineResult, _build_html_email
    now = datetime.now(timezone.utc)
    bad = '<a href="https://evil.example">x</a>.xlsx'
    result = PipelineResult("Sales Detail", "PARTIAL FAILURE", now, now, 1.0,
                            error_message=f"found: {bad}", details={"file": bad})
    body = _build_html_email([result], "PARTIAL FAILURE", "Sales Detail", now, now, 1.0)
    assert "<a href" not in body
    assert body.count("&lt;a href") == 2
