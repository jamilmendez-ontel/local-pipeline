-- 307: move the frozen v1 raw timer table out of data_raw, as a trial before dropping it.
-- STATUS: APPLIED 2026-12-30 05:39 ET via MCP. VERIFIED: the old name is gone, legacy_raw has 2,788,588
--   rows (max id 2807985), RLS still on, no rights for service_role, anon or authenticated on the schema,
--   9 metadata rows moved, stg_timer_activities and stg_timer_activities_clean read normally.
-- Rollback: 307_retire_raw_timer_activities_ROLLBACK.sql (moves it back; no data is changed either way)
--
-- Why: the v1 Swift timer extract was retired on 2026-11-25. Nothing we can find still reads
-- data_raw.raw_timer_activities (1.5 GB; checked 2026-12-30: grants, pg_stat_statements since 12-22,
-- API and Postgres logs since 12-23, pg_depend, function bodies, cron, the repos in both GitHub
-- accounts). Logs cannot show a monthly job or a private script. After this migration such a reader
-- gets "relation does not exist" (or a 404 from the API), so we can find it and move it to
-- data_staging.stg_timer_entries_clean before anything is deleted.
--
-- What:
--  * Schema legacy_raw: retired raw tables waiting to be dropped. No application role can use it and it
--    is not in the API (postgres and Supabase's own admin and read-only roles still can).
--  * data_raw.raw_timer_activities -> legacy_raw.raw_timer_activities. Indexes, constraint, sequence,
--    rows and RLS move with it. SET SCHEMA changes the catalog only; nothing is rewritten.
--  * service_role loses its rights on the table.
--  * agent.schema_metadata follows the table.
--
-- Not changed: raw_timer_activities_inc and raw_timer_activities_historical, and every stg_timer_*
-- table. stg_timer_activities stays: accomplishment-report reads it for the OnStar Awards.
--
-- Verify after apply: to_regclass('data_raw.raw_timer_activities') is null and
-- legacy_raw.raw_timer_activities has 2,788,588 rows.
-- Then look for readers at least every 7 days (that is how far back the logs go):
--   postgres_logs: raw_timer_activities together with "does not exist" (with or without data_raw.)
--   edge_logs:     /rest/v1/raw_timer_activities with status 404
-- Drop the table in its own migration, not before 2027-02-03 (covers two month-ends).

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
  IF to_regclass('data_raw.raw_timer_activities') IS NULL THEN
    RAISE EXCEPTION '307: data_raw.raw_timer_activities is not there (already applied?)';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_depend d JOIN pg_rewrite w ON d.classid = 'pg_rewrite'::regclass AND w.oid = d.objid
             WHERE d.refobjid = 'data_raw.raw_timer_activities'::regclass) THEN
    RAISE EXCEPTION '307: a view now reads data_raw.raw_timer_activities';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_proc WHERE prosrc ~* 'raw_timer_activities($|[^_a-z])') THEN
    RAISE EXCEPTION '307: a function now names raw_timer_activities';
  END IF;
  IF EXISTS (SELECT 1 FROM data_raw.raw_timer_activities WHERE id > 2807985) THEN
    RAISE EXCEPTION '307: new rows since the 2026-12-30 archive, something still writes to this table';
  END IF;
END
$guard$;

CREATE SCHEMA IF NOT EXISTS legacy_raw;
REVOKE ALL ON SCHEMA legacy_raw FROM PUBLIC, anon, authenticated, service_role;
COMMENT ON SCHEMA legacy_raw IS
  'Retired raw tables on trial before they are dropped. Nothing may read or write here.';

ALTER TABLE data_raw.raw_timer_activities SET SCHEMA legacy_raw;
REVOKE ALL ON legacy_raw.raw_timer_activities FROM service_role;
COMMENT ON TABLE legacy_raw.raw_timer_activities IS
  'RETIRED. Raw v1 Swift timer downloads, 2026-02-11 to 2026-11-25. Moved out of data_raw by migration 307. Use data_staging.stg_timer_entries_clean. Drop not before 2027-02-03.';

UPDATE agent.schema_metadata
   SET schema_name = 'legacy_raw', updated_at = now()
 WHERE schema_name = 'data_raw' AND table_name = 'raw_timer_activities';
UPDATE agent.schema_metadata
   SET description = 'RETIRED raw v1 Swift timer downloads (2026-02-11 to 2026-11-25). Do not use.',
       business_context = 'Waiting to be dropped, see migration 307. Timer data is in data_staging.stg_timer_entries_clean.',
       data_notes = 'Owner: data team. Grain: one row per timer per extract run, so timers repeat. PII: names and emails. Retention: drop not before 2027-02-03.',
       updated_at = now()
 WHERE schema_name = 'legacy_raw' AND table_name = 'raw_timer_activities' AND column_name IS NULL;

COMMIT;
