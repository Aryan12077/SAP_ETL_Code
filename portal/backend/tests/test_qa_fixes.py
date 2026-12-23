"""Regression tests for the defects found in the live QA pass of 14 Dec 2026 (D2, D4, D6, D11, D17, D19, D28)."""
from portal_api.services.sqltext import render

from conftest import setup_admin

B = "/api/v1"


def test_quoted_placeholder_is_not_quoted_twice():
    """D19: '{{day}}' written with quotes rendered as ''20261201'' (syntax error at run time)."""
    sql = "SELECT * FROM {{VBAK}} k WHERE k.audat = '{{day}}' AND k.erdat = {{day}} AND k.x = '{{ name }}' AND k.n = '{{n}}'"
    out = render(sql, {"VBAK": ("s", "t")}, {"day": "20261201", "name": "O'Brien", "n": 5})
    assert out == ("SELECT * FROM \"s\".\"t\" k WHERE k.audat = '20261201' AND k.erdat = '20261201' "
                   "AND k.x = 'O''Brien' AND k.n = '5'")


def test_env_connection_change_clears_the_old_test_result(make_client, monkeypatch):
    """D4: a .env change at start kept the green test of the old host."""
    client, portal, _ = make_client()
    with client as api:
        setup_admin(api)
        ecc = next(c for c in api.get(f"{B}/connections/sap").json() if c["systemType"] == "ECC")
        assert api.post(f"{B}/connections/sap/{ecc['id']}/test").json()["ok"]
        assert next(c for c in api.get(f"{B}/connections/sap").json() if c["id"] == ecc["id"]).get("lastTest")
    monkeypatch.setenv("SAP_ASHOST", "10.0.0.51")
    with client as api:      # next start: .env re-read
        got = next(c for c in api.get(f"{B}/connections/sap").json() if c["id"] == ecc["id"])
        assert got["params"]["ashost"] == "10.0.0.51"
        assert not got.get("lastTest"), "test result of the old host must not be shown"
        assert got["updatedAt"] >= ecc["updatedAt"]
    with client as api:      # unchanged .env: a new test result stays
        api.post(f"{B}/connections/sap/{ecc['id']}/test")
    with client as api:
        got = next(c for c in api.get(f"{B}/connections/sap").json() if c["id"] == ecc["id"])
        assert got.get("lastTest")


def test_sap_router_string_is_validated(api):
    """D6: "garbage router" was saved and only failed at test time."""
    cl = api.get(f"{B}/clients").json()[0]["id"]
    body = {"clientId": cl, "name": "QA", "systemType": "ECC", "connectorType": "RFC_ASHOST",
            "params": {"ashost": "qa", "sysnr": "00", "client": "200", "saprouter": "garbage router"},
            "user": "U", "password": "secret1"}
    r = api.post(f"{B}/connections/sap", json=body)
    assert r.status_code == 422 and "router" in r.json()["error"]["message"].lower()
    body["params"]["saprouter"] = "/H/41.220.6.152/S/3299/H/"
    assert api.post(f"{B}/connections/sap", json=body).status_code == 201


def test_client_delete_only_when_unused(api):
    """D2: clients could not be deleted at all."""
    used = api.get(f"{B}/clients").json()[0]
    r = api.delete(f"{B}/clients/{used['id']}")
    assert r.status_code == 409 and "connection" in r.json()["error"]["message"]
    new = api.post(f"{B}/clients", json={"name": "QA temp", "code": "QA_TEMP"}).json()
    assert api.delete(f"{B}/clients/{new['id']}").status_code == 204
    assert all(c["id"] != new["id"] for c in api.get(f"{B}/clients").json())
    acts = api.get(f"{B}/admin/activity", params={"action": "client."}).json()
    assert any(a["action"] == "client.deleted" for a in acts["items"])


def test_invalid_user_email_is_refused(api):
    """D28: "not-an-email" was stored."""
    body = {"username": "qa_user", "displayName": "QA", "email": "not-an-email", "role": "user",
            "password": "Qapass2026", "mustChangePassword": True}
    r = api.post(f"{B}/admin/users", json=body)
    assert r.status_code == 422 and "e-mail" in r.json()["error"]["message"]
    assert api.post(f"{B}/admin/users", json={**body, "email": "qa@example.com"}).status_code in (200, 201)


def test_logs_of_the_same_second_are_newest_first(make_client):
    """D17: entries written in the same second came back in written order."""
    client, portal, _ = make_client()
    with client as api:
        setup_admin(api)
        ts = "2026-12-14T10:00:00Z"
        portal.repo.insert("executions", {"id": "ex_x", "pipelineId": "p", "status": "succeeded", "startedAt": ts})
        portal.repo.insert_many("logs", [
            {"id": f"lg_{i}", "ts": ts, "level": "INFO", "executionId": "ex_x", "pipelineId": "p", "pipelineName": "p",
             "message": f"step {i}"} for i in range(1, 4)])
        msgs = [l["message"] for l in portal.list_logs(execution_id="ex_x")]
        assert msgs == ["step 3", "step 2", "step 1"]
