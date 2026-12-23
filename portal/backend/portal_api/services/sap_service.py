"""SAP connection tests. Table and column metadata comes from the PostgreSQL registry (services/registry.py),
so designing pipelines puts no load on SAP."""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from ..errors import ApiError
from ..gateways.sap import (
    RfcReader, SapAbapError, SapCommunicationError, SapDriverError, SapError, SapGateway, SapLogonError,
)
from .common import now

log = logging.getLogger("portal_api.sap")

HINT_COMM = ("Check the host, the SAP router string and that port 33<sysnr> (or 3299 for the router) "
             "is open from the machine running the portal API.")
HINT_LOGON = "Check the user in SU01 (locked? password expired?) and that it is a System or Communication user."
HINT_READ = "The RFC user needs S_RFC for BBP_RFC_READ_TABLE or RFC_READ_TABLE."
HINT_TABU = "The RFC user needs S_TABU_DIS / S_TABU_NAM for this table."
HINT_DRIVER = ("Start the API with the PICFARE venv and check RFC_SDK_PATH in the PICFARE .env "
               "(the same setup connections.py uses).")


def rfc_params(conn: dict, password: str | None) -> dict[str, str]:
    """PyRFC keyword arguments, same keys as connections.get_sap_connection()."""
    p = conn.get("params") or {}
    out = {k: str(p[k]) for k in ("ashost", "sysnr", "client", "saprouter", "lang") if p.get(k)}
    out["user"] = conn.get("user") or ""
    if password:
        out["passwd"] = password
    return out


def _missing(conn: dict, has_password: bool) -> list[str]:
    p = conn.get("params") or {}
    m = []
    if not p.get("ashost"): m.append("application server")
    if not p.get("sysnr"): m.append("system number")
    if not p.get("client"): m.append("client")
    if not conn.get("user"): m.append("user")
    if not has_password: m.append("password")
    return m


class SapService:
    def __init__(self, gateway: SapGateway, catalogue_path: str, cache_hours: int, simulated: bool):
        self._gw = gateway
        self._catalogue_path = catalogue_path
        self._cache_s = cache_hours * 3600
        self._cache: dict[tuple[str, str], tuple[float, dict]] = {}
        self._lock = threading.Lock()
        self._preferred_fn: dict[str, str] = {}
        self.simulated = simulated

    # ------------------------------------------------------------ tests
    def test(self, conn: dict, password: str | None, capabilities: dict) -> dict:
        base: dict[str, Any] = {"testedAt": now()}
        if self.simulated:
            base["simulated"] = True
        cap = next((c for c in capabilities["sapConnectors"] if c["value"] == conn.get("connectorType")), None)
        if cap and cap["status"] != "supported":
            return {**base, "ok": False, "errorCode": "NOT_SUPPORTED",
                    "message": f"{cap['label']} is not supported by the current backend.", "hint": cap.get("note")}
        missing = _missing(conn, bool(password))
        if missing:
            return {**base, "ok": False, "errorCode": "INVALID_PARAMS", "message": f"Missing: {', '.join(missing)}."}

        p = conn["params"]
        target = f"{p.get('ashost')} (sysnr {p.get('sysnr')}, client {p.get('client')})"
        t0 = time.perf_counter()
        try:
            with self._gw.open(rfc_params(conn, password)) as s:
                s.call("RFC_PING")
                attrs = s.attributes()
                reader = RfcReader(s)
                try:
                    reader.read("T000", ["MANDT"], rowcount=1)
                except SapAbapError as exc:
                    return {**base, "ok": False, "errorCode": "NO_READ_FUNCTION", "latencyMs": _ms(t0),
                            "message": f"Logged on to {target}, but table reads failed: {exc}", "hint": HINT_READ}
                fn = reader.function_used or ""
                system_note = self._system_check(reader, conn.get("systemType"))
        except SapCommunicationError as exc:
            return {**base, "ok": False, "errorCode": "COMMUNICATION_FAILURE", "latencyMs": _ms(t0),
                    "message": f"Could not reach {target}: {_short(exc)}", "hint": HINT_COMM}
        except SapLogonError as exc:
            return {**base, "ok": False, "errorCode": "LOGON_FAILURE", "latencyMs": _ms(t0),
                    "message": f"Logon to {target} failed: {_short(exc)}", "hint": HINT_LOGON}
        except SapDriverError as exc:
            return {**base, "ok": False, "errorCode": "DRIVER_UNAVAILABLE", "message": _short(exc), "hint": HINT_DRIVER}
        except SapError as exc:
            return {**base, "ok": False, "errorCode": "SAP_ERROR", "latencyMs": _ms(t0), "message": _short(exc)}

        if conn.get("id") and fn:
            self._preferred_fn[conn["id"]] = fn
        sid = attrs.get("sysId") or p.get("sysid") or "?"
        details = {"SID": sid, "Client": attrs.get("client") or p.get("client", ""),
                   "Release": attrs.get("partnerRelease", ""), "Read function": fn}
        if system_note:
            details["System check"] = system_note
        prefix = "Simulated: " if self.simulated else ""
        return {**base, "ok": True, "latencyMs": _ms(t0),
                "message": f"{prefix}Connected to {sid} on {target}. RFC_PING succeeded and table reads work via {fn}.",
                "details": {k: str(v) for k, v in details.items() if v}}

    @staticmethod
    def _system_check(reader: RfcReader, declared: str | None) -> str:
        """ACDOCA exists only on S/4HANA: flag an ECC/HANA mix-up early."""
        try:
            s4 = bool(reader.read("DD02L", ["TABNAME"], "TABNAME = 'ACDOCA' AND AS4LOCAL = 'A'", rowcount=1))
        except SapError:
            return ""
        if declared == "ECC" and s4:
            return "ACDOCA exists — this looks like S/4HANA, but the connection is marked ECC."
        if declared == "HANA" and not s4:
            return "ACDOCA not found — this looks like ECC, but the connection is marked HANA."
        return "S/4HANA (ACDOCA present)" if s4 else "ECC (no ACDOCA)"

    def forget(self, connection_id: str) -> None:
        self._preferred_fn.pop(connection_id, None)


def _api_error(exc: SapError, table: str | None = None) -> ApiError:
    if isinstance(exc, SapCommunicationError):
        return ApiError(502, "SAP_ERROR", f"SAP is not reachable: {_short(exc)}", HINT_COMM)
    if isinstance(exc, SapLogonError):
        return ApiError(502, "SAP_ERROR", f"SAP logon failed: {_short(exc)}", HINT_LOGON)
    if isinstance(exc, SapDriverError):
        return ApiError(502, "SAP_ERROR", _short(exc), HINT_DRIVER)
    if isinstance(exc, SapAbapError):
        if exc.key in ("TABLE_NOT_AVAILABLE", "NOT_AUTHORIZED", "TABLE_WITHOUT_DATA") or "NOT_AUTHORIZED" in str(exc):
            return ApiError(502, "SAP_ERROR", f"SAP refused to read {table or 'the data dictionary'}: {_short(exc)}", HINT_TABU)
        if exc.key == "DATA_BUFFER_EXCEEDED":
            return ApiError(502, "SAP_ERROR", "The selected fields exceed the RFC read buffer.",
                            "Read fewer columns at once (the extractors split columns into chunks).")
        return ApiError(502, "SAP_ERROR", f"SAP returned an error: {_short(exc)}", HINT_READ)
    return ApiError(502, "SAP_ERROR", _short(exc))


def _chunks(items: list[str], n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _int(v: str) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


def _short(exc: Exception) -> str:
    s = " ".join(str(exc).split())
    return s[:300] + ("…" if len(s) > 300 else "")
