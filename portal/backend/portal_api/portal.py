"""Application container: wires settings, storage, secrets, gateways and services,
and holds the connection / client / pipeline logic the routers call."""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

from .capabilities import capabilities
from .errors import ApiError, not_found
from .gateways.fake import FakePgGateway, FakeSapGateway
from .gateways.postgres import Psycopg2Gateway
from .gateways.sap import PyRfcGateway
from .repository import DELETE, JsonRepository, Repository
from .secrets_store import SecretStore
from .services.common import new_id, now, pick
from .services.pg_service import PgService
from .services.runner import Runner
from .services.notify import Notifier
from .services.scheduler import Scheduler
from .services.query_tool import QueryToolService
from .services.tcode_analyser import TcodeAnalyserService
from .services.activity import ActivityLog
from .services.auth import AuthService
from .services.registry import FakeRegistryGateway, PgRegistryGateway, RegistryService
from .services.sap_service import SapService
from .services.tcodes import FakeTcodeGateway, PgTcodeGateway, TcodeService
from .services.transforms import NoSqlGateway, Psycopg2SqlGateway, TransformService
from .services.pg_service import pg_params as _pg_params
from .services.validation import validate_pipeline
from .settings import Settings

log = logging.getLogger("portal_api")

SAP_PUBLIC = ("id", "clientId", "name", "systemType", "connectorType", "params", "user", "hasPassword",
              "lastTest", "createdAt", "updatedAt")
PG_PUBLIC = ("id", "clientId", "name", "host", "port", "database", "defaultSchema", "user", "sslMode",
             "hasPassword", "lastTest", "createdAt", "updatedAt")
CLIENT_PUBLIC = ("id", "name", "code", "description", "active", "createdAt")


class Portal:
    def __init__(self, settings: Settings, repo: Repository | None = None, secrets: SecretStore | None = None,
                 sap_gateway=None, pg_gateway=None, registry_gateway=None, tcode_gateway=None, sql_gateway=None):
        self.settings = settings
        self.repo = repo or _open_store(settings)
        self.secrets = secrets or SecretStore(settings.keyring_service)
        fake = settings.gateway_mode == "fake"
        self.sap = SapService(sap_gateway or (FakeSapGateway() if fake else PyRfcGateway(settings.picfare_root)),
                              str(settings.catalogue_path), settings.metadata_cache_hours, simulated=fake)
        self.pg = PgService(pg_gateway or (FakePgGateway() if fake else Psycopg2Gateway(settings.picfare_root)),
                            simulated=fake)
        # Tables and columns come from the metadata registry in PostgreSQL - never from SAP at design time.
        locations = settings.registry_schemas or {"ECC": ("sap_stg_ecc", "sap_ecc_metadata"),
                                                  "HANA": ("sap_stg_hana", "sap_hana_metadata")}
        self.registry = RegistryService(registry_gateway or (FakeRegistryGateway(locations) if fake else
                                                             PgRegistryGateway(settings.picfare_root, locations)),
                                        str(settings.catalogue_path))
        # T-codes come from sap_tcode_extractor.py's registry (sap_<system>_tcode_metadata), same schema per system.
        tlocs = {s: (loc[0], os.getenv(f"PORTAL_TCODE_TABLE_{s}", f"sap_{s.lower()}_tcode_metadata"))
                 for s, loc in locations.items()}
        self.tcodes = TcodeService(tcode_gateway or (FakeTcodeGateway(tlocs) if fake else
                                                      PgTcodeGateway(settings.picfare_root, tlocs)),
                                   self.tcode_suggestions)
        self.auth = AuthService(self.repo, settings.session_hours)
        self.activity = ActivityLog(self.repo, settings.trusted_proxies)
        # Runs: the generic extractor (PICFARE/extractor). In fake mode it uses its demo SAP and writes nothing.
        # Transformations: SQL steps run inside the pipeline's PostgreSQL target after the extraction.
        report = settings.report_schemas or {"ECC": "bi_ecc", "HANA": "bi_hana"}
        self.transforms = TransformService(
            self.repo,
            sql_gateway or (Psycopg2SqlGateway(settings.picfare_root) if settings.sql_gateway == "psycopg2"
                            else NoSqlGateway()),
            pg_params=lambda c: _pg_params(c, self.secrets.get(c.get("secretRef"))),
            staging_schemas=[loc[0] for loc in locations.values()], report_schema=report,
            registry_columns=self.registry.staging_columns,
            system_tables=[loc for loc in locations.values()] + [loc for loc in tlocs.values()])
        self.transforms.seed_templates(Path(__file__).parent / "sql_templates")
        self.runner = Runner(self.repo, settings.picfare_root, settings.data_dir / "runs", settings.keyring_service,
                             fake=fake, transform_plan=self._transform_plan, transform_run=self._transform_run)
        # SAP Query Tool: PICFARE/sap_sql_query_preview.py on a live SAP sample (fake mode: its demo SAP)
        self.query_tool = QueryToolService(self.repo, settings.picfare_root, settings.data_dir / "query_tool",
                                           settings.keyring_service, fake=fake, sql_gateway=settings.sql_gateway)
        # SAP T-code Analyser: PICFARE/sap_tcode_analyser.py backtracks a t-code (RFC, read only) into the t-code
        # registry next to the staging schema and saves its custom ABAP source (fake mode: made-up result)
        self.tcode_analyser = TcodeAnalyserService(
            self.repo, settings.picfare_root, settings.data_dir / "tcode_analyser", settings.keyring_service,
            fake=fake, pg_params=lambda c: _pg_params(c, self.secrets.get(c.get("secretRef"))),
            connections=self.query_tool.connections)
        # Built-in scheduler (IST) and e-mail alerts for missed / failed scheduled runs
        self.notifier = Notifier(self.repo, self.secrets)
        self.scheduler = Scheduler(self.repo, self._scheduled_run,
                                   lambda pid: self._running(pid) or self.runner.is_running(pid),
                                   self.notifier, self.activity)

    def _scheduled_run(self, pid: str) -> dict:
        e = self.start_execution(pid, None, "auto", trigger="schedule")
        self.repo.update("executions", e["id"], {"startedBy": "scheduler"})
        return e

    def set_schedule_paused(self, pid: str, paused: bool) -> dict:
        p = self._pipeline(pid)
        sched = dict(p.get("schedule") or {}, paused=bool(paused))
        self.repo.update("pipelines", pid, {"schedule": sched})      # no new pipeline version for pause / resume
        return self.scheduler.pipeline_view(self._pipeline(pid))

    # ================================================================ transformations
    def _transform_plan(self, pid: str) -> list:
        return [{"stepId": s["id"], "name": s["name"], "output": f"{s['output']['schema']}.{s['output']['table']}",
                 "mode": s["output"]["mode"], "status": "pending", "rows": None, "durationMs": None}
                for s in self.transforms.list_steps(pid) if s.get("active")]

    def _transform_run(self, pid: str, log_fn, on_step, cancelled):
        if isinstance(self.transforms.gw, NoSqlGateway):
            plan = self._transform_plan(pid)
            for r in plan:
                r["status"] = "skipped"
                on_step(r)
            log_fn("WARNING", "Demo mode: transformations were skipped (no PostgreSQL target).")
            return plan
        return self.transforms.run_steps(pid, log_fn, on_step, cancelled)

    def run_transformations(self, pid: str) -> dict:
        p = self._pipeline(pid)
        if self._running(pid) or self.runner.is_running(pid):
            raise ApiError(409, "ALREADY_RUNNING", "This pipeline is already running.",
                           "Wait for the current run to finish or cancel it.")
        if not self._transform_plan(pid):
            raise ApiError(409, "NO_STEPS", "This pipeline has no active transformation steps.")
        return self.runner.start_transforms(p)

    def staging_browser(self, pid: str) -> list:
        """Staging tables the pipeline's SQL can use: its own first, then other pipelines' (same client, system
        and target), with column descriptions from the metadata registry."""
        p = self._pipeline(pid)
        system = (p.get("source") or {}).get("systemType") or "HANA"
        out = []
        for name, ref in self.transforms.staging_tables(p).items():
            reg = self.registry.staging_columns(system, name) or {}
            desc = reg.get("descriptions") or {}
            cols = list(ref["columns"])
            for k in reg.get("keys") or []:
                if k not in cols:
                    cols.insert(0, k)
            order = {c: i for i, c in enumerate(reg.get("columns") or [])}
            cols.sort(key=lambda c: order.get(c, 9999))
            out.append({**{k: ref[k] for k in ("sapTable", "schema", "table", "pipelineId", "pipelineName", "own")},
                        "description": reg.get("description") or "",
                        "columns": [{"name": c, "description": desc.get(c, ""), "isKey": c in (reg.get("keys") or [])}
                                    for c in cols]})
        out.sort(key=lambda r: (not r["own"], r["sapTable"]))
        return out

    def capabilities(self) -> dict:
        caps = capabilities()
        locations = self.settings.registry_schemas or {}
        caps["stagingSchemas"] = {s: loc[0] for s, loc in locations.items()} or {"ECC": "sap_stg_ecc", "HANA": "sap_stg_hana"}
        caps["metadataRegistry"] = {s: f"{loc[0]}.{loc[1]}" for s, loc in locations.items()}
        caps["tcodeRegistry"] = {s: self.tcodes.location(s) for s in ("ECC", "HANA")}
        caps["reportSchemas"] = self.transforms.report_schema
        caps["sqlPreview"] = not isinstance(self.transforms.gw, NoSqlGateway)
        return caps

    # ================================================================ metadata (registry)
    def _system_of(self, conn_id: str) -> str:
        return self._sap(conn_id)["systemType"]

    def search_tables(self, conn_id: str, **kw) -> dict:
        return self.registry.search(self._system_of(conn_id), **kw)

    def table_metadata(self, conn_id: str, table: str) -> dict:
        return self.registry.table_metadata(self._system_of(conn_id), table)

    def registry_summary(self) -> list:
        return [dict(r, **self.tcodes.summary(r["system"])) for r in self.registry.summary()]

    def tcode_suggestions(self) -> list:
        """T-codes from the catalogue's existing pipelines plus those already used in portal pipelines."""
        import re
        import yaml  # type: ignore
        out: dict = {}
        path = self.settings.catalogue_path
        modules = {"sales_and_distribution": "Sales", "materials_management_purchasing": "Purchase",
                   "inventory_management": "Inventory", "financial_accounting": "Finance",
                   "production_planning_and_plant_maintenance": "Production & Maintenance",
                   "master_data_and_cross_application": "Masters"}
        if path.exists():
            # parsed once per file version: this runs on every T-code keystroke
            mtime = path.stat().st_mtime
            cached = getattr(self, "_cat_yaml", None)
            if not cached or cached[0] != mtime:
                cached = self._cat_yaml = (mtime, yaml.safe_load(path.read_text(encoding="utf-8")) or {})
            data = cached[1]
            for key, mod in (data.get("modules") or {}).items():
                for pl in mod.get("pipelines") or []:
                    for code in str(pl.get("tcode_equivalent") or "").split("/"):
                        code = code.strip().upper()
                        if re.fullmatch(r"[A-Z0-9_/]{2,30}", code) and code not in out:
                            out[code] = {"tcode": code, "label": pl.get("name", ""), "module": modules.get(key),
                                         "source": "catalogue"}
        for p in self.repo.list("pipelines"):
            code = (p.get("tcode") or "").upper()
            if code and code not in out:
                out[code] = {"tcode": code, "label": p["name"], "module": p.get("module"), "source": "pipeline"}
        return sorted(out.values(), key=lambda x: x["tcode"])

    # ================================================================ seed
    def seed_from_env(self) -> None:
        """First start: create a client and the ECC / HANA / PostgreSQL connections that the
        PICFARE .env already defines. Passwords stay in the .env (secretRef env:<VAR>)."""
        if self.repo.get_meta("seededFromEnv"):
            self._refresh_env_connections()
            return
        if not any(os.getenv(v) for v in ("SAP_ASHOST", "HANA_ASHOST", "PG_HOST")):
            return
        ts = now()
        client = {"id": new_id("cl"), "name": "Picfare", "code": "PICFARE",
                  "description": "Created from the PICFARE .env on first start.", "active": True, "createdAt": ts}
        self.repo.insert("clients", client)
        for profile in ("ECC", "HANA"):
            fields = _env_sap(profile)
            if not fields:
                continue
            self.repo.insert("sapConnections", {
                "id": new_id("sap"), "clientId": client["id"], "connectorType": "RFC_ASHOST",
                "createdAt": ts, "updatedAt": ts, "envProfile": profile, **fields})
        pg = _env_pg()
        if pg:
            self.repo.insert("pgConnections", {"id": new_id("pg"), "clientId": None, "sslMode": "prefer",
                                               "createdAt": ts, "updatedAt": ts, "envProfile": "PG", **pg})
        self.repo.set_meta("seededFromEnv", ts)
        log.info("Seeded client and connections from the PICFARE .env")

    def _refresh_env_connections(self) -> None:
        """Connections still linked to the .env pick up .env changes at every start.

        A changed host, system, client, router, user or password makes the last test result meaningless, so it is
        removed (the list then shows "not tested") and updatedAt moves."""
        for c in self.repo.list("sapConnections", lambda r: r.get("envProfile") in ("ECC", "HANA")):
            fields = _env_sap(c["envProfile"])
            if fields:
                fields.pop("name", None)
                changes: dict[str, Any] = dict(fields)
                if _rfc_target(c) != _rfc_target(fields) or _lasttest_stale(c, _target_sig(_rfc_target(fields))):
                    changes.update({"lastTest": DELETE, "updatedAt": now()})
                    self.sap.forget(c["id"])
                self.repo.update("sapConnections", c["id"], changes)
        for c in self.repo.list("pgConnections", lambda r: r.get("envProfile") == "PG"):
            fields = _env_pg()
            if fields:
                fields.pop("name", None)
                changes = dict(fields)
                if _pg_target(c) != _pg_target(fields) or _lasttest_stale(c, _target_sig(_pg_target(fields))):
                    changes.update({"lastTest": DELETE, "updatedAt": now()})
                self.repo.update("pgConnections", c["id"], changes)

    # ================================================================ clients
    def list_clients(self) -> list[dict]:
        return [pick(c, CLIENT_PUBLIC) for c in sorted(self.repo.list("clients"), key=lambda c: c["name"].lower())]

    def save_client(self, data: dict, client_id: str | None = None) -> dict:
        import re
        name = (data.get("name") or "").strip()
        if not name:
            raise ApiError(422, "VALIDATION_FAILED", "Client name is required.")
        if not re.fullmatch(r"[A-Z0-9_]{2,20}", data.get("code") or ""):
            raise ApiError(422, "VALIDATION_FAILED", "Client code must be 2–20 characters: A–Z, 0–9, _.")
        if self.repo.find_one("clients", lambda c: c["id"] != client_id and (
                c["code"] == data["code"] or c["name"].lower() == name.lower())):
            raise ApiError(409, "CONFLICT", "A client with this name or code already exists.")
        record = {"name": name, "code": data["code"], "description": data.get("description"), "active": data.get("active", True)}
        if client_id:
            if not self.repo.get("clients", client_id):
                raise not_found("Client")
            return pick(self.repo.update("clients", client_id, record), CLIENT_PUBLIC)
        return pick(self.repo.insert("clients", {"id": new_id("cl"), **record, "createdAt": now()}), CLIENT_PUBLIC)

    def delete_client(self, client_id: str) -> dict:
        """Only a client nothing refers to: no connections, pipelines, templates or users of it."""
        c = self.repo.get("clients", client_id)
        if not c:
            raise not_found("Client")
        used = {
            "SAP connection": self.repo.list("sapConnections", lambda r: r.get("clientId") == client_id),
            "PostgreSQL connection": self.repo.list("pgConnections", lambda r: r.get("clientId") == client_id),
            "pipeline": self.repo.list("pipelines", lambda r: r.get("clientId") == client_id),
            "SQL template": self.repo.list("sqlTemplates", lambda r: r.get("clientId") == client_id),
        }
        parts = [f"{len(v)} {k}{'' if len(v) == 1 else 's'}" for k, v in used.items() if v]
        if parts:
            raise ApiError(409, "IN_USE", f"Client '{c['name']}' still has {', '.join(parts)}.",
                           "Delete or move them first, or set the client inactive instead.")
        self.repo.delete("clients", client_id)
        return pick(c, CLIENT_PUBLIC)

    # ================================================================ SAP connections
    def _sap_public(self, c: dict) -> dict:
        return pick({**c, "hasPassword": self.secrets.has(c.get("secretRef"))}, SAP_PUBLIC)

    def _sap(self, conn_id: str) -> dict:
        c = self.repo.get("sapConnections", conn_id)
        if not c:
            raise ApiError(404, "NOT_FOUND", "SAP connection not found.", "Save the source connection first.")
        return c

    def list_sap(self, client_id: str | None) -> list[dict]:
        rows = self.repo.list("sapConnections", lambda c: not client_id or c.get("clientId") == client_id)
        return [self._sap_public(c) for c in sorted(rows, key=lambda c: c["name"].lower())]

    def create_sap(self, data: dict, password: str | None) -> dict:
        self._check_sap(data, require_password=True, password=password)
        ts = now()
        cid = new_id("sap")
        ref = self.secrets.put(cid, password)  # type: ignore[arg-type]
        rec = {"id": cid, **data, "secretRef": ref, "createdAt": ts, "updatedAt": ts}
        try:
            self.repo.insert("sapConnections", rec)
        except Exception:
            self.secrets.delete(ref)
            raise
        return self._sap_public(rec)

    def update_sap(self, conn_id: str, data: dict, password: str | None) -> dict:
        old = self._sap(conn_id)
        self._check_sap(data, require_password=False, password=password)
        changes: dict[str, Any] = {**data, "updatedAt": now(), "envProfile": DELETE}
        if password:
            changes["secretRef"] = self.secrets.put(conn_id, password)
            changes["lastTest"] = DELETE
        elif _rfc_target(old) != _rfc_target(data):
            changes["lastTest"] = DELETE
        self.sap.forget(conn_id)
        return self._sap_public(self.repo.update("sapConnections", conn_id, changes))

    def delete_sap(self, conn_id: str) -> None:
        c = self._sap(conn_id)
        used = self.repo.list("pipelines", lambda p: p["source"].get("connectionId") == conn_id)
        if used:
            raise ApiError(409, "IN_USE", f"Connection is used by {len(used)} pipeline(s): {', '.join(p['name'] for p in used)}.",
                           "Point those pipelines to another connection first.")
        self.repo.delete("sapConnections", conn_id)
        self.secrets.delete(c.get("secretRef"))
        self.sap.forget(conn_id)

    def _check_sap(self, d: dict, require_password: bool, password: str | None) -> None:
        if not (d.get("name") or "").strip():
            raise ApiError(422, "VALIDATION_FAILED", "Connection name is required.")
        if not (d.get("user") or "").strip():
            raise ApiError(422, "VALIDATION_FAILED", "SAP user is required.")
        if not self.repo.get("clients", d.get("clientId") or ""):
            raise ApiError(422, "VALIDATION_FAILED", "Select an existing client for this connection.")
        if require_password and not password:
            raise ApiError(422, "VALIDATION_FAILED", "Password is required for a new connection.")
        router = ((d.get("params") or {}).get("saprouter") or "").strip()
        if router and not SAPROUTER.fullmatch(router):
            raise ApiError(422, "VALIDATION_FAILED", f"SAP router string '{router}' is not valid.",
                           "Use the form /H/<router host>/S/<port>/H/ (one /H/ hop per router, no spaces).")

    def test_sap_params(self, data: dict, password: str | None) -> dict:
        return self.sap.test(data, password, self.capabilities())

    def test_sap_saved(self, conn_id: str) -> dict:
        c = self._sap(conn_id)
        r = self.sap.test(c, self.secrets.get(c.get("secretRef")), self.capabilities())
        self.repo.update("sapConnections", conn_id, {"lastTest": {**r, "target": _target_sig(_rfc_target(c))}})
        return r

    def sap_with_secret(self, conn_id: str) -> tuple[dict, str | None]:
        c = self._sap(conn_id)
        return c, self.secrets.get(c.get("secretRef"))

    # ================================================================ PostgreSQL connections
    def _pg_public(self, c: dict) -> dict:
        return pick({**c, "hasPassword": self.secrets.has(c.get("secretRef"))}, PG_PUBLIC)

    def _pg(self, conn_id: str) -> dict:
        c = self.repo.get("pgConnections", conn_id)
        if not c:
            raise ApiError(404, "NOT_FOUND", "PostgreSQL connection not found.")
        return c

    def list_pg(self, client_id: str | None) -> list[dict]:
        rows = self.repo.list("pgConnections", lambda c: not client_id or c.get("clientId") in (None, client_id))
        return [self._pg_public(c) for c in sorted(rows, key=lambda c: c["name"].lower())]

    def create_pg(self, data: dict, password: str | None) -> dict:
        self._check_pg(data, True, password)
        ts, cid = now(), new_id("pg")
        ref = self.secrets.put(cid, password)  # type: ignore[arg-type]
        rec = {"id": cid, **data, "secretRef": ref, "createdAt": ts, "updatedAt": ts}
        self.repo.insert("pgConnections", rec)
        return self._pg_public(rec)

    def update_pg(self, conn_id: str, data: dict, password: str | None) -> dict:
        old = self._pg(conn_id)
        self._check_pg(data, False, password)
        changes: dict[str, Any] = {**data, "updatedAt": now(), "envProfile": DELETE}
        if password:
            changes["secretRef"] = self.secrets.put(conn_id, password)
            changes["lastTest"] = DELETE
        elif _pg_target(old) != _pg_target(data):
            changes["lastTest"] = DELETE
        return self._pg_public(self.repo.update("pgConnections", conn_id, changes))

    def delete_pg(self, conn_id: str) -> None:
        c = self._pg(conn_id)
        used = self.repo.list("pipelines", lambda p: p["target"].get("connectionId") == conn_id)
        if used:
            raise ApiError(409, "IN_USE", f"Connection is used by {len(used)} pipeline(s).", "Point those pipelines to another target first.")
        self.repo.delete("pgConnections", conn_id)
        self.secrets.delete(c.get("secretRef"))

    def _check_pg(self, d: dict, require_password: bool, password: str | None) -> None:
        if not all((d.get(k) or "").strip() for k in ("name", "host", "database", "user")):
            raise ApiError(422, "VALIDATION_FAILED", "Name, host, database and user are required.")
        if d.get("clientId") and not self.repo.get("clients", d["clientId"]):
            raise ApiError(422, "VALIDATION_FAILED", "The selected client does not exist.")
        if require_password and not password:
            raise ApiError(422, "VALIDATION_FAILED", "Password is required for a new connection.")

    def test_pg_params(self, data: dict, password: str | None, schema: str | None) -> dict:
        return self.pg.test(data, password, schema)

    def test_pg_saved(self, conn_id: str, schema: str | None, table_like: str | None = None) -> dict:
        c = self._pg(conn_id)
        r = self.pg.test(c, self.secrets.get(c.get("secretRef")), schema, table_like)
        self.repo.update("pgConnections", conn_id, {"lastTest": {**r, "target": _target_sig(_pg_target(c))}})
        return r

    # ================================================================ pipelines
    def _pipeline(self, pid: str) -> dict:
        p = self.repo.get("pipelines", pid)
        if not p:
            raise not_found("Pipeline")
        return p

    def _with_last_execution(self, p: dict) -> dict:
        runs = self.repo.list("executions", lambda e: e["pipelineId"] == p["id"])
        if runs:
            last = max(runs, key=lambda e: e["startedAt"])
            p["lastExecution"] = {k: v for k, v in last.items() if k not in ("tables", "progress", "error")}
        return p

    def list_pipelines(self, client_id=None, status=None, module=None, q=None) -> list[dict]:
        def keep(p: dict) -> bool:
            if client_id and p["clientId"] != client_id: return False
            if status and p["status"] != status: return False
            if module and p["module"] != module: return False
            if q and q.lower() not in p["name"].lower() and q.lower() not in p["tcode"].lower(): return False
            return True
        rows = sorted(self.repo.list("pipelines", keep), key=lambda p: p["updatedAt"], reverse=True)
        return [self._with_last_execution(p) for p in rows]

    def get_pipeline(self, pid: str) -> dict:
        return self._with_last_execution(self._pipeline(pid))

    def validate(self, p: dict, pipeline_id: str | None = None, *, live: bool = False) -> dict:
        """Checks against the metadata registry (no SAP call). `live` (activation) turns missing metadata into errors."""
        metadata: dict[str, Any] = {}
        meta_errors: dict[str, str] = {}
        system = (p.get("source") or {}).get("systemType") or "HANA"
        for t in p.get("tables") or []:
            try:
                metadata[t["sapTable"]] = self.registry.table_metadata(system, t["sapTable"])
            except ApiError as exc:
                metadata[t["sapTable"]] = None
                meta_errors[t["sapTable"]] = exc.message + (f" {exc.hint}" if exc.hint else "")
        for s in (p.get("load") or {}).get("signals") or []:      # change-signal tables (CDHDR, BKPF …)
            name = (s.get("table") or "").upper()
            if name and name not in metadata:
                try:
                    metadata[name] = self.registry.table_metadata(system, name)
                except ApiError:
                    metadata[name] = None
        r = validate_pipeline(p, {
            "capabilities": self.capabilities(), "metadata": metadata,
            "sapConnections": self.repo.list("sapConnections"), "pgConnections": self.repo.list("pgConnections"),
            "otherPipelineNames": [x["name"] for x in self.repo.list(
                "pipelines", lambda x: x["clientId"] == p.get("clientId") and x["id"] != pipeline_id)],
            "template": self.repo.get("sqlTemplates", p["templateId"]) if p.get("templateId") else None,
        })
        tcode = (p.get("tcode") or "").strip().upper()
        if tcode:
            try:
                hit = self.tcodes.lookup(tcode, system)
                if hit is None:
                    r["issues"].append({"level": "warning", "step": 1, "field": "tcode",
                                        "message": f"T-code {tcode} is not in the {system} T-code registry "
                                                   f"({self.tcodes.location(system)}).",
                                        "hint": "Check the spelling, or refresh the registry with sap_tcode_extractor.py. "
                                                "The T-code is only a label; the pipeline can still be saved."})
            except ApiError:
                pass  # registry not there yet: the T-code stays a free-text label
        if live:
            # Activation is checked against the metadata registry (DD03L copy in PostgreSQL).
            for table, msg in meta_errors.items():
                r["issues"].append({"level": "error", "step": 4, "table": table,
                                    "message": f"Metadata for {table} could not be read from the registry: {msg}",
                                    "hint": "Fill the registry with sap_metadata_extraction.py, then validate again."})
            if meta_errors:
                r["valid"] = r["activatable"] = False
        return r

    def _check_save(self, p: dict, activate: bool, pipeline_id: str | None) -> None:
        if not p.get("clientId") or not (p.get("name") or "").strip():
            raise ApiError(422, "VALIDATION_FAILED", "A client and a pipeline name are required, even for drafts.")
        if not self.repo.get("clients", p["clientId"]):
            raise ApiError(422, "VALIDATION_FAILED", "The selected client does not exist.")
        if self.repo.find_one("pipelines", lambda x: x["clientId"] == p["clientId"] and x["id"] != pipeline_id
                              and x["name"].strip().lower() == p["name"].strip().lower()):
            raise ApiError(409, "CONFLICT", f'A pipeline named "{p["name"].strip()}" already exists for this client.')
        if activate:
            r = self.validate(p, pipeline_id, live=True)
            if not r["activatable"]:
                raise ApiError(422, "NOT_ACTIVATABLE",
                               "The configuration is valid but uses features the backend cannot run yet."
                               if r["valid"] else "The configuration has errors.",
                               "Saved nothing. Fix the issues, or use Save as Draft.", r["issues"])

    def _snapshot(self, p: dict) -> None:
        self.repo.insert("pipelineVersions", {
            "id": f"{p['id']}@{p['version']}", "pipelineId": p["id"], "version": p["version"],
            "status": p["status"], "savedAt": p["updatedAt"],
            "snapshot": {k: v for k, v in p.items() if k != "lastExecution"}})

    def create_pipeline(self, p: dict, activate: bool) -> dict:
        self._check_save(p, activate, None)
        ts = now()
        rec = {**p, "name": p["name"].strip(), "id": new_id("pl"), "status": "active" if activate else "draft",
               "version": 1, "createdAt": ts, "updatedAt": ts}
        with self.repo.transaction():
            self.repo.insert("pipelines", rec)
            self._snapshot(rec)
        return rec

    def update_pipeline(self, pid: str, p: dict, activate: bool) -> dict:
        old = self._pipeline(pid)
        if self._running(pid):
            raise ApiError(409, "RUNNING", "The pipeline is running. Wait for it to finish or cancel it before editing.")
        self._check_save(p, activate, pid)
        status = "active" if activate else ("draft" if old["status"] == "active" else old["status"])
        with self.repo.transaction():
            rec = self.repo.update("pipelines", pid, {**p, "name": p["name"].strip(), "status": status,
                                                      "version": old["version"] + 1, "updatedAt": now()})
            self._snapshot(rec)
        return self._with_last_execution(rec)

    def set_status(self, pid: str, status: str) -> dict:
        p = self._pipeline(pid)
        if status == "active":
            r = self.validate(p, pid, live=True)
            if not r["activatable"]:
                raise ApiError(422, "NOT_ACTIVATABLE", "The pipeline cannot be activated.",
                               "Open the pipeline and run Validate to see the issues.", r["issues"])
        return self._with_last_execution(self.repo.update("pipelines", pid, {"status": status, "updatedAt": now()}))

    def delete_pipeline(self, pid: str) -> dict:
        p = self._pipeline(pid)
        if self._running(pid) or self.runner.is_running(pid):
            raise ApiError(409, "RUNNING", "The pipeline is running. Cancel the run before deleting it.")
        with self.repo.transaction():
            self.repo.delete("pipelines", pid)
            for v in self.repo.list("pipelineVersions", lambda v: v["pipelineId"] == pid):
                self.repo.delete("pipelineVersions", v["id"])
            for st in self.repo.list("transformations", lambda x: x["pipelineId"] == pid):
                self.repo.delete("transformations", st["id"])     # report tables stay in PostgreSQL
        # run history and logs stay for audit
        return p

    def _running(self, pid: str) -> bool:
        return bool(self.repo.find_one("executions", lambda e: e["pipelineId"] == pid and e["status"] in ("queued", "running")))

    # ================================================================ executions
    def start_execution(self, pid: str, tables: list | None, load_mode: str = "auto", trigger: str = "manual") -> dict:
        p = self._pipeline(pid)
        if p["status"] != "active":
            raise ApiError(409, "NOT_ACTIVE", f"Pipeline is {p['status']}; only active pipelines can be executed.",
                           "Validate and activate the pipeline first." if p["status"] == "draft" else "Enable the pipeline first.")
        if self._running(pid) or self.runner.is_running(pid):
            raise ApiError(409, "ALREADY_RUNNING", "This pipeline is already running.",
                           "Wait for the current run to finish or cancel it.")
        sap = self.repo.get("sapConnections", p["source"].get("connectionId") or "")
        pg = self.repo.get("pgConnections", p["target"].get("connectionId") or "")
        if not sap or not pg:
            raise ApiError(409, "CONNECTION_MISSING", "The pipeline's SAP source or PostgreSQL target no longer exists.",
                           "Edit the pipeline and pick existing connections.")
        if tables:
            unknown = sorted({t.upper() for t in tables} - {t["sapTable"] for t in p["tables"]})
            if unknown:
                raise ApiError(422, "VALIDATION_FAILED", f"Tables not in this pipeline: {', '.join(unknown)}.")
        if load_mode == "full" and (p.get("load") or {}).get("mode") != "incremental":
            load_mode = "auto"            # a full pipeline always reloads in full
        return self.runner.start(p, sap, pg, tables, load_mode, trigger)

    def cancel_execution(self, eid: str) -> dict:
        self.get_execution(eid)
        self.runner.cancel(eid)
        return self.get_execution(eid)

    def list_executions(self, pipeline_id=None, client_id=None, status=None, limit=100) -> list[dict]:
        rows = self.repo.list("executions", lambda e: (not pipeline_id or e["pipelineId"] == pipeline_id)
                              and (not client_id or e["clientId"] == client_id) and (not status or e["status"] == status))
        rows.sort(key=lambda e: e["startedAt"], reverse=True)
        return [{k: v for k, v in e.items() if k not in ("tables", "progress", "error", "transforms")} for e in rows[:limit]]

    def get_execution(self, eid: str) -> dict:
        e = self.repo.get("executions", eid)
        if not e:
            raise not_found("Execution")
        return e

    def list_logs(self, execution_id=None, pipeline_id=None, level=None, q=None, limit=500) -> list[dict]:
        order = ["DEBUG", "INFO", "WARNING", "ERROR"]
        rows = self.repo.list("logs", lambda l: (not execution_id or l["executionId"] == execution_id)
                              and (not pipeline_id or l["pipelineId"] == pipeline_id)
                              and (not level or order.index(l["level"]) >= order.index(level))
                              and (not q or q.lower() in (l["message"] + (l.get("table") or "")).lower()))
        # newest first; entries of the same second keep their written order (reversed), not an arbitrary one
        order_of = {id(r): i for i, r in enumerate(rows)}
        rows.sort(key=lambda l: (l["ts"], order_of[id(l)]), reverse=True)
        return rows[:limit]

    # ================================================================ dashboard
    def dashboard(self) -> dict:
        from datetime import datetime, timedelta, timezone
        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        pipelines = self.repo.list("pipelines")
        recent = [e for e in self.repo.list("executions") if e["startedAt"] >= since]
        return {
            "clients": len(self.repo.list("clients")),
            "sapConnections": len(self.repo.list("sapConnections")),
            "pgConnections": len(self.repo.list("pgConnections")),
            "activePipelines": sum(p["status"] == "active" for p in pipelines),
            "draftPipelines": sum(p["status"] == "draft" for p in pipelines),
            "configuredTables": sum(len(p.get("tables", [])) for p in pipelines),
            "executions": {"succeeded": sum(e["status"] == "succeeded" for e in recent),
                           "failed": sum(e["status"] == "failed" for e in recent),
                           "running": sum(e["status"] in ("queued", "running") for e in recent), "windowDays": 30},
            "recent": self.list_executions(limit=8),
        }


# -------------------------------------------------------------------- helpers
def _open_store(settings: Settings) -> Repository:
    if settings.store == "json":
        return JsonRepository(settings.store_path)
    if settings.store == "postgres":
        from .repository.postgres_store import open_store
        return open_store(settings.picfare_root, settings.store_path)
    raise ApiError(500, "BAD_SETTING", f"PORTAL_STORE is “{settings.store}”; use json or postgres.")


def _env_sap(profile: str) -> dict | None:
    """Mirror connections.get_sap_connection(): ECC uses SAP_*, HANA uses HANA_*."""
    if profile == "ECC":
        keys = {"ashost": "SAP_ASHOST", "sysnr": "SAP_SYSNR", "client": "SAP_CLIENT", "saprouter": "SAP_ROUTER",
                "lang": "SAP_LANG"}
        user, secret, name = "SAP_USER", "SAP_PASSWORD", "SAP ECC (PICFARE .env)"
    else:
        keys = {"ashost": "HANA_ASHOST", "sysnr": "HANA_SYSNR", "client": "HANA_CLIENT", "saprouter": "HANA_ROUTER",
                "lang": "HANA_LANG"}
        user, secret, name = "HANA_USER", "HANA_PASSWD", "SAP S/4HANA (PICFARE .env)"
    if not os.getenv(keys["ashost"]):
        return None
    params = {k: os.getenv(v) for k, v in keys.items() if os.getenv(v)}
    params.setdefault("lang", "EN")
    return {"name": name, "systemType": profile, "params": params, "user": os.getenv(user, ""),
            "secretRef": f"env:{secret}"}


def _env_pg() -> dict | None:
    if not os.getenv("PG_HOST"):
        return None
    return {"name": "Staging PostgreSQL (PICFARE .env)", "host": os.getenv("PG_HOST"),
            "port": int(os.getenv("PG_PORT", "5432")), "database": os.getenv("PG_DATABASE", ""),
            "defaultSchema": os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc"), "user": os.getenv("PG_USER", ""),
            "secretRef": "env:PG_PASSWORD"}


SAPROUTER = re.compile(r"(/H/[^/\s]+(/S/[^/\s]+)?(/W/[^/\s]+)?)+(/H/?)?")


def _pg_target(c: dict) -> tuple:
    return (c.get("host"), str(c.get("port") or ""), c.get("database"), c.get("user"))


def _target_sig(target: tuple) -> str:
    """What a test result was taken against (no secrets), so a later change of settings can be detected."""
    return "|".join("" if v is None else str(v) for v in target)


def _lasttest_stale(c: dict, current_sig: str) -> bool:
    lt = c.get("lastTest") or None
    return bool(lt and lt.get("target") and lt["target"] != current_sig)


def _rfc_target(c: dict) -> tuple:
    p = c.get("params") or {}
    return (p.get("ashost"), p.get("sysnr"), p.get("client"), p.get("saprouter"), c.get("user"))
