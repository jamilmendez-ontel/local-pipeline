-- =============================================================================
-- 303_employee_shifts_us_dst.sql
-- My Timers shift-end reminder goes out an hour early on US standard time (My Timers feedback
-- ticket 1, 2026-11-27): the roster view says who follows the US clock.
--
-- STATUS: APPLIED 2026-12-14 ~03:25 AM ET through MCP apply_migration (one transaction, without the
--   BEGIN/COMMIT), BEFORE the ontel-my-timers migration shift_end_us_daylight_time (PR #132).
--   VERIFIED: 65 My Timers members follow the US clock (roster ends 4 AM to 8 AM PHT), 5 exempt rows,
--   96 active rows; RLS on; my_timers_owner SELECT true; anon / authenticated false; new view md5
--   3ed4cf32b17ce1dbba2de34fa9f9461d; the reminder job (cron 54) keeps succeeding.
--
-- WHY
--   * reference.ref_employees.shift_time_in_pht / _out_pht hold one PHT clock per person, set under
--     US daylight time. US-hours roles keep their Eastern hours, so since 2026-11-01 their shift is
--     one hour later in PHT. Same cause as 296 (tardy) and 300 (schedule mismatches), same roles.
--   * Clock-ins, Oct vs Nov 2 on: 58 of the 70 My Timers members in these roles kept their Eastern
--     start time.
--   * Five people in those roles have a roster time that is right as it is now; one hour more would
--     send their reminder after the shift ended. They go in a lookup, not in the app's code.
--
-- CHANGE
--   * NEW reference.ref_shift_dst_exempt (emp_id, reason, set_by, set_at), RLS on, no client access.
--   * analytics.v_employee_shifts gains follows_us_dst (boolean) at the end: a 296 role and not exempt.
--     Columns before it, owner and grants unchanged. The only reader is My Timers.
--   296 and 300 do not read the exemption (their rules are unchanged).
--
-- MAINTENANCE
--   Review the exempt rows when the US clock changes (next: 2027-03-14) or when one of these people
--   gets a new shift: 190503 and 180402 are exempt only while the roster says 10 PM to 7 AM.
--
-- PREFLIGHT
--   md5(pg_get_viewdef('analytics.v_employee_shifts'::regclass)) was 59f467a44458e66966903af6a179136c
--   on 2026-12-14; the block below stops when it differs. No view depends on it.
--
-- ROLLBACK (after the ontel-my-timers functions are rolled back)
--   303_employee_shifts_us_dst_ROLLBACK.sql
--
-- VERIFY AFTER
--   select count(*) filter (where follows_us_dst) from analytics.v_employee_shifts where is_active;
--   select has_table_privilege('my_timers_owner', 'analytics.v_employee_shifts', 'SELECT');   -- true
--   select has_table_privilege('anon', 'reference.ref_shift_dst_exempt', 'SELECT');           -- false
-- =============================================================================
BEGIN;

DO $$
BEGIN
  IF md5(pg_get_viewdef('analytics.v_employee_shifts'::regclass)) <> '59f467a44458e66966903af6a179136c' THEN
    RAISE EXCEPTION '303: analytics.v_employee_shifts is not the definition of migration 295';
  END IF;
END $$;

CREATE TABLE reference.ref_shift_dst_exempt (
    emp_id  text PRIMARY KEY,
    reason  text NOT NULL CHECK (btrim(reason) <> ''),
    set_by  text NOT NULL,
    set_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE reference.ref_shift_dst_exempt IS
  'People in a US-hours role whose roster shift time (PHT) is right as written, also on US standard '
  'time. Read by analytics.v_employee_shifts.follows_us_dst (My Timers shift-end reminder). Review at '
  'each US clock change. Migration 303.';
ALTER TABLE reference.ref_shift_dst_exempt ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON reference.ref_shift_dst_exempt FROM PUBLIC, anon, authenticated;
GRANT ALL ON reference.ref_shift_dst_exempt TO service_role;

INSERT INTO reference.ref_shift_dst_exempt (emp_id, reason, set_by) VALUES
  ('190503', 'Roster already on the standard-time shift, 10 PM to 7 AM PHT (declared 2026-11-02 to 2027-03-15)', 'jamil.mendez@ontel.co'),
  ('180402', 'Roster already on the standard-time shift, 10 PM to 7 AM PHT (declared 2026-11-02 to 2027-03-14)', 'jamil.mendez@ontel.co'),
  ('201104', 'Shift set after the clock change: 6 AM to 3 PM PHT since 2026-11-16', 'jamil.mendez@ontel.co'),
  ('230108', 'Keeps 9 PM to 6 AM PHT (declared 2026-11-02 to 2027-03-12; clock-ins agree)', 'jamil.mendez@ontel.co'),
  ('190501', 'Keeps 7 PM to 6 AM PHT (clock-ins since 2026-11-02 agree)', 'jamil.mendez@ontel.co');

INSERT INTO agent.schema_metadata (schema_name, table_name, description, business_context, data_notes, related_tables)
VALUES ('reference', 'ref_shift_dst_exempt',
  'People in a US-hours role whose roster shift time in PHT does not move with US daylight time.',
  'US-hours roles keep their Eastern hours, so their PHT shift is one hour later on US standard time. The people listed here do not follow that: their roster time is right as written.',
  'One row per exempt member. Read by analytics.v_employee_shifts.follows_us_dst for the My Timers shift-end reminder. Review at each US clock change. Added by migration 303.',
  ARRAY['reference.ref_employees', 'analytics.v_employee_shifts']);

CREATE OR REPLACE VIEW analytics.v_employee_shifts AS
SELECT e.emp_id,
       e.full_name,
       e.first_name,
       e.email,
       e.shift_time_in_pht,
       e.shift_time_out_pht,
       e.is_active,
       (COALESCE(e."position", '') ~* '^\s*(Technical Analyst|Technical Associate|Project Associate|QPI Associate|QPI Carrier Lead|Operations Manager|Creative Lead)\M'
        AND NOT EXISTS (SELECT 1 FROM reference.ref_shift_dst_exempt x WHERE x.emp_id = e.emp_id)) AS follows_us_dst
FROM reference.ref_employees e;

COMMENT ON COLUMN analytics.v_employee_shifts.follows_us_dst IS
  'True: the roster PHT times were set under US daylight time and the person keeps Eastern hours, so '
  'on US standard time the shift is one hour later in PHT. Roles of migration 296, minus '
  'reference.ref_shift_dst_exempt. Migration 303.';

COMMIT;
