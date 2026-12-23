"""
SAP T-code Analyser - portal engine for "Analyse t-code" (SAP Integration Portal, next to the Query Tool).
==========================================================================================================

Step 1 of TCODE_BACKTRACKING_PLAYBOOK.md, run from the portal instead of the command line. For one t-code it:

  1. backtracks the t-code over RFC (read only): TSTC/TSTCT/TSTCP -> program, TADIR/TDEVC -> package,
     TRDIR -> author and dates, D010INC -> includes, D010TAB -> tables, RPY_PROGRAM_READ -> source of the
     custom (Z/Y) program and includes, CROSS/TFDIR -> function modules, DD02L/DD02T -> tables vs views,
     DD03L/DD08L/DD05S -> keys and joins, TSTCA/USOBX/AGR_TCODES -> authorizations and roles;
  2. saves the custom ABAP source as .abap files:  <PICFARE>\\Claude outputs\\tcode_source\\<SYSTEM>\\<TCODE>\\
  3. upserts the t-code registry next to the chosen staging schema (rows are never deleted; vanished
     dependencies are marked is_active = FALSE):
         <schema>.sap_<x>_tcode_registry / sap_<x>_tcode_dependencies   (sap_stg_ups -> sap_ups_tcode_*)
     and flags every table that is missing from the field registry <schema>.sap_<x>_metadata;
  4. writes a JSON report for the portal (--json).

The backtracking logic is NOT copied here: it is loaded from UPS\\UPS_tcode_backtrack.py (the only copy that
saves the source), so a fix there is picked up by the portal too. Only the connections differ: the SAP source
and PostgreSQL target come from the portal's --connections-file (secret references only; passwords come from
the .env / Windows Credential Manager, never from the file), the same way sap_sql_query_preview.py works.

    python sap_tcode_analyser.py --connections-file=c.json --tcode=ZGR_DETAILS --json=report.json
    python sap_tcode_analyser.py ... --staging-schema=sap_stg_ups --no-roles --scan-include=ZXM06U43

Exit codes: 0 done, 2 t-code not in TSTC, 3 configuration, 4 SAP, 5 PostgreSQL, 1 anything else.
SAP is only read. Nothing is written to SAP. No staging table is touched.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VERSION = "1.0.0"
TCODE_RE = re.compile(r"^[A-Z0-9_/]{1,20}$")
SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
INCLUDE_RE = re.compile(r"^[A-Z0-9_/]{1,40}$")
DEFAULT_BACKTRACK = ROOT / "UPS" / "UPS_tcode_backtrack.py"
DEFAULT_SOURCE_ROOT = ROOT / "Claude outputs" / "tcode_source"
SAP_PARAM_KEYS = ("ashost", "sysnr", "client", "saprouter", "lang", "mshost", "msserv", "sysid", "group")

EXIT_OK, EXIT_FAILED, EXIT_NOT_FOUND, EXIT_CONFIG, EXIT_SAP, EXIT_PG = 0, 1, 2, 3, 4, 5


class AnalyserError(Exception):
    def __init__(self, exit_code: int, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.exit_code, self.code, self.message, self.hint = exit_code, code, message, hint


# ============================================================================= naming
def default_schema(system_type: str) -> str:
    """Staging schema when none is chosen (same rule as the Query Tool / extractor.registry_location)."""
    if (system_type or "").upper() == "ECC":
        return os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc")
    return os.getenv("STAGING_SCHEMA_HANA", "sap_stg_hana")


def schema_label(schema: str) -> str:
    """sap_stg_ups -> UPS: names the registry tables (sap_ups_*), the source folder and sap_system_type."""
    sfx = schema[len("sap_stg_"):] if schema.startswith("sap_stg_") else schema
    return sfx.upper()


def registry_names(schema: str) -> Dict[str, str]:
    sfx = schema_label(schema).lower()
    return {"header": f"sap_{sfx}_tcode_registry", "dependencies": f"sap_{sfx}_tcode_dependencies",
            "metadata": f"sap_{sfx}_metadata"}


def source_connection_id(label: str) -> str:
    """Same id the command-line scripts write (UPS_CONNECTION_ID, default the system), so a portal run and a
    script run update the same registry rows."""
    return (os.getenv(f"{label}_CONNECTION_ID") or label).strip()[:50]


def registry_language(label: str) -> str:
    """Logon language stored in sap_language, as the command-line scripts do (EN by default)."""
    for name in (f"{label}_LANG", "SAP_LANGUAGE", "SAP_LANG"):
        v = (os.getenv(name) or "").strip()
        if v:
            return v.upper()[:2]
    return "EN"


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, set):
        return sorted(v)
    return v


def source_files(folder: Path) -> List[Dict[str, Any]]:
    out = []
    if folder.is_dir():
        for f in sorted(folder.glob("*.abap")):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out.append({"name": f.stem, "lines": text.count("\n") + 1 if text else 0, "bytes": f.stat().st_size})
    return out


# ============================================================================= connections
def resolve_secret(ref: Optional[str], service: str) -> Optional[str]:
    """env:<VAR> (PICFARE .env) or keyring:<id> (Windows Credential Manager) - same rule as extractor.py."""
    if not ref:
        return None
    kind, _, key = str(ref).partition(":")
    if kind == "env":
        return os.getenv(key)
    if kind == "keyring":
        try:
            import keyring  # type: ignore
        except ImportError:
            raise AnalyserError(EXIT_CONFIG, "KEYRING_MISSING",
                                "The password is in Windows Credential Manager but 'keyring' is not installed.",
                                "pip install keyring in the PICFARE venv.")
        return keyring.get_password(service, key)
    raise AnalyserError(EXIT_CONFIG, "SECRET", f"Unsupported secret reference type '{kind}'.")


class Connections:
    """--connections-file written by the portal: {keyringService, sap: {systemType, params, user, secretRef},
    postgres: {host, port, database, user, sslMode, secretRef}, stagingSchema}."""

    def __init__(self, path: Path):
        try:
            self.spec = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AnalyserError(EXIT_CONFIG, "CONNECTIONS_FILE", f"Cannot read the connections file {path}: {exc}")
        self.sap = self.spec.get("sap") or {}
        self.system = (self.sap.get("systemType") or "").upper()
        if self.system not in ("ECC", "HANA"):
            raise AnalyserError(EXIT_CONFIG, "CONNECTIONS_FILE", "The connections file has no SAP system type.")
        self.service = self.spec.get("keyringService", "PICFARE-Portal")

    def _secret(self, ref: Optional[str], what: str) -> str:
        pw = resolve_secret(ref, self.service)
        if not pw:
            raise AnalyserError(EXIT_CONFIG, f"{what.upper()}_PASSWORD_MISSING",
                                f"No password found for the {what} connection.",
                                "Edit the connection in the portal (Connections) and enter the password again.")
        return pw

    def sap_params(self) -> Dict[str, str]:
        params = {k: str(v) for k, v in (self.sap.get("params") or {}).items() if k in SAP_PARAM_KEYS and v}
        params["user"] = self.sap.get("user") or ""
        params["passwd"] = self._secret(self.sap.get("secretRef"), "SAP")
        return params

    def pg_params(self) -> Optional[Dict[str, Any]]:
        g = self.spec.get("postgres")
        if not g:
            return None
        return {"host": g["host"], "port": int(g.get("port") or 5432), "dbname": g["database"], "user": g["user"],
                "password": self._secret(g.get("secretRef"), "PostgreSQL"), "sslmode": g.get("sslMode") or "prefer"}


def load_backtrack(path: Path):
    """Import UPS\\UPS_tcode_backtrack.py (it imports connections.py, i.e. the .env and the DLL paths, then pyrfc)."""
    if not path.exists():
        raise AnalyserError(EXIT_CONFIG, "BACKTRACK_MISSING", f"The backtracking script was not found: {path}",
                            "Copy UPS_tcode_backtrack.py into the UPS folder or set PORTAL_TCODE_BACKTRACK.")
    spec = importlib.util.spec_from_file_location("picfare_tcode_backtrack", str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod      # @dataclass looks its module up in sys.modules while the file loads
    try:
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
    except Exception as exc:  # noqa: BLE001 - pyrfc / DLL / .env problems
        sys.modules.pop(spec.name, None)
        raise AnalyserError(EXIT_CONFIG, "BACKTRACK_IMPORT", f"Cannot load {path.name}: {type(exc).__name__}: {exc}",
                            "Run it once from the command line to see the full error (pyrfc, RFC SDK, .env).")
    return mod


def build_logger(lines: List[str]) -> logging.Logger:
    """INFO to stdout (the portal shows it live), DEBUG to logs\\sap_tcode_analyser_<ts>.log."""
    log = logging.getLogger(f"sap_tcode_analyser.{os.getpid()}")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()
    log.propagate = False
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S"))
    log.addHandler(ch)

    class _Keep(logging.Handler):
        def emit(self, record):  # warnings also go into the report
            if record.levelno >= logging.WARNING:
                lines.append(record.getMessage())
    keep = _Keep()
    keep.setLevel(logging.WARNING)
    log.addHandler(keep)
    try:
        log_dir = Path(os.getenv("LOG_DIR", str(ROOT / "logs")))
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_dir / f"sap_tcode_analyser_{datetime.now():%Y%m%d_%H%M%S}.log", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(funcName)s | %(message)s"))
        log.addHandler(fh)
    except OSError:
        pass
    return log


# ============================================================================= run
def analyse(args: argparse.Namespace, report: Dict[str, Any]) -> int:
    t0 = time.time()
    tcode = (args.tcode or "").strip().upper()
    if not TCODE_RE.match(tcode):
        raise AnalyserError(EXIT_CONFIG, "BAD_TCODE", f"{args.tcode!r} is not a valid t-code (A-Z 0-9 _ /, max 20).")
    includes = [s.strip().upper() for s in args.scan_include if s.strip()]
    bad = [s for s in includes if not INCLUDE_RE.match(s)]
    if bad:
        raise AnalyserError(EXIT_CONFIG, "BAD_INCLUDE", f"Not a valid program / include name: {', '.join(bad)}")
    conns = Connections(Path(args.connections_file))
    schema = (args.staging_schema or conns.spec.get("stagingSchema") or conns.sap.get("stagingSchema")
              or default_schema(conns.system)).strip().lower()
    if not SCHEMA_RE.match(schema):
        raise AnalyserError(EXIT_CONFIG, "BAD_SCHEMA", f"{schema!r} is not a valid staging schema name.")
    label = schema_label(schema)
    names = registry_names(schema)
    source_id = source_connection_id(label)
    language = registry_language(label)
    source_root = Path(args.source_dir or os.getenv("PORTAL_TCODE_SOURCE_DIR", str(DEFAULT_SOURCE_ROOT))) / label
    report.update({"tcode": tcode, "system": label, "sapSystemType": conns.system, "stagingSchema": schema,
                   "registry": {k: f"{schema}.{v}" for k, v in names.items()}, "sourceConnectionId": source_id,
                   "language": language, "sourceDir": str(source_root / tcode)})

    warnings: List[str] = []
    log = build_logger(warnings)
    log.info("SAP T-code Analyser %s - %s on %s (staging schema %s)", VERSION, tcode, label, schema)
    bt = load_backtrack(Path(args.backtrack or os.getenv("PORTAL_TCODE_BACKTRACK", str(DEFAULT_BACKTRACK))))

    # point the script at the portal connection and the chosen schema; the logic itself is untouched
    bt.REGISTRY_TABLE_MAP[label] = (names["header"], names["dependencies"])
    bt.METADATA_TABLE_MAP[label] = names["metadata"]
    bt.get_postgres_schema = lambda _system: schema
    sap_params = conns.sap_params()
    pg_params = conns.pg_params()

    def _connect(_system: str):
        import pyrfc  # type: ignore  # loaded by connections.py (DLL paths) when the script was imported
        try:
            return pyrfc.Connection(**sap_params)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            raise AnalyserError(EXIT_SAP, "SAP_LOGON", f"Cannot connect to SAP: {msg}",
                                "Test the SAP connection under Connections (VPN / router, user, password).")
    bt.get_sap_connection = _connect

    opts = bt.Options()
    opts.include_roles = not args.no_roles
    opts.scan_includes = includes
    opts.source_dir = str(source_root)
    if args.max_include_depth is not None:
        opts.max_include_depth = max(1, min(int(args.max_include_depth), 5))

    tracker = bt.TcodeBacktracker(label, language, log, opts)
    try:
        res = tracker.backtrack(tcode)
    finally:
        tracker.close()
    report["sourceFiles"] = source_files(source_root / tcode)
    if res is None:
        report["warnings"] = warnings
        raise AnalyserError(EXIT_NOT_FOUND, "TCODE_NOT_FOUND", f"{tcode} is not in TSTC on {label}.",
                            "Check the exact name in SE16N, table TSTC (e.g. ZGR_DETAILS, not ZGR).")

    known: Optional[Set[str]] = None
    if pg_params and not args.no_db:
        try:
            import psycopg2  # type: ignore  # already loaded by connections.py
            conn = psycopg2.connect(connect_timeout=15, application_name="picfare_tcode_analyser", **pg_params)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            raise AnalyserError(EXIT_PG, "PG_CONNECT", f"Cannot connect to PostgreSQL: {msg}",
                                "Test the PostgreSQL connection under Connections.")
        try:
            cur = conn.cursor()
            registry = bt.TcodeRegistry(label, log)
            registry.ensure_registry(cur)
            known = registry.known_tables(cur, source_id)
            registry.sync(cur, [res], source_id, language, datetime.now(timezone.utc), known)
            conn.commit()
            report["registrySaved"] = True
            log.info("Registry updated: %s.%s / %s", schema, names["header"], names["dependencies"])
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            raise AnalyserError(EXIT_PG, "PG_WRITE", f"Could not write the t-code registry: {exc}",
                                f"Check that the user may create tables in schema {schema}.")
        finally:
            conn.close()
    else:
        report["registrySaved"] = False

    deps = []
    for d in res["deps"]:
        in_reg = (d["dep_name"] in known) if (known is not None and d["dep_type"] == "TABLE") else None
        deps.append({"dep_type": d["dep_type"], "dep_name": d["dep_name"], "dep_class": d.get("dep_class"),
                     "dep_desc": d.get("dep_desc"), "dep_source": d.get("dep_source"),
                     "extra": d.get("extra") or {}, "in_metadata_registry": in_reg, "is_active": True})
    missing = sorted(d["dep_name"] for d in deps if d["dep_type"] == "TABLE" and d["in_metadata_registry"] is False)
    if missing:
        log.info("Tables NOT yet in %s.%s - add to SAP_TABLES: %s", schema, names["metadata"], ", ".join(missing))
    header = {k: _jsonable(v) for k, v in res["header"].items()}
    header.update({"source_connection_id": source_id, "sap_system_type": label, "sap_language": language,
                   "metadata_sync_ts": datetime.now(timezone.utc).isoformat()})
    report.update({"status": "succeeded", "header": header, "dependencies": deps, "missingTables": missing,
                   "metadataRegistryRead": known is not None, "warnings": warnings,
                   "seconds": round(time.time() - t0, 1)})
    log.info("Done in %.1f s: %s table(s), %s view(s), %s function module(s), %d source file(s).",
             time.time() - t0, header.get("table_count"), header.get("view_count"), header.get("function_count"),
             len(report["sourceFiles"]))
    return EXIT_OK


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Backtrack one SAP t-code for the portal (read only).")
    p.add_argument("--connections-file", required=True, help="portal SAP source + PostgreSQL target (secret refs)")
    p.add_argument("--tcode", required=True)
    p.add_argument("--json", required=True, help="write the report here")
    p.add_argument("--staging-schema", default="", help="e.g. sap_stg_ups (default: connection's / by system)")
    p.add_argument("--source-dir", default="", help=r"root for .abap files (default Claude outputs\tcode_source)")
    p.add_argument("--backtrack", default="", help=r"backtracking script (default UPS\UPS_tcode_backtrack.py)")
    p.add_argument("--scan-include", action="append", default=[], metavar="NAME",
                   help="extra program / include to read and scan (e.g. a user exit); repeatable")
    p.add_argument("--no-roles", action="store_true", help="skip the AGR_TCODES role lookup (faster)")
    p.add_argument("--no-db", action="store_true", help="do not write the t-code registry")
    p.add_argument("--max-include-depth", type=int, default=None)
    p.add_argument("--run-by", default="", help="portal user (for the log)")
    args = p.parse_args(argv)

    report: Dict[str, Any] = {"status": "failed", "version": VERSION, "tcode": (args.tcode or "").upper(),
                              "runBy": args.run_by, "startedAt": datetime.now(timezone.utc).isoformat()}
    code = EXIT_FAILED
    try:
        code = analyse(args, report)
    except AnalyserError as exc:
        code = exc.exit_code
        report["status"] = "not_found" if exc.exit_code == EXIT_NOT_FOUND else "failed"
        report["error"] = {"code": exc.code, "message": exc.message, "hint": exc.hint}
        print(f"ERROR {exc.code}: {exc.message}", flush=True)
    except Exception as exc:  # noqa: BLE001
        report["error"] = {"code": "UNEXPECTED", "message": f"{type(exc).__name__}: {exc}",
                           "hint": r"See logs\sap_tcode_analyser_*.log in the PICFARE folder."}
        print(f"ERROR UNEXPECTED: {type(exc).__name__}: {exc}", flush=True)
    finally:
        report["finishedAt"] = datetime.now(timezone.utc).isoformat()
        report["exitCode"] = code
        Path(args.json).write_text(json.dumps(report, default=_jsonable, indent=1), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
