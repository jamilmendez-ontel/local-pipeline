# 06 · Roadmap and Open Items

> **Owner:** Jamil Mendez · **Last reviewed:** 2026-12-14 against `main` @ `d41adba`
> Move items between sections in the same PR that changes their state.

## 1. Shipped (timeline)
| Phase | Dates (2026) | Delivered |
|---|---|---|
| **Foundation** | Feb to Mar | Swift, forms, timer, AR aging and sales loads; analytics views |
| **Off the laptop** | Apr to May | GitHub Actions and Apps Script replace Windows Task Scheduler |
| **Quote and reorganization** | Jun | Quote views, `app_quote` and `app_timer` schemas, one lookup schema, calendar rebuild |
| **DRMC feeds** | Jun to Aug | Rolling daily reports, approval and HR review views, email aliases, revenue attribution |
| **Trust** | Jul to Aug | Row-count guard and retries, schedule feed audit, warehouse health watcher, automatic TS coverage |
| **Lighter on the database** | Sep to Dec | Changed-only writes, refreshes skipped when nothing changed, better indexes |
| **My Timers as the source** | Oct to Nov | Clean timers from My Timers; old timer emails, forms and v1 extract retired |
| **OnPoint** | Nov to Dec | Daily reports from OnPoint into DRMC; cadence watcher |
| **Sales file checks** | Dec 14 | Both QuickBooks sales exports load; a missing, unreadable or empty file turns the run email red (#147) |
| **Daylight saving** | Nov to Dec | US-hours roles keep Eastern time in tardy and schedule views |

## 2. In flight
| Item | State on 2026-12-14 | Next step |
|---|---|---|
| Gmail loads: retry a load that failed partway (#148) | Open | One approval |
| Asset tasks: keep a project that did not load, repair the drop alarm (#151) | Open | One approval |
| Row level security on the remaining tables (#149, migration 304) | Applied; file in the PR | One approval |
| Shift rule for US daylight saving (#146, migration 303) | Applied; approved | Merge |
| Reliable trigger for the cadence watcher (#145, migration 302) | Applied, switched off | Owner stores the token, then activate, then merge |
| Drop the v1 raw timer table (migration 307, 2026-12-30) | Archived and checked; moved to `legacy_raw` on 2026-12-30 | Check the logs at least every 7 days for readers, drop not before 2027-02-03 |
| Incremental asset tasks | Shadow, compared nightly | Plan the switch of every reader |
| Start the Invoice Compliance page job after each full load (2026-12-30) | In the PR; the job itself is in `report-automation` | One approval; merge after the `report-automation` side |

## 3. Waiting on a decision
| Decision | Current |
|---|---|
| Switch reports to the incremental tables | Full load stays the source |
| Seed the remaining GC tracker projects | Not started |
| Retire the older `daily-reports` runs now covered by the rolling one | Both can run |

## 4. Backlog
### Reliability (first)
- Stop a priorities load when a page fails, and add a row floor.
- Download targeted report data before replacing the old rows.
- Run the Python tests in CI.

### Engineering
- Remove or repair `extract_requirements.py`, `load_historical_timer.py` and the old full sequence in `main.py`.
- Log calendar runs in `pipeline_runs`.
- Capture the definitions of tables that were created outside `migrations/`.

### Docs
- Correct the root README where it no longer matches the code: the workflow table, the latest migration number and the status of 285.
- `DATA_PIPELINE_DOCUMENTATION.md` and `docs/data_dictionary.md` describe an earlier system. Retire them or rewrite them.

## 5. How this page is kept current
The PR that opens, merges or parks an item updates its row. Dates are the day the state was checked.
