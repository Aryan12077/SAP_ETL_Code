"""Text helpers for transformation SQL: placeholders, safety checks, column detection.

Placeholders in a template or a transformation step:

    {{MARA}}        an SAP table  -> the staging table that holds it, e.g. "sap_stg_hana"."stg_sap_mm_mara"
    {{language}}    a parameter   -> a quoted SQL literal, e.g. 'E'

Upper-case names are SAP tables, lower-case names are parameters. Everything else is plain PostgreSQL.
The user writes ONE SELECT (or WITH ... SELECT); the portal builds the table or view around it.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Set, Tuple

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_/]+)\s*\}\}")
# the same, optionally wrapped in single quotes: '{{day}}' and {{day}} render alike
QUOTED_PLACEHOLDER = re.compile(r"(?:(')\{\{\s*([A-Za-z0-9_/]+)\s*\}\}'|\{\{\s*([A-Za-z0-9_/]+)\s*\}\})")
TABLE_NAME = re.compile(r"^[A-Z0-9_/]{1,30}$")
PARAM_NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

# Staging table references in the existing PICFARE queries, e.g.
#   "sap_stg_hana"."stg_sap_MM_mara"   sap_stg_hana."stg_sap_customer_master_kna1"   stg_sap_iw39_eqkt
_STAGING_REF = re.compile(
    r'(?:"?sap_stg_(?:hana|ecc)"?\s*\.\s*)?(?:"(stg_sap_[A-Za-z0-9_]+)"|\b(stg_sap_[A-Za-z0-9_]+)\b)')

# Statements a transformation may not contain (checked outside strings and comments).
_FORBIDDEN_START = ("insert", "update", "delete", "merge", "drop", "alter", "create", "truncate", "grant", "revoke",
                    "copy", "call", "do", "vacuum", "analyze", "reindex", "cluster", "lock", "comment", "refresh",
                    "listen", "notify", "set", "reset", "execute", "prepare", "deallocate", "import", "begin",
                    "commit", "rollback", "savepoint", "release", "discard", "security", "load")
_DML_IN_CTE = re.compile(r"\bas\s*(?:not\s+)?(?:materialized\s*)?\(\s*(insert|update|delete|merge)\b", re.I)
_SIDE_EFFECTS = re.compile(r"\b(pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_rotate_logfile|"
                           r"lo_import|lo_export|dblink\w*|pg_read_server_files|pg_write_server_files|"
                           r"pg_sleep|set_config)\s*\(", re.I)


def strip_code(sql: str) -> str:
    """The SQL with comments removed and string literals blanked (keeps positions roughly, not exactly)."""
    out: List[str] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        elif c == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'" and j + 1 < n and sql[j + 1] == "'":
                    j += 2
                    continue
                if sql[j] == "'":
                    break
                j += 1
            out.append("''")
            i = j + 1
        elif c == '"':
            j = sql.find('"', i + 1)
            j = n - 1 if j < 0 else j
            out.append(sql[i:j + 1])
            i = j + 1
        elif c == "$":
            m = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if m:
                tag = m.group(0)
                j = sql.find(tag, i + len(tag))
                i = n if j < 0 else j + len(tag)
                out.append("''")
            else:
                out.append(c)
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def body_of(sql: str) -> str:
    """The statement without trailing semicolons and trailing comments (the PICFARE files end with notes)."""
    s = sql.rstrip()
    while True:
        code = strip_code(s).rstrip()
        if code.endswith(";"):
            # cut at the last semicolon of the code part: find it in the original text from the right
            idx = s.rfind(";")
            s = s[:idx].rstrip()
            continue
        break
    return s


def check_select(sql: str) -> List[Dict[str, str]]:
    """Problems that stop a transformation from being saved or run. Empty list = fine."""
    issues: List[Dict[str, str]] = []
    body = body_of(sql or "")
    code = strip_code(body).strip()
    if not code:
        return [{"code": "EMPTY", "message": "Write a SELECT statement."}]
    if ";" in code:
        issues.append({"code": "MULTIPLE_STATEMENTS",
                       "message": "Only one statement is allowed. Remove the semicolons inside the query."})
    first = re.match(r"\(*\s*([A-Za-z]+)", code)
    word = first.group(1).lower() if first else ""
    if word not in ("select", "with", "values", "table"):
        issues.append({"code": "NOT_A_SELECT",
                       "message": f"A transformation is one SELECT (or WITH … SELECT); it starts with {word.upper() or '?'}.",
                       })
    if word in _FORBIDDEN_START:
        issues[-1]["message"] = (f"{word.upper()} statements are not allowed. Write a SELECT; the portal creates and "
                                 "fills the report table itself.")
    m = _DML_IN_CTE.search(code)
    if m:
        issues.append({"code": "DATA_MODIFYING_CTE",
                       "message": f"{m.group(1).upper()} inside WITH is not allowed: transformations only read data."})
    m = _SIDE_EFFECTS.search(code)
    if m:
        issues.append({"code": "FUNCTION_NOT_ALLOWED", "message": f"The function {m.group(1)}() is not allowed here."})
    if re.search(r"\binto\s+(?:temp|temporary|unlogged)?\s*(?:table\s+)?[A-Za-z_\"]", code, re.I) and \
            re.search(r"\bselect\b[^;]*\binto\b", code, re.I | re.S) and not re.search(r"\binsert\s+into\b", code, re.I):
        issues.append({"code": "SELECT_INTO", "message": "SELECT … INTO creates a table; leave INTO out."})
    return issues


def placeholders(sql: str) -> Tuple[List[str], List[str]]:
    """(SAP tables, parameters) used in the SQL, in first-use order."""
    tables: List[str] = []
    params: List[str] = []
    for m in PLACEHOLDER.finditer(strip_comments_only(sql)):
        name = m.group(1)
        if TABLE_NAME.match(name) and not name.islower():
            if name not in tables:
                tables.append(name)
        elif PARAM_NAME.match(name):
            if name not in params:
                params.append(name)
    return tables, params


def strip_comments_only(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--[^\n]*", "", sql)


def detect_columns(sql: str) -> Dict[str, Dict[str, object]]:
    """Columns the SQL reads from each SAP table: {TABLE: {"columns": [...], "star": bool}}.

    Heuristic, good for the PICFARE queries: finds `{{MARA}} mara` / `{{MARA}} AS m` aliases and every
    `alias.column` after them, plus `SELECT *` / bare columns in a single-table SELECT.
    """
    text = strip_comments_only(sql)
    out: Dict[str, Dict[str, object]] = {}
    aliases: Dict[str, List[str]] = {}      # an alias may be reused for different tables in different CTEs
    for m in re.finditer(r"\{\{\s*([A-Z0-9_/]+)\s*\}\}(?:\s+(?:AS\s+)?([A-Za-z_][A-Za-z0-9_]*))?", text, re.I):
        t = m.group(1)
        if not TABLE_NAME.match(t):
            continue
        out.setdefault(t, {"columns": [], "star": False})
        a = m.group(2)
        reserved = {"on", "where", "join", "left", "right", "inner", "outer", "full", "cross", "group", "order",
                    "limit", "union", "having", "using", "lateral", "natural", "window", "except", "intersect"}
        if a and a.lower() not in reserved:
            aliases.setdefault(a.lower(), [])
            if t not in aliases[a.lower()]:
                aliases[a.lower()].append(t)
    for alias, ts in aliases.items():
        for cm in re.finditer(r"\b" + re.escape(alias) + r"\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_/]*)\"?", text, re.I):
            c = cm.group(1).lower()
            for t in ts:
                if c != "*" and c not in out[t]["columns"]:
                    out[t]["columns"].append(c)
        if re.search(r"\b" + re.escape(alias) + r"\s*\.\s*\*", text, re.I):
            for t in ts:
                out[t]["star"] = True
    # the placeholder itself used as qualifier:  {{FAGL_011PC}}.versn
    for m in re.finditer(r"\{\{\s*([A-Z0-9_/]+)\s*\}\}\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_/]*|\*)\"?", text, re.I):
        t, c = m.group(1), m.group(2).lower()
        if t in out:
            if c == "*":
                out[t]["star"] = True
            elif c not in out[t]["columns"]:
                out[t]["columns"].append(c)
    # SELECT * FROM {{X}} without alias
    for m in re.finditer(r"select\s+\*[^;]*?from\s+\{\{\s*([A-Z0-9_/]+)\s*\}\}", text, re.I | re.S):
        if m.group(1) in out:
            out[m.group(1)]["star"] = True
    # single-table CTEs like  SELECT DISTINCT ON (kunnr) kunnr, vkorg … FROM {{KNVV}}  (no alias)
    for m in re.finditer(r"select\s+(.*?)\s+from\s+\{\{\s*([A-Z0-9_/]+)\s*\}\}\s*(?:as\s+)?([A-Za-z_][A-Za-z0-9_]*)?",
                         text, re.I | re.S):
        cols_txt, t, alias = m.group(1), m.group(2), m.group(3)
        if t not in out or "{{" in cols_txt or (alias and alias.lower() not in _NOT_ALIAS):
            continue
        for w in re.findall(r"(?<![.\w'])([a-z_][a-z0-9_]*)(?![\w(.'])", cols_txt):
            if w in _SQL_WORDS:
                continue
            if w not in out[t]["columns"]:
                out[t]["columns"].append(w)
        # WHERE / GROUP BY / ORDER BY of the same statement: up to the parenthesis that closes the
        # CTE or subquery (nested parentheses such as COALESCE(trim(x), '') are skipped over)
        tail = _statement_tail(text, m.start(3) if alias else m.end())   # "alias" may be WHERE / UNION
        for w in re.findall(r"(?<![.\w'])([a-z_][a-z0-9_]*)(?![\w(.'])", tail):
            if w not in _SQL_WORDS and w not in out[t]["columns"]:
                out[t]["columns"].append(w)
    return out


def _statement_tail(text: str, start: int, limit: int = 3000) -> str:
    """Text after `FROM {{X}}` up to the end of that SELECT: the closing parenthesis of its CTE or
    subquery, a top-level UNION / EXCEPT / INTERSECT, a ';' or the end. String literals are blanked."""
    depth, i, end = 0, start, min(len(text), start + limit)
    while i < end:
        ch = text[i]
        if ch == "'":
            j = text.find("'", i + 1)
            i = end if j < 0 else j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                break
        elif ch == ";" and depth == 0:
            break
        elif depth == 0 and re.match(r"(?i)\b(union|except|intersect)\b", text[i:i + 10]) and \
                (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
            break
        i += 1
    return re.sub(r"'[^']*'", "''", text[start:i])


# words that can follow  FROM {{X}}  without being an alias of it
_NOT_ALIAS = {"where", "order", "group", "limit", "union", "except", "intersect", "having", "window", "offset",
              "join", "left", "right", "inner", "full", "cross", "natural", "on", "using", "fetch", "for"}

_SQL_WORDS = set("""select distinct on as from where and or not null is in case when then else end coalesce trim
nullif cast integer int text numeric date order by group having limit offset left right inner outer join cross
full union all asc desc lateral true false like ilike between exists any some interval varchar char upper lower
substring position replace round power max min sum count avg row_number over partition with recursive values
filter extract year month day current_date current_timestamp make_date generate_series least greatest y x
boolean bigint smallint double precision real string_agg array_agg concat length to_char to_date to_number
""".split())


def convert_staging_refs(sql: str, known_tables: Optional[Iterable[str]] = None) -> Tuple[str, List[str], List[str]]:
    """Replace hardcoded staging table names with {{TABLE}} placeholders.

    "sap_stg_hana"."stg_sap_MM_mara" -> {{MARA}};   stg_sap_customer_master_kna1 -> {{KNA1}}
    The SAP table is the part after the last underscore. Returns (sql, tables converted, names left alone).
    """
    known = {t.upper() for t in known_tables} if known_tables else None
    converted: List[str] = []
    skipped: List[str] = []

    def repl(m: "re.Match[str]") -> str:
        name = m.group(1) or m.group(2)
        table = name.rsplit("_", 1)[-1].upper()
        if not TABLE_NAME.match(table) or (known is not None and table not in known):
            skipped.append(name)
            return m.group(0)
        if table not in converted:
            converted.append(table)
        return "{{" + table + "}}"

    out = _STAGING_REF.sub(repl, sql)
    return out, converted, skipped


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def quote_literal(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def render(sql: str, tables: Dict[str, Tuple[str, str]], params: Dict[str, object]) -> str:
    """Replace placeholders. `tables` maps SAP table -> (schema, staging table); unknown names stay as they are."""
    def repl(m: "re.Match[str]") -> str:
        quoted = m.group(1) is not None
        name = m.group(2) or m.group(3)
        if TABLE_NAME.match(name) and not name.islower():
            if name not in tables:
                return m.group(0)          # reported as missing before anything runs
            schema, table = tables[name]
            ident = f"{quote_ident(schema)}.{quote_ident(table)}"
            return f"'{ident}'" if quoted else ident
        if name not in params:
            return m.group(0)
        value = quote_literal(params[name])
        if quoted:
            # '{{day}}' written by hand: the quotes are already there, so insert the escaped text only
            # (otherwise the value would be quoted twice: ''20261201'' → syntax error).
            if value == "NULL":
                return "NULL"
            return value if value.startswith("'") else f"'{value}'"
        return value
    return QUOTED_PLACEHOLDER.sub(repl, sql)


def valid_ident(name: str) -> bool:
    return bool(IDENT.match(name or ""))


def set_of(*cols: Iterable[str]) -> Set[str]:
    return {c.lower() for group in cols for c in group}
