"""HTTP routes - /api/v1, contract in portal/docs/API.md.

Every route except /health and /auth/{status,setup,login} needs a signed-in user.
Permissions (services/auth.py):
    read (select)  any signed-in user
    create         new connections / pipelines, connection tests
    alter          edit connections / pipelines, activate / disable, connection tests
    delete         delete connections / pipelines
    execute        start / cancel runs
    admin          users, permissions, clients, activity log, SQL templates
Every change is written to the activity log with user, time and IP.

Handlers are plain `def` so FastAPI runs them in its thread pool (SAP / psycopg2 calls block).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from fastapi import APIRouter, Body, Depends, Query, Request, Response

from .errors import ApiError
from .models import (
    ClientInput, LoginInput, PasswordChange, PasswordReset, PgConnectionInput, PgTestInput, PipelineInput,
    SapConnectionInput, SchemaOnly, SetupInput, StartExecution, StatusChange, UserCreate, UserUpdate,
    ValidateRequest, TemplateInput, ShareInput, StepInput, SqlCheckInput, ReorderInput, ActiveInput, ConvertInput,
    QueryToolInput, TcodeAnalyseInput,
)
from .services import sqltext
from .portal import Portal
from .services.auth import can, public_user

router = APIRouter(prefix="/api/v1")
COOKIE = "portal_session"
OPEN_WHEN_PASSWORD_EXPIRED = ("/api/v1/auth/me", "/api/v1/auth/password", "/api/v1/auth/logout")


def portal(request: Request) -> Portal:
    return request.app.state.portal


def current_user(request: Request, p: Portal = Depends(portal)) -> Dict[str, Any]:
    u = p.auth.session_user(request.cookies.get(COOKIE))
    if not u:
        raise ApiError(401, "UNAUTHENTICATED", "Please sign in.", "Your session may have expired.")
    if u.get("mustChangePassword") and request.url.path not in OPEN_WHEN_PASSWORD_EXPIRED:
        raise ApiError(403, "PASSWORD_CHANGE_REQUIRED", "Set a new password before you continue.")
    return u


def require(*perms: str):
    def dep(request: Request, user: Dict[str, Any] = Depends(current_user), p: Portal = Depends(portal)):
        if not can(user, *perms):
            p.activity.record(request, user, "permission.denied", outcome="denied",
                              details={"method": request.method, "path": request.url.path, "needs": list(perms)})
            need = "administrator rights" if perms == ("admin",) else f"the {' or '.join(perms)} permission"
            raise ApiError(403, "FORBIDDEN", f"You need {need} for this action.",
                           "Ask an administrator to grant it in Admin → Users.")
        return user
    return dep


def _sap_detail(c: Dict[str, Any]) -> Dict[str, Any]:
    prm = c.get("params") or {}
    return {"systemType": c.get("systemType"), "host": prm.get("ashost"), "sysnr": prm.get("sysnr"),
            "client": prm.get("client"), "user": c.get("user"), "connectionClient": c.get("clientId")}


def _pg_detail(c: Dict[str, Any]) -> Dict[str, Any]:
    return {"host": c.get("host"), "port": c.get("port"), "database": c.get("database"), "user": c.get("user"),
            "defaultSchema": c.get("defaultSchema")}


def _changed(old: Dict[str, Any], new: Dict[str, Any], keys) -> list:
    return [k for k in keys if old.get(k) != new.get(k)]


# ---------------------------------------------------------------- system
@router.get("/health")
def health(p: Portal = Depends(portal)):
    return {"status": "ok", "gatewayMode": p.settings.gateway_mode, "store": p.settings.store,
            "scheduler": "running" if p.scheduler.running else "off"}


@router.get("/capabilities")
def get_capabilities(p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.capabilities()


@router.get("/dashboard/summary")
def dashboard(p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.dashboard()


# ---------------------------------------------------------------- auth
def _set_cookie(response: Response, token: str, hours: int) -> None:
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=hours * 3600, path="/")


@router.get("/auth/status")
def auth_status(p: Portal = Depends(portal)):
    return {"setupRequired": p.auth.setup_required()}


@router.post("/auth/setup")
def auth_setup(body: SetupInput, request: Request, response: Response, p: Portal = Depends(portal)):
    if not p.auth.setup_required():
        raise ApiError(409, "ALREADY_SET_UP", "The portal already has users. Sign in instead.")
    user = p.auth.create_user({"username": body.username, "displayName": body.displayName, "role": "admin",
                               "mustChangePassword": False}, body.password)
    full, token = p.auth.login(body.username, body.password, p.activity.ip(request), request.headers.get("user-agent", ""))
    _set_cookie(response, token, p.settings.session_hours)
    p.activity.record(request, full, "auth.setup", entity_type="user", entity_id=user["id"], entity_name=user["username"])
    return {"user": public_user(full)}


@router.post("/auth/login")
def auth_login(body: LoginInput, request: Request, response: Response, p: Portal = Depends(portal)):
    try:
        user, token = p.auth.login(body.username, body.password, p.activity.ip(request),
                                   request.headers.get("user-agent", ""))
    except ApiError as exc:
        p.activity.record(request, None, "auth.login_failed", outcome="failed", username=(body.username or "")[:60],
                          details={"reason": exc.code})
        raise
    _set_cookie(response, token, p.settings.session_hours)
    p.activity.record(request, user, "auth.login", entity_type="user", entity_id=user["id"], entity_name=user["username"])
    return {"user": public_user(user)}


@router.post("/auth/logout", status_code=204)
def auth_logout(request: Request, response: Response, p: Portal = Depends(portal)):
    token = request.cookies.get(COOKIE)
    user = p.auth.session_user(token)
    p.auth.logout(token)
    response.delete_cookie(COOKIE, path="/")
    if user:
        p.activity.record(request, user, "auth.logout", entity_type="user", entity_id=user["id"],
                          entity_name=user["username"])
    response.status_code = 204
    return response


@router.get("/auth/me")
def auth_me(user=Depends(current_user)):
    return {"user": public_user(user)}


@router.post("/auth/password", status_code=204)
def auth_password(body: PasswordChange, request: Request, p: Portal = Depends(portal), user=Depends(current_user)):
    p.auth.change_own_password(user, body.currentPassword, body.newPassword)
    p.activity.record(request, user, "auth.password_changed", entity_type="user", entity_id=user["id"],
                      entity_name=user["username"])
    return Response(status_code=204)


# ---------------------------------------------------------------- admin
@router.get("/admin/users")
def admin_users(p: Portal = Depends(portal), _u=Depends(require("admin"))):
    return p.auth.list_users()


@router.post("/admin/users", status_code=201)
def admin_create_user(body: UserCreate, request: Request, p: Portal = Depends(portal), admin=Depends(require("admin"))):
    data = body.model_dump(exclude={"password"})
    if body.permissions is not None:
        data["permissions"] = body.permissions.model_dump()
    u = p.auth.create_user(data, body.password)
    p.activity.record(request, admin, "user.created", entity_type="user", entity_id=u["id"], entity_name=u["username"],
                      details={"role": u["role"], "permissions": u["permissions"], "active": u["active"]})
    return u


@router.put("/admin/users/{user_id}")
def admin_update_user(user_id: str, body: UserUpdate, request: Request, p: Portal = Depends(portal),
                      admin=Depends(require("admin"))):
    data = body.model_dump()
    data["permissions"] = body.permissions.model_dump() if body.permissions is not None else None
    if data["permissions"] is None:
        data.pop("permissions")
    old, new = p.auth.update_user(user_id, data, admin)
    changes = {k: {"from": old.get(k), "to": new.get(k)} for k in ("role", "permissions", "active", "displayName", "email")
               if old.get(k) != new.get(k)}
    p.activity.record(request, admin, "user.updated", entity_type="user", entity_id=user_id,
                      entity_name=new["username"], details={"changes": changes})
    return new


@router.post("/admin/users/{user_id}/password")
def admin_reset_password(user_id: str, body: PasswordReset, request: Request, p: Portal = Depends(portal),
                         admin=Depends(require("admin"))):
    u = p.auth.set_password(user_id, body.password, body.mustChangePassword)
    p.activity.record(request, admin, "user.password_reset", entity_type="user", entity_id=user_id,
                      entity_name=u["username"], details={"mustChangePassword": body.mustChangePassword})
    return u


@router.delete("/admin/users/{user_id}", status_code=204)
def admin_delete_user(user_id: str, request: Request, p: Portal = Depends(portal), admin=Depends(require("admin"))):
    u = p.auth.delete_user(user_id, admin)
    p.activity.record(request, admin, "user.deleted", entity_type="user", entity_id=user_id, entity_name=u["username"],
                      details={"role": u["role"]})
    return Response(status_code=204)


@router.get("/admin/activity")
def admin_activity(q: str = "", action: str = "", userId: str = "", entityType: str = "", outcome: str = "",
                   dateFrom: str = "", dateTo: str = "", offset: int = Query(0, ge=0),
                   limit: int = Query(50, ge=1, le=500), p: Portal = Depends(portal), _u=Depends(require("admin"))):
    return p.activity.list(q=q, action=action, user_id=userId, entity_type=entityType, outcome=outcome,
                           date_from=dateFrom, date_to=dateTo, offset=offset, limit=limit)


# ---------------------------------------------------------------- clients (admin)
@router.get("/clients")
def list_clients(p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.list_clients()


@router.post("/clients", status_code=201)
def create_client(body: ClientInput, request: Request, p: Portal = Depends(portal), user=Depends(require("admin"))):
    c = p.save_client(body.model_dump())
    p.activity.record(request, user, "client.created", entity_type="client", entity_id=c["id"], entity_name=c["name"],
                      details={"code": c["code"]})
    return c


@router.put("/clients/{client_id}")
def update_client(client_id: str, body: ClientInput, request: Request, p: Portal = Depends(portal),
                  user=Depends(require("admin"))):
    c = p.save_client(body.model_dump(), client_id)
    p.activity.record(request, user, "client.updated", entity_type="client", entity_id=c["id"], entity_name=c["name"],
                      details={"code": c["code"], "active": c["active"]})
    return c


@router.delete("/clients/{client_id}", status_code=204)
def delete_client(client_id: str, request: Request, p: Portal = Depends(portal), user=Depends(require("admin"))):
    c = p.delete_client(client_id)
    p.activity.record(request, user, "client.deleted", entity_type="client", entity_id=client_id, entity_name=c["name"],
                      details={"code": c["code"]})
    return Response(status_code=204)


# ---------------------------------------------------------------- SAP connections
@router.get("/connections/sap")
def list_sap(clientId: Optional[str] = None, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.list_sap(clientId)


@router.post("/connections/sap/test")
def test_sap_params(body: SapConnectionInput, request: Request, p: Portal = Depends(portal),
                    user=Depends(require("create", "alter"))):
    r = p.test_sap_params(body.public(), body.password)
    p.activity.record(request, user, "connection.tested", entity_type="sapConnection", entity_name=body.name,
                      details=dict(_sap_detail(body.public()), ok=r.get("ok"), saved=False),
                      outcome="success" if r.get("ok") else "failed")
    return r


@router.post("/connections/sap", status_code=201)
def create_sap(body: SapConnectionInput, request: Request, p: Portal = Depends(portal), user=Depends(require("create"))):
    c = p.create_sap(body.public(), body.password)
    p.activity.record(request, user, "connection.created", entity_type="sapConnection", entity_id=c["id"],
                      entity_name=c["name"], details=_sap_detail(c))
    return c


@router.put("/connections/sap/{conn_id}")
def update_sap(conn_id: str, body: SapConnectionInput, request: Request, p: Portal = Depends(portal),
               user=Depends(require("alter"))):
    old = p.list_sap(None)
    old_c = next((c for c in old if c["id"] == conn_id), {})
    c = p.update_sap(conn_id, body.public(), body.password)
    p.activity.record(request, user, "connection.updated", entity_type="sapConnection", entity_id=c["id"],
                      entity_name=c["name"], details=dict(_sap_detail(c), passwordChanged=bool(body.password),
                                                          changed=_changed(old_c, c, ("name", "params", "user", "systemType", "connectorType", "clientId"))))
    return c


@router.delete("/connections/sap/{conn_id}", status_code=204)
def delete_sap(conn_id: str, request: Request, p: Portal = Depends(portal), user=Depends(require("delete"))):
    c = next((x for x in p.list_sap(None) if x["id"] == conn_id), None)
    p.delete_sap(conn_id)
    p.activity.record(request, user, "connection.deleted", entity_type="sapConnection", entity_id=conn_id,
                      entity_name=(c or {}).get("name"), details=_sap_detail(c or {}))
    return Response(status_code=204)


@router.post("/connections/sap/{conn_id}/test")
def test_sap_saved(conn_id: str, request: Request, p: Portal = Depends(portal), user=Depends(require("create", "alter"))):
    r = p.test_sap_saved(conn_id)
    c = next((x for x in p.list_sap(None) if x["id"] == conn_id), {})
    p.activity.record(request, user, "connection.tested", entity_type="sapConnection", entity_id=conn_id,
                      entity_name=c.get("name"), details=dict(_sap_detail(c), ok=r.get("ok"), errorCode=r.get("errorCode")),
                      outcome="success" if r.get("ok") else "failed")
    return r


# ---------------------------------------------------------------- PostgreSQL connections
@router.get("/connections/postgres")
def list_pg(clientId: Optional[str] = None, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.list_pg(clientId)


@router.post("/connections/postgres/test")
def test_pg_params(body: PgTestInput, request: Request, p: Portal = Depends(portal),
                   user=Depends(require("create", "alter"))):
    r = p.test_pg_params(body.public(), body.password, body.schema_)
    p.activity.record(request, user, "connection.tested", entity_type="pgConnection", entity_name=body.name,
                      details=dict(_pg_detail(body.public()), ok=r.get("ok"), saved=False),
                      outcome="success" if r.get("ok") else "failed")
    return r


@router.post("/connections/postgres", status_code=201)
def create_pg(body: PgConnectionInput, request: Request, p: Portal = Depends(portal), user=Depends(require("create"))):
    c = p.create_pg(body.public(), body.password)
    p.activity.record(request, user, "connection.created", entity_type="pgConnection", entity_id=c["id"],
                      entity_name=c["name"], details=_pg_detail(c))
    return c


@router.put("/connections/postgres/{conn_id}")
def update_pg(conn_id: str, body: PgConnectionInput, request: Request, p: Portal = Depends(portal),
              user=Depends(require("alter"))):
    old_c = next((c for c in p.list_pg(None) if c["id"] == conn_id), {})
    c = p.update_pg(conn_id, body.public(), body.password)
    p.activity.record(request, user, "connection.updated", entity_type="pgConnection", entity_id=c["id"],
                      entity_name=c["name"], details=dict(_pg_detail(c), passwordChanged=bool(body.password),
                                                          changed=_changed(old_c, c, ("name", "host", "port", "database", "defaultSchema", "user", "sslMode", "clientId"))))
    return c


@router.delete("/connections/postgres/{conn_id}", status_code=204)
def delete_pg(conn_id: str, request: Request, p: Portal = Depends(portal), user=Depends(require("delete"))):
    c = next((x for x in p.list_pg(None) if x["id"] == conn_id), None)
    p.delete_pg(conn_id)
    p.activity.record(request, user, "connection.deleted", entity_type="pgConnection", entity_id=conn_id,
                      entity_name=(c or {}).get("name"), details=_pg_detail(c or {}))
    return Response(status_code=204)


@router.post("/connections/postgres/{conn_id}/test")
def test_pg_saved(conn_id: str, request: Request, body: Optional[SchemaOnly] = Body(default=None),
                  p: Portal = Depends(portal), user=Depends(require("create", "alter"))):
    r = p.test_pg_saved(conn_id, body.schema_ if body else None, body.tableLike if body else None)
    c = next((x for x in p.list_pg(None) if x["id"] == conn_id), {})
    p.activity.record(request, user, "connection.tested", entity_type="pgConnection", entity_id=conn_id,
                      entity_name=c.get("name"), details=dict(_pg_detail(c), ok=r.get("ok"), errorCode=r.get("errorCode")),
                      outcome="success" if r.get("ok") else "failed")
    return r


# ---------------------------------------------------------------- SAP metadata (registry, no RFC)
@router.get("/sap/{conn_id}/tables")
def search_tables(conn_id: str, query: str = "", searchIn: str = "both", module: str = "",
                  cataloguedOnly: bool = False, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                  p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.search_tables(conn_id, query=query, search_in=searchIn, module=module, catalogued_only=cataloguedOnly,
                           limit=limit, offset=offset)


@router.get("/sap/{conn_id}/tables/{table}")
def table_metadata(conn_id: str, table: str, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.table_metadata(conn_id, table)


@router.get("/registry/summary")
def registry_summary(p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.registry_summary()


@router.get("/tcodes")
def tcodes(q: str = "", system: Optional[str] = None, customOnly: bool = False, limit: int = 20, offset: int = 0,
           p: Portal = Depends(portal), _u=Depends(current_user)):
    """T-code search over the registry filled by sap_tcode_extractor.py (no SAP call)."""
    return p.tcodes.search(q=q, system=(system or "").upper() or None, custom_only=customOnly,
                           limit=limit, offset=offset)


@router.get("/tcodes/{tcode}")
def tcode_detail(tcode: str, system: Optional[str] = None, p: Portal = Depends(portal), _u=Depends(current_user)):
    hit = p.tcodes.lookup(tcode, (system or "").upper() or None)
    if not hit:
        raise ApiError(404, "TCODE_NOT_FOUND", f"T-code {tcode.upper()} is not in the T-code registry.")
    return hit


# ---------------------------------------------------------------- pipelines
@router.get("/pipelines")
def list_pipelines(clientId: Optional[str] = None, status: Optional[str] = None, module: Optional[str] = None,
                   q: Optional[str] = None, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.list_pipelines(clientId, status, module, q)


@router.post("/pipelines/validate")
def validate(body: ValidateRequest, p: Portal = Depends(portal), _u=Depends(require("create", "alter"))):
    return p.validate(body.pipeline.wire(), body.pipelineId)


@router.get("/pipelines/{pid}")
def get_pipeline(pid: str, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.get_pipeline(pid)


def _pl_detail(pl: Dict[str, Any]) -> Dict[str, Any]:
    return {"version": pl.get("version"), "status": pl.get("status"), "tcode": pl.get("tcode"),
            "system": (pl.get("source") or {}).get("systemType"), "tables": [t["sapTable"] for t in pl.get("tables", [])],
            "targetSchema": (pl.get("target") or {}).get("schema")}


@router.post("/pipelines", status_code=201)
def create_pipeline(body: PipelineInput, request: Request, activate: bool = False, p: Portal = Depends(portal),
                    user=Depends(require("create"))):
    pl = p.create_pipeline(body.wire(), activate)
    p.activity.record(request, user, "pipeline.created", entity_type="pipeline", entity_id=pl["id"],
                      entity_name=pl["name"], details=_pl_detail(pl))
    return pl


@router.put("/pipelines/{pid}")
def update_pipeline(pid: str, body: PipelineInput, request: Request, activate: bool = False,
                    p: Portal = Depends(portal), user=Depends(require("alter"))):
    pl = p.update_pipeline(pid, body.wire(), activate)
    p.activity.record(request, user, "pipeline.updated", entity_type="pipeline", entity_id=pl["id"],
                      entity_name=pl["name"], details=_pl_detail(pl))
    return pl


@router.post("/pipelines/{pid}/status")
def set_status(pid: str, body: StatusChange, request: Request, p: Portal = Depends(portal),
               user=Depends(require("alter"))):
    pl = p.set_status(pid, body.status)
    p.activity.record(request, user, f"pipeline.{ {'active': 'activated', 'disabled': 'disabled', 'draft': 'set_to_draft'}[body.status] }",
                      entity_type="pipeline", entity_id=pid, entity_name=pl["name"], details={"status": body.status})
    return pl


@router.delete("/pipelines/{pid}", status_code=204)
def delete_pipeline(pid: str, request: Request, p: Portal = Depends(portal), user=Depends(require("delete"))):
    pl = p.delete_pipeline(pid)
    p.activity.record(request, user, "pipeline.deleted", entity_type="pipeline", entity_id=pid, entity_name=pl["name"],
                      details=_pl_detail(pl))
    return Response(status_code=204)


# ---------------------------------------------------------------- executions & logs
@router.post("/pipelines/{pid}/executions")
def start_execution(pid: str, request: Request, body: Optional[StartExecution] = Body(default=None),
                    p: Portal = Depends(portal), user=Depends(require("execute"))):
    e = p.start_execution(pid, body.tables if body else None, body.loadMode if body else "auto")
    p.repo.update("executions", e["id"], {"startedBy": user["username"]})
    p.activity.record(request, user, "run.started", entity_type="pipeline", entity_id=pid,
                      entity_name=e["pipelineName"], details={"executionId": e["id"], "tables": e["params"]["tables"],
                                                              **({"loadMode": e["params"]["loadMode"]}
                                                                 if e["params"].get("loadMode") else {})})
    return dict(e, startedBy=user["username"])


# ---------------------------------------------------------------- scheduler & e-mail alerts
class SchedulePause(BaseModel):
    paused: bool


class SchedulerSettingsIn(BaseModel):
    enabled: bool = True
    maxConcurrent: int = 2
    catchUpMissed: bool = False


class NotificationsIn(BaseModel):
    enabled: bool = False
    recipients: List[str] = []
    smtpHost: str = ""
    smtpPort: int = 587
    security: str = "starttls"
    username: str = ""
    password: Optional[str] = None
    clearPassword: bool = False
    fromAddress: str = ""
    portalUrl: str = "http://localhost:5173"
    notifyMissed: bool = True
    notifyFailures: bool = True
    verifyTls: bool = True


@router.get("/pipelines/{pid}/schedule")
def get_pipeline_schedule(pid: str, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.scheduler.pipeline_view(p._pipeline(pid))


@router.put("/pipelines/{pid}/schedule/pause")
def pause_pipeline_schedule(pid: str, body: SchedulePause, request: Request, p: Portal = Depends(portal),
                            user=Depends(require("alter"))):
    v = p.set_schedule_paused(pid, body.paused)
    pl = p._pipeline(pid)
    p.activity.record(request, user, "pipeline.schedule_paused" if body.paused else "pipeline.schedule_resumed",
                      entity_type="pipeline", entity_id=pid, entity_name=pl["name"], details={"schedule": v["description"]})
    return v


@router.get("/scheduler")
def get_scheduler(p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.scheduler.overview()


@router.put("/scheduler/settings")
def put_scheduler_settings(body: SchedulerSettingsIn, request: Request, p: Portal = Depends(portal),
                           user=Depends(require("admin"))):
    s = p.scheduler.save_settings(body.model_dump())
    p.activity.record(request, user, "settings.scheduler_changed", entity_type="settings", entity_name="Scheduler",
                      details=s)
    return p.scheduler.overview()


@router.get("/admin/notifications")
def get_notifications(p: Portal = Depends(portal), _u=Depends(require("admin"))):
    return p.notifier.public()


@router.put("/admin/notifications")
def put_notifications(body: NotificationsIn, request: Request, p: Portal = Depends(portal),
                      user=Depends(require("admin"))):
    data = body.model_dump()
    pw = data.pop("password", None)
    out = p.notifier.save(data, pw)
    p.activity.record(request, user, "settings.notifications_changed", entity_type="settings",
                      entity_name="E-mail alerts", details={k: out[k] for k in ("enabled", "recipients", "smtpHost",
                                                                                 "smtpPort", "security")})
    return out


@router.post("/admin/notifications/test")
def test_notifications(request: Request, p: Portal = Depends(portal), user=Depends(require("admin"))):
    try:
        out = p.notifier.send_test(user["username"])
    except ApiError as exc:
        p.activity.record(request, user, "settings.notifications_tested", entity_type="settings",
                          entity_name="E-mail alerts", outcome="failed", details={"error": exc.message})
        raise
    p.activity.record(request, user, "settings.notifications_tested", entity_type="settings",
                      entity_name="E-mail alerts")
    return out


@router.get("/executions")
def list_executions(pipelineId: Optional[str] = None, clientId: Optional[str] = None, status: Optional[str] = None,
                    limit: int = Query(100, ge=1, le=1000), p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.list_executions(pipelineId, clientId, status, limit)


@router.get("/executions/{eid}")
def get_execution(eid: str, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.get_execution(eid)


@router.post("/executions/{eid}/cancel")
def cancel_execution(eid: str, request: Request, p: Portal = Depends(portal), user=Depends(require("execute"))):
    e = p.cancel_execution(eid)
    p.activity.record(request, user, "run.cancelled", entity_type="pipeline", entity_id=e["pipelineId"],
                      entity_name=e["pipelineName"], details={"executionId": eid})
    return e


@router.get("/logs")
def list_logs(executionId: Optional[str] = None, pipelineId: Optional[str] = None, level: Optional[str] = None,
              q: Optional[str] = None, limit: int = Query(500, ge=1, le=5000), p: Portal = Depends(portal),
              _u=Depends(current_user)):
    lvl = level.upper() if level and level.upper() in ("DEBUG", "INFO", "WARNING", "ERROR") else None
    return p.list_logs(executionId, pipelineId, lvl, q, limit)


# ---------------------------------------------------------------- SQL templates & transformation steps
def _tpl_detail(t: Dict[str, Any]) -> Dict[str, Any]:
    return {"version": t.get("version"), "module": t.get("module"), "tables": [x["name"] for x in t.get("tables", [])]}


def _step_detail(s: Dict[str, Any]) -> Dict[str, Any]:
    return {"version": s.get("version"), "kind": s.get("kind"), "templateId": s.get("templateId"),
            "output": f"{s['output']['schema']}.{s['output']['table']}", "mode": s["output"]["mode"],
            "active": s.get("active")}


@router.get("/sql-templates")
def list_templates(owner: Optional[str] = None, clientId: Optional[str] = None, p: Portal = Depends(portal),
                   user=Depends(current_user)):
    """Predefined templates for everyone; custom ones for their owner, users an admin shared them with, and admins
    (who can filter by owner and client)."""
    if not p.transforms.is_admin(user):
        owner = None
    return p.transforms.list_templates(user, owner=owner, client_id=clientId)


@router.get("/sql-templates/{tid}")
def get_template(tid: str, p: Portal = Depends(portal), user=Depends(current_user)):
    return p.transforms.get_template(tid, user)


@router.post("/sql-templates", status_code=201)
def create_template(body: TemplateInput, request: Request, p: Portal = Depends(portal),
                    user=Depends(require("create"))):
    t = p.transforms.create_template(body.wire(), user)
    p.activity.record(request, user, "template.created", entity_type="sqlTemplate", entity_id=t["id"],
                      entity_name=t["name"], details=dict(_tpl_detail(t), baseTemplateId=t.get("baseTemplateId"),
                                                          clientId=t.get("clientId")))
    return t


@router.put("/sql-templates/{tid}")
def update_template(tid: str, body: TemplateInput, request: Request, p: Portal = Depends(portal),
                    user=Depends(current_user)):
    t = p.transforms.update_template(tid, body.wire(), user)
    p.activity.record(request, user, "template.updated", entity_type="sqlTemplate", entity_id=tid,
                      entity_name=t["name"], details=dict(_tpl_detail(t), owner=t.get("ownerName")))
    return t


@router.delete("/sql-templates/{tid}", status_code=204)
def delete_template(tid: str, request: Request, p: Portal = Depends(portal), user=Depends(current_user)):
    t = p.transforms.delete_template(tid, user)
    p.activity.record(request, user, "template.deleted", entity_type="sqlTemplate", entity_id=tid,
                      entity_name=t["name"], details=dict(_tpl_detail(t), owner=t.get("ownerName")))
    return Response(status_code=204)


@router.put("/sql-templates/{tid}/sharing")
def share_template(tid: str, body: ShareInput, request: Request, p: Portal = Depends(portal),
                   user=Depends(require("admin"))):
    t = p.transforms.share_template(tid, body.userIds, body.everyone, user)
    names = {u["id"]: u["username"] for u in p.repo.list("users")}
    p.activity.record(request, user, "template.shared", entity_type="sqlTemplate", entity_id=tid,
                      entity_name=t["name"], details={"owner": t.get("ownerName"), "everyone": t["sharedWithAll"],
                                                      "users": [names.get(i, i) for i in t["sharedWith"]]})
    return t


@router.post("/sql-templates/convert")
def convert_sql(body: ConvertInput, _u=Depends(require("create", "alter"))):
    """Replace hardcoded staging table names (sap_stg_hana."stg_sap_MM_mara") with {{MARA}} placeholders."""
    sql, tables, skipped = sqltext.convert_staging_refs(body.sql)
    return {"sql": sql, "tables": tables, "skipped": skipped}


@router.get("/pipelines/{pid}/transformations")
def list_steps(pid: str, check: bool = False, p: Portal = Depends(portal), _u=Depends(current_user)):
    p.get_pipeline(pid)
    return p.transforms.list_steps(pid, with_check=check)


@router.get("/pipelines/{pid}/staging")
def staging_browser(pid: str, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.staging_browser(pid)


@router.post("/pipelines/{pid}/transformations", status_code=201)
def create_step(pid: str, body: StepInput, request: Request, p: Portal = Depends(portal),
                user=Depends(require("create"))):
    s = p.transforms.create_step(pid, body.wire(), user)
    p.activity.record(request, user, "transformation.created", entity_type="transformation", entity_id=s["id"],
                      entity_name=s["name"], details=dict(_step_detail(s), pipelineId=pid))
    return s


@router.put("/pipelines/{pid}/transformations/order")
def reorder_steps(pid: str, body: ReorderInput, request: Request, p: Portal = Depends(portal),
                  user=Depends(require("alter"))):
    rows = p.transforms.reorder(pid, body.ids)
    p.activity.record(request, user, "transformation.reordered", entity_type="pipeline", entity_id=pid,
                      entity_name=p.get_pipeline(pid)["name"], details={"order": [r["name"] for r in rows]})
    return rows


@router.post("/pipelines/{pid}/transformations/run")
def run_steps(pid: str, request: Request, p: Portal = Depends(portal), user=Depends(require("execute"))):
    e = p.run_transformations(pid)
    p.repo.update("executions", e["id"], {"startedBy": user["username"]})
    p.activity.record(request, user, "run.started", entity_type="pipeline", entity_id=pid,
                      entity_name=e["pipelineName"], details={"executionId": e["id"], "transformationsOnly": True})
    return dict(e, startedBy=user["username"])


@router.get("/transformations/{sid}")
def get_step(sid: str, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.transforms.get_step(sid)


@router.put("/transformations/{sid}")
def update_step(sid: str, body: StepInput, request: Request, p: Portal = Depends(portal),
                user=Depends(require("alter"))):
    s = p.transforms.update_step(sid, body.wire(), user)
    p.activity.record(request, user, "transformation.updated", entity_type="transformation", entity_id=sid,
                      entity_name=s["name"], details=dict(_step_detail(s), pipelineId=s["pipelineId"]))
    return s


@router.post("/transformations/{sid}/active")
def set_step_active(sid: str, body: ActiveInput, request: Request, p: Portal = Depends(portal),
                    user=Depends(require("alter"))):
    s = p.transforms.set_active(sid, body.active, user)
    p.activity.record(request, user, "transformation.enabled" if body.active else "transformation.disabled",
                      entity_type="transformation", entity_id=sid, entity_name=s["name"],
                      details={"pipelineId": s["pipelineId"]})
    return s


@router.delete("/transformations/{sid}", status_code=204)
def delete_step(sid: str, request: Request, p: Portal = Depends(portal), user=Depends(require("delete"))):
    s = p.transforms.delete_step(sid)
    p.activity.record(request, user, "transformation.deleted", entity_type="transformation", entity_id=sid,
                      entity_name=s["name"], details=dict(_step_detail(s), pipelineId=s["pipelineId"]))
    return Response(status_code=204)


@router.post("/transformations/check")
def check_sql(body: SqlCheckInput, p: Portal = Depends(portal), _u=Depends(require("create", "alter"))):
    return p.transforms.check(body.pipelineId, body.sql, body.params, [d.model_dump() for d in body.paramDefs])


@router.post("/transformations/preview")
def preview_sql(body: SqlCheckInput, p: Portal = Depends(portal), _u=Depends(require("create", "alter"))):
    return p.transforms.preview(body.pipelineId, body.sql, body.params, body.limit)


# ---------------------------------------------------------------- SAP Query Tool
@router.get("/query-tool/connections")
def query_tool_connections(p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.query_tool.connections()


@router.post("/query-tool/run")
def query_tool_run(body: QueryToolInput, request: Request, p: Portal = Depends(portal),
                   user: Dict[str, Any] = Depends(current_user)):
    # Check reads no SAP data; Preview reads live SAP, so it needs the execute permission and is logged.
    perms = ("execute",) if body.mode == "preview" else ("create", "alter", "execute")
    if not can(user, *perms):
        p.activity.record(request, user, "permission.denied", outcome="denied",
                          details={"method": request.method, "path": request.url.path, "needs": list(perms)})
        raise ApiError(403, "FORBIDDEN", f"You need the {' or '.join(perms)} permission to "
                       f"{'preview a query on SAP data' if body.mode == 'preview' else 'check a query'}.",
                       "Ask an administrator to grant it in Admin → Users.")
    r = p.query_tool.run(body.model_dump(), user["username"])
    if body.mode == "preview":
        c = r.get("connection") or {}
        err = r.get("error") or {}
        p.activity.record(request, user, "querytool.preview", entity_type="sapConnection",
                          entity_id=c.get("sapConnectionId"), entity_name=c.get("sapName"),
                          details={"system": r.get("system"), "pgConnection": c.get("pgName"),
                                   "tables": {t["sapTable"]: t.get("rowsRead") for t in r.get("tables") or []},
                                   "rfcCalls": r.get("rfcCalls"), "sampleRows": body.sampleRows,
                                   "companyCodes": body.companyCodes, "plants": body.plants,
                                   "resultRows": (r.get("result") or {}).get("rowCount"),
                                   "error": err.get("code"), "seconds": r.get("seconds")},
                          outcome="failed" if err else "success")
    return r


# ---------------------------------------------------------------- SAP T-code Analyser
# Analyse = RFC reads of SAP repository tables (read only) + t-code registry upsert: needs execute and is logged.
# The registry list / detail read PostgreSQL only. The saved ABAP source is customer code: execute permission.
@router.get("/tcode-analyser/connections")
def tcode_analyser_connections(p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.tcode_analyser.connections()


@router.post("/tcode-analyser/jobs")
def tcode_analyser_start(body: TcodeAnalyseInput, request: Request, p: Portal = Depends(portal),
                         user: Dict[str, Any] = Depends(require("execute"))):
    job = p.tcode_analyser.start(body.model_dump(), user["username"])
    p.activity.record(request, user, "tcode.analyse", entity_type="sapConnection", entity_id=job["sapConnectionId"],
                      entity_name=job.get("sapName"),
                      details={"tcode": job["tcode"], "stagingSchema": job["stagingSchema"],
                               "pgConnection": job.get("pgName"), "includeRoles": job["includeRoles"],
                               "scanIncludes": job["scanIncludes"], "jobId": job["id"]})
    return job


@router.get("/tcode-analyser/jobs")
def tcode_analyser_jobs(sapConnectionId: Optional[str] = None, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.tcode_analyser.jobs(sapConnectionId)


@router.get("/tcode-analyser/jobs/{job_id}")
def tcode_analyser_job(job_id: str, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.tcode_analyser.job(job_id)


@router.post("/tcode-analyser/jobs/{job_id}/cancel")
def tcode_analyser_cancel(job_id: str, request: Request, p: Portal = Depends(portal),
                          user: Dict[str, Any] = Depends(require("execute"))):
    job = p.tcode_analyser.cancel(job_id)
    p.activity.record(request, user, "tcode.analyse.cancel", entity_type="sapConnection",
                      entity_id=job["sapConnectionId"], entity_name=job.get("sapName"),
                      details={"tcode": job["tcode"], "jobId": job_id})
    return job


@router.get("/tcode-analyser/registry")
def tcode_analyser_registry(sapConnectionId: str, stagingSchema: Optional[str] = None,
                            pgConnectionId: Optional[str] = None, q: str = "", p: Portal = Depends(portal),
                            _u=Depends(current_user)):
    return p.tcode_analyser.registry(sapConnectionId, stagingSchema, pgConnectionId, q)


@router.get("/tcode-analyser/registry/{tcode}")
def tcode_analyser_detail(tcode: str, sapConnectionId: str, stagingSchema: Optional[str] = None,
                          pgConnectionId: Optional[str] = None, p: Portal = Depends(portal), _u=Depends(current_user)):
    return p.tcode_analyser.detail(sapConnectionId, tcode, stagingSchema, pgConnectionId)


@router.get("/tcode-analyser/source/{tcode}/{name}")
def tcode_analyser_source(tcode: str, name: str, sapConnectionId: str, stagingSchema: Optional[str] = None,
                          p: Portal = Depends(portal), _u=Depends(require("execute"))):
    return p.tcode_analyser.source(sapConnectionId, tcode, name, stagingSchema)
