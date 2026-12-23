# Portal database architecture (EVA_CONFIG)

**Status:** designed and tested. Not used yet; the API runs on the JSON store for now.

The portal stores its data in `backend/data/portal_store.json` today. When you move to the database, nothing changes in the frontend, the API routes or the validation rules. You replace one class: `JsonRepository` becomes a `PostgresRepository` over the tables below. Every JSON collection already has a table with the same ids and fields.

| File | Purpose |
|---|---|
| `10_portal_tables.sql` | Creates the portal tables, views, triggers and grants in `"EVA_CONFIG"`. Can be run more than once. |
| `19_portal_tables_rollback.sql` | Removes everything that `10` created. **Destructive.** |
| `import_json_store.py` | Copies `portal_store.json` into the tables. Can be re-run, runs in one transaction, and has `--dry-run`. |

Prerequisite: `Claude outputs/01_migration_report_master.sql`, which provides `fn_config_json_is_safe()` and `Extraction_Report_Master`. Run order: `01` → `10` → `import_json_store.py`.

## Design rules

1. **No secrets in the database.** Connections store a `Secret_Ref` only:
   - `env:SAP_PASSWORD` — a password in the PICFARE `.env`
   - `keyring:<id>` — Windows Credential Manager
   - `vault:<path>` — HashiCorp Vault, later
   
   Two CHECK constraints enforce this: one rejects a plain password in `Secret_Ref`, and `fn_config_json_is_safe()` rejects a `passwd` key inside `Params_JSON`.
2. **No SQL in configuration.** Every JSON column passes `fn_config_json_is_safe()`. Procedure names, schemas and prefixes are checked against identifier regexes. Filters hold values or parameters, never SQL text.
3. **Drafts may be incomplete; active pipelines may not.** `CK_Extraction_Pipeline_Active_Complete` applies the strict rules only when `Status = 'active'`. The API's validation stays the full rule set (`services/validation.py`).
4. **History is immutable.** Each saved version is a frozen snapshot, and an update trigger blocks edits to it. Each run points at the exact `(Pipeline_ID, Version)` it used.
5. **Existing EVA objects are untouched.** The only links to them are foreign keys to `Customer_Master` and `Extraction_Report_Master`.

## Tables

```mermaid
erDiagram
    Customer_Master ||--o{ Extraction_Client : "Customer_ID (optional link)"
    Extraction_Client ||--o{ Extraction_Connection : owns
    Extraction_Client ||--o{ Extraction_Pipeline : owns
    Extraction_Report_Master ||--o{ Extraction_Pipeline : "T-code (Report_ID)"
    Extraction_Connection ||--o{ Extraction_Pipeline : "source SAP / target POSTGRES"
    Extraction_Pipeline ||--|{ Extraction_Pipeline_Table : "tables of current version"
    Extraction_Pipeline ||--|{ Extraction_Pipeline_Version : "immutable snapshots"
    Extraction_Pipeline_Version ||--o{ Extraction_Run : "run used version"
    Extraction_Run ||--o{ Extraction_Run_Table : "per SAP table"
    Extraction_Run ||--o{ Extraction_Run_Batch : "per unit x period"
    Extraction_Run ||--o{ Extraction_Run_Log : "log lines"
    Extraction_Pipeline_Table ||--o| Extraction_Watermark : "last value (incremental)"
    Extraction_Connection ||--o{ Extraction_Metadata_Cache : "DD03L cache"
    Portal_User ||--o{ Portal_Session : "signed-in browsers"
    Portal_User ||--o{ Portal_Activity : "who (copied, no FK)"
```

| Table | One row per | Key points |
|---|---|---|
| `Extraction_Client` | portal client | `Client_Code` is unique and matches `^[A-Z0-9_]{2,20}$`. `Customer_ID` copies the column type of `Customer_Master."Customer_ID"`, and a foreign key is added automatically when that column is unique. |
| `Extraction_Connection` | SAP source or PostgreSQL target | `Conn_Kind` is `SAP` or `POSTGRES`. SAP connections keep their RFC fields in `Params_JSON`; PostgreSQL connections use typed columns. Also stores `Secret_Ref`, `Env_Profile` (while the connection is linked to the `.env`) and the last test result. |
| `Extraction_Pipeline` | client × report × source system | Allows several pipelines per customer and report, for example ECC and HANA COOIS. That fixes open point 1 in `EVA_CONFIG_MAPPING.md`. Composite foreign keys guarantee that the source is an SAP connection and the target is PostgreSQL. `Runner_Kind` plus `Legacy_Script` say how the pipeline runs. `Report_Name` and `Template_ID` record the report template the wizard pre-filled it from. |
| `Extraction_Pipeline_Table` | table in the current version | Selected columns, extraction order, key chaining (`Depends_*`), `Filters_JSON`, `Incremental_JSON`. Mirrors the portal's `TableConfig`. |
| `Extraction_Pipeline_Version` | saved version | The full pipeline JSON. Insert-only. |
| `Extraction_Run` | run | A partial unique index allows only one queued or running run per pipeline; the database enforces the API's `ALREADY_RUNNING` rule. `Uses_Portal_Config = false` records that a legacy orchestrator used its own hard-coded tables. |
| `Extraction_Run_Table` | SAP table in a run | Rows extracted and loaded, duration, error text. |
| `Extraction_Run_Batch` | unit × period subprocess | Keeps the orchestrators' plant/company × 15-day split. Replaces `orchestrator_progress*.json` and makes runs resumable. |
| `Extraction_Run_Log` | log line | Indexed by run and time. `fn_purge_extraction_logs(90)` handles retention. |
| `Extraction_Watermark` | incremental table | The last watermark value, in SAP format, plus the run that set it. Needed before incremental loads can be switched on. |
| `Extraction_Metadata_Cache` | connection × SAP table | Stores DD03L results so the cache survives API restarts. Not used while the metadata registry (`sap_stg_*.sap_*_metadata`, filled by `sap_metadata_extraction.py`) is the source of table and column metadata. |
| `Transform_Template` | SQL template | One SELECT with `{{SAPTABLE}}` / `{{param}}` placeholders, parameters, detected tables and columns, version. `Report_Name` groups the ECC and S/4HANA versions of one report for the pipeline wizard; `Pipeline_Filters_JSON` holds filters the wizard adds to the pipeline (e.g. AUFK.AUTYP = 10 for COOIS). `Template_Kind` predefined (shipped files, read-only) or custom (`Owner_User_ID`, optional `Client_ID`, `Base_Template_ID` + `Base_Version`, `Shared_With_All`). |
| `Transform_Template_Share` | template × user | Custom templates an administrator shared with individual users. |
| `Transform_Step` | transformation step | Belongs to a pipeline (deleted with it). Own copy of the SQL, parameter values, output schema/table/mode and unique key (one step per output table), order, active flag, last run. |
| `Transform_Step_Version` | saved SQL version | Earlier versions of a step's SQL and output, for restore. |
| `Portal_User` | portal user | Role `admin` / `superuser` / `user` plus four permission flags (`Can_Create`, `Can_Alter`, `Can_Delete`, `Can_Execute`). A check constraint gives administrators every permission. PBKDF2-SHA256 password hash, lockout counters, last sign-in time and IP. |
| `Portal_Session` | signed-in browser | SHA-256 of the cookie token (never the token), expiry, IP and browser. Deleting a user deletes their sessions. |
| `Portal_Activity` | logged action | Append-only (a trigger refuses UPDATE and DELETE). User name and display name are copied, so the history survives when a user is deleted. Secret fields are scrubbed before insert. |

Views:
- `vw_Extraction_Dashboard` — the counts for `GET /dashboard/summary`.
- `vw_Extraction_Pipeline_Last_Run` — `lastExecution` for each pipeline.

## JSON store ↔ tables

| JSON collection (`portal_store.json`) | Table(s) |
|---|---|
| `clients` | `Extraction_Client` |
| `sapConnections` | `Extraction_Connection` (`Conn_Kind = 'SAP'`) |
| `pgConnections` | `Extraction_Connection` (`Conn_Kind = 'POSTGRES'`) |
| `pipelines` | `Extraction_Pipeline` and `Extraction_Pipeline_Table` |
| `pipelineVersions` | `Extraction_Pipeline_Version` |
| `executions` | `Extraction_Run`, `Extraction_Run_Table` |
| `logs` | `Extraction_Run_Log` |
| `sqlTemplates` | `Transform_Template` (+ `sharedWith` → `Transform_Template_Share`) |
| `transformations` | `Transform_Step` (+ `Transform_Step_Version` for the history) |
| `users` | `Portal_User` |
| `sessions` | `Portal_Session` |
| `activity` | `Portal_Activity` |

Field mapping, using SAP connections as the example:

| JSON field | Column |
|---|---|
| `id` | `Connection_ID` |
| `clientId` | `Client_ID` |
| `name` | `Connection_Name` |
| `systemType` | `System_Type` |
| `connectorType` | `Connector_Type` |
| `params` | `Params_JSON` |
| `user` | `User_Name` |
| `secretRef` | `Secret_Ref` |
| `envProfile` | `Env_Profile` |
| `lastTest` | `Last_Test_JSON`, `Last_Test_Ok`, `Last_Tested_At` |

`import_json_store.py` contains the complete mapping for every table.

## Switching the API to the database (later stage)

1. Run `01_migration_report_master.sql` if you haven't already, then `10_portal_tables.sql`, against the EVA database.
2. Stop the API. Run `python db\import_json_store.py --dry-run`, check the counts, then run it without `--dry-run`.
3. Add `portal_api/repository/postgres_store.py` that implements `Repository`. It has the same methods as `JsonRepository`:
   - `list`, `get`, `insert` and `update` map each collection to its table(s), using the mapping above.
   - `pipelines` reads and writes `Extraction_Pipeline` and `Extraction_Pipeline_Table` in one transaction.
   - `insert("pipelineVersions")` is insert-only.
4. Select the store with an environment variable, e.g. `PORTAL_STORE=postgres`, in `Portal.__init__`.
5. Keep `portal_store.json` as a backup until a few runs have gone through.

## Publishing to EVA's Customer_Table_* model (optional)

`EVA_CONFIG_MAPPING.md` describes how a pipeline can also be written into EVA's existing tables:
- `Customer_Table_Master`
- `Customer_Table_Column_Mapping`
- `Customer_Table_Base_Query` (`Config_JSON`)
- `Customer_Table_Conn_Qry_Mapping` (`Report_ID`)

With this design, the portal tables are the source of truth. Publishing becomes a one-way step on activation, for EVA agents that read the `Customer_Table_*` model. It is not a second place where configuration is edited.

## Tested

Tested on PostgreSQL 16, against stub copies of the EVA tables that `01` checks for, after running the real `01_migration_report_master.sql`:
- `10` runs twice with no errors.
- The rollback removes only the portal objects. Re-applying `10` works.
- With the `ebizframe_eva` role present, it receives INSERT on the run log and USAGE on its sequence.
- Importing a store with a client, three connections, an active pipeline (2 versions), a draft, a run and a log line works. A second import changes nothing.
- These writes are rejected:
  - a password inside SAP params
  - a plain password in `Secret_Ref`
  - activating a draft with an invalid schema
  - a PostgreSQL connection used as the SAP source
  - SQL text in a load procedure
  - a `query` key in the filters
  - editing a saved version
  - a second concurrent run
  - a finished run without `Finished_At`
  - a badly formatted watermark
  - a run pointing at a version that doesn't exist
