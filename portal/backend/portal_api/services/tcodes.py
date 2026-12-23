"""SAP transaction codes for the pipeline designer, read from the T-code registry in PostgreSQL.

The registry is filled by PICFARE/sap_tcode_extractor.py (TSTC + TSTCT over RFC), one table per SAP system:

    ECC  -> <STAGING_SCHEMA_ECC>.sap_ecc_tcode_metadata    (default sap_stg_ecc)
    HANA -> <STAGING_SCHEMA_HANA>.sap_hana_tcode_metadata  (default sap_stg_hana)

Columns used: tcode, description, program, screen, info, sap_language, is_active, metadata_sync_ts,
last_updated_at. The portal only reads it; searching T-codes never calls SAP.

When a registry table does not exist yet (or the database is unreachable) the search falls back to the
T-codes known from the PICFARE pipeline catalogue and existing portal pipelines, and says so.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..errors import ApiError
from .registry import pg_connect

SYSTEMS = ("ECC", "HANA")
SCRIPT_HINT = "Run sap_tcode_extractor.py with SAP_SYSTEM={system} to fill it."


def _like(q: str) -> str:
    """ILIKE pattern for a user query: %, _ and \\ are literal (T-codes contain underscores)."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class TcodeGateway(ABC):
    @abstractmethod
    def location(self, system: str) -> Tuple[str, str]:
        """(schema, table) of the T-code registry for this system."""

    @abstractmethod
    def available(self) -> Dict[str, bool]:
        """Which systems have a registry table."""

    @abstractmethod
    def search(self, systems: List[str], q: str, custom_only: bool, pinned: List[str],
               limit: int, offset: int) -> Tuple[List[Dict[str, Any]], int]:
        """(page of {tcode, description, program, screen, info, systems, syncedAt}, total)."""

    @abstractmethod
    def stats(self, system: str) -> Dict[str, Any]:
        """{tcodes, custom, lastSync} for the summary card."""


class PgTcodeGateway(TcodeGateway):
    # Phase 1: the page of T-codes and the total (only the tcode column, union of the systems).
    _FILTER = """is_active
          AND (%(q)s = '' OR tcode ILIKE %(like)s OR description ILIKE %(like)s OR program ILIKE %(like)s)
          AND (NOT %(custom)s OR tcode ~ '^[YZ]' OR tcode LIKE '/%%')"""
    _PAGE = """
        WITH u AS ({branches})
        SELECT tcode, count(*) OVER () FROM u
        ORDER BY (tcode = %(qu)s) DESC, (tcode = ANY(%(pinned)s)) DESC, (tcode LIKE %(prefix)s) DESC, length(tcode), tcode
        LIMIT %(limit)s OFFSET %(offset)s"""
    # Phase 2: details for those T-codes only - newest row per system, English preferred.
    _DETAIL = """
        SELECT DISTINCT ON (tcode) {sys} AS sys, tcode, description, program, screen, info, metadata_sync_ts
        FROM {fq} WHERE is_active AND tcode = ANY(%(codes)s)
        ORDER BY tcode, (upper(sap_language) IN ('E', 'EN')) DESC, last_updated_at DESC"""
    _STATS = """SELECT count(DISTINCT tcode), count(DISTINCT tcode) FILTER (WHERE tcode ~ '^[YZ]' OR tcode LIKE '/%%'),
                       max(metadata_sync_ts)
                FROM {fq} WHERE is_active"""

    def __init__(self, picfare_root: Path, locations: Dict[str, Tuple[str, str]]):
        self._root = picfare_root
        self._loc = locations

    def location(self, system: str) -> Tuple[str, str]:
        return self._loc[system]

    def available(self) -> Dict[str, bool]:
        # cached for a minute: the search runs on every keystroke
        hit = getattr(self, "_avail", None)
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        out = self._available()
        self._avail = (time.time(), out)
        return out

    def _available(self) -> Dict[str, bool]:
        pg, psql, conn = pg_connect(self._root, "picfare_portal_tcodes")
        try:
            with conn.cursor() as cur:
                out = {}
                for s in SYSTEMS:
                    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (".".join('"%s"' % x for x in self._loc[s]),))
                    out[s] = bool(cur.fetchone()[0])
                return out
        finally:
            conn.close()

    def search(self, systems, q, custom_only, pinned, limit, offset):
        if not systems:
            return [], 0
        pg, psql, conn = pg_connect(self._root, "picfare_portal_tcodes")
        qu = q.upper()
        args = {"q": q, "like": _like(q), "custom": custom_only, "qu": qu, "pinned": pinned,
                "prefix": qu.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",
                "limit": limit, "offset": offset}
        try:
            with conn.cursor() as cur:
                page = psql.SQL(self._PAGE).format(branches=psql.SQL(" UNION ").join(
                    psql.SQL("SELECT tcode FROM {fq} WHERE " + self._FILTER).format(fq=psql.Identifier(*self._loc[s]))
                    for s in systems))
                cur.execute(page, args)
                head = cur.fetchall()
                if not head:
                    return [], 0
                codes = [r[0] for r in head]
                detail = psql.SQL(" UNION ALL ").join(
                    psql.SQL("(" + self._DETAIL + ")").format(sys=psql.Literal(s), fq=psql.Identifier(*self._loc[s]))
                    for s in systems)
                cur.execute(detail, {"codes": codes})
                rows = cur.fetchall()
        finally:
            conn.close()
        by: Dict[str, List[tuple]] = {}
        for r in rows:
            by.setdefault(r[1], []).append(r)

        def best(rs, i, bad=(None, "", "No Description")):
            # prefer a real value; S/4HANA (sorted last) wins ties, like the registry's newer system
            good = [r[i] for r in sorted(rs, key=lambda r: r[0], reverse=True) if r[i] not in bad]
            return good[0] if good else (rs[0][i] if rs else None)

        items = []
        for code in codes:
            rs = by.get(code, [])
            synced = max((r[6] for r in rs if r[6] is not None), default=None)
            items.append({"tcode": code, "systems": sorted({r[0] for r in rs}), "description": best(rs, 2) or "",
                          "program": best(rs, 3), "screen": best(rs, 4), "info": best(rs, 5),
                          "syncedAt": synced.isoformat() if synced else None})
        return items, int(head[0][1])

    def stats(self, system: str) -> Dict[str, Any]:
        pg, psql, conn = pg_connect(self._root, "picfare_portal_tcodes")
        try:
            with conn.cursor() as cur:
                cur.execute(psql.SQL(self._STATS).format(fq=psql.Identifier(*self._loc[system])))
                n, custom, last = cur.fetchone()
                return {"tcodes": int(n), "custom": int(custom), "lastSync": last.isoformat() if last else None}
        finally:
            conn.close()


# Demo registry for PORTAL_GATEWAY_MODE=fake and the tests.
_FAKE = [
    # tcode, description, program, systems
    ("COOIS", "Production order information system", "PPIO_ENTRY", ("ECC", "HANA")),
    ("CO03", "Display Production Order", "SAPLCOKO1", ("ECC", "HANA")),
    ("IW29", "Display Notifications", "RIQMEL20", ("ECC", "HANA")),
    ("IW38", "Change PM Orders", "RIAUFK20", ("ECC", "HANA")),
    ("IW39", "Display PM Orders", "RIAUFK20", ("ECC", "HANA")),
    ("MCP1", "Production Order Analysis: Selection", "RMCP1000", ("ECC", "HANA")),
    ("MM03", "Display Material", "SAPMMG01", ("ECC", "HANA")),
    ("MB51", "Material Document List", "RM07DOCS", ("ECC", "HANA")),
    ("MB52", "List of Warehouse Stocks on Hand", "RM07MLBS", ("ECC", "HANA")),
    ("ME2N", "Purchase Orders by PO Number", "RM06EN00", ("ECC", "HANA")),
    ("VA05", "List of Sales Orders", "SAPMV75A", ("ECC", "HANA")),
    ("VF05", "List Billing Documents", "SAPMV60A", ("ECC", "HANA")),
    ("FBL1N", "Vendor Line Items", "RFITEMAP", ("ECC", "HANA")),
    ("FBL3N", "G/L Account Line Items", "RFITEMGL", ("ECC", "HANA")),
    ("FBL5N", "Customer Line Items", "RFITEMAR", ("ECC", "HANA")),
    ("XK03", "Display Vendor (Centrally)", "SAPMF02K", ("ECC",)),
    ("BP", "Maintain Business Partner", "SAPLBUS_LOCATOR", ("HANA",)),
    ("MIGO", "Goods Movement", "SAPLMIGO", ("ECC", "HANA")),
    ("MIRO", "Enter Incoming Invoice", "SAPLMR1M", ("ECC", "HANA")),
    ("S_ALR_87012357", "Advance Return for Tax on Sales/Purchases", "RFUMSV00", ("ECC", "HANA")),
    ("ZPP_PROD", "Picfare production report", "ZPP_PRODUCTION", ("HANA",)),
    ("ZMM_STOCK", "Picfare stock ageing", "ZMM_STOCK_AGE", ("ECC",)),
]


class FakeTcodeGateway(TcodeGateway):
    def __init__(self, locations: Dict[str, Tuple[str, str]], missing: Tuple[str, ...] = ()):
        self._loc = locations
        self._missing = set(missing)

    def location(self, system: str) -> Tuple[str, str]:
        return self._loc[system]

    def available(self) -> Dict[str, bool]:
        return {s: s not in self._missing for s in SYSTEMS}

    def search(self, systems, q, custom_only, pinned, limit, offset):
        qu = q.upper()
        rows = []
        for t, d, prog, sy in _FAKE:
            sy = [s for s in sy if s in systems]
            if not sy:
                continue
            if qu and qu not in t and qu not in d.upper() and qu not in prog:
                continue
            if custom_only and not (t[0] in "YZ" or t.startswith("/")):
                continue
            rows.append({"tcode": t, "systems": sy, "description": d, "program": prog, "screen": None, "info": None,
                         "syncedAt": "2026-12-03T00:00:00+00:00"})
        rows.sort(key=lambda r: (r["tcode"] != qu, r["tcode"] not in pinned, not r["tcode"].startswith(qu),
                                 len(r["tcode"]), r["tcode"]))
        return rows[offset:offset + limit], len(rows)

    def stats(self, system: str) -> Dict[str, Any]:
        mine = [t for t in _FAKE if system in t[3]]
        return {"tcodes": len(mine), "custom": sum(1 for t in mine if t[0][0] in "YZ"),
                "lastSync": "2026-12-03T00:00:00+00:00"}


class TcodeService:
    def __init__(self, gateway: TcodeGateway, known: "callable"):
        """`known()` returns the catalogue / pipeline T-codes: [{tcode, label, module, source}]."""
        self._gw = gateway
        self._known = known

    def location(self, system: str) -> str:
        return ".".join(self._gw.location(system))

    def search(self, *, q: str = "", system: Optional[str] = None, custom_only: bool = False,
               limit: int = 20, offset: int = 0) -> Dict[str, Any]:
        q = (q or "").strip()
        limit = max(1, min(int(limit or 20), 200))
        offset = max(0, int(offset or 0))
        known = {k["tcode"]: k for k in self._known()}
        wanted = [system] if system in SYSTEMS else list(SYSTEMS)
        registries = {s: self.location(s) for s in SYSTEMS}
        try:
            avail = self._gw.available()
        except ApiError as exc:
            return self._fallback(q, known, limit, offset, registries,
                                  {"code": exc.code, "message": exc.message, "hint": exc.hint})
        systems = [s for s in wanted if avail.get(s)]
        missing = [s for s in wanted if not avail.get(s)]
        if not systems:
            return self._fallback(q, known, limit, offset, registries, {
                "code": "TCODE_REGISTRY_MISSING",
                "message": "No T-code registry table exists yet ({}).".format(", ".join(registries[s] for s in wanted)),
                "hint": SCRIPT_HINT.format(system="/".join(wanted))})
        items, total = self._gw.search(systems, q, custom_only, sorted(known), limit, offset)
        for it in items:
            k = known.get(it["tcode"])
            if k:
                it["catalogue"] = {"label": k["label"], "module": k.get("module"), "source": k["source"]}
        return {"items": items, "total": total, "offset": offset, "limit": limit, "source": "registry",
                "registries": registries, "systems": systems,
                "missing": [{"system": s, "registry": registries[s], "hint": SCRIPT_HINT.format(system=s)} for s in missing]}

    def _fallback(self, q, known, limit, offset, registries, error):
        qu = q.upper()
        rows = [{"tcode": k["tcode"], "systems": [], "description": k["label"], "program": None, "screen": None,
                 "info": None, "syncedAt": None, "catalogue": {"label": k["label"], "module": k.get("module"),
                                                               "source": k["source"]}}
                for k in known.values() if not qu or qu in k["tcode"] or qu in (k["label"] or "").upper()]
        rows.sort(key=lambda r: (r["tcode"] != qu, not r["tcode"].startswith(qu), r["tcode"]))
        return {"items": rows[offset:offset + limit], "total": len(rows), "offset": offset, "limit": limit,
                "source": "catalogue", "registries": registries, "systems": [], "error": error, "missing": []}

    def lookup(self, tcode: str, system: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Exact match, or None. Raises ApiError when the registry cannot be read."""
        code = (tcode or "").strip().upper()
        if not code:
            return None
        avail = self._gw.available()
        systems = [s for s in ([system] if system else SYSTEMS) if avail.get(s)]
        if not systems:
            raise ApiError(409, "TCODE_REGISTRY_MISSING", "The T-code registry does not exist yet.",
                           SCRIPT_HINT.format(system=system or "ECC/HANA"))
        items, _ = self._gw.search(systems, code, False, [], 50, 0)
        return next((i for i in items if i["tcode"] == code), None)

    def summary(self, system: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {"tcodeRegistry": self.location(system)}
        try:
            if not self._gw.available().get(system):
                out["tcodeError"] = {"code": "TCODE_REGISTRY_MISSING", "message": "Not created yet.",
                                     "hint": SCRIPT_HINT.format(system=system)}
                return out
            st = self._gw.stats(system)
            out.update(tcodes=st["tcodes"], customTcodes=st["custom"], tcodeLastSync=st["lastSync"])
        except ApiError as exc:
            out["tcodeError"] = {"code": exc.code, "message": exc.message, "hint": exc.hint}
        return out
