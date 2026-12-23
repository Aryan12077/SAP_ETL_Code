r"""
SAP Metadata Extraction — Centralized Registry  (UPS client)
=================================================
UPS copy of HANA\HANA_metadata_extraction.py. Same logic; differences:
  • SAP source  : the UPS S/4HANA system (connections.get_sap_connection("UPS") → .env UPS_* keys; VPN required)
  • Registry    : PostgreSQL database of .env PG_* (Test_DB), schema sap_stg_ups (STAGING_SCHEMA_UPS),
                  table sap_ups_metadata
  • Tables      : the HANA list (same S/4 release family, so portal templates resolve) plus every table the
                  UPS scripts (ZUE, ZGR) read and the UPS custom tables found so far. Tables that do not exist
                  in UPS (e.g. Picfare's Z-tables) are skipped and logged.
Run from the PICFARE FINAL folder:  venv\Scripts\python "UPS\UPS_metadata_extraction.py"

Extracts comprehensive field-level metadata from SAP Dictionary tables
(DD02L, DD02T, DD03L, DD03T, DD04T) and synchronises it into a single
centralised PostgreSQL registry per SAP system type.

Storage architecture
────────────────────
  ECC  → {schema}.sap_ecc_metadata
  HANA → {schema}.sap_hana_metadata

Each row represents one SAP field.  Rows are never deleted — fields
removed from SAP are marked ``is_active = FALSE`` after a complete,
successful metadata discovery.

Version : 3.0.0 (Centralized Registry Edition)

CHANGES vs 2.0.0
─────────────────
  • Replaced per-table PostgreSQL staging tables with ONE centralised
    registry per SAP system type (ECC / HANA).
  • Extended DD03L extraction with POSITION, KEYFLAG, INTTYPE, INTLEN,
    PRECFIELD, REFTABLE, REFFIELD, CHECKTABLE, COMPTYPE.
  • Added DD02L.TABCLASS for table classification.
  • Added DD04T extended texts: SCRTEXT_S, SCRTEXT_M, SCRTEXT_L, REPTEXT.
  • UPSERT-based synchronisation with METADATA_HASH change detection;
    FIRST_DISCOVERED_AT preserved, LAST_UPDATED_AT always refreshed.
  • Batch RFC calls for DD02T, DD02L, DD04T, DD03T — eliminates
    per-element RFC round-trips.
  • Runtime verification of SAP Dictionary field availability per release.
  • SOURCE_CONNECTION_ID to distinguish multiple SAP source systems.
  • Proper PostgreSQL data types (SMALLINT, INTEGER, CHAR, BOOLEAN, …).
  • Indexes on source_connection_id, sap_table_name, sap_field_name.
"""

from __future__ import annotations

import os
import sys

# ── Path setup (identical to VA05_Sale_Orders.py) ──────────────
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_THIS_DIR, os.path.dirname(_THIS_DIR), os.path.dirname(os.path.dirname(_THIS_DIR))):
    if _p not in sys.path:
        sys.path.append(_p)

# connections.py must be imported BEFORE pyrfc / psycopg2 (.env + DLL paths)
from connections import (  # noqa: E402
    get_postgres_connection,
    get_postgres_schema,
    get_sap_connection,
)

import hashlib   # noqa: E402
import logging   # noqa: E402
import time      # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from typing import Any, Dict, List, Optional, Set, Tuple  # noqa: E402

import psycopg2          # noqa: E402
from psycopg2 import extras  # noqa: E402
from pyrfc import (      # noqa: E402
    ABAPApplicationError,
    ABAPRuntimeError,
    CommunicationError,
)


# ═══════════════════════════════════════════════════════════════
# ★  CONFIGURATION
# ═══════════════════════════════════════════════════════════════

SAP_LANG_2_TO_1: Dict[str, str] = {
    "EN": "E",
    "DE": "D",
    "FR": "F",
    "ES": "S",
    "IT": "I",
    "JA": "J",
    "PT": "P",
    "RU": "R",
    "ZH": "1",
    "KO": "3",
}

def normalize_sap_lang(lang: str) -> str:
    """Normalize 2-char ISO language code (e.g. 'EN') to 1-char SAP SPRAS code (e.g. 'E')."""
    clean = lang.strip().upper()
    return SAP_LANG_2_TO_1.get(clean, clean[:1] if clean else "E")

SAP_SYSTEM: str = "UPS"   # fixed: this script only reads the UPS system (SAP_SYSTEM in .env is ignored)
SAP_LANGUAGE: str = os.getenv("UPS_LANG", "EN")
SOURCE_CONNECTION_ID: str = os.getenv("UPS_CONNECTION_ID", SAP_SYSTEM)

# Registry destination per SAP system type
REGISTRY_TABLE_MAP: Dict[str, str] = {
    "ECC":  "sap_ecc_metadata",
    "HANA": "sap_hana_metadata",
    "UPS":  "sap_ups_metadata",
}

# ── SAP tables to extract metadata for (configurable) ─────────
from typing import List

SAP_TABLES: List[str] = [

    # ============================================================
    # 1. MASTER DATA (MM, SD, FI, CO - COMMON)
    # ============================================================

    # Material Master
    "MARA",       # General material master
    "MAKT",       # Material descriptions
    "MARC",       # Material master by plant
    "MARD",       # Storage location data
    "MBEW",       # Material valuation
    "MVKE",       # Material sales data
    "MARM",       # Units of measure for material
    "MLAN",       # Material tax data

    # Customer Master
    "KNA1",       # Customer general data
    "KNB1",       # Customer company-code data
    "KNVV",       # Customer sales-area data
    "KNVP",       # Customer partner functions

    # Vendor Master
    "LFA1",       # Vendor general data
    "LFB1",       # Vendor company-code data
    "LFM1",       # Vendor purchasing-organization data

    # Business Partner
    "BUT000",     # Business partner general data

    # Financial Master Data
    "SKA1",       # G/L account chart-of-accounts data
    "SKB1",       # G/L account company-code data
    "SKAT",       # G/L account descriptions

    # Organizational Master Data
    "T001",       # Company codes
    "T001W",      # Plants
    "T001L",      # Storage locations
    "T001K",      # Valuation areas
    "T024",       # Purchasing groups
    "T024E",      # Purchasing organizations
    "T023",       # Material groups
    "T023T",      # Material group descriptions
    "T134",       # Material types
    "T134T",      # Material type descriptions
    "T006",       # Units of measurement
    "T006A",      # Units of measurement descriptions

    # Controlling Master Data
    "CSKS",       # Cost center master
    "CSKT",       # Cost center descriptions
    "CEPC",       # Profit center master
    "CEPCT",      # Profit center descriptions

    # ============================================================
    # 2. SALES AND DISTRIBUTION (SD)
    # ============================================================

    # Sales Documents
    "VBAK",       # Sales document header
    "VBAP",       # Sales document item
    "VBEP",       # Sales schedule lines
    "VBPA",       # Sales document partners
    "VBKD",       # Sales document business data
    "VBFA",       # Sales document flow
    "VBUK",       # Header status
    "VBUP",       # Item status

    # Deliveries
    "LIKP",       # Delivery header
    "LIPS",       # Delivery item

    # Billing
    "VBRK",       # Billing document header
    "VBRP",       # Billing document item

    # Pricing Conditions
    "KONV",       # Pricing conditions in ECC
    "KONH",       # Conditions header
    "KONP",       # Conditions item

    # Shipment and Handling Units
    "VTTK",       # Shipment header
    "VTTP",       # Shipment items
    "VEKP",       # Handling-unit header
    "VEPO",       # Handling-unit items

    # Sales Configuration
    "TVAK",       # Sales document types
    "TVAKT",      # Sales document type descriptions
    "TVAPT",      # Sales item category descriptions
    "TVST",       # Shipping points
    "VKDFS",      # Sales index / reporting table

    # ============================================================
    # 3. PURCHASE AND PROCUREMENT (MM-PUR)
    # ============================================================

    # Purchase Requisitions
    "EBAN",       # Purchase requisition
    "EBKN",       # Purchase requisition account assignment

    # Purchase Orders
    "EKKO",       # Purchasing document header
    "EKPO",       # Purchasing document item
    "EKET",       # Purchase order schedule lines
    "EKKN",       # Purchase order account assignment
    "EKBE",       # Purchase order history
    "EKES",       # Vendor confirmations
    "EKPA",       # Purchasing document partners

    # Purchasing Info Records
    "EINA",       # Purchasing info record general data
    "EINE",       # Purchasing info record purchasing data

    # Invoice Verification
    "RBKP",       # Logistics invoice verification header
    "RSEG",       # Logistics invoice verification item

    # Purchasing Configuration
    "T161",       # Purchasing document types
    "T161T",      # Purchasing document type descriptions
    "T163",       # Purchasing item category configuration
    "T16FS",      # Release strategy status
    "T024I",      # Purchasing organization / purchasing group configuration

    # ============================================================
    # 4. INVENTORY MANAGEMENT (MM-IM)
    # ============================================================

    # Material Documents
    "MKPF",       # Material document header
    "MSEG",       # Material document item

    # Stock Management
    "MARD",       # Storage-location stock
    "MARC",       # Plant-level material data
    "MBEW",       # Material valuation
    "MCHB",       # Batch stock
    "MCHA",       # Batch master by plant
    "MCH1",       # Batch master at material level
    "MBEWH",      # Material valuation history

    # Reservations
    "RKPF",       # Reservation document header
    "RESB",       # Reservations and dependent requirements

    # Physical Inventory
    "IKPF",       # Physical inventory document header
    "ISEG",       # Physical inventory document items

    # Special Stock
    "MSLB",       # Vendor special stock
    "MSKU",       # Customer special stock
    "MSKA",       # Sales-order stock
    "MSPR",       # Project stock
    "MKOL",       # Subcontracting special stock

    # Inventory Configuration
    "T156",       # Movement types
    "T156T",      # Movement type descriptions

    # Inventory History / Consumption
    "MVER",       # Material consumption
    "S070",       # LIS inventory statistics

    # ============================================================
    # 5. FINANCE AND CONTROLLING (FI/CO)
    # ============================================================

    # General Ledger
    "BKPF",       # Accounting document header
    "BSEG",       # Accounting document line items
    "BSET",       # Tax data for accounting documents
    "BSEC",       # One-time account data

    # Customer Accounting
    "BSID",       # Customer open items
    "BSAD",       # Customer cleared items

    # Vendor Accounting
    "BSIK",       # Vendor open items
    "BSAK",       # Vendor cleared items

    # General Ledger Index Tables
    "BSIS",       # G/L open items
    "BSAS",       # G/L cleared items

    # New General Ledger / Classic G/L
    "FAGLFLEXA",  # New G/L actual line items
    "FAGLFLEXT",  # New G/L totals
    "GLT0",       # Classic G/L totals

    # Payment Processing
    "REGUH",      # Payment program header
    "REGUP",      # Payment program items

    # Accounting Configuration
    "T003",       # Accounting document types
    "T003T",      # Accounting document type descriptions

    # Asset Accounting
    "ANLA",       # Asset master record
    "ANLZ",       # Time-dependent asset allocations
    "ANLB",       # Depreciation terms
    "ANLC",       # Asset value fields
    "ANEP",       # Asset line items
    "ANEK",       # Asset accounting document header
    "ANLH",       # Main asset number
    "ANKA",       # Asset classes
    "ANKT",       # Asset class descriptions
    "T095",       # Asset account determination

    # Controlling
    "COBK",       # CO document header
    "COEP",       # CO actual line items
    "COSP",       # CO external totals
    "COSS",       # CO internal totals
    "COVP",       # CO line-item reporting structure
    "TKA01",      # Controlling area
    "TKA02",      # Company code / controlling area assignment

    # Existing Finance / Reporting Tables
    "FAGL_011QT", # Financial reporting configuration
    "FAGL_011ZC", # Financial reporting configuration

    # ============================================================
    # 6. PRODUCTION PLANNING (PP)
    # ============================================================

    # Production Orders
    "AUFK",       # Order master header
    "AFKO",       # Production order header
    "AFPO",       # Production order item
    "AFVC",       # Production order operations
    "AFVV",       # Operation quantities, dates and values
    "AFRU",       # Production order confirmations

    # Planned Orders / MRP
    "PLAF",       # Planned orders
    "MDKP",       # MRP document header
    "MDTB",       # MRP planning table

    # Bill of Materials (BOM)
    "MAST",       # Material-to-BOM assignment
    "STKO",       # BOM header
    "STPO",       # BOM components
    "STAS",       # BOM item selection

    # Routings / Task Lists
    "PLKO",       # Routing/task list header
    "PLPO",       # Routing/task list operations
    "PLAS",       # Task list operation selection
    "MAPL",       # Material-to-task-list assignment

    # Work Centers and Capacity
    "CRHD",       # Work center header
    "CRCA",       # Work center capacity allocation
    "KAKO",       # Capacity header
    "KBED",       # Capacity requirements

    # Production Configuration / Status
    "MKAL",       # Production versions
    "JEST",       # Object status
    "JCDS",       # Status change history
    "TJ02T",      # System status descriptions
    "TJ30T",      # User status descriptions

    # ============================================================
    # 7. PLANT MAINTENANCE (PM)
    # ============================================================

    # Equipment
    "EQUI",       # Equipment master
    "EQKT",       # Equipment descriptions
    "EQUZ",       # Equipment time segments

    # Functional Locations
    "IFLOT",      # Functional location master
    "IFLOTX",     # Functional location descriptions
    "ILOA",       # Object location and account assignment

    # Maintenance Orders
    "AFIH",       # Maintenance order header
    "AUFK",       # Order master header
    "AFKO",       # Order header data
    "AFVC",       # Maintenance order operations
    "AFVV",       # Maintenance operation quantities
    "AFRU",       # Maintenance order confirmations

    # Maintenance Notifications
    "QMEL",       # Notification header
    "QMIH",       # Notification PM data
    "QMFE",       # Notification items
    "QMMA",       # Notification activities
    "IHPA",       # Maintenance object partners

    # Maintenance Plans
    "MPLA",       # Maintenance plan header
    "MPOS",       # Maintenance plan item
    "MHIS",       # Maintenance plan history

    # Measuring Points and Documents
    "IMPT",       # Measuring points
    "IMRG",       # Measurement documents

    # Maintenance Task Lists
    "PLKO",       # Maintenance task list header
    "PLPO",       # Maintenance task list operations
    "PLAS",       # Task list operation selection
    "MAPL",       # Task list assignment

    # ============================================================
    # 8. CROSS-MODULE / TECHNICAL / CHANGE METADATA
    # ============================================================

    # Change Documents
    "CDHDR",      # Change document header
    "CDPOS",      # Change document items

    # Status Management
    "JEST",       # Object status
    "JCDS",       # Status change history
    "TJ02T",      # System status descriptions
    "TJ30T",      # User status descriptions

    # SAP Transaction Metadata
    "TSTC",       # Transaction codes
    "TSTCT",      # Transaction descriptions
    "TSTCP",      # Parameter transaction definitions
    "TSTCA",      # Transaction authorization check assignments

    # ABAP Repository Metadata
    "TADIR",      # Repository object directory
    "TRDIR",      # ABAP program directory
    "D010INC",    # Program include relationships

    # SAP System Metadata
    "T000",       # SAP client information
    "NRIV",       # Number range intervals

    # Existing tables retained for specialized use
    "LTDX",       # Layout-related metadata
    "DBSTATTORA", # Database statistics / Oracle-specific metadata

        # ============================================================
    # ADDED: tables used by the PICFARE extractors / queries / portal templates
    # ============================================================

    # Organisation, currency, calendar
    "T880",       # Global company data (company master, branch, location)
    "T009",       # Fiscal year variants
    "T009B",      # Fiscal year variant periods
    "TCURC",      # Currency codes
    "TCURT",      # Currency texts
    "TCURX",      # Currency decimal places
    "TCURF",      # Currency conversion factors
    "TCURM",      # Currency conversion settings
    "ADRC",       # Addresses (location master)
    "T005T",      # Country names
    "T005U",      # Region names

    # Finance
    "ACDOCA",     # Universal Journal (S/4HANA only)
    "FAGL_011PC", # Financial statement version - items
    "T011T",      # Financial statement version names
    "T042Z",      # Payment methods
    "LFBK",       # Vendor bank details (personal/bank data)

    # Customer / sales texts
    "T016T",      # Industry names
    "TVGRT",      # Sales group names
    "PA0001",     # HR: organisational assignment (VF05N sales employee)
    "PA0002",     # HR: personal data (VA05 / customer master)

    # Material master texts
    "PGMI",       # Planning material
    "TVM1T",      # Material group 1 texts
    "TVM2T",      # Material group 2 texts
    "TVM3T",      # Material group 3 texts
    "TVM4T",      # Material group 4 texts
    "TVM5T",      # Material group 5 texts

    # Production & maintenance
    "T003P",      # Order type texts
    "T024F",      # Production scheduler texts
    "PMCO",       # PM order cost structure
    "S022",       # LIS: order operation statistics (MCP1)
    "AFWI",       # Goods movements posted later for confirmations
    "MATDOC",     # Material documents (S/4HANA only)
    "DD07T",      # Domain fixed-value texts

    # Custom Z-tables (HANA unless noted)
    "ZGIT",           # Goods in transit
    "ZSHIPMENT01",    # Shipments (ECC goods in transit)
    "ZSHIPMENT02",    # Shipments (ECC goods in transit)
    "ZCUSTOM_TAB",    # Quality / shade / design codes (ZPRODR, ZMPRODR)
    "ZLOOM",          # Looms (ZMPRODR, ZWEFF)
    "ZMACHINENO",     # Machines (ZMPRODR)
    "ZPPCONFIRMATION",# PP confirmations (ZMPRODR)
    "ZPACK",          # Packing (ZPACKPER)
    "ZWEFF",          # Weaving efficiency (ZWEFF)
    "ZOPERATORN",     # Operator master (ZWEFF)

    # Project System budget (CJ31: department-wise budget)
    "PROJ",       # Project definition
    "PRPS",       # WBS elements (responsible cost center / department)
    "BPGE",       # Budget totals: overall values per object
    "BPJA",       # Budget totals: annual values per object
    "BPPE",       # Budget totals: period values per object
    "RPSCO",      # Project info database: costs, revenues, budget by period
    # COEP (CO actual line items) is already listed above
    "COOI",       # Commitment line items (open POs / requisitions)
    "BPBK",       # Budget document header
    "BPEG",       # Budget document lines: overall
    "BPEJ",       # Budget document lines: annual
    "BPEP",       # Budget document lines: period
    "COBRB",

    # Vendor master (XK03 / BP supplier fields)
    "ADR2",       # Telephone and mobile numbers (address)
    "ADR6",       # E-mail addresses (address)
    "BNKA",       # Bank master (bank names, SWIFT)
    "TIBAN",      # IBANs
    "T077Y",      # Vendor account group texts
    "TSAD3T",     # Form-of-address (title) texts
    "T052U",      # Payment terms texts

    # ============================================================
    # UPS: tables read by the UPS scripts that the HANA list does not have
    # ============================================================
    # ZGR details register (UPS\(2) PURCHASE\ZGR_Details_UPS.py)
    "LFBW",       # Vendor withholding tax types
    "T059Z",      # Withholding tax codes (section 194C / 194Q, rate)
    "RBWS",       # Withholding tax on the MIRO invoice
    "WITH_ITEM",  # Withholding tax line items (FI)
    "QALS",       # Inspection lots
    "QAVE",       # Usage decisions
    "AUSP",       # Characteristic values (batch characteristics)
    "CABN",       # Characteristics
    "CABNT",      # Characteristic texts
    "KSSK",       # Object-to-class assignment
    "INOB",       # Configuration objects
    # ZUE sales register (UPS\(1) SALES\ZUE_Sales_Register_UPS.py)
    "PRCD_ELEMENTS",  # Pricing conditions (S/4HANA)
    "TCURR",      # Exchange rates
    "T151T",      # Customer group texts
    "TVTWT",      # Distribution channel texts
    "TVKOT",      # Sales organisation texts
    "T001",       # Company codes
    # UPS custom tables (found in UPS TADIR, packages Z001 / ZDEV / ZUPS)
    "ZMILL_INFO",     # Mill name / mill country per GR line (MBLNR MJAHR ZEILE)
    "ZMKPF",          # GR document -> PO (MBLNR MJAHR -> EBELN)
    "ZCBM_TAB",       # Customer packing dimensions by sales area
    "ZINV_GRDATE",    # GR date per sales document
    "ZEXPORT_INV_VAL",# Export invoice value customers
    "ZLUT_NO",        # LUT numbers (export without tax)
    "ZGST_VENDOR_CLAS",  # GST vendor classification
    # candidates for the ZGR "Withholding tax type" (194Q) and "Vendor Bill No." sources (19 Dec)
    "ZTOV",           # Financially gross turnover (194Q threshold?)
    "ZTDS_VEN_STAT",  # TDS ledger used in report ZFI_VEN_STAT
    "ZTAX_TABLE",     # Taxes (dashboard)
    "ZMIGO_MIR7",     # MIGO / MIRO with MIR7 (parked invoice details)
    "ZGRN",           # GRN details
    "ZPO_LOGIC",      # PO Logics values
    "ZLOGISTICS_TABLE",  # Billing types and condition types
    "ZLCL_FCL",       # LCL and FCL details (CBILL)
    # Dictionary / repository tables, so the portal's Query Tool can look things up without DD03L calls
    "TADIR",      # Repository objects (find custom tables)
    "DD02L",      # Tables
    "DD02T",      # Table texts
    "DD03L",      # Table fields
    "DD04T",      # Data element texts
    "DD07L",      # Domain fixed values
    "CDHDR",      # Change document headers
    "CDPOS",      # Change document items
]
# ── Desired fields from SAP Dictionary tables ─────────────────
# Core fields are expected in every SAP release; extended may be absent.
SAP_TABLES = list(dict.fromkeys(SAP_TABLES))

DD03L_FIELDS: List[str] = [
    # Core
    "TABNAME", "FIELDNAME", "DATATYPE", "LENG", "DECIMALS",
    "ROLLNAME", "DOMNAME",
    # Extended (verified at runtime)
    "POSITION", "KEYFLAG", "INTTYPE", "INTLEN",
    "PRECFIELD", "REFTABLE", "REFFIELD", "CHECKTABLE", "COMPTYPE",
]

DD04T_FIELDS: List[str] = [
    # Core
    "ROLLNAME", "DDLANGUAGE", "DDTEXT",
    # Extended
    "SCRTEXT_S", "SCRTEXT_M", "SCRTEXT_L", "REPTEXT",
]

DD02L_FIELDS: List[str] = ["TABNAME", "TABCLASS"]
DD02T_FIELDS: List[str] = ["TABNAME", "DDLANGUAGE", "DDTEXT"]
DD03T_FIELDS: List[str] = ["TABNAME", "FIELDNAME", "DDLANGUAGE", "DDTEXT"]


# ═══════════════════════════════════════════════════════════════
# LOGGING
# ═══════════════════════════════════════════════════════════════

def _build_logger() -> logging.Logger:
    log_dir = os.getenv("LOG_DIR", "logs")
    os.makedirs(log_dir, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(log_dir, f"sap_metadata_{run_id}.log")

    log = logging.getLogger(f"sap_metadata.{run_id}")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(funcName)s | %(message)s"))

    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%H:%M:%S"))

    log.addHandler(fh)
    log.addHandler(ch)
    log.info("Log file: %s", log_file)
    return log


# ═══════════════════════════════════════════════════════════════
# HELPER FUNCTIONS
# ═══════════════════════════════════════════════════════════════

def compute_metadata_hash(rec: Dict[str, Any]) -> str:
    """SHA-256 of technical metadata fields for change detection."""
    parts = [
        str(rec.get("sap_datatype", "") or ""),
        str(rec.get("sap_length", "") or ""),
        str(rec.get("sap_decimals", "") or ""),
        str(rec.get("sap_data_element", "") or ""),
        str(rec.get("sap_domain", "") or ""),
        str(rec.get("sap_keyflag", "") or ""),
        str(rec.get("sap_inttype", "") or ""),
        str(rec.get("sap_intlen", "") or ""),
        str(rec.get("sap_checktable", "") or ""),
        str(rec.get("sap_comptype", "") or ""),
        str(rec.get("sap_position", "") or ""),
        str(rec.get("sap_precfield", "") or ""),
        str(rec.get("sap_reftable", "") or ""),
        str(rec.get("sap_reffield", "") or ""),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _build_in_options(
    field_name: str,
    values: List[str],
    extra: str = "",
) -> List[Dict[str, str]]:
    """
    Build RFC_READ_TABLE OPTIONS for ``field IN (...)``.
    Respects the 72-character-per-line limit of the OPTIONS parameter.
    Properly encloses OR clauses in parentheses so that 'extra' (e.g. DDLANGUAGE)
    applies to every single IN-condition.
    """
    if not values:
        rows: List[Dict[str, str]] = [{"TEXT": f"{field_name} = '__NO_MATCH__'"}]
        if extra:
            rows.append({"TEXT": f"AND {extra}"})
        return rows

    cleaned = sorted(set(v.strip() for v in values if v.strip()))
    if not cleaned:
        rows = [{"TEXT": f"{field_name} = '__NO_MATCH__'"}]
        if extra:
            rows.append({"TEXT": f"AND {extra}"})
        return rows

    options: List[Dict[str, str]] = []

    if extra:
        options.append({"TEXT": f"{extra} AND ( "})
    else:
        options.append({"TEXT": "( "})

    first_clause = True
    i = 0

    while i < len(cleaned):
        prefix = f"{field_name} IN (" if first_clause else f"OR {field_name} IN ("
        max_content = 72 - len(prefix) - 1          # -1 for closing ')'

        row_vals: List[str] = []
        row_len = 0
        while i < len(cleaned):
            quoted = f"'{cleaned[i]}'"
            need = len(quoted) + (1 if row_vals else 0)   # +1 for comma
            if row_vals and row_len + need > max_content:
                break
            row_vals.append(quoted)
            row_len += need
            i += 1

        options.append({"TEXT": prefix + ",".join(row_vals) + ")"})
        first_clause = False

    options.append({"TEXT": " )"})

    return options


def _safe_int(value: Optional[str], default: Optional[int] = None) -> Optional[int]:
    """Safely convert a string to int."""
    if value is None:
        return default
    v = value.strip() if isinstance(value, str) else str(value).strip()
    if not v:
        return default
    try:
        return int(v)
    except (ValueError, TypeError):
        return default


def _safe_str(value: Optional[str]) -> Optional[str]:
    """Strip whitespace; return None for empty strings."""
    if value is None:
        return None
    v = value.strip()
    return v if v else None


# ═══════════════════════════════════════════════════════════════
# ★  SAP METADATA EXTRACTOR
# ═══════════════════════════════════════════════════════════════

class SAPMetadataExtractor:
    """
    Extracts field-level metadata from SAP Dictionary tables via RFC.

    Extraction strategy (batched):
      1.  Verify which DD03L / DD04T fields exist in this SAP release.
      2.  Batch-fetch DD02T (table descriptions) and DD02L (table class).
      3.  Per table: fetch DD03L field structure.
      4.  Batch-fetch DD04T for all unique data elements (ROLLNAMEs).
      5.  Batch-fetch DD03T for all tables (field description fallback).
      6.  Merge everything into a flat list of record dicts.
    """

    BATCH_CHUNK_SIZE: int = 40   # values per RFC IN-clause batch

    def __init__(
        self,
        system_type: str,
        language: str = "E",
        log: Optional[logging.Logger] = None,
    ) -> None:
        self._system = system_type
        self._language = language
        self._log = log or logging.getLogger(__name__)
        self._source_id = SOURCE_CONNECTION_ID

        self._log.info("Connecting to SAP %s …", system_type)
        self.conn = get_sap_connection(system_type)
        self._log.info("SAP connection established.")

        # Language candidates: primary, then fallbacks
        self._lang_candidates = self._get_lang_candidates()
        self._log.info("Language candidates: %s", self._lang_candidates)

        # Verify field availability in this SAP release
        self._dd03l_fields = self._verify_available_fields("DD03L", DD03L_FIELDS)
        self._dd04t_fields = self._verify_available_fields("DD04T", DD04T_FIELDS)
        self._dd02l_fields = self._verify_available_fields("DD02L", DD02L_FIELDS)

    # ── Language helpers ──────────────────────────────────────

    def _get_lang_candidates(self) -> List[str]:
        """Return ordered list of 1-char SAP language keys to try (e.g. ['E'])."""
        norm = normalize_sap_lang(self._language)
        candidates = [norm]
        if norm != "E":
            candidates.append("E")
        return candidates

    # ── RFC helpers ───────────────────────────────────────────

    def _rfc_read(
        self,
        table: str,
        fields: List[str],
        options: Optional[List[Dict[str, str]]] = None,
    ) -> List[Dict[str, str]]:
        """Call RFC_READ_TABLE and return parsed rows as list of dicts."""
        result = self.conn.call(
            "RFC_READ_TABLE",
            QUERY_TABLE=table,
            DELIMITER="|",
            FIELDS=[{"FIELDNAME": f} for f in fields],
            OPTIONS=options or [],
        )
        parsed: List[Dict[str, str]] = []
        for entry in result.get("DATA", []):
            vals = entry["WA"].split("|")
            # pad if fewer values than expected
            vals += [""] * (len(fields) - len(vals))
            row = {f: v.strip() for f, v in zip(fields, vals)}
            parsed.append(row)
        return parsed

    def _verify_available_fields(
        self, dict_table: str, desired: List[str],
    ) -> List[str]:
        """Check which desired columns actually exist in a SAP table."""
        self._log.info("Verifying fields in %s …", dict_table)
        try:
            rows = self._rfc_read(
                "DD03L",
                ["FIELDNAME"],
                [{"TEXT": f"TABNAME = '{dict_table}' AND AS4LOCAL = 'A'"}],
            )
            available = {r["FIELDNAME"] for r in rows}
            verified = [f for f in desired if f in available]
            missing = [f for f in desired if f not in available]
            if missing:
                self._log.warning(
                    "Fields NOT available in %s (SAP release may differ): %s",
                    dict_table, missing,
                )
            self._log.info(
                "Verified %d/%d fields for %s.",
                len(verified), len(desired), dict_table,
            )
            return verified
        except Exception:
            self._log.warning(
                "Cannot verify %s structure — falling back to core fields.",
                dict_table,
            )
            # Guaranteed core fields
            core = {
                "TABNAME", "FIELDNAME", "DATATYPE", "LENG", "DECIMALS",
                "ROLLNAME", "DOMNAME", "DDTEXT",
            }
            return [f for f in desired if f in core]

    # ── Batch fetchers ────────────────────────────────────────

    def _batch_fetch_dd02l(self, tables: List[str]) -> Dict[str, str]:
        """Fetch TABCLASS from DD02L for all tables."""
        result: Dict[str, str] = {}
        if "TABCLASS" not in self._dd02l_fields:
            self._log.info("DD02L.TABCLASS not available — skipping.")
            return result

        for i in range(0, len(tables), self.BATCH_CHUNK_SIZE):
            chunk = tables[i : i + self.BATCH_CHUNK_SIZE]
            options = _build_in_options("TABNAME", chunk, "AS4LOCAL = 'A'")
            try:
                rows = self._rfc_read("DD02L", self._dd02l_fields, options)
                for row in rows:
                    result[row["TABNAME"]] = row.get("TABCLASS", "")
            except Exception as exc:
                self._log.warning("DD02L batch failed: %s", exc)

        self._log.info("DD02L: fetched table class for %d tables.", len(result))
        return result

    def _batch_fetch_dd02t(self, tables: List[str]) -> Dict[str, str]:
        """Fetch table descriptions from DD02T with language fallback."""
        result: Dict[str, str] = {}
        for lang in self._lang_candidates:
            missing = [t for t in tables if t not in result]
            if not missing:
                break
            for i in range(0, len(missing), self.BATCH_CHUNK_SIZE):
                chunk = missing[i : i + self.BATCH_CHUNK_SIZE]
                options = _build_in_options("TABNAME", chunk, f"DDLANGUAGE = '{lang}'")
                try:
                    rows = self._rfc_read("DD02T", DD02T_FIELDS, options)
                    for row in rows:
                        row_lang = row.get("DDLANGUAGE", "").strip()
                        if row_lang and row_lang != lang:
                            continue
                        if row["TABNAME"] not in result:
                            result[row["TABNAME"]] = row.get("DDTEXT", "")
                except Exception as exc:
                    self._log.warning("DD02T batch (lang=%s) failed: %s", lang, exc)

        self._log.info(
            "DD02T: fetched descriptions for %d/%d tables.", len(result), len(tables),
        )
        return result

    def _fetch_dd03l(self, table: str) -> List[Dict[str, str]]:
        """Fetch field structure from DD03L for a single table."""
        options = [{"TEXT": f"TABNAME = '{table}' AND AS4LOCAL = 'A'"}]
        rows = self._rfc_read("DD03L", self._dd03l_fields, options)
        # Remove technical include fields (names starting with '.')
        return [r for r in rows if not r.get("FIELDNAME", "").startswith(".")]

    def _batch_fetch_dd04t(
        self, rollnames: List[str],
    ) -> Dict[str, Dict[str, str]]:
        """Batch-fetch data element descriptions from DD04T."""
        result: Dict[str, Dict[str, str]] = {}
        if not rollnames:
            return result

        for lang in self._lang_candidates:
            missing = [r for r in rollnames if r not in result]
            if not missing:
                break
            for i in range(0, len(missing), self.BATCH_CHUNK_SIZE):
                chunk = missing[i : i + self.BATCH_CHUNK_SIZE]
                options = _build_in_options(
                    "ROLLNAME", chunk, f"DDLANGUAGE = '{lang}'",
                )
                try:
                    rows = self._rfc_read("DD04T", self._dd04t_fields, options)
                    for row in rows:
                        row_lang = row.get("DDLANGUAGE", "").strip()
                        if row_lang and row_lang != lang:
                            continue
                        rn = row.get("ROLLNAME", "").strip()
                        if rn and rn not in result:
                            result[rn] = row
                except Exception as exc:
                    self._log.warning("DD04T batch (lang=%s) failed: %s", lang, exc)

        self._log.info(
            "DD04T: fetched descriptions for %d/%d data elements.",
            len(result), len(rollnames),
        )
        return result

    def _batch_fetch_dd03t(
        self, tables: List[str],
    ) -> Dict[Tuple[str, str], str]:
        """Batch-fetch field descriptions from DD03T."""
        result: Dict[Tuple[str, str], str] = {}

        for lang in self._lang_candidates:
            for i in range(0, len(tables), self.BATCH_CHUNK_SIZE):
                chunk = tables[i : i + self.BATCH_CHUNK_SIZE]
                options = _build_in_options(
                    "TABNAME", chunk, f"DDLANGUAGE = '{lang}'",
                )
                try:
                    rows = self._rfc_read("DD03T", DD03T_FIELDS, options)
                    for row in rows:
                        row_lang = row.get("DDLANGUAGE", "").strip()
                        if row_lang and row_lang != lang:
                            continue
                        key = (row["TABNAME"], row["FIELDNAME"])
                        if key not in result:   # first language wins
                            result[key] = row.get("DDTEXT", "")
                except Exception as exc:
                    self._log.warning("DD03T batch (lang=%s) failed: %s", lang, exc)

        self._log.info("DD03T: fetched descriptions for %d field entries.", len(result))
        return result

    # ── Main extraction pipeline ──────────────────────────────

    def extract(
        self, tables: List[str],
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """
        Extract complete metadata for all specified SAP tables.

        Returns
        -------
        (records, successful_tables)
            records : flat list of dicts, one per field
            successful_tables : tables whose DD03L extraction succeeded
        """
        self._log.info("━" * 60)
        self._log.info("Starting metadata extraction for %d table(s)", len(tables))
        self._log.info("━" * 60)

        # Step 1 — Table-level metadata (batch)
        table_descs = self._batch_fetch_dd02t(tables)
        table_classes = self._batch_fetch_dd02l(tables)

        # Step 2 — Field structure per table (DD03L)
        all_dd03l: Dict[str, List[Dict[str, str]]] = {}
        successful: List[str] = []
        all_rollnames: Set[str] = set()

        for table in tables:
            try:
                fields = self._fetch_dd03l(table)
                if not fields:
                    self._log.warning(
                        "[%s] No fields in DD03L — table may not exist. Skipping.", table,
                    )
                    continue
                all_dd03l[table] = fields
                successful.append(table)
                for f in fields:
                    rn = f.get("ROLLNAME", "").strip()
                    if rn:
                        all_rollnames.add(rn)
                self._log.info("[%s] DD03L: %d fields found.", table, len(fields))
            except Exception:
                self._log.exception("[%s] DD03L extraction FAILED — skipping.", table)

        if not successful:
            self._log.warning("No tables extracted successfully.")
            return [], []

        # Step 3 — Batch-fetch descriptions
        dd04t_data = self._batch_fetch_dd04t(sorted(all_rollnames))
        dd03t_data = self._batch_fetch_dd03t(successful)

        # Step 4 — Build final records
        all_records: List[Dict[str, Any]] = []
        for table in successful:
            for field in all_dd03l[table]:
                rollname = field.get("ROLLNAME", "").strip()
                record = self._build_record(
                    table=table,
                    field=field,
                    table_desc=table_descs.get(table, ""),
                    table_class=table_classes.get(table, ""),
                    dd04t=dd04t_data.get(rollname, {}),
                    dd03t_text=dd03t_data.get(
                        (table, field["FIELDNAME"]), "",
                    ),
                )
                all_records.append(record)

        self._log.info(
            "Extraction complete: %d records from %d/%d table(s).",
            len(all_records), len(successful), len(tables),
        )
        return all_records, successful

    def _build_record(
        self,
        table: str,
        field: Dict[str, str],
        table_desc: str,
        table_class: str,
        dd04t: Dict[str, str],
        dd03t_text: str,
    ) -> Dict[str, Any]:
        """Merge all metadata sources into a single record dict."""

        data_element_desc = _safe_str(dd04t.get("DDTEXT", ""))
        field_description = _safe_str(dd03t_text)
        field_short  = _safe_str(dd04t.get("SCRTEXT_S", ""))
        field_medium = _safe_str(dd04t.get("SCRTEXT_M", ""))
        field_long   = _safe_str(dd04t.get("SCRTEXT_L", ""))
        field_report = _safe_str(dd04t.get("REPTEXT", ""))

        # Business-name fallback chain:
        # data_element_desc → field_description → long → medium → short → FIELDNAME
        business_name = (
            data_element_desc
            or field_description
            or field_long
            or field_medium
            or field_short
            or field.get("FIELDNAME", "")
        )

        rec: Dict[str, Any] = {
            # Table-level
            "sap_table_name":  table,
            "sap_table_desc":  _safe_str(table_desc),
            "sap_table_class": _safe_str(table_class),
            # Technical field info
            "sap_field_name":  field["FIELDNAME"],
            "sap_position":    _safe_int(field.get("POSITION")),
            "sap_keyflag":     _safe_str(field.get("KEYFLAG")),
            "sap_inttype":     _safe_str(field.get("INTTYPE")),
            "sap_intlen":      _safe_int(field.get("INTLEN")),
            "sap_datatype":    _safe_str(field.get("DATATYPE")),
            "sap_length":      _safe_int(field.get("LENG")),
            "sap_decimals":    _safe_int(field.get("DECIMALS")),
            "sap_data_element": _safe_str(field.get("ROLLNAME")),
            "sap_domain":      _safe_str(field.get("DOMNAME")),
            "sap_precfield":   _safe_str(field.get("PRECFIELD")),
            "sap_reftable":    _safe_str(field.get("REFTABLE")),
            "sap_reffield":    _safe_str(field.get("REFFIELD")),
            "sap_checktable":  _safe_str(field.get("CHECKTABLE")),
            "sap_comptype":    _safe_str(field.get("COMPTYPE")),
            # Business descriptions
            "data_element_desc":  data_element_desc,
            "field_description":  field_description,
            "field_short_text":   field_short,
            "field_medium_text":  field_medium,
            "field_long_text":    field_long,
            "field_report_text":  field_report,
            "field_business_name": business_name,
            # Registry management
            "source_connection_id": self._source_id,
            "sap_system_type":      self._system,
            "sap_language":         self._language,
        }
        rec["metadata_hash"] = compute_metadata_hash(rec)
        return rec

    def close(self) -> None:
        """Close the SAP RFC connection."""
        if self.conn:
            self.conn.close()
            self._log.info("SAP connection closed.")


# ═══════════════════════════════════════════════════════════════
# ★  POSTGRESQL METADATA REGISTRY
# ═══════════════════════════════════════════════════════════════

class MetadataRegistry:
    """
    Manages the centralized metadata registry in PostgreSQL.

    One table per SAP system type (ECC / HANA), with UPSERT-based
    synchronisation that never deletes existing metadata.
    """

    # Columns in INSERT order — must match _record_to_tuple exactly
    _COLUMNS: List[str] = [
        "sap_table_name", "sap_table_desc", "sap_table_class",
        "sap_field_name", "sap_position", "sap_keyflag",
        "sap_inttype", "sap_intlen",
        "sap_datatype", "sap_length", "sap_decimals",
        "sap_data_element", "sap_domain", "sap_precfield",
        "sap_reftable", "sap_reffield",
        "sap_checktable", "sap_comptype",
        "data_element_desc", "field_description",
        "field_short_text", "field_medium_text",
        "field_long_text", "field_report_text",
        "field_business_name",
        "source_connection_id", "sap_system_type", "sap_language",
        "metadata_sync_ts", "is_active", "metadata_hash",
        "first_discovered_at", "last_updated_at",
    ]

    # Columns updated on UPSERT conflict (excludes PK, unique-key
    # columns, and first_discovered_at which must be preserved)
    _UPDATE_COLS: List[str] = [
        "sap_table_desc", "sap_table_class",
        "sap_position", "sap_keyflag", "sap_inttype", "sap_intlen",
        "sap_datatype", "sap_length", "sap_decimals",
        "sap_data_element", "sap_domain", "sap_precfield",
        "sap_reftable", "sap_reffield",
        "sap_checktable", "sap_comptype",
        "data_element_desc", "field_description",
        "field_short_text", "field_medium_text",
        "field_long_text", "field_report_text",
        "field_business_name",
        "sap_system_type",
        "metadata_sync_ts", "is_active", "metadata_hash",
        "last_updated_at",
    ]

    def __init__(
        self,
        system_type: str,
        log: Optional[logging.Logger] = None,
    ) -> None:
        self._system = system_type
        self._log = log or logging.getLogger(__name__)
        self.schema = get_postgres_schema(system_type)
        self.table_name = REGISTRY_TABLE_MAP.get(system_type)
        if not self.table_name:
            raise ValueError(
                f"Unsupported SAP system type: {system_type!r}. "
                f"Expected one of: {list(REGISTRY_TABLE_MAP)}"
            )
        self.fq_table = f'"{self.schema}"."{self.table_name}"'

    # ── DDL ───────────────────────────────────────────────────

    def ensure_registry(self, cursor) -> None:
        """Create the schema and registry table if they do not exist."""
        cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}";')

        sfx = self._system.lower()   # for unique constraint/index names

        ddl = f"""
        CREATE TABLE IF NOT EXISTS {self.fq_table} (
            id                    SERIAL        PRIMARY KEY,

            -- Table-level information
            sap_table_name        VARCHAR(30)   NOT NULL,
            sap_table_desc        VARCHAR(255),
            sap_table_class       VARCHAR(10),

            -- Technical field information
            sap_field_name        VARCHAR(30)   NOT NULL,
            sap_position          SMALLINT,
            sap_keyflag           CHAR(1),
            sap_inttype           CHAR(1),
            sap_intlen            INTEGER,
            sap_datatype          VARCHAR(10),
            sap_length            INTEGER,
            sap_decimals          SMALLINT,
            sap_data_element      VARCHAR(30),
            sap_domain            VARCHAR(30),
            sap_precfield         VARCHAR(30),
            sap_reftable          VARCHAR(30),
            sap_reffield          VARCHAR(30),
            sap_checktable        VARCHAR(30),
            sap_comptype          CHAR(1),

            -- Business descriptions
            data_element_desc     VARCHAR(255),
            field_description     VARCHAR(255),
            field_short_text      VARCHAR(60),
            field_medium_text     VARCHAR(60),
            field_long_text       VARCHAR(60),
            field_report_text     VARCHAR(255),
            field_business_name   VARCHAR(255),

            -- Registry management
            source_connection_id  VARCHAR(50)   NOT NULL,
            sap_system_type       VARCHAR(10)   NOT NULL,
            sap_language          VARCHAR(2)    NOT NULL DEFAULT 'E',
            metadata_sync_ts      TIMESTAMPTZ,
            is_active             BOOLEAN       NOT NULL DEFAULT TRUE,
            metadata_hash         CHAR(64),
            first_discovered_at   TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_updated_at       TIMESTAMPTZ   NOT NULL DEFAULT CURRENT_TIMESTAMP,

            -- Unique constraint
            CONSTRAINT uq_{sfx}_meta_field
                UNIQUE (source_connection_id, sap_table_name,
                        sap_field_name, sap_language)
        );

        -- Indexes
        CREATE INDEX IF NOT EXISTS idx_{sfx}_meta_source_conn
            ON {self.fq_table} (source_connection_id);
        CREATE INDEX IF NOT EXISTS idx_{sfx}_meta_table_name
            ON {self.fq_table} (sap_table_name);
        CREATE INDEX IF NOT EXISTS idx_{sfx}_meta_field_name
            ON {self.fq_table} (sap_field_name);
        """
        cursor.execute(ddl)
        self._log.info("Registry table %s ensured.", self.fq_table)

    # ── Synchronisation ───────────────────────────────────────

    def sync(
        self,
        cursor,
        records: List[Dict[str, Any]],
        source_connection_id: str,
        successful_tables: List[str],
        language: str,
        sync_ts: datetime,
    ) -> None:
        """
        Full sync cycle:
          1. UPSERT all discovered metadata records.
          2. Mark fields inactive if they were NOT seen during this
             sync, but only for tables that were successfully extracted.
        """
        inserted, updated = self._upsert_records(cursor, records, sync_ts)
        deactivated = self._mark_inactive(
            cursor, source_connection_id, successful_tables, language, sync_ts,
        )
        self._log.info(
            "Sync summary — Inserted: %d | Updated: %d | Deactivated: %d",
            inserted, updated, deactivated,
        )

    def _record_to_tuple(
        self, rec: Dict[str, Any], sync_ts: datetime,
    ) -> tuple:
        """Convert a record dict to a tuple matching _COLUMNS order."""
        return (
            rec["sap_table_name"],
            rec.get("sap_table_desc"),
            rec.get("sap_table_class"),
            rec["sap_field_name"],
            rec.get("sap_position"),
            rec.get("sap_keyflag"),
            rec.get("sap_inttype"),
            rec.get("sap_intlen"),
            rec.get("sap_datatype"),
            rec.get("sap_length"),
            rec.get("sap_decimals"),
            rec.get("sap_data_element"),
            rec.get("sap_domain"),
            rec.get("sap_precfield"),
            rec.get("sap_reftable"),
            rec.get("sap_reffield"),
            rec.get("sap_checktable"),
            rec.get("sap_comptype"),
            rec.get("data_element_desc"),
            rec.get("field_description"),
            rec.get("field_short_text"),
            rec.get("field_medium_text"),
            rec.get("field_long_text"),
            rec.get("field_report_text"),
            rec.get("field_business_name"),
            rec["source_connection_id"],
            rec["sap_system_type"],
            rec["sap_language"],
            sync_ts,        # metadata_sync_ts
            True,           # is_active
            rec.get("metadata_hash"),
            sync_ts,        # first_discovered_at  (preserved on conflict)
            sync_ts,        # last_updated_at
        )

    def _upsert_records(
        self,
        cursor,
        records: List[Dict[str, Any]],
        sync_ts: datetime,
    ) -> Tuple[int, int]:
        """Batch UPSERT using psycopg2.extras.execute_values + ON CONFLICT."""
        if not records:
            return 0, 0

        col_list = ", ".join(self._COLUMNS)
        update_set = ",\n                    ".join(
            f"{c} = EXCLUDED.{c}" for c in self._UPDATE_COLS
        )

        sql = f"""
            INSERT INTO {self.fq_table} ({col_list})
            VALUES %s
            ON CONFLICT (source_connection_id, sap_table_name,
                         sap_field_name, sap_language)
            DO UPDATE SET
                    {update_set}
        """

        values = [self._record_to_tuple(r, sync_ts) for r in records]

        # Count rows before upsert for insert/update reporting
        source_id = records[0]["source_connection_id"]
        cursor.execute(
            f"SELECT COUNT(*) FROM {self.fq_table}"
            f" WHERE source_connection_id = %s",
            (source_id,),
        )
        before_count = cursor.fetchone()[0]

        extras.execute_values(cursor, sql, values, page_size=500)

        cursor.execute(
            f"SELECT COUNT(*) FROM {self.fq_table}"
            f" WHERE source_connection_id = %s",
            (source_id,),
        )
        after_count = cursor.fetchone()[0]

        inserted = after_count - before_count
        updated = len(records) - inserted

        self._log.info(
            "UPSERT: %d records processed (%d new, %d updated).",
            len(records), max(0, inserted), max(0, updated),
        )
        return max(0, inserted), max(0, updated)

    def _mark_inactive(
        self,
        cursor,
        source_connection_id: str,
        successful_tables: List[str],
        language: str,
        sync_ts: datetime,
    ) -> int:
        """
        Mark fields as inactive if they were NOT seen in this sync run.
        Only affects tables that were fully and successfully extracted.
        """
        if not successful_tables:
            return 0

        cursor.execute(
            f"""
            UPDATE {self.fq_table}
            SET    is_active       = FALSE,
                   last_updated_at = %s
            WHERE  source_connection_id = %s
              AND  sap_language         = %s
              AND  sap_table_name       = ANY(%s)
              AND  is_active            = TRUE
              AND  (metadata_sync_ts IS NULL OR metadata_sync_ts < %s)
            """,
            (sync_ts, source_connection_id, language, successful_tables, sync_ts),
        )
        deactivated = cursor.rowcount
        if deactivated:
            self._log.info(
                "Deactivated %d field(s) no longer found in SAP.", deactivated,
            )
        return deactivated


# ═══════════════════════════════════════════════════════════════
# ▶️  MAIN
# ═══════════════════════════════════════════════════════════════

def main() -> None:
    log = _build_logger()
    system = SAP_SYSTEM

    log.info("═" * 60)
    log.info("SAP Metadata Extraction — Centralized Registry v3.0.0")
    log.info("═" * 60)
    log.info("SAP System        : %s", system)
    log.info("SAP Language      : %s", SAP_LANGUAGE)
    log.info("Connection ID     : %s", SOURCE_CONNECTION_ID)
    log.info("Tables            : %s", SAP_TABLES)
    log.info("Registry table    : %s", REGISTRY_TABLE_MAP.get(system, "UNKNOWN"))

    if not SAP_TABLES:
        log.warning("No tables configured — nothing to do.")
        sys.exit(0)

    if system not in REGISTRY_TABLE_MAP:
        log.critical(
            "Unsupported SAP_SYSTEM '%s'. Expected: %s",
            system, list(REGISTRY_TABLE_MAP),
        )
        sys.exit(1)

    extractor = None
    pg_conn = None

    try:
        # ── Extract ──────────────────────────────────────────
        extractor = SAPMetadataExtractor(system, SAP_LANGUAGE, log)
        records, successful_tables = extractor.extract(SAP_TABLES)

        log.info(
            "Extracted %d records from %d table(s).",
            len(records), len(successful_tables),
        )

        if not records:
            log.warning("No metadata records extracted — nothing to persist.")
            sys.exit(0)

        # ── Persist ──────────────────────────────────────────
        sync_ts = datetime.now(timezone.utc)
        registry = MetadataRegistry(system, log)

        log.info("Connecting to PostgreSQL …")
        pg_conn = get_postgres_connection()
        cursor = pg_conn.cursor()

        registry.ensure_registry(cursor)
        registry.sync(
            cursor, records,
            SOURCE_CONNECTION_ID, successful_tables,
            SAP_LANGUAGE, sync_ts,
        )
        pg_conn.commit()
        log.info("PostgreSQL commit successful.")

        log.info("═" * 60)
        log.info("Metadata synchronisation COMPLETE.")
        log.info("═" * 60)

    except Exception:
        log.exception("Fatal error in metadata extraction pipeline.")
        if pg_conn:
            pg_conn.rollback()
        sys.exit(1)

    finally:
        if extractor:
            extractor.close()
        if pg_conn:
            try:
                cursor.close()
            except Exception:
                pass
            try:
                pg_conn.close()
            except Exception:
                pass
            log.info("PostgreSQL connection closed.")


if __name__ == "__main__":
    main()
