"""Load the SAP/PostgreSQL drivers the same way the PICFARE extractors do.

`connections.py` (PICFARE root) registers the NW RFC SDK and libpq DLL folders
on Windows and then imports pyrfc and psycopg2. Importing it here gives the API
the exact driver setup the orchestrators use, without copying that code.
"""
from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path
from types import ModuleType

log = logging.getLogger("portal_api.drivers")

_connections: ModuleType | None = None
_tried = False


def _load_connections(root: Path) -> ModuleType | None:
    global _connections, _tried
    if _tried:
        return _connections
    _tried = True
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        _connections = importlib.import_module("connections")
        log.info("Loaded driver setup from %s", root / "connections.py")
    except Exception as exc:  # pyrfc missing / DLLs not found — PostgreSQL may still work
        log.warning("Could not import connections.py (%s); falling back to direct driver imports.", exc)
        _connections = None
    return _connections


def pyrfc(root: Path):
    mod = _load_connections(root)
    if mod is not None and hasattr(mod, "pyrfc"):
        return mod.pyrfc
    return importlib.import_module("pyrfc")


def psycopg2(root: Path):
    mod = _load_connections(root)
    if mod is not None and hasattr(mod, "psycopg2"):
        return mod.psycopg2
    return importlib.import_module("psycopg2")
