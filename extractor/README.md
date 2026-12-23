# Generic extractor (`extractor/extractor.py`)

One extraction engine for every pipeline you design in the SAP Integration Portal. It replaces nothing: the scripts in `ECC/` and `HANA/` are unchanged and keep working.

```
Portal: design pipeline ──► Run now ──► portal_api writes portal/backend/data/runs/<execution>.json
                                         └─► python -m extractor.extractor --run-file … --events
                                               SAP (RFC) ──► PostgreSQL staging ──► CALL <schema>.<prc_load_*>()
                                         ◄── progress events: table status, rows, duration, log lines (live in the UI)
```

## What comes from the portal pipeline

| Pipeline setting | What the extractor does with it |
|---|---|
| Tables, in extraction order | Reads them in that order |
| Selected columns | Reads them, plus the table's SAP key fields. Only the selected columns are written to staging. |
| Filters | `=`, `<>`, `>=`, `<=`, `IN` and `BETWEEN`, using either literal values or the pipeline's units, date from/to and language. DATS values in `YYYY-MM-DD` are converted to `YYYYMMDD`. |
| *Driven by parent table* | The child table is read with `childField IN (<parent values>)`, in batches of `KEY_BATCH` values. This is the key chaining the COOIS/MCP1 scripts hard-code (AUFK → AFKO/AFPO/JEST …). |
| Period split (none / fortnight / month) | One batch per period, like the `*_Orchestrator.py` 15-day loop. Parent keys are collected per period. |
| Target schema, target table names | All columns are `TEXT`, plus `load_ts` and `extraction_id` (the run's UUID). New fields are added with `ADD COLUMN IF NOT EXISTS`. Staging tables are never dropped. |
| Load procedure | `CALL <schema>.<procedure>()` after every batch |

Staging behaviour:
- **With a procedure:** each batch truncates the staging tables, loads them and calls the procedure, exactly as the orchestrators do. The procedure must upsert or append.
- **Without a procedure:** the tables are truncated once. Later batches are added, with rows already loaded skipped by their SAP key (for example the same MAKT material in two fortnights).

Each table is loaded in one transaction. If a table fails, it keeps its previous content.

Not supported yet (the portal won't activate pipelines that use them): per-table watermark loads, append-only full loads, message-server RFC, HANA SQL.

### Incremental pipelines (changed documents, extractor 1.1)

A pipeline with `"load": {"mode": "incremental", "documentKey": "VBELN", "lookbackDays": 2, "maxDocuments": 100000, "signals": [...]}`:

1. **Watermark** per pipeline in `<schema>.portal_load_state` (pipeline_id, watermark_date, scope_hash, last_mode, …).
   No row yet, a changed *scope* (tables, columns, filters, units, document key), `--load-mode full`
   (portal: **Full reload**) or a run of only some tables → **full load**: date window from *date from* up to today.
2. Otherwise each **change signal** reads only its key field: `<table>.<dateField> >= watermark − lookback`, plus its
   own literal conditions (e.g. `CDHDR.OBJECTCLAS = 'VERKBELEG'`); signals on the first table also use its unit and
   literal filters. Keys are cut to the document key's length (CDHDR.OBJECTID). Optional signals that SAP refuses are
   skipped with a warning. More documents than `maxDocuments` → the run stops (`TOO_MANY_CHANGES`).
3. The first table is read for those documents (its date-window filters are not used); key-chained tables follow.
4. **Staging is replaced per document, never truncated:** the first table by the document key; tables chained on the
   document key (VBAP, VBEP, VBFA.VBELV, LIPS.VGBEL …) by every changed document — also documents deleted in SAP;
   other chained tables (KNA1, MAKT, PA0002 …) by the values the changed documents use. Tables not chained to the
   first table are truncated and reloaded. Only the first table may filter by the date window.
5. The watermark (the run date) is written after every table succeeded (and the procedure, if any). A failed run keeps
   the old watermark, so the next run repeats the changes.

Tested in `tests/test_incremental_engine.py`: after an incremental run, staging equals a full reload of the same SAP data
(edited, invoiced, partly deleted, new and deleted orders).

### Entire table and the date window

- A table with `allColumns: true` ("Entire table" in the portal) is read with every field the metadata registry holds at run time, so fields SAP adds later are picked up once `ECC_metadata_extraction.py` / `HANA_metadata_extraction.py` has been rerun. String / long-text types (STRG, RSTR, SSTR, LCHR, LRAW, GEOM) cannot be read over RFC_READ_TABLE and are skipped (logged).
- Period batches are made only when a table filter uses `dateFrom` / `dateTo`. Otherwise every table is read once, whatever the period split says (master data used to be read again for each 15-day period).

## Extraction logic: the best of the existing scripts

| From | What it does |
|---|---|
| `HANA/MASTERS/sap_material_master_fixed.py` | Parses the RFC output by **FIELDS OFFSET/LENGTH**, so a `\|` inside a text can't shift columns. Puts the **full key in every column chunk** and merges on the key, never by row position. **Reads the keys first, then splits the rows into key ranges** (no `ROWSKIPS` paging). Checks for duplicate keys, chunk row sets and row counts in PostgreSQL. Keeps key values raw: `'X0080'` ≠ `' X0080'`. |
| `COOIS_Production_Orders_New.py`, `MCP1_Production_Operations_New.py` | Multi-pass key chaining. **Parenthesised** IN/OR groups, so `AND` filters apply to every group. `BBP_RFC_READ_TABLE` first with `RFC_READ_TABLE` as fallback, and `IN` syntax first with OR-chained `=` as fallback (checked on the anchor table). `ADD COLUMN IF NOT EXISTS`. |
| `*_Orchestrator.py` | Fortnight and month periods, with the procedure called after each batch |
| (new) | If SAP reports `DATA_BUFFER_EXCEEDED`, it retries automatically with smaller column chunks. Every row carries the run's `extraction_id`. Runs can be cancelled from the portal. |

Report-specific business logic, such as MCP1's time-unit conversion, belongs in the SQL procedures or queries, not in the generic extractor.

## Running it

From the portal: **Extraction Pipelines → pipeline → Run now**. Progress, rows per table and the log appear live. **Cancel run** stops it.

By hand or from Windows Task Scheduler (PICFARE venv, from the PICFARE folder):

```bat
extractor\run_extractor.bat --pipeline pl_xxxxxxxx                       :: as designed in the portal
extractor\run_extractor.bat --pipeline pl_xxxxxxxx --date-from 2026-10-01 --date-to 2026-10-31
extractor\run_extractor.bat --pipeline pl_xxxxxxxx --tables AUFK,AFKO    :: subset (parents must be included)
extractor\run_extractor.bat --pipeline pl_xxxxxxxx --dry-run             :: read SAP, write nothing
extractor\run_extractor.bat --pipeline pl_xxxxxxxx --fake-sap --dry-run  :: no SAP, no writes
extractor\run_extractor.bat --pipeline pl_xxxxxxxx --live-metadata       :: DD03L from SAP instead of the registry
```

The pipeline id is in the portal's address bar: `/pipelines/pl_…`. Passwords are resolved at run time:
- `env:` references read the PICFARE `.env`
- `keyring:` references read Windows Credential Manager

Run files hold the references only, never the passwords.

**Table metadata** (field order, offsets, data types and primary keys) is read once per run from the PostgreSQL metadata registry that `sap_metadata_extraction.py` fills (`sap_stg_ecc.sap_ecc_metadata` / `sap_stg_hana.sap_hana_metadata`), in one query for all tables of the pipeline. The only RFC calls are the data reads. A table missing from the registry stops the run with `TABLE_NOT_IN_REGISTRY`: add it to `SAP_TABLES` in that script and run it. `--live-metadata` reads DD03L from SAP instead, as the older scripts did.

Tuning, through environment variables or flags:

| Setting | Default | Meaning |
|---|---|---|
| `MAX_BUFFER_WIDTH` | 480 | bytes per RFC call. Wider column selections are split into key-merged chunks. |
| `WINDOW_ROWS` | 50000 | rows per key range (one RFC call per chunk per range) |
| `KEY_BATCH` | 500 | parent key values per child IN list |
| `MAX_RETRIES`, `RETRY_DELAY_S` | 3, 5 | for connection drops and inconsistent reads |

Exit code: 0 if everything loaded, 1 if anything failed. Each run writes a log file to `extractor/logs/`.

## Files

| File | |
|---|---|
| `extractor.py` | the engine and the command line |
| `fake_sap.py` | built-in demo SAP, used by `--fake-sap`, the portal's fake mode and the tests |
| `run_extractor.bat` | runs the extractor with the PICFARE venv |
| `tests/` | 15 tests against a real PostgreSQL. Set `TEST_PG_DSN` to a throw-away database, then run `venv\Scripts\python -m pytest extractor\tests`. |

The tests cover:
- exact SAP-to-staging equality
- column chunks, key ranges and key batches
- re-runs
- both period modes
- the procedure call and a missing procedure
- leading-blank keys and a table wider than one call
- both read fallbacks
- failure isolation
- subsets
- dry runs and progress events

They also prove that the old positional merge would load mixed-up rows when HANA returns rows in a different order on each call.
