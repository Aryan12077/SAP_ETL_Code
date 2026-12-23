"""
Validate the ZGR register query against a SAP GR_DETAILS export
================================================================
Runs UPS/POSTGRES QUERIES/Purchase Queries/zgr_details_ups_postgres.sql on the
staging tables (sap_stg_ups, filled by ZGR_Details_UPS.py) and compares the
result with an Excel export from SAP, row by row and column by column.

    python "UPS/(2) PURCHASE/validate_zgr_ups.py" --excel "D:\\...\\zgr_details_010926_300926.xlsx"

The SAP export may be filtered (e.g. on material groups): the query result is
limited to the material groups, plants and posting dates that occur in the
export before rows are matched. Rows are matched on Mat. Doc. No. + PO No. +
Item. Blank and zero count as equal; numbers are compared by value to 2 decimals;
leading zeros are ignored; dates are compared as dates.

Output: a summary on screen, and a CSV of every mismatching cell plus the
unmatched rows in "Claude outputs".
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Sequence, Tuple

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))          # UPS/(2) PURCHASE
_UPS_DIR = os.path.dirname(_THIS_DIR)                             # UPS
_ROOT_DIR = os.path.dirname(_UPS_DIR)                             # PICFARE FINAL
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

DEFAULT_SQL = os.path.join(_UPS_DIR, "POSTGRES QUERIES", "Purchase Queries", "zgr_details_ups_postgres.sql")
OUTPUT_DIR = os.path.join(_ROOT_DIR, "Claude outputs")
KEY = ("Mat. Doc. No.", "PO No.", "Item")
FILTER_COLS = ("Mat. Group", "Plant")          # limit the query to what the export contains
DATE_COL = "Post.Date"


def norm(v: Any) -> str:
    """Comparable text: blank/zero -> '', numbers by value (1 = 1.000; 2 dp), dates ISO,
    digit strings without leading zeros."""
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    if s in ("", "None", "nan", "NaT"):
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    if len(s) == 8 and s.isdigit() and s[:2] in ("19", "20"):          # SAP date text YYYYMMDD
        try:
            return datetime.strptime(s, "%Y%m%d").date().isoformat()
        except ValueError:
            pass
    if s.isdigit():
        return s.lstrip("0") or ""
    try:
        d = Decimal(s.replace(",", ""))
    except InvalidOperation:
        return s
    if d == 0:
        return ""
    d = d.quantize(Decimal("0.01"))
    return str(d.to_integral_value()) if d == d.to_integral_value() else f"{d:.2f}"


def read_excel(path: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    from openpyxl import load_workbook
    ws = load_workbook(path, read_only=True, data_only=True).worksheets[0]
    it = ws.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(it)]
    rows = []
    for r in it:
        rec = dict(zip(header, r))
        if all(norm(rec.get(k)) == "" for k in KEY):      # total / blank lines
            continue
        rows.append(rec)
    return header, rows


def run_query(sql_path: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    from connections import get_postgres_connection
    with open(sql_path, encoding="utf-8") as f:
        sql = f.read().strip().rstrip(";")
    conn = get_postgres_connection()
    try:
        cur = conn.cursor()
        cur.execute(sql)
        cols = [d[0] for d in cur.description]
        return cols, [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def key_of(rec: Dict[str, Any]) -> Tuple[str, ...]:
    return tuple(norm(rec.get(k)) for k in KEY)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--excel", required=True, help="SAP GR_DETAILS export (.xlsx)")
    ap.add_argument("--sql", default=DEFAULT_SQL, help="register query (default: %(default)s)")
    args = ap.parse_args()

    sap_cols, sap = read_excel(args.excel)
    q_cols, query = run_query(args.sql)

    print(f"SAP export : {len(sap)} rows, {len(sap_cols)} columns")
    print(f"Query      : {len(query)} rows, {len(q_cols)} columns  ({args.sql})")
    if sap_cols != q_cols:
        print("COLUMNS DIFFER")
        print("  only in SAP  :", [c for c in sap_cols if c not in q_cols])
        print("  only in query:", [c for c in q_cols if c not in sap_cols])
        print("  order equal  :", [c for c in sap_cols if c in q_cols] == [c for c in q_cols if c in sap_cols])
    else:
        print("Columns    : identical names and order")

    # limit the query to the scope of the (possibly filtered) export
    scope = {c: {norm(r.get(c)) for r in sap} for c in FILTER_COLS if c in q_cols}
    dates = sorted(norm(r.get(DATE_COL)) for r in sap if norm(r.get(DATE_COL)))
    in_scope = [r for r in query
                if all(norm(r.get(c)) in vals for c, vals in scope.items())
                and (not dates or dates[0] <= norm(r.get(DATE_COL)) <= dates[-1])]
    print(f"Scope      : {', '.join(f'{c} in {sorted(v)}' for c, v in scope.items())}; "
          f"{DATE_COL} {dates[0] if dates else '?'} .. {dates[-1] if dates else '?'}")
    print(f"Query rows in that scope: {len(in_scope)}")

    sap_by = {key_of(r): r for r in sap}
    q_by = {key_of(r): r for r in in_scope}
    dup_s, dup_q = len(sap) - len(sap_by), len(in_scope) - len(q_by)
    both = sorted(set(sap_by) & set(q_by))
    only_sap = sorted(set(sap_by) - set(q_by))
    only_q = sorted(set(q_by) - set(sap_by))
    print(f"Rows       : matched {len(both)} | only in SAP {len(only_sap)} | only in query {len(only_q)}"
          f" | duplicate keys SAP {dup_s}, query {dup_q}")

    all_keys = {key_of(r) for r in query}
    if only_sap:
        outside = [k for k in only_sap if k in all_keys]
        print(f"  only-in-SAP rows that the query has outside the scope: {len(outside)}")
        for k in only_sap[:10]:
            r = sap_by[k]
            print("   ", dict(zip(KEY, k)), {c: norm(r.get(c)) for c in ("Plant", "Mat. Group", "Purchase Doc Type", DATE_COL)})

    mism: List[List[str]] = []
    print("\nColumn                   match")
    for c in sap_cols:
        if c in KEY or c not in q_cols:
            continue
        bad = [(k, norm(sap_by[k].get(c)), norm(q_by[k].get(c))) for k in both
               if norm(sap_by[k].get(c)) != norm(q_by[k].get(c))]
        ok = len(both) - len(bad)
        flag = "" if not bad else "   e.g. " + "; ".join(f"SAP {a!r} vs query {b!r}" for _, a, b in bad[:2])
        print(f"{c:24} {ok:4}/{len(both)}{flag}")
        mism += [["mismatch", *k, c, a, b] for k, a, b in bad]
    mism += [["only_in_sap", *k, "", "", ""] for k in only_sap]
    mism += [["only_in_query", *k, "", "", ""] for k in only_q]

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = os.path.join(OUTPUT_DIR, f"ZGR_UPS_validation_{datetime.now():%Y%m%d_%H%M%S}.csv")
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["kind", *KEY, "column", "sap", "query"])
        w.writerows(mism)
    print(f"\nDetails: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
