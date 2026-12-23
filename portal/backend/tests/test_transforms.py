"""Transformations against a real PostgreSQL (TEST_PG_DSN): built-in templates from the PICFARE query library,
check, preview (read-only), steps, transform-only runs, the swap that keeps the old table on failure, safety rules
and permissions."""
from __future__ import annotations

import os
import time

import pytest

from conftest import setup_admin
from portal_api.services import sqltext as st

psycopg2 = pytest.importorskip("psycopg2")
DSN = os.getenv("TEST_PG_DSN")
B = "/api/v1"


# --------------------------------------------------------------------------------------------- pure SQL checks
@pytest.mark.parametrize("sql,code", [
    ("DELETE FROM x", "NOT_A_SELECT"),
    ("select 1; drop table x", "MULTIPLE_STATEMENTS"),
    ("WITH d AS (DELETE FROM x RETURNING *) SELECT * FROM d", "DATA_MODIFYING_CTE"),
    ("SELECT pg_terminate_backend(1)", "FUNCTION_NOT_ALLOWED"),
    ("", "EMPTY"),
])
def test_only_one_select_is_accepted(sql, code):
    assert code in [i["code"] for i in st.check_select(sql)]


def test_selects_with_trailing_semicolon_comments_and_strings_pass():
    assert st.check_select("SELECT 'a;b' AS x, $$; drop$$ AS y -- ; delete\nFROM t;\n-- Alternative:\n-- WHERE a=1;") == []
    assert st.check_select("WITH a AS (SELECT 1) SELECT * FROM a") == []


def test_convert_and_render():
    sql, tables, skipped = st.convert_staging_refs(
        'SELECT * FROM sap_stg_hana."stg_sap_MM_mara" m JOIN "sap_stg_hana"."stg_sap_customer_master_kna1" k ON 1=1 '
        'LEFT JOIN sap_stg_hana.sap_ref_currency_symbol s ON true')
    assert tables == ["MARA", "KNA1"] and "{{MARA}} m" in sql and "sap_ref_currency_symbol" in sql
    out = st.render("SELECT * FROM {{MARA}} WHERE spras = {{language}}", {"MARA": ("s", "t")}, {"language": "E'x"})
    assert out == """SELECT * FROM "s"."t" WHERE spras = 'E''x'"""


# --------------------------------------------------------------------------------------------- with PostgreSQL
pg = pytest.mark.skipif(not DSN, reason="needs TEST_PG_DSN")


@pytest.fixture
def db():
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS t_stg CASCADE; DROP SCHEMA IF EXISTS t_bi CASCADE; CREATE SCHEMA t_stg")
        cur.execute("CREATE TABLE t_stg.stg_sap_masters_t001 (mandt text, bukrs text, butxt text, rcomp text, waers text, "
                    "land1 text, periv text, load_ts timestamp, extraction_id uuid)")
        cur.execute("INSERT INTO t_stg.stg_sap_masters_t001 (mandt,bukrs,butxt,rcomp,waers) VALUES "
                    "('500','1000','Picfare UG','G1','UGX'), ('500','2000','Picfare KE','G1','KES')")
        cur.execute("CREATE TABLE t_stg.stg_sap_masters_t880 (mandt text, rcomp text, name1 text)")
        cur.execute("INSERT INTO t_stg.stg_sap_masters_t880 VALUES ('500','G1','Picfare Group')")
    yield conn
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS t_stg CASCADE; DROP SCHEMA IF EXISTS t_bi CASCADE")
    conn.close()


@pytest.fixture
def setup(make_client, db, monkeypatch):
    params = psycopg2.extensions.parse_dsn(DSN)
    client, portal, _ = make_client(seed=True)
    c = client.__enter__()
    setup_admin(c)
    pgc = c.post(f"{B}/connections/postgres", json={
        "clientId": None, "name": "Test PG", "host": params.get("host"), "port": int(params.get("port", 5432)),
        "database": params["dbname"], "user": params.get("user"), "password": params.get("password") or "x",
        "defaultSchema": "t_stg", "sslMode": "disable"}).json()
    cl = c.get(f"{B}/clients").json()[0]["id"]
    hana = next(x for x in c.get(f"{B}/connections/sap").json() if x["systemType"] == "HANA")
    tbl = lambda n, cols: {"sapTable": n, "description": "", "metadataSource": "registry", "selectedColumns": cols,
                           "extractionOrder": 1, "dependsOn": None, "filters": [], "loadType": "full",
                           "full": {"mode": "truncate_reload"}, "incremental": None, "frequency": "pipeline",
                           "targetTable": f"stg_sap_masters_{n.lower()}"}
    body = {"clientId": cl, "name": "Masters", "module": "Masters", "tcode": "", "description": "",
            "source": {"connectionId": hana["id"], "systemType": "HANA"},
            "target": {"connectionId": pgc["id"], "schema": "t_stg", "tableNamePattern": "stg_sap_{prefix}_{table}",
                       "prefix": "masters", "loadProcedure": ""},
            "selection": {"unitType": "none", "units": [], "dateFrom": "2026-11-01", "dateTo": "2026-11-30", "language": "E",
                          "periodSplit": "none"},
            "schedule": {"frequency": "manual", "time": "02:00"},
            "tables": [tbl("T001", ["BUKRS", "BUTXT", "RCOMP", "WAERS", "LAND1"]), tbl("T880", ["RCOMP", "NAME1"])]}
    pl = c.post(f"{B}/pipelines", json=body)
    assert pl.status_code == 201, pl.text
    yield c, portal, pl.json()
    client.__exit__(None, None, None)


def _wait(c, eid, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        e = c.get(f"{B}/executions/{eid}").json()
        if e["status"] not in ("queued", "running"):
            return e
        time.sleep(0.2)
    raise AssertionError("run did not finish")


@pg
def test_builtin_templates_come_from_the_query_library(setup):
    c, _, _ = setup
    tpls = {t["id"]: t for t in c.get(f"{B}/sql-templates").json()}
    assert {"tpl_company_master", "tpl_material_master", "tpl_customer_master", "tpl_location_master"} <= set(tpls)
    mm = tpls["tpl_material_master"]
    assert [x["name"] for x in mm["tables"]][:3] == ["MVKE", "MARA", "MARC"]
    assert mm["params"] == [{"name": "language", "label": "Text language (SPRAS)", "default": "E"}]
    assert "stg_sap_MM" not in mm["sql"] and "{{MARA}}" in mm["sql"]


@pg
def test_template_to_step_preview_and_run(setup, db):
    c, _, pl = setup
    tpl = c.get(f"{B}/sql-templates/tpl_company_master").json()
    chk = c.post(f"{B}/transformations/check", json={"pipelineId": pl["id"], "sql": tpl["sql"]}).json()
    assert chk["ok"], chk
    assert {t["sapTable"]: t["status"] for t in chk["tables"]} == {"T001": "ready", "T880": "ready"}
    pv = c.post(f"{B}/transformations/preview", json={"pipelineId": pl["id"], "sql": tpl["sql"]}).json()
    assert [x["name"] for x in pv["columns"]] == ["group_company_code", "group_company_name", "company_code",
                                                    "company_name", "base_currency_code"]
    assert pv["rows"][0][1] == "Picfare Group" and pv["rowCount"] == 2 and '"t_stg"."stg_sap_masters_t001"' in pv["sql"]

    step = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "Company master", "sql": tpl["sql"], "templateId": tpl["id"],
        "output": {"schema": "t_bi", "table": "company_master", "mode": "table", "uniqueKey": ["company_code"]}})
    assert step.status_code == 201, step.text
    step = step.json()
    assert step["kind"] == "template" and step["templateVersion"] == 1 and step["order"] == 1

    e = _wait(c, c.post(f"{B}/pipelines/{pl['id']}/transformations/run").json()["id"])
    assert e["status"] == "succeeded", e
    assert e["transforms"][0]["status"] == "succeeded" and e["transforms"][0]["rows"] == 2
    with db.cursor() as cur:
        cur.execute("SELECT company_code, group_company_name FROM t_bi.company_master ORDER BY 1")
        assert cur.fetchall() == [("1000", "Picfare Group"), ("2000", "Picfare Group")]

    # a duplicate unique key fails the step and keeps the previous report table
    with db.cursor() as cur:
        cur.execute("INSERT INTO t_stg.stg_sap_masters_t001 (mandt,bukrs,butxt,rcomp,waers) VALUES "
                    "('500','1000','Dup','G1','UGX')")
    e = _wait(c, c.post(f"{B}/pipelines/{pl['id']}/transformations/run").json()["id"])
    assert e["status"] == "failed" and e["error"]["code"] == "TRANSFORM_FAILED"
    assert "repeated" in e["transforms"][0]["error"]
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM t_bi.company_master")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT count(*) FROM pg_class WHERE relname = 'company_master__build'")
        assert cur.fetchone()[0] == 0
    assert c.get(f"{B}/transformations/{step['id']}").json()["lastRun"]["status"] == "failed"


@pg
def test_view_mode_params_and_missing_tables(setup, db):
    c, _, pl = setup
    sql = "SELECT bukrs AS company_code, butxt FROM {{T001}} WHERE mandt = {{client}}"
    chk = c.post(f"{B}/transformations/check", json={"pipelineId": pl["id"], "sql": sql}).json()
    assert not chk["ok"] and chk["issues"][0]["code"] == "PARAM_MISSING"
    s = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "Companies view", "sql": sql, "params": {"client": "500"},
        "output": {"schema": "t_bi", "table": "companies_v", "mode": "view"}}).json()
    e = _wait(c, c.post(f"{B}/pipelines/{pl['id']}/transformations/run").json()["id"])
    assert e["status"] == "succeeded", e
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM t_bi.companies_v")
        assert cur.fetchone()[0] == 2
    miss = c.post(f"{B}/transformations/check", json={"pipelineId": pl["id"], "sql": "SELECT * FROM {{MARA}}"}).json()
    assert miss["tables"][0]["status"] == "missing" and miss["issues"][0]["code"] == "TABLE_NOT_EXTRACTED"
    # column check against the real staging table
    bad = c.post(f"{B}/transformations/check", json={"pipelineId": pl["id"],
                                                      "sql": "SELECT t.bukrs, t.ktopl FROM {{T001}} t"}).json()
    assert bad["tables"][0]["columnsMissing"] == ["ktopl"]
    # history and versions
    s2 = c.put(f"{B}/transformations/{s['id']}", json={
        "name": "Companies view", "sql": sql + " ORDER BY 1", "params": {"client": "500"},
        "output": {"schema": "t_bi", "table": "companies_v", "mode": "view"}}).json()
    assert s2["version"] == 2 and s2["history"][0]["version"] == 1 and s2["kind"] == "sql"


@pg
def test_safety_rules(setup):
    c, _, pl = setup
    r = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "x", "sql": "SELECT 1", "output": {"schema": "sap_stg_hana", "table": "stg_sap_x"}})
    assert r.json()["error"]["code"] == "PROTECTED_NAME"
    r = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "x", "sql": "SELECT 1", "output": {"schema": "sap_stg_hana", "table": "sap_hana_metadata"}})
    assert r.json()["error"]["code"] == "STAGING_TABLE"
    r = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "x", "sql": "DROP TABLE t_stg.stg_sap_masters_t001", "output": {"schema": "t_bi", "table": "x"}})
    assert r.json()["error"]["code"] == "NOT_A_SELECT"
    # preview is read-only even if a function tries to write
    pv = c.post(f"{B}/transformations/preview", json={
        "pipelineId": pl["id"], "sql": "SELECT nextval('x_seq')"})
    assert pv.status_code == 422
    c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "a", "sql": "SELECT 1 AS x", "output": {"schema": "t_bi", "table": "a"}})
    dup = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "b", "sql": "SELECT 1 AS x", "output": {"schema": "t_bi", "table": "a"}})
    assert dup.json()["error"]["code"] == "OUTPUT_IN_USE"


@pg
def test_report_tables_in_the_staging_schema(setup, db):
    """The staging schema is allowed; staging tables and objects the portal did not build are never replaced."""
    c, _, pl = setup
    tpl = c.get(f"{B}/sql-templates/tpl_company_master").json()
    clash = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "bad", "sql": tpl["sql"], "output": {"schema": "t_stg", "table": "stg_sap_masters_t001"}})
    assert clash.status_code == 422 and clash.json()["error"]["code"] == "PROTECTED_NAME"
    clash = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "bad", "sql": "SELECT 1 AS x", "output": {"schema": "t_stg", "table": "portal_load_state"}})
    assert clash.status_code == 409 and clash.json()["error"]["code"] == "STAGING_TABLE"

    step = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "Company master", "sql": tpl["sql"], "templateId": tpl["id"],
        "output": {"schema": "t_stg", "table": "company_master", "mode": "table", "uniqueKey": ["company_code"]}})
    assert step.status_code == 201, step.text
    view = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "Company view", "sql": tpl["sql"], "output": {"schema": "t_stg", "table": "company_v", "mode": "view"}})
    assert view.status_code == 201, view.text
    for _ in range(2):                                    # the second run replaces the portal's own objects
        e = _wait(c, c.post(f"{B}/pipelines/{pl['id']}/transformations/run").json()["id"])
        assert e["status"] == "succeeded", e
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM t_stg.company_master")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT count(*) FROM t_stg.company_v")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT count(*) FROM t_stg.stg_sap_masters_t001")     # staging untouched
        assert cur.fetchone()[0] == 2
        # a table someone else made in the staging schema is never dropped
        cur.execute("CREATE TABLE t_stg.old_report (a int); INSERT INTO t_stg.old_report VALUES (7)")
    other = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "Over old", "sql": "SELECT 1 AS a", "output": {"schema": "t_stg", "table": "old_report"}})
    assert other.status_code == 201
    e = _wait(c, c.post(f"{B}/pipelines/{pl['id']}/transformations/run").json()["id"])
    assert e["status"] == "failed"
    assert any("not built by the portal" in (t.get("error") or "") for t in e["transforms"]), e["transforms"]
    with db.cursor() as cur:
        cur.execute("SELECT a FROM t_stg.old_report")
        assert cur.fetchall() == [(7,)]


_SHIPPED_DIR = __import__("pathlib").Path(__file__).resolve().parents[1] / "portal_api" / "sql_templates"
_SHIPPED = __import__("json").loads((_SHIPPED_DIR / "templates.json").read_text(encoding="utf-8"))


def test_every_shipped_template_is_a_valid_placeholder_select():
    """The PICFARE query library (ECC + HANA): one SELECT each, staging names replaced by {{TABLE}} placeholders,
    parameters declared, unique ids and output tables."""
    from portal_api.services import sqltext
    ids, outs = set(), set()
    for spec in _SHIPPED:
        sql = (_SHIPPED_DIR / spec["file"]).read_text(encoding="utf-8")
        assert sqltext.check_select(sql) == [], spec["id"]
        tables, params = sqltext.placeholders(sql)
        assert tables, spec["id"]
        assert sorted(params) == sorted(p["name"] for p in spec["params"]), spec["id"]
        body = sqltext.strip_comments_only(sql)
        assert "stg_sap_" not in body and "SAP_" not in body.replace("SAP_TABLE", ""), spec["id"]   # no hardcoded staging
        assert spec["id"] not in ids and spec["outputTable"] not in outs
        ids.add(spec["id"]); outs.add(spec["outputTable"])
        assert set(spec["systems"]) <= {"ECC", "HANA"} and spec["module"]


def _login(c, user, pw):
    c.post(f"{B}/auth/logout")
    assert c.post(f"{B}/auth/login", json={"username": user, "password": pw}).status_code == 200


def _user(c, name, role="user", perms=None):
    body = {"username": name, "displayName": name.title(), "role": role, "active": True,
            "password": "Passw0rd1", "mustChangePassword": False}
    if perms:
        body["permissions"] = perms
    r = c.post(f"{B}/admin/users", json=body)
    assert r.status_code == 201, r.text
    return r.json()


@pg
def test_permissions_and_activity(setup):
    c, _, pl = setup
    _user(c, "viewer")
    tpl_body = {"name": "Mine", "module": "Masters", "sql": "SELECT * FROM {{T001}}"}
    t = c.post(f"{B}/sql-templates", json=tpl_body).json()
    assert t["tables"] == [{"name": "T001", "columns": [], "star": True}] and t["kind"] == "custom"
    _login(c, "viewer", "Passw0rd1")
    seen = c.get(f"{B}/sql-templates").json()
    assert len(seen) == len(_SHIPPED) and all(x["kind"] == "predefined" for x in seen)   # admin's is private
    assert c.post(f"{B}/sql-templates", json=tpl_body).status_code == 403     # view-only user cannot create
    assert c.post(f"{B}/transformations/preview", json={"pipelineId": pl["id"], "sql": "SELECT 1"}).status_code == 403
    assert c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "x", "sql": "SELECT 1", "output": {"table": "x"}}).status_code == 403
    _login(c, "admin", "Admin1234")
    acts = [a["action"] for a in c.get(f"{B}/admin/activity", params={"limit": 50}).json()["items"]]
    assert "template.created" in acts and "permission.denied" in acts


@pg
def test_predefined_are_read_only_and_custom_templates_are_private(setup):
    c, _, pl = setup
    perms = {"create": True, "alter": True, "delete": False, "execute": False}
    anna = _user(c, "anna", perms=perms)
    _user(c, "ben", perms=perms)
    base = c.get(f"{B}/sql-templates/tpl_company_master").json()
    assert base["kind"] == "predefined" and base["canEdit"] is False

    # predefined: read-only, even for an admin
    r = c.put(f"{B}/sql-templates/tpl_company_master", json={"name": base["name"], "sql": "SELECT 1 AS x"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "PREDEFINED_READ_ONLY"
    assert c.delete(f"{B}/sql-templates/tpl_company_master").status_code == 403

    # anna duplicates it: an unchanged copy is refused, a changed one is hers
    _login(c, "anna", "Passw0rd1")
    copy = {"name": "Company master – plant view", "module": "Masters", "sql": base["sql"],
            "baseTemplateId": base["id"], "clientId": pl["clientId"]}
    r = c.post(f"{B}/sql-templates", json=copy)
    assert r.status_code == 422 and r.json()["error"]["code"] == "SAME_AS_BASE"
    r = c.post(f"{B}/sql-templates", json=dict(copy, name=base["name"], sql=base["sql"].rstrip().rstrip(";") + "\n-- x\nLIMIT 10"))
    assert r.json()["error"]["code"] == "NAME_IN_USE"
    mine = c.post(f"{B}/sql-templates", json=dict(copy, sql=base["sql"].rstrip().rstrip(";") + "\nLIMIT 10")).json()
    assert mine["kind"] == "custom" and mine["ownerName"] == "anna" and mine["baseTemplateId"] == base["id"]
    assert mine["baseName"] == base["name"] and mine["clientName"] and mine["canEdit"] and mine["mine"]
    upd = c.put(f"{B}/sql-templates/{mine['id']}", json=dict(copy, sql="SELECT bukrs FROM {{T001}}")).json()
    assert upd["version"] == 2

    # ben cannot see it
    _login(c, "ben", "Passw0rd1")
    assert mine["id"] not in [t["id"] for t in c.get(f"{B}/sql-templates").json()]
    assert c.get(f"{B}/sql-templates/{mine['id']}").status_code == 404
    assert c.post(f"{B}/sql-templates/{mine['id']}/sharing", json={"everyone": True}).status_code == 405
    assert c.put(f"{B}/sql-templates/{mine['id']}/sharing", json={"everyone": True}).status_code == 403

    # the admin sees all custom templates, filters by owner/client and shares with ben
    _login(c, "admin", "Admin1234")
    allt = c.get(f"{B}/sql-templates").json()
    assert mine["id"] in [t["id"] for t in allt]
    assert [t["id"] for t in c.get(f"{B}/sql-templates", params={"owner": anna["id"]}).json()] == [mine["id"]]
    assert mine["id"] in [t["id"] for t in c.get(f"{B}/sql-templates", params={"clientId": pl["clientId"]}).json()]
    ben_id = next(u["id"] for u in c.get(f"{B}/admin/users").json() if u["username"] == "ben")
    sh = c.put(f"{B}/sql-templates/{mine['id']}/sharing", json={"userIds": [ben_id]}).json()
    assert sh["sharedWith"] == [ben_id] and sh["sharedWithAll"] is False

    # ben now sees and uses it, but cannot change it; his duplicate still points at the predefined base
    _login(c, "ben", "Passw0rd1")
    shared = c.get(f"{B}/sql-templates/{mine['id']}").json()
    assert shared["sharedToMe"] and not shared["canEdit"]
    assert c.put(f"{B}/sql-templates/{mine['id']}", json=dict(copy, sql="SELECT 2 AS y")).status_code == 403
    assert c.delete(f"{B}/sql-templates/{mine['id']}").status_code == 403
    r = c.post(f"{B}/sql-templates", json={"name": "Ben's copy", "sql": shared["sql"], "baseTemplateId": shared["id"]})
    assert r.json()["error"]["code"] == "SAME_AS_BASE"
    bens = c.post(f"{B}/sql-templates", json={"name": "Ben's copy", "sql": "SELECT butxt FROM {{T001}}",
                                               "baseTemplateId": shared["id"]}).json()
    assert bens["baseTemplateId"] == base["id"] and bens["copiedFromId"] == mine["id"]

    # steps keep their copy and see when the template moves on
    _login(c, "anna", "Passw0rd1")
    st = c.post(f"{B}/pipelines/{pl['id']}/transformations", json={
        "name": "plant view", "sql": upd["sql"], "templateId": mine["id"], "output": {"schema": "t_bi", "table": "pv"}}).json()
    assert st["templateVersion"] == 2
    c.put(f"{B}/sql-templates/{mine['id']}", json=dict(copy, sql="SELECT bukrs, butxt FROM {{T001}}"))
    row = next(s for s in c.get(f"{B}/pipelines/{pl['id']}/transformations").json() if s["id"] == st["id"])
    assert row["templateLatestVersion"] == 3 and row["templateVersion"] == 2 and row["sql"] == upd["sql"]
    c.delete(f"{B}/sql-templates/{mine['id']}")
    assert c.get(f"{B}/transformations/{st['id']}").json()["templateDeleted"] is True

    _login(c, "admin", "Admin1234")
    acts = [a["action"] for a in c.get(f"{B}/admin/activity", params={"limit": 80}).json()["items"]]
    assert "template.shared" in acts and "template.deleted" in acts


def test_predefined_sync_keeps_old_admin_edits_as_custom(tmp_path):
    """Upgrade path: a built-in template an admin edited (old portal) becomes predefined again from the file; the
    admin's version is kept as that admin's custom copy. Admin-made templates become their creator's."""
    from pathlib import Path
    from portal_api.repository.json_store import JsonRepository
    from portal_api.services.transforms import TransformService, NoSqlGateway
    repo = JsonRepository(tmp_path / "store.json")
    repo.insert("users", {"id": "usr_a", "username": "admin", "role": "admin"})
    svc = TransformService(repo, NoSqlGateway(), pg_params=lambda c: {}, staging_schemas=["sap_stg_hana"],
                           report_schema={"HANA": "bi_hana"}, registry_columns=lambda s, t: None)
    seed = Path(__file__).resolve().parents[1] / "portal_api" / "sql_templates"
    repo.insert("sqlTemplates", {"id": "tpl_company_master", "name": "Company master", "sql": "SELECT 1 AS old",
                                 "builtIn": True, "version": 2, "updatedBy": "admin", "params": [], "tables": []})
    repo.insert("sqlTemplates", {"id": "tpl_x", "name": "Admin's own", "sql": "SELECT 2 AS y", "builtIn": False,
                                 "version": 1, "createdBy": "admin", "params": [], "tables": []})
    svc.seed_templates(seed)
    t = repo.get("sqlTemplates", "tpl_company_master")
    assert t["kind"] == "predefined" and "old" not in t["sql"] and t["version"] == 3
    kept = repo.find_one("sqlTemplates", lambda x: x.get("name") == "Company master (edited copy)")
    assert kept and kept["kind"] == "custom" and kept["ownerId"] == "usr_a" and kept["sql"] == "SELECT 1 AS old"
    own = repo.get("sqlTemplates", "tpl_x")
    assert own["kind"] == "custom" and own["ownerId"] == "usr_a"
    assert svc.seed_templates(seed) == 0                                     # second start: nothing changes
    assert len([x for x in repo.list("sqlTemplates") if x["kind"] == "predefined"]) == len(_SHIPPED)


@pg
def test_extraction_then_transformations_in_one_run(setup, db):
    """Run now on a second pipeline: fake SAP extraction of T000 (dry run, writes nothing), then a step that reads
    T001 from the first pipeline's staging (same client, system and target)."""
    c, _, pl = setup
    body = c.get(f"{B}/pipelines/{pl['id']}").json()
    t000 = dict(body["tables"][0], sapTable="T000", selectedColumns=["MTEXT"], targetTable="stg_sap_clients_t000")
    p2 = c.post(f"{B}/pipelines", params={"activate": "true"}, json={
        **{k: body[k] for k in ("clientId", "module", "description", "source", "target", "selection", "schedule")},
        "name": "Clients", "tcode": "", "tables": [t000]})
    assert p2.status_code == 201 and p2.json()["status"] == "active", p2.text
    p2 = p2.json()
    c.post(f"{B}/pipelines/{p2['id']}/transformations", json={
        "name": "Companies", "sql": "SELECT bukrs AS company_code FROM {{T001}}",
        "output": {"schema": "t_bi", "table": "companies"}})
    staging = c.get(f"{B}/pipelines/{p2['id']}/staging").json()
    assert [(s["sapTable"], s["own"]) for s in staging] == [("T000", True), ("T001", False), ("T880", False)]
    e = c.post(f"{B}/pipelines/{p2['id']}/executions")
    assert e.status_code == 200, e.text
    e = _wait(c, e.json()["id"], 90)
    assert e["status"] == "succeeded", e
    assert [t["status"] for t in e["tables"]] == ["succeeded"]
    assert e["transforms"][0]["status"] == "succeeded" and e["transforms"][0]["rows"] == 2
    logs = [l["message"] for l in c.get(f"{B}/logs", params={"executionId": e["id"]}).json()]
    assert any("Transformations SUCCEEDED" in m for m in logs)


def test_report_names_and_pipeline_filters(setup):
    c, _, pl = setup
    coois = c.get(f"{B}/sql-templates/tpl_coois_ecc").json()
    assert coois["report"] == "COOIS – production orders"
    assert coois["pipelineFilters"][0]["field"] == "AUTYP" and coois["pipelineFilters"][0]["values"] == ["10"]
    # a custom copy inherits the filters (only for tables it still reads) and is its own report
    sql = coois["sql"].rstrip().rstrip(";") + "\nLIMIT 10"
    mine = c.post(f"{B}/sql-templates", json={"name": "COOIS – plant 1101", "module": "Production", "sql": sql,
                                               "baseTemplateId": coois["id"], "systems": ["ECC"]}).json()
    assert mine["report"] == "COOIS – plant 1101" and mine["pipelineFilters"] == coois["pipelineFilters"]
    upd = c.put(f"{B}/sql-templates/{mine['id']}", json={"name": mine["name"], "sql": "SELECT matnr FROM {{MAKT}}"}).json()
    assert upd["pipelineFilters"] == []
    r = c.post(f"{B}/sql-templates", json={"name": "Bad filter", "sql": "SELECT matnr FROM {{MAKT}}",
                                            "pipelineFilters": [{"table": "AUFK", "field": "AUTYP", "values": ["10"]}]})
    assert r.status_code == 422

    # the pipeline remembers its report; validation warns about the template's needs
    body = {k: v for k, v in pl.items() if k not in ("id", "status", "version", "createdAt", "updatedAt", "lastExecution")}
    body.update(report=coois["report"], templateId=coois["id"])
    r = c.post(f"{B}/pipelines/validate", json={"pipeline": body, "pipelineId": pl["id"]}).json()
    assert any("COOIS – production orders" in i["message"] for i in r["issues"])
