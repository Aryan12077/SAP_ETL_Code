"""
SAP T-Code Backtracking — Dependency Extraction
=================================================
Given one or more SAP transaction codes, walks the ABAP Repository over
RFC (no SE38 / SE80 / SE11 access required) and records everything needed
to "backtrack" the T-code to the data it reads:

    T-code ─► program / screen ─► includes ─► DDIC tables & views
                               └► function modules / BAPIs (RFC-enabled?)
                               └► Z-source scan (SELECT / JOIN / UPDATE …)
            ─► package / application component
            ─► authorization objects (TSTCA, SU24) and roles
            ─► key fields + foreign-key joins between the tables found

Storage architecture (same schema as ECC_metadata_extraction.py)
────────────────────────────────────────────────────────────────
  ECC  → {schema}.sap_ecc_tcode_registry       (one row per T-code)
         {schema}.sap_ecc_tcode_dependencies   (one row per T-code object)
  HANA → {schema}.sap_hana_tcode_registry / sap_hana_tcode_dependencies

Rows are never deleted — dependencies no longer found are marked
``is_active = FALSE`` after a successful run for that T-code.

The ``in_metadata_registry`` flag on every TABLE dependency tells you
whether the table is already covered by ``sap_ecc_metadata``; tables where
it is FALSE are the ones to add to SAP_TABLES in UPS_metadata_extraction.py (for UPS).

UPS copy (UPS\\UPS_tcode_backtrack.py)
──────────────────────────────────────
  Same logic as ECC_tcode_backtrack.py, fixed to the UPS system:
  UPS → sap_stg_ups.sap_ups_tcode_registry / sap_ups_tcode_dependencies,
        in_metadata_registry checked against sap_stg_ups.sap_ups_metadata.
  Extra: the custom ABAP source read by RPY_PROGRAM_READ is also saved as
  .abap files (default "Claude outputs\\tcode_source\\<TCODE>\\"), so the
  report logic can be read without SE38. --no-source-dump turns that off.

Usage
─────
  python UPS_tcode_backtrack.py ZGR
  python UPS_tcode_backtrack.py ZGR --no-db --csv-dir output
  python UPS_tcode_backtrack.py ZGR --source-dir "D:\\somewhere"

Version : 1.0.0
"""

from __future__ import annotations

import os
import sys

# ── Path setup (identical to ECC_metadata_extraction.py) ───────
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

import argparse   # noqa: E402
import csv        # noqa: E402
import hashlib    # noqa: E402
import json       # noqa: E402
import logging    # noqa: E402
import re         # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from datetime import date, datetime, timezone  # noqa: E402
from typing import Any, Callable, Dict, List, Optional, Set, Tuple  # noqa: E402

from pyrfc import (   # noqa: E402
    ABAPApplicationError,
    ABAPRuntimeError,
    CommunicationError,
)


# ═══════════════════════════════════════════════════════════════
# ★  CONFIGURATION
# ═══════════════════════════════════════════════════════════════

SAP_LANG_2_TO_1: Dict[str, str] = {
    "EN": "E", "DE": "D", "FR": "F", "ES": "S", "IT": "I",
    "JA": "J", "PT": "P", "RU": "R", "ZH": "1", "KO": "3",
}


def normalize_sap_lang(lang: str) -> str:
    """Normalize 2-char ISO language code (e.g. 'EN') to 1-char SAP SPRAS code (e.g. 'E')."""
    clean = lang.strip().upper()
    return SAP_LANG_2_TO_1.get(clean, clean[:1] if clean else "E")


SAP_SYSTEM: str = "UPS"   # fixed: this copy only reads the UPS system (SAP_SYSTEM in .env is ignored)
SAP_LANGUAGE: str = os.getenv("UPS_LANG", os.getenv("SAP_LANGUAGE", os.getenv("SAP_LANG", "EN")))
SOURCE_CONNECTION_ID: str = os.getenv("UPS_CONNECTION_ID", SAP_SYSTEM)

# where the scanned custom ABAP source is written (one folder per T-code); "" = do not write
SOURCE_DUMP_DIR: str = os.getenv("TCODE_SOURCE_DIR", os.path.join(os.path.dirname(_THIS_DIR), "Claude outputs",
                                                                  "tcode_source"))

# Registry destinations per SAP system type: (header table, dependency table)
REGISTRY_TABLE_MAP: Dict[str, Tuple[str, str]] = {
    "ECC":  ("sap_ecc_tcode_registry",  "sap_ecc_tcode_dependencies"),
    "HANA": ("sap_hana_tcode_registry", "sap_hana_tcode_dependencies"),
    "UPS":  ("sap_ups_tcode_registry",  "sap_ups_tcode_dependencies"),
}

# Existing field-level registry created by ECC_metadata_extraction.py
METADATA_TABLE_MAP: Dict[str, str] = {
    "ECC":  "sap_ecc_metadata",
    "HANA": "sap_hana_metadata",
    "UPS":  "sap_ups_metadata",
}

# ── Desired fields per SAP table (verified against DD03L at runtime) ──
TSTC_FIELDS   = ["TCODE", "PGMNA", "DYPNO", "MENUE", "CINFO"]
TSTCP_FIELDS  = ["TCODE", "PARAM"]
TADIR_FIELDS  = ["OBJ_NAME", "DEVCLASS", "AUTHOR", "SRCSYSTEM"]
TDEVC_FIELDS  = ["DEVCLASS", "PARENTCL", "COMPONENT", "DLVUNIT"]
TRDIR_FIELDS  = ["NAME", "SUBC", "APPL", "CNAM", "CDAT", "UNAM", "UDAT", "RLOAD"]
D010INC_FIELDS = ["MASTER", "INCLUDE"]
D010TAB_FIELDS = ["MASTER", "TABNAME"]
CROSS_FIELDS  = ["TYPE", "NAME", "INCLUDE"]
TFDIR_FIELDS  = ["FUNCNAME", "PNAME", "INCLUDE", "FMODE"]
ENLFDIR_FIELDS = ["FUNCNAME", "AREA"]
TSTCA_FIELDS  = ["TCODE", "OBJCT", "FIELD", "VALUE"]
USOBX_FIELDS  = ["NAME", "TYPE", "OBJECT", "OKFLAG", "MODIFIED", "STATUS"]
USOBT_FIELDS  = ["NAME", "TYPE", "OBJECT", "FIELD", "LOW", "HIGH"]
AGR_TCODES_FIELDS = ["AGR_NAME", "TYPE", "TCODE"]
DD02L_FIELDS  = ["TABNAME", "TABCLASS"]
DD03L_KEY_FIELDS = ["TABNAME", "FIELDNAME", "KEYFLAG", "POSITION"]
DD08L_FIELDS  = ["TABNAME", "FIELDNAME", "CHECKTABLE", "FRKART", "CARD", "CARDLEFT"]
DD05S_FIELDS  = ["TABNAME", "FIELDNAME", "FORTABLE", "FORKEY", "CHECKTABLE", "CHECKFIELD"]

# Parameter-transaction keys (TSTCP.PARAM) that name a table / view / report
PARAM_OBJECT_KEYS = (
    "TABLE", "TABNAME", "VIEWNAME", "VCLNAME",
    "DATABROWSE-TABLENAME", "SAPLSE16N-TAB",
)
PARAM_REPORT_KEYS = ("D_SREPOVARI-REPORT", "REPORT", "PROGRAM")

# DDIC table classes -> dependency type
TABLE_CLASSES = {"TRANSP", "POOL", "CLUSTER"}
VIEW_CLASSES = {"VIEW"}
STRUCT_CLASSES = {"INTTAB", "APPEND"}

# Words that regex scanning may capture but that are never DDIC tables
_SOURCE_NOISE = {
    "TABLE", "INTO", "FROM", "WHERE", "SET", "LINE", "LINES", "ADJACENT",
    "DUPLICATES", "INITIAL", "SPACE", "DATASET", "DATABASE", "TEXTPOOL",
    "REPORT", "SCREEN", "CORRESPONDING", "FIELDS", "SINGLE", "DISTINCT",
}

_TCODE_RE = re.compile(r"^[A-Z0-9_/]{1,20}$")
_OPTION_ROW_LIMIT = 72   # RFC_READ_TABLE OPTIONS line width


@dataclass
class Options:
    """Run-time switches (set from CLI flags / environment)."""
    max_include_depth: int = int(os.getenv("TCODE_MAX_INCLUDE_DEPTH", "2"))
    scan_source: bool = os.getenv("TCODE_SCAN_SOURCE", "true").lower() == "true"
    scan_include_regex: str = os.getenv("TCODE_SCAN_INCLUDE_REGEX", r"^[ZY]")
    scan_includes: List[str] = field(default_factory=list)
    max_source_includes: int = 40
    include_roles: bool = os.getenv("TCODE_INCLUDE_ROLES", "true").lower() == "true"
    max_roles: int = 2000
    include_relations: bool = True
    include_keys: bool = True
    keep_structures: bool = False
    max_fm_groups: int = 50
    max_fm_details: int = 2000
    max_relation_tables: int = 300
    source_dir: str = SOURCE_DUMP_DIR
    current_tcode: str = ""


# ═══════════════════════════════════════════════════════════════
# LOGGING
# ═══════════════════════════════════════════════════════════════

def _build_logger() -> logging.Logger:
    log_dir = os.getenv("LOG_DIR", "logs")
    os.makedirs(log_dir, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(log_dir, f"sap_tcode_backtrack_{run_id}.log")

    log = logging.getLogger(f"sap_tcode_backtrack.{run_id}")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(funcName)s | %(message)s"))

    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%H:%M:%S"))

    log.addHandler(fh)
    log.addHandler(ch)
    log.info("Log file: %s", log_file)
    return log


# ═══════════════════════════════════════════════════════════════
# HELPER FUNCTIONS
# ═══════════════════════════════════════════════════════════════

def _build_in_options(
    field_name: str,
    values: List[str],
    extra: str = "",
) -> List[Dict[str, str]]:
    """
    Build RFC_READ_TABLE OPTIONS for ``field IN (...)``.
    Respects the 72-character-per-line limit of the OPTIONS parameter and
    wraps the OR clauses in parentheses so that 'extra' applies to all of them.
    (Same implementation as ECC_metadata_extraction.py.)
    """
    cleaned = sorted(set(v.strip() for v in values if v and v.strip()))
    if not cleaned:
        rows: List[Dict[str, str]] = [{"TEXT": f"{field_name} = '__NO_MATCH__'"}]
        if extra:
            rows.append({"TEXT": f"AND {extra}"})
        return rows

    options: List[Dict[str, str]] = []
    options.append({"TEXT": f"{extra} AND ( " if extra else "( "})

    first_clause = True
    i = 0
    while i < len(cleaned):
        prefix = f"{field_name} IN (" if first_clause else f"OR {field_name} IN ("
        max_content = _OPTION_ROW_LIMIT - len(prefix) - 1

        row_vals: List[str] = []
        row_len = 0
        while i < len(cleaned):
            quoted = f"'{cleaned[i]}'"
            need = len(quoted) + (1 if row_vals else 0)
            if row_vals and row_len + need > max_content:
                break
            row_vals.append(quoted)
            row_len += need
            i += 1

        options.append({"TEXT": prefix + ",".join(row_vals) + ")"})
        first_clause = False

    options.append({"TEXT": " )"})
    return options


def _where(conditions: List[str]) -> List[Dict[str, str]]:
    """Equality filters -> OPTIONS rows (one condition per row, AND-joined)."""
    rows: List[Dict[str, str]] = []
    for i, cond in enumerate(conditions):
        text = cond if i == 0 else f"AND {cond}"
        if len(text) > _OPTION_ROW_LIMIT:
            raise ValueError(f"OPTIONS row exceeds {_OPTION_ROW_LIMIT} chars: {text}")
        rows.append({"TEXT": text})
    return rows


def _safe_str(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    v = value.strip()
    return v if v else None


def _sap_date(value: Optional[str]) -> Optional[date]:
    """SAP DATS (YYYYMMDD) -> date; '00000000' / blank -> None."""
    v = (value or "").strip()
    if len(v) != 8 or v == "00000000" or not v.isdigit():
        return None
    try:
        return date(int(v[:4]), int(v[4:6]), int(v[6:8]))
    except ValueError:
        return None


def is_custom(name: str) -> bool:
    """True for customer-namespace objects (Z* / Y*)."""
    return bool(name) and name[0].upper() in ("Z", "Y")


def compute_header_hash(rec: Dict[str, Any]) -> str:
    """SHA-256 of the technical T-code attributes for change detection."""
    keys = (
        "program_name", "effective_program", "screen_no", "cinfo_raw",
        "tstcp_param", "called_tcode", "program_type", "program_changed_on",
        "tcode_package", "program_package", "software_component", "app_component",
    )
    return hashlib.sha256(
        "|".join(str(rec.get(k) or "") for k in keys).encode("utf-8")
    ).hexdigest()


def parse_tstcp_param(param: str) -> Dict[str, Any]:
    """
    Parse TSTCP.PARAM of a parameter transaction (SE93 'with parameters').

    Handles both layouts seen in the field:
        \\TCODE=SM30;VIEWNAME=ZV_X;UPDATE=X;
        /*SE16 TABLE=MARA
    Returns {"called_tcode": str|None, "pairs": {KEY: value}}.
    """
    out: Dict[str, Any] = {"called_tcode": None, "pairs": {}}
    p = (param or "").strip()
    if not p:
        return out

    m = re.search(r"(?:^|[\\;])\s*TCODE\s*=\s*([A-Z0-9_/]+)", p, re.I)
    if m:
        out["called_tcode"] = m.group(1).upper()
    else:
        m = re.match(r"^(?:/\*|/N|/O|\*)?\s*([A-Z0-9_/]{1,20})(?=\s|;|$)", p, re.I)
        if m:
            out["called_tcode"] = m.group(1).upper()

    for key, val in re.findall(r"([A-Z][A-Z0-9_\-]*)\s*=\s*([^;\s\\]+)", p, re.I):
        if key.upper() != "TCODE":
            out["pairs"][key.upper()] = val.strip("'\"").upper()
    return out


def _strip_abap_comments(source: str) -> str:
    """Drop full-line (*) and trailing (\") ABAP comments; keep string literals."""
    kept: List[str] = []
    for line in source.splitlines():
        if line.startswith("*"):
            continue
        quote = ""
        cut = len(line)
        for idx, ch in enumerate(line):
            if quote:
                if ch == quote:
                    quote = ""
            elif ch in ("'", "`", "|"):
                quote = ch
            elif ch == '"':
                cut = idx
                break
        kept.append(line[:cut])
    return " ".join(kept)


_RE_READ = re.compile(r"\bFROM\s*\(?\s*([A-Z0-9_/]{2,30})\b", re.I)
_RE_JOIN = re.compile(r"\bJOIN\s+([A-Z0-9_/]{2,30})\b", re.I)
_RE_WRITE = re.compile(
    r"\b(?:INSERT|UPDATE|MODIFY|DELETE)\s+(?:INTO\s+|FROM\s+)?([A-Z0-9_/]{2,30})\b", re.I)
_RE_FM = re.compile(r"\bCALL\s+FUNCTION\s+'([^']{1,30})'", re.I)
_RE_TCODE = re.compile(r"\bCALL\s+TRANSACTION\s+'([^']{1,20})'", re.I)
_RE_SUBMIT = re.compile(r"\bSUBMIT\s+([A-Z0-9_/]{2,40})\b", re.I)


def scan_abap_source(source: str) -> Dict[str, Set[str]]:
    """
    Regex scan of ABAP source for data-access and call targets.

    Table candidates are only *candidates*: the caller validates them
    against DD02L, which removes keywords and variable names.
    """
    text = _strip_abap_comments(source)
    reads = {m.upper() for rx in (_RE_READ, _RE_JOIN) for m in rx.findall(text)}
    writes = {m.upper() for m in _RE_WRITE.findall(text)}
    return {
        "reads": {r for r in reads if r not in _SOURCE_NOISE},
        "writes": {w for w in writes if w not in _SOURCE_NOISE},
        "functions": {m.upper() for m in _RE_FM.findall(text)},
        "tcodes": {m.upper() for m in _RE_TCODE.findall(text)},
        "submits": {m.upper() for m in _RE_SUBMIT.findall(text)},
    }


class DepCollector:
    """Collects de-duplicated dependency records for one T-code."""

    def __init__(self) -> None:
        self._d: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def add(
        self,
        dep_type: str,
        name: str,
        source: str,
        cls: Optional[str] = None,
        desc: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        name = (name or "").strip()
        if not name:
            return
        rec = self._d.setdefault((dep_type, name), {
            "dep_type": dep_type, "dep_name": name, "dep_class": None,
            "dep_desc": None, "sources": [], "extra": {},
        })
        if source and source not in rec["sources"]:
            rec["sources"].append(source)
        if cls:
            rec["dep_class"] = cls
        if desc:
            rec["dep_desc"] = desc
        if extra:
            rec["extra"].update(extra)

    def names(self, dep_type: str) -> List[str]:
        return sorted(n for (t, n) in self._d if t == dep_type)

    def get(self, dep_type: str, name: str) -> Optional[Dict[str, Any]]:
        return self._d.get((dep_type, name))

    def as_list(self) -> List[Dict[str, Any]]:
        out = []
        for rec in self._d.values():
            row = dict(rec)
            row["dep_source"] = ",".join(rec["sources"])[:255]
            out.append(row)
        return sorted(out, key=lambda r: (r["dep_type"], r["dep_name"]))


# ═══════════════════════════════════════════════════════════════
# ★  T-CODE BACKTRACKER  (SAP side)
# ═══════════════════════════════════════════════════════════════

class TcodeBacktracker:
    """
    Backtracks T-codes to programs, tables, function modules, authorizations.

    Pipeline per T-code (every step is isolated: a failed step adds a
    warning and the remaining steps still run):
      1. TSTC / TSTCT / TSTCP         -> program, screen, description, parameters
      2. TADIR / TDEVC / DF14T        -> package, software + application component
      3. TRDIR                        -> program type, created / changed info
      4. D010INC                      -> include tree
      5. D010TAB                      -> tables referenced by the program
      6. RPY_PROGRAM_READ (optional)  -> regex scan of custom source
      7. CROSS + TFDIR/TFTIT/ENLFDIR  -> function modules, RFC-enabled flag,
                                         tables of custom / remote FM groups
      8. DD02L / DD02T                -> classify and describe every candidate
      9. DD03L / DD08L / DD05S        -> key fields and foreign-key joins
     10. TSTCA / USOBX_C / USOBT_C / TOBJT / AGR_TCODES / AGR_TEXTS
                                      -> authorizations and roles
    """

    BATCH_CHUNK_SIZE: int = 40     # values per IN-clause for short keys
    INCLUDE_CHUNK_SIZE: int = 20   # values per IN-clause for 40-char keys

    def __init__(
        self,
        system_type: str,
        language: str,
        log: logging.Logger,
        opts: Options,
    ) -> None:
        self._system = system_type
        self._language = language
        self._log = log
        self._opts = opts
        self._warnings: List[str] = []
        self._avail_cache: Dict[str, Optional[Set[str]]] = {}

        norm = normalize_sap_lang(language)
        self._lang_candidates = [norm] + (["E"] if norm != "E" else [])

        self._log.info("Connecting to SAP %s …", system_type)
        self.conn = get_sap_connection(system_type)
        self._log.info("SAP connection established.")

    # ── RFC primitives ────────────────────────────────────────

    def _warn(self, msg: str) -> None:
        self._warnings.append(msg)
        self._log.warning(msg)

    def _safe(self, label: str, fn: Callable[[], Any], default: Any = None) -> Any:
        """Run one pipeline step; on failure warn and return ``default``."""
        try:
            return fn()
        except (ABAPApplicationError, ABAPRuntimeError, CommunicationError) as exc:
            self._warn(f"{label}: SAP error — {exc}")
        except Exception as exc:  # noqa: BLE001
            self._warn(f"{label}: {type(exc).__name__} — {exc}")
        return default

    def _rfc_read(
        self,
        table: str,
        fields: List[str],
        options: Optional[List[Dict[str, str]]] = None,
        rowcount: int = 0,
    ) -> List[Dict[str, str]]:
        """Call RFC_READ_TABLE and return parsed rows as list of dicts."""
        kwargs: Dict[str, Any] = dict(
            QUERY_TABLE=table,
            DELIMITER="|",
            FIELDS=[{"FIELDNAME": f} for f in fields],
            OPTIONS=options or [],
        )
        if rowcount:
            kwargs["ROWCOUNT"] = rowcount
        result = self.conn.call("RFC_READ_TABLE", **kwargs)

        n = len(fields)
        parsed: List[Dict[str, str]] = []
        for entry in result.get("DATA", []):
            vals = entry["WA"].split("|", n - 1)      # last field may contain '|'
            vals += [""] * (n - len(vals))
            parsed.append({f: v.strip() for f, v in zip(fields, vals)})
        return parsed

    def _avail(self, table: str, desired: List[str]) -> List[str]:
        """Return the subset of ``desired`` columns that exist in ``table`` (cached)."""
        if table not in self._avail_cache:
            try:
                rows = self._rfc_read(
                    "DD03L", ["FIELDNAME"],
                    _where([f"TABNAME = '{table}'", "AS4LOCAL = 'A'"]),
                )
                self._avail_cache[table] = {r["FIELDNAME"] for r in rows} or None
            except Exception:  # noqa: BLE001
                self._avail_cache[table] = None
            avail = self._avail_cache[table]
            if avail is not None:
                missing = [f for f in desired if f not in avail]
                if missing:
                    self._log.info("%s: fields not in this release: %s", table, missing)
        avail = self._avail_cache[table]
        return list(desired) if avail is None else [f for f in desired if f in avail]

    def _read(
        self,
        table: str,
        desired: List[str],
        options: Optional[List[Dict[str, str]]] = None,
        rowcount: int = 0,
    ) -> List[Dict[str, str]]:
        """Verified read; every desired column is present in each row ('' if absent)."""
        fields = self._avail(table, desired)
        if not fields:
            raise RuntimeError(f"none of the requested fields exist in {table}")
        rows = self._rfc_read(table, fields, options, rowcount)
        blank = {f: "" for f in desired}
        return [{**blank, **r} for r in rows]

    def _read_in(
        self,
        table: str,
        desired: List[str],
        key_field: str,
        values: List[str],
        extra: str = "",
        chunk: Optional[int] = None,
    ) -> List[Dict[str, str]]:
        """Batched ``key_field IN (...)`` read (one RFC call per chunk)."""
        vals = sorted({v.strip() for v in values if v and v.strip()})
        step = chunk or self.BATCH_CHUNK_SIZE
        rows: List[Dict[str, str]] = []
        for i in range(0, len(vals), step):
            options = _build_in_options(key_field, vals[i:i + step], extra)
            rows.extend(self._read(table, desired, options))
        return rows

    def _texts(
        self,
        table: str,
        key_field: str,
        keys: List[str],
        lang_field: str,
        text_field: str,
        extra: str = "",
    ) -> Dict[str, str]:
        """Fetch {key: text} with language fallback (e.g. DD02T, TFTIT, TOBJT)."""
        result: Dict[str, str] = {}
        for lang in self._lang_candidates:
            missing = [k for k in keys if k not in result]
            if not missing:
                break
            flt = f"{lang_field} = '{lang}'" + (f" AND {extra}" if extra else "")
            rows = self._read_in(table, [key_field, lang_field, text_field],
                                 key_field, missing, flt)
            for r in rows:
                result.setdefault(r[key_field], r[text_field])
        return result

    # ── Public entry point ────────────────────────────────────

    def backtrack(self, tcode: str) -> Optional[Dict[str, Any]]:
        """
        Backtrack one T-code.

        Returns {"header": {...}, "deps": [...]} or None if the T-code
        does not exist in TSTC.
        """
        self._opts.current_tcode = tcode
        self._warnings = []
        opts = self._opts
        dc = DepCollector()

        self._log.info("━" * 60)
        self._log.info("Backtracking T-code %s", tcode)
        self._log.info("━" * 60)

        # ── Step 1: TSTC / TSTCT / TSTCP ─────────────────────
        tstc = self._read("TSTC", TSTC_FIELDS, _where([f"TCODE = '{tcode}'"]))
        if not tstc:
            self._log.warning("[%s] not found in TSTC — skipping.", tcode)
            return None
        t = tstc[0]

        desc = self._safe("TSTCT", lambda: self._texts(
            "TSTCT", "TCODE", [tcode], "SPRSL", "TTEXT"), {}) or {}

        tstcp = self._safe("TSTCP", lambda: self._read(
            "TSTCP", TSTCP_FIELDS, _where([f"TCODE = '{tcode}'"])), []) or []
        param_raw = tstcp[0]["PARAM"] if tstcp else ""
        parsed = parse_tstcp_param(param_raw)
        called = parsed["called_tcode"]
        pairs: Dict[str, str] = parsed["pairs"]

        program = t["PGMNA"]
        effective = program
        if called and called != tcode:
            dc.add("CALLED_TCODE", called, "TSTCP")
            if not effective:
                eff_rows = self._safe("TSTC(called)", lambda: self._read(
                    "TSTC", TSTC_FIELDS, _where([f"TCODE = '{called}'"])), []) or []
                if eff_rows:
                    effective = eff_rows[0]["PGMNA"]
        for key in PARAM_REPORT_KEYS:
            if pairs.get(key):
                effective = pairs[key]
                break

        param_object = next((pairs[k] for k in PARAM_OBJECT_KEYS if pairs.get(k)), None)

        # table / view / program candidates: name -> {"sources": set, "access": set}
        cands: Dict[str, Dict[str, Set[str]]] = {}

        def add_cand(name: str, source: str, access: Optional[str] = None) -> None:
            c = cands.setdefault(name.upper(), {"sources": set(), "access": set()})
            c["sources"].add(source)
            if access:
                c["access"].add(access)

        for key in PARAM_OBJECT_KEYS:
            if pairs.get(key):
                add_cand(pairs[key], "TSTCP")

        h: Dict[str, Any] = {
            "tcode": tcode,
            "tcode_desc": desc.get(tcode),
            "program_name": _safe_str(program),
            "effective_program": _safe_str(effective),
            "screen_no": _safe_str(t["DYPNO"]),
            "menu_flag": _safe_str(t["MENUE"]),
            "cinfo_raw": _safe_str(t["CINFO"]),
            "tstcp_param": _safe_str(param_raw),
            "called_tcode": called if called and called != tcode else None,
            "param_object": param_object,
        }
        self._log.info("[%s] program=%s effective=%s screen=%s called=%s",
                       tcode, program or "-", effective or "-", t["DYPNO"] or "-",
                       h["called_tcode"] or "-")

        # ── Step 2: package + components ─────────────────────
        self._step_package(tcode, effective, h)

        # ── Step 3: program attributes ───────────────────────
        if effective:
            trdir = self._safe("TRDIR", lambda: self._read(
                "TRDIR", TRDIR_FIELDS, _where([f"NAME = '{effective}'"])), []) or []
            if trdir:
                r = trdir[0]
                h.update({
                    "program_type": _safe_str(r["SUBC"]),
                    "program_appl": _safe_str(r["APPL"]),
                    "program_created_by": _safe_str(r["CNAM"]),
                    "program_created_on": _sap_date(r["CDAT"]),
                    "program_changed_by": _safe_str(r["UNAM"]),
                    "program_changed_on": _sap_date(r["UDAT"]),
                })
            else:
                self._warn(f"TRDIR: program {effective} not found")
            if effective.upper().startswith("SAPL"):
                h["function_group"] = effective[4:]
            dc.add("PROGRAM", effective, "TSTC", cls=h.get("program_type"))

        # ── Step 4: include tree ─────────────────────────────
        includes: List[str] = []
        if effective:
            includes = self._safe("D010INC", lambda: self._includes(effective), []) or []
            for inc in includes:
                dc.add("INCLUDE", inc, "D010INC")
            self._log.info("[%s] %d include(s) found.", tcode, len(includes))

        # ── Step 5: tables from D010TAB ──────────────────────
        if effective:
            masters = [effective]
            rows = self._safe("D010TAB", lambda: self._read_in(
                "D010TAB", D010TAB_FIELDS, "MASTER", masters), []) or []
            if not rows and includes:
                rows = self._safe("D010TAB(includes)", lambda: self._read_in(
                    "D010TAB", D010TAB_FIELDS, "MASTER", includes,
                    chunk=self.INCLUDE_CHUNK_SIZE), []) or []
            for r in rows:
                add_cand(r["TABNAME"], "D010TAB")
            self._log.info("[%s] D010TAB: %d candidate object(s).", tcode, len(rows))

        # ── Step 6: source scan of custom code ───────────────
        fm_sources: Dict[str, Set[str]] = {}
        if opts.scan_source and effective:
            self._step_source_scan(effective, includes, dc, add_cand, fm_sources)

        # ── Step 7: function modules ─────────────────────────
        if effective:
            self._step_function_modules(effective, includes, dc, add_cand, fm_sources)

        # ── Step 8: classify DDIC candidates ─────────────────
        self._step_classify(cands, dc)

        # ── Step 9: keys + relations ─────────────────────────
        table_names = dc.names("TABLE")
        if opts.include_keys and table_names:
            self._step_keys(table_names, dc)
        if opts.include_relations and table_names:
            self._step_relations(table_names, dc)

        # ── Step 10: authorizations + roles ──────────────────
        self._step_authorizations(tcode, dc)
        if opts.include_roles:
            self._step_roles(tcode, dc)

        # ── Finalise header ──────────────────────────────────
        h.update({
            "include_count": len(dc.names("INCLUDE")),
            "table_count": len(table_names),
            "view_count": len(dc.names("VIEW")),
            "function_count": len(dc.names("FUNCTION")),
            "auth_object_count": len(dc.names("AUTH_OBJECT")),
            "role_count": len(dc.names("ROLE")),
            "extract_warnings": "; ".join(self._warnings)[:4000] or None,
        })
        h["metadata_hash"] = compute_header_hash(h)

        self._log.info(
            "[%s] done — %d table(s), %d view(s), %d function(s), %d include(s), "
            "%d auth object(s), %d role(s), %d warning(s).",
            tcode, h["table_count"], h["view_count"], h["function_count"],
            h["include_count"], h["auth_object_count"], h["role_count"],
            len(self._warnings),
        )
        return {"header": h, "deps": dc.as_list()}

    # ── Step implementations ──────────────────────────────────

    def _step_package(self, tcode: str, program: str, h: Dict[str, Any]) -> None:
        tadir = self._safe("TADIR(TRAN)", lambda: self._read(
            "TADIR", TADIR_FIELDS,
            _where(["PGMID = 'R3TR'", "OBJECT = 'TRAN'", f"OBJ_NAME = '{tcode}'"])), []) or []
        packages: List[str] = []
        if tadir:
            h["tcode_package"] = _safe_str(tadir[0]["DEVCLASS"])
            h["tcode_author"] = _safe_str(tadir[0]["AUTHOR"])
            packages.append(tadir[0]["DEVCLASS"])
        if program:
            prog_tadir = self._safe("TADIR(PROG)", lambda: self._read(
                "TADIR", TADIR_FIELDS,
                _where(["PGMID = 'R3TR'", "OBJECT = 'PROG'", f"OBJ_NAME = '{program}'"])), []) or []
            if prog_tadir:
                h["program_package"] = _safe_str(prog_tadir[0]["DEVCLASS"])

        pkg = h.get("tcode_package")
        if not pkg:
            return
        tdevc = self._safe("TDEVC", lambda: self._read(
            "TDEVC", TDEVC_FIELDS, _where([f"DEVCLASS = '{pkg}'"])), []) or []
        if tdevc:
            h["parent_package"] = _safe_str(tdevc[0]["PARENTCL"])
            h["software_component"] = _safe_str(tdevc[0]["DLVUNIT"])
            h["app_component"] = _safe_str(tdevc[0]["COMPONENT"])
        pkg_txt = self._safe("TDEVCT", lambda: self._texts(
            "TDEVCT", "DEVCLASS", [pkg], "SPRAS", "CTEXT"), {}) or {}
        h["package_desc"] = pkg_txt.get(pkg)

        comp = h.get("app_component")
        if comp:
            comp_txt = self._safe("DF14T", lambda: self._texts(
                "DF14T", "FCTR_ID", [comp], "LANGU", "NAME"), {}) or {}
            h["app_component_desc"] = comp_txt.get(comp)

    def _includes(self, program: str) -> List[str]:
        """Breadth-first walk of D010INC up to ``max_include_depth`` levels."""
        seen: Set[str] = {program}
        found: List[str] = []
        frontier = [program]
        for depth in range(self._opts.max_include_depth):
            if not frontier:
                break
            rows = self._read_in("D010INC", D010INC_FIELDS, "MASTER", frontier,
                                 chunk=self.INCLUDE_CHUNK_SIZE)
            frontier = []
            for r in rows:
                inc = r["INCLUDE"]
                if inc and inc not in seen:
                    seen.add(inc)
                    found.append(inc)
                    frontier.append(inc)
            self._log.debug("D010INC depth %d -> %d new include(s)", depth + 1, len(frontier))
        return sorted(found)

    def _step_source_scan(
        self,
        program: str,
        includes: List[str],
        dc: DepCollector,
        add_cand: Callable[..., None],
        fm_sources: Dict[str, Set[str]],
    ) -> None:
        """Scan custom program / includes via RPY_PROGRAM_READ (needs S_DEVELOP display)."""
        opts = self._opts
        rx = re.compile(opts.scan_include_regex, re.I)
        targets: List[str] = []
        if is_custom(program) or rx.search(program):
            targets.append(program)
        targets += [i for i in includes if rx.search(i)]
        targets += [i for i in opts.scan_includes if i not in targets]
        targets = targets[: opts.max_source_includes]
        if not targets:
            self._log.info("Source scan: no custom program/include to scan.")
            return

        self._log.info("Source scan: %d object(s): %s", len(targets), targets)
        for name in targets:
            try:
                res = self.conn.call(
                    "RPY_PROGRAM_READ",
                    PROGRAM_NAME=name,
                    WITH_INCLUDELIST="",
                    ONLY_SOURCE="X",
                    WITH_LOWERCASE="X",
                )
            except (ABAPApplicationError, ABAPRuntimeError, CommunicationError) as exc:
                self._warn(f"RPY_PROGRAM_READ {name}: {exc}")
                if "PERMISSION" in str(exc).upper():
                    self._warn("No source-read authorization (S_DEVELOP) — source scan disabled.")
                    return
                continue
            lines = res.get("SOURCE_EXTENDED") or res.get("SOURCE") or []
            source = "\n".join(l.get("LINE", "") for l in lines)
            self._dump_source(name, source)
            hits = scan_abap_source(source)
            tag = f"SCAN:{name}"
            for tab in hits["reads"]:
                add_cand(tab, tag, "READ")
            for tab in hits["writes"]:
                add_cand(tab, tag, "WRITE")
            for fm in hits["functions"]:
                fm_sources.setdefault(fm, set()).add(tag)
            for tc in hits["tcodes"]:
                dc.add("CALLED_TCODE", tc, tag)
            for sp in hits["submits"]:
                dc.add("SUBMITTED_PROGRAM", sp, tag)
            self._log.debug("%s: reads=%d writes=%d fm=%d tcode=%d submit=%d", name,
                            len(hits["reads"]), len(hits["writes"]), len(hits["functions"]),
                            len(hits["tcodes"]), len(hits["submits"]))

    def _dump_source(self, name: str, source: str) -> None:
        """Write the ABAP source of a scanned program / include to <source_dir>/<TCODE>/<NAME>.abap."""
        if not self._opts.source_dir or not source:
            return
        folder = os.path.join(self._opts.source_dir, re.sub(r"[^A-Z0-9_]", "_", self._opts.current_tcode or "TCODE"))
        try:
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, re.sub(r"[^A-Za-z0-9_]", "_", name) + ".abap")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(source)
            self._log.info("Source saved: %s (%d lines)", path, source.count("\n") + 1)
        except OSError as exc:
            self._warn(f"Could not save the source of {name}: {exc}")

    def _step_function_modules(
        self,
        program: str,
        includes: List[str],
        dc: DepCollector,
        add_cand: Callable[..., None],
        fm_sources: Dict[str, Set[str]],
    ) -> None:
        opts = self._opts
        cross = self._safe("CROSS", lambda: self._read_in(
            "CROSS", CROSS_FIELDS, "INCLUDE", [program] + includes,
            "TYPE = 'F'", chunk=self.INCLUDE_CHUNK_SIZE), []) or []
        for r in cross:
            if r["NAME"]:
                fm_sources.setdefault(r["NAME"].upper(), set()).add("CROSS")
        names = sorted(fm_sources)[: opts.max_fm_details]
        if len(fm_sources) > opts.max_fm_details:
            self._warn(f"Function modules capped at {opts.max_fm_details} of {len(fm_sources)}")
        if not names:
            return
        self._log.info("Function modules referenced: %d", len(names))

        tfdir = {r["FUNCNAME"]: r for r in (self._safe("TFDIR", lambda: self._read_in(
            "TFDIR", TFDIR_FIELDS, "FUNCNAME", names), []) or [])}
        texts = self._safe("TFTIT", lambda: self._texts(
            "TFTIT", "FUNCNAME", list(tfdir), "SPRAS", "STEXT"), {}) or {}
        areas = {r["FUNCNAME"]: r["AREA"] for r in (self._safe("ENLFDIR", lambda: self._read_in(
            "ENLFDIR", ENLFDIR_FIELDS, "FUNCNAME", list(tfdir)), []) or [])}

        dive: Dict[str, str] = {}      # group main program -> function group
        for fm in names:
            row = tfdir.get(fm)
            remote = bool(row and row["FMODE"] == "R")
            extra = {
                "function_group": areas.get(fm),
                "main_program": row["PNAME"] if row else None,
                "fmode": row["FMODE"] if row else None,
                "rfc_enabled": remote,
            }
            for src in sorted(fm_sources[fm]):
                dc.add("FUNCTION", fm, src,
                       cls="RFC" if remote else ("LOCAL" if row else "UNRESOLVED"),
                       desc=texts.get(fm), extra=extra)
            if row and (remote or is_custom(fm)) and row["PNAME"]:
                dive[row["PNAME"]] = areas.get(fm) or row["PNAME"]

        if dive:
            masters = sorted(dive)[: opts.max_fm_groups]
            self._log.info("Reading tables of %d custom / RFC function group(s).", len(masters))
            rows = self._safe("D010TAB(FM groups)", lambda: self._read_in(
                "D010TAB", D010TAB_FIELDS, "MASTER", masters,
                chunk=self.INCLUDE_CHUNK_SIZE), []) or []
            for r in rows:
                add_cand(r["TABNAME"], f"FG:{dive.get(r['MASTER'], r['MASTER'])}")

    def _step_classify(
        self,
        cands: Dict[str, Dict[str, Set[str]]],
        dc: DepCollector,
    ) -> None:
        """Validate candidates against DD02L; keep tables / views (and optionally structures)."""
        if not cands:
            return
        names = [n for n in cands if 2 <= len(n) <= 30]
        rows = self._safe("DD02L", lambda: self._read_in(
            "DD02L", DD02L_FIELDS, "TABNAME", names, "AS4LOCAL = 'A'"), []) or []
        classes = {r["TABNAME"]: r["TABCLASS"] for r in rows}
        texts = self._safe("DD02T", lambda: self._texts(
            "DD02T", "TABNAME", list(classes), "DDLANGUAGE", "DDTEXT"), {}) or {}

        dropped = 0
        for name, c in cands.items():
            cls = classes.get(name)
            if cls is None:
                dropped += 1
                continue
            if cls in TABLE_CLASSES:
                dep_type = "TABLE"
            elif cls in VIEW_CLASSES:
                dep_type = "VIEW"
            elif cls in STRUCT_CLASSES and self._opts.keep_structures:
                dep_type = "STRUCTURE"
            else:
                continue
            extra = {"access": ",".join(sorted(c["access"]))} if c["access"] else None
            for src in sorted(c["sources"]):
                dc.add(dep_type, name, src, cls=cls, desc=texts.get(name), extra=extra)
        self._log.info("Classification: %d candidate(s) -> %d table(s), %d view(s); "
                       "%d not in DD02L (dropped).", len(cands),
                       len(dc.names("TABLE")), len(dc.names("VIEW")), dropped)

    def _step_keys(self, tables: List[str], dc: DepCollector) -> None:
        rows = self._safe("DD03L(keys)", lambda: self._read_in(
            "DD03L", DD03L_KEY_FIELDS, "TABNAME", tables,
            "AS4LOCAL = 'A' AND KEYFLAG = 'X'"), []) or []
        keys: Dict[str, List[Tuple[int, str]]] = {}
        for r in rows:
            if r["FIELDNAME"].startswith("."):
                continue
            try:
                pos = int(r["POSITION"] or 0)
            except ValueError:
                pos = 0
            keys.setdefault(r["TABNAME"], []).append((pos, r["FIELDNAME"]))
        for tab, lst in keys.items():
            dc.add("TABLE", tab, "", extra={"key_fields": [f for _, f in sorted(lst)]})

    def _step_relations(self, tables: List[str], dc: DepCollector) -> None:
        """Foreign-key joins among the discovered tables (DD08L + DD05S)."""
        if len(tables) > self._opts.max_relation_tables:
            self._warn(f"Relations skipped: {len(tables)} tables > "
                       f"{self._opts.max_relation_tables}")
            return
        tabset = set(tables)
        fk = self._safe("DD08L", lambda: self._read_in(
            "DD08L", DD08L_FIELDS, "TABNAME", tables, "AS4LOCAL = 'A'"), []) or []
        fk = [r for r in fk if r["CHECKTABLE"] in tabset]
        if not fk:
            return
        maps = self._safe("DD05S", lambda: self._read_in(
            "DD05S", DD05S_FIELDS, "TABNAME", tables, "AS4LOCAL = 'A'"), []) or []
        joins: Dict[Tuple[str, str, str], List[str]] = {}
        for r in maps:
            if r["CHECKTABLE"] not in tabset or r["FORKEY"] in ("", "MANDT"):
                continue
            k = (r["TABNAME"], r["FIELDNAME"], r["CHECKTABLE"])
            joins.setdefault(k, []).append(
                f"{r['FORTABLE'] or r['TABNAME']}.{r['FORKEY']} = {r['CHECKTABLE']}.{r['CHECKFIELD']}")
        for r in fk:
            k = (r["TABNAME"], r["FIELDNAME"], r["CHECKTABLE"])
            dc.add("RELATION", f"{k[0]}.{k[1]}->{k[2]}", "DD08L/DD05S",
                   cls=r["FRKART"] or None,
                   extra={"cardinality": f"{r['CARDLEFT']}:{r['CARD']}",
                          "join_conditions": joins.get(k, [])})

    def _step_authorizations(self, tcode: str, dc: DepCollector) -> None:
        # Authorizations checked at transaction start (SE93 'authorization object')
        tstca = self._safe("TSTCA", lambda: self._read(
            "TSTCA", TSTCA_FIELDS, _where([f"TCODE = '{tcode}'"])), []) or []
        for r in tstca:
            dc.add("AUTH_START_CHECK", f"{r['OBJCT']}.{r['FIELD']}", "TSTCA",
                   extra={"value": r["VALUE"]})

        # SU24 proposals: customer version first, SAP default as fallback
        for suffix in ("_C", ""):
            ob = self._safe(f"USOBX{suffix}", lambda s=suffix: self._read(
                f"USOBX{s}", USOBX_FIELDS,
                _where([f"NAME = '{tcode}'", "TYPE = 'TR'"])), []) or []
            if ob:
                break
        if not ob:
            return
        objs = sorted({r["OBJECT"] for r in ob})
        otxt = self._safe("TOBJT", lambda: self._texts(
            "TOBJT", "OBJECT", objs, "LANGU", "TTEXT"), {}) or {}
        vals = self._safe(f"USOBT{suffix}", lambda: self._read(
            f"USOBT{suffix}", USOBT_FIELDS,
            _where([f"NAME = '{tcode}'", "TYPE = 'TR'"])), []) or []
        by_obj: Dict[str, List[Dict[str, str]]] = {}
        for v in vals:
            by_obj.setdefault(v["OBJECT"], []).append(
                {"field": v["FIELD"], "low": v["LOW"], "high": v["HIGH"]})
        for r in ob:
            dc.add("AUTH_OBJECT", r["OBJECT"], f"USOBX{suffix}",
                   desc=otxt.get(r["OBJECT"]),
                   cls=r["OKFLAG"] or None,         # check indicator: Y / N / X
                   extra={"status": r["STATUS"], "modified": r["MODIFIED"],
                          "default_values": by_obj.get(r["OBJECT"], [])})

    def _step_roles(self, tcode: str, dc: DepCollector) -> None:
        cap = self._opts.max_roles
        rows = self._safe("AGR_TCODES", lambda: self._read(
            "AGR_TCODES", AGR_TCODES_FIELDS,
            _where([f"TCODE = '{tcode}'"]), rowcount=cap), []) or []
        if len(rows) >= cap:
            self._warn(f"Roles truncated at {cap}")
        roles = sorted({r["AGR_NAME"] for r in rows if r["AGR_NAME"]})
        if not roles:
            return
        txt = self._safe("AGR_TEXTS", lambda: self._texts(
            "AGR_TEXTS", "AGR_NAME", roles, "SPRAS", "TEXT"), {}) or {}
        for role in roles:
            dc.add("ROLE", role, "AGR_TCODES", desc=txt.get(role))
        self._log.info("Roles containing the T-code: %d", len(roles))

    def close(self) -> None:
        try:
            self.conn.close()
            self._log.info("SAP connection closed.")
        except Exception:  # noqa: BLE001
            pass


# ═══════════════════════════════════════════════════════════════
# ★  POSTGRESQL TCODE REGISTRY
# ═══════════════════════════════════════════════════════════════

class TcodeRegistry:
    """
    Persists header + dependency rows with UPSERT semantics.
    Nothing is deleted; vanished dependencies are marked inactive.
    """

    _HEADER_COLS: List[str] = [
        "tcode", "tcode_desc", "program_name", "effective_program", "screen_no",
        "menu_flag", "cinfo_raw", "tstcp_param", "called_tcode", "param_object",
        "tcode_package", "tcode_author", "program_package", "package_desc",
        "parent_package", "software_component", "app_component", "app_component_desc",
        "program_type", "program_appl", "program_created_by", "program_created_on",
        "program_changed_by", "program_changed_on", "function_group",
        "include_count", "table_count", "view_count", "function_count",
        "auth_object_count", "role_count", "extract_warnings",
        "source_connection_id", "sap_system_type", "sap_language",
        "metadata_sync_ts", "is_active", "metadata_hash",
        "first_discovered_at", "last_updated_at",
    ]
    _HEADER_UPDATE_EXCLUDE = {
        "tcode", "source_connection_id", "sap_language", "first_discovered_at",
    }

    _DEP_COLS: List[str] = [
        "tcode", "dep_type", "dep_name", "dep_class", "dep_desc", "dep_source",
        "extra", "in_metadata_registry",
        "source_connection_id", "sap_system_type", "sap_language",
        "metadata_sync_ts", "is_active", "first_discovered_at", "last_updated_at",
    ]
    _DEP_UPDATE_EXCLUDE = {
        "tcode", "dep_type", "dep_name", "source_connection_id", "sap_language",
        "first_discovered_at",
    }

    def __init__(self, system_type: str, log: logging.Logger) -> None:
        self._system = system_type
        self._log = log
        self.schema = get_postgres_schema(system_type)
        names = REGISTRY_TABLE_MAP.get(system_type)
        if not names:
            raise ValueError(f"Unsupported SAP system type: {system_type!r}")
        self.header_table, self.dep_table = names
        self.fq_header = f'"{self.schema}"."{self.header_table}"'
        self.fq_dep = f'"{self.schema}"."{self.dep_table}"'
        self.fq_metadata = f'"{self.schema}"."{METADATA_TABLE_MAP[system_type]}"'

    # ── DDL ───────────────────────────────────────────────────

    def ensure_registry(self, cursor) -> None:
        cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}";')
        sfx = self._system.lower()
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS {self.fq_header} (
            id                    SERIAL        PRIMARY KEY,
            tcode                 VARCHAR(20)   NOT NULL,
            tcode_desc            VARCHAR(255),
            program_name          VARCHAR(40),
            effective_program     VARCHAR(40),
            screen_no             VARCHAR(4),
            menu_flag             VARCHAR(10),
            cinfo_raw             VARCHAR(10),
            tstcp_param           VARCHAR(255),
            called_tcode          VARCHAR(20),
            param_object          VARCHAR(40),
            tcode_package         VARCHAR(30),
            tcode_author          VARCHAR(12),
            program_package       VARCHAR(30),
            package_desc          VARCHAR(255),
            parent_package        VARCHAR(30),
            software_component    VARCHAR(30),
            app_component         VARCHAR(30),
            app_component_desc    VARCHAR(255),
            program_type          CHAR(1),
            program_appl          VARCHAR(1),
            program_created_by    VARCHAR(12),
            program_created_on    DATE,
            program_changed_by    VARCHAR(12),
            program_changed_on    DATE,
            function_group        VARCHAR(40),
            include_count         INTEGER,
            table_count           INTEGER,
            view_count            INTEGER,
            function_count        INTEGER,
            auth_object_count     INTEGER,
            role_count            INTEGER,
            extract_warnings      TEXT,
            source_connection_id  VARCHAR(50)   NOT NULL,
            sap_system_type       VARCHAR(10)   NOT NULL,
            sap_language          VARCHAR(2)    NOT NULL DEFAULT 'E',
            metadata_sync_ts      TIMESTAMPTZ,
            is_active             BOOLEAN       NOT NULL DEFAULT TRUE,
            metadata_hash         CHAR(64),
            first_discovered_at   TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_updated_at       TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_{sfx}_tcode_hdr
                UNIQUE (source_connection_id, tcode, sap_language)
        );
        CREATE INDEX IF NOT EXISTS idx_{sfx}_tcode_hdr_tcode
            ON {self.fq_header} (tcode);

        CREATE TABLE IF NOT EXISTS {self.fq_dep} (
            id                    SERIAL        PRIMARY KEY,
            tcode                 VARCHAR(20)   NOT NULL,
            dep_type              VARCHAR(30)   NOT NULL,
            dep_name              VARCHAR(120)  NOT NULL,
            dep_class             VARCHAR(20),
            dep_desc              VARCHAR(255),
            dep_source            VARCHAR(255),
            extra                 JSONB,
            in_metadata_registry  BOOLEAN,
            source_connection_id  VARCHAR(50)   NOT NULL,
            sap_system_type       VARCHAR(10)   NOT NULL,
            sap_language          VARCHAR(2)    NOT NULL DEFAULT 'E',
            metadata_sync_ts      TIMESTAMPTZ,
            is_active             BOOLEAN       NOT NULL DEFAULT TRUE,
            first_discovered_at   TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_updated_at       TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_{sfx}_tcode_dep
                UNIQUE (source_connection_id, tcode, dep_type, dep_name, sap_language)
        );
        CREATE INDEX IF NOT EXISTS idx_{sfx}_tcode_dep_tcode
            ON {self.fq_dep} (tcode, dep_type);
        CREATE INDEX IF NOT EXISTS idx_{sfx}_tcode_dep_name
            ON {self.fq_dep} (dep_type, dep_name);
        """)
        self._log.info("Registry tables %s / %s ensured.", self.fq_header, self.fq_dep)

    # ── Cross-reference with sap_ecc_metadata ─────────────────

    def known_tables(self, cursor, source_id: str) -> Optional[Set[str]]:
        """Tables already present in the field-level metadata registry (or None)."""
        try:
            cursor.execute(
                f"SELECT DISTINCT sap_table_name FROM {self.fq_metadata}"
                f" WHERE source_connection_id = %s AND is_active = TRUE",
                (source_id,),
            )
            return {r[0] for r in cursor.fetchall()}
        except Exception as exc:  # noqa: BLE001
            self._log.warning("Cannot read %s (%s) — in_metadata_registry left NULL.",
                              self.fq_metadata, exc)
            cursor.connection.rollback()
            self.ensure_registry(cursor)          # rollback discards DDL; recreate
            return None

    # ── Sync ──────────────────────────────────────────────────

    def sync(
        self,
        cursor,
        results: List[Dict[str, Any]],
        source_id: str,
        language: str,
        sync_ts: datetime,
        known: Optional[Set[str]],
    ) -> None:
        from psycopg2 import extras

        hdr_rows, dep_rows = [], []
        for res in results:
            h = res["header"]
            hdr_rows.append(tuple(self._header_value(h, c, source_id, language, sync_ts)
                                  for c in self._HEADER_COLS))
            for d in res["deps"]:
                in_reg = None
                if known is not None and d["dep_type"] == "TABLE":
                    in_reg = d["dep_name"] in known
                dep_rows.append((
                    h["tcode"], d["dep_type"], d["dep_name"], d["dep_class"],
                    d["dep_desc"], d["dep_source"],
                    extras.Json(d["extra"] or {}), in_reg,
                    source_id, self._system, language, sync_ts, True, sync_ts, sync_ts,
                ))

        self._upsert(cursor, self.fq_header, self._HEADER_COLS, hdr_rows,
                     ["source_connection_id", "tcode", "sap_language"],
                     self._HEADER_UPDATE_EXCLUDE)
        self._upsert(cursor, self.fq_dep, self._DEP_COLS, dep_rows,
                     ["source_connection_id", "tcode", "dep_type", "dep_name", "sap_language"],
                     self._DEP_UPDATE_EXCLUDE)

        tcodes = [r["header"]["tcode"] for r in results]
        cursor.execute(
            f"""
            UPDATE {self.fq_dep}
            SET    is_active = FALSE, last_updated_at = %s
            WHERE  source_connection_id = %s AND sap_language = %s
              AND  tcode = ANY(%s) AND is_active = TRUE
              AND  (metadata_sync_ts IS NULL OR metadata_sync_ts < %s)
            """,
            (sync_ts, source_id, language, tcodes, sync_ts),
        )
        self._log.info("Sync summary — headers: %d | dependencies: %d | deactivated: %d",
                       len(hdr_rows), len(dep_rows), cursor.rowcount)

    def _header_value(self, h, col, source_id, language, sync_ts):
        special = {
            "source_connection_id": source_id, "sap_system_type": self._system,
            "sap_language": language, "metadata_sync_ts": sync_ts, "is_active": True,
            "first_discovered_at": sync_ts, "last_updated_at": sync_ts,
        }
        return special[col] if col in special else h.get(col)

    def _upsert(self, cursor, fq_table, cols, rows, conflict_cols, exclude) -> None:
        if not rows:
            return
        from psycopg2 import extras
        update_set = ",\n    ".join(
            f"{c} = EXCLUDED.{c}" for c in cols
            if c not in exclude and c != "id")
        sql = f"""
            INSERT INTO {fq_table} ({", ".join(cols)})
            VALUES %s
            ON CONFLICT ({", ".join(conflict_cols)})
            DO UPDATE SET
                {update_set}
        """
        extras.execute_values(cursor, sql, rows, page_size=500)


# ═══════════════════════════════════════════════════════════════
# CSV EXPORT
# ═══════════════════════════════════════════════════════════════

def export_csv(results: List[Dict[str, Any]], out_dir: str, log: logging.Logger) -> None:
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    hdr_path = os.path.join(out_dir, f"tcode_header_{stamp}.csv")
    dep_path = os.path.join(out_dir, f"tcode_dependencies_{stamp}.csv")

    hdr_cols = [c for c in TcodeRegistry._HEADER_COLS[:TcodeRegistry._HEADER_COLS.index(
        "source_connection_id")]]
    with open(hdr_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=hdr_cols, extrasaction="ignore")
        w.writeheader()
        for r in results:
            w.writerow(r["header"])

    dep_cols = ["tcode", "dep_type", "dep_name", "dep_class", "dep_desc",
                "dep_source", "extra"]
    with open(dep_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=dep_cols)
        w.writeheader()
        for r in results:
            for d in r["deps"]:
                w.writerow({
                    "tcode": r["header"]["tcode"], "dep_type": d["dep_type"],
                    "dep_name": d["dep_name"], "dep_class": d["dep_class"],
                    "dep_desc": d["dep_desc"], "dep_source": d["dep_source"],
                    "extra": json.dumps(d["extra"], ensure_ascii=False, default=str),
                })
    log.info("CSV written: %s", hdr_path)
    log.info("CSV written: %s", dep_path)


# ═══════════════════════════════════════════════════════════════
# ▶️  MAIN
# ═══════════════════════════════════════════════════════════════

def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Backtrack SAP T-codes to programs, tables, FMs and authorizations.")
    p.add_argument("tcodes", nargs="*", help="T-codes (or set SAP_TCODES=VA01,VA05)")
    p.add_argument("--no-db", action="store_true", help="skip PostgreSQL; write CSV only")
    p.add_argument("--csv-dir", default=None, help="also write CSV files to this folder")
    p.add_argument("--no-source-scan", action="store_true", help="skip RPY_PROGRAM_READ scan")
    p.add_argument("--scan-include", action="append", default=[], metavar="NAME",
                   help="extra include to source-scan (e.g. MV45AFZZ); repeatable")
    p.add_argument("--no-roles", action="store_true", help="skip AGR_TCODES role lookup")
    p.add_argument("--no-relations", action="store_true", help="skip FK relation lookup")
    p.add_argument("--no-keys", action="store_true", help="skip key-field lookup")
    p.add_argument("--keep-structures", action="store_true",
                   help="keep DDIC structures (INTTAB/APPEND) as dependencies")
    p.add_argument("--max-include-depth", type=int, default=None)
    p.add_argument("--source-dir", default=None, help="folder for the scanned ABAP source (.abap files)")
    p.add_argument("--no-source-dump", action="store_true", help="scan the source but do not save it")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = _parse_args(argv)
    log = _build_logger()
    system = SAP_SYSTEM

    raw = args.tcodes or [t for t in os.getenv("SAP_TCODES", "").split(",")]
    tcodes = list(dict.fromkeys(t.strip().upper() for t in raw if t.strip()))
    bad = [t for t in tcodes if not _TCODE_RE.match(t)]

    log.info("═" * 60)
    log.info("SAP T-Code Backtracking v1.0.0")
    log.info("═" * 60)
    log.info("SAP System    : %s", system)
    log.info("SAP Language  : %s", SAP_LANGUAGE)
    log.info("Connection ID : %s", SOURCE_CONNECTION_ID)
    log.info("T-codes       : %s", tcodes)

    if bad:
        log.critical("Invalid T-code(s): %s (allowed: A-Z 0-9 _ /, max 20 chars)", bad)
        sys.exit(1)
    if not tcodes:
        log.warning("No T-codes supplied — nothing to do.")
        sys.exit(0)
    if system not in REGISTRY_TABLE_MAP:
        log.critical("Unsupported SAP_SYSTEM '%s'. Expected: %s", system, list(REGISTRY_TABLE_MAP))
        sys.exit(1)

    opts = Options()
    opts.scan_source = opts.scan_source and not args.no_source_scan
    opts.scan_includes = [s.upper() for s in args.scan_include]
    opts.include_roles = opts.include_roles and not args.no_roles
    opts.include_relations = not args.no_relations
    opts.include_keys = not args.no_keys
    opts.keep_structures = args.keep_structures
    if args.source_dir:
        opts.source_dir = args.source_dir
    if args.no_source_dump:
        opts.source_dir = ""
    if args.max_include_depth is not None:
        opts.max_include_depth = args.max_include_depth

    extractor = None
    pg_conn = None
    cursor = None

    try:
        # ── Extract ──────────────────────────────────────────
        extractor = TcodeBacktracker(system, SAP_LANGUAGE, log, opts)
        results: List[Dict[str, Any]] = []
        for tc in tcodes:
            try:
                res = extractor.backtrack(tc)
                if res:
                    results.append(res)
            except Exception:
                log.exception("[%s] backtracking FAILED — continuing with next T-code.", tc)

        log.info("Backtracked %d of %d T-code(s).", len(results), len(tcodes))
        if not results:
            log.warning("Nothing extracted — nothing to persist.")
            sys.exit(0)

        # ── Persist ──────────────────────────────────────────
        if not args.no_db:
            sync_ts = datetime.now(timezone.utc)
            registry = TcodeRegistry(system, log)
            log.info("Connecting to PostgreSQL …")
            pg_conn = get_postgres_connection()
            cursor = pg_conn.cursor()

            registry.ensure_registry(cursor)
            known = registry.known_tables(cursor, SOURCE_CONNECTION_ID)
            registry.sync(cursor, results, SOURCE_CONNECTION_ID, SAP_LANGUAGE, sync_ts, known)
            pg_conn.commit()
            log.info("PostgreSQL commit successful.")

            if known is not None:
                missing = sorted({d["dep_name"] for r in results for d in r["deps"]
                                  if d["dep_type"] == "TABLE" and d["dep_name"] not in known})
                if missing:
                    log.info("Tables NOT yet in %s — add to SAP_TABLES:", registry.fq_metadata)
                    log.info("  %s", ", ".join(missing))

        csv_dir = args.csv_dir or ("output" if args.no_db else None)
        if csv_dir:
            export_csv(results, csv_dir, log)

        log.info("═" * 60)
        log.info("T-code backtracking COMPLETE.")
        log.info("═" * 60)

    except SystemExit:
        raise
    except Exception:
        log.exception("Fatal error in T-code backtracking pipeline.")
        if pg_conn:
            pg_conn.rollback()
        sys.exit(1)

    finally:
        if extractor:
            extractor.close()
        if pg_conn:
            for closer in (cursor, pg_conn):
                try:
                    closer.close()
                except Exception:  # noqa: BLE001
                    pass
            log.info("PostgreSQL connection closed.")


if __name__ == "__main__":
    main()
