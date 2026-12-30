# 02 · Technical Requirements

> **Owner:** Jamil Mendez · **Last reviewed:** 2026-12-14 against `main` @ `d41adba`
> **Audience:** a developer who has to run, change, or take over the pipeline.

## 1. System context

```mermaid
flowchart LR
  AS[Apps Script schedulers] -->|repository_dispatch| GHA[GitHub Actions]
  CRON[GitHub cron backstops] --> GHA
  SW[Swift API] --> GHA
  OP[OnPoint API] --> GHA
  GM[Gmail attachments] --> GHA
  GC[Google Calendar and Sheets] --> GHA
  GHA --> RAW[(data_raw)] --> STG[(data_staging)] --> AN[(analytics)]
  PG[pg_cron refreshes] --> AN
  AN --> APPS[DRMC, My Timers, Quote Automation]
  AN --> REP[report-automation, date-validator]
  GHA --> DRV[Drive exports and run emails]
  GCP[ontel-data-platform on GCP] --> STG
```

## 2. Stack
| Layer | Choice | Note |
|---|---|---|
| Language | Python 3.12 in CI | `requirements.txt` |
| Database | Supabase Postgres (OntelDB) | `asyncpg`, session pooler; the incremental walk uses the transaction pooler |
| Runner | GitHub Actions | 26 workflows, see [03](./03-app-flow.md) |
| Scheduler | Google Apps Script | `scripts/pipeline_trigger.gs`, `scripts/daily_reports_trigger.gs` |
| In-database jobs | pg_cron | see [05 §4](./05-backend-schema.md#4-functions-and-scheduled-jobs) |
| AI | Anthropic API | Calendar text and name matching only |

## 3. Code layout
| Path | Contents |
|---|---|
| `swift_api_pipeline/main.py` | Entry point: `--pipeline <name>` runs one pipeline |
| `swift_api_pipeline/extract_*.py` | One extractor per source |
| `swift_api_pipeline/transform.py` | Raw to staging, MV refresh |
| `swift_api_pipeline/db.py`, `db_tx.py` | Connection pools and retry |
| `swift_api_pipeline/pipeline_notifier.py` | Run emails |
| `swift_api_pipeline/*_watcher.py`, `*_audit*.py` | Watchers and audits |
| `swift_api_pipeline/migrations/` | Numbered SQL, see [05 §6](./05-backend-schema.md#6-migration-ledger) |
| `scripts/` | Apps Script sources, pasted whole into their projects |
| `scripts-reference/` | Excel exports and Drive uploads used by the workflows |

`main.py` without arguments still runs an old full sequence. No workflow uses it. The retired v1 timer extract is no longer part of it.

## 4. Authentication and authorization
| Concern | Implementation |
|---|---|
| Swift | Password login for a token; 5 login attempts with backoff (`base_extractor.py`) |
| Google | One OAuth token file per use (mail, sheets, calendar, chat, shared Drive), rebuilt from secrets on each run |
| OnPoint | Personal access token with time-admin scope |
| Database | Service login from secrets; row level security is for every other role ([05 §1](./05-backend-schema.md#1-security-model)) |
| Changes | `main` is protected: a pull request with one approval from someone other than the author |

## 5. Integrations
| System | Used for | Failure behavior |
|---|---|---|
| Swift REST API | Tasks, assets, forms, priorities, daily reports | Retries per page; asset-task projects get 3 more rounds, 5 minutes apart |
| Swift activity feed | Checking schedule times | The run fails below 90% coverage |
| OnPoint API | Filed daily reports, users | 4 attempts; refuses a full page (200-row cap) or an empty window |
| Gmail | Revenue attachments; sending run emails | Headless runs fail fast when the token is unusable |
| Google Calendar | Leave, holidays, events | 4 attempts in the job, then up to 2 automatic reruns |
| Google Sheets | Roster, schedule changes | Stops when the sheet has under half of the known rows |
| Google Drive | Exports | Shared-folder copy may fail without failing the run |
| Google Chat | Roster gaps | Skipped when no space is configured |
| Anthropic | Calendar normalization | Falls back to "needs review", never stops the run |
| lawphil, Official Gazette, Nager.Date | Holiday watch | One source may be down |
| GitHub API | Dispatches to other repos, cadence watch | Cross-repo dispatch failure is a warning |

## 6. Non-functional requirements
| Area | Requirement | How |
|---|---|---|
| Freshness | Priorities and daily reports within about 5 min | Apps Script triggers; GitHub cron is only a backstop because it often runs late or not at all |
| Load on the database | Write only rows that changed | Temp table and merge (`PipelineDB.copy_merge`, `daily_reports_merge.py`, `transform.py`) |
| Idempotency | A second run changes nothing | Upserts on natural keys; Gmail loads keyed on the email's received time |
| Wipe protection | A short source must not empty a table | Row-count floors in the roster, schedule, OnPoint and raw asset-task loads. Not everywhere, see §11 |
| Time zones | Business days are Eastern; member-facing times also Philippine | `America/New_York` conversion in SQL; US-hours roles keep Eastern hours across daylight saving |
| Send safety | Alerts go to the data team; member notices only from the schedule audit | Recipients are set in code |
| Audit | Each logged run has one row | `pipeline.pipeline_runs`. Calendar events does not write one |

`loaded_at` on merged tables means "this row last changed", not "last loaded".

## 7. Environments and configuration
There is one environment: production. Workflows run from `main`. Locally, use `swift_api_pipeline/.env`; the direct database host is IPv6 only, so use the session pooler host when WARP is off.

| Purpose | Names (values are secret unless noted) |
|---|---|
| Swift | `SWIFT_EMAIL`, `SWIFT_PASSWORD` |
| Database | `SUPABASE_HOST`, `SUPABASE_PORT`, `SUPABASE_DB`, `SUPABASE_USER`, `SUPABASE_PASSWORD`, `SUPABASE_TX_HOST`, `SUPABASE_TX_PORT`, `SUPABASE_TX_USER`, `SUPABASE_TX_CA_FILE`, `POOL_MIN_SIZE`, `TX_POOL_MAX_SIZE` |
| Google (secrets) | `NOTIFIER_CREDENTIALS_JSON`, `NOTIFIER_TOKEN_PICKLE`, `SHEETS_TOKEN_PICKLE`, `SHEETS_RW_TOKEN_PICKLE`, `CALENDAR_TOKEN_PICKLE`, `CHAT_TOKEN_PICKLE`, `DRIVE_SHARED_TOKEN_PICKLE` |
| OnPoint | `ONPOINT_PAT`, `ONPOINT_API_BASE` (not secret) |
| AI | `CLAUDE_API_KEY` |
| GitHub | `DATE_VALIDATOR_DISPATCH_PAT`, built-in `GITHUB_TOKEN`, Apps Script property `GITHUB_TOKEN` |
| Behavior (not secret) | `REPORT_NAME`, `USER_PRIORITIES_FORCE`, `GMAIL_NO_INTERACTIVE`, `SCHEDULE_SHEETS_TOKEN`, repo variable `ROSTER_WATCH_CHAT_SPACE` |

## 8. Testing and quality gates
| Gate | Command | Today |
|---|---|---|
| Unit | `cd swift_api_pipeline && python -m pytest tests` | 256 passed on 2026-12-14, plus the database test |
| Root tests | `python -m pytest test_*.py` | 231 passed on 2026-12-14 |
| Database test | `tests/test_db_tx.py` | needs `.env`; skip with `--ignore` |
| Scheduler logic | `node scripts/sim_pipeline_trigger_scheduler.js` | by hand |
| Docs | `node scripts/check-product-docs.mjs` | in CI |
| Dependencies | Dependabot | 0 open alerts |

CI runs only the docs check. The Python tests are run by hand before a merge.

## 9. Operations runbook
Merging to `main` is the deploy. Apps Script files are pasted whole into their project by hand.

| Symptom | First checks |
|---|---|
| A run email is red | The error in the email, then the workflow log. PARTIAL FAILURE means part of the data loaded |
| Sales or AR aging shows 0 new rows, or a red email about the file | The attachment names in that day's Daily Revenue Report email. Sales needs the Product/Service export; the by-date one also loads |
| Several feeds stop together | The Apps Script GitHub token (it expires), then the dispatch cadence alert |
| One TS project's tasks are missing | `error_message` of the last `asset_tasks_extract` run; recover with `main.py --pipeline asset_tasks --project TSnn` |
| A report has old numbers | `loaded_at` in the source table, then the pg_cron job for its materialized view |
| DRMC pages are slow | Refresh jobs for `mv_daily_report_task_rollup` and `mv_hr_report_review` |
| Priorities look wrong but fresh | `USER_PRIORITIES_FORCE=1` reloads without the unchanged check |

Past incidents and their causes are told in the root README and in `docs/`.

## 10. Decision log
| # | Date | Decision | Why |
|---|---|---|---|
| D1 | 2026-05-28 | GitHub Actions and Apps Script replace Windows Task Scheduler | Runs must not depend on one laptop |
| D2 | 2026-07 | The incremental walk is built as a shadow first | Asset tasks feed everything, so it must match for days before a switch |
| D3 | 2026-08-14 | The activity feed wins over Swift's stored schedule time | Swift stores timed schedules 12 hours early |
| D4 | 2026-09-08 | Loads write only changed rows; cadences are not thinned | Write volume was the cost, not frequency |
| D5 | 2026-09-17 | The system never removes a timer entry | Automatic clean-up had removed real work |
| D6 | 2026-10-26 | One Apps Script scheduler with a table of jobs | The limit of 20 triggers was reached |
| D7 | 2026-11-04 | Reports read timers from My Timers | Members fix their own entries there |
| D8 | 2026-11-04 | AR aging columns are found by header name | A layout change had loaded Past Due blank |
| D9 | 2026-12-04 | No develop branch: PR and one approval into `main` | Schedules run from `main` |

The cadence watcher never uses the Apps Script token to read run history. Its 15-minute start does use that token (accepted 2026-12-14), so GitHub's own schedule stays as the backstop.

## 11. Known technical gaps
| Gap | Risk | Suggested fix |
|---|---|---|
| **A TS project that fails to download disappears from `stg_asset_tasks` until the next good run.** The merge removes every task missing from the run, including those of the failed project (`transform.py`, `build_asset_tasks_merge_sql`). The run note says "old data retained", which is true only for the raw table | Happened on 2026-10-24 (TS19, TS20), 2026-10-27 and 2026-11-02 (TS20); up to about a day each | Fix in PR #151: projects that did not load keep their rows. Remove this row when it merges |
| The alarm for a drop of more than 10% has not fired since June: the saved row counts cannot be read back | A short load is not noticed | Fix in PR #151 |
| A priorities pull that gives up on a page is loaded as complete (`extract.py`), and the missing rows are removed | Two sudden drops seen (2026-09-16: 11,884 to 6,362; 2026-10-25: 11,028 to 7,461), cause not confirmed | Raise when a page fails; add a row floor |
| Targeted report tables are cleared before the download starts | An outage leaves the Open Items data empty | Download first, then replace |
| The Swift daily-report client reuses its old token after a 401 | A long run could fail when the token expires | Force a new login |
| `extract_requirements.py` and `load_historical_timer.py` import a helper that no longer exists | They cannot start; nothing schedules them | Remove or repair |
| `stg_assets` and `stg_qa_form` are cleared first and refilled in later steps | Readers can see an empty or partial table, for minutes in the case of `stg_assets` | Use the merge pattern |
| CI does not run the Python tests | A broken change can merge | Add a test workflow |
| GitHub runs the 15-minute cadence watcher only 1 to 4 times a day | A stopped feed can go unnoticed for hours | Migrations 302 + 308 (#145) |
| The schema cannot be rebuilt from `migrations/` alone: some tables were created elsewhere | Slow recovery | Capture the missing definitions |
