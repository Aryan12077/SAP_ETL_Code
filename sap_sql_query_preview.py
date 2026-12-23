"""
PICFARE - SAP SQL query preview (data preview before the pipeline runs)
=======================================================================

Shows what a transformation query will return BEFORE the pipeline loads anything, the way
Azure Data Factory's "data preview" works on a debug sample:

  1. reads the query (a PICFARE query file, or a portal template with {{TABLE}} placeholders);
  2. finds the SAP tables, the columns the query uses and how the tables are joined;
  3. checks everything it can before touching SAP (statement type, parameters, columns that do not
     exist in SAP, fields RFC cannot read, staging tables / columns the real run still needs);
  4. reads a SMALL sample from SAP - the starting table with ROWCOUNT, every joined table only for
     the key values found in its parent's sample, so the joins in the sample really match;
  5. loads the sample into TEMPORARY tables in PostgreSQL (session-only, never in the staging schema),
     runs your query on them and rolls everything back;
  6. shows the top rows plus checks (empty result, empty columns, capped joins, duplicate column
     names ...) on the console, and optionally in Excel and JSON (JSON is what the portal will use).

SAP is read with the generic extractor's reader (extractor/extractor.py): fixed-width parsing (a "|" in
a text cannot shift columns), BBP_RFC_READ_TABLE with RFC_READ_TABLE fallback, column chunks for wide
tables merged on the key, IN -> OR syntax fallback, readable SAP error codes. Values land exactly as a
pipeline run stores them in staging (all TEXT, leading zeros kept, keys only right-trimmed), so the
query behaves on the preview as it will on the real data.

Usage (from the PICFARE FINAL folder, with the venv active)
-----------------------------------------------------------
    python sap_sql_query_preview.py --system HANA ^
        --sql-file "HANA\\POSTGRES QUERIES\\Postgres Queries Masters\\company_master.sql"

    python sap_sql_query_preview.py --system HANA --sql-file q.sql --company-codes 1000,2000 --rows 20 --excel
    python sap_sql_query_preview.py --system HANA --sql-file q.sql --plan            # checks only, reads no data
    python sap_sql_query_preview.py --system HANA --sql-file q.sql --sap-only        # SAP sample, no PostgreSQL
    python sap_sql_query_preview.py --pipeline pl_1e4f1b14cbd9 --sql-file vendor_master.sql   # portal pipeline
    python sap_sql_query_preview.py --system ECC --table MAKT --fields MATNR SPRAS MAKTX --where "SPRAS = 'E'"
    python sap_sql_query_preview.py ... --json preview.json          # machine-readable result (portal)

Connections: --system uses the PICFARE .env (the same variables as connections.py); --pipeline uses
that pipeline's SAP source and PostgreSQL target from the portal store (passwords from .env / Windows
Credential Manager, never printed or logged).

Exit codes
----------
    0  preview done (see the checks)          5  SAP error (logon, authorisation, table, read)
    1  unexpected error                       6  PostgreSQL error (connection, temporary tables)
    2  wrong command-line arguments           7  the query failed in PostgreSQL
    3  the query is not valid for a preview   8  a safety limit stopped the preview (time, calls, lock)
    4  configuration (.env, password, store)  9  --fail-on-empty and the result has no rows
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

__version__ = "2.0.0"

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

try:
    from extractor import extractor as ex  # the portal's generic extractor: same SAP reader as a real run
except Exception as _imp_exc:  # pragma: no cover - shown to the user
    sys.stderr.write(f"ERROR: cannot import extractor/extractor.py next to this script ({_imp_exc}).\n"
                     "Run the script from the PICFARE FINAL folder, with the PICFARE venv active.\n")
    sys.exit(4)

log = logging.getLogger("picfare.sql_preview")

# ----------------------------------------------------------------------------- limits
LIMITS = {
    "rows": (1, 1000),             # result rows shown
    "sample_rows": (1, 5000),      # rows read from SAP for a starting table
    "max_child_rows": (1, 50000),  # rows read for one joined table
    "timeout": (5, 600),           # seconds per RFC call
    "pg_timeout": (5, 600),        # seconds for the query in PostgreSQL
    "max_seconds": (10, 1800),     # whole preview
    "max_calls": (1, 2000),        # RFC calls in one preview
}
DEFAULTS = {"rows": 10, "sample_rows": 100, "max_child_rows": 2000, "timeout": 60, "pg_timeout": 60,
            "max_seconds": 300, "max_calls": 300}
KEY_BATCH = 100        # parent key values per IN list
KEY_TUPLES = 40        # composite keys per OR group (column chunks of wide tables)
LOCK_STALE_S = 900

EXIT = {"ok": 0, "unexpected": 1, "usage": 2, "query": 3, "config": 4, "sap": 5, "pg": 6, "sql": 7,
        "limit": 8, "empty": 9}

CLIENT_FIELDS = {"MANDT", "CLIENT", "RCLNT"}
LANG_FIELDS = {"SPRAS", "LANGU", "SPRSL", "LANGUAGE", "SPRAS_ISO"}
DEFAULT_PARAMS = {"language": "E"}


# ============================================================================= errors
class PreviewError(Exception):
    def __init__(self, kind: str, code: str, message: str, hint: str = "", table: str = "",
                 line: Optional[int] = None):
        super().__init__(message)
        self.kind, self.code, self.message, self.hint, self.table, self.line = kind, code, message, hint, table, line

    def as_dict(self) -> Dict[str, Any]:
        d = {"kind": self.kind, "code": self.code, "message": self.message}
        if self.hint:
            d["hint"] = self.hint
        if self.table:
            d["table"] = self.table
        if self.line:
            d["line"] = self.line
        return d


def from_extraction_error(exc: Exception, table: str = "") -> PreviewError:
    """extractor errors -> preview errors (keeps SAP's own code and the operator hint)."""
    code = getattr(exc, "key", "") or getattr(exc, "code", "") or type(exc).__name__
    hint = getattr(exc, "hint", "") or ""
    table = table or getattr(exc, "table", "") or ""
    if isinstance(exc, ex.SapLogonError):
        return PreviewError("sap", "LOGON_FAILURE", f"SAP logon failed: {exc}", hint or ex.HINTS["LOGON_FAILURE"])
    if isinstance(exc, ex.SapCommunicationError):
        return PreviewError("sap", "COMMUNICATION_FAILURE", str(exc), hint or ex.HINTS["COMMUNICATION_FAILURE"], table)
    if isinstance(exc, ex.SapError):
        msg = str(exc)
        friendly = {
            "TABLE_NOT_AVAILABLE": f"SAP table {table} does not exist in this system, or the RFC user may not read it.",
            "NOT_AUTHORIZED": f"The RFC user is not authorised to read {table}.",
            "FIELD_NOT_VALID": f"SAP rejected a field of {table}: {msg}",
            "OPTION_NOT_VALID": f"SAP rejected the WHERE condition for {table}: {msg}",
            "DATA_BUFFER_EXCEEDED": f"{table}: the selected fields are too wide for one RFC call, even in chunks.",
            "TABLE_WITHOUT_DATA": f"{table} cannot be read with RFC_READ_TABLE (a structure or a view without data).",
        }.get(code, msg)
        if code in ex.SAP_MEMORY_KEYS:
            friendly = f"SAP ran out of memory reading {table} ({code})."
            hint = hint or "Filter the starting table (--company-codes / --plants / --filter) or lower --sample-rows."
        return PreviewError("sap", code or "SAP_ERROR", friendly, hint or ex.HINTS.get(code, ""), table)
    if isinstance(exc, ex.PgError):
        return PreviewError("pg", code or "PG_ERROR", str(exc), hint, table)
    if isinstance(exc, ex.ConfigError):
        return PreviewError("config", code or "CONFIG", str(exc), hint, table)
    return PreviewError("sap" if table else "unexpected", code or "ERROR", str(exc), hint, table)


# ============================================================================= SQL text helpers
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_/]+)\s*\}\}")
TABLE_NAME = re.compile(r"^[A-Z0-9_/]{1,30}$")
PARAM_NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
IDENT = r"[A-Za-z_][A-Za-z0-9_$]*"
STAGING_REF = re.compile(
    r'(?:(?:"(?P<qs>[^"]+)"|\b(?P<s>[A-Za-z_][A-Za-z0-9_]*))\s*\.\s*)?'
    r'(?:"(?P<qt>stg_sap_[A-Za-z0-9_/]+)"|\b(?P<t>stg_sap_[A-Za-z0-9_]+)\b)', re.I)
FORBIDDEN_START = {"insert", "update", "delete", "merge", "drop", "alter", "create", "truncate", "grant", "revoke",
                   "copy", "call", "do", "vacuum", "analyze", "reindex", "cluster", "lock", "comment", "refresh",
                   "listen", "notify", "set", "reset", "execute", "prepare", "deallocate", "import", "begin",
                   "commit", "rollback", "savepoint", "release", "discard", "security", "load", "show"}
DML_IN_CTE = re.compile(r"\bas\s*(?:not\s+)?(?:materialized\s*)?\(\s*(insert|update|delete|merge)\b", re.I)
SIDE_EFFECTS = re.compile(r"\b(pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_rotate_logfile|lo_import|"
                          r"lo_export|dblink\w*|pg_read_server_files|pg_write_server_files|pg_read_file|"
                          r"pg_read_binary_file|pg_ls_dir|pg_sleep\w*|set_config|pg_advisory\w*|nextval|setval)\s*\(",
                          re.I)
RESERVED_AFTER_TABLE = {"on", "where", "join", "left", "right", "inner", "outer", "full", "cross", "group", "order",
                        "limit", "union", "having", "using", "lateral", "natural", "window", "except", "intersect",
                        "offset", "fetch", "for", "and", "or", "as", "select", "from", "tablesample", "with"}
SQL_WORDS = set("""select distinct on as from where and or not null is in case when then else end coalesce trim
nullif cast integer int text numeric date order by group having limit offset left right inner outer join cross full
union all asc desc lateral true false like ilike between exists any some interval varchar char upper lower substring
position replace round power max min sum count avg row_number over partition with recursive values filter extract
year month day current_date current_timestamp make_date generate_series least greatest boolean bigint smallint double
precision real string_agg array_agg concat length to_char to_date to_number ltrim rtrim btrim lpad rpad split_part
regexp_replace regexp_split_to_table regexp_matches abs floor ceil mod dense_rank rank lag lead first_value last_value
nulls first last using natural window rows range preceding following unbounded current row only fetch next""".split())


def mask_code(sql: str) -> str:
    """Same length as `sql`: comments and the insides of string literals replaced by blanks (newlines
    kept, so positions and line numbers still match the original)."""
    out = list(sql)
    i, n = 0, len(sql)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = sql[i]
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'" and j + 1 < n and sql[j + 1] == "'":
                    j += 2
                    continue
                if sql[j] == "'":
                    break
                j += 1
            blank(i + 1, j)
            i = j + 1
        elif c == '"':
            j = sql.find('"', i + 1)
            i = n if j < 0 else j + 1
        elif c == "$":
            m = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if m:
                tag = m.group(0)
                j = sql.find(tag, i + len(tag))
                j = n if j < 0 else j + len(tag)
                blank(i, j)
                i = j
            else:
                i += 1
        else:
            i += 1
    return "".join(out)


def body_of(sql: str) -> str:
    """The statement without trailing semicolons / trailing comments (PICFARE files end with notes)."""
    s = sql.rstrip()
    while True:
        m = mask_code(s).rstrip()
        if m.endswith(";"):
            s = s[:len(m) - 1].rstrip()
            continue
        if len(m) < len(s):
            s = s[:len(m)].rstrip() if m else ""
            continue
        return s


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, max(0, pos)) + 1


def check_select(body: str) -> List[Dict[str, Any]]:
    """Problems that stop the query from being previewed (same rules as the portal's transformations)."""
    issues: List[Dict[str, Any]] = []
    code = mask_code(body).strip()
    if not code:
        return [{"code": "EMPTY", "message": "The query is empty."}]
    masked = mask_code(body)
    if ";" in masked:
        p = masked.find(";")
        issues.append({"code": "MULTIPLE_STATEMENTS", "line": line_of(body, p),
                       "message": "Only one statement is allowed. Remove the semicolon inside the query."})
    first = re.match(r"\(*\s*([A-Za-z]+)", code)
    word = first.group(1).lower() if first else ""
    if word not in ("select", "with", "values", "table"):
        msg = (f"{word.upper()} statements are not allowed: the preview only runs a SELECT (or WITH ... SELECT)."
               if word in FORBIDDEN_START else
               f"The query must be one SELECT (or WITH ... SELECT); it starts with {word.upper() or '?'}.")
        issues.append({"code": "NOT_A_SELECT", "message": msg})
    m = re.search("[\u2264\u2265\u2260\u2018\u2019\u201c\u201d]", masked)
    if m:
        fix = {"\u2264": "<=", "\u2265": ">=", "\u2260": "<>"}.get(m.group(0), "a plain ' or \"")
        issues.append({"code": "UNICODE_CHARACTER", "line": line_of(body, m.start()),
                       "message": f"The character {m.group(0)} is not SQL; write {fix} instead "
                                  "(it often comes from copying a query out of Word, Outlook or a chat)."})
    m = DML_IN_CTE.search(masked)
    if m:
        issues.append({"code": "DATA_MODIFYING_CTE", "line": line_of(body, m.start()),
                       "message": f"{m.group(1).upper()} inside WITH is not allowed: the preview only reads data."})
    m = SIDE_EFFECTS.search(masked)
    if m:
        issues.append({"code": "FUNCTION_NOT_ALLOWED", "line": line_of(body, m.start()),
                       "message": f"The function {m.group(1)}() is not allowed in a preview."})
    if re.search(r"\bselect\b[^;]*?\binto\s+(?:temp|temporary|unlogged\s+)?(?:table\s+)?[A-Za-z_\"]", masked, re.I | re.S):
        issues.append({"code": "SELECT_INTO", "message": "SELECT ... INTO creates a table; leave INTO out."})
    return issues


def quote_literal(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def pg_column(field_name: str) -> str:
    return ex.pg_column(field_name)


def paren_depths(masked: str) -> List[int]:
    d, out = 0, []
    for ch in masked:
        if ch == "(":
            out.append(d)
            d += 1
        elif ch == ")":
            d = max(0, d - 1)
            out.append(d)
        else:
            out.append(d)
    return out


# ============================================================================= query model
@dataclass
class TableRef:
    sap: str
    start: int
    end: int
    original: str               # text that was in the query (placeholder or staging name)
    schema: str = ""            # staging schema written in the query (staging references only)
    staging: str = ""           # staging table written in the query (staging references only)


@dataclass
class QueryModel:
    source: str
    original: str               # body as written
    text: str                   # body with every SAP table as {{TABLE}} and params rendered
    tables: List[str]           # SAP tables, first-use order
    refs: List[TableRef]
    params: Dict[str, str]
    staging_refs: Dict[str, Tuple[str, str]]   # SAP table -> (schema, table) written in the query
    aliases: Dict[str, List[str]] = field(default_factory=dict)
    mixed_aliases: Set[str] = field(default_factory=set)
    qualified: Dict[str, Set[str]] = field(default_factory=dict)      # table -> lower-case columns (alias.col)
    qualified_pos: Dict[Tuple[str, str], int] = field(default_factory=dict)
    star: Set[str] = field(default_factory=set)
    tokens: Set[str] = field(default_factory=set)                       # every identifier (lower case)
    joins: List[Tuple[str, str, str, str, int]] = field(default_factory=list)   # (T1, c1, T2, c2, pos)
    literals: List[Tuple[str, str, List[str], int]] = field(default_factory=list)  # (T, col, values, pos)
    from_position: Dict[str, Tuple[int, int]] = field(default_factory=dict)  # table -> (depth, pos) of FROM use


BARE_TABLE = re.compile(r"(?<![.\w])(from|join)(\s+)(\"?)([A-Za-z][A-Za-z0-9_/]{1,29})\3(?!\s*[.(])", re.I)
NOT_TABLES = {"lateral", "unnest", "generate_series", "only", "values", "select", "rows", "json_table", "jsonb_to_recordset"}


def parse_query(sql: str, source: str, params_given: Dict[str, str],
                staging_map: Callable[[str], Optional[str]], notes: List[Dict[str, Any]],
                bare_map: Optional[Callable[[str], Optional[str]]] = None) -> QueryModel:
    body = body_of(sql.replace("\r\n", "\n"))
    issues = check_select(body)
    if issues:
        first = issues[0]
        raise PreviewError("query", first["code"], first["message"] +
                           ("" if len(issues) == 1 else f" (+{len(issues) - 1} more problem(s))"),
                           "Fix the query and run the preview again.", line=first.get("line"))

    masked = mask_code(body)
    # 1. staging table names -> {{TABLE}}
    pieces: List[str] = []
    refs_staging: Dict[str, Tuple[str, str]] = {}
    unresolved: List[str] = []
    last = 0
    for m in STAGING_REF.finditer(masked):
        name = m.group("qt") or m.group("t")
        schema = m.group("qs") or m.group("s") or ""
        if schema.lower() in RESERVED_AFTER_TABLE:
            schema = ""
            start = m.start("qt") - 1 if m.group("qt") else m.start("t")
        else:
            start = m.start()
        sap = staging_map(name)
        if not sap:
            unresolved.append(name)
            continue
        pieces.append(body[last:start])
        pieces.append("{{" + sap + "}}")
        last = m.end()
        refs_staging.setdefault(sap, (schema, name))
    pieces.append(body[last:])
    text = "".join(pieces)
    if unresolved:
        raise PreviewError("query", "STAGING_TABLE_UNKNOWN",
                           f"Cannot tell which SAP table these staging tables hold: {', '.join(sorted(set(unresolved)))}.",
                           "Pass --map <staging_table>=<SAP_TABLE> for each, or use {{TABLE}} placeholders.")

    # 1b. plain SAP table names after FROM / JOIN (FROM T001W w) -> {{T001W}}, unless a CTE has that name
    if bare_map is not None:
        tmasked = mask_code(text)
        ctes = {m.group(1).lower() for m in re.finditer(r"(?<![.\w])(" + IDENT + r")\s+as\s*(?:not\s+)?(?:materialized\s*)?\(",
                                                        tmasked, re.I)}
        pieces, last, plain = [], 0, []
        for m in BARE_TABLE.finditer(tmasked):
            name = m.group(4)
            if name.lower() in ctes or name.lower() in NOT_TABLES or name.lower().startswith("stg_sap_"):
                continue
            sap_name = bare_map(name)
            if not sap_name:
                continue
            pieces.append(text[last:m.start(4) - len(m.group(3))])
            pieces.append("{{" + sap_name + "}}")
            last = m.end(4) + len(m.group(3))
            if sap_name not in plain:
                plain.append(sap_name)
        pieces.append(text[last:])
        text = "".join(pieces)
        if plain:
            notes.append({"level": "info", "code": "PLAIN_TABLE_NAMES",
                          "message": f"Read as SAP tables: {', '.join(plain)} (written without a schema). In a "
                                     "transformation step write them as {{" + plain[0] + "}} so the portal finds the "
                                     "staging tables."})

    # 2. parameters  {{language}} -> 'E'
    tmasked = mask_code(text)
    used_params: Dict[str, str] = {}
    missing: List[str] = []
    out, last = [], 0
    for m in PLACEHOLDER.finditer(tmasked):
        name = m.group(1)
        if TABLE_NAME.match(name) and not name.islower():
            continue
        if not PARAM_NAME.match(name):
            raise PreviewError("query", "PLACEHOLDER_INVALID", f"{{{{{name}}}}} is neither an SAP table nor a parameter.",
                               "SAP tables are upper case ({{T001}}); parameters lower case ({{language}}).",
                               line=line_of(text, m.start()))
        if name in params_given:
            val = params_given[name]
        elif name in DEFAULT_PARAMS:
            val = DEFAULT_PARAMS[name]
            notes.append({"level": "info", "code": "PARAM_DEFAULT",
                          "message": f"{{{{{name}}}}} = '{val}' (default; pass --param {name}=... to change it)."})
        else:
            missing.append(name)
            continue
        used_params[name] = val
        out.append(text[last:m.start()])
        out.append(quote_literal(val))
        last = m.end()
    out.append(text[last:])
    if missing:
        raise PreviewError("query", "PARAM_MISSING", f"Give a value for {', '.join('{{' + p + '}}' for p in dict.fromkeys(missing))}.",
                           "Example: --param " + " --param ".join(f"{p}=..." for p in dict.fromkeys(missing)))
    text = "".join(out)

    # 3. SAP table references
    tmasked = mask_code(text)
    refs: List[TableRef] = []
    tables: List[str] = []
    for m in PLACEHOLDER.finditer(tmasked):
        name = m.group(1)
        if not (TABLE_NAME.match(name) and not name.islower()):
            continue
        refs.append(TableRef(name, m.start(), m.end(), m.group(0), *refs_staging.get(name, ("", ""))))
        if name not in tables:
            tables.append(name)
    if not tables:
        raise PreviewError("query", "NO_SAP_TABLE", "The query reads no SAP table.",
                           "Reference SAP tables as {{T001}} or by their staging names "
                           '("sap_stg_hana"."stg_sap_company_master_t001").')

    qm = QueryModel(source, body, text, tables, refs, used_params, refs_staging)
    _analyse(qm)
    return qm


def _analyse(qm: QueryModel) -> None:
    text = qm.text
    masked = mask_code(text)
    depth = paren_depths(masked)
    # aliases:  {{T001}} c   /   {{T001}} AS c
    alias_re = re.compile(r"\{\{\s*([A-Z0-9_/]+)\s*\}\}(\s+(?:AS\s+)?(" + IDENT + r"))?", re.I)
    for m in alias_re.finditer(masked):
        t = m.group(1)
        if t not in qm.tables:
            continue
        before = masked[:m.start()].rstrip()
        kw = re.search(r"(" + IDENT + r"|,)\s*$", before)
        kw_word = (kw.group(1).lower() if kw else "")
        if kw_word in ("from", ","):
            cur = qm.from_position.get(t)
            if cur is None or (depth[m.start()], m.start()) < cur:
                qm.from_position[t] = (depth[m.start()], m.start())
        a = m.group(3)
        if a and a.lower() not in RESERVED_AFTER_TABLE:
            qm.aliases.setdefault(a.lower(), [])
            if t not in qm.aliases[a.lower()]:
                qm.aliases[a.lower()].append(t)
    # aliases also used for non-SAP sources (CTEs, other tables): column checks become warnings there
    for m in re.finditer(r"\b(?:from|join)\s+(?!\{\{)(" + IDENT + r"(?:\s*\.\s*" + IDENT + r")?)\s+(?:as\s+)?(" + IDENT + r")",
                         masked, re.I):
        a = m.group(2).lower()
        if a in qm.aliases and a not in RESERVED_AFTER_TABLE:
            qm.mixed_aliases.add(a)
    # the placeholder itself as qualifier: {{T001}}.bukrs
    for t in qm.tables:
        qm.qualified.setdefault(t, set())
    for m in re.finditer(r"\{\{\s*([A-Z0-9_/]+)\s*\}\}\s*\.\s*\"?(" + IDENT + r"|\*)\"?", masked):
        t, c = m.group(1), m.group(2).lower()
        if c == "*":
            qm.star.add(t)
        else:
            qm.qualified[t].add(c)
            qm.qualified_pos.setdefault((t, c), m.start())
    for alias, ts in qm.aliases.items():
        for m in re.finditer(r"(?<![\w.])" + re.escape(alias) + r"\s*\.\s*(\"[^\"]+\"|" + IDENT + r"|\*)", masked, re.I):
            c = m.group(1).strip('"').lower()
            for t in ts:
                if c == "*":
                    qm.star.add(t)
                else:
                    qm.qualified[t].add(c)
                    qm.qualified_pos.setdefault((t, c), m.start())
    # SELECT * (bare)
    if re.search(r"\bselect\s+(?:distinct\s+)?\*", masked, re.I) or re.search(r",\s*\*\s*(?:,|\bfrom\b)", masked, re.I):
        qm.star.update(qm.tables)
    # every identifier (bare columns of single-table SELECTs, CTE columns ...)
    no_ph = PLACEHOLDER.sub(" ", masked)
    for w in re.findall(r"(?<![\w$])([A-Za-z_][A-Za-z0-9_]*)", no_ph):
        lw = w.lower()
        if lw not in SQL_WORDS:
            qm.tokens.add(lw)
    for w in re.findall(r'"([^"]+)"', no_ph):
        qm.tokens.add(w.lower())

    # join conditions  a.x = b.y   (also wrapped: trim(a.x) = upper(b.y), a.x::text)
    operand = r"(?:[A-Za-z_]\w*\s*\(\s*)*(" + IDENT + r")\s*\.\s*\"?(" + IDENT + r")\"?(?:\s*::\s*\w+)?(?:\s*(?:,[^()=]*)?\))*(?:\s*::\s*\w+)?"
    pair = re.compile(operand + r"\s*=\s*" + operand, re.I)
    for m in pair.finditer(masked):
        a1, c1, a2, c2 = m.group(1).lower(), m.group(2).lower(), m.group(3).lower(), m.group(4).lower()
        t1, t2 = qm.aliases.get(a1, []), qm.aliases.get(a2, [])
        if len(t1) == 1 and len(t2) == 1 and t1[0] != t2[0] and a1 not in qm.mixed_aliases and a2 not in qm.mixed_aliases:
            qm.joins.append((t1[0], c1, t2[0], c2, m.start()))
    # literal filters that can be pushed down to SAP:  a.col = 'X'   a.col IN ('X','Y')
    lit = re.compile(r"(?<![\w.])(" + IDENT + r")\s*\.\s*\"?(" + IDENT + r")\"?\s*(=|\bin\b)\s*(\(\s*'[^()]*\)|'\s*')",
                     re.I)
    for m in lit.finditer(masked):
        a, c, op = m.group(1).lower(), m.group(2).lower(), m.group(3).lower()
        ts = qm.aliases.get(a, [])
        if len(ts) != 1 or a in qm.mixed_aliases:
            continue
        raw = text[m.start(4):m.end(4)]
        values = [v.replace("''", "'") for v in re.findall(r"'((?:[^']|'')*)'", raw)]
        if op == "in" and re.sub(r"'(?:[^']|'')*'|[\s,()]", "", raw):
            continue                         # IN list with something else than literals
        if not values:
            continue
        kw, on_alias = _pushdown_context(masked, m.start(), m.end())
        if not kw or (kw == "on" and on_alias != a):
            continue                         # ON of a LEFT JOIN may only filter the joined table
        qm.literals.append((ts[0], c, values, m.start()))


_CLAUSE_START = {"on", "where"}
_CLAUSE_STOP_BACK = {"select", "when", "then", "else", "case", "having", "by", "returning", "set", "values"}
_CLAUSE_END = {"join", "left", "right", "inner", "full", "cross", "where", "group", "order", "limit", "union",
               "except", "intersect", "having", "window", "offset", "fetch", "natural"}


def _pushdown_context(masked: str, start: int, end: int) -> Tuple[str, str]:
    """('on' | 'where', alias joined by that ON) when the predicate sits directly in an ON / WHERE clause
    whose top level only ANDs its conditions, so filtering that table in SAP cannot change the result;
    ('', '') otherwise."""
    # backwards to the clause keyword
    d, i, kw = 0, start - 1, ""
    while i >= 0:
        ch = masked[i]
        if ch == ")":
            d += 1
        elif ch == "(":
            if d == 0:
                return "", ""            # inside a function call / sub-expression
            d -= 1
        elif d == 0 and (ch.isalpha() or ch == "_"):
            j = i
            while j > 0 and (masked[j - 1].isalnum() or masked[j - 1] == "_"):
                j -= 1
            word = masked[j:i + 1].lower()
            if word in _CLAUSE_START:
                kw = word
                break
            if word in _CLAUSE_STOP_BACK or word == "or":
                return "", ""
            i = j
        i -= 1
    if not kw:
        return "", ""
    on_alias = ""
    if kw == "on":
        m = re.search(r"\}\}\s*(?:as\s+)?(" + IDENT + r")?\s*$", masked[:i - 1], re.I)
        if not m:
            return "", ""
        on_alias = (m.group(1) or "").lower()
    # forwards to the end of the clause
    d, k, n = 0, end, len(masked)
    while k < n:
        ch = masked[k]
        if ch == "(":
            d += 1
        elif ch == ")":
            if d == 0:
                break
            d -= 1
        elif ch == ";":
            break
        elif d == 0 and (ch.isalpha() or ch == "_") and (k == 0 or not (masked[k - 1].isalnum() or masked[k - 1] == "_")):
            mw = re.match(r"[A-Za-z_]\w*", masked[k:])
            w = mw.group(0).lower()
            if w in _CLAUSE_END:
                break
            if w == "or":
                return "", ""
            k += len(w)
            continue
        k += 1
    return kw, on_alias


# ============================================================================= SAP side
class PreviewReader(ex.TableReader):
    """extractor.TableReader with ROWCOUNT and the preview's safety limits (calls, time)."""

    def __init__(self, sap: Any, tuning: Any, guard: "Guard"):
        super().__init__(sap, tuning)
        self._rowcount = 0
        self._guard = guard

    def read(self, table: str, fields: Sequence[str], where: str = "", raw_fields: Sequence[str] = (),
             rowcount: int = 0) -> List[Dict[str, str]]:
        self._rowcount = int(rowcount or 0)
        try:
            return super().read(table, fields, where, raw_fields)
        finally:
            self._rowcount = 0

    def _call(self, table: str, fields: Sequence[str], options: List[Dict[str, str]]) -> Dict[str, Any]:
        last: Optional[Exception] = None
        for fn in list(self._functions):
            self._guard.before_call(table)
            self.calls += 1
            try:
                return self._sap.call(fn, QUERY_TABLE=table, FIELDS=[{"FIELDNAME": f} for f in fields],
                                      OPTIONS=options, ROWCOUNT=self._rowcount, ROWSKIPS=0)
            except ex.SapAbapError as exc:
                text = str(exc).lower()
                if exc.key in ("FU_NOT_FOUND", "FUNCTION_NOT_FOUND", "CALL_FUNCTION_NOT_FOUND") \
                        or "s_rfc" in text or ("function" in text and "not found" in text):
                    log.warning("%s is not available (%s); using the next read function.", fn, exc.key or exc)
                    self._functions.remove(fn)
                    last = exc
                    continue
                raise
        raise ex.SapAbapError("No RFC read function is available.", "NO_READ_FUNCTION",
                              ex.HINTS["NO_READ_FUNCTION"]) from last


class Guard:
    def __init__(self, max_seconds: int, max_calls: int):
        self.t0 = time.perf_counter()
        self.max_seconds, self.max_calls = max_seconds, max_calls
        self.calls = 0

    def elapsed(self) -> float:
        return time.perf_counter() - self.t0

    def before_call(self, table: str) -> None:
        self.calls += 1
        if self.calls > self.max_calls:
            raise PreviewError("limit", "TOO_MANY_CALLS",
                               f"Stopped after {self.max_calls} SAP calls (reading {table}).",
                               "Lower --sample-rows / --max-child-rows, filter the starting table, or raise --max-calls.",
                               table)
        if self.elapsed() > self.max_seconds:
            raise PreviewError("limit", "TIME_LIMIT", f"Stopped after {self.max_seconds}s (reading {table}).",
                               "Filter the starting table, lower the sample size, or raise --max-seconds.", table)


SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def staging_location(system: str, staging_schema: str = "") -> Tuple[str, str]:
    """(staging schema, metadata registry table). With no schema chosen: the system default
    (extractor.registry_location). With a schema chosen, e.g. sap_stg_ups: the registry next to it,
    sap_ups_metadata, as written by UPS\\UPS_metadata_extraction.py."""
    schema = (staging_schema or "").strip().lower()
    if not schema:
        return ex.registry_location(system)
    if not SCHEMA_NAME.match(schema):
        raise PreviewError("usage", "BAD_SCHEMA", f"{staging_schema!r} is not a valid PostgreSQL schema name.")
    suffix = schema[len("sap_stg_"):] if schema.startswith("sap_stg_") else schema
    return schema, f"sap_{suffix}_metadata"


def registry_script(system: str, staging_schema: str = "") -> str:
    """Script that fills the registry, for hints: ECC\\ECC_metadata_extraction.py, UPS\\UPS_metadata_extraction.py."""
    schema = (staging_schema or "").strip().lower()
    label = (schema[len("sap_stg_"):] if schema.startswith("sap_stg_") else "").upper() or system
    return f"{label}\\{label}_metadata_extraction.py"


class Metadata:
    """Field list of each SAP table: the PostgreSQL metadata registry first (no SAP call), DD03L over RFC
    for tables the registry does not have (or with --metadata dd03l)."""

    def __init__(self, mode: str, system: str, pg_params: Optional[Dict[str, Any]],
                 reader_fn: Callable[[], PreviewReader], notes: List[Dict[str, Any]], fake: bool = False,
                 staging_schema: str = ""):
        self.mode, self.system, self.notes = mode, system, notes
        self.staging_schema = staging_schema
        self._reader_fn = reader_fn
        self._fake = fake
        self._cache: Dict[str, Optional[Dict[str, Any]]] = {}
        self._registry: Optional[Any] = None
        self.registry_error = ""
        self.sources: Dict[str, str] = {}
        if fake:
            self._registry = ex.FakeRegistryMetadata()
        elif mode in ("auto", "registry"):
            schema, table = staging_location(system, staging_schema)
            self._registry = ex.RegistryMetadata(schema, table, pg_params)

    def prefetch(self, tables: Iterable[str]) -> None:
        wanted = [t for t in dict.fromkeys(tables) if t not in self._cache and TABLE_NAME.match(t)]
        if not wanted or self._registry is None or self._fake or self.registry_error:
            return
        try:
            self._registry.prefetch(wanted)
        except ex.ExtractionError as exc:
            if self.mode == "registry":
                raise from_extraction_error(exc)
            self.registry_error = str(exc)
            self.notes.append({"level": "info", "code": "REGISTRY_UNAVAILABLE",
                               "message": f"Metadata registry not usable ({exc}); field lists are read from SAP DD03L."})

    def get(self, table: str) -> Optional[Dict[str, Any]]:
        """{FIELD: Column} or None when the table does not exist."""
        if table in self._cache:
            return self._cache[table]
        cols: Optional[List[Any]] = None
        if self._registry is not None and not self.registry_error:
            try:
                cols = self._registry.columns(None, table)
                self.sources[table] = "registry" if not self._fake else "demo registry"
            except ex.ConfigError as exc:
                if self.mode == "registry" or self._fake:
                    if getattr(exc, "code", "") == "TABLE_NOT_IN_REGISTRY":
                        self._cache[table] = None
                        return None
                    raise from_extraction_error(exc, table)
                cols = None
            except ex.ExtractionError as exc:
                if self.mode == "registry":
                    raise from_extraction_error(exc, table)
                self.registry_error = str(exc)
                cols = None
        if cols is None and self.mode in ("auto", "dd03l") and not self._fake:
            try:
                cols = ex.read_columns(self._reader_fn(), table)
                self.sources[table] = "SAP DD03L"
                if self.mode == "auto":
                    self.notes.append({"level": "info", "code": "METADATA_FROM_SAP", "table": table,
                                       "message": f"{table} is not in the metadata registry; its fields were read from "
                                                  "SAP DD03L. Add it to SAP_TABLES in the metadata extraction script."})
            except ex.SapAbapError as exc:
                if exc.key == "TABLE_NOT_AVAILABLE":
                    cols = None
                else:
                    raise from_extraction_error(exc, "DD03L")
            except PreviewError:
                raise
            except ex.ExtractionError as exc:
                raise from_extraction_error(exc, "DD03L")
        self._cache[table] = {c.name: c for c in cols} if cols else None
        return self._cache[table]


# ============================================================================= plan
@dataclass
class Chain:
    parent: str
    parent_field: str
    child_field: str
    source: str                 # "pipeline" | "join" | "shared key"


@dataclass
class TablePlan:
    sap: str
    meta: Dict[str, Any]
    aliases: List[str]
    required: List[str]                     # SAP field names read (query + join fields + possible bare columns)
    strong: List[str] = field(default_factory=list)   # fields the query certainly uses (for staging checks)
    role: str = "start"                     # start | joined | separate
    chains: List[Chain] = field(default_factory=list)
    filters: List[Tuple[str, str]] = field(default_factory=list)   # (SAP condition, source)
    temp_table: str = ""
    staging: Tuple[str, str] = ("", "")
    rows: List[Dict[str, str]] = field(default_factory=list)
    truncated: bool = False
    calls: int = 0
    seconds: float = 0.0
    keys_without_rows: int = 0
    keys_asked: int = 0
    notes: List[str] = field(default_factory=list)

    @property
    def keys(self) -> List[str]:
        return [c.name for c in sorted(self.meta.values(), key=lambda c: c.position) if c.key]

    def read_columns(self) -> List[Any]:
        names = list(dict.fromkeys(self.keys + self.required))
        return [self.meta[n] for n in names]


def _field_for(meta: Dict[str, Any], col: str) -> Optional[str]:
    up = col.upper()
    if up in meta:
        return up
    for name in meta:
        if pg_column(name) == col.lower():
            return name
    return None


def build_plan(qm: QueryModel, md: Metadata, opts: "Options", checks: List[Dict[str, Any]]) -> List[TablePlan]:
    md.prefetch(qm.tables)
    plans: Dict[str, TablePlan] = {}
    for t in qm.tables:
        meta = md.get(t)
        if meta is None:
            pos = next((r.start for r in qm.refs if r.sap == t), 0)
            stg = qm.staging_refs.get(t, ("", ""))[1]
            if md.mode == "registry" and not md.registry_error:
                schema, reg = staging_location(opts.system, opts.staging_schema)
                raise PreviewError("query", "TABLE_NOT_IN_REGISTRY",
                                   f"{t} is not in the metadata registry {schema}.{reg}.",
                                   f"Add {t} to SAP_TABLES in {registry_script(opts.system, opts.staging_schema)} and "
                                   "run it.", t)
            raise PreviewError("query", "TABLE_NOT_IN_SAP",
                               f"SAP table {t} does not exist in {opts.system}" +
                               (f" (read from the staging name {stg})." if stg else "."),
                               (f"If {stg} holds another SAP table, pass --map {stg}=<SAP_TABLE>. " if stg else "") +
                               "Check the table name, or the --system (ECC / HANA) the query is meant for.", t,
                               line_of(qm.text, pos))
        plans[t] = TablePlan(t, meta, sorted(a for a, ts in qm.aliases.items() if t in ts), [])

    # columns
    errors: List[str] = []
    for t, p in plans.items():
        req: List[str] = []
        unreadable: List[str] = []
        if t in qm.star:
            for c in sorted(p.meta.values(), key=lambda c: c.position):
                (unreadable if c.datatype in ex.UNREADABLE_TYPES else req).append(c.name)
            checks.append({"level": "warning", "code": "SELECT_STAR", "table": t,
                           "message": f"{t}: the query uses *; all {len(req)} readable fields are read. Name the "
                                      "columns you need so the pipeline reads less."})
        for c in sorted(qm.qualified.get(t, ())):
            f = _field_for(p.meta, c)
            if f:
                req.append(f)
                continue
            mixed = any(a in qm.mixed_aliases for a in p.aliases)
            others = [o for o, op in plans.items() if o != t and _field_for(op.meta, c)]
            alias_tables = {x for a in p.aliases for x in qm.aliases.get(a, [])}
            if mixed or len(alias_tables) > 1:
                checks.append({"level": "warning", "code": "COLUMN_UNKNOWN", "table": t,
                               "message": f"{c} is used with an alias of {t} but {t} has no such field "
                                          f"(the alias is also used for another source, so this may be fine)."})
            else:
                line = line_of(qm.text, qm.qualified_pos.get((t, c), 0))
                errors.append(f"line {line}: {t} has no field {c.upper()}" +
                              (f" (it is in {', '.join(others)})" if others else ""))
        strong = list(req) if t not in qm.star else []
        for tok in sorted(qm.tokens):
            f = _field_for(p.meta, tok)
            if f:
                req.append(f)
                # a bare column only one table of the query has is certainly that table's
                if sum(1 for op in plans.values() if _field_for(op.meta, tok)) == 1:
                    strong.append(f)
        req = [f for f in dict.fromkeys(req)]
        p.strong = [f for f in dict.fromkeys(strong) if f in req or f in p.meta]
        bad = [f for f in req if p.meta[f].datatype in ex.UNREADABLE_TYPES]
        if bad:
            if t in qm.star:
                req = [f for f in req if f not in bad]
            else:
                errors.append(f"{t}: field(s) {', '.join(bad)} have a type RFC_READ_TABLE cannot read "
                              f"({', '.join(sorted({p.meta[b].datatype for b in bad}))})")
        if unreadable:
            checks.append({"level": "info", "code": "FIELDS_NOT_READABLE", "table": t,
                           "message": f"{t}: {', '.join(unreadable)} cannot be read over RFC and are left out."})
        p.required = req
    if errors:
        raise PreviewError("query", "COLUMN_NOT_IN_SAP", "; ".join(errors) + ".",
                           "Fix the column names (or the table alias) in the query. Nothing was read from SAP.")

    # filters pushed down from the query
    for t, c, values, _pos in qm.literals:
        p = plans[t]
        f = _field_for(p.meta, c)
        if not f or f in CLIENT_FIELDS:
            continue                 # SAP reads the logon client; a client condition stays in PostgreSQL
        if p.meta[f].datatype == "DATS":
            values = [v.replace("-", "") for v in values]
        p.filters.append((ex.value_list_condition(f, values, "IN"), "query"))

    # filters from the command line / pipeline
    for t, cond in opts.filters:
        if t not in plans:
            raise PreviewError("usage", "FILTER_TABLE_UNKNOWN", f"--filter names {t}, which the query does not read.",
                               f"Tables in the query: {', '.join(qm.tables)}.")
        plans[t].filters.append((cond, "--filter"))
    for t, fld, d_from, d_to in opts.date_filters:
        if t not in plans:
            raise PreviewError("usage", "FILTER_TABLE_UNKNOWN", f"--date-filter names {t}, which the query does not read.")
        if fld not in plans[t].meta:
            raise PreviewError("usage", "FILTER_FIELD_UNKNOWN", f"--date-filter: {t} has no field {fld}.")
        plans[t].filters.append((f"{fld} BETWEEN {quote_literal(d_from)} AND {quote_literal(d_to)}", "--date-filter"))
    if opts.pipeline_filters:
        for t, conds in opts.pipeline_filters(plans).items():
            if t in plans:
                plans[t].filters.extend((c, "pipeline") for c in conds)

    # how the tables hang together: pipeline chains, then the query's join conditions
    edges: List[Tuple[str, str, str, str, str]] = []     # (A, fieldA, B, fieldB, source)
    for parent, pf, child, cf in opts.pipeline_chains:
        if parent in plans and child in plans and pf in plans[parent].meta and cf in plans[child].meta:
            edges.append((parent, pf, child, cf, "pipeline"))
    for t1, c1, t2, c2, _pos in qm.joins:
        f1, f2 = _field_for(plans[t1].meta, c1), _field_for(plans[t2].meta, c2)
        if f1 and f2 and not ({f1, f2} & CLIENT_FIELDS) and not (f1 in LANG_FIELDS and f2 in LANG_FIELDS):
            edges.append((t1, f1, t2, f2, "join"))

    order: List[str] = []
    visited: Set[str] = set()

    def neighbours(t: str) -> List[Tuple[str, str, str, str]]:
        out = []
        for a, fa, b, fb, src in edges:
            if a == t:
                out.append((b, fb, fa, src))     # other table, its field, my field
            elif b == t:
                out.append((a, fa, fb, src))
        return out

    def root_rank(t: str) -> Tuple[int, int, int]:
        fp = qm.from_position.get(t)
        first = next((r.start for r in qm.refs if r.sap == t), 0)
        return (0 if fp and fp[0] == 0 else 1 if fp else 2, -1 if t in opts.start_tables else 0, first)

    remaining = list(qm.tables)
    component_roots: List[str] = []
    while remaining:
        # a component: start at its best root
        comp: Set[str] = set()
        stack = [remaining[0]]
        while stack:
            x = stack.pop()
            if x in comp:
                continue
            comp.add(x)
            stack.extend(n for n, *_ in neighbours(x))
        roots = sorted((t for t in comp if not any(e[2] == t and e[4] == "pipeline" for e in edges)),
                       key=root_rank) or sorted(comp, key=root_rank)
        if opts.start_tables:
            pref = [t for t in roots if t in opts.start_tables]
            roots = pref or roots
        root = roots[0]
        component_roots.append(root)
        queue = [root]
        while queue:
            x = queue.pop(0)
            if x in visited:
                continue
            visited.add(x)
            order.append(x)
            p = plans[x]
            if x != root:
                p.role = "joined"
                for other, ofield, myfield, src in neighbours(x):
                    if other in visited and other != x:
                        if not any(c.parent == other and c.parent_field == ofield and c.child_field == myfield
                                   for c in p.chains):
                            p.chains.append(Chain(other, ofield, myfield, src))
            for other, *_ in sorted(neighbours(x), key=lambda n: (n[3] != "pipeline", qm.tables.index(n[0]))):
                if other not in visited:
                    queue.append(other)
        remaining = [t for t in remaining if t not in comp]

    # groups of tables not linked to the earlier ones: link their first table on a shared key field
    for t in component_roots[1:]:
        p = plans[t]
        group_size = sum(1 for e in edges if e[0] == t or e[2] == t)
        for k in p.keys:
            if k in CLIENT_FIELDS or k in LANG_FIELDS:
                continue
            parent = next((o for o in order[:order.index(t)] if k in plans[o].required), None) or \
                next((o for o in order[:order.index(t)] if k in plans[o].meta), None)
            if parent:
                p.role = "joined"
                p.chains.append(Chain(parent, k, k, "shared key"))
                checks.append({"level": "info", "code": "CHAIN_GUESSED", "table": t,
                               "message": f"{t} has no direct join condition with another SAP table; it is read for the "
                                          f"{k} values of {parent} (shared key field)."})
                break
        else:
            p.role = "separate" if not group_size else "start"
            checks.append({"level": "warning", "code": "NOT_LINKED", "table": t,
                           "message": f"{t} is not linked to the other tables by a join condition or a shared key; "
                                      f"its own sample is read, so its rows may not match the others."})
    # every chain's parent field must be read too
    for t in order:
        for c in plans[t].chains:
            if c.parent_field not in plans[c.parent].required:
                plans[c.parent].required.append(c.parent_field)
            if c.child_field not in plans[t].required:
                plans[t].required.append(c.child_field)
            if c.source == "join":
                for tt, ff in ((c.parent, c.parent_field), (t, c.child_field)):
                    if ff not in plans[tt].strong:
                        plans[tt].strong.append(ff)
    # company codes / plants on the starting tables (as the portal's unit filter does)
    for t in order:
        p = plans[t]
        if p.role == "joined":
            continue
        for fld, values, label in (("BUKRS", opts.company_codes, "company codes"), ("WERKS", opts.plants, "plants")):
            if not values:
                continue
            if fld in p.meta:
                p.filters.append((ex.value_list_condition(fld, values, "IN"), f"--{label.replace(' ', '-')}"))
            else:
                checks.append({"level": "info", "code": "UNIT_FILTER_NOT_APPLIED", "table": t,
                               "message": f"{t} has no {fld}; the {label} filter is not applied to it."})
    ordered = [plans[t] for t in order]
    for i, p in enumerate(ordered, 1):
        p.temp_table = "pv_" + re.sub(r"[^a-z0-9_]", "_", p.sap.lower())
        p.staging = qm.staging_refs.get(p.sap, ("", ""))
    return ordered


def pipeline_column_checks(pctx: "PipelineContext", plans: List[TablePlan], checks: List[Dict[str, Any]]) -> None:
    """Columns the query needs that the pipeline does not load: the real transformation would fail."""
    for p in plans:
        t = pctx.tables.get(p.sap)
        if t is None:
            checks.append({"level": "warning", "code": "TABLE_NOT_IN_PIPELINE", "table": p.sap,
                           "message": f"{p.sap} is not in pipeline {pctx.p.get('name') or pctx.p.get('id')}: the real "
                                      "run has no staging table for it. Add it in step 4."})
            continue
        if t.get("allColumns"):
            continue
        selected = {c.upper() for c in t.get("selectedColumns") or []}
        lack = [f for f in p.strong if f not in selected]
        if lack:
            checks.append({"level": "warning", "code": "PIPELINE_COLUMNS_MISSING", "table": p.sap,
                           "message": f"The pipeline does not load {p.sap}.{', '.join(lack)}: the real transformation "
                                      "fails with 'column does not exist'. Tick them in step 4 (or use \"Add missing "
                                      "columns\" in the preview's Checks tab), save and run the pipeline."})


# ============================================================================= reading the sample
class SampleReader:
    def __init__(self, reader: PreviewReader, opts: "Options"):
        self.r = reader
        self.opts = opts
        self.syntax = "IN"
        self.budget = int(os.getenv("MAX_BUFFER_WIDTH", "480"))

    def _where(self, conds: Sequence[str]) -> str:
        if self.syntax == "OR":
            conds = [_in_to_or(c) for c in conds]
        return ex.and_all(list(conds))

    def _read(self, p: TablePlan, conds: Sequence[str], rowcount: int) -> List[Dict[str, str]]:
        """One logical read: column chunks merged on the key; IN -> OR fallback; buffer fallback."""
        for attempt in range(3):
            try:
                return self._read_chunks(p, conds, rowcount)
            except ex.BufferExceeded:
                if attempt == 2:
                    raise
                self.budget = max(64, self.budget * 2 // 3)
                log.warning("[%s] RFC buffer exceeded; smaller column chunks (%d).", p.sap, self.budget)
            except ex.SapAbapError as exc:
                where = self._where(conds)
                if self.syntax == "IN" and " IN (" in where and exc.key in ("OPTION_NOT_VALID", "SQL_FAILURE", ""):
                    log.warning("[%s] SAP rejected IN syntax (%s); using OR-chained '='.", p.sap, exc.key or exc)
                    self.syntax = "OR"
                    continue
                raise
        return []

    def _read_chunks(self, p: TablePlan, conds: Sequence[str], rowcount: int) -> List[Dict[str, str]]:
        cols = p.read_columns()
        keys = p.keys
        chunks = ex.plan_chunks(cols, self.budget)
        where = self._where(conds)
        first = self.r.read(p.sap, chunks[0], where, raw_fields=keys, rowcount=rowcount)
        if len(chunks) == 1:
            return first
        kf = [k for k in keys if k not in CLIENT_FIELDS] or keys
        merged: Dict[tuple, Dict[str, str]] = {}
        for r in first:
            merged.setdefault(tuple(r.get(k, "") for k in keys), dict(r))
        key_list = list(merged)
        for ch in chunks[1:]:
            for i in range(0, len(key_list), KEY_TUPLES):
                part = key_list[i:i + KEY_TUPLES]
                if len(kf) == 1:
                    ki = keys.index(kf[0])
                    kc = ex.value_list_condition(kf[0], [k[ki] for k in part], self.syntax)
                else:
                    groups = ["( " + " AND ".join(f"{k} = {quote_literal(t[keys.index(k)])}" for k in kf) + " )"
                              for t in part]
                    kc = "( " + " OR ".join(groups) + " )"
                for r in self.r.read(p.sap, ch, ex.and_all([where, kc] if where else [kc]), raw_fields=keys):
                    k = tuple(r.get(x, "") for x in keys)
                    if k in merged:
                        merged[k].update(r)
        return list(merged.values())

    def read_table(self, p: TablePlan, plans: Dict[str, TablePlan]) -> None:
        t0, c0 = time.perf_counter(), self.r.calls
        static = [c for c, _src in p.filters]
        if not p.chains:
            p.rows = self._read(p, static, self.opts.sample_rows)
            p.truncated = len(p.rows) >= self.opts.sample_rows
        else:
            cap = self.opts.max_child_rows
            seen: Dict[tuple, Dict[str, str]] = {}
            for ch in p.chains:
                parent = plans[ch.parent]
                values = sorted({r.get(ch.parent_field, "") for r in parent.rows if r.get(ch.parent_field, "").strip()})
                p.keys_asked += len(values)
                if not values:
                    p.notes.append(f"no {ch.parent_field} values in the {ch.parent} sample")
                    continue
                got_values: Set[str] = set()
                for batch in self._batches(values):
                    left = cap - len(seen)
                    if left <= 0:
                        p.truncated = True
                        break
                    rows = self._read_batch(p, static, ch.child_field, batch, left)
                    if len(rows) >= left:
                        p.truncated = True
                    for r in rows:
                        got_values.add(r.get(ch.child_field, "").strip())
                        seen.setdefault(tuple(r.get(k, "") for k in p.keys) if p.keys else (len(seen),), r)
                if not p.truncated:
                    p.keys_without_rows += len([v for v in values if v.strip() not in got_values])
            p.rows = list(seen.values())
        p.calls = self.r.calls - c0
        p.seconds = time.perf_counter() - t0

    def _batches(self, values: List[str]) -> Iterable[List[str]]:
        for i in range(0, len(values), KEY_BATCH):
            yield values[i:i + KEY_BATCH]

    def _read_batch(self, p: TablePlan, static: List[str], child_field: str, batch: List[str], left: int
                    ) -> List[Dict[str, str]]:
        try:
            return self._read(p, static + [ex.value_list_condition(child_field, batch, "IN")], left)
        except ex.SapAbapError as exc:
            if not (isinstance(exc, ex.SapMemoryExceeded) or exc.key in ex.SAP_MEMORY_KEYS) or len(batch) == 1:
                raise
            log.warning("[%s] SAP ran out of memory; splitting the key list (%d values).", p.sap, len(batch))
            self.r.reconnect()
            half = len(batch) // 2
            first = self._read_batch(p, static, child_field, batch[:half], left)
            rest = left - len(first)
            return first + (self._read_batch(p, static, child_field, batch[half:], rest) if rest > 0 else [])


def _in_to_or(cond: str) -> str:
    """FIELD IN ( 'a' , 'b' ) -> ( FIELD = 'a' OR FIELD = 'b' ) for systems that reject IN."""
    def repl(m: "re.Match[str]") -> str:
        vals = re.findall(r"'(?:[^']|'')*'", m.group(2))
        return "( " + " OR ".join(f"{m.group(1)} = {v}" for v in vals) + " )"
    return re.sub(r"\b([A-Z0-9_/]+)\s+IN\s*\(([^()]*)\)", repl, cond)


# ============================================================================= PostgreSQL side
def _psycopg2():
    ex._load_connections_module()
    try:
        import psycopg2  # type: ignore
        from psycopg2 import extras, sql  # type: ignore
        return psycopg2, extras, sql
    except Exception as exc:
        raise PreviewError("pg", "DRIVER_UNAVAILABLE", f"psycopg2 could not be loaded: {exc}",
                           ex.HINTS["DRIVER_UNAVAILABLE"])


def pg_connect(params: Dict[str, Any]):
    psycopg2, _, _ = _psycopg2()
    try:
        conn = psycopg2.connect(connect_timeout=15, application_name="picfare_sql_preview", **params)
        conn.autocommit = False
        return conn
    except psycopg2.Error as exc:
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise PreviewError("pg", "PG_CONNECT", f"PostgreSQL connection failed: {first}",
                           "Check PG_HOST, PG_PORT, PG_DATABASE, PG_USER and PG_PASSWORD (or the pipeline's target).")


def staging_checks(conn, qm: QueryModel, plans: List[TablePlan], target_schema: str,
                   pipeline_tables: Dict[str, Dict[str, Any]], checks: List[Dict[str, Any]]) -> None:
    """Will the REAL run work? Staging tables / columns the query needs but staging does not have yet."""
    psycopg2, _, _ = _psycopg2()
    for p in plans:
        schema, table = p.staging
        if not table and p.sap in pipeline_tables:
            schema, table = target_schema, pipeline_tables[p.sap].get("targetTable", "")
        if not table:
            continue
        schema = schema or target_schema
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND "
                            "lower(table_name) = lower(%s)", (schema, table))
                have = {r[0].lower() for r in cur.fetchall()}
        except psycopg2.Error as exc:
            conn.rollback()
            checks.append({"level": "info", "code": "STAGING_NOT_CHECKED", "table": p.sap,
                           "message": f"Could not check {schema}.{table}: {str(exc).strip().splitlines()[0]}"})
            continue
        need = list(dict.fromkeys(pg_column(f) for f in p.strong))
        if not have:
            checks.append({"level": "warning", "code": "STAGING_TABLE_MISSING", "table": p.sap,
                           "message": f"Staging table {schema}.{table} does not exist yet: the real transformation "
                                      f"fails until the pipeline has loaded {p.sap}."})
            continue
        lack = [c for c in need if c not in have]
        if lack:
            checks.append({"level": "warning", "code": "STAGING_COLUMNS_MISSING", "table": p.sap,
                           "message": f"{schema}.{table} has no column(s) {', '.join(lack)}: the real transformation "
                                      f"fails with 'column does not exist'. Add them to {p.sap} in the pipeline "
                                      "(step 4), save and run it."})
    conn.rollback()


def run_query(conn, qm: QueryModel, plans: List[TablePlan], rows_to_show: int, pg_timeout: int,
              search_schema: str = "") -> Tuple[List[str], List[List[Any]], int, bool, float]:
    psycopg2, extras, sql = _psycopg2()
    names = {p.sap: p.temp_table for p in plans}
    # rewrite {{TABLE}} -> pg_temp.pv_<table>
    text = PLACEHOLDER.sub(lambda m: f"pg_temp.{names[m.group(1)]}" if m.group(1) in names else m.group(0), qm.text)
    t0 = time.perf_counter()
    try:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = %s", (f"{pg_timeout * 1000}",))
            cur.execute("SET LOCAL lock_timeout = '10s'")
            cur.execute("SET LOCAL idle_in_transaction_session_timeout = %s", (f"{(pg_timeout + 60) * 1000}",))
            if search_schema:
                # unqualified PostgreSQL tables, views and functions resolve in the chosen staging schema first
                cur.execute(sql.SQL("SET LOCAL search_path = {}, public").format(sql.Identifier(search_schema)))
            for p in plans:
                cols = list(dict.fromkeys(pg_column(c.name) for c in p.read_columns()))
                cur.execute(sql.SQL("CREATE TEMP TABLE {} ({}) ON COMMIT DROP").format(
                    sql.Identifier(p.temp_table),
                    sql.SQL(", ").join(sql.SQL("{} text").format(sql.Identifier(c)) for c in cols)))
                if p.rows:
                    fields = list(dict.fromkeys(c.name for c in p.read_columns()))
                    data = [[r.get(f, "") for f in fields] for r in p.rows]
                    extras.execute_values(cur, sql.SQL("INSERT INTO {} ({}) VALUES %s").format(
                        sql.Identifier(p.temp_table),
                        sql.SQL(", ").join(sql.Identifier(pg_column(f)) for f in fields)).as_string(cur),
                        data, page_size=1000)
                cur.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(p.temp_table)))
    except psycopg2.Error as exc:
        conn.rollback()
        raise PreviewError("pg", getattr(exc, "pgcode", "") or "PG_ERROR",
                           f"Could not create the temporary preview tables: {str(exc).strip().splitlines()[0]}",
                           "The PostgreSQL user needs the TEMPORARY privilege on the database.")
    try:
        with conn.cursor() as cur:
            cur.execute(text)
            if cur.description is None:
                raise PreviewError("query", "NO_RESULT", "The statement returned no result set.")
            columns = [d[0] for d in cur.description]
            shown = [list(r) for r in cur.fetchmany(rows_to_show)]
            total, capped = len(shown), False
            while True:
                more = cur.fetchmany(5000)
                if not more:
                    break
                total += len(more)
                if total >= 200000:
                    capped = True
                    break
        return columns, shown, total, capped, time.perf_counter() - t0
    except psycopg2.Error as exc:
        msg = str(getattr(exc, "pgerror", "") or exc).strip()
        first = msg.splitlines()[0] if msg else type(exc).__name__
        first = re.sub(r"pg_temp\.pv_([a-z0-9_]+)", lambda m: m.group(1).upper(), first)
        line = None
        pos = getattr(getattr(exc, "diag", None), "statement_position", None)
        if pos:
            line = line_of(text, int(pos) - 1)
        hint = ""
        code = getattr(exc, "pgcode", "") or "SQL_ERROR"
        if code == "57014":
            hint = f"The query ran longer than {pg_timeout}s on the sample. Raise --pg-timeout or simplify the query."
            code = "QUERY_TIMEOUT"
        elif code == "42703":
            hint = ("If it is an SAP field, write it with its table alias (e.g. c.bukrs) so the preview reads it; "
                    "if it is a CTE column, check the CTE's SELECT list.")
        elif code == "42P01":
            hint = "Reference SAP tables as {{TABLE}} or by their staging names; other tables must exist in PostgreSQL."
        elif code == "22P02" or code.startswith("22"):
            hint = ("Staging columns are all TEXT; a cast failed on a value in the sample (SAP amounts carry a trailing "
                    "minus, dates are YYYYMMDD, empty dates are '00000000' or '').")
        elif code == "42883":
            hint = "Staging columns are all TEXT: cast them before using numeric / date functions."
        raise PreviewError("sql", code, f"The query failed: {first}", hint, line=line)
    finally:
        conn.rollback()     # temp tables and anything else: gone


# ============================================================================= options / connections
@dataclass
class Options:
    system: str = "HANA"
    staging_schema: str = ""
    rows: int = 10
    sample_rows: int = 100
    max_child_rows: int = 2000
    company_codes: List[str] = field(default_factory=list)
    plants: List[str] = field(default_factory=list)
    filters: List[Tuple[str, str]] = field(default_factory=list)
    date_filters: List[Tuple[str, str, str, str]] = field(default_factory=list)
    start_tables: Set[str] = field(default_factory=set)
    pipeline_chains: List[Tuple[str, str, str, str]] = field(default_factory=list)
    pipeline_filters: Optional[Callable[[Dict[str, TablePlan]], Dict[str, List[str]]]] = None


def sap_params_from_env(system: str) -> Dict[str, str]:
    ex.load_env()
    pre = {"ECC": ("SAP_ROUTER", "SAP_USER", "SAP_PASSWORD", "SAP_ASHOST", "SAP_SYSNR", "SAP_CLIENT", "SAP_LANG"),
           "HANA": ("HANA_ROUTER", "HANA_USER", "HANA_PASSWD", "HANA_ASHOST", "HANA_SYSNR", "HANA_CLIENT", "HANA_LANG")}
    names = pre[system]
    keys = ("saprouter", "user", "passwd", "ashost", "sysnr", "client", "lang")
    params = {k: (os.getenv(n) or "").strip() for k, n in zip(keys, names)}
    missing = [n for k, n in zip(keys, names) if k in ("user", "passwd", "ashost", "sysnr", "client") and not params[k]]
    if missing:
        raise PreviewError("config", "SAP_ENV_MISSING", f"The PICFARE .env has no value for {', '.join(missing)}.",
                           f"Add them to {ex.PICFARE_ROOT / '.env'} (the same variables connections.py uses).")
    params["lang"] = params["lang"] or "EN"
    return {k: v for k, v in params.items() if v}


def pg_params_from_env() -> Dict[str, Any]:
    ex.load_env()
    missing = [n for n in ("PG_HOST", "PG_DATABASE", "PG_USER", "PG_PASSWORD") if not os.getenv(n)]
    if missing:
        raise PreviewError("config", "PG_ENV_MISSING", f"The PICFARE .env has no value for {', '.join(missing)}.",
                           "Add them, or use --sap-only to see the SAP sample without PostgreSQL.")
    p = {"host": os.getenv("PG_HOST"), "port": int(os.getenv("PG_PORT", "5432")), "dbname": os.getenv("PG_DATABASE"),
         "user": os.getenv("PG_USER"), "password": os.getenv("PG_PASSWORD")}
    if os.getenv("PG_SSLMODE"):
        p["sslmode"] = os.getenv("PG_SSLMODE")
    return p


class Lock:
    def __init__(self, system: str, enabled: bool):
        self.path = ex.PICFARE_ROOT / "logs" / f".sql_preview_{system.lower()}.lock"
        self.enabled = enabled
        self.held = False

    def __enter__(self) -> "Lock":
        if not self.enabled:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w") as f:
                    f.write(json.dumps({"pid": os.getpid(), "user": _os_user(), "started": _now()}))
                self.held = True
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                    info = self.path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if age > LOCK_STALE_S:
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                raise PreviewError("limit", "PREVIEW_RUNNING",
                                   f"Another preview against this SAP system is running ({info.strip()}).",
                                   f"Wait for it, or delete {self.path} if it crashed (stale after "
                                   f"{LOCK_STALE_S // 60} min). --no-lock skips this check.")
        return self

    def __exit__(self, *a: Any) -> None:
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass


def _os_user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "?"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit(entry: Dict[str, Any]) -> None:
    """One line per preview in logs/sql_preview.log (who, what, how much SAP was read). No secrets."""
    try:
        d = ex.PICFARE_ROOT / "logs"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "sql_preview.log", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ============================================================================= pipeline mode
class PipelineContext:
    def __init__(self, store: Path, pipeline_id: str, date_from: str, date_to: str):
        try:
            self.spec = ex.spec_from_store(store, pipeline_id)
        except ex.ExtractionError as exc:
            raise PreviewError("config", "PIPELINE", str(exc), getattr(exc, "hint", "") or "")
        self.p = self.spec["pipeline"]
        self.sel = self.p.get("selection") or {}
        self.system = (self.spec["sap"].get("systemType") or "HANA").upper()
        self.schema = (self.p.get("target") or {}).get("schema") or ""
        self.tables = {t["sapTable"]: t for t in self.p.get("tables") or []}
        self.by_target = {(t.get("targetTable") or "").lower(): t["sapTable"] for t in self.tables.values()}
        self.period = ex.Period(1, date_from or self.sel.get("dateFrom") or "", date_to or self.sel.get("dateTo") or "")

    def sap_params(self) -> Dict[str, str]:
        s = self.spec["sap"]
        params = {k: str(v) for k, v in (s.get("params") or {}).items()
                  if k in ("ashost", "sysnr", "client", "saprouter", "lang") and v}
        params["user"] = s.get("user") or ""
        try:
            pw = ex.resolve_secret(s.get("secretRef"), self.spec.get("keyringService", "PICFARE-Portal"))
        except ex.ExtractionError as exc:
            raise PreviewError("config", "SECRET", str(exc), getattr(exc, "hint", "") or "")
        if not pw:
            raise PreviewError("config", "SAP_PASSWORD_MISSING", "No SAP password found for the pipeline's source connection.",
                               "Edit the SAP connection in the portal and enter the password again.")
        params["passwd"] = pw
        return params

    def pg_params(self) -> Dict[str, Any]:
        g = self.spec["postgres"]
        try:
            pw = ex.resolve_secret(g.get("secretRef"), self.spec.get("keyringService", "PICFARE-Portal"))
        except ex.ExtractionError as exc:
            raise PreviewError("config", "SECRET", str(exc), getattr(exc, "hint", "") or "")
        if not pw:
            raise PreviewError("config", "PG_PASSWORD_MISSING", "No PostgreSQL password found for the pipeline's target.",
                               "Edit the PostgreSQL connection in the portal and enter the password again.")
        return {"host": g["host"], "port": int(g.get("port") or 5432), "dbname": g["database"], "user": g["user"],
                "password": pw, "sslmode": g.get("sslMode") or "prefer"}

    def chains(self) -> List[Tuple[str, str, str, str]]:
        out = []
        for t in self.tables.values():
            d = t.get("dependsOn")
            if d:
                out.append((d["parentTable"], d["parentField"].upper(), t["sapTable"], d["childField"].upper()))
        return out

    def filters(self, plans: Dict[str, TablePlan]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for st, t in self.tables.items():
            if st not in plans:
                continue
            for f in t.get("filters") or []:
                try:
                    out.setdefault(st, []).append(
                        ex.filter_condition(f, self.sel, self.period, plans[st].meta, "IN", st))
                except ex.ExtractionError as exc:
                    raise PreviewError("config", "PIPELINE_FILTER", str(exc), getattr(exc, "hint", "") or "", st)
        return out


class ConnectionsContext:
    """--connections-file: a portal SAP source and PostgreSQL target, with secret references only (the portal's
    SAP Query Tool writes it; passwords come from .env / Windows Credential Manager, never from the file)."""

    def __init__(self, path: Path):
        try:
            self.spec = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PreviewError("config", "CONNECTIONS_FILE", f"Cannot read the connections file {path}: {exc}")
        self.sap = self.spec.get("sap") or {}
        self.system = (self.sap.get("systemType") or "").upper()
        if self.system not in ("ECC", "HANA"):
            raise PreviewError("config", "CONNECTIONS_FILE", "The connections file has no SAP system type (ECC / HANA).")
        # staging schema chosen in the Query Tool or set on the SAP connection (e.g. sap_stg_ups); "" = system default
        self.staging_schema = str(self.spec.get("stagingSchema") or self.sap.get("stagingSchema") or "").strip()
        self.service = self.spec.get("keyringService", "PICFARE-Portal")

    def _secret(self, ref: Optional[str], what: str) -> str:
        try:
            pw = ex.resolve_secret(ref, self.service)
        except ex.ExtractionError as exc:
            raise PreviewError("config", "SECRET", str(exc), getattr(exc, "hint", "") or "")
        if not pw:
            raise PreviewError("config", f"{what.upper()}_PASSWORD_MISSING", f"No password found for the {what} connection.",
                               "Edit the connection in the portal (Connections) and enter the password again.")
        return pw

    def sap_params(self) -> Dict[str, str]:
        params = {k: str(v) for k, v in (self.sap.get("params") or {}).items()
                  if k in ("ashost", "sysnr", "client", "saprouter", "lang") and v}
        params["user"] = self.sap.get("user") or ""
        params["passwd"] = self._secret(self.sap.get("secretRef"), "SAP")
        return params

    def pg_params(self) -> Optional[Dict[str, Any]]:
        g = self.spec.get("postgres")
        if not g:
            return None
        return {"host": g["host"], "port": int(g.get("port") or 5432), "dbname": g["database"], "user": g["user"],
                "password": self._secret(g.get("secretRef"), "PostgreSQL"), "sslmode": g.get("sslMode") or "prefer"}


# ============================================================================= output
def _short(v: Any, width: int = 40) -> str:
    s = "" if v is None else str(v)
    s = s.replace("\n", " ").replace("\r", " ")
    return s if len(s) <= width else s[:width - 1] + "…"


def format_table(columns: List[str], rows: List[List[Any]], width: int = 40) -> str:
    data = [[_short(v, width) for v in r] for r in rows]
    try:
        from tabulate import tabulate  # type: ignore
        return tabulate(data, headers=columns, tablefmt="simple", disable_numparse=True)
    except ImportError:
        w = [max([len(c)] + [len(r[i]) for r in data]) for i, c in enumerate(columns)]
        lines = ["  ".join(c.ljust(w[i]) for i, c in enumerate(columns)), "  ".join("-" * x for x in w)]
        lines += ["  ".join(v.ljust(w[i]) for i, v in enumerate(r)) for r in data]
        return "\n".join(lines)


def result_checks(columns: List[str], rows: List[List[Any]], total: int, plans: List[TablePlan],
                  opts: Options, checks: List[Dict[str, Any]]) -> None:
    dup = sorted({c for c in columns if columns.count(c) > 1})
    if dup:
        checks.append({"level": "error", "code": "DUPLICATE_COLUMNS",
                       "message": f"Output column name(s) used twice: {', '.join(dup)}. The portal cannot build the "
                                  "report table from this query; give each column its own alias."})
    if total == 0:
        empty = [p.sap for p in plans if not p.rows]
        why = (f"no rows were read from {', '.join(empty)}" if empty else
               "the joins / WHERE conditions removed every sample row")
        checks.append({"level": "warning", "code": "EMPTY_RESULT",
                       "message": f"The query returned no rows on the sample: {why}. Check the filters, the join "
                                  "conditions and INNER vs LEFT JOIN."})
    elif rows:
        blank = [c for i, c in enumerate(columns) if all((r[i] is None or str(r[i]).strip() == "") for r in rows)]
        if blank:
            checks.append({"level": "warning", "code": "EMPTY_COLUMNS",
                           "message": f"Empty in every row shown: {', '.join(blank)}. Often a LEFT JOIN that matches "
                                      "nothing, a wrong join field, or a field that is not filled in SAP."})
    for p in plans:
        if p.truncated:
            cap = opts.sample_rows if not p.chains else opts.max_child_rows
            checks.append({"level": "info" if not p.chains else "warning", "code": "SAMPLE_CAPPED", "table": p.sap,
                           "message": f"{p.sap}: stopped at {cap} rows" + (
                               " (sample size)." if not p.chains else
                               "; some joined rows of the sample may be missing. Raise --max-child-rows if the result "
                               "looks incomplete.")})
        if p.chains and p.keys_without_rows:
            checks.append({"level": "info", "code": "KEYS_WITHOUT_ROWS", "table": p.sap,
                           "message": f"{p.sap}: {p.keys_without_rows} of {p.keys_asked} key value(s) from the parent "
                                      "sample have no row in SAP (normal for optional data; an INNER JOIN drops them)."})
        if not p.rows:
            checks.append({"level": "warning", "code": "NO_ROWS_READ", "table": p.sap,
                           "message": f"{p.sap}: no rows in SAP for " +
                                      ("these filters." if not p.chains else "the keys of the parent sample.") +
                                      (" " + "; ".join(p.notes) if p.notes else "")})


def write_excel(path: Path, report: Dict[str, Any], plans: List[TablePlan]) -> None:
    try:
        from openpyxl import Workbook  # type: ignore
        from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore
        from openpyxl.utils import get_column_letter  # type: ignore
    except ImportError:
        raise PreviewError("config", "OPENPYXL_MISSING", "--excel needs openpyxl.", "pip install openpyxl")
    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="1F3864")
    head_font = Font(bold=True, color="FFFFFF")

    def sheet(ws, columns: List[str], rows: List[List[Any]]) -> None:
        ws.append(columns)
        for c in ws[1]:
            c.fill, c.font = head_fill, head_font
            c.alignment = Alignment(vertical="center")
        for r in rows:
            ws.append(["" if v is None else (v if isinstance(v, (int, float)) else str(v)) for v in r])
        ws.freeze_panes = "A2"
        for i, col in enumerate(columns, 1):
            width = max([len(str(col))] + [len(str(r[i - 1] or "")) for r in rows[:200]] + [6])
            ws.column_dimensions[get_column_letter(i)].width = min(width + 2, 50)

    res = report.get("result") or {}
    ws = wb.active
    ws.title = "Result"
    sheet(ws, res.get("columns") or ["(no result)"], res.get("rows") or [])
    sheet(wb.create_sheet("Checks"), ["level", "code", "table", "message"],
          [[c.get("level"), c.get("code"), c.get("table", ""), c.get("message")] for c in report.get("checks", [])])
    sheet(wb.create_sheet("Plan"), ["table", "role", "linked to", "filters", "rows read", "capped", "calls", "columns"],
          [[t["sapTable"], t["role"], "; ".join(f"{c['parentTable']}.{c['parentField']} -> {c['childField']} ({c['source']})"
                                               for c in t["chains"]),
            "; ".join(f"{f['condition']} ({f['source']})" for f in t["filters"]), t["rowsRead"], "yes" if t["capped"] else "",
            t["rfcCalls"], ", ".join(t["columns"])] for t in report.get("tables", [])])
    used: Set[str] = set()
    for p in plans:
        name = ("SAP_" + re.sub(r"[\\/*?:\[\]]", "_", p.sap))[:31]
        while name in used:
            name = name[:29] + f"_{len(used)}"
        used.add(name)
        fields = list(dict.fromkeys(c.name for c in p.read_columns()))
        sheet(wb.create_sheet(name), fields, [[r.get(f, "") for f in fields] for r in p.rows])
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        wb.save(path)
    except PermissionError:
        raise PreviewError("config", "EXCEL_LOCKED", f"Cannot write {path}: the file is open in Excel.",
                           "Close it, or use --folder to write somewhere else.")


# ============================================================================= main flow
def _parse_kv(items: Sequence[str], what: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for it in items or []:
        if "=" not in it:
            raise PreviewError("usage", "BAD_ARGUMENT", f"{what} needs NAME=VALUE, got '{it}'.")
        k, v = it.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _parse_filters(items: Sequence[str]) -> List[Tuple[str, str]]:
    out = []
    for it in items or []:
        m = re.match(r"^\s*([A-Za-z0-9_/]+)\s*:\s*(.+)$", it)
        if not m:
            raise PreviewError("usage", "BAD_ARGUMENT", f"--filter needs TABLE: <SAP condition>, got '{it}'.",
                               "Example: --filter \"T001: LAND1 = 'IN'\"")
        cond = m.group(2).strip()
        if cond.count("'") % 2:
            raise PreviewError("usage", "BAD_ARGUMENT", f"--filter for {m.group(1).upper()}: unbalanced quotes in '{cond}'.")
        out.append((m.group(1).upper(), cond))
    return out


def _parse_date_filters(items: Sequence[str]) -> List[Tuple[str, str, str, str]]:
    out = []
    for it in items or []:
        m = re.match(r"^\s*([A-Za-z0-9_/]+)\.([A-Za-z0-9_/]+)\s*=\s*(\d{4}-?\d{2}-?\d{2})\s*:\s*(\d{4}-?\d{2}-?\d{2})\s*$", it)
        if not m:
            raise PreviewError("usage", "BAD_ARGUMENT", f"--date-filter needs TABLE.FIELD=FROM:TO, got '{it}'.",
                               "Example: --date-filter BKPF.BUDAT=2026-10-01:2026-10-31")
        a, b = m.group(3).replace("-", ""), m.group(4).replace("-", "")
        if a > b:
            raise PreviewError("usage", "BAD_ARGUMENT", f"--date-filter {it}: the start is after the end.")
        out.append((m.group(1).upper(), m.group(2).upper(), a, b))
    return out


def _check_limits(args: argparse.Namespace) -> None:
    for name, (lo, hi) in LIMITS.items():
        v = getattr(args, name)
        if not lo <= v <= hi:
            raise PreviewError("usage", "LIMIT_OUT_OF_RANGE", f"--{name.replace('_', '-')} must be between {lo} and {hi} "
                                                              f"(got {v}).")


def read_sql(args: argparse.Namespace) -> Tuple[str, str]:
    if args.table:
        t = args.table.upper()
        if not TABLE_NAME.match(t):
            raise PreviewError("usage", "BAD_ARGUMENT", f"'{args.table}' is not an SAP table name.")
        if not args.fields:
            raise PreviewError("usage", "BAD_ARGUMENT", "--table needs --fields.")
        cols = ", ".join(f"t.{pg_column(f.upper())}" for f in args.fields)
        return f"SELECT {cols} FROM {{{{{t}}}}} t", f"--table {t}"
    if args.sql is not None:
        return args.sql, "--sql"
    path = args.sql_file
    if path == "-":
        return sys.stdin.read(), "stdin"
    p = Path(path)
    if not p.is_absolute() and not p.exists() and (HERE / p).exists():
        p = HERE / p
    if not p.exists():
        raise PreviewError("usage", "FILE_NOT_FOUND", f"SQL file not found: {path}")
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), str(p)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), str(p)


def preview(args: argparse.Namespace, emit: Callable[[str], None]) -> Tuple[int, Dict[str, Any], List[TablePlan]]:
    t_start = time.perf_counter()
    checks: List[Dict[str, Any]] = []
    report: Dict[str, Any] = {"tool": "sap_sql_query_preview", "version": __version__, "startedAt": _now(),
                              "status": "error", "checks": checks}
    plans: List[TablePlan] = []
    sap = None
    exit_code = EXIT["unexpected"]
    audit_entry: Dict[str, Any] = {"ts": _now(), "user": getattr(args, "run_by", None) or _os_user(), "status": "error"}
    if getattr(args, "run_by", None):
        audit_entry["via"] = "portal"
    try:
        _check_limits(args)
        pctx: Optional[PipelineContext] = None
        cctx: Optional[ConnectionsContext] = None
        if args.connections_file:
            cctx = ConnectionsContext(Path(args.connections_file))
            system = cctx.system
        elif args.pipeline:
            store = Path(args.store) if args.store else ex.PICFARE_ROOT / "portal" / "backend" / "data" / "portal_store.json"
            pctx = PipelineContext(store, args.pipeline, args.date_from or "", args.date_to or "")
            system = pctx.system
            if args.system and args.system.upper() != system:
                raise PreviewError("usage", "SYSTEM_MISMATCH", f"Pipeline {args.pipeline} reads {system}, not {args.system}.")
        else:
            system = (args.system or "").upper()
            if system not in ("ECC", "HANA"):
                raise PreviewError("usage", "SYSTEM_MISSING", "Say which SAP system to read: --system ECC or --system HANA.")
        staging_schema = (args.staging_schema or (cctx.staging_schema if cctx else "")).strip().lower()
        stg_schema, stg_registry = staging_location(system, staging_schema)
        report["system"] = system
        report["stagingSchema"] = stg_schema
        report["registry"] = f"{stg_schema}.{stg_registry}"
        audit_entry["system"] = system
        audit_entry["stagingSchema"] = stg_schema

        sql_text, source = read_sql(args)
        report["source"] = source
        audit_entry["source"] = source
        maps = {k.lower(): v.upper() for k, v in _parse_kv(args.map, "--map").items()}
        params = _parse_kv(args.param, "--param")
        if pctx and "language" not in params and pctx.sel.get("language"):
            params["language"] = pctx.sel["language"]

        # SAP connection (opened only when needed: DD03L metadata or data)
        guard = Guard(args.max_seconds, args.max_calls)
        tuning = ex.Tuning(max_retries=1, retry_delay_s=2.0, rfc_timeout_s=args.timeout)
        reader_box: Dict[str, PreviewReader] = {}

        def get_reader() -> PreviewReader:
            nonlocal sap
            if "r" not in reader_box:
                if args.fake_sap:
                    from extractor.fake_sap import FakeSapConnection
                    params_ = {"ashost": os.getenv("FAKE_SAP_HOST", "fake"), "sysnr": "00", "client": "100", "user": "demo"}
                    sap = ex.SapConnection(params_, FakeSapConnection, 1, 0.0, args.timeout)
                else:
                    params_ = pctx.sap_params() if pctx else cctx.sap_params() if cctx else sap_params_from_env(system)
                    try:
                        sap = ex.SapConnection(params_, None, 2, 3.0, args.timeout)
                    except ex.ExtractionError as exc:
                        raise from_extraction_error(exc)
                reader_box["r"] = PreviewReader(sap, tuning, guard)
            return reader_box["r"]

        pg_params: Optional[Dict[str, Any]] = None
        need_pg = not (args.sap_only or args.table or args.plan) or args.check_staging
        if pctx:
            pg_params = pctx.pg_params()
        elif cctx:
            pg_params = cctx.pg_params() if (need_pg or cctx.spec.get("postgres")) else None
            if need_pg and not pg_params:
                raise PreviewError("config", "PG_CONNECTION_MISSING", "Choose a PostgreSQL connection to run the query on.")
        elif not args.fake_sap or need_pg:
            try:
                pg_params = pg_params_from_env()
            except PreviewError:
                if need_pg:
                    raise
                pg_params = None
        md = Metadata(args.metadata, system, pg_params, get_reader, checks, fake=args.fake_sap,
                      staging_schema=staging_schema)

        def staging_map(name: str) -> Optional[str]:
            low = name.lower()
            if low in maps:
                return maps[low]
            if pctx and low in pctx.by_target:
                return pctx.by_target[low]
            parts = low.split("_")
            if len(parts) < 3:
                return None
            cands = ["_".join(parts[-k:]).upper() for k in (1, 2, 3) if len(parts) - k >= 2]
            cands = [c for c in cands if TABLE_NAME.match(c)]
            md.prefetch(cands)
            for c in cands:            # shortest first: stg_sap_fi_fagl_011pc -> 011PC (no) -> FAGL_011PC
                if md.get(c) is not None:
                    return c
            return cands[0] if cands else None

        unknown_bare: List[str] = []       # names after FROM / JOIN that are no SAP table we know

        def bare_map(name: str) -> Optional[str]:
            up = name.upper()
            if not TABLE_NAME.match(up):
                return None
            md.prefetch([up])
            if md.get(up) is not None:
                return up
            unknown_bare.append(up)
            return None

        try:
            qm = parse_query(sql_text, source, params, staging_map, checks, bare_map)
        except PreviewError as exc:
            if exc.code != "NO_SAP_TABLE" or not unknown_bare:
                raise
            names = list(dict.fromkeys(unknown_bare))
            if md.mode == "registry":
                where, code = f"the metadata registry {stg_schema}.{stg_registry}", "TABLE_NOT_IN_REGISTRY"
                hint = (f"Check the table name and the system ({system}). A real SAP table that is missing must be "
                        f"added to SAP_TABLES in {registry_script(system, staging_schema)} and that script run.")
            else:
                where, code = f"the metadata registry or SAP {system}", "TABLE_NOT_IN_SAP"
                hint = f"Check the table name and the system ({system})."
            raise PreviewError("query", code, f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} not in {where}.",
                               hint, names[0])
        for n in dict.fromkeys(unknown_bare):
            checks.append({"level": "warning", "code": "NOT_AN_SAP_TABLE", "table": n,
                           "message": f"{n} is not in the metadata registry, so it is not read from SAP; the query "
                                      f"expects a PostgreSQL table or view called {n.lower()}."})
        if staging_schema:
            wrong_schema = {s for s, _t in qm.staging_refs.values() if s and s.lower().startswith("sap_stg_")
                            and s.lower() != stg_schema}
        else:
            wrong_schema = {s for s, _t in qm.staging_refs.values() if s and re.search(r"(ecc|hana)", s, re.I)
                            and system.lower() not in s.lower()}
        if wrong_schema:
            checks.append({"level": "warning", "code": "WRONG_SYSTEM",
                           "message": f"The query reads {', '.join(sorted(wrong_schema))} but the preview uses "
                                      f"{stg_schema} ({system})."})

        opts = Options(system=system, staging_schema=staging_schema, rows=args.rows, sample_rows=args.sample_rows, max_child_rows=args.max_child_rows,
                       company_codes=[c.strip() for c in (args.company_codes or "").split(",") if c.strip()],
                       plants=[c.strip() for c in (args.plants or "").split(",") if c.strip()],
                       filters=_parse_filters(args.filter), date_filters=_parse_date_filters(args.date_filter),
                       start_tables={t.strip().upper() for t in (args.start or "").split(",") if t.strip()})
        if args.where:
            if not args.table:
                raise PreviewError("usage", "BAD_ARGUMENT", "--where only works with --table; use --filter \"TABLE: ...\".")
            opts.filters.append((args.table.upper(), args.where))
        if pctx:
            opts.pipeline_chains = pctx.chains()
            opts.pipeline_filters = pctx.filters
            if not opts.company_codes and pctx.sel.get("units"):
                units = [str(u) for u in pctx.sel["units"]]
                if not any(f.get("param") == "units" for t in pctx.tables.values() for f in t.get("filters") or []):
                    opts.company_codes = units

        plans = build_plan(qm, md, opts, checks)
        if pctx:
            pipeline_column_checks(pctx, plans, checks)
        report["tables"] = [_plan_dict(p, md) for p in plans]
        report["params"] = qm.params
        emit(_plan_text(plans, md, system))

        conn = None
        target_schema = pctx.schema if pctx and pctx.schema else stg_schema
        if need_pg:
            conn = pg_connect(pg_params or {})
            staging_checks(conn, qm, plans, target_schema, pctx.tables if pctx else {}, checks)
        elif args.plan and pg_params and not args.fake_sap:
            try:
                c2 = pg_connect(pg_params)
                try:
                    staging_checks(c2, qm, plans, target_schema, pctx.tables if pctx else {}, checks)
                finally:
                    c2.close()
            except PreviewError as exc:
                checks.append({"level": "info", "code": "STAGING_NOT_CHECKED", "message": exc.message})

        if args.plan:
            report["status"] = "planned"
            exit_code = EXIT["ok"]
            if conn:
                conn.close()
            return exit_code, report, plans

        with Lock(system, not args.no_lock and not args.fake_sap):
            reader = get_reader()
            emit(f"\nReading SAP {system} (at most {opts.sample_rows} rows per starting table, "
                 f"{opts.max_child_rows} per joined table)")
            sr = SampleReader(reader, opts)
            by_name = {p.sap: p for p in plans}
            for p in plans:
                try:
                    sr.read_table(p, by_name)
                except PreviewError:
                    raise
                except ex.ExtractionError as exc:
                    raise from_extraction_error(exc, p.sap)
                emit(f"  {p.sap:<12} {len(p.rows):>6} row(s){' (capped)' if p.truncated else '':<9}  "
                     f"{p.calls} call(s)  {p.seconds:.1f}s")
            report["readFunction"] = reader.function
            emit(f"  read with {reader.function}" + (", OR syntax" if sr.syntax == "OR" else "") +
                 f"; {reader.calls} SAP call(s) in total")
            report["syntax"] = sr.syntax
            report["tables"] = [_plan_dict(p, md, opts.rows) for p in plans]
            report["rfcCalls"] = reader.calls
            audit_entry.update(rfcCalls=reader.calls, rows={p.sap: len(p.rows) for p in plans})

        if args.sap_only or args.table or conn is None:
            for p in plans:
                fields = list(dict.fromkeys(c.name for c in p.read_columns()))
                emit(f"\n{p.sap} - first {min(len(p.rows), opts.rows)} of {len(p.rows)} row(s)")
                emit(format_table(fields, [[r.get(f, "") for f in fields] for r in p.rows[:opts.rows]]))
            if args.table and plans:
                p = plans[0]
                fields = [f.upper() for f in args.fields]
                report["result"] = {"columns": [pg_column(f) for f in fields],
                                    "rows": [[r.get(f, "") for f in fields] for r in p.rows[:opts.rows]],
                                    "rowCount": len(p.rows), "rowCountCapped": p.truncated}
            report["status"] = "ok"
            exit_code = EXIT["ok"]
            return exit_code, report, plans

        emit("\nRunning the query in PostgreSQL (temporary tables, rolled back afterwards)")
        try:
            columns, rows, total, capped, secs = run_query(conn, qm, plans, opts.rows, args.pg_timeout,
                                                         stg_schema if staging_schema else "")
        finally:
            conn.close()
        result_checks(columns, rows, total, plans, opts, checks)
        report["result"] = {"columns": columns, "rows": [[_jsonable(v) for v in r] for r in rows],
                            "rowCount": total, "rowCountCapped": capped, "seconds": round(secs, 2)}
        emit(f"\nResult: {total}{'+' if capped else ''} row(s) on the sample, showing {len(rows)}\n")
        emit(format_table(columns, rows) if columns else "(no columns)")
        report["status"] = "ok"
        exit_code = EXIT["ok"]
        if args.fail_on_empty and total == 0:
            exit_code = EXIT["empty"]
        return exit_code, report, plans
    except PreviewError as exc:
        report["error"] = exc.as_dict()
        exit_code = EXIT.get(exc.kind, EXIT["unexpected"])
        audit_entry["error"] = exc.code
        return exit_code, report, plans
    except ex.ExtractionError as exc:
        err = from_extraction_error(exc)
        report["error"] = err.as_dict()
        exit_code = EXIT.get(err.kind, EXIT["unexpected"])
        audit_entry["error"] = err.code
        return exit_code, report, plans
    except Exception as exc:  # a bug or an unexpected driver error: report it, never a bare traceback
        log.debug("unexpected error", exc_info=True)
        if getattr(args, "verbose", False):
            import traceback
            traceback.print_exc()
        report["error"] = {"kind": "unexpected", "code": type(exc).__name__, "message": str(exc) or type(exc).__name__,
                           "hint": "Run again with --verbose and send the output to the developer."}
        exit_code = EXIT["unexpected"]
        audit_entry["error"] = type(exc).__name__
        return exit_code, report, plans
    finally:
        if sap is not None:
            sap.close()
        report["seconds"] = round(time.perf_counter() - t_start, 2)
        report["exitCode"] = exit_code
        audit_entry.update(status=report["status"], seconds=report["seconds"], exitCode=exit_code)
        if not getattr(args, "fake_sap", False):
            audit(audit_entry)


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def _plan_dict(p: TablePlan, md: Metadata, sample: int = 0) -> Dict[str, Any]:
    d = {"sapTable": p.sap, "aliases": p.aliases, "role": p.role,
            "chains": [{"parentTable": c.parent, "parentField": c.parent_field, "childField": c.child_field,
                        "source": c.source} for c in p.chains],
            "filters": [{"condition": c, "source": s} for c, s in p.filters],
            "columns": list(dict.fromkeys(c.name for c in p.read_columns())), "metadata": md.sources.get(p.sap, ""),
            "staging": ".".join(x for x in p.staging if x), "rowsRead": len(p.rows), "capped": p.truncated,
            "rfcCalls": p.calls, "seconds": round(p.seconds, 2)}
    if sample:
        fields = list(dict.fromkeys(c.name for c in p.read_columns()))
        d["sample"] = {"columns": fields, "rows": [[r.get(f, "") for f in fields] for r in p.rows[:sample]]}
    return d


def _plan_text(plans: List[TablePlan], md: Metadata, system: str) -> str:
    lines = [f"Plan ({system}, {len(plans)} SAP table(s))"]
    for p in plans:
        if p.role == "joined":
            how = "; ".join(f"for the {c.parent}.{c.parent_field} values -> {c.child_field} "
                            f"({'join condition' if c.source == 'join' else c.source})" for c in p.chains)
        else:
            how = "starting table" if p.role == "start" else "own sample (not linked)"
        alias = f" ({', '.join(p.aliases)})" if p.aliases else ""
        lines.append(f"  {p.sap}{alias}: {how}")
        cols = list(dict.fromkeys(c.name for c in p.read_columns()))
        lines.append(f"      fields   : {', '.join(cols)}")
        for c, s in p.filters:
            lines.append(f"      filter   : {c}   [{s}]")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python sap_sql_query_preview.py",
        description="Preview a PICFARE transformation query on a small live SAP sample, before the pipeline runs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Exit codes: 0 ok, 2 arguments, 3 query, 4 configuration, 5 SAP, 6 PostgreSQL, 7 query failed, "
               "8 safety limit, 9 empty result with --fail-on-empty.")
    src = ap.add_argument_group("what to preview (one of)")
    g = src.add_mutually_exclusive_group(required=True)
    g.add_argument("--sql-file", "-q", help="SQL file (PICFARE query or portal template); '-' reads stdin")
    g.add_argument("--sql", help="the SQL text itself")
    g.add_argument("--table", "-t", help="one SAP table (with --fields / --where), like the old script")
    src.add_argument("--fields", "-f", nargs="+", help="fields for --table")
    src.add_argument("--where", "-w", help="SAP WHERE for --table, e.g. \"SPRAS = 'E'\"")

    con = ap.add_argument_group("connection")
    con.add_argument("--system", "-s", type=str.upper, choices=["ECC", "HANA"], help="SAP system from the PICFARE .env")
    con.add_argument("--pipeline", help="portal pipeline id: its SAP source, PostgreSQL target, chains and filters")
    con.add_argument("--store", help="portal store (default portal/backend/data/portal_store.json)")
    con.add_argument("--fake-sap", action="store_true", help="demo SAP from extractor/fake_sap.py (no network)")
    con.add_argument("--run-by", help="portal user name, written to the audit log")
    con.add_argument("--staging-schema", help="staging schema and its registry, e.g. sap_stg_ups -> "
                     "sap_stg_ups.sap_ups_metadata (default: by --system)")
    con.add_argument("--connections-file", help="portal: JSON with the SAP source and PostgreSQL target (secret refs)")

    sel = ap.add_argument_group("sample")
    sel.add_argument("--rows", "-r", type=int, default=DEFAULTS["rows"], help="result rows to show (default 10, max 1000)")
    sel.add_argument("--sample-rows", type=int, default=DEFAULTS["sample_rows"],
                     help="rows read from SAP for a starting table (default 100, max 5000)")
    sel.add_argument("--max-child-rows", type=int, default=DEFAULTS["max_child_rows"],
                     help="rows read for one joined table (default 2000, max 50000)")
    sel.add_argument("--company-codes", help="BUKRS values for the starting tables, e.g. 1000,2000")
    sel.add_argument("--plants", help="WERKS values for the starting tables")
    sel.add_argument("--filter", action="append", help="TABLE: <SAP condition>, e.g. \"T001: LAND1 = 'IN'\" (repeatable)")
    sel.add_argument("--date-filter", action="append", help="TABLE.FIELD=FROM:TO, e.g. BKPF.BUDAT=2026-10-01:2026-10-31")
    sel.add_argument("--date-from", help="pipeline mode: overrides the pipeline's 'date from'")
    sel.add_argument("--date-to", help="pipeline mode: overrides the pipeline's 'date to'")
    sel.add_argument("--start", help="table(s) to start from when the plan picks the wrong one, e.g. LFB1")
    sel.add_argument("--param", action="append", help="value for a {{param}}, e.g. language=E (repeatable)")
    sel.add_argument("--map", action="append", help="staging table -> SAP table, e.g. stg_sap_x_fagl_011pc=FAGL_011PC")

    run = ap.add_argument_group("run")
    run.add_argument("--plan", action="store_true", help="check the query and show the plan; read no SAP data")
    run.add_argument("--sap-only", action="store_true", help="show the SAP sample per table; do not run the query")
    run.add_argument("--check-staging", action="store_true", help="with --plan / --sap-only: still check staging tables")
    run.add_argument("--metadata", choices=["auto", "registry", "dd03l"], default="auto",
                     help="field lists: registry first, DD03L for the rest (auto, default); "
                          "registry = never ask SAP for field lists (the portal uses this)")
    run.add_argument("--timeout", type=int, default=DEFAULTS["timeout"], help="seconds per SAP call (default 60)")
    run.add_argument("--pg-timeout", type=int, default=DEFAULTS["pg_timeout"], help="seconds for the query (default 60)")
    run.add_argument("--max-seconds", type=int, default=DEFAULTS["max_seconds"], help="whole preview (default 300)")
    run.add_argument("--max-calls", type=int, default=DEFAULTS["max_calls"], help="SAP calls (default 300)")
    run.add_argument("--no-lock", action="store_true", help="allow parallel previews against the same SAP system")
    run.add_argument("--fail-on-empty", action="store_true", help="exit 9 when the result has no rows")

    out = ap.add_argument_group("output")
    out.add_argument("--excel", "-x", action="store_true", help="also write an Excel file (result, checks, plan, samples)")
    out.add_argument("--folder", "-o", default=str(HERE / "Claude outputs" / "previews"), help="folder for the Excel file")
    out.add_argument("--json", help="write the machine-readable report to this file ('-' = stdout)")
    out.add_argument("--verbose", "-v", action="store_true", help="show the extractor's log lines")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    ap = build_parser()
    args = ap.parse_args(argv)
    to_stdout_json = args.json == "-"
    stream = sys.stderr if to_stdout_json else sys.stdout
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, stream=sys.stderr,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    if not args.verbose:
        logging.getLogger("picfare.extractor").setLevel(logging.ERROR)

    def emit(s: str) -> None:
        print(s, file=stream, flush=True)

    emit(f"SAP SQL query preview {__version__}")
    code, report, plans = preview(args, emit)

    checks = report.get("checks") or []
    if checks:
        emit("\nChecks")
        mark = {"error": "x", "warning": "!", "info": "i"}
        for c in sorted(checks, key=lambda c: {"error": 0, "warning": 1, "info": 2}.get(c.get("level"), 3)):
            emit(f"  {mark.get(c.get('level'), '-')} {c.get('message')}")
    if report.get("error"):
        e = report["error"]
        emit(f"\nERROR [{e['code']}]{' line ' + str(e['line']) if e.get('line') else ''}: {e['message']}")
        if e.get("hint"):
            emit(f"  -> {e['hint']}")

    if args.excel and report.get("status") in ("ok",):
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(str(report.get("source", "query"))).stem)[:40] or "query"
        path = Path(args.folder) / f"preview_{stem}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        try:
            write_excel(path, report, plans)
            emit(f"\nExcel: {path}")
        except PreviewError as exc:
            emit(f"\nExcel not written: {exc.message} {exc.hint}")
    if args.json:
        data = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        if to_stdout_json:
            print(data)
        else:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(data, encoding="utf-8")
            emit(f"JSON : {args.json}")
    emit(f"\nDone in {report.get('seconds', 0):.1f}s (exit {code})")
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stderr.write("\nCancelled.\n")
        sys.exit(130)
