# 05 · Backend Schema

> **Owner:** Jamil Mendez · **Last reviewed:** 2026-12-30 (migration 306 to 308 lines; the rest 2026-12-14 against `main` @ `d41adba` and the live database)
> **Rule:** every migration file must have a row in the ledger (§6). `node scripts/check-product-docs.mjs` fails otherwise.
> The naming and layering standard is `DATABASE_ARCHITECTURE.md` in the Ontel projects workspace, not in this repo.

## 1. Security model
| Rule | How it is enforced |
|---|---|
| Row level security on every table | Deny-all by default; live check 2026-12-14: on for every table in the six schemas below (the last 17 by migration 304) |
| App users never read these schemas directly | Apps read through their server with the service role |
| Other roles get named access only | Read policies and grants per table for `my_timers_owner` (280, 283, 295) and `tdt_reader` |
| Functions are not public | `EXECUTE` is revoked from PUBLIC and granted to the service role |
| New yearly partitions | They do not inherit the setting; the extractor must turn it on |

## 2. Entity relationships
Joins between warehouse tables are **conventions, not foreign keys**: the loads replace data in an order that keys would block. Enforced keys exist only inside the PMI tracker and `agent` tables.

```mermaid
erDiagram
  stg_organizations ||--o{ stg_projects : org_did
  stg_projects ||--o{ stg_assets : project_did
  stg_assets ||--o{ stg_asset_tasks : "project_did + asset_did"
  stg_projects ||--o{ stg_user_priorities : project_did
  stg_assets ||--o{ stg_qa_form : asset_did
  stg_assets ||--o{ stg_timer_entries_clean : asset_did
  ref_employees ||--o{ ref_employee_emails : emp_id
  ref_employees ||--o{ ref_employee_approvers : emp_id
  ref_employees ||--o{ stg_timer_entries_clean : emp_id
  ref_employees ||--o{ stg_daily_reports : emp_id
  stg_daily_reports ||--o{ stg_daily_report_hours : task_did
  stg_onpoint_users ||--o{ stg_onpoint_daily_reports : user_id
  ref_employee_emails ||--o| stg_onpoint_users : email
```

Watch out: in the GC tracker, `stg_gc_tracker_assets.asset_did` is the asset-project id, while `stg_gc_tracker_tasks.asset_did` is the asset itself. Do not join them directly.

## 3. Tables by domain
Live size on 2026-12-14: `data_raw` 36 GB, `data_staging` 15 GB, `analytics` 0.5 GB. Row counts are estimates.

### Swift work
| Table | Key | Rows | Notes |
|---|---|---|---|
| `data_raw.raw_asset_tasks` | partitioned by `project_did`, TS13 to TS20 | 3.0 M | One run's rows per project |
| `data_staging.stg_asset_tasks` | `id`, unique `task_did` | 3.0 M | Merged in place |
| `data_staging.stg_assets` | `id`, unique `project_did, asset_did` | 39 k | Rebuilt from the raw tasks |
| `data_staging.stg_organizations`, `stg_projects` | `id`, unique DID | 344, 1.2 k | Never deleted; `missing_since` marks rows gone from Swift |
| `data_staging.stg_user_priorities` | `id`, unique `task_did` | 6.6 k | Read through `v_user_priorities_effective` for correct times |
| `data_staging.stg_qa_form` | `id` | 460 k | Forms listed in `reference.ref_qa_forms` |
| `raw_asset_tasks_inc`, `stg_assets_inc`, `stg_asset_tasks_inc` | DID | 3.0 M | Shadow of the above, also written by ontel-data-platform |
| `stg_targeted_asset_tasks`, `stg_targeted_task_requirements` | `id` | 196 k, 863 | Open Items Report; scope in `reference.report_targets` |
| `stg_gc_tracker_*` | DID | 7.3 M requirements | Loaded by ontel-data-platform |

### Time and daily reports
| Table | Key | Notes |
|---|---|---|
| `stg_timer_activities_inc` | `swift_timer_id` | Live Swift timer mirror; rows are never deleted |
| `stg_timer_entries_clean` | `swift_timer_id` | One row per entry as My Timers shows it |
| `stg_timer_activities_clean` | `id` | What reports read; refilled hourly. Rows before 2025-09-01 PHT are frozen |
| `stg_timer_activities` | `id` | Old v1 extract, frozen on 2026-11-25. Keep: the OnStar Awards (`accomplishment-report`) read the uncorrected start times |
| `stg_daily_reports`, `stg_daily_report_hours`, `stg_daily_report_attendance` | `task_did`; `task_did, req_id` for hours | Swift reports |
| `stg_onpoint_daily_reports`, `stg_onpoint_users` | `report_id`; `user_id` | OnPoint reports, one per person and date |

### Finance
| Table | Key | Notes |
|---|---|---|
| `stg_ar_aging`, `stg_sales_detail` | `id` | QuickBooks exports by email, one snapshot per Eastern day |
| `stg_invoicing_form` | `id` | Four Swift invoicing forms |
| `stg_invoice_audit`, `stg_invoice_pairings`, `analytics.invoice_audit` | `task_did`; composite; none | Built for the weekly compliance report |
| `stg_cop_invoice_forecast`, `stg_cop_invoice_excess` | `asset_did`; `excess_key` | Written by report-automation; rows are closed, never deleted |

### People, calendar, lookups
| Table | Key | Notes |
|---|---|---|
| `reference.ref_employees` | `id`, unique `emp_id` | Roster from the HR sheet |
| `reference.ref_employee_emails` | `emp_id, email` | Email aliases; never deleted |
| `reference.ref_employee_approvers` | `emp_id, kind, approver_name` | Report and leave approvers |
| `reference.ref_employee_display_name` | `emp_id` | Name override when the Swift name cannot be changed |
| `stg_schedule_change_history` | composite | From the HR schedule sheet |
| `stg_calendar_events` | `event_id` | All kinds; leave through `v_calendar_leave` |
| `reference.ref_holidays` | `calendar, holiday_date` | Changes are kept in `ref_holidays_history` |
| `reference.ref_task_revenue_rates`, `ref_market_bucket_crosswalk` | `id`; `market_signature` | Revenue attribution |

### Pipeline bookkeeping (`pipeline`)
`pipeline_runs` (one row per logged run), `content_watermarks` (skip unchanged loads), `mv_refresh_state`, `extraction_progress`, `inc_audit_results`, `schedule_audit_runs`, `schedule_audit_anomalies` (never edit by hand), `sheet_sync_state`, `holiday_watch_runs`, `asset_signal_state`, `pmi_report_runs`.

### Main serving objects (`analytics`)
| Object | Reads | Used by |
|---|---|---|
| `v_daily_report_days` | Swift report rows, roster, OnPoint reports | The two rows below |
| `v_daily_report_approvals` | The view above, OnPoint reports, approvals, roster | DRMC |
| `mv_hr_report_review`, `v_hr_report_review` | The view above, timers | DRMC monitoring |
| `mv_daily_report_task_rollup`, `mv_timer_day_rollup` | Report hours; clean timers | The two above |
| `mv_timer_revenue`, `mv_timer_revenue_daily` | Clean timers, tasks, rates | Revenue in DRMC |
| `v_employee_directory`, `v_employee_shifts` | Roster | DRMC, My Timers |
| `mv_quote_review`, `mv_quote_invoice_options`, `mv_quote_source_invoice_lines` | Tasks, invoicing form | Quote Automation |
| `v_open_items_*` | Targeted tables, priorities | Open Items Report |
| `v_ar_aging_invoices`, `v_ar_invoice_activity` | AR aging, sales detail | Daily finance report |
| `mv_project_summary`, `mv_technician_stats`, `mv_daily_completion` | Tasks, assets | Dashboards |

**Never drop** `v_hr_report_review` (a function returns its row type, so a drop cascades) or `v_daily_report_approvals`. Replace them in place.

## 4. Functions and scheduled jobs
| Function | Purpose |
|---|---|
| `data_staging.backfill_asset_did()` | Fills `asset_did` on QA forms (the timer half was removed by migration 306) |
| `data_staging.refresh_timer_entries_clean()`, `rebuild_timer_clean()` | Copy My Timers entries into the clean tables |
| `analytics.refresh_one_mv(text)` | Refreshes one named view at the end of a load |
| `analytics.refresh_dr_task_rollup_safe()`, `refresh_timer_day_rollup_safe()` | Refresh for DRMC; never from an empty source, and skipped when nothing changed |
| `analytics.hr_review_*`, `approver_scorecard`, `group_approvers`, `dr_*` | DRMC queries |
| `analytics.member_weekly_task_mix()`, `task_mix_category()` | Time by type of work |
| `reference.harvest_employee_email_aliases()` | Finds email aliases from timers |
| `reference.market_signature()`, `seed_new_market_signatures()` | Market from the Swift asset path |

pg_cron jobs this repo depends on (UTC):

| Job | Schedule | Does |
|---|---|---|
| `refresh_mv_daily_report_task_rollup` | every 5 min | Report rollup, then HR review |
| `refresh_mv_timer_day_rollup` | every 10 min | Timer rollup |
| `timer-entries-clean-hourly`, `-nightly`, `-parity` | :20 hourly; 19:40; 19:55 | Clean entries, full pass, comparison |
| `rebuild-timer-clean-hourly` | :35 hourly | `stg_timer_activities_clean` |
| `sheet_feed_ts_build` | :55 hourly | TS feed for Google Sheets, skipped when unchanged |
| `vacuum_stg_asset_tasks`, `vacuum_stg_assets` | 07:30, 07:45 | Table upkeep |
| `my-timers-shift-reminder`, `my-timers-task-ranges` | every 5 min; 21:30 | Belong to My Timers |
| `dispatch-cadence-watch` | every 15 min | **Off** until 308 is applied; starts the dispatch cadence watcher (302, 308) |

The database also runs jobs owned by other projects. They are not listed here.

## 5. Objects owned elsewhere
| Schema or object | Owner |
|---|---|
| `app_quote`, `app_hr`, `app_timer`, `app_scrub`, `app_my_timers` | Their apps. `app_my_timers` changes only through its own release workflow |
| `gap_report`, `scorecard`, `weekly_report`, `accomplishment` | Other teams' reports. Read only, never changed from here |
| `raw_emails`, `stg_emails`, `stg_package_emails` | gmail-scraper |
| `stg_cop_date_check_runs`, `stg_*_status_snapshot`, `ref_date_validator_exclusions` | date-validator |
| GC tracker, `*_inc` and live timer tables | ontel-data-platform writes, the migrations are here |

## 6. Migration ledger
Numbers 045, 269 and 270 were never used. 002, 008, 022, 104, 170, 177 and 217 exist twice. `_ROLLBACK` files are not listed. Purposes come from the file headers.

| # | File | Purpose |
|---|---|---|
| 001 | `001_raw_tables.sql` | Raw API responses stored as individual JSONB rows |
| 002 | `002_staging_tables.sql` | Staging tables with flattened JSONB columns and DID relationships |
| 002 | `002_staging_views.sql` | Staging views that flatten JSONB into columns |
| 003 | `003_asset_tasks_tables.sql` | Raw and staging tables for asset-tasks |
| 004 | `004_forms_tables.sql` | Raw and staging tables for Forms data |
| 005 | `005_forms_ts18.sql` | Add raw table for QA Form TS18 |
| 006 | `006_stg_qa_form_all_columns.sql` | Add all missing columns to stg_qa_form |
| 007 | `007_timer_tables.sql` | Raw and staging tables for Timer Activities data |
| 008 | `008_create_schemas.sql` | Reorganize tables into schemas by data layer |
| 008 | `008_create_schemas_v2.sql` | Reorganize tables into schemas by data layer Using data_raw and data_staging to avoid conflicts with existing schemas |
| 009 | `009_requirements_tables.sql` | Raw and staging tables for Asset Task Requirements data Requirements are fetched per-task from /api/asset-tasks/{task_DID}/requirements |
| 010 | `010_assets_table.sql` | Create separate assets table and update data model Assets are extracted from the bulk export endpoint, split from task data during transform |
| 011 | `011_timer_staging_dates.sql` | Add start_date and end_date columns to stg_timer_activities to match raw table |
| 012 | `012_task_name_clean.sql` | Add task_name_clean column to stg_asset_tasks Removes sequence numbers from beginning |
| 013 | `013_task_name_clean_all_tables.sql` | Add task_name_clean / task_clean columns to all staging tables with task names |
| 014 | `014_aggregate_assets_rpc.sql` | Create RPC function for server-side asset aggregation Replaces the Python dict aggregation that scans 2.2M rows in 1000-row batches with a single SQL GROUP BY query ... |
| 015 | `015_raw_timer_historical.sql` | Raw table for historical timer data loaded from Excel (not API) |
| 016 | `016_ar_aging_tables.sql` | Raw and staging tables for AR Aging data (QuickBooks export via Gmail) |
| 017 | `017_sales_detail_tables.sql` | Sales by Product/Service Detail tables Raw + staging for QuickBooks Sales by Product/Service Detail export (Gmail attachment) |
| 018 | `018_staging_relationships.sql` | Drop staging foreign keys, add join indexes |
| 019 | `019_asset_did_backfill.sql` | Add asset_did to stg_timer_activities and stg_qa_form |
| 020 | `020_column_metadata.sql` | Add column-level metadata for all staging tables Skips pipeline internals: id, run_id, loaded_at, created_by_id, *_by_did, *_collection, poc_id |
| 021 | `021_analytics_schema.sql` | Analytics schema, pre-joined views & summary materialized views Creates an analytics layer on top of data_staging for the AI agent to query directly |
| 022 | `022_fix_rpc_timeouts.sql` | Increase RPC statement timeouts from 120s to 300s |
| 022 | `022_fix_status_metadata.sql` | Fix incorrect status value metadata requirement_status uses workflow statuses (not Pass/Fail) project_status uses in_progress/complete/pending (not active/archived) |
| 023 | `023_fix_postgrest_schemas.sql` | Fix PostgREST schemas + create ref_ontel_techops_projects on cloud |
| 024 | `024_increase_rpc_timeouts.sql` | Increase RPC statement timeouts from 300s to 600s |
| 025 | `025_carrier_group_lookup.sql` | Carrier group lookup table Maps search terms found in asset_id to carrier groups for COP reporting |
| 026 | `026_carrier_group_on_assets.sql` | Add carrier_group column to stg_assets Populated from carrier_group_lookup by matching search_term against asset_id |
| 027 | `027_v_asset_tasks_carrier_group.sql` | Add carrier_group to analytics.v_asset_tasks Enables agent queries like "completion by carrier group" or "which carriers are behind" |
| 028 | `028_enrich_schema_metadata.sql` | Schema Metadata Enrichment Closes gaps in agent.schema_metadata to improve AI query accuracy |
| 029 | `029_complete_metadata_coverage.sql` | Complete metadata coverage Fills all remaining gaps in agent.schema_metadata All INSERTs use ON CONFLICT DO UPDATE for idempotency |
| 030 | `030_calendar_leave_tables.sql` | Calendar leave tables (raw + staging) Source: Google Calendar "Leave/RD/Weekend Work Calendar" Summary format: "Type of leave - Group - Person" |
| 031 | `031_calendar_leave_normalized_columns.sql` | Add AI-normalized columns for team and leave_type |
| 032 | `032_analytics_calendar_leave.sql` | Analytics view for calendar leave Uses normalized columns where available, falls back to raw parsed values |
| 033 | `033_analytics_calendar_leave_daily.sql` | Daily exploded view for calendar leave One row per person per day on leave (multi-day events expanded) |
| 034 | `034_timer_discrepancies_tables.sql` | Timer Discrepancies tables (Google Form responses) Source: Google Form to Google Sheets to Drive API CSV export Spreadsheet: 12dBAGHlk-1qHB1p90bD5vnvQkiwkX2-TYhqwkEfEua4 |
| 035 | `035_analytics_timer_discrepancies.sql` | Analytics view for timer discrepancies (ET timestamps) |
| 036 | `036_timer_duplicate_reviews.sql` | Timer Duplicate Review system |
| 037 | `037_timer_dup_reviews_multi_entry.sql` | Support N entries per duplicate group (not just A/B) |
| 038 | `038_timer_corrections.sql` | Timer Duration Corrections |
| 039 | `039_timer_corrections_remove_and_notify.sql` | Timer corrections, add Remove action + daily email tracking |
| 040 | `040_timer_entry_removals.sql` | Separate removals table + correction overrides removal |
| 041 | `041_rebuild_clean_distinct.sql` | Add DISTINCT ON to rebuild_timer_clean() to collapse true duplicates |
| 042 | `042_revert_bad_removals.sql` | Revert non-trivial removals from bulk cleanup |
| 043 | `043_extraction_progress.sql` | Track extraction progress per project for resume-on-failure capability |
| 044 | `044_portal_permissions.sql` | Portal users, roles, permissions and audit tables |
| 046 | `046_enable_rls_revoke_anon.sql` | Security fix: Enable RLS on all pipeline tables and revoke anon/authenticated access |
| 047 | `047_raw_assets_and_status.sql` | Adds the raw and staging columns needed for the new assets-extract pipeline |
| 048 | `048_timer_entry_additions.sql` | Timer entry additions table + rebuild function update |
| 049 | `049_timer_overlap_dup_detection.sql` | Overlap-based duplicate detection support |
| 050 | `050_timer_daily_email_resend.sql` | Track entry-id set per daily email to support re-send when entries materialize or are added after the original email goes out |
| 051 | `051_rebuild_clean_inject_orphaned_corrections.sql` | Surface orphaned corrections in the clean table |
| 052 | `052_partition_raw_asset_tasks.sql` | Convert raw_asset_tasks to a partitioned table (by project_did) |
| 053 | `053_asset_tasks_gc_tables.sql` | GC asset_tasks pipeline: new raw + staging + analytics objects |
| 054 | `054_refresh_one_mv_add_gc.sql` | Extend analytics.refresh_one_mv to handle the three _gc MVs created in migration 053 |
| 055 | `055_targeted_asset_tasks.sql` | Targeted asset-task extraction for report-driven data needs |
| 056 | `056_targeted_task_requirements.sql` | Requirement-level data for targeted reports |
| 057 | `057_report_targets_add_group.sql` | Placeholder, superseded by 058 |
| 058 | `058_report_targets_group_generated.sql` | Make reference.report_targets.report_group a GENERATED column so new projects are auto-categorized based on project_name pattern |
| 059 | `059_report_group_meta.sql` | Adds reference.report_group_meta, presentation metadata per (report_name, report_group) |
| 060 | `060_targeted_asset_tasks_approved_on.sql` | Add task_approved_on to stg_targeted_asset_tasks |
| 061 | `061_open_items_views.sql` | Analytics views feeding the Open Items Report |
| 062 | `062_open_items_carrier_column.sql` | Adds carrier column to reference.report_group_meta |
| 063 | `063_targeted_asset_tasks_submitted_on.sql` | Add task_submitted_on to stg_targeted_asset_tasks |
| 064 | `064_open_items_views_use_submitted_on.sql` | Switch the Open Items Report's Final COP date from approvedOn to submittedOn, full replacement, not COALESCE fallback |
| 065 | `065_invoicing_form_tables.sql` | Quote Automation Phase 0: invoicing form raw + staging tables |
| 066 | `066_quote_analytics_views.sql` | Quote Automation Phase 0: report-scoped + joined views |
| 067 | `067_quote_worklist_enriched.sql` | Quote Automation: enrich the QP+PO worklist with the Google Sheet's "QP and PO Issued Tasks" columns (Subcon, GC, Carrier, Market, Project, Fuze ID), replicating the ... |
| 068 | `068_quote_worklist_fuze_id_validation.sql` | Quote Automation: make the Fuze ID column structure-validated instead of purely positional |
| 069 | `069_quote_review_view.sql` | Read model for the Quote Automation webapp |
| 070 | `070_quote_review_materialize.sql` | Convert analytics.v_quote_review (created in 069) from a plain VIEW to a MATERIALIZED VIEW. The plain view's LATERAL + aggregate joins over |
| 071 | `071_quote_review_psvc_type_and_project.sql` | Two refinements to the analytics.v_quote_review materialized view |
| 072 | `072_quote_overrides.sql` | Manual category overrides for the quote webapp (Subcon/GC/Carrier/Market/Scope/ Fuze ID) |
| 073 | `073_quote_overrides_verified.sql` | Add a "verified" flag to the quote overrides |
| 074 | `074_quote_invoice_options.sql` | Manual invoice-line selection for sites with >1 priced line (open accounting Q#1, solved per-entry) |
| 075 | `075_ref_quote_directory.sql` | Quote Directory: Recipient + CC per (GC, Carrier, Market, Project), maintained in the legacy Google Sheet's "Quote Directory" tab |
| 076 | `076_quote_review_directory_join.sql` | Add Recipient + CC to v_quote_review by joining the Quote Directory on the entry's EFFECTIVE (override-aware) GC/Carrier/Market/Project key |
| 077 | `077_v_quote_directory.sql` | Expose the Quote Directory to the webapp via an analytics view (analytics is PostgREST-exposed; reference is not) |
| 078 | `078_quote_directory_writable.sql` | Make the Quote Directory editable from the webapp |
| 079 | `079_quote_directory_normalize.sql` | Canonical normalization + directory dedup, so format variants connect the same (MS_Embedded == MS Embedded) and the directory stays clean |
| 080 | `080_quote_review_directory_contains.sql` | Switch the directory match from exact composite to TOKEN-CONTAINMENT (the legacy-sheet model): a directory key applies when the entry's normalized token set contains ... |
| 081 | `081_quote_review_phrase_match.sql` | Improve the directory match: the directory combines scope parts the path SEPARATES (directory Project 'FTTH_Phase 1' vs asset_id '.../FTTH/Phase 1/...') |
| 082 | `082_email_canon_conflict.sql` | Make directory conflict detection immune to email order / whitespace / case |
| 083 | `083_quote_service_rate_override.sql` | Allow editing the Service Rate ($) per entry |
| 084 | `084_quote_source_invoice_lines.sql` | Data Source tab: every invoicing-form row that REFERENCES a Quote-Provided worklist asset task, INCLUDING unpriced rows |
| 085 | `085_quote_mv_refresh.sql` | Wire the two Quote Automation materialized views into the daily refresh path so the quote-automation app never serves stale data |
| 086 | `086_quote_worklist_carrier_anchor.sql` | Quote Automation: replace the rigid POSITIONAL Site-ID parse (067/068) with a CARRIER-ANCHORED parse |
| 087 | `087_quote_directory_blank_project_fallback.sql` | Directory match: let a directory entry with a BLANK project act as the catch-all fallback for any site sharing its GC/Carrier/Market, when no project-specific entry ... |
| 088 | `088_quote_generated.sql` | Quote Automation: track which quotes have been GENERATED + uploaded to Drive |
| 089 | `089_quote_worklist_index.sql` | Speeds up analytics.v_quote_worklist (and everything built on it, including analytics.v_quote_source_invoice_lines, which the quote-automation Data Source tab reads) |
| 090 | `090_quote_source_invoice_lines_materialize.sql` | Materialize `mv_quote_source_invoice_lines` for the quote Data Source tab |
| 091 | `091_quote_worklist_prefix_agnostic.sql` | Quote worklist ignores the leading number in "Quote Provided" |
| 092 | `092_quote_worklist_exact_core_match.sql` | Supersedes 091's contains-match |
| 093 | `093_report_targets_add_groups.sql` | Add new Open Items Report groups: AT&T PA (base + Turf 6) and four VZW groups (CGC Embedded, CGC Small Cell, Mountain Plains, CAR-TN) |
| 094 | `094_quote_worklist_ftth_no_carrier_parse.sql` | Extends analytics.v_quote_worklist_enriched (the carrier-anchored parse from 086) with a NO-CARRIER branch for FTTH Site-ID paths, which previously parsed to all-NULL ... |
| 095 | `095_quote_data_source_columns.sql` | Richer columns for the quote-automation app's Data Source tab |
| 096 | `096_quote_norm_collapse_slash.sql` | BUG: A Quote Directory entry whose gc/carrier/market/project contains a "/" never matched its task in analytics.v_quote_review, so the assigned recipient never ... |
| 097 | `097_quote_email_tables.sql` | Quote email send feature (quote-automation spec 2026-06-11): per-user Gmail connections, reusable email templates, and the scheduled-send queue |
| 098 | `098_quote_connected_accounts.sql` | Connected Accounts Phase A (quote-automation spec 2026-06-12): per-user Gmail sender connections + a per-user settings table holding the active sender |
| 099 | `099_fix_asset_did_pass1_path_collision.sql` | Fix asset_did Pass-1 path-collision bug |
| 100 | `100_asset_did_name_first_unique_guards.sql` | asset_did robust matching (name-first + uniqueness guards on every pass) |
| 101 | `101_quote_worklist_exclude_tsc_mastec_ftth.sql` | Exclude assets that should not be quoted through this tool, identified by tokens in the asset_id Site-ID path |
| 102 | `102_quote_email_queue_returned_columns.sql` | "Return to tab" feature: a queued email can be returned to the Queue or the Generated "to schedule" list |
| 103 | `103_quote_send_as_identity.sql` | "Send as" identity feature |
| 104 | `104_asset_did_combined_key_no_project_scope.sql` | asset_did matching = combined (path + name) key, no project scope |
| 104 | `104_quote_send_identities.sql` | In-app "send as" masks |
| 105 | `105_quote_user_theme.sql` | Per-user UI theme preference for the quote app |
| 106 | `106_oir_responder_tables.sql` | Open Items Report email-responder persistence |
| 107 | `107_quote_swift_account.sql` | Per-user Swift API credentials for the quote app (Phase B credential capture) |
| 108 | `108_quote_swift_filings.sql` | Quote-app Swift write-back: current filing state (1 row per task) + append-only audit log |
| 109 | `109_quote_email_queue_claim.sql` | Email-queue dispatcher concurrency fix |
| 110 | `110_app_quote_prep.sql` | app_quote schema prep (Phase C of the OntelDB reorg) Companion: ai-projects/DATABASE_REORG_PLAN.md (Phase C, step C0) |
| 111 | `111_app_quote_cutover.sql` | app_quote cutover (Phase C, step C1), RUN IN LOCKSTEP WITH THE APP REDEPLOY |
| 112 | `112_app_quote_harden.sql` | app_quote defense-in-depth hardening (DATABASE_ARCHITECTURE.md s5 baseline) |
| 113 | `113_reorg_phaseA_lookups_and_invoice.sql` | OntelDB reorg Phase A: lookups to reference (ref_*), invoice tables to stg_* + PKs |
| 114 | `114_reorg_phaseB_timer_canonical.sql` | OntelDB reorg Phase B: resolve timer-table ambiguity (document, do NOT drop) |
| 115 | `115_reorg_phaseA_rename_lookup_sequences.sql` | OntelDB reorg Phase A tidy-up: rename owned sequences to match renamed tables |
| 116 | `116_app_quote_drop_stg_prefix.sql` | Drop the stg_quote_ prefix on the 9 app_quote tables |
| 117 | `117_app_timer_cutover.sql` | Move the 5 timer-WORKFLOW-STATE tables out of data_staging into an owned app_timer schema, dropping the stg_timer_ prefix |
| 118 | `118_drop_timer_discrepancies.sql` | Drop the retired Timer Discrepancies pipeline objects |
| 119 | `119_timer_clean_fill_user_name.sql` | Correction-materialized rows in data_staging.stg_timer_activities_clean (the rows inserted by rebuild_timer_clean |
| 120 | `120_stg_daily_reports_assigned_approver.sql` | Capture the Swift "assignedTo" approver group on daily reports |
| 121 | `121_daily_report_approval_views.sql` | Leads' Approval Cockpit serving views |
| 122 | `122_daily_report_approvals_name_fallback.sql` | employee_name falls back to the timer attendance user_name when the employee is not (yet) in reference.ref_employees |
| 123 | `123_daily_report_approvals_name_from_asset.sql` | Recover employee_name from the daily-report asset, which is named "FullName_<emp_id>", when the employee is not in reference.ref_employees |
| 124 | `124_calendar_events_restructure.sql` | Phase 1 of the calendar pipeline restructure |
| 125 | `125_calendar_events_cutover.sql` | Calendar cutover: rename the raw table, point the leave views at `stg_calendar_events` |
| 126 | `126_ref_leave_code.sql` | Leave/work code reference for calendar normalization |
| 127 | `127_ref_calendar_team.sql` | Fallback label->canonical mapping for team_normalized |
| 128 | `128_calendar_events_normalize_columns.sql` | Phase 2 normalization columns on the conformed staging table + the person match cache (mirrors agent.calendar_summary_parse) |
| 129 | `129_v_calendar_leave_normalized.sql` | Expose the Phase 2 normalization columns through the HR-facing views |
| 130 | `130_analytics_calendar_by_kind.sql` | Split the conformed data_staging.stg_calendar_events into one serving view per event_kind, mirroring analytics.v_calendar_leave (migration 129) |
| 131 | `131_drop_stg_calendar_leave.sql` | Retire the old calendar-leave pipeline's frozen staging table |
| 132 | `132_dedup_raw_daily_reports.sql` | Unique key on `raw_daily_reports` so loads can upsert |
| 133 | `133_ref_approver_group.sql` | reference.ref_approver_group, maps each Swift daily-report approver group (data_staging.stg_daily_reports.assigned_approver) to a clean display label and a ... |
| 134 | `134_approver_scorecard_rpc.sql` | analytics.approver_scorecard(p_from, p_to), group-grain daily-report approval turnaround for the HR approver scorecard |
| 135 | `135_approver_scorecard_pending_windowed.sql` | Make analytics.approver_scorecard's `pending` respond to the date range |
| 136 | `136_group_approvers_rpc.sql` | analytics.group_approvers(p_group), the individuals who approve for one approver group, with how many they've approved (all-time) |
| 137 | `137_approver_scorecard_pending_employees.sql` | Add `pending_employees` (distinct employees with a report awaiting approval) to analytics.approver_scorecard, using the SAME submitted-date window as `pending` so it ... |
| 138 | `138_approver_scorecard_cohort_approved.sql` | Add `cohort_approved` to analytics.approver_scorecard = approved reports whose SUBMITTED date is in the range (the same cohort dimension as `pending`) |
| 139 | `139_daily_report_hours_file_count.sql` | Add per-requirement uploaded-file count to the daily-report hours staging table, so the Ontel People Browse hover card can show a "has file(s) to review" indicator |
| 140 | `140_daily_report_approvals_rollup_mv.sql` | Concurrency/perf hardening for the Leads' Approval Cockpit |
| 141 | `141_approver_scorecard_window_on_work_date.sql` | Window EVERY date-sensitive metric in analytics.approver_scorecard on the WORK DATE (a.work_date), not the submitted/approval date |
| 142 | `142_approval_batch_tables.sql` | Durable bulk-approve job tables + claim/recompute functions (app_hr) |
| 143 | `143_daily_report_approvals_pht_cutoff.sql` | Window the daily-report serving view's "today" cutoff on Manila time |
| 144 | `144_approval_queue_summary_rpc.sql` | Aggregate the awaiting-approval queue for the /approvals overview so the app stops fetching ~1,250 rows just to compute 5 KPIs + the group backlog |
| 145 | `145_timer_day_rollup_mv.sql` | Timer rollup per person and Eastern day (`mv_timer_day_rollup`) |
| 146 | `146_hr_report_review_view.sql` | Single source of truth for HR Report Review + HR Dashboard |
| 147 | `147_hr_review_rpcs.sql` | HR Report Review dashboard RPCs |
| 148 | `148_hr_review_summary_daily_lag.sql` | Add per-day median filing lag to analytics.hr_review_summary's trend |
| 149 | `149_hr_review_summary_rates_p90.sql` | hr_review_summary, per-day denominator + per-day p90 lag, and a cancelled-task consistency fix |
| 150 | `150_hr_review_approval_rpc.sql` | analytics.hr_review_approval(p_from, p_to), approval-latency aggregates for the /hr dashboard |
| 151 | `151_hr_review_backlog_rpc.sql` | analytics.hr_review_backlog(), the CURRENT unfiled-report backlog, aged, independent of any date range |
| 152 | `152_hr_review_summary_lag_buckets.sql` | hr_review_summary trend, add per-day filing-SPEED buckets so the lag chart can be a plain traffic-light stack |
| 153 | `153_ref_employees_hr_fields.sql` | Add HR fields sourced from Ms |
| 154 | `154_sheet_sync_state.sql` | Watermark for change-gated Google Sheet syncs |
| 155 | `155_v_employee_directory.sql` | Serving view that backs the Ontel People "Directory" page |
| 156 | `156_daily_report_approvals_app_overlay.sql` | Overlay app-side approvals onto the daily-report serving view so an "Approve in Swift" (single or bulk) flips the report to Approved INSTANTLY for EVERY user, instead ... |
| 157 | `157_approver_scorecard_payroll_deadline.sql` | Re-base the approver scorecard on the PAYROLL-CUTOFF approval deadline instead of days-from-submission SLA buckets |
| 158 | `158_approval_deadline_fn_pht.sql` | Make the payroll-approval deadline a single canonical SQL function, and decide on-time/late on the PHILIPPINE calendar (matching the Report Review column) |
| 159 | `159_approver_groups_for_email.sql` | analytics.approver_groups_for_email(p_email): which approver queues a given app user actually works, for the ontel-people Home page KPI scoping |
| 160 | `160_approver_groups_recency_and_collision_guard.sql` | Harden analytics.approver_groups_for_email (from migration 159) with a recency window and a name-collision guard |
| 161 | `161_approved_members_for_email.sql` | analytics.approved_members_for_email(p_email): the distinct people an app user has PERSONALLY approved, keyed off approval history |
| 162 | `162_clock_in_late_minutes.sql` | Expose scheduled shift start + late-clock-in minutes on the daily-report serving views, for the Ontel People late clock-in badges |
| 163 | `163_report_name_priority_floor_lateness.sql` | Two display-semantics fixes on analytics.v_daily_report_approvals for the Ontel People Report Review / Daily Reports surfaces |
| 164 | `164_hr_review_list_rpcs.sql` | Report Review list/count/chip RPCs |
| 165 | `165_drop_hr_review_chip_counts.sql` | Drop analytics.hr_review_chip_counts (added in 164, unused as of the same day) |
| 166 | `166_cop_invoice_forecast.sql` | COP Invoice Forecast vs Actuals Ledger of assets that reached Final COP Complete on the homescreen |
| 167 | `167_employee_email_aliases.sql` | Person-resolution email aliases |
| 168 | `168_fix_alias_harvest_delegated_submissions.sql` | Fix alias harvest for reports submitted on behalf of someone else |
| 169 | `169_alias_harvest_timer_evidence_only.sql` | Tighten 168's emp<->auth0 acceptance rule. 168 counted task |
| 170 | `170_cop_invoice_forecast_post_state.sql` | COP Invoice Forecast: post-dedupe state Supports re-running the report when a corrected Daily Revenue Report email replaces a snapshot (same as_of_date, new content) ... |
| 170 | `170_timer_rollup_person_key.sql` | Key the timer rollup on the resolved person instead of the email |
| 171 | `171_approver_alias_resolution.sql` | Resolve approver identity through the email alias map (167/169), so an approver whose email changes keeps (a) their name on past approvals in v_daily_report_approvals ... |
| 172 | `172_alias_harvest_submission_path.sql` | Second acceptance path for the alias harvest |
| 173 | `173_shared_swift_accounts_exclusion.sql` | Shared Swift accounts can never be a member's identity |
| 174 | `174_stg_invoicing_form_loaded_at_index.sql` | Index stg_invoicing_form(loaded_at) |
| 175 | `175_pipeline_content_watermarks.sql` | Content watermark for snapshot-shaped pipelines |
| 176 | `176_inc_asset_tasks_shadow_tables.sql` | Shadow tables for the INCREMENTAL asset-tasks pipeline (TS17-19 pilot) |
| 177 | `177_hr_infraction_rpcs.sql` | HR Infraction Monitor RPCs |
| 177 | `177_raw_asset_tasks_inc_asset_index.sql` | Index raw_asset_tasks_inc.asset_did |
| 178 | `178_hr_approval_compliance_rpc.sql` | HR Dashboard approver-compliance RPC (replaces the raw-latency card) |
| 179 | `179_filing_deadline_49h.sql` | Filing lateness boundary moves from >48h to >=49h |
| 180 | `180_multi_value_filter_rpcs.sql` | Multi-select Division/Status filters for Ontel DRMC |
| 181 | `181_dr_attachment_counts_rpc.sql` | Fast attachment counts for the Ontel DRMC "Attachments (ZIP)" extract |
| 182 | `182_employee_approver_assignments.sql` | Canonical DR/leave approver assignments from the HR roster sheet |
| 183 | `183_daily_report_approvals_timer_hours.sql` | DR Approval two-hours columns |
| 184 | `184_approval_overlay_already_approved.sql` | Already-approved-in-Swift log rows must not claim attribution |
| 185 | `185_stg_assets_inc_denormalized_sources.sql` | stg_assets_inc carries the exact values task rows denormalize |
| 186 | `186_loaded_at_freshness_probe_indexes.sql` | loaded_at indexes for the remaining freshness-probe tables |
| 187 | `187_dr_unassigned_reports_for_email.sql` | analytics.dr_unassigned_reports_for_email(p_email, p_all): the submitted daily reports with NO approver assigned that belong to a given approver's HR-assigned roster ... |
| 188 | `188_directory_report_display_name.sql` | analytics.v_employee_directory gains report_display_name: the Swift display name written on the employee's most recent daily report, so the ontel-people Directory can ... |
| 189 | `189_hr_review_dow_filter.sql` | Day-of-week filter for Ontel DRMC "DR Monitoring" |
| 190 | `190_hr_review_stated_hours_break.sql` | Net-of-break stated hours for Ontel DRMC variance |
| 191 | `191_hr_review_variance_16pct_alarm.sql` | Single variance alarm at 16%+ untimed for Ontel DRMC |
| 192 | `192_group_approvers_roster_aware.sql` | Make analytics.group_approvers (migration 136) roster-aware, so the "Approvers" list on a department's scorecard panel shows everyone HR's sheet assigns to approve ... |
| 193 | `193_group_approvers_roster_primary.sql` | analytics.group_approvers (136, additively unioned in 192) goes roster-PRIMARY: when HR's roster (reference.ref_employee_approvers, migration 182) has any kind='dr' ... |
| 194 | `194_hr_member_approver_override.sql` | app_hr.hr_member_approver, an app-editable, member-grain OVERLAY that adds daily-report approvers for a member from inside the ontel-people tool, WITHOUT editing HR's ... |
| 195 | `195_dr_assigned_members_overlay.sql` | Union the app_hr.hr_member_approver overlay (migration 194) into analytics.dr_assigned_members_for_email (migration 182) |
| 196 | `196_group_approvers_overlay.sql` | Union the app_hr.hr_member_approver overlay (migration 194) into analytics.group_approvers (roster-primary as of migration 193) |
| 197 | `197_timer_clean_drop_untracked_runaway_dups.sql` | rebuild_timer_clean(), drop UNTRACKED same-start runaway duplicates |
| 198 | `198_hr_review_variance_pct_range.sql` | Variance-% range filter for Ontel DRMC "DR Monitoring" |
| 199 | `199_hr_review_clockin_flags_and_sorts.sql` | Excel-style column-header filters, Phase 1 (DR Monitoring) |
| 200 | `200_dr_approval_browse_work_dow.sql` | Add work_dow to analytics.v_daily_report_approvals (DR Approval browse) |
| 201 | `201_hr_review_break_all_reports.sql` | Apply the 1-hour unpaid break to ALL daily reports |
| 202 | `202_timer_rollup_refresh_guard.sql` | Stop mv_timer_day_rollup from ever being blanked |
| 203 | `203_dr_task_rollup_refresh_guard.sql` | Same blank-guard as migration 202, for the OTHER HR rollup MV. analytics.mv_daily_report_task_rollup feeds v_hr_report_review (first_clock_in / total_hours) and the ... |
| 204 | `204_dr_assigned_groups_for_email.sql` | analytics.dr_assigned_groups_for_email(p_email): the distinct DR queue labels a given app user is ASSIGNED to approve, from HR's roster sheet ... |
| 205 | `205_division_options.sql` | analytics.v_division_options: the canonical list of divisions (carrier_group) for the DR Approval / DR Monitoring "Division" filter |
| 206 | `206_approver_options.sql` | analytics.v_approver_options: the DR Approval "Approver" filter options |
| 207 | `207_materialize_hr_report_review.sql` | Materialize v_hr_report_review so every consumer reads precomputed rows |
| 208 | `208_data_raw_rls_hardening.sql` | data_raw: row level security and grant hardening |
| 209 | `209_stg_assets_asset_identifier.sql` | stg_assets.asset_identifier, surface the Swift asset path in staging Context: timertorevenue mapping (docs/specs/timer-revenue-market-crosswalk.md) |
| 210 | `210_ref_market_bucket_crosswalk.sql` | reference.ref_market_bucket_crosswalk + signature extraction function Ports the RevMetrics workbook's col-67 "Market/Project" rules to the DB |
| 211 | `211_mv_timer_revenue.sql` | `mv_timer_revenue`: timer to revenue attribution |
| 212 | `212_mv_timer_revenue_raw_asset_source.sql` | mv_timer_revenue, source asset_identifier from data_raw.raw_assets, not stg_assets Found during premerge review of PRs #29/#30: stg_assets is fully refreshed nightly ... |
| 213 | `213_sba_manual_rows_and_signature_autoseed.sql` | SBA crosswalk rows and automatic seeding of new market signatures |
| 214 | `214_mv_timer_revenue_daily.sql` | analytics.mv_timer_revenue_daily, per-day proration of mv_timer_revenue Serving layer for the ontel-people revenue embed |
| 215 | `215_cancelled_weekend_signal_suppression.sql` | Suppress late-clock-in and late-filing signals for cancelled DRs and for weekend work |
| 216 | `216_data_staging_rls_hardening.sql` | data_staging RLS hardening (follow-up to 208, which scoped itself to data_raw) Context (verified 2026-08-03): 9 data_staging tables had RLS disabled AND standing ... |
| 217 | `217_app_scrub_schema.sql` | app_scrub schema, Scrub webapp OLTP state (spec: oot-scorecard/docs/specs/2026-08-03-scrub-webapp-design.md) All tables RLS deny-all (standing rule 2026-08-03) |
| 217 | `217_hr_review_timer_gap_columns.sql` | First/last task, 21m+ gap stats, and outside-window task counts for the DR Monitoring table |
| 218 | `218_rebuild_timer_clean_nonblocking.sql` | Make rebuild_timer_clean() non-blocking for readers |
| 219 | `219_hr_review_stated_hours_range.sql` | Stated-hours range filter for Ontel DRMC "DR Monitoring" |
| 220 | `220_dr_attachment_counts_parity.sql` | dr_attachment_counts parity with applyBrowseFilters (2026-08-04) |
| 221 | `221_hr_review_position_filter.sql` | Position column filter for Ontel DRMC "DR Monitoring" |
| 222 | `222_hr_first_task_overlap_gap_cap.sql` | First-task overlap rule + timer-gap cap at declared hours |
| 223 | `223_hr_gap_from_clock_in.sql` | Count the wait from clock-in to the first task as a timer gap |
| 224 | `224_hr_filing_speed_drilldown.sql` | Make the "Filing speed per day" chart drillable, and settle the 49h boundary on ONE definition |
| 225 | `225_mv_timer_revenue_daily_pht_day.sql` | Fix analytics.mv_timer_revenue_daily's work_date, it was a MONTH, not a day |
| 226 | `226_v_timer_revenue_member_day.sql` | analytics.v_timer_revenue_member_day, member-day rollup of the revenue MV |
| 227 | `227_hr_review_revenue_filter.sql` | Revenue range filter on analytics.hr_review_page / hr_review_count |
| 228 | `228_mv_timer_revenue_daily_et_day.sql` | mv_timer_revenue_daily must bucket by ET day, not PHT day |
| 229 | `229_app_quote_gmail_connections_last_checked.sql` | Quote-automation gmail connection health probe bookkeeping |
| 230 | `230_hr_undertime_tardy_suppression.sql` | An undertime DR (leave code 007-UT) is not tardy |
| 231 | `231_ref_qa_forms.sql` | reference.ref_qa_forms, QA form registry (replaces config.py QA_FORMS) New TS projects get their QA form auto-registered by the nightly forms pipeline |
| 232 | `232_hr_friday_filing_deadline.sql` | Friday work dates get a weekend extension on the filing deadline |
| 233 | `233_timer_rollup_refresh_work_mem.sql` | Stop the timer-rollup refresh from spilling ~169 MB temp per run |
| 234 | `234_pipeline_fn_work_mem.sql` | Function-scoped work_mem for the two remaining pipeline temp-spillers |
| 235 | `235_quote_directory_exact_match_tiebreak.sql` | Directory match: prefer a directory entry whose STRUCTURED key (gc/carrier/market, project blank = catch-all) exactly equals the quote's effective ... |
| 236 | `236_schedule_feed_audit.sql` | Registry of Swift schedule disagreements: task-record value vs the task's own activity feed (Firebase) |
| 237 | `237_schedule_effective_reschedule_guard.sql` | Guard v_user_priorities_effective against reschedules that happen between audit runs: a correction only applies while stg.scheduled still equals the exact value ... |
| 238 | `238_schedule_audit_notice_thread.sql` | Schedule audit notice threading |
| 239 | `239_schedule_audit_ops_alert_queue.sql` | ops_alerted_at - completes the DB-backed alert queue (pre-merge resilience review, 2026-08-20) |
| 240 | `240_timer_task_mix_daily.sql` | Per-(member, ET day, task category) timer minutes for the ops report |
| 241 | `241_timer_clean_step5_ignore_null_end_removals.sql` | Step 5 of rebuild_timer_clean() must not treat a removal captured against a still-running snapshot (entry_removals.end_time IS NULL) as "tracked" |
| 242 | `242_member_weekly_task_mix.sql` | analytics.member_weekly_task_mix(p_from, p_to): completed-timer minutes per (member email, ET ISO week, task-type bucket) for the member weekly pack |
| 243 | `243_weekly_pmi_tracker.sql` | Weekly PMI Completion Report: tracker tables + analytics views |
| 244 | `244_ref_holidays.sql` | reference.ref_holidays: the ONE holiday calendar with holiday TYPE |
| 245 | `245_ref_holidays_amendments.sql` | ref_holidays: one row per date (key fix), amendment tracking, history, watcher run log |
| 246 | `246_holiday_watch_coverage.sql` | holiday_watch_runs: publish-time coverage instead of a numeric watermark |
| 247 | `247_ref_task_revenue_rates_viaero.sql` | Add market bucket "Viaero" to reference.ref_task_revenue_rates Applied to OntelDB (voqfjfngdpcvevbkikud) via Supabase MCP on 2026-08-27 |
| 248 | `248_market_crosswalk_viaero.sql` | Wire the Viaero market into the crosswalk (companion to 247, which added the Viaero rate rows) |
| 249 | `249_carrier_group_viaero.sql` | Viaero -> Verizon carrier group (HR/app grouping), companion to 247/248 |
| 250 | `250_pmi_cluster_source_sheet.sql` | Weekly PMI Report: let a market be sourced from a Google Sheet instead of the pending + failing xlsx pair |
| 251 | `251_revert_duplicate_survivor_bug_removals.sql` | Restore the timer entries the duplicate-survivor bug auto-removed |
| 252 | `252_pmi_cluster_combined_source.sql` | Weekly PMI Report: mark a market whose emailed workbook is ONE combined table (pending + failing + completed mixed, source_kind derived per row) rather than FL's ... |
| 253 | `253_schedule_change_history.sql` | Schedule Change History: HR schedule-changes Google Sheet to DRMC directory timeline (/employees/[id] "Schedule history" section) |
| 254 | `254_hr_rollup_refresh_io.sql` | Cut the IO of the two HR rollup refresh jobs |
| 255 | `255_schedule_roster_reconciliation.sql` | Schedule Change History v2: declared schedule (HR schedule-changes sheet) vs the roster (reference.ref_employees), surfaced as one serving view |
| 256 | `256_stg_user_priorities_task_did_unique.sql` | WAL diet (2026-09-08): stg_user_priorities is now merged IN PLACE by transform.py transform_user_priorities (only new / changed / gone rows are written) instead of ... |
| 257 | `257_rebuild_timer_clean_change_only.sql` | WAL diet item 3 (2026-09-09): rebuild_timer_clean() writes only the difference |
| 258 | `258_stg_asset_tasks_task_did_unique.sql` | WAL diet item 4 (2026-09-09): stg_asset_tasks is merged IN PLACE by transform.py transform_asset_tasks (delete gone, write new/changed) instead of `WITH cleared AS ... |
| 259 | `259_rebuild_timer_clean_advisory_lock.sql` | Follow-up to 257 (same day, pre-merge review finding): the old DELETE-all body serialized overlapping rebuild_timer_clean() calls as a side effect (every row locked); ... |
| 260 | `260_stated_hours_exclude_cancelled.sql` | A cancelled DR requirement no longer counts toward stated hours |
| 261 | `261_stated_hours_cancelled_zero.sql` | Stated hours of a cancelled daily report are 0, not blank |
| 262 | `262_pmi_cluster_sheet_layout_cartn.sql` | Weekly PMI Report: CAR-TN as the fifth market, sourced from Mary's TSC Construction Tracker Google Sheet |
| 263 | `263_approvals_view_variance_coverage.sql` | v_daily_report_approvals gains variance_hours + coverage_pct |
| 264 | `264_gc_tracker_sync.sql` | GC tracker sync: TSC Construction Verizon-market (VZW/OPW, VZW/MP, VZW/CGC) asset-tasks mirrored hourly by the ontel-data-platform job gc-tracker-reconcile |
| 265 | `265_gc_tracker_task_metrics.sql` | GC tracker: task-level progress counts |
| 266 | `266_gc_tracker_requirements.sql` | GC tracker: requirement level |
| 267 | `267_restore_member_rule_set_asides.sql` | Restore the real timer sessions the duplicate auto-collapse set aside |
| 268 | `268_task_clean_keep_revision_suffix.sql` | Backfill, rows updated / expected |
| 271 | `271_timer_sync.sql` | Timer sync (ontel-data-platform timer_sync): Swift timer activities mirrored event-driven into shadow tables keyed by Swift's timer id |
| 272 | `272_gc_tracker_task_requirements_view.sql` | GC tracker: ONE combined task + requirement view for the team |
| 273 | `273_retire_gc_asset_tasks.sql` | Retire the old GC asset-task pipeline objects (migrations 053 / 054 and the gc-asset-lake migration 001) |
| 274 | `274_approved_by_swift_name.sql` | v_daily_report_approvals.approved_by shows the approver's Swift name on reports approved inside DRMC |
| 275 | `275_timer_notifications_window.sql` | (step 1 of 2; step 2 = 276) Timer Entries email: two windows per Eastern day (first = 12 AM to 6 PM ET, second = 6 PM to 12 AM ET) |
| 276 | `276_timer_notifications_drop_old_key.sql` | Drop the old unique key on `app_timer.daily_notifications` (step 2 of 275) |
| 277 | `277_stg_user_priorities_link_path.sql` | stg_user_priorities.link_path: the Swift web link to the task (https://swiftprojects.io/#/app/assets/tasks/<task_did>/requirements), the same URL pattern the DRMC and ... |
| 278 | `278_gc_tracker_presence.sql` | "Gone from Swift" becomes visible and is never deleted |
| 279 | `279_ar_invoice_activity_views.sql` | Site / invoicing activity per invoice for the Daily Finance dashboard |
| 280 | `280_app_my_timers_setup.sql` | One-time setup of the schema app_my_timers for the My Timers app (repo jamilmendez-ontel/ontel-my-timers) |
| 281 | `281_app_my_timers_presence_and_nightly.sql` | The two production steps of the My Timers app that its own migration runner cannot do, applied AFTER the app's migrations |
| 282 | `282_oir_car_tn_monday.sql` | Open Items Report: move VZW/CAR-TN from the Friday run to the Monday run |
| 283 | `283_app_my_timers_legacy_grant.sql` | My Timers old history (ontel-my-timers PR #68, feat/legacy-history): my_timers_owner reads the old timer system's six tables so the app can show members their entries ... |
| 284 | `284_drop_stg_asset_tasks_run_id_index.sql` | WAL diet follow-up |
| 285 | `285_stg_timer_entries_clean.sql` | data_staging.stg_timer_entries_clean: one row per timer entry as the My Timers app lays it out for every member |
| 286 | `286_stg_timer_entries_clean_duplicates.sql` | data_staging.stg_timer_entries_clean counts an exact duplicate Swift entry once: a new column is_duplicate, the refresh marks every Swift copy but one ... |
| 287 | `287_my_timers_shift_reminder_cron.sql` | The clock of the My Timers shift-end reminder email: every 5 minutes pg_cron asks the app's POST /api/reminders/shift-end (net.http_post, pg_net) |
| 288 | `288_timer_clean_from_my_timers.sql` | Retire the old timer system: the old clean table is refilled from My Timers |
| 289 | `289_stg_daily_reports_emp_date_index.sql` | My Timers shift-end reminder claim timed out: index the newest-report lookup inside analytics.v_employee_directory |
| 290 | `290_pipeline_asset_signal_state.sql` | Last-seen Swift asset change-signal values, one row per asset |
| 291 | `291_raw_asset_tasks_inc_covering_indexes.sql` | OntelDB disk IO: let the GCP walker's per-asset lookup and the project-wide attr heal read the index only, never the 6 GB raw heap |
| 292 | `292_sheet_feed_ts_skip_when_unchanged.sql` | OntelDB disk IO: the hourly TS sheet feed rebuild (pg_cron job 41,:55) skips when data_staging.stg_asset_tasks has not moved since the last build |
| 293 | `293_onpoint_daily_reports.sql` | OnPoint daily reports land in OntelDB (raw payload + typed staging + user dim) |
| 294 | `294_drmc_reads_onpoint_daily_reports.sql` | DRMC reads OnPoint daily reports (from 2026-11-01) through its existing views |
| 295 | `295_v_employee_shifts.sql` | `v_employee_shifts`: lean roster view for the My Timers shift-end reminder |
| 296 | `296_tardy_us_shift_dst.sql` | DRMC tardy flag: US-hours roles keep their US clock time across the US DST change |
| 297 | `297_v1_timer_readers_to_clean.sql` | Retire the v1 Swift timer extract, step 2: the last two readers of v1's data_staging.stg_timer_activities now read stg_timer_activities_clean |
| 298 | `298_member_weekly_task_mix_start_time_range.sql` | analytics.member_weekly_task_mix(p_from, p_to): add a plain start_time range so the start_time index is used |
| 299 | `299_mv_refresh_skip_when_unchanged.sql` | Skip the two rollup refreshes when their sources have not changed |
| 300 | `300_schedule_reconciliation_us_dst.sql` | Schedule mismatch view (DRMC /hr/schedule-mismatches, ontel-people #90): US-hours roles match on either their roster PHT clock or that clock moved by the US DST ... |
| 301 | `301_employee_display_name_override.sql` | Display-name override table, read first by the DRMC views |
| 302 | `302_dispatch_cadence_watch_cron.sql` | pg_cron trigger for the dispatch cadence watcher (applied, switched off) |
| 303 | `303_employee_shifts_us_dst.sql` | `v_employee_shifts.follows_us_dst` and the exempt list for the shift-end reminder |
| 304 | `304_rls_on_remaining_tables.sql` | Row level security on the 17 tables that had it off |
| 305 | `305_drmc_daily_report_days.sql` | One row per employee and day for DRMC without needing a Swift row (for days from 2027-01-01) |
| 306 | `306_backfill_asset_did_qa_only.sql` | `backfill_asset_did()` stops updating the frozen v1 timer table |
| 307 | `307_retire_raw_timer_activities.sql` | Move the frozen `raw_timer_activities` to `legacy_raw` as a trial before the drop (applied 2026-12-30) |
| 308 | `308_dispatch_cadence_watch_repository_dispatch.sql` | The cadence watcher's pg_cron job sends `repository_dispatch`, which the stored token may do, and marks its runs `(pg_cron)` |

Row 302 was applied to the database from pull request #145; its file reaches `main` when that merges.

## 7. Known schema debts
- The schema cannot be rebuilt from `migrations/` alone: `ref_employees`, `stg_daily_reports` and others were created outside it.
- `reference.ref_red_team` has a column in mixed case, and `red_team_duration_asof20260910` is a dated copy. Both break the naming standard.
- The portal tables (users, roles, permissions) still sit in `agent`.
- `analytics.invoice_audit` has no primary key.
