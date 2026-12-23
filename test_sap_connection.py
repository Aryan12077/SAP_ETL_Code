"""
SAP RFC Connection Tester (New Client Onboarding)
=================================================
Standalone diagnostic script to test SAP NW RFC connectivity, credentials,
system info, and RFC_READ_TABLE permissions when onboarding a new client.

Quick Start
-----------
1. Edit ``MANUAL_SAP_CONFIG`` below with the new client's SAP parameters.
2. Run:
       python test_sap_connection.py

Optional:
- Set ``ENV_PROFILE = "ECC"`` or ``"HANA"`` (or pass ``--env ECC``) to test
  credentials from ``.env`` via ``connections.py`` instead of ``MANUAL_SAP_CONFIG``.
"""

from __future__ import annotations

import argparse
import os
import platform
import sys
import time
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

load_dotenv()


# ═══════════════════════════════════════════════════════════════════════════════
# ★  MANUAL CONFIGURATION  (Edit this section for a new client)
# ═══════════════════════════════════════════════════════════════════════════════

# Set to None to use MANUAL_SAP_CONFIG below.
# Set to "ECC" or "HANA" to load credentials from .env via connections.py.
ENV_PROFILE: Optional[str] = None

# Optional: path to SAP NW RFC SDK lib folder (contains sapnwrfc.dll on Windows).
# Leave as None to use RFC_SDK_PATH from .env / system PATH.
RFC_SDK_PATH_OVERRIDE: Optional[str] = None

# Direct connection parameters (used when ENV_PROFILE is None)
MANUAL_SAP_CONFIG: Dict[str, Any] = {
    "ashost":    "",        # SAP Application Server IP or hostname
    "sysnr":     "",              # 2-digit System / Instance number (e.g. "00")
    "client":    "",             # 3-digit SAP Client (e.g. "100")
    "user":      "",   # SAP RFC username
    "passwd":    "",   # SAP RFC password
    "lang":      "",              # Logon language ("EN", "DE", etc.)
    "saprouter": "",                # Optional SAProuter, e.g. "/H/1.2.3.4/S/3299/H/"

    # --- Optional load-balanced / SNC parameters (uncomment if required) ---
    # "mshost":   "",               # Message Server host (instead of ashost/sysnr)
    # "msserv":   "",               # Message Server service/port (e.g. "3600")
    # "group":    "",               # Logon group (e.g. "PUBLIC")
    # "r3name":   "",               # SAP System ID / SID (e.g. "PRD")
    # "snc_mode": "1",
    # "snc_qop":  "9",
    # "snc_partnername": "",
}

# Optional read test after connecting (verifies RFC_READ_TABLE authorization)
RUN_READ_TABLE_TEST: bool = True
TEST_TABLE: str = "T000"
TEST_FIELDS: List[str] = ["MANDT", "MTEXT", "ORT01"]
TEST_ROWS: int = 5


# ═══════════════════════════════════════════════════════════════════════════════
# Windows DLL registration & pyrfc import
# ═══════════════════════════════════════════════════════════════════════════════

def _register_rfc_sdk(sdk_override: Optional[str] = None) -> Optional[str]:
    """Register SAP NW RFC SDK DLL directory on Windows before importing pyrfc."""
    sdk_path = sdk_override or os.getenv("RFC_SDK_PATH")
    if platform.system() == "Windows" and sdk_path:
        if os.path.exists(sdk_path):
            os.add_dll_directory(sdk_path)
            os.environ["PATH"] = sdk_path + os.pathsep + os.environ.get("PATH", "")
            return sdk_path
        print(f"[WARN] RFC_SDK_PATH does not exist: {sdk_path}")
    return sdk_path


_REGISTERED_SDK = _register_rfc_sdk(RFC_SDK_PATH_OVERRIDE)

try:
    import pyrfc
    from pyrfc import (
        ABAPApplicationError,
        ABAPRuntimeError,
        CommunicationError,
        LogonError,
        RFCError,
    )
except ImportError as exc:
    print(f"[FAIL] Could not import pyrfc: {exc}")
    print("       Verify pyrfc is installed in your active Python environment and")
    print("       RFC_SDK_PATH points to the SAP NW RFC SDK 'lib' directory.")
    sys.exit(1)


# ═══════════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════════

_PLACEHOLDER_VALUES = {"YOUR_RFC_USER", "YOUR_PASSWORD", ""}


def _clean_params(raw_cfg: Dict[str, Any]) -> Dict[str, str]:
    """Drop None / empty string values and cast all values to strings."""
    cleaned: Dict[str, str] = {}
    for key, val in raw_cfg.items():
        if val is None:
            continue
        text = str(val).strip()
        if text:
            cleaned[key] = text
    return cleaned


def _validate_manual_config(cfg: Dict[str, str]) -> None:
    """Warn or fail early if required fields or placeholder values are present."""
    has_direct = "ashost" in cfg and "sysnr" in cfg
    has_lb = "mshost" in cfg and ("group" in cfg or "r3name" in cfg)
    missing: List[str] = []

    if not (has_direct or has_lb):
        if "ashost" not in cfg:
            missing.append("ashost")
        if "sysnr" not in cfg:
            missing.append("sysnr")

    for req in ("client", "user", "passwd"):
        if req not in cfg or cfg[req] in _PLACEHOLDER_VALUES:
            missing.append(req)

    if missing:
        print(
            "[FAIL] Manual SAP configuration is incomplete or still has placeholders: "
            + ", ".join(missing)
        )
        print("       Update MANUAL_SAP_CONFIG at the top of test_sap_connection.py.")
        sys.exit(1)


def _print_masked_config(cfg: Dict[str, str], source_label: str) -> None:
    """Display connection parameters safely with the password masked."""
    print("=" * 68)
    print("SAP RFC Connection Test")
    print("=" * 68)
    print(f"Source        : {source_label}")
    if _REGISTERED_SDK:
        print(f"RFC SDK Path  : {_REGISTERED_SDK}")
    for key, val in cfg.items():
        display = "********" if key.lower() == "passwd" else val
        print(f"  {key:<12}: {display}")
    print("-" * 68)


def _load_env_config(profile: str) -> Dict[str, str]:
    """Build parameter dict mirroring connections.py for ECC or HANA."""
    target = profile.strip().upper()
    if target == "ECC":
        raw = {
            "saprouter": os.getenv("SAP_ROUTER"),
            "user":      os.getenv("SAP_USER"),
            "passwd":    os.getenv("SAP_PASSWORD"),
            "ashost":    os.getenv("SAP_ASHOST"),
            "sysnr":     os.getenv("SAP_SYSNR"),
            "client":    os.getenv("SAP_CLIENT"),
            "lang":      os.getenv("SAP_LANG", "EN"),
        }
    elif target == "HANA":
        raw = {
            "saprouter": os.getenv("HANA_ROUTER"),
            "user":      os.getenv("HANA_USER"),
            "passwd":    os.getenv("HANA_PASSWD"),
            "ashost":    os.getenv("HANA_ASHOST"),
            "sysnr":     os.getenv("HANA_SYSNR"),
            "client":    os.getenv("HANA_CLIENT"),
            "lang":      os.getenv("HANA_LANG", "EN"),
        }
    else:
        raise ValueError(f"Unsupported ENV_PROFILE: {profile!r}. Expected 'ECC' or 'HANA'.")
    return _clean_params(raw)


def _explain_failure(exc: Exception) -> None:
    """Print actionable troubleshooting guidance based on the pyrfc exception."""
    if isinstance(exc, CommunicationError):
        print("\nTroubleshooting hints (CommunicationError):")
        print("  - Verify VPN / firewall / network route to ashost and port 33<sysnr>.")
        print("  - Check sysnr (e.g. '00' -> TCP port 3300) and saprouter string if used.")
    elif isinstance(exc, LogonError):
        print("\nTroubleshooting hints (LogonError):")
        print("  - Verify client, user, passwd, and that the user is not locked.")
        print("  - Confirm the user type supports RFC logon (System / Communications / Dialog).")
    elif isinstance(exc, (ABAPApplicationError, ABAPRuntimeError)):
        print("\nTroubleshooting hints (ABAP error):")
        print("  - Check RFC authorization objects (S_RFC, S_TABU_DIS / S_TABU_NAM).")
        print("  - Verify the requested table and fields exist in this SAP release.")


# ═══════════════════════════════════════════════════════════════════════════════
# Test steps
# ═══════════════════════════════════════════════════════════════════════════════

def run_connection_test(
    cfg: Dict[str, str],
    source_label: str,
    run_read_test: bool = RUN_READ_TABLE_TEST,
    table: str = TEST_TABLE,
    fields: Optional[List[str]] = None,
    rows: int = TEST_ROWS,
) -> int:
    """Execute connect, ping, system info, and optional RFC_READ_TABLE checks."""
    fields = fields or TEST_FIELDS
    _print_masked_config(cfg, source_label)

    conn = None
    t0 = time.perf_counter()

    try:
        # 1. Open RFC connection
        print("[1/4] Opening RFC connection ...")
        conn = pyrfc.Connection(**cfg)
        print(f"      PASS ({time.perf_counter() - t0:.2f}s)")

        # 2. Ping
        print("[2/4] Sending RFC ping ...")
        conn.ping()
        print("      PASS")

        # 3. Connection attributes & RFC_SYSTEM_INFO
        print("[3/4] Reading SAP system attributes ...")
        attrs = conn.get_connection_attributes()
        print(
            f"      SID={attrs.get('sysId', '?')} | "
            f"Release={attrs.get('partnerRel', '?')} | "
            f"Host={attrs.get('partnerHost', '?')} | "
            f"Client={attrs.get('client', '?')} | "
            f"User={attrs.get('user', '?')}"
        )
        try:
            sys_info = conn.call("RFC_SYSTEM_INFO").get("RFCSI_EXPORT", {})
            print(
                f"      DB={sys_info.get('RFCDBSYS', '?')} | "
                f"OS={sys_info.get('RFCOPSYS', '?')} | "
                f"Kernel={sys_info.get('RFCKERNRL', '?')} | "
                f"PartnerIP={sys_info.get('RFCIPADDR', '?')}"
            )
        except RFCError as info_exc:
            print(f"      WARN: RFC_SYSTEM_INFO not authorized/available ({info_exc})")

        # 4. RFC_READ_TABLE check
        if run_read_test:
            print(f"[4/4] Testing RFC_READ_TABLE on {table} ({', '.join(fields)}) ...")
            res = conn.call(
                "RFC_READ_TABLE",
                QUERY_TABLE=table.upper(),
                DELIMITER="|",
                FIELDS=[{"FIELDNAME": f.strip().upper()} for f in fields],
                ROWCOUNT=int(rows),
            )
            data = res.get("DATA", [])
            print(f"      PASS ({len(data)} row(s) returned)")
            for idx, entry in enumerate(data, 1):
                cols = [c.strip() for c in entry.get("WA", "").split("|")]
                print(f"        Row {idx}: {cols}")
        else:
            print("[4/4] RFC_READ_TABLE test skipped.")

        print("=" * 68)
        print(f"ALL CHECKS PASSED in {time.perf_counter() - t0:.2f}s")
        print("=" * 68)
        return 0

    except Exception as exc:
        print(f"      FAIL: {type(exc).__name__}: {exc}")
        _explain_failure(exc)
        print("=" * 68)
        return 1

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


# ═══════════════════════════════════════════════════════════════════════════════
# CLI entry point
# ═══════════════════════════════════════════════════════════════════════════════

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Test SAP RFC connectivity for a manually configured client or .env profile.",
    )
    p.add_argument(
        "--env",
        choices=["ECC", "HANA"],
        type=str.upper,
        default=ENV_PROFILE,
        help="Optional .env profile ('ECC' or 'HANA') instead of MANUAL_SAP_CONFIG.",
    )
    p.add_argument(
        "--table",
        default=TEST_TABLE,
        help=f"SAP table for RFC_READ_TABLE check (default: {TEST_TABLE}).",
    )
    p.add_argument(
        "--fields",
        nargs="+",
        default=TEST_FIELDS,
        help=f"Fields for RFC_READ_TABLE check (default: {' '.join(TEST_FIELDS)}).",
    )
    p.add_argument(
        "--rows",
        type=int,
        default=TEST_ROWS,
        help=f"Max rows for RFC_READ_TABLE check (default: {TEST_ROWS}).",
    )
    p.add_argument(
        "--skip-read",
        action="store_true",
        help="Skip the RFC_READ_TABLE check (test connect + ping + system info only).",
    )
    return p


def main() -> None:
    args = _build_parser().parse_args()

    if args.env:
        cfg = _load_env_config(args.env)
        source_label = f".env profile ({args.env})"
        if not cfg:
            print(f"[FAIL] No environment variables found for profile '{args.env}'.")
            sys.exit(1)
    else:
        cfg = _clean_params(MANUAL_SAP_CONFIG)
        _validate_manual_config(cfg)
        source_label = "MANUAL_SAP_CONFIG"

    exit_code = run_connection_test(
        cfg=cfg,
        source_label=source_label,
        run_read_test=not args.skip_read,
        table=args.table,
        fields=args.fields,
        rows=args.rows,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
