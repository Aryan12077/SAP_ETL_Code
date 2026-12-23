# SAP → PostgreSQL Integration Portal

A multi-client configuration portal for the PICFARE SAP extraction framework. Users define extraction pipelines in the browser without editing Python:
- client
- SAP ECC or S/4HANA source
- PostgreSQL target
- tables and columns
- a full or incremental load strategy for each table

This folder is new. **No existing extraction script, orchestrator or SQL file was changed.**

```
portal/
  backend/             FastAPI portal API (Python 3.8, PICFARE venv) + db/ design for EVA_CONFIG
  frontend/            React 18 + TypeScript + Vite (no UI framework; plain CSS design system)
    src/api/           ApiService interface · http.ts (live) · mock/ (demo backend)
    src/types/         domain model = JSON contract
    src/state/         wizard model, validation rules, watermark rules (+ unit tests)
    src/components/    connection forms, table browser, column selector, load-strategy editor, execution view
    src/pages/         dashboard, clients, connections, pipelines, wizard, history, logs, settings
  docs/API.md          endpoint contracts for the Python backend
  docs/EVA_CONFIG_MAPPING.md   how a pipeline persists into EVA_CONFIG
  samples/coois_pipeline.json  sample payload: COOIS, 8 tables, 53 columns
```

## Pipelines built from a report template

- Step 1: **What do you want to build?** lists the reports of the chosen module (`src/lib/reports.ts`): the predefined templates grouped per report, so FBL3N appears once with its ECC and S/4HANA versions, plus the user's own and shared custom templates. **Other / start blank** keeps the free T-code search. Picking a report sets the T-code, the module, the organisational unit and a suggested name (`customer_master_pipeline`).
- Step 2: each system card shows whether the report has a template for that system; a missing one is flagged.
- Step 4: once the system is known, the wizard reads the template's tables from the metadata registry (no SAP call) and selects only the columns the SQL uses, plus the key. `SELECT *` tables are set to *Entire table*, and the template's pipeline filters (AUFK.AUTYP for COOIS/MCP1 ECC, MATDOC.BWART for ZPACKPER) are added. Tables have no key chain: the SQL does the joining. **Re-apply template** fills them in again. A different report in step 1 asks before replacing the tables.
- Warnings (never errors) when a template table, column or filter is missing: `templateIssues` in `src/state/tableRules.ts`, mirrored by `table_rules.template_issues`.
- Step 6 (new pipelines): **Add the report to Transformations** is ticked by default and creates the step from the template after saving.

## Masters wizard

- Step 4: each table has **Choose columns / Entire table**. Entire table extracts every column, including fields SAP adds later (after the metadata script is rerun); the column list is shown read-only. Tables with warnings show a count in the list.
- Step 4 warnings: *Wide table* (3+ RFC passes per block of rows) and *Personal data* (by table and by sensitive field). Rules in `src/state/tableRules.ts`, mirrored by the backend.
- Step 5: Masters pipelines show no date window or period split unless a table filter uses the dates; choosing Masters in step 1 sets unit *None* and *One window*.

## What the codebase review found, and how it shaped the design

| Finding | Design consequence |
|---|---|
| No frontend and no API exist | The frontend calls a typed service layer. Mock mode runs today; HTTP mode runs once the API in `docs/API.md` exists. |
| ECC **and** S/4HANA connect the same way: PyRFC to the ABAP app server (`connections.py`) | Both systems show RFC fields: host, sysnr, client, router, lang, user, password. The message server and HANA SQL (hdbcli) options are shown but disabled, because the backend reports them as not supported. |
| Loaders only truncate and reload; there is no watermark state | Incremental, append, upsert and soft delete can be configured and saved as drafts. Activation is blocked until `GET /capabilities` reports them supported. |
| Extractors chain keys from parent to child (AUFK → AFKO …) | Each table has a "Driven by parent table" setting (key chain) and value-only filters. No SQL text is stored. |
| EVA_CONFIG report model (`Extraction_Report_Master`, `Config_JSON`) | The payload maps 1:1 to that model (see `EVA_CONFIG_MAPPING.md`). |
| Plain-text secrets found in the EVA_CONFIG dump | Passwords are write-only through the API, and the UI never receives them. |

## Run it

Requirements: Node.js 18+ (tested with 22).

```bash
cd portal/frontend
npm install
cp .env.example .env.local        # VITE_API_MODE=mock by default
npm run dev                       # http://localhost:5173
```

Other commands:

```bash
npm test            # validation + watermark rule tests (vitest)
npm run typecheck
npm run build       # static files in dist/ — serve behind the same host as the API
```

### Mock mode (default)

- Everything runs in the browser, with demo data stored in localStorage.
- A banner on every page says it is demo data. Connection tests and runs are labelled **Simulated**.
- Settings → *Backend capability profile* → "Future backend" lets you walk through activating incremental pipelines. Settings → *Reset demo data* restores the seed.
- To see failure messages, type `wrong` as the password, or use a host containing `unreachable`.

### Live mode (real SAP and PostgreSQL)

The Python API is in `backend/`. Run it and the UI in two terminals:

```bat
cd portal\backend  &&  run_api.bat          :: API on http://127.0.0.1:8000 (PICFARE venv)
cd portal\frontend &&  npm run dev:live     :: UI on http://localhost:5173, proxied to the API
```

`npm run dev:live` runs Vite in `live` mode, which `vite.config.ts` maps to `VITE_API_MODE=http`. The dev server proxies `/api` to `http://127.0.0.1:8000`; override with `PORTAL_API_TARGET`. In production, serve `dist/` and the API from the same origin. See `backend/README.md`.

In live mode the portal asks you to sign in. On the very first start it shows **Create the first administrator**. `npm run dev:live:lan` also listens on the network so colleagues can open `http://<this PC>:5173`; their IP addresses then appear in the activity log. Demo (mock) mode signs you in as a demo administrator automatically.

### Users, permissions and the activity log

- **Administration → Users & permissions** (admins only): create users, pick a role (User = view only, Super user, Administrator), tick Create / Alter / Delete / Run per user, reset passwords, deactivate or delete users.
- **Administration → Activity log**: who added, changed, tested or removed a connection, pipeline, client or user, with time and IP address. Filters by user, action, outcome and date. Server-paged.
- Buttons a user has no permission for are hidden. The API refuses the action anyway and logs the attempt as *denied*.
- Clients are created only by administrators on the Clients page; the pipeline wizard only picks an existing client.
- Every list is paged (rows per page 10–100).

### Transformations and SQL templates

- **Pipeline → Transformations** (after Table configurations): Extract → Transform → Publish. Steps run in order after a successful extraction; **Run transformations now** runs only the steps. Move up/down, enable/disable, open, delete.
- **SQL Templates** (menu): two sections. **Predefined** (the PICFARE query library, read-only) and **Custom** (users' own versions: yours and those shared with you; administrators see all, filter by owner and client, and **Share**). Choose a pipeline to see which templates are ready. **Use** matches the SAP tables to staging tables, offers **Add missing tables**, asks for parameters and output, shows a preview and adds the step. **Duplicate as custom** opens the editor with the original next to your copy (**Base template**, **Differences**).
- **SQL editor** (Write SQL / Open): staging tables and columns on the left (click to insert), SQL in the middle (Ctrl+Enter previews the first 100 rows, read-only), output, parameters and earlier versions on the right. Custom templates are edited in the same editor; a step can be saved as a custom template, and shows when its template has a newer version.
- SAP fields are labelled *Business name (TECHNICAL)* (`lib/fieldLabel.ts`, `components/FieldSelect.tsx`): filters and key-chain fields use a searchable picker that matches either name.

### SAP T-codes

The T-code field in the pipeline wizard searches the T-code registry that `sap_tcode_extractor.py` fills (`sap_ecc_tcode_metadata`, `sap_hana_tcode_metadata`) as you type: by T-code, description or program, with the systems that have each T-code. Picking one names the pipeline after it if the name is still empty. **SAP T-codes** in the menu lists all T-codes (server-paged, filters for system and custom Z/Y T-codes) and starts a pipeline from any of them.

## Backend: status and next steps

`backend/` (FastAPI) is connected for capabilities, clients, SAP and PostgreSQL connections, live tests, DD02L/DD03L table browsing and pipelines with server-side validation. Data is kept in `backend/data/portal_store.json`; passwords in Windows Credential Manager or the PICFARE `.env`.

1. **Runs**: a runner that starts the existing `*_Orchestrator.py` per pipeline (registry pipeline → script), parses progress and writes run / batch / log records. Fix first: ECC FBL1N/3N/5N orchestrators point at missing scripts; HANA `IW38_Orchestrator.py` runs a missing script and calls the ECC procedure.
2. **Database**: `backend/db/` holds the EVA_CONFIG design (`10_portal_tables.sql`), rollback and a JSON → DB importer. Swap `JsonRepository` for a `PostgresRepository` when ready (`backend/db/DATABASE_ARCHITECTURE.md`).
3. Implement incremental support in the engine (watermark table, typed staging with unique keys, upsert). Then flip the capability flags. The UI needs no change.
