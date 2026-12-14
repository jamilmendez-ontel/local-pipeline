-- Rollback of 303. Roll back the ontel-my-timers migration shift_end_us_daylight_time first:
-- its functions read follows_us_dst. A column cannot be dropped with CREATE OR REPLACE VIEW.
BEGIN;
DROP VIEW analytics.v_employee_shifts;
CREATE VIEW analytics.v_employee_shifts AS
SELECT e.emp_id, e.full_name, e.first_name, e.email, e.shift_time_in_pht, e.shift_time_out_pht, e.is_active
FROM reference.ref_employees e;
COMMENT ON VIEW analytics.v_employee_shifts IS
  'Roster shift times per employee (ref_employees columns only, no daily-report lookup). '
  'Read by My Timers shift_reminders_due every 5 minutes; use v_employee_directory when the '
  'report display name is needed. Migration 295.';
REVOKE ALL ON analytics.v_employee_shifts FROM PUBLIC, anon, authenticated;
GRANT SELECT ON analytics.v_employee_shifts TO my_timers_owner;
GRANT ALL ON analytics.v_employee_shifts TO service_role;
DROP TABLE reference.ref_shift_dst_exempt;
DELETE FROM agent.schema_metadata WHERE schema_name = 'reference' AND table_name = 'ref_shift_dst_exempt';
COMMIT;
