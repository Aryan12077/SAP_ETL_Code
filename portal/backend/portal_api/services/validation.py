"""Server-side pipeline validation.

A line-by-line port of frontend src/state/validation.ts and watermark.ts.
The server result is authoritative (docs/API.md §Validation rules); keep both
copies in step when a rule changes.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from . import table_rules as rules

PG_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
PG_IDENT_MAX = 63
# TSTC-TCODE is CHAR(20); custom and namespace T-codes use / - and similar characters
SAP_TCODE = re.compile(r"^[A-Z0-9_/%\-.*&#$+]{1,20}$")
SAP_FIELD = re.compile(r"^[A-Z0-9_/]{1,30}$")
PROC = re.compile(r"^[a-z_][a-z0-9_]{0,127}$")
PREFIX = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ---------------------------------------------------------------- watermark
CREATION_NAMES = {"ERDAT", "ERSDA", "CPUDT", "AUDAT", "BEDAT", "QMDAT", "BLDAT"}
CHANGE_NAMES = {"AEDAT", "LAEDA", "UPDDT", "AEDTM", "CHANGED_ON", "LAST_CHANGED_AT"}
POSTING_NAMES = {"BUDAT"}
TIMESTAMP_DOMAINS = {"TZNTSTMPS", "TZNTSTMPL", "TIMESTAMP", "TIMESTAMPL"}


def _looks_like_timestamp(c: dict) -> bool:
    if c.get("dataType") == "UTCL":
        return True
    if c.get("domain") in TIMESTAMP_DOMAINS:
        return True
    return c.get("dataType") == "DEC" and c.get("length") in (15, 21) and bool(re.search(r"TSTMP|TIMESTAMP|TMSTMP", c["name"]))


def infer_watermark_type(c: dict) -> Optional[str]:
    t = c.get("dataType")
    if not t:
        return None
    if _looks_like_timestamp(c):
        return "timestamp"
    if t == "DATS":
        return "date"
    if t in ("INT4", "INT8"):
        return "numeric"
    if (t == "NUMC" or (t == "DEC" and (c.get("decimals") or 0) == 0)) and (c.get("length") or 0) >= 8:
        return "numeric"
    return None


def assess_watermark(c: dict) -> dict:
    reasons: list[str] = []
    inferred = infer_watermark_type(c)
    desc = (c.get("description") or "").lower()
    t = c.get("dataType")
    if not t:
        return {"column": c["name"], "suitability": "unsuitable", "inferredType": None,
                "reasons": ["No data-type metadata for this column, so it cannot be validated as a watermark."]}
    if t == "TIMS":
        return {"column": c["name"], "suitability": "unsuitable", "inferredType": None,
                "reasons": ["A time-of-day field (TIMS) repeats every day, so on its own it cannot order changes."]}
    if not inferred:
        return {"column": c["name"], "suitability": "unsuitable", "inferredType": None,
                "reasons": [f"{t} fields are not ordered by time and cannot be compared as a watermark."]}

    suitability = "good"
    if inferred == "timestamp":
        reasons.append("UTC timestamp: the most precise watermark available.")
    elif inferred == "date":
        is_creation = c["name"] in CREATION_NAMES or bool(re.search(r"created|entered|record was created", desc))
        is_change = c["name"] in CHANGE_NAMES or bool(re.search(r"change|last update|updated", desc))
        is_posting = c["name"] in POSTING_NAMES or "posting date" in desc
        if is_creation and "change" not in desc:
            suitability = "caution"
            reasons.append("Creation date: captures new records only. Changes to existing records are missed unless they fall inside the lookback window.")
        elif is_change:
            reasons.append("Change date: captures new and changed records.")
            if c["name"] == "AEDAT" and "change" not in desc:
                reasons.append("Check the field text: in some tables (e.g. EKKO) AEDAT means 'created on'.")
        elif is_posting:
            suitability = "caution"
            reasons.append("Posting date: back-dated postings fall before the watermark. Use a lookback that covers your period-close window.")
        else:
            suitability = "caution"
            reasons.append("Business date: confirm with the functional team that new and changed records always move this date forward.")
        reasons.append("Date granularity: same-day changes are re-read on every run, so keep a lookback of at least 1 day and an upsert key.")
    else:
        suitability = "caution"
        reasons.append("Numeric watermark: works only for ever-increasing numbers (e.g. document numbers). It captures inserts, not updates, and buffered number ranges can be non-sequential.")
    if c.get("isKey") and inferred == "date":
        suitability = "caution"
        reasons.append("This date is part of the primary key (validity period), so it usually describes validity rather than when a change happened.")
    return {"column": c["name"], "suitability": suitability, "inferredType": inferred, "reasons": reasons}


def watermark_type_matches(c: dict, declared: str) -> bool:
    inferred = infer_watermark_type(c)
    if not inferred:
        return False
    return declared == inferred or (declared == "numeric" and inferred == "timestamp")


# ---------------------------------------------------------------- pipeline
def validate_pipeline(p: dict, ctx: dict[str, Any], up_to_step: int = 6) -> dict:
    """p: PipelineInput (wire dict). ctx keys: capabilities, metadata{table: TableMeta|None},
    sapConnections, pgConnections, otherPipelineNames, template (the report template, optional)."""
    issues: list[dict] = []

    def add(level: str, step: int, message: str, *, table=None, field=None, hint=None):
        if step > up_to_step:
            return
        i: dict[str, Any] = {"level": level, "step": step, "message": message}
        if table:
            i["table"] = table
        if field:
            i["field"] = field
        if hint:
            i["hint"] = hint
        issues.append(i)

    caps = ctx.get("capabilities")
    name = (p.get("name") or "").strip()

    # Step 1
    if not p.get("clientId"):
        add("error", 1, "Select or create a client.", field="clientId")
    if not name:
        add("error", 1, "Pipeline name is required.", field="name")
    elif any(n.lower() == name.lower() for n in ctx.get("otherPipelineNames", [])):
        add("error", 1, f'A pipeline named "{name}" already exists for this client.', field="name")
    if not p.get("module"):
        add("error", 1, "Select a functional module.", field="module")
    if p.get("tcode") and not SAP_TCODE.match(p["tcode"]):
        add("error", 1, "T-code: up to 20 characters, upper case, no spaces or quotes.", field="tcode")
    if p.get("module") == "HR":
        add("info", 1, "The existing HR loaders read Excel files, not SAP. Use this module only for SAP HR infotype tables (PA*).", field="module")

    # Step 2
    src = p.get("source") or {}
    sap = next((c for c in ctx.get("sapConnections", []) if c["id"] == src.get("connectionId")), None)
    if not src.get("connectionId"):
        add("error", 2, "Select or save an SAP source connection.", field="source")
    elif not sap:
        add("error", 2, "The selected SAP connection no longer exists.", field="source")
    else:
        if sap["systemType"] != src.get("systemType"):
            add("error", 2, f"The connection is {sap['systemType']} but the pipeline source is {src.get('systemType')}.", field="source")
        conn = next((c for c in (caps or {}).get("sapConnectors", []) if c["value"] == sap["connectorType"]), None)
        if conn and conn["status"] != "supported":
            add("error", 2, f"{conn['label']} is not supported by the current backend.", field="source", hint=conn.get("note"))
        lt = sap.get("lastTest")
        if not lt:
            add("warning", 2, "The SAP connection has never been tested.", field="source")
        elif not lt.get("ok"):
            add("warning", 2, "The last SAP connection test failed.", field="source", hint=lt.get("message"))

    # Step 3
    tgt = p.get("target") or {}
    pg = next((c for c in ctx.get("pgConnections", []) if c["id"] == tgt.get("connectionId")), None)
    if not tgt.get("connectionId"):
        add("error", 3, "Select or save a PostgreSQL target connection.", field="target")
    elif not pg:
        add("error", 3, "The selected PostgreSQL connection no longer exists.", field="target")
    elif pg.get("lastTest") and not pg["lastTest"].get("ok"):
        add("warning", 3, "The last PostgreSQL connection test failed.", field="target", hint=pg["lastTest"].get("message"))
    if not PG_IDENTIFIER.match(tgt.get("schema") or ""):
        add("error", 3, "Schema must be a lower-case PostgreSQL identifier (a–z, 0–9, _; max 63).", field="schema")
    if "{table}" not in (tgt.get("tableNamePattern") or ""):
        add("error", 3, "The table naming pattern must contain {table}.", field="tableNamePattern")
    if not tgt.get("prefix") or not PREFIX.match(tgt["prefix"]):
        add("error", 3, "Staging prefix must start with a letter: a–z, 0–9, _ (max 30).", field="prefix")
    if tgt.get("loadProcedure") and not PROC.match(tgt["loadProcedure"]):
        add("error", 3, "Load procedure must be a plain identifier (no schema, no SQL).", field="loadProcedure")
    if not tgt.get("loadProcedure"):
        add("info", 3, "No post-load procedure: staging tables are loaded but no prc_load_* is called.", field="loadProcedure")

    # Step 4
    tables = p.get("tables") or []
    metadata = ctx.get("metadata", {})
    if not tables:
        add("error", 4, "Add at least one SAP table.")
    target_names: dict[str, str] = {}
    for t in tables:
        st, meta = t["sapTable"], metadata.get(t["sapTable"])
        sel = rules.effective_columns(t, meta)
        if not sel and not (t.get("allColumns") and not meta):
            add("error", 4, "Select at least one column.", table=st)
        for level, msg, hint in rules.table_issues(t, meta):
            add(level, 4, msg, table=st, hint=hint)
        if meta:
            known = {c["name"] for c in meta["columns"]}
            unknown = [c for c in (t.get("selectedColumns") or []) if c not in known] if not t.get("allColumns") else []
            if unknown:
                add("error", 4, f"Columns not found in metadata: {', '.join(unknown)}.", table=st)
            keys = [c["name"] for c in meta["columns"] if c.get("isKey") and c.get("dataType") != "CLNT"]
            missing = [k for k in keys if k not in sel]
            if missing and meta.get("metadataSource") != "catalogue":
                add("warning", 4, f"Key fields not selected: {', '.join(missing)}.", table=st,
                    hint="Without the full key, rows cannot be de-duplicated or joined reliably.")
            if meta.get("metadataSource") == "catalogue":
                add("warning", 4, "Only catalogue metadata (no types or lengths). Refresh metadata from SAP before activating.", table=st)
        else:
            add("warning", 4, "Metadata not loaded; column selection cannot be checked.", table=st)
        tt = t.get("targetTable") or ""
        if not PG_IDENTIFIER.match(tt):
            add("error", 4, f'Target table "{tt}" is not a valid PostgreSQL identifier (max {PG_IDENT_MAX}).', table=st)
        if tt in target_names:
            add("error", 4, f'Target table "{tt}" is also used by {target_names[tt]}.', table=st)
        target_names[tt] = st

    # Step 5
    order = {t["sapTable"]: t.get("extractionOrder", 0) for t in tables}
    masters = rules.is_masters(p)
    for t in tables:
        st, meta = t["sapTable"], metadata.get(t["sapTable"])
        cols = {c["name"]: c for c in meta["columns"]} if meta else {}
        sel = rules.effective_columns(t, meta)
        for f in t.get("filters") or []:
            if not SAP_FIELD.match(f.get("field") or ""):
                add("error", 5, f'Filter field "{f.get("field")}" is not a valid SAP field name.', table=st)
            elif meta and f["field"] not in cols:
                add("error", 5, f"Filter field {f['field']} does not exist in {st}.", table=st)
            if not f.get("param") and not f.get("values"):
                add("error", 5, f"Filter on {f.get('field')} has no value.", table=st)
            elif f.get("operator") == "BETWEEN" and not f.get("param") and (
                    len(f.get("values") or []) != 2 or not all(str(v).strip() for v in f["values"])):
                add("error", 5, f"Filter {f.get('field')} between needs two values: from, to.", table=st)

        dep = t.get("dependsOn")
        if dep:
            parent = next((x for x in tables if x["sapTable"] == dep["parentTable"]), None)
            if not parent:
                add("error", 5, f"Parent table {dep['parentTable']} is not in this pipeline.", table=st)
            else:
                if order.get(parent["sapTable"], 0) >= t.get("extractionOrder", 0):
                    add("error", 5, f"Parent {parent['sapTable']} must be extracted before {st}.", table=st,
                        hint="Reorder the tables so parents come first.")
                if dep["parentField"] not in rules.effective_columns(parent, metadata.get(parent["sapTable"])):
                    add("error", 5, f"Key {dep['parentField']} is not selected in parent {parent['sapTable']}.", table=st)
            if meta and dep["childField"] not in cols:
                add("error", 5, f"Join field {dep['childField']} does not exist in {st}.", table=st)
        elif not masters and not t.get("filters") and t.get("loadType") == "full" and t.get("extractionOrder") == 1 and len(tables) > 1:
            add("warning", 5, "Anchor table has no filters: the whole table will be read.", table=st,
                hint="Add a company code / plant filter or a date filter.")

        if t.get("loadType", "full") == "full":
            mode = next((m for m in (caps or {}).get("fullLoadModes", []) if m["value"] == (t.get("full") or {}).get("mode")), None)
            if mode and mode["status"] != "supported":
                add("warning", 5, f"{mode['label']} is not supported by the current backend yet.", table=st, hint=mode.get("note"))
            continue

        inc = t.get("incremental")
        if not inc:
            add("error", 5, "Incremental settings are missing.", table=st)
            continue
        if caps and caps["incrementalLoad"]["status"] != "supported":
            add("warning", 5, "Incremental load is not supported by the current backend yet.", table=st,
                hint=caps["incrementalLoad"].get("note"))
        merge = next((m for m in (caps or {}).get("mergeStrategies", []) if m["value"] == inc.get("mergeStrategy")), None)
        if merge and merge["status"] != "supported":
            add("warning", 5, f"{merge['label']} is not supported by the current backend yet.", table=st)
        dele = next((m for m in (caps or {}).get("deleteHandling", []) if m["value"] == inc.get("deleteHandling")), None)
        if dele and dele["status"] != "supported":
            add("warning", 5, f'Delete handling "{dele["label"]}" is not supported by the current backend yet.', table=st)

        wm = inc.get("watermarkColumn")
        if not wm:
            add("error", 5, "Select a watermark column.", table=st)
        elif meta:
            col = cols.get(wm)
            if not col:
                add("error", 5, f"Watermark {wm} does not exist in {st}.", table=st)
            else:
                a = assess_watermark(col)
                if a["suitability"] == "unsuitable":
                    add("error", 5, f"{col['name']} cannot be used as a watermark.", table=st, hint=" ".join(a["reasons"]))
                else:
                    if not watermark_type_matches(col, inc.get("watermarkType")):
                        add("error", 5, f"{col['name']} is {col.get('dataType')}({col.get('length')}); it cannot be compared as a {inc.get('watermarkType')}.",
                            table=st, hint=f'Use watermark type "{a["inferredType"]}".' if a["inferredType"] else None)
                    if a["suitability"] == "caution":
                        add("warning", 5, f"Watermark {col['name']}: {a['reasons'][0]}", table=st)
                if col["name"] not in sel:
                    add("error", 5, f"Watermark {col['name']} must also be a selected column.", table=st)
        lb = inc.get("lookbackDays")
        if not isinstance(lb, int) or isinstance(lb, bool) or lb < 0 or lb > 366:
            add("error", 5, "Lookback must be a whole number of days between 0 and 366.", table=st)
        elif lb == 0 and inc.get("watermarkType") == "date":
            add("warning", 5, "Lookback of 0 days with a date watermark misses changes made later on the same day as the last run.", table=st)
        ied = inc.get("initialExtractionDate")
        if ied and not ISO_DATE.match(ied):
            add("error", 5, "Initial extraction date must be YYYY-MM-DD.", table=st)
        if not ied and inc.get("watermarkType") != "numeric":
            add("warning", 5, "No initial extraction date: the first run reads every row of the table.", table=st)

        if inc.get("mergeStrategy") != "append":
            pk = inc.get("primaryKey") or []
            if not pk:
                add("error", 5, f"{'Upsert' if inc.get('mergeStrategy') == 'upsert' else 'Merge'} needs a primary key.", table=st)
            not_sel = [k for k in pk if k not in sel]
            if not_sel:
                add("error", 5, f"Primary-key columns not selected: {', '.join(not_sel)}.", table=st)
            if meta:
                meta_keys = [c["name"] for c in meta["columns"] if c.get("isKey") and c.get("dataType") != "CLNT"]
                missing = [k for k in meta_keys if k not in pk]
                if meta_keys and missing:
                    add("warning", 5, f"Primary key differs from the SAP key ({', '.join(meta_keys)}). Missing: {', '.join(missing)}.",
                        table=st, hint="A partial key can merge distinct SAP rows into one.")
        else:
            add("info", 5, "Append mode keeps every re-read row; re-read rows inside the lookback window will be duplicated.", table=st)
        if inc.get("deleteHandling") == "ignore":
            add("info", 5, "Rows deleted or archived in SAP will remain in PostgreSQL.", table=st)
        if dep:
            add("info", 5, f"{st} is filtered by {dep['parentTable']} keys and also has its own watermark; both conditions apply.", table=st)

    sel_ = p.get("selection") or {}
    if sel_.get("unitType", "none") != "none" and not sel_.get("units"):
        add("error", 5, f"Enter at least one {'plant' if sel_.get('unitType') == 'plant' else 'company code'}.", field="units")
    dates = rules.uses_date_window(p)
    if dates and masters:
        add("info", 5, "A filter uses the date window, so this master-data pipeline reads only the rows of that window.", field="dateFrom")
    if not dates and (sel_.get("periodSplit") or "none") != "none" and tables:
        add("info", 5, "No filter uses the date window, so every table is read once (the period split does not apply).", field="periodSplit")
    if dates and sel_.get("dateFrom") and sel_.get("dateTo") and sel_["dateFrom"] > sel_["dateTo"]:
        add("error", 5, "Selection 'date from' is after 'date to'.", field="dateFrom")
    sched = p.get("schedule") or {}
    if caps and caps["scheduling"]["status"] != "supported" and sched.get("frequency", "manual") != "manual":
        add("warning", 5, "Scheduled execution is not available in the current backend; runs must be started manually.",
            field="schedule", hint=caps["scheduling"].get("note"))

    # Load mode: incremental (changed documents)
    for level, msg, table, fld, hint in rules.load_issues(p, metadata):
        add(level, 5, msg, table=table, field=fld, hint=hint)

    # Report template the pipeline was built from (warnings only)
    for level, step, msg, table, hint in rules.template_issues(p, ctx.get("template"), metadata):
        add(level, step, msg, table=table, hint=hint)

    errors = any(i["level"] == "error" for i in issues)
    planned_only = any(i["level"] == "warning" and re.search(r"not supported by the current backend|not available in the current backend", i["message"]) for i in issues)
    catalogue_only = any("Only catalogue metadata" in i["message"] for i in issues)
    return {
        "valid": not errors,
        "activatable": not errors and not planned_only and not catalogue_only,
        "issues": issues,
        "source": "server",
        "checkedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
