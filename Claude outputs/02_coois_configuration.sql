/* =============================================================================
   02_coois_configuration.sql
   Register SAP COOIS (Production Order Information System) in EVA_CONFIG
   -----------------------------------------------------------------------------
   Requires   : 01_migration_report_master.sql
   Source spec: HANA/(5) PRODUCTION & MAINTENANCE/COOIS_Production_Orders_New.py
                (v1.1.0 — 8 tables, 53 columns, incl. AUTYP and T003P)
   Idempotent : yes — re-running updates the same rows, never duplicates them
   Client     : plain SQL, works in psql, pgAdmin and DBeaver

   BEFORE RUNNING — edit section 0 (parameters):
     * customer_name   : must match exactly one ACTIVE row in Customer_Master.
                         Picfare is NOT in the 2026-11-24 dump; create the
                         customer through the normal EVA onboarding first.
     * server_conn_id / client_conn_id : leave NULL (see note below).
     * load_procedure  : confirm the procedure name in the staging database.

   What is created (per customer)
     Module_Master                    'Production & Maintenance' only if absent
     Extraction_Report_Master         1 row  (COOIS, global)
     Customer_Table_Master            8 rows (stg_sap_coois_<table>)
     Customer_Table_Column_Mapping    53 rows
     Customer_Table_Base_Query        8 rows (Query_Type 'SAP_RFC_CONFIG',
                                              Query NULL, Config_JSON set)
     Customer_Table_Conn_Qry_Mapping  8 rows (Report_ID = COOIS)

   Connection note
     The COOIS extractor connects through connections.py profiles (SAP RFC
     "HANA" + staging PostgreSQL), not through Vault_Master. No SAP or staging
     Vault entry exists in the dump, so ServerConn_id / ClientConn_id stay
     NULL. Side effect (intended): client_agent_queue / server_agent_queue
     INNER JOIN Vault_Master on those ids, so COOIS rows stay invisible to the
     existing EVA SQL agents and are never executed as SQL against an ERP.
   ============================================================================= */

BEGIN;

SET LOCAL lock_timeout = '10s';

-- -----------------------------------------------------------------------------
-- 0. PARAMETERS — edit here
-- -----------------------------------------------------------------------------
CREATE TEMP TABLE _coois_params ON COMMIT DROP AS
SELECT
    '<<SET_CUSTOMER_NAME>>'::text           AS customer_name,       -- Customer_Master."Customer_Name"
    NULL::integer                           AS server_conn_id,      -- keep NULL (see header)
    NULL::integer                           AS client_conn_id,      -- keep NULL (see header)
    'Production & Maintenance'::text        AS module_name,
    'HANA'::text                            AS connection_profile,  -- connections.py profile name (SAP_SYSTEM)
    ARRAY['1102']::text[]                   AS plants,              -- PLANTS
    ARRAY[]::text[]                         AS order_types,         -- ORDER_TYPES  ([] = all)
    ARRAY['10']::text[]                     AS order_categories,    -- ORDER_CATEGORIES (10 = production order)
    '20261001'::text                        AS date_from_default,   -- DATE_FROM default (env DATE_FROM overrides)
    '20261031'::text                        AS date_to_default,     -- DATE_TO   default (env DATE_TO overrides)
    'E'::text                               AS language,            -- LANGUAGE
    'prc_load_sap_coois_operations_v2'::text AS load_procedure;     -- COOIS_Orchestrator.py PROCEDURE_CALL — CONFIRM

-- -----------------------------------------------------------------------------
-- 1. Table specification (8 tables) — from STAGING_TABLE_DEFS
-- -----------------------------------------------------------------------------
CREATE TEMP TABLE _coois_tables (
    extraction_order integer PRIMARY KEY,
    sap_table        text    NOT NULL UNIQUE,
    description      text    NOT NULL,
    is_anchor        boolean NOT NULL,
    primary_keys     jsonb   NOT NULL,
    key_out          jsonb   NOT NULL,
    depends_on       jsonb   NOT NULL,
    filters          jsonb   NOT NULL
) ON COMMIT DROP;

INSERT INTO _coois_tables VALUES
-- PASS 1 ─ AUFK : Order master (anchor)
(1, 'AUFK', 'Order Master', true,
 '["AUFNR"]',
 '{"AUFNR":"AUFNR_SET","OBJNR":"OBJNR_SET","PRCTR":"PRCTR_SET","AUART":"AUART_SET"}',
 '[]',
 '[{"field":"WERKS","op":"IN","value_source":"param","param":"plants"},
   {"field":"AUART","op":"IN","value_source":"param","param":"order_types","skip_if_empty":true},
   {"field":"AUTYP","op":"IN","value_source":"param","param":"order_categories","skip_if_empty":true},
   {"field":"ERDAT","op":"GE","value_source":"param","param":"date_from","skip_if_empty":true},
   {"field":"ERDAT","op":"LE","value_source":"param","param":"date_to","skip_if_empty":true},
   {"field":"LOEKZ","op":"EQ","value_source":"literal","value":""}]'),
-- PASS 2 ─ AFKO : Order header scheduling data
(2, 'AFKO', 'Order Header Scheduling Data', false,
 '["AUFNR"]',
 '{}',
 '[{"table":"AUFK","key_set":"AUFNR_SET"}]',
 '[{"field":"AUFNR","op":"IN","value_source":"key_set","key_set":"AUFNR_SET","on_empty":"no_match"}]'),
-- PASS 3 ─ AFPO : Order item (material + quantities)
(3, 'AFPO', 'Order Item (Material & Quantities)', false,
 '["AUFNR","POSNR"]',
 '{"MATNR":"MATNR_SET"}',
 '[{"table":"AUFK","key_set":"AUFNR_SET"}]',
 '[{"field":"AUFNR","op":"IN","value_source":"key_set","key_set":"AUFNR_SET","on_empty":"no_match"}]'),
-- PASS 4 ─ MAKT : Material short texts
(4, 'MAKT', 'Material Descriptions', false,
 '["MATNR","SPRAS"]',
 '{}',
 '[{"table":"AFPO","key_set":"MATNR_SET"}]',
 '[{"field":"MATNR","op":"IN","value_source":"key_set","key_set":"MATNR_SET","on_empty":"no_match"},
   {"field":"SPRAS","op":"EQ","value_source":"param","param":"language"}]'),
-- PASS 5 ─ JEST : Object status (active only)
(5, 'JEST', 'Order Status (Active)', false,
 '["OBJNR","STAT"]',
 '{"STAT":"STAT_SET"}',
 '[{"table":"AUFK","key_set":"OBJNR_SET"}]',
 '[{"field":"OBJNR","op":"IN","value_source":"key_set","key_set":"OBJNR_SET","on_empty":"no_match"},
   {"field":"INACT","op":"EQ","value_source":"literal","value":""}]'),
-- PASS 6 ─ TJ02T : System status texts
(6, 'TJ02T', 'System Status Texts', false,
 '["ISTAT","SPRAS"]',
 '{}',
 '[{"table":"JEST","key_set":"STAT_SET"}]',
 '[{"field":"ISTAT","op":"IN","value_source":"key_set","key_set":"STAT_SET","on_empty":"no_match"},
   {"field":"SPRAS","op":"EQ","value_source":"param","param":"language"}]'),
-- PASS 7 ─ CEPCT : Profit centre texts
(7, 'CEPCT', 'Profit Centre Text Table', false,
 '["SPRAS","PRCTR","DATBI","KOKRS"]',
 '{}',
 '[{"table":"AUFK","key_set":"PRCTR_SET"}]',
 '[{"field":"PRCTR","op":"IN","value_source":"key_set","key_set":"PRCTR_SET","on_empty":"no_match","exclude_blank":true},
   {"field":"SPRAS","op":"EQ","value_source":"param","param":"language"}]'),
-- PASS 8 ─ T003P : Order type texts
(8, 'T003P', 'Order Type Texts', false,
 '["SPRAS","AUART"]',
 '{}',
 '[{"table":"AUFK","key_set":"AUART_SET"}]',
 '[{"field":"AUART","op":"IN","value_source":"key_set","key_set":"AUART_SET","on_empty":"no_match"},
   {"field":"SPRAS","op":"EQ","value_source":"param","param":"language"}]');

-- -----------------------------------------------------------------------------
-- 2. Column specification (53 columns) — order = "columns" list in the script
-- -----------------------------------------------------------------------------
CREATE TEMP TABLE _coois_columns (
    sap_table   text    NOT NULL,
    ordering    integer NOT NULL,
    column_name text    NOT NULL,
    PRIMARY KEY (sap_table, ordering),
    UNIQUE (sap_table, column_name)
) ON COMMIT DROP;

INSERT INTO _coois_columns (sap_table, ordering, column_name) VALUES
-- AUFK (10)
('AUFK', 1,'AUFNR'), ('AUFK', 2,'AUART'), ('AUFK', 3,'AUTYP'), ('AUFK', 4,'WERKS'),
('AUFK', 5,'ERDAT'), ('AUFK', 6,'KTEXT'), ('AUFK', 7,'OBJNR'), ('AUFK', 8,'LOEKZ'),
('AUFK', 9,'PRCTR'), ('AUFK',10,'KOSTL'),
-- AFKO (11)
('AFKO', 1,'AUFNR'), ('AFKO', 2,'GSTRP'), ('AFKO', 3,'GLTRP'), ('AFKO', 4,'GSTRS'),
('AFKO', 5,'GLTRS'), ('AFKO', 6,'GSTRI'), ('AFKO', 7,'GLTRI'), ('AFKO', 8,'GAMNG'),
('AFKO', 9,'GMEIN'), ('AFKO',10,'FEVOR'), ('AFKO',11,'PLGRP'),
-- AFPO (12)
('AFPO', 1,'AUFNR'), ('AFPO', 2,'POSNR'), ('AFPO', 3,'MATNR'), ('AFPO', 4,'PSMNG'),
('AFPO', 5,'WEMNG'), ('AFPO', 6,'MEINS'), ('AFPO', 7,'DWERK'), ('AFPO', 8,'LGORT'),
('AFPO', 9,'VERID'), ('AFPO',10,'LTRMP'), ('AFPO',11,'LTRMI'), ('AFPO',12,'ELIKZ'),
-- MAKT (3)
('MAKT', 1,'MATNR'), ('MAKT', 2,'SPRAS'), ('MAKT', 3,'MAKTX'),
-- JEST (3)
('JEST', 1,'OBJNR'), ('JEST', 2,'STAT'),  ('JEST', 3,'INACT'),
-- TJ02T (4)
('TJ02T',1,'ISTAT'), ('TJ02T',2,'SPRAS'), ('TJ02T',3,'TXT04'), ('TJ02T',4,'TXT30'),
-- CEPCT (7)
('CEPCT',1,'SPRAS'), ('CEPCT',2,'PRCTR'), ('CEPCT',3,'DATBI'), ('CEPCT',4,'KOKRS'),
('CEPCT',5,'KTEXT'), ('CEPCT',6,'LTEXT'), ('CEPCT',7,'MCTXT'),
-- T003P (3)
('T003P',1,'SPRAS'), ('T003P',2,'AUART'), ('T003P',3,'TXT');

-- -----------------------------------------------------------------------------
-- 3. Load everything (single PL/pgSQL block, fully idempotent)
-- -----------------------------------------------------------------------------
DO $coois$
DECLARE
    p               _coois_params%ROWTYPE;
    t               record;
    v_customer_id   integer;
    v_module_id     integer;
    v_report_id     integer;
    v_table_id      integer;
    v_query_id      integer;
    v_mapping_id    integer;
    v_staging_name  text;
    v_config        jsonb;
    v_cnt           integer;
BEGIN
    SELECT * INTO p FROM _coois_params;

    ---------------------------------------------------------------- guards
    IF (SELECT count(*) FROM _coois_tables)  <> 8  THEN RAISE EXCEPTION 'Spec error: expected 8 tables';  END IF;
    IF (SELECT count(*) FROM _coois_columns) <> 53 THEN RAISE EXCEPTION 'Spec error: expected 53 columns'; END IF;
    IF EXISTS (SELECT 1 FROM _coois_columns c
               WHERE NOT EXISTS (SELECT 1 FROM _coois_tables x WHERE x.sap_table = c.sap_table)) THEN
        RAISE EXCEPTION 'Spec error: column for unknown table';
    END IF;

    IF p.customer_name IS NULL OR p.customer_name LIKE '<<%' THEN
        RAISE EXCEPTION 'Set _coois_params.customer_name (section 0) before running.';
    END IF;

    ---------------------------------------------------------------- customer (reuse, never create)
    SELECT count(*), min("Customer_ID")
      INTO v_cnt, v_customer_id
      FROM "EVA_CONFIG"."Customer_Master"
     WHERE lower(btrim("Customer_Name")) = lower(btrim(p.customer_name))
       AND "Active_Flag" IS TRUE;

    IF v_cnt = 0 THEN
        RAISE EXCEPTION 'No active Customer_Master row named "%". Onboard the customer in EVA first.', p.customer_name;
    ELSIF v_cnt > 1 THEN
        RAISE EXCEPTION '% active Customer_Master rows named "%" — resolve the duplicate first.', v_cnt, p.customer_name;
    END IF;

    ---------------------------------------------------------------- connections (optional reuse)
    IF p.server_conn_id IS NOT NULL AND NOT EXISTS
       (SELECT 1 FROM "EVA_CONFIG"."Vault_Master" WHERE "VAULT_ID" = p.server_conn_id) THEN
        RAISE EXCEPTION 'server_conn_id % not found in Vault_Master', p.server_conn_id;
    END IF;
    IF p.client_conn_id IS NOT NULL AND NOT EXISTS
       (SELECT 1 FROM "EVA_CONFIG"."Vault_Master" WHERE "VAULT_ID" = p.client_conn_id) THEN
        RAISE EXCEPTION 'client_conn_id % not found in Vault_Master', p.client_conn_id;
    END IF;
    IF p.server_conn_id IS NOT NULL AND p.client_conn_id IS NOT NULL THEN
        RAISE WARNING 'Both connection ids set: COOIS rows WILL appear in client_agent_queue/server_agent_queue.';
    END IF;

    ---------------------------------------------------------------- module (reuse; create only if absent)
    SELECT count(*), min("Module_id")
      INTO v_cnt, v_module_id
      FROM "EVA_CONFIG"."Module_Master"
     WHERE lower(regexp_replace(btrim("Module_Name"), '\s*(&|\mand\M)\s*', ' & ', 'gi'))
         = lower(p.module_name);

    IF v_cnt > 1 THEN
        RAISE EXCEPTION '% Module_Master rows match "%" — resolve the duplicate first.', v_cnt, p.module_name;
    ELSIF v_cnt = 0 THEN
        INSERT INTO "EVA_CONFIG"."Module_Master" ("Module_Name")
        VALUES (p.module_name)
        RETURNING "Module_id" INTO v_module_id;
        RAISE NOTICE 'Module_Master: created "%" (Module_id %)', p.module_name, v_module_id;
    ELSE
        RAISE NOTICE 'Module_Master: reusing "%" (Module_id %)', p.module_name, v_module_id;
    END IF;

    ---------------------------------------------------------------- report master (global)
    INSERT INTO "EVA_CONFIG"."Extraction_Report_Master" AS r
        ("Report_Code", "Report_Name", "Report_Type", "Source_System", "Module_id",
         "Staging_Prefix", "Load_Procedure", "Config_JSON", "Active_Flag")
    VALUES
        ('COOIS', 'Production Order Information System', 'SAP_TCODE', 'SAP', v_module_id,
         'coois', p.load_procedure,
         jsonb_build_object(
             'config_version',        1,
             'extractor',             'sap_rfc_read_table',
             'rfc_function_priority', jsonb_build_array('BBP_RFC_READ_TABLE', 'RFC_READ_TABLE'),
             'where_syntax_priority', jsonb_build_array('IN', 'OR'),
             'probe',                 'anchor_only',
             'staging', jsonb_build_object(
                 'table_pattern', 'stg_sap_{prefix}_{table}',
                 'column_case',   'lower',
                 'column_type',   'text',
                 'audit_columns', jsonb_build_array('load_ts', 'extraction_id'),
                 'load_mode',     'truncate_insert',
                 'schema_from',   'connection_profile'),
             'tuning', jsonb_build_object(
                 'batch_size', 100000, 'max_batch_size', 100000,
                 'max_buffer_width', 480, 'max_retries', 3,
                 'retry_delay_s', 5, 'commit_every', 100000),
             'default_parameters', jsonb_build_object('language', 'E'),
             'expected_table_count',  8,
             'expected_column_count', 53),
         true)
    ON CONFLICT ("Source_System", "Report_Code") DO UPDATE
       SET "Report_Name"    = EXCLUDED."Report_Name",
           "Report_Type"    = EXCLUDED."Report_Type",
           "Module_id"      = EXCLUDED."Module_id",
           "Staging_Prefix" = EXCLUDED."Staging_Prefix",
           "Load_Procedure" = EXCLUDED."Load_Procedure",
           "Config_JSON"    = EXCLUDED."Config_JSON",
           "Active_Flag"    = true
    RETURNING r."Report_ID" INTO v_report_id;

    ---------------------------------------------------------------- per table
    FOR t IN SELECT * FROM _coois_tables ORDER BY extraction_order LOOP

        v_staging_name := 'stg_sap_coois_' || lower(t.sap_table);

        -- (a) Customer_Table_Master — one row per customer x staging table
        SELECT count(*), min("Table_id")
          INTO v_cnt, v_table_id
          FROM "EVA_CONFIG"."Customer_Table_Master"
         WHERE "Customer_id" = v_customer_id
           AND lower("Table_Name") = v_staging_name;

        IF v_cnt > 1 THEN
            RAISE EXCEPTION 'Customer % has % Customer_Table_Master rows named %', v_customer_id, v_cnt, v_staging_name;
        ELSIF v_cnt = 0 THEN
            INSERT INTO "EVA_CONFIG"."Customer_Table_Master"
                ("Customer_id", "Table_Name", "Module_id", "Procedure")
            VALUES (v_customer_id, v_staging_name, v_module_id, NULL)   -- procedure is report-level
            RETURNING "Table_id" INTO v_table_id;
        ELSE
            UPDATE "EVA_CONFIG"."Customer_Table_Master"
               SET "Module_id" = v_module_id
             WHERE "Table_id" = v_table_id
               AND "Module_id" IS DISTINCT FROM v_module_id;
        END IF;

        -- (b) Customer_Table_Column_Mapping — sync to spec (PK = Table_ID, Column_Ordering)
        INSERT INTO "EVA_CONFIG"."Customer_Table_Column_Mapping"
            ("Table_ID", "Column_Name", "Column_Ordering", "JSON_Key")
        SELECT v_table_id, c.column_name, c.ordering, lower(c.column_name)
          FROM _coois_columns c
         WHERE c.sap_table = t.sap_table
        ON CONFLICT ("Table_ID", "Column_Ordering") DO UPDATE
           SET "Column_Name" = EXCLUDED."Column_Name",
               "JSON_Key"    = EXCLUDED."JSON_Key";

        DELETE FROM "EVA_CONFIG"."Customer_Table_Column_Mapping" m
         WHERE m."Table_ID" = v_table_id
           AND NOT EXISTS (SELECT 1 FROM _coois_columns c
                            WHERE c.sap_table = t.sap_table
                              AND c.ordering  = m."Column_Ordering");

        -- (c) Config_JSON for this table
        v_config := jsonb_build_object(
            'config_version',   1,
            'report_code',      'COOIS',
            'source_system',    'SAP',
            'source_table',     t.sap_table,
            'description',      t.description,
            'extraction_order', t.extraction_order,
            'is_anchor',        t.is_anchor,
            'staging_table',    v_staging_name,
            'primary_keys',     t.primary_keys,
            'key_out',          t.key_out,
            'depends_on',       t.depends_on,
            'filters',          t.filters,
            'columns_from',     'Customer_Table_Column_Mapping');

        IF t.is_anchor THEN
            -- customer-specific selection lives on the anchor table only
            v_config := v_config || jsonb_build_object(
                'connection_profile', p.connection_profile,
                'run_parameters', jsonb_build_object(
                    'plants',           to_jsonb(p.plants),
                    'order_types',      to_jsonb(p.order_types),
                    'order_categories', to_jsonb(p.order_categories),
                    'date_from', jsonb_build_object('source', 'runtime', 'env', 'DATE_FROM',
                                                    'default', p.date_from_default, 'format', 'YYYYMMDD'),
                    'date_to',   jsonb_build_object('source', 'runtime', 'env', 'DATE_TO',
                                                    'default', p.date_to_default,   'format', 'YYYYMMDD'),
                    'language',         p.language));
        END IF;

        -- (d) Base query + mapping (one per customer x report x table)
        SELECT "Mapping_id", "Query_id"
          INTO v_mapping_id, v_query_id
          FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
         WHERE "Customer_id" = v_customer_id
           AND "Report_ID"   = v_report_id
           AND "Table_id"    = v_table_id;

        IF v_mapping_id IS NULL THEN
            INSERT INTO "EVA_CONFIG"."Customer_Table_Base_Query"
                ("Query", "Query_Type", "Active_Flag", "Config_JSON")
            VALUES (NULL, 'SAP_RFC_CONFIG', true, v_config)
            RETURNING "Query_id" INTO v_query_id;

            INSERT INTO "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
                ("Customer_id", "ServerConn_id", "Table_id", "ClientConn_id", "Query_id", "Report_ID")
            VALUES (v_customer_id, p.server_conn_id, v_table_id, p.client_conn_id, v_query_id, v_report_id)
            RETURNING "Mapping_id" INTO v_mapping_id;
        ELSE
            UPDATE "EVA_CONFIG"."Customer_Table_Base_Query"
               SET "Query"       = NULL,
                   "Query_Type"  = 'SAP_RFC_CONFIG',
                   "Active_Flag" = true,
                   "Config_JSON" = v_config
             WHERE "Query_id" = v_query_id;

            UPDATE "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
               SET "ServerConn_id" = p.server_conn_id,
                   "ClientConn_id" = p.client_conn_id
             WHERE "Mapping_id" = v_mapping_id;
        END IF;

        RAISE NOTICE '% % -> Table_id % | Query_id % | Mapping_id %',
            t.extraction_order, t.sap_table, v_table_id, v_query_id, v_mapping_id;

        v_mapping_id := NULL;
        v_query_id   := NULL;
    END LOOP;
END
$coois$;

-- -----------------------------------------------------------------------------
-- 4. Summary (read-only)
-- -----------------------------------------------------------------------------
SELECT r."Report_Code",
       m."Customer_id",
       (q."Config_JSON"->>'extraction_order')::int AS extraction_order,
       q."Config_JSON"->>'source_table'            AS sap_table,
       tm."Table_Name",
       tm."Table_id",
       m."Mapping_id",
       q."Query_id",
       (SELECT count(*) FROM "EVA_CONFIG"."Customer_Table_Column_Mapping" c
         WHERE c."Table_ID" = tm."Table_id")       AS column_count
  FROM "EVA_CONFIG"."Extraction_Report_Master"        r
  JOIN "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m  ON m."Report_ID" = r."Report_ID"
  JOIN "EVA_CONFIG"."Customer_Table_Master"           tm ON tm."Table_id" = m."Table_id"
  JOIN "EVA_CONFIG"."Customer_Table_Base_Query"       q  ON q."Query_id"  = m."Query_id"
 WHERE r."Report_Code" = 'COOIS'
 ORDER BY m."Customer_id", extraction_order;

COMMIT;
