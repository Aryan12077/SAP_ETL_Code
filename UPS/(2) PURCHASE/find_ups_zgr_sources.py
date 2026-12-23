"""
UPS ZGR - find the SAP source of PO Logics, CBM, Gross Weight and Vendor Bill No.  (READ-ONLY)

Reads only the data dictionary (DD03L / DD03T) and a few rows of the UPS custom tables for the
POs / GR documents in the SAP export zgr_details_010926_300926.xlsx. Writes nothing to SAP or PostgreSQL.

Run from the PICFARE FINAL folder with the venv active and the UPS VPN on:
    venv\\Scripts\\python "UPS\\(2) PURCHASE\\find_ups_zgr_sources.py"
Output: Claude outputs\\ups_zgr_sources.txt   (paste it back, or just say "done")
"""
import os
import sys
from pathlib import Path

_THIS = Path(__file__).resolve().parent
_ROOT = _THIS.parent.parent
sys.path.insert(0, str(_ROOT))
import connections  # noqa: E402  (loads .env, registers the RFC SDK DLLs)

# custom tables found in UPS TADIR (packages Z001 / ZDEV / ZUPS) that may hold the ZGR fields
CANDIDATES = ["ZCBM_TAB", "ZMKPF", "ZINV_HEADER", "ZINV_ITEM", "ZINV_GRDATE", "ZMILL_INFO",
              "ZPACK_H", "ZPACKINGLIST", "ZPACKLIST", "ZEXPORT_INV_VAL"]
STANDARD = ["EKKO", "EKPO", "MKPF", "MSEG", "RBKP", "RSEG"]   # only their customer (Z*/ZZ*/YY*) fields

# sample keys from the SAP export (PO header values known: see the expected column)
SAMPLE_PO = ["4500067061", "4500067071", "6100015791", "4500067064", "7500001347", "4500067321"]
SAMPLE_GR = ["5001353495", "5001353474", "5001356335", "5001351645", "5001350256", "5001356329"]
SAMPLE_IV = ["5105628966", "5105627208", "5105629712"]
EXPECTED = """Expected from the SAP export:
  PO 4500067061 -> PO Logics DOMESTIC SALE, CBM 0,     Gross Weight 87631.6
  PO 4500067071 -> PO Logics IMPORT,        CBM 16.83, Gross Weight 5820
  PO 6100015791 -> PO Logics EXPORT SALE,   CBM 1.2,   Gross Weight 1387
  PO 4500067064 -> PO Logics COURIER CHARGES, CBM 0,   Gross Weight 1.2
  PO 7500001347 -> PO Logics IMPORT,        CBM 2.69,  Gross Weight 2718
  PO 4500067321 -> PO Logics MISC,          CBM 0,     Gross Weight 0
  GR 5001351645 -> Vendor Bill No. DI/26-27/0407 (invoice XBLNR is JDOTXF7)
  GR 5001350256 -> Vendor Bill No. 2026-27/173   (invoice XBLNR is GH/XH2627/009078)
  GR 5001356329 -> Vendor Bill No. blank         (invoice XBLNR is 2026/27/1183)
"""


def read(conn, table, fields, where="", rowcount=0):
    opts = []
    while where:
        opts.append({"TEXT": where[:72]})
        where = where[72:]
    res = conn.call("BBP_RFC_READ_TABLE", QUERY_TABLE=table, DELIMITER="|",
                    FIELDS=[{"FIELDNAME": f} for f in fields], OPTIONS=opts, ROWCOUNT=rowcount)
    meta = res.get("FIELDS", [])
    out = []
    for r in res.get("DATA", []):
        wa = r["WA"]
        out.append({m["FIELDNAME"]: wa[int(m["OFFSET"]):int(m["OFFSET"]) + int(m["LENGTH"])].strip() for m in meta})
    return out


def in_list(field, values):
    return f"{field} IN ( " + " , ".join(f"'{v}'" for v in values) + " )"


def main():
    missing = connections.missing_sap_params("UPS")
    if missing:
        sys.exit("Add these UPS_* lines to .env first: " + ", ".join(missing))
    conn = connections.get_sap_connection("UPS")
    lines = [EXPECTED]

    def fields_of(table):
        rows = read(conn, "DD03L", ["FIELDNAME", "POSITION", "KEYFLAG", "ROLLNAME", "DATATYPE", "LENG"],
                    f"TABNAME = '{table}' AND AS4LOCAL = 'A'")
        rows = [r for r in rows if not r["FIELDNAME"].startswith(".")]
        return sorted(rows, key=lambda r: int(r["POSITION"] or 0))

    def text_of(rollnames):
        if not rollnames:
            return {}
        try:
            rows = read(conn, "DD04T", ["ROLLNAME", "DDTEXT"],
                        in_list("ROLLNAME", rollnames[:40]) + " AND DDLANGUAGE = 'E'")
            return {r["ROLLNAME"]: r["DDTEXT"] for r in rows}
        except Exception:  # noqa: BLE001
            return {}

    # 1. customer fields appended to the standard tables
    for t in STANDARD:
        f = [r for r in fields_of(t) if r["FIELDNAME"].startswith(("ZZ", "YY", "ZZ1_"))
             or (r["FIELDNAME"].startswith("Z") and r["ROLLNAME"].startswith(("Z", "Y")))]
        txt = text_of([r["ROLLNAME"] for r in f])
        lines.append(f"\n== {t}: customer fields ({len(f)})")
        for r in f:
            lines.append(f"  {r['FIELDNAME']:30} {r['DATATYPE']}{r['LENG']:>5}  {r['ROLLNAME']:30} {txt.get(r['ROLLNAME'], '')}")
        if f and t in ("EKKO", "MKPF", "RBKP"):
            key, vals = {"EKKO": ("EBELN", SAMPLE_PO), "MKPF": ("MBLNR", SAMPLE_GR), "RBKP": ("BELNR", SAMPLE_IV)}[t]
            names = [key] + [r["FIELDNAME"] for r in f][:20]
            for row in read(conn, t, names, in_list(key, vals)):
                lines.append("    " + " | ".join(f"{k}={v}" for k, v in row.items() if v))

    # 2. the custom tables: all fields, then rows for the sample POs / GRs
    for t in CANDIDATES:
        try:
            f = fields_of(t)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"\n== {t}: cannot read DD03L ({exc})")
            continue
        if not f:
            lines.append(f"\n== {t}: not found")
            continue
        txt = text_of([r["ROLLNAME"] for r in f])
        lines.append(f"\n== {t}: {len(f)} fields")
        for r in f:
            lines.append(f"  {'K' if r['KEYFLAG'] == 'X' else ' '} {r['FIELDNAME']:30} {r['DATATYPE']}{r['LENG']:>5}  "
                         f"{r['ROLLNAME']:30} {txt.get(r['ROLLNAME'], '')}")
        names = [r["FIELDNAME"] for r in f if r["DATATYPE"] not in ("RAW", "RSTR", "STRG", "LRAW")]
        where = ""
        for key, vals in (("EBELN", SAMPLE_PO), ("MBLNR", SAMPLE_GR), ("BELNR", SAMPLE_IV)):
            if key in names:
                where = in_list(key, vals)
                break
        try:
            rows = read(conn, t, names[:40], where, rowcount=0 if where else 10)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"    (rows not readable: {exc})")
            continue
        lines.append(f"    rows {'for the sample keys' if where else '(first 10, no PO/GR key field)'}: {len(rows)}")
        for row in rows[:30]:
            lines.append("    " + " | ".join(f"{k}={v}" for k, v in row.items() if v))

    out_dir = _ROOT / "Claude outputs"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / "ups_zgr_sources.txt"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nWritten to {out}")


if __name__ == "__main__":
    main()
