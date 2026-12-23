"""SAP Query Tool: preview a transformation query on a small live SAP sample, without running a pipeline.

Runs PICFARE/sap_sql_query_preview.py as a subprocess (like the extractor for runs), so pyrfc, the RFC SDK DLLs
and any crash stay out of the API process. The portal writes a small connections file with the chosen SAP source
and PostgreSQL target - secret *references* only, never passwords - plus the SQL, and reads the tool's JSON report.

    check    --plan: query checks and the read plan; no SAP call at all (field lists come from the registry)
    preview  reads at most `sampleRows` rows of the starting tables (joined tables only for their keys), loads them
             into temporary tables in PostgreSQL, runs the query there and rolls back
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..errors import ApiError
from .common import new_id

#: a PostgreSQL schema name the tool may be pointed at (lower case, no quoting needed)
SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

#: the tool stops itself after 300 s (SAP) + 60 s (PostgreSQL); this is only the backstop
TOOL_TIMEOUT_S = 480


class QueryToolService:
    def __init__(self, repo, picfare_root: Path, work_dir: Path, keyring_service: str, fake: bool,
                 sql_gateway: str = "psycopg2", python: Optional[str] = None, tool_path: Optional[Path] = None):
        self.repo = repo
        self.root = Path(picfare_root)
        self.work_dir = Path(work_dir)
        self.keyring_service = keyring_service
        self.fake = fake
        self.no_database = sql_gateway == "none"
        self.python = python or sys.executable
        self.tool = Path(tool_path or os.getenv("PORTAL_QUERY_TOOL", str(self.root / "sap_sql_query_preview.py")))

    # ------------------------------------------------------------------ helpers
    def _pg_for(self, sap: Dict[str, Any], pg_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if pg_id:
            pg = self.repo.get("pgConnections", pg_id)
            if not pg:
                raise ApiError(404, "NOT_FOUND", "The PostgreSQL connection no longer exists.")
            return pg
        mine = [c for c in self.repo.list("pgConnections") if c.get("clientId") == sap.get("clientId")]
        shared = [c for c in self.repo.list("pgConnections") if not c.get("clientId")]
        return (mine or shared or [None])[0]

    @staticmethod
    def default_schema(system_type: Optional[str]) -> str:
        """The staging schema the tool uses when none is chosen (same as extractor.registry_location)."""
        if (system_type or "").upper() == "ECC":
            return os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc")
        return os.getenv("STAGING_SCHEMA_HANA", "sap_stg_hana")

    def staging_schemas(self, saps: List[Dict[str, Any]]) -> List[str]:
        """Schemas offered in the page: the per-system defaults, UPS, extra ones from PORTAL_STAGING_SCHEMAS
        (comma separated) and any schema set on an SAP connection."""
        names = [os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc"), os.getenv("STAGING_SCHEMA_HANA", "sap_stg_hana"),
                 os.getenv("STAGING_SCHEMA_UPS", "sap_stg_ups")]
        names += [n.strip() for n in os.getenv("PORTAL_STAGING_SCHEMAS", "").split(",")]
        names += [str(c.get("stagingSchema") or "") for c in saps]
        return [n for n in dict.fromkeys(x.lower() for x in names) if SCHEMA_RE.match(n)]

    def connections(self) -> Dict[str, Any]:
        """What the page offers: SAP connections and, per client, the PostgreSQL connection used by default."""
        saps = self.repo.list("sapConnections")
        pgs = self.repo.list("pgConnections")
        return {
            "sap": [{"id": c["id"], "name": c["name"], "systemType": c.get("systemType"), "clientId": c.get("clientId"),
                     "stagingSchema": c.get("stagingSchema") or None,
                     "defaultSchema": (c.get("stagingSchema") or self.default_schema(c.get("systemType"))).lower()}
                    for c in saps if c.get("connectorType", "RFC_ASHOST") != "HANA_SQL"],
            "stagingSchemas": self.staging_schemas(saps),
            "postgres": [{"id": c["id"], "name": c["name"], "clientId": c.get("clientId"), "database": c.get("database")}
                         for c in pgs],
            "toolAvailable": self.tool.exists(),
            "simulated": self.fake,
        }

    # ------------------------------------------------------------------ run
    def run(self, body: Dict[str, Any], username: str) -> Dict[str, Any]:
        mode = body.get("mode") or "preview"
        sap = self.repo.get("sapConnections", body["sapConnectionId"])
        if not sap:
            raise ApiError(404, "NOT_FOUND", "The SAP connection no longer exists.")
        if sap.get("connectorType") == "HANA_SQL":
            raise ApiError(422, "NOT_SUPPORTED", "The query tool reads SAP over RFC; choose an RFC connection.")
        pg = self._pg_for(sap, body.get("pgConnectionId"))
        sap_only = mode == "preview" and self.no_database
        if mode == "preview" and not pg and not sap_only:
            raise ApiError(422, "PG_CONNECTION_MISSING", "There is no PostgreSQL connection to run the query on.",
                           "Add one under Connections → PostgreSQL.")
        if not self.tool.exists():
            raise ApiError(500, "QUERY_TOOL_MISSING", f"The query tool is not installed: {self.tool} not found.",
                           "Copy sap_sql_query_preview.py into the PICFARE folder (next to connections.py).")

        # staging schema + metadata registry: chosen on the page, else the SAP connection's own, else by system type
        schema = str(body.get("stagingSchema") or sap.get("stagingSchema") or "").strip().lower()
        if schema and not SCHEMA_RE.match(schema):
            raise ApiError(422, "BAD_SCHEMA", f"{schema!r} is not a valid staging schema name.")

        self.work_dir.mkdir(parents=True, exist_ok=True)
        qid = new_id("qt")
        conn_file = self.work_dir / f"{qid}.connections.json"
        sql_file = self.work_dir / f"{qid}.sql"
        out_file = self.work_dir / f"{qid}.report.json"
        spec: Dict[str, Any] = {
            "keyringService": self.keyring_service,
            "sap": {"systemType": sap.get("systemType"), "params": sap.get("params") or {}, "user": sap.get("user"),
                    "secretRef": sap.get("secretRef")},
        }
        if schema:
            spec["stagingSchema"] = schema
        if pg:
            spec["postgres"] = {"host": pg.get("host"), "port": pg.get("port", 5432), "database": pg.get("database"),
                                "user": pg.get("user"), "sslMode": pg.get("sslMode", "prefer"),
                                "secretRef": pg.get("secretRef")}
        conn_file.write_text(json.dumps(spec), encoding="utf-8")
        sql_file.write_text(body.get("sql") or "", encoding="utf-8")

        cmd: List[str] = [self.python, str(self.tool), f"--connections-file={conn_file}", f"--sql-file={sql_file}",
                          f"--json={out_file}", f"--rows={int(body.get('rows') or 10)}",
                          f"--sample-rows={int(body.get('sampleRows') or 100)}", f"--run-by={username}"]
        if body.get("companyCodes"):
            cmd.append("--company-codes=" + ",".join(body["companyCodes"]))
        if body.get("plants"):
            cmd.append("--plants=" + ",".join(body["plants"]))
        for k, v in (body.get("params") or {}).items():
            if v is not None and str(v) != "":
                cmd.append(f"--param={k}={v}")
        # field lists always come from the PostgreSQL metadata registry: no RFC call just to look up a table
        # (PORTAL_QUERY_METADATA=auto would let the tool ask SAP DD03L for tables the registry lacks)
        cmd.append("--metadata=" + os.getenv("PORTAL_QUERY_METADATA", "registry"))
        if mode == "check":
            cmd.append("--plan")
        if sap_only:
            cmd.append("--sap-only")
        if self.fake:
            cmd.append("--fake-sap")
        env = dict(os.environ, PICFARE_ROOT=str(self.root), PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            try:
                proc = subprocess.run(cmd, cwd=str(self.root), env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                      errors="replace", timeout=TOOL_TIMEOUT_S, creationflags=flags)
            except subprocess.TimeoutExpired:
                raise ApiError(504, "QUERY_TOOL_TIMEOUT", f"The query tool did not finish within {TOOL_TIMEOUT_S} s.",
                               "Filter the starting table (company codes / plants) or lower the SAP rows per table.")
            except OSError as exc:
                raise ApiError(500, "QUERY_TOOL_NOT_STARTED", f"The query tool could not be started: {exc}",
                               f"Check that {self.python} exists.")
            if not out_file.exists():
                tail = "\n".join((proc.stdout or "").strip().splitlines()[-15:])
                raise ApiError(500, "QUERY_TOOL_FAILED",
                               f"The query tool stopped without a result (exit {proc.returncode}).",
                               "See the details; run it from the PICFARE folder with --verbose to investigate.",
                               details={"output": tail})
            report = json.loads(out_file.read_text(encoding="utf-8"))
        finally:
            for f in (conn_file, sql_file, out_file):
                try:
                    f.unlink()
                except OSError:
                    pass
        report["mode"] = mode
        report["simulated"] = self.fake
        report["connection"] = {"sapConnectionId": sap["id"], "sapName": sap.get("name"),
                                "systemType": sap.get("systemType"),
                                "stagingSchema": report.get("stagingSchema") or schema or
                                self.default_schema(sap.get("systemType")),
                                "pgConnectionId": pg["id"] if pg else None, "pgName": pg.get("name") if pg else None}
        report.pop("source", None)          # temp file name, meaningless to the user
        return report
