"""
ZGR Details Register — UPS replication pipeline
===============================================
Rebuilds the GR_DETAILS export (50 columns) from standard SAP tables, stages
the raw data in PostgreSQL, builds the final table and exports it to Excel.
Location: UPS/(2) PURCHASE. Uses connections.py and .env from the PICFARE FINAL root.
SAP connection: UPS_ROUTER, UPS_ASHOST, UPS_SYSNR, UPS_CLIENT, UPS_USER, UPS_PASSWD,
UPS_LANG in .env. PostgreSQL: PG_* in .env; staging schema STAGING_SCHEMA_UPS (sap_stg_ups).

    python "UPS/(2) PURCHASE/ZGR_Details_UPS.py" --from 20.03.2025 --to 29.03.2025 ^
           --compare "GR_DETAILS_UP01_310325_113642.XLSX"

Grain: one row per GR material document line (MKPF + MSEG).
--compare matches on Mat. Doc. No. + PO No. + Item.

NOT YET VALIDATED AGAINST SAP. Treat these as assumptions to verify:
  MRN No           MSEG.CHARG
  GR Qty / UNIT    MSEG.ERFMG / ERFME
  Gross WT PO      EKPO (else MARA) BRGEW per unit x PO Qty
  GR NET WT        EKPO (else MARA) NTGEW per unit x GR Qty
  Quality Pend.    QALS.LOSMENGE (0 when no lot)
  Miro Invoice     first RSEG invoice for the GR line
  Vendor Bill No.  RBKP.XBLNR of the GR's invoice, only when it equals the MIGO reference (MKPF.XBLNR),
                   as ZGR_DETAILS selects it (the report then carries a stale value into lines without one)
  Operation        EKKN (AUFPL, APLZL) -> AFVC.LTXA1
  TDS              ZGR_DETAILS rule: LFBW of the run's (company code, vendor) pairs; one entry -> its
                   T059Z section; several + NB/ZNB/ZPRJ -> the run's first 194Q; see run_lfbw in the SQL
  Heat/Mill/WH LOC batch characteristics: set ZGR_CHAR_* from the names logged
Always 0, as in the SAP export: CST, VAT, Surcharge VAT, Excise, Service Tax
PO Logics / CBM / Gross Weight  EKKO customer fields ZZPO_LOGICS / ZZCBM / ZZGROSS_WEIGHT (PO header)
Not mapped (blank; source unknown, probably custom): Refrence Invoice No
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
STG_PREFIX: str = "stg_ups_zgr_"
FINAL_TABLE: str = os.getenv("ZGR_FINAL_TABLE", "zgr_details_register")

PLANTS: List[str] = _env_list("ZGR_PLANTS", "UP01,ULPL,UPPL")   # the SAP GR_DETAILS export covers all three
GR_MOVEMENTS: List[str] = _env_list("ZGR_MOVEMENTS", "101,105")
REVERSAL_MOVEMENTS: List[str] = _env_list("ZGR_REVERSALS", "102,106")
# Batch characteristic names (CABN.ATNAM). Empty = column left blank.
CHARS: Dict[str, str] = {k: os.getenv(f"ZGR_CHAR_{k}", "").strip().upper()
                         for k in ("HEAT", "MILL", "COUNTRY", "WHLOC")}

KEY_CHUNK_SIZE: int = int(os.getenv("ZGR_KEY_CHUNK_SIZE", "500"))
MAX_BUFFER_WIDTH: int = min(int(os.getenv("MAX_BUFFER_WIDTH", "480")), 512)
MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
RETRY_DELAY_S: float = float(os.getenv("RETRY_DELAY_S", "5"))

OUTPUT_DIR: str = os.getenv("ZGR_OUTPUT_DIR", os.path.join(_ROOT_DIR, "Claude outputs"))
# Register query: UPS/POSTGRES QUERIES/Purchase Queries/zgr_details_ups_postgres.sql when present
# (the same file validate_zgr_ups.py runs), else the query built in build_register_sql().
SQL_FILE: str = os.getenv("ZGR_SQL_FILE", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "POSTGRES QUERIES", "Purchase Queries",
    "zgr_details_ups_postgres.sql"))

EXCEL_HEADERS: List[str] = [
    "Mat. Doc. No.", "Miro Invoice", "PO No.", "Purchase Doc Type", "Item", "Vendor",
    "Vendor name", "Material", "Material Desc.", "Mat. Group", "Mat. Sup Group", "Mat. type",
    "Plant", "Operation", "Currency", "PO Date", "PO Qty", "UNIT", "Gross WT PO",
    "Delivery Date", "Net Price", "Post.Date", "Doc. Date", "GR Qty",
    "GR NET WT", "GR Netvalue", "Delivery costs", "Total Value", "Gross WT GR",
    "Quality Pend.", "CST", "VAT", "Surcharge VAT", "Excise", "Service Tax", "MRN No",
    "Heat No", "Mill Name", "Mill Country", "WH LOC", "Inspection Date.", "Vendor Bill No.",
    "Migo inv. No.", "PO Logics", "CBM", "Gross Weight", "Refrence Invoice No",
    "Withholding tax type", "Withholding tax rate",
]
assert len(EXCEL_HEADERS) == 49   # same 49 columns as the SAP GR_DETAILS export


# ═════════════════════════════════════════════════════════════════════════════
# Logging
# ═════════════════════════════════════════════════════════════════════════════

def _build_logger(run_id: str) -> logging.Logger:
    log_dir = os.getenv("LOG_DIR", os.path.join(_THIS_DIR, "logs"))
    os.makedirs(log_dir, exist_ok=True)
    log = logging.getLogger(f"zgr_ups.{run_id}")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()
    fh = logging.FileHandler(os.path.join(log_dir, f"zgr_details_register_ups_{run_id}.log"), encoding="utf-8")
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
                meta = res.get("FIELDS", [])
                rows: List[Dict[str, str]] = []
                for r in res.get("DATA", []):
                    wa = r["WA"]
                    rows.append({m["FIELDNAME"]: _clean(wa[int(m["OFFSET"]):int(m["OFFSET"]) + int(m["LENGTH"])])
                                 for m in meta})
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
    return f"{field} IN ({','.join(_quote(v) for v in values)})"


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
# Runtime key sets and table definitions (execution order matters)
# ═════════════════════════════════════════════════════════════════════════════
KEYS: Dict[str, Set[str]] = defaultdict(set)
BAD_KEYS: Dict[str, List[str]] = defaultdict(list)   # key values SAP could not parse, per table
RUN: Dict[str, Any] = {"date_from": "", "date_to": ""}


def _days() -> List[date]:
    d0 = datetime.strptime(RUN["date_from"], "%Y%m%d").date()
    d1 = datetime.strptime(RUN["date_to"], "%Y%m%d").date()
    return [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]


def _and(*parts: str) -> str:
    return " AND ".join(p for p in parts if p)


def _in_key(field: str, key: str) -> str:
    return _in_list(field, sorted(KEYS[key])) if KEYS[key] else ""


def _mseg_extra() -> str:
    years = sorted({str(d.year) for d in _days()})
    return _and(_in_list("MJAHR", years), _in_list("BWART", GR_MOVEMENTS),
                _in_list("WERKS", PLANTS) if PLANTS else "", "EBELN <> ' '")


def T(table: str, columns: str, pk: str, stg: str = "", **kw: Any) -> Dict[str, Any]:
    return {"table": table, "stg": stg or table.lower(), "columns": columns.split(),
            "pk": pk.split(), **kw}


TABLES: List[Dict[str, Any]] = [
    T("MKPF", "MBLNR MJAHR VGART BLDAT BUDAT XBLNR BKTXT", "MBLNR MJAHR", anchor=True,
      key_out={"MBLNR": "MBLNR"}),
    T("MSEG", "MBLNR MJAHR ZEILE BWART MATNR WERKS CHARG LIFNR DMBTR BNBTR MENGE MEINS "
              "ERFMG ERFME EBELN EBELP", "MBLNR MJAHR ZEILE",
      key_filter=("MBLNR", "MBLNR"), extra=_mseg_extra,
      key_out={"EBELN": "EBELN", "MATNR": "MATNR", "CHARG": "CHARG", "LIFNR": "LIFNR"}),
    # reversals of the selected documents, whenever they were posted
    T("MSEG", "MBLNR MJAHR ZEILE BWART SMBLN SJAHR SMBLP", "MBLNR MJAHR ZEILE", "mseg_rev",
      key_filter=("SMBLN", "MBLNR"), extra=lambda: _in_list("BWART", REVERSAL_MOVEMENTS),
      optional=True),
    T("EKKO", "EBELN BUKRS BSART LIFNR BEDAT WAERS ZZPO_LOGICS ZZCBM ZZGROSS_WEIGHT", "EBELN", key_filter=("EBELN", "EBELN"),
      key_out={"LIFNR": "LIFNR", "BUKRS": "BUKRS"}),
    T("EKPO", "EBELN EBELP MATNR TXZ01 MATKL MENGE NETPR BRGEW NTGEW GEWEI", "EBELN EBELP",
      key_filter=("EBELN", "EBELN"), key_out={"MATNR": "MATNR"}),
    T("EKET", "EBELN EBELP ETENR EINDT", "EBELN EBELP ETENR", key_filter=("EBELN", "EBELN"),
      optional=True),
    T("EKKN", "EBELN EBELP ZEKKN AUFPL APLZL", "EBELN EBELP ZEKKN",
      key_filter=("EBELN", "EBELN"), key_out={"AUFPL": "AUFPL"}, optional=True),
    T("AFVC", "AUFPL APLZL LTXA1", "AUFPL APLZL", key_filter=("AUFPL", "AUFPL"), optional=True),
    T("RSEG", "BELNR GJAHR BUZEI LFBNR LFGJA LFPOS", "BELNR GJAHR BUZEI",
      key_filter=("LFBNR", "MBLNR"), key_out={"BELNR": "IV"}, optional=True),
    T("RBKP", "BELNR GJAHR STBLG XBLNR", "BELNR GJAHR", key_filter=("BELNR", "IV"), optional=True),
    # withholding tax posted on the MIRO invoice (not used by the ZGR_DETAILS logic; kept for reference)
    T("RBWS", "BELNR GJAHR WITHT WT_WITHCD", "BELNR GJAHR WITHT", key_filter=("BELNR", "IV"),
      optional=True),
    T("LFA1", "LIFNR NAME1", "LIFNR", key_filter=("LIFNR", "LIFNR"), optional=True),
    T("LFBW", "LIFNR BUKRS WITHT WT_WITHCD WT_SUBJCT", "LIFNR BUKRS WITHT",
      key_filter=("LIFNR", "LIFNR"), extra=lambda: _in_key("BUKRS", "BUKRS"), optional=True),
    T("T059Z", "LAND1 WITHT WT_WITHCD QSCOD QSATZ", "LAND1 WITHT WT_WITHCD",
      where="LAND1 = 'IN'", optional=True),
    T("MARA", "MATNR MTART MATKL EXTWG BRGEW NTGEW GEWEI", "MATNR",
      key_filter=("MATNR", "MATNR"), optional=True),
    T("QALS", "PRUEFLOS MBLNR MJAHR ZEILE LOSMENGE", "PRUEFLOS", key_filter=("MBLNR", "MBLNR"),
      key_out={"PRUEFLOS": "LOT"}, optional=True),
    T("QAVE", "PRUEFLOS KZART ZAEHLER VDATUM", "PRUEFLOS KZART ZAEHLER",
      key_filter=("PRUEFLOS", "LOT"), optional=True),
    T("MCH1", "MATNR CHARG CUOBJ_BM", "MATNR CHARG", key_filter=("CHARG", "CHARG"),
      key_out={"CUOBJ_BM": "CUOBJ"}, optional=True),
    T("MCHA", "MATNR WERKS CHARG CUOBJ_BM", "MATNR WERKS CHARG", key_filter=("CHARG", "CHARG"),
      key_out={"CUOBJ_BM": "CUOBJ"}, optional=True),
    T("AUSP", "OBJEK ATINN ATZHL MAFID KLART ADZHL ATWRT", "OBJEK ATINN ATZHL MAFID KLART ADZHL",
      key_filter=("OBJEK", "CUOBJ"), key_out={"ATINN": "ATINN"}, optional=True),
    T("CABN", "ATINN ADZHL ATNAM", "ATINN ADZHL", key_filter=("ATINN", "ATINN"), optional=True),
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
    if tdef.get("anchor"):                       # one call per posting date
        return [_format_options(f"BUDAT = '{d:%Y%m%d}' AND VGART = 'WE'") for d in _days()]
    if "key_filter" in tdef:
        field, key = tdef["key_filter"]
        vals = sorted(KEYS[key])
        return [_in_options(field, vals[i:i + KEY_CHUNK_SIZE], extra)
                for i in range(0, len(vals), KEY_CHUNK_SIZE)]
    return [_format_options(_and(tdef.get("where", ""), extra))]


def _is_parse_error(exc: Exception) -> bool:
    return "SAPSQL_PARSE_ERROR" in str(exc) or "PARSE_ERROR" in str(getattr(exc, "key", ""))


def _read_isolating_bad_keys(sap: SAPReader, table: str, chunk: List[str], opts: List[Dict[str, str]],
                             tdef: Dict[str, Any], log: logging.Logger) -> List[Dict[str, str]]:
    """Read one call group; if SAP cannot parse the WHERE (usually one odd key value), split the
    key list in halves until the offending value(s) are found, log them and read the rest."""
    try:
        return sap.read(table, chunk, opts)
    except ABAPRuntimeError as exc:
        if "key_filter" not in tdef or not _is_parse_error(exc):
            raise
    field = tdef["key_filter"][0]
    vals = _values_from_options(opts, field)
    if not vals:
        raise RuntimeError(f"[{table}] SAP could not parse the WHERE clause: {opts!r}")
    extra = tdef.get("extra", "")
    extra = extra() if callable(extra) else extra

    def run(part: List[str]) -> List[Dict[str, str]]:
        try:
            return sap.read(table, chunk, _in_options(field, part, extra))
        except ABAPRuntimeError as exc:
            if not _is_parse_error(exc):
                raise
            if len(part) == 1:
                log.warning("[%s] SAP cannot parse %s = %r (hex %s) — value skipped.",
                            table, field, part[0], part[0].encode("utf-8").hex())
                BAD_KEYS[table].append(part[0])
                return []
            mid = len(part) // 2
            return run(part[:mid]) + run(part[mid:])

    return run(vals)


def _values_from_options(opts: List[Dict[str, str]], field: str) -> List[str]:
    """The key values of an _in_options() WHERE, read back from its OPTIONS rows."""
    out: List[str] = []
    for row in opts:
        text = row["TEXT"]
        for prefix in (f"( {field} IN (", f"OR {field} IN ("):
            if text.startswith(prefix) and text.endswith(")"):
                body, i = text[len(prefix):-1], 0
                while i < len(body):              # parse 'a','b''c',...
                    if body[i] != "'":
                        i += 1
                        continue
                    j, val = i + 1, []
                    while j < len(body):
                        if body[j] == "'" and j + 1 < len(body) and body[j + 1] == "'":
                            val.append("'"); j += 2
                        elif body[j] == "'":
                            break
                        else:
                            val.append(body[j]); j += 1
                    out.append("".join(val))
                    i = j + 1
    return out


def extract(tdef: Dict[str, Any], sap: SAPReader, pg: Postgres, log: logging.Logger) -> int:
    columns: List[str] = list(dict.fromkeys(tdef["columns"]))
    pk: List[str] = tdef["pk"]
    stg_name = pg.recreate(tdef["stg"], columns)   # created even if extraction fails
    table = tdef["table"]
    widths = sap.field_widths(table)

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
            for r in _read_isolating_bad_keys(sap, table, chunk, opts, tdef, log):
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

def build_register_sql() -> str:
    S, P = f'"{STAGING_SCHEMA}"', f'"{STAGING_SCHEMA}".{STG_PREFIX}'
    n, d = f"{S}.sap_num", f"{S}.sap_date"
    kg = lambda a: f"CASE upper({a}.gewei) WHEN 'G' THEN 0.001 WHEN 'TO' THEN 1000 ELSE 1 END"

    def char(name: str) -> str:
        if not CHARS[name]:
            return "NULL::text"
        return f"(SELECT v.atwrt FROM chr v WHERE v.matnr = m.matnr AND v.charg = m.charg " \
               f"AND v.atnam = {_quote(CHARS[name])} LIMIT 1)"

    return f'''
WITH
gr AS (            -- GR lines of the period, reversed ones removed
    SELECT m.*, h.bldat, h.budat, h.xblnr
    FROM {P}mseg m
    JOIN {P}mkpf h ON h.mblnr = m.mblnr AND h.mjahr = m.mjahr
    WHERE NOT EXISTS (SELECT 1 FROM {P}mseg_rev r
                      WHERE r.smbln = m.mblnr AND r.sjahr = m.mjahr AND r.smblp = m.zeile)
),
iv AS (            -- first MIRO document for the GR line, as the SAP export shows it (reversed or not)
    SELECT DISTINCT ON (s.lfbnr, s.lfgja, s.lfpos) s.lfbnr, s.lfgja, s.lfpos, s.belnr, s.gjahr, b.xblnr
    FROM {P}rseg s
    JOIN {P}rbkp b ON b.belnr = s.belnr AND b.gjahr = s.gjahr
    ORDER BY s.lfbnr, s.lfgja, s.lfpos, s.gjahr, s.belnr
),
-- TDS exactly as the SAP report ZGR_DETAILS derives it (include ZGR_REPORT_FORM):
--   LFBW is read for the (company code, vendor) pairs of all POs in the run. If the vendor has ONE such
--   LFBW entry, its own section is shown. If it has SEVERAL: PO types NB/ZNB/ZPRJ show the first 194Q
--   entry of T059Z among the run's withholding types (not the vendor's own), ZSCO/ZTOL/ZTJ1/ZSER/ZSCT the
--   vendor's 194C entry (ZSER: the run's first 194I). No LFBW entry or another PO type: blank.
run_lfbw AS (
    SELECT v.bukrs, v.lifnr, v.witht, v.wt_withcd
    FROM {P}lfbw v
    WHERE (v.bukrs, v.lifnr) IN (SELECT DISTINCT k.bukrs, k.lifnr FROM gr g JOIN {P}ekko k ON k.ebeln = g.ebeln)
),
vend_n AS (SELECT lifnr, count(*) AS n FROM run_lfbw GROUP BY lifnr),
q194 AS (SELECT z.qscod, z.qsatz FROM {P}t059z z
         WHERE z.qscod = '194Q' AND (z.witht, z.wt_withcd) IN (SELECT witht, wt_withcd FROM run_lfbw)
         ORDER BY z.land1, z.witht, z.wt_withcd LIMIT 1),
i194 AS (SELECT z.qscod, z.qsatz FROM {P}t059z z
         WHERE z.qscod = '194I' AND (z.witht, z.wt_withcd) IN (SELECT witht, wt_withcd FROM run_lfbw)
         ORDER BY z.land1, z.witht, z.wt_withcd LIMIT 1),
sched AS (
    SELECT DISTINCT ON (ebeln, ebelp) ebeln, ebelp, eindt FROM {P}eket ORDER BY ebeln, ebelp, etenr
),
op AS (
    SELECT DISTINCT ON (a.ebeln, a.ebelp) a.ebeln, a.ebelp, v.ltxa1
    FROM {P}ekkn a JOIN {P}afvc v ON v.aufpl = a.aufpl AND v.aplzl = a.aplzl
    ORDER BY a.ebeln, a.ebelp, a.zekkn
),
qm AS (
    SELECT q.mblnr, q.mjahr, q.zeile, SUM({n}(q.losmenge)) AS lotqty, MAX({d}(u.vdatum)) AS udate
    FROM {P}qals q
    LEFT JOIN (SELECT prueflos, MAX(vdatum) AS vdatum FROM {P}qave GROUP BY prueflos) u
           ON u.prueflos = q.prueflos
    GROUP BY q.mblnr, q.mjahr, q.zeile
),
batch AS (
    SELECT matnr, charg, cuobj_bm FROM {P}mch1
    UNION
    SELECT matnr, charg, cuobj_bm FROM {P}mcha
),
chr AS (
    SELECT b.matnr, b.charg, upper(c.atnam) AS atnam, a.atwrt
    FROM batch b
    JOIN {P}ausp a ON a.objek = b.cuobj_bm
    JOIN (SELECT DISTINCT atinn, atnam FROM {P}cabn) c ON c.atinn = a.atinn
)
SELECT
    m.mblnr                                    AS "Mat. Doc. No.",
    iv.belnr                                   AS "Miro Invoice",
    m.ebeln                                    AS "PO No.",
    k.bsart                                    AS "Purchase Doc Type",
    LTRIM(m.ebelp, '0')                        AS "Item",
    k.lifnr                                    AS "Vendor",
    l.name1                                    AS "Vendor name",
    CASE WHEN m.matnr ~ '^[0-9]{{18,}}$' THEN LTRIM(m.matnr, '0') ELSE m.matnr END AS "Material",
    p.txz01                                    AS "Material Desc.",
    p.matkl                                    AS "Mat. Group",
    mara.extwg                                 AS "Mat. Sup Group",
    mara.mtart                                 AS "Mat. type",
    m.werks                                    AS "Plant",
    op.ltxa1                                   AS "Operation",
    k.waers                                    AS "Currency",
    {d}(k.bedat)                               AS "PO Date",
    {n}(p.menge)                               AS "PO Qty",
    m.erfme                                    AS "UNIT",
    ROUND(w.gross_unit * {n}(p.menge), 3)      AS "Gross WT PO",
    {d}(sched.eindt)                           AS "Delivery Date",
    {n}(p.netpr)                               AS "Net Price",
    {d}(m.budat)                               AS "Post.Date",
    {d}(m.bldat)                               AS "Doc. Date",
    {n}(m.erfmg)                               AS "GR Qty",
    ROUND(w.net_unit * {n}(m.menge), 3)        AS "GR NET WT",
    {n}(m.dmbtr)                               AS "GR Netvalue",
    COALESCE({n}(m.bnbtr), 0)                  AS "Delivery costs",
    {n}(m.dmbtr) + COALESCE({n}(m.bnbtr), 0)   AS "Total Value",
    ROUND(w.gross_unit * {n}(m.menge), 3)      AS "Gross WT GR",
    COALESCE(qm.lotqty, 0)                     AS "Quality Pend.",
    0::numeric AS "CST", 0::numeric AS "VAT", 0::numeric AS "Surcharge VAT",   -- legacy taxes: always 0 in SAP
    0::numeric AS "Excise", 0::numeric AS "Service Tax",
    NULLIF(m.charg, '')                        AS "MRN No",
    {char("HEAT")}                             AS "Heat No",
    {char("MILL")}                             AS "Mill Name",
    {char("COUNTRY")}                          AS "Mill Country",
    {char("WHLOC")}                            AS "WH LOC",
    qm.udate                                   AS "Inspection Date.",
    (SELECT b.xblnr FROM {P}rseg s JOIN {P}rbkp b ON b.belnr = s.belnr AND b.gjahr = s.gjahr
      WHERE s.lfbnr = m.mblnr AND s.lfgja = m.mjahr AND b.xblnr = m.xblnr
      ORDER BY s.gjahr, s.belnr LIMIT 1)        AS "Vendor Bill No.",   -- RBKP.XBLNR only when it equals the MIGO reference (as ZGR_DETAILS)
    m.xblnr                                    AS "Migo inv. No.",
    NULLIF(k.zzpo_logics, '')                  AS "PO Logics",          -- EKKO customer field (PO header)
    {n}(k.zzcbm)                               AS "CBM",
    {n}(k.zzgross_weight)                      AS "Gross Weight",
    NULL::text                                 AS "Refrence Invoice No",
    tds.section                                AS "Withholding tax type",
    tds.rate                                   AS "Withholding tax rate"
FROM gr m
JOIN {P}ekko k      ON k.ebeln = m.ebeln
JOIN {P}ekpo p      ON p.ebeln = m.ebeln AND p.ebelp = m.ebelp
LEFT JOIN {P}lfa1 l ON l.lifnr = k.lifnr
LEFT JOIN {P}mara mara ON mara.matnr = m.matnr
LEFT JOIN LATERAL (        -- weight per unit in KG: PO item first, else material master
    SELECT COALESCE(NULLIF({n}(p.brgew), 0) * {kg("p")}, {n}(mara.brgew) * {kg("mara")}, 0) AS gross_unit,
           COALESCE(NULLIF({n}(p.ntgew), 0) * {kg("p")}, {n}(mara.ntgew) * {kg("mara")}, 0) AS net_unit
) w ON TRUE
LEFT JOIN vend_n vn ON vn.lifnr = k.lifnr
LEFT JOIN LATERAL (        -- TDS as ZGR_DETAILS shows it (see run_lfbw above)
    SELECT t.qscod AS section, {n}(t.qsatz) AS rate
    FROM (
        SELECT 1 AS prio, z.qscod, z.qsatz                      -- one LFBW entry: the vendor's own section
        FROM run_lfbw v JOIN {P}t059z z ON z.witht = v.witht AND z.wt_withcd = v.wt_withcd
        WHERE vn.n = 1 AND v.lifnr = k.lifnr AND v.bukrs = k.bukrs
          AND k.bsart IN ('ZSCO', 'ZTOL', 'ZTJ1', 'ZSCT', 'NB', 'ZNB', 'ZPRJ', 'ZSER')
          AND (k.bsart <> 'ZSER' OR z.land1 = 'IN')
        UNION ALL
        SELECT 1, q.qscod, q.qsatz FROM q194 q                  -- several, NB / ZNB / ZPRJ: the run's 194Q
        WHERE vn.n > 1 AND k.bsart IN ('NB', 'ZNB', 'ZPRJ')
          AND EXISTS (SELECT 1 FROM run_lfbw v WHERE v.lifnr = k.lifnr AND v.bukrs = k.bukrs)
        UNION ALL
        SELECT 1, i.qscod, i.qsatz FROM i194 i                  -- several, ZSER: the run's 194I
        WHERE vn.n > 1 AND k.bsart = 'ZSER'
          AND EXISTS (SELECT 1 FROM run_lfbw v WHERE v.lifnr = k.lifnr AND v.bukrs = k.bukrs)
        UNION ALL
        SELECT 2, z.qscod, z.qsatz                              -- several, service types: the vendor's 194C
        FROM run_lfbw v JOIN {P}t059z z ON z.witht = v.witht AND z.wt_withcd = v.wt_withcd
        WHERE vn.n > 1 AND k.bsart IN ('ZSCO', 'ZTOL', 'ZTJ1', 'ZSER', 'ZSCT')
          AND v.lifnr = k.lifnr AND v.bukrs = k.bukrs AND z.qscod = '194C'
    ) t
    ORDER BY t.prio
    LIMIT 1
) tds ON TRUE
LEFT JOIN iv    ON iv.lfbnr = m.mblnr AND iv.lfgja = m.mjahr AND iv.lfpos = m.zeile
LEFT JOIN sched ON sched.ebeln = m.ebeln AND sched.ebelp = m.ebelp
LEFT JOIN op    ON op.ebeln = m.ebeln AND op.ebelp = m.ebelp
LEFT JOIN qm    ON qm.mblnr = m.mblnr AND qm.mjahr = m.mjahr AND qm.zeile = m.zeile
ORDER BY m.budat, m.mblnr, m.zeile
'''


def build_register(pg: Postgres, log: logging.Logger) -> List[Tuple[Any, ...]]:
    final = f'"{STAGING_SCHEMA}"."{FINAL_TABLE}"'
    if SQL_FILE and os.path.exists(SQL_FILE):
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
    rows = pg.cur.fetchall()
    log.info("Final register %s: %d rows", final, len(rows))
    return rows


def log_characteristics(pg: Postgres, log: logging.Logger) -> None:
    '''Lists batch characteristics found, to fill ZGR_CHAR_* in .env.'''
    p = f'"{STAGING_SCHEMA}".{STG_PREFIX}'
    pg.cur.execute(f'''SELECT c.atnam, COUNT(*), MIN(a.atwrt) FROM {p}ausp a
        JOIN (SELECT DISTINCT atinn, atnam FROM {p}cabn) c ON c.atinn = a.atinn
        GROUP BY c.atnam ORDER BY c.atnam;''')
    log.info("Batch characteristics found (ATNAM | values | example):")
    for r in pg.cur.fetchall():
        log.info("    %-30s | %6d | %s", *r)


def _xl(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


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


def export_register(rows: List[Tuple[Any, ...]], run_id: str, log: logging.Logger) -> str:
    from openpyxl import Workbook
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    path = os.path.join(OUTPUT_DIR, f"ZGR_UPS_{RUN['date_from']}_{RUN['date_to']}_{run_id}.xlsx")
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(EXCEL_HEADERS)
    for r in rows:
        ws.append([_xl(v) for v in r])
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, (date, datetime)):
                cell.number_format = "DD.MM.YYYY"
    wb.save(path)
    log.info("Export written: %s", path)
    return path


def compare_with_export(path: str, rows: List[Tuple[Any, ...]], run_id: str, log: logging.Logger) -> None:
    from openpyxl import load_workbook
    ws = load_workbook(path, data_only=True).worksheets[0]
    all_rows = list(ws.iter_rows(values_only=True))
    if list(all_rows[0]) != EXCEL_HEADERS:
        log.warning("Export header differs from the expected 49 columns; matches may be wrong.")
    ref = [r for r in all_rows[1:] if r and r[0] not in (None, "")]    # drops the total row

    def key(r: Sequence[Any]) -> Tuple[str, ...]:
        return tuple(str(r[i]).strip().lstrip("0") for i in (0, 2, 4))

    def same(a: Any, b: Any) -> bool:                 # blank and zero count as equal
        return _same(a, b) or {_norm(a), _norm(b)} <= {"", "0.00", "-0.00"}

    sap_map = {key(r): r for r in rows}
    ref_map = {key(r): r for r in ref}
    if len(sap_map) < len(rows):
        log.warning("%d rows share a Doc + PO + Item key.", len(rows) - len(sap_map))
    common = sorted(set(sap_map) & set(ref_map))
    only_sap, only_ref = sorted(set(sap_map) - set(ref_map)), sorted(set(ref_map) - set(sap_map))

    summary: List[List[Any]] = []
    samples: List[List[Any]] = []
    for ci, name in enumerate(EXCEL_HEADERS):
        bad = [k for k in common if not same(sap_map[k][ci], ref_map[k][ci])]
        pct = round((len(common) - len(bad)) / len(common) * 100, 2) if common else 0
        summary.append([ci + 1, name, pct, len(bad)])
        samples += [[ci + 1, name, *k, _norm(sap_map[k][ci]), _norm(ref_map[k][ci])] for k in bad[:10]]

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = os.path.join(OUTPUT_DIR, f"ZGR_UPS_compare_{run_id}.csv")
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerows([["Rows from SAP", len(rows)], ["Rows in export", len(ref)],
                     ["Matched", len(common)], ["Only in SAP", len(only_sap)],
                     ["Only in export", len(only_ref)], [],
                     ["#", "Column", "Match %", "Mismatched rows"], *summary, [],
                     ["#", "Column", "Mat. Doc.", "PO", "Item", "SAP", "Export"], *samples, [],
                     ["Only in export (first 200)"], *only_ref[:200], [],
                     ["Only in SAP (first 200)"], *only_sap[:200]])
    log.info("Compare: SAP %d | export %d | matched %d | only SAP %d | only export %d",
             len(rows), len(ref), len(common), len(only_sap), len(only_ref))
    if not common:
        log.warning("No rows matched — check the date range and plant.")
    for r in summary:
        if common and r[2] < 100:
            log.info("    %2d %-24s %6.2f%%  (%d rows differ)", *r)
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
    ap = argparse.ArgumentParser(description="Replicate the GR details register for UPS.")
    ap.add_argument("--from", dest="date_from", default=os.getenv("DATE_FROM"), help="DD.MM.YYYY")
    ap.add_argument("--to", dest="date_to", default=os.getenv("DATE_TO"), help="DD.MM.YYYY")
    ap.add_argument("--compare", help="Path to a GR_DETAILS export (.XLSX) to compare against")
    ap.add_argument("--no-export", action="store_true", help="Skip the Excel export")
    ap.add_argument("--write-sql", action="store_true",
                    help="Only (re)write the register query to SQL_FILE and stop (no SAP, no database)")
    args = ap.parse_args()
    if args.write_sql:
        _write_sql_file(SQL_FILE)
        print("Register query written:", SQL_FILE)
        return 0
    if not args.date_from or not args.date_to:
        ap.error("--from and --to are required (or DATE_FROM / DATE_TO in .env)")

    RUN["date_from"], RUN["date_to"] = _parse_date(args.date_from), _parse_date(args.date_to)
    KEYS.clear()
    BAD_KEYS.clear()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log = _build_logger(run_id)
    log.info("ZGR Details Register [run %s] posting date %s → %s | plants %s | movements %s",
             run_id, RUN["date_from"], RUN["date_to"], PLANTS or "ALL", GR_MOVEMENTS)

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
                if not tdef.get("optional"):
                    log.exception("[%s] failed — cannot build the register.", label)
                    return 1
                log.warning("[%s] failed — related columns will be blank.", label, exc_info=True)
                failed.append(label)

        log_characteristics(pg, log)
        rows = build_register(pg, log)
        if not args.no_export:
            export_register(rows, run_id, log)
        if args.compare:
            compare_with_export(args.compare, rows, run_id, log)
    except Exception:  # noqa: BLE001
        log.exception("Run aborted.")
        return 1
    finally:
        if sap:
            sap.close()
        if pg:
            pg.close()

    if failed:
        log.warning("Optional tables that failed: %s", failed)
    for tab, vals in BAD_KEYS.items():
        log.warning("[%s] %d key value(s) skipped because SAP could not parse them: %s", tab, len(vals), vals)
    log.info("Done.")
    return 0


def _write_sql_file(path: str) -> None:
    """--write-sql: save build_register_sql() as the standalone register query."""
    head = ("-- ZGR Details register (UPS) — GR_DETAILS layout, 49 columns, one row per GR line.\n"
            "-- Generated by ZGR_Details_UPS.py --write-sql from the staging tables in "
            f"{STAGING_SCHEMA} ({STG_PREFIX}*).\n"
            "-- The posting-date window and plants are applied at extraction time, so the query has no parameters.\n"
            "-- Heat No / Mill Name / Mill Country / WH LOC stay empty until ZGR_CHAR_* are set and the file is regenerated.\n")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(head + build_register_sql().strip() + ";\n")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nCancelled by user.")
        sys.exit(1)