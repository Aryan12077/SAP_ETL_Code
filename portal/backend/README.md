# Portal API (backend)

This is the Python service the portal UI talks to in live mode. It sits between the React frontend and your existing PICFARE code. It reuses `connections.py` for the PyRFC and psycopg2 driver setup, and reads SAP the same way the extractors do (`BBP_RFC_READ_TABLE`, falling back to `RFC_READ_TABLE`). No existing script is changed.

```
Portal UI (Vite :5173)  ──/api/v1──►  portal_api (FastAPI :8000)  ──►  connections.py drivers ──► SAP (RFC) / PostgreSQL
                                             │
                                             ├─ data/portal_store.json      clients, connections, pipelines (no passwords)
                                             └─ Windows Credential Manager   passwords typed into the portal
```

## Run it

Two terminals:

```bat
:: 1. API — uses ..\..\venv (Python 3.8). Installs its packages on first run.
cd portal\backend
run_api.bat

:: 2. UI in live mode
cd portal\frontend
npm run dev:live            :: http://localhost:5173
```

The sidebar shows **API: live · portal_api 0.1.0**. The API docs are at http://127.0.0.1:8000/api/docs.

`run_api.bat fake` starts the API with built-in stand-ins for SAP and PostgreSQL, for when you're away from SAP. Results are labelled *Simulated*. As in the mock:
- the password `wrong` produces a logon failure
- a host name containing `unreachable` produces a network failure

## Sign-in, users and permissions

The first time the portal opens it asks you to **create the first administrator**. That form works only while there are no users. After that everybody signs in, and only an administrator manages users in **Administration → Users & permissions**.

| Role | Can do |
|---|---|
| Administrator | Everything, plus users, permissions, clients and the activity log |
| Super user | Create, alter and delete connections and pipelines, and run them (each permission can be switched off per user) |
| User | View only. Cannot change, delete or run anything unless an administrator ticks a permission |

The API enforces the permissions; the UI only hides the buttons. Clients are created and changed only by administrators, so the pipeline wizard no longer creates clients.

Passwords are PBKDF2-SHA256 hashes. Sessions last 12 hours (`PORTAL_SESSION_HOURS`), the cookie is httpOnly, and five wrong passwords lock the user name for five minutes. An administrator who forgets the password can delete the `users` and `sessions` entries from `data\portal_store.json` while the API is stopped; the setup form then appears again.

**Activity log** (Administration → Activity log): every sign-in, failed sign-in, and every create, change, delete, test, run and refused action, with user, time and IP address. With `npm run dev:live` everybody uses the portal through Vite, which passes the browser's IP on (`X-Forwarded-For`, trusted only from `PORTAL_TRUSTED_PROXIES`, default `127.0.0.1,::1`). For colleagues on the LAN, start the UI with `npm run dev:live:lan` and give them `http://<this PC>:5173`.

## SAP metadata comes from the registry, not from SAP

Table search, columns, data types and primary keys come from the PostgreSQL tables that `sap_metadata_extraction.py` fills: `sap_stg_ecc.sap_ecc_metadata` and `sap_stg_hana.sap_hana_metadata` (schemas follow `STAGING_SCHEMA_ECC` / `STAGING_SCHEMA_HANA`). Designing and validating a pipeline makes **no RFC call**. SAP is contacted only for a connection test and for the extraction itself. If a table is missing, add it to `SAP_TABLES` in the ECC or HANA script and run it again. **Settings → SAP metadata registry** shows the table counts and the last sync.

The registry is filled by `ECC\ECC_metadata_extraction.py` (ECC) and `HANA\HANA_metadata_extraction.py` (S/4HANA).

## SAP T-codes come from the T-code registry

`sap_tcode_extractor.py` (TSTC + TSTCT) fills `sap_stg_ecc.sap_ecc_tcode_metadata` and `sap_stg_hana.sap_hana_tcode_metadata` (run it once per system with `SAP_SYSTEM=ECC` / `SAP_SYSTEM=HANA`). The portal reads them:

- `GET /api/v1/tcodes?q=&system=&customOnly=&limit=&offset=` searches T-code, description and program in both systems (one row per T-code, with the systems that have it, English text preferred, inactive T-codes hidden). Exact match first, then T-codes known from the PICFARE catalogue and existing pipelines, then prefix matches.
- `GET /api/v1/tcodes/{tcode}?system=` returns one T-code or 404.
- The wizard's T-code field is a type-ahead over this search, and **SAP T-codes** in the menu browses the whole registry with paging; **+ Pipeline** starts the wizard with that T-code.
- Validation warns (never blocks) when the pipeline's T-code is not in its source system's registry. The T-code stays optional.
- If a registry table does not exist yet, the search says so and falls back to the catalogue T-codes. Table names can be overridden with `PORTAL_TCODE_TABLE_ECC` / `PORTAL_TCODE_TABLE_HANA`.
- **Settings → SAP metadata registry** shows the T-code counts (and custom Z/Y T-codes) and the last sync per system.

The staging schema follows the SAP source system.

## Master data, "Entire table" and table warnings

- **Report templates**: a pipeline stores the chosen `report` and the `templateId` for its source system. Validation adds warnings (never errors) when a table, column or pipeline filter the template needs is missing (`table_rules.template_issues`). Column detection (`sqltext.detect_columns`) now also handles `FROM {{X}} UNION …`, `{{X}}.column` and one alias reused for different tables; every shipped template has columns for every table.
- **Masters** pipelines have no date window: the wizard hides *Date from / Date to* and the period split unless a table filter uses them, and choosing Masters sets the unit to *None* and the split to *One window*. The "anchor table has no filters" warning is not shown for Masters.
- For every module: when no filter uses the date window, each table is read **once** per run (the extractor no longer repeats the same read per 15-day period) and the dates are not checked.
- **Entire table** (per table, step 4): the extractor reads every field in the metadata registry at run time, so fields SAP adds later arrive after the metadata script is rerun (staging gets `ADD COLUMN IF NOT EXISTS`). String / long-text fields (STRG, RSTR, SSTR, LCHR, LRAW, GEOM) cannot be read with RFC_READ_TABLE and are left out. Stored as `allColumns: true`; `selectedColumns` mirrors today's fields.
- **Warnings** (step 4, never blocking): *Wide table* when the columns need 3 or more RFC passes per block of rows (same calculation as the extractor's `plan_chunks`, 480-byte budget); *Personal data* for customer/vendor masters, bank details, addresses, business partners, SAP users and HR infotypes (PAnnnn), and for selected bank, tax, phone, e-mail and birth-date fields in any table. Rules: `portal_api/services/table_rules.py`, mirrored in the frontend `src/state/tableRules.ts`.

## Transformations (SQL steps after the extraction)

Each pipeline has a **Transformations** tab (after Table configurations). A step is one SELECT that runs inside the pipeline's PostgreSQL target after a successful extraction and writes a report table (rebuilt each run) or a view, by default in `bi_hana` / `bi_ecc` (`PORTAL_REPORT_SCHEMA_HANA/ECC`).

- `{{MARA}}` in the SQL is replaced by the staging table that holds MARA: this pipeline's first, otherwise another pipeline of the same client, SAP system and PostgreSQL target. `{{language}}` (lower case) is a parameter.
- **SQL templates** (menu) come in two kinds:
  - **Predefined**: the PICFARE query library, shipped in `portal_api/sql_templates/` (46 templates): the 7 masters of `HANA/POSTGRES QUERIES/Postgres Queries Masters`, a vendor master written for the portal from the tables of `MASTERS/sap_vendor_master.py` (the codebase has no SQL for it) plus every report query in `ECC/POSTGRES QUERIES` and `HANA/POSTGRES QUERIES` (latest version of each: `_new`, then highest `_vN`, then updated/final). Only the staging names change (`sap_stg_ecc."stg_sap_fbl3n_bsis"` → `{{BSIS}}`, old `SAP_PGMI_DATA` → `{{PGMI}}`). Documented exceptions: copies of one SAP table read separately by the old scripts (ZPACKPER `matdoc_pack/finish/rework/weaving`, `afpo_jobcard/pack`, `zpack_all`) use the one staging table because the query re-applies every filter; P&L reads GLT0 once, filtered by `{{reporting_year}}` / `{{comparison_year}}`; IH01 was ported from SQL Server (`WITH RECURSIVE`, one recursive member, no `OPTION (MAXRECURSION)`); ZMPRODR is split into summary and detail. COOIS ECC and MCP1 ECC expect AUFK filtered on AUTYP in the pipeline: `pipelineFilters` in `templates.json` (also MATDOC.BWART for ZPACKPER), which the wizard adds. `report` groups the ECC and S/4HANA versions of one report for the wizard's step 1 (34 reports). A custom template is its own report and inherits its base's pipeline filters for the tables it still reads. The source file is in each template's `source`. Read-only in the portal, even for administrators; synced from the files at every start (a changed file gives a new version). Change one by editing its file.
  - **Custom**: made by a user with the create permission, usually with **Duplicate as custom** on a predefined template. The editor keeps the base template next to it (**Base template**, **Differences**); a copy identical to its base is refused (`SAME_AS_BASE`). Visible to its owner and to administrators only, unless an administrator shares it with chosen users or all users (`PUT /sql-templates/{id}/sharing`). Only the owner or an administrator changes or deletes it. Optional client tag; administrators filter by owner and client.
  - Steps keep their own copy of the SQL. When the template moves on, the step shows "Template vN available" and **Load vN into the editor**; nothing changes until the step is saved. **Save as custom template** turns a step's SQL into a custom template.
  - Upgrade from the first version: built-in templates an admin had edited are restored from the files and the admin's edit is kept as their custom copy "… (edited copy)"; admin-made templates become their creator's custom templates.
- **Convert staging names** in the editor turns pasted queries with hardcoded staging names into placeholders.
- SAP fields are shown as **business name (TECHNICAL)**, e.g. *Client (MANDT)*, in filters, key chain, column picker, template requirements and the staging browser; search matches either name. Texts come from the metadata registry.
- Using a template checks every table it needs (and the columns it reads) against the staging tables in PostgreSQL, and **Add missing tables** puts them into the pipeline with exactly those columns.
- Safety: one SELECT only (INSERT/UPDATE/DELETE/DROP, data-modifying WITH and a few dangerous functions are refused); preview runs read-only, 100 rows, 30 s (`PORTAL_PREVIEW_TIMEOUT_S`); a table step builds `<table>__build`, checks the optional unique key and swaps it in inside one transaction, so a failed step leaves the previous report table untouched; report tables cannot go into the `sap_stg_*` schemas.
- Run order: **Run now** = extract, then the active steps in order (a failed step skips the rest; the run is marked failed with `TRANSFORM_FAILED`). **Run transformations now** on the tab runs only the steps against the current staging. Each step keeps its last 20 versions.
- Demo mode (`run_api.bat fake`) has no database: set `PORTAL_SQL_GATEWAY=psycopg2` to preview and run against a real PostgreSQL anyway.

## Scheduled runs and e-mail alerts

- **Set a schedule** in the pipeline wizard, step 5 → *Pipeline schedule*: manual, hourly (minutes past every hour),
  daily, weekly (day) or monthly (day 1–28), at a time in **IST**. The pipeline page has a **Schedule** tab with the
  next runs, **Pause / Resume** (no new pipeline version) and what the scheduler did.
- **The scheduler** runs inside the portal API (`services/scheduler.py`), checks every 30 s and starts due pipelines
  exactly like *Run now* (trigger *scheduled*; report steps run after the extraction). Only active, unpaused pipelines
  run; at most *Runs at the same time* (default 2) scheduled runs at once, the rest wait in a queue.
- **Missed** = a due time that passed while the API was not running; **skipped** = the pipeline was still running;
  **not started** = it could not start (e.g. connection deleted); **failed** = the run failed or was cancelled.
  All are listed on the Schedule tab and e-mailed. *Run once when the API starts again* (off by default) also runs
  a pipeline once for its missed times.
- **E-mail**: Settings → *Scheduler & e-mail alerts*: SMTP server, port/security, user, password (kept in Windows
  Credential Manager), recipients → *Save*, then *Send test e-mail*. One e-mail per check lists every missed /
  skipped / failed run with the pipeline, the scheduled time and the reason.
- `PORTAL_SCHEDULER=0` starts the API without the scheduler (e.g. a second copy for testing).

### Keep the API running when you are signed out (laptop)

The scheduler only works while the API runs. On the laptop, register it as a Windows scheduled task that starts
with Windows and runs whether or not you are signed in:

```powershell
# PowerShell as Administrator, in portal\backend
powershell -ExecutionPolicy Bypass -File .\install_api_task.ps1          # asks for your Windows password
powershell -ExecutionPolicy Bypass -File .\install_api_task.ps1 -Remove  # undo
```

- The task "SAP Portal API" runs `run_api_service.bat` (no window; output in `logs\api_service.log`) at start-up
  and at sign-in, restarts it within a minute if it stops, and never times out.
- It runs as **your** account with the password stored: the passwords entered in the portal and the SMTP password
  are in your Windows Credential Manager, which only your account can read. If you change your Windows password,
  run the script again.
- Do not also start `run_api.bat` while the task runs (both use port 8000). To see the UI, start only the frontend
  (`npm run dev`); it talks to the API on port 8000.
- **The laptop must be on and awake** at the scheduled time: Settings → System → Power → *When plugged in, put my
  device to sleep after: Never* (or `powercfg /change standby-timeout-ac 0`), and keep it plugged in. Closing the lid
  sleeps the laptop unless *Lid close action (plugged in)* is set to *Do nothing* (Control Panel → Power Options →
  Choose what closing the lid does). Shut down / hibernate = missed runs (they are e-mailed on the next start).
- **VPN**: if SAP is only reachable over the VPN, it must connect without you signing in: OpenVPN → put the
  `.ovpn` file in `C:\Program Files\OpenVPN\config-auto\` and set the Windows service *OpenVPNService* to
  *Automatic* (a profile with a user name/password needs `auth-user-pass <file>`). The OpenVPN GUI connects only
  after sign-in.
- Check: `http://127.0.0.1:8000/api/v1/health` shows `"scheduler": "running"`.

## What happens on first start

If the PICFARE `.env` defines `SAP_ASHOST`, `HANA_ASHOST` or `PG_HOST`, the API creates:

| Created | From |
|---|---|
| Client **Picfare** (`PICFARE`) | — |
| **SAP ECC (PICFARE .env)** | `SAP_*`, the same keys `get_sap_connection("ECC")` uses |
| **SAP S/4HANA (PICFARE .env)** | `HANA_*` |
| **Staging PostgreSQL (PICFARE .env)** | `PG_*`, default schema `STAGING_SCHEMA_ECC` |

These connections reference their passwords in the `.env` (`env:SAP_PASSWORD` and so on); the password is never copied. They pick up `.env` changes every time the API starts, until you edit the connection in the portal. After that the portal's values apply.

Seeding happens once. Delete `data\portal_store.json` to start again.

## Where things are stored (interim, until the database)

| What | Where |
|---|---|
| Clients, connections (non-secret fields), pipelines, version history | `data\portal_store.json` |
| Passwords typed into the portal | Windows Credential Manager, service `PICFARE-Portal`, one entry per connection id |
| Passwords of `.env` connections | the PICFARE `.env` (unchanged) |
| API log | `logs\portal_api.log`. Request bodies are never logged. |

The JSON file holds only a `secretRef` for each connection, never a password. Back it up like any config file.

The database design that replaces it is in [`db/DATABASE_ARCHITECTURE.md`](db/DATABASE_ARCHITECTURE.md). It also covers the DDL, the importer and the switch-over steps.

## What works now

| Area | Status |
|---|---|
| Capabilities, dashboard | Live. Capabilities report what the extractors support today. |
| Clients | Create, edit |
| SAP connections | Create, edit and delete. **Tests are real:** RFC logon, `RFC_PING`, a `T000` read through `BBP_RFC_READ_TABLE`/`RFC_READ_TABLE`, and an ECC-vs-S/4 check (does ACDOCA exist?). Errors come with operator hints: router/port, SU01, S_RFC. |
| PostgreSQL connections | Create, edit, delete and test. The test checks the server, the database, whether the schema exists, and USAGE/CREATE privileges. |
| Table browser | Name search on DD02L and description search on DD02T. Module browsing uses `sap_tables_by_module.yaml`. |
| Column metadata | Live DD03L and DD04T reads, cached for 24 h. Add `?refresh=true` to bypass the cache. |
| Pipelines | Save as draft, save and activate, edit, change status. Server-side validation is a port of the UI rules, and activation re-checks columns against live DD03L. Every saved version is kept. |
| Runs and logs | **Run now** starts the generic extractor (`PICFARE/extractor`) as a separate process. Table status, rows and log lines update live; **Cancel run** stops it. Run files go in `data\runs\` and hold secret references only. In `run_api.bat fake` mode, runs use the demo SAP and write nothing. |

## Layout

```
portal_api/
  main.py            FastAPI app, logging, startup seeding
  routes.py          /api/v1 endpoints (contract: ../docs/API.md)
  portal.py          application logic: clients, connections, pipelines, dashboard
  models.py          request bodies (camelCase JSON)
  capabilities.py    what the engine supports today
  secrets_store.py   env: / keyring: secret references (write-only)
  settings.py        env-driven settings; loads the PICFARE .env
  gateways/          the only code that touches SAP / PostgreSQL
    legacy.py          imports connections.py for the driver setup
    sap.py             PyRFC session, RfcReader (read-function fallback, 72-char OPTIONS)
    postgres.py        psycopg2 probe
    fake.py            stand-ins for tests and `run_api.bat fake`
  services/runner.py starts extractor runs, turns their progress events into run/table/log records
  services/          sap_service (tests, DD02L/DD03L), pg_service, validation, catalogue
  repository/        Repository interface + JsonRepository (PostgresRepository later)
db/                  database design, DDL, rollback, JSON→DB importer
tests/               pytest, using the fake gateways (no SAP needed)
```

## Tests

```bat
..\..\venv\Scripts\python -m pip install pytest httpx
..\..\venv\Scripts\python -m pytest -q
```

19 tests, run on Python 3.8 and 3.13. They include a real extractor run, cancel, and recovery after an API restart. They cover:
- seeding from the `.env`
- that secrets never appear in a response or in the JSON file
- SAP and PostgreSQL test outcomes
- table search and metadata
- the pipeline lifecycle, and activation being blocked by errors or planned features
- the read-function fallback and the watermark rules

## Security notes

- The API binds to `127.0.0.1` only. It has no login, so keep it there, or put it behind your SSO / reverse proxy before you expose it.
- Validation errors list field names, never submitted values, so a mistyped request can't echo a password back.
- Deleting a connection also deletes its Credential Manager entry.
