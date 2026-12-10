-- 300 ROLLBACK: exact pre-300 definition of analytics.v_schedule_roster_reconciliation
-- (live md5 5a988de0695771aeec1c330551414a58, captured 2026-12-10).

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
            analytics.shift_clock_pht(r.shift_time_in_pht) AS roster_in,
            analytics.shift_clock_pht(r.shift_time_out_pht) AS roster_out,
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
            ((j.declared_in IS NOT NULL) AND (j.roster_in IS NOT NULL) AND (j.declared_in <> j.roster_in)) AS in_mismatch,
            ((j.declared_out IS NOT NULL) AND (j.roster_out IS NOT NULL) AND (j.declared_out <> j.roster_out)) AS out_mismatch,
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
