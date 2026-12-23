"""PostgreSQL implementation of the Repository: the portal's own database (db/portal_database/01_portal_schema.sql).

Switched on with PORTAL_STORE=postgres; JSON stays the default. The rest of the API does not change: records go in and
come out as the same dicts the JSON store uses.

- `MODELS` maps each record field to a column. A field without a column, or a value a column cannot hold as it is,
  goes to `extra_fields`, so a record is always read back exactly as it was saved.
- What was read stays in memory. Before each read the table `store_version` tells whether anything changed, so changes
  made directly in SQL (or by the setup script) are seen on the next request.
- One connection, used by one thread at a time (JsonRepository works the same way). A lost connection is opened again.
- Only one API may use a database at a time: a starting API marks unfinished runs as failed and runs the schedules.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from ..errors import ApiError
from .base import COLLECTIONS, Record, Repository
from .json_store import DELETE

log = logging.getLogger("portal_api.store")

SCHEMA_VERSION = 2
LOCK_KEY = 73102026          # advisory lock held by the API that uses the database
META = "meta"
_MISSING = object()


# ==================================================================== values <-> columns
def _clean(v: Any) -> Any:
    """What PostgreSQL text / json cannot hold: NUL characters, lone surrogates, NaN and infinity."""
    if isinstance(v, str):
        if "\x00" in v:
            v = v.replace("\x00", "")
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            v = v.encode("utf-8", "replace").decode("utf-8")
        return v
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {_clean(k if isinstance(k, str) else str(k)): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    return v


def _same(a: Any, b: Any) -> bool:
    """Equal as JSON (1, 1.0 and true are different values)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(v, b[k]) for k, v in a.items())
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _to_time(v: Any) -> Optional[datetime]:
    if not isinstance(v, str):
        return None
    try:
        d = datetime.fromisoformat(v[:-1] + "+00:00" if v.endswith("Z") else v)
        return d.astimezone(timezone.utc) if d.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _int(bits: int) -> Callable[[Any], Optional[int]]:
    top = 2 ** (bits - 1)
    return lambda v: v if type(v) is int and -top <= v < top else None


#: kind -> (record value to column value or None if it does not fit, column value to record value)
KINDS: Dict[str, Tuple[Callable[[Any], Any], Callable[[Any], Any]]] = {
    "text": (lambda v: v if isinstance(v, str) else None, lambda v: v),
    "ref": (lambda v: v if isinstance(v, str) and v else None, lambda v: v),              # "" is not a link
    "int": (_int(32), lambda v: v),
    "big": (_int(64), lambda v: v),
    "bool": (lambda v: v if isinstance(v, bool) else None, lambda v: v),
    "texts": (lambda v: v if isinstance(v, list) and all(isinstance(x, str) for x in v) else None, lambda v: v),
    "json": (lambda v: v, lambda v: v),
    "time": (_to_time, lambda v: v.strftime("%Y-%m-%dT%H:%M:%SZ")),                       # now()
    "timeiso": (_to_time, lambda v: v.isoformat()),                                       # session expiry
}


class Field:
    __slots__ = ("path", "column", "kind", "optional", "enc", "dec")

    def __init__(self, path: str, column: str, kind: str, optional: bool):
        self.path, self.column, self.kind, self.optional = tuple(path.split(".")), column, kind, optional
        self.enc, self.dec = KINDS[kind]


class Child:
    """A list inside the record that has its own table, one row per entry (in list order)."""

    def __init__(self, key: str, model: "Model"):
        self.key, self.model = key, model


class Model:
    """fields: one per line, "<path in the record>[?] <column> [kind]".
    An empty column reads as null, or as no key at all when the path ends with "?".
    groups: objects inside the record; an object whose columns are all empty reads as null ("name"), or as
    no key ("name?"). Objects that are not listed are always there."""

    def __init__(self, table: str, fields: str, groups: str = "", children: Iterable[Child] = ()):
        self.table, self.children = f"portal.{table}", list(children)
        self.fields: List[Field] = []
        for line in fields.strip().splitlines():
            path, column, kind = (line.split() + ["text"])[:3]
            self.fields.append(Field(path.rstrip("?"), column, kind, path.endswith("?")))
        self.groups = {g.rstrip("?"): g.endswith("?") for g in groups.split()}
        self.columns = [f.column for f in self.fields] + ["extra_fields"]

    # ---------------------------------------------------------- record -> row
    def encode(self, rec: Record) -> Tuple[List[Any], List[List[Any]]]:
        """Column values, and per child the list of its encoded entries. `rec` must be _clean."""
        vals = []
        for f in self.fields:
            v = _at(rec, f.path)
            vals.append(None if v is _MISSING or v is None else f.enc(v))
        kids = [c.model.encode_list(rec.get(c.key)) for c in self.children]
        put: Dict[str, Any] = {}
        drop: List[str] = []
        _diff(self._plain(vals, kids), rec, "", put, drop)
        extra = {k: v for k, v in (("set", put), ("drop", drop)) if v} or None
        return vals + [extra], kids

    def encode_list(self, entries: Any) -> List[Any]:
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            return []
        return [self.encode(e) for e in entries]

    # ---------------------------------------------------------- row -> record
    def _plain(self, vals: List[Any], kids: List[List[Any]]) -> Record:
        rec: Record = {}
        filled = {f.path[0] for f, v in zip(self.fields, vals) if len(f.path) > 1 and v is not None}
        for f, v in zip(self.fields, vals):
            name = f.path[0]
            if len(f.path) > 1:
                if name in self.groups and name not in filled:
                    if not self.groups[name]:
                        rec[name] = None
                    continue
                target = rec.setdefault(name, {})
            else:
                target = rec
            if v is not None:
                target[f.path[-1]] = f.dec(v)
            elif not f.optional:
                target[f.path[-1]] = None
        for c, rows in zip(self.children, kids):
            rec[c.key] = [c.model.decode(v, k) for v, k in rows]
        return rec

    def decode(self, vals: List[Any], kids: List[List[Any]]) -> Record:
        rec = self._plain(vals[:-1], kids)
        extra = vals[-1]
        if extra:
            for ptr in extra.get("drop", ()):
                path = _path(ptr)
                parent = _at(rec, path[:-1])
                if isinstance(parent, dict) and self._current(path, None, vals, kids):
                    parent.pop(path[-1], None)
            for ptr, v in extra.get("set", {}).items():
                path = _path(ptr)
                parent = _at(rec, path[:-1])
                if isinstance(parent, dict) and self._current(path, v, vals, kids):
                    parent[path[-1]] = v
        return rec

    def _current(self, path: Tuple[str, ...], v: Any, vals: List[Any], kids: List[List[Any]]) -> bool:
        """False when the columns behind `path` were changed in SQL after the value was saved."""
        for f, col in zip(self.fields, vals):
            if f.path[:len(path)] == path:
                x = _at(v, f.path[len(path):])
                want = None if x is _MISSING or x is None else f.enc(x)
                if not (want == col if isinstance(want, datetime) else _same(want, col)):
                    return False
        for c, rows in zip(self.children, kids):
            if path == (c.key,) and rows:
                return False
        return True


class ListModel(Model):
    """A child table holding a plain list of texts, one row per entry."""

    def encode_list(self, entries: Any) -> List[Any]:
        if not isinstance(entries, list) or not all(isinstance(e, str) for e in entries):
            return []
        return [([e], []) for e in entries]

    def __init__(self, table: str, column: str):
        super().__init__(table, f"value {column}")
        self.columns = [column]

    def decode(self, vals: List[Any], kids: List[List[Any]]) -> Any:
        return vals[0]


def _at(rec: Any, path: Tuple[str, ...]) -> Any:
    for k in path:
        if not isinstance(rec, dict) or k not in rec:
            return _MISSING
        rec = rec[k]
    return rec


def _path(pointer: str) -> Tuple[str, ...]:
    return tuple(p.replace("~1", "/").replace("~0", "~") for p in pointer.split("/")[1:])


def _diff(have: Record, want: Record, at: str, put: Dict[str, Any], drop: List[str]) -> None:
    for k, v in want.items():
        ptr = f"{at}/{k.replace('~', '~0').replace('/', '~1')}"
        if k in have and _same(have[k], v):
            continue
        if isinstance(have.get(k), dict) and isinstance(v, dict):
            _diff(have[k], v, ptr, put, drop)
        else:
            put[ptr] = v
    for k in have:
        if k not in want:
            drop.append(f"{at}/{k.replace('~', '~0').replace('/', '~1')}")


# ==================================================================== the records
MODELS: Dict[str, Model] = {
    "clients": Model("client", """
        id client_id
        name client_name
        code client_code
        description description
        active is_active bool
        createdAt created_at time"""),
    "sapConnections": Model("sap_connection", """
        id connection_id
        clientId client_id ref
        name connection_name
        systemType system_type
        connectorType connector_type
        params params json
        user user_name
        secretRef secret_ref ref
        envProfile? env_profile
        stagingSchema? staging_schema
        lastTest? last_test json
        createdAt created_at time
        updatedAt updated_at time"""),
    "pgConnections": Model("pg_connection", """
        id connection_id
        clientId client_id ref
        name connection_name
        host host
        port port int
        database database_name
        defaultSchema default_schema
        sslMode ssl_mode
        user user_name
        secretRef secret_ref ref
        envProfile? env_profile
        lastTest? last_test json
        createdAt created_at time
        updatedAt updated_at time"""),
    "pipelines": Model("pipeline", """
        id pipeline_id
        clientId client_id ref
        name pipeline_name
        module module
        tcode tcode
        report report
        templateId template_id
        description description
        status status
        version version int
        source.connectionId source_connection_id ref
        source.systemType source_system
        target.connectionId target_connection_id ref
        target.schema target_schema
        target.tableNamePattern table_name_pattern
        target.prefix staging_prefix
        target.loadProcedure load_procedure
        selection.unitType unit_type
        selection.units units texts
        selection.dateFrom date_from
        selection.dateTo date_to
        selection.language language
        selection.periodSplit period_split
        schedule.frequency schedule_frequency
        schedule.time schedule_time
        schedule.weekday? schedule_weekday int
        schedule.dayOfMonth? schedule_day_of_month int
        schedule.paused? schedule_paused bool
        load.mode load_mode
        load.documentKey load_document_key
        load.lookbackDays load_lookback_days int
        load.maxDocuments load_max_documents big
        load.signals load_signals json
        loadState.watermark last_watermark
        loadState.lastMode last_load_mode
        loadState.executionId last_load_run_id
        loadState.updatedAt last_load_at time
        createdAt created_at time
        updatedAt updated_at time""", "load? loadState?", [
        Child("tables", Model("pipeline_table", """
            sapTable sap_table
            description description
            metadataSource metadata_source
            allColumns all_columns bool
            extractionOrder extraction_order int
            dependsOn.parentTable parent_table
            dependsOn.parentField parent_field
            dependsOn.childField child_field
            filters filters json
            loadType load_type
            full.mode full_mode
            incremental incremental json
            frequency frequency
            targetTable target_table""", "dependsOn", [
            Child("selectedColumns", ListModel("pipeline_table_column", "column_name"))]))]),
    "pipelineVersions": Model("pipeline_version", """
        id version_id
        pipelineId pipeline_id
        version version int
        status status
        snapshot snapshot json
        savedAt saved_at time"""),
    "executions": Model("run", """
        id run_id
        pipelineId pipeline_id
        pipelineName pipeline_name
        pipelineVersion pipeline_version int
        clientId client_id
        status status
        trigger trigger_type
        phase? phase
        runnerKind runner_kind
        usesPortalConfig uses_portal_config bool
        scriptPath? script_path
        startedBy? started_by
        startedAt started_at time
        finishedAt finished_at time
        durationMs duration_ms big
        extractDurationMs? extract_duration_ms big
        rowsLoaded rows_loaded big
        progress progress int
        simulated simulated bool
        params params json
        load? load_info json
        error.code error_code
        error.message error_message
        error.hint error_hint""", "error?", [
        Child("tables", Model("run_table", """
            sapTable sap_table
            targetTable target_table
            status status
            rowsExtracted rows_extracted big
            rowsLoaded rows_loaded big
            durationMs duration_ms big
            error? error""")),
        Child("transforms", Model("run_sql_step", """
            stepId step_id
            name step_name
            output output
            mode output_mode
            status status
            rows rows_written big
            durationMs duration_ms big
            error? error"""))]),
    "logs": Model("run_log", """
        id log_id
        ts logged_at time
        level level
        executionId run_id
        pipelineId pipeline_id
        pipelineName pipeline_name
        table? sap_table
        message message"""),
    "users": Model("app_user", """
        id user_id
        username user_name
        displayName display_name
        email email
        role role
        permissions.create can_create bool
        permissions.alter can_alter bool
        permissions.delete can_delete bool
        permissions.execute can_execute bool
        active is_active bool
        mustChangePassword must_change_password bool
        passwordHash password_hash
        createdAt created_at time
        updatedAt updated_at time
        lastLoginAt last_login_at time
        lastLoginIp last_login_ip"""),
    "sessions": Model("app_session", """
        id token_hash
        userId user_id
        createdAt created_at time
        expiresAt expires_at timeiso
        lastSeenAt last_seen_at time
        ip ip
        userAgent user_agent"""),
    "activity": Model("activity_log", """
        id activity_id
        ts logged_at time
        action action
        outcome outcome
        userId user_id
        username user_name
        displayName display_name
        ip ip
        userAgent user_agent
        entityType entity_type
        entityId entity_id
        entityName entity_name
        details details json"""),
    "sqlTemplates": Model("sql_template", """
        id template_id
        name template_name
        report report
        module module
        systems systems texts
        tcode tcode
        description description
        grain grain
        sql sql_text
        params params json
        tables source_tables json
        pipelineFilters pipeline_filters json
        outputTable output_table
        version version int
        kind template_kind
        builtIn is_built_in bool
        source? source
        ownerId? owner_id
        ownerName? owner_name
        clientId? client_id ref
        baseTemplateId? base_template_id
        baseVersion? base_version int
        copiedFromId? copied_from_id
        sharedWith? shared_with texts
        sharedWithAll? shared_with_all bool
        sharedBy? shared_by
        sharedAt? shared_at time
        createdAt created_at time
        createdBy created_by
        updatedAt updated_at time
        updatedBy updated_by"""),
    "transformations": Model("pipeline_sql_step", """
        id step_id
        pipelineId pipeline_id
        order step_order int
        name step_name
        description description
        sql sql_text
        params params json
        paramDefs param_defs json
        templateId template_id
        templateVersion template_version int
        kind step_kind
        output.schema output_schema
        output.table output_table
        output.mode output_mode
        output.uniqueKey unique_key texts
        active is_active bool
        version version int
        lastRun.at last_run_at time
        lastRun.status last_run_status
        lastRun.rows last_run_rows big
        lastRun.durationMs last_run_ms big
        lastRun.error last_run_error
        createdAt created_at time
        createdBy created_by
        updatedAt updated_at time
        updatedBy updated_by""", "lastRun", [
        Child("history", Model("sql_step_version", """
            version version int
            sql sql_text
            params params json
            output.schema output_schema
            output.table output_table
            output.mode output_mode
            output.uniqueKey unique_key texts
            savedAt saved_at time
            savedBy saved_by"""))]),
}
assert set(MODELS) == set(COLLECTIONS)

#: child table -> its key columns: the parent's key, then the position in the list
CHILD_KEYS = {
    "portal.pipeline_table": ("pipeline_id", "position"),
    "portal.pipeline_table_column": ("pipeline_id", "table_position", "column_position"),
    "portal.run_table": ("run_id", "position"),
    "portal.run_sql_step": ("run_id", "position"),
    "portal.sql_step_version": ("step_id", "position"),
}

MESSAGES = {       # constraint -> what the user reads (the services check these first; this catches races and SQL edits)
    "ux_client_code": "A client with this name or code already exists.",
    "ux_client_name": "A client with this name or code already exists.",
    "ux_pipeline_client_name": "This client already has a pipeline with this name.",
    "ux_pipeline_sql_step_output": "Another step already writes to this report table.",
    "ux_run_one_active": "The pipeline is already running.",
    "app_user_user_name_key": "There is already a user with this name.",
    "pipeline_source_connection_id_fkey": "The SAP connection of the pipeline does not exist, or is still used by a pipeline.",
    "pipeline_target_connection_id_fkey": "The PostgreSQL connection of the pipeline does not exist, or is still used by a pipeline.",
}


# ==================================================================== the store
class _Cache:
    __slots__ = ("version", "rewrite", "rows", "last_seq")

    def __init__(self, version: int, rewrite: int):
        self.version, self.rewrite, self.last_seq = version, rewrite, 0
        self.rows: Dict[str, Any] = {}          # id -> record, in the order they were saved


class PostgresRepository(Repository):
    def __init__(self, connect: Callable[[], Any], *, exclusive: bool = True):
        """connect() opens a psycopg2 connection to the portal database. exclusive=False: for the setup script."""
        import psycopg2.errors
        from psycopg2 import extras
        self._pg, self._extras = psycopg2, extras
        self._connect, self._exclusive = connect, exclusive
        self._lock = threading.RLock()
        self._conn: Any = None
        self._cur: Any = None                    # set while a transaction is open
        self._cache: Dict[str, _Cache] = {}
        self._touched: set = set()
        with self._transaction():
            self._cur.execute("SELECT to_regclass('portal.schema_info')::text")
            found = self._cur.fetchone()[0]
            if found:
                self._cur.execute("SELECT max(version) FROM portal.schema_info")
                found = self._cur.fetchone()[0]
        if found != SCHEMA_VERSION:
            self.close()
            raise ApiError(503, "DATABASE_NOT_READY", f"The portal database has no portal tables of version {SCHEMA_VERSION}.",
                           "Run db\\portal_database\\setup_database.py first (see its README).")

    # ---------------------------------------------------------------- connection and transactions
    def close(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
            self._cache.clear()
            if conn is not None:
                try:
                    conn.close()
                except Exception:       # the connection is already gone
                    pass

    def _open(self) -> Any:
        if self._conn is None or self._conn.closed:
            conn = self._connect()
            conn.autocommit = True       # transactions are opened explicitly below
            self._extras.register_default_json(conn, globally=False)
            self._extras.register_default_jsonb(conn, globally=False)
            with conn.cursor() as cur:
                cur.execute("SET timezone = 'UTC'; SET statement_timeout = '60s'")
                if self._exclusive:
                    for _ in range(10):          # an API that is just stopping still holds it for a moment
                        cur.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,))
                        if cur.fetchone()[0]:
                            break
                        time.sleep(0.3)
                    else:
                        conn.close()
                        raise ApiError(503, "DATABASE_IN_USE", "Another portal API is already using this portal database.",
                                       "Stop the other one, or give this one its own database (PORTAL_DB_NAME).")
            self._conn = conn
        return self._conn

    @contextmanager
    def _transaction(self, isolation: str = "READ COMMITTED") -> Iterator[None]:
        """Joins the open transaction, or runs one. Nothing in it is saved, or kept in memory, if it fails."""
        with self._lock:
            if self._cur is not None:
                yield
                return
            for attempt in (1, 2, 3):
                try:
                    cur = self._open().cursor()
                    cur.execute(f"BEGIN ISOLATION LEVEL {isolation}")
                    break
                except (self._pg.OperationalError, self._pg.InterfaceError) as exc:
                    self._drop_connection()
                    if attempt == 3:
                        raise self._unavailable(exc) from exc
                    time.sleep(0.3 * attempt)
            self._cur, self._touched = cur, set()
            try:
                yield
                cur.execute("COMMIT")
            except BaseException as exc:
                for c in self._touched:
                    self._cache.pop(c, None)
                try:
                    cur.execute("ROLLBACK")
                except Exception:
                    self._drop_connection()
                if isinstance(exc, self._pg.IntegrityError):
                    raise self._conflict(exc) from exc
                if isinstance(exc, (self._pg.OperationalError, self._pg.InterfaceError)):
                    raise self._unavailable(exc) from exc
                raise
            finally:
                self._cur = None
                try:
                    cur.close()
                except Exception:
                    pass

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._transaction():
            yield

    def _drop_connection(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    @staticmethod
    def _unavailable(exc: Exception) -> ApiError:
        log.error("Portal database: %s", str(exc).strip())
        return ApiError(503, "DATABASE_UNAVAILABLE", "The portal database cannot be reached or did not answer.",
                        "Check that PostgreSQL is running and the PORTAL_DB_* settings; details are in logs/portal_api.log.")

    @staticmethod
    def _conflict(exc: Exception) -> ApiError:
        name = getattr(exc.diag, "constraint_name", None) or ""
        log.warning("Portal database refused a change: %s", exc.diag.message_primary)
        return ApiError(409, "CONFLICT", MESSAGES.get(name, "The change does not fit the other records in the portal database."),
                        None if name in MESSAGES else f"Rule: {name or exc.diag.message_primary}.")

    # ---------------------------------------------------------------- reading
    def _versions(self, collection: str, lock: bool = False) -> Tuple[int, int]:
        self._cur.execute("SELECT version, rewrite_version FROM portal.store_version WHERE collection = %s"
                          + (" FOR UPDATE" if lock else ""), (collection,))
        return self._cur.fetchone()

    def _load(self, collection: str, lock: bool = False) -> _Cache:
        """The collection as it is in the database now. Runs inside a transaction; lock=True before a change."""
        version, rewrite = self._versions(collection, lock)
        c = self._cache.get(collection)
        if c is not None and c.version == version:
            return c
        self._touched.add(collection)            # read inside a change that may still be undone
        if collection == META:
            c = _Cache(version, rewrite)
            self._cur.execute("SELECT setting_key, setting_value FROM portal.app_setting ORDER BY setting_key")
            c.rows = dict(self._cur.fetchall())
        else:
            model = MODELS[collection]
            # Only new records since the last read (run logs, activity): read just those.
            append = c is not None and c.rewrite == rewrite and not model.children
            if not append:
                c = _Cache(version, rewrite)
            else:
                self._cache.pop(collection)      # not usable if reading stops half way
            for seq, rec in self._read(model, c.last_seq):
                c.rows[rec["id"]] = rec
                c.last_seq = seq
            c.version, c.rewrite = version, rewrite
        self._cache[collection] = c
        return c

    def _read(self, model: Model, after: int) -> Iterator[Tuple[int, Record]]:
        kids = [self._read_children(ch.model) for ch in model.children]
        self._cur.execute(f"SELECT seq, {', '.join(model.columns)} FROM {model.table} WHERE seq > %s ORDER BY seq", (after,))
        for seq, *vals in self._cur.fetchall():
            yield seq, model.decode(vals, [k.get((vals[0],), []) for k in kids])

    def _read_children(self, model: Model) -> Dict[tuple, List[Any]]:
        """All rows of a child table by the key of their parent row."""
        kids = [self._read_children(ch.model) for ch in model.children]
        keys = CHILD_KEYS[model.table]
        self._cur.execute(f"SELECT {', '.join(keys + tuple(model.columns))} FROM {model.table} ORDER BY {', '.join(keys)}")
        out: Dict[tuple, List[Any]] = {}
        for row in self._cur.fetchall():
            key = row[:len(keys)]
            out.setdefault(key[:-1], []).append((list(row[len(keys):]), [k.get(key, []) for k in kids]))
        return out

    @contextmanager
    def _reading(self, collection: str) -> Iterator[_Cache]:
        if collection != META and collection not in MODELS:
            raise KeyError(f"Unknown collection {collection}")
        with self._transaction("REPEATABLE READ"):
            yield self._load(collection)

    def list(self, collection: str, where: Callable[[Record], bool] | None = None) -> list[Record]:
        with self._reading(collection) as c:
            return [copy.deepcopy(r) for r in c.rows.values() if where is None or where(r)]

    def find_one(self, collection: str, where: Callable[[Record], bool]) -> Record | None:
        with self._reading(collection) as c:
            return next((copy.deepcopy(r) for r in c.rows.values() if where(r)), None)

    def get(self, collection: str, record_id: str) -> Record | None:
        with self._reading(collection) as c:
            return copy.deepcopy(c.rows.get(record_id))

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._reading(META) as c:
            return copy.deepcopy(c.rows[key]) if key in c.rows else default

    # ---------------------------------------------------------------- writing
    @contextmanager
    def _writing(self, collection: str) -> Iterator[_Cache]:
        """The current records, with other writers of the collection kept out until the transaction ends."""
        if collection != META and collection not in MODELS:
            raise KeyError(f"Unknown collection {collection}")
        with self._transaction():
            c = self._load(collection, lock=True)
            self._touched.add(collection)
            yield c
            c.version, c.rewrite = self._versions(collection)      # our own change is already in `c`

    def _values(self, model: Model, vals: List[Any]) -> List[Any]:
        kinds = [f.kind for f in model.fields] + ["json"]
        return [self._extras.Json(v, dumps=_dumps) if v is not None and k == "json" else v for v, k in zip(vals, kinds)]

    def _insert_rows(self, model: Model, rows: List[List[Any]], keys: Tuple[str, ...] = (), returning: str = "") -> list:
        if not rows:
            return []
        return self._extras.execute_values(
            self._cur, f"INSERT INTO {model.table} ({', '.join(keys + tuple(model.columns))}) VALUES %s{returning}", rows,
            page_size=500, fetch=bool(returning)) or []

    def _insert_children(self, model: Model, parents: List[Tuple[tuple, List[List[Any]]]]) -> None:
        for i, ch in enumerate(model.children):
            entries = [(key + (pos,), vals, kids) for key, all_kids in parents
                       for pos, (vals, kids) in enumerate(all_kids[i])]
            self._insert_rows(ch.model, [list(key) + self._values(ch.model, vals) for key, vals, _ in entries],
                              CHILD_KEYS[ch.model.table])
            self._insert_children(ch.model, [(key, kids) for key, _, kids in entries])

    def insert(self, collection: str, record: Record) -> Record:
        self.insert_many(collection, [record])
        return copy.deepcopy(record)

    def insert_many(self, collection: str, records: Iterable[Record]) -> None:
        records = [_clean(r) for r in records]
        if not records:
            return
        with self._writing(collection) as c:
            model = MODELS[collection]
            encoded = [model.encode(r) for r in records]
            got = self._insert_rows(model, [self._values(model, v) for v, _ in encoded], returning=" RETURNING seq")
            self._insert_children(model, [((v[0],), k) for v, k in encoded])
            for r in records:
                c.rows[r["id"]] = r
            c.last_seq = max(c.last_seq, max(s for s, in got))

    def update(self, collection: str, record_id: str, changes: Record) -> Record:
        with self._writing(collection) as c:
            old = c.rows.get(record_id)
            if old is None:
                raise KeyError(record_id)
            new = {**old, **{k: _clean(v) for k, v in changes.items() if v is not DELETE}}
            for k, v in changes.items():
                if v is DELETE:
                    new.pop(k, None)
            model = MODELS[collection]
            (was, had), (vals, kids) = model.encode(old), model.encode(new)
            cols = [i for i, (a, b) in enumerate(zip(was, vals)) if not (a == b if isinstance(a, datetime) else _same(a, b))]
            if cols:
                ready = self._values(model, vals)
                self._cur.execute(f"UPDATE {model.table} SET {', '.join(f'{model.columns[i]} = %s' for i in cols)} "
                                  f"WHERE {model.columns[0]} = %s", [ready[i] for i in cols] + [record_id])
            for i, ch in enumerate(model.children):
                if had[i] != kids[i]:
                    self._cur.execute(f"DELETE FROM {ch.model.table} WHERE {CHILD_KEYS[ch.model.table][0]} = %s", (record_id,))
                    only = [kids[j] if j == i else [] for j in range(len(kids))]
                    self._insert_children(model, [((record_id,), only)])
            c.rows[record_id] = new
            return copy.deepcopy(new)

    def delete(self, collection: str, record_id: str) -> bool:
        with self._writing(collection) as c:
            if record_id not in c.rows:
                return False
            model = MODELS[collection]
            self._cur.execute(f"DELETE FROM {model.table} WHERE {model.columns[0]} = %s", (record_id,))
            del c.rows[record_id]
            return True

    def set_meta(self, key: str, value: Any) -> None:
        value = _clean(value)
        with self._writing(META) as c:
            self._cur.execute("INSERT INTO portal.app_setting (setting_key, setting_value) VALUES (%s, %s) "
                              "ON CONFLICT (setting_key) DO UPDATE SET setting_value = excluded.setting_value, updated_at = now()",
                              (key, self._extras.Json(value, dumps=_dumps)))
            c.rows[key] = value

    def forget(self) -> None:
        """Read everything from the tables again."""
        with self._lock:
            self._cache.clear()

    def all_meta(self) -> Dict[str, Any]:
        with self._reading(META) as c:
            return copy.deepcopy(c.rows)


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)


# ==================================================================== settings
def connection_settings(database: Optional[str] = None) -> Dict[str, Any]:
    """PORTAL_DB_* from the environment / PICFARE .env. Host, port, user and password fall back to PG_*."""
    env = os.environ
    own_user = env.get("PORTAL_DB_USER")
    return {
        "host": env.get("PORTAL_DB_HOST") or env.get("PG_HOST") or "127.0.0.1",
        "port": int(env.get("PORTAL_DB_PORT") or env.get("PG_PORT") or 5432),
        "dbname": database or env.get("PORTAL_DB_NAME") or "sap_integration_portal",
        "user": own_user or env.get("PG_USER"),
        # PG_PASSWORD belongs to PG_USER; an own user needs its own password (or a pgpass file)
        "password": env.get("PORTAL_DB_PASSWORD") or (None if own_user else env.get("PG_PASSWORD")),
        "sslmode": env.get("PORTAL_DB_SSLMODE") or "prefer",
        "connect_timeout": 5, "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3,
        "application_name": "sap_integration_portal", "client_encoding": "UTF8",
    }


def open_store(picfare_root: Path, store_path: Path) -> PostgresRepository:
    """The store the API uses. Refuses an empty database while a JSON store exists: starting with it would look as if
    every client and pipeline were gone."""
    from ..gateways.legacy import psycopg2
    driver = psycopg2(picfare_root)              # registers the libpq DLL folder on Windows
    s = connection_settings()
    repo = PostgresRepository(lambda: driver.connect(**s))
    if store_path.exists() and not repo.all_meta() and not repo.list("clients") and not repo.list("users"):
        repo.close()
        raise ApiError(503, "DATABASE_EMPTY", f"The portal database is empty, but {store_path.name} holds the portal's records.",
                       "Run db\\portal_database\\setup_database.py --import (or --start-empty for a new portal).")
    return repo
