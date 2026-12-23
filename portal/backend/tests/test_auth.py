"""Sign-in, roles/permissions, admin panel and the activity log."""
import json

from conftest import ADMIN, setup_admin
from test_api import _small_pipeline

B = "/api/v1"
XFF = {"X-Forwarded-For": "10.20.30.40"}


def _login(c, username, password):
    return c.post(f"{B}/auth/login", json={"username": username, "password": password}, headers=XFF)


def _user(api, username, role, password="Passw0rd1", must_change=False, **perms):
    body = {"username": username, "displayName": username.title(), "role": role, "password": password,
            "mustChangePassword": must_change}
    if perms:
        body["permissions"] = perms
    r = api.post(f"{B}/admin/users", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _activity(api, **q):
    return api.get(f"{B}/admin/activity", params=q).json()


def test_first_start_needs_an_admin_and_everything_needs_a_session(make_client):
    client, _, _ = make_client()
    with client as c:
        assert c.get(f"{B}/health").status_code == 200
        assert c.get(f"{B}/auth/status").json() == {"setupRequired": True}
        r = c.get(f"{B}/clients")
        assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHENTICATED"
        assert c.post(f"{B}/auth/setup", json={"username": "admin", "password": "short"}).status_code == 422
        u = setup_admin(c)
        assert u["role"] == "admin" and all(u["permissions"].values())
        assert c.get(f"{B}/auth/status").json() == {"setupRequired": False}
        assert c.post(f"{B}/auth/setup", json=ADMIN).status_code == 409
        assert c.get(f"{B}/clients").status_code == 200
        c.post(f"{B}/auth/logout")
        assert c.get(f"{B}/clients").status_code == 401


def test_login_failures_are_logged_and_locked_out(api):
    api.post(f"{B}/auth/logout")
    for _ in range(5):
        assert _login(api, "admin", "wrong-pass1").status_code == 401
    r = _login(api, "admin", ADMIN["password"])
    assert r.status_code == 429 and r.json()["error"]["code"] == "LOCKED_OUT"
    api.app.state.portal.auth._failures.clear()
    assert _login(api, "admin", ADMIN["password"]).status_code == 200
    failed = _activity(api, action="auth.login_failed")["items"]
    assert len(failed) == 6 and failed[0]["username"] == "admin" and failed[0]["ip"] == "10.20.30.40"
    assert failed[0]["outcome"] == "failed" and failed[0]["details"]["reason"] == "LOCKED_OUT"
    assert [f["details"]["reason"] for f in failed[1:]] == ["BAD_CREDENTIALS"] * 5


def test_normal_user_can_only_read(api):
    pl = api.post(f"{B}/pipelines", params={"activate": "true"}, json=_small_pipeline(api)).json()
    _user(api, "viewer", "user", must_change=True)
    api.post(f"{B}/auth/logout")
    assert _login(api, "viewer", "Passw0rd1").status_code == 200
    r = api.get(f"{B}/pipelines")
    assert r.status_code == 403 and r.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"
    assert api.post(f"{B}/auth/password", json={"currentPassword": "Passw0rd1", "newPassword": "Viewer2026x"}).status_code == 204
    me = api.get(f"{B}/auth/me").json()["user"]
    assert me["role"] == "user" and not any(me["permissions"].values())
    # select works everywhere
    for path in ("/pipelines", f"/pipelines/{pl['id']}", "/connections/sap", "/connections/postgres", "/executions",
                 "/logs", "/clients", "/dashboard/summary", "/tcodes", "/registry/summary"):
        assert api.get(B + path).status_code == 200, path
    # but nothing that changes anything
    denied = [
        api.delete(f"{B}/pipelines/{pl['id']}"),
        api.post(f"{B}/pipelines/{pl['id']}/status", json={"status": "disabled"}),
        api.post(f"{B}/pipelines/{pl['id']}/executions", json={}),
        api.post(f"{B}/pipelines", json={"name": "x"}),
        api.delete(f"{B}/connections/sap/{pl['source']['connectionId']}"),
        api.post(f"{B}/connections/sap/{pl['source']['connectionId']}/test"),
        api.post(f"{B}/clients", json={"name": "New", "code": "NEW"}),
        api.get(f"{B}/admin/users"),
        api.get(f"{B}/admin/activity"),
    ]
    assert [r.status_code for r in denied] == [403] * len(denied), [r.text for r in denied if r.status_code != 403]
    assert api.get(f"{B}/pipelines/{pl['id']}").status_code == 200          # pipeline still there
    api.post(f"{B}/auth/logout")
    _login(api, "admin", ADMIN["password"])
    denials = _activity(api, action="permission.denied", outcome="denied")["items"]
    assert len(denials) == 9 and {d["username"] for d in denials} == {"viewer"}
    assert any(d["details"]["path"].endswith(f"/pipelines/{pl['id']}") and d["details"]["method"] == "DELETE" for d in denials)


def test_superuser_can_create_alter_delete_but_not_administer(api):
    _user(api, "builder", "superuser")
    api.post(f"{B}/auth/logout")
    _login(api, "builder", "Passw0rd1")
    me = api.get(f"{B}/auth/me").json()["user"]
    assert me["permissions"] == {"create": True, "alter": True, "delete": True, "execute": True}
    cl = api.get(f"{B}/clients").json()[0]["id"]
    body = {"clientId": cl, "name": "QA ECC", "systemType": "ECC", "connectorType": "RFC_ASHOST",
            "params": {"ashost": "qa-sap", "sysnr": "00", "client": "200"}, "user": "RFC_QA", "password": "S3cret!x"}
    c = api.post(f"{B}/connections/sap", json=body)
    assert c.status_code == 201
    assert api.put(f"{B}/connections/sap/{c.json()['id']}", json=dict(body, name="QA ECC 2", password=None)).status_code == 200
    assert api.delete(f"{B}/connections/sap/{c.json()['id']}").status_code == 204
    pl = api.post(f"{B}/pipelines", params={"activate": "true"}, json=_small_pipeline(api)).json()
    assert api.delete(f"{B}/pipelines/{pl['id']}").status_code == 204
    assert api.get(f"{B}/pipelines/{pl['id']}").status_code == 404
    assert api.get(f"{B}/admin/users").status_code == 403
    assert api.post(f"{B}/clients", json={"name": "Other", "code": "OTHER"}).status_code == 403
    api.post(f"{B}/auth/logout")
    _login(api, "admin", ADMIN["password"])
    acts = _activity(api, userId=me["id"])["items"]
    names = [a["action"] for a in acts]
    for expected in ("connection.created", "connection.updated", "connection.deleted", "pipeline.created",
                     "pipeline.deleted", "auth.login"):
        assert expected in names, expected
    created = next(a for a in acts if a["action"] == "connection.created")
    assert created["displayName"] == "Builder" and created["ip"] == "testclient" and created["entityName"] == "QA ECC"
    assert created["details"]["host"] == "qa-sap" and created["details"]["user"] == "RFC_QA"
    upd = next(a for a in acts if a["action"] == "connection.updated")
    assert "name" in upd["details"]["changed"] and upd["details"]["passwordChanged"] is False
    assert "S3cret" not in json.dumps(acts)


def test_custom_permissions_per_user(api):
    u = _user(api, "runner", "user", execute=True)
    assert u["permissions"] == {"create": False, "alter": False, "delete": False, "execute": True}
    pl = api.post(f"{B}/pipelines", params={"activate": "true"}, json=_small_pipeline(api)).json()
    api.post(f"{B}/auth/logout")
    _login(api, "runner", "Passw0rd1")
    assert api.post(f"{B}/pipelines/{pl['id']}/executions", json={}).status_code == 200
    assert api.delete(f"{B}/pipelines/{pl['id']}").status_code == 403


def test_admin_panel_user_management_rules(api):
    me = api.get(f"{B}/auth/me").json()["user"]
    r = api.put(f"{B}/admin/users/{me['id']}", json={"role": "user", "active": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SELF_LOCKOUT"
    assert api.delete(f"{B}/admin/users/{me['id']}").status_code == 409
    v = _user(api, "temp", "user")
    r = api.put(f"{B}/admin/users/{v['id']}", json={"role": "superuser", "active": True,
                                                     "permissions": {"create": True, "alter": True, "delete": False, "execute": False}})
    assert r.json()["permissions"] == {"create": True, "alter": True, "delete": False, "execute": False}
    # deactivating a user ends their sessions
    other = api.__class__(api.app, base_url="http://testserver")
    with other:
        assert _login(other, "temp", "Passw0rd1").status_code == 200
        api.put(f"{B}/admin/users/{v['id']}", json={"role": "superuser", "active": False})
        assert other.get(f"{B}/pipelines").status_code == 401
        assert _login(other, "temp", "Passw0rd1").json()["error"]["code"] == "USER_INACTIVE"
    reset = api.post(f"{B}/admin/users/{v['id']}/password", json={"password": "NewPass123", "mustChangePassword": True})
    assert reset.status_code == 200 and reset.json()["mustChangePassword"] is True
    assert api.delete(f"{B}/admin/users/{v['id']}").status_code == 204
    acts = [a["action"] for a in _activity(api, action="user.")["items"]]
    assert acts == ["user.deleted", "user.password_reset", "user.updated", "user.updated", "user.created"]
    upd = _activity(api, action="user.updated")["items"][-1]
    assert upd["details"]["changes"]["role"] == {"from": "user", "to": "superuser"}
    assert "NewPass123" not in json.dumps(_activity(api, limit=500))
    users = [u["username"] for u in api.get(f"{B}/admin/users").json()]
    assert users == ["admin"] and "passwordHash" not in json.dumps(api.get(f"{B}/admin/users").json())


def test_activity_log_paging_and_filters(api):
    for i in range(7):
        api.post(f"{B}/clients", json={"name": f"Client {i}", "code": f"C{i}"})
    page1 = _activity(api, action="client.created", limit=3)
    page3 = _activity(api, action="client.created", limit=3, offset=6)
    assert page1["total"] == 7 and len(page1["items"]) == 3 and len(page3["items"]) == 1
    assert page1["items"][0]["entityName"] == "Client 6" and page3["items"][0]["entityName"] == "Client 0"
    assert _activity(api, q="client 3")["total"] == 1
    assert _activity(api, entityType="client")["total"] == 7
