-- =============================================================================
-- 298_member_weekly_task_mix_start_time_range.sql
-- analytics.member_weekly_task_mix(p_from, p_to): add a plain start_time range so the
-- start_time index is used. Same output, a fraction of the reads.
--
-- STATUS: APPLIED 2026-12-09 08:19 AM ET, together with 299 in ONE transaction through the
--   session pooler (local-pipeline/out/mig298_299_apply.py): md5 guard on the live body,
--   dry run rolled back first, post-check (786 rows for 11-02..12-06) before COMMIT.
--
-- WHY (2026-12-09 Disk IO review, after the 12-09 Disk IO Budget alert)
--   * Called by DRMC (ontel-people lib/hr/queries/member-week-queries.ts getTaskMix) through
--     PostgREST as service_role: /hr/member-week, /hr/explain and the member-weekly cron.
--     It feeds page 2 (task mix) of the member pack.
--   * pg_stat_statements 12-01..12-09: 364 calls, 79.4 GB read from disk (3.8% of all reads,
--     ~11 GB/day), 223 MB and ~0.7 s per call.
--   * Cause: the only window filter was (start_time AT TIME ZONE 'America/New_York')::date
--     BETWEEN p_from AND p_to. An expression on the column cannot use
--     stg_timer_activities_clean_start_time_idx, so every call read the whole 586 MB table.
--   * Fix: add start_time >= midnight ET of p_from AND start_time < midnight ET of p_to + 1.
--     That is exactly the same set of rows (DST-correct: date::timestamp AT TIME ZONE gives
--     the instant of local midnight). The original predicate stays, so nothing can widen.
--     Same signature, same columns, same order, no app change. CREATE OR REPLACE keeps the
--     owner and ACL.
--
-- PREFLIGHT (2026-12-09)
--   * Live body md5 before: 9f1b19a709b264b3e2d51285d31b9ffb. ACL {=X,postgres=X,service_role=X}.
--   * Old vs new on two windows (10-26..11-08 spanning the Nov 1 DST change, and
--     11-02..12-06): 1,142 rows each, EXCEPT ALL both ways = 0 rows.
--   * New plan: Index Scan on stg_timer_activities_clean_start_time_idx, 11,247 buffers for a
--     five-week window (the full table is ~75,000 pages). 413 ms (most of it is
--     task_mix_category per row).
--
-- ROLLBACK: re-run the previous definition (migration 242 body, no start_time range).
-- =============================================================================

CREATE OR REPLACE FUNCTION analytics.member_weekly_task_mix(p_from date, p_to date)
 RETURNS TABLE(user_email text, week_start date, category text, minutes numeric)
 LANGUAGE sql
 STABLE
AS $function$
  SELECT lower(t.user_email) AS user_email,
         date_trunc('week', (t.start_time AT TIME ZONE 'America/New_York')::date)::date AS week_start,
         analytics.task_mix_category(t.task) AS category,
         round(sum(t.duration_min)::numeric, 2) AS minutes
  FROM data_staging.stg_timer_activities_clean t
  WHERE t.user_email IS NOT NULL
    AND t.start_time IS NOT NULL
    AND t.end_time IS NOT NULL
    AND t.end_time > t.start_time
    AND t.duration_min > 0
    AND t.duration_min <= 12 * 60
    AND (t.start_time AT TIME ZONE 'America/New_York')::date BETWEEN p_from AND p_to
    -- 298: the same ET-date window as a plain range, so the start_time index is used.
    AND t.start_time >= (p_from::timestamp AT TIME ZONE 'America/New_York')
    AND t.start_time <  ((p_to + 1)::timestamp AT TIME ZONE 'America/New_York')
  GROUP BY 1, 2, 3
  ORDER BY 1, 2, 3
$function$;
