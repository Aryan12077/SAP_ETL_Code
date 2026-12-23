/* =============================================================================
   19_portal_tables_rollback.sql — removes everything 10_portal_tables.sql created.
   DESTRUCTIVE: drops portal clients, connections, pipelines, run history,
   watermarks, portal users and the activity log. Export first (pg_dump -n '"EVA_CONFIG"' -t '"EVA_CONFIG"."Extraction_*"').
   Does not touch Extraction_Report_Master or any table from 01_migration_report_master.sql.
   ============================================================================= */
BEGIN;
SET LOCAL lock_timeout = '10s';

DROP VIEW     IF EXISTS "EVA_CONFIG"."vw_Extraction_Dashboard";
DROP VIEW     IF EXISTS "EVA_CONFIG"."vw_Extraction_Pipeline_Last_Run";
DROP FUNCTION IF EXISTS "EVA_CONFIG".fn_purge_extraction_logs(integer);

DROP TABLE IF EXISTS "EVA_CONFIG"."Transform_Step_Version";
DROP TABLE IF EXISTS "EVA_CONFIG"."Transform_Step";
DROP TABLE IF EXISTS "EVA_CONFIG"."Transform_Template_Share";
DROP TABLE IF EXISTS "EVA_CONFIG"."Transform_Template";
DROP TABLE IF EXISTS "EVA_CONFIG"."Portal_Activity";
DROP TABLE IF EXISTS "EVA_CONFIG"."Portal_Session";
DROP TABLE IF EXISTS "EVA_CONFIG"."Portal_User";
DROP FUNCTION IF EXISTS "EVA_CONFIG".trg_portal_activity_append_only();
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Metadata_Cache";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Watermark";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Run_Log";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Run_Batch";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Run_Table";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Run";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Pipeline_Version";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Pipeline_Table";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Pipeline";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Connection";
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Client";

DROP FUNCTION IF EXISTS "EVA_CONFIG".trg_pipeline_version_immutable();
DROP FUNCTION IF EXISTS "EVA_CONFIG".trg_portal_touch_updated_at();
COMMIT;
