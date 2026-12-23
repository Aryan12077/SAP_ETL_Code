# PICFARE FINAL — Complete Knowledge Transfer (for an LLM continuing this work)

**Written 18 Dec 2026.** This document is a full hand-over of the PICFARE FINAL codebase: the SAP → PostgreSQL extraction
scripts, the generic extractor, the SAP Integration Portal, the new UPS client, the rules the owner set, every decision
made and why, the validation results, and the open work. Read it top to bottom once; afterwards use the section headings.

> **How to use this as context.** Treat everything here as the state on 18 Dec 2026. Before changing a file, read the
> current file (it may have changed). Rules in §2 are the owner's and override your own preferences. Where this document
> and the code disagree, the code wins: say so and update this document.

---

## 0. Quick facts

| Item | Value |
|---|---|
| Owner / developer | Works at Eastern Software Solutions (ESS), Noida, India. Picfare and UPS are ESS clients. |
| Root folder (Windows PC) | `D:\ARYAN GUPTA OLD LAPTOP BACKUP\PROJECTS\Picfair\PICFARE FINAL\` (all paths below are relative to it) |
| Git | Repo; remote `github.com/Aryan12077/SAP_ETL_Code` (personal account: flagged in the security review) |
| Python | venv `PICFARE FINAL\venv`, **Python 3.8.0**; PyRFC 3.3.1 + SAP NW RFC SDK; psycopg2 2.9.0 |
| Clients in the codebase | **Picfare** (SAP ECC + SAP S/4HANA) and, since Dec 2026, **UPS** (SAP S/4HANA, over VPN) |
| Target DB | PostgreSQL, local 127.0.0.1:5432; databases incl. the owner's working DB and **Test_DB** (portal rebuild) |
| Portal | FastAPI backend (`portal\backend`, **port 8010** since 18 Dec) + React/Vite frontend (`portal\frontend`, port 5173) |
| Port 8000 | **Taken by another app on the PC (`option_chain`, uvicorn). Never use or touch it.** |
| Project docs (claude.ai Project "Picfare SAP") | `claude/*.md` — listed in §16; this file is the master summary |

### Systems and connections

| System | Host | Client / SID | Notes |
|---|---|---|---|
| Picfare SAP ECC | 192.168.2.241 | client 100 (JP1) | `.env` `SAP_*` keys; company codes 1200, 1400, 2600, 2700, DAPL, HECL, HPDL, PFL |
| Picfare SAP S/4HANA | 172.18.142.14 (via SAP router) | client 500 (JSP) | `.env` `HANA_*` keys; company codes 1100 (Southern Range Nyanza Ltd), 3100; plants 1101–1110; currency UGX (×100) |
| ESS "S4HANA ESS" | 114.245.150.98 | — | Connection exists in the portal; **unreachable** |
| UPS S/4HANA | 10.0.0.51 | client 500, SID UPP | **VPN required**; `.env` `UPS_*` keys; plants UP01, ULPL, UPPL; currency INR |
| PostgreSQL | 127.0.0.1:5432 | — | `.env` `PG_*`; `PG_BIN_PATH`, `RFC_SDK_PATH` for DLLs |

---

## 1. What exists — the big picture

```
                         ┌──────────────── Owner's scripts (per t-code, per system) ───────────────┐
SAP ECC / S/4HANA ─RFC─► │ ECC\…\*.py, HANA\…\*.py, UPS\…\*.py  (BBP_RFC_READ_TABLE / RFC_READ_TABLE)│
 (PyRFC, NW RFC SDK)     │ orchestrators: company/plant × 15-day windows → CALL prc_load_*()        │
                         └───────────────┬─────────────────────────────────────────────────────────┘
                                         ▼
                         PostgreSQL staging: sap_stg_ecc / sap_stg_hana / sap_stg_ups
                         tables stg_sap_<tcode>_<table>, all columns TEXT + load_ts + extraction_id
                                         ▼
                         POSTGRES QUERIES\*.sql (SELECT-only report queries) / stored procs → final tables → BI

                         ┌──────────────── SAP Integration Portal (portal\) ────────────────┐
   Browser :5173 ─/api─► │ FastAPI :8010 (portal_api) ── JSON store data\portal_store.json   │
                         │   Run now / scheduler ─► python -m extractor.extractor (generic)  │
                         │   transformation steps (SQL) ─► report tables                     │
                         │   SAP Query Tool ─► sap_sql_query_preview.py                      │
                         └───────────────────────────────────────────────────────────────────┘
   Metadata registry (PostgreSQL, filled by ECC/HANA_metadata_extraction.py) and T-code registry
   (sap_tcode_extractor.py) feed the portal: design & validation make NO RFC call.
```

Three generations of code live side by side:
1. **Owner's per-t-code scripts** (`ECC\`, `HANA\`, now `UPS\`) — the original, production ETL. Each script is
   self-contained (classes copied in every file). Must not be changed unless asked.
2. **Generic extractor** (`extractor\`) — one engine driven by a pipeline JSON; used by the portal. Also
   `extractor\incremental.py` (change-driven incremental engine for standalone incremental scripts).
3. **SAP Integration Portal** (`portal\`) — web UI + API to design pipelines, run them, schedule them, write SQL
   transformations, test queries on live SAP. Being merged into ESS's EVA product (§13).

---

## 2. Owner's rules (non-negotiable unless the owner changes them)

1. **Don't change existing ECC/HANA extraction scripts** unless the owner explicitly asks. (Asked so far: metadata
   scripts' `SAP_TABLES`, `MASTERS\sap_budget_master.py` (new), `MASTERS\sap_vendor_master.py`, root `connections.py`
   for UPS profiles, and the UPS scripts.)
2. **One script per system** (ECC and HANA separate; UPS its own folder) — not one generalised script.
3. **Minimise SAP load: no RFC at design or validation time.** Tables, fields, keys, texts come from the PostgreSQL
   **metadata registry**; T-codes from the **T-code registry**. The Query Tool's *Check query* uses only the registry.
4. **Staging tables are truncated and reloaded, never dropped.**
5. **Secrets:** never store or echo passwords. The portal keeps only `secretRef` (`env:NAME` → `.env`, or
   `keyring:` → Windows Credential Manager service `PICFARE-Portal`). Do **not** write `.env*` files remotely and do
   not read `.env`. Activity log scrubs secrets.
6. **Predefined SQL templates never change in the portal**; user edits become **custom templates**.
7. Template visibility: own custom templates only; admins see all; others only if an admin shares.
8. SAP fields shown **business name first**: *Client (MANDT)*.
9. Masters: no date window, "Entire table" option, wide-table and personal-data warnings; full truncate-and-insert
   (no incremental for masters).
10. UX: editors fit the page (expand to full window with Save/Close); previews show top 10 rows in an overlay panel
    (like Azure Data Factory); errors are copyable.
11. When several versions of a query exist: `_new` first, then highest `_vN`, then updated/final/newest.
12. **Pipelines are created through the portal frontend** (the owner wants them built "in real time" via the UI,
    not by writing JSON).
13. Don't delete the owner's real objects (tables, files) without an explicit request. (The remote bridge can't
    delete files anyway; tell the owner which files to delete.)
14. **Don't use or touch port 8000** (another service).
15. Report tables may live in the **same schema as staging** only when the user ticks "Same as the staging schema"
    (unticked by default) — see §8.6.
16. Scheduler times are **IST**; no weekly full reload; missed runs and failures (with reasons) are e-mailed.

### Working conventions (how the previous assistant worked on the owner's PC)
- Remote access is via a **device bridge** only: list folders, stage files into the cloud workspace, commit files
  back (`device_commit_files` with `expectedMtimeMs`), and a browser pane. **No shell on the owner's PC** — the owner
  runs scripts himself and pastes output.
- Before overwriting a file on the PC, check its mtime hasn't changed since it was read.
- Edits go to staged copies under `/mnt/user-data/outputs/<unique>/` and are committed back.
- Changes to Python rules in `table_rules.py` / `validation.py` must be mirrored in the TS files (`tableRules.ts`,
  `validation.ts`).

---

## 3. Folder map

| Path | What |
|---|---|
| `connections.py` | Central connections: loads `.env`, registers DLL paths (RFC SDK, PG bin), `get_sap_connection(system)`, `get_sap_params(system)`, `missing_sap_params(system)`, `get_postgres_connection()`, `get_postgres_schema(system)`. **Import it before pyrfc/psycopg2.** |
| `requirements.txt` | pyrfc 3.3.1, pandas 2.0.3, pyodbc 5.2.0, python-dotenv 1.0.1, tabulate, psycopg2 2.9.0, SQLAlchemy 2.0.28, openpyxl 3.1.5 (several unused — see redundancy audit) |
| `.gitignore` | `.env`, `.env.*`, `*.log`, `logs/`, `__pycache__`, venvs, `orchestrator_progress*.json`, `*.yaml` |
| `ECC\`, `HANA\` | Owner's per-system scripts: `(1) SALES`, `(2) PURCHASE`, `(3) INVENTORY`, `(4) FINANCE`, `(5) PRODUCTION & MAINTENANCE`, `MASTERS`, `HR`, `POSTGRES QUERIES\` (report SQL per module + `Postgres Queries Masters\`) |
| `ECC\ECC_metadata_extraction.py`, `HANA\HANA_metadata_extraction.py` | Fill the **metadata registry** `sap_stg_ecc.sap_ecc_metadata` / `sap_stg_hana.sap_hana_metadata` from DD03L/DD04T for tables in `SAP_TABLES` |
| `sap_tcode_extractor.py` | Fills the **T-code registry** `sap_ecc_tcode_metadata` / `sap_hana_tcode_metadata` (TSTC/TSTCT); run with `SAP_SYSTEM=ECC` / `HANA` |
| `sap_sql_query_preview.py` | **SQL query preview tool v2** — engine behind the portal's SAP Query Tool; CLI too (§10) |
| `extractor\` | **Generic extractor** (`extractor.py` ~92 KB), `incremental.py` (incremental engine), `fake_sap.py`, `run_extractor.bat`, `tests\`, `logs\` |
| `portal\backend\` | FastAPI API `portal_api\`, `data\portal_store.json`, `data\runs\`, `db\` (future DB design), `tests\`, `run_api.bat`, `run_api_service.bat`, `install_api_task.ps1`, `logs\` |
| `portal\frontend\` | React 18 + TypeScript + Vite, plain CSS |
| `portal\start_portal.bat` | Starts API + UI in two windows |
| `portal\docs\API.md`, `EVA_CONFIG_MAPPING.md` | REST contract; mapping to EVA_CONFIG |
| `UPS\` | **New client UPS** (§11): module folders mirroring ECC/HANA, `POSTGRES QUERIES\`, `README.md` |
| `Claude outputs\` | Where UPS scripts / validators write Excel/CSV output |
| `sap_metadata_extraction.py` (root) | Older single-file metadata script; superseded by the per-system ECC/HANA metadata scripts |
| `sap_tables_by_module.yaml` (root, git-ignored) | Table catalogue per module (portal's module browsing) |
| `test_sap_connection.py`, `diagnose_duplicates.py` (root) | Connection test helper; duplicate-key diagnosis for staging |
| `.env` (root) | All connection settings and passwords. **Never read or write it remotely.** |
| Root HR scripts | `Daily_Attendance.py`, `Employee_Master.py`, `Payroll_results.py` (Excel → Postgres; hard-coded paths; security findings H3/H4) |
| Old root copies | `ZUE_Sales_Register_UPS.py`, `ZGR_Details_UPS.py`, `zue_sales_register_ups_postgres.sql`, `zue_diagnostics_ups_postgres.sql` are still in the root (18 Dec) — **superseded by `UPS\`; the owner was asked to delete them** |

Other copies on the PC (not the master): `C:\Users\Admin\Downloads\sap-integration-portal\` (an earlier standalone
copy of the portal frontend/docs) and the EVA merge in `C:\Users\Admin\Downloads\EVA-Frontend-eva-prod\` (§13).
**`PICFARE FINAL` is the engine master.**

### `connections.py` details (updated Dec 2026 for UPS)
- `_SAP_ENV` maps a system to its env keys:
  - `ECC` → `SAP_ROUTER, SAP_ASHOST, SAP_SYSNR, SAP_CLIENT, SAP_USER, SAP_PASSWORD, SAP_LANG`
  - `HANA` → `HANA_ROUTER, HANA_ASHOST, HANA_SYSNR, HANA_CLIENT, HANA_USER, HANA_PASSWD, HANA_LANG`
  - `UPS` → `UPS_ROUTER, UPS_ASHOST, UPS_SYSNR, UPS_CLIENT, UPS_USER, UPS_PASSWD, UPS_LANG`
- `get_sap_params(system)` strips values and drops blanks; `missing_sap_params(system)` lists unset required keys.
- `get_postgres_schema(system)`: ECC → `STAGING_SCHEMA_ECC` (default `sap_stg_ecc`), HANA → `STAGING_SCHEMA_HANA`
  (`sap_stg_hana`), UPS → `STAGING_SCHEMA_UPS` (default `sap_stg_ups`).
- `.env` gotchas: never quote Windows paths (`\n` becomes a newline); `RFC_SDK_PATH` and `PG_BIN_PATH` must be set or
  pyrfc fails with "DLL load failed".

---

## 4. The owner's per-t-code scripts (ECC\, HANA\)

### Pattern (copied into each script)
- `STAGING_TABLE_DEFS`: list of {table, columns, options_fn, primary_keys, key_out}.
- Multi-pass key chaining: anchor filtered by company code/plant + date → key sets (VBELN, MATNR, AUFNR…) → child
  tables `IN (...)` → masters.
- WHERE split into **72-char OPTIONS lines**; columns split into chunks under a **480-byte** buffer using DD03L widths.
- Older scripts page with ROWCOUNT/ROWSKIPS and merge chunks **by row position** — **unsafe on HANA** (no stable
  order → duplicates / shifted columns). Fixed key-based merge exists in: `inventory_ageing_v2`, `material_master_fixed`,
  `ACDOCA_Finance`, MB52 HANA, chart of accounts, IW29, PR. The generic extractor always merges by key.
- Staging: truncate if exists else create; `execute_values` insert. Config via env (DATE_FROM, DATE_TO,
  COMPANY_CODES / PLANTS, BATCH_SIZE…).
- **Orchestrators** (`*_Orchestrator.py`) run the extractor as a subprocess per (company/plant × 15-day period), then
  `CALL <schema>.prc_load_sap_*()`. Resumable via `orchestrator_progress*.json`, `--dry-run`, `--reset`.
- **Stored procedures `prc_load_*` live only in the database** (not version-controlled). Procedures must append
  (delete window then insert), never truncate final tables, and not COMMIT internally.

### Coverage
| Module | ECC | HANA |
|---|---|---|
| Sales | VA05, VF05N | VA05, VF05N (+ incremental scripts, §4.3) |
| Purchase | ME2M, Purchase Requisition, Goods in Transit (ZSHIPMENT01/02) | ME2M, PR, GIT (ZGIT + BKPF/BSEG) |
| Inventory | MB52, MB51, MB5B (+ test variants; MB51/MB5B legacy are SQL Server loaders) | MB52 |
| Finance | FBL1N (BSIK/BSAK), FBL3N (BSIS/BSAS), FBL5N (BSID/BSAD), chart of accounts | `ACDOCA_Finance.py` (one extract split by KOART), CoA + FSV |
| Prod & Maint | COOIS, MCP1, IW29, IW38, IW39, IH08, PM plant hierarchy | same + `_New` variants; custom ZMPRODR, ZPRODR, ZPACKPER, ZWEFF; IH01 |
| Masters | company, branch, location, currency, FY, customer, vendor, material, CoA, inventory ageing, budget (CJ31) | same + material_master_fixed, inventory_ageing_v2 |
| HR (root) | attendance, employee master, payroll: Excel → Postgres | |

Known issues (from the 27 Nov review; see `claude/picfare-codebase-overview.md`, `picfare-redundancy-audit.md`):
ECC FBL*N orchestrators point at missing script names; HANA `IW38_Orchestrator.py` is byte-identical to the ECC one
(runs a missing script, calls the ECC proc); VA05 sold-to VBPA filter `PARVW=''` vs SQL `'AG'`; ~20k lines of
commented-out old code; ~32k lines of copy-pasted classes; 25 ECC/HANA twin files; versioned leftovers
(`_v2`, `_New`, `_claude`, `_test_150926`, `(NA)`).

### 4.1 Validated deliverables (owner's codebase)
- **HANA Finance ACDOCA** (FBL1N/3N/5N, validated 16–17 Nov 2026 against SAP to the shilling): one BUDAT window per
  RFC call (ROWSKIPS paging lost/duplicated rows), FBL3N filter `buzei <> '000' AND bstat <> 'U'`, Reference from
  BKPF, UGX ×100. Final table `sap_stg_hana."SAP_FINANCE_DATA_FBL3N"`. Doc: `claude/hana-finance-acdoca-validation.md`.
- **Chart of accounts + FSV** (HANA and ECC): `COA_Chart_of_Accounts.py` / `_ECC.py`; HANA chart JB01, FSV JB01
  recommended; ECC charts CA01 (SA15 recommended) and JGCA. Doc: `claude/hana-chart-of-accounts-fsv.md`.
- **CJ31 department-wise budget** (S/4HANA validated 07 Dec): `MASTERS\sap_budget_master.py` (ECC + HANA);
  LEDNR 0002, VERSN 000, WRTTP 41/45/10; department mapping to confirm. Doc: `claude/cj31-budget-replication.md`.
- **Vendor master** (08 Dec): `MASTERS\sap_vendor_master.py` rewritten in the CoA pattern; grain vendor × company code.
- **IW39, IW29, MCP1** HANA validated (Nov 2026); COOIS validation started.
- **VA05 HANA incremental** validated against SAP VA05 (Dec 2026), item grain.

### 4.2 Picfare facts worth knowing
- UGX has 0 decimals in SAP → amounts ×100. RWF too.
- 12 MARA numbers in client 500 end with a non-breaking space (`replace(matnr, chr(160), '')`).
- J_1BBRANCH is empty on S/4HANA (business place not used).
- HANA leading ledger 0L. Business Area unused. ZUONR rarely filled.

### 4.3 Incremental loads (owner's codebase, Dec 2026)
- `extractor\incremental.py` — change-driven document replace ("pattern 5"): watermark per object × company code in
  `<schema>.etl_incremental_watermark` (runs in `etl_incremental_run`); **signals** (small key-only reads: creation
  date, change date, follow-on docs, CDHDR change log) collect changed documents since watermark − overlap; those
  documents are read completely (anchor + key chains) and written to the **same staging tables as the full script**
  (truncate + insert = delta set, like one orchestrator batch); optional `--call-proc`; watermark moves only on success.
- Object scripts (e.g. `HANA\(1) SALES\VA05_Sale_Orders_Incremental.py`, VF05N) only declare tables/signals and call
  `run(spec)`.

---

## 5. Metadata and T-code registries

- `sap_stg_ecc.sap_ecc_metadata`, `sap_stg_hana.sap_hana_metadata`: one row per table × field (DD03L order, offsets,
  type, length, key flag, DD04T texts). Filled by the metadata scripts for tables in `SAP_TABLES`.
- Missing table at run time → `TABLE_NOT_IN_REGISTRY`: add it to `SAP_TABLES` in **both** scripts and rerun.
- Additions so far: 43 report tables (T880, ACDOCA, MATDOC, PMCO, S022, T003P, Z-tables…), 11 PS budget tables, COBRB,
  7 vendor tables (ADR2, ADR6, BNKA, TIBAN, T077Y, TSAD3T, T052U).
- ECC registry lacks **ZGIT** (ECC GIT uses ZSHIPMENT01/02 instead).
- T-code registry ≈ 2 × 150,000 rows; search 0.2–0.3 s. Known quirk: `sap_tcode_extractor.py` pages TSTC with ROWSKIPS
  and stores `sap_language` as given ("EN" vs 'E').
- **UPS has no registry yet** (UPS scripts read DD03L live). If UPS goes into the portal, a UPS metadata script /
  registry is needed.

---

## 6. Generic extractor (`extractor\extractor.py`, v1.1)

Driven entirely by a pipeline/run JSON. `python -u -m extractor.extractor --run-file <file> --events` (portal), or
`extractor\run_extractor.bat --pipeline <id> [--dry-run] [--fake-sap] [--live-metadata] [--tables …]
[--date-from/--date-to] [--load-mode full]`.

- Reads tables in pipeline order; selected columns + SAP key fields; filters `= <> >= <= IN BETWEEN` with literals
  or pipeline values (units, dateFrom/dateTo, language); DATS `YYYY-MM-DD` → `YYYYMMDD`.
- **Key chains** ("Driven by parent table"): child read with `childField IN (parent values)` in batches of `KEY_BATCH`
  (500). Parent and child field names can differ.
- Periods (none / fortnight / month) only when a filter uses the date window; otherwise each table is read once.
- Parsing by FIELDS offset/length; full key in every column chunk, merge on key; key scan then key windows
  (`WINDOW_ROWS` 50,000), no ROWSKIPS; duplicate/row-count checks; raw key values kept.
- BBP_RFC_READ_TABLE → RFC_READ_TABLE fallback; IN → OR-chained `=` fallback; parenthesised groups.
- `DATA_BUFFER_EXCEEDED` → smaller chunks; reconnect with growing delays; RFC timeout `RFC_TIMEOUT_S` 900 s; SAP memory
  dumps (`TSV_TNEW_PAGE_ALLOC_FAILED`) during key scan → split by next character of the first key (recursive, depth 14).
- Staging: all TEXT + `load_ts` + `extraction_id`; `ADD COLUMN IF NOT EXISTS`; one transaction per table; never drops.
  With a procedure: truncate per batch, load, CALL. Without: truncate once, later batches skip already-loaded keys.
- **Entire table** (`allColumns: true`): every registry field at run time; STRG/RSTR/SSTR/LCHR/LRAW/GEOM skipped.
- **Incremental pipelines** (`load.mode = incremental`, `documentKey`, `lookbackDays`, `maxDocuments`, `signals`):
  watermark in `<schema>.portal_load_state` (pipeline_id, watermark_date, scope_hash, last_mode…). No row / changed
  scope / `--load-mode full` / subset of tables → full load from *date from* to today. Otherwise signals collect changed
  documents (`>= watermark − lookback`); staging is **replaced per document** (never truncated) for the first table and
  tables chained on the document key; other chained tables by values used; unchained tables truncated and reloaded.
  `> maxDocuments` → `TOO_MANY_CHANGES`. Watermark written only after every table (and proc) succeeded.
- Metadata from the registry (one query per run); `--live-metadata` reads DD03L instead.
- Exit 0 ok / 1 failure; log per run in `extractor\logs\`.
- Tests: `extractor\tests` (needs `TEST_PG_DSN`): `test_extractor.py`, `test_incremental_engine.py` (incremental run =
  full reload of the same data), `test_registry.py`, `fake_sales.py`.

---

## 7. SAP Integration Portal — architecture and running

### 7.1 How to run (current, 18 Dec 2026)
- **API:** `portal\backend\run_api.bat` → uvicorn on **127.0.0.1:%PORTAL_API_PORT%**, default **8010**
  (`if not defined PORTAL_API_PORT set "PORTAL_API_PORT=8010"`). `run_api.bat fake` = stand-in SAP/PostgreSQL.
  Restart the API after changing templates or the query tool.
- **API as a Windows service:** `install_api_task.ps1` (PowerShell as admin) registers task **"SAP Portal API"** running
  `run_api_service.bat` at start-up/sign-in, restarts on stop, runs whether signed in or not; health check uses
  `$env:PORTAL_API_PORT` else 8010; output `logs\api_service.log`; `-Remove` to undo. Don't start `run_api.bat` at the
  same time.
- **UI:** `npm run dev` (mock backend), `npm run dev:live` (`VITE_API_MODE=http`, proxy `/api` →
  `PORTAL_API_TARGET` or `http://127.0.0.1:${PORTAL_API_PORT ?? 8010}`), `npm run dev:live:lan`.
- **Health:** `http://127.0.0.1:8010/api/v1/health` → `"scheduler": "running"`. API docs `/api/docs`.
- `portal\backend\README.md` still mentions port 8000 in places — **it is out of date; 8010 is correct.**
- Symptom of the old problem: "Portal API not reachable · Not Found (HTTP_404)" = UI proxying to port 8000's other app.
  After the change, `/api` returns 500 from Vite until the API on 8010 is started.
- **Status:** the port fix was committed; the owner has **not yet confirmed** the portal starts end to end.

### 7.2 Backend `portal\backend\portal_api\`
| File | Role |
|---|---|
| `main.py`, `routes.py` | FastAPI app, `/api/v1/...` routes, permission checks |
| `models.py` | Pydantic inputs (`PipelineInput` incl. report, templateId, load; `TableConfig.allColumns`; `TemplateInput`; `ShareInput`; `QueryToolInput`) |
| `portal.py` | Main service: clients, connections, pipelines, validation context, runs; passes `system_tables` to transforms |
| `settings.py`, `capabilities.py`, `errors.py`, `secrets_store.py` | env settings (loads PICFARE `.env`), engine capabilities, error codes, `env:`/`keyring:` refs |
| `gateways\` | `legacy.py` (imports connections.py), `sap.py` (PyRFC, RfcReader), `postgres.py`, `fake.py` |
| `repository\` | `base.py` interface, `json_store.py` (JSON store). `PostgresRepository` **not built** |
| `services\validation.py`, `table_rules.py` | Server validation / table rules (mirrored in TS) |
| `services\runner.py` | Writes `data\runs\<execution>.json`, starts the extractor, parses `@@EVENT` lines, then transformation steps |
| `services\scheduler.py`, `schedule_time.py` | In-process scheduler (30 s tick, IST, queue, max concurrent default 2) |
| `services\notify.py` | SMTP e-mail alerts (smtplib; `verifyTls` setting) |
| `services\sqltext.py` | Placeholders, single-SELECT check, `detect_columns`, staging-name → `{{TABLE}}` |
| `services\transforms.py` | Templates (predefined/custom, sharing, sync), steps, check, preview, run, schema protection rules |
| `services\tcodes.py`, `registry.py`, `catalogue.py` | T-code search, metadata registry access, YAML catalogue |
| `services\query_tool.py` | SAP Query Tool: runs `sap_sql_query_preview.py` as subprocess |
| `services\auth.py`, `activity.py` | Sign-in, sessions, roles; append-only activity log |
| `services\sap_service.py`, `pg_service.py` | Connection tests |
| `sql_templates\` | `templates.json` + one `.sql` per predefined template (46) |

### 7.3 Frontend `portal\frontend\src\`
| File | Role |
|---|---|
| `api\types.ts`, `api\http.ts`, `api\mock\*` | `ApiService` interface, HTTP impl, in-browser demo backend (`mockService.ts`, `sqlTemplates.json`) |
| `types\domain.ts` | Shared types |
| `state\wizard.ts`, `validation.ts`, `tableRules.ts`, `watermark.ts` | Draft helpers, validation and rules (mirrors), watermark logic |
| `lib\reports.ts` | Report picker / template prefill (`buildReports`, `applyReport`, `applyTemplateTables`, `chainVia`) |
| `lib\naming.ts` | Name rules incl. `SAP_TCODE = /^[A-Z0-9_/%\-.*&#$+]{2,20}$/` (dot allowed since 15 Dec for F.01) |
| `lib\incrementalPresets.ts` | Incremental signal presets per document type |
| `lib\transforms.ts`, `fieldLabel.ts`, `format.ts` | Add-missing-columns, labels, formatting |
| `pages\wizard\PipelineWizard.tsx`, `Steps.tsx` | 6-step wizard |
| `pages\transforms\*` | SQL Templates, Use template, SQL editor, pipeline Transformations tab |
| `pages\QueryTool.tsx` | SAP Query Tool |
| `pages\PipelineDetail.tsx`, `Pipelines.tsx`, `Executions.tsx`, `Logs.tsx`, `Settings.tsx`, `Tcodes.tsx`, `Connections.tsx`, `Clients.tsx`, `admin\Users.tsx`, `admin\Activity.tsx` | Other pages |
| `components\IncrementalEditor.tsx`, `LoadStrategyEditor.tsx`, `ScheduleTab.tsx`, `SchedulerSettingsCard.tsx`, `TableBrowser.tsx`, `ColumnSelector.tsx`, `ExecutionDetail.tsx`, `TcodePicker.tsx`, `ConnectionForms.tsx` | Main components |
| `components\transforms\*`, `components\ui\index.tsx` | SqlEditor, PreviewPanel, ResultGrid, RequirementsTable, SqlDiff, ShareTemplateDialog; UI kit with copyable `Alert` |

### 7.4 Storage — the JSON store (interim)
`portal\backend\data\portal_store.json` (~3.6 MB on 18 Dec). Sections and counts at last check: pipelines 56,
pipelineVersions 69, transformations 56, sqlTemplates 50, executions 43, logs 875, clients 3, sapConnections 3,
pgConnections 2, users 1, sessions 2, activity 510, meta (scheduler state, notification settings).
- Run files `data\runs\`, query tool temp files `data\query_tool\` (deleted after use).
- Passwords never in the file; only `secretRef`.
- **Risks:** single file, no concurrent-write safety beyond the process, grows with logs/activity, no backup → back it
  up. Deleting it resets the portal (re-seeds from `.env`).
- **DB migration designed, not built:** `portal\backend\db\` — `10_portal_tables.sql` (EVA_CONFIG tables:
  Extraction_Client/Connection/Pipeline/Pipeline_Table/Pipeline_Version/Run/Run_Table/Run_Batch/Run_Log/Watermark/
  Metadata_Cache, Portal_User/Session/Activity, Transform_Template/Template_Share/Step/Step_Version),
  `19_portal_tables_rollback.sql`, `import_json_store.py`, `DATABASE_ARCHITECTURE.md`. Needs
  `01_migration_report_master.sql` first; importer lacks users/sessions/activity/templates/steps; `PostgresRepository`
  missing. EVA rules forbid the FKs/cascades this design uses (§13).

### 7.5 Staging and report schemas
- Owner's scripts: `sap_stg_ecc`, `sap_stg_hana`, `sap_stg_ups`.
- Portal rebuild in **Test_DB**: staging `portal_stg_ecc` / `portal_stg_hana`; report tables `portal_bi_ecc` /
  `portal_bi_hana` (default report schema elsewhere `bi_ecc` / `bi_hana`, env `PORTAL_REPORT_SCHEMA_ECC/HANA`).
- Watermarks: `<staging schema>.portal_load_state`.
- Staging name: `stg_sap_<prefix>_<sap table lower>`; prefix defaults to T-code / name; `/` and `-` → `_`.

---

## 8. Portal features

### 8.1 Sign-in, roles, activity
httpOnly cookie, 12 h sessions, PBKDF2, lockout 5 failures / 5 min. Roles: **admin** (all + users, clients, sharing,
activity), **superuser** (create/alter/delete/execute), **user** (view only unless flags). API enforces, UI hides,
refusals logged as *denied*. First start → "Create the first administrator"; client PICFARE + 3 connections seeded from
`.env` with `env:` refs. Activity log append-only, paginated; X-Forwarded-For trusted only from
`PORTAL_TRUSTED_PROXIES` (default 127.0.0.1/::1).

### 8.2 Pipeline wizard (6 steps)
1. **Client & pipeline** — name, module, **"What do you want to build?"** report picker (each report once with
   ECC/S/4HANA badges; custom templates; Other/blank → T-code search). Picking a report sets T-code, module, unit type,
   suggests `<report>_pipeline`. Masters → unit None, one window.
2. **SAP source** — system + connection; card says if the report has a template for that system.
3. **PostgreSQL target** — connection, staging schema, naming prefix.
4. **Tables & columns** — prefilled from the template (registry only): columns the SQL uses + keys; `SELECT *` →
   Entire table; template pipeline filters (COOIS/MCP1 ECC `AUFK.AUTYP`, ZPACKPER `MATDOC.BWART`); key chains where a
   child's first business key is read by an earlier table; unit filter on anchors with BUKRS/WERKS. Chips, "added by
   you", **Re-apply template**, "Add more tables". Warnings (never blocking): wide table (≥ 3 RFC passes), personal data.
5. **Load strategy** — units + values, dates, split (none/15-day/monthly), language, **schedule**; "Where these values
   apply"; per table: full load / driven by parent / filters; **incremental** mode (`IncrementalEditor`): document key,
   signals, lookback, max documents. Masters hide dates.
6. **Review & save** — validation, Save as draft / Save and activate; "Add <report> to Transformations" creates the step
   in schema `bi_ecc`/`bi_hana` by default.

Rules: pipeline-wide values filter **only** tables whose filters reference them; chained tables read only parent keys;
"anchor" = any table without a parent. Owner finds step 5 confusing — a redesign was proposed (per-table "Rows to read"
summary), not built.

**Wizard automation lessons (when driving it from a browser):** inputs commit on blur (set value, wait, Enter, blur);
button matching must be exact (`Filter ` also matched the date filter); the template prefill sometimes picks the wrong
anchor — reorder and set chains explicitly; `SELECT *` in a template's params CTE makes MATDOC "Entire table" (327
cols) — trim columns; slow saves can leave a step unchanged — recheck.

### 8.3 Runs
Run now → extraction, then active transformation steps in order (failed step → `TRANSFORM_FAILED`, rest skipped).
"Transformations only" reuses staging. "Full reload" forces full load for incremental pipelines. Cancel supported;
runs orphaned by an API restart are marked failed. Execution detail: tables, rows, duration, errors (Copy), step results.

### 8.4 Scheduler and e-mail alerts
- Step 5 schedule: manual, hourly, daily, weekly, monthly (1–28), time in **IST**. Pipeline **Schedule** tab: next
  runs, Pause/Resume, history. Scheduler inside the API (30 s tick); max concurrent scheduled runs default 2, queue.
- Outcomes e-mailed: **missed** (API down at due time), **skipped** (still running), **not started**, **failed**.
  Option "Run once when the API starts again" (off). `PORTAL_SCHEDULER=0` disables.
- **E-mail (Settings → Scheduler & e-mail alerts)** — working configuration (tested, owner confirmed "it works now"):
  server `smtp.essindia.com`, port **465 SSL**, **"Verify the server certificate" OFF** (the relay is Netcore; its
  certificate is for `*.netcorecloud.net`, so hostname verification fails — equivalent of Power Automate's "accept
  untrusted certificates"), username = sender = `abhishek.chaturvedi@essindia.com` (sender must equal the logged-in
  account, else 554 "Data command rejected"), recipient `aryan.gupta@essindia.com`. Password in Credential Manager.
  `smtp.netcorecloud.net` directly → 535 auth failed. Saving from a stale page can re-tick "verify" — reload first.
- The laptop must be on, awake, plugged in (sleep Never, lid "Do nothing"); VPN must connect without sign-in if needed.
- **No schedule times set yet for the 38 transactional pipelines** — owner to choose; first runs are heavy full loads
  from 01-01-2025.

### 8.5 SQL templates and transformations
- Placeholders: `{{SAPTABLE}}` (upper) → staging table of this pipeline, else another pipeline of the same client +
  SAP system + PG target; `{{param}}` (lower) → literal (`{{language}}` default E).
- A **step** = one SELECT → report table rebuilt each run (`<table>__build`, optional unique-key check, swap in one
  transaction) or a view. Steps keep their own SQL copy + last 20 versions; "Template vN available".
- **Check**: tables/columns needed vs staging (via registry) → ready / not loaded / columns missing / not extracted;
  **Add missing columns to the pipeline**. **Preview**: read-only, 30 s, 10/50/100 rows, rolled back, overlay.
- Predefined templates (46 files, 34 reports in the picker): 7 masters + vendor master, 19 ECC + 19 S/4HANA reports
  (Finance: asset register, CoA+FSV, FBL1N/3N/5N (HANA on ACDOCA), P&L; Sales VA05, VF05N; Purchase ME2M, GIT;
  Inventory MB51, MB52, MB5B; Production COOIS, MCP1, ZMPRODR summary/detail, ZPACKPER, ZPRODR, ZWEFF; Maintenance
  IH01, IH08, IW29, IW38, IW39; PGMI hierarchy). Only staging names changed from the owner's SQL. Known: MB52 templates
  hard-code inventory date `20260516`.
- Custom templates now: 50 sqlTemplates in total incl. "PR status – purchase requisitions" (ECC + HANA), "Goods in
  transit (ECC)" (ZSHIPMENT01/02), "ME2M – purchase orders (S/4HANA)".
- Adding a predefined template: `.sql` + `templates.json` entry, regenerate `api\mock\sqlTemplates.json`, run
  `test_every_shipped_template_is_a_valid_placeholder_select`, update `reports.test.ts`, restart API, make sure tables
  are in both `SAP_TABLES`.

### 8.6 Report tables in the staging schema (18 Dec)
- `transforms.py` no longer blocks staging schemas wholesale. Rules now:
  - `PROTECTED_NAME`: output names starting `stg_sap_` or ending `__build` refused.
  - `STAGING_TABLE` (409): output may not be a pipeline's target staging table, a registry table (`system_tables`
    passed from `portal.py`), or `portal_load_state`.
  - Runtime `OUTPUT_NOT_PORTAL` (409): in a staging schema, an existing object is only replaced if its comment starts
    with `PORTAL_MARK = "Built by the SAP Integration Portal"` (tables and views now get that comment).
  - Helpers `is_staging_schema()`, `_staging_owner()`.
- UI: "Same as the staging schema (<schema>)" checkbox in `SqlEditorPage.tsx` and `TemplateUsePage.tsx`, **unticked
  by default**; ticking sets and locks the schema field. Mock mirrors it.
- Test: `tests\test_transforms.py::test_report_tables_in_the_staging_schema`.

### 8.7 SAP Query Tool (`/query-tool`)
- Generic query tester: SAP connection, SAP rows per table (20/100/500/1000), show rows (10/50/100). No company code /
  plant inputs (API still accepts them). Load template / open .sql / `{{param}}` inputs; editor with resize; Ctrl+Enter.
- **Check query** (`--plan`): **registry only, no RFC** — the backend always passes
  `--metadata=<PORTAL_QUERY_METADATA, default registry>`. Unknown plain table names → `TABLE_NOT_IN_REGISTRY` (registry
  mode) or `TABLE_NOT_IN_SAP`; warning `NOT_AN_SAP_TABLE`. (Earlier, a made-up table like `abc` triggered DD03L RFC
  calls — fixed 18 Dec.)
- **Run preview**: capped live SAP sample → temp tables → query → rolled back; result overlay (Data / SAP tables /
  Checks). **Save as template** → custom template using the tool's `templateSql`.
- API `GET /api/v1/query-tool/connections`, `POST /api/v1/query-tool/run`. Override tool path `PORTAL_QUERY_TOOL`.

### 8.8 Other
- SAP T-codes page with **+ Pipeline**; Settings shows registry counts and last sync.
- Connection tests are real (RFC logon, RFC_PING, T000 read, ACDOCA check for S/4).

---

## 9. Pipelines built in the portal (Test_DB)

### 9.1 Masters (ECC + HANA)
All master pipelines rebuilt from the frontend to `portal_stg_*` / `portal_bi_*` so the owner can compare against his
old schemas. Masters are full truncate-and-insert. **Location master ECC and HANA have each been run once**
(HANA showed plants 1101–1110). Vendor master pipeline `pl_1e4f1b14cbd9` (S/4HANA, `stg_sap_xk03_*`) needed ADR2
R3_USER/FLGDEFAULT and ADR6 FLGDEFAULT columns (fix: tick them or Add missing columns, then full Run now).

### 9.2 Sales (VA05, VF05N, ECC + HANA)
Transactional pipelines, first load from 01-01-2025, then daily incremental with **5-day lookback**; company codes
1100, 1200, 2600, 2700, DAPL, HPDL, HECL, PFL.

### 9.3 Purchase, Inventory, Finance, Production & Maintenance — 38 pipelines (15 Dec)
All **active, never run**, schedule manual; every step passes Check (238 table references, no missing columns).
Selection: same 8 company codes (1100 only on HANA, absent on ECC); ECC plant reports use 51 plants (1201–1206,
2601–2610, 2702, D001–D003, HE01–HE14, HED1, HP01–HP14, HPD1, PF01); HANA plants 1101–1110. Window 01-01-2025 →
15-12-2026. Incremental lookback 5 days.

| Module | Report | Systems | Anchor (filters) | Load |
|---|---|---|---|---|
| Purchase | ME2M | ECC, HANA* | EKKO (BUKRS, BEDAT) | Incremental EBELN |
| Purchase | PR status* | ECC, HANA | EBAN (WERKS, BADAT) | Incremental BANFN |
| Purchase | Goods in transit | ECC* (ZSHIPMENT01/02), HANA (ZGIT) | ZSHIPMENT02 (COMP, ACTIVE2='X') / ZGIT (BUKRS) | Full |
| Inventory | MB52 | ECC, HANA | MARD (WERKS); MSEG 101 since 01-01-2025 | Full, one window |
| Inventory | MB51 | ECC | MKPF (BUDAT); MSEG by BUKRS | Incremental MBLNR |
| Inventory | MB5B | ECC | MARD (WERKS) | Full, one window |
| Inventory | Inventory ageing | ECC, HANA | MBEW (BWKEY) | Full |
| Finance | FBL1N/3N/5N | ECC | BSIK+BSAK / BSIS+BSAS / BSID+BSAD (BUKRS, BUDAT) | Full, 15-day |
| Finance | FBL1N/3N/5N | HANA | ACDOCA (RBUKRS, RLDNR 0L, POPER≠000, KOART, BUDAT) | Full, 15-day |
| Finance | Asset register | ECC | ANLA (BUKRS) | Full |
| Finance | P&L (F.01) | ECC | GLT0 (BUKRS, RYEAR 2025/2026) | Full |
| Production | COOIS, MCP1 | ECC, HANA | AUFK (WERKS, ERDAT, AUTYP) | Incremental AUFNR |
| Production | ZPRODR, ZMPRODR sum/detail, ZPACKPER, ZWEFF | HANA | MATDOC/AFRU/ZPACK/ZWEFF | Full, 15-day |
| Maintenance | IW38, IW39 | ECC, HANA | AUFK (AUTYP 30) | Incremental AUFNR |
| Maintenance | IW29 | ECC, HANA | QMEL (QMDAT); plant QMIH.IWERK | Incremental QMNUM |
| Maintenance | IH08 | ECC, HANA | EQUZ (IWERK, DATBI 99991231) | Full |
| Maintenance | IH01 | HANA | IFLOT (IWERK) | Full |

\* custom templates. Why full instead of incremental: finance clearing changes old items; stock snapshots;
master-like registers; custom Z tables. Incremental order pipelines miss status-only changes until a full reload.
Detail: `claude/portal-pipelines-transactional.md`.

---

## 10. SQL query preview tool (`sap_sql_query_preview.py`, v2)

Previews a transformation query on a capped live SAP sample. Flow: parse query (staging names or `{{T}}`), checks
(single SELECT, params, tables/columns exist, unreadable types, Unicode `≤ ≥ ≠`/curly quotes → `UNICODE_CHARACTER`),
plan (join-driven key chains; safe literal push-down; `MANDT` never pushed), SAP read via the extractor's
`TableReader` (starting table ≤ `--sample-rows` 100, children ≤ `--max-child-rows` 2000), PG TEMP tables, query,
rollback, checks. Metadata `--metadata auto|registry|dd03l`. Limits 60 s/call, 300 s, 300 calls; lock per SAP system;
audit `logs\sql_preview.log`. Exit codes 0 ok, 2 args, 3 query, 4 config, 5 SAP, 6 PG, 7 query failed, 8 limit,
9 empty. CLI `--system`, `--pipeline`, `--connections-file`, `--plan`, `--sap-only`, `--table`, `--excel`, `--json`,
`--run-by`, `--fake-sap`. Doc: `claude/sql-query-preview-tool.md`.

---

## 11. UPS client (new, Dec 2026)

### 11.1 Context
UPS = Universal Precision Screw (Rohtak, India). SAP S/4HANA at 10.0.0.51, client 500, SID UPP, reached **over a VPN**.
The client keeps its ABAP private (no SE38 access to `ZSD_UE_DTLS`), so custom reports are reverse-engineered from
data and Excel exports. Scripts are run manually by the owner.

### 11.2 Folder `UPS\`
```
UPS\
  README.md
  (1) SALES\ZUE_Sales_Register_UPS.py
  (2) PURCHASE\ZGR_Details_UPS.py
  (2) PURCHASE\validate_zgr_ups.py
  (3) INVENTORY\ (4) FINANCE\ (5) PRODUCTION & MAINTENANCE\ HR\ MASTERS\   (.gitkeep)
  POSTGRES QUERIES\
     Sales Queries\zue_sales_register_ups_postgres.sql, zue_diagnostics_ups_postgres.sql
     Purchase Queries\zgr_details_ups_postgres.sql, zgr_vendor_bill_check.sql
     Finance / Inventory / Production / Postgres Queries Masters\ (.gitkeep)
```
Both scripts add `_THIS_DIR`, `_UPS_DIR`, `_ROOT_DIR` to `sys.path` (to import root `connections.py`),
`build_sap_params()` uses **only `UPS_*`** and exits naming any missing variable (no fallback to
`test_sap_connection`), output to root `Claude outputs\`, staging schema `sap_stg_ups`.
**Owner to do:** add `UPS_ROUTER, UPS_ASHOST, UPS_SYSNR, UPS_CLIENT, UPS_USER, UPS_PASSWD, UPS_LANG` to `.env`
(and optionally `STAGING_SCHEMA_UPS`); delete the old root copies.

### 11.3 ZUE sales register (`ZUE_Sales_Register_UPS.py`)
Replicates ZUE (program ZSD_UE_DTLS): 83-column register, grain billing item (VBRK.VBELN + VBRP.POSNR), Excel export in
the ZUE layout (4 header lines, 2 blank, header on line 7). Based on HANA VF05N pattern (VBRK/VBRP/VBPA/KNA1/PA0001/MBEW)
plus extra columns (sales INR = NETWR × KURRF, material cost = WAVWR × KURRF, gross margin % ABAP-rounded, CGST/SGST/IGST
from price conditions, VBKD PO data, VBEP delivery date, MARA EXTWG/WRKST…). `--from`, `--to`, `--compare <ZUE export>`
(per-column match report). Validated on May 2026 (several columns ✓ 99.99–100%; some marked "verify").

### 11.4 ZGR details register (`ZGR_Details_UPS.py`)
- GR (goods receipt) details register, **49 columns**, header assert = 49 (duplicate "Doc. Date" removed).
- `PLANTS` default `UP01,ULPL,UPPL`. Staging `sap_stg_ups.stg_ups_zgr_*`.
- `_read_isolating_bad_keys`: on `SAPSQL_PARSE_ERROR` (SAP can't parse the dynamic WHERE — e.g. a key value with odd
  characters), bisects the key list (`_values_from_options`, `BAD_KEYS`) to isolate and skip the bad key. Fixed the
  MARA failure.
- RBKP includes XBLNR. Optional table **RBWS** (`BELNR GJAHR WITHT WT_WITHCD`) for withholding tax on invoices.
- SQL: CTE `iv` = first invoice per GR item (`ORDER BY gjahr, belnr`, reversed invoices included) with `gjahr`, `xblnr`;
  "Vendor Bill No." = `iv.xblnr`; withholding tax = `COALESCE(itx.section, tds.section)` where `itx` is a LATERAL over
  `rbws` joined to `t059z` (after the `iv` join) and `tds` is the LFBW fallback (preferred section first, then
  `wt_subjct='X'`). "Quality Pend." = `COALESCE(qm.lotqty, 0)`; CST, VAT, Surcharge VAT, Excise, Service Tax = 0;
  CBM = NULL (unmapped).
- `SQL_FILE` defaults to `UPS\POSTGRES QUERIES\Purchase Queries\zgr_details_ups_postgres.sql` when present; `--write-sql`
  writes the generated SQL to that file (`_write_sql_file()`).

### 11.5 ZGR validation
- Reference: SAP export `zgr_details_010926_300926.xlsx` (01–30 Sep 2026, material groups 1105–1108 only).
- `validate_zgr_ups.py`: runs the SQL via `connections.get_postgres_connection`, restricts to the Excel's scope (material
  groups, plants, dates), matches rows on Mat. Doc. No. + PO No. + Item, `norm()` (blank = 0, numbers to 2 dp, dates as
  dates, leading zeros stripped), CSV report to `Claude outputs\`.
- **Result (before RBWS):** 194/194 rows matched; all columns 194/194 except Vendor Bill No. 177, PO Logics 0, CBM 118,
  Gross Weight 27, Withholding tax type/rate 71. RBWS added afterwards — **not rerun yet**.
- `zgr_vendor_bill_check.sql`: for the 18 docs where SAP's Vendor Bill differs from the first invoice's XBLNR, shows
  `mkpf.xblnr`, `mkpf.bktxt`, RBKP invoices — **owner to run and paste**.
- Profile of 1,000 rows of full output — expected blanks: ZUB rows (185) have no vendor/invoice, uninvoiced GRs, MRN
  blank for non-batch materials. **Suspicious (not changed):** Quality Pend. = GR qty even after usage decision (344
  rows); weights 0 on 996 rows and one implausible (308,366 kg for 23,168 bolts); Heat No / Mill Name / Mill Country /
  WH LOC empty everywhere (`ZGR_CHAR_*` characteristics not set; AUSP returned 0 rows); Operation empty everywhere.
- Need from owner/UPS: unfiltered SAP ZGR export for 01–07 Sep 2026; source of PO Logics, CBM, Gross Weight,
  "Refrence Invoice No" from the UPS SAP team.

### 11.6 VPN — how the portal can reach UPS SAP (advice given)
1. VPN client on the laptop as a Windows service with split tunnelling (OpenVPN `config-auto` + service Automatic).
2. UPS exposes a **SAProuter** to ESS's public IP (no VPN; route string in `UPS_ROUTER`).
3. Site-to-site VPN from an ESS server.
4. An agent inside the customer network (EVA Connector model).
Recommended: 2, else 1, for now; 3 or 4 once the portal is hosted. Note: the owner pointed out the backend scripts run
without the portal, so the portal is not required for UPS work.

---

## 12. Security (status)

Review against the ESS Python AI Starter Kit (27 Nov; `claude/picfare-security-review.md`): High — H1 RFC not
encrypted (no SNC), H2 over-broad table reads (need `S_TABU_NAM` allowlist + RFC user), H3 personal/HR data (PA0002
fields), H4 SQL injection via Excel headers in HR loaders, H5 one over-privileged PG account, no TLS. Medium — M1
personal GitHub, M2 RFC WHERE not escaped, M3 f-string identifiers, M4 old deps, M5 no gates, M6 RFC traces
(`dev_rfc.log`, e.g. 5.6 MB in `UPS\(2) PURCHASE\`), M7 sys.path injection, M8 hard-coded paths.
**Parked by the owner** until the portal's final stages: the 10 Dec pipeline-security concept (SNC, PG roles
etl_loader/transform/bi_reader/portal_preview, DB per client, vault, row-count/control-total reconciliation, Python
3.8 EOL → 3.11+, PyRFC unmaintained). Data masking: wanted, approach undecided. The kit's `guardrails.json` blocks
psycopg2 and SQL in code — needs an ADR before adopting.

---

## 13. EVA merge (in progress, 16 Dec)

The portal is being merged into **EVA** (ESS's Enterprise Value Accelerator) as an Action Agent with runtime
`connector`, in the owner's local EVA copy `C:\Users\Admin\Downloads\EVA-Frontend-eva-prod\EVA-Frontend-eva-prod\`.
Decisions: extraction logic unchanged; backend stays Python FastAPI behind EVA; the **EVA Connector hosts the Python
extractor + RFC library as a sub-process** (never ported to .NET); JSON store stays for now (one per EVA company);
super users see all companies; old portal keeps running until EVA sign-in; inside EVA the portal must look native and
hide internals. Built (220 files): `sapIntegration_backend\` (engine copied byte-identical into `engine\`,
`tools\check_engine.py --source`), `evaChatbot_backend\src\agents\sap-integration\` (licence, grants, proxy, super
users), `evaChatbot_frontend\src\components\agents\sap-integration\`, doc `docs\AGENTS_SAP_INTEGRATION.md`. Trial on
the PC passed for ECC and S/4HANA. Open O1–O7 (PG location, where transforms run, RFC SDK on connector, schedule
location, connection-test CLI, engine copy sync, super-user table), sealed-secret flow, .NET connector module (EVA team).
**Any engine change in PICFARE FINAL must be copied to the EVA `engine\` (hash check).** Port change to 8010 applies
only to PICFARE's portal. Doc: `claude/portal-eva-alignment.md`.

---

## 14. Testing

| Suite | Command / needs |
|---|---|
| Backend | `portal\backend`: `..\..\venv\Scripts\python -m pytest -q` (pytest not installed in the venv by default: `pip install pytest httpx`); PG tests need `TEST_PG_DSN` (with `port=5432`), `TEST_PICFARE_ROOT`, `TEST_CATALOGUE` |
| Extractor | `venv\Scripts\python -m pytest extractor\tests` with `TEST_PG_DSN` |
| Query tool | its own tests (demo SAP + PG) |
| Frontend | `npm test` (vitest), `npm run typecheck` |
| UPS ZGR | `validate_zgr_ups.py` against the SAP Excel |

---

## 15. Open work and next steps (as of 18 Dec 2026)

**Waiting on the owner**
1. Start the API on **8010** and confirm the portal works end to end.
2. Add `UPS_*` lines to `.env`; delete old root copies of the 4 UPS files.
3. Rerun ZGR extraction + `validate_zgr_ups.py` (check RBWS withholding tax and Vendor Bill No.).
4. Run `zgr_vendor_bill_check.sql` and paste the output.
5. Unfiltered SAP ZGR export 01–07 Sep 2026 (Quality Pend., weights, heat/mill, Operation).
6. Sources for PO Logics, CBM, Gross Weight, Refrence Invoice No from the UPS SAP team.
7. Schedule times for the 38 transactional pipelines (first runs are heavy full loads from 01-01-2025).
8. Picfare finance confirmations: FSV choice (JB01 / SA15 / JGCA), unassigned accounts, CJ31 department mapping.

**Engineering backlog**
- Run and validate the 38 pipelines against legacy tables (counts, EXCEPT on keys); start with FBL3N ECC.
- Vendor master pipeline: add missing ADR2/ADR6 columns, full run, compare with XK03.
- Pipelines built from MCP1/VF05N templates before 08 Dec: run Check.
- Step 5 redesign; auto key chains for renamed fields (ADRNR→ADDRNUMBER, PSPNR→PSPHI); read unfiltered anchors once
  per run instead of per period.
- DB switch-over (`PostgresRepository`, importer gaps); JSON store backup.
- UPS in the portal: UPS metadata registry + client/connection.
- Query Tool later items: history, Excel/CSV download, date filters, starting-table choice, "Advanced" units.
- Security quick wins (§12) when the owner un-parks them; data masking design.
- Code clean-up per the redundancy audit (only when the owner allows).
- Update `portal\backend\README.md` for port 8010.

---

## 16. Project docs (claude.ai Project "Picfare SAP")

| Doc | Content |
|---|---|
| `claude/picfare-codebase-knowledge-transfer.md` | **This document** |
| `claude/sap-integration-portal.md` | Portal checkpoint 10 Dec (detailed feature history) |
| `claude/portal-pipelines-transactional.md` | The 38 pipelines (15 Dec) |
| `claude/portal-eva-alignment.md` | EVA merge decisions and build |
| `claude/sql-query-preview-tool.md` | Query preview tool v2 |
| `claude/picfare-codebase-overview.md` | Owner's scripts overview (27 Nov) |
| `claude/picfare-redundancy-audit.md` | Redundant code audit |
| `claude/picfare-security-review.md` | Security review vs ESS kit |
| `claude/picfare-etl-eva-config-design.md` | Earlier EVA_CONFIG-driven ETL design |
| `claude/coois-eva-config-report-model.md` | COOIS report model |
| `claude/hana-finance-acdoca-validation.md` | ACDOCA FBL*N validation |
| `claude/hana-chart-of-accounts-fsv.md` | CoA + FSV |
| `claude/cj31-budget-replication.md` | CJ31 budget |

---

## 17. Change history (short)

| Date | Change |
|---|---|
| 27 Nov | Codebase overview, redundancy audit, security review, EVA_CONFIG ETL design |
| 16–17 Nov | HANA ACDOCA FBL*N validated; CoA + FSV (HANA, ECC) |
| 30 Nov–10 Dec | Portal built: UI, API, generic extractor, auth, registries, transformations, templates, wizard, Query Tool (see `sap-integration-portal.md` §9) |
| Dec | Incremental engine (`incremental.py`) + VA05/VF05N incremental; portal incremental pipelines; sales pipelines |
| ~11–14 Dec | Scheduler + e-mail alerts; Windows task "SAP Portal API" |
| 15 Dec | 38 transactional pipelines from the frontend; 3 custom templates; T-code regex fix (F.01) |
| 16 Dec | EVA merge: contract, backend, frontend in the EVA codebase; trial on PC |
| 17–18 Dec | SMTP fixed (verify off, sender = user); report tables in staging schema (tick box); Query Tool Check = registry only; UPS folder + `connections.py` UPS profile; ZGR fixes (bad-key bisection, RBKP XBLNR, RBWS, 49 cols) + validator (194/194 rows); portal API moved to port 8010 |
