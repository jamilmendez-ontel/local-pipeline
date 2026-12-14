-- Migration 304: row level security on the 17 tables of our schemas that had it off
-- Rule (DATABASE_ARCHITECTURE.md): RLS on every table, deny-all unless a policy says otherwise.
-- Found 2026-12-14 while writing docs/product. Nobody outside could read them (anon and
-- authenticated have no USAGE on these schemas, or no grant), but 8 still had a SELECT grant
-- that would have opened them if the schema were ever exposed. Those grants go too.
-- Readers checked: postgres (owner, bypasses RLS) and service_role (bypasses RLS) are unaffected;
-- views and functions over these tables run as postgres. tdt_reader is the only other role with
-- a grant: it reads 3 of them, so it gets the same tdt_reader_read policy it has elsewhere.
-- New yearly partitions: extract_asset_tasks.py now enables RLS when it creates one
-- (raw_asset_tasks_ts20 was created without it; partitions do not inherit it).
-- STATUS: APPLIED 2026-12-14 via MCP after a rolled-back dry run on the live database. VERIFIED:
--   0 tables of data_raw, data_staging, analytics, reference, pipeline, agent left without RLS;
--   3 tdt_reader_read policies in place (not tested as tdt_reader: postgres cannot SET ROLE to it);
--   views over the tables return rows as before.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE POLICY tdt_reader_read ON reference.red_team_duration_asof20260910 FOR SELECT TO tdt_reader USING (true);
CREATE POLICY tdt_reader_read ON reference.ref_market_avg_timer_fcop_48hr_wlrstatus FOR SELECT TO tdt_reader USING (true);
CREATE POLICY tdt_reader_read ON reference.ref_task_revenue_rates FOR SELECT TO tdt_reader USING (true);

ALTER TABLE agent.calendar_person_match ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent.calendar_summary_parse ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.invoice_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE data_raw.raw_asset_tasks_ts20 ENABLE ROW LEVEL SECURITY;
ALTER TABLE pipeline.sheet_sync_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.red_team_duration_asof20260910 ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.ref_calendar_team ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.ref_invoice_audit_projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.ref_leave_code ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.ref_market_avg_timer_fcop_48hr_wlrstatus ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.ref_payment_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.ref_quote_directory ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.ref_task_revenue_rates ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.report_group_meta ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.report_targets ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.sheet_feed_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE reference.sheet_feed_pages ENABLE ROW LEVEL SECURITY;

REVOKE SELECT ON analytics.invoice_audit FROM anon, authenticated;
REVOKE SELECT ON reference.red_team_duration_asof20260910 FROM anon, authenticated;
REVOKE SELECT ON reference.ref_invoice_audit_projects FROM anon, authenticated;
REVOKE SELECT ON reference.ref_payment_history FROM anon, authenticated;
REVOKE SELECT ON reference.ref_quote_directory FROM anon, authenticated;
REVOKE SELECT ON reference.ref_task_revenue_rates FROM anon, authenticated;
REVOKE SELECT ON reference.report_group_meta FROM anon, authenticated;
REVOKE SELECT ON reference.report_targets FROM anon, authenticated;

COMMIT;
