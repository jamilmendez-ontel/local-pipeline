-- 306: backfill_asset_did() stops updating the frozen v1 timer table.
-- STATUS: APPLIED 2026-12-28 via MCP. VERIFIED: live body md5 3cbca75542ec8ef2752650335d7de1bb,
--   grants, owner and SECURITY DEFINER unchanged; one call took 14 s and returned (0, 0), with no
--   scan of stg_timer_activities.
-- Rollback: 306_backfill_asset_did_qa_only_ROLLBACK.sql
--
-- Why: the v1 Swift timer extract was retired on 2026-11-25 (migration 297), so
-- data_staging.stg_timer_activities no longer changes. The function still ran two UPDATEs over
-- its 124,639 rows without an asset_did on every call and matched none of them
-- (0 rows updated in 16 calls, 2026-12-22 to 2026-12-28; 41 s average per call, 110 s max,
-- both halves together).
--
-- What:
--  * data_staging.backfill_asset_did(): the two TIMER passes are removed. The two QA FORM passes
--    are unchanged. The result keeps both columns; timer_updated is always 0.
--  * The comment and schema_metadata row of stg_timer_activities say it is frozen and must be kept:
--    accomplishment-report reads it for the OnStar Awards.
--
-- Not changed: no table is dropped, no row of stg_timer_activities is touched, and the grants stay.
--
-- Verify after apply: SELECT * FROM data_staging.backfill_asset_did() returns timer_updated = 0,
-- and the next Pipeline: Asset Tasks and Pipeline: Timer runs are green.

BEGIN;
SET LOCAL lock_timeout = '15s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
  IF (SELECT md5(prosrc) FROM pg_proc
      WHERE oid = 'data_staging.backfill_asset_did()'::regprocedure) <> '07fba438675dfa0f2b6a0e36e9c7c643' THEN
    RAISE EXCEPTION '306: live backfill_asset_did() is not the version this file expects';
  END IF;
END
$guard$;

CREATE OR REPLACE FUNCTION data_staging.backfill_asset_did()
 RETURNS TABLE(timer_updated bigint, qa_form_updated bigint)
 LANGUAGE plpgsql
 SECURITY DEFINER
AS $function$
DECLARE
    v_qa    BIGINT := 0;
    v_rows  BIGINT;
BEGIN
    SET statement_timeout = '600s';

    -- QA FORM: Pass A -- path AND name agree, unambiguous
    UPDATE data_staging.stg_qa_form q
    SET asset_did = sub.asset_did
    FROM (
        SELECT asset_id, TRIM(asset_name) AS aname, MIN(asset_did) AS asset_did
        FROM data_staging.stg_assets
        WHERE asset_id IS NOT NULL AND asset_name IS NOT NULL AND asset_did IS NOT NULL
        GROUP BY asset_id, TRIM(asset_name)
        HAVING COUNT(DISTINCT asset_did) = 1
    ) sub
    WHERE q.asset_did IS NULL
      AND q.site_id = sub.asset_id
      AND TRIM(q.site_name) = sub.aname;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    v_qa := v_qa + v_rows;

    -- QA FORM: Pass B -- name match, globally unique
    UPDATE data_staging.stg_qa_form q
    SET asset_did = sub.asset_did
    FROM (
        SELECT TRIM(asset_name) AS aname, MIN(asset_did) AS asset_did
        FROM data_staging.stg_assets
        WHERE asset_name IS NOT NULL AND asset_did IS NOT NULL
        GROUP BY TRIM(asset_name)
        HAVING COUNT(DISTINCT asset_did) = 1
    ) sub
    WHERE q.asset_did IS NULL
      AND TRIM(q.site_name) = sub.aname;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    v_qa := v_qa + v_rows;

    -- timer_updated stays in the result (always 0) so callers keep working.
    RETURN QUERY SELECT 0::bigint, v_qa;
END;
$function$;

COMMENT ON TABLE data_staging.stg_timer_activities IS
  'Frozen v1 Swift timer copy (last load 2026-11-25). KEEP: the OnStar Awards (Ontel/accomplishment-report, lib/awards/liveReview.ts) read the uncorrected start times. Reports read stg_timer_activities_clean.';

UPDATE agent.schema_metadata
SET description = 'Frozen v1 copy of the Swift timers, last loaded 2026-11-25',
    business_context = 'Not a reporting source. Kept because the OnStar Awards (accomplishment-report) read the uncorrected Swift start times up to 2026-11-25. For hours and reports use stg_timer_activities_clean or analytics.v_timer_activities.',
    data_notes = 'Uncorrected and with duplicates. No longer loaded or updated. Later timers are in stg_timer_activities_inc.',
    updated_at = now()
WHERE schema_name = 'data_staging' AND table_name = 'stg_timer_activities' AND column_name IS NULL;

COMMIT;
