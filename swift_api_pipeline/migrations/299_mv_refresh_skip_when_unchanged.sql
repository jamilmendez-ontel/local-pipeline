-- =============================================================================
-- 299_mv_refresh_skip_when_unchanged.sql
-- The two "safe" rollup refreshes run on pg_cron every 5 and 10 minutes and rebuilt their
-- materialized view in full every time. They now rebuild only when a source table changed,
-- or when the last rebuild is over an hour old.
--
-- STATUS: APPLIED 2026-12-09 08:19 AM ET, together with 298 in ONE transaction through the
--   session pooler (local-pipeline/out/mig298_299_apply.py): md5 guards on both live bodies,
--   dry run rolled back first, post-checks before COMMIT.
--   VERIFIED: signature non-NULL for mv_daily_report_task_rollup and mv_timer_day_rollup,
--   NULL for mv_hr_report_review (clock detected). Live calls: timer rollup 1st call rebuilt
--   (7.21 s), 2nd skipped (0.04 s); DR rollup gate rebuilt (0.65 s) then skipped (0.04 s).
--   Baseline to compare (pgss 12-01..12-09): cron 9 = 5,184 blocks/call, cron 11 = 10,369.
--   AMENDED 2026-12-09 (review): clock regex also catches current_time, localtime and age(),
--   which read the clock inside pg_catalog; only mv_source_signature re-created.
--
-- WHY (2026-12-09 Disk IO review, after the 12-09 Disk IO Budget alert)
--   pg_stat_statements 12-01..12-09 (7.4 days):
--     * cron 9  analytics.refresh_dr_task_rollup_safe()    2,146 calls, 84.9 GB read
--       (rebuilds mv_daily_report_task_rollup, then cascades to refresh_hr_report_review_safe)
--     * cron 11 analytics.refresh_timer_day_rollup_safe()  1,073 calls, 84.9 GB read
--   Sources changed far less often: in the 24 h to 12-09 08:00 ET the DR sources were written
--   in 6 hours (8 rows); stg_timer_activities_clean in 19 hours (hourly clean loads).
--
-- WHAT CHANGES
--   * pipeline.mv_refresh_state: one row per gated MV (signature, last refresh, counters).
--   * pipeline.mv_source_signature(mv): walks pg_depend from the MV down to its base tables and
--     returns their pg_stat insert/update/delete counters + relfilenode. Postgres keeps those
--     counters for free; any committed write moves them, TRUNCATE/VACUUM FULL move the
--     filenode, a stats reset moves them too. reference.ref_employee_emails is hashed by
--     content instead (its top emp_id per email, the exact lookup mv_timer_day_rollup does),
--     because harvest_employee_email_aliases rewrites last_seen on every row every run
--     (~20,000 no-change updates), which would otherwise force a rebuild every time.
--     Returns NULL (= always rebuild) when anything in the tree reads the clock (now(),
--     CURRENT_DATE, ...) or calls a non-immutable user function: output could change with
--     no data change.
--   * pipeline.refresh_mv_if_changed(mv, max_age default 1 hour): REFRESH ... CONCURRENTLY
--     when the signature differs from the stored one, is NULL, or the last rebuild is older
--     than max_age; otherwise records a skip. Signature is read BEFORE the rebuild, so a
--     write that lands during it triggers the next run. A failed rebuild stores nothing and
--     the next run tries again. Force a rebuild: select pipeline.refresh_mv_if_changed(
--     'analytics.mv_timer_day_rollup', interval '0').
--   * refresh_dr_task_rollup_safe / refresh_timer_day_rollup_safe keep their names, guards,
--     timeouts and SECURITY DEFINER (pipeline_health_watcher finds the cron jobs by these
--     names), and call the gate instead of refreshing unconditionally.
--   * NOT gated: refresh_hr_report_review_safe. mv_hr_report_review reads now() (overdue
--     flags: now() >= first clock-in + N h) and v_daily_report_approvals reads now() and
--     CURRENT_DATE, so its output changes with time alone. It keeps rebuilding every 5 min,
--     as before. (The signature function would return NULL for it anyway.)
--
-- SAFETY
--   * Worst case staleness is unchanged: a write is seen by the next cron run (5 / 10 min),
--     plus up to ~1 min for Postgres to publish the counters under load; hourly rebuild
--     regardless. The empty-source guards stay, so nothing can blank.
--   * Failure direction: anything unknown (no state row, NULL signature, reset counters)
--     means rebuild, never skip.
--
-- PREFLIGHT (2026-12-09)
--   * Live md5 before: refresh_dr_task_rollup_safe 9903aa7af90dd2a729bf87f110df5048,
--     refresh_timer_day_rollup_safe 4c0faa0eb74f619481b3e4f90ba90c4a (both owner postgres,
--     default ACL). Bodies below are those bodies with only the REFRESH line swapped.
--   * Only callers: pg_cron jobs 9 and 11 (no function, app or pipeline code calls them;
--     pipeline_health_watcher only reads their cron history).
--   * MV sources (pg_depend): mv_daily_report_task_rollup <- stg_daily_report_hours,
--     stg_daily_report_attendance; mv_timer_day_rollup <- stg_timer_activities_clean,
--     ref_employee_emails. Neither reads the clock.
--
-- ROLLBACK: 299_mv_refresh_skip_when_unchanged_ROLLBACK.sql
-- =============================================================================

CREATE TABLE IF NOT EXISTS pipeline.mv_refresh_state (
  mv_name          text PRIMARY KEY,
  source_signature text,
  refreshed_at     timestamptz,
  checked_at       timestamptz,
  refresh_count    bigint NOT NULL DEFAULT 0,
  skip_count       bigint NOT NULL DEFAULT 0
);
ALTER TABLE pipeline.mv_refresh_state ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON pipeline.mv_refresh_state FROM PUBLIC, anon, authenticated;
COMMENT ON TABLE pipeline.mv_refresh_state IS
  'Migration 299: last source signature and rebuild time per gated materialized view '
  '(pipeline.refresh_mv_if_changed). Counters show rebuilds vs skipped runs.';

CREATE OR REPLACE FUNCTION pipeline.mv_source_signature(p_mv regclass)
 RETURNS text
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'pg_catalog'
AS $function$
DECLARE
  v_rels oid[];
  v_unsafe boolean;
  v_sig text;
BEGIN
  WITH RECURSIVE dep(obj, lvl) AS (
    SELECT p_mv::oid, 0
    UNION
    SELECT d.refobjid, dep.lvl + 1
      FROM dep
      JOIN pg_rewrite rw ON rw.ev_class = dep.obj
      JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = rw.oid
                      AND d.refclassid = 'pg_class'::regclass AND d.refobjid <> dep.obj
     WHERE dep.lvl < 10
  )
  SELECT array_agg(DISTINCT obj) INTO v_rels FROM dep;

  -- Output that can change without a data change -> no signature (always rebuild).
  SELECT EXISTS (
           SELECT 1 FROM unnest(v_rels) r(oid) JOIN pg_class c ON c.oid = r.oid
            WHERE c.relkind IN ('v', 'm')
              AND pg_get_viewdef(c.oid) ~* '(\mnow\(|current_date|current_time|localtime|clock_timestamp|statement_timestamp|transaction_timestamp|timeofday|\mage\(|\mrandom\()')
      OR EXISTS (
           SELECT 1 FROM unnest(v_rels) r(oid)
             JOIN pg_rewrite rw ON rw.ev_class = r.oid
             JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = rw.oid
                             AND d.refclassid = 'pg_proc'::regclass
             JOIN pg_proc p ON p.oid = d.refobjid
             JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname <> 'pg_catalog' AND p.provolatile <> 'i')
    INTO v_unsafe;
  IF v_unsafe THEN
    RETURN NULL;
  END IF;

  WITH base AS (
    SELECT c.oid FROM unnest(v_rels) r(oid) JOIN pg_class c ON c.oid = r.oid
     WHERE c.oid <> p_mv::oid AND c.relkind IN ('r', 'm', 'p')
    UNION
    SELECT pt.relid FROM unnest(v_rels) r(oid) JOIN pg_class c ON c.oid = r.oid,
           LATERAL pg_partition_tree(c.oid) pt
     WHERE c.relkind = 'p'
  )
  SELECT string_agg(
           CASE WHEN b.oid = 'reference.ref_employee_emails'::regclass THEN
             b.oid::text || ':map:' || (
               SELECT md5(coalesce(string_agg(e.email || '=' || coalesce(e.emp_id::text, ''), ',' ORDER BY e.email), ''))
                 FROM (SELECT DISTINCT ON (ea.email) ea.email, ea.emp_id
                         FROM reference.ref_employee_emails ea
                        ORDER BY ea.email, ea.last_seen DESC, ea.emp_id) e)
           ELSE
             b.oid::text || ':' || coalesce(pg_relation_filenode(b.oid)::text, '-')
               || ':' || pg_stat_get_tuples_inserted(b.oid)
               || ':' || pg_stat_get_tuples_updated(b.oid)
               || ':' || pg_stat_get_tuples_deleted(b.oid)
           END, '|' ORDER BY b.oid)
    INTO v_sig
    FROM base b;
  RETURN v_sig;
END;
$function$;

CREATE OR REPLACE FUNCTION pipeline.refresh_mv_if_changed(p_mv regclass, p_max_age interval DEFAULT interval '1 hour')
 RETURNS boolean
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
DECLARE
  v_name text := p_mv::text;
  v_sig text;
  v_state pipeline.mv_refresh_state%ROWTYPE;
BEGIN
  v_sig := pipeline.mv_source_signature(p_mv);
  SELECT * INTO v_state FROM pipeline.mv_refresh_state WHERE mv_name = v_name FOR UPDATE;

  IF FOUND
     AND v_sig IS NOT NULL
     AND v_state.source_signature IS NOT DISTINCT FROM v_sig
     AND v_state.refreshed_at > now() - p_max_age THEN
    UPDATE pipeline.mv_refresh_state
       SET checked_at = now(), skip_count = skip_count + 1
     WHERE mv_name = v_name;
    RETURN false;
  END IF;

  EXECUTE format('REFRESH MATERIALIZED VIEW CONCURRENTLY %s', p_mv);

  INSERT INTO pipeline.mv_refresh_state AS s (mv_name, source_signature, refreshed_at, checked_at, refresh_count)
  VALUES (v_name, v_sig, now(), now(), 1)
  ON CONFLICT (mv_name) DO UPDATE
     SET source_signature = excluded.source_signature,
         refreshed_at     = excluded.refreshed_at,
         checked_at       = excluded.checked_at,
         refresh_count    = s.refresh_count + 1;
  RETURN true;
END;
$function$;

REVOKE ALL ON FUNCTION pipeline.mv_source_signature(regclass) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION pipeline.refresh_mv_if_changed(regclass, interval) FROM PUBLIC, anon, authenticated;

CREATE OR REPLACE FUNCTION analytics.refresh_dr_task_rollup_safe()
 RETURNS void
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET statement_timeout TO '180s'
 SET work_mem TO '64MB'
AS $function$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM data_staging.stg_daily_report_hours LIMIT 1)
     OR NOT EXISTS (SELECT 1 FROM data_staging.stg_daily_report_attendance LIMIT 1) THEN
    RAISE NOTICE 'refresh_dr_task_rollup_safe: a daily-report source is empty, skipping refresh';
  ELSE
    -- 299: rebuild only when a source changed, or hourly.
    PERFORM pipeline.refresh_mv_if_changed('analytics.mv_daily_report_task_rollup'::regclass);
  END IF;
  -- 207: cascade to the HR review snapshot AFTER its upstream rollup. Runs even
  -- when the rollup refresh was skipped (it then reads the last good rollup).
  -- 299: deliberately NOT gated; mv_hr_report_review reads now().
  PERFORM analytics.refresh_hr_report_review_safe();
END;
$function$;

CREATE OR REPLACE FUNCTION analytics.refresh_timer_day_rollup_safe()
 RETURNS void
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET statement_timeout TO '180s'
 SET work_mem TO '64MB'
AS $function$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM data_staging.stg_timer_activities_clean LIMIT 1) THEN
    RAISE NOTICE 'refresh_timer_day_rollup_safe: stg_timer_activities_clean is empty, skipping refresh';
    RETURN;
  END IF;
  -- 299: rebuild only when a source changed, or hourly.
  PERFORM pipeline.refresh_mv_if_changed('analytics.mv_timer_day_rollup'::regclass);
END;
$function$;
