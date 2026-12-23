# Portal API — endpoint contracts for the Python backend

The frontend talks only to this API (`src/api/http.ts`). It never connects to SAP or PostgreSQL directly. The in-browser mock (`src/api/mock/mockService.ts`) implements the same contract, so you can use it as an executable reference.

- Base path: `/api/v1`
- JSON in and out, camelCase field names. TypeScript types: `src/types/domain.ts`.
- Timestamps: ISO-8601 UTC. Dates: `YYYY-MM-DD`.
- Auth is not covered here. Put the API behind your SSO or reverse proxy. The client sends cookies (`credentials: "include"`).

## Recommended backend shape

FastAPI (Python 3.12, same venv as the extractors). It adds no new SAP or PostgreSQL drivers.

```
portal_api/
  main.py                 FastAPI app, CORS (dev only), error handler -> {"error": {...}}
  routers/                clients, connections, sap_metadata, pipelines, executions, logs, capabilities
  services/
    sap.py                reuses PyRFC + connections.py DLL setup; per-request Connection(**params)
    metadata.py           DD02L/DD02T/DD03L/DD04T reads through BBP_RFC_READ_TABLE / RFC_READ_TABLE
    secrets.py            write-only secret store (see Security)
    config_repo.py        reads/writes EVA_CONFIG (see EVA_CONFIG_MAPPING.md)
    runner.py             starts runs as subprocesses, the same way the orchestrators do today
    validation.py         same rules as src/state/validation.ts (server is authoritative)
```

Leave the existing extraction scripts unchanged. `runner.py` launches either:
1. the config-driven engine that reads EVA_CONFIG (the planned `picfare-etl` engine), for pipelines built in the portal, or
2. an existing orchestrator script, through a registry `{pipeline_id: "HANA/(5) PRODUCTION & MAINTENANCE/COOIS_Orchestrator.py"}`, for the hand-written T-code jobs. In this mode the run uses the script's own hard-coded tables and columns, not the ones configured in the portal. The run record must say so.

## Errors

All non-2xx responses:

```json
{ "error": { "code": "NOT_ACTIVATABLE", "message": "The configuration has errors.", "hint": "Fix the issues or Save as Draft.", "details": [ /* ValidationIssue[] */ ] } }
```

| HTTP | code | When |
|---|---|---|
| 404 | `NOT_FOUND`, `TABLE_NOT_FOUND` | Unknown id or SAP table |
| 409 | `CONFLICT`, `IN_USE`, `RUNNING`, `ALREADY_RUNNING`, `NOT_ACTIVE` | Duplicate name; connection still used; edit while running; run of a draft or disabled pipeline |
| 422 | `VALIDATION_FAILED`, `NOT_ACTIVATABLE` | Bad input. `details` carries `ValidationIssue[]` |
| 502 | `SAP_ERROR`, `PG_ERROR` | Metadata read failed on the remote system. `hint` must say what to check |

The UI shows `message` and `hint` as written, so write them for an operator. Example: "RFC user lacks S_TABU_DIS for table group &NC&", not a stack trace.

## Capabilities

`GET /capabilities` → `BackendCapabilities`

The UI disables or flags anything whose `status` is `"planned"`. It also refuses to activate a pipeline that uses one. Report only what the engine can really run today. In the current codebase:

| Feature | Status today | Why |
|---|---|---|
| `RFC_ASHOST` (ECC + HANA) | supported | `connections.get_sap_connection()` |
| `RFC_MSHOST` | planned | PyRFC supports it, but `connections.py` does not pass `mshost`/`msserv`/`group` |
| `HANA_SQL` | planned | `hdbcli` is commented out in `requirements.txt` |
| `truncate_reload` | supported | Every loader creates the table if missing, then TRUNCATE and `execute_values` |
| `append`, incremental, upsert/merge, soft delete | planned | No watermark state; staging is all-TEXT with no unique key |
| scheduler | planned | Orchestrators are started by hand or by Task Scheduler |
| DD03L discovery | supported | The extractors already read DD03L for column widths |

## Dashboard

`GET /dashboard/summary` → `DashboardSummary` (counts plus the latest 8 runs; `executions` covers the last `windowDays`).

## Clients

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/clients` | | `Client[]` |
| POST | `/clients` | `ClientInput` | `Client` (409 on duplicate name or code) |
| PUT | `/clients/{id}` | `ClientInput` | `Client` |

`code` must match `^[A-Z0-9_]{2,20}$`. Map it to `EVA_CONFIG."Customer_Master"`. Do not create customers in Customer_Master silently; link to an onboarded customer.

## Connections

### SAP

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/connections/sap?clientId=` | | `SapConnection[]` |
| POST | `/connections/sap` | `SapConnectionInput` (password required) | `SapConnection` |
| PUT | `/connections/sap/{id}` | `SapConnectionInput` (omit `password` to keep the stored one) | `SapConnection` |
| DELETE | `/connections/sap/{id}` | | 204, or 409 `IN_USE` |
| POST | `/connections/sap/test` | `SapConnectionInput` incl. `password` | `ConnectionTestResult` (nothing stored) |
| POST | `/connections/sap/{id}/test` | | `ConnectionTestResult` (stored as `lastTest`) |

`params` for `RFC_ASHOST` map 1:1 to PyRFC: `ashost, sysnr, client, saprouter, lang` plus `user` and `passwd`. `sysid` is informational. Test implementation:

```python
conn = pyrfc.Connection(**params, user=user, passwd=secret)
conn.call("RFC_PING")
attrs = conn.get_connection_attributes()   # sysId, partnerRelease -> details
# probe the read function the extractors use
for fn in ("BBP_RFC_READ_TABLE", "RFC_READ_TABLE"):
    try: conn.call(fn, QUERY_TABLE="T000", ROWCOUNT=1, FIELDS=[{"FIELDNAME": "MANDT"}]); break
    except pyrfc.ABAPApplicationError: continue
```

Map exceptions to `errorCode` and `hint`:

| Exception | errorCode | hint |
|---|---|---|
| `CommunicationError` | `COMMUNICATION_FAILURE` | host, router string, port 33<sysnr> / 3299 |
| `LogonError` | `LOGON_FAILURE` | SU01 lock, password expiry, user type |
| `ABAPApplicationError` on both read functions | `NO_READ_FUNCTION` | S_RFC for BBP_RFC_READ_TABLE / RFC_READ_TABLE |

Retry connect errors once. The SAP router has dropped connections with WSAECONNRESET.

### PostgreSQL

The same six endpoints exist under `/connections/postgres`. The test body may include `schema`. The test must report whether the schema exists and whether the user has CREATE, TRUNCATE and INSERT on it (`has_schema_privilege`, `has_database_privilege`).

### Secrets (mandatory)

- Passwords are **write-only**. Responses carry `hasPassword: boolean` and never the value, a hash or a mask of it.
- Do not store them in `Config_JSON`. `fn_config_json_is_safe()` rejects them anyway.
- Do not store them as plain text in `Vault_Master` / `Customer_Coninfo_Master`. The 2026-11-24 dump already holds plain-text secrets there (see `picfare-security-review`).
- Use a real secret store: HashiCorp Vault over https with the AppRole secret outside the DB, Windows Credential Manager, or a column encrypted with a key held outside the database. Store only a `secret_ref`.
- Never log request bodies of the connection endpoints.

## SAP metadata

| Method | Path | Returns |
|---|---|---|
| GET | `/sap/{connectionId}/tables?query=&searchIn=both|name|description&module=&cataloguedOnly=&limit=50` | `TableSearchResult` |
| GET | `/sap/{connectionId}/tables/{table}` | `TableMeta` |

Table search:
- `DD02L` with `TABCLASS IN ('TRANSP','CLUSTER','POOL')` and `AS4LOCAL = 'A'`, joined in Python to `DD02T` (`DDLANGUAGE = <lang>`).
- Name search uses `TABNAME LIKE 'X%'`. Description search uses `DDTEXT`; it is case-sensitive in SAP, so filter after fetching, with a row limit.
- Module browsing comes from the curated catalogue (`sap_tables_by_module.yaml`). SAP has no table-to-module mapping. Set `catalogued` and `module` from it.

Columns: `DD03L` (`TABNAME`, `AS4LOCAL='A'`, `FIELDNAME NOT LIKE '.%'`) gives `POSITION, KEYFLAG, DATATYPE, LENG, DECIMALS, DOMNAME, ROLLNAME`. Texts come from `DD04T` (`ROLLNAME`, `DDLANGUAGE`). Return `metadataSource: "DD03L"`. Cache for 24 h per connection and table; the UI's Refresh button bypasses the cache (`?refresh=true`).

## Pipelines

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/pipelines?clientId=&status=&module=&q=` | | `Pipeline[]` |
| GET | `/pipelines/{id}` | | `Pipeline` |
| POST | `/pipelines/validate` | `{ pipeline: PipelineInput, pipelineId? }` | `ValidationResult` (`source: "server"`) |
| POST | `/pipelines?activate=false|true` | `PipelineInput` | `Pipeline` |
| PUT | `/pipelines/{id}?activate=false|true` | `PipelineInput` | `Pipeline` (version + 1) |
| POST | `/pipelines/{id}/status` | `{ status: "active"|"disabled"|"draft" }` | `Pipeline` |

Rules:
- **Saving never starts a run.**
- `activate=true` re-validates against live DD03L metadata and capabilities. It returns 422 `NOT_ACTIVATABLE` with `details` when there is an error, a `planned` feature in use, or catalogue-only metadata.
- Drafts need only `clientId` and `name`.
- Editing an active pipeline with `activate=false` sets it to `draft`.
- Refuse edits while the pipeline is running (409 `RUNNING`).
- Persist each saved version so a run can record the config version it used.

Sample body: `samples/coois_pipeline.json` (COOIS, 8 tables, 53 columns, identical to `02_coois_configuration.sql`).

### Validation rules (keep in sync with `src/state/validation.ts`)

1. Client, name (unique per client), module, T-code `^[A-Z0-9_/]{2,20}$`.
2. The source connection exists, its system type matches, and its connector is supported. Warn if it was never tested or the last test failed.
3. The target exists. Schema, prefix and procedure are plain identifiers. The pattern contains `{table}`.
4. At least 1 table, and every table has at least 1 column. Columns exist in DD03L. Warn when SAP key fields are not selected. Target names are valid and unique.
5. Filters reference existing fields and carry values or parameters only; no SQL is stored. A parent table comes before its children, and the parent key is selected. Incremental:
   - The watermark exists, is selected, is DATS, a timestamp (DEC 15 / `TZNTSTMPS` / UTCL) or an increasing integer or long NUMC, and matches the declared type.
   - TIMS and CHAR are rejected. Creation and posting dates get a warning.
   - Lookback is 0–366.
   - Upsert and merge need a primary key that is selected. Warn when it differs from the SAP key.
6. `activatable = no errors && no planned feature && no catalogue-only metadata`.

## Executions

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/pipelines/{id}/executions` | `{ tables?: string[] }` | `Execution` (status `queued`). 409 if not active or already running |
| GET | `/executions?pipelineId=&clientId=&status=&limit=` | | `ExecutionSummary[]` |
| GET | `/executions/{id}` | | `Execution` (the UI polls every 1.5 s while queued or running) |
| POST | `/executions/{id}/cancel` | | `Execution` |
| GET | `/logs?executionId=&pipelineId=&level=&q=&limit=` | | `LogEntry[]`, newest first. `level` is a minimum |

Runner contract:
- Start a subprocess with `cwd` = the script's folder and env `DATE_FROM`, `DATE_TO`, `PLANTS`/`COMPANY_CODES`, `PIPELINE_ID`, `EXECUTION_ID`.
- Parse progress from a structured log line per table, e.g. `PROGRESS table=AFKO rows=2736 status=succeeded ms=1830`, or have the engine write progress straight into the run-log table.
- Store one row per run and one per table. Replace `orchestrator_progress*.json` for portal-started runs.
- When a run fails, set `error.code`, `message` and an actionable `hint`. Known patterns:

| Error | Hint |
|---|---|
| `DATA_BUFFER_EXCEEDED` | lower MAX_BUFFER_WIDTH or check BBP_RFC_READ_TABLE |
| `TABLE_NOT_AVAILABLE` / `NOT_AUTHORIZED` | S_TABU_DIS / S_TABU_NAM |
| `prc_load_* does not exist` | procedure name or schema |
| `TooManyRowsError` | narrow the window or use the 15-day split |

## SAP T-code Analyser

Step 1 of `TCODE_BACKTRACKING_PLAYBOOK.md` from the portal (page `/tcode-analyser`, next to the Query Tool).
`POST /jobs` runs `PICFARE/sap_tcode_analyser.py` in a background subprocess. It loads the backtracking logic from
`UPS\UPS_tcode_backtrack.py`, reads SAP repository tables over RFC (read only), saves the custom ABAP source to
`Claude outputs\tcode_source\<SYSTEM>\<TCODE>\` and upserts `<schema>.sap_<x>_tcode_registry` / `_dependencies`
(`sap_stg_ups` → `sap_ups_tcode_*`, same rows as the command-line script). Everything else reads PostgreSQL or disk only.

| Method | Path | Permission | Notes |
|---|---|---|---|
| GET | `/tcode-analyser/connections` | signed in | SAP / PostgreSQL / staging schemas (as the Query Tool), `toolAvailable`, `backtrackAvailable`, `sourceRoot` |
| POST | `/tcode-analyser/jobs` | execute | `{sapConnectionId, pgConnectionId?, tcode, stagingSchema?, includeRoles, scanIncludes[]}` → job; one job per SAP connection at a time (409 `ANALYSIS_RUNNING`); logged as `tcode.analyse` |
| GET | `/tcode-analyser/jobs?sapConnectionId=` | signed in | recent jobs (in memory, last 30) |
| GET | `/tcode-analyser/jobs/{id}` | signed in | status `queued/running/cancelling/succeeded/not_found/failed/cancelled`, live `log`, `report` when done |
| POST | `/tcode-analyser/jobs/{id}/cancel` | execute | kills the subprocess |
| GET | `/tcode-analyser/registry?sapConnectionId=&stagingSchema=&pgConnectionId=&q=` | signed in | analysed t-codes with table counts and `missingTables` (tables not in `sap_<x>_metadata`) |
| GET | `/tcode-analyser/registry/{tcode}?…` | signed in | header + active dependencies + missing tables + saved source files (404 `TCODE_NOT_ANALYSED`) |
| GET | `/tcode-analyser/source/{tcode}/{name}?sapConnectionId=&stagingSchema=` | execute | one saved `.abap` file (customer code) |

Environment: `PORTAL_TCODE_ANALYSER` (script path), `PORTAL_TCODE_BACKTRACK` (default `UPS\UPS_tcode_backtrack.py`),
`PORTAL_TCODE_SOURCE_DIR` (default `Claude outputs\tcode_source`), `PORTAL_TCODE_TIMEOUT_S` (default 900),
`<SYSTEM>_CONNECTION_ID` / `<SYSTEM>_LANG` (registry `source_connection_id` / `sap_language`, as the scripts).
