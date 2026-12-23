import json
from pathlib import Path

from conftest import setup_admin

B = "/api/v1"


def test_seed_from_env_creates_client_and_connections(api):
    clients = api.get(f"{B}/clients").json()
    assert [c["code"] for c in clients] == ["PICFARE"]
    sap = api.get(f"{B}/connections/sap").json()
    assert {c["systemType"] for c in sap} == {"ECC", "HANA"}
    ecc = next(c for c in sap if c["systemType"] == "ECC")
    assert ecc["params"]["ashost"] == "10.0.0.5" and ecc["params"]["saprouter"].startswith("/H/")
    assert ecc["hasPassword"] is True
    # never leak secrets or internal refs
    raw = json.dumps(sap) + json.dumps(api.get(f"{B}/connections/postgres").json())
    for word in ("ecc-secret", "s4-secret", "pg-secret", "secretRef", "envProfile", "passwd", "password"):
        assert word not in raw


def test_seed_runs_once(make_client):
    client, p, _ = make_client()
    with client:
        setup_admin(client)
    with client:  # second start: no duplicate client
        assert len(client.get(f"{B}/clients").json()) == 1


def test_capabilities_and_dashboard(api):
    caps = api.get(f"{B}/capabilities").json()
    assert caps["sapConnectors"][0]["value"] == "RFC_ASHOST" and caps["sapConnectors"][0]["status"] == "supported"
    d = api.get(f"{B}/dashboard/summary").json()
    assert d["clients"] == 1 and d["sapConnections"] == 2 and d["pgConnections"] == 1


def test_saved_sap_connection_test_uses_env_secret(api):
    ecc = next(c for c in api.get(f"{B}/connections/sap").json() if c["systemType"] == "ECC")
    r = api.post(f"{B}/connections/sap/{ecc['id']}/test").json()
    assert r["ok"] is True and r["simulated"] is True
    assert r["details"]["Read function"] == "BBP_RFC_READ_TABLE"
    assert "S/4HANA" in r["details"]["System check"]  # fake DDIC has ACDOCA -> mismatch flagged for ECC
    again = next(c for c in api.get(f"{B}/connections/sap").json() if c["id"] == ecc["id"])
    assert again["lastTest"]["ok"] is True


def test_sap_param_test_errors(api):
    cl = api.get(f"{B}/clients").json()[0]["id"]
    body = {"clientId": cl, "name": "x", "systemType": "ECC", "connectorType": "RFC_ASHOST",
            "params": {"ashost": "sap-unreachable", "sysnr": "00", "client": "100"}, "user": "U", "password": "p"}
    r = api.post(f"{B}/connections/sap/test", json=body).json()
    assert r["ok"] is False and r["errorCode"] == "COMMUNICATION_FAILURE" and "3299" in r["hint"]
    body["params"]["ashost"] = "sap1"
    body["password"] = "wrong"
    assert api.post(f"{B}/connections/sap/test", json=body).json()["errorCode"] == "LOGON_FAILURE"
    body["connectorType"] = "RFC_MSHOST"
    assert api.post(f"{B}/connections/sap/test", json=body).json()["errorCode"] == "NOT_SUPPORTED"
    body.update(connectorType="RFC_ASHOST", password=None)
    assert api.post(f"{B}/connections/sap/test", json=body).json()["errorCode"] == "INVALID_PARAMS"


def test_create_update_delete_sap_connection_keeps_password_in_keyring(make_client):
    client, portal, kr = make_client()
    with client as api:
        setup_admin(api)
        cl = api.get(f"{B}/clients").json()[0]["id"]
        body = {"clientId": cl, "name": "QA ECC", "systemType": "ECC", "connectorType": "RFC_ASHOST",
                "params": {"ashost": "qa", "sysnr": "00", "client": "200"}, "user": "U", "password": "topsecret"}
        assert api.post(f"{B}/connections/sap", json={**body, "password": None}).status_code == 422
        c = api.post(f"{B}/connections/sap", json=body).json()
        assert c["hasPassword"] and "topsecret" not in json.dumps(c)
        assert kr.data[("test", c["id"])] == "topsecret"
        store = json.dumps(portal.repo.list("sapConnections"))
        assert "topsecret" not in store and f"keyring:{c['id']}" in store
        # update without password keeps the secret
        u = api.put(f"{B}/connections/sap/{c['id']}", json={**body, "name": "QA ECC 2", "password": None}).json()
        assert u["name"] == "QA ECC 2" and u["hasPassword"]
        assert api.delete(f"{B}/connections/sap/{c['id']}").status_code == 204
        assert ("test", c["id"]) not in kr.data


def test_pg_tests(api):
    pg = api.get(f"{B}/connections/postgres").json()[0]
    r = api.post(f"{B}/connections/postgres/{pg['id']}/test", json={"schema": "sap_stg_hana"}).json()
    assert r["ok"] and "sap_stg_hana" in r["message"]
    r = api.post(f"{B}/connections/postgres/{pg['id']}/test", json={"schema": "new_schema"}).json()
    assert r["ok"] and "does not exist yet" in r["message"]
    body = {"clientId": None, "name": "t", "host": "db-unreachable", "port": 5432, "database": "d",
            "defaultSchema": "public", "user": "u", "sslMode": "prefer", "password": "x"}
    r = api.post(f"{B}/connections/postgres/test", json=body).json()
    assert r["errorCode"] == "COMMUNICATION_FAILURE" and r["hint"]


def test_table_search_and_metadata_come_from_the_registry(api):
    hana = next(c for c in api.get(f"{B}/connections/sap").json() if c["systemType"] == "HANA")
    r = api.get(f"{B}/sap/{hana['id']}/tables", params={"query": "AU", "searchIn": "name"}).json()
    assert r["source"] == "registry" and r["registry"] == "sap_stg_hana.sap_hana_metadata"
    assert [i["name"] for i in r["items"]] == ["AUFK"]
    assert r["items"][0]["catalogued"] is True and r["items"][0]["module"] is not None
    r = api.get(f"{B}/sap/{hana['id']}/tables", params={"query": "journal", "searchIn": "description"}).json()
    assert [i["name"] for i in r["items"]] == ["ACDOCA"]
    r = api.get(f"{B}/sap/{hana['id']}/tables", params={"limit": 2, "offset": 2}).json()
    assert r["total"] == 5 and len(r["items"]) == 2                       # paged
    m = api.get(f"{B}/sap/{hana['id']}/tables/aufk").json()
    assert m["name"] == "AUFK" and m["metadataSource"] == "registry" and m["tableClass"] == "TRANSP"
    aufnr = next(c for c in m["columns"] if c["name"] == "AUFNR")
    assert aufnr == {"name": "AUFNR", "position": 2, "description": "Order Number", "dataType": "CHAR",
                     "length": 12, "decimals": 0, "isKey": True, "domain": "AUFNR"}
    nf = api.get(f"{B}/sap/{hana['id']}/tables/ZZNOPE")
    assert nf.status_code == 404 and nf.json()["error"]["code"] == "TABLE_NOT_IN_REGISTRY"
    assert "HANA_metadata_extraction.py" in nf.json()["error"]["hint"]
    assert api.get(f"{B}/sap/nope/tables/AUFK").status_code == 404
    summary = api.get(f"{B}/registry/summary").json()
    assert {s["system"] for s in summary} == {"ECC", "HANA"} and all(s["available"] for s in summary)


def test_no_sap_call_while_designing(api, monkeypatch):
    """Searching, previewing and validating must never open an RFC connection."""
    portal = api.app.state.portal
    calls = []
    monkeypatch.setattr(portal.sap._gw, "open", lambda params: calls.append(params) or (_ for _ in ()).throw(AssertionError("RFC")))
    hana = next(c for c in api.get(f"{B}/connections/sap").json() if c["systemType"] == "HANA")
    api.get(f"{B}/sap/{hana['id']}/tables", params={"query": "A"})
    api.get(f"{B}/sap/{hana['id']}/tables/AFKO")
    body = _small_pipeline_no_test(api)
    assert api.post(f"{B}/pipelines/validate", json={"pipeline": body}).json()["valid"]
    assert api.post(f"{B}/pipelines", params={"activate": "true"}, json=body).status_code == 201
    assert calls == []


def test_tcode_is_optional_and_suggested(api):
    body = _small_pipeline(api)
    body["tcode"] = ""
    v = api.post(f"{B}/pipelines/validate", json={"pipeline": body}).json()
    assert not [i for i in v["issues"] if i.get("field") == "tcode"]
    page = api.get(f"{B}/tcodes", params={"q": "IW3"}).json()
    assert page["source"] == "registry" and [i["tcode"] for i in page["items"]][:2] == ["IW38", "IW39"]
    coois = api.get(f"{B}/tcodes", params={"q": "coois"}).json()["items"][0]
    assert coois["tcode"] == "COOIS" and coois["systems"] == ["ECC", "HANA"]
    assert coois["catalogue"]["module"] == "Production & Maintenance"      # known from the PICFARE catalogue
    assert api.get(f"{B}/tcodes", params={"q": "RIAUFK20"}).json()["total"] == 2   # search by program
    assert [i["tcode"] for i in api.get(f"{B}/tcodes", params={"customOnly": "true", "system": "HANA"}).json()["items"]] == ["ZPP_PROD"]
    assert api.get(f"{B}/tcodes/xk03", params={"system": "ECC"}).json()["program"] == "SAPMF02K"
    assert api.get(f"{B}/tcodes/xk03", params={"system": "HANA"}).status_code == 404
    # a T-code that the source system does not know is a warning, never an error
    body["tcode"] = "ZNOPE"
    v = api.post(f"{B}/pipelines/validate", json={"pipeline": body}).json()
    assert [i["level"] for i in v["issues"] if i.get("field") == "tcode"] == ["warning"] and v["valid"]
    summ = {r["system"]: r for r in api.get(f"{B}/registry/summary").json()}
    assert summ["HANA"]["tcodeRegistry"] == "sap_stg_hana.sap_hana_tcode_metadata" and summ["HANA"]["tcodes"] > 10
    caps = api.get(f"{B}/capabilities").json()
    assert caps["stagingSchemas"] == {"ECC": "sap_stg_ecc", "HANA": "sap_stg_hana"}


def _small_pipeline(api):
    hana = next(c for c in api.get(f"{B}/connections/sap").json() if c["systemType"] == "HANA")
    api.post(f"{B}/connections/sap/{hana['id']}/test")
    return _small_pipeline_no_test(api)


def _small_pipeline_no_test(api):
    cl = api.get(f"{B}/clients").json()[0]["id"]
    hana = next(c for c in api.get(f"{B}/connections/sap").json() if c["systemType"] == "HANA")
    pg = api.get(f"{B}/connections/postgres").json()[0]
    t = lambda name, cols, order, dep=None, filters=None: {
        "sapTable": name, "description": "", "metadataSource": "registry", "selectedColumns": cols,
        "extractionOrder": order, "dependsOn": dep, "filters": filters or [], "loadType": "full",
        "full": {"mode": "truncate_reload"}, "incremental": None, "frequency": "pipeline",
        "targetTable": f"stg_sap_coois_{name.lower()}"}
    return {
        "clientId": cl, "name": "COOIS test", "module": "Production & Maintenance", "tcode": "COOIS",
        "description": "", "source": {"connectionId": hana["id"], "systemType": "HANA"},
        "target": {"connectionId": pg["id"], "schema": "sap_stg_hana", "tableNamePattern": "stg_sap_{prefix}_{table}",
                   "prefix": "coois", "loadProcedure": "prc_load_sap_coois_operations_v2"},
        "selection": {"unitType": "plant", "units": ["1102"], "dateFrom": "2026-10-01", "dateTo": "2026-10-31",
                      "language": "E", "periodSplit": "fortnight"},
        "schedule": {"frequency": "manual", "time": "02:00"},
        "tables": [
            t("AUFK", ["AUFNR", "WERKS", "OBJNR"], 1, filters=[{"id": "f1", "field": "WERKS", "operator": "IN", "param": "units"}]),
            t("AFKO", ["AUFNR", "GSTRP"], 2, {"parentTable": "AUFK", "parentField": "AUFNR", "childField": "AUFNR"}),
        ],
    }


def test_pipeline_lifecycle(api):
    body = _small_pipeline(api)
    v = api.post(f"{B}/pipelines/validate", json={"pipeline": body}).json()
    assert v["source"] == "server" and v["valid"] and v["activatable"], v["issues"]
    p = api.post(f"{B}/pipelines", params={"activate": "true"}, json=body).json()
    assert p["status"] == "active" and p["version"] == 1 and p["target"]["schema"] == "sap_stg_hana"
    dup = api.post(f"{B}/pipelines", json=body)
    assert dup.status_code == 409
    p2 = api.put(f"{B}/pipelines/{p['id']}", params={"activate": "false"}, json={**body, "description": "x"}).json()
    assert p2["status"] == "draft" and p2["version"] == 2
    assert api.post(f"{B}/pipelines/{p['id']}/status", json={"status": "active"}).json()["status"] == "active"
    assert api.get(f"{B}/pipelines", params={"q": "coois"}).json()[0]["id"] == p["id"]
    # connection in use cannot be deleted
    assert api.delete(f"{B}/connections/sap/{body['source']['connectionId']}").json()["error"]["code"] == "IN_USE"
    assert api.get(f"{B}/dashboard/summary").json()["activePipelines"] == 1


def test_activation_blocked_by_planned_features_and_bad_columns(api):
    body = _small_pipeline(api)
    body["tables"][0]["selectedColumns"].append("NOPE")
    r = api.post(f"{B}/pipelines", params={"activate": "true"}, json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "NOT_ACTIVATABLE"
    assert any("NOPE" in i["message"] for i in r.json()["error"]["details"])
    body = _small_pipeline(api)
    body["tables"][1].update(loadType="incremental", incremental={
        "watermarkColumn": "GSTRP", "watermarkType": "date", "lookbackDays": 1, "initialExtractionDate": "2025-01-01",
        "condition": "GE", "mergeStrategy": "upsert", "primaryKey": ["AUFNR"], "deleteHandling": "ignore"})
    v = api.post(f"{B}/pipelines/validate", json={"pipeline": body}).json()
    assert v["valid"] and not v["activatable"]
    # drafts save anyway
    assert api.post(f"{B}/pipelines", json=body).json()["status"] == "draft"


def test_sample_coois_pipeline_saves_as_draft_and_cannot_activate_without_metadata(api):
    sample = json.loads((Path(__file__).parent / "coois_pipeline.json").read_text())
    small = _small_pipeline(api)
    sample.update(clientId=small["clientId"], source=small["source"],
                  target={**sample["target"], "connectionId": small["target"]["connectionId"]})
    d = api.post(f"{B}/pipelines", json=sample)
    assert d.status_code == 201 and d.json()["status"] == "draft"
    a = api.post(f"{B}/pipelines/{d.json()['id']}/status", json={"status": "active"})
    assert a.status_code == 422
    assert any("could not be read from the registry" in i["message"] for i in a.json()["error"]["details"])


def test_validation_error_does_not_echo_password(api):
    r = api.post(f"{B}/connections/sap/test", json={"password": "leak-me"})
    assert r.status_code == 422 and "leak-me" not in r.text and r.json()["error"]["code"] == "VALIDATION_FAILED"


def _wait(api, eid, timeout=60):
    import time
    t0 = time.time()
    while time.time() - t0 < timeout:
        e = api.get(f"{B}/executions/{eid}").json()
        if e["status"] not in ("queued", "running"):
            return e
        time.sleep(0.2)
    raise AssertionError(f"run {eid} still {e['status']}")


def _active_pipeline(api):
    body = _small_pipeline(api)
    return api.post(f"{B}/pipelines", params={"activate": "true"}, json=body).json()


def test_run_button_starts_the_generic_extractor(api):
    p = _active_pipeline(api)
    r = api.post(f"{B}/pipelines/{p['id']}/executions", json={})
    assert r.status_code == 200, r.text
    ex = r.json()
    assert ex["status"] == "queued" and [t["sapTable"] for t in ex["tables"]] == ["AUFK", "AFKO"]
    again = api.post(f"{B}/pipelines/{p['id']}/executions", json={})
    assert again.status_code == 409 and again.json()["error"]["code"] == "ALREADY_RUNNING"
    done = _wait(api, ex["id"])
    assert done["status"] == "succeeded", done.get("error")
    assert done["simulated"] is True and done["progress"] == 100 and done["rowsLoaded"] > 0
    assert all(t["status"] == "succeeded" and t["rowsLoaded"] > 0 for t in done["tables"])
    logs = api.get(f"{B}/logs", params={"executionId": ex["id"]}).json()
    assert any("rows read" in l["message"] for l in logs) and any(l.get("table") == "AFKO" for l in logs)
    assert api.get(f"{B}/pipelines/{p['id']}").json()["lastExecution"]["status"] == "succeeded"
    assert api.get(f"{B}/dashboard/summary").json()["executions"]["succeeded"] == 1
    # the run file holds secret references only
    run_file = Path(api.app.state.portal.settings.data_dir) / "runs" / f"{ex['id']}.json"
    text = run_file.read_text()
    assert "secretRef" in text and "s4-secret" not in text and "pg-secret" not in text


def test_run_subset_and_failures_are_reported(api):
    p = _active_pipeline(api)
    bad = api.post(f"{B}/pipelines/{p['id']}/executions", json={"tables": ["NOPE"]})
    assert bad.status_code == 422
    ex = api.post(f"{B}/pipelines/{p['id']}/executions", json={"tables": ["AFKO"]}).json()
    done = _wait(api, ex["id"])
    assert done["status"] == "failed" and "AUFK" in done["error"]["message"] and done["error"]["hint"]


def test_cancel_and_restart_recovery(make_client, monkeypatch):
    monkeypatch.setenv("FAKE_SAP_DELAY_S", "0.5")
    client, portal, _ = make_client()
    with client as api:
        setup_admin(api)
        p = _active_pipeline(api)
        ex = api.post(f"{B}/pipelines/{p['id']}/executions", json={}).json()
        import time
        time.sleep(1.0)
        c = api.post(f"{B}/executions/{ex['id']}/cancel").json()
        done = _wait(api, c["id"])
        assert done["status"] == "cancelled" and done["error"]["code"] == "CANCELLED"
        # a run left "running" by a dead API process is closed on the next start
        portal.repo.update("executions", ex["id"], {"status": "running", "finishedAt": None})
        portal.runner.recover()
        assert api.get(f"{B}/executions/{ex['id']}").json()["error"]["code"] == "API_RESTARTED"


def test_run_needs_an_active_pipeline(api):
    body = _small_pipeline(api)
    d = api.post(f"{B}/pipelines", json=body).json()
    r = api.post(f"{B}/pipelines/{d['id']}/executions", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "NOT_ACTIVE"
