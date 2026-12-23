"""SAP metadata registry: tables and columns for the pipeline designer, read from PostgreSQL.

The registry is filled by PICFARE/ECC/ECC_metadata_extraction.py and PICFARE/HANA/HANA_metadata_extraction.py
(DD02L/DD02T/DD03L/DD03T/DD04T):

    ECC  -> <STAGING_SCHEMA_ECC>.sap_ecc_metadata    (default sap_stg_ecc)
    HANA -> <STAGING_SCHEMA_HANA>.sap_hana_metadata  (default sap_stg_hana)

It is read through the PICFARE .env database (PG_HOST, PG_PORT, PG_DATABASE, PG_USER,
PG_PASSWORD) - the same one get_postgres_connection() and the metadata script use.
No RFC call is made while designing or validating pipelines: SAP only sees data reads.
"""
from __future__ import annotations

import os
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..errors import ApiError
from ..gateways import legacy
from .catalogue import load_catalogue

SCRIPT = {"ECC": r"ECC\ECC_metadata_extraction.py", "HANA": r"HANA\HANA_metadata_extraction.py"}
HINT_SCRIPT = "Add the table to SAP_TABLES in {script} and run it, then reload."


def hint_for(system: str) -> str:
    return HINT_SCRIPT.format(script=SCRIPT.get(system, "the metadata extraction script"))


def pg_params() -> Dict[str, Any]:
    """Connection parameters of the PICFARE .env database (same as connections.get_postgres_connection)."""
    if not os.getenv("PG_HOST") or not os.getenv("PG_DATABASE"):
        raise ApiError(503, "REGISTRY_NOT_CONFIGURED", "The metadata registry database is not configured.",
                       "Set PG_HOST, PG_PORT, PG_DATABASE, PG_USER and PG_PASSWORD in the PICFARE .env.")
    return {"host": os.getenv("PG_HOST"), "port": int(os.getenv("PG_PORT", "5432")),
            "dbname": os.getenv("PG_DATABASE"), "user": os.getenv("PG_USER"), "password": os.getenv("PG_PASSWORD")}


def pg_connect(picfare_root: Path, app: str = "picfare_portal_registry"):
    """(psycopg2 module, sql module, connection) for the registry database; ApiError 503 when unreachable."""
    try:
        pg = legacy.psycopg2(picfare_root)
        from psycopg2 import sql as psql  # type: ignore
    except Exception as exc:
        raise ApiError(503, "REGISTRY_UNAVAILABLE", f"psycopg2 could not be loaded: {exc}") from exc
    try:
        conn = pg.connect(connect_timeout=10, application_name=app, **pg_params())
    except pg.OperationalError as exc:
        raise ApiError(503, "REGISTRY_UNAVAILABLE",
                       f"Cannot reach the metadata registry database: {str(exc).strip().splitlines()[0]}",
                       "Check PG_HOST / PG_PORT / PG_DATABASE in the PICFARE .env.") from exc
    return pg, psql, conn


class RegistryGateway(ABC):
    @abstractmethod
    def tables(self, system: str) -> List[Dict[str, Any]]:
        """Distinct active tables: name, description, tableClass, fields, syncedAt."""

    @abstractmethod
    def columns(self, system: str, table: str) -> Optional[Dict[str, Any]]:
        """{description, tableClass, syncedAt, columns:[ColumnMeta]} or None when the table is not registered."""

    @abstractmethod
    def location(self, system: str) -> Tuple[str, str]:
        """(schema, table) of the registry for this system."""


class PgRegistryGateway(RegistryGateway):
    _TABLES_SQL = """
        SELECT sap_table_name, max(sap_table_desc), max(sap_table_class), count(DISTINCT sap_field_name),
               max(metadata_sync_ts)
        FROM {fq} WHERE is_active GROUP BY sap_table_name ORDER BY sap_table_name"""
    _COLUMNS_SQL = """
        SELECT DISTINCT ON (sap_field_name)
               sap_field_name, sap_position, sap_keyflag, sap_datatype, sap_length, sap_decimals, sap_domain,
               coalesce(field_description, data_element_desc, field_business_name, field_long_text, ''),
               sap_table_desc, sap_table_class, metadata_sync_ts
        FROM {fq}
        WHERE sap_table_name = %s AND is_active
        ORDER BY sap_field_name, (upper(sap_language) IN ('E', 'EN')) DESC, last_updated_at DESC"""

    def __init__(self, picfare_root: Path, locations: Dict[str, Tuple[str, str]]):
        self._root = picfare_root
        self._loc = locations

    def location(self, system: str) -> Tuple[str, str]:
        return self._loc[system]

    def _query(self, system: str, sql: str, args: tuple = ()) -> List[tuple]:
        schema, table = self._loc[system]
        pg, psql, conn = pg_connect(self._root)
        try:
            with conn.cursor() as cur:
                fq = psql.SQL("{}.{}").format(psql.Identifier(schema), psql.Identifier(table))
                cur.execute(psql.SQL(sql).format(fq=fq), args)
                return cur.fetchall()
        except pg.errors.UndefinedTable as exc:
            raise ApiError(409, "REGISTRY_MISSING", f"The metadata registry {schema}.{table} does not exist yet.",
                           f"Run {SCRIPT.get(system, 'the metadata extraction script')} once.") from exc
        finally:
            conn.close()

    def tables(self, system: str) -> List[Dict[str, Any]]:
        return [{"name": r[0], "description": r[1] or "", "tableClass": r[2] or "", "fields": int(r[3]),
                 "syncedAt": r[4].isoformat() if r[4] else None} for r in self._query(system, self._TABLES_SQL)]

    def columns(self, system: str, table: str) -> Optional[Dict[str, Any]]:
        rows = self._query(system, self._COLUMNS_SQL, (table,))
        if not rows:
            return None
        cols = []
        for r in sorted(rows, key=lambda r: (r[1] if r[1] is not None else 9999, r[0])):
            c = {"name": r[0], "position": int(r[1] or 0), "description": r[7] or "", "dataType": r[3] or None,
                 "length": int(r[4]) if r[4] is not None else None,
                 "decimals": int(r[5]) if r[5] is not None else 0, "isKey": (r[2] or "").strip().upper() == "X"}
            if r[6]:
                c["domain"] = r[6]
            cols.append(c)
        synced = max((r[10] for r in rows if r[10] is not None), default=None)
        return {"description": rows[0][8] or "", "tableClass": rows[0][9] or "", "columns": cols,
                "syncedAt": synced.isoformat() if synced else None}


class FakeRegistryGateway(RegistryGateway):
    """Demo registry for PORTAL_GATEWAY_MODE=fake and the tests (built from the fake data dictionary)."""

    def __init__(self, locations: Dict[str, Tuple[str, str]]):
        from ..gateways.fake import _DDIC
        self._ddic = _DDIC
        self._loc = locations

    def location(self, system: str) -> Tuple[str, str]:
        return self._loc[system]

    def tables(self, system: str) -> List[Dict[str, Any]]:
        return [{"name": t, "description": d, "tableClass": c, "fields": len(cols), "syncedAt": "2026-12-01T00:00:00Z"}
                for t, (c, d, cols) in sorted(self._ddic.items())]

    def columns(self, system: str, table: str) -> Optional[Dict[str, Any]]:
        if table not in self._ddic:
            return None
        cls, desc, cols = self._ddic[table]
        return {"description": desc, "tableClass": cls, "syncedAt": "2026-12-01T00:00:00Z",
                "columns": [dict({"name": f, "position": pos, "description": txt, "dataType": typ, "length": leng,
                                  "decimals": dec, "isKey": key == "X"}, **({"domain": dom} if dom else {}))
                            for (f, pos, key, typ, leng, dec, dom, _roll, txt) in cols]}


class RegistryService:
    def __init__(self, gateway: RegistryGateway, catalogue_path: str, cache_s: int = 60):
        self._gw = gateway
        self._catalogue_path = catalogue_path
        self._cache_s = cache_s
        self._cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._lock = threading.Lock()

    def location(self, system: str) -> str:
        schema, table = self._gw.location(system)
        return f"{schema}.{table}"

    def _tables(self, system: str, refresh: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            hit = self._cache.get(system)
        if hit and not refresh and time.time() - hit[0] < self._cache_s:
            return hit[1]
        rows = self._gw.tables(system)
        with self._lock:
            self._cache[system] = (time.time(), rows)
        return rows

    def search(self, system: str, *, query: str = "", search_in: str = "both", module: str = "",
               catalogued_only: bool = False, limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        cat = load_catalogue(self._catalogue_path)
        q = (query or "").strip().upper()
        items = []
        for t in self._tables(system):
            c = cat.get(t["name"])
            if catalogued_only and not c:
                continue
            if module and (not c or c["module"] != module):
                continue
            desc = t["description"] or (c or {}).get("description", "")
            if q and not ((search_in != "description" and q in t["name"]) or
                          (search_in != "name" and q in desc.upper())):
                continue
            items.append({"name": t["name"], "description": desc, "module": (c or {}).get("module"),
                          "systems": [system], "tableClass": t["tableClass"], "catalogued": bool(c),
                          "fieldCount": t["fields"], **({"catalogueRole": c.get("role")} if c else {})})
        items.sort(key=lambda i: (bool(q) and not i["name"].startswith(q), i["name"]))
        limit = max(1, min(int(limit or 50), 500))
        return {"items": items[offset:offset + limit], "total": len(items), "source": "registry",
                "registry": self.location(system)}

    def table_metadata(self, system: str, table: str) -> Dict[str, Any]:
        name = (table or "").strip().upper()
        found = self._gw.columns(system, name)
        if found is None:
            raise ApiError(404, "TABLE_NOT_IN_REGISTRY",
                           f"{name} is not in the {system} metadata registry ({self.location(system)}).",
                           hint_for(system))
        c = load_catalogue(self._catalogue_path).get(name)
        return {"name": name, "description": found["description"] or (c or {}).get("description", ""),
                "module": (c or {}).get("module"), "systems": [system], "tableClass": found["tableClass"],
                "catalogued": bool(c), **({"catalogueRole": c.get("role")} if c else {}),
                "columns": found["columns"], "metadataSource": "registry",
                "registry": self.location(system), "syncedAt": found["syncedAt"]}

    def staging_columns(self, system: str, table: str) -> Optional[Dict[str, Any]]:
        """Columns of an SAP table as the extractor names them in staging (lower case, / and - -> _), with keys and
        descriptions. {"columns": []} when the table is not registered; None when the registry cannot be read."""
        key = f"cols:{system}:{table.upper()}"
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < self._cache_s:
            return hit[1]  # type: ignore[return-value]
        try:
            meta = self._gw.columns(system, table.upper())
        except ApiError:
            return None
        norm = lambda n: n.lower().replace("/", "_").replace("-", "_")  # noqa: E731
        cols = (meta or {}).get("columns") or []
        out = {"columns": [norm(c["name"]) for c in cols], "keys": [norm(c["name"]) for c in cols if c.get("isKey")],
               "descriptions": {norm(c["name"]): c.get("description") or "" for c in cols},
               "description": (meta or {}).get("description") or ""}
        self._cache[key] = (time.time(), out)  # type: ignore[assignment]
        return out

    def summary(self) -> List[Dict[str, Any]]:
        out = []
        for system in ("ECC", "HANA"):
            entry: Dict[str, Any] = {"system": system, "registry": self.location(system)}
            try:
                rows = self._tables(system, refresh=True)
                entry.update(available=True, tables=len(rows), fields=sum(r["fields"] for r in rows),
                             lastSync=max((r["syncedAt"] for r in rows if r["syncedAt"]), default=None))
            except ApiError as exc:
                entry.update(available=False, error={"code": exc.code, "message": exc.message, "hint": exc.hint})
            out.append(entry)
        return out
