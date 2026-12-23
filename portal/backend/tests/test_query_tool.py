"""SAP Query Tool: /query-tool/connections and /query-tool/run (check + preview) through the real tool script,
against the extractor's demo SAP (fake gateway mode). Preview needs a PostgreSQL database: set TEST_PG_DSN."""
import os
from pathlib import Path

import pytest

from conftest import PICFARE_ROOT, setup_admin
from test_auth import _activity, _login, _user

B = "/api/v1"
TOOL = PICFARE_ROOT / "sap_sql_query_preview.py"
pytestmark = pytest.mark.skipif(not TOOL.exists(), reason=f"{TOOL} not found (set TEST_PICFARE_ROOT)")

SQL = """
-- orders with their material text (demo SAP tables)
SELECT a.aufnr, a.werks, p.matnr, m.maktx
FROM {{AUFK}} a
JOIN {{AFPO}} p ON p.aufnr = a.aufnr
LEFT JOIN {{MAKT}} m ON m.matnr = p.matnr AND m.spras = {{language}}
WHERE a.autyp = '10'
ORDER BY a.aufnr
"""


def _pg_env(monkeypatch):
    dsn = dict(x.split("=", 1) for x in os.getenv("TEST_PG_DSN", "").split())
    if not dsn:
        pytest.skip("set TEST_PG_DSN for the preview tests")
    monkeypatch.setenv("PG_HOST", dsn.get("host", "localhost"))
    monkeypatch.setenv("PG_PORT", dsn.get("port", "5432"))
    monkeypatch.setenv("PG_DATABASE", dsn["dbname"])
    monkeypatch.setenv("PG_USER", dsn["user"])
    monkeypatch.setenv("PG_PASSWORD", dsn.get("password", ""))


@pytest.fixture
def qt(make_client, monkeypatch):
    _pg_env(monkeypatch)
    c, p, _kr = make_client()
    with c:
        setup_admin(c)
        conns = c.get(f"{B}/query-tool/connections").json()
        hana = next(s for s in conns["sap"] if s["systemType"] == "HANA")
        yield c, p, hana["id"]


def test_connections_list(qt):
    c, _p, _sid = qt
    r = c.get(f"{B}/query-tool/connections").json()
    assert r["toolAvailable"] and r["simulated"]
    assert {s["systemType"] for s in r["sap"]} == {"ECC", "HANA"} and r["postgres"]


def test_check_reads_no_data(qt):
    c, _p, sid = qt
    r = c.post(f"{B}/query-tool/run", json={"sapConnectionId": sid, "sql": SQL, "mode": "check"}).json()
    assert r["status"] == "planned", r
    tables = {t["sapTable"]: t for t in r["tables"]}
    assert tables["AFPO"]["chains"][0]["parentTable"] == "AUFK" and tables["AUFK"]["rowsRead"] == 0
    assert "AUTYP = '10'" in [f["condition"] for f in tables["AUFK"]["filters"]]
    assert "FROM {{AUFK}} a" in r["templateSql"] and "{{language}}" in r["templateSql"]
    assert r["templateTables"] == ["AUFK", "AFPO", "MAKT"]


def test_preview_runs_query_and_is_logged(qt):
    c, _p, sid = qt
    r = c.post(f"{B}/query-tool/run", json={"sapConnectionId": sid, "sql": SQL, "mode": "preview", "rows": 5,
                                            "sampleRows": 20, "plants": ["1101"]}).json()
    assert r["status"] == "ok", r.get("error")
    assert r["result"]["columns"] == ["aufnr", "werks", "matnr", "maktx"]
    assert 0 < len(r["result"]["rows"]) <= 5 and all(row[1] == "1101" for row in r["result"]["rows"])
    assert r["connection"]["sapName"] and r["connection"]["pgName"]
    act = _activity(c, action="querytool.preview")["items"]
    assert act and act[0]["details"]["tables"]["AUFK"] > 0 and act[0]["outcome"] == "success"
    assert not list((Path(_p.settings.data_dir) / "query_tool").glob("*")), "temp files left behind"


def test_query_errors_come_back_as_report(qt):
    c, _p, sid = qt
    r = c.post(f"{B}/query-tool/run", json={"sapConnectionId": sid, "mode": "check",
                                            "sql": "SELECT a.nope FROM {{AUFK}} a"}).json()
    assert r["status"] == "error" and r["error"]["code"] == "COLUMN_NOT_IN_SAP" and "NOPE" in r["error"]["message"]
    r = c.post(f"{B}/query-tool/run", json={"sapConnectionId": sid, "mode": "check", "sql": "DELETE FROM x"}).json()
    assert r["error"]["code"] == "NOT_A_SELECT"


def test_input_validation(qt):
    c, _p, sid = qt
    assert c.post(f"{B}/query-tool/run", json={"sapConnectionId": sid, "sql": "SELECT 1", "rows": 0}).status_code == 422
    bad = {"sapConnectionId": sid, "sql": "SELECT 1", "companyCodes": ["1000'; --"]}
    assert c.post(f"{B}/query-tool/run", json=bad).status_code == 422
    assert c.post(f"{B}/query-tool/run", json={"sapConnectionId": "sap_x", "sql": "SELECT 1"}).status_code == 404


def test_preview_needs_execute_permission(qt):
    c, _p, sid = qt
    _user(c, "viewer", "user")
    _login(c, "viewer", "Passw0rd1")
    r = c.post(f"{B}/query-tool/run", json={"sapConnectionId": sid, "sql": SQL, "mode": "preview"})
    assert r.status_code == 403 and "execute" in r.json()["error"]["message"]
    assert c.post(f"{B}/query-tool/run", json={"sapConnectionId": sid, "sql": SQL, "mode": "check"}).status_code == 403
