-- Rollback of 306: the function, table comment and metadata row as they were before it.
-- Run in one transaction.

SET LOCAL lock_timeout = '15s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
  IF (SELECT md5(prosrc) FROM pg_proc
      WHERE oid = 'data_staging.backfill_asset_did()'::regprocedure) <> '3cbca75542ec8ef2752650335d7de1bb' THEN
    RAISE EXCEPTION '306 rollback: live backfill_asset_did() is not the version this file expects';
  END IF;
END
$guard$;

CREATE OR REPLACE FUNCTION data_staging.backfill_asset_did()
 RETURNS TABLE(timer_updated bigint, qa_form_updated bigint)
 LANGUAGE plpgsql
 SECURITY DEFINER
AS $function$
DECLARE
    v_timer BIGINT := 0;
    v_qa    BIGINT := 0;
    v_rows  BIGINT;
BEGIN
    SET statement_timeout = '600s';

    -- TIMER: Pass A -- path AND name agree, unambiguous (strongest key, no scope)
    UPDATE data_staging.stg_timer_activities t
    SET asset_did = sub.asset_did
    FROM (
        SELECT asset_id, TRIM(asset_name) AS aname, MIN(asset_did) AS asset_did
        FROM data_staging.stg_assets
        WHERE asset_id IS NOT NULL AND asset_name IS NOT NULL AND asset_did IS NOT NULL
        GROUP BY asset_id, TRIM(asset_name)
        HAVING COUNT(DISTINCT asset_did) = 1
    ) sub
    WHERE t.asset_did IS NULL
      AND t.site_id = sub.asset_id
      AND TRIM(t.site_name) = sub.aname;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    v_timer := v_timer + v_rows;

    -- TIMER: Pass B -- name match, globally unique (cross-project moves + shared paths)
    UPDATE data_staging.stg_timer_activities t
    SET asset_did = sub.asset_did
    FROM (
        SELECT TRIM(asset_name) AS aname, MIN(asset_did) AS asset_did
        FROM data_staging.stg_assets
        WHERE asset_name IS NOT NULL AND asset_did IS NOT NULL
        GROUP BY TRIM(asset_name)
        HAVING COUNT(DISTINCT asset_did) = 1
    ) sub
    WHERE t.asset_did IS NULL
      AND TRIM(t.site_name) = sub.aname;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    v_timer := v_timer + v_rows;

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

    RETURN QUERY SELECT v_timer, v_qa;
END;
$function$;

COMMENT ON TABLE data_staging.stg_timer_activities IS
  'CANONICAL raw timer fact (append/write-once per run). Serving layer reads this: analytics.v_timer_activities, mv_project_summary. Derivative: data_staging.stg_timer_activities_clean (do not confuse).';

UPDATE agent.schema_metadata
SET description = 'GPS-tracked time logs for technician site visits — CANONICAL raw timer fact',
    business_context = 'Canonical raw timer fact, append/write-once per pipeline run. The analytics serving layer (v_timer_activities, mv_project_summary) and backfill_asset_did() read THIS table. Source of truth for raw timer activity.',
    data_notes = 'The dedup + correction-applied version is data_staging.stg_timer_activities_clean (a derivative rebuilt by rebuild_timer_clean()). Use this table for raw activity.',
    updated_at = now()
WHERE schema_name = 'data_staging' AND table_name = 'stg_timer_activities' AND column_name IS NULL;
