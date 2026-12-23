"""
PICFARE generic SAP -> PostgreSQL extractor
===========================================

One engine for every pipeline designed in the SAP Integration Portal.
The tables, columns, filters, parent/child key chaining, period split and the
post-load procedure all come from the portal pipeline - nothing is hard-coded
per T-code. The existing ECC/HANA scripts are not used or changed.

Extraction logic (taken from the best existing scripts)
-------------------------------------------------------
* sap_material_master_fixed.py
    - RFC output parsed by FIELDS OFFSET/LENGTH (fixed width): a "|" inside an
      SAP value can never shift columns.
    - Every column chunk carries the full primary key; chunks are merged on the
      key, never by row position (ROWSKIPS / row order are not stable on HANA).
    - Key scan first, then half-open key windows: no ROWSKIPS paging at all.
    - Integrity checks: duplicate keys, chunk row sets, rows in PostgreSQL.
    - Key values kept raw (only trailing blanks removed): 'X0080' and ' X0080'
      are different SAP rows.
* COOIS_Production_Orders_New.py / MCP1_Production_Operations_New.py
    - Multi-pass key chaining: parent rows feed the child table's IN filter.
    - IN / OR groups always wrapped in parentheses, so "AND <filter>" applies
      to every group (pitfall P1).
    - BBP_RFC_READ_TABLE first, RFC_READ_TABLE as fallback; IN syntax first,
      OR-chained "=" as fallback.
    - Staging: all TEXT + load_ts + extraction_id; ADD COLUMN IF NOT EXISTS for
      new fields (P21); never dropped.
* *_Orchestrator.py
    - Fortnightly / monthly period batches and CALL <schema>.<prc_load_*>()
      after every batch.

Usage
-----
    # started by the portal's Run button (portal_api writes the run file):
    python -m extractor.extractor --run-file portal/backend/data/runs/<execution>.json --events

    # by hand / Windows Task Scheduler, straight from the portal store:
    python -m extractor.extractor --pipeline <pipeline id>
    python -m extractor.extractor --pipeline <id> --date-from 2026-10-01 --date-to 2026-10-31 --tables AUFK,AFKO
    python -m extractor.extractor --pipeline <id> --dry-run        # read SAP, write nothing
    python -m extractor.extractor --pipeline <id> --fake-sap --dry-run   # no SAP, no writes
    python -m extractor.extractor --pipeline <id> --load-mode full       # incremental pipeline: full reload

Incremental pipelines (pipeline "load": {"mode": "incremental", ...})
--------------------------------------------------------------------
A change-driven document replace, as in HANA/(1) SALES/*_Incremental.py:
  1. watermark and scope from <schema>.portal_load_state (one row per pipeline);
     none yet, a changed scope (tables, columns, filters, units, document key) or
     --load-mode full -> a full load (date window: date from -> today);
  2. otherwise the change signals (table, date field >= watermark - lookback days,
     key field) give the document keys that were created or changed;
  3. the anchor table is read for those keys (its unit / literal filters still apply,
     its date-window filters do not); key-chained tables follow as usual;
  4. staging: rows of those documents are deleted and re-inserted (anchor by the
     document key, chained tables by their join field), tables outside the key
     chain are truncated and reloaded; nothing else in staging changes;
  5. the watermark (run date) is written only when every table succeeded.

Exit code 0 = all tables loaded (and procedures called); 1 = failed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

__version__ = "1.1.0"

HERE = Path(__file__).resolve().parent
PICFARE_ROOT = Path(os.getenv("PICFARE_ROOT", str(HERE.parent))).resolve()
READ_FUNCTIONS = ("BBP_RFC_READ_TABLE", "RFC_READ_TABLE")

SAP_NAME = re.compile(r"^[A-Z0-9_/]{1,30}$")
PG_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
PROC_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,127}$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CLIENT_FIELDS = {"MANDT", "CLIENT", "RCLNT"}

log = logging.getLogger("picfare.extractor")


# =============================================================================
# Errors (code + operator hint, shown in the portal)
# =============================================================================
class ExtractionError(Exception):
    code = "EXTRACTION_FAILED"

    def __init__(self, message: str, hint: Optional[str] = None, code: Optional[str] = None):
        super().__init__(message)
        self.hint = hint
        if code:
            self.code = code


class ConfigError(ExtractionError):
    code = "CONFIG_ERROR"


class DataIntegrityError(ExtractionError):
    code = "DATA_INTEGRITY"


class SapError(ExtractionError):
    code = "SAP_ERROR"


class SapCommunicationError(SapError):
    code = "COMMUNICATION_FAILURE"


class SapLogonError(SapError):
    code = "LOGON_FAILURE"


class SapAbapError(SapError):
    def __init__(self, message: str, key: str = "", hint: Optional[str] = None):
        super().__init__(message, hint, code=key or "ABAP_ERROR")
        self.key = key


class BufferExceeded(SapAbapError):
    pass


class SapMemoryExceeded(SapAbapError):
    """SAP's work process ran out of memory for one read (short dump TSV_TNEW_PAGE_ALLOC_FAILED and friends)."""


#: ABAP runtime errors that mean "the result set of this call was too big for SAP's memory"
SAP_MEMORY_KEYS = {"TSV_TNEW_PAGE_ALLOC_FAILED", "TSV_TNEW_BLOCKS_NO_ROLL_MEMORY", "TSV_TNEW_OCCURS_NO_ROLL_MEMORY",
                   "SYSTEM_NO_ROLL", "SYSTEM_NO_MEMORY", "MEMORY_NO_MORE_PAGING", "SYSTEM_NO_SHM_MEMORY"}


class PgError(ExtractionError):
    code = "PG_ERROR"


HINTS = {
    "COMMUNICATION_FAILURE": "Check the host, the SAP router string and that port 33<sysnr> (or 3299) is open.",
    "SAP_MEMORY": "SAP ran out of memory reading this table, even after splitting the read into key ranges. Filter it "
                  "(company code, plant, dates: step 5) or chain it to a parent table by key (step 4), so only the "
                  "rows the report needs are read.",
    "LOGON_FAILURE": "Check the RFC user in SU01 (locked? password expired?) and the password reference.",
    "TABLE_NOT_AVAILABLE": "The table does not exist in this system, or the RFC user lacks S_TABU_DIS / S_TABU_NAM.",
    "NOT_AUTHORIZED": "The RFC user needs S_TABU_DIS / S_TABU_NAM for this table.",
    "DATA_BUFFER_EXCEEDED": "Lower --max-buffer-width (default 480); the engine already retried with smaller chunks.",
    "OPTION_NOT_VALID": "SAP rejected the WHERE clause. Check the filter values in the pipeline.",
    "NO_READ_FUNCTION": "The RFC user needs S_RFC for BBP_RFC_READ_TABLE or RFC_READ_TABLE.",
    "DRIVER_UNAVAILABLE": "Run with the PICFARE venv and check RFC_SDK_PATH / PG_BIN_PATH in the PICFARE .env.",
}


# =============================================================================
# Tuning
# =============================================================================
@dataclass
class Tuning:
    #: RFC row-width budget for one call (RFC_READ_TABLE limit is 512)
    max_buffer_width: int = int(os.getenv("MAX_BUFFER_WIDTH", "480"))
    #: rows per key window (one RFC call per column chunk per window)
    window_rows: int = int(os.getenv("WINDOW_ROWS", "50000"))
    #: parent key values per child IN-list call
    key_batch: int = int(os.getenv("KEY_BATCH", "500"))
    max_retries: int = int(os.getenv("MAX_RETRIES", "3"))
    retry_delay_s: float = float(os.getenv("RETRY_DELAY_S", "5"))
    #: cancel one RFC call that gets no answer for this long (seconds; 0 = no limit). A sleeping laptop or a
    #: dropped VPN otherwise leaves a call hanging for hours.
    rfc_timeout_s: int = int(os.getenv("RFC_TIMEOUT_S", "900"))
    #: rows per INSERT page
    insert_page: int = 1000

    def __post_init__(self) -> None:
        if not 64 <= self.max_buffer_width <= 512:
            raise ConfigError("max_buffer_width must be between 64 and 512.")
        if self.window_rows < 1 or self.key_batch < 1:
            raise ConfigError("window_rows and key_batch must be positive.")


# =============================================================================
# Progress events (read by the portal's runner) and logging
# =============================================================================
class Events:
    """Writes one JSON line per event to stdout, prefixed with @@EVENT."""

    PREFIX = "@@EVENT "

    def __init__(self, enabled: bool):
        self.enabled = enabled

    def emit(self, type_: str, **data: Any) -> None:
        if not self.enabled:
            return
        payload = {"type": type_, "ts": _utc_now(), **data}
        sys.stdout.write(self.PREFIX + json.dumps(payload, default=str) + "\n")
        sys.stdout.flush()


class _EventLogHandler(logging.Handler):
    def __init__(self, events: Events):
        super().__init__(logging.INFO)
        self._events = events

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._events.emit("log", level=record.levelname, table=getattr(record, "table", None),
                              message=record.getMessage())
        except Exception:  # pragma: no cover - never let logging break a run
            pass


def setup_logging(run_label: str, events: Events, log_dir: Optional[Path] = None) -> Path:
    log_dir = log_dir or Path(os.getenv("EXTRACTOR_LOG_DIR", str(HERE / "logs")))
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"extractor_{run_label}.log"
    log.setLevel(logging.DEBUG)
    log.handlers.clear()
    log.propagate = False
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(fh)
    if events.enabled:
        log.addHandler(_EventLogHandler(events))
    else:
        ch = logging.StreamHandler(sys.stdout)
        ch.setLevel(logging.INFO)
        ch.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", "%H:%M:%S"))
        log.addHandler(ch)
    return path


def _tlog(level: int, table: Optional[str], msg: str, *args: Any) -> None:
    log.log(level, (f"[{table}] " if table else "") + msg, *args, extra={"table": table})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# =============================================================================
# Drivers and secrets (same setup as connections.py)
# =============================================================================
_connections_mod = None


def _load_connections_module():
    """Import PICFARE connections.py once: loads the .env and registers the RFC SDK / libpq DLLs."""
    global _connections_mod
    if _connections_mod is None:
        if str(PICFARE_ROOT) not in sys.path:
            sys.path.insert(0, str(PICFARE_ROOT))
        try:
            import connections  # type: ignore
            _connections_mod = connections
        except Exception as exc:  # pyrfc / DLLs missing: drivers imported directly below
            log.debug("connections.py not usable (%s); importing drivers directly.", exc)
            _connections_mod = False
    return _connections_mod or None


def load_env() -> None:
    env = PICFARE_ROOT / ".env"
    if env.exists():
        try:
            from dotenv import load_dotenv  # type: ignore
            load_dotenv(env, override=False)
        except ImportError:
            pass


def resolve_secret(ref: Optional[str], keyring_service: str) -> Optional[str]:
    """env:<VAR> (PICFARE .env) or keyring:<id> (Windows Credential Manager). Never logged."""
    if not ref:
        return None
    kind, _, key = ref.partition(":")
    if kind == "env":
        return os.getenv(key)
    if kind == "keyring":
        try:
            import keyring  # type: ignore
        except ImportError as exc:
            raise ConfigError("The password is in Windows Credential Manager but 'keyring' is not installed.",
                              "pip install keyring in the PICFARE venv.") from exc
        return keyring.get_password(keyring_service, key)
    raise ConfigError(f"Unsupported secret reference type '{kind}'.")


# =============================================================================
# SAP access
# =============================================================================
class SapConnection:
    """PyRFC connection with reconnect. `connect_fn` lets tests and --fake-sap inject a fake."""

    def __init__(self, params: Dict[str, str], connect_fn: Optional[Callable[[Dict[str, str]], Any]] = None,
                 retries: int = 3, retry_delay_s: float = 5.0, timeout_s: int = 0):
        self._params = params
        self._connect_fn = connect_fn
        self._retries, self._delay = retries, retry_delay_s
        self._timeout = timeout_s
        self._timeout_supported = True
        self._exc: Dict[str, Any] = {}
        self.conn = None
        self._connect()

    def _pyrfc(self):
        mod = _load_connections_module()
        if mod is not None and hasattr(mod, "pyrfc"):
            return mod.pyrfc
        try:
            import pyrfc  # type: ignore
            return pyrfc
        except Exception as exc:
            raise SapError(f"PyRFC could not be loaded: {exc}", HINTS["DRIVER_UNAVAILABLE"], "DRIVER_UNAVAILABLE")

    def _connect(self) -> None:
        if self._connect_fn is not None:
            self.conn = self._connect_fn(self._params)
            return
        m = self._pyrfc()
        self._exc = {"comm": m.CommunicationError, "logon": m.LogonError,
                     "abap": (m.ABAPApplicationError, m.ABAPRuntimeError)}
        for attempt in range(1, self._retries + 1):
            try:
                self.conn = self._open(m)
                return
            except m.LogonError as exc:
                raise SapLogonError(f"SAP logon failed: {exc}", HINTS["LOGON_FAILURE"]) from exc
            except m.CommunicationError as exc:
                if attempt == self._retries:
                    raise SapCommunicationError(f"SAP not reachable: {exc}", HINTS["COMMUNICATION_FAILURE"]) from exc
                log.warning("SAP connect attempt %d/%d failed: %s", attempt, self._retries, exc)
                time.sleep(self._delay)

    def _open(self, m):
        if self._timeout and self._timeout_supported:
            try:
                # PyRFC 3.x: client-side timeout, the call is cancelled (RFC_CANCELED) instead of hanging
                return m.Connection(config={"timeout": self._timeout}, **self._params)
            except TypeError:
                self._timeout_supported = False
                log.warning("This PyRFC version has no call timeout; a hanging SAP call is not cancelled.")
        return m.Connection(**self._params)

    def call(self, function: str, **params: Any) -> Dict[str, Any]:
        if self.conn is None:
            # the previous reconnect failed (SAP or the network was away): try again now, never call on None
            self._connect()
        try:
            return self.conn.call(function, **params)
        except Exception as exc:
            err = self._translate(exc)
            if isinstance(err, SapCommunicationError):
                self.close()   # the session is gone; the next call opens a new one
            raise err from exc

    def _translate(self, exc: Exception) -> Exception:
        if isinstance(exc, ExtractionError):
            return exc
        if (getattr(exc, "key", "") or "") in ("RFC_CANCELED", "RFC_TIMEOUT") or "RFC_CANCELED" in str(exc):
            return SapCommunicationError(f"SAP call cancelled after {self._timeout}s without an answer: {exc}",
                                         HINTS["COMMUNICATION_FAILURE"])
        if self._exc:
            if isinstance(exc, self._exc["comm"]):
                return SapCommunicationError(f"SAP connection lost: {exc}", HINTS["COMMUNICATION_FAILURE"])
            if isinstance(exc, self._exc["logon"]):
                return SapLogonError(str(exc), HINTS["LOGON_FAILURE"])
            if isinstance(exc, self._exc["abap"]):
                key = getattr(exc, "key", "") or ""
                cls = BufferExceeded if key == "DATA_BUFFER_EXCEEDED" else SapMemoryExceeded if key in SAP_MEMORY_KEYS \
                    else SapAbapError
                return cls(f"{key or 'ABAP error'}: {exc}", key, HINTS.get(key) or (HINTS["SAP_MEMORY"] if key in SAP_MEMORY_KEYS else None))
        return exc

    def reconnect(self) -> None:
        self.close()
        self._connect()

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None


def _clean(value: str) -> str:
    v = value.strip()
    if v:
        v = v.replace("\x00", "")
        v = "".join(ch for ch in v if ord(ch) >= 32 or ch in "\t\n\r")
    return v


class TableReader:
    """Reads one table call at a time with read-function fallback, retries and fixed-width parsing."""

    def __init__(self, sap: SapConnection, tuning: Tuning):
        self._sap = sap
        self._t = tuning
        self._functions = list(READ_FUNCTIONS)
        self.calls = 0

    @property
    def function(self) -> str:
        return self._functions[0]

    def reconnect(self) -> None:
        try:
            self._sap.reconnect()
        except Exception as exc:          # the next call reconnects (and reports a real failure)
            log.warning("reconnect after SAP memory error failed: %s", exc)

    def read(self, table: str, fields: Sequence[str], where: str = "",
             raw_fields: Sequence[str] = ()) -> List[Dict[str, str]]:
        options = format_options(where)
        attempt = 0
        while True:
            try:
                res = self._call(table, fields, options)
                break
            except SapCommunicationError as exc:
                attempt += 1
                if attempt > self._t.max_retries:
                    raise
                wait = self._t.retry_delay_s * attempt      # 5 s, 10 s, 15 s … gives a VPN time to come back
                _tlog(logging.WARNING, table, "connection lost (%s); reconnecting in %.0fs, retry %d/%d",
                      exc, wait, attempt, self._t.max_retries)
                time.sleep(wait)
                try:
                    self._sap.reconnect()
                except SapCommunicationError as rexc:
                    # still unreachable: count it as this attempt and try again (the next call reconnects)
                    _tlog(logging.WARNING, table, "reconnect failed: %s", rexc)
        layout = [(f["FIELDNAME"].strip(), int(f["OFFSET"]), int(f["LENGTH"])) for f in res.get("FIELDS", [])]
        raw = set(raw_fields)
        rows: List[Dict[str, str]] = []
        for rec in res.get("DATA", []):
            wa = rec["WA"]
            rows.append({n: (wa[o:o + ln].rstrip(" ").replace("\x00", "\\x00") if n in raw else _clean(wa[o:o + ln]))
                         for n, o, ln in layout})
        return rows

    def _call(self, table: str, fields: Sequence[str], options: List[Dict[str, str]]) -> Dict[str, Any]:
        last: Optional[Exception] = None
        for fn in list(self._functions):
            self.calls += 1
            try:
                return self._sap.call(fn, QUERY_TABLE=table, FIELDS=[{"FIELDNAME": f} for f in fields],
                                      OPTIONS=options, ROWCOUNT=0, ROWSKIPS=0)
            except SapAbapError as exc:
                text = str(exc).lower()
                if exc.key in ("FU_NOT_FOUND", "FUNCTION_NOT_FOUND", "CALL_FUNCTION_NOT_FOUND") \
                        or "s_rfc" in text or ("function" in text and "not found" in text):
                    log.warning("%s is not available (%s); switching read function.", fn, exc.key or exc)
                    self._functions.remove(fn)
                    last = exc
                    continue
                raise
        raise SapAbapError("No RFC read function is available.", "NO_READ_FUNCTION", HINTS["NO_READ_FUNCTION"]) \
            from last


@dataclass
class Column:
    name: str
    position: int
    key: bool
    datatype: str
    length: int
    decimals: int

    @property
    def out_width(self) -> int:
        """Conservative RFC output width (fixed-width parsing uses SAP's real OFFSET/LENGTH)."""
        t, n = self.datatype, self.length
        if t in ("DEC", "CURR", "QUAN"):
            return n + n // 3 + 3          # sign, decimal point, thousand separators
        if t == "FLTP":
            return 24
        return {"INT1": 3, "INT2": 6, "INT4": 11, "INT8": 20, "DATS": 8, "TIMS": 6}.get(t, max(n, 1))


def read_columns(reader: TableReader, table: str) -> List[Column]:
    rows = reader.read("DD03L", ["FIELDNAME", "POSITION", "KEYFLAG", "DATATYPE", "LENG", "DECIMALS"],
                       f"TABNAME = {quote(table)} AND AS4LOCAL = 'A' AND AS4VERS = '0000'")
    cols: Dict[str, Column] = {}
    for r in rows:
        n = r["FIELDNAME"]
        if not n or n.startswith(".") or n in cols:
            continue
        cols[n] = Column(n, _int(r["POSITION"]), r["KEYFLAG"] == "X", r["DATATYPE"] or "CHAR",
                         _int(r["LENG"], 255), _int(r["DECIMALS"]))
    if not cols:
        raise SapAbapError(f"{table} has no fields in DD03L.", "TABLE_NOT_AVAILABLE", HINTS["TABLE_NOT_AVAILABLE"])
    return sorted(cols.values(), key=lambda c: c.position)


class MetadataProvider:
    """Where key fields, types and lengths come from. Default: the PostgreSQL metadata registry."""
    label = "metadata"

    def prefetch(self, tables: Sequence[str]) -> None: ...

    def columns(self, reader: "TableReader", table: str) -> List[Column]:
        raise NotImplementedError


class Dd03lMetadata(MetadataProvider):
    """--live-metadata: read DD03L over RFC (one small call per table)."""
    label = "SAP DD03L (live)"

    def columns(self, reader: "TableReader", table: str) -> List[Column]:
        return read_columns(reader, table)


def _meta_script(registry_table: str) -> str:
    return r"ECC\ECC_metadata_extraction.py" if "ecc" in registry_table.lower() else r"HANA\HANA_metadata_extraction.py"


class RegistryMetadata(MetadataProvider):
    """sap_<system>_metadata filled by PICFARE/ECC/ECC_metadata_extraction.py or HANA/HANA_metadata_extraction.py. One query for all tables of the
    run - no RFC call for metadata, so SAP only sees the data reads."""

    _SQL = """
        SELECT DISTINCT ON (sap_table_name, sap_field_name)
               sap_table_name, sap_field_name, sap_position, sap_keyflag, sap_datatype, sap_length, sap_decimals
        FROM {fq}
        WHERE is_active AND sap_table_name = ANY(%s)
        ORDER BY sap_table_name, sap_field_name, (upper(sap_language) IN ('E', 'EN')) DESC, last_updated_at DESC"""

    def __init__(self, schema: str, table: str, pg_params: Optional[Dict[str, Any]] = None):
        if not PG_IDENT.match(schema) or not PG_IDENT.match(table):
            raise ConfigError(f"Invalid metadata registry name {schema}.{table}.")
        self.schema, self.table = schema, table
        self.label = f"registry {schema}.{table}"
        self._params = pg_params
        self._cache: Dict[str, List[Column]] = {}

    def _pg_params(self) -> Dict[str, Any]:
        if self._params:
            return self._params
        if not os.getenv("PG_HOST") or not os.getenv("PG_DATABASE"):
            raise ConfigError("The metadata registry database is not configured.",
                              "Set PG_HOST, PG_PORT, PG_DATABASE, PG_USER and PG_PASSWORD in the PICFARE .env.")
        return {"host": os.getenv("PG_HOST"), "port": int(os.getenv("PG_PORT", "5432")),
                "dbname": os.getenv("PG_DATABASE"), "user": os.getenv("PG_USER"), "password": os.getenv("PG_PASSWORD")}

    def prefetch(self, tables: Sequence[str]) -> None:
        wanted = [t for t in dict.fromkeys(tables) if t not in self._cache]
        if not wanted:
            return
        _load_connections_module()
        try:
            import psycopg2  # type: ignore
            from psycopg2 import sql  # type: ignore
        except Exception as exc:
            raise PgError(f"psycopg2 could not be loaded: {exc}", HINTS["DRIVER_UNAVAILABLE"], "DRIVER_UNAVAILABLE")
        try:
            conn = psycopg2.connect(connect_timeout=15, application_name="picfare_extractor_registry",
                                    **self._pg_params())
        except psycopg2.Error as exc:
            raise PgError(f"Cannot reach the metadata registry database: {str(exc).strip().splitlines()[0]}",
                          "Check PG_HOST / PG_DATABASE in the PICFARE .env.", "REGISTRY_UNAVAILABLE") from exc
        try:
            with conn.cursor() as cur:
                fq = sql.SQL("{}.{}").format(sql.Identifier(self.schema), sql.Identifier(self.table))
                cur.execute(sql.SQL(self._SQL).format(fq=fq), (list(wanted),))
                rows = cur.fetchall()
        except psycopg2.errors.UndefinedTable as exc:
            raise ConfigError(f"The metadata registry {self.schema}.{self.table} does not exist.",
                              "Run ECC\\ECC_metadata_extraction.py or HANA\\HANA_metadata_extraction.py for this SAP system first.",
                              "REGISTRY_MISSING") from exc
        finally:
            conn.close()
        found: Dict[str, List[Column]] = {}
        for t, f, pos, key, typ, ln, dec in rows:
            if not f or f.startswith("."):
                continue
            found.setdefault(t, []).append(Column(f, int(pos or 0), (key or "").strip().upper() == "X", typ or "CHAR",
                                                  int(ln) if ln is not None else 255, int(dec or 0)))
        for t, cols in found.items():
            self._cache[t] = sorted(cols, key=lambda c: (c.position, c.name))

    def columns(self, reader: "TableReader", table: str) -> List[Column]:
        if table not in self._cache:
            self.prefetch([table])
        if table not in self._cache:
            raise ConfigError(f"{table} is not in the metadata registry {self.schema}.{self.table}.",
                              f"Add {table} to SAP_TABLES in {_meta_script(self.table)} and run it, "
                              "or run with --live-metadata.", "TABLE_NOT_IN_REGISTRY")
        return self._cache[table]


class FakeRegistryMetadata(MetadataProvider):
    """--fake-sap: the demo SAP's own data dictionary."""
    label = "demo registry"

    def columns(self, reader: "TableReader", table: str) -> List[Column]:
        from .fake_sap import SCHEMA
        if table not in SCHEMA:
            raise ConfigError(f"{table} is not in the demo registry.", code="TABLE_NOT_IN_REGISTRY")
        return [Column(f, i, key, typ, ln, dec) for i, (f, key, typ, ln, dec) in enumerate(SCHEMA[table], 1)]


def registry_location(system: str) -> Tuple[str, str]:
    """Same names as connections.get_postgres_schema() and the ECC/HANA metadata extraction scripts."""
    if system == "ECC":
        return os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc"), "sap_ecc_metadata"
    return os.getenv("STAGING_SCHEMA_HANA", "sap_stg_hana"), "sap_hana_metadata"


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


# =============================================================================
# WHERE clauses
# =============================================================================
def quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def format_options(where: str, width: int = 72) -> List[Dict[str, str]]:
    """Split a WHERE clause into RFC OPTIONS rows (<= 72 chars), never inside a quoted literal."""
    if not where:
        return []
    tokens: List[str] = []
    buf, in_q, i = "", False, 0
    while i < len(where):
        ch = where[i]
        if ch == "'":
            if in_q and i + 1 < len(where) and where[i + 1] == "'":
                buf += "''"
                i += 2
                continue
            in_q = not in_q
        if ch == " " and not in_q:
            if buf:
                tokens.append(buf)
            buf = ""
        else:
            buf += ch
        i += 1
    if buf:
        tokens.append(buf)
    rows, line = [], ""
    for tok in tokens:
        cand = f"{line} {tok}" if line else tok
        if len(cand) > width and line:
            rows.append({"TEXT": line})
            line = tok
        else:
            line = cand
    if line:
        rows.append({"TEXT": line})
    return rows


def value_list_condition(field_name: str, values: Sequence[str], syntax: str) -> str:
    vals = list(dict.fromkeys(values))
    if not vals:
        return f"{field_name} = '__NO_MATCH__'"
    if len(vals) == 1:
        return f"{field_name} = {quote(vals[0])}"
    if syntax == "IN":
        return f"{field_name} IN ( " + " , ".join(quote(v) for v in vals) + " )"
    return "( " + " OR ".join(f"{field_name} = {quote(v)}" for v in vals) + " )"


def and_all(conditions: Sequence[str]) -> str:
    conds = [c for c in conditions if c]
    if not conds:
        return ""
    if len(conds) == 1:
        return conds[0]
    return " AND ".join(f"( {c} )" for c in conds)


_OPS = {"EQ": "=", "NE": "<>", "GE": ">=", "LE": "<="}


@dataclass
class Period:
    index: int
    date_from: str  # YYYY-MM-DD or ""
    date_to: str

    @property
    def label(self) -> str:
        return f"{self.date_from or '…'} → {self.date_to or '…'}"


def filter_condition(f: Dict[str, Any], selection: Dict[str, Any], period: Period,
                     columns: Dict[str, Column], syntax: str, table: str) -> str:
    fld = (f.get("field") or "").upper()
    op = f.get("operator") or "EQ"
    if not SAP_NAME.match(fld):
        raise ConfigError(f"{table}: filter field '{fld}' is not a valid SAP field name.")
    if columns and fld not in columns:
        raise ConfigError(f"{table}: filter field {fld} does not exist in DD03L.")
    col = columns.get(fld)
    param = f.get("param")
    if param == "units":
        values = [str(u) for u in selection.get("units") or []]
        if not values:
            raise ConfigError(f"{table}: filter on {fld} uses the selection units, but none are set.")
    elif param in ("dateFrom", "dateTo"):
        if op == "BETWEEN":
            if not (period.date_from and period.date_to):
                raise ConfigError(f"{table}: BETWEEN on {fld} needs both 'date from' and 'date to'.")
            values = [period.date_from, period.date_to]
        else:
            v = period.date_from if param == "dateFrom" else period.date_to
            if not v:
                raise ConfigError(f"{table}: filter on {fld} uses '{param}', but the pipeline has no such date.")
            values = [v]
    elif param == "language":
        values = [selection.get("language") or "E"]
    else:
        values = [str(v) for v in (f.get("values") or [])]
    if not values:
        raise ConfigError(f"{table}: filter on {fld} has no value.")
    if col is not None and col.datatype == "DATS":
        values = [v.replace("-", "") if ISO_DATE.match(v) else v for v in values]

    if op in ("EQ", "IN"):
        return value_list_condition(fld, values, syntax)
    if op == "NE":
        return and_all([f"{fld} <> {quote(v)}" for v in values])
    if op in ("GE", "LE"):
        return f"{fld} {_OPS[op]} {quote(values[0])}"
    if op == "BETWEEN":
        if len(values) < 2:
            raise ConfigError(f"{table}: BETWEEN on {fld} needs two values.")
        return f"{fld} BETWEEN {quote(values[0])} AND {quote(values[1])}"
    raise ConfigError(f"{table}: unsupported filter operator {op}.")


# =============================================================================
# Column chunks and key-safe extraction
# =============================================================================
def plan_chunks(read_cols: List[Column], budget: int) -> List[List[str]]:
    """Split columns into RFC calls that fit `budget`. With more than one chunk, every chunk
    starts with the full primary key so the chunks can be merged on it."""
    if sum(c.out_width + 1 for c in read_cols) <= budget:
        return [[c.name for c in read_cols]]
    keys = [c for c in read_cols if c.key]
    if not keys:
        raise ConfigError("The selected columns do not fit one RFC call and the table has no key fields, "
                          "so they cannot be merged safely.", "Select fewer or narrower columns for this table.")
    key_names = [c.name for c in keys]
    key_w = sum(c.out_width + 1 for c in keys)
    if key_w >= budget:
        raise ConfigError("The primary key alone exceeds the RFC buffer width.")
    chunks, cur, w = [], [], key_w
    for c in (c for c in read_cols if not c.key):
        cw = c.out_width + 1
        if cur and w + cw > budget:
            chunks.append(key_names + cur)
            cur, w = [c.name], key_w + cw
        else:
            cur.append(c.name)
            w += cw
    if cur or not chunks:
        chunks.append(key_names + cur)
    return chunks


def _is_clean(s: str) -> bool:
    return s.isascii() and s.isprintable() and s == s.strip()


def build_windows(values: Counter, window_rows: int) -> List[Tuple[Optional[str], Optional[str], int]]:
    """Half-open windows lo <= v < hi; first unbounded below, last unbounded above, so nothing
    falls in a gap. Windows start only on clean values (never an odd key inside a literal)."""
    starts: List[Optional[str]] = [None]
    sizes: List[int] = []
    n = 0
    for v in sorted(values):
        c = values[v]
        if n and n + c > window_rows and _is_clean(v):
            starts.append(v)
            sizes.append(n)
            n = 0
        n += c
    sizes.append(n)
    return [(lo, starts[i + 1] if i + 1 < len(starts) else None, sizes[i]) for i, lo in enumerate(starts)]


class TableExtractor:
    """Deterministic extraction of one table for one WHERE clause."""

    def __init__(self, reader: TableReader, tuning: Tuning):
        self._r = reader
        self._t = tuning

    def _retry(self, label: str, fn: Callable[[], Any]) -> Any:
        attempt = 0
        while True:
            try:
                return fn()
            except (DataIntegrityError, SapCommunicationError) as exc:
                attempt += 1
                if attempt > self._t.max_retries:
                    raise
                log.warning("%s failed (%s); retry %d/%d", label, exc, attempt, self._t.max_retries)
                time.sleep(self._t.retry_delay_s)

    def rows(self, table: str, read_cols: List[Column], chunks: List[List[str]], where: str
             ) -> Iterator[List[Dict[str, str]]]:
        keys = [c.name for c in read_cols if c.key]
        if not keys:
            yield self._r.read(table, chunks[0], where)
            return

        win_field = next((k for k in keys if k not in CLIENT_FIELDS), None)
        scan = self._scan_keys(table, keys, where, win_field)
        scan_list = [tuple(r[k] for k in keys) for r in scan]
        scan_set = set(scan_list)
        if len(scan_set) != len(scan_list):
            raise DataIntegrityError(f"{table}: the key scan returned {len(scan_list) - len(scan_set)} repeated keys.")
        if not scan_set:
            return
        odd = [k for k in scan_set if not all(_is_clean(x) for x in k)]
        if odd:
            _tlog(logging.WARNING, table, "%d key(s) have a leading blank or non-printable character; kept as in SAP, "
                  "e.g. %s", len(odd), [tuple(repr(x) for x in k) for k in sorted(odd)[:3]])

        if win_field is None or len(scan_set) <= self._t.window_rows:
            windows = [(None, None, len(scan_set))]
        else:
            wi = keys.index(win_field)
            windows = build_windows(Counter(k[wi] for k in scan_set), self._t.window_rows)
        if len(windows) > 1 or len(chunks) > 1:
            _tlog(logging.INFO, table, "%d rows: %d key window(s) × %d column chunk(s)", len(scan_set),
                  len(windows), len(chunks))

        loaded: Set[tuple] = set()
        for w, (lo, hi, n) in enumerate(windows, 1):
            where_w = and_all([where, _range(win_field, lo, hi)]) if (lo or hi) else where
            merged = self._retry(f"[{table}] window {w}/{len(windows)}",
                                 lambda: self._fetch_window(table, chunks, keys, where_w))
            if len(merged) != n:
                _tlog(logging.WARNING, table, "window %d: key scan had %d rows, read %d (data changed in SAP "
                      "during the run?)", w, n, len(merged))
            loaded.update(merged)
            yield [merged[k] for k in sorted(merged)]

        missing, extra = scan_set - loaded, loaded - scan_set
        if missing or extra:
            _tlog(logging.WARNING, table, "loaded keys differ from the key scan: %d missing, %d new. SAP data changed "
                  "during the run; re-run for an exact snapshot.", len(missing), len(extra))

    #: characters the key scan splits on when SAP runs out of memory (binary collation order)
    SPLIT_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    MAX_SPLIT_DEPTH = 14

    def _scan_keys(self, table: str, keys: List[str], where: str, win_field: Optional[str],
                   lo: Optional[str] = None, hi: Optional[str] = None, prefix: str = "", depth: int = 0
                   ) -> List[Dict[str, str]]:
        """Key scan of the rows matching `where` (and lo <= win_field < hi). When SAP runs out of memory
        (TSV_TNEW_PAGE_ALLOC_FAILED: the whole key set of a big table such as JEST in one call), the range is
        split by the next character of the first key field and each part is scanned on its own. The ranges
        cover every value, so nothing is lost; the split only changes how many calls are made."""
        cond = and_all([where, _range(win_field, lo, hi)]) if (lo is not None or hi is not None) else where
        try:
            return self._retry(f"[{table}] key scan", lambda: self._r.read(table, keys, cond, raw_fields=keys))
        except SapMemoryExceeded as exc:
            inner = [prefix + c for c in self.SPLIT_CHARS]
            inner = [b for b in inner if (lo is None or b > lo) and (hi is None or b < hi)]
            if win_field is None or depth >= self.MAX_SPLIT_DEPTH or not inner:
                raise SapMemoryExceeded(str(exc), exc.key, HINTS["SAP_MEMORY"]) from exc
            _tlog(logging.WARNING, table, "SAP ran out of memory scanning %s in [%s, %s); splitting into %d smaller key "
                  "ranges.", win_field, lo or "start", hi or "end", len(inner) + 1)
            self._r.reconnect()           # a short dump may leave the RFC session unusable
            edges: List[Optional[str]] = [lo] + inner + [hi]
            out: List[Dict[str, str]] = []
            for a, b in zip(edges, edges[1:]):
                sub = a if a is not None and len(a) == len(prefix) + 1 and a.startswith(prefix) else prefix
                out.extend(self._scan_keys(table, keys, where, win_field, a, b, sub,
                                           depth + 1 if sub != prefix else self.MAX_SPLIT_DEPTH))
            return out

    def _fetch_window(self, table: str, chunks: List[List[str]], keys: List[str], where: str
                      ) -> Dict[tuple, Dict[str, str]]:
        merged: Dict[tuple, Dict[str, str]] = {}
        first: Optional[Set[tuple]] = None
        for i, chunk in enumerate(chunks, 1):
            seen: Set[tuple] = set()
            for r in self._r.read(table, chunk, where, raw_fields=keys):
                k = tuple(r[n] for n in keys)
                if k in seen:
                    raise DataIntegrityError(f"{table}: duplicate key {k!r} in column chunk {i}.")
                seen.add(k)
                merged.setdefault(k, {}).update(r)
            if first is None:
                first = seen
            elif seen != first:
                raise DataIntegrityError(f"{table}: column chunk {i} returned a different row set than chunk 1 "
                                         f"({len(seen)} vs {len(first)} rows).")
        return merged


def _range(fld: Optional[str], lo: Optional[str], hi: Optional[str]) -> str:
    parts = []
    if lo is not None:
        parts.append(f"{fld} >= {quote(lo)}")
    if hi is not None:
        parts.append(f"{fld} < {quote(hi)}")
    return " AND ".join(parts)


# =============================================================================
# PostgreSQL staging
# =============================================================================
def pg_column(name: str) -> str:
    return name.replace("-", "_").replace("/", "_").lower()


class StagingLoader:
    """Create-or-extend, truncate and fill staging tables (all TEXT + load_ts + extraction_id)."""

    def __init__(self, params: Dict[str, Any], run_uuid: str):
        self._params = params
        self.run_uuid = run_uuid
        self.conn = None

    def connect(self) -> None:
        _load_connections_module()
        try:
            import psycopg2  # type: ignore
            from psycopg2 import extras, sql  # type: ignore
        except Exception as exc:
            raise PgError(f"psycopg2 could not be loaded: {exc}", HINTS["DRIVER_UNAVAILABLE"], "DRIVER_UNAVAILABLE")
        self._pg, self._extras, self._sql = psycopg2, extras, sql
        try:
            self.conn = psycopg2.connect(connect_timeout=15, application_name="picfare_extractor", **self._params)
        except psycopg2.Error as exc:
            raise PgError(f"PostgreSQL connection failed: {str(exc).strip().splitlines()[0]}",
                          "Check the PostgreSQL target connection in the portal.") from exc
        self.conn.autocommit = False

    def _q(self, schema: str, table: str):
        return self._sql.SQL("{}.{}").format(self._sql.Identifier(schema), self._sql.Identifier(table))

    def prepare(self, schema: str, table: str, columns: Sequence[str], truncate: bool) -> None:
        """Runs inside the table's transaction: a failed load rolls back to the previous staging content."""
        sql = self._sql
        cur = self.conn.cursor()
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
        cols = [pg_column(c) for c in columns]
        cur.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({}, load_ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                            "extraction_id UUID)").format(
            self._q(schema, table), sql.SQL(", ").join(sql.SQL("{} TEXT").format(sql.Identifier(c)) for c in cols)))
        for c in cols + ["load_ts", "extraction_id"]:
            typ = {"load_ts": "TIMESTAMP DEFAULT CURRENT_TIMESTAMP", "extraction_id": "UUID"}.get(c, "TEXT")
            cur.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} " + typ).format(
                self._q(schema, table), sql.Identifier(c)))
        if truncate:
            cur.execute(sql.SQL("TRUNCATE TABLE {}").format(self._q(schema, table)))

    def insert(self, schema: str, table: str, columns: Sequence[str], rows: List[List[str]], page: int) -> None:
        if not rows:
            return
        sql = self._sql
        cols = [pg_column(c) for c in columns] + ["extraction_id"]
        stmt = sql.SQL("INSERT INTO {} ({}) VALUES %s").format(
            self._q(schema, table), sql.SQL(", ").join(sql.Identifier(c) for c in cols)).as_string(self.conn)
        self._extras.execute_values(self.conn.cursor(), stmt, [r + [self.run_uuid] for r in rows], page_size=page)

    def delete_values(self, schema: str, table: str, column: str, values: Sequence[str]) -> int:
        """Incremental replace: remove the staging rows of these documents / keys (same transaction as the insert)."""
        if not values:
            return 0
        cur = self.conn.cursor()
        cur.execute(self._sql.SQL("DELETE FROM {} WHERE {} = ANY(%s)").format(
            self._q(schema, table), self._sql.Identifier(pg_column(column))), (list(values),))
        return cur.rowcount

    def read_state(self, schema: str, pipeline_id: str) -> Optional[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(self._sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(self._sql.Identifier(schema)))
        cur.execute(self._sql.SQL(LOAD_STATE_DDL).format(self._q(schema, LOAD_STATE_TABLE)))
        cur.execute(self._sql.SQL("SELECT watermark_date, scope_hash, last_mode, last_execution_id, updated_at "
                                  "FROM {} WHERE pipeline_id = %s").format(self._q(schema, LOAD_STATE_TABLE)),
                    (pipeline_id,))
        row = cur.fetchone()
        self.conn.commit()
        if not row:
            return None
        return {"watermark": row[0].isoformat() if row[0] else "", "scope": row[1] or "", "lastMode": row[2],
                "lastExecutionId": row[3], "updatedAt": row[4].isoformat() if row[4] else None}

    def write_state(self, schema: str, pipeline_id: str, watermark: str, scope: str, mode: str,
                    execution_id: str) -> None:
        cur = self.conn.cursor()
        cur.execute(self._sql.SQL(
            "INSERT INTO {} (pipeline_id, watermark_date, scope_hash, last_mode, last_execution_id, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, now()) ON CONFLICT (pipeline_id) DO UPDATE SET "
            "watermark_date = EXCLUDED.watermark_date, scope_hash = EXCLUDED.scope_hash, "
            "last_mode = EXCLUDED.last_mode, last_execution_id = EXCLUDED.last_execution_id, updated_at = now()"
        ).format(self._q(schema, LOAD_STATE_TABLE)), (pipeline_id, watermark, scope, mode, execution_id))
        self.conn.commit()

    def count_run_rows(self, schema: str, table: str) -> int:
        cur = self.conn.cursor()
        cur.execute(self._sql.SQL("SELECT count(*) FROM {} WHERE extraction_id = %s").format(self._q(schema, table)),
                    (self.run_uuid,))
        return int(cur.fetchone()[0])

    def call_procedure(self, schema: str, proc: str) -> None:
        cur = self.conn.cursor()
        try:
            cur.execute(self._sql.SQL("CALL {}.{}()").format(self._sql.Identifier(schema), self._sql.Identifier(proc)))
            self.conn.commit()
        except self._pg.Error as exc:
            self.conn.rollback()
            msg = str(exc).strip().splitlines()[0]
            hint = (f"Create {schema}.{proc}() or fix the procedure name in the pipeline's target settings."
                    if "does not exist" in msg else "See the PostgreSQL message; the staging tables are loaded.")
            raise PgError(f"Procedure {schema}.{proc}() failed: {msg}", hint, "PROCEDURE_FAILED") from exc

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        if self.conn is not None:
            try:
                self.conn.rollback()
            except Exception:
                pass

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None


class DryRunLoader:
    """--dry-run: no PostgreSQL connection, nothing written; counts what would be loaded."""

    def __init__(self, run_uuid: str):
        self.run_uuid = run_uuid
        self._counts: Dict[Tuple[str, str], int] = {}

    def connect(self) -> None: ...

    def prepare(self, schema: str, table: str, columns: Sequence[str], truncate: bool) -> None:
        if truncate:
            self._counts[(schema, table)] = 0

    def insert(self, schema: str, table: str, columns: Sequence[str], rows: List[List[str]], page: int) -> None:
        self._counts[(schema, table)] = self._counts.get((schema, table), 0) + len(rows)

    def count_run_rows(self, schema: str, table: str) -> int:
        return self._counts.get((schema, table), 0)

    def delete_values(self, schema: str, table: str, column: str, values: Sequence[str]) -> int:
        return 0

    def read_state(self, schema: str, pipeline_id: str) -> Optional[Dict[str, Any]]:
        return None             # a dry run cannot see the watermark: it plans a full load

    def write_state(self, schema: str, pipeline_id: str, watermark: str, scope: str, mode: str,
                    execution_id: str) -> None:
        log.info("[dry-run] would set the watermark of %s to %s", pipeline_id, watermark)

    def call_procedure(self, schema: str, proc: str) -> None:
        log.info("[dry-run] would CALL %s.%s()", schema, proc)

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


# =============================================================================
# Run specification
# =============================================================================
#: RFC_READ_TABLE cannot return these types ("Entire table" leaves them out)
UNREADABLE_TYPES = frozenset({"STRG", "RSTR", "SSTR", "GEOM", "LCHR", "LRAW"})

#: Tables whose SAP primary key contains a RAW field that RFC cannot return in full: BBP_RFC_READ_TABLE /
#: RFC_READ_TABLE reserve LENG characters for a RAW(LENG) field, so a RAW(16) GUID (32 hex characters)
#: arrives as its first 16 characters only and different rows end up with the same key ("the key scan
#: returned N repeated keys"). For these tables the listed business key is used instead and the RAW field
#: is not read (its cut-off value would be wrong anyway). Applied only when the metadata says the field is
#: RAW and a key field, so ECC (VBFA keyed on VBELV/POSNV/VBELN/POSNN/VBTYP_N) and every other table are
#: unchanged.
RAW_KEY_REPLACEMENTS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    # S/4HANA document flow: key MANDT + RUUID (RAW 16); the ECC key fields are still unique
    "VBFA": (("RUUID",), ("VBELV", "POSNV", "VBELN", "POSNN", "VBTYP_N")),
    # S/4HANA material documents: key MANDT + KEY1..KEY6 (a GUID split into RAW parts). MBLNR comes first
    # because large reads are split into ranges of the first key field.
    "MATDOC": (("KEY1", "KEY2", "KEY3", "KEY4", "KEY5", "KEY6"),
               ("MBLNR", "MJAHR", "ZEILE", "RECORD_TYPE", "HEADER_COUNTER")),
}


def replace_raw_key(table: str, cols: Dict[str, Column]) -> Tuple[Dict[str, Column], Tuple[str, ...]]:
    """RAW_KEY_REPLACEMENTS for one table: returns the columns with the business key flagged as key (placed where
    the RAW key was, in the rule's order; the RAW fields no longer keys) and the names of the RAW fields to leave
    out; or the columns unchanged and ()."""
    rule = RAW_KEY_REPLACEMENTS.get(table.upper())
    if not rule:
        return cols, ()
    raw, business = rule
    if any(b not in cols for b in business):
        return cols, ()
    for n in raw:
        c = cols.get(n)
        if c is None or not c.key or (c.datatype or "").upper() != "RAW":
            return cols, ()
    out: Dict[str, Column] = {}
    for n, col in cols.items():
        if n == raw[0]:
            out.update((b, replace(cols[b], key=True)) for b in business)
        if n in raw:
            out[n] = replace(col, key=False)
        elif n not in business:
            out[n] = col
    return out, raw


LOAD_STATE_TABLE = "portal_load_state"
LOAD_STATE_DDL = ("CREATE TABLE IF NOT EXISTS {} (pipeline_id TEXT PRIMARY KEY, watermark_date DATE, scope_hash TEXT, "
                  "last_mode TEXT, last_execution_id TEXT, updated_at TIMESTAMPTZ DEFAULT now())")
DATE_PARAMS = ("dateFrom", "dateTo")
#: pseudo parent of the anchor table in an incremental run: the changed document keys
CHANGES = "<changes>"


def is_incremental(p: Dict[str, Any]) -> bool:
    return ((p.get("load") or {}).get("mode") or "full") == "incremental"


def load_scope(p: Dict[str, Any]) -> str:
    """What staging content depends on. When it changes, the next run of an incremental pipeline is a full load
    (new columns / filters / units would otherwise only reach the documents that change from now on)."""
    load = p.get("load") or {}
    sel = p.get("selection") or {}
    tables = []
    for t in sorted(p.get("tables") or [], key=lambda x: x.get("extractionOrder", 0)):
        tables.append({
            "t": t["sapTable"], "to": t.get("targetTable"), "all": bool(t.get("allColumns")),
            "cols": [] if t.get("allColumns") else sorted({c.upper() for c in t.get("selectedColumns") or []}),
            "dep": t.get("dependsOn") or None,
            "f": sorted(json.dumps({k: f.get(k) for k in ("field", "operator", "values", "param")}, sort_keys=True)
                        for f in t.get("filters") or [] if f.get("param") not in DATE_PARAMS)})
    body = {"schema": (p.get("target") or {}).get("schema"), "key": (load.get("documentKey") or "").upper(),
            "units": sorted(sel.get("units") or []), "unitType": sel.get("unitType"),
            "language": sel.get("language") or "E", "tables": tables}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def key_family(tables: Sequence[Dict[str, Any]], document_key: str) -> Tuple[Set[str], Set[Tuple[str, str]]]:
    """Tables replaced document by document (the anchor and every table key-chained to it), and the
    (table, field) pairs that hold the document key itself (the anchor's key, and join fields copied from it)."""
    if not tables:
        return set(), set()
    anchor = tables[0]["sapTable"]
    family, doc = {anchor}, {(anchor, document_key.upper())}
    for t in tables[1:]:
        dep = t.get("dependsOn")
        if dep and dep["parentTable"] in family:
            family.add(t["sapTable"])
            if (dep["parentTable"], dep["parentField"]) in doc:
                doc.add((t["sapTable"], dep["childField"]))
    return family, doc


@dataclass
class LoadPlan:
    mode: str                      # "full" | "incremental"
    reason: str
    scope: str = ""
    since: str = ""                # ISO date: changes on or after
    watermark_before: str = ""
    keys: List[str] = field(default_factory=list)
    signals: Dict[str, Any] = field(default_factory=dict)
    family: Set[str] = field(default_factory=set)
    doc_fields: Set[Tuple[str, str]] = field(default_factory=set)
    set_watermark: bool = False


def uses_date_window(tables: Sequence[Dict[str, Any]]) -> bool:
    """True when a table filter uses the pipeline's date window (dateFrom / dateTo)."""
    return any(f.get("param") in ("dateFrom", "dateTo") for t in tables for f in t.get("filters") or [])


def periods_for(selection: Dict[str, Any], override_from: str = "", override_to: str = "") -> List[Period]:
    d_from = override_from or selection.get("dateFrom") or ""
    d_to = override_to or selection.get("dateTo") or ""
    split = selection.get("periodSplit") or "none"
    if split == "none" or not (d_from and d_to):
        return [Period(1, d_from, d_to)]
    start, end = date.fromisoformat(d_from), date.fromisoformat(d_to)
    if start > end:
        raise ConfigError(f"'date from' {d_from} is after 'date to' {d_to}.")
    out: List[Period] = []
    cur = start
    while cur <= end:
        month_end = (cur.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if split == "fortnight":
            stop = cur.replace(day=15) if cur.day <= 15 else month_end
        else:
            stop = month_end
        stop = min(stop, end)
        out.append(Period(len(out) + 1, cur.isoformat(), stop.isoformat()))
        cur = stop + timedelta(days=1)
    return out


def spec_from_store(store_path: Path, pipeline_id: str) -> Dict[str, Any]:
    """Build a run spec straight from portal/backend/data/portal_store.json (manual / scheduled runs)."""
    if not store_path.exists():
        raise ConfigError(f"Portal store not found: {store_path}")
    store = json.loads(store_path.read_text(encoding="utf-8"))
    p = next((x for x in store.get("pipelines", []) if x["id"] == pipeline_id), None)
    if not p:
        raise ConfigError(f"Pipeline {pipeline_id} not found in {store_path}.")
    sap = next((c for c in store.get("sapConnections", []) if c["id"] == p["source"]["connectionId"]), None)
    pg = next((c for c in store.get("pgConnections", []) if c["id"] == p["target"]["connectionId"]), None)
    if not sap or not pg:
        raise ConfigError("The pipeline's SAP source or PostgreSQL target connection no longer exists.")
    return build_spec(p, sap, pg, execution_id=f"cli_{uuid.uuid4().hex[:10]}")


def build_spec(pipeline: Dict[str, Any], sap: Dict[str, Any], pg: Dict[str, Any], execution_id: str,
               keyring_service: str = "PICFARE-Portal", tables: Optional[List[str]] = None,
               fake_sap: bool = False, dry_run: bool = False, load_mode: str = "auto") -> Dict[str, Any]:
    """The run file the portal writes. Holds secret *references* only, never passwords."""
    return {
        "specVersion": 1,
        "executionId": execution_id,
        "runUuid": str(uuid.uuid4()),
        "pipeline": {k: v for k, v in pipeline.items() if k != "lastExecution"},
        "sap": {"systemType": sap.get("systemType"), "params": sap.get("params") or {}, "user": sap.get("user"),
                "secretRef": sap.get("secretRef")},
        "postgres": {"host": pg.get("host"), "port": pg.get("port", 5432), "database": pg.get("database"),
                     "user": pg.get("user"), "sslMode": pg.get("sslMode", "prefer"), "secretRef": pg.get("secretRef")},
        "keyringService": keyring_service,
        "tables": tables or [],
        "options": {"fakeSap": fake_sap, "dryRun": dry_run, "loadMode": load_mode if load_mode in ("auto", "full") else "auto"},
        "metadata": dict(zip(("schema", "table"), registry_location(sap.get("systemType") or "HANA")),
                         source="registry"),
    }


def _validate_pipeline(p: Dict[str, Any], only: List[str]) -> List[Dict[str, Any]]:
    tgt = p.get("target") or {}
    if not PG_IDENT.match(tgt.get("schema") or ""):
        raise ConfigError(f"Target schema '{tgt.get('schema')}' is not a valid PostgreSQL identifier.")
    if tgt.get("loadProcedure") and not PROC_IDENT.match(tgt["loadProcedure"]):
        raise ConfigError(f"Load procedure '{tgt['loadProcedure']}' is not a plain identifier.")
    tables = sorted(p.get("tables") or [], key=lambda t: t.get("extractionOrder", 0))
    if not tables:
        raise ConfigError("The pipeline has no tables.")
    if only:
        wanted = {t.upper() for t in only}
        unknown = wanted - {t["sapTable"] for t in tables}
        if unknown:
            raise ConfigError(f"Tables not in this pipeline: {', '.join(sorted(unknown))}.")
        tables = [t for t in tables if t["sapTable"] in wanted]
    names = {t["sapTable"] for t in tables}
    seen: Set[str] = set()
    for t in tables:
        st = t["sapTable"]
        if not SAP_NAME.match(st):
            raise ConfigError(f"'{st}' is not a valid SAP table name.")
        if not PG_IDENT.match(t.get("targetTable") or ""):
            raise ConfigError(f"{st}: target table '{t.get('targetTable')}' is not a valid PostgreSQL identifier.")
        if not t.get("selectedColumns") and not t.get("allColumns"):
            raise ConfigError(f"{st}: no columns selected.")
        if t.get("loadType", "full") != "full":
            raise ConfigError(f"{st}: incremental loads are not supported by the engine yet.",
                              "Set the table to a full load, or wait for watermark support.", "NOT_SUPPORTED")
        if (t.get("full") or {}).get("mode", "truncate_reload") != "truncate_reload":
            raise ConfigError(f"{st}: only 'truncate and reload' is supported.", code="NOT_SUPPORTED")
        dep = t.get("dependsOn")
        if dep:
            if dep["parentTable"] not in names:
                raise ConfigError(f"{st} is driven by {dep['parentTable']}, which is not part of this run.",
                                  "Run the parent table too.")
            if dep["parentTable"] not in seen:
                raise ConfigError(f"{st}: parent {dep['parentTable']} must be extracted first.")
        seen.add(st)
    if is_incremental(p):
        _validate_load(p, tables)
    return tables


def _validate_load(p: Dict[str, Any], tables: List[Dict[str, Any]]) -> None:
    load = p.get("load") or {}
    key = (load.get("documentKey") or "").upper()
    if not SAP_NAME.match(key):
        raise ConfigError("Incremental load: choose the document key of the first table (e.g. VBELN).",
                          code="INCREMENTAL_CONFIG")
    signals = load.get("signals") or []
    if not signals:
        raise ConfigError("Incremental load: add at least one change signal (table, date field, key field).",
                          code="INCREMENTAL_CONFIG")
    for s in signals:
        for k in ("table", "dateField", "keyField"):
            if not SAP_NAME.match((s.get(k) or "").upper()):
                raise ConfigError(f"Change signal {s.get('table') or '?'}: '{s.get(k)}' is not a valid SAP name ({k}).",
                                  code="INCREMENTAL_CONFIG")
    lb, mk = load.get("lookbackDays", 2), load.get("maxDocuments", 100000)
    if not (isinstance(lb, int) and 0 <= lb <= 365) or not (isinstance(mk, int) and mk >= 1):
        raise ConfigError("Incremental load: lookback 0-365 days and a positive document limit please.",
                          code="INCREMENTAL_CONFIG")
    family, _ = key_family(tables, key)
    for t in tables:
        if t["sapTable"] != tables[0]["sapTable"] and any(f.get("param") in DATE_PARAMS for f in t.get("filters") or []):
            raise ConfigError(f"{t['sapTable']}: only the first table may filter by the date window in an incremental "
                              "pipeline.", "Remove the date filter, or chain the table by key.", "INCREMENTAL_CONFIG")


# =============================================================================
# Engine
# =============================================================================
@dataclass
class TableResult:
    sap_table: str
    target_table: str
    rows_extracted: int = 0
    rows_loaded: int = 0
    duration_ms: int = 0
    status: str = "pending"
    error: Optional[str] = None


@dataclass
class RunResult:
    status: str = "running"
    rows_loaded: int = 0
    tables: Dict[str, TableResult] = field(default_factory=dict)
    error: Optional[ExtractionError] = None


class Engine:
    def __init__(self, spec: Dict[str, Any], tuning: Tuning, events: Events,
                 sap_connect_fn: Optional[Callable[[Dict[str, str]], Any]] = None, loader: Any = None,
                 date_from: str = "", date_to: str = "", metadata: Optional[MetadataProvider] = None):
        self.spec = spec
        self.t = tuning
        self.events = events
        self.p = spec["pipeline"]
        self.sel = self.p.get("selection") or {}
        self.schema = self.p["target"]["schema"]
        self.proc = self.p["target"].get("loadProcedure") or ""
        self.run_uuid = spec.get("runUuid") or str(uuid.uuid4())
        self._sap_connect_fn = sap_connect_fn
        self._loader = loader
        self._date_from, self._date_to = date_from, date_to
        self.syntax = "IN"
        self._meta: Dict[str, Dict[str, Column]] = {}
        self._raw_left_out: Dict[str, Tuple[str, ...]] = {}    # table -> RAW key fields not read (RAW_KEY_REPLACEMENTS)
        self.metadata = metadata or self._default_metadata()
        self._anchor = ""
        self.plan: Optional[LoadPlan] = None
        self._run_date = date.today()

    # -- setup ---------------------------------------------------------------
    def _sap_params(self) -> Dict[str, str]:
        s = self.spec["sap"]
        params = {k: str(v) for k, v in (s.get("params") or {}).items()
                  if k in ("ashost", "sysnr", "client", "saprouter", "lang") and v}
        params["user"] = s.get("user") or ""
        pw = resolve_secret(s.get("secretRef"), self.spec.get("keyringService", "PICFARE-Portal"))
        if pw:
            params["passwd"] = pw
        elif not self._sap_connect_fn:
            raise ConfigError("No SAP password found for the source connection.",
                              "Edit the SAP connection in the portal and enter the password again.")
        return params

    def _pg_params(self) -> Dict[str, Any]:
        g = self.spec["postgres"]
        pw = resolve_secret(g.get("secretRef"), self.spec.get("keyringService", "PICFARE-Portal"))
        if not pw:
            raise ConfigError("No PostgreSQL password found for the target connection.",
                              "Edit the PostgreSQL connection in the portal and enter the password again.")
        return {"host": g["host"], "port": int(g.get("port") or 5432), "dbname": g["database"], "user": g["user"],
                "password": pw, "sslmode": g.get("sslMode") or "prefer"}

    # -- run -----------------------------------------------------------------
    def run(self) -> RunResult:
        res = RunResult()
        t_run = time.perf_counter()
        sap = loader = None
        try:
            tables = _validate_pipeline(self.p, self.spec.get("tables") or [])
            self.metadata.prefetch([t["sapTable"] for t in tables])
            log.info("Table metadata from %s", self.metadata.label)
            self._anchor = tables[0]["sapTable"]

            sap = SapConnection(self._sap_params(), self._sap_connect_fn, self.t.max_retries, self.t.retry_delay_s,
                                self.t.rfc_timeout_s)
            reader = TableReader(sap, self.t)
            loader = self._loader or StagingLoader(self._pg_params(), self.run_uuid)
            loader.connect()

            plan = self.plan = self._plan_load(reader, loader, tables) if is_incremental(self.p) else None
            incremental = plan is not None and plan.mode == "incremental"
            date_to = self._date_to
            if plan is not None and plan.mode == "full" and not date_to:
                date_to = date.today().isoformat()       # first / full load of an incremental pipeline: up to today
            if incremental:
                periods = [Period(1, plan.since, date.today().isoformat())]
            elif uses_date_window(tables):
                periods = periods_for(self.sel, self._date_from, date_to)
            else:
                # no filter reads the window (e.g. master data): one read per table; splitting it into periods
                # would only repeat the same WHERE, and the window's dates are not used at all
                periods = [Period(1, self._date_from or self.sel.get("dateFrom") or "",
                                  date_to or self.sel.get("dateTo") or "")]
                if (self.sel.get("periodSplit") or "none") != "none":
                    log.info("No filter uses the date window: one read per table (period split not applied).")
            for t in tables:
                res.tables[t["sapTable"]] = TableResult(t["sapTable"], t["targetTable"])
            self.events.emit("run_start", executionId=self.spec.get("executionId"), runUuid=self.run_uuid,
                             tables=[{"sapTable": t["sapTable"], "targetTable": t["targetTable"]} for t in tables],
                             batches=[{"batch": p.index, "dateFrom": p.date_from, "dateTo": p.date_to} for p in periods])
            log.info("Pipeline %s (v%s) — %s %s, %d table(s), %d batch(es), target %s%s",
                     self.p.get("name"), self.p.get("version"), self.spec["sap"].get("systemType"),
                     self.p.get("tcode"), len(tables), len(periods), self.schema,
                     f", then CALL {self.schema}.{self.proc}()" if self.proc else "")
            if plan is not None:
                self.events.emit("load_plan", mode=plan.mode, reason=plan.reason, since=plan.since or None,
                                 watermark=plan.watermark_before or None, documents=len(plan.keys) if incremental else None,
                                 signals=plan.signals or None)

            # Without a procedure, batches accumulate in staging (truncated once, rows de-duplicated
            # on the SAP key). With a procedure, each batch is truncated and handed to the procedure,
            # as the existing orchestrators do.
            accumulate = not self.proc
            seen_keys: Dict[str, Set[tuple]] = {t["sapTable"]: set() for t in tables}
            in_table: Dict[str, int] = {t["sapTable"]: 0 for t in tables}

            for period in periods:
                self.events.emit("batch_start", batch=period.index, of=len(periods),
                                 dateFrom=period.date_from, dateTo=period.date_to)
                if len(periods) > 1:
                    log.info("Batch %d/%d: %s", period.index, len(periods), period.label)
                key_sets: Dict[Tuple[str, str], Set[str]] = {}
                if incremental:
                    key_sets[(CHANGES, self._doc_key())] = set(plan.keys)
                for t in tables:
                    st = t["sapTable"]
                    replace = incremental and st in plan.family
                    truncate = not replace and ((period.index == 1) or not accumulate)
                    if truncate or replace:
                        in_table[st] = 0
                    self.events.emit("table_start", table=st, batch=period.index)
                    t0 = time.perf_counter()
                    try:
                        extracted, loaded = self._table(reader, loader, t, period, key_sets, truncate,
                                                        seen_keys[st] if accumulate else None, replace=replace)
                        in_table[st] += loaded
                        actual = loader.count_run_rows(self.schema, t["targetTable"])
                        if actual != in_table[st]:
                            raise DataIntegrityError(f"{st}: {in_table[st]} rows inserted but "
                                                     f"{self.schema}.{t['targetTable']} holds {actual} for this run.")
                        loader.commit()
                    except Exception:
                        if loader is not None:
                            loader.rollback()
                        raise
                    ms = int((time.perf_counter() - t0) * 1000)
                    tr = res.tables[st]
                    tr.rows_extracted += extracted
                    tr.rows_loaded += loaded
                    tr.duration_ms += ms
                    tr.status = "succeeded"
                    res.rows_loaded += loaded
                    _tlog(logging.INFO, st, "%d rows read, %d loaded into %s.%s (%.1fs)", extracted, loaded,
                          self.schema, t["targetTable"], ms / 1000)
                    self.events.emit("table_done", table=st, batch=period.index, rowsExtracted=extracted,
                                     rowsLoaded=loaded, durationMs=ms)
                if self.proc:
                    t0 = time.perf_counter()
                    loader.call_procedure(self.schema, self.proc)
                    ms = int((time.perf_counter() - t0) * 1000)
                    log.info("CALL %s.%s() done (%.1fs)", self.schema, self.proc, ms / 1000)
                    self.events.emit("procedure_done", batch=period.index, procedure=f"{self.schema}.{self.proc}",
                                     durationMs=ms)
                self.events.emit("batch_done", batch=period.index)
            if plan is not None and plan.set_watermark:
                wm = self._run_date.isoformat()
                loader.write_state(self.schema, self.p["id"], wm, plan.scope, plan.mode,
                                   self.spec.get("executionId") or "")
                log.info("Watermark of this pipeline set to %s (%s load). The next run reads changes from %s.",
                         wm, plan.mode, (self._run_date - timedelta(days=self._lookback())).isoformat())
                self.events.emit("load_state", watermark=wm, mode=plan.mode)
            for tr in res.tables.values():
                tr.status = "succeeded"
            res.status = "succeeded"
        except ExtractionError as exc:
            res.status, res.error = "failed", exc
        except Exception as exc:  # unexpected: keep the trace in the log file
            log.debug("Unexpected error", exc_info=True)
            res.status, res.error = "failed", ExtractionError(f"{type(exc).__name__}: {exc}",
                                                              "See the extractor log file for details.")
        finally:
            if loader is not None:
                loader.close()
            if sap is not None:
                sap.close()

        if res.error is not None:
            failed_table = getattr(res.error, "table", None)
            for tr in res.tables.values():
                if tr.sap_table == failed_table:
                    tr.status, tr.error = "failed", str(res.error)
                elif tr.status == "pending":
                    tr.status = "skipped"
            _tlog(logging.ERROR, failed_table, "%s%s", res.error,
                  f" — {res.error.hint}" if res.error.hint else "")
            if failed_table:
                self.events.emit("table_failed", table=failed_table, code=res.error.code, message=str(res.error),
                                 hint=res.error.hint)
        ms = int((time.perf_counter() - t_run) * 1000)
        log.info("Run %s in %.1fs — %d rows loaded.", res.status.upper(), ms / 1000, res.rows_loaded)
        self.events.emit("run_done", status=res.status, rowsLoaded=res.rows_loaded, durationMs=ms,
                         error=None if res.error is None else
                         {"code": res.error.code, "message": str(res.error), "hint": res.error.hint})
        return res

    # -- incremental planning --------------------------------------------------
    def _doc_key(self) -> str:
        return ((self.p.get("load") or {}).get("documentKey") or "").upper()

    def _lookback(self) -> int:
        return int((self.p.get("load") or {}).get("lookbackDays", 2))

    def _plan_load(self, reader: TableReader, loader: Any, tables: List[Dict[str, Any]]) -> LoadPlan:
        load = self.p.get("load") or {}
        opts = self.spec.get("options") or {}
        scope = load_scope(self.p)
        family, doc_fields = key_family(tables, self._doc_key())
        state = loader.read_state(self.schema, self.p["id"])
        wm = (state or {}).get("watermark") or ""
        subset = bool(self.spec.get("tables"))

        def full(reason: str, set_wm: bool = True) -> LoadPlan:
            log.info("Load mode: FULL — %s.", reason)
            return LoadPlan("full", reason, scope, watermark_before=wm, family=family, doc_fields=doc_fields,
                            set_watermark=set_wm)

        if subset:
            return full("only some tables are run; the watermark is not changed", set_wm=False)
        if (opts.get("loadMode") or "auto") == "full":
            return full("full reload requested")
        if not state or not wm:
            return full("first load of this pipeline (no watermark yet)")
        if state.get("scope") != scope:
            return full("the pipeline's tables, columns, filters, units or document key changed since the last load")
        since = (date.fromisoformat(wm) - timedelta(days=self._lookback())).isoformat()
        log.info("Load mode: INCREMENTAL — watermark %s, reading changes on or after %s (%d day(s) lookback).",
                 wm, since, self._lookback())
        keys, report = self._collect_changes(reader, tables[0], since)
        limit = int(load.get("maxDocuments", 100000))
        if len(keys) > limit:
            raise ExtractionError(f"{len(keys)} documents changed since {since}: more than the limit of {limit}.",
                                  "Start a Full reload instead, or raise the document limit in the pipeline's "
                                  "load strategy.", "TOO_MANY_CHANGES")
        log.info("%d changed document(s) to reload.", len(keys))
        return LoadPlan("incremental", f"changes since {since}", scope, since, wm, keys, report, family, doc_fields,
                        set_watermark=True)

    def _collect_changes(self, reader: TableReader, anchor: Dict[str, Any], since: str
                         ) -> Tuple[List[str], Dict[str, Any]]:
        """Document keys from every change signal (a key-only read per signal)."""
        load = self.p.get("load") or {}
        doc_key = self._doc_key()
        a_meta = self._columns(reader, anchor["sapTable"])
        if doc_key not in a_meta:
            raise ConfigError(f"Document key {doc_key} is not a field of {anchor['sapTable']}.",
                              code="INCREMENTAL_CONFIG")
        key_len = a_meta[doc_key].length or 0
        since_sap = since.replace("-", "")
        dummy = Period(1, "", "")
        keys: Set[str] = set()
        report: Dict[str, Any] = {}
        for i, sig in enumerate(load.get("signals") or [], 1):
            tbl, dfield, kfield = (sig.get("table") or "").upper(), (sig.get("dateField") or "").upper(), \
                (sig.get("keyField") or "").upper()
            name = sig.get("label") or f"{tbl}.{dfield} → {kfield}"
            optional = bool(sig.get("optional"))
            try:
                meta = self._columns(reader, tbl)
                missing = [f for f in (dfield, kfield) if f not in meta]
                if missing:
                    raise ConfigError(f"Change signal {name}: {', '.join(missing)} not in {tbl}.",
                                      code="INCREMENTAL_CONFIG")

                def where_for(syntax: str) -> str:
                    conds = [f"{dfield} >= {quote(since_sap)}"]
                    if tbl == anchor["sapTable"]:       # the anchor's own scope (units, literal filters)
                        conds += [filter_condition(f, self.sel, dummy, meta, syntax, tbl)
                                  for f in anchor.get("filters") or [] if f.get("param") not in DATE_PARAMS]
                    conds += [filter_condition(f, self.sel, dummy, meta, syntax, tbl) for f in sig.get("conditions") or []]
                    return and_all(conds)

                try:
                    rows = reader.read(tbl, [kfield], where_for(self.syntax))
                except SapAbapError as exc:
                    if self.syntax == "IN" and exc.key in ("OPTION_NOT_VALID", "SQL_FAILURE", ""):
                        self.syntax = "OR"
                        rows = reader.read(tbl, [kfield], where_for("OR"))
                    else:
                        raise
            except (ConfigError, SapAbapError) as exc:
                if not optional:
                    raise
                log.warning("Change signal %s skipped (optional): %s", name, exc)
                report[name] = {"skipped": str(exc)}
                continue
            found = {(r.get(kfield) or "").strip()[:key_len or None] for r in rows}
            found.discard("")
            new = found - keys
            keys |= found
            report[name] = {"documents": len(found), "new": len(new)}
            log.info("Change signal %d %s: %d document(s), %d not seen by an earlier signal.", i, name, len(found), len(new))
        return sorted(keys), report

    # -- one table, one batch ------------------------------------------------
    def _default_metadata(self) -> MetadataProvider:
        opts = self.spec.get("options") or {}
        md = self.spec.get("metadata") or {}
        if md.get("source") == "dd03l":
            return Dd03lMetadata()
        if opts.get("fakeSap"):
            return FakeRegistryMetadata()
        schema, table = md.get("schema"), md.get("table")
        if not (schema and table):
            schema, table = registry_location(self.spec["sap"].get("systemType") or "HANA")
        return RegistryMetadata(schema, table)

    def _columns(self, reader: TableReader, table: str) -> Dict[str, Column]:
        if table not in self._meta:
            cols, raw = replace_raw_key(table, {c.name: c for c in self.metadata.columns(reader, table)})
            if raw:
                self._raw_left_out[table] = raw
                _tlog(logging.INFO, table, "RAW key field(s) %s are returned cut off by RFC and are not read; key %s used instead.",
                      ", ".join(raw), " + ".join(RAW_KEY_REPLACEMENTS[table.upper()][1]))
            self._meta[table] = cols
        return self._meta[table]

    def _table(self, reader: TableReader, loader: Any, t: Dict[str, Any], period: Period,
               key_sets: Dict[Tuple[str, str], Set[str]], truncate: bool, seen: Optional[Set[tuple]],
               replace: bool = False) -> Tuple[int, int]:
        st = t["sapTable"]
        try:
            meta = self._columns(reader, st)
            if t.get("allColumns"):
                # "Entire table": every registry field today, so fields SAP added since the pipeline was
                # saved are read too (after the metadata script has been rerun)
                selected = [c.name for c in meta.values() if c.datatype not in UNREADABLE_TYPES]
                skipped = [c.name for c in meta.values() if c.datatype in UNREADABLE_TYPES]
                saved = {c.upper() for c in t.get("selectedColumns") or []}
                new = [c for c in selected if saved and c not in saved]
                _tlog(logging.INFO, st, "entire table: %d column(s)%s%s", len(selected),
                      f", {len(new)} new since the pipeline was saved ({', '.join(new[:10])}{'…' if len(new) > 10 else ''})" if new else "",
                      f"; not readable over RFC, left out: {', '.join(skipped)}" if skipped else "")
            else:
                selected = list(dict.fromkeys(c.upper() for c in t["selectedColumns"]))
            if st in self._raw_left_out:
                selected = [c for c in selected if c not in self._raw_left_out[st]]
            missing = [c for c in selected if c not in meta]
            if missing:
                raise ConfigError(f"{st}: columns not in the table metadata ({self.metadata.label}): {', '.join(missing)}.",
                                  "Re-run the ECC/HANA metadata extraction script, or remove the columns from the pipeline.")
            keys = [c.name for c in meta.values() if c.key]
            read_names = list(dict.fromkeys(keys + selected))
            read_cols = [meta[n] for n in read_names]

            # parent keys this table must hand on to its children
            wanted = {(st, d["parentField"]) for d in (x.get("dependsOn") for x in self.p["tables"]) if d
                      and d["parentTable"] == st}
            for _, fld in wanted:
                key_sets.setdefault((st, fld), set())

            filters = t.get("filters") or []
            dep = t.get("dependsOn")
            delete: Optional[Tuple[str, List[str]]] = None
            if replace and st == self._anchor:
                # incremental: the changed documents, within the anchor's own scope (its date window is not used)
                filters = [f for f in filters if f.get("param") not in DATE_PARAMS]
                dep = {"parentTable": CHANGES, "parentField": self._doc_key(), "childField": self._doc_key()}
                delete = (self._doc_key(), sorted(key_sets.get((CHANGES, self._doc_key()), set())))
            elif replace and dep:
                pair = (dep["parentTable"], dep["parentField"])
                # join field holding the document key: every changed document (also ones deleted in SAP);
                # otherwise the parent values read in this run (customers, materials … of those documents)
                vals = key_sets.get((CHANGES, self._doc_key()), set()) if pair in self.plan.doc_fields \
                    else key_sets.get(pair, set())
                delete = (dep["childField"], sorted(v for v in vals if v))
            static = [filter_condition(f, self.sel, period, meta, self.syntax, st) for f in filters]

            def prepare() -> None:
                loader.prepare(self.schema, t["targetTable"], selected, truncate)
                if delete:
                    n = loader.delete_values(self.schema, t["targetTable"], delete[0], delete[1])
                    _tlog(logging.INFO, st, "replace: %d staging row(s) of %d %s value(s) removed before the reload.",
                          n, len(delete[1]), delete[0])

            if dep:
                values = sorted(v for v in key_sets.get((dep["parentTable"], dep["parentField"]), set()) if v)
                if not values:
                    _tlog(logging.INFO, st, "no %s keys from %s in this batch — nothing to read.",
                          dep["parentField"], dep["parentTable"] if dep["parentTable"] != CHANGES else "the change signals")
                    prepare()
                    return 0, 0
                if dep["childField"] not in meta:
                    raise ConfigError(f"{st}: join field {dep['childField']} is not in DD03L.")
                groups = [values[i:i + self.t.key_batch] for i in range(0, len(values), self.t.key_batch)]
            else:
                groups = [None]

            prepare()
            extracted = loaded = 0
            budget = self.t.max_buffer_width
            seen_before = set(seen) if seen is not None else None
            for attempt in range(3):
                try:
                    chunks = plan_chunks(read_cols, budget)
                    extracted, loaded = self._read_groups(reader, loader, t, st, read_cols, chunks, static, dep,
                                                          groups, selected, keys, key_sets, wanted, seen,
                                                          is_anchor=(st == self._anchor))
                    break
                except BufferExceeded:
                    if attempt == 2:
                        raise
                    budget = max(64, budget * 2 // 3)
                    _tlog(logging.WARNING, st, "RFC buffer exceeded; retrying with column chunks of %d bytes.", budget)
                    loader.rollback()
                    prepare()
                    for k in wanted:
                        key_sets[k] = set()
                    if seen is not None:
                        seen.clear()
                        seen.update(seen_before or set())
            return extracted, loaded
        except ExtractionError as exc:
            exc.table = st  # type: ignore[attr-defined]
            raise

    def _read_groups(self, reader: TableReader, loader: Any, t: Dict[str, Any], st: str, read_cols: List[Column],
                     chunks: List[List[str]], static: List[str], dep: Optional[Dict[str, str]],
                     groups: List[Optional[List[str]]], selected: List[str], keys: List[str],
                     key_sets: Dict[Tuple[str, str], Set[str]], wanted: Set[Tuple[str, str]],
                     seen: Optional[Set[tuple]], is_anchor: bool) -> Tuple[int, int]:
        ex = TableExtractor(reader, self.t)
        extracted = loaded = 0
        for gi, group in enumerate(groups, 1):
            def where_for(syntax: str) -> str:
                conds = list(static)
                if group is not None:
                    conds.append(value_list_condition(dep["childField"], group, syntax))  # type: ignore[index]
                return and_all(conds)

            where = where_for(self.syntax)
            if gi == 1:
                _tlog(logging.DEBUG, st, "WHERE %s", where or "(none)")
            batches = self._rows_with_syntax_fallback(ex, st, read_cols, chunks, where, where_for, is_anchor and gi == 1)
            for rows in batches:
                extracted += len(rows)
                for (tbl, fld) in wanted:
                    key_sets[(tbl, fld)].update(r.get(fld, "").strip() for r in rows if r.get(fld, "").strip())
                if seen is not None and keys:
                    fresh = []
                    for r in rows:
                        k = tuple(r[n] for n in keys)
                        if k not in seen:
                            seen.add(k)
                            fresh.append(r)
                    rows = fresh
                out = [[r.get(c, "") for c in selected] for r in rows]
                loader.insert(self.schema, t["targetTable"], selected, out, self.t.insert_page)
                loaded += len(out)
            if len(groups) > 1:
                _tlog(logging.DEBUG, st, "key batch %d/%d done (%d rows so far)", gi, len(groups), extracted)
        return extracted, loaded

    def _rows_with_syntax_fallback(self, ex: TableExtractor, st: str, read_cols: List[Column],
                                   chunks: List[List[str]], where: str, where_for: Callable[[str], str],
                                   probe: bool) -> Iterator[List[Dict[str, str]]]:
        """Streams the rows. IN syntax first; if SAP rejects it, or the anchor table returns nothing
        with IN while the clause uses IN, retry with OR-chained '=' and keep that for the run."""
        uses_in = self.syntax == "IN" and " IN (" in where
        it = ex.rows(st, read_cols, chunks, where)
        try:
            first = next(it, None)
        except SapAbapError as exc:
            if uses_in and exc.key in ("OPTION_NOT_VALID", "SQL_FAILURE", ""):
                _tlog(logging.WARNING, st, "SAP rejected IN syntax (%s); switching to OR-chained '='.",
                      exc.key or exc)
                self.syntax = "OR"
                yield from ex.rows(st, read_cols, chunks, where_for("OR"))
                return
            raise
        if first is None:
            if probe and uses_in:
                alt = ex.rows(st, read_cols, chunks, where_for("OR"))
                alt_first = next(alt, None)
                if alt_first:
                    _tlog(logging.WARNING, st, "IN syntax returned no rows but OR syntax did; using OR for this run.")
                    self.syntax = "OR"
                    yield alt_first
                    yield from alt
            return
        yield first
        yield from it


# =============================================================================
# CLI
# =============================================================================
def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m extractor.extractor",
                                 description="Generic SAP -> PostgreSQL extractor for portal pipelines.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--run-file", help="run spec written by the portal (portal/backend/data/runs/<execution>.json)")
    src.add_argument("--pipeline", help="pipeline id from the portal store (manual or scheduled runs)")
    ap.add_argument("--store", default=str(PICFARE_ROOT / "portal" / "backend" / "data" / "portal_store.json"),
                    help="portal store for --pipeline (default: portal/backend/data/portal_store.json)")
    ap.add_argument("--tables", default="", help="comma-separated subset of SAP tables (parents must be included)")
    ap.add_argument("--date-from", default="", help="override the pipeline's 'date from' (YYYY-MM-DD)")
    ap.add_argument("--date-to", default="", help="override the pipeline's 'date to' (YYYY-MM-DD)")
    ap.add_argument("--load-mode", choices=("auto", "full"), default=None,
                    help="incremental pipelines: auto = changes since the watermark (default), full = full reload")
    ap.add_argument("--dry-run", action="store_true", help="read SAP, write nothing to PostgreSQL")
    ap.add_argument("--fake-sap", action="store_true", help="use the built-in demo SAP data (no SAP connection)")
    ap.add_argument("--live-metadata", action="store_true",
                    help="read keys/types from SAP DD03L instead of the metadata registry (one RFC call per table)")
    ap.add_argument("--events", action="store_true", help="emit @@EVENT JSON lines (used by the portal)")
    ap.add_argument("--max-buffer-width", type=int, default=None)
    ap.add_argument("--window-rows", type=int, default=None)
    ap.add_argument("--key-batch", type=int, default=None)
    ap.add_argument("--version", action="version", version=f"PICFARE extractor {__version__}")
    return ap.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    load_env()
    events = Events(args.events)
    try:
        if args.run_file:
            spec = json.loads(Path(args.run_file).read_text(encoding="utf-8"))
        else:
            spec = spec_from_store(Path(args.store), args.pipeline)
    except (ConfigError, OSError, ValueError) as exc:
        setup_logging(datetime.now().strftime("%Y%m%d_%H%M%S"), events)
        log.error("Cannot start: %s", exc)
        events.emit("run_done", status="failed", rowsLoaded=0, durationMs=0,
                    error={"code": "CONFIG_ERROR", "message": str(exc), "hint": getattr(exc, "hint", None)})
        return 1
    if args.tables:
        spec["tables"] = [t.strip().upper() for t in args.tables.split(",") if t.strip()]
    opts = spec.get("options") or {}
    fake = bool(args.fake_sap or opts.get("fakeSap"))
    dry = bool(args.dry_run or opts.get("dryRun"))
    spec["options"] = dict(opts, fakeSap=fake, dryRun=dry)
    if args.load_mode:
        spec["options"]["loadMode"] = args.load_mode

    label = f"{spec.get('executionId', 'run')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    log_path = setup_logging(label, events)
    log.info("PICFARE extractor %s — log file %s%s%s", __version__, log_path, " [FAKE SAP]" if fake else "",
             " [DRY RUN]" if dry else "")
    try:
        tuning = Tuning(**{k: v for k, v in {"max_buffer_width": args.max_buffer_width,
                                             "window_rows": args.window_rows,
                                             "key_batch": args.key_batch}.items() if v is not None})
    except ConfigError as exc:
        log.error("%s", exc)
        return 1
    connect_fn = None
    if fake:
        from .fake_sap import FakeSapConnection  # demo / test data, no network
        connect_fn = FakeSapConnection
    run_uuid = spec.get("runUuid") or str(uuid.uuid4())
    spec["runUuid"] = run_uuid
    loader = DryRunLoader(run_uuid) if dry else None
    if args.live_metadata:
        spec["metadata"] = {"source": "dd03l"}
    engine = Engine(spec, tuning, events, connect_fn, loader, args.date_from, args.date_to)
    result = engine.run()
    return 0 if result.status == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
