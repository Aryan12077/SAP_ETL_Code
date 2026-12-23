"""
PICFARE incremental extraction engine
=====================================

Change-driven document replace ("pattern 5" of the incremental-load guideline) for SAP document families such as
sales orders (VA05) and billing documents (VF05N).

One run:
  1. reads the watermark of the object for each company code (table <schema>.etl_incremental_watermark);
  2. collects the keys of documents that are NEW or CHANGED since watermark - overlap, from several small
     key-only SAP reads ("signals": creation date, change date, follow-on documents, change log ...);
  3. reads those documents COMPLETELY (anchor table + every child table through the key chains), so deleted
     items, new schedule lines or changed partners come along without extra logic;
  4. writes them into the SAME staging tables as the full-load script (truncate + insert in one transaction),
     i.e. the staging tables hold the delta set, exactly like one 15-day batch of the orchestrator;
  5. optionally calls the load procedure (--call-proc);
  6. moves the watermark forward only when everything above succeeded.

SAP is read with the generic extractor's reader (extractor.py): fixed-width parsing, BBP_RFC_READ_TABLE ->
RFC_READ_TABLE fallback, column chunks merged on the KEY (never by row position), IN -> OR fallback, smaller key
lists when SAP runs out of memory. Connections come from PICFARE connections.py variables (.env).

The object scripts (e.g. HANA/(1) SALES/VA05_Sale_Orders_Incremental.py) only declare tables and signals and call
run(spec).
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import extractor as ex

log = logging.getLogger("picfare.incremental")

EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
WATERMARK_TABLE = "etl_incremental_watermark"
RUN_TABLE = "etl_incremental_run"
DOC = "DOC"                         # name of the document key set (filled by the signals, then by the anchor)


class IncrementalError(Exception):
    def __init__(self, message: str, hint: str = "", code: int = 1):
        super().__init__(message)
        self.hint = hint
        self.code = code


# =============================================================================
# declarations used by the object scripts
# =============================================================================
@dataclass
class Signal:
    """One way of finding new / changed documents: read `key_field` of `table` where `date_field` >= from."""
    name: str
    table: str
    date_field: str
    key_field: str
    why: str = ""
    extra: str = ""                                  # more conditions; placeholders {companies} {today}
    optional: bool = False                           # e.g. the change log: missing authorisation -> warning
    to_key: Optional[Callable[[Dict[str, str]], str]] = None   # row -> document key (default: key_field)
    fields: Sequence[str] = ()                       # extra fields to_key needs


@dataclass
class TableDef:
    """A staging table of the family. The anchor (first) uses source=DOC and filter_field=the document key."""
    table: str
    columns: List[str]
    filter_field: str
    source: str
    extra: str = ""                                  # placeholders {companies} {today}
    key_out: Dict[str, str] = field(default_factory=dict)   # column -> key set it fills
    stg_name: Optional[str] = None                   # staging suffix override (e.g. "vbpa_er")
    description: str = ""


@dataclass
class ObjectSpec:
    name: str                                        # VA05
    title: str
    system: str                                      # HANA | ECC
    stg_prefix: str                                  # stg_sap_va05
    doc_key: str                                     # VBELN
    tables: List[TableDef]
    signals: List[Signal]
    full_anchor_where: str                           # {date_from} {date_to} {companies}
    procedure: Optional[str] = None
    overlap_days: int = 2
    # date / time fields worth knowing for this family (shown by --list-date-fields with the role we gave them)
    date_field_notes: Dict[str, str] = field(default_factory=dict)
    extra_discovery_tables: List[str] = field(default_factory=list)


# =============================================================================
# connections
# =============================================================================
_ENV = {"ECC": ("SAP_ROUTER", "SAP_USER", "SAP_PASSWORD", "SAP_ASHOST", "SAP_SYSNR", "SAP_CLIENT", "SAP_LANG"),
        "HANA": ("HANA_ROUTER", "HANA_USER", "HANA_PASSWD", "HANA_ASHOST", "HANA_SYSNR", "HANA_CLIENT", "HANA_LANG")}


def sap_params(system: str) -> Dict[str, str]:
    """The same .env variables connections.py uses."""
    ex._load_connections_module()
    ex.load_env()
    keys = ("saprouter", "user", "passwd", "ashost", "sysnr", "client", "lang")
    params = {k: (os.getenv(n) or "").strip() for k, n in zip(keys, _ENV[system])}
    missing = [n for k, n in zip(keys, _ENV[system]) if k in ("user", "passwd", "ashost", "sysnr", "client")
               and not params[k]]
    if missing:
        raise IncrementalError(f"The PICFARE .env has no value for {', '.join(missing)}.",
                               f"Add them to {ex.PICFARE_ROOT / '.env'}.")
    params["lang"] = params["lang"] or "EN"
    return {k: v for k, v in params.items() if v}


def open_sap(system: str, fake: bool, timeout_s: int) -> ex.SapConnection:
    if fake:
        from .fake_sap import FakeSapConnection
        return ex.SapConnection({"ashost": os.getenv("FAKE_SAP_HOST", "fake")}, FakeSapConnection, 1, 0.0, timeout_s)
    try:
        return ex.SapConnection(sap_params(system), None, 3, 5.0, timeout_s)
    except ex.ExtractionError as exc:
        raise IncrementalError(str(exc), getattr(exc, "hint", "") or "")


def pg_connection():
    """PICFARE connections.get_postgres_connection() (tests replace this function)."""
    mod = ex._load_connections_module()
    if mod is None or not hasattr(mod, "get_postgres_connection"):
        raise IncrementalError("connections.py could not be loaded (PostgreSQL).",
                               "Run from the PICFARE venv; connections.py must be in the PICFARE folder.")
    conn = mod.get_postgres_connection()
    if conn is None:
        raise IncrementalError("PostgreSQL connection failed (see the connections.py log line above).",
                               "Check PG_HOST, PG_PORT, PG_DATABASE, PG_USER and PG_PASSWORD in .env.")
    conn.autocommit = False
    return conn


def staging_schema(system: str) -> str:
    mod = ex._load_connections_module()
    if mod is not None and hasattr(mod, "get_postgres_schema"):
        return mod.get_postgres_schema(system)
    return os.getenv(f"STAGING_SCHEMA_{system}", "sap_stg_ecc" if system == "ECC" else "sap_stg_hana")


# =============================================================================
# small helpers
# =============================================================================
def ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


def parse_ymd(s: str, what: str) -> date:
    try:
        return datetime.strptime(s.replace("-", ""), "%Y%m%d").date()
    except ValueError:
        raise IncrementalError(f"{what} must be a date YYYYMMDD (or YYYY-MM-DD), got '{s}'.", code=EXIT_USAGE)


def fill(template: str, companies: Sequence[str], today: date, **more: str) -> str:
    if not template:
        return ""
    return template.format(companies=", ".join(ex.quote(c) for c in companies), today=ymd(today), **more)


def chunked(values: Sequence[str], n: int) -> Iterable[List[str]]:
    for i in range(0, len(values), n):
        yield list(values[i:i + n])


# =============================================================================
# SAP reading
# =============================================================================
class Reader:
    """Key-based reads with the extractor's TableReader + DD03L metadata (cached)."""

    def __init__(self, sap: ex.SapConnection, tuning: ex.Tuning):
        self.r = ex.TableReader(sap, tuning)
        self.t = tuning
        self.syntax = "IN"
        self.budget = tuning.max_buffer_width
        self._meta: Dict[str, Dict[str, ex.Column]] = {}

    @property
    def calls(self) -> int:
        return self.r.calls

    def meta(self, table: str) -> Dict[str, ex.Column]:
        if table not in self._meta:
            self._meta[table] = {c.name: c for c in ex.read_columns(self.r, table)}
        return self._meta[table]

    def check_fields(self, table: str, fields: Sequence[str]) -> None:
        m = self.meta(table)
        missing = [f for f in fields if f not in m]
        if missing:
            raise IncrementalError(f"{table} has no field(s) {', '.join(missing)} in this SAP system (DD03L).",
                                   "Remove them from the table definition in the script, or check the system (ECC/HANA).")

    def _read(self, table: str, fields: Sequence[str], where: str, raw: Sequence[str] = ()) -> List[Dict[str, str]]:
        """One read; IN -> OR fallback when SAP rejects IN."""
        while True:
            w = where if self.syntax == "IN" else _in_to_or(where)
            try:
                return self.r.read(table, fields, w, raw_fields=raw)
            except ex.SapAbapError as exc:
                if self.syntax == "IN" and " IN (" in where and exc.key in ("OPTION_NOT_VALID", "SQL_FAILURE", ""):
                    log.warning("[%s] SAP rejected IN syntax (%s); using OR-chained '='.", table, exc.key or exc)
                    self.syntax = "OR"
                    continue
                raise

    def read_where(self, table: str, columns: Sequence[str], where: str) -> List[Dict[str, str]]:
        """Columns of `table` for a WHERE; wide column lists are read in chunks and merged on the table key."""
        meta = self.meta(table)
        cols = [meta[c] for c in dict.fromkeys(columns)]
        for attempt in range(3):
            try:
                chunks = ex.plan_chunks(cols, self.budget)
                if len(chunks) == 1:
                    return self._read(table, chunks[0], where)
                keys = [c.name for c in sorted(meta.values(), key=lambda c: c.position) if c.key]
                merged: Dict[tuple, Dict[str, str]] = {}
                for i, ch in enumerate(chunks):
                    for row in self._read(table, ch, where, raw=keys):
                        k = tuple(row.get(x, "") for x in keys)
                        if i == 0:
                            merged[k] = row
                        elif k in merged:
                            merged[k].update(row)
                # keys were read raw (to merge exactly); clean them like every other value
                for row in merged.values():
                    for x in keys:
                        if x in row:
                            row[x] = ex._clean(row[x])
                return list(merged.values())
            except ex.BufferExceeded:
                if attempt == 2:
                    raise
                self.budget = max(64, self.budget * 2 // 3)
                log.warning("[%s] RFC buffer exceeded; smaller column chunks (%d).", table, self.budget)
        return []

    def read_by_values(self, table: str, columns: Sequence[str], field_name: str, values: Sequence[str],
                       extra: str = "") -> List[Dict[str, str]]:
        """Rows whose `field_name` is in `values` (IN batches; batch halves when SAP runs out of memory)."""
        out: List[Dict[str, str]] = []
        vals = sorted(v for v in set(values) if v != "")
        if not vals:
            return out
        for batch in chunked(vals, self.t.key_batch):
            out.extend(self._read_batch(table, columns, field_name, batch, extra))
        return out

    def _read_batch(self, table, columns, field_name, batch, extra) -> List[Dict[str, str]]:
        where = ex.and_all([ex.value_list_condition(field_name, batch, "IN"), extra])
        try:
            return self.read_where(table, columns, where)
        except ex.SapAbapError as exc:
            if not (isinstance(exc, ex.SapMemoryExceeded) or exc.key in ex.SAP_MEMORY_KEYS) or len(batch) == 1:
                raise
            log.warning("[%s] SAP ran out of memory; splitting %d key values.", table, len(batch))
            self.r.reconnect()
            half = len(batch) // 2
            return (self._read_batch(table, columns, field_name, batch[:half], extra) +
                    self._read_batch(table, columns, field_name, batch[half:], extra))


def _in_to_or(cond: str) -> str:
    import re

    def repl(m):
        vals = re.findall(r"'(?:[^']|'')*'", m.group(2))
        return "( " + " OR ".join(f"{m.group(1)} = {v}" for v in vals) + " )"
    return re.sub(r"\b([A-Z0-9_/]+)\s+IN\s*\(([^()]*)\)", repl, cond)


# =============================================================================
# PostgreSQL: watermarks, run log, staging
# =============================================================================
def ensure_control_tables(cur, schema: str) -> None:
    cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    cur.execute(f'''
        CREATE TABLE IF NOT EXISTS "{schema}".{WATERMARK_TABLE} (
            object_name     TEXT        NOT NULL,
            company_code    TEXT        NOT NULL,
            watermark_date  DATE        NOT NULL,
            last_mode       TEXT,
            last_run_id     TEXT,
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (object_name, company_code)
        )''')
    cur.execute(f'''
        CREATE TABLE IF NOT EXISTS "{schema}".{RUN_TABLE} (
            run_id            TEXT PRIMARY KEY,
            object_name       TEXT NOT NULL,
            sap_system        TEXT,
            mode              TEXT,
            company_codes     TEXT,
            changed_since     DATE,
            window_to         DATE,
            started_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at       TIMESTAMPTZ,
            status            TEXT NOT NULL,
            doc_keys          INTEGER,
            signals           JSONB,
            table_rows        JSONB,
            procedure_called  BOOLEAN DEFAULT FALSE,
            watermark_set     DATE,
            error             TEXT
        )''')


def read_watermarks(cur, schema: str, obj: str, companies: Sequence[str]) -> Dict[str, Optional[date]]:
    cur.execute(f'SELECT company_code, watermark_date FROM "{schema}".{WATERMARK_TABLE} '
                f'WHERE object_name = %s AND company_code = ANY(%s)', (obj, list(companies)))
    found = {r[0]: r[1] for r in cur.fetchall()}
    return {c: found.get(c) for c in companies}


def write_watermarks(cur, schema: str, obj: str, companies: Sequence[str], wm: date, mode: str, run_id: str) -> None:
    for c in companies:
        cur.execute(f'''
            INSERT INTO "{schema}".{WATERMARK_TABLE} (object_name, company_code, watermark_date, last_mode, last_run_id, updated_at)
            VALUES (%s, %s, %s, %s, %s, now())
            ON CONFLICT (object_name, company_code)
            DO UPDATE SET watermark_date = EXCLUDED.watermark_date, last_mode = EXCLUDED.last_mode,
                          last_run_id = EXCLUDED.last_run_id, updated_at = now()''', (obj, c, wm, mode, run_id))


def staging_columns(columns: Sequence[str]) -> List[str]:
    return [c.replace("-", "_").replace("/", "_").lower() for c in columns]


def write_staging(conn, schema: str, prefix: str, results: List[Tuple[TableDef, List[Dict[str, str]]]]) -> Dict[str, int]:
    """Delta set into the full-load script's staging tables: create if missing (same DDL), add missing columns,
    truncate, insert - all tables in ONE transaction, so a failure leaves the previous content."""
    from psycopg2 import extras  # type: ignore
    counts: Dict[str, int] = {}
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{schema}.{prefix}",))
        for tdef, rows in results:
            stg = f"{prefix}_{(tdef.stg_name or tdef.table).lower()}"
            cols = staging_columns(tdef.columns)
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
                        (schema, stg))
            have = {r[0] for r in cur.fetchall()}
            if not have:
                col_defs = ",\n    ".join(f'"{c}" TEXT' for c in cols)
                cur.execute(f'''CREATE TABLE "{schema}"."{stg}" (
    {col_defs},
    load_ts       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    extraction_id UUID      DEFAULT gen_random_uuid()
)''')
                log.info("  created %s.%s", schema, stg)
            else:
                for c in cols:
                    if c not in have:
                        cur.execute(f'ALTER TABLE "{schema}"."{stg}" ADD COLUMN IF NOT EXISTS "{c}" TEXT')
                        log.warning("  %s.%s: added missing column %s", schema, stg, c)
                cur.execute(f'TRUNCATE TABLE "{schema}"."{stg}"')
            if rows:
                data = [[r.get(c, "") for c in tdef.columns] for r in rows]
                q = f'INSERT INTO "{schema}"."{stg}" (' + ", ".join(f'"{c}"' for c in cols) + ") VALUES %s"
                extras.execute_values(cur, q, data, page_size=1000)
            counts[stg] = len(rows)
    return counts


# =============================================================================
# the run
# =============================================================================
def collect_changed_keys(rd: Reader, spec: ObjectSpec, since: date, companies: Sequence[str], today: date,
                         only: Optional[Set[str]]) -> Tuple[Set[str], Dict[str, Any]]:
    keys: Set[str] = set()
    report: Dict[str, Any] = {}
    for s in spec.signals:
        if only and s.name not in only:
            continue
        t0 = time.perf_counter()
        fields = list(dict.fromkeys([s.key_field, *s.fields]))
        where = ex.and_all([f"{s.date_field} >= {ex.quote(ymd(since))}", fill(s.extra, companies, today)])
        try:
            rd.check_fields(s.table, [s.date_field, *fields])
            rows = rd.read_where(s.table, fields, where)
        except (ex.ExtractionError, IncrementalError) as exc:
            if not s.optional:
                raise
            msg = str(exc).splitlines()[0]
            log.warning("  signal %-22s skipped: %s", s.name, msg)
            report[s.name] = {"skipped": msg}
            continue
        found = {(s.to_key(r) if s.to_key else r.get(s.key_field, "")).strip() for r in rows}
        found.discard("")
        new = found - keys
        keys |= found
        report[s.name] = {"rows": len(rows), "keys": len(found), "new_keys": len(new),
                          "seconds": round(time.perf_counter() - t0, 1)}
        log.info("  signal %-22s %s.%s >= %s : %6d keys (%d not seen in earlier signals)",
                 s.name, s.table, s.date_field, ymd(since), len(found), len(new))
    return keys, report


def read_family(rd: Reader, spec: ObjectSpec, doc_keys: Optional[Set[str]], anchor_where: Optional[str],
                companies: Sequence[str], today: date, verbose: bool = True) -> List[Tuple[TableDef, List[Dict[str, str]]]]:
    sets: Dict[str, Set[str]] = {}
    results: List[Tuple[TableDef, List[Dict[str, str]]]] = []
    for i, t in enumerate(spec.tables):
        t0, c0 = time.perf_counter(), rd.calls
        rd.check_fields(t.table, list(dict.fromkeys(t.columns + [t.filter_field])))
        extra = fill(t.extra, companies, today)
        if i == 0 and anchor_where is not None:
            rows = rd.read_where(t.table, t.columns, ex.and_all([anchor_where, extra]))
        else:
            values = doc_keys if (i == 0 and doc_keys is not None) else sets.get(t.source, set())
            rows = rd.read_by_values(t.table, t.columns, t.filter_field, sorted(values), extra)
        rows = [{c: r.get(c, "") for c in t.columns} for r in rows]
        if i == 0:
            sets[DOC] = {r.get(spec.doc_key, "") for r in rows} - {""}
        for col, name in t.key_out.items():
            sets.setdefault(name, set()).update(v for v in (r.get(col, "") for r in rows) if v)
        results.append((t, rows))
        log.log(logging.INFO if verbose else logging.DEBUG, "  %-8s %-24s %7d rows  %3d call(s)  %5.1fs", t.table,
                (t.stg_name or t.table).lower(), len(rows), rd.calls - c0, time.perf_counter() - t0)
    return results


def date_fields(rd: Reader, spec: ObjectSpec, out_dir: Path) -> int:
    """--list-date-fields: every date / time / timestamp column of the family's tables, from DD03L + DD04T."""
    tables = list(dict.fromkeys([t.table for t in spec.tables] + [s.table for s in spec.signals] +
                                spec.extra_discovery_tables))
    used = {(s.table, s.date_field): s.name for s in spec.signals}
    rows_out: List[Dict[str, str]] = []
    for table in tables:
        try:
            dd = rd.r.read("DD03L", ["FIELDNAME", "POSITION", "DATATYPE", "LENG", "ROLLNAME"],
                           f"TABNAME = {ex.quote(table)} AND AS4LOCAL = 'A' AND AS4VERS = '0000'")
        except ex.ExtractionError as exc:
            log.warning("%s: DD03L not readable (%s)", table, exc)
            continue
        for r in dd:
            n, typ, roll = r.get("FIELDNAME", ""), r.get("DATATYPE", ""), r.get("ROLLNAME", "")
            if not n or n.startswith("."):
                continue
            kind = ("date" if typ == "DATS" else "time" if typ == "TIMS" else
                    "timestamp" if (typ == "DEC" and r.get("LENG", "").lstrip("0") in ("15", "21")
                                    and any(k in roll.upper() for k in ("TSTMP", "TIMESTAMP", "TSTAMP", "TZNTSTMP")))
                    else "")
            if kind:
                rows_out.append({"table": table, "field": n, "kind": kind, "data_element": roll,
                                 "position": r.get("POSITION", "")})
    # texts of the data elements
    rolls = sorted({x["data_element"] for x in rows_out if x["data_element"]})
    texts: Dict[str, str] = {}
    for batch in chunked(rolls, 100):
        try:
            for r in rd.r.read("DD04T", ["ROLLNAME", "DDTEXT"], ex.and_all([
                    ex.value_list_condition("ROLLNAME", batch, rd.syntax), "DDLANGUAGE = 'E'", "AS4LOCAL = 'A'"])):
                texts[r["ROLLNAME"]] = r.get("DDTEXT", "")
        except ex.ExtractionError as exc:
            log.warning("DD04T not readable (%s): descriptions left empty", exc)
            break
    for x in rows_out:
        x["description"] = texts.get(x["data_element"], "")
        x["watermark_signal"] = used.get((x["table"], x["field"]), "")
        x["note"] = spec.date_field_notes.get(f"{x['table']}.{x['field']}", "")
    rows_out.sort(key=lambda x: (tables.index(x["table"]), x["position"]))
    print(f"\nDate / time columns of the {spec.name} tables ({spec.system}) - {len(rows_out)} found\n")
    print(f"{'TABLE':<8} {'FIELD':<16} {'KIND':<9} {'SIGNAL':<20} {'DESCRIPTION':<40} NOTE")
    last = ""
    for x in rows_out:
        if x["table"] != last and last:
            print()
        last = x["table"]
        print(f"{x['table']:<8} {x['field']:<16} {x['kind']:<9} {x['watermark_signal']:<20} "
              f"{x['description'][:40]:<40} {x['note']}")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{spec.name.lower()}_{spec.system.lower()}_date_fields.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["table", "field", "kind", "data_element", "description",
                                          "watermark_signal", "note", "position"])
        w.writeheader()
        w.writerows(rows_out)
    print(f"\nCSV: {path}")
    return EXIT_OK


def build_parser(spec: ObjectSpec) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=f"{spec.title}: incremental extraction ({spec.system}) into {spec.stg_prefix}_* staging.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="First run: --mode full --date-from YYYYMMDD (sets the watermark). Then daily: no arguments.\n"
               "Exit codes: 0 ok, 1 failed, 2 wrong arguments / no watermark yet.")
    ap.add_argument("--mode", choices=["incremental", "full"], default="incremental")
    ap.add_argument("--company-codes", help="comma-separated (default: env COMPANY_CODES)")
    ap.add_argument("--since", help="incremental: changed since this date (YYYYMMDD) instead of the watermark")
    ap.add_argument("--overlap-days", type=int, default=spec.overlap_days,
                    help=f"days re-read before the watermark (default {spec.overlap_days})")
    ap.add_argument("--date-from", help="full: first document date (YYYYMMDD)")
    ap.add_argument("--date-to", help="full: last document date (default: today)")
    ap.add_argument("--window-days", type=int, default=15, help="full: anchor read in windows of N days (default 15)")
    ap.add_argument("--set-watermark", action="store_true",
                    help="full: set the watermark to today even when --date-to is in the past")
    ap.add_argument("--signals", help="incremental: only these signals (comma-separated names)")
    ap.add_argument("--max-keys", type=int, default=int(os.getenv("INCR_MAX_KEYS", "100000")),
                    help="stop when more documents changed than this (default 100000): run a full load instead")
    ap.add_argument("--dry-run", action="store_true",
                    help="collect and count the changed documents; write nothing, keep the watermark")
    ap.add_argument("--call-proc", action="store_true",
                    help=f"after loading staging, run {spec.procedure or 'the load procedure'}")
    ap.add_argument("--stg-prefix", default=os.getenv("INCR_STG_PREFIX", spec.stg_prefix),
                    help=f"staging table prefix (default {spec.stg_prefix})")
    ap.add_argument("--list-date-fields", action="store_true",
                    help="list every date / time column of the tables (DD03L + DD04T) and exit")
    ap.add_argument("--fake-sap", action="store_true", help=argparse.SUPPRESS)
    return ap


def _logger(spec: ObjectSpec, run_id: str) -> Path:
    log_dir = Path(os.getenv("LOG_DIR", "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{spec.name.lower()}_incremental_{run_id}.log"
    root = logging.getLogger("picfare")
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"))
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%H:%M:%S"))
    root.addHandler(fh)
    root.addHandler(ch)
    root.propagate = False
    return path


def run(spec: ObjectSpec, argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser(spec).parse_args(argv)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    log_path = _logger(spec, run_id)
    companies = [c.strip().upper() for c in (args.company_codes or os.getenv("COMPANY_CODES", "1100")).split(",")
                 if c.strip()]
    today = date.today()
    started = time.perf_counter()
    log.info("=" * 78)
    log.info("%s | %s | mode=%s | company codes %s | run %s", spec.title, spec.system, args.mode,
             ",".join(companies), run_id)
    log.info("Log file: %s", log_path)

    sap = None
    conn = None
    schema = ""
    summary: Dict[str, Any] = {"run_id": run_id, "object": spec.name, "system": spec.system, "mode": args.mode,
                               "company_codes": companies, "status": "FAILED"}
    try:
        if args.overlap_days < 0 or args.window_days < 1 or args.max_keys < 1:
            raise IncrementalError("--overlap-days >= 0, --window-days >= 1 and --max-keys >= 1 please.", code=EXIT_USAGE)
        tuning = ex.Tuning()
        sap = open_sap(spec.system, args.fake_sap, tuning.rfc_timeout_s)
        rd = Reader(sap, tuning)

        if args.list_date_fields:
            return date_fields(rd, spec, Path(os.getenv("LOG_DIR", "logs")))

        conn = pg_connection()
        schema = staging_schema(spec.system)
        with conn.cursor() as cur:
            ensure_control_tables(cur, schema)
            wms = read_watermarks(cur, schema, spec.name, companies)
        conn.commit()

        doc_keys: Optional[Set[str]] = None
        anchor_windows: List[Tuple[date, date]] = []
        since: Optional[date] = None
        new_wm: Optional[date] = None

        if args.mode == "incremental":
            if args.since:
                since = parse_ymd(args.since, "--since")
            else:
                missing = [c for c, w in wms.items() if w is None]
                if missing:
                    raise IncrementalError(
                        f"No watermark yet for {spec.name} / company code(s) {', '.join(missing)}.",
                        "Run a full load first (it sets the watermark): --mode full --date-from YYYYMMDD; "
                        "or give --since YYYYMMDD.", code=EXIT_USAGE)
                since = min(w for w in wms.values() if w) - timedelta(days=args.overlap_days)
            log.info("Watermarks: %s", ", ".join(f"{c}={w or '-'}" for c, w in wms.items()))
            log.info("Changed since %s (watermark - %d day overlap)", since, 0 if args.since else args.overlap_days)
            only = {s.strip() for s in args.signals.split(",")} if args.signals else None
            if only:
                unknown = only - {s.name for s in spec.signals}
                if unknown:
                    raise IncrementalError(f"Unknown signal(s): {', '.join(sorted(unknown))}.",
                                           "Signals: " + ", ".join(s.name for s in spec.signals), code=EXIT_USAGE)
            log.info("Collecting changed %s keys …", spec.doc_key)
            doc_keys, sig_report = collect_changed_keys(rd, spec, since, companies, today, only)
            summary["signals"] = sig_report
            log.info("Changed documents (before company filter): %d", len(doc_keys))
            if len(doc_keys) > args.max_keys:
                raise IncrementalError(f"{len(doc_keys)} documents changed since {since}: more than --max-keys "
                                       f"{args.max_keys}.", "Run a full load for that period instead, or raise --max-keys.")
            new_wm = today
        else:
            if not args.date_from:
                raise IncrementalError("--mode full needs --date-from YYYYMMDD.", code=EXIT_USAGE)
            d_from = parse_ymd(args.date_from, "--date-from")
            d_to = parse_ymd(args.date_to, "--date-to") if args.date_to else today
            if d_from > d_to:
                raise IncrementalError("--date-from is after --date-to.", code=EXIT_USAGE)
            d = d_from
            while d <= d_to:
                e = min(d + timedelta(days=args.window_days - 1), d_to)
                anchor_windows.append((d, e))
                d = e + timedelta(days=1)
            new_wm = today if (d_to >= today - timedelta(days=1) or args.set_watermark) else None
            log.info("Full load %s .. %s in %d window(s)%s", d_from, d_to, len(anchor_windows),
                     "" if new_wm else " (watermark unchanged: --date-to is in the past; add --set-watermark)")

        if args.dry_run:
            if doc_keys is not None:
                anchor = spec.tables[0]
                rows = rd.read_by_values(anchor.table, [spec.doc_key], spec.doc_key, sorted(doc_keys),
                                         fill(anchor.extra, companies, today))
                summary["doc_keys"] = len({r[spec.doc_key] for r in rows})
                log.info("DRY RUN: %d of the %d changed keys belong to company code(s) %s. Nothing written.",
                         summary["doc_keys"], len(doc_keys), ",".join(companies))
            else:
                log.info("DRY RUN: full load windows listed above. Nothing written.")
            summary["status"] = "DRY_RUN"
            return EXIT_OK

        with conn.cursor() as cur:
            cur.execute(f'INSERT INTO "{schema}".{RUN_TABLE} (run_id, object_name, sap_system, mode, company_codes, '
                        f'changed_since, window_to, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                        (run_id, spec.name, spec.system, args.mode, ",".join(companies), since,
                         anchor_windows[-1][1] if anchor_windows else today, "RUNNING"))
        conn.commit()

        log.info("Reading the documents from SAP (%s) …", rd.r.function)
        if doc_keys is not None:
            results = read_family(rd, spec, doc_keys, None, companies, today)
        else:
            results = []
            for (a, b) in anchor_windows:
                where = fill(spec.full_anchor_where, companies, today, date_from=ymd(a), date_to=ymd(b))
                part = read_family(rd, spec, None, where, companies, today, verbose=False)
                log.info("  window %s .. %s : %6d documents", a, b, len(part[0][1]))
                if not results:
                    results = part
                else:
                    results = [(t, rows + more) for (t, rows), (_t, more) in zip(results, part)]
            results = [(t, _dedupe(rows)) for t, rows in results]
            for t, rows in results:
                log.info("  %-8s %-24s %7d rows", t.table, (t.stg_name or t.table).lower(), len(rows))
        n_docs = len({r.get(spec.doc_key, "") for r in results[0][1]}) if results else 0
        summary["doc_keys"] = n_docs
        log.info("Documents to replace: %d", n_docs)

        log.info("Writing staging (%s.%s_*) …", schema, args.stg_prefix)
        counts = write_staging(conn, schema, args.stg_prefix, results)
        conn.commit()
        summary["table_rows"] = counts

        proc_called = False
        if args.call_proc:
            if not spec.procedure:
                raise IncrementalError("This object has no load procedure configured.")
            log.info("Calling %s", spec.procedure)
            with conn.cursor() as cur:
                cur.execute(spec.procedure)
            conn.commit()
            proc_called = True

        with conn.cursor() as cur:
            if new_wm:
                write_watermarks(cur, schema, spec.name, companies, new_wm, args.mode, run_id)
            cur.execute(f'UPDATE "{schema}".{RUN_TABLE} SET finished_at = now(), status = %s, doc_keys = %s, '
                        f'signals = %s, table_rows = %s, procedure_called = %s, watermark_set = %s WHERE run_id = %s',
                        ("SUCCESS", n_docs, json.dumps(summary.get("signals")), json.dumps(counts), proc_called,
                         new_wm, run_id))
        conn.commit()
        summary.update(status="SUCCESS", watermark_set=str(new_wm) if new_wm else None, procedure_called=proc_called,
                       rfc_calls=rd.calls)
        log.info("Watermark: %s", f"set to {new_wm}" if new_wm else "unchanged")
        if not args.call_proc and spec.procedure:
            log.info("Procedure NOT called (add --call-proc once %s is confirmed to merge by %s).",
                     spec.procedure, spec.doc_key)
        return EXIT_OK
    except IncrementalError as exc:
        summary["error"] = str(exc)
        log.error("%s", exc)
        if exc.hint:
            log.error("  -> %s", exc.hint)
        return exc.code
    except ex.ExtractionError as exc:
        summary["error"] = str(exc)
        log.error("%s", exc)
        hint = getattr(exc, "hint", "")
        if hint:
            log.error("  -> %s", hint)
        return EXIT_FAIL
    except Exception as exc:  # unexpected: full traceback in the log file
        summary["error"] = f"{type(exc).__name__}: {exc}"
        log.exception("Unexpected error: %s", exc)
        return EXIT_FAIL
    finally:
        summary["seconds"] = round(time.perf_counter() - started, 1)
        if conn is not None:
            try:
                conn.rollback()
                if summary["status"] == "FAILED" and schema:
                    with conn.cursor() as cur:
                        cur.execute(f'UPDATE "{schema}".{RUN_TABLE} SET finished_at = now(), status = %s, error = %s '
                                    f'WHERE run_id = %s', ("FAILED", summary.get("error", "")[:2000], run_id))
                    conn.commit()
            except Exception:
                pass
            conn.close()
        if sap is not None:
            sap.close()
        try:
            out = Path(os.getenv("LOG_DIR", "logs")) / f"{spec.name.lower()}_incremental_{run_id}.json"
            out.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
        except OSError:
            pass
        log.info("%s in %.1fs", summary["status"], summary["seconds"])


def _dedupe(rows: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen, out = set(), []
    for r in rows:
        k = tuple(sorted(r.items()))
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out
