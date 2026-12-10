-- 299 ROLLBACK: the two rollup refreshes rebuild unconditionally again (exact pre-299 bodies,
-- md5 9903aa7af90dd2a729bf87f110df5048 / 4c0faa0eb74f619481b3e4f90ba90c4a), then the gate
-- objects are dropped. Safe at any time; the next cron run rebuilds both MVs.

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
    REFRESH MATERIALIZED VIEW CONCURRENTLY analytics.mv_daily_report_task_rollup;
  END IF;
  -- 207: cascade to the HR review snapshot AFTER its upstream rollup. Runs even
  -- when the rollup refresh was skipped (it then reads the last good rollup).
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
  REFRESH MATERIALIZED VIEW CONCURRENTLY analytics.mv_timer_day_rollup;
END;
$function$;

DROP FUNCTION IF EXISTS pipeline.refresh_mv_if_changed(regclass, interval);
DROP FUNCTION IF EXISTS pipeline.mv_source_signature(regclass);
DROP TABLE IF EXISTS pipeline.mv_refresh_state;
