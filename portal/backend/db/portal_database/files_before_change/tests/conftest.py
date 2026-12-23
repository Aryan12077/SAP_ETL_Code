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


@pytest.fixture
def make_client(tmp_path, env):
    def _make(seed=True):
        s = Settings(picfare_root=PICFARE_ROOT, data_dir=tmp_path / "data", catalogue_path=CATALOGUE,
                     gateway_mode="fake", seed_from_env=seed, metadata_cache_hours=24,
                     cors_origins=[], keyring_service="test", trusted_proxies=("testclient", "127.0.0.1"))
        kr = MemoryKeyring()
        p = Portal(s, secrets=SecretStore("test", backend=kr))
        app = create_app(p)
        return TestClient(app), p, kr
    return _make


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
