"""
SAP TCode Metadata Extraction — Centralized Registry
====================================================
Extracts transaction code (TCode) technical metadata from SAP (TSTC)
and language-specific descriptions (TSTCT) via RFC, merges them, and
synchronises them into a single centralised PostgreSQL registry per SAP
system type.

Storage architecture
────────────────────
  ECC  → {schema}.sap_ecc_tcode_metadata
  HANA → {schema}.sap_hana_tcode_metadata

Each row represents one SAP transaction code. Rows are never deleted —
TCodes removed from SAP are marked ``is_active = FALSE`` after a complete,
successful extraction.
"""

from __future__ import annotations

import os
import sys

# ── Path setup (identical to sap_metadata_extraction.py) ──────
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
from datetime import datetime, timezone  # noqa: E402
from typing import Any, Dict, List, Optional, Tuple  # noqa: E402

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


SAP_SYSTEM: str = os.getenv("SAP_SYSTEM", "HANA")
SAP_LANGUAGE: str = os.getenv("SAP_LANGUAGE", os.getenv("SAP_LANG", "EN"))
SOURCE_CONNECTION_ID: str = os.getenv("SAP_CONNECTION_ID", SAP_SYSTEM)

# Registry destination per SAP system type (one single table per system)
REGISTRY_TABLE_MAP: Dict[str, str] = {
    "ECC":  "sap_ecc_tcode_metadata",
    "HANA": "sap_hana_tcode_metadata",
}

TSTC_FIELDS: List[str] = ["TCODE", "PGMNA", "DYPNO", "CINFO"]
TSTCT_FIELDS: List[str] = ["TCODE", "TTEXT"]
BATCH_SIZE: int = int(os.getenv("TCODE_BATCH_SIZE", "5000"))


# ═══════════════════════════════════════════════════════════════
# LOGGING
# ═══════════════════════════════════════════════════════════════

def _build_logger() -> logging.Logger:
    log_dir = os.getenv("LOG_DIR", "logs")
    os.makedirs(log_dir, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(log_dir, f"sap_tcode_{run_id}.log")

    log = logging.getLogger(f"sap_tcode.{run_id}")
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
    """SHA-256 of TCode metadata fields for change detection."""
    parts = [
        str(rec.get("program", "") or ""),
        str(rec.get("screen", "") or ""),
        str(rec.get("info", "") or ""),
        str(rec.get("description", "") or ""),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _safe_str(value: Optional[str]) -> Optional[str]:
    """Strip whitespace; return None for empty strings."""
    if value is None:
        return None
    v = value.strip()
    return v if v else None


# ═══════════════════════════════════════════════════════════════
# ★  SAP TCODE EXTRACTOR
# ═══════════════════════════════════════════════════════════════

class SAPTCodeExtractor:
    """
    Extracts TCode technical metadata (TSTC) and descriptions (TSTCT)
    from SAP via RFC_READ_TABLE with pagination.
    """

    def __init__(
        self,
        system_type: str,
        language: str = "EN",
        log: Optional[logging.Logger] = None,
    ) -> None:
        self._system = system_type
        self._language = language
        self._log = log or logging.getLogger(__name__)
        self._source_id = SOURCE_CONNECTION_ID

        self._log.info("Connecting to SAP %s …", system_type)
        self.conn = get_sap_connection(system_type)
        self._log.info("SAP connection established.")

        self._lang_candidates = self._get_lang_candidates()
        self._log.info("Language candidates: %s", self._lang_candidates)

    # ── Language helpers ──────────────────────────────────────

    def _get_lang_candidates(self) -> List[str]:
        """Return ordered list of 1-char SAP language keys to try (e.g. ['E'])."""
        norm = normalize_sap_lang(self._language)
        candidates = [norm]
        if norm != "E":
            candidates.append("E")
        return candidates

    # ── RFC helpers ───────────────────────────────────────────

    def _rfc_read_paginated(
        self,
        table: str,
        fields: List[str],
        options: Optional[List[Dict[str, str]]] = None,
        batch_size: int = BATCH_SIZE,
    ) -> List[Dict[str, str]]:
        """Fetch all rows from a SAP table using paginated RFC_READ_TABLE calls."""
        delimiter = "~"
        all_rows: List[Dict[str, str]] = []
        rowskips = 0

        self._log.info("Fetching data from %s …", table)
        while True:
            result = self.conn.call(
                "RFC_READ_TABLE",
                QUERY_TABLE=table,
                DELIMITER=delimiter,
                OPTIONS=options if options else [],
                ROWSKIPS=rowskips,
                ROWCOUNT=batch_size,
                FIELDS=[{"FIELDNAME": f} for f in fields],
            )
            data = result.get("DATA", [])
            if not data:
                break

            for entry in data:
                vals = entry["WA"].split(delimiter, len(fields) - 1)
                vals += [""] * (len(fields) - len(vals))
                row = {f: v.strip() for f, v in zip(fields, vals)}
                all_rows.append(row)

            self._log.info("  [%s] Progress: %d rows fetched…", table, len(all_rows))
            if len(data) < batch_size:
                break
            rowskips += batch_size

        return all_rows

    def _fetch_tstc(self) -> List[Dict[str, str]]:
        """Fetch technical TCode rows from TSTC."""
        return self._rfc_read_paginated("TSTC", TSTC_FIELDS)

    def _fetch_tstct(self) -> Dict[str, str]:
        """Fetch TCode descriptions from TSTCT with language fallback."""
        descriptions: Dict[str, str] = {}
        for lang in self._lang_candidates:
            try:
                rows = self._rfc_read_paginated(
                    "TSTCT",
                    TSTCT_FIELDS,
                    options=[{"TEXT": f"SPRSL = '{lang}'"}],
                )
                for row in rows:
                    tcode = row.get("TCODE", "").strip()
                    if tcode and tcode not in descriptions:
                        descriptions[tcode] = row.get("TTEXT", "").strip()
                if descriptions:
                    break
            except Exception as exc:
                self._log.warning("TSTCT fetch (lang=%s) failed: %s", lang, exc)

        self._log.info("TSTCT: fetched descriptions for %d TCodes.", len(descriptions))
        return descriptions

    # ── Main extraction pipeline ──────────────────────────────

    def extract(self) -> Tuple[List[Dict[str, Any]], bool]:
        """
        Extract and merge TSTC + TSTCT into unified TCode metadata records.

        Returns
        -------
        (records, tstc_succeeded)
        """
        self._log.info("━" * 60)
        self._log.info("Starting SAP TCode metadata extraction")
        self._log.info("━" * 60)

        tstc_rows = self._fetch_tstc()
        if not tstc_rows:
            self._log.warning("No records found in TSTC.")
            return [], False

        tstct_map = self._fetch_tstct()

        records: List[Dict[str, Any]] = []
        seen_tcodes = set()

        for row in tstc_rows:
            tcode = _safe_str(row.get("TCODE"))
            if not tcode or tcode in seen_tcodes:
                continue
            seen_tcodes.add(tcode)

            desc = _safe_str(tstct_map.get(tcode)) or "No Description"
            rec: Dict[str, Any] = {
                "tcode":                tcode,
                "program":              _safe_str(row.get("PGMNA")),
                "screen":               _safe_str(row.get("DYPNO")),
                "info":                 _safe_str(row.get("CINFO")),
                "description":          desc,
                "source_connection_id": self._source_id,
                "sap_system_type":      self._system,
                "sap_language":         self._language,
            }
            rec["metadata_hash"] = compute_metadata_hash(rec)
            records.append(rec)

        self._log.info("Extraction complete: %d unique TCode records.", len(records))
        return records, True

    def close(self) -> None:
        """Close the SAP RFC connection."""
        if self.conn:
            self.conn.close()
            self._log.info("SAP connection closed.")


# ═══════════════════════════════════════════════════════════════
# ★  POSTGRESQL TCODE METADATA REGISTRY
# ═══════════════════════════════════════════════════════════════

class TCodeRegistry:
    """
    Manages the centralised TCode metadata registry in PostgreSQL.

    One single table per SAP system type (ECC / HANA), with UPSERT-based
    synchronisation that never deletes existing metadata.
    """

    _COLUMNS: List[str] = [
        "tcode", "program", "screen", "info", "description",
        "source_connection_id", "sap_system_type", "sap_language",
        "metadata_sync_ts", "is_active", "metadata_hash",
        "first_discovered_at", "last_updated_at",
    ]

    _UPDATE_COLS: List[str] = [
        "program", "screen", "info", "description",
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
        """Create the schema and TCode registry table if they do not exist."""
        cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}";')

        sfx = self._system.lower()

        ddl = f"""
        CREATE TABLE IF NOT EXISTS {self.fq_table} (
            id                    SERIAL        PRIMARY KEY,

            -- TCode information
            tcode                 VARCHAR(30)   NOT NULL,
            program               VARCHAR(40),
            screen                VARCHAR(10),
            info                  VARCHAR(10),
            description           VARCHAR(255),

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
            CONSTRAINT uq_{sfx}_tcode_meta
                UNIQUE (source_connection_id, tcode, sap_language)
        );

        -- Indexes
        CREATE INDEX IF NOT EXISTS idx_{sfx}_tcode_source_conn
            ON {self.fq_table} (source_connection_id);
        CREATE INDEX IF NOT EXISTS idx_{sfx}_tcode_code
            ON {self.fq_table} (tcode);
        CREATE INDEX IF NOT EXISTS idx_{sfx}_tcode_program
            ON {self.fq_table} (program);
        """
        cursor.execute(ddl)
        self._log.info("Registry table %s ensured.", self.fq_table)

    # ── Synchronisation ───────────────────────────────────────

    def sync(
        self,
        cursor,
        records: List[Dict[str, Any]],
        source_connection_id: str,
        language: str,
        sync_ts: datetime,
    ) -> None:
        """
        Full sync cycle:
          1. UPSERT all discovered TCode records.
          2. Mark TCodes inactive if they were NOT seen during this sync.
        """
        inserted, updated = self._upsert_records(cursor, records, sync_ts)
        deactivated = self._mark_inactive(
            cursor, source_connection_id, language, sync_ts,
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
            rec["tcode"],
            rec.get("program"),
            rec.get("screen"),
            rec.get("info"),
            rec.get("description"),
            rec["source_connection_id"],
            rec["sap_system_type"],
            rec["sap_language"],
            sync_ts,        # metadata_sync_ts
            True,           # is_active
            rec.get("metadata_hash"),
            sync_ts,        # first_discovered_at (preserved on conflict)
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
            ON CONFLICT (source_connection_id, tcode, sap_language)
            DO UPDATE SET
                    {update_set}
        """

        values = [self._record_to_tuple(r, sync_ts) for r in records]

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
        language: str,
        sync_ts: datetime,
    ) -> int:
        """Mark TCodes as inactive if they were NOT seen in this sync run."""
        cursor.execute(
            f"""
            UPDATE {self.fq_table}
            SET    is_active       = FALSE,
                   last_updated_at = %s
            WHERE  source_connection_id = %s
              AND  sap_language         = %s
              AND  is_active            = TRUE
              AND  (metadata_sync_ts IS NULL OR metadata_sync_ts < %s)
            """,
            (sync_ts, source_connection_id, language, sync_ts),
        )
        deactivated = cursor.rowcount
        if deactivated:
            self._log.info(
                "Deactivated %d TCode(s) no longer found in SAP.", deactivated,
            )
        return deactivated


# ═══════════════════════════════════════════════════════════════
# ▶️  MAIN
# ═══════════════════════════════════════════════════════════════

def main() -> None:
    log = _build_logger()
    system = SAP_SYSTEM

    log.info("═" * 60)
    log.info("SAP TCode Metadata Extraction — Centralized Registry")
    log.info("═" * 60)
    log.info("SAP System        : %s", system)
    log.info("SAP Language      : %s", SAP_LANGUAGE)
    log.info("Connection ID     : %s", SOURCE_CONNECTION_ID)
    log.info("Registry table    : %s", REGISTRY_TABLE_MAP.get(system, "UNKNOWN"))

    if system not in REGISTRY_TABLE_MAP:
        log.critical(
            "Unsupported SAP_SYSTEM '%s'. Expected: %s",
            system, list(REGISTRY_TABLE_MAP),
        )
        sys.exit(1)

    extractor = None
    pg_conn = None
    cursor = None

    try:
        # ── Extract ──────────────────────────────────────────
        extractor = SAPTCodeExtractor(system, SAP_LANGUAGE, log)
        records, tstc_succeeded = extractor.extract()

        log.info("Extracted %d TCode record(s).", len(records))

        if not tstc_succeeded or not records:
            log.warning("No TCode records extracted — nothing to persist.")
            sys.exit(0)

        # ── Persist ──────────────────────────────────────────
        sync_ts = datetime.now(timezone.utc)
        registry = TCodeRegistry(system, log)

        log.info("Connecting to PostgreSQL …")
        pg_conn = get_postgres_connection()
        cursor = pg_conn.cursor()

        registry.ensure_registry(cursor)
        registry.sync(
            cursor, records,
            SOURCE_CONNECTION_ID, SAP_LANGUAGE, sync_ts,
        )
        pg_conn.commit()
        log.info("PostgreSQL commit successful.")

        log.info("═" * 60)
        log.info("TCode metadata synchronisation COMPLETE.")
        log.info("═" * 60)

    except Exception:
        log.exception("Fatal error in TCode metadata extraction pipeline.")
        if pg_conn:
            pg_conn.rollback()
        sys.exit(1)

    finally:
        if extractor:
            extractor.close()
        if cursor:
            try:
                cursor.close()
            except Exception:
                pass
        if pg_conn:
            try:
                pg_conn.close()
            except Exception:
                pass
            log.info("PostgreSQL connection closed.")


if __name__ == "__main__":
    main()
