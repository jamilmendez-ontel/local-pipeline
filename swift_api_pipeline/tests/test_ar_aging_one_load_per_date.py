"""Two emails carrying the same "As of" date never share one as_of_date in staging."""

from datetime import date, datetime, timezone

import pytest

import transform

RECEIVED = datetime(2026, 11, 24, 10, 15, tzinfo=timezone.utc)


class FakeDB:
    def __init__(self, as_of, email_day, as_of_taken, email_day_taken=False):
        self.resolve = {"as_of_date": as_of, "email_day": email_day,
                        "as_of_taken": as_of_taken, "email_day_taken": email_day_taken}
        self.calls = []

    def fetch(self, sql, *args):
        self.calls.append("fetch")
        if "as_of_taken" in sql:
            return [self.resolve]
        return [{"as_of_date": self.resolve["as_of_date"], "email_received_date": RECEIVED,
                 "data": {"num": "1", "open_balance": 10}}]

    def execute(self, sql, *args):
        assert sql.startswith("DELETE")
        self.calls.append("delete")

    def executemany(self, sql, rows):
        self.calls.append("insert")
        self.rows = rows


def test_previous_day_header_goes_under_the_email_day():
    db = FakeDB(date(2026, 11, 23), date(2026, 11, 24), as_of_taken=True)
    assert transform.transform_ar_aging(db, "run") == 1
    assert db.rows[0][0] == date(2026, 11, 24)


def test_file_date_kept_when_free():
    # A Sunday header on a Monday email (2026-11-01 / 11-02) stays as the file says.
    db = FakeDB(date(2026, 11, 1), date(2026, 11, 2), as_of_taken=False)
    transform.transform_ar_aging(db, "run")
    assert db.rows[0][0] == date(2026, 11, 1)


@pytest.mark.parametrize("as_of, email_day, email_day_taken", [
    (date(2026, 11, 20), date(2026, 11, 30), False),  # an old file sent again
    (date(2026, 11, 25), date(2026, 11, 24), False),  # header ahead of its email
    (date(2026, 11, 23), date(2026, 11, 24), True),   # the email day is held too
    (date(2026, 11, 23), None, False),                # no received date
])
def test_refused_before_anything_is_deleted(as_of, email_day, email_day_taken):
    db = FakeDB(as_of, email_day, True, email_day_taken)
    with pytest.raises(ValueError):
        transform.transform_ar_aging(db, "run")
    assert "delete" not in db.calls and "insert" not in db.calls
