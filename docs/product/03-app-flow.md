# 03 · Pipeline Flow

> **Owner:** Jamil Mendez · **Last reviewed:** 2026-12-30 (section 4 chains; the rest 2026-12-14 against `main` @ `d41adba`)
> **Rule:** every file in `.github/workflows/` must appear in §3. `node scripts/check-product-docs.mjs` fails otherwise.

## 1. Who starts what
| Starter | Role |
|---|---|
| Apps Script, pipeline project | One tick every 5 minutes fires the jobs in `SCHEDULE` (`scripts/pipeline_trigger.gs`) on their own clock |
| Apps Script, daily reports project | Daily reports and the OnPoint feed (`scripts/daily_reports_trigger.gs`) |
| GitHub cron | Backstop, and the watchers that must not depend on Apps Script |
| Another workflow or repo | Chains, see §4 |
| A person | `workflow_dispatch`, available on all but the calendar autorerun |

The `.gs` files are the committed source. What is installed in Apps Script is a paste of them and can drift.

## 2. The daily rhythm
| Time | Job | Workflow |
|---|---|---|
| every 5 min | User priorities; Swift daily reports; revenue mail check | `pipeline-priorities.yml`, `daily-reports-rolling.yml`, `gmail-pipeline.yml` |
| every 15 min | OnPoint daily reports; schedule feed audit | `onpoint-daily-reports.yml`, `schedule-feed-audit.yml` |
| 12:01 AM ET | Asset tasks, full load, then exports and invoicing | `pipeline-asset-tasks.yml` |
| 12:13 AM ET | Priorities with Excel export | `pipeline-priorities.yml` |
| 12:17 AM ET | QA forms | `pipeline-forms.yml` |
| 1:15 AM ET | Timer backfill and exports | `pipeline-timer.yml` |
| 2:00 AM ET | Open Items data, then the report | `pipeline-open-items-data.yml` |
| 5:00 AM and 5:00 PM ET | Calendar | `pipeline-calendar-events.yml` |
| 9:00 AM ET | Duplicate assets | `duplicate-asset-watch.yml` |
| 10:13 PM ET | Organizations and projects | `pipeline-orgs.yml` |
| 6:00 PM PHT | Package email scrape in `gmail-scraper`, then the second asset-task load | `pipeline-asset-tasks.yml` |
| 7:00 PM PHT | Roster sync | `sync-employees.yml` |
| 8:00 PM PHT | Schedule changes sync | `sync-schedule-changes.yml` |
| Mon 6:00 PM ET | Holiday watch | `holiday-feed-watch.yml` |
| Sat 6:00 PM ET | Full walk of the incremental shadow | `pipeline-asset-tasks-inc.yml` |

## 3. Workflows
"Team" is the pipeline alert list in `pipeline_notifier.py`; "Owner" is the pipeline owner only. Cron times are UTC.

### 3.1 Loads
| Workflow | Extra triggers | Writes | Email |
|---|---|---|---|
| `pipeline-asset-tasks.yml` | dispatch only | `raw_asset_tasks`, `stg_assets`, `stg_asset_tasks`, core MVs | Team |
| `pipeline-asset-tasks-inc.yml` | cron hourly at :20 | `raw_asset_tasks_inc`, `stg_assets_inc`, `stg_asset_tasks_inc` (shadow) | none |
| `pipeline-orgs.yml` | dispatch only | `stg_organizations`, `stg_projects` | Team |
| `pipeline-priorities.yml` | dispatch only | `stg_user_priorities`; Drive export once a day | Team, only if the retry fails |
| `pipeline-forms.yml` | dispatch only | `raw_form_qa_ts*`, `stg_qa_form`; Drive export | Team; Owner for form discovery |
| `pipeline-invoicing.yml` | started by asset tasks | `stg_invoicing_form`, quote MVs | Team |
| `pipeline-timer.yml` | dispatch only | `asset_did` backfill, MVs; raw and clean exports | Team; Owner if an export is missing |
| `pipeline-open-items-data.yml` | dispatch only | `stg_targeted_asset_tasks`, `stg_targeted_task_requirements` | none |
| `gmail-pipeline.yml` | when the Daily Revenue Report email is unread | `stg_ar_aging`, `stg_sales_detail` | Team |
| `daily-reports-rolling.yml` | also a 90-day run on Sundays | `stg_daily_reports`, `stg_daily_report_hours`, `stg_daily_report_attendance` | Owner, failure only |
| `daily-reports.yml` | dispatch only; older daily and month-half runs | same tables | Owner |
| `onpoint-daily-reports.yml` | cron every 15 min | `stg_onpoint_daily_reports`, `stg_onpoint_users` | Owner, failure only |
| `pipeline-calendar-events.yml` | dispatch only | `stg_calendar_events` | none |
| `pipeline-calendar-events-autorerun.yml` | when the calendar run fails | reruns it after 10 min, at most twice | none |
| `sync-employees.yml` | cron 23:00; HR sheet menu | `ref_employees`, `ref_employee_approvers` | none |
| `sync-schedule-changes.yml` | cron 00:00 | `stg_schedule_change_history` | none |

### 3.2 Exports
| Workflow | Trigger | Delivers |
|---|---|---|
| `pipeline-asset-tasks-export.yml` | nightly asset tasks | Asset task files on Drive, emailed to the team |
| `timer-clean-export.yml` | by hand, to recover a missed export | Clean timer file |

### 3.3 Watchers and audits
| Workflow | Trigger | Alerts |
|---|---|---|
| `dispatch-cadence-watch.yml` | cron every 15 min, never by dispatch | Owner: no dispatch for 30 min (45 for OnPoint), a reminder every 6 h, and recovery |
| `pipeline-health-watch.yml` | cron 18:00 | Owner, only with findings |
| `schedule-feed-audit.yml` | dispatch every 15 min; cron hourly | Owner, plus a notice to the members who plan tasks |
| `duplicate-asset-watch.yml` | dispatch, daily | Owner, only with findings |
| `holiday-feed-watch.yml` | dispatch Monday; cron Thursday 22:00 | Owner, with proposed SQL; never writes the calendar |
| `roster-gap-watcher.yml` | cron 20:00 | Google Chat space; also syncs the roster |
| `_probe-tsc-sizes.yml` | by hand | none, a size report as a download |
| `docs-check.yml` | pull request, push to `main` | fails the check when these docs are behind |

## 4. Chains

```mermaid
flowchart TD
  N[12:01 AM ET asset tasks] --> E[asset tasks export]
  N --> I[invoicing]
  N -->|Monday| PO[invoicing PO report]
  S[6 PM PHT package scrape] --> A2[second asset-task load]
  A2 --> V[date validator]
  A2 -->|Friday| W[weekly compliance report]
  N --> CP[Invoice Compliance page in OnPoint]
  A2 --> CP
  O[2 AM ET Open Items data] -->|Monday, Friday| OR[Open Items report]
  M[Daily Revenue Report email] --> G[AR aging, then sales]
```

If there is no package scrape on a Friday, there is no weekly compliance report that day (accepted).
The Invoice Compliance page is rebuilt after every full load, so it is at most a day old; a failed start leaves the previous page up.
Reports and the date validator live in their own repositories.

## 5. Key journeys
**Asset tasks.** Each TS project is read in parallel. A failed project is retried up to 3 times, 5 minutes apart. The run compares row counts with the last run; a drop of more than 10% should turn the email red and hold back the export (the comparison is repaired in PR #151). Then assets and tasks are merged, `asset_did` is filled in and the views refresh. Known gap: [02 §11](./02-technical-requirements.md#11-known-technical-gaps).

**Revenue email.** Apps Script finds the unread email and starts the workflow. AR aging loads first, then sales. An email is keyed by its received time, so it loads once. If its load fails partway it is tried again after 2 minutes and on the next runs, and given up after 6 attempts. A second email on the same Eastern day replaces the first in staging.

**Daily reports.** Swift and OnPoint land in separate tables. `analytics.v_daily_report_approvals` lays a filed OnPoint report over the Swift one for the same person and day, and DRMC reads the result. The list of person-days comes from `analytics.v_daily_report_days` (migration 305): the Swift rows, plus a generated pending row for each active employee and day from 2027-01-01, because Swift's pre-created rows stop at 2026-12-31. A Swift row always wins.

**Timers.** My Timers holds the live entries. pg_cron copies them to `stg_timer_entries_clean` (hourly at :20) and refills `stg_timer_activities_clean` (hourly at :35), which the reports read.

**A new TS project.** It appears in the nightly organizations load, gets its own raw partition on the first asset-task run, and its QA form is found by title and registered with a confirmation email.

## 6. Email statuses
| Status | Meaning |
|---|---|
| SUCCESS | The run finished. Check the row counts: 0 new rows can still be a problem |
| PARTIAL FAILURE | Some data did not load; the rest did |
| ABNORMAL ROW COUNT | Loaded, but a project shrank by more than 10% |
| FAILED | The run stopped |
