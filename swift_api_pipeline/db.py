"""
db.py -- asyncpg connection pool with synchronous bridge for pipeline threads.

Architecture:
  - One asyncio event loop runs in a daemon thread
  - asyncpg pool lives on that loop
  - Sync callers (ThreadPoolExecutor workers) use thin wrappers via run_coroutine_threadsafe()
  - Thread-safe by design: asyncpg pool handles concurrency internally
"""

import os
import json
import ssl
import time
import logging
import asyncio
import threading
from typing import Any, List, Optional, Sequence, Tuple

import asyncpg
from dotenv import load_dotenv

load_dotenv()

# Use standard logging directly to avoid circular import with config.py
logger = logging.getLogger("pipeline.db")

# Build DSN from env vars
_HOST = os.getenv("SUPABASE_HOST", "db.voqfjfngdpcvevbkikud.supabase.co")
_PORT = os.getenv("SUPABASE_PORT", "5432")
_DB = os.getenv("SUPABASE_DB", "postgres")
_USER = os.getenv("SUPABASE_USER", "postgres")
_PASS = os.getenv("SUPABASE_PASSWORD", "")
DSN = f"postgresql://{_USER}:{_PASS}@{_HOST}:{_PORT}/{_DB}"

# Pool-init tuning. The DB is in ap-southeast-1 (Singapore); a GHA runner far
# away can take much longer than asyncpg's default to open a connection. Cap
# each connect attempt (so a slow one fails fast and the retry loop runs) and
# wait for the FULL retry budget before declaring failure. The old 30s ready
# wall was shorter than a single ~60s connect attempt, so start() abandoned a
# pool that was still initializing -> callers then hit a None pool.
POOL_CONNECT_TIMEOUT = 15   # seconds per asyncpg connection attempt
POOL_MAX_ATTEMPTS = 4       # _create_pool retries
POOL_BASE_DELAY = 3         # seconds, doubles each retry: 3, 6, 12
POOL_READY_TIMEOUT = 90     # seconds start() waits; must exceed total retry budget (~81s)

# Pre-warmed connections. The session-mode pooler caps ALL clients at 15, and
# create_pool must open min_size connections upfront or it fails outright, so
# a high floor both hoards slots for the whole run and needs that many free
# slots at once just to start (the 2026-07-09 EMAXCONNSESSION pile-up). The
# pool still grows on demand to max_size, so threaded extractors keep their
# concurrency either way. Heavy asset-tasks workflows set POOL_MIN_SIZE=4 in
# their env to keep the designed pre-warm. Rollback to the old behavior:
# POOL_MIN_SIZE=4 in a workflow's env block (no code change needed).
POOL_MIN_SIZE = max(1, int(os.getenv("POOL_MIN_SIZE", "1")))
POOL_MAX_SIZE = 20


def _jsonb_binary_encoder(value):
    """Encode Python object to PostgreSQL JSONB binary format (version byte + UTF-8 JSON)."""
    return b'\x01' + json.dumps(value).encode('utf-8')


def _jsonb_binary_decoder(data):
    """Decode PostgreSQL JSONB binary format to Python object."""
    # Strip the version byte (0x01)
    return json.loads(data[1:])


async def _init_connection(conn: asyncpg.Connection):
    """Called for every new connection in the pool. Register JSONB/JSON codecs."""
    # Set server-side statement timeout (Supabase default is ~8s, we need more)
    await conn.execute("SET statement_timeout = '300s'")
    # Text protocol codecs (for execute/fetch/executemany)
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
        format="text",
    )
    await conn.set_type_codec(
        "json",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
        format="text",
    )
    # Binary protocol codecs (for COPY)
    await conn.set_type_codec(
        "jsonb",
        encoder=_jsonb_binary_encoder,
        decoder=_jsonb_binary_decoder,
        schema="pg_catalog",
        format="binary",
    )
    await conn.set_type_codec(
        "json",
        encoder=lambda v: json.dumps(v).encode('utf-8'),
        decoder=lambda d: json.loads(d),
        schema="pg_catalog",
        format="binary",
    )


class PipelineDB:
    """Manages an asyncpg pool on a background event loop with sync API."""

    def __init__(self):
        self._pool: Optional[asyncpg.Pool] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        """Start the background loop thread and block until the pool is ready.

        ALWAYS waits for readiness, even when a thread is already alive: a prior
        start() may have raised its timeout while the background thread was still
        retrying _create_pool (pool still None). Returning early in that window
        let callers run queries against a None pool, surfacing as
        'NoneType' object has no attribute 'acquire'."""
        if self._thread is None or not self._thread.is_alive():
            self._ready = threading.Event()
            self._thread = threading.Thread(target=self._run_loop, daemon=True, name="db-loop")
            self._thread.start()
        if not self._ready.wait(timeout=POOL_READY_TIMEOUT):
            raise RuntimeError(f"Database pool failed to initialize within {POOL_READY_TIMEOUT}s")
        if self._pool is None:
            raise RuntimeError("Database pool thread exited without creating a pool")
        logger.info(f"Database pool ready (min={POOL_MIN_SIZE}, max={POOL_MAX_SIZE})")

    def _run_loop(self):
        """Entry point for the background thread."""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._create_pool())
        except Exception:
            # All connect attempts failed. Signal start() (which checks _pool is
            # None and raises) instead of leaving it blocked for the full timeout.
            logger.exception("Database pool initialization failed in background loop")
            self._ready.set()
            return
        self._ready.set()
        self._loop.run_forever()

    async def _create_pool(self):
        """Create the asyncpg connection pool with retry on transient failures."""
        # Supabase cloud requires SSL
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE

        max_attempts = POOL_MAX_ATTEMPTS
        base_delay = POOL_BASE_DELAY  # seconds, doubles each retry

        for attempt in range(1, max_attempts + 1):
            try:
                self._pool = await asyncpg.create_pool(
                    DSN,
                    min_size=POOL_MIN_SIZE,
                    max_size=POOL_MAX_SIZE,
                    command_timeout=300,
                    timeout=POOL_CONNECT_TIMEOUT,  # per-connection acquire cap; slow connects fail fast and retry
                    init=_init_connection,
                    ssl=ssl_ctx,
                )
                return
            except Exception as e:
                if attempt == max_attempts:
                    logger.error(
                        f"Failed to create connection pool after {max_attempts} attempts: "
                        f"{type(e).__name__}: {e}"
                    )
                    raise
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(
                    f"Connection pool creation failed (attempt {attempt}/{max_attempts}): "
                    f"{type(e).__name__}: {e}. Retrying in {delay}s..."
                )
                await asyncio.sleep(delay)

    def close(self):
        """Shut down pool and event loop."""
        if self._pool and self._loop and self._loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._pool.close(), self._loop)
            try:
                future.result(timeout=10)
            except Exception:
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._thread:
                self._thread.join(timeout=5)
            logger.info("Database pool closed")

    def reconnect(self):
        """Close stale pool and create a fresh one. Blocks until ready."""
        logger.warning("Reconnecting database pool...")
        if self._pool and self._loop and self._loop.is_running():
            try:
                future = asyncio.run_coroutine_threadsafe(self._pool.close(), self._loop)
                future.result(timeout=10)
            except Exception:
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._thread:
                self._thread.join(timeout=5)

        self._pool = None
        self._loop = None
        self._thread = None
        self._ready = threading.Event()
        self.start()
        logger.info("Database pool reconnected successfully")

    # ------------------------------------------------------------------
    # Internal bridge: submit coroutine, block for result
    # ------------------------------------------------------------------

    def _run(self, coro):
        """Submit a coroutine to the event loop and block until done."""
        if self._pool is None or not self._loop or not self._loop.is_running():
            coro.close()  # avoid "coroutine was never awaited" warning
            raise RuntimeError("Database pool is not initialized. Call start() first.")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result()

    # ------------------------------------------------------------------
    # Public sync API (thread-safe)
    # ------------------------------------------------------------------

    # Note: asyncpg pool runs RESET ALL when connections are returned,
    # which clears session-level SET commands. We must re-apply
    # statement_timeout on every acquire, not just in _init_connection.
    _TIMEOUT_SQL = "SET statement_timeout = '300s'"

    def execute(self, query: str, *args, timeout: float = None, statement_timeout: int = None) -> str:
        """Execute a query and return the status string.

        Args:
            timeout: Client-side timeout in seconds (overrides pool command_timeout=300).
            statement_timeout: Override server-side statement_timeout in seconds
                              (default: 300s from _TIMEOUT_SQL). Also sets client-side
                              timeout to match if timeout is not explicitly provided.
        """
        async def _do():
            async with self._pool.acquire() as conn:
                if statement_timeout is not None:
                    await conn.execute(f"SET statement_timeout = '{statement_timeout}s'")
                else:
                    await conn.execute(self._TIMEOUT_SQL)
                # Use statement_timeout as client timeout too, unless explicitly overridden
                effective_timeout = timeout if timeout is not None else (statement_timeout or None)
                return await conn.execute(query, *args, timeout=effective_timeout)
        return self._run(_do())

    def fetch(self, query: str, *args, timeout: float = None, statement_timeout: int = None) -> List[asyncpg.Record]:
        """Execute a query and return all rows.

        Args:
            timeout: Client-side timeout in seconds.
            statement_timeout: Override server-side statement_timeout in seconds.
                              Also sets client-side timeout to match if timeout
                              is not explicitly provided.
        """
        async def _do():
            async with self._pool.acquire() as conn:
                if statement_timeout is not None:
                    await conn.execute(f"SET statement_timeout = '{statement_timeout}s'")
                else:
                    await conn.execute(self._TIMEOUT_SQL)
                effective_timeout = timeout if timeout is not None else (statement_timeout or None)
                return await conn.fetch(query, *args, timeout=effective_timeout)
        return self._run(_do())

    def fetchrow(self, query: str, *args, timeout: float = None, statement_timeout: int = None) -> Optional[asyncpg.Record]:
        """Execute a query and return the first row."""
        async def _do():
            async with self._pool.acquire() as conn:
                if statement_timeout is not None:
                    await conn.execute(f"SET statement_timeout = '{statement_timeout}s'")
                else:
                    await conn.execute(self._TIMEOUT_SQL)
                effective_timeout = timeout if timeout is not None else (statement_timeout or None)
                return await conn.fetchrow(query, *args, timeout=effective_timeout)
        return self._run(_do())

    def fetchval(self, query: str, *args, column: int = 0, timeout: float = None, statement_timeout: int = None) -> Any:
        """Execute a query and return a single value."""
        async def _do():
            async with self._pool.acquire() as conn:
                if statement_timeout is not None:
                    await conn.execute(f"SET statement_timeout = '{statement_timeout}s'")
                else:
                    await conn.execute(self._TIMEOUT_SQL)
                effective_timeout = timeout if timeout is not None else (statement_timeout or None)
                return await conn.fetchval(query, *args, column=column, timeout=effective_timeout)
        return self._run(_do())

    def execute_guarded(self, query: str, *args, accept, statement_timeout: int = None) -> Tuple[bool, str]:
        """Run one statement in a transaction and commit only if accept(status) is True.

        `accept` receives the asyncpg status string (e.g. "DELETE 41234") and
        returns True to commit or False to roll back. Returns (committed, status).
        Lets a caller use a DELETE's own row count as its safety check instead
        of a separate COUNT(*) that reads the same rows a second time.
        """
        async def _do():
            async with self._pool.acquire() as conn:
                if statement_timeout is not None:
                    await conn.execute(f"SET statement_timeout = '{statement_timeout}s'")
                else:
                    await conn.execute(self._TIMEOUT_SQL)
                tr = conn.transaction()
                await tr.start()
                try:
                    status = await conn.execute(query, *args, timeout=statement_timeout or None)
                    ok = bool(accept(status))
                except BaseException:
                    await tr.rollback()
                    raise
                if ok:
                    await tr.commit()
                else:
                    await tr.rollback()
                return ok, status
        return self._run(_do())

    def executemany(self, query: str, args: Sequence[Sequence], timeout: float = None) -> None:
        """Execute a query for each set of args."""
        async def _do():
            async with self._pool.acquire() as conn:
                await conn.execute(self._TIMEOUT_SQL)
                return await conn.executemany(query, args, timeout=timeout)
        return self._run(_do())

    def copy_records(
        self,
        table: str,
        *,
        schema_name: str,
        records: List[Tuple],
        columns: List[str],
        timeout: float = 600,
    ) -> str:
        """COPY records into a table using asyncpg's binary COPY protocol.

        Uses a 600s timeout (both client and server-side) since large JSONB
        batches under concurrent load can exceed the default 300s command_timeout.
        """
        async def _do():
            async with self._pool.acquire() as conn:
                await conn.execute(f"SET statement_timeout = '{int(timeout)}s'")
                return await conn.copy_records_to_table(
                    table,
                    schema_name=schema_name,
                    records=records,
                    columns=columns,
                    timeout=timeout,
                )
        return self._run(_do())


    def copy_merge(
        self,
        temp_ddl: str,
        temp_table: str,
        columns: List[str],
        records: List[Tuple],
        merge_sql: str,
        *args,
        timeout: float = 600,
    ) -> Any:
        """COPY a batch into a session TEMP table, then run one merge statement.

        All on ONE connection inside ONE transaction, which is what makes the
        temp table visible to the merge and drops it at commit (declare it
        `ON COMMIT DROP`). The temp table is unlogged, so the COPY writes no
        WAL; only the rows the merge statement actually touches do. Returns
        the merge statement's single result value (e.g. rows written).
        """
        async def _do():
            async with self._pool.acquire() as conn:
                await conn.execute(f"SET statement_timeout = '{int(timeout)}s'")
                async with conn.transaction():
                    await conn.execute(temp_ddl)
                    await conn.copy_records_to_table(
                        temp_table, records=records, columns=columns, timeout=timeout,
                    )
                    return await conn.fetchval(merge_sql, *args, timeout=timeout)
        return self._run(_do())


# ------------------------------------------------------------------
# Singleton + retry helper
# ------------------------------------------------------------------

_db_instance: Optional[PipelineDB] = None
_db_lock = threading.Lock()


def get_db() -> PipelineDB:
    """Get or create the singleton PipelineDB instance."""
    global _db_instance
    if _db_instance is None:
        with _db_lock:
            if _db_instance is None:
                _db_instance = PipelineDB()
                _db_instance.start()
    return _db_instance


def close_db():
    """Close the singleton PipelineDB instance."""
    global _db_instance
    if _db_instance is not None:
        _db_instance.close()
        _db_instance = None


def reconnect_db():
    """Reconnect the singleton PipelineDB instance (fresh pool)."""
    global _db_instance
    with _db_lock:
        if _db_instance is not None:
            _db_instance.reconnect()
        else:
            _db_instance = PipelineDB()
            _db_instance.start()
    return _db_instance


# Connection-level exceptions that warrant a pool reconnect
_CONNECTION_ERRORS = (
    asyncpg.ConnectionDoesNotExistError,
    asyncpg.InterfaceError,
    OSError,
)


def retry_db(fn, max_retries=5, description="operation"):
    """Execute a database operation with retry, exponential backoff,
    and automatic pool reconnect on connection-level failures."""
    _logger = logging.getLogger("pipeline.retry")
    for attempt in range(max_retries):
        try:
            return fn()
        except _CONNECTION_ERRORS as e:
            if attempt == max_retries - 1:
                raise
            wait = min(2 ** attempt, 15)
            _logger.warning(
                f"{description} connection lost (attempt {attempt + 1}/{max_retries}): "
                f"{type(e).__name__}: {e}. Reconnecting pool in {wait}s..."
            )
            time.sleep(wait)
            reconnect_db()
        except Exception as e:
            if attempt == max_retries - 1:
                raise
            wait = min(2 ** attempt, 15)
            _logger.warning(f"{description} failed (attempt {attempt + 1}/{max_retries}): {type(e).__name__}: {e}. Retrying in {wait}s...")
            time.sleep(wait)
