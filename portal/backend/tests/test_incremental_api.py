"""Pipeline-wide incremental load (changed documents): validation, save, run with load mode, watermark on the
pipeline. The engine itself is tested in PICFARE/extractor/tests/test_incremental_engine.py."""
from datetime import date

from test_api import B
from test_api import _small_pipeline, _wait
from portal_api.services import table_rules as rules


def _incremental(api, **load):
    body = _small_pipeline(api)
    body["target"]["loadProcedure"] = ""
    body["tables"][0]["selectedColumns"] += ["ERDAT"]
    body["tables"][0]["filters"].append({"id": "f2", "field": "ERDAT", "operator": "BETWEEN", "param": "dateFrom"})
    body["load"] = dict({"mode": "incremental", "documentKey": "AUFNR", "lookbackDays": 2, "maxDocuments": 1000,
                         "signals": [{"id": "s1", "table": "AUFK", "dateField": "ERDAT", "keyField": "AUFNR",
                                      "label": "orders created"}]}, **load)
    return body


def _issues(api, body):
    return api.post(f"{B}/pipelines/validate", json={"pipeline": body}).json()


def test_valid_incremental_pipeline_is_activatable(api):
    body = _incremental(api)
    v = _issues(api, body)
    assert v["valid"] and v["activatable"], v["issues"]
    caps = api.get(f"{B}/capabilities").json()
    assert caps["documentIncremental"]["status"] == "supported"
    p = api.post(f"{B}/pipelines", params={"activate": "true"}, json=body).json()
    assert p["status"] == "active" and p["load"]["mode"] == "incremental" and p["load"]["documentKey"] == "AUFNR"
    # an older pipeline without "load" is a full pipeline
    assert api.get(f"{B}/pipelines/{p['id']}").json()["load"]["signals"][0]["keyField"] == "AUFNR"


def test_incremental_configuration_errors(api):
    msgs = lambda body: [(i["level"], i["message"]) for i in _issues(api, body)["issues"] if i["step"] == 5]
    m = msgs(_incremental(api, documentKey="", signals=[]))
    assert any(l == "error" and "document key" in t for l, t in m)
    assert any(l == "error" and "change signal" in t for l, t in m)
    m = msgs(_incremental(api, documentKey="NOPE"))
    assert any(l == "error" and "NOPE is not a field of AUFK" in t for l, t in m)
    body = _incremental(api, lookbackDays=0, signals=[
        {"table": "AUFK", "dateField": "AUART", "keyField": "AUFNR"},
        {"table": "ZCHANGES", "dateField": "UDATE", "keyField": "OBJID", "optional": True},
        {"table": "ZCHANGES", "dateField": "UDATE", "keyField": "OBJID"}])
    body["tables"][1]["filters"].append({"id": "f3", "field": "GSTRP", "operator": "GE", "param": "dateFrom"})
    body["target"]["loadProcedure"] = "prc_load_x"
    m = msgs(body)
    assert any(l == "warning" and "0 days" in t for l, t in m)
    assert any(l == "warning" and "not a date" in t for l, t in m)
    assert any(l == "info" and "skipped when it cannot be read" in t for l, t in m)
    assert any(l == "warning" and "run will fail" in t for l, t in m)
    assert any(l == "error" and t.startswith("AFKO: only the first table") for l, t in m)
    assert any(l == "warning" and "load procedure" in t for l, t in m)


def test_table_roles():
    p = {"load": {"mode": "incremental", "documentKey": "VBELN"}, "tables": [
        {"sapTable": "VBAK", "extractionOrder": 1},
        {"sapTable": "VBAP", "extractionOrder": 2, "dependsOn": {"parentTable": "VBAK", "parentField": "VBELN", "childField": "VBELN"}},
        {"sapTable": "VBEP", "extractionOrder": 3, "dependsOn": {"parentTable": "VBAP", "parentField": "VBELN", "childField": "VBELN"}},
        {"sapTable": "KNA1", "extractionOrder": 4, "dependsOn": {"parentTable": "VBAK", "parentField": "KUNNR", "childField": "KUNNR"}},
        {"sapTable": "T001L", "extractionOrder": 5}]}
    assert [rules.table_role(p, t["sapTable"]) for t in p["tables"]] == ["anchor", "document", "document", "related", "full"]


def test_run_with_load_mode_reports_the_plan_and_stores_the_watermark(api):
    p = api.post(f"{B}/pipelines", params={"activate": "true"}, json=_incremental(api)).json()
    r = api.post(f"{B}/pipelines/{p['id']}/executions", json={"loadMode": "full"})
    assert r.status_code == 200, r.text
    ex = r.json()
    assert ex["params"]["loadMode"] == "full" and ex["load"]["requested"] == "full"
    done = _wait(api, ex["id"])
    assert done["status"] == "succeeded", done.get("error")
    assert done["load"]["mode"] == "full" and "requested" in done["load"]["reason"]
    assert done["load"]["watermark"] == date.today().isoformat()
    got = api.get(f"{B}/pipelines/{p['id']}").json()
    assert got["loadState"]["watermark"] == date.today().isoformat() and got["loadState"]["lastMode"] == "full"
    # editing the pipeline keeps the watermark shown on it
    body = _incremental(api)
    body["description"] = "edited"
    assert api.put(f"{B}/pipelines/{p['id']}", params={"activate": "true"}, json=body).json()["loadState"]["watermark"]
    act = api.get(f"{B}/admin/activity", params={"action": "run.started"}).json()["items"]
    assert any((a.get("details") or {}).get("loadMode") == "full" for a in act)


def test_full_pipeline_ignores_full_reload_flag(api):
    body = _small_pipeline(api)
    p = api.post(f"{B}/pipelines", params={"activate": "true"}, json=body).json()
    ex = api.post(f"{B}/pipelines/{p['id']}/executions", json={"loadMode": "full"}).json()
    assert ex["params"]["loadMode"] is None and ex["load"] is None
    done = _wait(api, ex["id"])
    assert done["status"] == "succeeded" and not done.get("load")
