/* =============================================================================
   04_rollback.sql
   Roll back the COOIS configuration and the report-level schema changes
   -----------------------------------------------------------------------------
   PART A — COOIS data only (always safe to run; idempotent)
            Removes, for every customer: COOIS mappings, their base queries,
            their column mappings, their stg_sap_coois_* table rows, and the
            COOIS row in Extraction_Report_Master. Legacy rows (Report_ID NULL)
            are never touched; a base query or table still referenced by any
            non-COOIS mapping is kept.
   PART B — schema (01_migration) — runs only if NO other report is still
            registered and no Base_Query still carries Config_JSON;
            otherwise it stops with an error and changes nothing.
   PART C — optional: remove the 'Production & Maintenance' module.
            Commented out: the module may have existed before COOIS
            (EVA_CONFIG keeps no record of who created it).

   Each part is its own transaction. Run A, then B if you want the schema gone.
   ============================================================================= */

-- =============================================================================
-- PART A — COOIS configuration data
-- =============================================================================
BEGIN;
SET LOCAL lock_timeout = '10s';

DO $partA$
DECLARE
    v_report_id integer;
    v_n         integer;
BEGIN
    IF to_regclass('"EVA_CONFIG"."Extraction_Report_Master"') IS NULL THEN
        RAISE NOTICE 'Extraction_Report_Master does not exist — nothing to remove.';
        RETURN;
    END IF;

    SELECT "Report_ID" INTO v_report_id
      FROM "EVA_CONFIG"."Extraction_Report_Master"
     WHERE "Source_System" = 'SAP' AND "Report_Code" = 'COOIS';

    IF v_report_id IS NULL THEN
        RAISE NOTICE 'COOIS not registered — nothing to remove.';
        RETURN;
    END IF;

    CREATE TEMP TABLE _rb_map ON COMMIT DROP AS
    SELECT "Mapping_id", "Table_id", "Query_id"
      FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
     WHERE "Report_ID" = v_report_id;

    -- 1. mappings
    DELETE FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m
     USING _rb_map r WHERE m."Mapping_id" = r."Mapping_id";
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RAISE NOTICE 'Conn_Qry_Mapping rows deleted: %', v_n;

    -- 2. base queries no longer referenced by any mapping
    DELETE FROM "EVA_CONFIG"."Customer_Table_Base_Query" q
     WHERE q."Query_id" IN (SELECT "Query_id" FROM _rb_map)
       AND NOT EXISTS (SELECT 1 FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m
                        WHERE m."Query_id" = q."Query_id");
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RAISE NOTICE 'Base_Query rows deleted: %', v_n;

    -- 3. column mappings of COOIS staging tables no longer referenced
    DELETE FROM "EVA_CONFIG"."Customer_Table_Column_Mapping" c
     WHERE c."Table_ID" IN (SELECT "Table_id" FROM _rb_map)
       AND NOT EXISTS (SELECT 1 FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m
                        WHERE m."Table_id" = c."Table_ID");
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RAISE NOTICE 'Column_Mapping rows deleted: %', v_n;

    -- 4. table master rows (only the stg_sap_coois_* rows, only if unreferenced)
    DELETE FROM "EVA_CONFIG"."Customer_Table_Master" t
     WHERE t."Table_id" IN (SELECT "Table_id" FROM _rb_map)
       AND t."Table_Name" LIKE 'stg\_sap\_coois\_%'
       AND NOT EXISTS (SELECT 1 FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m
                        WHERE m."Table_id" = t."Table_id");
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RAISE NOTICE 'Customer_Table_Master rows deleted: %', v_n;

    -- 5. report
    DELETE FROM "EVA_CONFIG"."Extraction_Report_Master" WHERE "Report_ID" = v_report_id;
    RAISE NOTICE 'COOIS report removed (Report_ID %).', v_report_id;
END
$partA$;

COMMIT;

-- =============================================================================
-- PART B — schema changes from 01_migration_report_master.sql
-- =============================================================================
BEGIN;
SET LOCAL lock_timeout = '10s';

DO $partB$
BEGIN
    DECLARE
        v_found boolean;
    BEGIN
        -- dynamic SQL: the objects may already be gone (re-run of the rollback)
        IF to_regclass('"EVA_CONFIG"."Extraction_Report_Master"') IS NOT NULL THEN
            EXECUTE 'SELECT EXISTS (SELECT 1 FROM "EVA_CONFIG"."Extraction_Report_Master")' INTO v_found;
            IF v_found THEN
                RAISE EXCEPTION 'Other reports are still registered in Extraction_Report_Master — schema rollback aborted.';
            END IF;
        END IF;

        IF EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'EVA_CONFIG'
                      AND table_name   = 'Customer_Table_Base_Query'
                      AND column_name  = 'Config_JSON') THEN
            EXECUTE 'SELECT EXISTS (SELECT 1 FROM "EVA_CONFIG"."Customer_Table_Base_Query"
                                     WHERE "Config_JSON" IS NOT NULL)' INTO v_found;
            IF v_found THEN
                RAISE EXCEPTION 'Customer_Table_Base_Query rows still carry Config_JSON — schema rollback aborted.';
            END IF;
        END IF;
    END;
END
$partB$;

-- Customer_Table_Conn_Qry_Mapping
DROP INDEX IF EXISTS "EVA_CONFIG"."UX_Conn_Qry_Mapping_Cust_Report_Table";
DROP INDEX IF EXISTS "EVA_CONFIG"."IX_Conn_Qry_Mapping_Report";
ALTER TABLE "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
    DROP CONSTRAINT IF EXISTS "FK_Conn_Qry_Mapping_Report";
ALTER TABLE "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
    DROP COLUMN IF EXISTS "Report_ID";

-- Customer_Table_Base_Query
ALTER TABLE "EVA_CONFIG"."Customer_Table_Base_Query"
    DROP CONSTRAINT IF EXISTS "CK_Base_Query_Config_JSON_Safe";
ALTER TABLE "EVA_CONFIG"."Customer_Table_Base_Query"
    DROP COLUMN IF EXISTS "Config_JSON";

-- Extraction_Report_Master (+ trigger, index, identity sequence go with it)
DROP TABLE IF EXISTS "EVA_CONFIG"."Extraction_Report_Master";
DROP FUNCTION IF EXISTS "EVA_CONFIG".trg_extraction_report_master_touch();

-- safety function (only once nothing uses it)
DROP FUNCTION IF EXISTS "EVA_CONFIG".fn_config_json_is_safe(jsonb);

COMMIT;

-- =============================================================================
-- PART C — OPTIONAL: remove the Production & Maintenance module
--   Only if 02_coois_configuration.sql created it (NOTICE "created ...") and
--   nothing else uses it. Uncomment to run.
-- =============================================================================
-- BEGIN;
-- DELETE FROM "EVA_CONFIG"."Module_Master" mm
--  WHERE mm."Module_Name" = 'Production & Maintenance'
--    AND NOT EXISTS (SELECT 1 FROM "EVA_CONFIG"."Customer_Table_Master" t
--                     WHERE t."Module_id" = mm."Module_id");
-- COMMIT;
