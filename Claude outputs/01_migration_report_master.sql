/* =============================================================================
   01_migration_report_master.sql
   EVA_CONFIG — report-level configuration for metadata-driven SAP extraction
   -----------------------------------------------------------------------------
   Target      : schema "EVA_CONFIG" (verified against dump of 2026-11-24)
   Idempotent  : yes — safe to run repeatedly
   Transaction : single transaction; any failure rolls everything back
   Scope       : DDL only. No data is inserted here (see 02_coois_configuration.sql)

   Changes
     1. Function  "EVA_CONFIG".fn_config_json_is_safe(jsonb)
                  Rejects JSON that carries credential- or code-like keys
                  (sql, query, script, password, secret_id, token, ...)
                  at any nesting depth. Used by CHECK constraints below.
     2. Table     "EVA_CONFIG"."Extraction_Report_Master"
                  One row per report / T-code (COOIS, later IW29, IW39 ...).
                  Distinguishes a report from the functional module it
                  belongs to (Module_Master).
     3. Column    "Customer_Table_Conn_Qry_Mapping"."Report_ID"  (nullable)
                  + FK to Extraction_Report_Master, index, and a partial
                  unique index (Customer_id, Report_ID, Table_id).
                  Existing rows keep Report_ID = NULL -> unchanged behaviour.
     4. Column    "Customer_Table_Base_Query"."Config_JSON" JSONB (nullable)
                  + CHECK constraint using fn_config_json_is_safe().
                  Existing rows keep Config_JSON = NULL -> unchanged behaviour.

   NOT changed: existing tables' data, views (client_agent_queue,
   server_agent_queue, mapping_resolved, table_col_mapping_vw, etl_*),
   functions, procedures, grants on existing objects.

   Why Module_Master gets no FK: in the dump "Module_Master" has no primary
   key or unique constraint, so a foreign key to it cannot be created without
   altering that table. Module integrity is enforced by 03_validation.sql.
   ============================================================================= */

BEGIN;

SET LOCAL lock_timeout = '10s';          -- fail fast instead of queueing behind EVA agents
SET LOCAL search_path = pg_catalog;      -- every object below is schema-qualified

-- -----------------------------------------------------------------------------
-- 0. Pre-flight: confirm the objects this migration depends on really exist
-- -----------------------------------------------------------------------------
DO $preflight$
DECLARE
    r record;
    v_missing text := '';
BEGIN
    FOR r IN
        SELECT * FROM (VALUES
            ('Module_Master',                   'Module_id'),
            ('Module_Master',                   'Module_Name'),
            ('Customer_Master',                 'Customer_ID'),
            ('Customer_Table_Master',           'Table_id'),
            ('Customer_Table_Master',           'Customer_id'),
            ('Customer_Table_Master',           'Module_id'),
            ('Customer_Table_Column_Mapping',   'Table_ID'),
            ('Customer_Table_Base_Query',       'Query_id'),
            ('Customer_Table_Base_Query',       'Query_Type'),
            ('Customer_Table_Conn_Qry_Mapping', 'Mapping_id'),
            ('Customer_Table_Conn_Qry_Mapping', 'Table_id'),
            ('Customer_Table_Conn_Qry_Mapping', 'Query_id')
        ) AS t(tbl, col)
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'EVA_CONFIG'
              AND table_name   = r.tbl
              AND column_name  = r.col
        ) THEN
            v_missing := v_missing || format(' %s.%s', r.tbl, r.col);
        END IF;
    END LOOP;

    IF v_missing <> '' THEN
        RAISE EXCEPTION 'EVA_CONFIG pre-flight failed, missing:%', v_missing;
    END IF;
END
$preflight$;

-- -----------------------------------------------------------------------------
-- 1. JSON safety function (no credentials / no executable content in config)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION "EVA_CONFIG".fn_config_json_is_safe(p_config jsonb)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $fn$
    SELECT p_config IS NULL
        OR (
            jsonb_typeof(p_config) = 'object'
            AND NOT EXISTS (
                SELECT 1
                FROM jsonb_path_query(
                         p_config,
                         'strict $.** ? (@.type() == "object").keyvalue().key'
                     ) AS k(key_name)
                WHERE lower(k.key_name #>> '{}') IN (
                    -- executable content
                    'sql', 'query', 'statement', 'script', 'code', 'python',
                    'exec', 'eval', 'command', 'cmd', 'lambda', 'expression',
                    -- credentials / secrets
                    'password', 'passwd', 'pwd', 'secret', 'secret_id',
                    'role_id', 'token', 'api_key', 'apikey', 'private_key',
                    'credential', 'credentials', 'connection_string', 'dsn'
                )
            )
        );
$fn$;

COMMENT ON FUNCTION "EVA_CONFIG".fn_config_json_is_safe(jsonb) IS
'TRUE when the JSON is NULL or an object containing no credential- or code-like keys at any depth. Used by CHECK constraints on extraction Config_JSON columns.';

-- -----------------------------------------------------------------------------
-- 2. Extraction_Report_Master
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Report_Master" (
    "Report_ID"       integer GENERATED ALWAYS AS IDENTITY,
    "Report_Code"     character varying(30)  NOT NULL,   -- e.g. COOIS
    "Report_Name"     character varying(200) NOT NULL,
    "Report_Type"     character varying(30)  NOT NULL DEFAULT 'SAP_TCODE',
    "Source_System"   character varying(30)  NOT NULL DEFAULT 'SAP',
    "Module_id"       integer                NOT NULL,   -- -> Module_Master."Module_id" (validated, see header)
    "Staging_Prefix"  character varying(30)  NOT NULL,   -- stg_sap_<prefix>_<table>
    "Load_Procedure"  character varying(128),            -- identifier only, never SQL text
    "Config_JSON"     jsonb,                             -- report-level defaults (no customer data)
    "Active_Flag"     boolean                NOT NULL DEFAULT true,
    "Created_At"      timestamp with time zone NOT NULL DEFAULT now(),
    "Updated_At"      timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT "Extraction_Report_Master_pkey"
        PRIMARY KEY ("Report_ID"),
    CONSTRAINT "UQ_Extraction_Report_Master_Code"
        UNIQUE ("Source_System", "Report_Code"),
    CONSTRAINT "CK_Extraction_Report_Master_Code"
        CHECK ("Report_Code" ~ '^[A-Z0-9_]{2,30}$'),
    CONSTRAINT "CK_Extraction_Report_Master_Type"
        CHECK ("Report_Type" ~ '^[A-Z0-9_]{2,30}$'),
    CONSTRAINT "CK_Extraction_Report_Master_System"
        CHECK ("Source_System" ~ '^[A-Z0-9_]{2,30}$'),
    CONSTRAINT "CK_Extraction_Report_Master_Prefix"
        CHECK ("Staging_Prefix" ~ '^[a-z][a-z0-9_]{0,29}$'),
    CONSTRAINT "CK_Extraction_Report_Master_Procedure"
        CHECK ("Load_Procedure" IS NULL OR "Load_Procedure" ~ '^[a-z_][a-z0-9_]{0,127}$'),
    CONSTRAINT "CK_Extraction_Report_Master_Config_Safe"
        CHECK ("EVA_CONFIG".fn_config_json_is_safe("Config_JSON"))
);

CREATE INDEX IF NOT EXISTS "IX_Extraction_Report_Master_Module"
    ON "EVA_CONFIG"."Extraction_Report_Master" ("Module_id");

COMMENT ON TABLE "EVA_CONFIG"."Extraction_Report_Master" IS
'Report / T-code catalogue for metadata-driven extraction (e.g. SAP COOIS). A report belongs to one functional module (Module_Master) and owns its table mappings through Customer_Table_Conn_Qry_Mapping.Report_ID. Customer-specific selection values live in Customer_Table_Base_Query.Config_JSON of the mapped tables.';
COMMENT ON COLUMN "EVA_CONFIG"."Extraction_Report_Master"."Load_Procedure" IS
'Name of the staging-database procedure called after all tables of the report are loaded. Identifier only; schema is resolved from the connection profile at run time.';
COMMENT ON COLUMN "EVA_CONFIG"."Extraction_Report_Master"."Config_JSON" IS
'Report-level, customer-independent defaults (RFC function priority, tuning, default parameters). No credentials, no SQL, no code.';

-- keep Updated_At honest
CREATE OR REPLACE FUNCTION "EVA_CONFIG".trg_extraction_report_master_touch()
RETURNS trigger
LANGUAGE plpgsql
AS $fn$
BEGIN
    NEW."Updated_At" := now();
    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS "TRG_Extraction_Report_Master_Touch"
    ON "EVA_CONFIG"."Extraction_Report_Master";
CREATE TRIGGER "TRG_Extraction_Report_Master_Touch"
    BEFORE UPDATE ON "EVA_CONFIG"."Extraction_Report_Master"
    FOR EACH ROW EXECUTE FUNCTION "EVA_CONFIG".trg_extraction_report_master_touch();

-- -----------------------------------------------------------------------------
-- 3. Customer_Table_Conn_Qry_Mapping.Report_ID
-- -----------------------------------------------------------------------------
ALTER TABLE "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
    ADD COLUMN IF NOT EXISTS "Report_ID" integer;

DO $fk$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname  = 'FK_Conn_Qry_Mapping_Report'
          AND conrelid = '"EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"'::regclass
    ) THEN
        ALTER TABLE "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
            ADD CONSTRAINT "FK_Conn_Qry_Mapping_Report"
            FOREIGN KEY ("Report_ID")
            REFERENCES "EVA_CONFIG"."Extraction_Report_Master" ("Report_ID")
            ON UPDATE RESTRICT ON DELETE RESTRICT;
    END IF;
END
$fk$;

CREATE INDEX IF NOT EXISTS "IX_Conn_Qry_Mapping_Report"
    ON "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" ("Report_ID")
    WHERE "Report_ID" IS NOT NULL;

-- one mapping per customer x report x table (does not touch legacy NULL rows)
CREATE UNIQUE INDEX IF NOT EXISTS "UX_Conn_Qry_Mapping_Cust_Report_Table"
    ON "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" ("Customer_id", "Report_ID", "Table_id")
    WHERE "Report_ID" IS NOT NULL;

COMMENT ON COLUMN "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"."Report_ID" IS
'Report / T-code this mapping belongs to (Extraction_Report_Master). NULL for legacy EVA SQL-agent mappings.';

-- -----------------------------------------------------------------------------
-- 4. Customer_Table_Base_Query.Config_JSON
-- -----------------------------------------------------------------------------
ALTER TABLE "EVA_CONFIG"."Customer_Table_Base_Query"
    ADD COLUMN IF NOT EXISTS "Config_JSON" jsonb;

DO $ck$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname  = 'CK_Base_Query_Config_JSON_Safe'
          AND conrelid = '"EVA_CONFIG"."Customer_Table_Base_Query"'::regclass
    ) THEN
        -- NOT VALID + VALIDATE avoids a long exclusive lock on large tables
        ALTER TABLE "EVA_CONFIG"."Customer_Table_Base_Query"
            ADD CONSTRAINT "CK_Base_Query_Config_JSON_Safe"
            CHECK ("EVA_CONFIG".fn_config_json_is_safe("Config_JSON")) NOT VALID;
        ALTER TABLE "EVA_CONFIG"."Customer_Table_Base_Query"
            VALIDATE CONSTRAINT "CK_Base_Query_Config_JSON_Safe";
    END IF;
END
$ck$;

COMMENT ON COLUMN "EVA_CONFIG"."Customer_Table_Base_Query"."Config_JSON" IS
'Declarative extraction configuration (source table, extraction order, keys, dependencies, filters). No credentials, no SQL, no code. NULL for legacy SQL queries.';

-- -----------------------------------------------------------------------------
-- 5. Grants — mirror the existing pattern for the application role only.
--    (The dump also grants SELECT on config tables to customer role
--     "Hypermart"; that is deliberately NOT repeated for the new table.)
-- -----------------------------------------------------------------------------
DO $grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ebizframe_eva') THEN
        GRANT ALL ON TABLE "EVA_CONFIG"."Extraction_Report_Master" TO ebizframe_eva;
        EXECUTE format(
            'GRANT ALL ON SEQUENCE %s TO ebizframe_eva',
            pg_get_serial_sequence('"EVA_CONFIG"."Extraction_Report_Master"', 'Report_ID')
        );
        GRANT EXECUTE ON FUNCTION "EVA_CONFIG".fn_config_json_is_safe(jsonb) TO ebizframe_eva;
    ELSE
        RAISE NOTICE 'Role ebizframe_eva not found — grants skipped.';
    END IF;
END
$grants$;

COMMIT;
