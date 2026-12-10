# swift_api_pipeline/tests/test_execute_guarded.py
# Drives the REAL PipelineDB.execute_guarded against a fake asyncpg connection, so the
# commit/rollback decision in db.py is covered (test_asset_tasks_resilience.py uses a
# stand-in DB and only proves the caller's logic).
import asyncio
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from db import PipelineDB


class _FakeTx:
    def __init__(self, log):
        self.log = log

    async def start(self):
        self.log.append("start")

    async def commit(self):
        self.log.append("commit")

    async def rollback(self):
        self.log.append("rollback")


class _FakeConn:
    def __init__(self, log, status="DELETE 10", raise_on_query=None):
        self.log = log
        self.status = status
        self.raise_on_query = raise_on_query

    def transaction(self):
        return _FakeTx(self.log)

    async def execute(self, query, *args, timeout=None):
        if query.startswith("SET statement_timeout"):
            self.log.append("set_timeout")
            return "SET"
        self.log.append("query")
        if self.raise_on_query is not None:
            raise self.raise_on_query
        return self.status


class _FakeAcquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        self.conn.log.append("acquire")
        return self.conn

    async def __aexit__(self, *exc):
        self.conn.log.append("release")
        return False


class _FakePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        return _FakeAcquire(self.conn)


def _db(conn):
    db = PipelineDB()
    db._pool = _FakePool(conn)
    db._run = lambda coro: asyncio.run(coro)  # no background loop thread in tests
    return db


def test_commits_when_accept_true():
    log = []
    ok, status = _db(_FakeConn(log, "DELETE 41234")).execute_guarded(
        "DELETE FROM t WHERE p = $1", "x", accept=lambda s: True)
    assert (ok, status) == (True, "DELETE 41234")
    assert log == ["acquire", "set_timeout", "start", "query", "commit", "release"]


def test_rolls_back_when_accept_false():
    log = []
    ok, status = _db(_FakeConn(log, "DELETE 5")).execute_guarded(
        "DELETE FROM t", accept=lambda s: False)
    assert (ok, status) == (False, "DELETE 5")
    assert "commit" not in log
    assert log[-2:] == ["rollback", "release"]


def test_accept_receives_the_statement_status():
    seen = []
    _db(_FakeConn([], "DELETE 7")).execute_guarded(
        "DELETE FROM t", accept=lambda s: seen.append(s) or True)
    assert seen == ["DELETE 7"]


def test_rolls_back_and_reraises_when_accept_raises():
    log = []

    def boom(_status):
        raise ValueError("bad count")

    with pytest.raises(ValueError):
        _db(_FakeConn(log)).execute_guarded("DELETE FROM t", accept=boom)
    assert "commit" not in log
    assert log[-2:] == ["rollback", "release"]


def test_rolls_back_and_reraises_when_query_raises():
    log = []
    with pytest.raises(RuntimeError):
        _db(_FakeConn(log, raise_on_query=RuntimeError("statement timeout"))).execute_guarded(
            "DELETE FROM t", accept=lambda s: True)
    assert "commit" not in log
    assert log[-2:] == ["rollback", "release"]


def test_rolls_back_on_cancellation():
    # BaseException path: a cancelled run must not leave the transaction open.
    log = []
    with pytest.raises(asyncio.CancelledError):
        _db(_FakeConn(log, raise_on_query=asyncio.CancelledError())).execute_guarded(
            "DELETE FROM t", accept=lambda s: True)
    assert "commit" not in log
    assert log[-2:] == ["rollback", "release"]


def test_explicit_statement_timeout_is_set_before_the_transaction():
    log = []
    conn = _FakeConn(log)
    seen = []
    orig = conn.execute

    async def spy(query, *args, timeout=None):
        seen.append((query, timeout))
        return await orig(query, *args, timeout=timeout)

    conn.execute = spy
    _db(conn).execute_guarded("DELETE FROM t", accept=lambda s: True, statement_timeout=600)
    assert seen[0] == ("SET statement_timeout = '600s'", None)
    assert seen[1] == ("DELETE FROM t", 600)
    assert log.index("set_timeout") < log.index("start")
