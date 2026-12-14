# 01 · Product Requirements (PRD)

> **Product:** Local Pipeline (the OntelDB data pipeline) · **Owner:** Jamil Mendez · **Status:** Live since 2026-02 · **Last reviewed:** 2026-12-14
> **Audience:** management and decision makers. Technical detail in [02](./02-technical-requirements.md); schedules in [03](./03-app-flow.md).

## 1. Problem
- Ontel's work is spread over Swift (tasks, forms, timers), OnPoint (daily reports), Gmail attachments (QuickBooks exports) and Google Sheets and Calendar. None of them can answer a question that crosses two systems.
- Swift's own reports are too slow or too narrow for daily management use.
- Copying exports by hand is slow, and mistakes are not noticed.

## 2. Product vision
**One warehouse, OntelDB, that is fresh every morning and that every Ontel report and app can trust.**
The pipeline loads it, cleans it, and says so when something did not arrive.

## 3. Users
| Persona | How they use it | What they need |
|---|---|---|
| **Apps** (DRMC, My Timers, Quote Automation, date validator) | Read `analytics` views and staging tables | Correct rows, stable view shapes, fresh data |
| **Reports** (daily finance, weekly compliance, open items, invoicing, ops) | Read the warehouse after the nightly load | Data complete before the report runs |
| **Operations and finance** | Excel exports on Drive, by email | The file each day, or a clear notice that it is missing |
| **Data team** | Run emails and watcher alerts | To know about a failure before a user does |

## 4. Goals and success metrics
Measured on 2026-12-14 from `pipeline.pipeline_runs`, last 30 days.

| Goal | Metric | Today |
|---|---|---|
| Runs succeed | Successful runs | 2 failed of about 22,000 logged |
| Priorities are near live | Refresh cadence | every 5 min, 8,622 runs |
| Daily reports are near live | Swift every 5 min, OnPoint about every 15 min | 8,601 and 1,409 runs |
| Asset tasks fresh by morning | Full loads | 51, about two per working day |
| Nothing fails silently | A watcher or a red email for each failure type | partly met, see [02 §11](./02-technical-requirements.md#11-known-technical-gaps) |

A run logged as `success` can still be degraded (a project failed, or a file was missing). The run email shows it; this table does not.

## 5. Scope: capabilities
All are live unless marked.

| # | Capability | What it delivers |
|---|---|---|
| C1 | Swift core | Organizations, projects, assets and about 3 million tasks for TS13 and later; new TS projects are picked up without a code change |
| C2 | User priorities | Each member's open tasks, with corrected schedule times where Swift stored them 12 hours early |
| C3 | QA forms | Form answers per TS project; new forms are discovered and registered automatically |
| C4 | Daily reports | Swift and OnPoint reports side by side for DRMC |
| C5 | Timers | Clean timer table refilled hourly from My Timers; Excel exports |
| C6 | Finance | AR aging and sales detail from the Daily Revenue Report email; invoicing forms |
| C7 | People | Roster, approvers, schedule changes, email aliases from the HR sheets |
| C8 | Calendar and holidays | Leave and events with normalized names; proclamation watch |
| C9 | Report data | Targeted snapshots for the Open Items Report; revenue attribution |
| C10 | Exports and triggers | Asset task, QA form, priorities and timer files; starts the downstream repos |
| C11 | Watchers | Dispatch cadence, warehouse health, duplicate assets, roster gaps, schedule feed |
| C12 | Incremental asset tasks (shadow) | Changed-only walk, compared nightly with the full load; not yet what reports read |

## 6. Non-goals
- No user interface. Screens belong to DRMC, My Timers and Quote Automation.
- No report writing. Reports live in `report-automation`.
- It does not write to Swift, OnPoint or QuickBooks. It reads them and corrects only its own copy.
- It does not own app state: each `app_*` schema belongs to its app.

## 7. Constraints and assumptions
- Swift has no change feed for everything we need, so the nightly load reads whole projects.
- The database is small (2 GB of memory), so loads write only what changed.
- Finance data depends on accounting attaching the right QuickBooks export.
- Everything runs on GitHub Actions and Apps Script. There is no server.

## 8. Open questions
| Question | Owner |
|---|---|
| When do reports move from the full asset-task load to the incremental tables? | Jamil |
| When does the dispatch watcher get its own reliable trigger (migration 302)? | Jamil |

## 9. Related documents
[02 Technical requirements](./02-technical-requirements.md) · [03 Pipeline flow](./03-app-flow.md) · [05 Backend schema](./05-backend-schema.md) · [06 Roadmap](./06-roadmap.md)
