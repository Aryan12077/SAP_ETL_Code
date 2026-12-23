"""SAP access over RFC.

`SapGateway.open()` returns a session; `RfcReader` reads tables through
BBP_RFC_READ_TABLE with RFC_READ_TABLE as fallback, exactly like the
extractors (DELIMITER "|", 72-character OPTIONS lines).
"""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from . import legacy

log = logging.getLogger("portal_api.sap")

READ_FUNCTIONS = ("BBP_RFC_READ_TABLE", "RFC_READ_TABLE")


# -- neutral exception types (so services never import pyrfc) -------------
class SapError(Exception):
    code = "SAP_ERROR"


class SapCommunicationError(SapError):
    code = "COMMUNICATION_FAILURE"


class SapLogonError(SapError):
    code = "LOGON_FAILURE"


class SapAbapError(SapError):
    """ABAP application/runtime error raised by the called function module."""
    def __init__(self, message: str, key: str = ""):
        super().__init__(message)
        self.key = key  # e.g. TABLE_NOT_AVAILABLE, NOT_AUTHORIZED, FU_NOT_FOUND, DATA_BUFFER_EXCEEDED


class SapDriverError(SapError):
    code = "DRIVER_UNAVAILABLE"


# -- session / gateway interfaces -----------------------------------------
class SapSession(ABC):
    @abstractmethod
    def call(self, function: str, **params: Any) -> dict: ...

    @abstractmethod
    def attributes(self) -> dict: ...

    @abstractmethod
    def close(self) -> None: ...

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class SapGateway(ABC):
    @abstractmethod
    def open(self, params: dict[str, str]) -> SapSession:
        """params: PyRFC keyword arguments incl. user and passwd."""


# -- real implementation (PyRFC) ------------------------------------------
class _PyRfcSession(SapSession):
    def __init__(self, conn, pyrfc_mod):
        self._conn, self._m = conn, pyrfc_mod

    def call(self, function: str, **params: Any) -> dict:
        try:
            return self._conn.call(function, **params)
        except (self._m.ABAPApplicationError, self._m.ABAPRuntimeError) as exc:
            raise SapAbapError(str(exc), getattr(exc, "key", "") or "") from exc
        except self._m.CommunicationError as exc:
            raise SapCommunicationError(str(exc)) from exc
        except self._m.LogonError as exc:
            raise SapLogonError(str(exc)) from exc

    def attributes(self) -> dict:
        try:
            return dict(self._conn.get_connection_attributes())
        except Exception:
            return {}

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass


class PyRfcGateway(SapGateway):
    def __init__(self, picfare_root: Path, retries: int = 1):
        self._root, self._retries = picfare_root, retries

    def open(self, params: dict[str, str]) -> SapSession:
        try:
            m = legacy.pyrfc(self._root)
        except Exception as exc:
            raise SapDriverError(
                f"PyRFC could not be loaded: {exc}. Check RFC_SDK_PATH in the PICFARE .env and that "
                "the API runs in the PICFARE venv."
            ) from exc
        attempt = 0
        while True:
            try:
                return _PyRfcSession(m.Connection(**params), m)
            except m.LogonError as exc:
                raise SapLogonError(str(exc)) from exc
            except m.CommunicationError as exc:
                # The SAP router has dropped connections with WSAECONNRESET; retry once.
                if attempt >= self._retries:
                    raise SapCommunicationError(str(exc)) from exc
                attempt += 1
                log.warning("SAP connect failed (%s); retrying once", type(exc).__name__)
                time.sleep(2)
            except (m.ABAPApplicationError, m.ABAPRuntimeError) as exc:
                raise SapAbapError(str(exc), getattr(exc, "key", "") or "") from exc


# -- OPTIONS helpers (same rules as the extractors) -----------------------
def format_options(where: str, width: int = 72) -> list[dict[str, str]]:
    """Split a WHERE clause into RFC OPTIONS rows of at most `width` characters,
    never breaking inside a quoted literal."""
    tokens: list[str] = []
    buf, in_quote = "", False
    for ch in where:
        if ch == "'":
            in_quote = not in_quote
        if ch == " " and not in_quote:
            if buf:
                tokens.append(buf)
            buf = ""
        else:
            buf += ch
    if buf:
        tokens.append(buf)
    rows, line = [], ""
    for tok in tokens:
        candidate = f"{line} {tok}" if line else tok
        if len(candidate) > width and line:
            rows.append({"TEXT": line})
            line = tok
        else:
            line = candidate
    if line:
        rows.append({"TEXT": line})
    return rows


def quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def in_clause(field: str, values: list[str]) -> str:
    return f"{field} IN (" + ", ".join(quote(v) for v in values) + ")"


class RfcReader:
    """Reads SAP tables over an open session with the extractors' function fallback."""

    def __init__(self, session: SapSession, preferred: str | None = None):
        self._s = session
        self._fns = list(READ_FUNCTIONS)
        if preferred in self._fns:
            self._fns.remove(preferred)
            self._fns.insert(0, preferred)
        self.function_used: str | None = None

    def read(self, table: str, fields: list[str], where: str = "", rowcount: int = 0) -> list[list[str]]:
        last: SapAbapError | None = None
        for fn in list(self._fns):
            try:
                res = self._s.call(
                    fn, QUERY_TABLE=table, DELIMITER="|",
                    FIELDS=[{"FIELDNAME": f} for f in fields],
                    OPTIONS=format_options(where) if where else [],
                    ROWCOUNT=rowcount, ROWSKIPS=0,
                )
            except SapAbapError as exc:
                # Function missing or not allowed for this user → try the next one.
                # Table-level errors (TABLE_NOT_AVAILABLE, NOT_AUTHORIZED ...) are real answers.
                text = str(exc).lower()
                if (exc.key in {"FU_NOT_FOUND", "FUNCTION_NOT_FOUND", "CALL_FUNCTION_NOT_FOUND"}
                        or "s_rfc" in text
                        or ("function" in text and "not found" in text)):
                    last = exc
                    self._fns.remove(fn)
                    continue
                raise
            self.function_used = fn
            if self._fns[0] != fn:
                self._fns.remove(fn)
                self._fns.insert(0, fn)
            return [[v.strip() for v in row["WA"].split("|")] for row in res.get("DATA", [])]
        raise last or SapAbapError("No RFC read function is available.", "NO_READ_FUNCTION")
