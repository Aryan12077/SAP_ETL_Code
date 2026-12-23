r"""
SAP Table Catalogue Extraction — Centralized Registry  (HANA)
=================================================================
Follows the logic of sap_tcode_extractor.py (read the SAP catalogue over RFC, merge the texts, UPSERT into ONE
registry per system, never delete, mark what disappeared ``is_active = FALSE``) — but for the TABLES of the
HANA system: one row per table with table-level data only. Field-level metadata is NOT extracted here; that
stays with HANA\HANA_metadata_extraction.py for the tables you list there.

Registry:  {schema}.sap_hana_table_metadata     (schema = connections.get_postgres_schema("HANA") → sap_stg_hana)

Per table
─────────
  sap_table_name, sap_table_desc ........ DD02L.TABNAME, DD02T.DDTEXT (your language, English fallback)
  sap_table_class ........................ DD02L.TABCLASS   TRANSP / CLUSTER / POOL (/ VIEW if asked)
  sap_delivery_class ..................... DD02L.CONTFLAG   A application, C customizing, L temporary, S/W system …
  sap_client_dependent ................... DD02L.CLIDEP     X = has a client field (MANDT)
  sap_maintenance_flag ................... DD02L.MAINFLAG   SE16/SM30 maintenance allowed
  sap_changed_on / sap_changed_by ........ DD02L.AS4DATE (+AS4TIME) / AS4USER  — last dictionary change
  sap_data_class, sap_size_category ...... DD09L.TABART / TABKAT  (technical settings)
  sap_buffering .......................... DD09L.BUFALLOW / PUFFERUNG
  sap_package, sap_original_system ....... TADIR.DEVCLASS / SRCSYSTEM  (R3TR TABL)
  is_custom .............................. name starts with Z or Y, or the package does
  column_count, key_column_count ......... counted from DD03L (TABNAME, FIELDNAME, KEYFLAG only — no field rows
                                           are stored); .INCLUDE / .APPEND markers not counted

How it keeps the SAP load low
─────────────────────────────
  • No ROWSKIPS paging: DD02L / DD02T / DD09L / TADIR are read by table-name ranges, each call capped at
    ALLTAB_ROWCOUNT rows (a larger range is split into longer prefixes).
  • Column counts read only 3 narrow DD03L fields, ALLTAB_BATCH tables per call, and only for tables that are
    new or whose DD02L change date/time moved since the last run (ALLTAB_FORCE=Y recounts all).
  • Commit after every batch: stop it any time and run it again — it continues.
  • ALLTAB_PAUSE_S seconds between RFC calls.

Settings (all optional)
───────────────────────
  ALLTAB_CLASSES   table classes                     default TRANSP,CLUSTER,POOL   (add VIEW for views)
  ALLTAB_PREFIXES  only tables starting with these   default all, e.g. Z,Y
  ALLTAB_COUNTS    N = skip the column counts        default Y
  ALLTAB_BATCH     tables per DD03L count call       default 200
  ALLTAB_ROWCOUNT  max rows per range call           default 20000
  ALLTAB_PAUSE_S   pause between RFC calls (s)       default 0.2
  ALLTAB_FORCE     Y = recount every table           default N

Run from the PICFARE FINAL folder (S/4HANA reachable through the SAP router):
    venv\Scripts\python "HANA\HANA_all_tables_metadata.py"
"""

from __future__ import annotations

import os
import sys

# ── Path setup (identical to the metadata scripts) ─────────────
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_THIS_DIR, os.path.dirname(_THIS_DIR), os.path.dirname(os.path.dirname(_THIS_DIR))):
    if _p not in sys.path:
        sys.path.append(_p)

# connections.py must be imported BEFORE pyrfc / psycopg2 (.env + DLL paths)
from connections import (  # noqa: E402
    get_postgres_connection,
    get_postgres_schema,
    get_sap_connection,
)

import hashlib   # noqa: E402
import logging   # noqa: E402
import time      # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from typing import Any, Dict, Iterable, List, Optional, Tuple  # noqa: E402

from psycopg2 import extras  # noqa: E402
from pyrfc import ABAPApplicationError, ABAPRuntimeError, CommunicationError  # noqa: E402


# ═══════════════════════════════════════════════════════════════
# ★  CONFIGURATION
# ═══════════════════════════════════════════════════════════════

SAP_SYSTEM: str = "HANA"          # fixed: this script only reads the HANA system
SAP_LANGUAGE: str = os.getenv("SAP_LANGUAGE", os.getenv("SAP_LANG", "EN"))
SOURCE_CONNECTION_ID: str = os.getenv("HANA_CONNECTION_ID", SAP_SYSTEM)
CATALOG_TABLE: str = "sap_hana_table_metadata"


def _env_list(name: str, default: str = "") -> List[str]:
    return [v.strip().upper() for v in os.getenv(name, default).split(",") if v.strip()]


def _env_flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().upper() in ("Y", "YES", "1", "TRUE")


TABLE_CLASSES: List[str] = _env_list("ALLTAB_CLASSES", "TRANSP,CLUSTER,POOL")
PREFIXES: List[str] = _env_list("ALLTAB_PREFIXES", "")
WITH_COUNTS: bool = _env_flag("ALLTAB_COUNTS", "Y")
BATCH_TABLES: int = max(1, int(os.getenv("ALLTAB_BATCH", "200") or 200))
ROWCOUNT: int = max(1000, int(os.getenv("ALLTAB_ROWCOUNT", "20000") or 20000))
PAUSE_S: float = float(os.getenv("ALLTAB_PAUSE_S", "0.2") or 0)
FORCE: bool = _env_flag("ALLTAB_FORCE", "N")
MAX_RETRIES: int = 3

DD02L_FIELDS: List[str] = ["TABNAME", "TABCLASS", "CONTFLAG", "CLIDEP", "MAINFLAG", "AS4USER", "AS4DATE", "AS4TIME"]
DD09L_FIELDS: List[str] = ["TABNAME", "TABART", "TABKAT", "BUFALLOW", "PUFFERUNG"]
TADIR_FIELDS: List[str] = ["OBJ_NAME", "DEVCLASS", "SRCSYSTEM"]

# characters of SAP table names, in binary order (how SAP compares them in a range)
NAME_CHARS: str = "/0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_"

SAP_LANG_2_TO_1: Dict[str, str] = {
    "EN": "E", "DE": "D", "FR": "F", "ES": "S", "IT": "I",
    "JA": "J", "PT": "P", "RU": "R", "ZH": "1", "KO": "3",
}


def normalize_sap_lang(lang: str) -> str:
    clean = lang.strip().upper()
    return SAP_LANG_2_TO_1.get(clean, clean[:1] if clean else "E")


# ═══════════════════════════════════════════════════════════════
# LOGGING
# ═══════════════════════════════════════════════════════════════

def _build_logger() -> logging.Logger:
    log_dir = os.getenv("LOG_DIR", os.path.join(_THIS_DIR, "logs"))
    os.makedirs(log_dir, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(log_dir, f"sap_hana_table_catalog_{run_id}.log")
    log = logging.getLogger(f"sap_hana_table_catalog.{run_id}")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(funcName)s | %(message)s"))
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%H:%M:%S"))
    log.addHandler(fh)
    log.addHandler(ch)
    log.info("Log file: %s", log_file)
    return log


# ═══════════════════════════════════════════════════════════════
# HELPER FUNCTIONS
# ═══════════════════════════════════════════════════════════════

HASH_KEYS = ("sap_table_desc", "sap_table_class", "sap_delivery_class", "sap_client_dependent",
             "sap_maintenance_flag", "sap_changed", "sap_changed_by", "sap_data_class", "sap_size_category",
             "sap_buffering", "sap_package", "sap_original_system")


def compute_metadata_hash(rec: Dict[str, Any]) -> str:
    """SHA-256 of the table-level metadata for change detection."""
    return hashlib.sha256("|".join(str(rec.get(k, "") or "") for k in HASH_KEYS).encode("utf-8")).hexdigest()


def _safe_str(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    v = str(value).strip()
    return v if v else None


def _sap_date(value: Optional[str]) -> Optional[str]:
    v = (value or "").strip()
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if len(v) == 8 and v.isdigit() and v != "00000000" else None


def _quote(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def _succ(prefix: str) -> Optional[str]:
    """Smallest string greater than every string starting with prefix (binary order); None = no upper bound."""
    while prefix:
        last = prefix[-1]
        if ord(last) < 0x7E:
            return prefix[:-1] + chr(ord(last) + 1)
        prefix = prefix[:-1]
    return None


def _tokens(where: str) -> Iterable[str]:
    buf, in_q = "", False
    for ch in where:
        if ch == "'":
            in_q = not in_q
        if ch == " " and not in_q:
            if buf:
                yield buf
            buf = ""
        else:
            buf += ch
    if buf:
        yield buf


def options_from_where(where: str) -> List[Dict[str, str]]:
    """Split a WHERE clause into RFC OPTIONS rows of at most 72 characters, never inside a quoted literal."""
    rows: List[Dict[str, str]] = []
    line = ""
    for token in _tokens(where):
        add = token if not line else " " + token
        if len(line) + len(add) > 72:
            rows.append({"TEXT": line})
            line = token
        else:
            line += add
    if line:
        rows.append({"TEXT": line})
    return rows


def in_clause(field: str, values: List[str]) -> str:
    return f"{field} IN ( " + " , ".join(_quote(v) for v in values) + " )"


# ═══════════════════════════════════════════════════════════════
# ★  SAP TABLE CATALOGUE EXTRACTOR
# ═══════════════════════════════════════════════════════════════

class SAPTableCatalogExtractor:
    """Reads DD02L / DD02T / DD09L / TADIR (and DD03L for counts) over RFC_READ_TABLE, by name ranges."""

    def __init__(self, system_type: str, language: str, log: logging.Logger) -> None:
        self._system = system_type
        self._log = log
        self.calls = 0
        norm = normalize_sap_lang(language)
        self.langs = [norm] + (["E"] if norm != "E" else [])
        self._log.info("Connecting to SAP %s …", system_type)
        self.conn = get_sap_connection(system_type)
        self._log.info("SAP connection established. Language candidates: %s", self.langs)
        self.dd02l_fields = self._available("DD02L", DD02L_FIELDS)
        self.dd09l_fields = self._available("DD09L", DD09L_FIELDS)
        self.tadir_fields = self._available("TADIR", TADIR_FIELDS)

    # ── RFC ───────────────────────────────────────────────────
    def read(self, table: str, fields: List[str], where: str = "", rowcount: int = 0) -> List[Dict[str, str]]:
        for attempt in range(1, MAX_RETRIES + 2):
            try:
                if PAUSE_S and self.calls:
                    time.sleep(PAUSE_S)
                self.calls += 1
                res = self.conn.call("RFC_READ_TABLE", QUERY_TABLE=table, DELIMITER="",
                                     FIELDS=[{"FIELDNAME": f} for f in fields],
                                     OPTIONS=options_from_where(where), ROWCOUNT=rowcount)
                meta = res.get("FIELDS", [])
                # no delimiter: fixed offsets from FIELDS, so no character in a text can shift the columns
                return [{m["FIELDNAME"]: e["WA"][int(m["OFFSET"]):int(m["OFFSET"]) + int(m["LENGTH"])].strip()
                         for m in meta} for e in res.get("DATA", [])]
            except (ABAPApplicationError, ABAPRuntimeError):
                raise
            except CommunicationError as exc:
                if attempt > MAX_RETRIES:
                    raise
                self._log.warning("[%s] communication error (%s) — reconnecting, retry %d", table, exc, attempt)
                time.sleep(5 * attempt)
                self.conn = get_sap_connection(self._system)
        return []

    def _available(self, dict_table: str, desired: List[str]) -> List[str]:
        """Fields of a dictionary table that exist in this SAP release (the name field always kept)."""
        try:
            rows = self.read("DD03L", ["FIELDNAME"], f"TABNAME = '{dict_table}' AND AS4LOCAL = 'A'")
            have = {r["FIELDNAME"] for r in rows}
            ok = [f for f in desired if f in have]
            missing = [f for f in desired if f not in have]
            if missing:
                self._log.warning("Fields not in %s in this release (left empty): %s", dict_table, missing)
            return ok or desired[:1]
        except Exception:  # noqa: BLE001
            self._log.warning("Cannot verify %s — reading the name field only.", dict_table)
            return desired[:1]

    # ── Range reading (no ROWSKIPS) ───────────────────────────
    def read_by_name_ranges(self, table: str, fields: List[str], name_field: str, extra: str) -> List[Dict[str, str]]:
        """All rows of `table` matching `extra`, read prefix range by prefix range; a range that reaches ROWCOUNT is
        split into longer prefixes, so no call returns more than ROWCOUNT rows."""
        out: List[Dict[str, str]] = []
        todo: List[str] = list(PREFIXES) if PREFIXES else list(NAME_CHARS)
        while todo:
            prefix = todo.pop(0)
            conds = [extra] if extra else []
            conds.append(f"{name_field} >= {_quote(prefix)}")
            upper = _succ(prefix)
            if upper:
                conds.append(f"{name_field} < {_quote(upper)}")
            rows = self.read(table, fields, " AND ".join(conds), rowcount=ROWCOUNT + 1)
            if len(rows) <= ROWCOUNT:
                out.extend(rows)
                continue
            if len(prefix) >= 30:
                raise RuntimeError(f"{table}: more than {ROWCOUNT} rows for the name {prefix!r}")
            self._log.info("[%s] range %r has more than %d rows — splitting.", table, prefix, ROWCOUNT)
            exact = " AND ".join(([extra] if extra else []) + [f"{name_field} = {_quote(prefix)}"])
            out.extend(self.read(table, fields, exact))
            todo[0:0] = [prefix + c for c in NAME_CHARS]
        self._log.info("%s: %d rows.", table, len(out))
        return out

    # ── Catalogue ─────────────────────────────────────────────
    def extract(self) -> Dict[str, Dict[str, Any]]:
        classes = in_clause("TABCLASS", TABLE_CLASSES) if TABLE_CLASSES else ""
        extra = " AND ".join(c for c in ("AS4LOCAL = 'A' AND AS4VERS = '0000'", classes) if c)
        self._log.info("DD02L: reading the tables (%s) …", ", ".join(TABLE_CLASSES) or "all classes")
        tables: Dict[str, Dict[str, Any]] = {}
        for r in self.read_by_name_ranges("DD02L", self.dd02l_fields, "TABNAME", extra):
            name = _safe_str(r.get("TABNAME"))
            if not name:
                continue
            tables[name] = {
                "sap_table_name": name,
                "sap_table_desc": None,
                "sap_table_class": _safe_str(r.get("TABCLASS")),
                "sap_delivery_class": _safe_str(r.get("CONTFLAG")),
                "sap_client_dependent": _safe_str(r.get("CLIDEP")),
                "sap_maintenance_flag": _safe_str(r.get("MAINFLAG")),
                "sap_changed_on": _sap_date(r.get("AS4DATE")),
                "sap_changed": f"{r.get('AS4DATE', '')}{r.get('AS4TIME', '')}".strip() or None,
                "sap_changed_by": _safe_str(r.get("AS4USER")),
                "sap_data_class": None, "sap_size_category": None, "sap_buffering": None,
                "sap_package": None, "sap_original_system": None,
            }
        if not tables:
            return tables

        for lang in self.langs:
            if all(t["sap_table_desc"] for t in tables.values()):
                break
            self._log.info("DD02T: table descriptions (language %s) …", lang)
            for r in self.read_by_name_ranges("DD02T", ["TABNAME", "DDTEXT"], "TABNAME",
                                              f"DDLANGUAGE = '{lang}' AND AS4LOCAL = 'A'"):
                t = tables.get(r.get("TABNAME", ""))
                if t is not None and not t["sap_table_desc"]:
                    t["sap_table_desc"] = _safe_str(r.get("DDTEXT"))

        if len(self.dd09l_fields) > 1:
            self._log.info("DD09L: technical settings …")
            for r in self.read_by_name_ranges("DD09L", self.dd09l_fields, "TABNAME",
                                              "AS4LOCAL = 'A' AND AS4VERS = '0000'"):
                t = tables.get(r.get("TABNAME", ""))
                if t is not None:
                    t["sap_data_class"] = _safe_str(r.get("TABART"))
                    t["sap_size_category"] = _safe_str(r.get("TABKAT"))
                    buf = " ".join(v for v in (_safe_str(r.get("BUFALLOW")), _safe_str(r.get("PUFFERUNG"))) if v)
                    t["sap_buffering"] = buf or None

        if len(self.tadir_fields) > 1:
            self._log.info("TADIR: packages …")
            for r in self.read_by_name_ranges("TADIR", self.tadir_fields, "OBJ_NAME",
                                              "PGMID = 'R3TR' AND OBJECT = 'TABL'"):
                t = tables.get(r.get("OBJ_NAME", ""))
                if t is not None:
                    t["sap_package"] = _safe_str(r.get("DEVCLASS"))
                    t["sap_original_system"] = _safe_str(r.get("SRCSYSTEM"))

        for t in tables.values():
            n, pkg = t["sap_table_name"], t["sap_package"] or ""
            t["is_custom"] = n[:1] in ("Z", "Y") or pkg[:1] in ("Z", "Y")
            t["metadata_hash"] = compute_metadata_hash(t)
        return tables

    def column_counts(self, tables: List[str]) -> Dict[str, Tuple[int, int]]:
        """(columns, key columns) per table from DD03L — only TABNAME, FIELDNAME, KEYFLAG are read."""
        rows = self.read("DD03L", ["TABNAME", "FIELDNAME", "KEYFLAG"],
                         "AS4LOCAL = 'A' AND AS4VERS = '0000' AND " + in_clause("TABNAME", tables))
        out: Dict[str, List[int]] = {}
        for r in rows:
            if r.get("FIELDNAME", "").startswith("."):     # .INCLUDE / .APPEND markers
                continue
            c = out.setdefault(r["TABNAME"], [0, 0])
            c[0] += 1
            c[1] += 1 if r.get("KEYFLAG") == "X" else 0
        return {t: (v[0], v[1]) for t, v in out.items()}

    def close(self) -> None:
        if self.conn:
            self.conn.close()
            self._log.info("SAP connection closed (%d RFC calls).", self.calls)


# ═══════════════════════════════════════════════════════════════
# ★  POSTGRESQL TABLE CATALOGUE REGISTRY
# ═══════════════════════════════════════════════════════════════

class TableCatalogRegistry:
    """One table per SAP system; UPSERT, never delete, inactive when a table is gone from SAP."""

    _COLUMNS: List[str] = [
        "sap_table_name", "sap_table_desc", "sap_table_class", "sap_delivery_class", "sap_client_dependent",
        "sap_maintenance_flag", "sap_changed_on", "sap_changed", "sap_changed_by", "sap_data_class",
        "sap_size_category", "sap_buffering", "sap_package", "sap_original_system", "is_custom",
        "source_connection_id", "sap_system_type", "sap_language",
        "metadata_sync_ts", "is_active", "metadata_hash", "first_discovered_at", "last_updated_at",
    ]
    _UPDATE_COLS: List[str] = [c for c in _COLUMNS if c not in (
        "sap_table_name", "source_connection_id", "sap_language", "first_discovered_at")]

    def __init__(self, cursor, system_type: str, log: logging.Logger) -> None:
        self.cur = cursor
        self._system = system_type
        self._log = log
        self.schema = get_postgres_schema(system_type)
        self.fq_table = f'"{self.schema}"."{CATALOG_TABLE}"'

    def ensure_registry(self) -> None:
        sfx = self._system.lower()
        self.cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}";')
        self.cur.execute(f"""
        CREATE TABLE IF NOT EXISTS {self.fq_table} (
            id                    SERIAL        PRIMARY KEY,

            -- Table information
            sap_table_name        VARCHAR(30)   NOT NULL,
            sap_table_desc        VARCHAR(255),
            sap_table_class       VARCHAR(10),
            sap_delivery_class    VARCHAR(1),
            sap_client_dependent  VARCHAR(1),
            sap_maintenance_flag  VARCHAR(1),
            sap_changed_on        DATE,
            sap_changed           VARCHAR(14),     -- AS4DATE||AS4TIME, drives the column recount
            sap_changed_by        VARCHAR(12),
            sap_data_class        VARCHAR(5),
            sap_size_category     VARCHAR(2),
            sap_buffering         VARCHAR(10),
            sap_package           VARCHAR(30),
            sap_original_system   VARCHAR(10),
            is_custom             BOOLEAN,
            column_count          INTEGER,
            key_column_count      INTEGER,
            columns_counted_ts    TIMESTAMPTZ,
            columns_counted_changed VARCHAR(14),

            -- Registry management
            source_connection_id  VARCHAR(50)   NOT NULL,
            sap_system_type       VARCHAR(10)   NOT NULL,
            sap_language          VARCHAR(2)    NOT NULL DEFAULT 'E',
            metadata_sync_ts      TIMESTAMPTZ,
            is_active             BOOLEAN       NOT NULL DEFAULT TRUE,
            metadata_hash         CHAR(64),
            first_discovered_at   TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_updated_at       TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,

            CONSTRAINT uq_{sfx}_table_metadata UNIQUE (source_connection_id, sap_table_name, sap_language)
        );
        CREATE INDEX IF NOT EXISTS idx_{sfx}_table_metadata_name    ON {self.fq_table} (sap_table_name);
        CREATE INDEX IF NOT EXISTS idx_{sfx}_table_metadata_package ON {self.fq_table} (sap_package);
        """)
        self._log.info("Registry table %s ensured.", self.fq_table)

    def sync(self, tables: Dict[str, Dict[str, Any]], source_id: str, language: str, sync_ts: datetime,
             complete: bool) -> int:
        vals = [tuple(t.get(c) for c in self._COLUMNS[:15]) + (source_id, self._system, language, sync_ts, True,
                                                              t["metadata_hash"], sync_ts, sync_ts)
                for t in tables.values()]
        upd = ", ".join(f"{c} = EXCLUDED.{c}" for c in self._UPDATE_COLS)
        extras.execute_values(self.cur, f"""
            INSERT INTO {self.fq_table} ({", ".join(self._COLUMNS)}) VALUES %s
            ON CONFLICT (source_connection_id, sap_table_name, sap_language) DO UPDATE SET {upd}""",
            vals, page_size=1000)
        if not complete:                 # a prefix-limited run cannot tell which tables are gone
            return 0
        self.cur.execute(f"""
            UPDATE {self.fq_table} SET is_active = FALSE, last_updated_at = %s
            WHERE source_connection_id = %s AND sap_language = %s AND is_active
              AND (metadata_sync_ts IS NULL OR metadata_sync_ts < %s)""",
            (sync_ts, source_id, language, sync_ts))
        return self.cur.rowcount

    def tables_to_count(self, source_id: str, language: str) -> List[str]:
        cond = "" if FORCE else ("AND (columns_counted_ts IS NULL "
                                 "OR columns_counted_changed IS DISTINCT FROM sap_changed)")
        self.cur.execute(f"""
            SELECT sap_table_name FROM {self.fq_table}
            WHERE source_connection_id = %s AND sap_language = %s AND is_active {cond}
            ORDER BY sap_table_name""", (source_id, language))
        names = [r[0] for r in self.cur.fetchall()]
        return [n for n in names if any(n.startswith(p) for p in PREFIXES)] if PREFIXES else names

    def save_counts(self, tables: List[str], counts: Dict[str, Tuple[int, int]], source_id: str,
                    language: str) -> None:
        self.cur.execute(f"""
            UPDATE {self.fq_table} c
            SET column_count = v.n, key_column_count = v.k, columns_counted_ts = now(),
                columns_counted_changed = c.sap_changed
            FROM (SELECT unnest(%s::text[]) AS t, unnest(%s::int[]) AS n, unnest(%s::int[]) AS k) v
            WHERE c.source_connection_id = %s AND c.sap_language = %s AND c.sap_table_name = v.t""",
            (tables, [counts.get(t, (0, 0))[0] for t in tables], [counts.get(t, (0, 0))[1] for t in tables],
             source_id, language))


# ═══════════════════════════════════════════════════════════════
# ▶️  MAIN
# ═══════════════════════════════════════════════════════════════

def main() -> None:
    log = _build_logger()
    system = SAP_SYSTEM
    log.info("═" * 60)
    log.info("SAP Table Catalogue Extraction — %s", system)
    log.info("═" * 60)
    log.info("Registry: %s.%s | classes: %s | prefixes: %s | counts: %s | force: %s",
             get_postgres_schema(system), CATALOG_TABLE, TABLE_CLASSES, PREFIXES or "all", WITH_COUNTS, FORCE)

    extractor: Optional[SAPTableCatalogExtractor] = None
    pg = None
    try:
        # PostgreSQL first: a registry problem stops the run before any SAP read
        pg = get_postgres_connection()
        cur = pg.cursor()
        registry = TableCatalogRegistry(cur, system, log)
        registry.ensure_registry()
        pg.commit()

        extractor = SAPTableCatalogExtractor(system, SAP_LANGUAGE, log)
        tables = extractor.extract()
        if not tables:
            log.warning("No tables found in DD02L — nothing to persist.")
            return
        sync_ts = datetime.now(timezone.utc)
        gone = registry.sync(tables, SOURCE_CONNECTION_ID, SAP_LANGUAGE, sync_ts, complete=not PREFIXES)
        pg.commit()
        log.info("Catalogue: %d tables synced (%d custom), %d no longer in SAP (marked inactive).",
                 len(tables), sum(1 for t in tables.values() if t["is_custom"]), gone)

        if WITH_COUNTS:
            todo = registry.tables_to_count(SOURCE_CONNECTION_ID, SAP_LANGUAGE)
            log.info("Column counts: %d table(s) new or changed since the last count.", len(todo))
            started = time.time()
            for i in range(0, len(todo), BATCH_TABLES):
                batch = todo[i:i + BATCH_TABLES]
                try:
                    counts = extractor.column_counts(batch)
                except (ABAPApplicationError, ABAPRuntimeError) as exc:
                    log.warning("DD03L batch %s…%s failed (%s) — counting table by table.", batch[0], batch[-1], exc)
                    counts = {}
                    for t in batch:
                        try:
                            counts.update(extractor.column_counts([t]))
                        except Exception as exc2:  # noqa: BLE001
                            log.warning("[%s] column count failed, skipped: %s", t, exc2)
                registry.save_counts(batch, counts, SOURCE_CONNECTION_ID, SAP_LANGUAGE)
                pg.commit()
                done = i + len(batch)
                rate = done / max(time.time() - started, 1)
                log.info("Column counts: %d/%d tables (~%.0f min left)", done, len(todo),
                         (len(todo) - done) / max(rate, 0.01) / 60)

        log.info("═" * 60)
        log.info("Table catalogue synchronisation COMPLETE (%d RFC calls).", extractor.calls)
        log.info("═" * 60)
    except KeyboardInterrupt:
        log.warning("Stopped by the user — everything committed so far is kept; run again to continue.")
        if pg:
            pg.rollback()
    except Exception:
        log.exception("Fatal error in the table catalogue extraction.")
        if pg:
            pg.rollback()
        sys.exit(1)
    finally:
        if extractor:
            extractor.close()
        if pg:
            pg.close()
            log.info("PostgreSQL connection closed.")


if __name__ == "__main__":
    main()
