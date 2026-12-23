"""T-code registry against a real PostgreSQL, filled by the user's own sap_tcode_extractor.py
(its CREATE TABLE and its UPSERT), then read through the portal service.

Needs TEST_PG_DSN (e.g. "host=/tmp port=5433 dbname=eva user=postgres") and PICFARE/sap_tcode_extractor.py."""
from __future__ import annotations

import importlib.util
import os
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

from conftest import PICFARE_ROOT

psycopg2 = pytest.importorskip("psycopg2")
DSN = os.getenv("TEST_PG_DSN")
SCRIPT = PICFARE_ROOT / "sap_tcode_extractor.py"
pytestmark = pytest.mark.skipif(not DSN or not SCRIPT.exists(), reason="needs TEST_PG_DSN and sap_tcode_extractor.py")


def _load_script():
    """Import sap_tcode_extractor.py without SAP: stub connections / pyrfc (only the registry class is used)."""
    sys.modules["connections"] = (types.SimpleNamespace(
        get_postgres_connection=None, get_sap_connection=None,
        get_postgres_schema=lambda s: {"ECC": "t_stg_ecc", "HANA": "t_stg_hana"}[s]))
    sys.modules.setdefault("pyrfc", types.SimpleNamespace(ABAPApplicationError=Exception, ABAPRuntimeError=Exception,
                                                          CommunicationError=Exception))
    spec = importlib.util.spec_from_file_location("user_tcode_extractor", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rec(mod, system, tcode, desc, prog, lang="EN", src=None):
    r = {"tcode": tcode, "program": prog, "screen": "1000", "info": None, "description": desc,
         "source_connection_id": src or system, "sap_system_type": system, "sap_language": lang}
    r["metadata_hash"] = mod.compute_metadata_hash(r)
    return r


@pytest.fixture
def registry(monkeypatch):
    mod = _load_script()
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS t_stg_ecc CASCADE; DROP SCHEMA IF EXISTS t_stg_hana CASCADE")
        t0 = datetime.now(timezone.utc) - timedelta(days=1)
        for system, rows in {
            "ECC": [("IW38", "Change PM Orders", "RIAUFK20"), ("IW39", "Display PM Orders", "RIAUFK20"),
                    ("XK03", "Display Vendor (Centrally)", "SAPMF02K"), ("S_ALR_87012357", "Advance Return for Tax", "RFUMSV00"),
                    ("ZMM_STOCK", "Stock ageing", "ZMM_STOCK_AGE"), ("SE16N", "General Table Display", "SAPLSE16N"),
                    ("OLDTC", "Removed later", "RXOLD")],
            "HANA": [("IW38", "Change PM Orders", "RIAUFK20"), ("IW39", "Display PM Orders", "RIAUFK20"),
                     ("BP", "Maintain Business Partner", "SAPLBUS_LOCATOR"), ("SAP1", "No Description", None),
                     ("/SCWM/MON", "Warehouse Management Monitor", "/SCWM/R_MON")],
        }.items():
            reg = mod.TCodeRegistry(system)
            reg.ensure_registry(cur)
            reg.sync(cur, [_rec(mod, system, *r) for r in rows], system, "EN", t0)
        # a second, complete ECC sync without OLDTC deactivates it (the script's own rule)
        reg = mod.TCodeRegistry("ECC")
        keep = [_rec(mod, "ECC", t, d, p) for t, d, p in [("IW38", "Change PM Orders", "RIAUFK20"),
                ("IW39", "Display PM Orders", "RIAUFK20"), ("XK03", "Display Vendor (Centrally)", "SAPMF02K"),
                ("S_ALR_87012357", "Advance Return for Tax", "RFUMSV00"), ("ZMM_STOCK", "Stock ageing", "ZMM_STOCK_AGE"),
                ("SE16N", "General Table Display", "SAPLSE16N")]]
        reg.sync(cur, keep, "ECC", "EN", datetime.now(timezone.utc))
        # a German duplicate of IW39 must not create a second row in the search
        reg.sync(cur, [_rec(mod, "ECC", "IW39", "PM-Aufträge anzeigen", "RIAUFK20", lang="DE")], "ECC", "DE",
                 datetime.now(timezone.utc))
    params = psycopg2.extensions.parse_dsn(DSN)
    for k, e in (("host", "PG_HOST"), ("port", "PG_PORT"), ("dbname", "PG_DATABASE"), ("user", "PG_USER")):
        monkeypatch.setenv(e, str(params.get(k, "")))
    monkeypatch.setenv("PG_PASSWORD", params.get("password", ""))
    from portal_api.services.tcodes import PgTcodeGateway, TcodeService
    gw = PgTcodeGateway(PICFARE_ROOT, {"ECC": ("t_stg_ecc", "sap_ecc_tcode_metadata"),
                                       "HANA": ("t_stg_hana", "sap_hana_tcode_metadata")})
    svc = TcodeService(gw, lambda: [{"tcode": "IW39", "label": "PM orders (PICFARE)", "module": "Production & Maintenance",
                                     "source": "catalogue"}])
    yield svc, gw
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS t_stg_ecc CASCADE; DROP SCHEMA IF EXISTS t_stg_hana CASCADE")
    conn.close()


def test_search_merges_systems_and_ranks(registry):
    svc, _ = registry
    r = svc.search(q="iw3")
    assert r["source"] == "registry" and r["total"] == 2
    iw39 = next(i for i in r["items"] if i["tcode"] == "IW39")
    assert iw39["systems"] == ["ECC", "HANA"] and iw39["description"] == "Display PM Orders"   # English wins
    assert iw39["catalogue"]["module"] == "Production & Maintenance"
    assert svc.search(q="IW39")["items"][0]["tcode"] == "IW39"                                # exact first
    first = svc.search()["items"][0]
    assert first["tcode"] == "IW39"                                                          # pinned (catalogue) first


def test_filters_and_literal_underscore(registry):
    svc, _ = registry
    assert [i["tcode"] for i in svc.search(q="S_ALR")["items"]] == ["S_ALR_87012357"]
    assert svc.search(q="S%")["total"] == 0                                                   # % is literal
    assert {i["tcode"] for i in svc.search(q="", custom_only=True)["items"]} == {"ZMM_STOCK", "/SCWM/MON"}
    assert [i["tcode"] for i in svc.search(q="vendor", system="ECC")["items"]] == ["XK03"]
    assert svc.search(q="vendor", system="HANA")["total"] == 0
    assert svc.search(q="SAPLSE16N")["items"][0]["tcode"] == "SE16N"                           # by program
    assert svc.search(q="OLDTC")["total"] == 0                                                 # deactivated
    p2 = svc.search(q="", limit=3, offset=3)
    assert len(p2["items"]) == 3 and p2["total"] == 9


def test_lookup_summary_and_missing_table(registry):
    svc, gw = registry
    assert svc.lookup("bp", "HANA")["program"] == "SAPLBUS_LOCATOR"
    assert svc.lookup("BP", "ECC") is None
    st = svc.summary("ECC")
    assert st["tcodes"] == 6 and st["customTcodes"] == 1 and st["tcodeLastSync"]
    gw._loc["HANA"] = ("t_stg_hana", "does_not_exist")
    gw._avail = None
    r = svc.search(q="BP")
    assert r["systems"] == ["ECC"] and r["missing"][0]["system"] == "HANA" and r["total"] == 0
    gw._loc["ECC"] = ("t_stg_ecc", "nope")
    gw._avail = None
    r = svc.search(q="IW39")
    assert r["source"] == "catalogue" and r["error"]["code"] == "TCODE_REGISTRY_MISSING" and r["items"][0]["tcode"] == "IW39"
