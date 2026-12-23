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

`npm run dev:live` loads `.env.live` (`VITE_API_MODE=http`). The dev server proxies `/api` to `http://127.0.0.1:8000`; override with `PORTAL_API_TARGET`. In production, serve `dist/` and the API from the same origin. See `backend/README.md`.

## Backend: status and next steps

`backend/` (FastAPI) is connected for capabilities, clients, SAP and PostgreSQL connections, live tests, DD02L/DD03L table browsing and pipelines with server-side validation. Data is kept in `backend/data/portal_store.json`; passwords in Windows Credential Manager or the PICFARE `.env`.

1. **Runs**: a runner that starts the existing `*_Orchestrator.py` per pipeline (registry pipeline → script), parses progress and writes run / batch / log records. Fix first: ECC FBL1N/3N/5N orchestrators point at missing scripts; HANA `IW38_Orchestrator.py` runs a missing script and calls the ECC procedure.
2. **Database**: `backend/db/` holds the EVA_CONFIG design (`10_portal_tables.sql`), rollback and a JSON → DB importer. Swap `JsonRepository` for a `PostgresRepository` when ready (`backend/db/DATABASE_ARCHITECTURE.md`).
3. Implement incremental support in the engine (watermark table, typed staging with unique keys, upsert). Then flip the capability flags. The UI needs no change.
