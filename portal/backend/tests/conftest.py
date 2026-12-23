import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from portal_api.main import create_app  # noqa: E402
from portal_api.portal import Portal  # noqa: E402
from portal_api.secrets_store import SecretStore  # noqa: E402
from portal_api.settings import Settings  # noqa: E402

# portal/backend/tests -> PICFARE root (3 levels up) holds sap_tables_by_module.yaml
CATALOGUE = Path(os.getenv("TEST_CATALOGUE", str(Path(__file__).resolve().parents[3] / "sap_tables_by_module.yaml")))


class MemoryKeyring:
    def __init__(self):
        self.data = {}

    def set_password(self, service, user, pw):
        self.data[(service, user)] = pw

    def get_password(self, service, user):
        return self.data.get((service, user))

    def delete_password(self, service, user):
        self.data.pop((service, user), None)


ENV = {"SAP_ASHOST": "10.0.0.5", "SAP_SYSNR": "00", "SAP_CLIENT": "300", "SAP_USER": "RFC_ECC",
       "SAP_PASSWORD": "ecc-secret", "SAP_ROUTER": "/H/1.2.3.4/S/3299/H/",
       "HANA_ASHOST": "10.0.0.9", "HANA_SYSNR": "01", "HANA_CLIENT": "100", "HANA_USER": "RFC_S4",
       "HANA_PASSWD": "s4-secret",
       "PG_HOST": "localhost", "PG_PORT": "5432", "PG_DATABASE": "picfare", "PG_USER": "etl", "PG_PASSWORD": "pg-secret"}


@pytest.fixture
def env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    return ENV


# PICFARE root that holds the generic extractor package (portal/backend/tests -> 3 levels up)
PICFARE_ROOT = Path(os.getenv("TEST_PICFARE_ROOT", str(Path(__file__).resolve().parents[3])))


# ---- the portal's own database (db/portal_database). These need TEST_PG_DSN, a server where databases may be created;
# they use their own temporary databases only. TEST_STORE=postgres runs the whole suite on it instead of JSON.
SCHEMA_SQL = Path(__file__).resolve().parents[1] / "db" / "portal_database" / "01_portal_schema.sql"


@pytest.fixture(scope="session")
def portal_db_template():
    import psycopg2
    dsn = os.getenv("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN is not set")
    name = f"portal_test_{os.getpid()}"

    def admin(sql):
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        try:
            conn.cursor().execute(sql)
        finally:
            conn.close()
    admin(f"CREATE DATABASE {name}")
    conn = psycopg2.connect(dsn, dbname=name)
    conn.autocommit = True
    conn.cursor().execute(SCHEMA_SQL.read_text(encoding="utf-8"))
    conn.close()
    yield name, admin
    admin(f"DROP DATABASE {name}")


@pytest.fixture
def portal_db(portal_db_template):
    """A new, empty portal database: returns a function that connects to it."""
    import psycopg2
    template, admin = portal_db_template
    name = f"{template}_t"
    admin(f"CREATE DATABASE {name} TEMPLATE {template}")
    yield lambda: psycopg2.connect(os.environ["TEST_PG_DSN"], dbname=name)
    admin(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def make_client(tmp_path, env, request):
    repos = []

    def new_repo():
        if os.getenv("TEST_STORE", "json") != "postgres":
            return None
        from portal_api.repository.postgres_store import PostgresRepository
        while repos:                      # a second client in one test is the API started again
            repos.pop().close()
        repos.append(PostgresRepository(request.getfixturevalue("portal_db")))
        return repos[0]

    def _make(seed=True):
        s = Settings(picfare_root=PICFARE_ROOT, data_dir=tmp_path / "data", catalogue_path=CATALOGUE,
                     gateway_mode="fake", seed_from_env=seed, metadata_cache_hours=24,
                     cors_origins=[], keyring_service="test", trusted_proxies=("testclient", "127.0.0.1"))
        kr = MemoryKeyring()
        p = Portal(s, repo=new_repo(), secrets=SecretStore("test", backend=kr))
        app = create_app(p)
        return TestClient(app), p, kr
    yield _make
    for r in repos:
        r.close()


ADMIN = {"username": "admin", "displayName": "Portal Admin", "password": "Admin1234"}


def setup_admin(c):
    r = c.post("/api/v1/auth/setup", json=ADMIN)
    assert r.status_code == 200, r.text
    return r.json()["user"]


@pytest.fixture
def api(make_client):
    with make_client()[0] as c:
        setup_admin(c)
        yield c
