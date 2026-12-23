# How a portal pipeline is stored in EVA_CONFIG

This builds on the report-level model in `Claude outputs/01_migration_report_master.sql` and `02_coois_configuration.sql`, which has been tested against the 2026-11-24 dump. Only the backend writes these tables. The frontend never sees table or column names from EVA_CONFIG.

## Existing objects (no change)

| Portal concept | EVA_CONFIG object | Notes |
|---|---|---|
| Client | `Customer_Master` | Matched by `Customer_ID`. The portal client code is stored with it, or mapped through a lookup table. |
| Functional module | `Module_Master` | Production & Maintenance is created by script 02 if it is missing. |
| Report / T-code | `Extraction_Report_Master` | One row per `(Source_System, Report_Code)`: `Staging_Prefix`, `Load_Procedure`, report-level `Config_JSON`. Shared by all clients. |
| Table in a pipeline | `Customer_Table_Master` | `Table_Name` = target staging table (`stg_sap_coois_aufk`). The SAP table goes in `Config_JSON.source_table`. |
| Selected columns | `Customer_Table_Column_Mapping` | One row per selected column, `Column_Ordering` = DD03L order. |
| Table config | `Customer_Table_Base_Query` | `Query_Type = 'SAP_RFC_CONFIG'`, `Query = NULL`, `Config_JSON` (below). |
| Pipeline ↔ tables | `Customer_Table_Conn_Qry_Mapping` | `Report_ID` set. `ServerConn_id` / `ClientConn_id` stay NULL, so EVA's SQL agents never pick these rows up. |

## Per-table `Config_JSON` (Customer_Table_Base_Query)

This mirrors `TableConfig`. Key names are chosen so that `fn_config_json_is_safe()` accepts them: there are no `sql`, `query`, `password` or `token` keys.

```json
{
  "config_version": 2,
  "source_table": "AUFK",
  "extraction_order": 1,
  "primary_keys": ["AUFNR"],
  "depends_on": [],
  "key_out": {"AUFNR": "AUFNR_SET", "OBJNR": "OBJNR_SET"},
  "filters": [
    {"field": "WERKS", "op": "IN", "value_source": "param", "param": "units"},
    {"field": "LOEKZ", "op": "EQ", "value_source": "literal", "value": ""}
  ],
  "load": {
    "type": "incremental",
    "full_mode": "truncate_reload",
    "watermark": {"column": "ERDAT", "type": "date", "condition": "GE", "lookback_days": 7, "initial_date": "2025-01-01"},
    "write_strategy": "upsert",
    "merge_keys": ["AUFNR"],
    "delete_handling": "ignore",
    "frequency": "pipeline"
  },
  "run_parameters": {"unit_type": "plant", "units": ["1102"], "date_from": "20261001", "date_to": "20261031", "language": "E", "period_split": "fortnight"}
}
```

`run_parameters` is held on the anchor table only, as in script 02. `depends_on` and `key_out` are derived from the portal's `dependsOn`: the parent gets a `key_out` entry `{parentField: "<PARENTFIELD>_SET"}`, and the child gets a `key_set` filter on `childField`.

## New objects the portal needs (proposed — confirm before creating)

| Object | Purpose |
|---|---|
| `Extraction_Pipeline` | One row per portal pipeline: `Pipeline_ID`, `Customer_id`, `Report_ID`, `Source_Conn_Ref`, `Target_Conn_Ref`, `Target_Schema`, `Table_Name_Pattern`, `Status` (draft/active/disabled), `Version`, `Schedule_JSON`, audit columns. Replaces the per-anchor `run_parameters` once it exists. |
| `Extraction_Pipeline_Version` | Immutable JSON snapshot per saved version, so every run can point to the exact config it used. |
| `Extraction_Connection` | Non-secret connection fields (host, sysnr, client, router, user, schema …) plus `Secret_Ref`. **No passwords.** |
| `Extraction_Run_Log` / `Extraction_Run_Table_Log` | Run and per-table status, rows, duration, error code, message and hint. Replaces `orchestrator_progress*.json`. |
| `Extraction_Watermark` | `(Pipeline_ID, SAP_Table)` → last watermark value plus the run that set it. Needed before incremental loads can be enabled. |

## Open points

1. **More than one pipeline per customer × report.** The partial unique index `(Customer_id, Report_ID, Table_id)` allows exactly one pipeline per report per customer. ECC and HANA pipelines for the same T-code need different `Report_ID`s (`Source_System` ECC vs HANA), or `Extraction_Pipeline` must take over.
2. **Load procedure.** `prc_load_sap_coois_operations_v2` vs `prc_load_sap_production_order_coois` is still to be confirmed (see the README of Claude outputs).
3. **Typed staging for upsert.** Staging is all-TEXT with no constraints. Upsert needs a unique index on the merge keys of every incremental staging table.
