"""
VA05 Sales Orders - INCREMENTAL extraction (S/4HANA)
=====================================================

Loads only the sales orders that are NEW or CHANGED since the last successful run, and loads each of them
COMPLETELY (header, items, schedule lines, partners, status, document flow, delivery lines, customer, material
text, employee) into the same staging tables as VA05_Sale_Orders.py (stg_sap_va05_*).

Why not just a date window on AUDAT
-----------------------------------
AUDAT (document date) is a business date. An order dated 2025 can be changed, delivered or rejected today; a
window on AUDAT misses that, and widening the window re-reads every order each night. So this script works out
WHICH orders moved, then re-reads only those, whole.

How a changed order is recognised (the watermark signals)
---------------------------------------------------------
  signal            table.field        catches
  vbak_created      VBAK.ERDAT         new orders (creation date, never back-dated; AUDAT can be)
  vbak_changed      VBAK.AEDAT         edits of the order header and most item edits (header "changed on")
  vbap_created      VBAP.ERDAT         items added to an older order
  vbap_changed      VBAP.AEDAT         item edits: quantity, rejection reason, material, plant
  follow_on_docs    VBFA.ERDAT         deliveries, goods issues, invoices, returns created against an order
                                       (these change the order's delivery / billing status WITHOUT touching VBAK.AEDAT)
  delivery_changed  LIPS.AEDAT         delivery item edits (e.g. storage location LGORT, shown in VA05)
  change_log        CDHDR.UDATE        every logged change of object class VERKBELEG (optional: needs the change log
                                       and authorisation for CDHDR; skipped with a warning otherwise)

Time fields (VBAK.ERZET, CDHDR.UTIME ...) are not needed: dates are compared with an overlap of 2 days, and
documents are replaced by key, so re-reading the overlap never creates duplicates. Business dates (AUDAT, VDATU,
VBEP.EDATU) are used only by --mode full. Run --list-date-fields to see every date / time column of these
tables in YOUR system, with the role given to each.

Usage (PICFARE venv, from any folder)
-------------------------------------
  First time (sets the watermark):  python VA05_Sale_Orders_Incremental.py --mode full --date-from 20250101
  Every day after that:             python VA05_Sale_Orders_Incremental.py
  See what would be loaded:         python VA05_Sale_Orders_Incremental.py --dry-run
  Re-read changes since a date:     python VA05_Sale_Orders_Incremental.py --since 20261101
  Date / time columns of the tables: python VA05_Sale_Orders_Incremental.py --list-date-fields
  Also run the load procedure:      ... --call-proc   (only once prc_load_sap_sales_order_va05 is known to
                                     replace orders by VBELN; see the note below)

  Company codes: --company-codes 1100,3100 or env COMPANY_CODES (default 1100), one watermark per company code.

Staging and the load procedure
------------------------------
The staging tables receive the delta set (truncate + insert in ONE transaction), exactly like one 15-day batch of
VA05_Sale_Orders_Orchestrator.py. CALL sap_stg_hana.prc_load_sap_sales_order_va05() then has to REPLACE the
orders found in staging (delete by VBELN, insert); if it only appends, changed orders would be counted twice.
Check it before using --call-proc:
    SELECT pg_get_functiondef('sap_stg_hana.prc_load_sap_sales_order_va05'::regproc);

Control tables (created automatically in the staging schema):
    etl_incremental_watermark  (object_name, company_code, watermark_date ...)
    etl_incremental_run        (one row per run: signals, rows per table, status, error)

Exit code 0 = success, 1 = failure, 2 = wrong arguments / no watermark yet.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]          # ...\PICFARE FINAL
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from extractor.incremental import ObjectSpec, Signal, TableDef, DOC, run  # noqa: E402

SAP_SYSTEM = "HANA"

# Partner functions exactly as in VA05_Sale_Orders.py.
# NOTE: VA05_Sale_Orders.py selects the sold-to party with PARVW = '' (blank), which matches no partner row; the
# internal SAP code of the sold-to party is 'AG'. Kept identical here so both scripts fill staging the same way;
# set VA05_SOLD_TO_PARVW=AG (and change VA05_Sale_Orders.py the same way) to fix it.
SOLD_TO_PARVW = os.getenv("VA05_SOLD_TO_PARVW", "")
EMPLOYEE_PARVW = os.getenv("VA05_EMPLOYEE_PARVW", "ZM")

COMPANY = "BUKRS_VF IN ( {companies} )"

SPEC = ObjectSpec(
    name="VA05",
    title="VA05 Sales Orders",
    system=SAP_SYSTEM,
    stg_prefix="stg_sap_va05",
    doc_key="VBELN",
    procedure="CALL sap_stg_hana.prc_load_sap_sales_order_va05();",
    overlap_days=2,
    full_anchor_where="AUDAT >= '{date_from}' AND AUDAT <= '{date_to}'",
    signals=[
        Signal("vbak_created", "VBAK", "ERDAT", "VBELN", extra=COMPANY, why="new orders"),
        Signal("vbak_changed", "VBAK", "AEDAT", "VBELN", extra=COMPANY, why="header changed on"),
        Signal("vbap_created", "VBAP", "ERDAT", "VBELN", optional=True, why="items added later"),
        Signal("vbap_changed", "VBAP", "AEDAT", "VBELN", optional=True, why="items changed"),
        Signal("follow_on_docs", "VBFA", "ERDAT", "VBELV", why="deliveries / invoices / returns against an order"),
        Signal("delivery_changed", "LIPS", "AEDAT", "VGBEL", optional=True, why="delivery items changed"),
        Signal("change_log", "CDHDR", "UDATE", "OBJECTID", extra="OBJECTCLAS = 'VERKBELEG'", optional=True,
               to_key=lambda r: r.get("OBJECTID", "")[:10], why="logged changes (VERKBELEG)"),
    ],
    tables=[
        # anchor: the changed orders of these company codes
        TableDef("VBAK", ["VBELN", "AUDAT", "BSTNK", "WAERK", "VKGRP", "KUNNR", "BUKRS_VF", "GBSTK",
                  "VBTYP", "AUART", "VKORG"], "VBELN", DOC,
                extra=COMPANY, key_out={"KUNNR": "KUNNR"}, description="Sales Document Header"),
        TableDef("VBAP", ["VBELN", "POSNR", "MATNR", "ARKTX", "KWMENG", "KBMENG", "NETWR", "VRKME", "LGORT", "WERKS", "GBSTA"],
                 "VBELN", DOC, key_out={"MATNR": "MATNR"}, description="Sales Document Item"),
        TableDef("VBEP", ["VBELN", "POSNR", "EDATU", "ETENR", "WMENG", "BMENG"], "VBELN", DOC,
                 description="Schedule Lines"),
        TableDef("VBPA", ["VBELN", "POSNR", "PARVW", "KUNNR"], "VBELN", DOC, extra=f"PARVW = '{SOLD_TO_PARVW}'",
                 key_out={"KUNNR": "KUNNR"}, description="Partners - sold-to"),
        TableDef("VBPA", ["VBELN", "POSNR", "PARVW", "PERNR", "KUNNR"], "VBELN", DOC,
                 extra=f"PARVW = '{EMPLOYEE_PARVW}'", key_out={"PERNR": "PERNR"}, stg_name="vbpa_er",
                 description="Partners - employee responsible"),
        TableDef("VBUK", ["VBELN", "GBSTK"], "VBELN", DOC, description="Header Status"),
        TableDef("VBUP", ["VBELN", "POSNR", "GBSTA"], "VBELN", DOC, description="Item Status"),
        TableDef("VBFA", ["VBELV", "POSNV", "VBELN", "POSNN", "VBTYP_N"], "VBELV", DOC, description="Document Flow"),
        TableDef("KNA1", ["KUNNR", "NAME1"], "KUNNR", "KUNNR", description="Customer Master"),
        TableDef("MAKT", ["MATNR", "MAKTX"], "MATNR", "MATNR", extra="SPRAS = 'E'", description="Material Text"),
        TableDef("LIPS", ["VBELN", "POSNR", "LGORT"], "VGBEL", DOC, description="Delivery Items"),
        TableDef("PA0002", ["PERNR", "VORNA", "NACHN", "GBORT", "NATIO", "VNAMC", "NCHMC"], "PERNR", "PERNR",
                 extra="BEGDA <= '{today}' AND ENDDA >= '{today}'", description="HR Personal Data"),
    ],
    date_field_notes={
        "VBAK.ERDAT": "watermark: created on",
        "VBAK.ERZET": "time only; the 2-day overlap makes it unnecessary",
        "VBAK.AEDAT": "watermark: changed on",
        "VBAK.AUDAT": "business date: --mode full window",
        "VBAK.VDATU": "business date (requested delivery)",
        "VBAP.ERDAT": "watermark: item created on",
        "VBAP.ERZET": "time only",
        "VBAP.AEDAT": "watermark: item changed on",
        "VBEP.EDATU": "business date (schedule line)",
        "VBFA.ERDAT": "watermark: follow-on document created",
        "VBFA.ERZET": "time only",
        "LIPS.ERDAT": "covered by VBFA.ERDAT",
        "LIPS.AEDAT": "watermark: delivery item changed on",
        "CDHDR.UDATE": "watermark: change log date",
        "CDHDR.UTIME": "time only",
        "PA0002.BEGDA": "validity (current record = today)",
        "PA0002.ENDDA": "validity (current record = today)",
    },
    extra_discovery_tables=["LIKP"],
)

if __name__ == "__main__":
    sys.exit(run(SPEC))
