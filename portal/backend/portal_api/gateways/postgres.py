"""PostgreSQL target checks (psycopg2, loaded the same way as the extractors)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from . import legacy


class PgError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class PgGateway(ABC):
    @abstractmethod
    def probe(self, params: dict, schema: str, table_like: str | None = None) -> dict:
        """Connect and report server version, schema existence and privileges.
        Raises PgError(code, message)."""


class Psycopg2Gateway(PgGateway):
    def __init__(self, picfare_root: Path):
        self._root = picfare_root

    def probe(self, params: dict, schema: str, table_like: str | None = None) -> dict:
        try:
            pg = legacy.psycopg2(self._root)
        except Exception as exc:
            raise PgError("DRIVER_UNAVAILABLE", f"psycopg2 could not be loaded: {exc}") from exc
        try:
            conn = pg.connect(connect_timeout=10, application_name="picfare_portal_api", **params)
        except pg.OperationalError as exc:
            msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            low = msg.lower()
            if "password authentication failed" in low or "no password supplied" in low:
                code = "AUTH_FAILED"
            elif "database" in low and "does not exist" in low:
                code = "DATABASE_MISSING"
            elif "ssl" in low:
                code = "SSL_ERROR"
            else:
                code = "COMMUNICATION_FAILURE"
            raise PgError(code, msg) from exc
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW server_version")
                version = cur.fetchone()[0]
                cur.execute("SELECT current_database(), current_user")
                db, user = cur.fetchone()
                cur.execute("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)", (schema,))
                exists = cur.fetchone()[0]
                can_create_schema = can_use_schema = False
                if exists:
                    cur.execute("SELECT has_schema_privilege(%s, 'CREATE'), has_schema_privilege(%s, 'USAGE')",
                                (schema, schema))
                    can_create_schema, can_use_schema = cur.fetchone()
                cur.execute("SELECT has_database_privilege(current_database(), 'CREATE')")
                can_create_in_db = cur.fetchone()[0]
                tables: list = []
                if exists and table_like:
                    cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s AND tablename LIKE %s "
                                "ORDER BY tablename LIMIT 50", (schema, table_like))
                    tables = [row[0] for row in cur.fetchall()]
            return {
                "serverVersion": str(version), "database": db, "user": user, "schemaExists": bool(exists),
                "canCreateInSchema": bool(can_create_schema), "canUseSchema": bool(can_use_schema),
                "canCreateInDb": bool(can_create_in_db), "tables": tables,
            }
        finally:
            conn.close()
