-- Rollback of 307: put the v1 raw timer table back in data_raw with its old grants and metadata.
-- Use it when a reader turns up that cannot move at once.

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

ALTER TABLE legacy_raw.raw_timer_activities SET SCHEMA data_raw;
GRANT ALL ON data_raw.raw_timer_activities TO service_role;
COMMENT ON TABLE data_raw.raw_timer_activities IS NULL;

UPDATE agent.schema_metadata
   SET schema_name = 'data_raw', updated_at = now()
 WHERE schema_name = 'legacy_raw' AND table_name = 'raw_timer_activities';
UPDATE agent.schema_metadata
   SET description = 'Raw API response JSONB for timer activities extraction',
       business_context = 'Pipeline internal. Stores raw API response before transform to staging.',
       data_notes = NULL,
       updated_at = now()
 WHERE schema_name = 'data_raw' AND table_name = 'raw_timer_activities' AND column_name IS NULL;

-- RESTRICT on purpose: fails if another retired table lives here by then. Remove this line in that case.
DROP SCHEMA legacy_raw RESTRICT;

COMMIT;
