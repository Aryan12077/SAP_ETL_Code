"""Table rules shared with the wizard (frontend src/state/tableRules.ts) and the extractor.

Row width and RFC passes use the extractor's own formulas (Column.out_width, plan_chunks,
MAX_BUFFER_WIDTH 480), so the warning matches what a run really does.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: RFC_READ_TABLE cannot return these types; "Entire table" leaves them out
UNREADABLE_TYPES = frozenset({"STRG", "RSTR", "SSTR", "GEOM", "LCHR", "LRAW"})
RFC_BUDGET = 480
RFC_LIMIT = 512
WIDE_PASSES = 3

PERSONAL_TABLES = {
    "KNA1": "customer names, addresses, phone and tax numbers",
    "LFA1": "vendor names, addresses, phone and tax numbers",
    "KNBK": "customer bank accounts",
    "LFBK": "vendor bank accounts",
    "KNVK": "contact persons",
    "ADRC": "addresses",
    "ADRP": "names of persons",
    "ADR2": "phone numbers",
    "ADR3": "fax numbers",
    "ADR6": "e-mail addresses",
    "BUT000": "business partner names and birth dates",
    "BUT0BK": "business partner bank accounts",
    "BNKA": "bank master data",
    "USR02": "SAP user logon data (password hashes)",
    "USR21": "SAP user to person assignment",
}
PERSONAL_FIELDS = {
    "BANKN": "bank account", "BANKL": "bank key", "IBAN": "IBAN", "BKREF": "bank reference", "KOINH": "account holder",
    "STCD1": "tax number", "STCD2": "tax number", "STCD3": "tax number", "STCD4": "tax number", "STCD5": "tax number",
    "STCEG": "VAT number", "TELF1": "phone", "TELF2": "phone", "TELFX": "fax", "TELBX": "telebox",
    "TEL_NUMBER": "phone", "FAX_NUMBER": "fax", "SMTP_ADDR": "e-mail", "GBDAT": "birth date", "PERID": "personal ID",
    "NACHN": "surname", "VORNA": "first name", "NAME_LAST": "surname", "NAME_FIRST": "first name",
    "BIRTHDT": "birth date", "BCODE": "password hash", "PASSCODE": "password hash", "PWDSALTEDHASH": "password hash",
}
_HR_INFOTYPE = re.compile(r"^PA\d{4}$")


def is_masters(p: Dict[str, Any]) -> bool:
    return p.get("module") == "Masters"


def uses_date_window(p: Dict[str, Any]) -> bool:
    return any(f.get("param") in ("dateFrom", "dateTo") for t in p.get("tables") or [] for f in t.get("filters") or [])


def readable_columns(meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [c for c in meta.get("columns") or [] if (c.get("dataType") or "") not in UNREADABLE_TYPES]


def effective_columns(t: Dict[str, Any], meta: Optional[Dict[str, Any]]) -> List[str]:
    if t.get("allColumns") and meta:
        return [c["name"] for c in readable_columns(meta)]
    return list(t.get("selectedColumns") or [])


def out_width(c: Dict[str, Any]) -> int:
    t = c.get("dataType") or "CHAR"
    n = c.get("length")
    n = 255 if n is None else int(n)
    if t in ("DEC", "CURR", "QUAN"):
        return n + n // 3 + 3
    if t == "FLTP":
        return 24
    return {"INT1": 3, "INT2": 6, "INT4": 11, "INT8": 20, "DATS": 8, "TIMS": 6}.get(t, max(n, 1))


def rfc_passes(meta: Dict[str, Any], columns: Iterable[str], budget: int = RFC_BUDGET) -> Tuple[float, int]:
    """(RFC calls per key window, row width in bytes) as extractor.plan_chunks plans them."""
    by_name = {c["name"]: c for c in meta.get("columns") or []}
    keys = [c for c in meta.get("columns") or [] if c.get("isKey")]
    read: Dict[str, Dict[str, Any]] = {c["name"]: c for c in keys}
    for n in columns:
        if n in by_name:
            read.setdefault(n, by_name[n])
    row_w = sum(out_width(c) + 1 for c in read.values())
    if row_w <= budget:
        return 1, row_w
    key_w = sum(out_width(c) + 1 for c in keys)
    if not keys or key_w >= budget:
        return math.inf, row_w
    passes, w, cur = 0, key_w, 0
    for c in (c for c in read.values() if not c.get("isKey")):
        cw = out_width(c) + 1
        if cur and w + cw > budget:
            passes, w, cur = passes + 1, key_w + cw, 1
        else:
            w, cur = w + cw, cur + 1
    if cur or not passes:
        passes += 1
    return passes, row_w


def personal_data(sap_table: str, columns: Iterable[str]) -> Optional[Dict[str, Any]]:
    note = PERSONAL_TABLES.get(sap_table) or ("HR infotype data about employees" if _HR_INFOTYPE.match(sap_table) else None)
    fields = [c for c in columns if c in PERSONAL_FIELDS]
    if not note and not fields:
        return None
    return {"tableNote": note, "fields": fields}


def table_issues(t: Dict[str, Any], meta: Optional[Dict[str, Any]]) -> List[Tuple[str, str, Optional[str]]]:
    """(level, message, hint) for step 4: Entire table, wide table, personal data. Same texts as the wizard."""
    out: List[Tuple[str, str, Optional[str]]] = []
    cols = effective_columns(t, meta)
    if t.get("allColumns") and meta:
        skipped = len(meta.get("columns") or []) - len(cols)
        out.append(("info", f"Entire table: all {len(cols)} columns, including fields SAP adds later once the metadata "
                            f"script has been rerun.{f' {skipped} long-text / string field(s) cannot be read over RFC and are left out.' if skipped else ''}",
                    None))
    if meta and any(c.get("dataType") for c in meta.get("columns") or []):
        passes, row_w = rfc_passes(meta, cols)
        if passes != math.inf and passes >= WIDE_PASSES:
            tail = ("Turn off “Entire table” and pick the columns the reports need, if extraction time matters."
                    if t.get("allColumns") else "Deselect columns the reports do not need, if extraction time matters.")
            out.append(("warning", f"Wide table: about {row_w:,} bytes per row, so SAP is read in {int(passes)} passes per "
                                   f"block of rows (one RFC call holds {RFC_LIMIT} bytes).",
                        "Each pass reads the key columns again. " + tail))
    pd = personal_data(t["sapTable"], cols)
    if pd:
        parts = [pd["tableNote"]] if pd["tableNote"] else []
        if pd["fields"]:
            parts.append("selected fields " + ", ".join(f"{f} ({PERSONAL_FIELDS[f]})" for f in pd["fields"]))
        out.append(("warning", f"Personal data: {'; '.join(parts)}.",
                    "Staging tables are not masked." + (" “Entire table” copies every personal field." if t.get("allColumns") else "")
                    + " Extract only the fields the reports need and limit who can read the staging schema."))
    return out


# ---------------------------------------------------------------------------------------- report templates
def staging_name(sap_field: str) -> str:
    """Staging column name of an SAP field (as the extractor writes it)."""
    return re.sub(r"[/-]", "_", sap_field.lower())


def template_columns(tpl_table: Dict[str, Any], meta: Optional[Dict[str, Any]]) -> List[str]:
    """SAP field names the template reads from one table, in metadata order. Names the SQL detector found that
    are not fields of the table (CTE columns, aliases) are dropped; without metadata nothing can be matched."""
    wanted = {c.lower() for c in tpl_table.get("columns") or []}
    return [c["name"] for c in (meta or {}).get("columns") or [] if staging_name(c["name"]) in wanted]


def template_issues(p: Dict[str, Any], tpl: Optional[Dict[str, Any]], metadata: Dict[str, Any]
                    ) -> List[Tuple[str, int, str, Optional[str], Optional[str]]]:
    """(level, step, message, table, hint) for a pipeline built from a report template. Never errors: the
    transformation check is the real gate, and a table may come from another pipeline of the client."""
    if not tpl:
        return []
    out: List[Tuple[str, int, str, Optional[str], Optional[str]]] = []
    name = tpl.get("report") or tpl.get("name") or "The template"
    system = (p.get("source") or {}).get("systemType")
    if system and tpl.get("systems") and system not in tpl["systems"]:
        out.append(("warning", 2, f"“{name}” is written for {' and '.join(tpl['systems'])}, not {system}.", None,
                    "Pick the other source system, or another report in step 1."))
        return out
    tables = {t["sapTable"]: t for t in p.get("tables") or []}
    for tt in tpl.get("tables") or []:
        t = tables.get(tt["name"])
        if not t:
            out.append(("warning", 4, f"“{name}” reads {tt['name']}, which this pipeline does not extract.", None,
                        "Add it here, unless another pipeline of this client already extracts it."))
            continue
        meta = metadata.get(tt["name"])
        if tt.get("star") and not t.get("allColumns"):
            out.append(("info", 4, f"“{name}” reads every column of {tt['name']} (SELECT *).", tt["name"],
                        "Switch the table to “Entire table” so new SAP fields reach the report too."))
        if t.get("allColumns") or not meta:
            continue
        sel = set(t.get("selectedColumns") or [])
        missing = [c for c in template_columns(tt, meta) if c not in sel]
        if missing:
            out.append(("warning", 4, f"“{name}” uses {len(missing)} column{'s' if len(missing) > 1 else ''} of "
                                      f"{tt['name']} that {'are' if len(missing) > 1 else 'is'} not selected: "
                                      f"{', '.join(missing)}.", tt["name"],
                        "The report step will fail on missing columns. Tick them again, or use Entire table."))
    for f in tpl.get("pipelineFilters") or []:
        t = tables.get(f["table"])
        if not t:
            continue
        want = sorted(f.get("values") or [])
        if not any(x.get("field") == f["field"] and sorted(x.get("values") or []) == want for x in t.get("filters") or []):
            out.append(("warning", 5, f"{f['table']}: “{name}” expects {f['field']} "
                                      f"{'= ' + want[0] if len(want) == 1 else 'in ' + ', '.join(want)}.", f["table"],
                        f.get("reason")))
    return out


# ---------------------------------------------------------------- incremental (changed documents)
SAP_NAME = re.compile(r"^[A-Z0-9_/]{1,30}$")
DATE_PARAMS = ("dateFrom", "dateTo")


def load_of(p: Dict[str, Any]) -> Dict[str, Any]:
    return p.get("load") or {"mode": "full"}


def is_incremental(p: Dict[str, Any]) -> bool:
    return (load_of(p).get("mode") or "full") == "incremental"


def ordered_tables(p: Dict[str, Any]) -> List[Dict[str, Any]]:
    return sorted(p.get("tables") or [], key=lambda t: t.get("extractionOrder", 0))


def key_family(p: Dict[str, Any]) -> Tuple[set, set]:
    """Same rule as the extractor: the first table and every table key-chained to it are replaced document by
    document; (table, field) pairs that carry the document key itself."""
    tables = ordered_tables(p)
    if not tables:
        return set(), set()
    anchor, key = tables[0]["sapTable"], (load_of(p).get("documentKey") or "").upper()
    family, doc = {anchor}, {(anchor, key)}
    for t in tables[1:]:
        dep = t.get("dependsOn")
        if dep and dep.get("parentTable") in family:
            family.add(t["sapTable"])
            if (dep["parentTable"], dep.get("parentField")) in doc:
                doc.add((t["sapTable"], dep.get("childField")))
    return family, doc


def table_role(p: Dict[str, Any], sap_table: str) -> str:
    """'anchor' | 'document' (rows replaced per changed document) | 'related' (rows of the values the changed
    documents use) | 'full' (outside the key chain: reloaded on every run)."""
    tables = ordered_tables(p)
    if not tables:
        return "full"
    if tables[0]["sapTable"] == sap_table:
        return "anchor"
    family, doc = key_family(p)
    if sap_table not in family:
        return "full"
    return "document" if any(t == sap_table for t, _ in doc) else "related"


def load_issues(p: Dict[str, Any], metadata: Dict[str, Any]) -> List[Tuple[str, str, Optional[str], Optional[str], Optional[str]]]:
    """(level, message, table, field, hint) for the pipeline's load mode; step 5."""
    out: List[Tuple[str, str, Optional[str], Optional[str], Optional[str]]] = []
    if not is_incremental(p):
        return out
    tables = ordered_tables(p)
    if not tables:
        return out
    load = load_of(p)
    anchor = tables[0]
    a_meta = metadata.get(anchor["sapTable"])
    key = (load.get("documentKey") or "").upper()
    if not key:
        out.append(("error", f"Choose the document key of {anchor['sapTable']} (e.g. VBELN).", None, "documentKey",
                    "Changed documents are found by this key and replaced in staging."))
    elif a_meta and not any(c["name"] == key for c in a_meta.get("columns") or []):
        out.append(("error", f"{key} is not a field of {anchor['sapTable']}.", None, "documentKey", None))
    elif a_meta and key not in effective_columns(anchor, a_meta):
        out.append(("error", f"The document key {key} must be a selected column of {anchor['sapTable']}.", None,
                    "documentKey", "Tick it in step 4."))
    signals = load.get("signals") or []
    if not signals:
        out.append(("error", "Add at least one change signal (for example created on / changed on of the first table).",
                    None, "signals", "“Suggest signals” fills in the usual ones for the first table."))
    for s in signals:
        tbl, df, kf = (s.get("table") or "").upper(), (s.get("dateField") or "").upper(), (s.get("keyField") or "").upper()
        name = f"{tbl or '?'}.{df or '?'}"
        if not (SAP_NAME.match(tbl) and SAP_NAME.match(df) and SAP_NAME.match(kf)):
            out.append(("error", f"Change signal {name}: table, date field and key field are required.", None, "signals", None))
            continue
        meta = metadata.get(tbl)
        if meta is None:
            if s.get("optional"):
                out.append(("info", f"Change signal {name}: {tbl} is not in the metadata registry; it is skipped when "
                                    "it cannot be read.", None, "signals", None))
            else:
                out.append(("warning", f"Change signal {name}: {tbl} is not in the metadata registry, so the run will "
                                       "fail.", None, "signals", f"Add {tbl} to SAP_TABLES and rerun the metadata "
                                                                 "script, or mark the signal optional."))
            continue
        cols = {c["name"]: c for c in meta.get("columns") or []}
        for f in (df, kf):
            if f not in cols:
                out.append(("warning" if s.get("optional") else "error",
                            f"Change signal {name}: {f} is not a field of {tbl}.", None, "signals", None))
        if df in cols and cols[df].get("dataType") != "DATS":
            out.append(("warning", f"Change signal {name}: {df} is {cols[df].get('dataType')}, not a date (DATS).", None,
                        "signals", "The signal compares it with a date YYYYMMDD."))
        for c in s.get("conditions") or []:
            if c.get("field") and c["field"].upper() not in cols:
                out.append(("error", f"Change signal {name}: condition field {c['field']} is not a field of {tbl}.",
                            None, "signals", None))
    lb, mx = load.get("lookbackDays", 2), load.get("maxDocuments", 100000)
    if not isinstance(lb, int) or isinstance(lb, bool) or not 0 <= lb <= 365:
        out.append(("error", "Lookback must be 0–365 days.", None, "lookbackDays", None))
    elif lb == 0:
        out.append(("warning", "A lookback of 0 days misses changes made after the last run on the same day.", None,
                    "lookbackDays", "Two days is a safe default; re-read documents are replaced, never duplicated."))
    if not isinstance(mx, int) or isinstance(mx, bool) or mx < 1:
        out.append(("error", "The document limit must be a positive number.", None, "maxDocuments", None))
    family, _ = key_family(p)
    for t in tables:
        st = t["sapTable"]
        if t.get("loadType") == "incremental":
            out.append(("error", f"{st}: per-table incremental settings cannot be combined with the pipeline's "
                                 "incremental load.", st, None, "Set the table back to a full load."))
        if st != anchor["sapTable"] and any(f.get("param") in DATE_PARAMS for f in t.get("filters") or []):
            out.append(("error", f"{st}: only the first table may filter by the date window in an incremental pipeline.",
                        st, None, "Remove the date filter, or chain the table by key."))
        if st not in family:
            out.append(("info", f"{st} is not key-chained to {anchor['sapTable']}: it is reloaded in full on every run.",
                        st, None, None))
    if not any(f.get("param") in DATE_PARAMS for f in anchor.get("filters") or []):
        out.append(("info", f"{anchor['sapTable']} has no date filter: the first (full) load reads every document in "
                            "scope.", None, "load", None))
    if ((p.get("target") or {}).get("loadProcedure") or "").strip():
        out.append(("warning", "The load procedure is called after every incremental run, when staging holds all "
                               "documents with the changed ones replaced.", None, "load",
                    "Make sure the procedure rebuilds (or deletes and re-inserts by document) instead of appending."))
    return out
