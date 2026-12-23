"""
ZUE Sales Register (ZSD_UE_DTLS) — UPS replication pipeline
===========================================================
Rebuilds the client's custom ZUE sales register (program ZSD_UE_DTLS) from
standard SAP tables, stages the raw data in PostgreSQL, builds the final
83-column register table, and exports it to Excel in the same layout as the
ZUE export (4 header lines + 2 blank lines + header row on line 7).

Base      : HANA/(1) SALES/VF05N_Billing_Orders.py  (VBRK / VBRP / VBPA / KNA1 /
            PA0001 / MBEW pattern) extended with the extra ZUE columns.
Location  : UPS/(1) SALES. Uses connections.py and .env from the PICFARE FINAL root.
Connection: SAP from UPS_ROUTER, UPS_ASHOST, UPS_SYSNR, UPS_CLIENT, UPS_USER,
            UPS_PASSWD, UPS_LANG in .env. PostgreSQL from PG_* in .env.
Query     : UPS/POSTGRES QUERIES/Sales Queries/zue_sales_register_ups_postgres.sql

Run
---
    python "UPS/(1) SALES/ZUE_Sales_Register_UPS.py" --from 01.05.2026 --to 31.05.2026
    python "UPS/(1) SALES/ZUE_Sales_Register_UPS.py" --from 01.05.2026 --to 31.05.2026 ^
           --compare "ZUE_EXPORT_01.05.2026_31.05.2026.XLSX"

    --compare checks the result against a real ZUE export, keyed on
    Billing Document + Line Item, and writes a per-column match report.

Grain: one row per billing item (VBRK.VBELN + VBRP.POSNR), same as ZUE.

ZUE column → source (★ = derived, ✓ checked against the May-2026 export)
-----------------------------------------------------------------------
Billing Document          VBRK.VBELN (leading zeros removed)
Created on                VBRK.ERDAT
Customer Code / name      VBRK.KUNAG / KNA1.NAME1
Customer Segment          VBRK.KDGRP → T151T.KTEXT
Material / Description    VBRP.MATNR / VBRP.ARKTX
Invoice Quantity          VBRP.FKIMG
Sales Amount (INR)      ★ VBRP.NETWR × VBRK.KURRF                       ✓ 99.99%
Billing Type              VBRK.FKART
Line Item                 VBRP.POSNR
Sales Organization        VBRK.VKORG
Material Cost           ★ VBRP.WAVWR × VBRK.KURRF
HSN Code                  VBRP.STEUC if present, else MARC.STEUC     (verify)
Gross Margin %          ★ (Sales INR − Material Cost) / Sales INR × 100,
                            rounded to 2 dp then to 0 dp (ABAP-style)  ✓ 100%
Material Group / Desc.    VBRP.MATKL / T023T.WGBEZ
Exchange Rate             VBRK.KURRF
Distributed Channel       VBRK.VTWEG → TVTWT.VTEXT
Net / Gross Weight(KG)    VBRP.NTGEW / VBRP.BRGEW (converted to KG)
Customer Part. No.        VBAP.KDMAT (sales order item)
PO No. / Custmor PO Date  VBKD.BSTKD / VBKD.BSTDK (fallback VBAK, VBRK.BSTNK_VF)
Net Sales value           VBRP.NETWR
Sales Person              VBPA(VE).PERNR → PA0001.ENAME, else VBRP.VKGRP → TVGRT
Actual Sales val (w/o dis)★ price conditions (PRCD_ELEMENTS / KONV)
Net sales Val + Tax     ★ NETWR + CGST + SGST + IGST                    ✓ 100%
Document Currency         VBRK.WAERK
ShipToParty / Description VBPA(WE).KUNNR / KNA1.NAME1
Batch                     VBRP.CHARG
PaymentTerms              VBRK.ZTERM
Delivery Date             VBEP.EDATU (first schedule line), fallback VBAK.VDATU
Sub Group / Description   MARA.EXTWG / MARA.WRKST                     (verify)
Sch Qty                   VBAP.KWMENG
SO Exc Rate               VBKD.KURSK
CGST/SGST/IGST rate+amt ★ JOCG / JOSG,JOUG / JOIG conditions; rate = KWERT/KAWRT  ✓ 100%
Discount / Discount %   ★ discount conditions; % = Discount / Actual × 100   ✓ 100%
SO LINE / SO Number       VBRP.AUPOS / VBRP.AUBEL
SO Created Date           VBAK.ERDAT
Party GSTN                KNA1.STCD3
Customer Grouping         KNA1.KONZS
Country                   KNA1.LAND1 → T005T.LANDX
Payment Date/GL/Desc/Amt  invoice BSEG(KOART=D).AUGBL → clearing BKPF/BSEG first
                          debit G/L line → SKAT.TXT50                     (verify)
FG PRICE                ★ Material Cost / Invoice Quantity               ✓ 100%
RM COST                 ★ RM Price × Gross Weight                        ✓ 100%
TCS % / Value / Base      JTC1 condition
Packlist No.              VBRP.VGBEL when VGTYP = 'J'                    (verify)
Bal proj sales vale     ★ Sales INR − Project Value                     ✓ 100%
%AGE, %AGE VALUE,
Project Life/Value        constant 0 (every row is 0 in the export)

Custom (Z) logic in ZSD_UE_DTLS — NOT in standard tables, output as blank
until the ABAP source (SE38 → ZSD_UE_DTLS) is shared:
  LPSB customer, B/L No, B/L Date, Final Destination, Export invoice no,
  LUT Number, LUT Date, Custom Header, RM Price (→ RM COST), Pre-Carriage By,
  Container No, Dispatch Date, Carting Date, Excise no/date (blank in export).
"""

from __future__ import annotations

import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))          # UPS/(n) MODULE
_UPS_DIR = os.path.dirname(_THIS_DIR)                             # UPS
_ROOT_DIR = os.path.dirname(_UPS_DIR)                             # PICFARE FINAL (connections.py, .env)
for _p in (_THIS_DIR, _ROOT_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# connections.py first: loads .env and registers the SAP RFC SDK + libpq DLLs.
from connections import get_postgres_connection  # noqa: E402

import argparse  # noqa: E402
import csv  # noqa: E402
import logging  # noqa: E402
import time  # noqa: E402
from collections import defaultdict  # noqa: E402
from datetime import date, datetime, timedelta  # noqa: E402
from decimal import Decimal  # noqa: E402
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple  # noqa: E402

import pyrfc  # noqa: E402
from psycopg2 import extras  # noqa: E402
from pyrfc import ABAPApplicationError, ABAPRuntimeError, CommunicationError, LogonError  # noqa: E402


# ═════════════════════════════════════════════════════════════════════════════
# CONFIGURATION  (everything can be overridden from .env)
# ═════════════════════════════════════════════════════════════════════════════

def _env_list(name: str, default: str = "") -> List[str]:
    return [v.strip().upper() for v in os.getenv(name, default).split(",") if v.strip()]


STAGING_SCHEMA: str = os.getenv("STAGING_SCHEMA_UPS", "sap_stg_ups")
STG_PREFIX: str = "stg_ups_zue_"
FINAL_TABLE: str = os.getenv("ZUE_FINAL_TABLE", "zue_sales_register")

# Field on VBRK used for the date selection (ZUE selection screen date).
DATE_FIELD: str = os.getenv("ZUE_DATE_FIELD", "FKDAT").upper()

# Billing types found in the ZUE exports (May + Jan 2026). Set ZUE_BILLING_TYPES= (empty) for all.
BILLING_TYPES: List[str] = _env_list(
    "ZUE_BILLING_TYPES", "ZI10,ZIF1,ZIF5,ZIF9,G2,ZG2,ZCND,ZERD,ZREN,ZREL,ZDEX")
SALES_ORGS: List[str] = _env_list("ZUE_SALES_ORGS", "")          # export shows UPPL, UPS, ULPL
COMPANY_CODES: List[str] = _env_list("ZUE_COMPANY_CODES", "")
EXCLUDE_CANCELLED: bool = os.getenv("ZUE_EXCLUDE_CANCELLED", "Y").upper() in ("Y", "YES", "1", "TRUE")

# Pricing condition types (India GST standard defaults).
CGST_CONDITIONS: List[str] = _env_list("ZUE_CGST_CONDITIONS", "JOCG")
SGST_CONDITIONS: List[str] = _env_list("ZUE_SGST_CONDITIONS", "JOSG,JOUG")
IGST_CONDITIONS: List[str] = _env_list("ZUE_IGST_CONDITIONS", "JOIG")
TCS_CONDITIONS: List[str] = _env_list("ZUE_TCS_CONDITIONS", "JTC1")
# Empty = rule-based: price = condition class 'B' (not statistical);
# discount = condition class 'A', negative, not statistical, not tax.
# After the first run, read the condition summary in the log and pin exact types here.
PRICE_CONDITIONS: List[str] = _env_list("ZUE_PRICE_CONDITIONS", "")
DISCOUNT_CONDITIONS: List[str] = _env_list("ZUE_DISCOUNT_CONDITIONS", "")

# Condition table: AUTO tries PRCD_ELEMENTS (S/4HANA) then KONV (ECC).
CONDITION_TABLE: str = os.getenv("ZUE_CONDITION_TABLE", "AUTO").upper()

KEY_CHUNK_SIZE: int = int(os.getenv("ZUE_KEY_CHUNK_SIZE", "500"))
MAX_BUFFER_WIDTH: int = min(int(os.getenv("MAX_BUFFER_WIDTH", "480")), 512)
MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
RETRY_DELAY_S: float = float(os.getenv("RETRY_DELAY_S", "5"))
LANGU: str = os.getenv("ZUE_TEXT_LANGUAGE", "E")

OUTPUT_DIR: str = os.getenv("ZUE_OUTPUT_DIR", os.path.join(_ROOT_DIR, "Claude outputs"))

# Exact ZUE header row (83 columns, duplicates included, export order).
EXCEL_HEADERS: List[str] = [
    "Billing Document", "Created on", "Customer Code", "Customer name", "Customer Segment",
    "Material", "Description", "Invoice Quantity", "Sales Amount (INR)", "Billing Type",
    "Line Item", "LPSB customer", "Sales Organization", "Material Cost", "HSN Code",
    "Gross Margin %", "Material Group", "Exchange Rate", "Distributed Channel",
    "Material Group Desc.", "Net Weight(KG)", "Customer Part. No.", "Gross Weight(KG)",
    "PO No.", "Net Sales value", "Sales Person", "Actual Sales val(WITHOUT DIS.)", "B/L No",
    "Net sales Val + Tax", "B/L Date", "Document Currency", "ShipToParty", "Batch",
    "Description", "Final Destination", "PaymentTerms", "Delivery Date", "Custmor PO Date",
    "%AGE", "%AGE VALUE", "Excise no", "Excise date", "Sub Group", "Sub Group Description",
    "Sch Qty", "SO Exc Rate", "Cgst rate %", "Cgst amount", "Sgst rate %", "Cgst amount",
    "Igst rate %", "Igst amount", "Discount", "Discount %", "Export invoice no", "LUT Number",
    "LUT Date", "SO LINE", "SO Number", "SO Created Date", "Custom Header", "Party GSTN",
    "Payment Date", "Payment Bank GL", "Payment Bank Desc.", "Payment Amount",
    "Customer Grouping", "Country", "RM Price", "RM COST", "FG PRICE", "TCS %", "TCS Value",
    "TCS Base Value", "Packlist No.", "Pre-Carriage By", "Container No", "Dispatch Date",
    "Project Life", "Project Value", "Bal proj sales vale", "Carting Date", "S/C NO",
]
assert len(EXCEL_HEADERS) == 83


# ═════════════════════════════════════════════════════════════════════════════
# Logging
# ═════════════════════════════════════════════════════════════════════════════

def _build_logger(run_id: str) -> logging.Logger:
    log_dir = os.getenv("LOG_DIR", os.path.join(_THIS_DIR, "logs"))
    os.makedirs(log_dir, exist_ok=True)
    log = logging.getLogger(f"zue_ups.{run_id}")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()
    fh = logging.FileHandler(os.path.join(log_dir, f"zue_sales_register_ups_{run_id}.log"), encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", "%Y-%m-%d %H:%M:%S"))
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", "%H:%M:%S"))
    log.addHandler(fh)
    log.addHandler(ch)
    return log


# ═════════════════════════════════════════════════════════════════════════════
# SAP connection (UPS_* in .env, via connections.py)
# ═════════════════════════════════════════════════════════════════════════════

def build_sap_params() -> Tuple[Dict[str, str], str]:
    """UPS SAP connection from .env: UPS_ROUTER, UPS_ASHOST, UPS_SYSNR, UPS_CLIENT,
    UPS_USER, UPS_PASSWD, UPS_LANG (see connections.get_sap_params)."""
    from connections import get_sap_params, missing_sap_params

    missing = missing_sap_params("UPS")
    if missing:
        raise SystemExit("UPS SAP connection is not configured in .env — missing: " + ", ".join(missing))
    return get_sap_params("UPS"), ".env (UPS_*)"


class SAPReader:
    def __init__(self, log: logging.Logger) -> None:
        self._log = log
        self._params, self._source = build_sap_params()
        self.conn: Optional[pyrfc.Connection] = None
        self.user = self._params.get("user", "")
        self._connect()

    def _connect(self) -> None:
        for attempt in range(1, 4):
            try:
                self._log.info("Connecting to SAP %s client %s as %s (source: %s), attempt %d/3",
                               self._params.get("ashost", self._params.get("mshost", "?")),
                               self._params.get("client"), self.user, self._source, attempt)
                self.conn = pyrfc.Connection(**self._params)
                attrs = self.conn.get_connection_attributes()
                self._log.info("Connected: SID=%s release=%s", attrs.get("sysId"), attrs.get("partnerRel"))
                return
            except LogonError:
                self._log.exception("SAP logon failed — check user/password/client.")
                raise
            except CommunicationError as exc:
                self._log.warning("Connection attempt %d failed: %s", attempt, exc)
                if attempt == 3:
                    raise
                time.sleep(5)

    def read(self, table: str, fields: List[str], options: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """One BBP_RFC_READ_TABLE call, all rows (ROWCOUNT=0), retried on comms errors."""
        for attempt in range(1, MAX_RETRIES + 2):
            try:
                res = self.conn.call(
                    "BBP_RFC_READ_TABLE", QUERY_TABLE=table, DELIMITER="|",
                    FIELDS=[{"FIELDNAME": f} for f in fields], OPTIONS=options, ROWCOUNT=0,
                )
                out_fields = [f["FIELDNAME"] for f in res.get("FIELDS", [])] or fields
                rows: List[Dict[str, str]] = []
                for r in res.get("DATA", []):
                    vals = r["WA"].split("|")
                    rows.append({f: _clean(v) for f, v in zip(out_fields, vals)})
                return rows
            except (ABAPApplicationError, ABAPRuntimeError):
                raise
            except CommunicationError as exc:
                if attempt > MAX_RETRIES:
                    raise
                self._log.warning("[%s] communication error (%s) — reconnecting, retry %d", table, exc, attempt)
                time.sleep(RETRY_DELAY_S)
                self._connect()

    def field_widths(self, table: str) -> Dict[str, int]:
        """DD03L field lengths; empty dict means the table is unknown in this system."""
        try:
            res = self.read("DD03L", ["FIELDNAME", "LENG"],
                            [{"TEXT": f"TABNAME = '{table}' AND AS4LOCAL = 'A'"}])
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[%s] DD03L lookup failed (%s) — using fallback widths.", table, exc)
            return {}
        widths: Dict[str, int] = {}
        for r in res:
            try:
                widths[r["FIELDNAME"]] = max(1, int(r["LENG"]))
            except (ValueError, KeyError):
                continue
        return widths

    def close(self) -> None:
        if self.conn:
            self.conn.close()
            self.conn = None


def _clean(value: str) -> str:
    v = (value or "").strip().replace("\x00", "")
    return "".join(ch for ch in v if ord(ch) >= 32 or ch in "\t")


# ═════════════════════════════════════════════════════════════════════════════
# RFC WHERE-clause builders (each OPTIONS row ≤ 72 chars)
# ═════════════════════════════════════════════════════════════════════════════

def _format_options(where: str) -> List[Dict[str, str]]:
    rows, cur = [], ""
    for word in where.split():
        if cur and len(cur) + len(word) + 1 > 72:
            rows.append({"TEXT": cur.rstrip()})
            cur = ""
        cur += word + " "
    if cur.strip():
        rows.append({"TEXT": cur.rstrip()})
    return rows


def _quote(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def _in_list(field: str, values: Sequence[str]) -> str:
    return f"{field} IN ({', '.join(_quote(v) for v in values)})"   # spaces → can wrap at 72 chars


def _in_options(field: str, values: Sequence[str], extra: str = "") -> List[Dict[str, str]]:
    """( FIELD IN (...) OR FIELD IN (...) ) AND extra — parenthesised so `extra` applies to all."""
    rows: List[Dict[str, str]] = []
    vals = sorted(values)
    i, first = 0, True
    while i < len(vals):
        prefix = f"( {field} IN (" if first else f"OR {field} IN ("
        room = 72 - len(prefix) - 1
        chunk: List[str] = []
        used = 0
        while i < len(vals):
            q = _quote(vals[i])
            need = len(q) + (1 if chunk else 0)
            if chunk and used + need > room:
                break
            chunk.append(q)
            used += need
            i += 1
        rows.append({"TEXT": prefix + ",".join(chunk) + ")"})
        first = False
    rows.append({"TEXT": ")"})
    if extra:
        rows.extend(_format_options("AND " + extra))
    return rows


# ═════════════════════════════════════════════════════════════════════════════
# Runtime key sets (filled while extracting; drive later passes)
# ═════════════════════════════════════════════════════════════════════════════
KEYS: Dict[str, Set[str]] = defaultdict(set)
RUN: Dict[str, Any] = {"date_from": "", "date_to": "", "condition_source": ""}


def _vbrk_options_per_day() -> List[List[Dict[str, str]]]:
    d0 = datetime.strptime(RUN["date_from"], "%Y%m%d").date()
    d1 = datetime.strptime(RUN["date_to"], "%Y%m%d").date()
    out = []
    d = d0
    while d <= d1:
        where = f"{DATE_FIELD} = '{d:%Y%m%d}'"
        if BILLING_TYPES:
            where += " AND " + _in_list("FKART", BILLING_TYPES)
        if SALES_ORGS:
            where += " AND " + _in_list("VKORG", SALES_ORGS)
        if COMPANY_CODES:
            where += " AND " + _in_list("BUKRS", COMPANY_CODES)
        if EXCLUDE_CANCELLED:
            where += " AND FKSTO <> 'X'"
        out.append(_format_options(where))
        d += timedelta(days=1)
    return out


def _inverted_date(yyyymmdd: str, days_back: int = 0) -> str:
    """TCURR.GDATU is stored inverted (99999999 − YYYYMMDD); later dates → smaller GDATU."""
    d = datetime.strptime(yyyymmdd, "%Y%m%d").date() - timedelta(days=days_back)
    return str(99999999 - int(d.strftime("%Y%m%d")))


def _bukrs_extra() -> str:
    return _in_list("BUKRS", sorted(KEYS["BUKRS"])) if KEYS["BUKRS"] else ""


def _and(*parts: str) -> str:
    return " AND ".join(p for p in parts if p)


# ═════════════════════════════════════════════════════════════════════════════
# TABLE DEFINITIONS (execution order matters)
#   key_filter : (field, key-set name) → IN filter built from earlier passes
#   extra      : static / callable extra WHERE (ANDed)
#   key_out    : column → key-set name collected for later passes
#   optional   : failure is logged and an empty staging table is kept
# ═════════════════════════════════════════════════════════════════════════════
TABLES: List[Dict[str, Any]] = [
    {   # 1 — Billing header (anchor, one call per day)
        "table": "VBRK", "stg": "vbrk",
        "columns": ["VBELN", "FKART", "FKTYP", "VBTYP", "FKDAT", "ERDAT", "VKORG", "VTWEG", "SPART",
                    "KUNAG", "KUNRG", "KDGRP", "NETWR", "MWSBK", "WAERK", "KURRF", "KNUMV", "ZTERM",
                    "BSTNK_VF", "XBLNR", "BUKRS", "BELNR", "GJAHR", "FKSTO", "SFAKN", "RFBSK", "ERNAM"],
        "pk": ["VBELN"],
        "anchor": True,
        "key_out": {"VBELN": "VBELN", "KUNAG": "KUNNR", "KNUMV": "KNUMV", "BUKRS": "BUKRS",
                    "BELNR": "BELNR_INV", "VTWEG": "VTWEG", "KDGRP": "KDGRP", "WAERK": "WAERK"},
    },
    {   # 2 — Billing items
        "table": "VBRP", "stg": "vbrp",
        "columns": ["VBELN", "POSNR", "MATNR", "ARKTX", "MATKL", "FKIMG", "VRKME", "NETWR", "WAVWR",
                    "NTGEW", "BRGEW", "GEWEI", "CHARG", "WERKS", "LGORT", "VKBUR", "VKGRP",
                    "AUBEL", "AUPOS", "VGBEL", "VGPOS", "VGTYP",
                    "STEUC"],   # HSN on the billing item where the release has it; else MARC
        "pk": ["VBELN", "POSNR"],
        "key_filter": ("VBELN", "VBELN"),
        "key_out": {"MATNR": "MATNR", "WERKS": "WERKS", "AUBEL": "AUBEL", "VKGRP": "VKGRP",
                    "MATKL": "MATKL", "VGBEL": "VGBEL"},
    },
    {   # 3 — Partners: ship-to (WE) + sales employee (VE)
        "table": "VBPA", "stg": "vbpa",
        "columns": ["VBELN", "POSNR", "PARVW", "KUNNR", "PERNR"],
        "pk": ["VBELN", "POSNR", "PARVW"],
        "key_filter": ("VBELN", "VBELN"),
        "extra": "PARVW IN ('WE','VE')",
        "key_out": {"KUNNR": "KUNNR", "PERNR": "PERNR"},
    },
    {   # 4 — Pricing conditions (GST, price, discount, TCS)
        "table": "@CONDITIONS", "stg": "conditions",
        "columns": ["KNUMV", "KPOSN", "STUNR", "ZAEHK", "KSCHL", "KBETR", "KPEIN", "KRECH", "KAWRT",
                    "KWERT", "WAERS", "KOAID", "KINAK", "KSTAT"],
        "pk": ["KNUMV", "KPOSN", "STUNR", "ZAEHK"],
        "key_filter": ("KNUMV", "KNUMV"),
    },
    {   # 5 — Sales order header
        "table": "VBAK", "stg": "vbak",
        "columns": ["VBELN", "ERDAT", "AUART", "BSTNK", "BSTDK", "VDATU", "KUNNR"],
        "pk": ["VBELN"], "key_filter": ("VBELN", "AUBEL"), "optional": True,
    },
    {   # 6 — Sales order items (customer part no, scheduled qty)
        "table": "VBAP", "stg": "vbap",
        "columns": ["VBELN", "POSNR", "MATNR", "KDMAT", "KWMENG"],
        "pk": ["VBELN", "POSNR"], "key_filter": ("VBELN", "AUBEL"), "optional": True,
    },
    {   # 7 — Sales order business data (PO no/date, SO exchange rate)
        "table": "VBKD", "stg": "vbkd",
        "columns": ["VBELN", "POSNR", "BSTKD", "BSTDK", "KURSK", "ZTERM"],
        "pk": ["VBELN", "POSNR"], "key_filter": ("VBELN", "AUBEL"), "optional": True,
    },
    {   # 8 — Sales order schedule lines (delivery date)
        "table": "VBEP", "stg": "vbep",
        "columns": ["VBELN", "POSNR", "ETENR", "EDATU", "WMENG", "BMENG", "MBDAT", "WADAT"],
        "pk": ["VBELN", "POSNR", "ETENR"], "key_filter": ("VBELN", "AUBEL"), "optional": True,
    },
    {   # 8b — Sales order partners (ship-to when the billing doc has none)
        "table": "VBPA", "stg": "vbpa_so",
        "columns": ["VBELN", "POSNR", "PARVW", "KUNNR"],
        "pk": ["VBELN", "POSNR", "PARVW"],
        "key_filter": ("VBELN", "AUBEL"), "extra": "PARVW = 'WE'",
        "key_out": {"KUNNR": "KUNNR"}, "optional": True,
    },
    {   # 8c — Deliveries (delivery / goods-issue dates)
        "table": "LIKP", "stg": "likp",
        "columns": ["VBELN", "LFDAT", "WADAT", "WADAT_IST", "KODAT"],
        "pk": ["VBELN"], "key_filter": ("VBELN", "VGBEL"), "optional": True,
    },
    {   # 8d — Document flow from delivery (packing list / proforma / shipment candidates)
        "table": "VBFA", "stg": "vbfa",
        "columns": ["VBELV", "POSNV", "VBELN", "POSNN", "VBTYP_N", "ERDAT"],
        "pk": ["VBELV", "POSNV", "VBELN", "POSNN", "VBTYP_N"],
        "key_filter": ("VBELV", "VGBEL"), "extra": "VBTYP_N IN ('U','8','X','J')",
        "optional": True,
    },
    {   # 9 — Customers (sold-to + ship-to)
        "table": "KNA1", "stg": "kna1",
        "columns": ["KUNNR", "NAME1", "NAME2", "ORT01", "LAND1", "STCD3", "KONZS"],
        "pk": ["KUNNR"], "key_filter": ("KUNNR", "KUNNR"), "key_out": {"LAND1": "LAND1"},
    },
    {   # 9b — Customer sales-area data (customer group, payment terms)
        "table": "KNVV", "stg": "knvv",
        "columns": ["KUNNR", "VKORG", "VTWEG", "SPART", "KDGRP", "ZTERM", "KONDA", "KVGR1"],
        "pk": ["KUNNR", "VKORG", "VTWEG", "SPART"],
        "key_filter": ("KUNNR", "KUNNR"), "optional": True,
    },
    {   # 9c — Material valuation (cost fallback when VPRS/WAVWR is zero)
        "table": "MBEW", "stg": "mbew",
        "columns": ["MATNR", "BWKEY", "BWTAR", "VPRSV", "VERPR", "STPRS", "PEINH"],
        "pk": ["MATNR", "BWKEY", "BWTAR"], "key_filter": ("MATNR", "MATNR"),
        "extra": lambda: _in_list("BWKEY", sorted(KEYS["WERKS"])) if KEYS["WERKS"] else "",
        "optional": True,
    },
    {   # 9e — Exchange rates to INR, all rate types (ZUE values exports at a customs rate)
        "table": "TCURR", "stg": "tcurr",
        "columns": ["KURST", "FCURR", "TCURR", "GDATU", "UKURS", "FFACT", "TFACT"],
        "pk": ["KURST", "FCURR", "TCURR", "GDATU"],
        "key_filter": ("FCURR", "WAERK"),
        "extra": lambda: f"TCURR = 'INR' AND GDATU <= '{_inverted_date(RUN['date_from'], 400)}'",
        "optional": True,
    },
    {   # 9d — Company code → chart of accounts (correct G/L text)
        "table": "T001", "stg": "t001",
        "columns": ["BUKRS", "KTOPL", "WAERS"],
        "pk": ["BUKRS"], "key_filter": ("BUKRS", "BUKRS"), "optional": True,
    },
    {   # 10 — Material master (sub group / grade)
        "table": "MARA", "stg": "mara",
        "columns": ["MATNR", "MATKL", "EXTWG", "WRKST", "NORMT"],
        "pk": ["MATNR"], "key_filter": ("MATNR", "MATNR"), "key_out": {"EXTWG": "EXTWG"},
        "optional": True,
    },
    {   # 11 — Plant data (HSN code)
        "table": "MARC", "stg": "marc",
        "columns": ["MATNR", "WERKS", "STEUC"],
        "pk": ["MATNR", "WERKS"], "key_filter": ("MATNR", "MATNR"),
        "extra": lambda: _in_list("WERKS", sorted(KEYS["WERKS"])) if KEYS["WERKS"] else "",
        "optional": True,
    },
    # 12–17 — Text tables
    {"table": "T151T", "stg": "t151t", "columns": ["SPRAS", "KDGRP", "KTEXT"], "pk": ["SPRAS", "KDGRP"],
     "where": lambda: f"SPRAS = '{LANGU}'", "optional": True},
    {"table": "TVTWT", "stg": "tvtwt", "columns": ["SPRAS", "VTWEG", "VTEXT"], "pk": ["SPRAS", "VTWEG"],
     "where": lambda: f"SPRAS = '{LANGU}'", "optional": True},
    {"table": "T005T", "stg": "t005t", "columns": ["SPRAS", "LAND1", "LANDX"], "pk": ["SPRAS", "LAND1"],
     "where": lambda: f"SPRAS = '{LANGU}'", "optional": True},
    {"table": "T023T", "stg": "t023t", "columns": ["SPRAS", "MATKL", "WGBEZ", "WGBEZ60"],
     "pk": ["SPRAS", "MATKL"], "where": lambda: f"SPRAS = '{LANGU}'", "optional": True},
    {"table": "TVGRT", "stg": "tvgrt", "columns": ["SPRAS", "VKGRP", "BEZEI"], "pk": ["SPRAS", "VKGRP"],
     "where": lambda: f"SPRAS = '{LANGU}'", "optional": True},
    {   # 18 — Sales employee names (HR may not be in use → optional)
        "table": "PA0001", "stg": "pa0001",
        "columns": ["PERNR", "SUBTY", "OBJPS", "SPRPS", "ENDDA", "BEGDA", "SEQNR", "ENAME"],
        "pk": ["PERNR", "SUBTY", "OBJPS", "SPRPS", "ENDDA", "BEGDA", "SEQNR"],
        "key_filter": ("PERNR", "PERNR"), "extra": "ENDDA = '99991231'", "optional": True,
    },
    {   # 19 — Invoice customer line → clearing (payment) document
        "table": "BSEG", "stg": "bseg_inv",
        "columns": ["BUKRS", "BELNR", "GJAHR", "BUZEI", "KOART", "KUNNR", "AUGDT", "AUGBL", "SHKZG", "DMBTR"],
        "pk": ["BUKRS", "BELNR", "GJAHR", "BUZEI"],
        "key_filter": ("BELNR", "BELNR_INV"),
        "extra": lambda: _and("KOART = 'D'", _bukrs_extra()),
        "key_out": {"AUGBL": "AUGBL"}, "optional": True,
    },
    {   # 20 — Clearing document headers (to resolve fiscal year)
        "table": "BKPF", "stg": "bkpf_clr",
        "columns": ["BUKRS", "BELNR", "GJAHR", "BUDAT", "BLART"],
        "pk": ["BUKRS", "BELNR", "GJAHR"],
        "key_filter": ("BELNR", "AUGBL"), "extra": _bukrs_extra, "optional": True,
    },
    {   # 21 — Clearing document G/L lines (bank GL + amount)
        "table": "BSEG", "stg": "bseg_clr",
        "columns": ["BUKRS", "BELNR", "GJAHR", "BUZEI", "KOART", "HKONT", "SHKZG", "DMBTR"],
        "pk": ["BUKRS", "BELNR", "GJAHR", "BUZEI"],
        "key_filter": ("BELNR", "AUGBL"),
        "extra": lambda: _and("KOART = 'S'", _bukrs_extra()),
        "key_out": {"HKONT": "HKONT"}, "optional": True,
    },
    {   # 22 — G/L account texts
        "table": "SKAT", "stg": "skat",
        "columns": ["SPRAS", "KTOPL", "SAKNR", "TXT20", "TXT50"],
        "pk": ["SPRAS", "KTOPL", "SAKNR"],
        "key_filter": ("SAKNR", "HKONT"), "extra": lambda: f"SPRAS = '{LANGU}'", "optional": True,
    },
]


# ═════════════════════════════════════════════════════════════════════════════
# PostgreSQL
# ═════════════════════════════════════════════════════════════════════════════

class Postgres:
    def __init__(self, log: logging.Logger) -> None:
        self._log = log
        self.conn = get_postgres_connection()
        self.cur = self.conn.cursor()
        self.cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{STAGING_SCHEMA}";')
        self._create_helpers()
        self.conn.commit()

    def _create_helpers(self) -> None:
        s = STAGING_SCHEMA
        # SAP RFC returns negatives with a trailing minus ("123.45-").
        self.cur.execute(f"""
            CREATE OR REPLACE FUNCTION "{s}".sap_num(t text) RETURNS numeric
            LANGUAGE sql IMMUTABLE AS $f$
              SELECT CASE
                WHEN t IS NULL OR btrim(t) = '' THEN NULL
                WHEN btrim(t) ~ '^-?([0-9]+\\.?[0-9]*|\\.[0-9]+)-$'
                  THEN -1 * rtrim(btrim(t), '-')::numeric
                WHEN btrim(t) ~ '^-?([0-9]+\\.?[0-9]*|\\.[0-9]+)$'
                  THEN btrim(t)::numeric
                ELSE NULL END
            $f$;""")
        self.cur.execute(f"""
            CREATE OR REPLACE FUNCTION "{s}".sap_date(t text) RETURNS date
            LANGUAGE sql IMMUTABLE AS $f$
              SELECT CASE WHEN t ~ '^[0-9]{{8}}$' AND t <> '00000000'
                          THEN to_date(t, 'YYYYMMDD') END
            $f$;""")

    def recreate(self, stg: str, columns: List[str]) -> str:
        name = f'"{STAGING_SCHEMA}"."{STG_PREFIX}{stg}"'
        cols = ", ".join(f'"{c.lower()}" TEXT' for c in columns)
        self.cur.execute(f"DROP TABLE IF EXISTS {name};")
        self.cur.execute(f"CREATE TABLE {name} ({cols}, load_ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP);")
        self.conn.commit()
        return name

    def insert(self, name: str, columns: List[str], rows: List[List[str]]) -> None:
        if rows:
            col_sql = ", ".join(f'"{c.lower()}"' for c in columns)
            extras.execute_values(self.cur, f"INSERT INTO {name} ({col_sql}) VALUES %s", rows, page_size=2000)
        self.conn.commit()

    def close(self) -> None:
        try:
            self.cur.close()
        finally:
            self.conn.close()


# ═════════════════════════════════════════════════════════════════════════════
# Extraction
# ═════════════════════════════════════════════════════════════════════════════

def _chunks_with_pk(columns: List[str], pk: List[str], widths: Dict[str, int]) -> List[List[str]]:
    """Split columns to fit the RFC buffer; every chunk carries the PK so rows merge by key."""
    pk_w = sum(widths.get(c, 100) + 1 for c in pk)
    out: List[List[str]] = []
    cur: List[str] = []
    used = pk_w
    for c in [c for c in columns if c not in pk]:
        w = widths.get(c, 100) + 1
        if cur and used + w > MAX_BUFFER_WIDTH:
            out.append(pk + cur)
            cur, used = [], pk_w
        cur.append(c)
        used += w
    out.append(pk + cur)
    return out


def _option_sets(tdef: Dict[str, Any]) -> List[List[Dict[str, str]]]:
    extra = tdef.get("extra", "")
    extra = extra() if callable(extra) else extra
    if tdef.get("anchor"):
        return _vbrk_options_per_day()
    if "key_filter" in tdef:
        field, key = tdef["key_filter"]
        vals = sorted(KEYS[key])
        return [_in_options(field, vals[i:i + KEY_CHUNK_SIZE], extra)
                for i in range(0, len(vals), KEY_CHUNK_SIZE)]
    where = tdef.get("where", "")
    where = where() if callable(where) else where
    return [_format_options(_and(where, extra))]


def _resolve_table(sap: SAPReader, tdef: Dict[str, Any], log: logging.Logger) -> Tuple[str, Dict[str, int]]:
    if tdef["table"] != "@CONDITIONS":
        return tdef["table"], sap.field_widths(tdef["table"])
    candidates = ["PRCD_ELEMENTS", "KONV"] if CONDITION_TABLE == "AUTO" else [CONDITION_TABLE]
    for cand in candidates:
        w = sap.field_widths(cand)
        if w:
            RUN["condition_source"] = cand
            log.info("Pricing conditions source: %s", cand)
            return cand, w
    RUN["condition_source"] = candidates[-1]
    return candidates[-1], {}


def extract(tdef: Dict[str, Any], sap: SAPReader, pg: Postgres, log: logging.Logger) -> int:
    columns: List[str] = list(dict.fromkeys(tdef["columns"]))
    pk: List[str] = tdef["pk"]
    stg_name = pg.recreate(tdef["stg"], columns)   # created even if extraction fails
    table, widths = _resolve_table(sap, tdef, log)

    read_cols = columns
    if widths:   # drop fields that don't exist in this SAP release (kept blank in staging)
        missing = [c for c in columns if c not in widths]
        if missing:
            log.warning("[%s] fields not in this system, left blank: %s", table, missing)
            read_cols = [c for c in columns if c in widths]

    option_sets = _option_sets(tdef)
    if "key_filter" in tdef and not option_sets:
        log.info("[%s → %s] no keys from earlier passes — skipped.", table, tdef["stg"])
        return 0

    chunks = _chunks_with_pk(read_cols, pk, widths)
    log.info("[%s → %s] %d call group(s) × %d column chunk(s)", table, tdef["stg"], len(option_sets), len(chunks))

    t0 = time.time()
    total = 0
    for opts in option_sets:
        merged: Dict[Tuple[str, ...], Dict[str, str]] = {}
        for chunk in chunks:
            for r in sap.read(table, chunk, opts):
                merged.setdefault(tuple(r.get(k, "") for k in pk), {}).update(r)
        rows = [[rec.get(c, "") for c in columns] for rec in merged.values()]
        for col, key in tdef.get("key_out", {}).items():
            idx = columns.index(col)
            KEYS[key].update(r[idx] for r in rows if r[idx])
        pg.insert(stg_name, columns, rows)
        total += len(rows)
    log.info("[%s → %s] %d rows in %.1fs", table, tdef["stg"], total, time.time() - t0)
    return total


# ═════════════════════════════════════════════════════════════════════════════
# Final register SQL
# ═════════════════════════════════════════════════════════════════════════════

def _arr(values: List[str]) -> str:
    return "ARRAY[" + ",".join(_quote(v) for v in values) + "]::text[]" if values else "ARRAY[]::text[]"


def build_register_sql() -> str:
    tax = CGST_CONDITIONS + SGST_CONDITIONS + IGST_CONDITIONS + TCS_CONDITIONS
    price_rule = (f"kschl = ANY({_arr(PRICE_CONDITIONS)})" if PRICE_CONDITIONS
                  else "koaid = 'B' AND kstat <> 'X'")
    disc_rule = (f"kschl = ANY({_arr(DISCOUNT_CONDITIONS)})" if DISCOUNT_CONDITIONS
                 else f"koaid = 'A' AND kstat <> 'X' AND kwert < 0 AND NOT (kschl = ANY({_arr(tax)}))")
    S, P = f'"{STAGING_SCHEMA}"', f'"{STAGING_SCHEMA}".{STG_PREFIX}'
    n, d = f"{S}.sap_num", f"{S}.sap_date"

    def rate(prefix: str) -> str:
        # Condition rate as ZUE shows it. KBETR is stored as 9.00 (PRCD_ELEMENTS) or 90.00
        # (KONV, per mille) depending on release: pick the reading closest to KWERT/KAWRT.
        calc = f"(b.{prefix}_amt / NULLIF(b.{prefix}_base, 0) * 100)"
        k = f"b.{prefix}_kbetr"
        return (f"COALESCE(ROUND(CASE WHEN {k} IS NULL OR {calc} IS NULL THEN {calc} "
                f"WHEN ABS(ABS({k}) - ABS({calc})) <= ABS(ABS({k}) / 10 - ABS({calc})) THEN ABS({k}) "
                f"ELSE ABS({k}) / 10 END, 2), 0)")

    return f"""
WITH
hdr AS (
    SELECT vbeln, fkart, vkorg, vtweg, kunag, kdgrp, waerk, knumv, zterm, bstnk_vf, bukrs, belnr, gjahr,
           {d}(erdat) AS erdat,
           CASE WHEN {n}(kurrf) < 0 THEN 1 / ABS({n}(kurrf))
                WHEN COALESCE({n}(kurrf), 0) = 0 THEN 1
                ELSE {n}(kurrf) END AS xrate
    FROM {P}vbrk
),
itm AS (
    SELECT vbeln, posnr, matnr, arktx, matkl, charg, werks, vkgrp, aubel, aupos, vgbel, vgtyp, steuc,
           {n}(fkimg) AS fkimg, {n}(netwr) AS netwr, {n}(wavwr) AS wavwr,
           {n}(ntgew) * CASE upper(gewei) WHEN 'G' THEN 0.001 WHEN 'TO' THEN 1000 ELSE 1 END AS ntgew,
           {n}(brgew) * CASE upper(gewei) WHEN 'G' THEN 0.001 WHEN 'TO' THEN 1000 ELSE 1 END AS brgew
    FROM {P}vbrp
),
cnd AS (
    SELECT knumv, kposn, upper(kschl) AS kschl, COALESCE(koaid, '') AS koaid,
           COALESCE(kstat, '') AS kstat, {n}(kawrt) AS kawrt, {n}(kwert) AS kwert,
           {n}(kbetr) AS kbetr
    FROM {P}conditions
    WHERE COALESCE(kinak, '') = ''
),
c AS (
    SELECT knumv, kposn,
        SUM(kwert) FILTER (WHERE kschl = ANY({_arr(CGST_CONDITIONS)})) AS cgst_amt,
        SUM(kawrt) FILTER (WHERE kschl = ANY({_arr(CGST_CONDITIONS)})) AS cgst_base,
        SUM(kwert) FILTER (WHERE kschl = ANY({_arr(SGST_CONDITIONS)})) AS sgst_amt,
        SUM(kawrt) FILTER (WHERE kschl = ANY({_arr(SGST_CONDITIONS)})) AS sgst_base,
        SUM(kwert) FILTER (WHERE kschl = ANY({_arr(IGST_CONDITIONS)})) AS igst_amt,
        SUM(kawrt) FILTER (WHERE kschl = ANY({_arr(IGST_CONDITIONS)})) AS igst_base,
        MAX(kbetr) FILTER (WHERE kschl = ANY({_arr(CGST_CONDITIONS)})) AS cgst_kbetr,
        MAX(kbetr) FILTER (WHERE kschl = ANY({_arr(SGST_CONDITIONS)})) AS sgst_kbetr,
        MAX(kbetr) FILTER (WHERE kschl = ANY({_arr(IGST_CONDITIONS)})) AS igst_kbetr,
        MAX(kbetr) FILTER (WHERE kschl = ANY({_arr(TCS_CONDITIONS)}))  AS tcs_kbetr,
        SUM(kwert) FILTER (WHERE kschl = ANY({_arr(TCS_CONDITIONS)}))  AS tcs_amt,
        SUM(kawrt) FILTER (WHERE kschl = ANY({_arr(TCS_CONDITIONS)}))  AS tcs_base,
        SUM(kwert) FILTER (WHERE {price_rule}) AS actual,
        SUM(kwert) FILTER (WHERE {disc_rule})  AS disc
    FROM cnd GROUP BY knumv, kposn
),
so_first_sched AS (
    SELECT DISTINCT ON (vbeln, posnr) vbeln, posnr, {d}(edatu) AS edatu
    FROM {P}vbep ORDER BY vbeln, posnr, etenr
),
skat1 AS (
    SELECT DISTINCT ON (saknr) saknr, txt50 FROM {P}skat ORDER BY saknr, ktopl
),
inv_clear AS (      -- invoice customer line → clearing document
    SELECT DISTINCT ON (bukrs, belnr, gjahr) bukrs, belnr, gjahr, augbl, {d}(augdt) AS augdt
    FROM {P}bseg_inv WHERE COALESCE(augbl, '') <> ''
    ORDER BY bukrs, belnr, gjahr, augdt DESC
),
pay AS (            -- first debit G/L line of the clearing document
    SELECT DISTINCT ON (ic.bukrs, ic.belnr, ic.gjahr)
           ic.bukrs, ic.belnr, ic.gjahr, ic.augdt, g.hkont, {n}(g.dmbtr) AS dmbtr
    FROM inv_clear ic
    JOIN {P}bkpf_clr k ON k.bukrs = ic.bukrs AND k.belnr = ic.augbl AND {d}(k.budat) = ic.augdt
    JOIN {P}bseg_clr g ON g.bukrs = k.bukrs AND g.belnr = k.belnr AND g.gjahr = k.gjahr
                      AND g.shkzg = 'S'
    ORDER BY ic.bukrs, ic.belnr, ic.gjahr, g.buzei
),
base AS (
    SELECT h.*, i.posnr, i.matnr, i.arktx, i.matkl, i.charg, i.werks, i.vkgrp, i.aubel, i.aupos, i.steuc,
           i.vgbel, i.vgtyp, i.fkimg, i.netwr, i.ntgew, i.brgew,
           ROUND(i.netwr * h.xrate, 2) AS sales_inr,
           ROUND(i.wavwr * h.xrate, 2) AS mat_cost,
           c.cgst_amt, c.cgst_base, c.sgst_amt, c.sgst_base, c.igst_amt, c.igst_base,
           c.cgst_kbetr, c.sgst_kbetr, c.igst_kbetr, c.tcs_kbetr,
           c.tcs_amt, c.tcs_base, c.actual, COALESCE(c.disc, 0) AS disc
    FROM hdr h
    JOIN itm i ON i.vbeln = h.vbeln
    LEFT JOIN c ON c.knumv = h.knumv AND c.kposn = i.posnr
)
SELECT
    LTRIM(b.vbeln, '0')                                              AS "Billing Document",
    b.erdat                                                          AS "Created on",
    b.kunag                                                          AS "Customer Code",
    ks.name1                                                         AS "Customer name",
    t151.ktext                                                       AS "Customer Segment",
    CASE WHEN b.matnr ~ '^[0-9]+$' THEN LTRIM(b.matnr, '0') ELSE b.matnr END AS "Material",
    b.arktx                                                          AS "Description",
    b.fkimg                                                          AS "Invoice Quantity",
    b.sales_inr                                                      AS "Sales Amount (INR)",
    b.fkart                                                          AS "Billing Type",
    LTRIM(b.posnr, '0')                                              AS "Line Item",
    NULL::text                                                       AS "LPSB customer",
    b.vkorg                                                          AS "Sales Organization",
    b.mat_cost                                                       AS "Material Cost",
    COALESCE(NULLIF(b.steuc, ''), marc.steuc)                        AS "HSN Code",
    ROUND(ROUND((b.sales_inr - b.mat_cost) / NULLIF(b.sales_inr, 0) * 100, 2), 0)
                                                                     AS "Gross Margin %",
    COALESCE(NULLIF(b.matkl, ''), mara.matkl)                        AS "Material Group",
    b.xrate                                                          AS "Exchange Rate",
    tvtwt.vtext                                                      AS "Distributed Channel",
    t023t.wgbez                                                      AS "Material Group Desc.",
    b.ntgew                                                          AS "Net Weight(KG)",
    NULLIF(vbap.kdmat, '')                                           AS "Customer Part. No.",
    b.brgew                                                          AS "Gross Weight(KG)",
    COALESCE(NULLIF(kdi.bstkd, ''), NULLIF(kdh.bstkd, ''), NULLIF(vbak.bstnk, ''), b.bstnk_vf) AS "PO No.",
    b.netwr                                                          AS "Net Sales value",
    COALESCE(NULLIF(pa.ename, ''), NULLIF(tvgrt.bezei, ''))          AS "Sales Person",
    COALESCE(b.actual, b.netwr - b.disc)                             AS "Actual Sales val(WITHOUT DIS.)",
    NULL::text                                                       AS "B/L No",
    b.netwr + COALESCE(b.cgst_amt, 0) + COALESCE(b.sgst_amt, 0) + COALESCE(b.igst_amt, 0)
                                                                     AS "Net sales Val + Tax",
    NULL::date                                                       AS "B/L Date",
    b.waerk                                                          AS "Document Currency",
    COALESCE(NULLIF(wei.kunnr, ''), NULLIF(weh.kunnr, ''), b.kunag)  AS "ShipToParty",
    NULLIF(b.charg, '')                                              AS "Batch",
    kw.name1                                                         AS "Description (Ship-to)",
    NULL::text                                                       AS "Final Destination",
    NULLIF(b.zterm, '')                                              AS "PaymentTerms",
    COALESCE(sch.edatu, {d}(vbak.vdatu))                             AS "Delivery Date",
    COALESCE({d}(kdi.bstdk), {d}(kdh.bstdk), {d}(vbak.bstdk))        AS "Custmor PO Date",
    0                                                                AS "%AGE",
    0                                                                AS "%AGE VALUE",
    NULL::text                                                       AS "Excise no",
    NULL::date                                                       AS "Excise date",
    NULLIF(mara.extwg, '')                                           AS "Sub Group",
    NULLIF(mara.wrkst, '')                                           AS "Sub Group Description",
    {n}(vbap.kwmeng)                                                 AS "Sch Qty",
    ABS(COALESCE({n}(kdi.kursk), {n}(kdh.kursk)))                    AS "SO Exc Rate",
    {rate("cgst")}                              AS "Cgst rate %",
    COALESCE(b.cgst_amt, 0)                                          AS "Cgst amount",
    {rate("sgst")}                              AS "Sgst rate %",
    COALESCE(b.sgst_amt, 0)                                          AS "Cgst amount (SGST)",
    {rate("igst")}                              AS "Igst rate %",
    COALESCE(b.igst_amt, 0)                                          AS "Igst amount",
    b.disc                                                           AS "Discount",
    COALESCE(ROUND(b.disc / NULLIF(COALESCE(b.actual, b.netwr - b.disc), 0) * 100, 2), 0)
                                                                     AS "Discount %",
    NULL::text                                                       AS "Export invoice no",
    NULL::text                                                       AS "LUT Number",
    NULL::date                                                       AS "LUT Date",
    LTRIM(b.aupos, '0')                                              AS "SO LINE",
    b.aubel                                                          AS "SO Number",
    {d}(vbak.erdat)                                                  AS "SO Created Date",
    NULL::text                                                       AS "Custom Header",
    NULLIF(ks.stcd3, '')                                             AS "Party GSTN",
    pay.augdt                                                        AS "Payment Date",
    pay.hkont                                                        AS "Payment Bank GL",
    skat1.txt50                                                      AS "Payment Bank Desc.",
    COALESCE(pay.dmbtr, 0)                                           AS "Payment Amount",
    NULLIF(ks.konzs, '')                                             AS "Customer Grouping",
    t005t.landx                                                      AS "Country",
    NULL::numeric                                                    AS "RM Price",
    NULL::numeric                                                    AS "RM COST",
    ROUND(b.mat_cost / NULLIF(b.fkimg, 0), 2)                        AS "FG PRICE",
    {rate("tcs")}                                AS "TCS %",
    COALESCE(b.tcs_amt, 0)                                           AS "TCS Value",
    COALESCE(b.tcs_base, 0)                                          AS "TCS Base Value",
    CASE WHEN b.vgtyp = 'J' THEN NULLIF(b.vgbel, '') END             AS "Packlist No.",
    NULL::text                                                       AS "Pre-Carriage By",
    NULL::text                                                       AS "Container No",
    NULL::date                                                       AS "Dispatch Date",
    0                                                                AS "Project Life",
    0                                                                AS "Project Value",
    b.sales_inr - 0                                                  AS "Bal proj sales vale",
    NULL::date                                                       AS "Carting Date",
    CASE WHEN b.fkart IN ('ZIF5', 'ZIF9', 'ZDEX') THEN 'SDF FORM' END AS "S/C NO"
FROM base b
LEFT JOIN {P}kna1  ks    ON ks.kunnr = b.kunag
LEFT JOIN {P}vbpa  wei   ON wei.vbeln = b.vbeln AND wei.posnr = b.posnr  AND wei.parvw = 'WE'
LEFT JOIN {P}vbpa  weh   ON weh.vbeln = b.vbeln AND weh.posnr = '000000' AND weh.parvw = 'WE'
LEFT JOIN {P}kna1  kw    ON kw.kunnr = COALESCE(NULLIF(wei.kunnr, ''), NULLIF(weh.kunnr, ''), b.kunag)
LEFT JOIN {P}vbpa  vei   ON vei.vbeln = b.vbeln AND vei.posnr = b.posnr  AND vei.parvw = 'VE'
LEFT JOIN {P}vbpa  veh   ON veh.vbeln = b.vbeln AND veh.posnr = '000000' AND veh.parvw = 'VE'
LEFT JOIN (SELECT DISTINCT ON (pernr) pernr, ename FROM {P}pa0001 ORDER BY pernr, begda DESC) pa
                         ON pa.pernr = COALESCE(NULLIF(vei.pernr, ''), NULLIF(veh.pernr, ''))
LEFT JOIN {P}tvgrt tvgrt ON tvgrt.vkgrp = b.vkgrp
LEFT JOIN {P}t151t t151  ON t151.kdgrp = b.kdgrp
LEFT JOIN {P}tvtwt tvtwt ON tvtwt.vtweg = b.vtweg
LEFT JOIN {P}t005t t005t ON t005t.land1 = ks.land1
LEFT JOIN {P}mara  mara  ON mara.matnr = b.matnr
LEFT JOIN {P}marc  marc  ON marc.matnr = b.matnr AND marc.werks = b.werks
LEFT JOIN {P}t023t t023t ON t023t.matkl = COALESCE(NULLIF(b.matkl, ''), mara.matkl)
LEFT JOIN {P}vbak  vbak  ON vbak.vbeln = b.aubel
LEFT JOIN {P}vbap  vbap  ON vbap.vbeln = b.aubel AND vbap.posnr = b.aupos
LEFT JOIN {P}vbkd  kdi   ON kdi.vbeln  = b.aubel AND kdi.posnr  = b.aupos
LEFT JOIN {P}vbkd  kdh   ON kdh.vbeln  = b.aubel AND kdh.posnr  = '000000'
LEFT JOIN so_first_sched sch ON sch.vbeln = b.aubel AND sch.posnr = b.aupos
LEFT JOIN pay            ON pay.bukrs = b.bukrs AND pay.belnr = b.belnr AND pay.gjahr = b.gjahr
LEFT JOIN skat1          ON skat1.saknr = pay.hkont
ORDER BY b.erdat, b.vbeln, b.posnr
"""


SQL_FILE: str = os.getenv("ZUE_SQL_FILE", os.path.join(_UPS_DIR, "POSTGRES QUERIES", "Sales Queries",
                                                         "zue_sales_register_ups_postgres.sql"))


def build_register(pg: Postgres, log: logging.Logger) -> Tuple[List[str], List[Tuple[Any, ...]]]:
    """Uses zue_sales_register_ups_postgres.sql when present (single source of truth),
    else the built-in query."""
    final = f'"{STAGING_SCHEMA}"."{FINAL_TABLE}"'
    if os.path.exists(SQL_FILE):
        with open(SQL_FILE, encoding="utf-8") as f:
            sql = f.read().strip().rstrip(";")
        log.info("Register query: %s", SQL_FILE)
    else:
        sql = build_register_sql()
        log.info("Register query: built-in (no %s)", SQL_FILE)
    pg.cur.execute(f"DROP TABLE IF EXISTS {final};")
    pg.cur.execute(f"CREATE TABLE {final} AS {sql};")
    pg.conn.commit()
    pg.cur.execute(f"SELECT * FROM {final};")
    cols = [c.name for c in pg.cur.description]
    rows = pg.cur.fetchall()
    log.info("Final register %s: %d rows × %d columns", final, len(rows), len(cols))
    return cols, rows


def log_condition_summary(pg: Postgres, log: logging.Logger) -> None:
    """Shows which condition types exist, to pin price/discount types in .env."""
    s = f'"{STAGING_SCHEMA}"'
    pg.cur.execute(f"""
        SELECT upper(kschl), COALESCE(koaid,''), COALESCE(kstat,''), COUNT(*),
               ROUND(SUM({s}.sap_num(kwert)), 2)
        FROM {s}.{STG_PREFIX}conditions WHERE COALESCE(kinak,'') = ''
        GROUP BY 1, 2, 3 ORDER BY 1;""")
    log.info("Condition types in scope (KSCHL | class | statistical | rows | sum KWERT):")
    for r in pg.cur.fetchall():
        log.info("    %-6s | %-1s | %-1s | %7d | %s", *r)


# ═════════════════════════════════════════════════════════════════════════════
# Export (same layout as the ZUE export) and comparison
# ═════════════════════════════════════════════════════════════════════════════

def _xl(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


def export_register(rows: List[Tuple[Any, ...]], sap_user: str, run_id: str, log: logging.Logger) -> str:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    now = datetime.now()
    preamble = [["Program:", "ZSD_UE_DTLS"], ["User:", sap_user], ["Date:", now.strftime("%d.%m.%Y")],
                ["Time:", now.strftime("%H:%M:%S")], [], []]
    d0 = datetime.strptime(RUN["date_from"], "%Y%m%d").strftime("%d.%m.%Y")
    d1 = datetime.strptime(RUN["date_to"], "%Y%m%d").strftime("%d.%m.%Y")
    base = os.path.join(OUTPUT_DIR, f"ZUE_UPS_{d0}_{d1}_{run_id}")
    try:
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "Data"
        for line in preamble:
            ws.append(line)
        ws.append(EXCEL_HEADERS)
        for r in rows:
            ws.append([_xl(v) for v in r])
        for row in ws.iter_rows(min_row=7):
            for cell in row:
                if isinstance(cell.value, (date, datetime)):
                    cell.number_format = "DD.MM.YYYY"
        path = base + ".xlsx"
        wb.save(path)
    except ImportError:
        path = base + ".csv"
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerows(preamble)
            w.writerow(EXCEL_HEADERS)
            w.writerows([[_xl(v) for v in r] for r in rows])
        log.warning("openpyxl not installed — wrote CSV instead.")
    log.info("Export written: %s", path)
    return path


def _norm(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    if s == "":
        return ""
    try:
        return f"{float(s):.2f}"
    except ValueError:
        return s


def _same(a: Any, b: Any) -> bool:
    na, nb = _norm(a), _norm(b)
    if na == nb:
        return True
    try:
        return abs(float(na) - float(nb)) <= 0.011
    except ValueError:
        return False


def compare_with_zue(path: str, rows: List[Tuple[Any, ...]], run_id: str, log: logging.Logger) -> None:
    from openpyxl import load_workbook
    ws = load_workbook(path, read_only=True, data_only=True).worksheets[0]
    all_rows = list(ws.iter_rows(values_only=True))
    hdr_idx = next(i for i, r in enumerate(all_rows) if r and r[0] == "Billing Document")
    zue = [r for r in all_rows[hdr_idx + 1:] if r and r[0] not in (None, "")]

    def key(r: Sequence[Any]) -> Tuple[str, str]:
        return str(r[0]).strip().lstrip("0"), str(r[10]).strip().lstrip("0")

    sap_map = {key(r): r for r in rows}
    zue_map = {key(r): r for r in zue}
    common = sorted(set(sap_map) & set(zue_map))
    only_sap, only_zue = sorted(set(sap_map) - set(zue_map)), sorted(set(zue_map) - set(sap_map))

    report: List[List[Any]] = []
    samples: List[List[Any]] = []
    for ci, name in enumerate(EXCEL_HEADERS):
        ok, bad = 0, []
        for k in common:
            a, b = sap_map[k][ci], zue_map[k][ci] if ci < len(zue_map[k]) else None
            if _same(a, b):
                ok += 1
            elif len(bad) < 10:
                bad.append((k, a, b))
        pct = round(ok / len(common) * 100, 2) if common else 0
        report.append([ci + 1, name, pct, len(common) - ok])
        samples += [[ci + 1, name, k[0], k[1], _norm(a), _norm(b)] for k, a, b in bad]

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = os.path.join(OUTPUT_DIR, f"ZUE_UPS_compare_{run_id}.csv")
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Rows in SAP extract", len(rows)])
        w.writerow(["Rows in ZUE export", len(zue)])
        w.writerow(["Matched on Billing Document + Line Item", len(common)])
        w.writerow(["Only in SAP extract", len(only_sap)])
        w.writerow(["Only in ZUE export", len(only_zue)])
        w.writerow([])
        w.writerow(["#", "Column", "Match %", "Mismatched rows"])
        w.writerows(report)
        w.writerow([])
        w.writerow(["#", "Column", "Billing Document", "Line Item", "SAP extract", "ZUE export"])
        w.writerows(samples)
        w.writerow([])
        w.writerow(["Only in ZUE export (first 200)"])
        w.writerows([list(k) for k in only_zue[:200]])
        w.writerow(["Only in SAP extract (first 200)"])
        w.writerows([list(k) for k in only_sap[:200]])

    log.info("Compare: SAP %d rows | ZUE %d rows | matched %d | only SAP %d | only ZUE %d",
             len(rows), len(zue), len(common), len(only_sap), len(only_zue))
    for r in report:
        if r[2] < 100:
            log.info("    %2d %-32s %6.2f%%  (%d rows differ)", *r)
    log.info("Compare report: %s", out)


# ═════════════════════════════════════════════════════════════════════════════
# Main
# ═════════════════════════════════════════════════════════════════════════════

def _parse_date(s: str) -> str:
    for fmt in ("%d.%m.%Y", "%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date: {s!r} (use DD.MM.YYYY or YYYYMMDD)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Replicate the ZUE sales register (ZSD_UE_DTLS) for UPS.")
    ap.add_argument("--from", dest="date_from", default=os.getenv("DATE_FROM"), help="DD.MM.YYYY")
    ap.add_argument("--to", dest="date_to", default=os.getenv("DATE_TO"), help="DD.MM.YYYY")
    ap.add_argument("--compare", help="Path to a ZUE export (.XLSX) to compare against")
    ap.add_argument("--no-export", action="store_true", help="Skip the Excel export")
    args = ap.parse_args()
    if not args.date_from or not args.date_to:
        ap.error("--from and --to are required (or DATE_FROM / DATE_TO in .env)")

    RUN["date_from"], RUN["date_to"] = _parse_date(args.date_from), _parse_date(args.date_to)
    KEYS.clear()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log = _build_logger(run_id)
    log.info("=" * 70)
    log.info("ZUE Sales Register — UPS  [run %s]", run_id)
    log.info("%s %s → %s | billing types %s | sales orgs %s | company codes %s | exclude cancelled %s",
             DATE_FIELD, RUN["date_from"], RUN["date_to"], BILLING_TYPES or "ALL",
             SALES_ORGS or "ALL", COMPANY_CODES or "ALL", EXCLUDE_CANCELLED)
    log.info("Staging schema: %s", STAGING_SCHEMA)
    log.info("=" * 70)

    sap: Optional[SAPReader] = None
    pg: Optional[Postgres] = None
    failed: List[str] = []
    try:
        sap = SAPReader(log)
        pg = Postgres(log)
        for tdef in TABLES:
            label = f"{tdef['table']}→{tdef['stg']}"
            try:
                extract(tdef, sap, pg, log)
            except Exception:  # noqa: BLE001
                pg.conn.rollback()
                if tdef.get("optional"):
                    log.warning("[%s] failed — kept empty, related columns will be blank.", label, exc_info=True)
                    failed.append(label + " (optional)")
                else:
                    log.exception("[%s] failed — cannot build the register.", label)
                    return 1

        log_condition_summary(pg, log)
        _, rows = build_register(pg, log)
        if not args.no_export:
            export_register(rows, sap.user, run_id, log)
        if args.compare:
            compare_with_zue(args.compare, rows, run_id, log)
    except Exception:  # noqa: BLE001
        log.exception("Run aborted.")
        return 1
    finally:
        if sap:
            sap.close()
        if pg:
            pg.close()

    log.info("Keys: %d billing docs | %d sales orders | %d customers | %d materials | %d clearing docs",
             len(KEYS["VBELN"]), len(KEYS["AUBEL"]), len(KEYS["KUNNR"]), len(KEYS["MATNR"]), len(KEYS["AUGBL"]))
    if failed:
        log.warning("Optional tables that failed: %s", failed)
    log.info("Done.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nCancelled by user.")
        sys.exit(1)
