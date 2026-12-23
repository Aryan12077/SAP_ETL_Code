# SAP Integration Portal — Codebase Checkpoint

Checkpoint date: **10 Dec 2026**. Project: **PICFARE** (client Picfare; SAP ECC and SAP S/4HANA → PostgreSQL).
Root folder on the developer PC: `D:\ARYAN GUPTA OLD LAPTOP BACKUP\PROJECTS\Picfair\PICFARE FINAL\`
(below, paths are relative to `PICFARE FINAL\`).

This file is a hand-over for anyone (person or LLM) continuing the work: what exists, how it fits together, the
rules the owner set, what was decided and why, and what is still open. Read sections 1–4 first.

---

## 1. What the portal is

A web portal that lets users configure **SAP → PostgreSQL extraction pipelines** without editing Python, and
build **report tables** in PostgreSQL from the extracted staging tables with SQL.

```
SAP ECC / S/4HANA ──RFC (BBP_RFC_READ_TABLE / RFC_READ_TABLE)──► staging (sap_stg_ecc / sap_stg_hana, all TEXT)
        ▲                                                                        │
        │ generic extractor (extractor\extractor.py), driven by the pipeline      │ transformation steps
        │                                                                        ▼ (one SELECT each)
   Portal (React UI + FastAPI) — clients, connections, pipelines,        report tables (bi_hana / bi_ecc / any schema)
   SQL templates, transformation steps, runs, logs, users
```

- Multi-client (Picfare is the first client). Each client has SAP connections (ECC or S/4HANA) and PostgreSQL
  connections.
- A **pipeline** = which SAP tables, which columns, filters, key chains between tables, load strategy, target
  staging schema/table names, schedule.
- A **run** = the generic extractor reads SAP and loads staging; then the pipeline's **transformation steps**
  (SQL) rebuild the report tables.
- **SQL templates** = the PICFARE report queries (FBL3N, COOIS, IW39, masters …) with SAP tables written as
  placeholders (`{{BSEG}}`), usable by any pipeline.

## 2. Owner's rules (keep them)

1. **Existing ECC/HANA extraction scripts stay unchanged** unless the owner explicitly asks (he has asked for:
   the metadata scripts' `SAP_TABLES`, `MASTERS\sap_budget_master.py` (new), `MASTERS\sap_vendor_master.py`).
2. **Keep ECC and HANA scripts separate** (one per system), not one generalised script.
3. **Minimise SAP load:** no RFC at design or validation time. Table lists, fields, keys and texts come from the
   PostgreSQL **metadata registry**; T-codes from the **T-code registry**.
4. **Staging tables are truncated and reloaded, never dropped.**
5. **Secrets:** passwords never stored in the JSON store or logs — only `secretRef` (`env:NAME` or Windows
   Credential Manager service `PICFARE-Portal`). Activity log scrubs them. Do not write `.env*` files remotely.
6. **Predefined SQL templates never change in the portal**; users' changes become **custom templates**.
7. Template **visibility**: a user sees only their own custom templates; admins see all (all clients); others
   only if an admin shares it.
8. SAP fields are always shown **business name first**: *Client (MANDT)*.
9. Masters: no date window, "Entire table" option, wide-table and personal-data warnings.
10. UX: SQL editor fits the page (expand to full window, Save/Close there); data preview shows the **top 10
    rows** in a panel over the page (like Azure Data Factory), not at the bottom; errors are copyable.
11. Version rule when several copies of a query exist: `_new` first, then highest `_vN`, then
    updated/final/newest.

## 3. Folder map

| Path | What |
|---|---|
| `connections.py` (root) | Central SAP/PostgreSQL connections (.env, DLL paths). Import it **before** pyrfc/psycopg2. `get_sap_connection(system)`, `get_postgres_connection()`, `get_postgres_schema(system)` |
| `ECC\`, `HANA\` | Owner's per-system scripts: module folders `(1) SALES … (5) PRODUCTION & MAINTENANCE`, `MASTERS\`, `HR\`, `POSTGRES QUERIES\` (report SQL, e.g. `Postgres Queries Masters\`) |
| `ECC\ECC_metadata_extraction.py`, `HANA\HANA_metadata_extraction.py` | Fill the **metadata registry** (`sap_stg_ecc.sap_ecc_metadata`, `sap_stg_hana.sap_hana_metadata`) from DD03L/DD04T for the tables in `SAP_TABLES` |
| `sap_sql_query_preview.py` (root) | **SQL query preview tool** (v2): previews a query on a capped live SAP sample (CLI, and the engine behind the portal's SAP Query Tool) |
| `sap_tcode_extractor.py` (root) | Fills the **T-code registry** (`sap_ecc_tcode_metadata` / `sap_hana_tcode_metadata`) from TSTC/TSTCT; run with `SAP_SYSTEM=ECC` / `HANA` |
| `extractor\` | **Generic extractor** used by every portal pipeline (`extractor.py`, `run_extractor.bat`, `tests\`) |
| `portal\frontend\` | React 18 + TypeScript + Vite UI (plain CSS, no UI framework) |
| `portal\backend\` | FastAPI API (`portal_api\`), JSON store (`data\portal_store.json`), DB design (`db\`), tests |
| `portal\start_portal.bat` | Starts API and UI in two windows |
| `portal\docs\API.md`, `portal\docs\EVA_CONFIG_MAPPING.md` | REST contract; mapping to EVA_CONFIG |

### Backend (`portal\backend\portal_api\`)
| File | Role |
|---|---|
| `main.py`, `routes.py` | FastAPI app and routes (`/api/v1/...`), permission checks |
| `models.py` | Pydantic inputs (`PipelineInput` incl. `report`, `templateId`; `TableConfig.allColumns`; `TemplateInput` incl. `pipelineFilters`, `rebase`; `ShareInput`) |
| `portal.py` | Main service: clients, connections, pipelines, validation context, runs |
| `services/validation.py` | Server-side pipeline validation (mirrors `frontend/src/state/validation.ts`) |
| `services/table_rules.py` | Masters / Entire table / wide-table / personal-data / template-requirement rules (mirrors `frontend/src/state/tableRules.ts`) |
| `services/runner.py` | Runs: writes `data/runs/<execution>.json`, starts `python -u -m extractor.extractor --run-file … --events`, parses `@@EVENT` lines, then runs transformation steps |
| `services/sqltext.py` | Placeholders, single-SELECT safety check, **column detection** (`detect_columns`), conversion of hardcoded staging names to `{{TABLE}}` |
| `services/transforms.py` | Templates (predefined/custom, sharing, seed/sync), steps, check, preview, run |
| `services/tcodes.py` | T-code search across both registries |
| `services/query_tool.py` | SAP Query Tool: runs `sap_sql_query_preview.py` as a subprocess (connections file with secret refs only) |
| `sql_templates/` | `templates.json` + one `.sql` per predefined template (46) |

### Frontend (`portal\frontend\src\`)
| File | Role |
|---|---|
| `api/types.ts`, `api/http.ts`, `api/mock/*` | `ApiService` interface; HTTP implementation; in-browser demo backend (`mockService.ts`, `sqlTemplates.json`) |
| `types/domain.ts` | Shared types |
| `state/wizard.ts` | Pipeline draft helpers (`newTableConfig`, `renumber`, `TCODE_HINTS`, `suggestPrefix`) |
| `state/validation.ts`, `state/tableRules.ts` | Client-side validation and rules (mirrors of the Python) |
| `lib/reports.ts` | Report picker: `buildReports`, `templateFor`, `applyReport`, `applyTemplateTables` (prefill + key chains + unit filter), `chainVia` |
| `lib/transforms.ts` | `addMissingToPipeline` (adds tables/columns a step needs) |
| `lib/fieldLabel.ts`, `components/FieldSelect.tsx` | "Business name (TECHNICAL)" labels and searchable field picker |
| `pages/wizard/PipelineWizard.tsx`, `pages/wizard/Steps.tsx` | 6-step pipeline wizard |
| `pages/transforms/*` | SQL Templates page, Use-template page, SQL editor page, pipeline Transformations tab |
| `pages/QueryTool.tsx` | SAP Query Tool page: editor, result overlay (`ResultOverlay`), `SaveTemplateDialog` |
| `components/transforms/*` | `SqlEditor` (fill mode), `PreviewPanel` (overlay preview), `ResultGrid`, `RequirementsTable`, `SqlDiff`, `ShareTemplateDialog` |
| `components/ui/index.tsx` | UI kit; `Alert` (error alerts get a **Copy** button), `CopyButton`, `copyText` |
| `components/TableBrowser.tsx`, `LoadStrategyEditor.tsx`, `ColumnSelector.tsx`, `ExecutionDetail.tsx` | Table search, per-table load/filters/key chain, column picker (Entire table), run detail |

## 4. How to run

- **Python:** PICFARE venv is **Python 3.8.0**. Backend pins: fastapi <0.125, pydantic <2.11, uvicorn <0.34,
  keyring, PyYAML. PyRFC 3.3.1.
- **API:** `portal\backend\run_api.bat` (127.0.0.1:8000). `run_api.bat fake` = stand-in SAP/PostgreSQL.
  Restart the API after changing templates (predefined templates sync at start, ≈0.5 s).
- **UI:** `npm run dev` (mock/demo backend, always demo admin), `npm run dev:live` (`vite --mode live` →
  `VITE_API_MODE=http`, proxy `/api` → `127.0.0.1:8000` with `xfwd`), `npm run dev:live:lan` (listen on LAN).
- **First start:** "Create the first administrator"; client PICFARE and 3 connections are created from the
  PICFARE `.env` (ECC 192.168.2.241, HANA 172.18.142.14, PostgreSQL 127.0.0.1) with `env:` secret refs.
- **Extractor CLI:** `extractor\run_extractor.bat --pipeline <id> [--dry-run] [--fake-sap] [--live-metadata]
  [--tables …] [--date-from/--date-to]`.
- **Tests:**
  - backend `pytest` (62 run + 5 that need the PICFARE metadata / T-code scripts; PostgreSQL ones need
    `TEST_PG_DSN` incl. `port=5432`; also `TEST_PICFARE_ROOT`, `TEST_CATALOGUE`),
  - extractor `pytest` (26, needs PostgreSQL),
  - query preview tool: 19 tests (demo SAP + PostgreSQL),
  - frontend `npm test` (vitest, 20) and `npm run typecheck`.

## 5. Data and storage

- **Interim store:** `portal\backend\data\portal_store.json` — clients, sapConnections, pgConnections, pipelines,
  pipelineVersions, executions, logs, users, sessions, activity, sqlTemplates, transformations. Run files in
  `data\runs\`.
- **Staging:** schema per system (`sap_stg_ecc` / `sap_stg_hana`, from `STAGING_SCHEMA_<SYS>`); table
  `stg_sap_<prefix>_<sap table lower>`; every column TEXT + `load_ts` + `extraction_id`; column names lower case,
  `/` and `-` → `_`. Prefix defaults to the pipeline's T-code / name (e.g. `stg_sap_xk03_lfa1`).
- **Report tables:** default schema `bi_hana` / `bi_ecc` (any schema allowed except `sap_stg_*`; names
  `stg_sap_*` refused). `CREATE SCHEMA IF NOT EXISTS` before writing.
- **Database design for later** (`portal\backend\db\`): `10_portal_tables.sql` (EVA_CONFIG schema:
  Extraction_Client/Connection/Pipeline/Pipeline_Table/Pipeline_Version/Run/Run_Table/Run_Batch/Run_Log/Watermark/
  Metadata_Cache, Portal_User/Session/Activity (append-only trigger), Transform_Template/Template_Share/Step/
  Step_Version), `19_portal_tables_rollback.sql`, `import_json_store.py`, `DATABASE_ARCHITECTURE.md`. Requires
  `01_migration_report_master.sql` first. Not switched on yet (still JSON store). Columns added along the way:
  `Extraction_Pipeline."Report_Name"`, `"Template_ID"`; `Extraction_Pipeline_Table."All_Columns"`;
  `Transform_Template` Template_Kind, Owner_User_ID, Client_ID, Base_Template_ID, Base_Version, Copied_From_ID,
  Shared_With_All, Report_Name, Pipeline_Filters_JSON; `Metadata_Source` CHECK allows 'registry'.

## 6. Features

### 6.1 Sign-in, roles, activity log
- httpOnly cookie, 12 h session, PBKDF2 passwords, lockout 5 failures / 5 min.
- Roles: **admin** (everything + users, clients, template sharing, activity log), **superuser**
  (create/alter/delete/execute), **user** (view only unless given flags → shown as "User (custom permissions)").
  Flags set only in Administration → Users & permissions. API enforces, UI hides, refusals logged as *denied*.
- Clients are admin-only; the wizard only selects an existing client.
- Activity log (append-only): sign-ins, failures, all changes, sharing, tests, runs, refusals, with user/time/IP
  (X-Forwarded-For only via `PORTAL_TRUSTED_PROXIES`, default 127.0.0.1/::1). All lists paginated.

### 6.2 Metadata and T-code registries
- Table search, fields, types, keys, texts from the metadata registry. No RFC. Settings shows counts/last sync.
- Missing table at run time → `TABLE_NOT_IN_REGISTRY` (add to `SAP_TABLES` in **both** metadata scripts, rerun).
- `SAP_TABLES` additions so far: 43 report tables (T880, ACDOCA, MATDOC, PMCO, S022, T003P, Z-tables …), 11 PS
  budget tables (PROJ, PRPS, BPGE, BPJA, BPPE, RPSCO, COOI, BPBK, BPEG, BPEJ, BPEP; COEP was already there), the
  owner's own additions (e.g. COBRB), and 7 vendor tables (ADR2, ADR6, BNKA, TIBAN, T077Y, TSAD3T, T052U).
- T-code search ≈0.2–0.3 s over 2 × 150,000 rows; **SAP T-codes** page with **+ Pipeline**.

### 6.3 Pipeline wizard (6 steps)
1. **Client & pipeline** — client, name, functional module, **"What do you want to build?"** (report picker:
   the module's reports, each listed once with ECC / S/4HANA badges; "Custom templates"; **Other / start blank**
   shows the free T-code search). Picking a report sets T-code, module, unit type and suggests
   `<report>_pipeline`. Choosing Masters → unit None, one window. Changing report with tables asks to replace.
2. **SAP source** — system + connection; each system card says whether the report has a template for it.
3. **PostgreSQL target** — connection, staging schema, naming prefix.
4. **Tables & columns** — with a report: tables filled automatically from the template (registry only):
   only the columns the SQL uses + key; `SELECT *` → Entire table; template **pipeline filters** added
   (COOIS/MCP1 ECC `AUFK.AUTYP`, ZPACKPER `MATDOC.BWART`); **key chains** set where a child's first business
   key (MANDT/SPRAS/LANGU skipped; ISTAT↔STAT) is read by an earlier table (e.g. JEST ← AUFK.OBJNR);
   anchors ordered first; unit filter (`BUKRS`/`WERKS` IN units) added to anchors that have the field.
   Template chips (✓ table · n cols) jump to the table; "Selected tables (n) — All as per the template …";
   "added by you" badge; **Re-apply template**; "Add more tables" (search) below. Per table:
   **Choose columns / Entire table**; warnings (never blocking): *wide table* (≥ 3 RFC passes, 480-byte
   budget, same math as extractor `plan_chunks`), *personal data* (KNA1, LFA1, bank/address/BP/user/HR tables
   and fields like bank, tax, VAT, phone, e-mail, birth date).
5. **Load strategy** — organisational unit (plants / company codes / none) + values, Date from/to, split
   (none / 15-day / monthly), language, schedule; box **"Where these values apply"** (which filters use units
   and dates, button to add the unit filter to anchors with the field, date-field picker → BETWEEN filter);
   per table: full load (truncate & reload), **Driven by parent table** (key chain; parent field and child field
   can differ), filters (literal or pipeline value). Masters hide dates unless a filter uses them.
6. **Review & save** — validation, Save as draft / Save and activate; for new template-built pipelines
   "Add <report> to Transformations" (creates the step).

Rules: pipeline-wide values (units, dates, language) filter **only** tables whose filters reference them;
chained tables read only the parent's keys (IN batches). "Anchor" = any table without a parent.

### 6.4 Generic extractor (`extractor\extractor.py`)
- Driven entirely by the pipeline JSON. Fixed-width parsing, key-based chunk merge for wide tables, key scans
  with key windows (no ROWSKIPS), integrity checks, IN/OR option groups, BBP_RFC_READ_TABLE → RFC_READ_TABLE
  fallback, ADD COLUMN IF NOT EXISTS, one transaction per table, period batches + optional CALL procedure.
- Periods only when a filter uses the date window (otherwise each table read once).
- Entire table: every readable registry field at run time (STRG/RSTR/SSTR/LCHR/LRAW/GEOM skipped and logged).
- Retries: DATA_BUFFER_EXCEEDED → smaller chunks; reconnect with growing delays; RFC call timeout
  `RFC_TIMEOUT_S` (900 s). **SAP memory dumps** (`TSV_TNEW_PAGE_ALLOC_FAILED` and similar) during the key scan →
  the scan is split into key ranges by the next character of the first key field (recursive, max depth 14), with
  reconnect; if it still fails, hint to filter or chain the table. Incremental/append: refused (NOT_SUPPORTED).

### 6.5 Runs
- **Run now** → extraction, then active transformation steps in order (run stays "running", phase transform).
  "Transformations only" reuses existing staging. Cancel supported; runs orphaned by an API restart are marked
  failed. Execution detail shows tables (rows, duration, errors with Copy) and step results.

### 6.6 Transformations and SQL templates
- Placeholders: `{{SAPTABLE}}` (upper case) → staging table of this pipeline, else of another pipeline of the
  same client + SAP system + PostgreSQL target; `{{param}}` (lower case) → literal (e.g. `{{language}}` default E).
- A **step** = one SELECT → report table rebuilt each run (`<table>__build`, optional unique-key check, swap in
  one transaction; failure keeps the old table) or a view. One step per output table. Steps keep their own SQL
  copy (pinned template version) and the last 20 versions; "Template vN available" → Load into editor.
- **Check** = tables/columns the SQL needs vs. real staging (through the registry): ready / not loaded /
  columns missing / not extracted. **Add missing columns to the pipeline** (in the preview panel's Checks tab and
  on the Use-template page) extends the pipeline; then **Run now** so staging gets the columns.
- **Preview** = read-only transaction, 30 s, first 10 rows (10/50/100 selectable), always rolled back, shown in
  an overlay panel (Data / Columns / Checks, Esc to close). Fails with "relation … does not exist" until the
  pipeline has run once.
- **Editor** fits the window; **Expand** opens it full-window with staging tables, Check, Preview, Save, Close.
- **Templates:** predefined (files, read-only, synced at start; changed file → new version) vs custom
  (owner, client tag, base template shown side by side + diff; identical-to-base refused `SAME_AS_BASE`;
  sharing by admin `PUT /sql-templates/{id}/sharing`; base changed → "Mark as reviewed" `rebase`).
- **Column detection** (`sqltext.detect_columns`) handles aliases (incl. one alias reused for several tables),
  `{{X}}.col`, `FROM {{X}} UNION …`, and the WHERE/GROUP BY/ORDER BY of single-table CTEs up to the closing
  parenthesis (nested parentheses skipped, string literals ignored). Non-fields are dropped later via the registry.

### 6.7 Predefined template library (46) — `portal\backend\portal_api\sql_templates\`
- 7 shared templates from `Postgres Queries Masters` (company, currency [S/4HANA only], customer, financial
  year, location and material masters; inventory ageing) + **vendor master** (written for the portal, see 7.2)
  + 19 ECC and 19 S/4HANA report queries: Finance (asset register,
  chart of accounts + FS version, FBL1N/3N/5N — HANA versions on ACDOCA, P&L), Sales (VA05, VF05N), Purchase
  (ME2M, goods in transit), Inventory (MB51, MB52, MB5B), Production (COOIS, MCP1, ZMPRODR summary + detail,
  ZPACKPER, ZPRODR, ZWEFF), Maintenance (IH01, IH08, IW29, IW38, IW39), PGMI material hierarchy. **34 reports**
  in the picker (`report` groups ECC/HANA versions).
- Only staging names changed from the source files (token-for-token verified). Exceptions: ZPACKPER copies read
  one MATDOC/AFPO staging table; P&L reads GLT0 with params `reporting_year`/`comparison_year`; IH01 ported from
  SQL Server (one recursive member); ZMPRODR split in two. Hardcoded selections in the queries were kept.
- `templates.json` fields: id, file, name, report, module, tcode, grain, description, systems, outputTable,
  params, source, optional pipelineFilters.

### 6.8 SAP Query Tool (09–10 Dec 2026) — test a query without running a pipeline
- Sidebar **Workspace → SAP Query Tool** (`/query-tool`, `pages/QueryTool.tsx`), between SQL Templates and SAP
  T-codes. A **generic** query tool: the query alone decides the result. Settings: SAP connection (RFC), **SAP rows
  per table** (20/100/500/1000, read from each starting table) and **Show rows** (10/50/100). Company codes / plants
  were **removed from the page on 09 Dec** (owner's decision: first-time users just write a query); the API still
  accepts `companyCodes` / `plants` (page sends `[]`) so they can return later as an "Advanced" option. Simple WHERE
  conditions in the query (`w.WERKS = '1101'`, `k.BUKRS IN (…)`) are still pushed to SAP.
- Query input: write / paste, **Load template** (filtered by system; shows "from template X"), **Open .sql**
  (≤ 200 KB), Clear. `{{param}}` inputs appear under the editor (language defaults to E). PostgreSQL target selectable
  (the client's connection by default). Last query and settings kept in the browser (localStorage).
- **Editor** (fixed 10 Dec): fixed-height pane (`clamp(260px, 46vh, 640px)`, drag the bottom edge to resize), SqlEditor
  in `fill` mode so line numbers and text scroll together. Before, a pasted long query grew the line-number gutter past
  the capped textarea and the numbers no longer matched the text.
- **Check query** (create/alter/execute permission): `--plan` — query checks + read plan, no SAP data.
  **Run preview** (execute permission; activity `querytool.preview` with tables/rows/RFC calls): capped live SAP
  sample → temporary tables → query → rolled back. Ctrl+Enter runs the preview.
- **Result overlay** (like the transformation preview): opens over the page on Check / Run preview; header = title,
  Rows 10/50/100 (reruns), Refresh, close (Esc / click outside); a "demo" badge in fake mode. The "Preview ran · table
  rows · calls" status line was **removed from the overlay header** (owner: it repeats the tabs). Tabs: **Data**,
  **SAP tables** (role start/joined/separate, link, filters, fields, rows read, "Show rows read"), **Checks**
  (errors with line number + Copy). After closing, the page footer shows a one-line summary + **Show last result**.
- **Save as template** (create permission; button on the page and in the overlay footer after a successful preview):
  dialog with name, module, T-code, description, report table name (default from name), SAP systems (default: the
  tested one; warning if both ticked). Saves a **custom SQL template** via the existing `POST /sql-templates`
  (`PUT /sql-templates/{id}` when updating). The SQL saved is the tool's **`templateSql`**: SAP tables written as
  `{{TABLE}}` (staging names and plain names converted), `{{param}}` kept (default = value used), trailing `;` and
  notes dropped. Loaded from an own custom template → choice "Update “X” (new version)" / "Save as a new template";
  loaded from a predefined one → saved with `baseTemplateId` (SAME_AS_BASE if unchanged). Warns when the query filters
  `MANDT = …`. The template then appears under SQL Templates and in the pipeline wizard's report picker.
- Backend: `GET /api/v1/query-tool/connections`, `POST /api/v1/query-tool/run` (`QueryToolInput`: sapConnectionId,
  pgConnectionId?, sql ≤ 200 KB, mode check|preview, rows 1–1000, sampleRows 1–5000, companyCodes/plants
  `^[A-Za-z0-9_/-]{1,10}$`, params). `services/query_tool.py` runs **`PICFARE\sap_sql_query_preview.py`** as a
  subprocess (like the extractor): writes `data/query_tool/<id>.connections.json` (secret **references** only) +
  `.sql`, reads the JSON report, deletes the files. Override the tool path with `PORTAL_QUERY_TOOL`. Fake gateway mode
  → `--fake-sap`; `PORTAL_SQL_GATEWAY=none` → `--sap-only` (no query run). Restart the API after changing the tool.
- The tool itself (v2; project doc `claude/sql-query-preview-tool.md`): registry metadata (DD03L fallback),
  join-driven key chains, safe filter push-down, extractor reader (fixed width, BBP→RFC, chunks, IN→OR, memory
  split), limits (60 s/call, 300 s, 300 calls), lock per SAP system, audit `logs\sql_preview.log` (portal user in
  `--run-by`), exit codes 0/2–9. CLI: `--system`, `--pipeline`, `--connections-file`, `--plan`, `--sap-only`,
  `--table`, `--excel`, `--json`, `--run-by`. Added 09–10 Dec:
  - **Plain SAP table names** after FROM / JOIN (`FROM T001W AS w`) are read as SAP tables when the metadata knows
    them and no CTE has that name (info check `PLAIN_TABLE_NAMES`).
  - **Non-SQL characters** `≤ ≥ ≠` and curly quotes → error `UNICODE_CHARACTER` with line number (copy-paste from
    Word / Outlook / chat).
  - **Client conditions** (`MANDT = '800'`) are never pushed to SAP (RFC reads the logon client); they stay in PostgreSQL.
  - JSON report carries `templateSql` / `templateTables` (for Save as template) and a per-table `sample`.
- Tests: tool 19 (`tests` next to the tool's test root), backend `tests/test_query_tool.py` (6; preview needs
  `TEST_PG_DSN`, tool found via `TEST_PICFARE_ROOT`), frontend typecheck + 20 vitest; browser runs of paste / overlay /
  save / update on demo SAP.
- Observed on S/4HANA (plant master query, 09 Dec): T001W 19, T001K 19, ADRC 17, T001 4, T005T 2, T005U 9 rows,
  **J_1BBRANCH 0 rows** (business places, used mainly for India GST / Brazil — likely not configured at Picfare, so
  the business place name column stays empty).
- Later (agreed to postpone): saved query history, pipeline-based preview from the page, Excel/CSV download,
  date filters, choosing the starting table, expand-editor mode, optional "Advanced" company codes / plants.

## 7. Work outside the portal (owner's codebase)

### 7.1 CJ31 department-wise project budget (S/4HANA validated 07 Dec 2026)
- Portal pipeline `budget_pipeline` (Finance) → `sap_stg_hana.stg_sap_cj31_<table>`: BPGE, BPJA, BPBK, BPEG,
  BPEJ, BPEP, PRPS, PROJ (Entire table). CSKS/CSKT/COBRB to be removed (not usable).
- Script `ECC\MASTERS\sap_budget_master.py` and `HANA\MASTERS\sap_budget_master.py` (pattern of
  `sap_chart_of_accounts.py`): PROJ (anchor) → PRPS by PSPHI → BPGE/BPJA/BPEG/BPEJ/BPEP by OBJNR (projects PD… +
  WBS PR…) → BPBK by BELNR; writes the same `stg_sap_cj31_*` names; `.env` `BUDGET_COMPANY_CODES`,
  `BUDGET_PROJECTS`, `KEY_CHUNK_SIZE`.
- Queries `POSTGRES QUERIES\Postgres Queries Masters\cj31_budget_project_wise.sql` and
  `cj31_budget_department_wise.sql` in both folders (schema per system). Picfare codes: LEDNR 0002, VERSN 000,
  WRTTP 41/KBUD original, 45 released, 10 planned; UGX 0 decimals → ×100; totals from level-1 WBS only;
  department derived from PROJ.POST1 (mapping Weaving vs Processing **to be confirmed with Picfare**).
  ECC versions not validated yet. Details: project doc `claude/cj31-budget-replication.md`.

### 7.2 Vendor (supplier) master (08 Dec 2026)
- Built from the XK03 / BP supplier screens. Grain: **vendor × company code**. Uses classic tables that exist on
  ECC and S/4HANA: LFA1, LFB1, LFBK, ADRC, ADR2 (mobile = R3_USER 2/3), ADR6, BNKA, TIBAN, T042Z, T052U, TSAD3T,
  T077Y, T005T, T005U. Output: name/title/search terms, account group (+text), customer link, authorization
  group, group key, plant, tax/VAT, address (+ district, region, country, valid from/to), phone/extension,
  mobile, fax, e-mail (default flag), blocks, deletion flag, reconciliation account, payment terms (+text),
  payment methods (+texts), payment block, double-invoice check, clerk, previous account, first bank account
  (bank name, SWIFT, IBAN, holder) + number of accounts, created on/by.
- Portal template `vendor_master.sql` (param `language`, default E). Codebase versions:
  `MASTERS\sap_vendor_master.py` (rewritten in the chart-of-accounts pattern, 14 passes, chains LFA1 → LFB1/LFBK,
  ADRNR → ADRC/ADR2/ADR6, BANKL → BNKA, BANKN → TIBAN, ZTERM → T052U; `.env` `VENDOR_COMPANY_CODES`,
  `VENDOR_LANGUAGE`; staging `stg_sap_vendor_master_*`) and `POSTGRES QUERIES\Postgres Queries Masters\
  vendor_master.sql` (both systems, no language filter). Vendors without LFB1 rows are excluded.
- **Portal pipeline `vendor_master` (pl_1e4f1b14cbd9, S/4HANA, staging `stg_sap_xk03_*`) state at checkpoint:**
  version 1; ADR2 lacks R3_USER, FLGDEFAULT and ADR6 lacks FLGDEFAULT → step failed `column "r3_user" does not
  exist`. Fix: Edit → step 4 tick those columns (or Checks → Add missing columns) → Save and activate → **Run now**
  (full run, not transformations only). ADRC/ADR2/ADR6 are unchained (read all 20,929 addresses); optional: chain
  ADRC ← LFA1 (ADRNR → ADDRNUMBER), ADR2/ADR6 ← ADRC.ADDRNUMBER.

## 8. Results seen on the owner's systems
- S/4HANA runs: T001 69 rows, KNA1 677, MARA 51,943 / MARC 236,598 / MARD 96,864 in 16 min.
- 12 MARA numbers in client 500 end with a non-breaking space (kept; `replace(matnr, chr(160), '')`).
- ECC: company master pipeline + template → `portal_ecc.company_master` 24 rows (after removing a test filter
  `BUKRS = '1200'`).
- IW38 `production_pipeline` (before key chains) failed on JEST with `TSV_TNEW_PAGE_ALLOC_FAILED` (whole JEST
  read). Fixed by key chains + extractor split; that pipeline needs **Re-apply template** in step 4.
- Vendor master S/4HANA run: LFA1 771, LFB1 781, LFBK 324, BNKA 146, T005U 1,657, ADRC 20,929, ADR2 14,499,
  ADR6 2,218 rows in 23 s.

## 9. Change history (short)
| Date | Change |
|---|---|
| 30 Nov | UI built (mock backend) |
| 01 Dec | FastAPI backend; generic extractor; SAP connection test confirmed |
| 03 Dec | Sign-in, roles, admin, activity log; metadata + T-code registries; fixes (registry source, reconnect crash, RFC timeout) |
| 04 Dec | Transformations (steps, templates, check, preview, runs); business-name labels; predefined vs custom templates + sharing; 45-template library |
| 05 Dec | Masters wizard; extractor period fix; report picker (step 1) + template prefill; DB CHECK fix; editor fit + expand; preview overlay (10 rows) |
| 06 Dec | Copy buttons on errors; step-4 scroll fix; template chips + framing; key chains + unit filter in prefill; step-5 "Where these values apply"; extractor memory-split |
| 07 Dec | PS budget tables in metadata scripts; CJ31 scripts + queries |
| 08 Dec | Vendor master (template v2, scripts, queries, 7 registry tables); column detection fix for WHERE/ORDER BY (also MCP1 S022.SPTAG / CRHD.OBJTY / AFRU.STZHL, VF05N VBPA.POSNR); "Add missing columns" in preview Checks |
| 09 Dec | `sap_sql_query_preview.py` v2 (live-sample query preview); **SAP Query Tool** workspace (page + `/query-tool` API); company codes / plants removed from the page; plain table names, `≤`-character check, no client push-down |
| 10 Dec | Query Tool: editor fix for long pasted queries, result overlay (status line removed from its header), **Save as template** (custom template from the previewed query) |

## 10. Open points and next steps
1. **Vendor pipeline:** add the missing ADR2/ADR6 columns, full run, compare a few vendors with XK03.
2. **Pipelines built from MCP1 / VF05N templates before 08 Dec:** run Check on their steps (missing columns).
3. **Auto key chains for renamed fields** (ADRNR → ADDRNUMBER, PSPNR → PSPHI) — offered, not built.
4. **Step 5 redesign** (proposed, awaiting decision): per-table summary of what each table will read ("filtered
   by company code 1201 / only keys of AUFK / ⚠ whole table"), rename "anchor" to "Rows to read", drop the
   separate box.
5. **Extractor:** with a date filter and period split, every table is re-read in each period (anchors without a
   date filter too) — read those once per run (proposed, not built).
6. Key-chain caveat: a chain keeps only keys present in the chosen parent; if a query looks up a text table from
   two different tables, check the chain.
7. Validate portal staging against legacy tables (counts, EXCEPT on keys), then retire
   `sap_material_master_fixed.py`.
8. Rebuild the report pipelines from the picker and compare with legacy report tables (start FBL3N ECC).
9. Switch to the database (`01` → `10` → importer; add `PostgresRepository`; importer lacks
   users/sessions/activity/templates/steps).
10. Incremental loads (watermarks, typed staging, upsert).
11. Clearer Preview message when staging is not loaded yet; suggested date field per template.
12. Long-term secret store (Vault vs Credential Manager); optional SSO (AD/Entra).
13. `sap_tcode_extractor.py` pages TSTC with ROWSKIPS and stores `sap_language` as given ("EN" vs default 'E').
14. ZPRODR/ZMPRODR read dynamic TMG tables (ZCUSTOM_TAB.TMG_NAME); queries reference ZTMG_A only in comments.
15. Portal pipelines writing the same staging names as a legacy script replace that table's content.
16. Transformation SQL could still call side-effect functions not on the block list (only create/alter users
    can write steps).
17. **SAP Query Tool:** first run against the real ECC / HANA systems still to be reviewed by the owner (company
    master, plant master); the owner's plant query needs `≤` → `<=` and probably no `MANDT = '800'` filter before it is
    saved as a template.

## 11. Conventions for continuing work
- Change Python rules in `table_rules.py` / `validation.py` **and** their TS mirrors (`tableRules.ts`,
  `validation.ts`); tests use the same fixtures on both sides.
- New predefined template: add `.sql` + entry in `templates.json` (with `report`, `systems`, `module`, `tcode`,
  `outputTable`, `params`, `source`, optional `pipelineFilters`), regenerate the frontend mock
  `api/mock/sqlTemplates.json`, run `test_every_shipped_template_is_a_valid_placeholder_select`, update the
  report count test (`reports.test.ts`), restart the API. Make sure every table it reads is in both metadata
  scripts' `SAP_TABLES`.
- New owner-codebase extraction script: follow `MASTERS\sap_chart_of_accounts.py` (connections.py first,
  anchor probe BBP/RFC × IN/OR, DD03L field check, key-matched chunks, truncate-and-reload, never drop); ECC and
  HANA copies differ only in `SAP_SYSTEM`.
- Before overwriting a file on the owner's PC, check it has not changed since it was last read.
