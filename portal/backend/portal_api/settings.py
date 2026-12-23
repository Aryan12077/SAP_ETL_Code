"""Runtime settings for the portal API.

Everything is read from environment variables (and from the PICFARE `.env`,
which `connections.py` already uses). Nothing secret is stored here.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent          # portal/backend
DEFAULT_PICFARE_ROOT = BACKEND_DIR.parent.parent              # PICFARE FINAL (portal/backend/../..)


def _bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    picfare_root: Path
    data_dir: Path
    catalogue_path: Path
    #: "real" talks to SAP/PostgreSQL; "fake" uses in-process stand-ins (demo / tests)
    gateway_mode: str
    #: seed a client and the ECC/HANA/PostgreSQL connections from the PICFARE .env on first start
    seed_from_env: bool
    metadata_cache_hours: int
    cors_origins: list[str]
    keyring_service: str
    #: metadata registry filled by PICFARE/sap_metadata_extraction.py (same schemas as connections.get_postgres_schema)
    registry_schemas: dict = None  # type: ignore[assignment]
    session_hours: int = 12
    #: trust X-Forwarded-For from these peers (the Vite dev proxy runs on the same machine)
    trusted_proxies: tuple = ("127.0.0.1", "::1")
    #: where transformation steps write their report tables, per SAP system
    report_schemas: dict = None  # type: ignore[assignment]
    #: "psycopg2" runs transformation SQL on the pipeline's PostgreSQL target; "none" = demo without a database
    sql_gateway: str = "psycopg2"
    #: start the built-in scheduler thread with the API (off in tests; PORTAL_SCHEDULER=0 to turn off)
    scheduler: bool = False
    #: where the portal keeps its records: "json" (data/portal_store.json) or "postgres" (db/portal_database)
    store: str = "json"

    @property
    def store_path(self) -> Path:
        return self.data_dir / "portal_store.json"

    @property
    def env_file(self) -> Path:
        return self.picfare_root / ".env"


def load_settings() -> Settings:
    root = Path(os.getenv("PICFARE_ROOT", str(DEFAULT_PICFARE_ROOT))).resolve()

    # Load the PICFARE .env (SAP_*, HANA_*, PG_*, RFC_SDK_PATH ...) without overriding real env vars.
    env_file = root / ".env"
    if env_file.exists():
        try:
            from dotenv import load_dotenv
            load_dotenv(env_file, override=False)
        except ImportError:  # python-dotenv is in PICFARE requirements.txt; tolerate its absence
            pass

    data_dir = Path(os.getenv("PORTAL_DATA_DIR", str(BACKEND_DIR / "data"))).resolve()
    cors = os.getenv("PORTAL_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    return Settings(
        picfare_root=root,
        data_dir=data_dir,
        catalogue_path=Path(os.getenv("PORTAL_CATALOGUE", str(root / "sap_tables_by_module.yaml"))),
        gateway_mode=os.getenv("PORTAL_GATEWAY_MODE", "real").strip().lower(),
        seed_from_env=_bool("PORTAL_SEED_FROM_ENV", True),
        metadata_cache_hours=int(os.getenv("PORTAL_METADATA_CACHE_HOURS", "24")),
        cors_origins=[o.strip() for o in cors.split(",") if o.strip()],
        keyring_service=os.getenv("PORTAL_KEYRING_SERVICE", "PICFARE-Portal"),
        registry_schemas={
            "ECC": (os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc"), os.getenv("PORTAL_REGISTRY_TABLE_ECC", "sap_ecc_metadata")),
            "HANA": (os.getenv("STAGING_SCHEMA_HANA", "sap_stg_hana"), os.getenv("PORTAL_REGISTRY_TABLE_HANA", "sap_hana_metadata")),
        },
        session_hours=int(os.getenv("PORTAL_SESSION_HOURS", "12")),
        report_schemas={"ECC": os.getenv("PORTAL_REPORT_SCHEMA_ECC", "bi_ecc"),
                        "HANA": os.getenv("PORTAL_REPORT_SCHEMA_HANA", "bi_hana")},
        sql_gateway=os.getenv("PORTAL_SQL_GATEWAY",
                              "none" if os.getenv("PORTAL_GATEWAY_MODE", "real").strip().lower() == "fake"
                              else "psycopg2").strip().lower(),
        scheduler=_bool("PORTAL_SCHEDULER", True),
        store=(os.getenv("PORTAL_STORE") or "json").strip().lower(),
        trusted_proxies=tuple(p.strip() for p in os.getenv("PORTAL_TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if p.strip()),
    )
