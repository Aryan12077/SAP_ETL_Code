"""Incremental pipelines (change-driven document replace) on the demo SAP with VA05 tables.

The check that matters: after an incremental run, staging is identical to what a full reload of the same SAP data
gives - for the documents that changed, were added or were deleted, and for everything that did not change."""
import copy
import json
import uuid
from datetime import date, timedelta

import pytest

from extractor import fake_sap as fs
from extractor.extractor import (
    DryRunLoader, Engine, Events, FakeRegistryMetadata, RegistryMetadata, StagingLoader, Tuning, key_family, load_scope,
)
from extractor.fake_sap import FakeSapConnection
from extractor.tests import fake_sales
from extractor.tests.test_extractor import REGISTRY, D, F

TODAY = date.today()


@pytest.fixture(autouse=True, scope="module")
def sales_data():
    """The demo SAP gets the sales tables for this module only (the COOIS tests keep their own data)."""
    schema, data = copy.deepcopy(fs.SCHEMA), copy.deepcopy(fs.DATA)
    fake_sales.install()
    yield
    fs.SCHEMA.clear(); fs.SCHEMA.update(schema)
    fs.DATA.clear(); fs.DATA.update(data)


@pytest.fixture(autouse=True)
def fresh_sales():
    """Every test starts from the same SAP content."""
    snap = copy.deepcopy(fs.DATA)
    yield
    fs.DATA.clear(); fs.DATA.update(snap)


def T(name, cols, order, dep=None, filters=None):
    return {"sapTable": name, "description": "", "metadataSource": "registry", "selectedColumns": cols,
            "extractionOrder": order, "dependsOn": dep, "filters": filters or [], "loadType": "full",
            "full": {"mode": "truncate_reload"}, "incremental": None, "frequency": "pipeline",
            "targetTable": f"stg_sap_va05_{name.lower()}"}


SIGNALS = [
    {"table": "VBAK", "dateField": "ERDAT", "keyField": "VBELN", "label": "orders created"},
    {"table": "VBAK", "dateField": "AEDAT", "keyField": "VBELN", "label": "orders changed"},
    {"table": "VBAP", "dateField": "AEDAT", "keyField": "VBELN", "label": "items changed", "optional": True},
    {"table": "VBFA", "dateField": "ERDAT", "keyField": "VBELV", "label": "follow-on documents"},
    {"table": "CDHDR", "dateField": "UDATE", "keyField": "OBJECTID", "label": "change log", "optional": True,
     "conditions": [F("OBJECTCLAS", "EQ", ["VERKBELEG"])]},
]


def va05(schema, **load):
    return {
        "id": f"pl_va05_{uuid.uuid4().hex[:6]}", "name": "VA05 incremental", "version": 1, "tcode": "VA05",
        "clientId": "cl_1", "module": "Sales",
        "source": {"connectionId": "sap_1", "systemType": "HANA"},
        "target": {"connectionId": "pg_1", "schema": schema, "tableNamePattern": "stg_sap_{prefix}_{table}",
                   "prefix": "va05", "loadProcedure": ""},
        "selection": {"unitType": "company_code", "units": ["1100"], "dateFrom": "2025-01-01", "dateTo": "2025-01-31",
                      "language": "E", "periodSplit": "month"},
        "schedule": {"frequency": "manual", "time": "02:00"},
        "load": dict({"mode": "incremental", "documentKey": "VBELN", "lookbackDays": 2, "maxDocuments": 100000,
                      "signals": copy.deepcopy(SIGNALS)}, **load),
        "tables": [
            T("VBAK", ["VBELN", "AUDAT", "BSTNK", "WAERK", "VKGRP", "KUNNR", "BUKRS_VF", "AEDAT"], 1, filters=[
                F("BUKRS_VF", "IN", param="units"), F("AUDAT", "BETWEEN", param="dateFrom")]),
            T("VBAP", ["VBELN", "POSNR", "MATNR", "ARKTX", "KWMENG", "NETWR", "WERKS"], 2, D("VBAK", "VBELN", "VBELN")),
            T("VBEP", ["VBELN", "POSNR", "ETENR", "EDATU", "WMENG"], 3, D("VBAP", "VBELN", "VBELN")),
            T("VBPA", ["VBELN", "POSNR", "PARVW", "KUNNR", "PERNR"], 4, D("VBAK", "VBELN", "VBELN"),
              [F("PARVW", "IN", ["AG", "ZM"])]),
            T("VBFA", ["RUUID", "VBELV", "POSNV", "VBELN", "POSNN", "VBTYP_N"], 5, D("VBAK", "VBELN", "VBELV")),
            T("LIPS", ["VBELN", "POSNR", "VGBEL", "LGORT"], 6, D("VBAK", "VBELN", "VGBEL")),
            T("KNA1", ["KUNNR", "NAME1"], 7, D("VBAK", "KUNNR", "KUNNR")),
            T("PA0002", ["PERNR", "BEGDA", "ENDDA", "VORNA", "NACHN"], 8, D("VBPA", "PERNR", "PERNR"),
              [F("ENDDA", "EQ", ["99991231"])]),
            T("MAKT", ["MATNR", "SPRAS", "MAKTX"], 9, D("VBAP", "MATNR", "MATNR"), [F("SPRAS", "EQ", param="language")]),
            T("T001L", ["WERKS", "LGORT", "LGOBE"], 10),
        ],
    }


def spec(pipeline, load_mode="auto", tables=None):
    return {"specVersion": 1, "executionId": f"ex_{uuid.uuid4().hex[:6]}", "runUuid": str(uuid.uuid4()),
            "pipeline": pipeline,
            "sap": {"systemType": "HANA", "params": {"ashost": "sap-demo", "sysnr": "00", "client": "100"}, "user": "U",
                    "secretRef": None},
            "postgres": {}, "keyringService": "test", "tables": tables or [],
            "options": {"loadMode": load_mode}}


def run(pipeline, pg_params, events=False, **kw):
    s = spec(pipeline, **kw)
    eng = Engine(s, Tuning(retry_delay_s=0, key_batch=3), Events(events), FakeSapConnection,
                 StagingLoader(pg_params, s["runUuid"]),
                 metadata=RegistryMetadata(REGISTRY["schema"], "sap_hana_metadata", pg_params))
    res = eng.run()
    return res, eng.plan


def snapshot(query, pipeline):
    out = {}
    for t in pipeline["tables"]:
        cols = ", ".join(c.lower() for c in t["selectedColumns"])
        out[t["sapTable"]] = sorted(query(f'SELECT {cols} FROM "{pipeline["target"]["schema"]}"."{t["targetTable"]}"'))
    return out


def state(query, pipeline):
    rows = query(f'SELECT watermark_date, last_mode, scope_hash FROM "{pipeline["target"]["schema"]}".portal_load_state '
                 'WHERE pipeline_id = %s', (pipeline["id"],))
    return rows[0] if rows else None


def full_reference(pg_params, query, pipeline, schema2):
    """The same pipeline, fully reloaded into a second schema: what staging must look like."""
    ref = copy.deepcopy(pipeline)
    ref["target"]["schema"] = schema2
    ref["load"] = {"mode": "full"}
    ref["selection"]["dateTo"] = TODAY.isoformat()              # what the incremental pipeline's full load reads
    res, _ = run(ref, pg_params)
    assert res.status == "succeeded", res.error
    return snapshot(query, ref)


@pytest.fixture
def schema2(pg_params, query):
    name = f"stg_ref_{uuid.uuid4().hex[:8]}"
    yield name
    query(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


def first_load(pg_params, query, p):
    res, plan = run(p, pg_params)
    assert res.status == "succeeded", res.error
    assert plan.mode == "full" and "first load" in plan.reason
    wm, mode, _ = state(query, p)
    assert wm == TODAY and mode == "full"
    return res


def test_first_run_is_a_full_load_up_to_today_and_sets_the_watermark(pg_params, schema, schema2, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    snap = snapshot(query, p)
    assert len(snap["VBAK"]) == 20                               # company code 1100, AUDAT up to today (not 31.01.)
    assert snap == full_reference(pg_params, query, p, schema2)


def test_incremental_run_equals_a_full_reload(pg_params, schema, schema2, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    before = snapshot(query, p)
    fake_sales.users_change_things()
    res, plan = run(p, pg_params)
    assert res.status == "succeeded", res.error
    assert plan.mode == "incremental" and plan.since == (TODAY - timedelta(days=2)).isoformat()
    # header edited, invoiced (VBFA), item deleted (change log), new order; 0000020003 is company code 3100
    assert plan.keys == ["0000010003", "0000010007", "0000010011", "0000010021"]
    assert plan.signals["change log"] == {"documents": 1, "new": 1}
    after = snapshot(query, p)
    assert after == full_reference(pg_params, query, p, schema2)
    assert len(after["VBAP"]) == len(before["VBAP"]) - 1 + 1     # item 20 of 10011 gone, new order's item added
    # only the documents' rows were re-inserted; the other orders keep their first-load rows
    n = query(f'SELECT count(DISTINCT extraction_id) FROM "{schema}".stg_sap_va05_vbak')[0][0]
    assert n == 2
    assert res.tables["VBAK"].rows_loaded == 4
    wm, mode, _ = state(query, p)
    assert wm == TODAY and mode == "incremental"


def test_order_deleted_in_sap_leaves_every_document_table(pg_params, schema, schema2, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    d, v = fs.DATA, "0000010005"
    for t, f in (("VBAK", "VBELN"), ("VBAP", "VBELN"), ("VBEP", "VBELN"), ("VBPA", "VBELN"), ("VBFA", "VBELV"),
                 ("LIPS", "VGBEL")):
        d[t] = [r for r in d[t] if r.get(f) != v]
    d["CDHDR"].append({"MANDANT": "100", "OBJECTCLAS": "VERKBELEG", "OBJECTID": v, "CHANGENR": "0000000009",
                       "UDATE": TODAY.strftime("%Y%m%d"), "UTIME": "100000", "USERNAME": "U"})
    res, plan = run(p, pg_params)
    assert res.status == "succeeded" and plan.keys == [v]
    after = snapshot(query, p)
    assert all(v not in r for t in ("VBAK", "VBAP", "VBEP", "VBPA", "VBFA", "LIPS") for r in after[t])
    assert after == full_reference(pg_params, query, p, schema2)


def test_nothing_changed_keeps_staging_and_moves_the_watermark(pg_params, schema, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    before = snapshot(query, p)
    res, plan = run(p, pg_params)
    assert res.status == "succeeded" and plan.mode == "incremental" and plan.keys == []
    assert snapshot(query, p) == before
    assert res.tables["T001L"].rows_loaded == 1                  # outside the key chain: reloaded in full


def test_changed_pipeline_scope_and_full_reload_request_give_a_full_load(pg_params, schema, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    p["tables"][0]["selectedColumns"].append("VKGRP" if "VKGRP" not in p["tables"][0]["selectedColumns"] else "ERDAT")
    res, plan = run(p, pg_params)
    assert res.status == "succeeded" and plan.mode == "full" and "changed" in plan.reason
    res, plan = run(p, pg_params)
    assert plan.mode == "incremental"
    res, plan = run(p, pg_params, load_mode="full")
    assert plan.mode == "full" and "requested" in plan.reason and state(query, p)[1] == "full"
    # the date window is not part of the scope: a later 'date from' does not force a full load
    p["selection"]["dateFrom"] = "2025-06-01"
    assert run(p, pg_params)[1].mode == "incremental"


def test_subset_run_is_full_and_keeps_the_watermark(pg_params, schema, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    query(f'UPDATE "{schema}".portal_load_state SET watermark_date = %s', (TODAY - timedelta(days=10),))
    res, plan = run(p, pg_params, tables=["VBAK", "VBAP"])
    assert res.status == "succeeded" and plan.mode == "full" and not plan.set_watermark
    assert state(query, p)[0] == TODAY - timedelta(days=10)


def test_too_many_changes_fails_and_changes_nothing(pg_params, schema, query, registry):
    p = va05(schema, maxDocuments=2)
    first_load(pg_params, query, p)
    before = snapshot(query, p)
    fake_sales.users_change_things()
    res, plan = run(p, pg_params)
    assert res.status == "failed" and res.error.code == "TOO_MANY_CHANGES" and "Full reload" in res.error.hint
    assert snapshot(query, p) == before and state(query, p)[0] == TODAY


def test_failed_table_keeps_the_watermark_so_the_next_run_repeats_the_changes(pg_params, schema, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    old = TODAY - timedelta(days=5)
    query(f'UPDATE "{schema}".portal_load_state SET watermark_date = %s', (old,))
    fake_sales.users_change_things()
    p2 = copy.deepcopy(p)
    p2["tables"][8]["selectedColumns"].append("NOPE")            # MAKT fails after VBAK..PA0002 were replaced
    res, _ = run(p2, pg_params)
    assert res.status == "failed"
    assert state(query, p)[0] == old


def test_optional_signal_is_skipped_required_signal_fails(pg_params, schema, query, registry):
    p = va05(schema)
    first_load(pg_params, query, p)
    p["load"]["signals"].append({"table": "ZNOSUCH", "dateField": "UDATE", "keyField": "VBELN", "optional": True,
                                 "label": "custom log"})
    res, plan = run(p, pg_params)
    assert res.status == "succeeded" and "skipped" in plan.signals["custom log"]
    p["load"]["signals"][-1]["optional"] = False
    res, _ = run(p, pg_params)
    assert res.status == "failed" and "ZNOSUCH" in str(res.error)


def test_configuration_errors(pg_params, schema, query, registry):
    p = va05(schema)
    p["tables"][1]["filters"].append(F("ERDAT", "GE", param="dateFrom"))
    res, _ = run(p, pg_params)
    assert res.status == "failed" and res.error.code == "INCREMENTAL_CONFIG" and "VBAP" in str(res.error)
    for bad in ({"documentKey": ""}, {"signals": []}, {"lookbackDays": -1}):
        res, _ = run(va05(schema, **bad), pg_params)
        assert res.status == "failed" and res.error.code == "INCREMENTAL_CONFIG", bad


def test_helpers_and_dry_run_events(capsys):
    p = va05("sap_stg_hana")
    fam, doc = key_family(sorted(p["tables"], key=lambda t: t["extractionOrder"]), "VBELN")
    assert fam == {"VBAK", "VBAP", "VBEP", "VBPA", "VBFA", "LIPS", "KNA1", "PA0002", "MAKT"}
    assert doc == {("VBAK", "VBELN"), ("VBAP", "VBELN"), ("VBEP", "VBELN"), ("VBPA", "VBELN"), ("VBFA", "VBELV"),
                   ("LIPS", "VGBEL")}
    q = copy.deepcopy(p)
    q["selection"]["dateFrom"] = "2020-01-01"
    q["load"]["signals"] = []
    assert load_scope(q) == load_scope(p)
    q["selection"]["units"] = ["1100", "3100"]
    assert load_scope(q) != load_scope(p)

    s = spec(p)
    res = Engine(s, Tuning(retry_delay_s=0), Events(True), FakeSapConnection, DryRunLoader(s["runUuid"]),
                 metadata=FakeRegistryMetadata()).run()
    assert res.status == "succeeded"
    events = [json.loads(l[len("@@EVENT "):]) for l in capsys.readouterr().out.splitlines() if l.startswith("@@EVENT ")]
    plan = next(e for e in events if e["type"] == "load_plan")
    assert plan["mode"] == "full" and next(e for e in events if e["type"] == "load_state")["mode"] == "full"
