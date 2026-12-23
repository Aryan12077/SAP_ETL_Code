/* =============================================================================
   10_portal_tables.sql
   EVA_CONFIG — storage for the SAP → PostgreSQL Integration Portal
   -----------------------------------------------------------------------------
   Prerequisite : Claude outputs/01_migration_report_master.sql
                  (fn_config_json_is_safe, Extraction_Report_Master)
   Idempotent   : yes — safe to run repeatedly
   Transaction  : single; any failure rolls everything back
   Rollback     : 19_portal_tables_rollback.sql

   Replaces the interim JSON store (portal/backend/data/portal_store.json).
   One table per JSON collection, same ids, same field meanings:

     clients            -> Extraction_Client
     sapConnections     -> Extraction_Connection   (Conn_Kind = 'SAP')
     pgConnections      -> Extraction_Connection   (Conn_Kind = 'POSTGRES')
     pipelines          -> Extraction_Pipeline + Extraction_Pipeline_Table
     pipelineVersions   -> Extraction_Pipeline_Version
     executions         -> Extraction_Run + Extraction_Run_Table (+ Extraction_Run_Batch)
     logs               -> Extraction_Run_Log
     (new)              -> Extraction_Watermark, Extraction_Metadata_Cache

   Rules carried over from the portal design
     * No passwords anywhere: connections hold Secret_Ref only (env:/keyring:/vault:).
     * No SQL text in configuration: every JSON column is checked with
       fn_config_json_is_safe(); identifiers are checked with regexes.
     * Drafts may be incomplete. Strict checks apply when Status = 'active';
       the API validates the rest (portal_api/services/validation.py).
     * Existing EVA tables, views and data are not changed.
   ============================================================================= */

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL search_path = pg_catalog;

-- -----------------------------------------------------------------------------
-- 0. Pre-flight
-- -----------------------------------------------------------------------------
DO $preflight$
BEGIN
    IF to_regprocedure('"EVA_CONFIG".fn_config_json_is_safe(jsonb)') IS NULL
       OR to_regclass('"EVA_CONFIG"."Extraction_Report_Master"') IS NULL THEN
        RAISE EXCEPTION 'Run 01_migration_report_master.sql first (fn_config_json_is_safe / Extraction_Report_Master missing).';
    END IF;
    IF to_regclass('"EVA_CONFIG"."Customer_Master"') IS NULL THEN
        RAISE EXCEPTION 'EVA_CONFIG."Customer_Master" not found.';
    END IF;
END
$preflight$;

-- generic Updated_At trigger
CREATE OR REPLACE FUNCTION "EVA_CONFIG".trg_portal_touch_updated_at()
RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    NEW."Updated_At" := now();
    RETURN NEW;
END;
$fn$;

-- -----------------------------------------------------------------------------
-- 1. Extraction_Client  (portal client <-> EVA Customer_Master)
--    Customer_ID takes the exact type of Customer_Master."Customer_ID"; the FK
--    is added only when that column is a primary key or unique.
-- -----------------------------------------------------------------------------
DO $client$
DECLARE
    v_type text;
    v_unique boolean;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod) INTO v_type
    FROM pg_attribute a
    WHERE a.attrelid = '"EVA_CONFIG"."Customer_Master"'::regclass
      AND a.attname = 'Customer_ID' AND NOT a.attisdropped;
    IF v_type IS NULL THEN
        RAISE EXCEPTION 'EVA_CONFIG."Customer_Master"."Customer_ID" not found.';
    END IF;

    EXECUTE format($ddl$
        CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Client" (
            "Client_ID"    character varying(40)  NOT NULL,
            "Client_Code"  character varying(20)  NOT NULL,
            "Client_Name"  character varying(200) NOT NULL,
            "Description"  text,
            "Customer_ID"  %s,
            "Active_Flag"  boolean NOT NULL DEFAULT true,
            "Created_At"   timestamp with time zone NOT NULL DEFAULT now(),
            "Updated_At"   timestamp with time zone NOT NULL DEFAULT now(),
            "Created_By"   character varying(128),
            "Updated_By"   character varying(128),
            CONSTRAINT "Extraction_Client_pkey" PRIMARY KEY ("Client_ID"),
            CONSTRAINT "UQ_Extraction_Client_Code" UNIQUE ("Client_Code"),
            CONSTRAINT "CK_Extraction_Client_Code" CHECK ("Client_Code" ~ '^[A-Z0-9_]{2,20}$'),
            CONSTRAINT "CK_Extraction_Client_Name" CHECK (btrim("Client_Name") <> '')
        )$ddl$, v_type);

    SELECT EXISTS (
        SELECT 1 FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
        WHERE i.indrelid = '"EVA_CONFIG"."Customer_Master"'::regclass
          AND (i.indisprimary OR i.indisunique) AND i.indnatts = 1 AND a.attname = 'Customer_ID'
    ) INTO v_unique;

    IF v_unique AND NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_Extraction_Client_Customer') THEN
        ALTER TABLE "EVA_CONFIG"."Extraction_Client"
            ADD CONSTRAINT "FK_Extraction_Client_Customer"
            FOREIGN KEY ("Customer_ID") REFERENCES "EVA_CONFIG"."Customer_Master" ("Customer_ID")
            ON UPDATE RESTRICT ON DELETE RESTRICT;
    ELSIF NOT v_unique THEN
        RAISE NOTICE 'Customer_Master.Customer_ID is not unique: Extraction_Client.Customer_ID is stored without a foreign key.';
    END IF;
END
$client$;

CREATE UNIQUE INDEX IF NOT EXISTS "UX_Extraction_Client_Name"
    ON "EVA_CONFIG"."Extraction_Client" (lower("Client_Name"));

COMMENT ON TABLE "EVA_CONFIG"."Extraction_Client" IS
'Portal client. Links to an onboarded EVA customer through Customer_ID; the portal never creates Customer_Master rows itself.';

-- -----------------------------------------------------------------------------
-- 2. Extraction_Connection  (SAP sources and PostgreSQL targets; no secrets)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Connection" (
    "Connection_ID"    character varying(40)  NOT NULL,
    "Conn_Kind"        character varying(10)  NOT NULL,           -- SAP | POSTGRES
    "Client_ID"        character varying(40),                     -- NULL = shared PostgreSQL target
    "Connection_Name"  character varying(200) NOT NULL,
    "System_Type"      character varying(10),                     -- SAP: ECC | HANA
    "Connector_Type"   character varying(20),                     -- SAP: RFC_ASHOST | RFC_MSHOST | HANA_SQL
    "Params_JSON"      jsonb NOT NULL DEFAULT '{}'::jsonb,         -- SAP: ashost, sysnr, client, saprouter, lang ...
    "Host"             character varying(255),                    -- POSTGRES
    "Port"             integer,                                   -- POSTGRES
    "Database_Name"    character varying(63),                     -- POSTGRES
    "Default_Schema"   character varying(63),                     -- POSTGRES
    "Ssl_Mode"         character varying(12),                     -- POSTGRES
    "User_Name"        character varying(128) NOT NULL,
    "Secret_Ref"       character varying(300),                    -- env:<VAR> | keyring:<id> | vault:<path>
    "Env_Profile"      character varying(10),                     -- ECC | HANA | PG while linked to the PICFARE .env
    "Last_Test_JSON"   jsonb,
    "Last_Test_Ok"     boolean,
    "Last_Tested_At"   timestamp with time zone,
    "Active_Flag"      boolean NOT NULL DEFAULT true,
    "Created_At"       timestamp with time zone NOT NULL DEFAULT now(),
    "Updated_At"       timestamp with time zone NOT NULL DEFAULT now(),
    "Created_By"       character varying(128),
    "Updated_By"       character varying(128),
    CONSTRAINT "Extraction_Connection_pkey" PRIMARY KEY ("Connection_ID"),
    CONSTRAINT "UQ_Extraction_Connection_Kind" UNIQUE ("Connection_ID", "Conn_Kind"),   -- target of kind-checked FKs
    CONSTRAINT "FK_Extraction_Connection_Client" FOREIGN KEY ("Client_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Client" ("Client_ID") ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT "CK_Extraction_Connection_Kind" CHECK ("Conn_Kind" IN ('SAP', 'POSTGRES')),
    CONSTRAINT "CK_Extraction_Connection_Sap" CHECK (
        "Conn_Kind" <> 'SAP' OR (
            "Client_ID" IS NOT NULL
            AND "System_Type" IN ('ECC', 'HANA')
            AND "Connector_Type" IN ('RFC_ASHOST', 'RFC_MSHOST', 'HANA_SQL')
            AND jsonb_typeof("Params_JSON") = 'object')),
    CONSTRAINT "CK_Extraction_Connection_Pg" CHECK (
        "Conn_Kind" <> 'POSTGRES' OR (
            "Host" IS NOT NULL AND "Database_Name" IS NOT NULL
            AND "Port" BETWEEN 1 AND 65535
            AND "Default_Schema" ~ '^[a-z_][a-z0-9_]{0,62}$'
            AND "Ssl_Mode" IN ('disable', 'prefer', 'require', 'verify-full'))),
    CONSTRAINT "CK_Extraction_Connection_Secret_Ref" CHECK (
        "Secret_Ref" IS NULL OR "Secret_Ref" ~ '^(env|keyring|vault):[A-Za-z0-9_./:-]+$'),
    CONSTRAINT "CK_Extraction_Connection_Params_Safe" CHECK ("EVA_CONFIG".fn_config_json_is_safe("Params_JSON")),
    CONSTRAINT "CK_Extraction_Connection_Test_Safe" CHECK ("EVA_CONFIG".fn_config_json_is_safe("Last_Test_JSON"))
);

CREATE UNIQUE INDEX IF NOT EXISTS "UX_Extraction_Connection_Name"
    ON "EVA_CONFIG"."Extraction_Connection" (coalesce("Client_ID", ''), "Conn_Kind", lower("Connection_Name"));
CREATE INDEX IF NOT EXISTS "IX_Extraction_Connection_Client"
    ON "EVA_CONFIG"."Extraction_Connection" ("Client_ID");

COMMENT ON TABLE "EVA_CONFIG"."Extraction_Connection" IS
'SAP sources and PostgreSQL targets. Holds only non-secret fields; the password is resolved at run time from Secret_Ref. Never store passwords here (fn_config_json_is_safe rejects password-like keys in Params_JSON).';
COMMENT ON COLUMN "EVA_CONFIG"."Extraction_Connection"."Secret_Ref" IS
'Where the password lives: env:<VAR> (PICFARE .env), keyring:<id> (Windows Credential Manager), vault:<path> (HashiCorp Vault). Never the password itself.';

-- -----------------------------------------------------------------------------
-- 3. Extraction_Pipeline
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Pipeline" (
    "Pipeline_ID"           character varying(40)  NOT NULL,
    "Client_ID"             character varying(40)  NOT NULL,
    "Report_ID"             integer,                                -- -> Extraction_Report_Master (T-code catalogue)
    "Pipeline_Name"         character varying(200) NOT NULL,
    "Module_Name"           character varying(40),
    "Tcode"                 character varying(20),
    "Description"           text,
    "Report_Name"           character varying(120),             -- report chosen in the wizard (template "report")
    "Template_ID"           character varying(40),              -- -> Transform_Template used for the source system
    "Source_Connection_ID"  character varying(40),
    "Source_Conn_Kind"      character varying(10) NOT NULL DEFAULT 'SAP',
    "Source_System"         character varying(10),
    "Target_Connection_ID"  character varying(40),
    "Target_Conn_Kind"      character varying(10) NOT NULL DEFAULT 'POSTGRES',
    "Target_Schema"         character varying(63),
    "Table_Name_Pattern"    character varying(100) NOT NULL DEFAULT 'stg_sap_{prefix}_{table}',
    "Staging_Prefix"        character varying(30),
    "Load_Procedure"        character varying(128),
    "Selection_JSON"        jsonb NOT NULL DEFAULT '{}'::jsonb,     -- unitType, units, dateFrom, dateTo, language, periodSplit
    "Schedule_JSON"         jsonb NOT NULL DEFAULT '{"frequency": "manual"}'::jsonb,
    "Status"                character varying(10)  NOT NULL DEFAULT 'draft',
    "Current_Version"       integer NOT NULL DEFAULT 1,
    "Runner_Kind"           character varying(20)  NOT NULL DEFAULT 'legacy_orchestrator',
    "Legacy_Script"         character varying(400),                 -- e.g. HANA/(5) PRODUCTION & MAINTENANCE/COOIS_Orchestrator.py
    "Created_At"            timestamp with time zone NOT NULL DEFAULT now(),
    "Updated_At"            timestamp with time zone NOT NULL DEFAULT now(),
    "Created_By"            character varying(128),
    "Updated_By"            character varying(128),
    CONSTRAINT "Extraction_Pipeline_pkey" PRIMARY KEY ("Pipeline_ID"),
    CONSTRAINT "FK_Extraction_Pipeline_Client" FOREIGN KEY ("Client_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Client" ("Client_ID") ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT "FK_Extraction_Pipeline_Report" FOREIGN KEY ("Report_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Report_Master" ("Report_ID") ON UPDATE RESTRICT ON DELETE RESTRICT,
    -- composite FKs also guarantee source = SAP connection and target = PostgreSQL connection
    CONSTRAINT "FK_Extraction_Pipeline_Source" FOREIGN KEY ("Source_Connection_ID", "Source_Conn_Kind")
        REFERENCES "EVA_CONFIG"."Extraction_Connection" ("Connection_ID", "Conn_Kind") ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT "FK_Extraction_Pipeline_Target" FOREIGN KEY ("Target_Connection_ID", "Target_Conn_Kind")
        REFERENCES "EVA_CONFIG"."Extraction_Connection" ("Connection_ID", "Conn_Kind") ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT "CK_Extraction_Pipeline_Source_Kind" CHECK ("Source_Conn_Kind" = 'SAP'),
    CONSTRAINT "CK_Extraction_Pipeline_Target_Kind" CHECK ("Target_Conn_Kind" = 'POSTGRES'),
    CONSTRAINT "CK_Extraction_Pipeline_Name" CHECK (btrim("Pipeline_Name") <> ''),
    CONSTRAINT "CK_Extraction_Pipeline_Status" CHECK ("Status" IN ('draft', 'active', 'disabled')),
    CONSTRAINT "CK_Extraction_Pipeline_Version" CHECK ("Current_Version" >= 1),
    CONSTRAINT "CK_Extraction_Pipeline_Runner" CHECK ("Runner_Kind" IN ('legacy_orchestrator', 'config_engine')),
    CONSTRAINT "CK_Extraction_Pipeline_Module" CHECK ("Module_Name" IS NULL OR "Module_Name" IN
        ('Sales', 'Purchase', 'Inventory', 'Finance', 'Production & Maintenance', 'HR', 'Masters')),
    CONSTRAINT "CK_Extraction_Pipeline_Procedure" CHECK (
        "Load_Procedure" IS NULL OR "Load_Procedure" = '' OR "Load_Procedure" ~ '^[a-z_][a-z0-9_]{0,127}$'),
    CONSTRAINT "CK_Extraction_Pipeline_Legacy_Script" CHECK (
        "Legacy_Script" IS NULL OR ("Legacy_Script" !~ '\.\.' AND "Legacy_Script" ~ '\.py$')),
    -- strict rules for active pipelines (drafts may be incomplete)
    CONSTRAINT "CK_Extraction_Pipeline_Active_Complete" CHECK (
        "Status" <> 'active' OR (
            "Tcode" ~ '^[A-Z0-9_/]{2,20}$'
            AND "Module_Name" IS NOT NULL
            AND "Source_Connection_ID" IS NOT NULL AND "Source_System" IN ('ECC', 'HANA')
            AND "Target_Connection_ID" IS NOT NULL
            AND "Target_Schema" ~ '^[a-z_][a-z0-9_]{0,62}$'
            AND strpos("Table_Name_Pattern", '{table}') > 0
            AND "Staging_Prefix" ~ '^[a-z][a-z0-9_]{0,29}$')),
    CONSTRAINT "CK_Extraction_Pipeline_Selection_Safe" CHECK ("EVA_CONFIG".fn_config_json_is_safe("Selection_JSON")),
    CONSTRAINT "CK_Extraction_Pipeline_Schedule_Safe" CHECK ("EVA_CONFIG".fn_config_json_is_safe("Schedule_JSON"))
);

CREATE UNIQUE INDEX IF NOT EXISTS "UX_Extraction_Pipeline_Client_Name"
    ON "EVA_CONFIG"."Extraction_Pipeline" ("Client_ID", lower(btrim("Pipeline_Name")));
CREATE INDEX IF NOT EXISTS "IX_Extraction_Pipeline_Status"   ON "EVA_CONFIG"."Extraction_Pipeline" ("Status");
CREATE INDEX IF NOT EXISTS "IX_Extraction_Pipeline_Source"   ON "EVA_CONFIG"."Extraction_Pipeline" ("Source_Connection_ID");
CREATE INDEX IF NOT EXISTS "IX_Extraction_Pipeline_Target"   ON "EVA_CONFIG"."Extraction_Pipeline" ("Target_Connection_ID");
CREATE INDEX IF NOT EXISTS "IX_Extraction_Pipeline_Report"   ON "EVA_CONFIG"."Extraction_Pipeline" ("Report_ID");

COMMENT ON TABLE "EVA_CONFIG"."Extraction_Pipeline" IS
'One row per portal pipeline (client × SAP report/T-code × source system). Several pipelines per customer and report are allowed (e.g. ECC and HANA COOIS), which the Customer_Table_Conn_Qry_Mapping unique index cannot express.';
COMMENT ON COLUMN "EVA_CONFIG"."Extraction_Pipeline"."Runner_Kind" IS
'legacy_orchestrator = run the hand-written *_Orchestrator.py in Legacy_Script (uses the script''s own tables, not this config); config_engine = metadata-driven engine reading this config.';

-- -----------------------------------------------------------------------------
-- 4. Extraction_Pipeline_Table  (tables, columns and load strategy of the current version)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Pipeline_Table" (
    "Pipeline_ID"         character varying(40) NOT NULL,
    "Sap_Table"           character varying(30) NOT NULL,
    "Extraction_Order"    smallint NOT NULL DEFAULT 1,
    "Description"         text,
    "Metadata_Source"     character varying(10) NOT NULL DEFAULT 'registry',
    "Selected_Columns"    text[] NOT NULL DEFAULT '{}',
    "All_Columns"         boolean NOT NULL DEFAULT false,   -- "Entire table": every registry field at run time
    "Target_Table"        character varying(63),
    "Load_Type"           character varying(12) NOT NULL DEFAULT 'full',
    "Full_Mode"           character varying(20) NOT NULL DEFAULT 'truncate_reload',
    "Frequency"           character varying(10) NOT NULL DEFAULT 'pipeline',
    "Depends_On_Table"    character varying(30),
    "Depends_Parent_Field" character varying(30),
    "Depends_Child_Field" character varying(30),
    "Filters_JSON"        jsonb NOT NULL DEFAULT '[]'::jsonb,       -- [{field, operator, values | param}]
    "Incremental_JSON"    jsonb,                                   -- watermark, lookback, merge strategy, keys
    CONSTRAINT "Extraction_Pipeline_Table_pkey" PRIMARY KEY ("Pipeline_ID", "Sap_Table"),
    CONSTRAINT "FK_Extraction_Pipeline_Table_Pipeline" FOREIGN KEY ("Pipeline_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Pipeline" ("Pipeline_ID") ON UPDATE RESTRICT ON DELETE CASCADE,
    CONSTRAINT "CK_Extraction_Pipeline_Table_Sap_Table" CHECK ("Sap_Table" ~ '^[A-Z0-9_/]{1,30}$'),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Order" CHECK ("Extraction_Order" >= 1),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Meta" CHECK ("Metadata_Source" IN ('registry', 'DD03L', 'catalogue', 'demo')),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Load" CHECK ("Load_Type" IN ('full', 'incremental')),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Full" CHECK ("Full_Mode" IN ('truncate_reload', 'append')),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Freq" CHECK (
        "Frequency" IN ('pipeline', 'manual', 'hourly', 'daily', 'weekly', 'monthly')),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Depends" CHECK (
        ("Depends_On_Table" IS NULL AND "Depends_Parent_Field" IS NULL AND "Depends_Child_Field" IS NULL)
        OR ("Depends_On_Table" IS NOT NULL AND "Depends_Parent_Field" IS NOT NULL AND "Depends_Child_Field" IS NOT NULL)),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Incremental" CHECK (
        "Load_Type" = 'full' OR jsonb_typeof("Incremental_JSON") = 'object'),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Filters_Safe" CHECK (
        jsonb_typeof("Filters_JSON") = 'array'
        AND "EVA_CONFIG".fn_config_json_is_safe(jsonb_build_object('filters', "Filters_JSON"))),
    CONSTRAINT "CK_Extraction_Pipeline_Table_Incr_Safe" CHECK ("EVA_CONFIG".fn_config_json_is_safe("Incremental_JSON"))
);

CREATE UNIQUE INDEX IF NOT EXISTS "UX_Extraction_Pipeline_Table_Target"
    ON "EVA_CONFIG"."Extraction_Pipeline_Table" ("Pipeline_ID", "Target_Table")
    WHERE "Target_Table" IS NOT NULL AND "Target_Table" <> '';

COMMENT ON TABLE "EVA_CONFIG"."Extraction_Pipeline_Table" IS
'Tables of the current pipeline version: columns, key chaining (Depends_*), value-only filters and load strategy. Mirrors portal TableConfig; publishing to Customer_Table_* for EVA agents is a separate step (see DATABASE_ARCHITECTURE.md).';

-- -----------------------------------------------------------------------------
-- 5. Extraction_Pipeline_Version  (immutable snapshot of each saved version)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Pipeline_Version" (
    "Pipeline_ID"    character varying(40) NOT NULL,
    "Version"        integer NOT NULL,
    "Status"         character varying(10) NOT NULL,
    "Snapshot_JSON"  jsonb NOT NULL,
    "Saved_At"       timestamp with time zone NOT NULL DEFAULT now(),
    "Saved_By"       character varying(128),
    CONSTRAINT "Extraction_Pipeline_Version_pkey" PRIMARY KEY ("Pipeline_ID", "Version"),
    CONSTRAINT "FK_Extraction_Pipeline_Version_Pipeline" FOREIGN KEY ("Pipeline_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Pipeline" ("Pipeline_ID") ON UPDATE RESTRICT ON DELETE CASCADE,
    CONSTRAINT "CK_Extraction_Pipeline_Version_Status" CHECK ("Status" IN ('draft', 'active', 'disabled')),
    CONSTRAINT "CK_Extraction_Pipeline_Version_Safe" CHECK (
        jsonb_typeof("Snapshot_JSON") = 'object' AND "EVA_CONFIG".fn_config_json_is_safe("Snapshot_JSON"))
);

-- snapshots are history: block edits (deletes only via pipeline cascade)
CREATE OR REPLACE FUNCTION "EVA_CONFIG".trg_pipeline_version_immutable()
RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'Extraction_Pipeline_Version rows are immutable (pipeline %, version %).', OLD."Pipeline_ID", OLD."Version";
END;
$fn$;

DROP TRIGGER IF EXISTS "TRG_Extraction_Pipeline_Version_Immutable" ON "EVA_CONFIG"."Extraction_Pipeline_Version";
CREATE TRIGGER "TRG_Extraction_Pipeline_Version_Immutable"
    BEFORE UPDATE ON "EVA_CONFIG"."Extraction_Pipeline_Version"
    FOR EACH ROW EXECUTE FUNCTION "EVA_CONFIG".trg_pipeline_version_immutable();

-- -----------------------------------------------------------------------------
-- 6. Extraction_Run / _Run_Table / _Run_Batch / _Run_Log
--    Replace orchestrator_progress*.json for portal-started runs.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Run" (
    "Run_ID"              character varying(40) NOT NULL,
    "Pipeline_ID"         character varying(40) NOT NULL,
    "Pipeline_Version"    integer NOT NULL,
    "Client_ID"           character varying(40) NOT NULL,
    "Status"              character varying(10) NOT NULL DEFAULT 'queued',
    "Trigger_Type"        character varying(10) NOT NULL DEFAULT 'manual',
    "Runner_Kind"         character varying(20) NOT NULL,
    "Script_Path"         character varying(400),
    "Uses_Portal_Config"  boolean NOT NULL,             -- false = legacy script used its own hard-coded tables
    "Params_JSON"         jsonb NOT NULL DEFAULT '{}'::jsonb,   -- DATE_FROM, DATE_TO, units, selected tables
    "Progress_Pct"        smallint NOT NULL DEFAULT 0,
    "Rows_Loaded"         bigint,
    "Started_At"          timestamp with time zone NOT NULL DEFAULT now(),
    "Finished_At"         timestamp with time zone,
    "Duration_Ms"         bigint,
    "Error_Code"          character varying(60),
    "Error_Message"       text,
    "Error_Hint"          text,
    "Process_ID"          integer,
    "Host_Name"           character varying(255),
    "Cancel_Requested_At" timestamp with time zone,
    "Simulated"           boolean NOT NULL DEFAULT false,
    "Requested_By"        character varying(128),
    CONSTRAINT "Extraction_Run_pkey" PRIMARY KEY ("Run_ID"),
    CONSTRAINT "FK_Extraction_Run_Pipeline_Version" FOREIGN KEY ("Pipeline_ID", "Pipeline_Version")
        REFERENCES "EVA_CONFIG"."Extraction_Pipeline_Version" ("Pipeline_ID", "Version") ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT "FK_Extraction_Run_Client" FOREIGN KEY ("Client_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Client" ("Client_ID") ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT "CK_Extraction_Run_Status" CHECK ("Status" IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    CONSTRAINT "CK_Extraction_Run_Trigger" CHECK ("Trigger_Type" IN ('manual', 'schedule')),
    CONSTRAINT "CK_Extraction_Run_Runner" CHECK ("Runner_Kind" IN ('legacy_orchestrator', 'config_engine')),
    CONSTRAINT "CK_Extraction_Run_Progress" CHECK ("Progress_Pct" BETWEEN 0 AND 100),
    CONSTRAINT "CK_Extraction_Run_Finished" CHECK (
        ("Status" IN ('queued', 'running')) = ("Finished_At" IS NULL)),
    CONSTRAINT "CK_Extraction_Run_Params_Safe" CHECK ("EVA_CONFIG".fn_config_json_is_safe("Params_JSON"))
);

-- one queued/running run per pipeline (the API's 409 ALREADY_RUNNING, enforced by the DB too)
CREATE UNIQUE INDEX IF NOT EXISTS "UX_Extraction_Run_One_Active"
    ON "EVA_CONFIG"."Extraction_Run" ("Pipeline_ID") WHERE "Status" IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS "IX_Extraction_Run_Pipeline_Started"
    ON "EVA_CONFIG"."Extraction_Run" ("Pipeline_ID", "Started_At" DESC);
CREATE INDEX IF NOT EXISTS "IX_Extraction_Run_Client_Started"
    ON "EVA_CONFIG"."Extraction_Run" ("Client_ID", "Started_At" DESC);
CREATE INDEX IF NOT EXISTS "IX_Extraction_Run_Started"
    ON "EVA_CONFIG"."Extraction_Run" ("Started_At" DESC);

CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Run_Table" (
    "Run_ID"          character varying(40) NOT NULL,
    "Sap_Table"       character varying(30) NOT NULL,
    "Target_Table"    character varying(63),
    "Status"          character varying(10) NOT NULL DEFAULT 'pending',
    "Rows_Extracted"  bigint,
    "Rows_Loaded"     bigint,
    "Duration_Ms"     bigint,
    "Started_At"      timestamp with time zone,
    "Finished_At"     timestamp with time zone,
    "Error_Text"      text,
    CONSTRAINT "Extraction_Run_Table_pkey" PRIMARY KEY ("Run_ID", "Sap_Table"),
    CONSTRAINT "FK_Extraction_Run_Table_Run" FOREIGN KEY ("Run_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Run" ("Run_ID") ON UPDATE RESTRICT ON DELETE CASCADE,
    CONSTRAINT "CK_Extraction_Run_Table_Status" CHECK ("Status" IN ('pending', 'running', 'succeeded', 'failed', 'skipped'))
);

-- the orchestrators run one subprocess per (unit × period); this keeps that granularity and makes runs resumable
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Run_Batch" (
    "Run_ID"        character varying(40) NOT NULL,
    "Batch_No"      integer NOT NULL,
    "Unit_Value"    character varying(20),            -- company code or plant
    "Period_From"   date,
    "Period_To"     date,
    "Status"        character varying(10) NOT NULL DEFAULT 'pending',
    "Exit_Code"     integer,
    "Rows_Loaded"   bigint,
    "Started_At"    timestamp with time zone,
    "Finished_At"   timestamp with time zone,
    "Error_Text"    text,
    CONSTRAINT "Extraction_Run_Batch_pkey" PRIMARY KEY ("Run_ID", "Batch_No"),
    CONSTRAINT "FK_Extraction_Run_Batch_Run" FOREIGN KEY ("Run_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Run" ("Run_ID") ON UPDATE RESTRICT ON DELETE CASCADE,
    CONSTRAINT "CK_Extraction_Run_Batch_Status" CHECK ("Status" IN ('pending', 'running', 'succeeded', 'failed', 'skipped')),
    CONSTRAINT "CK_Extraction_Run_Batch_Period" CHECK ("Period_From" IS NULL OR "Period_To" IS NULL OR "Period_From" <= "Period_To")
);

CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Run_Log" (
    "Log_ID"      bigint GENERATED ALWAYS AS IDENTITY,
    "Run_ID"      character varying(40) NOT NULL,
    "Logged_At"   timestamp with time zone NOT NULL DEFAULT now(),
    "Log_Level"   character varying(8) NOT NULL,
    "Sap_Table"   character varying(30),
    "Message"     text NOT NULL,
    CONSTRAINT "Extraction_Run_Log_pkey" PRIMARY KEY ("Log_ID"),
    CONSTRAINT "FK_Extraction_Run_Log_Run" FOREIGN KEY ("Run_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Run" ("Run_ID") ON UPDATE RESTRICT ON DELETE CASCADE,
    CONSTRAINT "CK_Extraction_Run_Log_Level" CHECK ("Log_Level" IN ('DEBUG', 'INFO', 'WARNING', 'ERROR'))
);

CREATE INDEX IF NOT EXISTS "IX_Extraction_Run_Log_Run_Time"
    ON "EVA_CONFIG"."Extraction_Run_Log" ("Run_ID", "Logged_At" DESC);
CREATE INDEX IF NOT EXISTS "IX_Extraction_Run_Log_Time"
    ON "EVA_CONFIG"."Extraction_Run_Log" ("Logged_At");

-- -----------------------------------------------------------------------------
-- 7. Extraction_Watermark  (needed before incremental loads can be switched on)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Watermark" (
    "Pipeline_ID"       character varying(40) NOT NULL,
    "Sap_Table"         character varying(30) NOT NULL,
    "Watermark_Column"  character varying(30) NOT NULL,
    "Watermark_Type"    character varying(10) NOT NULL,
    "Watermark_Value"   character varying(40) NOT NULL,    -- YYYYMMDD | YYYYMMDDhhmmss | integer, as read from SAP
    "Set_By_Run_ID"     character varying(40),
    "Updated_At"        timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT "Extraction_Watermark_pkey" PRIMARY KEY ("Pipeline_ID", "Sap_Table"),
    CONSTRAINT "FK_Extraction_Watermark_Table" FOREIGN KEY ("Pipeline_ID", "Sap_Table")
        REFERENCES "EVA_CONFIG"."Extraction_Pipeline_Table" ("Pipeline_ID", "Sap_Table") ON UPDATE RESTRICT ON DELETE CASCADE,
    CONSTRAINT "FK_Extraction_Watermark_Run" FOREIGN KEY ("Set_By_Run_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Run" ("Run_ID") ON UPDATE RESTRICT ON DELETE SET NULL,
    CONSTRAINT "CK_Extraction_Watermark_Type" CHECK ("Watermark_Type" IN ('date', 'timestamp', 'numeric')),
    CONSTRAINT "CK_Extraction_Watermark_Value" CHECK (
        ("Watermark_Type" = 'date'      AND "Watermark_Value" ~ '^\d{8}$') OR
        ("Watermark_Type" = 'timestamp' AND "Watermark_Value" ~ '^\d{14}(\.\d{1,7})?$') OR
        ("Watermark_Type" = 'numeric'   AND "Watermark_Value" ~ '^\d{1,40}$'))
);

-- -----------------------------------------------------------------------------
-- 8. Extraction_Metadata_Cache  (DD03L results; replaces the API's in-memory cache)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Extraction_Metadata_Cache" (
    "Connection_ID"  character varying(40) NOT NULL,
    "Sap_Table"      character varying(30) NOT NULL,
    "Meta_JSON"      jsonb NOT NULL,
    "Fetched_At"     timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT "Extraction_Metadata_Cache_pkey" PRIMARY KEY ("Connection_ID", "Sap_Table"),
    CONSTRAINT "FK_Extraction_Metadata_Cache_Conn" FOREIGN KEY ("Connection_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Connection" ("Connection_ID") ON UPDATE RESTRICT ON DELETE CASCADE
);

-- -----------------------------------------------------------------------------
-- 8b. Portal users, sessions and the activity log (admin panel)
--     JSON collections users / sessions / activity. Passwords are PBKDF2-SHA256
--     hashes; session rows store SHA-256 of the cookie token, never the token.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Portal_User" (
    "User_ID"              character varying(40)  NOT NULL,
    "User_Name"            character varying(64)  NOT NULL,
    "Display_Name"         character varying(120) NOT NULL,
    "Email"                character varying(254),
    "Role"                 character varying(12)  NOT NULL,
    "Can_Create"           boolean NOT NULL DEFAULT false,
    "Can_Alter"            boolean NOT NULL DEFAULT false,
    "Can_Delete"           boolean NOT NULL DEFAULT false,
    "Can_Execute"          boolean NOT NULL DEFAULT false,
    "Is_Active"            boolean NOT NULL DEFAULT true,
    "Password_Hash"        character varying(200) NOT NULL,   -- pbkdf2_sha256$<iter>$<salt>$<hash>
    "Must_Change_Password" boolean NOT NULL DEFAULT false,
    "Failed_Logins"        integer NOT NULL DEFAULT 0,
    "Locked_Until"         timestamp with time zone,
    "Last_Login_At"        timestamp with time zone,
    "Last_Login_IP"        character varying(45),
    "Created_At"           timestamp with time zone NOT NULL DEFAULT now(),
    "Updated_At"           timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT "Portal_User_pkey" PRIMARY KEY ("User_ID"),
    CONSTRAINT "UQ_Portal_User_Name" UNIQUE ("User_Name"),
    CONSTRAINT "CK_Portal_User_Name" CHECK ("User_Name" ~ '^[a-z0-9._-]{3,64}$'),
    CONSTRAINT "CK_Portal_User_Role" CHECK ("Role" IN ('admin', 'superuser', 'user')),
    -- administrators always hold every permission
    CONSTRAINT "CK_Portal_User_Admin_Perms" CHECK ("Role" <> 'admin' OR ("Can_Create" AND "Can_Alter" AND "Can_Delete" AND "Can_Execute"))
);

CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Portal_Session" (
    "Token_Hash"   character(64) NOT NULL,                       -- sha256 hex of the cookie value
    "User_ID"      character varying(40) NOT NULL,
    "Created_At"   timestamp with time zone NOT NULL DEFAULT now(),
    "Expires_At"   timestamp with time zone NOT NULL,
    "Client_IP"    character varying(45),
    "User_Agent"   character varying(300),
    CONSTRAINT "Portal_Session_pkey" PRIMARY KEY ("Token_Hash"),
    CONSTRAINT "FK_Portal_Session_User" FOREIGN KEY ("User_ID")
        REFERENCES "EVA_CONFIG"."Portal_User" ("User_ID") ON UPDATE RESTRICT ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS "IX_Portal_Session_User" ON "EVA_CONFIG"."Portal_Session" ("User_ID");
CREATE INDEX IF NOT EXISTS "IX_Portal_Session_Expiry" ON "EVA_CONFIG"."Portal_Session" ("Expires_At");

-- Append-only. User name and display name are copied so entries survive user deletion.
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Portal_Activity" (
    "Activity_ID"   character varying(40)  NOT NULL,
    "Logged_At"     timestamp with time zone NOT NULL DEFAULT now(),
    "Action"        character varying(40)  NOT NULL,             -- e.g. connection.created, pipeline.deleted, auth.login
    "Outcome"       character varying(10)  NOT NULL DEFAULT 'success',
    "User_ID"       character varying(40),                       -- no FK: history outlives the user
    "User_Name"     character varying(64),
    "Display_Name"  character varying(120),
    "Client_IP"     character varying(45)  NOT NULL,
    "User_Agent"    character varying(300),
    "Entity_Type"   character varying(30),
    "Entity_ID"     character varying(40),
    "Entity_Name"   character varying(200),
    "Details_JSON"  jsonb NOT NULL DEFAULT '{}'::jsonb,          -- secrets are scrubbed before insert
    CONSTRAINT "Portal_Activity_pkey" PRIMARY KEY ("Activity_ID"),
    CONSTRAINT "CK_Portal_Activity_Outcome" CHECK ("Outcome" IN ('success', 'failed', 'denied'))
);
CREATE INDEX IF NOT EXISTS "IX_Portal_Activity_Time"   ON "EVA_CONFIG"."Portal_Activity" ("Logged_At" DESC);
CREATE INDEX IF NOT EXISTS "IX_Portal_Activity_User"   ON "EVA_CONFIG"."Portal_Activity" ("User_ID", "Logged_At" DESC);
CREATE INDEX IF NOT EXISTS "IX_Portal_Activity_Action" ON "EVA_CONFIG"."Portal_Activity" ("Action", "Logged_At" DESC);

CREATE OR REPLACE FUNCTION "EVA_CONFIG".trg_portal_activity_append_only() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'Portal_Activity is append-only (% refused)', TG_OP;
END
$fn$;
DROP TRIGGER IF EXISTS "TRG_Portal_Activity_Append_Only" ON "EVA_CONFIG"."Portal_Activity";
CREATE TRIGGER "TRG_Portal_Activity_Append_Only" BEFORE UPDATE OR DELETE ON "EVA_CONFIG"."Portal_Activity"
    FOR EACH ROW EXECUTE FUNCTION "EVA_CONFIG".trg_portal_activity_append_only();

-- -----------------------------------------------------------------------------
-- 8c. Transformations: SQL templates and per-pipeline SQL steps
--     JSON collections sqlTemplates / transformations. A step keeps its own copy
--     of the SQL (pinned to the template version it came from).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Transform_Template" (
    "Template_ID"      character varying(40)  NOT NULL,
    "Template_Name"    character varying(120) NOT NULL,
    "Report_Name"      character varying(120),           -- groups the ECC and S/4HANA versions of one report
    "Module"           character varying(30)  NOT NULL DEFAULT 'Other',
    "Systems"          character varying(20)  NOT NULL DEFAULT 'ECC,HANA',
    "Tcode"            character varying(20),
    "Description"      text,
    "Grain"            character varying(120),
    "Sql_Text"         text NOT NULL,                    -- one SELECT with {{SAPTABLE}} / {{param}} placeholders
    "Params_JSON"      jsonb NOT NULL DEFAULT '[]'::jsonb,
    "Tables_JSON"      jsonb NOT NULL DEFAULT '[]'::jsonb,  -- SAP tables + detected columns
    "Pipeline_Filters_JSON" jsonb NOT NULL DEFAULT '[]'::jsonb,  -- filters the wizard adds (e.g. AUFK.AUTYP = 10)
    "Output_Table"     character varying(63),
    "Version_No"       integer NOT NULL DEFAULT 1,
    "Is_Built_In"      boolean NOT NULL DEFAULT false,
    "Template_Kind"    character varying(10) NOT NULL DEFAULT 'custom',  -- predefined (shipped files, read-only) | custom
    "Owner_User_ID"    character varying(40),            -- custom: the creator; sees and changes it (with admins)
    "Client_ID"        character varying(40),            -- custom: client it was made for (admin filter)
    "Base_Template_ID" character varying(40),            -- custom: the predefined template it started from
    "Base_Version"     integer,                          -- base version it was compared with
    "Copied_From_ID"   character varying(40),
    "Shared_With_All"  boolean NOT NULL DEFAULT false,   -- set by an admin
    "Source_File"      character varying(300),
    "Created_At"       timestamp with time zone NOT NULL DEFAULT now(),
    "Updated_At"       timestamp with time zone NOT NULL DEFAULT now(),
    "Created_By"       character varying(64),
    "Updated_By"       character varying(64),
    CONSTRAINT "Transform_Template_pkey" PRIMARY KEY ("Template_ID"),
    CONSTRAINT "CK_Transform_Template_Kind" CHECK ("Template_Kind" IN ('predefined', 'custom')),
    CONSTRAINT "FK_Transform_Template_Owner" FOREIGN KEY ("Owner_User_ID")
        REFERENCES "EVA_CONFIG"."Portal_User" ("User_ID") ON DELETE SET NULL,
    CONSTRAINT "FK_Transform_Template_Client" FOREIGN KEY ("Client_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Client" ("Client_ID") ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS "IX_Transform_Template_Owner" ON "EVA_CONFIG"."Transform_Template" ("Owner_User_ID");

-- Custom templates an administrator shared with individual users (owner + admins always see them).
CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Transform_Template_Share" (
    "Template_ID"      character varying(40) NOT NULL,
    "User_ID"          character varying(40) NOT NULL,
    "Shared_At"        timestamp with time zone NOT NULL DEFAULT now(),
    "Shared_By"        character varying(64),
    CONSTRAINT "Transform_Template_Share_pkey" PRIMARY KEY ("Template_ID", "User_ID"),
    CONSTRAINT "FK_Transform_Template_Share_Template" FOREIGN KEY ("Template_ID")
        REFERENCES "EVA_CONFIG"."Transform_Template" ("Template_ID") ON DELETE CASCADE,
    CONSTRAINT "FK_Transform_Template_Share_User" FOREIGN KEY ("User_ID")
        REFERENCES "EVA_CONFIG"."Portal_User" ("User_ID") ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Transform_Step" (
    "Step_ID"          character varying(40)  NOT NULL,
    "Pipeline_ID"      character varying(40)  NOT NULL,
    "Step_Order"       integer NOT NULL,
    "Step_Name"        character varying(120) NOT NULL,
    "Description"      text,
    "Sql_Text"         text NOT NULL,
    "Params_JSON"      jsonb NOT NULL DEFAULT '{}'::jsonb,
    "Param_Defs_JSON"  jsonb NOT NULL DEFAULT '[]'::jsonb,
    "Template_ID"      character varying(40),            -- no FK: a deleted template leaves its steps working
    "Template_Version" integer,
    "Step_Kind"        character varying(10) NOT NULL DEFAULT 'sql',
    "Output_Schema"    character varying(63) NOT NULL,
    "Output_Table"     character varying(63) NOT NULL,
    "Output_Mode"      character varying(5)  NOT NULL DEFAULT 'table',
    "Unique_Key"       character varying(500),
    "Is_Active"        boolean NOT NULL DEFAULT true,
    "Version_No"       integer NOT NULL DEFAULT 1,
    "Last_Run_JSON"    jsonb,
    "Created_At"       timestamp with time zone NOT NULL DEFAULT now(),
    "Updated_At"       timestamp with time zone NOT NULL DEFAULT now(),
    "Created_By"       character varying(64),
    "Updated_By"       character varying(64),
    CONSTRAINT "Transform_Step_pkey" PRIMARY KEY ("Step_ID"),
    CONSTRAINT "FK_Transform_Step_Pipeline" FOREIGN KEY ("Pipeline_ID")
        REFERENCES "EVA_CONFIG"."Extraction_Pipeline" ("Pipeline_ID") ON UPDATE RESTRICT ON DELETE CASCADE,
    CONSTRAINT "UQ_Transform_Step_Output" UNIQUE ("Output_Schema", "Output_Table"),
    CONSTRAINT "CK_Transform_Step_Kind" CHECK ("Step_Kind" IN ('template', 'sql')),
    CONSTRAINT "CK_Transform_Step_Mode" CHECK ("Output_Mode" IN ('table', 'view')),
    CONSTRAINT "CK_Transform_Step_Output_Name" CHECK ("Output_Schema" ~ '^[a-z_][a-z0-9_]{0,62}$'
                                                    AND "Output_Table" ~ '^[a-z_][a-z0-9_]{0,62}$')
);
CREATE INDEX IF NOT EXISTS "IX_Transform_Step_Pipeline" ON "EVA_CONFIG"."Transform_Step" ("Pipeline_ID", "Step_Order");

CREATE TABLE IF NOT EXISTS "EVA_CONFIG"."Transform_Step_Version" (
    "Step_ID"          character varying(40) NOT NULL,
    "Version_No"       integer NOT NULL,
    "Sql_Text"         text NOT NULL,
    "Params_JSON"      jsonb,
    "Output_JSON"      jsonb,
    "Saved_At"         timestamp with time zone NOT NULL DEFAULT now(),
    "Saved_By"         character varying(64),
    CONSTRAINT "Transform_Step_Version_pkey" PRIMARY KEY ("Step_ID", "Version_No"),
    CONSTRAINT "FK_Transform_Step_Version_Step" FOREIGN KEY ("Step_ID")
        REFERENCES "EVA_CONFIG"."Transform_Step" ("Step_ID") ON UPDATE RESTRICT ON DELETE CASCADE
);

-- -----------------------------------------------------------------------------
-- 9. Updated_At triggers
-- -----------------------------------------------------------------------------
DO $touch$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['Extraction_Client', 'Extraction_Connection', 'Extraction_Pipeline', 'Portal_User', 'Transform_Template', 'Transform_Step']
    LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS %I ON "EVA_CONFIG".%I', 'TRG_' || t || '_Touch', t);
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE ON "EVA_CONFIG".%I FOR EACH ROW '
                       'EXECUTE FUNCTION "EVA_CONFIG".trg_portal_touch_updated_at()', 'TRG_' || t || '_Touch', t);
    END LOOP;
END
$touch$;

-- -----------------------------------------------------------------------------
-- 10. Views used by the portal API
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW "EVA_CONFIG"."vw_Extraction_Pipeline_Last_Run" AS
SELECT DISTINCT ON (r."Pipeline_ID")
       r."Pipeline_ID", r."Run_ID", r."Status", r."Trigger_Type", r."Started_At", r."Finished_At",
       r."Duration_Ms", r."Rows_Loaded", r."Simulated"
FROM "EVA_CONFIG"."Extraction_Run" r
ORDER BY r."Pipeline_ID", r."Started_At" DESC;

CREATE OR REPLACE VIEW "EVA_CONFIG"."vw_Extraction_Dashboard" AS
SELECT
    (SELECT count(*) FROM "EVA_CONFIG"."Extraction_Client")                                        AS clients,
    (SELECT count(*) FROM "EVA_CONFIG"."Extraction_Connection" WHERE "Conn_Kind" = 'SAP')          AS sap_connections,
    (SELECT count(*) FROM "EVA_CONFIG"."Extraction_Connection" WHERE "Conn_Kind" = 'POSTGRES')     AS pg_connections,
    (SELECT count(*) FROM "EVA_CONFIG"."Extraction_Pipeline" WHERE "Status" = 'active')            AS active_pipelines,
    (SELECT count(*) FROM "EVA_CONFIG"."Extraction_Pipeline" WHERE "Status" = 'draft')             AS draft_pipelines,
    (SELECT count(*) FROM "EVA_CONFIG"."Extraction_Pipeline_Table")                                AS configured_tables,
    count(*) FILTER (WHERE r."Status" = 'succeeded')                                               AS runs_succeeded_30d,
    count(*) FILTER (WHERE r."Status" = 'failed')                                                  AS runs_failed_30d,
    count(*) FILTER (WHERE r."Status" IN ('queued', 'running'))                                    AS runs_active_30d
FROM "EVA_CONFIG"."Extraction_Run" r
WHERE r."Started_At" >= now() - interval '30 days';

-- -----------------------------------------------------------------------------
-- 11. Log retention helper (call from a scheduled job; default keeps 90 days)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION "EVA_CONFIG".fn_purge_extraction_logs(p_keep_days integer DEFAULT 90)
RETURNS bigint LANGUAGE plpgsql AS $fn$
DECLARE
    n bigint;
BEGIN
    IF p_keep_days < 7 THEN
        RAISE EXCEPTION 'Keep at least 7 days of run logs (got %).', p_keep_days;
    END IF;
    DELETE FROM "EVA_CONFIG"."Extraction_Run_Log" WHERE "Logged_At" < now() - make_interval(days => p_keep_days);
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$fn$;

-- -----------------------------------------------------------------------------
-- 12. Grants — application role only, mirroring 01_migration_report_master.sql
-- -----------------------------------------------------------------------------
DO $grants$
DECLARE
    t text;
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ebizframe_eva') THEN
        FOREACH t IN ARRAY ARRAY['Extraction_Client', 'Extraction_Connection', 'Extraction_Pipeline',
                                 'Extraction_Pipeline_Table', 'Extraction_Pipeline_Version', 'Extraction_Run',
                                 'Extraction_Run_Table', 'Extraction_Run_Batch', 'Extraction_Run_Log',
                                 'Extraction_Watermark', 'Extraction_Metadata_Cache']
        LOOP
            EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON "EVA_CONFIG".%I TO ebizframe_eva', t);
        END LOOP;
        GRANT USAGE ON SEQUENCE "EVA_CONFIG"."Extraction_Run_Log_Log_ID_seq" TO ebizframe_eva;
        GRANT SELECT ON "EVA_CONFIG"."vw_Extraction_Pipeline_Last_Run", "EVA_CONFIG"."vw_Extraction_Dashboard" TO ebizframe_eva;
        GRANT EXECUTE ON FUNCTION "EVA_CONFIG".fn_purge_extraction_logs(integer) TO ebizframe_eva;
    ELSE
        RAISE NOTICE 'Role ebizframe_eva not found: grant access to the portal API role manually.';
    END IF;
END
$grants$;

COMMIT;
