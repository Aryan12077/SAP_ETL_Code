"""What the engine behind this API can really run today (docs/API.md §Capabilities).

The UI disables anything "planned" and refuses to activate pipelines that use it.
Flip a status here only when the engine actually supports it.
"""
from __future__ import annotations

from . import __version__


def capabilities() -> dict:
    return {
        "backendVersion": f"portal_api {__version__}",
        "engine": "PyRFC via connections.py · BBP_RFC_READ_TABLE / RFC_READ_TABLE · psycopg2 execute_values",
        "sapConnectors": [
            {"value": "RFC_ASHOST", "label": "RFC — application server", "systemTypes": ["ECC", "HANA"],
             "status": "supported",
             "note": "Same parameters as connections.get_sap_connection(): ashost, sysnr, client, saprouter, lang, user, passwd."},
            {"value": "RFC_MSHOST", "label": "RFC — message server (load balancing)", "systemTypes": ["ECC", "HANA"],
             "status": "planned", "note": "PyRFC supports mshost/msserv/sysid/group; the extractors do not pass them yet."},
            {"value": "HANA_SQL", "label": "HANA database — SQL (hdbcli)", "systemTypes": ["HANA"],
             "status": "planned", "note": "hdbcli is commented out in requirements.txt; no extractor reads HANA over SQL."},
        ],
        "fullLoadModes": [
            {"value": "truncate_reload", "label": "Truncate and reload", "status": "supported",
             "note": "Existing loaders: CREATE TABLE IF NOT EXISTS, TRUNCATE, execute_values."},
            {"value": "append", "label": "Append (no truncate)", "status": "planned",
             "note": "Loaders always truncate today; append needs a loader flag."},
        ],
        "incrementalLoad": {"value": "incremental", "label": "Incremental (watermark) load", "status": "planned",
                            "note": "Extractors filter by DATE_FROM/DATE_TO only and keep no watermark state."},
        "documentIncremental": {"value": "documents", "label": "Incremental — changed documents", "status": "supported",
                                "note": "Pipeline-wide: change signals (created / changed dates, document flow, change "
                                        "log) find the changed documents since the watermark; their rows are replaced "
                                        "in staging. Watermark per pipeline in <schema>.portal_load_state."},
        "mergeStrategies": [
            {"value": "upsert", "label": "Upsert (INSERT … ON CONFLICT)", "status": "planned",
             "note": "Needs typed staging with a unique key; staging is all-TEXT today."},
            {"value": "merge", "label": "MERGE (PostgreSQL 15+)", "status": "planned"},
            {"value": "append", "label": "Append only", "status": "planned"},
        ],
        "deleteHandling": [
            {"value": "ignore", "label": "Ignore deletions", "status": "supported"},
            {"value": "soft_delete", "label": "Soft-delete via SAP deletion flag", "status": "planned"},
            {"value": "periodic_full_reconcile", "label": "Periodic full key reconcile", "status": "planned"},
        ],
        "scheduling": {"value": "scheduler", "label": "Built-in scheduler", "status": "supported",
                       "note": "Runs active pipelines at their scheduled time (IST) while the portal API is running; "
                               "missed and failed runs are e-mailed (Settings → Scheduler & e-mail alerts)."},
        "liveTableDiscovery": {"value": "dd03l", "label": "Live table discovery (DD02L / DD03L)", "status": "supported",
                               "note": "Read from SAP through the same RFC read function as the extractors."},
    }
