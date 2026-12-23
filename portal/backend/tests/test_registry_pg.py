"""The metadata registry exactly as ECC/ECC_metadata_extraction.py and HANA/HANA_metadata_extraction.py create
and fill it (their DDL, record builder and UPSERT), read back by the portal and by the generic extractor."""
from __future__ import annotations

import importlib.util
import os
import sys
import types
from datetime import datetime, timezone

import pytest

from conftest import PICFARE_ROOT

psycopg2 = pytest.importorskip("psycopg2")
DSN = os.getenv("TEST_PG_DSN")


def _load(system):
    path = PICFARE_ROOT / system / f"{system}_metadata_extraction.py"
    if not DSN or not path.exists():
        pytest.skip("needs TEST_PG_DSN and the metadata extraction scripts")
    sys.modules["connections"] = types.SimpleNamespace(
        get_postgres_connection=None, get_sap_connection=None,
        get_postgres_schema=lambda s: {"ECC": "m_stg_ecc", "HANA": "m_stg_hana"}[s])
    sys.modules.setdefault("pyrfc", types.SimpleNamespace(ABAPApplicationError=Exception, ABAPRuntimeError=Exception,
                                                          CommunicationError=Exception))
    spec = importlib.util.spec_from_file_location(f"user_{system}_meta", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


AFKO = [  # FIELDNAME, POSITION, KEYFLAG, DATATYPE, LENG, DECIMALS, ROLLNAME, DOMNAME, COMPTYPE, text
    ("MANDT", "1", "X", "CLNT", "3", "0", "MANDT", "MANDT", "E", "Client"),
    ("AUFNR", "2", "X", "CHAR", "12", "0", "AUFNR", "AUFNR", "E", "Order Number"),
    ("GAMNG", "3", "", "QUAN", "13", "3", "GAMNG", "MENG13", "E", "Total order quantity"),
    ("GSTRP", "4", "", "DATS", "8", "0", "PM_ORDGSTRP", "DATUM", "E", "Basic start date"),
]


@pytest.mark.parametrize("system", ["ECC", "HANA"])
def test_registry_written_by_user_script_is_read_by_portal_and_extractor(system, monkeypatch):
    mod = _load(system)
    ex = object.__new__(mod.SAPMetadataExtractor)
    ex._source_id, ex._system, ex._language = system, system, "EN"
    recs = [ex._build_record("AFKO", {"FIELDNAME": f, "POSITION": pos, "KEYFLAG": key, "DATATYPE": typ, "LENG": leng,
                                      "DECIMALS": dec, "ROLLNAME": roll, "DOMNAME": dom, "COMPTYPE": ct},
                             "Order header data PP orders", "TRANSP", {"DDTEXT": txt, "SCRTEXT_L": txt}, "")
            for f, pos, key, typ, leng, dec, roll, dom, ct, txt in AFKO]
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    schema = {"ECC": "m_stg_ecc", "HANA": "m_stg_hana"}[system]
    table = f"sap_{system.lower()}_metadata"
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            reg = mod.MetadataRegistry(system)
            reg.ensure_registry(cur)
            reg.sync(cur, recs, system, ["AFKO"], "EN", datetime.now(timezone.utc))
        params = psycopg2.extensions.parse_dsn(DSN)
        for k, e in (("host", "PG_HOST"), ("port", "PG_PORT"), ("dbname", "PG_DATABASE"), ("user", "PG_USER")):
            monkeypatch.setenv(e, str(params.get(k, "")))
        monkeypatch.setenv("PG_PASSWORD", params.get("password", ""))

        from portal_api.services.registry import PgRegistryGateway
        gw = PgRegistryGateway(PICFARE_ROOT, {system: (schema, table)})
        assert gw.tables(system)[0]["name"] == "AFKO" and gw.tables(system)[0]["fields"] == 4
        cols = gw.columns(system, "AFKO")["columns"]
        assert [c["name"] for c in cols] == ["MANDT", "AUFNR", "GAMNG", "GSTRP"]
        assert [c["isKey"] for c in cols] == [True, True, False, False]
        assert cols[2]["decimals"] == 3 and cols[1]["description"] == "Order Number"

        sys.path.insert(0, str(PICFARE_ROOT))
        from extractor.extractor import RegistryMetadata
        rm = RegistryMetadata(schema, table, pg_params={"host": params.get("host"), "port": params.get("port"),
                                                        "dbname": params.get("dbname"), "user": params.get("user")})
        rm.prefetch(["AFKO"])
        cols = rm.columns(None, "AFKO")
        assert [c.name for c in cols if c.key] == ["MANDT", "AUFNR"] and cols[2].decimals == 3
    finally:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.close()
