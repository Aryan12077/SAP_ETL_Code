"""Transformations: SQL steps that run inside PostgreSQL after a pipeline's extraction.

    Pipeline run  ->  Extract (generic extractor, staging tables)  ->  Transform (these steps, in order)
                                                                    ->  Publish (report tables / views)

* A STEP belongs to one pipeline: one SELECT -> one report table (rebuilt each run) or view.
  The SELECT may use {{SAPTABLE}} placeholders (resolved to the staging tables that hold those SAP tables)
  and {{param}} placeholders (resolved to literals).
* A TEMPLATE is a reusable step (the PICFARE query library): SQL with placeholders + parameters.
  A step made from a template keeps its own copy of the SQL, pinned to the template version.

Safety
* Only one SELECT / WITH … SELECT is accepted (sqltext.check_select).
* Preview runs in a READ ONLY transaction with a statement timeout and a row limit; it is always rolled back.
* A table step builds  <table>__build, checks the unique key, then swaps it in, all in one transaction:
  if anything fails the previous report table stays as it was.
* Report tables may go into any schema, the staging schemas included, but never over a staging table
  (a pipeline's target table), the metadata registry or portal_load_state, and never over an existing table
  or view the portal did not build itself (checked at run time from the table comment).
"""
from __future__ import annotations

import datetime as dt
import decimal
import logging
import os
import re
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ..errors import ApiError, not_found
from ..repository import Repository
from . import sqltext as st
from .common import new_id, now

log = logging.getLogger("portal_api.transforms")

PREVIEW_ROWS = 100
PORTAL_MARK = "Built by the SAP Integration Portal"   # table / view comment; only marked objects are replaced
PREVIEW_TIMEOUT_MS = int(os.getenv("PORTAL_PREVIEW_TIMEOUT_S", "30")) * 1000
RUN_TIMEOUT_MS = int(os.getenv("PORTAL_TRANSFORM_TIMEOUT_S", "1800")) * 1000
HISTORY_KEEP = 20
MODULES = ("Masters", "Sales", "Purchase", "Inventory", "Finance", "Production", "Maintenance", "HR", "Other")


# =============================================================================================== SQL gateway
class SqlGateway(ABC):
    """Runs transformation SQL on a pipeline's PostgreSQL target."""

    @abstractmethod
    def connect(self, params: Dict[str, Any]):
        """A DB-API connection (psycopg2). Raises ApiError when the database cannot be reached."""


class Psycopg2SqlGateway(SqlGateway):
    def __init__(self, picfare_root: Path):
        self._root = picfare_root

    def connect(self, params: Dict[str, Any]):
        from ..gateways import legacy
        try:
            pg = legacy.psycopg2(self._root)
        except Exception as exc:
            raise ApiError(503, "DRIVER_UNAVAILABLE", f"psycopg2 could not be loaded: {exc}") from exc
        try:
            return pg.connect(connect_timeout=10, application_name="picfare_portal_transform", **params)
        except pg.OperationalError as exc:
            msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            raise ApiError(503, "TARGET_UNREACHABLE", f"Cannot reach the PostgreSQL target: {msg}",
                           "Test the pipeline's PostgreSQL connection on the Connections page.") from exc


class NoSqlGateway(SqlGateway):
    """Demo mode without a database: previews and runs explain that they need PostgreSQL."""

    def connect(self, params: Dict[str, Any]):
        raise ApiError(503, "PREVIEW_UNAVAILABLE", "Demo mode has no PostgreSQL target to run SQL on.",
                       "Start the API in live mode, or set PORTAL_SQL_GATEWAY=psycopg2 with a reachable database.")


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, bool)):
        return v
    if isinstance(v, float):
        return v if v == v else None
    if isinstance(v, decimal.Decimal):
        return str(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(v).hex()
    return str(v)


def _default_table(given: Optional[str], name: Optional[str]) -> str:
    g = (given or "").strip().lower()
    if st.valid_ident(g):
        return g
    if g:   # a name was typed but is not usable: say so instead of silently using another one
        raise ApiError(422, "VALIDATION_FAILED", f"Report table name '{given}' is not valid.",
                       "Use lower-case letters, digits and _, starting with a letter (e.g. va05_orders).")
    t = re.sub(r"[^a-z0-9_]+", "_", (name or "report").lower()).strip("_")[:60]
    return t if st.valid_ident(t) else "report_" + t


def _pg_message(exc: Exception) -> str:
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag else None
    msg = primary or (str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__)
    pos = getattr(exc, "pgerror", None) or ""
    m = re.search(r"LINE (\d+):", pos)
    return f"{msg} (line {m.group(1)})" if m else msg


# =============================================================================================== service
class TransformService:
    def __init__(self, repo: Repository, gateway: SqlGateway, *, pg_params: Callable[[Dict[str, Any]], Dict[str, Any]],
                 staging_schemas: Iterable[str], report_schema: Dict[str, str],
                 registry_columns: Callable[[str, str], Optional[Dict[str, List[str]]]],
                 system_tables: Iterable[Tuple[str, str]] = ()):
        """`pg_params(pgConnection)` -> psycopg2 params with password; `registry_columns(system, table)` ->
        {"columns": [...], "keys": [...]} (lower case, as staging names them) from the metadata registry,
        or None when the registry cannot be read."""
        self.repo = repo
        self.gw = gateway
        self._pg_params = pg_params
        self._protected = {s.lower() for s in staging_schemas}
        # (schema, table) pairs that belong to the SAP side: metadata registry, t-code registry
        self._system_tables = {(a.lower(), b.lower()) for a, b in system_tables}
        self.report_schema = report_schema
        self._registry_columns = registry_columns
        self._locks: Dict[str, threading.Lock] = {}

    # ------------------------------------------------------------------ templates
    # Two kinds:
    #   predefined  shipped in portal_api/sql_templates; read-only in the portal (even for admins); synced from
    #               the files on every start, so changing one means changing the file.
    #   custom      created by a user (usually from a predefined one: baseTemplateId). Visible to its owner, to
    #               admins, and to users an admin shared it with. Only the owner or an admin can change it.
    @staticmethod
    def is_admin(user: Optional[Dict[str, Any]]) -> bool:
        return bool(user) and user.get("role") == "admin"

    @staticmethod
    def _kind(t: Dict[str, Any]) -> str:
        return t.get("kind") or ("predefined" if t.get("builtIn") else "custom")

    def can_see(self, t: Dict[str, Any], user: Optional[Dict[str, Any]]) -> bool:
        if self._kind(t) == "predefined" or user is None or self.is_admin(user):
            return True
        uid = user.get("id")
        return t.get("ownerId") == uid or bool(t.get("sharedWithAll")) or uid in (t.get("sharedWith") or [])

    def can_change(self, t: Dict[str, Any], user: Dict[str, Any]) -> bool:
        return self._kind(t) == "custom" and (self.is_admin(user) or t.get("ownerId") == user.get("id"))

    def _decorate(self, t: Dict[str, Any], user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        out = dict(t, kind=self._kind(t), builtIn=self._kind(t) == "predefined")
        if user is not None:
            out["canEdit"] = self.can_change(t, user)
            out["mine"] = t.get("ownerId") == user.get("id")
            if out["kind"] == "custom" and not out["mine"]:
                out["sharedToMe"] = not self.is_admin(user) or bool(t.get("sharedWithAll")) \
                    or user.get("id") in (t.get("sharedWith") or [])
        base = t.get("baseTemplateId") and self.repo.get("sqlTemplates", t["baseTemplateId"])
        if base:
            out["baseName"] = base["name"]
            out["baseLatestVersion"] = base.get("version", 1)
        if t.get("clientId"):
            c = self.repo.get("clients", t["clientId"])
            out["clientName"] = c["name"] if c else None
        return out

    def list_templates(self, user: Optional[Dict[str, Any]] = None, *, owner: Optional[str] = None,
                       client_id: Optional[str] = None) -> List[Dict[str, Any]]:
        rows = [t for t in self.repo.list("sqlTemplates") if self.can_see(t, user)]
        if owner:
            rows = [t for t in rows if self._kind(t) == "custom" and (t.get("ownerId") == owner or t.get("ownerName") == owner)]
        if client_id:
            rows = [t for t in rows if self._kind(t) == "predefined" or t.get("clientId") == client_id]
        rows.sort(key=lambda t: (0 if self._kind(t) == "predefined" else 1,
                                 MODULES.index(t.get("module")) if t.get("module") in MODULES else 99, t["name"].lower()))
        return [self._decorate(t, user) for t in rows]

    def get_template(self, tid: str, user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        t = self.repo.get("sqlTemplates", tid)
        if not t or not self.can_see(t, user):
            raise not_found("Template")
        return self._decorate(t, user)

    def _template_fields(self, data: Dict[str, Any]) -> Dict[str, Any]:
        sql = data.get("sql") or ""
        issues = st.check_select(sql)
        if issues:
            raise ApiError(422, issues[0]["code"], issues[0]["message"], details=issues)
        tables, params = st.placeholders(sql)
        declared = {p["name"]: p for p in (data.get("params") or []) if p.get("name")}
        for p in params:
            declared.setdefault(p, {"name": p, "label": p.replace("_", " ").capitalize(), "default": ""})
        detected = st.detect_columns(sql)
        name = (data.get("name") or "").strip()
        return {
            "name": name, "report": (data.get("report") or "").strip() or name, "module": data.get("module") or "Other",
            "systems": [s for s in (data.get("systems") or ["ECC", "HANA"]) if s in ("ECC", "HANA")] or ["ECC", "HANA"],
            "tcode": (data.get("tcode") or "").strip().upper() or None, "description": (data.get("description") or "").strip(),
            "grain": (data.get("grain") or "").strip(), "sql": sql,
            "params": [declared[p] for p in params],
            "tables": [{"name": t, "columns": detected.get(t, {}).get("columns", []),
                        "star": bool(detected.get(t, {}).get("star"))} for t in tables],
            "outputTable": _default_table(data.get("outputTable"), data.get("name")),
            "pipelineFilters": self._pipeline_filters(data.get("pipelineFilters"), tables),
        }

    @staticmethod
    def _pipeline_filters(given: Optional[List[Dict[str, Any]]], tables: Iterable[str]) -> List[Dict[str, Any]]:
        """Filters a pipeline should have for this query (e.g. AUFK.AUTYP = 10 for COOIS): literal values on a
        table the SQL reads. Offered by the pipeline wizard; never applied to SQL."""
        out = []
        for f in given or []:
            table, field = str(f.get("table") or "").upper(), str(f.get("field") or "").upper()
            values = [str(v) for v in (f.get("values") or []) if str(v) != ""]
            op = f.get("operator") or ("IN" if len(values) > 1 else "EQ")
            if table not in tables or not st.TABLE_NAME.match(field) or op not in ("EQ", "NE", "IN") or not values:
                raise ApiError(422, "VALIDATION_FAILED", f"Pipeline filter {table}.{field}: needs a table the SQL reads, "
                                                         "a field, EQ/NE/IN and at least one value.")
            out.append({"table": table, "field": field, "operator": op, "values": values,
                        "reason": str(f.get("reason") or "").strip()})
        return out

    @staticmethod
    def _same_sql(a: str, b: str) -> bool:
        norm = lambda x: " ".join(st.strip_comments_only(x or "").split()).rstrip(";").strip().lower()  # noqa: E731
        return norm(a) == norm(b)

    def _custom_checks(self, f: Dict[str, Any], base_id: Optional[str], owner_id: Optional[str],
                       tid: Optional[str]) -> Optional[Dict[str, Any]]:
        if not f["name"]:
            raise ApiError(422, "VALIDATION_FAILED", "Give the template a name.")
        base = None
        if base_id:
            base = self.repo.get("sqlTemplates", base_id)
            if not base:
                raise ApiError(422, "VALIDATION_FAILED", "The template this one is based on no longer exists.")
            if self._same_sql(f["sql"], base.get("sql", "")):
                raise ApiError(422, "SAME_AS_BASE", f"This SQL is the same as “{base['name']}”.",
                               "Change the query, or use the existing template instead of saving a copy.")
        clash = self.repo.find_one("sqlTemplates", lambda t: t["id"] != tid and (
            self._kind(t) == "predefined" or t.get("ownerId") == owner_id) and t["name"].strip().lower() == f["name"].lower())
        if clash:
            raise ApiError(409, "NAME_IN_USE", f"There is already a template called “{clash['name']}”.",
                           "Give your template its own name, e.g. add your plant or report variant.")
        return base

    def _root_base(self, base_id: Optional[str]) -> Optional[str]:
        """A copy of a custom template keeps pointing at the predefined template it came from."""
        seen = set()
        while base_id and base_id not in seen:
            seen.add(base_id)
            t = self.repo.get("sqlTemplates", base_id)
            if not t or self._kind(t) == "predefined" or not t.get("baseTemplateId"):
                return base_id if t else None
            base_id = t["baseTemplateId"]
        return base_id

    def create_template(self, data: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
        src_id = data.get("baseTemplateId") or None
        src = self.repo.get("sqlTemplates", src_id) if src_id else None
        if data.get("pipelineFilters") is None and src:
            tabs = set(st.placeholders(data.get("sql") or "")[0])
            data = {**data, "pipelineFilters": [x for x in src.get("pipelineFilters") or [] if x["table"] in tabs]}
        data = {**data, "report": None}            # a custom template is its own report in the wizard
        f = self._template_fields(data)
        if src_id:
            if not src or not self.can_see(src, user):
                raise ApiError(422, "VALIDATION_FAILED", "The template this one is based on no longer exists.")
            if self._same_sql(f["sql"], src.get("sql", "")):
                raise ApiError(422, "SAME_AS_BASE", f"This SQL is the same as “{src['name']}”.",
                               "Change the query, or use the existing template instead of saving a copy.")
        base_id = self._root_base(src_id)
        base = self._custom_checks(f, base_id, user.get("id"), None)
        client_id = data.get("clientId") or None
        if client_id and not self.repo.get("clients", client_id):
            raise ApiError(422, "VALIDATION_FAILED", "Unknown client.")
        rec = {"id": new_id("tpl"), **f, "version": 1, "kind": "custom", "builtIn": False,
               "ownerId": user.get("id"), "ownerName": user.get("username"), "clientId": client_id,
               "baseTemplateId": base_id, "baseVersion": (base or {}).get("version"),
               "copiedFromId": src_id if src_id != base_id else None,
               "sharedWith": [], "sharedWithAll": False,
               "createdAt": now(), "updatedAt": now(), "createdBy": user.get("username"), "updatedBy": user.get("username")}
        return self._decorate(self.repo.insert("sqlTemplates", rec), user)

    def _changeable(self, tid: str, user: Dict[str, Any]) -> Dict[str, Any]:
        t = self.repo.get("sqlTemplates", tid)
        if not t or not self.can_see(t, user):
            raise not_found("Template")
        if self._kind(t) == "predefined":
            raise ApiError(403, "PREDEFINED_READ_ONLY", "Predefined templates cannot be changed in the portal.",
                           "Use “Duplicate as custom” to make your own version.")
        if not self.can_change(t, user):
            raise ApiError(403, "FORBIDDEN", "Only the owner of this template or an administrator can change it.",
                           "Use “Duplicate as custom” to make your own version.")
        return t

    def update_template(self, tid: str, data: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
        old = self._changeable(tid, user)
        if data.get("pipelineFilters") is None:
            tabs = set(st.placeholders(data.get("sql") or "")[0])
            data = {**data, "pipelineFilters": [x for x in old.get("pipelineFilters") or [] if x["table"] in tabs]}
        f = self._template_fields({**data, "report": None})
        self._custom_checks(f, old.get("baseTemplateId"), old.get("ownerId"), tid)
        changed = f["sql"] != old.get("sql") or f["params"] != old.get("params")
        patch = {**f, "version": old.get("version", 1) + (1 if changed else 0), "updatedAt": now(),
                 "updatedBy": user.get("username")}
        if "clientId" in data:
            if data["clientId"] and not self.repo.get("clients", data["clientId"]):
                raise ApiError(422, "VALIDATION_FAILED", "Unknown client.")
            patch["clientId"] = data["clientId"] or None
        if data.get("rebase") and old.get("baseTemplateId"):
            base = self.repo.get("sqlTemplates", old["baseTemplateId"])
            patch["baseVersion"] = (base or {}).get("version")
        return self._decorate(self.repo.update("sqlTemplates", tid, patch), user)

    def delete_template(self, tid: str, user: Dict[str, Any]) -> Dict[str, Any]:
        t = self._changeable(tid, user)
        self.repo.delete("sqlTemplates", tid)
        return t        # steps keep their own copy of the SQL

    def share_template(self, tid: str, user_ids: List[str], everyone: bool, user: Dict[str, Any]) -> Dict[str, Any]:
        """Admins only (checked by the route)."""
        t = self.repo.get("sqlTemplates", tid)
        if not t:
            raise not_found("Template")
        if self._kind(t) == "predefined":
            raise ApiError(422, "VALIDATION_FAILED", "Predefined templates are already visible to everyone.")
        known = {u["id"] for u in self.repo.list("users")}
        ids = [u for u in dict.fromkeys(user_ids) if u in known and u != t.get("ownerId")]
        return self._decorate(self.repo.update("sqlTemplates", tid, {
            "sharedWith": ids, "sharedWithAll": bool(everyone), "sharedBy": user.get("username"),
            "sharedAt": now()}), user)

    def seed_templates(self, seed_dir: Path) -> int:
        """Predefined templates come from portal_api/sql_templates and are synced on every start: a changed file
        gives a new version, a deleted entry stays deleted only if removed from templates.json. Older stores:
        templates an admin edited in the portal are kept as that admin's custom copy; admin-made templates become
        custom templates of their creator."""
        import json
        index = seed_dir / "templates.json"
        if not index.exists():
            return 0
        users = {u["username"]: u for u in self.repo.list("users")}
        changed = 0
        for spec in json.loads(index.read_text(encoding="utf-8")):
            sql = (seed_dir / spec["file"]).read_text(encoding="utf-8")
            f = self._template_fields({**spec, "sql": sql})
            cur = self.repo.get("sqlTemplates", spec["id"])
            if not cur:
                self.repo.insert("sqlTemplates", {"id": spec["id"], **f, "version": 1, "kind": "predefined",
                                                  "builtIn": True, "source": spec.get("source"), "createdAt": now(),
                                                  "updatedAt": now(), "createdBy": "PICFARE query library",
                                                  "updatedBy": None})
                changed += 1
                continue
            if cur.get("kind") != "predefined" and cur.get("updatedBy") and not self._same_sql(cur.get("sql", ""), sql):
                owner = users.get(cur["updatedBy"]) or {}
                keep = {k: v for k, v in cur.items() if k not in ("id",)}
                self.repo.insert("sqlTemplates", {**keep, "id": new_id("tpl"), "name": f"{cur['name']} (edited copy)",
                                                  "kind": "custom", "builtIn": False, "ownerId": owner.get("id"),
                                                  "ownerName": cur["updatedBy"], "baseTemplateId": spec["id"],
                                                  "baseVersion": 1, "sharedWith": [], "sharedWithAll": False,
                                                  "clientId": None})
            fields_changed = any(f[k] != cur.get(k) for k in f)
            patch = {**f, "kind": "predefined", "builtIn": True, "source": spec.get("source"), "updatedBy": None}
            if fields_changed:
                patch.update(version=cur.get("version", 1) + (1 if f["sql"] != cur.get("sql") or f["params"] != cur.get("params") else 0),
                             updatedAt=now())
                changed += 1
            if fields_changed or cur.get("kind") != "predefined" or cur.get("updatedBy"):
                self.repo.update("sqlTemplates", spec["id"], patch)
        for t in self.repo.list("sqlTemplates", lambda t: not t.get("kind")):
            owner = users.get(t.get("createdBy") or "") or {}
            self.repo.update("sqlTemplates", t["id"], {"kind": "custom", "builtIn": False, "ownerId": owner.get("id"),
                                                       "ownerName": t.get("createdBy"), "sharedWith": [],
                                                       "sharedWithAll": False, "clientId": None, "baseTemplateId": None})
        return changed

    # ------------------------------------------------------------------ staging resolution
    def _pipeline(self, pid: str) -> Dict[str, Any]:
        p = self.repo.get("pipelines", pid)
        if not p:
            raise not_found("Pipeline")
        return p

    def staging_tables(self, p: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """SAP table -> where its staging copy is: this pipeline first, then other pipelines of the same client,
        SAP system and PostgreSQL target (most recently updated first)."""
        system = (p.get("source") or {}).get("systemType")
        target = (p.get("target") or {}).get("connectionId")
        others = [o for o in self.repo.list("pipelines", lambda o: o["id"] != p["id"]
                                            and o.get("clientId") == p.get("clientId")
                                            and (o.get("source") or {}).get("systemType") == system
                                            and (o.get("target") or {}).get("connectionId") == target)]
        others.sort(key=lambda o: o.get("updatedAt") or "", reverse=True)
        out: Dict[str, Dict[str, Any]] = {}
        for owner in [p] + others:
            schema = (owner.get("target") or {}).get("schema") or ""
            for t in owner.get("tables", []):
                name = t["sapTable"].upper()
                if name in out or not t.get("targetTable"):
                    continue
                cols = t.get("selectedColumns", [])
                if t.get("allColumns"):              # "Entire table": the fields the registry holds today
                    reg = self._registry_columns(system, name)
                    if reg and reg.get("columns"):
                        cols = reg["columns"]
                out[name] = {"sapTable": name, "schema": schema, "table": t["targetTable"],
                             "pipelineId": owner["id"], "pipelineName": owner["name"], "own": owner["id"] == p["id"],
                             "columns": sorted({c.lower().replace("/", "_").replace("-", "_") for c in cols})}
        return out

    def _connect(self, p: Dict[str, Any]):
        cid = (p.get("target") or {}).get("connectionId")
        conn = self.repo.get("pgConnections", cid or "")
        if not conn:
            raise ApiError(409, "CONNECTION_MISSING", "The pipeline's PostgreSQL target no longer exists.",
                           "Edit the pipeline and pick a PostgreSQL connection.")
        return self.gw.connect(self._pg_params(conn))

    def _live_columns(self, p: Dict[str, Any], refs: List[Dict[str, Any]]) -> Optional[Dict[Tuple[str, str], List[str]]]:
        """Columns of the staging tables as they exist in PostgreSQL now, or None if the target can't be read."""
        if not refs:
            return {}
        try:
            conn = self._connect(p)
        except ApiError:
            return None
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT table_schema, table_name, column_name FROM information_schema.columns "
                            "WHERE (table_schema, table_name) IN (" + ",".join(["(%s,%s)"] * len(refs)) + ")",
                            [x for r in refs for x in (r["schema"], r["table"])])
                out: Dict[Tuple[str, str], List[str]] = {}
                for s, t, c in cur.fetchall():
                    out.setdefault((s, t), []).append(c)
                return out
        except Exception:
            return None
        finally:
            conn.close()

    def check(self, pid: str, sql: str, params: Optional[Dict[str, Any]] = None,
              declared_params: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Is this SQL runnable for this pipeline? Tables, columns, parameters and SQL problems."""
        p = self._pipeline(pid)
        system = (p.get("source") or {}).get("systemType") or "HANA"
        issues = [dict(i, level="error") for i in st.check_select(sql)]
        tables, pnames = st.placeholders(sql)
        detected = st.detect_columns(sql)
        staging = self.staging_tables(p)
        refs = [staging[t] for t in tables if t in staging]
        live = self._live_columns(p, refs)
        rows = []
        for t in tables:
            reg = self._registry_columns(system, t)
            known = set(reg["columns"]) if reg and reg.get("columns") else None     # not registered: no filter
            keys = set((reg or {}).get("keys") or [])
            # detected names that are not columns of the SAP table (CTE outputs, aliases) are dropped
            needed = [c for c in detected.get(t, {}).get("columns", []) if known is None or c in known]
            ref = staging.get(t)
            labels = (reg or {}).get("descriptions") or {}
            row: Dict[str, Any] = {"sapTable": t, "columnsNeeded": needed, "columnsMissing": [], "status": "missing",
                                   "description": (reg or {}).get("description") or "",
                                   "columnLabels": {c: labels[c] for c in needed if labels.get(c)}}
            if known is not None and not known:
                row["notInRegistry"] = True
            if ref:
                row.update(schema=ref["schema"], table=ref["table"], pipelineId=ref["pipelineId"],
                           pipelineName=ref["pipelineName"], own=ref["own"])
                have = (live or {}).get((ref["schema"], ref["table"])) if live is not None else None
                if have is not None:
                    row["loaded"] = True
                    row["columnsMissing"] = [c for c in needed if c not in have]
                else:
                    row["loaded"] = False if live is not None else None
                    configured = set(ref["columns"]) | keys          # the extractor always adds the key fields
                    row["columnsMissing"] = [c for c in needed if ref["columns"] and c not in configured]
                row["status"] = "missing_columns" if row["columnsMissing"] else (
                    "ready" if row.get("loaded") or row.get("loaded") is None else "not_loaded")
            rows.append(row)
        values = dict(params or {})
        plist = []
        decl = {d["name"]: d for d in (declared_params or [])}
        for n in pnames:
            v = values.get(n, decl.get(n, {}).get("default"))
            plist.append({"name": n, "label": decl.get(n, {}).get("label") or n, "value": v,
                          "missing": v is None or v == ""})
            if v is None or v == "":
                issues.append({"level": "error", "code": "PARAM_MISSING", "message": f"Give a value for {{{{{n}}}}}."})
        for r in rows:
            if r["status"] == "missing":
                issues.append({"level": "error", "code": "TABLE_NOT_EXTRACTED", "table": r["sapTable"],
                               "message": f"{r['sapTable']} is not extracted by this pipeline or another "
                                          f"{system} pipeline of this client."})
            elif r["status"] == "missing_columns":
                issues.append({"level": "error", "code": "COLUMNS_MISSING", "table": r["sapTable"],
                               "message": f"{r['sapTable']}: the staging table has no column "
                                          f"{', '.join(r['columnsMissing'])}."})
            elif r["status"] == "not_loaded":
                issues.append({"level": "warning", "code": "NOT_LOADED", "table": r["sapTable"],
                               "message": f"{r['sapTable']} is configured but not loaded yet: run the pipeline once."})
        return {"tables": rows, "params": plist, "issues": issues, "targetReachable": live is not None,
                "ok": not any(i["level"] == "error" for i in issues)}

    def _resolve(self, p: Dict[str, Any], sql: str, params: Dict[str, Any]) -> str:
        issues = st.check_select(sql)
        if issues:
            raise ApiError(422, issues[0]["code"], issues[0]["message"], details=issues)
        tables, pnames = st.placeholders(sql)
        staging = self.staging_tables(p)
        missing = [t for t in tables if t not in staging]
        if missing:
            raise ApiError(409, "TABLE_NOT_EXTRACTED", f"Not extracted for this pipeline: {', '.join(missing)}.",
                           "Add the tables to the pipeline (or another pipeline of this client) and run it.")
        absent = [n for n in pnames if params.get(n) in (None, "")]
        if absent:
            raise ApiError(422, "PARAM_MISSING", f"Give a value for {', '.join(absent)}.")
        return st.render(st.body_of(sql), {t: (staging[t]["schema"], staging[t]["table"]) for t in tables}, params)

    # ------------------------------------------------------------------ preview
    def preview(self, pid: str, sql: str, params: Optional[Dict[str, Any]] = None, limit: int = PREVIEW_ROWS
                ) -> Dict[str, Any]:
        p = self._pipeline(pid)
        limit = max(1, min(int(limit or PREVIEW_ROWS), 1000))
        final = self._resolve(p, sql, params or {})
        conn = self._connect(p)
        t0 = time.perf_counter()
        try:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {PREVIEW_TIMEOUT_MS}")
                try:
                    cur.execute(f"SELECT * FROM (\n{final}\n) AS portal_preview LIMIT {limit + 1}")
                except Exception as exc:
                    conn.rollback()
                    code = "PREVIEW_TIMEOUT" if "statement timeout" in str(exc) else "SQL_ERROR"
                    raise ApiError(422, code, _pg_message(exc),
                                   f"The preview stops after {PREVIEW_TIMEOUT_MS // 1000} s; add filters or simplify "
                                   "the query." if code == "PREVIEW_TIMEOUT" else None,
                                   details={"sql": final}) from exc
                desc = cur.description or []
                rows = cur.fetchall()
                oids = sorted({d[1] for d in desc})
                types: Dict[int, str] = {}
                if oids:
                    cur.execute("SELECT oid, format_type(oid, NULL) FROM pg_type WHERE oid = ANY(%s)", (oids,))
                    types = {o: n for o, n in cur.fetchall()}
            conn.rollback()
        finally:
            conn.close()
        names = [d[0] for d in desc]
        dupes = sorted({n for n in names if names.count(n) > 1})
        return {"columns": [{"name": d[0], "type": types.get(d[1], "")} for d in desc],
                "rows": [[_jsonable(v) for v in r] for r in rows[:limit]], "truncated": len(rows) > limit,
                "rowCount": min(len(rows), limit), "elapsedMs": int((time.perf_counter() - t0) * 1000),
                "duplicateColumns": dupes, "sql": final}

    # ------------------------------------------------------------------ steps
    def list_steps(self, pid: str, with_check: bool = False) -> List[Dict[str, Any]]:
        rows = self.repo.list("transformations", lambda s: s["pipelineId"] == pid)
        rows.sort(key=lambda s: s.get("order", 0))
        if with_check:
            for s in rows:
                try:
                    s["check"] = self.check(pid, s["sql"], s.get("params"), s.get("paramDefs"))
                except ApiError as exc:
                    s["check"] = {"ok": False, "issues": [{"level": "error", "code": exc.code, "message": exc.message}],
                                  "tables": [], "params": []}
        for s in rows:
            s.pop("history", None)
            self._template_status(s)
        return rows

    def _template_status(self, s: Dict[str, Any]) -> Dict[str, Any]:
        """Tell the UI when the template a step came from has a newer version (the step keeps its own copy)."""
        t = s.get("templateId") and self.repo.get("sqlTemplates", s["templateId"])
        if t:
            s["templateName"] = t["name"]
            s["templateKind"] = self._kind(t)
            s["templateLatestVersion"] = t.get("version", 1)
        elif s.get("templateId"):
            s["templateDeleted"] = True
        return s

    def get_step(self, sid: str) -> Dict[str, Any]:
        s = self.repo.get("transformations", sid)
        if not s:
            raise not_found("Transformation")
        return self._template_status(dict(s))

    def is_staging_schema(self, schema: str) -> bool:
        """A schema SAP data is extracted into: a registry schema or any pipeline's target schema."""
        schema = schema.lower()
        return schema in self._protected or bool(self.repo.find_one(
            "pipelines", lambda o: ((o.get("target") or {}).get("schema") or "").lower() == schema))

    def _staging_owner(self, schema: str, table: str) -> Optional[str]:
        """What already owns schema.table on the staging side, in words, or None."""
        if (schema, table) in self._system_tables:
            return "the SAP metadata registry"
        if table == "portal_load_state" and self.is_staging_schema(schema):
            return "the incremental-load watermark table"
        for o in self.repo.list("pipelines", lambda o: ((o.get("target") or {}).get("schema") or "").lower() == schema):
            for t in o.get("tables") or []:
                if (t.get("targetTable") or "").lower() == table:
                    return f"the staging table for {t.get('sapTable', '?')} in pipeline “{o.get('name', '?')}”"
        return None

    def _output(self, p: Dict[str, Any], out: Dict[str, Any], sid: Optional[str]) -> Dict[str, Any]:
        system = (p.get("source") or {}).get("systemType") or "HANA"
        schema = (out.get("schema") or self.report_schema.get(system) or "bi").strip().lower()
        table = (out.get("table") or "").strip().lower()
        mode = out.get("mode") if out.get("mode") in ("table", "view") else "table"
        if not st.valid_ident(schema) or not st.valid_ident(table):
            raise ApiError(422, "INVALID_NAME", "Report schema and table names: lower case a–z, 0–9 and _, "
                           "starting with a letter, at most 63 characters.")
        if table.startswith("stg_sap_") or table.endswith("__build"):
            raise ApiError(422, "PROTECTED_NAME", "Report table names cannot start with stg_sap_ or end with __build.",
                           "Those names are kept for staging tables and the portal's build tables.")
        owner = self._staging_owner(schema, table)
        if owner:
            raise ApiError(409, "STAGING_TABLE", f"{schema}.{table} is {owner}; a report table there would replace it.",
                           "Choose another table name (the schema itself is fine).")
        clash = self.repo.find_one("transformations", lambda s: s["id"] != sid and s["output"]["schema"] == schema
                                   and s["output"]["table"] == table)
        if clash:
            raise ApiError(409, "OUTPUT_IN_USE", f"{schema}.{table} is already written by step “{clash['name']}”.",
                           "Choose another table name.")
        key = [c.strip().lower() for c in (out.get("uniqueKey") or []) if c and c.strip()]
        if any(not st.valid_ident(c) for c in key):
            raise ApiError(422, "INVALID_NAME", "Unique key: column names of the result, separated by commas.")
        return {"schema": schema, "table": table, "mode": mode, "uniqueKey": key}

    def _step_fields(self, p: Dict[str, Any], data: Dict[str, Any], sid: Optional[str]) -> Dict[str, Any]:
        name = (data.get("name") or "").strip()
        if not name:
            raise ApiError(422, "VALIDATION_FAILED", "Give the step a name.")
        sql = data.get("sql") or ""
        issues = st.check_select(sql)
        if issues:
            raise ApiError(422, issues[0]["code"], issues[0]["message"], details=issues)
        _, pnames = st.placeholders(sql)
        params = {k: v for k, v in (data.get("params") or {}).items() if k in pnames}
        defs = [d for d in (data.get("paramDefs") or []) if d.get("name") in pnames]
        tpl = data.get("templateId")
        tver = None
        if tpl:
            t = self.repo.get("sqlTemplates", tpl)
            tver = data.get("templateVersion") or (t or {}).get("version")
        return {"name": name, "description": (data.get("description") or "").strip(), "sql": sql, "params": params,
                "paramDefs": defs, "templateId": tpl or None, "templateVersion": tver,
                "kind": "template" if tpl and not data.get("edited") else "sql",
                "output": self._output(p, data.get("output") or {}, sid),
                "active": bool(data.get("active", True))}

    def create_step(self, pid: str, data: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
        p = self._pipeline(pid)
        f = self._step_fields(p, data, None)
        order = max([s.get("order", 0) for s in self.repo.list("transformations", lambda s: s["pipelineId"] == pid)],
                    default=0) + 1
        rec = {"id": new_id("tf"), "pipelineId": pid, "order": order, **f, "version": 1, "createdAt": now(),
               "updatedAt": now(), "createdBy": user.get("username"), "updatedBy": user.get("username"),
               "lastRun": None, "history": []}
        return self.repo.insert("transformations", rec)

    def update_step(self, sid: str, data: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
        old = self.get_step(sid)
        p = self._pipeline(old["pipelineId"])
        f = self._step_fields(p, {**old, **data, "templateId": data.get("templateId", old.get("templateId"))}, sid)
        if data.get("edited") or (old.get("kind") == "sql"):
            f["kind"] = "sql"
        changed = f["sql"] != old["sql"] or f["output"] != old["output"] or f["params"] != old.get("params")
        hist = (old.get("history") or [])
        if changed:
            hist = ([{"version": old.get("version", 1), "sql": old["sql"], "output": old["output"],
                      "params": old.get("params"), "savedAt": old.get("updatedAt"), "savedBy": old.get("updatedBy")}]
                    + hist)[:HISTORY_KEEP]
        return self.repo.update("transformations", sid, {**f, "history": hist,
                                                         "version": old.get("version", 1) + (1 if changed else 0),
                                                         "updatedAt": now(), "updatedBy": user.get("username")})

    def set_active(self, sid: str, active: bool, user: Dict[str, Any]) -> Dict[str, Any]:
        self.get_step(sid)
        return self.repo.update("transformations", sid, {"active": bool(active), "updatedAt": now(),
                                                         "updatedBy": user.get("username")})

    def delete_step(self, sid: str) -> Dict[str, Any]:
        s = self.get_step(sid)
        self.repo.delete("transformations", sid)
        return s      # the report table itself is left in PostgreSQL

    def reorder(self, pid: str, ids: List[str]) -> List[Dict[str, Any]]:
        steps = {s["id"]: s for s in self.repo.list("transformations", lambda s: s["pipelineId"] == pid)}
        if sorted(ids) != sorted(steps):
            raise ApiError(422, "VALIDATION_FAILED", "Send every step of the pipeline exactly once.")
        for i, sid in enumerate(ids, 1):
            self.repo.update("transformations", sid, {"order": i})
        return self.list_steps(pid)

    # ------------------------------------------------------------------ run
    def run_steps(self, pid: str, log_fn: Callable[[str, str], None],
                  on_step: Callable[[Dict[str, Any]], None], cancelled: Callable[[], bool] = lambda: False
                  ) -> List[Dict[str, Any]]:
        """Run the pipeline's active steps in order. A failed step stops the ones after it.
        Returns one result per step: {stepId, name, output, status, rows, durationMs, error}."""
        p = self._pipeline(pid)
        steps = [s for s in self.list_steps(pid) if s.get("active")]
        results = [{"stepId": s["id"], "name": s["name"], "output": f"{s['output']['schema']}.{s['output']['table']}",
                    "mode": s["output"]["mode"], "status": "pending", "rows": None, "durationMs": None}
                   for s in steps]
        if not steps:
            return results
        lock = self._locks.setdefault(pid, threading.Lock())
        with lock:
            try:
                conn = self._connect(p)
            except ApiError as exc:
                for r in results:
                    r.update(status="skipped")
                results[0].update(status="failed", error=exc.message)
                log_fn("ERROR", f"Transformations not run: {exc.message}")
                on_step(results[0])
                return results
            try:
                stop = False
                for s, r in zip(steps, results):
                    if stop or cancelled():
                        r["status"] = "skipped"
                        on_step(r)
                        continue
                    r["status"] = "running"
                    on_step(r)
                    t0 = time.perf_counter()
                    try:
                        rows = self._run_one(conn, p, s)
                        r.update(status="succeeded", rows=rows, durationMs=int((time.perf_counter() - t0) * 1000))
                        log_fn("INFO", f"[{s['name']}] {r['output']} "
                                       f"{'view replaced' if s['output']['mode'] == 'view' else f'rebuilt with {rows} rows'} "
                                       f"({(time.perf_counter() - t0):.1f}s)")
                    except ApiError as exc:
                        r.update(status="failed", error=exc.message, durationMs=int((time.perf_counter() - t0) * 1000))
                        log_fn("ERROR", f"[{s['name']}] failed: {exc.message}"
                                        + (f" — {exc.hint}" if exc.hint else "")
                                        + ". The previous report table is unchanged; later steps were skipped.")
                        stop = True
                    self.repo.update("transformations", s["id"], {"lastRun": {
                        "at": now(), "status": r["status"], "rows": r.get("rows"), "durationMs": r.get("durationMs"),
                        "error": r.get("error")}})
                    on_step(r)
            finally:
                conn.close()
        return results

    def _run_one(self, conn, p: Dict[str, Any], s: Dict[str, Any]) -> Optional[int]:
        final = self._resolve(p, s["sql"], s.get("params") or {})
        out = s["output"]
        q = st.quote_ident
        target = f"{q(out['schema'])}.{q(out['table'])}"
        build = f"{q(out['schema'])}.{q(out['table'] + '__build')}"
        try:
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {RUN_TIMEOUT_MS}")
                cur.execute(f"CREATE SCHEMA IF NOT EXISTS {q(out['schema'])}")
                cur.execute("SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = %s AND c.relname = %s", (out["schema"], out["table"]))
                kind = (cur.fetchone() or [None])[0]
                if kind is not None and self.is_staging_schema(out["schema"]):
                    cur.execute("SELECT obj_description(to_regclass(%s), 'pg_class')", (target,))
                    note = (cur.fetchone() or [None])[0] or ""
                    if not note.startswith(PORTAL_MARK):
                        raise ApiError(409, "OUTPUT_NOT_PORTAL", f"{out['schema']}.{out['table']} already exists and was "
                                       "not built by the portal, so the step will not replace it.",
                                       "Choose another table name, or drop or rename that object in PostgreSQL first.")
                if out["mode"] == "view":
                    if kind not in (None, "v"):
                        raise ApiError(409, "OUTPUT_IS_TABLE", f"{out['schema']}.{out['table']} exists and is not a view.",
                                       "Drop it in PostgreSQL or choose another name.")
                    cur.execute(f"DROP VIEW IF EXISTS {target}")
                    cur.execute(f"CREATE VIEW {target} AS\n{final}")
                    cur.execute(f"COMMENT ON VIEW {target} IS %s",
                                (f"{PORTAL_MARK}, step {s['name']} ({s['id']}) at {now()}",))
                    rows = None
                else:
                    if kind not in (None, "r"):
                        raise ApiError(409, "OUTPUT_IS_VIEW", f"{out['schema']}.{out['table']} exists and is not a table.",
                                       "Drop it in PostgreSQL or choose another name.")
                    cur.execute(f"DROP TABLE IF EXISTS {build}")
                    cur.execute(f"CREATE TABLE {build} AS\n{final}")
                    cur.execute(f"SELECT count(*) FROM {build}")
                    rows = int(cur.fetchone()[0])
                    if out.get("uniqueKey"):
                        cols = ", ".join(q(c) for c in out["uniqueKey"])
                        cur.execute(f"SELECT {cols}, count(*) FROM {build} GROUP BY {cols} HAVING count(*) > 1 LIMIT 3")
                        dup = cur.fetchall()
                        if dup:
                            raise ApiError(409, "DUPLICATE_KEYS",
                                           f"Unique key ({', '.join(out['uniqueKey'])}) is repeated, e.g. "
                                           + "; ".join(" / ".join(str(v) for v in d[:-1]) + f" ×{d[-1]}" for d in dup),
                                           "Fix the joins or change the unique key.")
                    cur.execute(f"DROP TABLE IF EXISTS {target}")
                    cur.execute(f"ALTER TABLE {build} RENAME TO {q(out['table'])}")
                    cur.execute(f"COMMENT ON TABLE {target} IS %s",
                                (f"{PORTAL_MARK}, step {s['name']} ({s['id']}) at {now()}",))
            conn.commit()
            return rows
        except ApiError:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            msg = _pg_message(exc)
            hint = None
            if "depends on" in msg or "dependent objects" in msg:
                hint = "A view or another object uses the report table; drop or recreate it after the run."
            elif "statement timeout" in msg:
                hint = f"The step ran longer than {RUN_TIMEOUT_MS // 1000} s (PORTAL_TRANSFORM_TIMEOUT_S)."
            raise ApiError(422, "SQL_ERROR", msg, hint) from exc
