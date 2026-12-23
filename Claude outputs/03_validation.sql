/* =============================================================================
   03_validation.sql
   Validate the report-level extraction model and the COOIS configuration
   -----------------------------------------------------------------------------
   Read-only. Returns one result set:
       check_id | area | check_name | status (PASS/FAIL/WARN/INFO) | detail
   FAIL = must fix before running the extractor.
   WARN = works, but needs a decision.
   INFO = pre-existing EVA_CONFIG data issues unrelated to COOIS.
   Run after 01 and 02. Change the report code in the "params" CTE to reuse
   these checks for a future report (IW29, IW38, IW39, MCP1 ...).
   ============================================================================= */

WITH
params AS (
    SELECT 'COOIS'::text AS report_code,
           'SAP'::text   AS source_system,
           8             AS expected_tables,
           53            AS expected_columns
),

-- expected spec (COOIS v1.1) — table -> column count
expected AS (
    SELECT * FROM (VALUES
        ('AUFK',1,10), ('AFKO',2,11), ('AFPO',3,12), ('MAKT',4,3),
        ('JEST',5,3),  ('TJ02T',6,4), ('CEPCT',7,7), ('T003P',8,3)
    ) AS e(sap_table, extraction_order, column_count)
),

rpt AS (
    SELECT r.*
      FROM "EVA_CONFIG"."Extraction_Report_Master" r, params p
     WHERE r."Report_Code" = p.report_code
       AND r."Source_System" = p.source_system
),

-- every mapping of the report, resolved
rm AS (
    SELECT m."Mapping_id", m."Customer_id", m."Table_id", m."Query_id",
           m."ServerConn_id", m."ClientConn_id",
           tm."Customer_id"  AS table_customer_id,
           tm."Table_Name", tm."Module_id" AS table_module_id, tm."Procedure",
           q."Query_id"      AS q_exists, q."Query", q."Query_Type",
           q."Active_Flag"   AS query_active, q."Config_JSON" AS cfg,
           q."Config_JSON"->>'source_table'             AS sap_table,
           (q."Config_JSON"->>'extraction_order')::int  AS extraction_order
      FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m
      JOIN rpt r ON r."Report_ID" = m."Report_ID"
      LEFT JOIN "EVA_CONFIG"."Customer_Table_Master"     tm ON tm."Table_id" = m."Table_id"
      LEFT JOIN "EVA_CONFIG"."Customer_Table_Base_Query" q  ON q."Query_id"  = m."Query_id"
),

customers AS (SELECT DISTINCT "Customer_id" FROM rm),

cols AS (
    SELECT rm."Customer_id", rm.sap_table, rm."Table_id",
           c."Column_Name", c."Column_Ordering", c."JSON_Key"
      FROM rm
      JOIN "EVA_CONFIG"."Customer_Table_Column_Mapping" c ON c."Table_ID" = rm."Table_id"
),

-- filters flattened
flt AS (
    SELECT rm."Customer_id", rm.sap_table, f.value AS f
      FROM rm, jsonb_array_elements(COALESCE(rm.cfg->'filters', '[]'::jsonb)) f
),

checks AS (

-- ============================ 1. SCHEMA =====================================
SELECT 'S01' id, 'schema' area, 'Extraction_Report_Master exists' name,
       CASE WHEN to_regclass('"EVA_CONFIG"."Extraction_Report_Master"') IS NOT NULL
            THEN 'PASS' ELSE 'FAIL' END status, NULL::text detail
UNION ALL
SELECT 'S02','schema','Conn_Qry_Mapping.Report_ID column exists',
       CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns
                         WHERE table_schema='EVA_CONFIG' AND table_name='Customer_Table_Conn_Qry_Mapping'
                           AND column_name='Report_ID') THEN 'PASS' ELSE 'FAIL' END, NULL
UNION ALL
SELECT 'S03','schema','Base_Query.Config_JSON is JSONB',
       CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns
                         WHERE table_schema='EVA_CONFIG' AND table_name='Customer_Table_Base_Query'
                           AND column_name='Config_JSON' AND data_type='jsonb') THEN 'PASS' ELSE 'FAIL' END, NULL
UNION ALL
SELECT 'S04','schema','FK / unique index / safety CHECK present',
       CASE WHEN EXISTS (SELECT 1 FROM pg_constraint WHERE conname='FK_Conn_Qry_Mapping_Report')
             AND EXISTS (SELECT 1 FROM pg_indexes WHERE schemaname='EVA_CONFIG'
                                                    AND indexname='UX_Conn_Qry_Mapping_Cust_Report_Table')
             AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname='CK_Base_Query_Config_JSON_Safe' AND convalidated)
            THEN 'PASS' ELSE 'FAIL' END, NULL

-- ============================ 2. REPORT =====================================
UNION ALL
SELECT 'R01','report','Report registered and active',
       CASE WHEN EXISTS (SELECT 1 FROM rpt WHERE "Active_Flag") THEN 'PASS' ELSE 'FAIL' END,
       (SELECT string_agg(format('Report_ID=%s', "Report_ID"), ', ') FROM rpt)
UNION ALL
SELECT 'R02','report','Report module exists in Module_Master',
       CASE WHEN EXISTS (SELECT 1 FROM rpt r JOIN "EVA_CONFIG"."Module_Master" mm
                           ON mm."Module_id" = r."Module_id") THEN 'PASS' ELSE 'FAIL' END,
       (SELECT string_agg(format('Module_id=%s "%s"', mm."Module_id", mm."Module_Name"), ', ')
          FROM rpt r LEFT JOIN "EVA_CONFIG"."Module_Master" mm ON mm."Module_id" = r."Module_id")
UNION ALL
SELECT 'R03','report','Module_Master Module_id unique (no PK on that table)',
       CASE WHEN EXISTS (SELECT 1 FROM "EVA_CONFIG"."Module_Master"
                          GROUP BY "Module_id" HAVING count(*) > 1) THEN 'FAIL' ELSE 'PASS' END, NULL
UNION ALL
SELECT 'R04','report','Only one Production & Maintenance module',
       CASE WHEN (SELECT count(*) FROM "EVA_CONFIG"."Module_Master"
                   WHERE "Module_Name" ~* '^\s*production\s*(&|and)\s*maintenance\s*$') = 1
            THEN 'PASS' ELSE 'FAIL' END,
       (SELECT string_agg(format('%s:%s', "Module_id", "Module_Name"), ', ')
          FROM "EVA_CONFIG"."Module_Master"
         WHERE "Module_Name" ~* 'production|maintenance')
UNION ALL
SELECT 'R05','report','Load_Procedure set',
       CASE WHEN EXISTS (SELECT 1 FROM rpt WHERE "Load_Procedure" IS NOT NULL) THEN 'PASS' ELSE 'WARN' END,
       (SELECT max("Load_Procedure") FROM rpt) || ' — confirm it exists in the staging database'
UNION ALL
SELECT 'R06','report','At least one customer configured',
       CASE WHEN EXISTS (SELECT 1 FROM customers) THEN 'PASS' ELSE 'FAIL' END,
       (SELECT string_agg("Customer_id"::text, ', ') FROM customers)

-- ============================ 3. RELATIONSHIPS ==============================
UNION ALL
SELECT 'L01','relationships','Mapping customer exists and is active',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Mapping %s -> Customer %s', rm."Mapping_id", rm."Customer_id"), '; ')
  FROM rm LEFT JOIN "EVA_CONFIG"."Customer_Master" cm ON cm."Customer_ID" = rm."Customer_id"
 WHERE cm."Customer_ID" IS NULL OR cm."Active_Flag" IS NOT TRUE
UNION ALL
SELECT 'L02','relationships','Mapping -> Customer_Table_Master (same customer)',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Mapping %s Table %s', "Mapping_id", "Table_id"), '; ')
  FROM rm WHERE table_customer_id IS DISTINCT FROM "Customer_id"
UNION ALL
SELECT 'L03','relationships','Mapping -> Base_Query exists',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Mapping %s Query %s', "Mapping_id", "Query_id"), '; ')
  FROM rm WHERE q_exists IS NULL
UNION ALL
SELECT 'L04','relationships','Table module = report module',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('%s Module_id=%s', "Table_Name", table_module_id), '; ')
  FROM rm, rpt WHERE rm.table_module_id IS DISTINCT FROM rpt."Module_id"
UNION ALL
SELECT 'L05','relationships','Connection ids (if set) exist in Vault_Master',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Mapping %s', rm."Mapping_id"), '; ')
  FROM rm
 WHERE (rm."ServerConn_id" IS NOT NULL AND NOT EXISTS
          (SELECT 1 FROM "EVA_CONFIG"."Vault_Master" v WHERE v."VAULT_ID" = rm."ServerConn_id"))
    OR (rm."ClientConn_id" IS NOT NULL AND NOT EXISTS
          (SELECT 1 FROM "EVA_CONFIG"."Vault_Master" v WHERE v."VAULT_ID" = rm."ClientConn_id"))
UNION ALL
SELECT 'L06','relationships','Report rows hidden from EVA SQL-agent queues',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'WARN' END,
       string_agg(DISTINCT format('Mapping %s in %s', x."Mapping_id", x.q), '; ')
  FROM (SELECT "Mapping_id", 'client_agent_queue' q FROM "EVA_CONFIG".client_agent_queue
        UNION ALL
        SELECT "Mapping_id", 'server_agent_queue'   FROM "EVA_CONFIG".server_agent_queue) x
  JOIN rm ON rm."Mapping_id" = x."Mapping_id"

-- ============================ 4. COMPLETENESS ===============================
UNION ALL
SELECT 'C01','completeness','Mappings per customer = ' || (SELECT expected_tables FROM params),
       CASE WHEN bool_and(n = (SELECT expected_tables FROM params)) THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s: %s', "Customer_id", n), '; ')
  FROM (SELECT "Customer_id", count(*) n FROM rm GROUP BY 1) s
UNION ALL
SELECT 'C02','completeness','Missing SAP tables per customer',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s missing %s', c."Customer_id", e.sap_table), '; ')
  FROM customers c CROSS JOIN expected e
 WHERE NOT EXISTS (SELECT 1 FROM rm WHERE rm."Customer_id" = c."Customer_id" AND rm.sap_table = e.sap_table)
UNION ALL
SELECT 'C03','completeness','Unexpected SAP tables in report',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s: %s', "Customer_id", COALESCE(sap_table, '<no source_table>')), '; ')
  FROM rm WHERE sap_table IS NULL OR sap_table NOT IN (SELECT sap_table FROM expected)
UNION ALL
SELECT 'C04','completeness','Column count per table matches spec',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s %s: %s/%s', s."Customer_id", s.sap_table, s.n, e.column_count), '; ')
  FROM (SELECT rm."Customer_id", rm.sap_table, count(c."Column_Name") n
          FROM rm LEFT JOIN cols c ON c."Table_id" = rm."Table_id"
         GROUP BY 1, 2) s
  JOIN expected e USING (sap_table)
 WHERE s.n <> e.column_count
UNION ALL
SELECT 'C05','completeness','Total columns per customer = ' || (SELECT expected_columns FROM params),
       CASE WHEN bool_and(n = (SELECT expected_columns FROM params)) THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s: %s', "Customer_id", n), '; ')
  FROM (SELECT "Customer_id", count(*) n FROM cols GROUP BY 1) s
UNION ALL
SELECT 'C06','completeness','Column_Ordering contiguous from 1',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Table_id %s', "Table_id"), '; ')
  FROM (SELECT "Table_id", min("Column_Ordering") mn, max("Column_Ordering") mx, count(*) n
          FROM cols GROUP BY 1) s
 WHERE mn <> 1 OR mx <> n
UNION ALL
SELECT 'C07','completeness','JSON_Key populated (= lower-case staging column)',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('%s.%s', sap_table, "Column_Name"), '; ')
  FROM cols WHERE "JSON_Key" IS DISTINCT FROM lower("Column_Name")
UNION ALL
SELECT 'C08','completeness','Base query is config-only (Query NULL, type SAP_RFC_CONFIG, active)',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Query_id %s', "Query_id"), '; ')
  FROM rm WHERE "Query" IS NOT NULL OR "Query_Type" IS DISTINCT FROM 'SAP_RFC_CONFIG' OR query_active IS NOT TRUE
UNION ALL
SELECT 'C09','completeness','Config_JSON has all required keys',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('%s missing %s', COALESCE(sap_table, 'Query '||"Query_id"), k), '; ')
  FROM rm CROSS JOIN unnest(ARRAY['config_version','report_code','source_table','extraction_order',
                                  'is_anchor','staging_table','primary_keys','key_out',
                                  'depends_on','filters']) k
 WHERE cfg IS NULL OR NOT cfg ? k
UNION ALL
SELECT 'C10','completeness','Config matches spec (order, report code, staging name)',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s %s', rm."Customer_id", rm.sap_table), '; ')
  FROM rm LEFT JOIN expected e USING (sap_table), params p
 WHERE rm.extraction_order IS DISTINCT FROM e.extraction_order
    OR rm.cfg->>'report_code' IS DISTINCT FROM p.report_code
    OR rm.cfg->>'staging_table' IS DISTINCT FROM rm."Table_Name"
UNION ALL
SELECT 'C11','completeness','Exactly one anchor table per customer (extraction_order 1)',
       CASE WHEN bool_and(a = 1 AND o = 1) THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s anchors=%s', "Customer_id", a), '; ')
  FROM (SELECT "Customer_id",
               count(*) FILTER (WHERE (cfg->>'is_anchor')::boolean) a,
               min(extraction_order) FILTER (WHERE (cfg->>'is_anchor')::boolean) o
          FROM rm GROUP BY 1) s
UNION ALL
SELECT 'C12','completeness','Primary-key columns are mapped columns',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('%s.%s', rm.sap_table, pk), '; ')
  FROM rm, jsonb_array_elements_text(rm.cfg->'primary_keys') pk
 WHERE NOT EXISTS (SELECT 1 FROM cols c WHERE c."Table_id" = rm."Table_id" AND c."Column_Name" = pk)
UNION ALL
SELECT 'C13','completeness','key_out columns are mapped columns',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('%s.%s', rm.sap_table, k), '; ')
  FROM rm, jsonb_object_keys(rm.cfg->'key_out') k
 WHERE NOT EXISTS (SELECT 1 FROM cols c WHERE c."Table_id" = rm."Table_id" AND c."Column_Name" = k)
UNION ALL
SELECT 'C14','completeness','Every consumed key set is produced by an earlier table',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s %s needs %s from %s', d."Customer_id", d.sap_table, d.ks, d.src), '; ')
  FROM (SELECT rm."Customer_id", rm.sap_table, rm.extraction_order,
               dep->>'table' src, dep->>'key_set' ks
          FROM rm, jsonb_array_elements(rm.cfg->'depends_on') dep) d
 WHERE NOT EXISTS (
        SELECT 1 FROM rm u, jsonb_each_text(u.cfg->'key_out') ko
         WHERE u."Customer_id" = d."Customer_id"
           AND u.sap_table     = d.src
           AND ko.value        = d.ks
           AND u.extraction_order < d.extraction_order)
UNION ALL
SELECT 'C15','completeness','Key-set filters match depends_on',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('%s filter %s', flt.sap_table, flt.f->>'key_set'), '; ')
  FROM flt JOIN rm ON rm."Customer_id" = flt."Customer_id" AND rm.sap_table = flt.sap_table
 WHERE flt.f->>'value_source' = 'key_set'
   AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(rm.cfg->'depends_on') d
                    WHERE d->>'key_set' = flt.f->>'key_set')
UNION ALL
SELECT 'C16','completeness','Param filters resolvable (anchor run_parameters or report defaults)',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(DISTINCT format('Customer %s param %s', flt."Customer_id", flt.f->>'param'), '; ')
  FROM flt
 WHERE flt.f->>'value_source' = 'param'
   AND NOT EXISTS (SELECT 1 FROM rm a
                    WHERE a."Customer_id" = flt."Customer_id"
                      AND (a.cfg->>'is_anchor')::boolean
                      AND a.cfg->'run_parameters' ? (flt.f->>'param'))
   AND NOT EXISTS (SELECT 1 FROM rpt WHERE rpt."Config_JSON"->'default_parameters' ? (flt.f->>'param'))
UNION ALL
SELECT 'C17','completeness','Anchor run_parameters: plants not empty',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s', "Customer_id"), '; ')
  FROM rm
 WHERE (cfg->>'is_anchor')::boolean
   AND jsonb_array_length(COALESCE(cfg->'run_parameters'->'plants', '[]')) = 0

-- ============================ 5. SAFETY =====================================
UNION ALL
SELECT 'X01','safety','Config_JSON free of credential/code keys',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Query_id %s', "Query_id"), '; ')
  FROM rm WHERE NOT "EVA_CONFIG".fn_config_json_is_safe(cfg)
UNION ALL
SELECT 'X02','safety','Filter operators / value sources from allowed lists',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('%s %s', sap_table, f::text), '; ')
  FROM flt
 WHERE f->>'op' NOT IN ('EQ','NE','IN','GE','LE','GT','LT')
    OR f->>'value_source' NOT IN ('literal','param','key_set')
UNION ALL
SELECT 'X03','safety','Field / table names are SAP identifiers',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(v, '; ')
  FROM (SELECT f->>'field' v FROM flt
        UNION ALL SELECT sap_table FROM rm
        UNION ALL SELECT "Column_Name" FROM cols) s
 WHERE v IS NULL OR v !~ '^[A-Z0-9_/]{1,30}$'
UNION ALL
SELECT 'X04','safety','No quotes / semicolons in filter or run-parameter values',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(v, '; ')
  FROM (SELECT f->>'value' v FROM flt WHERE f ? 'value'
        UNION ALL
        SELECT jsonb_path_query(rm.cfg->'run_parameters',
                                 'strict $.** ? (@.type() == "string")') #>> '{}'
          FROM rm WHERE rm.cfg ? 'run_parameters') s
 WHERE v ~ '[''";\\]'
UNION ALL
SELECT 'X05','safety','Report Config_JSON free of credential/code keys',
       CASE WHEN bool_and("EVA_CONFIG".fn_config_json_is_safe("Config_JSON")) THEN 'PASS' ELSE 'FAIL' END, NULL
  FROM rpt

-- ============================ 6. DUPLICATES =================================
UNION ALL
SELECT 'D01','duplicates','Report code unique',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END, string_agg("Report_Code", ', ')
  FROM (SELECT "Source_System", "Report_Code" FROM "EVA_CONFIG"."Extraction_Report_Master"
         GROUP BY 1, 2 HAVING count(*) > 1) s
UNION ALL
SELECT 'D02','duplicates','One mapping per customer x report x SAP table',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s %s x%s', "Customer_id", sap_table, n), '; ')
  FROM (SELECT "Customer_id", sap_table, count(*) n FROM rm GROUP BY 1, 2 HAVING count(*) > 1) s
UNION ALL
SELECT 'D03','duplicates','Base query not shared between mappings',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Query_id %s used %s times', "Query_id", n), '; ')
  FROM (SELECT m."Query_id", count(*) n FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m
         WHERE m."Query_id" IN (SELECT "Query_id" FROM rm) GROUP BY 1 HAVING count(*) > 1) s
UNION ALL
SELECT 'D04','duplicates','Staging Table_Name unique per customer',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Customer %s %s x%s', "Customer_id", t, n), '; ')
  FROM (SELECT tm."Customer_id", lower(tm."Table_Name") t, count(*) n
          FROM "EVA_CONFIG"."Customer_Table_Master" tm
         WHERE tm."Customer_id" IN (SELECT "Customer_id" FROM customers)
         GROUP BY 1, 2 HAVING count(*) > 1) s
UNION ALL
SELECT 'D05','duplicates','Column name unique within each table',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END,
       string_agg(format('Table_id %s %s', "Table_id", "Column_Name"), '; ')
  FROM (SELECT "Table_id", "Column_Name" FROM cols GROUP BY 1, 2 HAVING count(*) > 1) s
UNION ALL
SELECT 'D06','duplicates','Orphan COOIS staging tables (no report mapping)',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'WARN' END,
       string_agg(format('Table_id %s %s', tm."Table_id", tm."Table_Name"), '; ')
  FROM "EVA_CONFIG"."Customer_Table_Master" tm
 WHERE tm."Table_Name" LIKE 'stg\_sap\_coois\_%'
   AND NOT EXISTS (SELECT 1 FROM rm WHERE rm."Table_id" = tm."Table_id")

-- ============================ 7. PRE-EXISTING (info only) ===================
UNION ALL
SELECT 'I01','pre-existing','Legacy mappings whose Table_id is missing or owned by another customer',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'INFO' END,
       count(*) || ' rows: ' || string_agg(m."Mapping_id"::text, ',' ORDER BY m."Mapping_id")
  FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping" m
  LEFT JOIN "EVA_CONFIG"."Customer_Table_Master" tm ON tm."Table_id" = m."Table_id"
 WHERE m."Report_ID" IS NULL
   AND (tm."Table_id" IS NULL OR tm."Customer_id" IS DISTINCT FROM m."Customer_id")
UNION ALL
SELECT 'I02','pre-existing','Legacy duplicate customer x table mappings',
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'INFO' END,
       count(*) || ' pairs'
  FROM (SELECT "Customer_id", "Table_id" FROM "EVA_CONFIG"."Customer_Table_Conn_Qry_Mapping"
         WHERE "Report_ID" IS NULL GROUP BY 1, 2 HAVING count(*) > 1) s
)

SELECT id AS check_id, area, name AS check_name, status, detail
  FROM checks
 ORDER BY CASE status WHEN 'FAIL' THEN 1 WHEN 'WARN' THEN 2 WHEN 'INFO' THEN 4 ELSE 3 END, id;
