"""Masters wizard rules: no date window, "Entire table", wide-table and personal-data warnings."""
from portal_api.services import table_rules as rules
from portal_api.services.validation import validate_pipeline


def col(name, typ="CHAR", length=10, key=False, desc=""):
    return {"name": name, "dataType": typ, "length": length, "decimals": 0, "isKey": key, "description": desc}


KNA1 = {"name": "KNA1", "metadataSource": "registry", "columns": [
    col("MANDT", "CLNT", 3, True), col("KUNNR", "CHAR", 10, True), col("NAME1", "CHAR", 35), col("ORT01", "CHAR", 35),
    col("STCD1", "CHAR", 16), col("TELF1", "CHAR", 16), col("ZZNOTES", "STRG", 0)]}
WIDE = {"name": "ZWIDE", "metadataSource": "registry", "columns": [col("MANDT", "CLNT", 3, True), col("ID", "CHAR", 10, True)]
        + [col(f"F{i:03d}", "CHAR", 60) for i in range(40)]}          # ≈ 2,460 bytes per row


def table(name, cols, **kw):
    t = {"sapTable": name, "description": "", "metadataSource": "registry", "selectedColumns": cols, "extractionOrder": 1,
         "dependsOn": None, "filters": [], "loadType": "full", "full": {"mode": "truncate_reload"}, "incremental": None,
         "frequency": "pipeline", "targetTable": f"stg_sap_md_{name.lower()}"}
    t.update(kw)
    return t


def pipeline(module, tables, split="fortnight"):
    return {"clientId": "cl_1", "name": "p", "module": module, "tcode": "", "description": "",
            "source": {"connectionId": "", "systemType": "HANA"},
            "target": {"connectionId": "", "schema": "sap_stg_hana", "tableNamePattern": "stg_sap_{prefix}_{table}", "prefix": "md", "loadProcedure": ""},
            "selection": {"unitType": "none", "units": [], "dateFrom": "2026-12-01", "dateTo": "2026-11-01", "language": "E", "periodSplit": split},
            "schedule": {"frequency": "manual", "time": "02:00"}, "tables": tables}


def issues(p, meta):
    return validate_pipeline(p, {"capabilities": None, "metadata": meta, "sapConnections": [], "pgConnections": [],
                                 "otherPipelineNames": []})["issues"]


def msgs(iss, level=None, step=None):
    return [i["message"] for i in iss if (level is None or i["level"] == level) and (step is None or i["step"] == step)]


def test_masters_have_no_date_window_and_no_anchor_warning():
    tabs = [table("KNA1", ["KUNNR", "NAME1"]), table("ZWIDE", ["ID", "F000"], extractionOrder=2)]
    meta = {"KNA1": KNA1, "ZWIDE": WIDE}
    m = issues(pipeline("Masters", tabs), meta)
    assert not any("Anchor table has no filters" in x for x in msgs(m))
    assert not any("'date from' is after 'date to'" in x for x in msgs(m))    # dates are irrelevant without date filters
    assert any("period split does not apply" in x for x in msgs(m, "info", 5))
    other = issues(pipeline("Sales", tabs), meta)                              # other modules keep the anchor warning
    assert any("Anchor table has no filters" in x for x in msgs(other, "warning"))
    # a master pipeline that does filter on the window: dates are checked again
    tabs[0]["filters"] = [{"id": "f", "field": "NAME1", "operator": "GE", "values": None, "param": "dateFrom"}]
    m2 = issues(pipeline("Masters", tabs), meta)
    assert any("'date from' is after 'date to'" in x for x in msgs(m2, "error"))
    assert any("reads only the rows of that window" in x for x in msgs(m2, "info"))


def test_entire_table_uses_every_readable_column():
    t = table("KNA1", [], allColumns=True)
    assert rules.effective_columns(t, KNA1) == ["MANDT", "KUNNR", "NAME1", "ORT01", "STCD1", "TELF1"]   # STRG left out
    iss = issues(pipeline("Masters", [t]), {"KNA1": KNA1})
    assert not any("Select at least one column" in x for x in msgs(iss))
    info = [x for x in msgs(iss, "info", 4) if x.startswith("Entire table")]
    assert info and "1 long-text / string field(s)" in info[0]
    # a stale saved list (column since removed from SAP) is no error with Entire table
    t["selectedColumns"] = ["KUNNR", "GONE"]
    assert not any("not found in metadata" in x for x in msgs(issues(pipeline("Masters", [t]), {"KNA1": KNA1})))


def test_wide_table_warning_matches_the_extractor_plan():
    import os
    import sys
    from pathlib import Path
    # the PICFARE folder that holds extractor/ (portal/backend/tests -> PICFARE FINAL)
    sys.path.insert(0, os.getenv("TEST_PICFARE_ROOT") or str(Path(__file__).resolve().parents[3]))
    passes, width = rules.rfc_passes(WIDE, [c["name"] for c in WIDE["columns"]])
    assert width > 2000 and passes >= 5
    try:                                                    # same answer as the extractor's own planner
        from extractor.extractor import Column, plan_chunks
        cols = [Column(c["name"], i, c["isKey"], c["dataType"], c["length"], 0) for i, c in enumerate(WIDE["columns"])]
        assert passes == len(plan_chunks(cols, rules.RFC_BUDGET))
    except ImportError:                                     # extractor not next to the portal
        pass
    else:
        print("checked against extractor.plan_chunks")
    iss = issues(pipeline("Masters", [table("ZWIDE", [], allColumns=True)]), {"ZWIDE": WIDE})
    wide = [i for i in iss if i["message"].startswith("Wide table")]
    assert wide and wide[0]["level"] == "warning" and f"{int(passes)} passes" in wide[0]["message"]
    assert "Turn off “Entire table”" in wide[0]["hint"]
    narrow = issues(pipeline("Masters", [table("ZWIDE", ["ID", "F000"])]), {"ZWIDE": WIDE})
    assert not any(i["message"].startswith("Wide table") for i in narrow)


def test_personal_data_warning_by_table_and_by_field():
    iss = issues(pipeline("Masters", [table("KNA1", ["KUNNR", "NAME1", "STCD1"])]), {"KNA1": KNA1})
    pd = [i for i in iss if i["message"].startswith("Personal data")]
    assert pd and pd[0]["level"] == "warning"
    assert "customer names" in pd[0]["message"] and "STCD1 (tax number)" in pd[0]["message"]
    assert rules.personal_data("PA0008", []) == {"tableNote": "HR infotype data about employees", "fields": []}
    assert rules.personal_data("T001", ["BUKRS", "BUTXT"]) is None
    assert rules.personal_data("ZCUST", ["IBAN"])["fields"] == ["IBAN"]       # any table, by column
