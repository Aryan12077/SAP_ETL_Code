import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # PICFARE root (holds the extractor package)

# A throw-away PostgreSQL database. Example: set TEST_PG_DSN=host=localhost port=5432 dbname=test user=postgres password=...
DSN = os.getenv("TEST_PG_DSN", "host=/tmp port=5433 dbname=extractor_test user=postgres")


def _pg_params():
    params = dict(p.split("=", 1) for p in DSN.split())
    if "port" in params:
        params["port"] = int(params["port"])
    return params


@pytest.fixture(scope="session")
def pg_params():
    psycopg2 = pytest.importorskip("psycopg2")
    try:
        psycopg2.connect(connect_timeout=3, **_pg_params()).close()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"PostgreSQL test database not reachable ({exc}); set TEST_PG_DSN")
    return _pg_params()


@pytest.fixture
def schema(pg_params):
    import psycopg2
    name = f"stg_test_{uuid.uuid4().hex[:8]}"
    yield name
    conn = psycopg2.connect(**pg_params)
    conn.autocommit = True
    conn.cursor().execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')
    conn.close()


@pytest.fixture
def query(pg_params):
    import psycopg2

    def q(sql, args=None):
        conn = psycopg2.connect(**pg_params)
        try:
            cur = conn.cursor()
            cur.execute(sql, args)
            rows = cur.fetchall() if cur.description else None
            conn.commit()
            return rows
        finally:
            conn.close()
    return q


@pytest.fixture
def registry(pg_params, query):
    """sap_hana_metadata as created by sap_metadata_extraction.py, filled from the demo SAP's data dictionary."""
    import psycopg2
    from psycopg2 import extras
    from extractor.fake_sap import SCHEMA
    name = f"reg_test_{uuid.uuid4().hex[:8]}"
    query(f'''CREATE SCHEMA "{name}";
        CREATE TABLE "{name}".sap_hana_metadata (
            id SERIAL PRIMARY KEY, sap_table_name VARCHAR(30) NOT NULL, sap_table_desc VARCHAR(255),
            sap_table_class VARCHAR(10), sap_field_name VARCHAR(30) NOT NULL, sap_position SMALLINT,
            sap_keyflag CHAR(1), sap_inttype CHAR(1), sap_intlen INTEGER, sap_datatype VARCHAR(10),
            sap_length INTEGER, sap_decimals SMALLINT, sap_data_element VARCHAR(30), sap_domain VARCHAR(30),
            field_business_name VARCHAR(255), source_connection_id VARCHAR(50) NOT NULL,
            sap_system_type VARCHAR(10) NOT NULL, sap_language VARCHAR(2) NOT NULL DEFAULT 'E',
            metadata_sync_ts TIMESTAMPTZ, is_active BOOLEAN NOT NULL DEFAULT TRUE, metadata_hash CHAR(64),
            first_discovered_at TIMESTAMPTZ NOT NULL DEFAULT now(), last_updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (source_connection_id, sap_table_name, sap_field_name, sap_language))''')
    rows = []
    for t, fields in SCHEMA.items():
        if t == "DD03L":
            continue
        for pos, (f, key, typ, ln, dec) in enumerate(fields, 1):
            rows.append((t, f, pos, "X" if key else None, typ, ln, dec, "HANA", "HANA", "EN"))
    conn = psycopg2.connect(**pg_params)
    extras.execute_values(conn.cursor(),
                          f'INSERT INTO "{name}".sap_hana_metadata (sap_table_name, sap_field_name, sap_position, '
                          'sap_keyflag, sap_datatype, sap_length, sap_decimals, source_connection_id, sap_system_type, '
                          'sap_language) VALUES %s', rows)
    conn.commit()
    conn.close()
    yield name
    query(f'DROP SCHEMA "{name}" CASCADE')


@pytest.fixture(autouse=True)
def _use_registry(request):
    """Engine tests read metadata from a real registry table in PostgreSQL, as in production."""
    from extractor.tests import test_extractor
    if "registry" in request.fixturenames:
        test_extractor.REGISTRY["schema"] = request.getfixturevalue("registry")
    yield
    test_extractor.REGISTRY.clear()
