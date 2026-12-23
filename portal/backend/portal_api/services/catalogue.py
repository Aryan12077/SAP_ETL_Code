"""Curated table catalogue from sap_tables_by_module.yaml (PICFARE root).

SAP has no table -> functional-module mapping, so the portal's module browser and
the `catalogued` / `module` flags come from this file.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("portal_api.catalogue")

MODULE_MAP = {
    "sales_and_distribution": "Sales",
    "materials_management_purchasing": "Purchase",
    "inventory_management": "Inventory",
    "financial_accounting": "Finance",
    "production_planning_and_plant_maintenance": "Production & Maintenance",
    "master_data_and_cross_application": "Masters",
    "human_resources": "HR",
}


def _systems(text: str) -> list[str]:
    t = (text or "").upper()
    if "BOTH" in t or ("ECC" in t and ("HANA" in t or "S4" in t or "S/4" in t)):
        return ["ECC", "HANA"]
    if "HANA" in t or "S4" in t or "S/4" in t:
        return ["HANA"]
    if "ECC" in t:
        return ["ECC"]
    return ["ECC", "HANA"]


@lru_cache(maxsize=4)
def load_catalogue(path: str) -> dict[str, dict]:
    p = Path(path)
    if not p.exists():
        log.warning("Catalogue not found at %s; module browsing will be empty.", p)
        return {}
    try:
        import yaml  # type: ignore
    except ImportError:
        log.warning("PyYAML is not installed; module browsing will be empty. pip install pyyaml")
        return {}
    with p.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    out: dict[str, dict] = {}
    for key, mod in (data.get("modules") or {}).items():
        module = MODULE_MAP.get(key)
        for t in mod.get("tables") or []:
            name = str(t.get("table_name", "")).strip().upper()
            if not name:
                continue
            entry = out.get(name)
            systems = _systems(str(t.get("sap_system", "")))
            if entry:
                entry["systems"] = sorted(set(entry["systems"]) | set(systems))
                continue
            out[name] = {
                "name": name,
                "description": str(t.get("description") or ""),
                "module": module,
                "systems": systems,
                "role": t.get("role"),
                "fields": [str(f) for f in (t.get("key_fields_extracted") or [])],
            }
    log.info("Loaded %d catalogued tables from %s", len(out), p)
    return out
