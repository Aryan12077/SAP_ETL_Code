# EVA_CONFIG: report-level SAP extraction, starting with COOIS

Checked against `EVA_CONFIG_241126.sql` (pg_dump of 2026-11-24). Every script was run against that dump on a local PostgreSQL 16 instance:
migration ×2 → configuration ×2 → validation (44 PASS, 2 INFO) → rollback ×2. After rollback, the data checksums matched the original dump exactly.

## Run order

| # | File | What it does |
|---|------|--------------|
| 1 | `01_migration_report_master.sql` | DDL only. Adds `Extraction_Report_Master`, `Report_ID` and `Config_JSON`, plus the FK, indexes and a JSON safety check. Idempotent. |
| 2 | `02_coois_configuration.sql` | Fill in section 0 first (customer name, procedure name). Registers COOIS: 8 tables, 53 columns. Idempotent. |
| 3 | `03_validation.sql` | Read-only. Returns one PASS / FAIL / WARN / INFO row per check. |
| 4 | `04_rollback.sql` | Part A removes the COOIS data. Part B removes the schema changes and refuses to run while any report is still registered. Part C (optional) removes the module. |

## Schema changes

| Object | Change | Effect on existing rows |
|---|---|---|
| `Extraction_Report_Master` (new) | One row per report / T-code: code, name, `Module_id`, staging prefix, load procedure, report-level `Config_JSON` | none |
| `Customer_Table_Conn_Qry_Mapping."Report_ID"` | Nullable INT, FK → report, partial unique index (`Customer_id`, `Report_ID`, `Table_id`) | stays NULL |
| `Customer_Table_Base_Query."Config_JSON"` | Nullable JSONB plus a CHECK using `fn_config_json_is_safe()` | stays NULL |
| `fn_config_json_is_safe(jsonb)` (new) | Rejects keys such as sql, query, script, password, secret_id or token at any depth | n/a |

No existing view, function, procedure or grant is changed.

## Relationship diagram

```mermaid
erDiagram
    Module_Master ||--o{ Extraction_Report_Master : "Module_id (validated, no FK: Module_Master has no PK)"
    Module_Master ||--o{ Customer_Table_Master : "Module_id"
    Extraction_Report_Master ||--o{ Customer_Table_Conn_Qry_Mapping : "Report_ID (FK, new)"
    Customer_Master ||--o{ Customer_Table_Master : "Customer_id"
    Customer_Master ||--o{ Customer_Table_Conn_Qry_Mapping : "Customer_id"
    Customer_Table_Master ||--o{ Customer_Table_Column_Mapping : "Table_id = Table_ID"
    Customer_Table_Master ||--o{ Customer_Table_Conn_Qry_Mapping : "Table_id"
    Customer_Table_Base_Query ||--|| Customer_Table_Conn_Qry_Mapping : "Query_id (Config_JSON, new)"
    Vault_Master |o--o{ Customer_Table_Conn_Qry_Mapping : "ServerConn_id / ClientConn_id (NULL for COOIS)"
```

COOIS key chain, as stored in `Config_JSON` (`key_out` → `depends_on`):

```
AUFK (anchor, order 1) ─AUFNR─► AFKO (2), AFPO (3) ─MATNR─► MAKT (4)
     ├─OBJNR─► JEST (5) ─STAT─► TJ02T (6)
     ├─PRCTR─► CEPCT (7)
     └─AUART─► T003P (8)
```

## Facts checked in the dump

- `Module_Master` holds only 1 Master, 2 Sales, 3 Purchase, 4 Inventory and 5 Finance. **There is no Production & Maintenance module.** Its sequence is already at 6, so a module 6 was created and later deleted. Script 02 reuses the module if it finds it by name and creates it otherwise (in the test it became Module_id 7).
- `Customer_Master` has **no Picfare customer**, and `Vault_Master` / `Customer_Coninfo_Master` have no Picfare or SAP entries.
- `Module_Master` and `Vault_Master` have no primary key. The only foreign keys in the schema are on dashboard and menu tables, so integrity between the config tables is not enforced today.
- `client_agent_queue` and `server_agent_queue` INNER JOIN `Vault_Master` on `ClientConn_id` / `ServerConn_id`, and `get_client_agent_queue()` returns every row for a customer × module. So if a COOIS mapping had connection IDs, the EVA SQL agents would pick it up. With NULL IDs, COOIS stays out of both queues (check L06; the view checksums were unchanged in the test).
- `mapping_resolved` LEFT JOINs connections, so COOIS rows show up there and sort as incomplete. `table_col_mapping_vw` gains 53 + 8 rows (one synthetic `Call_Id` row per table). Both are read-only side effects.
- Pre-existing data issues, unrelated to COOIS: 17 mappings point to a missing table or another customer's table (Mapping_id 312–334), and there are 10 duplicate customer × table pairs.

## Assumptions and open points

1. **Spec source.** The attached `COOIS_Production_Orders.py` (HANA, 87,753 bytes) has only 7 tables and 49 columns: no AUTYP and no T003P. The 8-table, 53-column definition comes from `HANA/(5) PRODUCTION & MAINTENANCE/COOIS_Production_Orders_New.py` (v1.1.0). The ECC v1.1 script has the same 53 columns but orders T003P as AUART, SPRAS, TXT; HANA has SPRAS, AUART, TXT. HANA order is used here.
2. **Customer.** You give the name in section 0. The script never creates a customer, and it stops unless exactly one active match exists.
3. **Connections.** `ServerConn_id` and `ClientConn_id` stay NULL, because the extractor uses `connections.py` profiles. The connection profile name (`HANA`) is stored in the anchor's `Config_JSON`. No credentials are stored anywhere.
4. **Load procedure.** `prc_load_sap_coois_operations_v2` is what `COOIS_Orchestrator.py` actually calls. The orchestrator's own docstring names `prc_load_sap_production_order_coois`. Confirm which one is correct. It is stored once, on the report, and `Customer_Table_Master."Procedure"` is NULL for the 8 tables.
5. **Table naming.** `Table_Name` is the staging table (`stg_sap_coois_aufk`, …) rather than `AUFK`. That way IW39 can later register its own AUFK as `stg_sap_iw39_aufk` without a name clash. The SAP table name is kept in `Config_JSON.source_table`.
6. **Date defaults.** `20261001`–`20261031` is the script's validation window. `DATE_FROM` and `DATE_TO` override it at run time.
7. **Earlier design.** The earlier design in this project (separate `SAP_Job_*` tables, no rows in `Conn_Qry_Mapping`) is replaced by this one, as requested.

## Adding the next report (IW29, IW38, IW39, MCP1)

Copy `02_coois_configuration.sql`, change the report code, staging prefix and the two spec tables, and change `params` in `03_validation.sql`. No DDL is needed.
