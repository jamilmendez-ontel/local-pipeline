"""
Shared base class for all Swift API extractors.

Consolidates duplicated code: authentication, pipeline tracking, and database setup.
Each extractor inherits from BaseExtractor and only implements extraction-specific logic.
"""

import json
import time
import uuid
import requests
from threading import Lock
from datetime import datetime, timezone
from typing import Optional

from config import (
    SWIFT_BASE_URL, SWIFT_USERNAME, SWIFT_PASSWORD,
    SCHEMA_PIPELINE, get_logger, get_db, retry_db
)

logger = get_logger("base")

AUTH_TIMEOUT_SECONDS = 60
AUTH_BACKOFF_SECONDS = (15, 30, 60, 120)  # ~4 min total before giving up
AUTH_MAX_ATTEMPTS = len(AUTH_BACKOFF_SECONDS) + 1
REAUTH_DEDUPE_SECONDS = 30


class BaseExtractor:
    """Base class providing authentication and pipeline tracking for all extractors."""

    def __init__(self, pipeline_name: str):
        self.base_url = SWIFT_BASE_URL
        self.token: Optional[str] = None
        self.token_lock = Lock()
        self._token_obtained_at = 0.0
        self._auth_failure: Optional[BaseException] = None
        self.db = get_db()
        self.run_id = uuid.uuid4()
        self.total_loaded = 0
        self.load_lock = Lock()
        self._pipeline_name = pipeline_name

    def authenticate(self) -> str:
        """Obtain authentication token (thread-safe with double-check locking)."""
        with self.token_lock:
            if self.token:
                return self.token
            # Circuit breaker: once the login has failed after every retry, the
            # other workers (and callers with their own retry loops around
            # reauthenticate) fail at once instead of each waiting out the
            # backoff again in turn behind this lock.
            if self._auth_failure is not None:
                raise RuntimeError(
                    "Swift authentication already failed in this run"
                ) from self._auth_failure
            try:
                self.token = self._login()
            except Exception as e:
                self._auth_failure = e
                raise
            self._token_obtained_at = time.monotonic()
            logger.info("Authenticated successfully")
            return self.token

    def _login(self) -> str:
        """POST /api/auth/token. Caller holds token_lock.

        Swift's auth endpoint has brief 500 blips (2026-10-14: two 500s ten
        minutes apart killed Daily Reports and the nightly Asset Tasks run,
        every call around them succeeded). Retry 5xx / 429 / network errors
        with backoff; a 4xx (bad credentials) fails fast."""
        url = f"{self.base_url}/api/auth/token"
        payload = {
            "grantType": "password",
            "include": ["profile", "firebaseToken"],
            "username": SWIFT_USERNAME,
            "password": SWIFT_PASSWORD,
            "scope": "openid"
        }
        for attempt in range(1, AUTH_MAX_ATTEMPTS + 1):
            try:
                response = requests.post(
                    url,
                    headers={"Content-Type": "application/json"},
                    json=payload,
                    timeout=AUTH_TIMEOUT_SECONDS,
                )
            except (requests.ConnectionError, requests.Timeout) as e:
                if attempt == AUTH_MAX_ATTEMPTS:
                    raise
                reason = type(e).__name__
            else:
                retryable = response.status_code >= 500 or response.status_code == 429
                if not retryable or attempt == AUTH_MAX_ATTEMPTS:
                    response.raise_for_status()
                    return response.json()["idToken"]
                reason = f"HTTP {response.status_code}"
            wait = AUTH_BACKOFF_SECONDS[attempt - 1]
            logger.warning(f"Swift auth attempt {attempt}/{AUTH_MAX_ATTEMPTS} failed "
                           f"({reason}); retrying in {wait}s")
            time.sleep(wait)

    def reauthenticate(self) -> str:
        """Force re-authentication (e.g., after a 401).

        When N workers hit a 401 on the same expired token, only the first
        re-logs in: a token minted in the last REAUTH_DEDUPE_SECONDS is
        handed back as-is (Swift throttles repeated logins)."""
        with self.token_lock:
            fresh = (self.token is not None and
                     time.monotonic() - self._token_obtained_at < REAUTH_DEDUPE_SECONDS)
            if not fresh:
                self.token = None
        return self.authenticate()

    def get_auth_headers(self) -> dict:
        """Get Authorization headers, ensuring token is valid."""
        if not self.token:
            self.authenticate()
        return {"Authorization": f"Bearer {self.token}"}

    def start_pipeline_run(self, metadata: dict = None) -> None:
        """Record pipeline run start in the pipeline schema."""
        retry_db(
            lambda: self.db.execute(
                f'INSERT INTO {SCHEMA_PIPELINE}.pipeline_runs (run_id, pipeline_name, status, started_at, metadata) '
                f'VALUES ($1, $2, $3, $4, $5)',
                str(self.run_id), self._pipeline_name, "running",
                datetime.now(timezone.utc), metadata
            ),
            description="insert pipeline_runs"
        )
        logger.info(f"Pipeline run started: {self.run_id}")

    def complete_pipeline_run(self, status: str, records: int = None,
                              error: str = None, project_counts: dict = None,
                              kept_project_dids: list = None) -> None:
        """Update pipeline run status on completion.

        When project_counts is supplied, merge {"project_counts": {...}} into the
        run's metadata jsonb so the next run can use it as a row-count baseline.
        kept_project_dids goes with it: the projects this run did not load in full,
        whose staging rows the transform must leave alone.
        """
        if project_counts is not None:
            # A dict, not json.dumps: the pool's jsonb codec encodes it. A string was
            # encoded twice, and object || string made metadata an array, so the
            # baseline read back empty and the drop alarm never fired (2026-06-26 to
            # 2026-12-14).
            payload = {
                "project_counts": project_counts,
                "kept_project_dids": sorted(kept_project_dids or []),
            }
            retry_db(
                lambda: self.db.execute(
                    f'UPDATE {SCHEMA_PIPELINE}.pipeline_runs '
                    f'SET status = $1, completed_at = $2, records_extracted = $3, '
                    f'error_message = $4, '
                    f'metadata = COALESCE(metadata, \'{{}}\'::jsonb) || $5::jsonb '
                    f'WHERE run_id = $6',
                    status, datetime.now(timezone.utc), records, error, payload,
                    str(self.run_id)
                ),
                description="update pipeline_runs (with counts)"
            )
        else:
            retry_db(
                lambda: self.db.execute(
                    f'UPDATE {SCHEMA_PIPELINE}.pipeline_runs '
                    f'SET status = $1, completed_at = $2, records_extracted = $3, '
                    f'error_message = $4 WHERE run_id = $5',
                    status, datetime.now(timezone.utc), records, error, str(self.run_id)
                ),
                description="update pipeline_runs"
            )
        logger.info(f"Pipeline run completed: {status}")

    def get_previous_project_counts(self) -> tuple[dict, int]:
        """Return (project_counts dict, total_records) of the most recent prior
        successful run for this pipeline, or ({}, 0) if there is none."""
        row = retry_db(
            lambda: self.db.fetchrow(
                # NOTE: degraded runs intentionally keep status='success', so this baseline
                # may come from a prior partial run whose project_counts omitted a failed
                # project. detect_abnormal_counts still catches 0-row results for such a
                # project; only the >10% drop check is skipped until a clean baseline exists.
                f"SELECT records_extracted, metadata->'project_counts' AS project_counts "
                f"FROM {SCHEMA_PIPELINE}.pipeline_runs "
                f"WHERE pipeline_name = $1 AND status = 'success' "
                f"AND completed_at IS NOT NULL AND run_id <> $2 "
                f"ORDER BY completed_at DESC LIMIT 1",
                self._pipeline_name, str(self.run_id)
            ),
            description="fetch previous project counts"
        )
        if not row:
            return {}, 0
        raw = row["project_counts"]
        if isinstance(raw, str):
            raw = json.loads(raw)
        counts = {k: int(v) for k, v in (raw or {}).items()}
        return counts, int(row["records_extracted"] or 0)

    def increment_loaded(self, count: int) -> None:
        """Thread-safe increment of total_loaded counter."""
        with self.load_lock:
            self.total_loaded += count
