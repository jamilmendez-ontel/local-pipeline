-- =============================================================================
-- 300_schedule_reconciliation_us_dst.sql
-- Schedule mismatch view (DRMC /hr/schedule-mismatches, ontel-people #90): US-hours roles match on
-- either their roster PHT clock or that clock moved by the US DST offset (the 296 tardy rule).
--
-- STATUS: APPLIED 2026-12-10 03:47 AM ET on Jamil's go, session pooler, md5 guard (out/m300/gen.py --apply,
--   log out/m300/apply_2026-12-10.log). VERIFIED live: md5 9a0fa88aad29b9660beb29776684f5d4, needs_review 6,
--   75 rows, grants postgres + service_role.
--
-- WHY
--   * reference.ref_employees.shift_time_in_pht / _out_pht hold one PHT clock per person, set under
--     US daylight time. Since 2026-11-01 (EST) US-hours staff start one hour later in PHT.
--   * The schedule-changes sheet is MIXED: CG2 declared the Nov 1 shift as temporary changes
--     (start 2026-11-03, e.g. 10 PM-7 AM vs roster 9 PM-6 AM); other teams kept the daylight hour.
--   * Live 2026-12-10: 18 rows need review; 12 of them are US-hours roles exactly 1 h off.
--   * Jamil 2026-12-10: apply the 296 rule. A first draft that only shifted the roster clock flagged
--     20 other US-hours members whose sheet keeps the daylight hour (18 -> 36), so the rule is a
--     TOLERANT match: declared = roster OR declared = roster + adj.
--
-- CHANGE (everything else = live definition md5 5a988de0695771aeec1c330551414a58)
--   joined CTE: adds roster_in_dst / roster_out_dst = shift_clock_pht(roster) + adj, where for the 296
--   roles (Technical Analyst|Technical Associate|Project Associate|QPI Associate|QPI Carrier Lead|
--   Operations Manager|Creative Lead) adj = -4 h - (America/New_York UTC offset at noon on today's ET
--   date) = 0 on EDT dates, +1 h on EST dates; 0 for every other role.
--   flagged CTE: in/out_mismatch also require declared <> roster_*_dst.
--   Output columns, names and types unchanged (roster_in_pht/roster_out_pht still show the raw roster
--   text). No dependent views. Grants unchanged (postgres, service_role).
--
-- DRY RUN (apply + measure + ROLLBACK through the session pooler, out/m300/gen.py)
--   needs_review 18 -> 6 (in roster 16 -> 4); total rows 75 -> 75. Left: 220603 + 250810 (Project
--   Associates, 2 h off), 220313 (R&D Associate, 1 h, not a US-hours role), 220801 (Accounting, out
--   6 PM vs 7 PM), 220322 + 240101 (unchanged). New md5 9a0fa88aad29b9660beb29776684f5d4.
--
-- ROLLBACK
--   Apply 300_schedule_reconciliation_us_dst_ROLLBACK.sql (the exact pre-300 definition).
--
-- VERIFY AFTER
--   select md5(pg_get_viewdef('analytics.v_schedule_roster_reconciliation'::regclass));  -- 9a0fa88a...
--   select count(*) filter (where needs_review) from analytics.v_schedule_roster_reconciliation;  -- 6
-- =============================================================================

CREATE OR REPLACE VIEW analytics.v_schedule_roster_reconciliation AS
 WITH declared AS (
         SELECT h.emp_id,
            h.email,
            h.member_name,
            h.sheet_tab,
            h.change_kind,
            h.start_date,
            h.end_date,
            h.shift_start_pht,
            h.shift_end_pht,
            h.work_arrangement,
            h.rest_day
           FROM analytics.v_employee_schedule_history h
          WHERE h.is_current
        ), joined AS (
         SELECT d.emp_id,
            d.email,
            d.member_name,
            d.sheet_tab,
            d.change_kind,
            d.start_date,
            d.end_date,
            d.shift_start_pht,
            d.shift_end_pht,
            d.work_arrangement,
            d.rest_day,
            analytics.shift_clock_pht(d.shift_start_pht) AS declared_in,
            analytics.shift_clock_pht(d.shift_end_pht) AS declared_out,
                CASE
                    WHEN (upper(TRIM(BOTH FROM d.work_arrangement)) = ANY (ARRAY['4DWW'::text, '5DWW'::text])) THEN upper(TRIM(BOTH FROM d.work_arrangement))
                    ELSE NULL::text
                END AS declared_arrangement,
            analytics.shift_clock_pht(r.shift_time_in_pht) AS roster_in, (analytics.shift_clock_pht(r.shift_time_in_pht) + CASE WHEN (r."position" ~* '^\s*(Technical Analyst|Technical Associate|Project Associate|QPI Associate|QPI Carrier Lead|Operations Manager|Creative Lead)\M'::text) THEN ('-04:00:00'::interval - ((((now() AT TIME ZONE 'America/New_York'::text))::date + '12:00:00'::time without time zone) - (((((now() AT TIME ZONE 'America/New_York'::text))::date + '12:00:00'::time without time zone) AT TIME ZONE 'America/New_York'::text) AT TIME ZONE 'UTC'::text))) ELSE '00:00:00'::interval END) AS roster_in_dst,
            analytics.shift_clock_pht(r.shift_time_out_pht) AS roster_out, (analytics.shift_clock_pht(r.shift_time_out_pht) + CASE WHEN (r."position" ~* '^\s*(Technical Analyst|Technical Associate|Project Associate|QPI Associate|QPI Carrier Lead|Operations Manager|Creative Lead)\M'::text) THEN ('-04:00:00'::interval - ((((now() AT TIME ZONE 'America/New_York'::text))::date + '12:00:00'::time without time zone) - (((((now() AT TIME ZONE 'America/New_York'::text))::date + '12:00:00'::time without time zone) AT TIME ZONE 'America/New_York'::text) AT TIME ZONE 'UTC'::text))) ELSE '00:00:00'::interval END) AS roster_out_dst,
                CASE
                    WHEN (upper(TRIM(BOTH FROM r.work_schedule)) = ANY (ARRAY['4DWW'::text, '5DWW'::text])) THEN upper(TRIM(BOTH FROM r.work_schedule))
                    ELSE NULL::text
                END AS roster_arrangement,
            r.shift_time_in_pht AS roster_in_pht,
            r.shift_time_out_pht AS roster_out_pht,
            (r.emp_id IS NOT NULL) AS in_roster,
            r.is_active AS roster_is_active
           FROM (declared d
             LEFT JOIN reference.ref_employees r ON ((r.emp_id = d.emp_id)))
        ), flagged AS (
         SELECT j.emp_id,
            j.email,
            j.member_name,
            j.sheet_tab,
            j.change_kind,
            j.start_date,
            j.end_date,
            j.shift_start_pht,
            j.shift_end_pht,
            j.work_arrangement,
            j.rest_day,
            j.declared_in,
            j.declared_out,
            j.declared_arrangement,
            j.roster_in,
            j.roster_out,
            j.roster_arrangement,
            j.roster_in_pht,
            j.roster_out_pht,
            j.in_roster,
            j.roster_is_active,
            ((j.declared_in IS NOT NULL) AND (j.roster_in IS NOT NULL) AND (j.declared_in <> j.roster_in) AND (j.declared_in <> j.roster_in_dst)) AS in_mismatch,
            ((j.declared_out IS NOT NULL) AND (j.roster_out IS NOT NULL) AND (j.declared_out <> j.roster_out) AND (j.declared_out <> j.roster_out_dst)) AS out_mismatch,
            ((j.declared_arrangement IS NOT NULL) AND (j.roster_arrangement IS NOT NULL) AND (j.declared_arrangement <> j.roster_arrangement)) AS arrangement_mismatch
           FROM joined j
        )
 SELECT f.emp_id,
    f.email,
    f.member_name,
    f.sheet_tab,
    f.change_kind,
    f.start_date,
    f.end_date,
    f.shift_start_pht AS declared_in_pht,
    f.shift_end_pht AS declared_out_pht,
    f.declared_arrangement,
    f.rest_day AS declared_rest_day,
    f.roster_in_pht,
    f.roster_out_pht,
    f.roster_arrangement,
    f.in_roster,
    f.roster_is_active,
    f.in_mismatch,
    f.out_mismatch,
    f.arrangement_mismatch,
    (f.in_mismatch OR f.out_mismatch OR f.arrangement_mismatch) AS has_mismatch,
    ((NOT f.in_roster) OR ((f.in_mismatch OR f.out_mismatch OR f.arrangement_mismatch) AND COALESCE(f.roster_is_active, false))) AS needs_review
   FROM flagged f;
