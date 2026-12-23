# Custom T-code Backtracking Playbook

How to reproduce a custom SAP report (Z t-code) as a PostgreSQL query, the way it was done for
**ZGR_DETAILS on UPS** (Dec 2026). Follow these steps for every new custom t-code.

The goal: given a custom t-code and an Excel export of it from SAP, end up with
1. an extraction script that stages the raw SAP tables in PostgreSQL,
2. a PostgreSQL query that rebuilds the report from staging, and
3. a column-by-column match against the SAP export, with every remaining difference explained.

The key lesson from ZGR_DETAILS: **get the ABAP source first.** We spent a day guessing at Z tables
and custom fields. Once `UPS_tcode_backtrack.py` pulled the source, the withholding-tax and
vendor-bill rules took minutes to find.

---

## 0. House rules (from PICFARE_CODEBASE_KNOWLEDGE_TRANSFER.md)

- Everything in SAP is **read only** (RFC_READ_TABLE / BBP_RFC_READ_TABLE, RPY_PROGRAM_READ). Never write to SAP.
- Don't read or edit `.env`, and never echo passwords.
- Staging tables are **truncated and reloaded, never dropped**.
- Don't change existing ECC/HANA scripts unless asked. One script per system.
- No RFC calls at pipeline design time. The portal reads registries; scripts fill them.
- Never use port 8000. Portal API is 8010, frontend 5173.
- Any change to `sap_sql_query_preview.py` must also be copied to the EVA `engine\` folder (`tools\check_engine.py`).

---

## 1. Before you start

| What | Where / how |
|---|---|
| VPN / network | UPS needs the VPN on. Picfare S/4 goes through the SAP router; ECC is on the LAN. |
| Python | `PICFARE FINAL\venv` (Python 3.8, PyRFC 3.3.1). Scripts import root `connections.py` before pyrfc/psycopg2. |
| .env keys | `UPS_*` (or `SAP_*` / `HANA_*`), `PG_*`. Scripts say which keys are missing. |
| RFC authorizations | `S_RFC` for RFC_READ_TABLE / BBP_RFC_READ_TABLE and RPY_PROGRAM_READ; `S_TABU_DIS`/`S_TABU_NAM` display on the repository tables; `S_DEVELOP` display to read source. Check with `sap-access\sap_tcode_access_check.py <SYS> --tcodes <TCODE>`. |
| Reference export | An Excel export of the t-code from SAP for a fixed, small period (ZGR used 01.09.2026–30.09.2026, 194 rows). Note the selection-screen values used (plants, company code, dates). |
| Portal | Backend on 8010 and frontend on 5173 running, for the Query Tool. |

Collect these inputs:
- **Exact t-code name.** In SE16N, table `TSTC`, `TCODE = Z*`. (It was `ZGR_DETAILS`, not `ZGR`.)
- **SAP system** (ECC / HANA / UPS) and its staging schema (`sap_stg_ecc` / `sap_stg_hana` / `sap_stg_ups`).
- **The Excel export** and its selection-screen parameters.

---

## 2. One-time setup per SAP system

Do these once per system. Skip them if they are already loaded.

1. **Table catalogue** (table-level only, ~20 min on UPS):
   ```
   cd "PICFARE FINAL\UPS"
   python .\UPS_all_tables_metadata.py
   ```
   Fills `sap_stg_ups.sap_ups_table_metadata` (UPS: 159,099 tables, 297 custom). Use it to search
   Z tables by name or description. Useful env vars: `ALLTAB_PREFIXES=Z,Y` (custom tables only, a few
   minutes), `ALLTAB_COUNTS=N`, `ALLTAB_BATCH`, `ALLTAB_PAUSE_S`. ECC/HANA have
   `ECC\ECC_all_tables_metadata.py` and `HANA\HANA_all_tables_metadata.py`.
2. **Field registry** for the curated table list: `UPS\UPS_metadata_extraction.py` into
   `sap_stg_ups.sap_ups_metadata`. The Query Tool checks every table and field against this registry,
   so a table that is not in `SAP_TABLES` cannot be queried there.

---

## 3. The procedure (every new t-code)

### Step 1. Backtrack the t-code and pull the ABAP source

**From the portal (easiest):** open **T-code Analyser** (next to SAP Query Tool), pick the SAP connection, staging
schema and PostgreSQL connection, type the t-code and click **Analyse**. It runs the same backtracking logic
(`sap_tcode_analyser.py` loads `UPS_tcode_backtrack.py`), shows the live log, and then lists the tables (with the ones
missing from `sap_<x>_metadata` highlighted and a "Copy for SAP_TABLES" button), function modules, joins, authorizations
and the ABAP source, with a per-file search. Source is saved to `Claude outputs\tcode_source\<SYSTEM>\<TCODE>\`.
It works for ECC, HANA and UPS (the registry follows the staging schema). Needs the execute permission.

**From the command line:**

```
cd "D:\ARYAN GUPTA OLD LAPTOP BACKUP\PROJECTS\Picfair\PICFARE FINAL\UPS"
python .\UPS_tcode_backtrack.py <TCODE>
```

- Type the t-code **bare, with no `--` in front**. `--ZGR_DETAILS` fails with "unrecognized arguments".
- Several at once: `python .\UPS_tcode_backtrack.py ZGR_DETAILS ZUE_SALES`.
- Options: `--no-db --csv-dir output` (CSV only), `--no-roles` (faster), `--scan-include NAME`
  (extra include to scan, e.g. a user exit), `--source-dir "<folder>"`, `--max-include-depth N`.
- It runs in about a minute and makes a few dozen RFC calls.

What it does (read only): TSTC/TSTCT/TSTCP → program; TADIR/TDEVC → package; TRDIR → author and dates;
D010INC → include tree; D010TAB → tables used; **RPY_PROGRAM_READ → source of Z/Y program and includes**;
CROSS/TFDIR → function modules; DD02L/DD02T → classify tables vs structures; DD03L/DD08L/DD05S → keys and
foreign keys; TSTCA/USOBX/USOBT/AGR_TCODES → authorizations and roles.

Output:
- `sap_stg_ups.sap_ups_tcode_registry` (one row per t-code) and `sap_ups_tcode_dependencies`
  (one row per table, view, FM, include, role). Re-runs update in place and mark vanished rows `is_active = FALSE`.
- **ABAP source** in `PICFARE FINAL\Claude outputs\tcode_source\<TCODE>\*.abap`.

Read these lines in the log:
- `program=… effective=… screen=…`: the report program behind the t-code.
- `Source scan: N object(s): [...]`: the custom includes that were read and saved.
- `Classification: … table(s), … view(s)`: the real DDIC tables used.
- **`Tables NOT yet in "sap_stg_ups"."sap_ups_metadata" — add to SAP_TABLES:`**: copy this list, it is Step 3's input.
- `No source-read authorization`: the source could not be read. Go to section 4 (fallbacks).

ZGR_DETAILS example: program `ZGR_DETAILS`, 82 includes, 30 tables, 4 views, 5 FMs; source saved for
`ZGR_DETAILS`, `ZGR_REPORT_TOP` (549 lines), `ZGR_REPORT_SEL` (27), `ZGR_REPORT_FORM` (1,748),
`ZGR_DETAILS_STATUS_1001O01`; missing from the registry: CNTLSTRLIS, E071, ESLH, ESLL, ESSR, T024X, VARI,
ZMAT_SUPGROUP, ZSEN_VEND_MIGOT.

Other systems: `ECC_tcode_backtrack.py` writes to `sap_ecc_tcode_*` (and HANA to `sap_hana_tcode_*`) but does
not save the source files. Only the UPS copy has the `.abap` dump. If you need source for ECC/HANA,
make a copy with the same `_dump_source` change rather than editing the original script.

### Step 2. Read the ABAP and build the column map

Custom reports usually follow the `*_TOP / *_SEL / *_FORM` include pattern:

| Include | What to take from it |
|---|---|
| `<PROG>.abap` | Main program: which includes, START-OF-SELECTION order, which FORMs run. |
| `*_TOP` | Data declarations: the output structure (e.g. `gs_final` / `gt_final`) and the **field catalogue** (column headings → field names). This maps each Excel column to an internal field. |
| `*_SEL` | Selection screen: parameters and select-options. These become the extraction filters (dates, plants, company codes, movement types). |
| `*_FORM` | **The main include.** All SELECTs and the rules that fill each output field. |

Build a table, one row per Excel column:

| Excel column | Internal field | Source table.field | Rule / condition | Status |
|---|---|---|---|---|

Look out for:
- `SELECT … FOR ALL ENTRIES IN` → the join keys and the driving table (the "anchor").
- `READ TABLE … WITH KEY … BINARY SEARCH` → takes the **first** match after a SORT. Reproduce with
  `DISTINCT ON (…) ORDER BY …` in PostgreSQL.
- `IF / CASE` on document types (e.g. `BSART` = NB/ZNB/ZPRJ vs ZSER) → `CASE` in SQL.
- Lookups that depend on the **whole run** rather than the row (ZGR's 194Q took the first T059Z 194Q
  code among all LFBW rows of the run's vendors). Model these as CTEs over the run's keys.
- Customer fields `ZZ*` / `YY*` on standard tables (ZGR: `EKKO.ZZPO_LOGICS`, `ZZCBM`, `ZZGROSS_WEIGHT`).
- `CALL FUNCTION 'READ_TEXT'` → long texts (STXH/STXL); `CALL FUNCTION` in general → check what the FM reads.
- Hard-coded values and lists in the code.
- **Buffers not cleared** inside a LOOP (`CLEAR gs_final` missing on a skip path). The report then
  carries the previous row's value into the next row. That is a report bug: document it, don't reproduce it.

### Step 3. Register the missing tables

1. Add the tables from the backtrack log (Step 1) and any Z tables found in the ABAP to `SAP_TABLES`
   in `UPS\UPS_metadata_extraction.py` (ECC/HANA: their own `*_metadata_extraction.py`).
2. Run it: `python .\UPS_metadata_extraction.py`. Tables that don't exist in that system are logged
   as "No fields in DD03L" and skipped. That's expected.
3. Re-run Step 1 if you want the `in_metadata_registry` flags refreshed.

### Step 4. Write the extraction script

Copy the pattern of `UPS\(2) PURCHASE\ZGR_Details_UPS.py` into `UPS\(<n>) <MODULE>\<TCODE>_UPS.py`:

- **Config** from `.env` with defaults: `STAGING_SCHEMA_UPS` (`sap_stg_ups`), a staging prefix
  `stg_ups_<tcode>_`, the final table name, and the selection-screen filters (plants, movement types…).
- **`TABLES = [T(...), …]`**, one entry per SAP table, in dependency order:
  `T("<TABLE>", "<fields>", "<primary key>", stg="<suffix>", anchor=True | key_filter=(field, key),
  key_out={field: key}, extra=<where fn>, optional=True)`.
  The anchor table (ZGR: MKPF by posting date) is read first; each later table filters on keys
  collected from earlier ones (`key_out` → `key_filter`). Mark non-critical tables `optional=True`.
- Read only the fields the ABAP uses, including `ZZ*` customer fields.
- Staging tables: all `TEXT` columns plus `load_ts` and `extraction_id`; **truncate and reload**.
- CLI: `--from DD.MM.YYYY --to DD.MM.YYYY`, `--compare <export.xlsx>` (match on the report's grain keys),
  `--no-export`, `--write-sql <file>` (writes the PostgreSQL query from the builder).
- Docstring: list every column's source, and mark anything **not yet validated** as an assumption.

Run it for the reference period:
```
venv\Scripts\python "UPS\(2) PURCHASE\<TCODE>_UPS.py" --from 01.09.2026 --to 30.09.2026 --no-export
```

### Step 5. Write the PostgreSQL query

`UPS\POSTGRES QUERIES\<Module> Queries\<tcode>_ups_postgres.sql`, modelled on `zgr_details_ups_postgres.sql`:

- One `WITH` CTE per logical block: the anchor rows with reversals removed, then one CTE per lookup
  (`iv` first invoice, `sched` first schedule line, `run_lfbw`, `q194`…).
- Above each derived column's CTE, **comment the ABAP rule** it reproduces and the include it came from.
- Use `DISTINCT ON … ORDER BY` wherever the ABAP takes the first match.
- Keep the query free of parameters if the filters are applied at extraction time; say so in the header.
- Keep the builder's `--write-sql` output and the `.sql` file identical.

### Step 6. Validate in the Query Tool

1. Open `http://localhost:5173/query-tool` (the user signs in).
2. SAP connection **UPS SAP PRD**, PostgreSQL **Test_DB**, and **Staging schema `sap_stg_ups`**
   (the dropdown added on 19 Dec; the registry follows the schema you pick).
3. Run the query and compare **column by column** with the Excel, on the report's grain keys
   (ZGR: Mat. Doc. No. + PO No. + Item). Record `matches / total` per column.
4. Tricks:
   - Plain table names look in the chosen schema first, then `public`.
   - Schema-qualified PostgreSQL tables are allowed if the query also reads one bare SAP table, e.g.
     `CROSS JOIN (SELECT bukrs FROM t001 LIMIT 1)`.
   - A live SAP read of a table or field fails if it isn't in the field registry. Go back to Step 3.
   - A backend change only loads after restarting the 8010 API.

### Step 7. Chase every mismatch, in this order

1. **Hard-coded NULL** in the SQL? (ZGR: PO Logics/CBM/Gross Weight were literally `NULL`.)
2. **Did you apply the ABAP rule?** Re-read `*_FORM` for that field. This solved WHT (71 → 194/194) and
   most of Vendor Bill (177 → 185/194).
3. **Customer field on a standard table.** Same value on every line of a document → header field.
   Probe DD03L for `ZZ*`/`YY*`/`ZZ1_*` fields and read them for sample documents (pattern:
   `ups-zgr\find_ups_zgr_sources.py`, read only, writes `Claude outputs\<name>.txt`).
4. **Z table.** Search `sap_<sys>_table_metadata` (is_custom, description), or in SE16N:
   `DD02T` (TABNAME `Z*`, DDTEXT `*keyword*`), `DD03L` (TABNAME `Z*`, FIELDNAME `*XBLNR*` etc.),
   `TVARVC` for hard-coded lists. Test each candidate with one known-good and one known-bad sample row.
5. **Report bug.** If the Excel value can only be explained by the report carrying a value from the
   previous row, list the affected documents in the docstring and don't reproduce it.
   (ZGR: 9 Vendor Bill rows — 5001351645/642/639/622, 5001355000, 5001350259/256/507, 5001355024.)

Stop when every column either matches 100% or has a written, row-level explanation.

### Step 8. Wrap up

- Save the script and SQL on the PC, and copies in project files (`/mnt/project-files/<tcode>/`).
- Update the script docstring: final column map, validated vs assumed, known differences.
- Note any tables still not extracted (ZGR: ZSEN_VEND_MIGOT for Mill Name/Country).
- Save the status to project memory (one file per t-code, like `ups-zgr-validation.md`).

---

## 4. If the source can't be read

When the log says "No source-read authorization" (no `S_DEVELOP`), or there is no SE38:

1. Still use the backtrack output: D010TAB tables, FMs, `in_metadata_registry = FALSE` list.
2. SE16N by hand: `TSTC` (TCODE → PGMNA), `D010TAB` (MASTER = program → every table it uses),
   `D010INC` (includes), `TRDIR` (who changed it and when, to ask the developer).
3. `ST05` SQL trace while running the t-code (if you have it) shows every table and WHERE clause.
4. Ask Basis for `S_DEVELOP` display (object type PROG, activity 03) for the RFC user, or ask the
   functional team / developer for the rule.

---

## 5. Lessons from ZGR_DETAILS

- The t-code name was `ZGR_DETAILS`, not `ZGR`. Check TSTC first.
- The Query Tool originally checked UPS against the Picfare HANA registry (picked by system type).
  Always select the right staging schema.
- Three columns came from **EKKO customer fields**, not Z tables. Check `ZZ*` fields before hunting tables.
- The 194Q TDS rate was **computed by the report** from LFBW + T059Z + PO type. It was in no table:
  LFBW, RBWS, WITH_ITEM, ZTOV and ZTDS_VEN_STAT all showed 194C. Only the ABAP explained it.
- Vendor Bill No. = `RBKP.XBLNR` only when it equals `MKPF.XBLNR`, else blank. The other differences were
  the report's stale-buffer bug.
- Fix PostgreSQL problems before long SAP reads: scripts should create their tables before the RFC part.

---

## 6. Checklist (copy per t-code)

```
T-code: ________  System: ____  Staging schema: ________  Reference export: ________ (period ____)

[ ] Exact t-code confirmed in TSTC
[ ] Catalogue + field registry loaded for this system
[ ] UPS_tcode_backtrack.py <TCODE> run; .abap files saved; "NOT yet in registry" list copied
[ ] Column map built from *_TOP (field catalogue), *_SEL (filters), *_FORM (rules)
[ ] Missing tables added to SAP_TABLES; metadata extraction re-run
[ ] <TCODE>_UPS.py written; reference period extracted into stg_ups_<tcode>_*
[ ] <tcode>_ups_postgres.sql written, ABAP rules commented
[ ] Query Tool: UPS SAP PRD + Test_DB + sap_stg_ups; row count matches export
[ ] Every column matched or explained (matches/total recorded)
[ ] Files saved on PC + project files; docstring and project memory updated
```

---

## Appendix: the files

| File | Role |
|---|---|
| `UPS\UPS_tcode_backtrack.py` | Backtrack a t-code, save ABAP source, fill `sap_ups_tcode_*`. |
| `ECC\ECC_tcode_backtrack.py` | Same for ECC/HANA registries (no source dump). |
| `UPS\UPS_all_tables_metadata.py` (+ ECC/HANA) | Table-level catalogue of the whole system. |
| `UPS\UPS_metadata_extraction.py` | Field registry for the curated `SAP_TABLES` list (what the Query Tool checks). |
| `UPS\(2) PURCHASE\ZGR_Details_UPS.py` | Template extraction + builder script. |
| `UPS\POSTGRES QUERIES\Purchase Queries\zgr_details_ups_postgres.sql` | Template report query. |
| `UPS\(2) PURCHASE\find_ups_zgr_sources.py` | Template read-only probe for ZZ fields and Z tables. |
| `sap-access\sap_tcode_access_check.py` | Check which t-codes / auth objects the RFC user has. |
| `Claude outputs\tcode_source\<TCODE>\` | Saved ABAP source per t-code. |
