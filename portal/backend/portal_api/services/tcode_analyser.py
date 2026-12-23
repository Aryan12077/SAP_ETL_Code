"""SAP T-code Analyser: backtrack a (custom) t-code to its program, tables, function modules and ABAP source.

Step 1 of TCODE_BACKTRACKING_PLAYBOOK.md from the portal, next to the Query Tool.

    analyse   a background job runs PICFARE/sap_tcode_analyser.py as a subprocess (like the extractor for runs and
              the preview tool for the Query Tool), so pyrfc and the RFC SDK stay out of the API process. It reads
              SAP repository tables over RFC (read only), saves the custom ABAP source under
              Claude outputs/tcode_source/<SYSTEM>/<TCODE>/ and upserts <schema>.sap_<x>_tcode_registry /
              sap_<x>_tcode_dependencies. The page follows the job's live log.
    registry  the t-codes analysed so far and one t-code's dependencies are read from that registry in
              PostgreSQL (no SAP call), through the chosen PostgreSQL connection.
    source    the saved .abap files are served from disk (needs the execute permission: it is customer code).

The connection file handed to the script holds secret *references* only, never passwords.
"""
from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from ..errors import ApiError
from .common import new_id, now

TCODE_RE = re.compile(r"^[A-Z0-9_/]{1,20}$")
SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
SOURCE_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,60}$")
#: the backtrack makes a few dozen RFC calls and takes about a minute; this only stops a hung run
JOB_TIMEOUT_S = int(os.getenv("PORTAL_TCODE_TIMEOUT_S", "900"))
LOG_LINES = 400
KEEP_JOBS = 30

HEADER_COLS = (
    "tcode", "tcode_desc", "program_name", "effective_program", "screen_no", "called_tcode", "param_object",
    "tcode_package", "tcode_author", "program_package", "package_desc", "parent_package", "software_component",
    "app_component", "app_component_desc", "program_type", "program_appl", "program_created_by",
    "program_created_on", "program_changed_by", "program_changed_on", "function_group", "include_count",
    "table_count", "view_count", "function_count", "auth_object_count", "role_count", "extract_warnings",
    "source_connection_id", "sap_system_type", "sap_language", "metadata_sync_ts", "is_active",
    "first_discovered_at", "last_updated_at")
DEP_COLS = ("dep_type", "dep_name", "dep_class", "dep_desc", "dep_source", "extra", "in_metadata_registry",
            "is_active", "metadata_sync_ts")


def schema_label(schema: str) -> str:
    """sap_stg_ups -> UPS (same rule as sap_tcode_analyser.py)."""
    sfx = schema[len("sap_stg_"):] if schema.startswith("sap_stg_") else schema
    return sfx.upper()


def registry_names(schema: str) -> Dict[str, str]:
    sfx = schema_label(schema).lower()
    return {"header": f"sap_{sfx}_tcode_registry", "dependencies": f"sap_{sfx}_tcode_dependencies",
            "metadata": f"sap_{sfx}_metadata"}


def _iso(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else v


class _Job:
    def __init__(self, job_id: str, info: Dict[str, Any]):
        self.id = job_id
        self.info = info
        self.status = "queued"
        self.log: Deque[str] = collections.deque(maxlen=LOG_LINES)
        self.report: Optional[Dict[str, Any]] = None
        self.error: Optional[Dict[str, Any]] = None
        self.started = time.time()
        self.finished_at: Optional[str] = None
        self.proc: Optional[subprocess.Popen] = None

    def view(self, with_log: bool = True) -> Dict[str, Any]:
        out = dict(self.info, id=self.id, status=self.status, finishedAt=self.finished_at, error=self.error,
                   seconds=round(time.time() - self.started, 1) if self.status in ("queued", "running")
                   else (self.report or {}).get("seconds"))
        if with_log:
            out["log"] = list(self.log)
            out["report"] = self.report
        else:
            r = self.report or {}
            out["summary"] = {"tables": (r.get("header") or {}).get("table_count"),
                              "missingTables": len(r.get("missingTables") or []),
                              "sourceFiles": len(r.get("sourceFiles") or [])}
        return out


class TcodeAnalyserService:
    def __init__(self, repo, picfare_root: Path, work_dir: Path, keyring_service: str, fake: bool,
                 pg_params: Callable[[Dict[str, Any]], Dict[str, Any]], connections: Callable[[], Dict[str, Any]],
                 python: Optional[str] = None, tool_path: Optional[Path] = None):
        self.repo = repo
        self.root = Path(picfare_root)
        self.work_dir = Path(work_dir)
        self.keyring_service = keyring_service
        self.fake = fake
        self._pg_params = pg_params
        self._connections = connections
        self.python = python or sys.executable
        self.tool = Path(tool_path or os.getenv("PORTAL_TCODE_ANALYSER", str(self.root / "sap_tcode_analyser.py")))
        self.backtrack = Path(os.getenv("PORTAL_TCODE_BACKTRACK", str(self.root / "UPS" / "UPS_tcode_backtrack.py")))
        self.source_root = Path(os.getenv("PORTAL_TCODE_SOURCE_DIR",
                                          str(self.root / "Claude outputs" / "tcode_source")))
        self._jobs: "collections.OrderedDict[str, _Job]" = collections.OrderedDict()
        self._lock = threading.Lock()
        self._fake_registry: Dict[Tuple[str, str], Dict[str, Any]] = {}

    # ------------------------------------------------------------------ helpers
    def _sap(self, sap_id: str) -> Dict[str, Any]:
        sap = self.repo.get("sapConnections", sap_id)
        if not sap:
            raise ApiError(404, "NOT_FOUND", "The SAP connection no longer exists.")
        if sap.get("connectorType") == "HANA_SQL":
            raise ApiError(422, "NOT_SUPPORTED", "The t-code analyser reads SAP over RFC; choose an RFC connection.")
        return sap

    def _pg(self, sap: Dict[str, Any], pg_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if pg_id:
            pg = self.repo.get("pgConnections", pg_id)
            if not pg:
                raise ApiError(404, "NOT_FOUND", "The PostgreSQL connection no longer exists.")
            return pg
        mine = [c for c in self.repo.list("pgConnections") if c.get("clientId") == sap.get("clientId")]
        shared = [c for c in self.repo.list("pgConnections") if not c.get("clientId")]
        return (mine or shared or [None])[0]

    @staticmethod
    def _default_schema(system_type: Optional[str]) -> str:
        if (system_type or "").upper() == "ECC":
            return os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc")
        return os.getenv("STAGING_SCHEMA_HANA", "sap_stg_hana")

    def _schema(self, sap: Dict[str, Any], chosen: Optional[str]) -> str:
        schema = str(chosen or sap.get("stagingSchema") or self._default_schema(sap.get("systemType"))).strip().lower()
        if not SCHEMA_RE.match(schema):
            raise ApiError(422, "BAD_SCHEMA", f"{schema!r} is not a valid staging schema name.")
        return schema

    @staticmethod
    def _tcode(tcode: str) -> str:
        t = (tcode or "").strip().upper()
        if not TCODE_RE.match(t):
            raise ApiError(422, "BAD_TCODE", f"{tcode!r} is not a valid t-code.", "Use A-Z, 0-9, _ and /, at most 20.")
        return t

    def _source_dir(self, label: str, tcode: str) -> Path:
        """<root>/<SYSTEM>/<TCODE>; falls back to <root>/<TCODE> written by the command-line UPS script."""
        safe = re.sub(r"[^A-Z0-9_]", "_", tcode)
        new = self.source_root / label / safe
        old = self.source_root / safe
        return new if new.is_dir() or not old.is_dir() else old

    def source_files(self, label: str, tcode: str) -> List[Dict[str, Any]]:
        if self.fake:
            return [{"name": n, "lines": s.count("\n") + 1, "bytes": len(s)} for n, s in _demo_source(tcode).items()]
        folder = self._source_dir(label, tcode)
        out = []
        if folder.is_dir():
            for f in sorted(folder.glob("*.abap")):
                try:
                    n = f.read_text(encoding="utf-8", errors="replace").count("\n") + 1
                except OSError:
                    continue
                out.append({"name": f.stem, "lines": n, "bytes": f.stat().st_size,
                            "modifiedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(f.stat().st_mtime))})
        return out

    # ------------------------------------------------------------------ connections
    def connections(self) -> Dict[str, Any]:
        base = self._connections()
        base.pop("toolAvailable", None)
        base.update({"toolAvailable": self.fake or self.tool.exists(),
                     "backtrackAvailable": self.fake or self.backtrack.exists(),
                     "sourceRoot": str(self.source_root), "simulated": self.fake})
        return base

    # ------------------------------------------------------------------ jobs
    def start(self, body: Dict[str, Any], username: str) -> Dict[str, Any]:
        sap = self._sap(body["sapConnectionId"])
        tcode = self._tcode(body.get("tcode", ""))
        schema = self._schema(sap, body.get("stagingSchema"))
        label = schema_label(schema)
        pg = self._pg(sap, body.get("pgConnectionId"))
        if not self.fake:
            if not self.tool.exists():
                raise ApiError(500, "ANALYSER_MISSING", f"The t-code analyser is not installed: {self.tool} not found.",
                               "Copy sap_tcode_analyser.py into the PICFARE folder (next to connections.py).")
            if not self.backtrack.exists():
                raise ApiError(500, "BACKTRACK_MISSING", f"{self.backtrack} not found.",
                               "The analyser uses UPS\\UPS_tcode_backtrack.py; set PORTAL_TCODE_BACKTRACK to move it.")
        with self._lock:
            busy = [j for j in self._jobs.values() if j.status in ("queued", "running")
                    and j.info["sapConnectionId"] == sap["id"]]
            if busy:
                raise ApiError(409, "ANALYSIS_RUNNING",
                               f"{busy[0].info['tcode']} is still being analysed on {sap.get('name')}.",
                               "Wait for it to finish; one analysis runs per SAP connection at a time.")
            job = _Job(new_id("tca"), {
                "tcode": tcode, "sapConnectionId": sap["id"], "sapName": sap.get("name"),
                "systemType": sap.get("systemType"), "stagingSchema": schema, "system": label,
                "pgConnectionId": pg["id"] if pg else None, "pgName": pg.get("name") if pg else None,
                "includeRoles": bool(body.get("includeRoles", True)),
                "scanIncludes": [s.upper() for s in body.get("scanIncludes") or []],
                "startedBy": username, "startedAt": now(), "simulated": self.fake})
            self._jobs[job.id] = job
            while len(self._jobs) > KEEP_JOBS:
                old = next(iter(self._jobs))
                if self._jobs[old].status in ("queued", "running"):
                    break
                self._jobs.pop(old)
        target = self._run_fake if self.fake else self._run
        threading.Thread(target=target, args=(job, sap, pg), name=f"tcode-{job.id}", daemon=True).start()
        return job.view()

    def job(self, job_id: str) -> Dict[str, Any]:
        j = self._jobs.get(job_id)
        if not j:
            raise ApiError(404, "NOT_FOUND", "This analysis is no longer known.",
                           "The portal API may have restarted; the result is still in the t-code registry.")
        return j.view()

    def jobs(self, sap_id: Optional[str] = None) -> List[Dict[str, Any]]:
        items = [j for j in self._jobs.values() if not sap_id or j.info["sapConnectionId"] == sap_id]
        return [j.view(with_log=False) for j in reversed(items)]

    def cancel(self, job_id: str) -> Dict[str, Any]:
        j = self._jobs.get(job_id)
        if not j:
            raise ApiError(404, "NOT_FOUND", "This analysis is no longer known.")
        if j.status in ("queued", "running"):
            j.status = "cancelling"
            if j.proc and j.proc.poll() is None:
                j.proc.kill()
        return j.view()

    def _finish(self, job: _Job, report: Optional[Dict[str, Any]], error: Optional[Dict[str, Any]] = None):
        job.report = report
        if report is not None and not error:
            error = report.get("error")
        job.error = error
        if job.status == "cancelling":
            job.status = "cancelled"
        elif report and report.get("status") == "succeeded":
            job.status = "succeeded"
        elif report and report.get("status") == "not_found":
            job.status = "not_found"
        else:
            job.status = "failed"
        if report is not None:
            report["sourceFiles"] = self.source_files(job.info["system"], job.info["tcode"])
        job.finished_at = now()

    def _run(self, job: _Job, sap: Dict[str, Any], pg: Optional[Dict[str, Any]]) -> None:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        conn_file = self.work_dir / f"{job.id}.connections.json"
        out_file = self.work_dir / f"{job.id}.report.json"
        spec: Dict[str, Any] = {
            "keyringService": self.keyring_service, "stagingSchema": job.info["stagingSchema"],
            "sap": {"systemType": sap.get("systemType"), "params": sap.get("params") or {}, "user": sap.get("user"),
                    "secretRef": sap.get("secretRef")},
        }
        if pg:
            spec["postgres"] = {"host": pg.get("host"), "port": pg.get("port", 5432), "database": pg.get("database"),
                                "user": pg.get("user"), "sslMode": pg.get("sslMode", "prefer"),
                                "secretRef": pg.get("secretRef")}
        cmd: List[str] = [self.python, str(self.tool), f"--connections-file={conn_file}",
                          f"--tcode={job.info['tcode']}", f"--json={out_file}",
                          f"--staging-schema={job.info['stagingSchema']}", f"--source-dir={self.source_root}",
                          f"--backtrack={self.backtrack}", f"--run-by={job.info['startedBy']}"]
        if not job.info["includeRoles"]:
            cmd.append("--no-roles")
        for inc in job.info["scanIncludes"]:
            cmd.append(f"--scan-include={inc}")
        if not pg:
            cmd.append("--no-db")
        env = dict(os.environ, PICFARE_ROOT=str(self.root), PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        report: Optional[Dict[str, Any]] = None
        error: Optional[Dict[str, Any]] = None
        try:
            conn_file.write_text(json.dumps(spec), encoding="utf-8")
            job.status = "running"
            try:
                job.proc = subprocess.Popen(cmd, cwd=str(self.root), env=env, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                            encoding="utf-8", errors="replace", creationflags=flags)
            except OSError as exc:
                error = {"code": "ANALYSER_NOT_STARTED", "message": f"The analyser could not be started: {exc}",
                         "hint": f"Check that {self.python} exists."}
                return
            killer = threading.Timer(JOB_TIMEOUT_S, lambda: job.proc and job.proc.poll() is None and job.proc.kill())
            killer.start()
            try:
                for line in job.proc.stdout:  # type: ignore[union-attr]
                    line = line.rstrip()
                    if line:
                        job.log.append(line)
                job.proc.wait()
            finally:
                killer.cancel()
            if out_file.exists():
                report = json.loads(out_file.read_text(encoding="utf-8"))
            elif job.status != "cancelling":
                timed_out = time.time() - job.started >= JOB_TIMEOUT_S
                error = {"code": "ANALYSER_TIMEOUT" if timed_out else "ANALYSER_FAILED",
                         "message": (f"The analysis did not finish within {JOB_TIMEOUT_S} s." if timed_out else
                                     f"The analyser stopped without a result (exit {job.proc.returncode})."),
                         "hint": "See the log above, or logs\\sap_tcode_analyser_*.log in the PICFARE folder."}
        except Exception as exc:  # noqa: BLE001 - never leave a job 'running'
            error = {"code": "ANALYSER_FAILED", "message": f"{type(exc).__name__}: {exc}", "hint": ""}
        finally:
            for f in (conn_file, out_file):
                try:
                    f.unlink()
                except OSError:
                    pass
            self._finish(job, report, error)

    def _run_fake(self, job: _Job, sap: Dict[str, Any], pg: Optional[Dict[str, Any]]) -> None:
        """Demo / tests: no SAP, no subprocess - a made-up backtrack of the t-code."""
        job.status = "running"
        for line in ("Connecting to SAP (demo) ...", f"Backtracking T-code {job.info['tcode']}",
                     "Source scan: 3 object(s)", "Classification: 6 table(s), 1 view(s)"):
            job.log.append(line)
            time.sleep(0.05)
        rep = _demo_report(job.info)
        if rep.get("status") == "succeeded":
            self._fake_registry[(job.info["stagingSchema"], job.info["tcode"])] = rep
        job.log.append("Done." if rep.get("status") == "succeeded" else rep["error"]["message"])
        self._finish(job, rep)

    # ------------------------------------------------------------------ registry (PostgreSQL, no SAP)
    def _registry_conn(self, sap: Dict[str, Any], pg_id: Optional[str]):
        pg = self._pg(sap, pg_id)
        if not pg:
            raise ApiError(422, "PG_CONNECTION_MISSING", "There is no PostgreSQL connection to read the registry from.",
                           "Add one under Connections → PostgreSQL.")
        from ..gateways import legacy
        try:
            psycopg2 = legacy.psycopg2(self.root)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(503, "REGISTRY_UNAVAILABLE", f"psycopg2 could not be loaded: {exc}")
        try:
            return psycopg2.connect(connect_timeout=10, application_name="picfare_portal_tcode_analyser",
                                    **self._pg_params(pg))
        except psycopg2.OperationalError as exc:
            msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            raise ApiError(503, "REGISTRY_UNAVAILABLE", f"Cannot reach PostgreSQL ({pg.get('name')}): {msg}",
                           "Test the PostgreSQL connection under Connections.")

    @staticmethod
    def _exists(cur, schema: str, table: str) -> bool:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f'"{schema}"."{table}"',))
        return bool(cur.fetchone()[0])

    def registry(self, sap_id: str, staging_schema: Optional[str], pg_id: Optional[str], q: str = "") -> Dict[str, Any]:
        sap = self._sap(sap_id)
        schema = self._schema(sap, staging_schema)
        names = registry_names(schema)
        base = {"stagingSchema": schema, "system": schema_label(schema),
                "registry": f"{schema}.{names['header']}", "items": []}
        qq = (q or "").strip().upper()
        if self.fake:
            items = [self._summary(r["header"], r["missingTables"]) for (s, t), r in self._fake_registry.items()
                     if s == schema and (not qq or qq in t)]
            return dict(base, exists=True, items=items)
        conn = self._registry_conn(sap, pg_id)
        try:
            with conn.cursor() as cur:
                if not self._exists(cur, schema, names["header"]):
                    return dict(base, exists=False)
                miss = "NULL::bigint"
                if self._exists(cur, schema, names["dependencies"]):
                    miss = (f'(SELECT count(*) FROM "{schema}"."{names["dependencies"]}" d WHERE d.tcode = h.tcode '
                            "AND d.source_connection_id = h.source_connection_id AND d.sap_language = h.sap_language "
                            "AND d.is_active AND d.dep_type = 'TABLE' AND d.in_metadata_registry = FALSE)")
                cur.execute(
                    f"""SELECT DISTINCT ON (h.tcode) h.tcode, h.tcode_desc, h.effective_program, h.program_package,
                               h.table_count, h.view_count, h.function_count, h.include_count,
                               h.metadata_sync_ts, h.source_connection_id, {miss}
                        FROM "{schema}"."{names['header']}" h
                        WHERE h.is_active AND (%(q)s = '' OR h.tcode ILIKE %(like)s OR h.tcode_desc ILIKE %(like)s
                                               OR h.effective_program ILIKE %(like)s)
                        ORDER BY h.tcode, h.metadata_sync_ts DESC NULLS LAST LIMIT 500""",
                    {"q": qq, "like": "%" + qq.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"})
                rows = cur.fetchall()
        finally:
            conn.close()
        items = [{"tcode": r[0], "description": r[1], "program": r[2], "package": r[3], "tables": r[4],
                  "views": r[5], "functions": r[6], "includes": r[7], "syncedAt": _iso(r[8]),
                  "sourceConnectionId": r[9], "missingTables": r[10]} for r in rows]
        items.sort(key=lambda i: i["syncedAt"] or "", reverse=True)
        return dict(base, exists=True, items=items)

    @staticmethod
    def _summary(h: Dict[str, Any], missing: List[str]) -> Dict[str, Any]:
        return {"tcode": h["tcode"], "description": h.get("tcode_desc"), "program": h.get("effective_program"),
                "package": h.get("program_package"), "tables": h.get("table_count"), "views": h.get("view_count"),
                "functions": h.get("function_count"), "includes": h.get("include_count"),
                "syncedAt": h.get("metadata_sync_ts"), "sourceConnectionId": h.get("source_connection_id"),
                "missingTables": len(missing)}

    def detail(self, sap_id: str, tcode: str, staging_schema: Optional[str], pg_id: Optional[str]) -> Dict[str, Any]:
        sap = self._sap(sap_id)
        tcode = self._tcode(tcode)
        schema = self._schema(sap, staging_schema)
        names = registry_names(schema)
        label = schema_label(schema)
        if self.fake:
            rep = self._fake_registry.get((schema, tcode))
            if not rep:
                raise ApiError(404, "TCODE_NOT_ANALYSED", f"{tcode} has not been analysed on {label} yet.",
                               "Click Analyse to backtrack it.")
            return dict(rep, sourceFiles=self.source_files(label, tcode))
        conn = self._registry_conn(sap, pg_id)
        try:
            with conn.cursor() as cur:
                if not self._exists(cur, schema, names["header"]):
                    raise ApiError(404, "TCODE_NOT_ANALYSED", f"There is no t-code registry in {schema} yet.",
                                   "Click Analyse to backtrack a t-code; the registry is created on the first run.")
                cur.execute(f'SELECT {", ".join(HEADER_COLS)} FROM "{schema}"."{names["header"]}" '
                            "WHERE tcode = %s ORDER BY is_active DESC, metadata_sync_ts DESC NULLS LAST LIMIT 1",
                            (tcode,))
                row = cur.fetchone()
                if not row:
                    raise ApiError(404, "TCODE_NOT_ANALYSED", f"{tcode} has not been analysed on {label} yet.",
                                   "Click Analyse to backtrack it.")
                header = {c: _iso(v) for c, v in zip(HEADER_COLS, row)}
                deps: List[Dict[str, Any]] = []
                if self._exists(cur, schema, names["dependencies"]):
                    cur.execute(f'SELECT {", ".join(DEP_COLS)} FROM "{schema}"."{names["dependencies"]}" '
                                "WHERE tcode = %s AND source_connection_id = %s AND sap_language = %s AND is_active "
                                "ORDER BY dep_type, dep_name",
                                (tcode, header["source_connection_id"], header["sap_language"]))
                    for r in cur.fetchall():
                        d = {c: _iso(v) for c, v in zip(DEP_COLS, r)}
                        if isinstance(d.get("extra"), str):
                            try:
                                d["extra"] = json.loads(d["extra"])
                            except ValueError:
                                d["extra"] = {}
                        deps.append(d)
        finally:
            conn.close()
        missing = sorted(d["dep_name"] for d in deps if d["dep_type"] == "TABLE" and d["in_metadata_registry"] is False)
        return {"status": "succeeded", "tcode": tcode, "system": label, "sapSystemType": sap.get("systemType"),
                "stagingSchema": schema, "registry": {k: f"{schema}.{v}" for k, v in names.items()},
                "sourceConnectionId": header["source_connection_id"], "language": header["sap_language"],
                "header": header, "dependencies": deps, "missingTables": missing,
                "metadataRegistryRead": any(d["in_metadata_registry"] is not None for d in deps
                                            if d["dep_type"] == "TABLE"),
                "warnings": [w.strip() for w in (header.get("extract_warnings") or "").split(";") if w.strip()],
                "sourceDir": str(self._source_dir(label, tcode)), "sourceFiles": self.source_files(label, tcode),
                "fromRegistry": True}

    # ------------------------------------------------------------------ ABAP source (disk)
    def source(self, sap_id: str, tcode: str, name: str, staging_schema: Optional[str]) -> Dict[str, Any]:
        sap = self._sap(sap_id)
        tcode = self._tcode(tcode)
        if not SOURCE_NAME_RE.match(name or ""):
            raise ApiError(422, "BAD_NAME", "Not a valid source file name.")
        label = schema_label(self._schema(sap, staging_schema))
        if self.fake:
            text = _demo_source(tcode).get(name)
        else:
            path = self._source_dir(label, tcode) / f"{name}.abap"
            try:
                text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
            except OSError:
                text = None
        if text is None:
            raise ApiError(404, "SOURCE_NOT_FOUND", f"No saved source {name} for {tcode} on {label}.",
                           "Analyse the t-code again; the source is saved when the RFC user may read it (S_DEVELOP).")
        return {"tcode": tcode, "system": label, "name": name, "lines": text.count("\n") + 1, "source": text}


# ============================================================================= demo data (fake mode / tests)
def _demo_source(tcode: str) -> Dict[str, str]:
    prog = tcode if tcode.startswith(("Z", "Y")) else f"Z{tcode}"[:20]
    return {
        prog: f"REPORT {prog.lower()}.\nINCLUDE {prog.lower()}_top.\nINCLUDE {prog.lower()}_form.\n\n"
              "START-OF-SELECTION.\n  PERFORM get_data.\n  PERFORM display.\n",
        f"{prog}_TOP": "TABLES: mkpf, mseg.\nDATA: gt_final TYPE STANDARD TABLE OF zst_final,\n"
                       "      gs_final TYPE zst_final.\nSELECT-OPTIONS: s_budat FOR mkpf-budat.\n",
        f"{prog}_FORM": "FORM get_data.\n  SELECT mblnr mjahr budat xblnr FROM mkpf INTO TABLE gt_mkpf\n"
                        "    WHERE budat IN s_budat.\n  SELECT * FROM mseg INTO TABLE gt_mseg\n"
                        "    FOR ALL ENTRIES IN gt_mkpf WHERE mblnr = gt_mkpf-mblnr.\n"
                        "  SELECT * FROM ekko INTO TABLE gt_ekko FOR ALL ENTRIES IN gt_mseg\n"
                        "    WHERE ebeln = gt_mseg-ebeln.\n  SELECT * FROM zmill_info INTO TABLE gt_mill.\n"
                        "ENDFORM.\n",
    }


def _demo_report(info: Dict[str, Any]) -> Dict[str, Any]:
    tcode = info["tcode"]
    label = info["system"]
    schema = info["stagingSchema"]
    names = registry_names(schema)
    base = {"tcode": tcode, "system": label, "sapSystemType": info["systemType"], "stagingSchema": schema,
            "registry": {k: f"{schema}.{v}" for k, v in names.items()}, "sourceConnectionId": label,
            "language": "EN", "simulated": True}
    if tcode.startswith("NOPE"):
        return dict(base, status="not_found", error={"code": "TCODE_NOT_FOUND",
                                                      "message": f"{tcode} is not in TSTC on {label}.",
                                                      "hint": "Check the exact name in SE16N, table TSTC."})
    prog = list(_demo_source(tcode))[0]
    tables = [("MKPF", "Header: Material Document", True), ("MSEG", "Document Segment: Material", True),
              ("EKKO", "Purchasing Document Header", True), ("EKPO", "Purchasing Document Item", True),
              ("ZMILL_INFO", "Mill details per GR", False), ("T024X", "Defect Classes", False)]
    deps = [{"dep_type": "PROGRAM", "dep_name": prog, "dep_class": "1", "dep_desc": None, "dep_source": "TSTC",
             "extra": {}, "in_metadata_registry": None, "is_active": True}]
    deps += [{"dep_type": "INCLUDE", "dep_name": f"{prog}_{s}", "dep_class": None, "dep_desc": None,
              "dep_source": "D010INC", "extra": {}, "in_metadata_registry": None, "is_active": True}
             for s in ("TOP", "FORM")]
    deps += [{"dep_type": "TABLE", "dep_name": n, "dep_class": "TRANSP", "dep_desc": d,
              "dep_source": f"D010TAB,SCAN:{prog}_FORM", "extra": {"access": "READ", "key_fields": ["MANDT"]},
              "in_metadata_registry": known, "is_active": True} for n, d, known in tables]
    deps += [{"dep_type": "VIEW", "dep_name": "V_T024X", "dep_class": "VIEW", "dep_desc": "Defect classes view",
              "dep_source": "D010TAB", "extra": {}, "in_metadata_registry": None, "is_active": True},
             {"dep_type": "FUNCTION", "dep_name": "READ_TEXT", "dep_class": "RFC", "dep_desc": "SAPscript: Read text",
              "dep_source": f"SCAN:{prog}_FORM", "extra": {"function_group": "STXD", "rfc_enabled": True},
              "in_metadata_registry": None, "is_active": True},
             {"dep_type": "RELATION", "dep_name": "MSEG.MBLNR->MKPF", "dep_class": "KEY", "dep_desc": None,
              "dep_source": "DD08L/DD05S", "extra": {"cardinality": "1:CN",
                                                     "join_conditions": ["MSEG.MBLNR = MKPF.MBLNR"]},
              "in_metadata_registry": None, "is_active": True},
             {"dep_type": "AUTH_OBJECT", "dep_name": "M_MSEG_WMB", "dep_class": "Y", "dep_desc": "Goods movements",
              "dep_source": "USOBX_C", "extra": {}, "in_metadata_registry": None, "is_active": True}]
    header = {"tcode": tcode, "tcode_desc": f"{tcode} report (demo)", "program_name": prog, "effective_program": prog,
              "screen_no": "1000", "tcode_package": "Z001", "tcode_author": "DEVELOPER", "program_package": "Z001",
              "package_desc": "Custom developments", "program_type": "1", "program_created_by": "DEVELOPER",
              "program_created_on": "2024-04-01", "program_changed_by": "DEVELOPER",
              "program_changed_on": "2026-06-15", "include_count": 2, "table_count": len(tables), "view_count": 1,
              "function_count": 1, "auth_object_count": 1, "role_count": 0, "extract_warnings": None,
              "source_connection_id": label, "sap_system_type": label, "sap_language": "EN",
              "metadata_sync_ts": now()}
    missing = sorted(n for n, _d, known in tables if not known)
    return dict(base, status="succeeded", header=header, dependencies=deps, missingTables=missing,
                metadataRegistryRead=True, registrySaved=True, warnings=[], seconds=0.3)
