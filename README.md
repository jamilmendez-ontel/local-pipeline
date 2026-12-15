# Local Pipeline — Swift API → Supabase ETL

> **Product documentation:** [`docs/product/`](docs/product/README.md): purpose, architecture, workflows, schema, roadmap. Update it in the same PR as the code.

ETL pipeline that extracts data from the Swift Projects API, Gmail, and
Google Calendar/Sheets, transforms it into clean staging tables, and
maintains analytics views in Supabase (PostgreSQL).

```
Swift API ───┐
Gmail ───────┼──► data_raw (JSONB) ──► data_staging (normalized) ──► analytics (views/MVs)
Calendar ────┤
Sheets ──────┘
```

## Database schemas

| Schema | Purpose |
|--------|---------|
| `data_raw` | Raw API responses (JSONB) for the heavy pipelines |
| `data_staging` | Cleaned, normalized staging tables (asyncpg COPY-loaded) |
| `analytics` | Pre-joined views + materialized views for downstream reports |
| `reference` | Manually-maintained lookup tables (`report_targets`, `report_group_meta`, etc.) |
| `pipeline` | Run-tracking metadata (`pipeline_runs`) |
| `agent` | DARA assistant's `schema_metadata` table |

## Automation — GitHub Actions only (Windows Task Scheduler retired 2026-05-28)

All nightly pipelines run as GHA workflows in this repo, fired by Apps
Script under the notifier account. See `scripts/pipeline_trigger.gs` for the
full schedule.

**One scheduler trigger (since 2026-10-26).** Apps Script allows 20 triggers
per script and the old one-trigger-per-job layout hit that limit. Every daily
and weekly job is now a row in `SCHEDULE` at the bottom of
`pipeline_trigger.gs` (id, time zone, local time, optional weekdays). A single
`runScheduler()` trigger runs every 5 minutes and fires each job once per
local day, on the job's own clock (so the Manila jobs follow PHT with no
daylight-saving twins), retrying a failed dispatch on the next tick for up to
60 minutes and skipping the day after that. Only the frequent jobs keep their
own triggers (priorities, revenue mail watch, schedule feed audit): 4 triggers
in total. To change a time, edit `SCHEDULE` and paste the whole file;
`previewSchedule()` logs what each job will do right now. Install or reinstall
with `setupScheduler()` between 10 AM and 5 PM ET (it refuses while a job is
due). Logic check: `node scripts/sim_pipeline_trigger_scheduler.js`.

| Workflow | Trigger | What it refreshes |
|---|---|---|
| `pipeline-orgs.yml` | Nightly Apps Script | Orgs + projects (Phase 1, must run first) |
| `pipeline-timer.yml` | Apps Script ~1:15 AM ET (13:15 PHT) | The one daily timer run: asset_did backfill + Excel exports (raw + clean, Drive + email; Sheena's report reads the 13:15 PHT clean export) + MV refresh. **The Swift v1 `stg_timer_activities` reload was retired 2026-11-25** (migration 297 moved its last readers to the clean table; the raw export reads timer sync v2 `stg_timer_activities_inc`; v1 is frozen at its 11-25 01:19 ET load). No clean rebuild here: pg_cron job 55 rebuilds `stg_timer_activities_clean` from My Timers hourly at :35 (migration 288). **No member emails** |
| `pipeline-priorities.yml` | Nightly Apps Script | `stg_user_priorities` |
| `pipeline-forms.yml` | Nightly Apps Script | `stg_qa_form`. Before extraction, auto-discovers new TS projects' QA forms via the Swift REST API and registers them (see below) |
| `pipeline-timer-discrepancies.yml` | Nightly Apps Script | Google Form → `stg_timer_discrepancies` |
| `pipeline-calendar-events.yml` | Apps Script (5 AM & 5 PM ET) | Google Calendar → `stg_calendar_events` (incremental, AI-normalized; per-kind `analytics.v_calendar_*` views). Self-heals on failure: 4 in-job attempts with backoff, plus the auto-rerun workflow below |
| `pipeline-calendar-events-autorerun.yml` | `workflow_run` on calendar-events failure | Safety net: waits 10 min then re-runs the failed calendar-events jobs, up to 2 automatic reruns (`run_attempt < 3`), so a failed run recovers in ~20-30 min instead of waiting ~12h for the next dispatch |
| `pipeline-asset-tasks.yml` | Nightly Apps Script + 6 PM PHT chain | Heavy (~40-90 min, job limit 180 min since 2026-10-29): asset_tasks → MVs → end-of-run dispatches. `downstream=all` (nightly 12:01 AM ET: export + Mon invoicing/PO; the validator is NOT fired here), `validator` (6 PM PHT run fired by gmail-scraper on success: date-validator + Fri weekly compliance since 2026-12-07), `none` |
| `pipeline-asset-tasks-inc.yml` | Hourly GHA cron :20 (pilot); audit only on manual dispatch (gate moved to GCP 2026-12-07) | SHADOW: incremental asset-tasks walker → `*_inc` tables + drift audit (see below) |
| `onpoint-daily-reports.yml` | `repository_dispatch` `onpoint-daily-reports` about every 15 min from the Apps Script 5-min rolling trigger (`scripts/daily_reports_trigger.gs`, since 2026-11-26); GHA cron :07/:22/:37/:52 kept as a backstop only (GitHub fired it ~3 times a day) | OnPoint daily reports (onpoint.ontel.co, where the team files and clocks in since 2026-11) -> `data_staging.stg_onpoint_daily_reports` + `stg_onpoint_users` (migration 293). Re-pulls the last 14 report dates each run (`workflow_dispatch` `days` for a backfill); DRMC reads them through `analytics.v_daily_report_approvals` / `v_hr_report_review` (migration 294). Failure email only |
| `pipeline-open-items-data.yml` | Nightly Apps Script | OIR-scoped Swift snapshots + downstream report dispatch |
| `gmail-pipeline.yml` | Apps Script gmail_trigger.gs (frequent) | AR aging + sales detail when Daily Revenue Report email arrives |
| `pipeline-health-watch.yml` | Daily 18:00 UTC | Warehouse health checks (failed cron runs, stale refreshes, blank tables, slow rebuild; the rebuild alarm auto-resets its pg_stat high-water after firing so one outlier can't re-email daily); emails Jamil only on findings, silent when healthy |
| `dispatch-cadence-watch.yml` | OntelDB pg_cron job `dispatch-cadence-watch` every 15 min (:07/:22/:37/:52, migration 302, `workflow_dispatch` with the same PAT as the Apps Script triggers, Vault `github_cadence_watch_token`; update that copy when the PAT is replaced); GHA cron as backstop (GitHub really runs it 1-4 times a day); never `repository_dispatch` | Dispatch heartbeat (INIT-827): lists runs with the built-in `GITHUB_TOKEN` (`actions: read`), so the check does not depend on the Apps Script PAT it watches. Its pg_cron trigger does: if that PAT dies, the alert waits for the next GHA backstop run. Breach = newest `repository_dispatch` run older than 30 min for any workflow, or for either 5-min heartbeat (Daily Reports Rolling = ontel Apps Script, User Priorities = nanoninth Apps Script, so a token dead in one project is caught too), plus **OnPoint Daily Reports** (the DRMC feed dispatched about every 15 min by the same Rolling trigger) at **45 min**, since that dispatch sits in its own try/catch and can fail while Rolling stays green (2026-12-02 had a 68-min gap; normal gaps 15-20 min, outliers 33-35), plus **Watcher trigger (pg_cron)** at 45 min (only runs titled `(pg_cron)` count: the job sends `inputs.source=pg_cron`, so a manual run cannot hide a dead trigger; an alert where only this check is breached says so and does not blame the Apps Script PAT), so a stopped trigger is reported by the next backstop run. Emails Jamil once per outage, a reminder every 6 h, once on recovery; the alerting state rides in `actions/cache`. 30 days of history: dispatches run 24/7, worst normal gap 5.6 min. `workflow_dispatch`: `source` (leave `manual`), `dry_run`, `threshold_min` (OnPoint Daily Reports never goes below its 45; 0 breaches every check and exercises the email path; the next run sends the recovery email). Local: `python swift_api_pipeline/dispatch_cadence_watcher.py --dry-run` |
| `holiday-feed-watch.yml` | Apps Script Mon 6 PM ET + cron Thu 22:00 UTC backstop | PH holiday proclamation watch: lawphil proclamation index (+ Official Gazette RSS when not 403-blocked) + Nager.Date vs `reference.ref_holidays`; emails Jamil proposed INSERT/UPDATE SQL (never writes the table), silent when nothing new (see below) |
| `duplicate-asset-watch.yml` | Apps Script daily 9 AM ET (no cron backstop: stateless) | Swift assets created twice (same project, path and name), which leave timer (clean table) / QA form `asset_did` empty; emails Jamil an HTML report (Ontel style: KPI cards, sections fix-first / merge / clutter, blank timers + hours per site) with workbooks attached, one for all CGs plus one per CG (CG1 Verizon / CG2 AT&T-DISH / CG3 TMO-USCC from `stg_assets.carrier_group`) to share with each team (Summary, Groups, Copies, Blank timers); new groups daily, full list Mondays ET; never writes |
| `sync-schedule-changes.yml` | Apps Script scheduler daily 8 PM PHT (`schedule_changes`, Asia/Manila clock) + cron 00:00 UTC backstop | HR schedule-changes sheet → `raw_schedule_changes` / `stg_schedule_change_history` / `v_employee_schedule_history` (DRMC directory Schedule history); idempotent upsert-then-prune, so the 8 AM PHT backstop is harmless; `workflow_dispatch` has a `dry_run` input |
| `sync-employees.yml` | Apps Script scheduler daily 7 PM PHT (`employee_sync` in `SCHEDULE`, Asia/Manila clock) + cron 23:00 UTC backstop; also the HR sheet's "Sync to Supabase" menu button (`repository_dispatch`) and `workflow_dispatch` with an `effective_date` | HR "Active Employee Information" sheet → `reference.ref_employees` (+ `ref_employee_approvers`) via `sync_employees.py --apply`; runs an hour before the schedule-changes sync that resolves emp_ids against it; resignation-on-absence guarded by a 50% row-count floor. Daily since 2026-09-16 (#75); before that it only ran from the menu button (4 runs ever) |

Exact times live in `SCHEDULE` in `scripts/pipeline_trigger.gs`. The
`pipeline-asset-tasks` workflow fires downstream dispatches at end-of-run
(export, discrepancies, validator, weekly compliance; weekly compliance
rides the 6 PM PHT second run on Fridays, ~5:35 AM EST / ~6:35 AM EDT). The
`pipeline-open-items-data` workflow fires a downstream report email
dispatch based on day-of-week.

Cross-repo dispatches use a dispatch PAT stored in GHA secrets.

## Pipeline architecture (`swift_api_pipeline/`)

```
main.py
├── Phase 1: Organizations & Projects
│   └── pipeline.py + transform.py → stg_organizations, stg_projects
│
├── Phase 2: Parallel (ThreadPoolExecutor)
│   ├── extract_asset_tasks.py → raw_asset_tasks (6 workers, COPY)
│   │   └── transform.py → stg_assets (RPC), stg_asset_tasks (server-side SQL)
│   ├── pipeline.py:user_priorities → raw_user_priorities → stg_user_priorities
│   ├── extract_forms.py → raw_form_qa_ts13..ts19 (dynamic, `reference.ref_qa_forms`) → stg_qa_form
│   └── extract_timer.py → raw_timer_activities → stg_timer_activities (mv_project_summary; no longer feeds the clean table)
│   (pg_cron, migration 285) app_my_timers.entries_layout → refresh_timer_entries_clean() → stg_timer_entries_clean
│       └── (pg_cron :35, migration 288) rebuild_timer_clean() → stg_timer_activities_clean (rows since 2025-09-01 PHT)
│
└── Post-Phase 2:
    ├── data_staging.backfill_asset_did() (3-pass: asset_id → asset_name → FA regex)
    └── analytics.refresh_one_mv() × 5 (mv_project_summary, mv_technician_stats, mv_daily_completion,
        mv_timer_revenue — timer→revenue attribution, migrations 209-212: asset-path market crosswalk
        + rate-sheet amounts split by tech time-share; see docs/specs/timer-revenue-market-crosswalk.md,
        mv_timer_revenue_daily — per-day proration for the ontel-people revenue embed, migrations 214,
        225 and 228; listed after mv_timer_revenue because it reads from it)
```

**Step order across the two nightly workflows is load-bearing for `asset_did`.**
`pipeline-asset-tasks` runs at 04:18 UTC and `pipeline-timer` after it (04:21 for
years; dispatched ~05:15 UTC / 1:15 AM ET since the 2026-08-06 trigger move), and
`transform_timer_activities` does `DELETE FROM stg_timer_activities WHERE
start_date = <extraction MONTH bucket>` then re-inserts **without** `asset_did`.
So asset-tasks' backfill was always undone three minutes later, and
`rebuild_timer_clean()` then copied the NULLs into the clean table: `asset_did`
was structurally NULL for the whole current month-to-date and only filled in
once the month rolled over and the DELETE stopped touching those rows (measured
2026-08-07: 0 of 2,354 rows in the 2026-08-01 bucket, against 77-80% for every
earlier month). No asset means no market means no rate, so attributed revenue was
blank for the current month, every month.

`pipeline-timer` therefore runs its own **backfill after the reload** and its own
**analytics refresh after the reload** (the 04:18 refresh cannot see
timer data that lands at 04:21). Do not remove either step, and do not rely on
asset-tasks' backfill for timer rows. The durable fix is to populate `asset_did`
during the transform's INSERT so no ordering dependency exists at all; until then
these two steps are what keep the current month priced.

**The Timer Activity Entries email (2026-11-04) and the old Timer Correction /
Removal forms (2026-11-05) are RETIRED.** My Timers (https://ontel-my-timers.vercel.app)
replaces them: members see and fix their own timers there. On 2026-11-05 the code that
only served the email and the forms was removed: `timer_correction_review.py` (all of
`--send`, `--remind`, `--resend`, `--apply`) and its tests, the twice-daily
`pipeline-timer-emails.yml`, the form-submit `timer-correction-apply.yml`, the form
Apps Script files (`scripts/timer_correction_trigger.gs`, `timer_removal_trigger.gs`,
`timer_duplicate_resolve_trigger.gs`), the `timer_emails_first` / `timer_emails_second`
jobs in `scripts/pipeline_trigger.gs`, and the one-off audit scripts that built form
links. The `app_timer.*` tables those modes wrote stay in the database (code-only
removal). Side effect: the v1 Swift timer extract (`stg_timer_activities`, read only by
`analytics.mv_project_summary` and `analytics.v_timer_activities`) now runs once a day,
~1:15 AM ET, instead of three times.

**Since migration 288 (2026-11-04) the reports read My Timers' answer.**
`rebuild_timer_clean()` no longer builds `stg_timer_activities_clean` from the raw extract
and the old forms: it refills it every hour (pg_cron `rebuild-timer-clean-hourly`, :35) from
`stg_timer_entries_clean`, so members' My Timers fixes, the 10-hour cap (an entry over 10 hours
counts as 10 and its end is moved to start + 10 h) and exact duplicates counted once reach DRMC
hours, revenue, task mix, the gap report and the clean export (whose email has said since
2026-11-05 that the data comes from My Timers). Same table, same columns: no
reader changed. Rows before 2025-09-01 PHT are frozen as the old system left them. It refuses
to run (writes nothing) when My Timers' table is empty or under 90% of the reports' rows.
From then on the old forms changed nothing that a report reads; they were closed on
2026-11-05 and their code removed (above). Parity at the switch: 86% of the last 30 days' member-days unchanged,
October 15,146 h to 14,787 h. The history below describes the email while it ran.

**History (2026-08-28 to 2026-11-05; retired, kept for context): timer data ran twice a day, member emails only on the second run.**
A stop pressed in the Swift app can reach Swift's report data hours later (three
cases in Aug 2026, e.g. an 18:13 ET stop that was still NULL at the 01:19 ET
extract and only appeared after 01:27 ET). With extract and send 9 minutes apart,
the daily email flagged such timers as "still running" and the hours were short
until the next night. The fix is scheduling, not code: `pipeline-timer.yml`
(~1:15 AM ET / 13:15 PHT) is now data + exports only, and the new
`pipeline-timer-emails.yml` re-extracts first and then runs `--remind` /
`--send` / `--resend`. From 2026-08-28 to 2026-09-27 it ran ~6:00 AM ET /
18:00 PHT (members' shift start), giving late stops ~12 hours to land; from
2026-09-28 to 2026-09-30 it was one 06:30 PHT send on a 06:00 PHT shift day.
Since 2026-10-01 it runs **twice a day on the Eastern clock** and the email
is bucketed on an **Eastern-day window**: the first window (12 AM to 6 PM
ET) is sent ~18:30 ET, the second (6 PM to 12 AM ET, the members' morning
overtime band) is sent ~09:00 ET the next day. Both carry the same Eastern
date, the day Swift and DRMC use, and a "What this email covers" callout that
states the window in Eastern and Philippine time and names the other email.
Only members with entries in the window are emailed. Boundaries follow US
DST on purpose. `--send` picks the last closed window by the clock; a
backfill names it with `--date YYYY-MM-DD --window first|second` (workflow
inputs `date` + `window`). One `app_timer.daily_notifications` row per
(member, Eastern date, `send_window`); rows from before 2026-10-01 are
`send_window = 'full'` (migrations 275 + 276). Late stops arrive in-thread via a later run's
`--resend`. Its pull runs with `--through-today` (ends at today ET, not
yesterday) so the 18:30 ET run sees the whole first window. On the 1st of
the month ET that pull is two month buckets (previous month, then the 1st
alone) because staging is replaced per bucket. The ~1:15 AM ET run keeps
the closed-day pull. Design:
`docs/superpowers/specs/2026-10-01-timer-email-two-windows-design.md`
(supersedes the shift-day spec of 2026-09-23). The two workflows use different `repository_dispatch`
types (`pipeline-timer` vs `pipeline-timer-emails`, both from
`scripts/pipeline_trigger.gs`) and share the `pipeline-timer` concurrency group
with `timer-correction-apply.yml` so no two of them ever overlap. Every
`--apply` run (nightly, emails, and the batched on-submit dispatch) rebuilds
`stg_timer_activities_clean` exactly once (TRUNCATE + full reload, ~60 s, ~1 GB
WAL); the 2026-09-04 OntelDB crash loop was 20-43 such rebuilds a day from
per-click dispatches that rebuilt twice each. Cost: one more
raw snapshot per day (~7 MB); staging/clean are replaced in place. Nothing in the
timer pipeline compares one run to the previous one (the `>10%` drop baseline is
asset-tasks only), so the second run is safe. Known property: `--send` upserts
`daily_notifications` and re-sends if run twice on the same day, so the emails
run has no retry loop around the send steps.

**Write amplification (WAL diet, 2026-09-08).** Per-statement WAL accounting
showed the two 5-minute pipelines, not the nightly reloads, were the largest
writers: the Daily Reports rolling scrape (~10 GB/day) and the User Priorities
refresh (~4.4 GB/day) rewrote or row-locked every row in their window each run.
Both now merge change-only through a session temp table
(`swift_api_pipeline/daily_reports_merge.py`, `transform.transform_user_priorities`,
`PipelineDB.copy_merge`); raw tables are TRUNCATEd, not DELETEd, before a reload.
Cadences are unchanged. `loaded_at` on those staging tables now means "this row
last changed", which is what the freshness probes already assumed. Items 3 and 4
followed on 2026-09-09: `rebuild_timer_clean()` (migration 257) and the
asset-tasks transform (migration 258) write only the difference too, so the
two nightly asset reloads and the ~10 daily timer rebuilds no longer rewrite
their tables.

### Incremental asset-tasks shadow (pilot, 2026-07)

`extract_asset_tasks_inc.py` is a SHADOW duplicate of the asset-tasks
pipeline that walks the project → asset → task hierarchy pruned by
`lastUpdated`, fetching and writing only what changed (guarded upserts +
keep-list reconcile; no run_id sweeps). It writes ONLY to
`raw_asset_tasks_inc` / `stg_assets_inc` / `stg_asset_tasks_inc` and
namespaced `pipeline.content_watermarks` rows — **the current
`pipeline-asset-tasks.yml` remains authoritative** until the pilot exits.
Pilot scope is TS17–19 (`--projects all13` widens to phase 2). Measured
2026-07-10: baseline seed 46.9 min, incremental re-run 48 s (~58×).

- Audit: `python audit_asset_tasks_inc.py` diffs `stg_asset_tasks_inc`
  against `stg_asset_tasks` per project and persists every result to
  `pipeline.inc_audit_results`; the workflow fails on mismatch. Run-timing
  churn self-corrects by the next audit; persistent drift is a bug.
  Since 2026-12-07 the workflow audits only on a manual `workflow_dispatch`;
  scheduled and repository-dispatch runs walk without auditing. The nightly
  gate is ontel-data-platform's `swift-sync-audit-daily` (02:00 ET, all 8
  projects); the old 3-project audit wrote stray FAIL rows next to it.
- Force resync: `python extract_asset_tasks_inc.py --baseline`, or
  `DELETE FROM pipeline.content_watermarks WHERE pipeline_name LIKE
  'asset_tasks_inc/%'` and run incrementally.
- Pilot exit gates (decided by Jamil, not the code): phase 1 → widen to
  all TS13+ after 7 days of every-2h runs with zero unexplained audit
  mismatches and delete-propagation covered (natively or by the Sunday
  `--full-walk`); phase 2 → restructure the current pipeline on this
  pattern after 7+ clean days at full scope
  with runtime/IO a small fraction of the full reload's.

### Dynamic TS project coverage + QA form auto-discovery (2026-08-11)

The three nightly Excel export scripts (`scripts-reference/export_asset_tasks_excel.py`,
`export_timer_excel.py`, `export_qa_form_excel.py`, fired by `pipeline-asset-tasks-export.yml`
/ `pipeline-timer.yml` / `pipeline-forms.yml`) read their TS project list from
`reference.ref_ontel_techops_projects` (`ts_projects.py`) instead of a hardcoded TS13–TS19
list, so a new TS project is covered the moment it lands in `stg_projects`, no code change
needed. A brand-new TS with no rows yet is printed as `SKIPPED (new/empty)` and left out of
that night's workbook rather than failing the export guard.

`config.py`'s `QA_FORMS` dict has been replaced by `reference.ref_qa_forms` (migration 231,
RLS on, seeded with TS13–TS19). `pipeline-forms.yml` discovers a new TS's QA form
automatically before extraction: it calls `GET /api/organizations/{org}/forms` and matches
the title `ACTIVE - QA Form TS{n}`. Exactly one match registers the form (inserts the
`ref_qa_forms` row, creates `raw_form_qa_ts{n}` from a version-controlled DDL template) and
emails jamil.mendez@ontel.co a veto-framed confirmation; zero matches retry quietly every
night (with a 7-day escalation email once the TS has asset-task rows but still no form);
multiple matches send an alert asking for a manual pick. Discovery failures degrade to an
alert email and never block that night's extraction of the already-registered forms. See
`docs/superpowers/specs/2026-08-11-ts-project-auto-coverage-design.md` for the full design.

### Targeted extractors (report-driven)

Lightweight pipelines that snapshot Swift data for specific
`(org, project)` sets defined in `reference.report_targets`. Used by
report-automation reports that don't need full-scale extracts.

| Extractor | Output | Used by |
|---|---|---|
| `extract_targeted_asset_tasks.py` | `data_staging.stg_targeted_asset_tasks` | Open Items Report (Final COP date enrichment) |
| `extract_targeted_task_requirements.py` | `data_staging.stg_targeted_task_requirements` | Open Items Report (per-requirement detail) |

`stg_targeted_asset_tasks` captures both `task_approved_on` and
`task_submitted_on` from the upstream API's epoch fields.

### Swift schedule feed audit (2026-08-14)

`schedule_feed_audit.py` cross-checks every scheduled task in the User
Priorities report against the task's own activity feed (Firebase RTDB).
Swift's server-side calendar scheduling path stores **timed schedules 12
hours early** on the task record (its date-only noon→midnight normalization
applied unconditionally) while the activity feed keeps the correct instant —
so the feed wins whenever the two disagree.

- Registry: `pipeline.schedule_audit_anomalies` (+ `schedule_audit_runs`),
  migrations 236-238. Classes: `timed_mismatch`, `ghost_schedule`
  (feed says removed, task still scheduled), `no_feed_schedule`.
  Date-only midnight-ET (task) vs noon-ET (feed) is benign and excluded.
  A remove whose leftover record value is exactly the 12h flip of the
  removed TIMED value counts as `timed_mismatch`, not ghost (2026-08-20
  TENASKA finding: such removes are half-applied - the schedule stays live
  in one store, so members see the flip symptom and the feed value is the
  truth to serve).
- Serving: `analytics.v_user_priorities_effective` overlays
  `scheduled_effective` (feed value) while an anomaly is open AND the stored
  value is unchanged since detection (reschedule guard). `stg_user_priorities`
  is never mutated; corrections auto-resolve when task and feed re-agree.
- Alerts ("Pipeline Alerts" → Jamil): once per entry per breakage — new
  anomaly or an open one whose stored value changed and is still wrong.
  The registry row is the alert queue (2026-08-20 review): `ops_alerted_at`
  / `notice_sent_at` / `resolved_notice_sent_at` stamp only on successful
  send and reset on reopen/re-break, so failed sends retry on later runs
  instead of being lost (migrations 238-239).
  Fresh feed events (<1h old) get an in-run recheck instead of a next-run
  punt (changed 2026-08-20, was a skip-to-next-run grace): wait 120s,
  re-pull the report, re-classify; still inconsistent ⇒ alert in the same
  run. Propagation false alarms stay suppressed, worst-case alert lag drops
  from ~2h to one run cycle.
  `--notify-schedulers` additionally sends a member-facing notice ("Ontel
  Schedule Check" mask; added 2026-08-20 after a remove-then-reschedule
  left a member's task falsely "Overdue" with only the ops email firing).
  Audience for both classes: the notice team (all active Data Analysts +
  Project Associates, LIVE from `analytics.v_employee_directory`) plus the
  directory-matched scheduler (unique first+last match). Wording approved
  via inbox samples 2026-08-20. When a noticed anomaly resolves,
  an all-clear follow-up replies on the SAME Gmail thread (thread ids on
  the anomaly row, migration 238), so members know the fix landed.
- Modes: `--mode incremental` (open anomalies + schedules in a −3d/+45d
  window) / `--mode full` (~5.2k feed fetches, ~4 min). Coverage <90% ⇒ run
  FAILED (never silently green). Logs carry counts/DIDs only — no member
  names (public repo).
- Scheduling: Apps Script `triggerScheduleFeedAudit()` every 15 min
  (primary since 2026-08-20, alarm-ASAP; `scripts/pipeline_trigger.gs`,
  create via `setupScheduleFeedAuditTrigger()`) →
  `.github/workflows/schedule-feed-audit.yml`, which also keeps an hourly
  GHA cron backstop (at :17) + nightly full (07:17 UTC). Runs with
  `--notify-schedulers` (member notices approved 2026-08-14). Double-fires
  are harmless: the script's overlap guard exits the second run (orphaned
  'running' rows reaped after 45 min). If no full run succeeded in 26h the
  next incremental self-upgrades to full (cron-drift/supersede insurance).

### OnPoint daily reports -> DRMC (2026-11)

From November 2026 the team files daily reports and clocks in on OnPoint, not Swift
(Swift clock-in people per week fell from 96 to 26; Nov 9-19 had 654 person-days filed
only in OnPoint). `run_onpoint_daily_reports.py` lands them (migration 293) and
migration 294 lays each FILED OnPoint report (it has hours or a submit time) over the
Swift report row of the same person and day, from 2026-11-01:

- `analytics.v_onpoint_daily_reports`: one row per `emp_id` + `work_date`. OnPoint user ->
  email -> `reference.ref_employee_emails` (else `ref_employees.email`) -> `emp_id`.
  OnPoint `rejected` -> `in_progress`. "Approved" shells with no hours and no submit time
  (bulk-created, leave-like) are ignored.
- `analytics.v_daily_report_approvals`: for those person-days `task_status`,
  `total_hours`, `clock_in_et`, `clock_in_late_minutes`, `submitted_on_et` come from
  OnPoint and `is_awaiting_approval` / `no_approver_flag` are false (approval happens in
  OnPoint, so the rows stay out of DRMC's Swift approve queue). Appended columns:
  `source` (`onpoint` / `swift`), `first_clock_in`, `submitted_on`, `onpoint_undertime`,
  `onpoint_report_id`.
- `analytics.mv_hr_report_review` reads the same clock-in and submit time (rebuilt and
  swapped by rename; `v_hr_report_review` was CREATE OR REPLACEd, never dropped).
- `analytics.v_daily_report_lines`: the report drawer's lines (Swift requirement lines,
  or the OnPoint report's notes + hours in their place).

Not carried over (by decision, 2026-11-20): approver / approved-at and attachments.
Swift pre-creates its daily report rows a year ahead; the overlay needs one per
person-day, so before those run out (last week: 2026-12-28) DRMC must key on
`emp_id` + `work_date` instead of the Swift `task_did`.

### Other extractors

| Script | Output |
|---|---|
| `extract_aging.py` | Gmail-based AR aging (`stg_ar_aging`). `parse_aging.py` finds the QuickBooks columns by HEADER NAME (since 2026-11-04; it used fixed positions before, and the 2026-10-27 / 10-30 exports with a different layout loaded Past Due blank, so the Daily Finance report showed Overdue = 0). A file missing Past Due, P.O. Number or another required column raises `AgingLayoutError`: nothing is loaded for that email, a `failed` row with `metadata.failure = 'parse'` goes in `pipeline.pipeline_runs`, the run email turns red (PARTIAL FAILURE) once, and later runs skip that email (`--reprocess` retries it). No Daily Finance report goes out for that day until accounting re-sends with the saved layout. One load per date (since 2026-11-30): when the file's "As of" date is already held by another day's email (a QuickBooks export with yesterday's header), `transform.resolve_ar_aging_as_of` stores the snapshot under its email day (ET) so no reader sums two snapshots; raw keeps the file's date. A file more than 3 days behind its email, or ahead of it, whose date is taken is refused before staging is touched, and the run turns red. |
| `extract_sales.py` | Gmail-based sales detail (`stg_sales_detail`). Loads the "Sales by Product/Service Detail" attachment, or "Sales by Date Detail" when that is the only one attached (since 2026-12-14; same lines and amounts, but `balance` runs over the whole day instead of per product). A Daily Revenue Report email from the last 3 days with no usable sales file (none attached, unreadable, or without rows) turns the run email red (PARTIAL FAILURE) once, recorded as a `skipped` row with `metadata.skip_reason` (`no_sales_attachment`, `parse_error`, `no_rows`) in `pipeline.pipeline_runs`; a load error also turns it red |
| `gmail_load_guard.py` | Shared by the two Gmail extractors (since 2026-12-14). An email counts as loaded only when its run finished: raw rows of a `failed` or `running` run are ignored, deleted and loaded again. A failed load is retried once after 2 minutes in the same run, then on later runs, with a red email each time. After 6 failed attempts it gives up (`metadata.failure = gave_up`; `--reprocess` retries). A file refused on purpose (`refused`) is not retried. An older email never replaces a newer one of the same ET day |
| `extract_calendar_events.py` | Google Calendar events → `stg_calendar_events` (all kinds: leave/holiday/birthday/training/other) — incremental, AI-normalized. Since 2026-10-26 (Wave 2) every run also fills `person_note_normalized` (deterministic regex in `calendar_normalize.normalize_person_note`: `2pm onwards` / `2 PM Onwards` → `2:00 PM onwards`, `9am to 2pm` → `9:00 AM - 2:00 PM`, `until 12nn` → `Until 12:00 PM`; employee-id suffixes such as `200601` → NULL). The employee-id suffix also **decides the person** (since 2026-10-28, Jamil): when the id typed at the end of the event is in `ref_employees`, `emp_id` comes from it with `person_match_source = 'id_suffix'`, ahead of the name cache / exact / AI match (the creator is often filing for someone else). An id not in the roster (typo) falls back to name matching. One-time backfill of older rows: `_backfill_person_note.py` (dry run by default, `--apply` writes the note and re-points those people) |
| `extract_daily_reports.py` | Daily reports + per-task work summaries. Every run re-reads each asset's live Swift `shortName` (`FullName_<emp_id>`) and the `stg_daily_reports` upsert refreshes `asset_name` on conflict (`emp_id` stays as first derived, so a malformed rename can never break the roster join) (since 2026-08-28; before that only status fields were updated, so a Swift rename such as a married surname never reached pre-created rows). Rolling window (default 30 days) plus a stale-status sweep: out-of-window tasks still non-terminal in staging get a status-only refresh, so late batch approvals (>30 days after the work date) still land. A weekly Apps Script trigger (`triggerDailyReportsDeep`, Sunday 5-6 AM ET) re-runs the same workflow with a 90-day window to also catch late requirement/timer edits. |
| `run_onpoint_daily_reports.py` | OnPoint v1 API `time.approvals.list` (one report date + one status per call: it caps at 200 rows with no cursor, so a full page aborts the run) -> filed reports (submitted / approved / rejected) upserted into `data_raw.raw_onpoint_daily_reports` + `data_staging.stg_onpoint_daily_reports`; rows in the re-pulled window that OnPoint no longer lists are deleted in the same statement; a window with 0 reports aborts instead. `users.get` fills `stg_onpoint_users` (email = join key to the roster, refreshed daily). Token `ONPOINT_PAT` (time-admin scope). `--dry-run` pulls and counts only |
| `extract_revenue_rates.py` | `reference.ref_task_revenue_rates` from a manually-maintained sheet |
| `sync_schedule_changes.py` | HR schedule-changes sheet (all template tabs via Sheets v4) → `data_raw.raw_schedule_changes` + `data_staging.stg_schedule_change_history` + `analytics.v_employee_schedule_history` (migration 253) for the DRMC directory Schedule history section, plus `analytics.v_schedule_roster_reconciliation` (migration 255) comparing the current declared schedule with the roster shift. Scheduled daily at 8 PM PHT by `sync-schedule-changes.yml` (Apps Script `triggerScheduleChangesSync`, cron backstop 8 AM PHT); needs `SCHEDULE_SHEETS_TOKEN` pointing at a Sheets-scoped pickle (`sheets_rw_token.pickle` works; the drive-readonly `sheets_token.pickle` does not). Upsert-then-prune refresh, wipe guard at <50% of previous staging count. See `reference/schedule-changes-sheet.md`. |
| `sync_employees.py` | HR "Active Employee Information" sheet → `reference.ref_employees` with per-change history rows (`effective_date`), approver columns → `reference.ref_employee_approvers`, resignation-on-absence = `is_active=false` + `resignation_date` = last approved work date (skipped when the sheet returns < 50% of the active count). Daily at 7 PM PHT since 2026-09-16 via `sync-employees.yml` (Apps Script `triggerEmployeeSync`, cron backstop 7 AM PHT); `--apply` writes, otherwise dry run. |

### Holiday calendar + proclamation watch (2026-08-27)

`reference.ref_holidays` (migrations 244-246) is the one holiday table WITH
type: `calendar` PH / US / ONTEL, `holiday_type` regular /
special_non_working / special_working (PH, DOLE pay rules) / federal / company,
`is_non_working`, `proclamation_ref`, `amended_by`, `previous_type`. Key is
`(calendar, holiday_date)`; a proclamation that changes a day's type is an
UPDATE, and every UPDATE/DELETE is copied to `reference.ref_holidays_history`
by trigger. Seeded PH 2025-2026 (Proclamations 727 s.2024, 1006 s.2025, Eid
839/911/1189/1264), US federal 2025-2026, Ontel company days (copied once from
`scorecard.holidays`). Use it, not `analytics.v_calendar_holiday` (Google
Calendar mirror, incomplete, no type).

`holiday_feed_watcher.py` keeps it current without ever writing it. Weekly it
scans **lawphil.net's per-year proclamation index** (primary: number, signing
date, full title; plain nginx, reachable from GitHub runners; lags the Gazette
by ~2 weeks) plus, best effort, the **Official Gazette RSS** (fresher, but
Cloudflare in front of gov.ph returns 403 to GitHub runner IPs with any
User-Agent, probed 2026-08-27, so a 403 is a warning; when reachable it is
walked back to the last run's `coverage_ts` minus 21 days because the feed is
ordered by publish time, not number). Items are merged by key; a proclamation
is new when no earlier real run scanned its key
(`pipeline.holiday_watch_runs.scanned_keys`). The subject line is parsed
(type, dates, "THROUGHOUT THE COUNTRY" vs "IN THE MUNICIPALITY OF", annual
list, "AMENDING PROCLAMATION NO.") and Jamil gets the proposed INSERT/UPDATE
SQL by email. Mixed-type subjects, unparseable dates and Gazette coverage gaps
become "review" items, never SQL. Nager.Date is a dates-only cross-check for
seeded years, each date reported once. `--dry-run` never emails or advances
coverage; `--lookback-days N` re-walks the Gazette further back; `--probe`
prints each source's HTTP status from wherever it runs. Adding a year is still
a hand-seeded migration block (the watcher tells you when the annual list is
published).

## Key files (`swift_api_pipeline/`)

| File | Purpose |
|------|---------|
| `main.py` | CLI entry point; orchestrates all pipelines |
| `config.py` | Configuration loader (Swift creds, DB, logging) |
| `db.py` | asyncpg pool with sync bridge (background event loop thread). Retries 3× on transient DNS blips. |
| `base_extractor.py` | Shared base for extractors (Swift auth, pipeline_runs tracking). Swift login retries 5xx/429/network errors with 15/30/60/120s backoff (5 attempts, 60s timeout); a 4xx fails fast; after a failed login the rest of the run fails at once (circuit breaker), and a 401 herd re-logs in once (since 2026-10-14, #104). |
| `transform.py` | All transformation logic (raw → staging), server-side SQL. Timer transform (since 2026-09-15, #73): after the month-bucket reload, (project, member) pairs present in an earlier run of the bucket but absent from this run are carried forward from the latest earlier raw run that had them (Swift drops deactivated/resigned members from its report; the reload used to erase their month-to-date). Carried members are named in a WARNING in the pipeline email's log; a whole project missing from the run (extraction failure) is carried forward too and turns the nightly email red (ABNORMAL ROW COUNT). The 2026 losses (17 member-months) were restored from raw by a one-off local script on 2026-09-15 (see WORK_LOG). |
| `pipeline_notifier.py` | Email notifications via Gmail API |
| `pipeline.py` | Orgs/projects and user_priorities extraction |
| `gmail_client.py` | Gmail API authentication |
| `calendar_client.py` | Google Calendar API authentication |
| `sheets_client.py` | Drive API authentication (used for Google Forms responses) |
| `schedule_feed_audit.py` | Swift task-record vs activity-feed schedule audit (12h calendar-path flip); maintains `pipeline.schedule_audit_anomalies`, serves corrections via `analytics.v_user_priorities_effective` |
| `holiday_feed_watcher.py` | Weekly PH holiday proclamation watch (lawphil index + best-effort Official Gazette RSS subject-line parser + Nager.Date cross-check + staleness) against `reference.ref_holidays`; emails proposed SQL, never writes the table; run log `pipeline.holiday_watch_runs` |
| `duplicate_asset_watcher.py` | Daily duplicate Swift asset watch over `stg_assets` (same project + path + name, >1 asset id); per copy: tasks touched, v2 timers, creation time decoded from the Swift id; verdict keep / delete / merge; impact = v1 timers left with a NULL asset (count, hours, last start); HTML email + xlsx attachment; `--out-dir` / `--html-out` write local copies; read-only |
| `migrations/*.sql` | Numbered SQL migrations (000-064 at time of writing) |

## CLI

```bash
# Full pipeline (extract + transform + backfill + MV refresh)
python main.py

# Single pipeline
python main.py --pipeline asset_tasks
python main.py --pipeline forms
python main.py --pipeline timer
python main.py --pipeline orgs
python main.py --pipeline user_priorities
python main.py --pipeline targeted_asset_tasks   # OIR-scoped
python main.py --pipeline targeted_task_requirements
python extract_calendar_events.py                # calendar events (standalone, not a main.py pipeline)
python _backfill_person_note.py                  # person_note_normalized backfill: dry run; --apply writes
python main.py --pipeline aging
python main.py --pipeline sales

# Extract / transform stages only
python main.py --extract
python main.py --transform

# Suppress email notifications
python main.py --no-email
```

## Setup

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

`.env` in `swift_api_pipeline/`:

```env
SWIFT_EMAIL=<swift-login-email>
SWIFT_PASSWORD=...
SUPABASE_URL=https://<your-project-ref>.supabase.co
SUPABASE_HOST=<your-pooler-host>.pooler.supabase.com
SUPABASE_PORT=5432
SUPABASE_DB=postgres
SUPABASE_USER=postgres.<your-project-ref>
SUPABASE_PASSWORD=...
```

Gmail/Drive/Calendar OAuth tokens (`gmail_credentials/token.pickle`,
`credentials.json`, etc.) are required for the notifier + the
Gmail/Calendar/Sheets pipelines. In GHA they're injected from secrets
(`NOTIFIER_*`, `CALENDAR_TOKEN_PICKLE`, `SHEETS_TOKEN_PICKLE`).

## GHA secrets (in `local-pipeline`)

| Secret | Used by |
|---|---|
| `SWIFT_PASSWORD`, `SUPABASE_PASSWORD` | All pipelines |
| `NOTIFIER_CREDENTIALS_JSON`, `NOTIFIER_TOKEN_PICKLE` | All pipelines (Gmail send via the notifier account) |
| `SHEETS_TOKEN_PICKLE` | Timer pipeline, timer clean export, roster gap watcher, employee sync |
| `CALENDAR_TOKEN_PICKLE` | Calendar-events pipeline |
| `ONPOINT_PAT` | OnPoint daily reports (OnPoint personal access token with `daily_reports:read` + `users:read`, time admin) |
| `DATE_VALIDATOR_DISPATCH_PAT` | Cross-repo dispatches (date-validator, report-automation) |

## Database migrations

`swift_api_pipeline/migrations/` holds numbered SQL files. Apply via
Supabase MCP `apply_migration` or `psql`. Migrations are
versioned 000+ at time of writing.

304 turns row level security on for the 17 tables that had it off (deny-all, plus a `tdt_reader_read`
policy on the three `tdt_reader` uses) and drops leftover `anon` / `authenticated` SELECT grants on 8 of
them. The asset-task extractor now enables it on each new yearly partition.

OntelDB Disk IO budget work (2026-11 / 2026-12): 291 swaps the two plain indexes on
`data_raw.raw_asset_tasks_inc` for covering ones (`(asset_did) INCLUDE (task_did,
last_updated, project_did)` and `(project_did) INCLUDE (task_did, asset_did)`) so the GCP
walker's per-asset lookup is an index-only scan (~62 -> ~4.6 blocks read per call), plus
tighter autovacuum settings on that table and `stg_assets_inc`; applied 2026-12-09 through the
session pooler, not MCP (a CONCURRENTLY build cut off by a client timeout leaves an INVALID
index). 292 makes the hourly TS sheet feed (`fn_sheet_feed_build_ts_asset_tasks`, cron 41)
skip when `stg_asset_tasks` has not loaded since its last build (applied 2026-11-06). 298
rewrites `analytics.member_weekly_task_mix` to filter on a plain `start_time` range equal to
the ET-date window, so it uses the index (identical output). 299 adds
`pipeline.mv_refresh_state`, `pipeline.mv_source_signature()` and
`pipeline.refresh_mv_if_changed()`: `refresh_dr_task_rollup_safe` (cron 9) and
`refresh_timer_day_rollup_safe` (cron 11) rebuild their MV only when a base table changed
(or hourly regardless); a tree that reads the clock (`mv_hr_report_review`) always rebuilds.
Rollback for 299 is `299_..._ROLLBACK.sql`. In the same PR (#140) the v1 asset-tasks
`clear_old_raw_data` became one guarded DELETE per project (`PipelineDB.execute_guarded`):
the DELETE's own row count is the old-row count, and it commits only if this run extracted at
least 90% as many rows for the project (no old rows always passes); below that, or with an
unreadable count, it rolls back and the old rows stay.

Member names in DRMC (since 301, 2026-12-11): a report's member name comes from its Swift Daily
Report asset (`Name_<emp_id>`), then the roster. When a member changes surname, rename the asset in
Swift and dispatch `daily-reports-rolling.yml`; rows outside the 30-day window need a targeted
`asset_name` UPDATE (the Aug 30 recipe). When the asset CANNOT be renamed, add a row to
`reference.ref_employee_display_name` (emp_id, display_name, reason, set_by): migration 301 makes
`analytics.v_daily_report_approvals` (member name and "Approved by") and
`analytics.v_employee_directory` (`report_display_name`) read it first, so the rolling extractor's
`asset_name` refresh cannot undo it. `mv_hr_report_review` picks it up on its next cron 9 build
(within 5 min). First row: 200202 Rie Dilla -> Rie Pariscal. Rollback `301_..._ROLLBACK.sql`.
Both files start with an md5 guard on the two live views: if either was changed since 301, they stop
instead of undoing that change.

Roster shift times and US daylight time (303): `ref_employees.shift_time_*_pht` were set under US
daylight time; US-hours roles keep their Eastern hours, so on US standard time their shift is one
hour later in PHT. `analytics.v_employee_shifts.follows_us_dst` says who (the roles of 296, minus
`reference.ref_shift_dst_exempt`); My Timers' shift-end reminder reads it. Review the exempt rows at
each US clock change. Do not move the roster times by hand: 296 and 300 already add the hour.

Duplicate-group rule since 2026-09-17: ONLY the member removes timer entries. A
member's Remove or Edit touches exactly the entry acted on; the system never writes an
`entry_removals` row and never rejects a sibling. After each action the resolver
re-clusters the group's alive copies (the acted-on entry excluded, it is settled) by time
overlap: if 2+ alive copies still overlap,
the group stays open (reminders continue) and its `entries` snapshot is narrowed to
those copies so the provisional latest-end rule in `rebuild_timer_clean()` hides only
the real leftovers; once nothing overlaps, the group resolves with
`rejected_entries = []` (`resolved_by = 'member'`). Why: overlap clustering is
transitive, so two runaway snapshots can bridge two real, non-overlapping sessions
into one group; the previous collapse-to-one-survivor rule (2026-08-31, shortest alive
snapshot + `survivor_fallback`) then set aside a real session as a "duplicate" of one it
never overlapped (nath 2026-09-15; migration 267 restored 4 such sessions, ~4.7h).
The confirmation email still renders legacy `auto_resolved_sibling` rows as
`DUPLICATE - NOT COUNTED`; no new rows of that kind are written. Since 2026-10-14 its
UNCHANGED settled rows carry the same Edit / Remove buttons as the daily email (a
runaway twin that was running at the daily send can first appear here, abbie
2026-10-12); edited, added, removed, set-aside and running rows get none, because an
edited or added row's values match no source row and `--apply` could not resolve the
click. Still system-driven
and unchanged: `auto_resolve_stale` (7-day-old open groups keep the longest copy) and
`_reconcile_resolved_group_stragglers` (late snapshots on a group resolved by Edit).

`stg_user_priorities.link_path` (migration 277, 2026-10-08) is the Swift web link to the
task, `https://swiftprojects.io/#/app/assets/tasks/<task_did>/requirements`, derived from
`task_did` by `transform.py` on every merge (the report itself has no link field). Exposed as
the last column of `analytics.v_user_priorities` and `analytics.v_user_priorities_effective`.

Gone from Swift (migration 278, 2026-10-09): `stg_organizations.missing_since` and
`stg_projects.missing_since` are NULL while the nightly `orgs_projects_extract` pull returns the
row and otherwise hold the start of the first successful pull that did not. The tables upsert and
never delete, so until 278 a vanished org looked exactly like a quiet one (the GC side removed
12 orgs and 9 projects on 2026-10-08 and nothing on our side could tell). `transform.py`
`mark_missing` stamps and clears the column after every non-empty upsert (an empty extract
never marks the whole table; `-MANUAL_` placeholder orgs are never marked). The GC tracker
serving views `analytics.v_gc_tracker_tasks`, `v_gc_tracker_requirements` and
`v_gc_tracker_task_requirements` gain `in_swift` + `missing_since` from the hourly job's
dormant marker (`pipeline.content_watermarks` `gc_tracker_gone/<project>`, ontel-data-platform
#28) and hide projects missing for more than 30 days; the `*_all` variants keep every row.
Rows are never deleted (Jamil, 2026-10-09).

Timer entries as My Timers lays them out (migration 285, 2026-11-02, NOT APPLIED yet; applied
only after the app's `app_my_timers.entries_layout` is live):

| Object | What it is |
|--------|------------|
| `data_staging.stg_timer_entries_clean` | One row per timer entry (PK `swift_timer_id`) with every My Timers fix laid on, removed entries out, approved missing entries in (`req-<id>`). `counted_minutes = least(actual_minutes, 600)` (10-hour cap; a running entry counts up to the refresh time). Canonical for reports after the My Timers release (D13); until then `stg_timer_activities_clean` stays canonical. |
| `data_staging.refresh_timer_entries_clean(p_from, p_to)` | Builds the window from the reader in a temp table, writes only changed rows, deletes rows of its own window the reader no longer returns, refuses a reader that would delete, or leave without an owner (`emp_id` to null), more than 5% of the window unless the session sets `timer_entries_clean.allow_mass_delete = 'on'` (one manual run, line in the 285 header); ledger in `pipeline.pipeline_runs` (`timer_entries_clean`). pg_cron `timer-entries-clean-hourly` (`20 * * * *`, last 40 days), `timer-entries-clean-nightly` (`40 19 * * *` = 3:40 AM PHT, from 2025-09-01 Manila) and `timer-entries-clean-parity` (`55 19 * * *`, the parity snapshot, its own job), all created **inactive**; the ACTIVATE block of the 285 header turns them on after VERIFY and a `pg_stat_statements` diff of one manual run. |
| `data_staging.stg_timer_entries_parity` | Nightly snapshot of `data_staging.timer_entries_parity(p_from, p_to)`: member-days (emp_id, else lower email; v1 emails mapped through `ref_employee_emails`) where the new table and `stg_timer_activities_clean` differ by more than 1 minute, with the cause (`cap`, `running`, `my_timers_fix` (incl. the original day of a moved start), `unowned_in_my_timers`, `v1_fix_not_carried` (an old-system fix the app's importer could not carry, from `app_my_timers.legacy_import`), `only_in_my_timers`, `only_in_v1`, `unexplained`; rows with no project left out on both sides). The go / no-go for the cutover: `unexplained` and `unowned_in_my_timers` days block it until explained, and a `my_timers_fix` day can hide a second difference, so read its minute delta. |

See `migrations/` for the full history. Run `git log --oneline
migrations/` for recent changes. Latest: 274 approved-by Swift name
(`analytics.v_daily_report_approvals.approved_by` shows the approver's own report name,
not the roster's legal name, on a report approved inside DRMC and not yet pulled; applied
live 2026-09-29); 267 member-rule restore (reverts the 4
`auto_resolved_sibling` removals that set aside real sessions overlapping nothing, clears
`rejected_entries` on their 4 groups; applied live 2026-09-17, ~4.7h returned to
`stg_timer_activities_clean`); 263 approvals-view variance
(`analytics.v_daily_report_approvals` gains `variance_hours` + `coverage_pct`, the same
expressions `mv_hr_report_review` uses, so the DR Approval page shows DR Monitoring's
Variance column with row-for-row parity; applied live 2026-09-15, 0 mismatches over
3,782 rows); 260 + 261 stated hours and cancelled reports
(`analytics.v_daily_report_approvals.total_hours` is now the sum of a report's requirement
hours with `req_status = 'cancelled'` left out; 0 for a cancelled task or when every
requirement is cancelled, NULL only when the report has no requirement rows yet; the task
rollup MV still sums everything because it cannot be redefined without dropping the
never-drop `mv_hr_report_review` chain, so the view computes the filtered sum itself via the
`(task_did, req_id)` index. Fixes the DRMC day panel / HR review showing 18 h for a 9 h
report with a cancelled 9 h twin; 11 reports change under 260 and a further 7,573 go to 0
under 261; both applied live 2026-09-09); 255 schedule roster reconciliation (`analytics.v_schedule_roster_reconciliation` + `analytics.shift_clock_pht()`: each member's current declared schedule from the HR schedule-changes sheet beside the roster shift in `ref_employees`, with mismatch flags and `needs_review`; the roster drives DRMC Late/undertime, so mismatches mean those badges use the wrong window until HR fixes the roster sheet; read by ontel-people's member-page pill and `/hr/schedule-mismatches`; applied live 2026-09-07, 92 rows / 13 needs_review); 254 HR rollup refresh IO (work_mem 64MB on
`refresh_dr_task_rollup_safe` / `refresh_hr_report_review_safe`, 233 had only covered the
timer function; covering index `(user_email, start_time, end_time)` on
`stg_timer_activities_clean` so the timer rollup refresh is an index-only scan instead of a
125 MB heap read 144x/day; applied live 2026-09-04); 251 duplicate-survivor-bug restore (reverts the
14 `auto_resolved_sibling` removals the latest-end survivor pick wrote in zeroed
duplicate groups and re-points each review at the restored snapshot; applied live
2026-08-31, ~40.9h returned to `stg_timer_activities_clean`); 250 `reference.ref_pmi_clusters.source_sheet_id`
(lets a PMI market be sourced from a Google Sheet instead of the pending + failing
xlsx pair; NULL keeps the xlsx path, WBV is seeded); 247-249 Viaero market (rate rows cloned from
VZW Small Cell in `reference.ref_task_revenue_rates`; `Viaero` anchor + rule in
`reference.market_signature()` / `seed_new_market_signatures()`, 15 buckets; `Viaero` ->
`Verizon` row in `reference.ref_carrier_groups` + stg_assets backfill); 244-246
`reference.ref_holidays` (+ history trigger, `pipeline.holiday_watch_runs` with publish-time
coverage), see the holiday calendar section above; 243 Weekly PMI tracker; 242 `analytics.member_weekly_task_mix(p_from
date, p_to date)`, a set-returning function: completed-timer minutes per (member
email, ET ISO week start, task-type bucket) with single timers over 12h excluded
(runaway rule), one aggregate call for the ontel-people per-member weekly Timer &
Daily Report Summary packs. Classification is still `analytics.task_mix_category(text)`
from 240 (`analytics.v_timer_task_mix_daily`, ops report, drift-guarded by
ontel-people's `task-mix.sql-sync.test.ts`); 241 is the `rebuild_timer_clean()`
Step 5 fix described in the timer review row above.

## Performance (typical nightly)

The asset_tasks pipeline is the longest-running step (tens of minutes
on a GHA runner). QA forms and the targeted extractors are an order of
magnitude faster. Timer, priorities, and analytics MV refresh complete
in minutes. Backfill steps take well under a minute.

## Changes and approvals

`main` is production: every scheduled workflow runs from it. It is protected:

- Changes go through a pull request. Nobody pushes to `main` directly, the owner included.
- A pull request needs **one approval from someone other than the author** before it can merge.
  The newest push must be approved too, and a new push dismisses an earlier approval.
- Maintainers with write access: Jamil (`jamilmendez-ontel`, owner), Haj (`hajv`), Sheena
  (`sheenacanete`). `.github/CODEOWNERS` requests their review on every pull request, so any one
  of them can fix and ship while the others are out (Haj and Sheena approve each other).
- No force pushes or deletion of `main`.

## Related repos

- `report-automation/` — consumes data from this pipeline to generate
  weekly reports (daily finance, weekly compliance, open items)
- `date-validator/` — fired by this pipeline's `pipeline-asset-tasks`
  end-of-run dispatch; cross-checks Swift task dates against Gmail
  email dates
- `gmail-scraper/` — separate ETL that feeds package emails into
  Supabase; consumed by the date-validator
