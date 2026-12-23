"""Pipelines built from a report template: column detection, report grouping, pipeline filters, wizard warnings."""
import json
from pathlib import Path

from portal_api.services import sqltext as st
from portal_api.services import table_rules as rules
from portal_api.services.validation import validate_pipeline

from test_table_rules import col, pipeline, table

_DIR = Path(__file__).resolve().parents[1] / "portal_api" / "sql_templates"
_SHIPPED = json.loads((_DIR / "templates.json").read_text(encoding="utf-8"))


def test_columns_are_found_for_every_table_of_every_template():
    """The wizard pre-selects these columns, so a table with none detected would be extracted with the wrong ones."""
    for spec in _SHIPPED:
        sql = (_DIR / spec["file"]).read_text(encoding="utf-8")
        tables, _ = st.placeholders(sql)
        det = st.detect_columns(sql)
        empty = [t for t in tables if not det[t]["columns"] and not det[t]["star"]]
        assert not empty, (spec["id"], empty)


def test_detection_after_union_placeholder_qualifier_and_reused_alias():
    sql = """WITH a AS (SELECT bukrs, budat FROM {{BSIS}} UNION ALL SELECT bukrs, augdt FROM {{BSAS}}),
             b AS (SELECT {{T011T}}.versn, {{T011T}}.vstxt FROM {{T011T}}),
             c AS (SELECT z.loom FROM {{ZLOOM}} z), d AS (SELECT z.werks FROM {{T001W}} z)
             SELECT * FROM a, b, c, d"""
    d = st.detect_columns(sql)
    assert d["BSIS"]["columns"] == ["bukrs", "budat"]
    assert d["T011T"]["columns"] == ["versn", "vstxt"]
    assert "loom" in d["ZLOOM"]["columns"] and "werks" in d["T001W"]["columns"]


def test_every_report_has_one_template_per_system_and_filters_point_at_its_tables():
    seen = {}
    for spec in _SHIPPED:
        assert spec["report"] and "(ECC)" not in spec["report"] and "(S/4HANA)" not in spec["report"]
        for s in spec["systems"]:
            assert (spec["report"], s) not in seen, (spec["id"], seen.get((spec["report"], s)))
            seen[(spec["report"], s)] = spec["id"]
        sql = (_DIR / spec["file"]).read_text(encoding="utf-8")
        tables, _ = st.placeholders(sql)
        for f in spec.get("pipelineFilters") or []:
            assert f["table"] in tables and f["values"] and f["reason"], spec["id"]


KNA1 = {"name": "KNA1", "metadataSource": "registry", "columns": [
    col("MANDT", "CLNT", 3, True), col("KUNNR", "CHAR", 10, True), col("NAME1", "CHAR", 35), col("LAND1", "CHAR", 3),
    col("/BIC/ZX", "CHAR", 3)]}
AUFK = {"name": "AUFK", "metadataSource": "registry", "columns": [
    col("MANDT", "CLNT", 3, True), col("AUFNR", "CHAR", 12, True), col("AUTYP", "NUMC", 2)]}
TPL = {"report": "Customer master", "systems": ["ECC", "HANA"],
       "tables": [{"name": "KNA1", "columns": ["kunnr", "name1", "land1", "_bic_zx", "customer_name"], "star": False},
                  {"name": "T005T", "columns": ["land1", "landx"], "star": False},
                  {"name": "AUFK", "columns": ["aufnr"], "star": True}],
       "pipelineFilters": [{"table": "AUFK", "field": "AUTYP", "operator": "EQ", "values": ["10"], "reason": "orders only"}]}


def test_template_columns_map_staging_names_and_drop_non_fields():
    assert rules.template_columns(TPL["tables"][0], KNA1) == ["KUNNR", "NAME1", "LAND1", "/BIC/ZX"]
    assert rules.template_columns(TPL["tables"][0], None) == []


def test_template_warnings():
    p = pipeline("Masters", [table("KNA1", ["KUNNR", "NAME1"]), table("AUFK", ["AUFNR"])])
    meta = {"KNA1": KNA1, "AUFK": AUFK}
    got = rules.template_issues(p, TPL, meta)
    msgs = " | ".join(m for _, _, m, _, _ in got)
    assert all(level != "error" for level, *_ in got)
    assert "reads T005T, which this pipeline does not extract" in msgs
    assert "2 columns of KNA1 that are not selected: LAND1, /BIC/ZX" in msgs
    assert "every column of AUFK" in msgs
    assert "AUFK: “Customer master” expects AUTYP = 10" in msgs

    # satisfied: all columns, the text table, entire AUFK with the filter
    p["tables"] = [table("KNA1", ["KUNNR", "NAME1", "LAND1", "/BIC/ZX"]), table("T005T", ["LAND1"]),
                   table("AUFK", ["AUFNR"], allColumns=True,
                         filters=[{"id": "f", "field": "AUTYP", "operator": "EQ", "values": ["10"]}])]
    assert rules.template_issues(p, TPL, meta) == []

    # wrong system: one step-2 warning, nothing else
    p["source"]["systemType"] = "HANA"
    got = rules.template_issues(p, dict(TPL, systems=["ECC"]), meta)
    assert [(lvl, step) for lvl, step, *_ in got] == [("warning", 2)]


def test_validation_includes_template_warnings():
    p = pipeline("Masters", [table("KNA1", ["KUNNR"])])
    r = validate_pipeline(p, {"metadata": {"KNA1": KNA1}, "template": TPL})
    assert any("not selected: NAME1, LAND1, /BIC/ZX" in i["message"] and i["step"] == 4 for i in r["issues"])
    assert not any("Customer master" in i["message"] for i in validate_pipeline(p, {"metadata": {"KNA1": KNA1}})["issues"])


def test_detection_includes_where_and_order_by_of_single_table_ctes():
    """The pipeline wizard pre-selects these columns: a WHERE column it misses is not extracted and the
    report step fails with 'column … does not exist' (vendor master: ADR2.R3_USER)."""
    sql = """WITH m AS (
        SELECT DISTINCT ON (addrnumber) addrnumber, tel_number AS mobile
        FROM {{ADR2}}
        WHERE COALESCE(trim(persnumber), '') = '' AND trim(r3_user) IN ('2', '3')
        ORDER BY addrnumber, (trim(flgdefault) = 'X') DESC, consnumber
    ), e AS (SELECT addrnumber FROM {{ADR6}} WHERE smtp_addr <> '' UNION ALL SELECT addrnumber FROM {{ADRC}})
    SELECT * FROM m JOIN e USING (addrnumber)"""
    d = st.detect_columns(sql)
    assert {"addrnumber", "tel_number", "persnumber", "r3_user", "flgdefault", "consnumber"} <= set(d["ADR2"]["columns"])
    assert {"addrnumber", "smtp_addr"} <= set(d["ADR6"]["columns"])
    assert "x" not in d["ADR2"]["columns"]          # string literals are not columns
