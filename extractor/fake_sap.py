"""
Built-in demo SAP for the extractor (--fake-sap, the portal's fake mode, and the tests).

Behaves like RFC_READ_TABLE / BBP_RFC_READ_TABLE where it matters for the engine:
  * fixed-width WA lines with FIELDS OFFSET/LENGTH, trailing blanks stripped (as PyRFC does)
  * rows come back in a different order on every call (HANA has no stable order)
  * DATA_BUFFER_EXCEEDED when the requested fields exceed 512 characters
  * OPTIONS parsed as Open SQL: AND / OR / NOT, parentheses, = <> >= <= > <, IN, BETWEEN, LIKE
  * DD03L is served for every table, so metadata comes from "SAP" as well
Awkward data on purpose: '|' and quotes inside texts, a key with a leading blank in MAKT,
and ZWIDE, a table too wide for one RFC call.

Host name switches (connection params): 'nobbp' -> BBP_RFC_READ_TABLE missing,
'noin' -> IN syntax rejected (OPTION_NOT_VALID).
"""
from __future__ import annotations

import os
import random
import re
import time
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from .extractor import BufferExceeded, SapAbapError

# table -> [(field, key, datatype, length, decimals)]
SCHEMA: Dict[str, List[Tuple[str, bool, str, int, int]]] = {
    "DD03L": [("TABNAME", True, "CHAR", 30, 0), ("FIELDNAME", True, "CHAR", 30, 0), ("AS4LOCAL", True, "CHAR", 1, 0),
              ("AS4VERS", True, "NUMC", 4, 0), ("POSITION", True, "NUMC", 4, 0), ("KEYFLAG", False, "CHAR", 1, 0),
              ("DATATYPE", False, "CHAR", 4, 0), ("LENG", False, "NUMC", 6, 0), ("DECIMALS", False, "NUMC", 6, 0)],
    "T000": [("MANDT", True, "CLNT", 3, 0), ("MTEXT", False, "CHAR", 25, 0)],
    "AUFK": [("MANDT", True, "CLNT", 3, 0), ("AUFNR", True, "CHAR", 12, 0), ("AUART", False, "CHAR", 4, 0),
             ("AUTYP", False, "NUMC", 2, 0), ("WERKS", False, "CHAR", 4, 0), ("ERDAT", False, "DATS", 8, 0),
             ("KTEXT", False, "CHAR", 40, 0), ("OBJNR", False, "CHAR", 22, 0), ("LOEKZ", False, "CHAR", 1, 0),
             ("PRCTR", False, "CHAR", 10, 0), ("KOSTL", False, "CHAR", 10, 0)],
    "AFKO": [("MANDT", True, "CLNT", 3, 0), ("AUFNR", True, "CHAR", 12, 0), ("GSTRP", False, "DATS", 8, 0),
             ("GLTRP", False, "DATS", 8, 0), ("GAMNG", False, "QUAN", 13, 3), ("GMEIN", False, "UNIT", 3, 0),
             ("FEVOR", False, "CHAR", 3, 0), ("PLGRP", False, "CHAR", 3, 0)],
    "AFPO": [("MANDT", True, "CLNT", 3, 0), ("AUFNR", True, "CHAR", 12, 0), ("POSNR", True, "NUMC", 4, 0),
             ("MATNR", False, "CHAR", 40, 0), ("PSMNG", False, "QUAN", 13, 3), ("WEMNG", False, "QUAN", 13, 3),
             ("MEINS", False, "UNIT", 3, 0), ("DWERK", False, "CHAR", 4, 0), ("LGORT", False, "CHAR", 4, 0)],
    "MAKT": [("MANDT", True, "CLNT", 3, 0), ("MATNR", True, "CHAR", 40, 0), ("SPRAS", True, "LANG", 1, 0),
             ("MAKTX", False, "CHAR", 40, 0)],
    "JEST": [("MANDT", True, "CLNT", 3, 0), ("OBJNR", True, "CHAR", 22, 0), ("STAT", True, "CHAR", 5, 0),
             ("INACT", False, "CHAR", 1, 0), ("CHGNR", False, "NUMC", 3, 0)],
    "TJ02T": [("MANDT", True, "CLNT", 3, 0), ("ISTAT", True, "CHAR", 5, 0), ("SPRAS", True, "LANG", 1, 0),
              ("TXT04", False, "CHAR", 4, 0), ("TXT30", False, "CHAR", 30, 0)],
    "T003P": [("MANDT", True, "CLNT", 3, 0), ("SPRAS", True, "LANG", 1, 0), ("AUART", True, "CHAR", 4, 0),
              ("TXT", False, "CHAR", 40, 0)],
    "ZWIDE": [("MANDT", True, "CLNT", 3, 0), ("ID", True, "CHAR", 10, 0)]
             + [(f"TEXT{i:02d}", False, "CHAR", 40, 0) for i in range(1, 16)],
}

DATA: Dict[str, List[Dict[str, str]]] = {}


def _build_data() -> None:
    rng = random.Random(20261201)
    M = "100"
    materials = [f"MAT{i:04d}" for i in range(1, 61)]
    aufk, afko, afpo, jest = [], [], [], []
    start = date(2026, 10, 1)
    for i in range(1, 301):
        aufnr = f"{1000000 + i:012d}"
        objnr = f"OR{aufnr}"
        erdat = (start + timedelta(days=rng.randrange(61))).strftime("%Y%m%d")
        autyp = "10" if rng.random() < 0.8 else "30"
        text = rng.choice(["Pump housing", "Valve | body", "Shaft 'A' type", "Gear set", "Frame"])
        aufk.append({"MANDT": M, "AUFNR": aufnr, "AUART": "PM01" if autyp == "30" else rng.choice(["PP01", "PP02"]),
                     "AUTYP": autyp, "WERKS": rng.choice(["1101", "1102"]), "ERDAT": erdat,
                     "KTEXT": f"{text} {i}", "OBJNR": objnr, "LOEKZ": "X" if i % 37 == 0 else "",
                     "PRCTR": f"PC{rng.randrange(1, 6):08d}", "KOSTL": f"CC{rng.randrange(1, 9):08d}"})
        afko.append({"MANDT": M, "AUFNR": aufnr, "GSTRP": erdat, "GLTRP": erdat,
                     "GAMNG": f"{rng.randrange(1, 5000)}.000", "GMEIN": "PC", "FEVOR": "001", "PLGRP": "P01"})
        for pos in range(1, rng.choice([2, 3])):
            afpo.append({"MANDT": M, "AUFNR": aufnr, "POSNR": f"{pos:04d}", "MATNR": rng.choice(materials),
                         "PSMNG": "10.000", "WEMNG": f"{rng.randrange(0, 10)}.000", "MEINS": "PC",
                         "DWERK": "1102", "LGORT": "0001"})
        for stat in rng.sample(["I0001", "I0002", "I0009", "I0045", "I0076"], 3):
            jest.append({"MANDT": M, "OBJNR": objnr, "STAT": stat, "INACT": "X" if stat == "I0076" else "",
                         "CHGNR": f"{rng.randrange(1, 9):03d}"})
    makt = [{"MANDT": M, "MATNR": m, "SPRAS": lang, "MAKTX": f"{'Material' if lang == 'E' else 'Werkstoff'} {m}"}
            for m in materials for lang in ("E", "D")]
    # same material with a leading blank: a different SAP row that must survive as-is
    makt.append({"MANDT": M, "MATNR": " MAT0001", "SPRAS": "E", "MAKTX": "Leading-blank twin of MAT0001"})
    tj02t = [{"MANDT": M, "ISTAT": s, "SPRAS": lang, "TXT04": t4, "TXT30": t30}
             for s, t4, t30 in [("I0001", "CRTD", "Created"), ("I0002", "REL", "Released"),
                                ("I0009", "CNF", "Confirmed"), ("I0045", "TECO", "Technically completed"),
                                ("I0076", "DLFL", "Deletion flag")] for lang in ("E", "D")]
    t003p = [{"MANDT": M, "SPRAS": lang, "AUART": a, "TXT": f"{a} order type ({lang})"}
             for a in ("PP01", "PP02", "PM01") for lang in ("E", "D")]
    zwide = [dict({"MANDT": M, "ID": f"W{i:05d}"}, **{f"TEXT{j:02d}": f"row {i} text {j} " + "x" * 20
                                                      for j in range(1, 16)}) for i in range(1, 121)]
    DATA.update({"T000": [{"MANDT": M, "MTEXT": "Demo client"}], "AUFK": aufk, "AFKO": afko, "AFPO": afpo,
                 "MAKT": makt, "JEST": jest, "TJ02T": tj02t, "T003P": t003p, "ZWIDE": zwide})
    dd03l = []
    for tab, fields in SCHEMA.items():
        for pos, (f, key, typ, ln, dec) in enumerate(fields, 1):
            dd03l.append({"TABNAME": tab, "FIELDNAME": f, "AS4LOCAL": "A", "AS4VERS": "0000", "POSITION": f"{pos:04d}",
                          "KEYFLAG": "X" if key else "", "DATATYPE": typ, "LENG": f"{ln:06d}", "DECIMALS": f"{dec:06d}"})
        # an .INCLUDE line, as real DD03L has
        dd03l.append({"TABNAME": tab, "FIELDNAME": ".INCLUDE", "AS4LOCAL": "A", "AS4VERS": "0000",
                      "POSITION": "0099", "KEYFLAG": "", "DATATYPE": "", "LENG": "000000", "DECIMALS": "000000"})
    DATA["DD03L"] = dd03l


_build_data()


# ---------------------------------------------------------------- WHERE parser
_TOKEN = re.compile(r"\s*('(?:[^']|'')*'|>=|<=|<>|=|<|>|\(|\)|,|[A-Za-z0-9_/]+)")
_WORD_OPS = {"EQ": "=", "NE": "<>", "GE": ">=", "LE": "<=", "GT": ">", "LT": "<"}


class _Parser:
    def __init__(self, text: str):
        self.toks: List[str] = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            m = _TOKEN.match(text, pos)
            if not m:
                raise SapAbapError(f"OPTION_NOT_VALID near {text[pos:pos + 20]!r}", "OPTION_NOT_VALID")
            self.toks.append(m.group(1))
            pos = m.end()
            while pos < len(text) and text[pos] == " ":
                pos += 1
        self.i = 0

    def peek(self) -> Optional[str]:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self, expect: Optional[str] = None) -> str:
        t = self.peek()
        if t is None or (expect and t.upper() != expect):
            raise SapAbapError(f"OPTION_NOT_VALID: expected {expect or 'token'}, got {t}", "OPTION_NOT_VALID")
        self.i += 1
        return t

    def value(self) -> str:
        t = self.take()
        if t.startswith("'"):
            return t[1:-1].replace("''", "'")
        return t

    def parse(self) -> Callable[[Dict[str, str]], bool]:
        if self.peek() is None:
            return lambda r: True
        f = self.expr()
        if self.peek() is not None:
            raise SapAbapError(f"OPTION_NOT_VALID: unexpected {self.peek()}", "OPTION_NOT_VALID")
        return f

    def expr(self):
        parts = [self.and_expr()]
        while self.peek() and self.peek().upper() == "OR":
            self.take()
            parts.append(self.and_expr())
        return lambda r: any(p(r) for p in parts)

    def and_expr(self):
        parts = [self.not_expr()]
        while self.peek() and self.peek().upper() == "AND":
            self.take()
            parts.append(self.not_expr())
        return lambda r: all(p(r) for p in parts)

    def not_expr(self):
        if self.peek() and self.peek().upper() == "NOT":
            self.take()
            inner = self.not_expr()
            return lambda r: not inner(r)
        if self.peek() == "(":
            self.take("(")
            e = self.expr()
            self.take(")")
            return e
        return self.cond()

    def cond(self):
        fld = self.take().upper()
        op = self.take().upper()
        neg = False
        if op == "NOT":
            neg, op = True, self.take().upper()
        if op == "IN":
            self.take("(")
            vals = {self.value()}
            while self.peek() == ",":
                self.take(",")
                vals.add(self.value())
            self.take(")")
            return lambda r: (r.get(fld, "") in vals) != neg
        if op == "BETWEEN":
            lo = self.value()
            self.take("AND")
            hi = self.value()
            return lambda r: (lo <= r.get(fld, "") <= hi) != neg
        if op == "LIKE":
            pat = re.compile("^" + re.escape(self.value()).replace("%", ".*").replace("_", ".") + "$", re.S)
            return lambda r: bool(pat.match(r.get(fld, ""))) != neg
        op = _WORD_OPS.get(op, op)
        v = self.value()
        cmp = {"=": lambda a: a == v, "<>": lambda a: a != v, ">=": lambda a: a >= v, "<=": lambda a: a <= v,
               ">": lambda a: a > v, "<": lambda a: a < v}.get(op)
        if cmp is None:
            raise SapAbapError(f"OPTION_NOT_VALID: operator {op}", "OPTION_NOT_VALID")
        return lambda r: cmp(r.get(fld, ""))


# ---------------------------------------------------------------- connection
class FakeSapConnection:
    calls = 0  # class-wide counter (tests)

    def __init__(self, params: Dict[str, str]):
        self.params = params
        host = (params.get("ashost") or "").lower()
        self._no_bbp = "nobbp" in host
        self._no_in = "noin" in host
        self._rng = random.Random(hash(host) & 0xFFFF)

    def get_connection_attributes(self) -> Dict[str, str]:
        return {"sysId": "FAK", "client": self.params.get("client", "100"), "partnerRelease": "757"}

    def close(self) -> None:
        pass

    def call(self, function: str, **p: Any) -> Dict[str, Any]:
        FakeSapConnection.calls += 1
        delay = float(os.getenv("FAKE_SAP_DELAY_S", "0") or 0)   # tests: keep a run busy long enough to cancel
        if delay:
            time.sleep(delay)
        if function == "RFC_PING":
            return {}
        if function not in ("BBP_RFC_READ_TABLE", "RFC_READ_TABLE") or (self._no_bbp and function == "BBP_RFC_READ_TABLE"):
            raise SapAbapError(f"FU_NOT_FOUND: function {function} not found", "FU_NOT_FOUND")
        table = p["QUERY_TABLE"]
        if table not in SCHEMA:
            raise SapAbapError(f"TABLE_NOT_AVAILABLE: {table}", "TABLE_NOT_AVAILABLE")
        schema = {f: (ln, typ) for f, _, typ, ln, _ in SCHEMA[table]}
        fields = [f["FIELDNAME"] for f in p.get("FIELDS") or []] or [f for f, *_ in SCHEMA[table]]
        for f in fields:
            if f not in schema:
                raise SapAbapError(f"FIELD_NOT_VALID: {f}", "FIELD_NOT_VALID")
        widths = [self._out_len(*schema[f]) for f in fields]
        if sum(widths) > 512:
            raise BufferExceeded("DATA_BUFFER_EXCEEDED", "DATA_BUFFER_EXCEEDED")
        where = " ".join(o["TEXT"] for o in p.get("OPTIONS") or [])
        if self._no_in and re.search(r"\bIN\s*\(", where):
            raise SapAbapError("OPTION_NOT_VALID: IN not supported", "OPTION_NOT_VALID")
        pred = _Parser(where).parse()
        rows = [r for r in DATA[table] if pred(r)]
        self._rng.shuffle(rows)                      # no stable order, like HANA
        if p.get("ROWCOUNT"):
            rows = rows[: int(p["ROWCOUNT"])]
        offs, out_fields = 0, []
        for f, w in zip(fields, widths):
            out_fields.append({"FIELDNAME": f, "OFFSET": f"{offs:06d}", "LENGTH": f"{w:06d}", "TYPE": "C"})
            offs += w
        data = [{"WA": "".join(str(r.get(f, "")).ljust(w)[:w] for f, w in zip(fields, widths)).rstrip()}
                for r in rows]
        return {"FIELDS": out_fields, "DATA": data}

    @staticmethod
    def _out_len(length: int, typ: str) -> int:
        return length + 4 if typ in ("QUAN", "CURR", "DEC") else length
