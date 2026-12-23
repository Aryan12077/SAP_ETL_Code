"""SAP T-code Analyser: /tcode-analyser/* in fake gateway mode (made-up backtrack, no SAP, no subprocess)."""
import time

import pytest

from conftest import setup_admin
from test_auth import _login, _user

B = "/api/v1"


@pytest.fixture
def ta(make_client):
    c, p, _kr = make_client()
    with c:
        setup_admin(c)
        conns = c.get(f"{B}/tcode-analyser/connections").json()
        hana = next(s for s in conns["sap"] if s["systemType"] == "HANA")
        yield c, p, hana["id"]


def _wait(c, job_id, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"{B}/tcode-analyser/jobs/{job_id}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_connections(ta):
    c, _p, _sid = ta
    r = c.get(f"{B}/tcode-analyser/connections").json()
    assert r["toolAvailable"] and r["backtrackAvailable"] and r["simulated"]
    assert "sap_stg_ups" in r["stagingSchemas"] and r["postgres"]


def test_analyse_then_registry_detail_and_source(ta):
    c, p, sid = ta
    r = c.post(f"{B}/tcode-analyser/jobs", json={"sapConnectionId": sid, "tcode": "zgr_details",
                                                  "stagingSchema": "sap_stg_ups"})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["tcode"] == "ZGR_DETAILS" and job["system"] == "UPS" and job["stagingSchema"] == "sap_stg_ups"
    done = _wait(c, job["id"])
    assert done["status"] == "succeeded", done
    rep = done["report"]
    assert rep["registry"]["header"] == "sap_stg_ups.sap_ups_tcode_registry"
    assert rep["missingTables"] == ["T024X", "ZMILL_INFO"]
    assert {f["name"] for f in rep["sourceFiles"]} == {"ZGR_DETAILS", "ZGR_DETAILS_TOP", "ZGR_DETAILS_FORM"}
    assert done["log"]

    reg = c.get(f"{B}/tcode-analyser/registry", params={"sapConnectionId": sid, "stagingSchema": "sap_stg_ups"}).json()
    assert [i["tcode"] for i in reg["items"]] == ["ZGR_DETAILS"] and reg["items"][0]["missingTables"] == 2
    # another schema has its own registry
    other = c.get(f"{B}/tcode-analyser/registry", params={"sapConnectionId": sid}).json()
    assert other["stagingSchema"] == "sap_stg_hana" and other["items"] == []

    det = c.get(f"{B}/tcode-analyser/registry/ZGR_DETAILS",
                params={"sapConnectionId": sid, "stagingSchema": "sap_stg_ups"}).json()
    assert det["header"]["table_count"] == 6 and det["sourceFiles"]
    src = c.get(f"{B}/tcode-analyser/source/ZGR_DETAILS/ZGR_DETAILS_FORM",
                params={"sapConnectionId": sid, "stagingSchema": "sap_stg_ups"}).json()
    assert "FOR ALL ENTRIES" in src["source"]

    acts = p.repo.list("activity", lambda a: a.get("action") == "tcode.analyse")
    assert acts and acts[0]["details"]["tcode"] == "ZGR_DETAILS"


def test_not_found_and_validation(ta):
    c, _p, sid = ta
    job = c.post(f"{B}/tcode-analyser/jobs", json={"sapConnectionId": sid, "tcode": "NOPE1"}).json()
    done = _wait(c, job["id"])
    assert done["status"] == "not_found" and done["error"]["code"] == "TCODE_NOT_FOUND"
    assert c.post(f"{B}/tcode-analyser/jobs", json={"sapConnectionId": sid, "tcode": "bad tcode"}).status_code == 422
    r = c.get(f"{B}/tcode-analyser/registry/ZXX", params={"sapConnectionId": sid})
    assert r.status_code == 404 and r.json()["error"]["code"] == "TCODE_NOT_ANALYSED"
    r = c.get(f"{B}/tcode-analyser/source/ZXX/..%2Fsecret", params={"sapConnectionId": sid})
    assert r.status_code in (404, 422)


def test_needs_execute_permission(ta):
    c, _p, sid = ta
    _user(c, "viewer", "user")
    _login(c, "viewer", "Passw0rd1")
    r = c.post(f"{B}/tcode-analyser/jobs", json={"sapConnectionId": sid, "tcode": "ZGR_DETAILS"})
    assert r.status_code == 403
    assert c.get(f"{B}/tcode-analyser/connections").status_code == 200
