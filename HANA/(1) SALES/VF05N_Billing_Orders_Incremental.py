"""
VF05N Billing Documents - INCREMENTAL extraction (S/4HANA)
===========================================================

Loads only the billing documents that are NEW or CHANGED since the last successful run, each one COMPLETE
(header, items, sales-executive partner, customer, warehouse, employee name, material valuation), into the same
staging tables as VF05N_Billing_Orders.py (stg_sap_vf05n_*).

Why not a window on FKDAT
-------------------------
FKDAT (billing date) is a business date and can be back-dated: an invoice created today with yesterday's or
last month's billing date falls outside a "today" window for good. Billing documents are almost never edited
after creation, but three things do change later, and each has its own signal.

How a new or changed billing document is recognised (the watermark signals)
---------------------------------------------------------------------------
  signal               table.field     catches
  billing_created      VBRK.ERDAT      every new billing document, whatever its billing date
  billing_changed      VBRK.AEDAT      later edits of the header ("changed on")
  cancelled_originals  VBRK.ERDAT +    a cancellation is a NEW document (caught above) whose SFAKN points to the
                       VBRK.SFAKN      cancelled original; the original's FKSTO flag changes, so it is re-read too
  posted_to_fi         BKPF.CPUDT      release to accounting (VBRK.RFBSK changes) creates an FI document with
                       (AWTYP = VBRK)  AWKEY = billing number; optional: needs read access to BKPF

Time fields (VBRK.ERZET, BKPF.CPUTM) are not needed: dates are compared with an overlap of 2 days and documents
are replaced by key. Run --list-date-fields to see every date / time column of these tables in YOUR system.

Usage (PICFARE venv)
--------------------
  First time (sets the watermark):  python VF05N_Billing_Orders_Incremental.py --mode full --date-from 20250101
  Every day after that:             python VF05N_Billing_Orders_Incremental.py
  See what would be loaded:         python VF05N_Billing_Orders_Incremental.py --dry-run
  Date / time columns of the tables: python VF05N_Billing_Orders_Incremental.py --list-date-fields
  Also run the load procedure:      ... --call-proc   (only once prc_load_sap_billing_order_vf05n is known to
                                     replace documents by VBELN)

  Company codes: --company-codes 1100,3100 or env COMPANY_CODES (default 1100), one watermark per company code.
  Same optional filters as VF05N_Billing_Orders.py: env VF05N_BILLING_TYPES, VF05N_POSTING_STATUS
  (comma-separated), EXECUTIVE_PARTNER_FUNC (default VE).

Staging, procedure and control tables: as in VA05_Sale_Orders_Incremental.py.
    SELECT pg_get_functiondef('sap_stg_hana.prc_load_sap_billing_order_vf05n'::regproc);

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

EXECUTIVE_PARTNER_FUNC = os.getenv("EXECUTIVE_PARTNER_FUNC", "VE")
BILLING_TYPES = [t.strip() for t in os.getenv("VF05N_BILLING_TYPES", "").split(",") if t.strip()]
POSTING_STATUS = [s.strip() for s in os.getenv("VF05N_POSTING_STATUS", "").split(",") if s.strip()]


def _anchor_filter() -> str:
    parts = ["BUKRS IN ( {companies} )"]
    if BILLING_TYPES:
        parts.append("FKART IN ( " + " , ".join(f"'{t}'" for t in BILLING_TYPES) + " )")
    if POSTING_STATUS:
        parts.append("RFBSK IN ( " + " , ".join(f"'{s}'" for s in POSTING_STATUS) + " )")
    return " AND ".join(parts)


COMPANY = "BUKRS IN ( {companies} )"

SPEC = ObjectSpec(
    name="VF05N",
    title="VF05N Billing Documents",
    system=SAP_SYSTEM,
    stg_prefix="stg_sap_vf05n",
    doc_key="VBELN",
    procedure="CALL sap_stg_hana.prc_load_sap_billing_order_vf05n();",
    overlap_days=2,
    full_anchor_where="FKDAT >= '{date_from}' AND FKDAT <= '{date_to}'",
    signals=[
        Signal("billing_created", "VBRK", "ERDAT", "VBELN", extra=COMPANY, why="new billing documents"),
        Signal("billing_changed", "VBRK", "AEDAT", "VBELN", extra=COMPANY, why="header changed on"),
        Signal("cancelled_originals", "VBRK", "ERDAT", "VBELN", extra=COMPANY + " AND SFAKN <> ''",
               fields=["SFAKN"], to_key=lambda r: r.get("SFAKN", ""), why="originals of new cancellations"),
        Signal("posted_to_fi", "BKPF", "CPUDT", "AWKEY", extra=COMPANY + " AND AWTYP = 'VBRK'", optional=True,
               to_key=lambda r: r.get("AWKEY", "")[:10], why="released to accounting"),
    ],
    tables=[
        TableDef("VBRK", ["VBELN", "FKART", "FKTYP", "VBTYP", "FKDAT", "VKORG", "VTWEG", "KUNAG", "KUNRG", "NETWR",
                          "WAERK", "MWSBK", "RFBSK", "ERNAM", "BUKRS", "ERDAT", "ERZET", "BELNR", "GJAHR", "FKSTO",
                          "SFAKN", "BSTNK_VF", "SPART", "ZTERM"],
                 "VBELN", DOC, extra=_anchor_filter(), key_out={"KUNAG": "KUNAG"}, description="Billing Header"),
        TableDef("VBRP", ["VBELN", "POSNR", "MATNR", "ARKTX", "FKIMG", "VRKME", "WAVWR", "VKBUR", "LGORT", "WERKS",
                          "NETWR", "GSBER"],
                 "VBELN", DOC, key_out={"MATNR": "MATNR", "WERKS": "WERKS"}, description="Billing Items"),
        TableDef("VBPA", ["VBELN", "POSNR", "PARVW", "PERNR"], "VBELN", DOC,
                 extra=f"PARVW = '{EXECUTIVE_PARTNER_FUNC}'", key_out={"PERNR": "PERNR"},
                 description="Partners - sales executive"),
        TableDef("KNA1", ["KUNNR", "NAME1", "NAME2", "ORT01", "LAND1"], "KUNNR", "KUNAG", description="Customer"),
        TableDef("T001L", ["WERKS", "LGORT", "LGOBE"], "WERKS", "WERKS", description="Storage Locations"),
        TableDef("PA0001", ["PERNR", "ENAME", "SNAME", "BUKRS", "WERKS", "BEGDA", "ENDDA"], "PERNR", "PERNR",
                 extra="ENDDA = '99991231'", description="Employee (current record)"),
        TableDef("MBEW", ["MATNR", "BWKEY", "STPRS", "VERPR"], "MATNR", "MATNR", description="Material Valuation"),
    ],
    date_field_notes={
        "VBRK.ERDAT": "watermark: created on",
        "VBRK.ERZET": "time only; the 2-day overlap makes it unnecessary",
        "VBRK.AEDAT": "watermark: changed on",
        "VBRK.FKDAT": "business date: --mode full window (can be back-dated)",
        "VBRP.ERDAT": "item created (same day as header)",
        "BKPF.CPUDT": "watermark: FI document entered (release to accounting)",
        "BKPF.CPUTM": "time only",
        "BKPF.BUDAT": "posting date: business date, not a watermark",
        "PA0001.BEGDA": "validity",
        "PA0001.ENDDA": "validity (current record = 99991231)",
    },
)

if __name__ == "__main__":
    sys.exit(run(SPEC))
