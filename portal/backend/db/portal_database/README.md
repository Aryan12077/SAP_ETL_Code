# The portal's own database

PostgreSQL database `sap_integration_portal`, schema `portal`: clients, connections, pipelines, SQL templates and
steps, runs, logs, users, activity and settings. It replaces `data/portal_store.json` when `PORTAL_STORE=postgres`.
JSON is still the default. It uses no EVA tables. PostgreSQL 11 or later.

SAP data does not go here. Staging and report tables stay in each pipeline's own target database.

## Switch to the database

1. Optional settings in the PICFARE `.env`. Without them the portal uses the server, user and password of `PG_*`.

       PORTAL_DB_NAME=sap_integration_portal
       PORTAL_DB_HOST=...    PORTAL_DB_PORT=...    PORTAL_DB_USER=...    PORTAL_DB_PASSWORD=...

   The user needs the right to create a database the first time (or create an empty one yourself and name it above).
2. Stop the portal API.
3. In `portal\backend`:

       ..\..\venv\Scripts\python.exe db\portal_database\setup_database.py --import --dry-run
       ..\..\venv\Scripts\python.exe db\portal_database\setup_database.py --import

   The first command creates the database and its tables and tries the import without saving any record. The second one
   saves it, only if every record reads back exactly the same. The JSON file is only read.
4. Put `PORTAL_STORE=postgres` in the PICFARE `.env` and start the API with `run_api.bat`.
   `http://127.0.0.1:8010/api/v1/health` then shows `"store": "postgres"`.

## Go back to JSON

Remove `PORTAL_STORE`. The JSON file is as it was on the day of the import. To take newer changes along, stop the API,
run `setup_database.py --export new_store.json` and put that file in place of `data\portal_store.json`.

## Tables

| Records | Tables |
|---|---|
| Clients | `client` |
| Connections | `sap_connection`, `pg_connection` (only a reference to the password, never the password) |
| Pipelines | `pipeline`, `pipeline_table` (one row per SAP table), `pipeline_table_column` (one row per column) |
| Pipeline versions | `pipeline_version` |
| SQL | `sql_template`, `pipeline_sql_step`, `sql_step_version` |
| Runs | `run`, `run_table`, `run_sql_step`, `run_log` |
| Users | `app_user`, `app_session`, `activity_log` |
| Scheduler and alert settings | `app_setting` |
| Bookkeeping | `schema_info`, `store_version` |

For reading in SQL: `portal.v_pipeline_overview` (one row per pipeline with its last run) and `portal.v_pipeline_column`.

The database itself makes sure that a pipeline belongs to an existing client and connections, names are unique per
client, one pipeline has one active run, two steps never write to the same report table, and saved versions and the
activity log are not changed. Deleting a pipeline deletes its tables, versions and steps; its run history stays.

Changes made directly in SQL show up in the portal on the next request.

## Good to know

- One API per database. A second one stops with `DATABASE_IN_USE`, because a starting API marks unfinished runs as
  failed and both would run the schedules. When EVA runs its copy of the portal at the same time, give it its own
  database (`PORTAL_DB_NAME`).
- `extractor.py --store` and `sap_sql_query_preview.py`, started by hand, still read `portal_store.json`. Runs started
  in the portal do not use that file.
- Back up with `pg_dump sap_integration_portal`. The backup holds password hashes: keep it private.
- Tests: set `TEST_PG_DSN`; `TEST_STORE=postgres` runs the whole suite on the database.

## Later: EVA's tables

The API only uses the class `Repository` (`portal_api/repository/base.py`). To move to EVA, write one more class with the
same methods for EVA's tables. Where the records would go:

| Portal | EVA_CONFIG | Not in EVA today |
|---|---|---|
| `client` | `Customer_Master` | description |
| `sap_connection`, `pg_connection` | `Customer_Coninfo_Master`, password in `Vault_Master` | which client a connection belongs to; SAP system number, SAP client and router |
| `pipeline_table` | `Customer_Table_Master` | the pipeline it belongs to, filters, key chaining, order, load type (load procedure: `Procedure`) |
| `pipeline_table_column` | `Customer_Table_Column_Mapping` | |
| `sql_template`, `pipeline_sql_step` | `Customer_Table_Base_Query` | versions, parameters; `Query` holds 10,000 characters, the longest portal SQL has over 28,000 |
| `pipeline` source and target | `Customer_Table_Conn_Qry_Mapping` | the pipeline itself: status, version, schedule, load mode |
| `run`, `run_table`, `run_log` | `Data_Extraction_Agent_Log` | error text, start and end, status per table, SQL steps, log lines |
| `pipeline.module` | `Module_Master` | |
