"""PostgreSQL target connection tests."""
from __future__ import annotations

import time
from typing import Any

from ..gateways.postgres import PgError, PgGateway
from .common import now

HINTS = {
    "COMMUNICATION_FAILURE": "Check the host and port, pg_hba.conf, the firewall, and that PostgreSQL listens on this address.",
    "AUTH_FAILED": "Check the user and password (pg_hba.conf method md5 / scram-sha-256).",
    "DATABASE_MISSING": "Check the database name.",
    "SSL_ERROR": "Try SSL mode 'prefer' or 'disable', or install the server certificate for 'verify-full'.",
    "DRIVER_UNAVAILABLE": "Start the API with the PICFARE venv (psycopg2) and check PG_BIN_PATH in the PICFARE .env.",
}


def pg_params(conn: dict, password: str | None) -> dict[str, Any]:
    p = {"host": conn.get("host"), "port": int(conn.get("port") or 5432), "dbname": conn.get("database"),
         "user": conn.get("user"), "sslmode": conn.get("sslMode") or "prefer"}
    if password:
        p["password"] = password
    return p


class PgService:
    def __init__(self, gateway: PgGateway, simulated: bool):
        self._gw = gateway
        self.simulated = simulated

    def test(self, conn: dict, password: str | None, schema: str | None, table_like: str | None = None) -> dict:
        base: dict[str, Any] = {"testedAt": now()}
        if self.simulated:
            base["simulated"] = True
        if not conn.get("host") or not conn.get("database") or not conn.get("user") or not password:
            return {**base, "ok": False, "errorCode": "INVALID_PARAMS", "message": "Host, database, user and password are required."}
        s = (schema or conn.get("defaultSchema") or "public").strip()
        t0 = time.perf_counter()
        try:
            r = self._gw.probe(pg_params(conn, password), s, table_like) if table_like else self._gw.probe(pg_params(conn, password), s)
        except PgError as exc:
            return {**base, "ok": False, "errorCode": exc.code, "latencyMs": int((time.perf_counter() - t0) * 1000),
                    "message": str(exc), "hint": HINTS.get(exc.code)}
        ms = int((time.perf_counter() - t0) * 1000)
        prefix = "Simulated: " if self.simulated else ""
        details = {"Server": f"PostgreSQL {r['serverVersion']}", "Database": str(r["database"]), "User": str(r["user"])}
        if r["schemaExists"]:
            ok = r["canUseSchema"] and r["canCreateInSchema"]
            details["Schema"] = f"{s} (exists)"
            details["Privileges"] = "USAGE, CREATE" if ok else (
                "USAGE only" if r["canUseSchema"] else "none")
            if not ok:
                return {**base, "ok": False, "errorCode": "INSUFFICIENT_PRIVILEGE", "latencyMs": ms, "details": details,
                        "message": f"{prefix}Connected, but {r['user']} cannot create tables in schema {s}.",
                        "hint": f"GRANT USAGE, CREATE ON SCHEMA {s} TO {r['user']}; the loaders also TRUNCATE and INSERT into their staging tables."}
            msg = f"{prefix}Connected to {r['database']}; schema {s} exists and {r['user']} can create tables in it."
        else:
            details["Schema"] = f"{s} (missing)"
            if r["canCreateInDb"]:
                msg = f"{prefix}Connected to {r['database']}; schema {s} does not exist yet, and {r['user']} may create it."
            else:
                return {**base, "ok": False, "errorCode": "SCHEMA_MISSING", "latencyMs": ms, "details": details,
                        "message": f"{prefix}Connected, but schema {s} does not exist and {r['user']} cannot create it.",
                        "hint": f"CREATE SCHEMA {s}; GRANT USAGE, CREATE ON SCHEMA {s} TO {r['user']};"}
        out = {**base, "ok": True, "latencyMs": ms, "message": msg, "details": details}
        if table_like:
            out["existingTables"] = r.get("tables") or []
        return out
