"""In-process stand-ins for SAP and PostgreSQL.

Used by the tests and by PORTAL_GATEWAY_MODE=fake (to click through the portal
on a machine without SAP access). Every test result made with these is flagged
`simulated: true` by the services.

Triggers, same as the frontend mock:
  password "wrong"              -> logon / authentication failure
  host containing "unreachable" -> communication failure
"""
from __future__ import annotations

import re
from typing import Any

from .postgres import PgError, PgGateway
from .sap import SapAbapError, SapCommunicationError, SapGateway, SapLogonError, SapSession

# A tiny data dictionary: table -> (class, text, [(field, pos, key, type, leng, dec, domain, rollname, text)])
_DDIC: dict[str, tuple[str, str, list[tuple]]] = {
    "T000": ("TRANSP", "Clients", [
        ("MANDT", 1, "X", "CLNT", 3, 0, "MANDT", "MANDT", "Client"),
        ("MTEXT", 2, "", "CHAR", 25, 0, "TEXT25", "MTEXT_D", "Client name"),
    ]),
    "AUFK": ("TRANSP", "Order master data", [
        ("MANDT", 1, "X", "CLNT", 3, 0, "MANDT", "MANDT", "Client"),
        ("AUFNR", 2, "X", "CHAR", 12, 0, "AUFNR", "AUFNR", "Order Number"),
        ("AUART", 3, "", "CHAR", 4, 0, "AUFART", "AUFART", "Order Type"),
        ("ERDAT", 4, "", "DATS", 8, 0, "DATUM", "AUFERFDAT", "Created on"),
        ("AEDAT", 5, "", "DATS", 8, 0, "DATUM", "AUFAEDAT", "Change date for Order Master"),
        ("BUKRS", 6, "", "CHAR", 4, 0, "BUKRS", "BUKRS", "Company Code"),
        ("WERKS", 7, "", "CHAR", 4, 0, "WERKS", "WERKS_D", "Plant"),
        ("OBJNR", 8, "", "CHAR", 22, 0, "J_OBJNR", "J_OBJNR", "Object number"),
        ("LOEKZ", 9, "", "CHAR", 1, 0, "XFELD", "AUFLOEKZ", "Deletion flag"),
    ]),
    "AFKO": ("TRANSP", "Order header data PP orders", [
        ("MANDT", 1, "X", "CLNT", 3, 0, "MANDT", "MANDT", "Client"),
        ("AUFNR", 2, "X", "CHAR", 12, 0, "AUFNR", "AUFNR", "Order Number"),
        ("GSTRP", 3, "", "DATS", 8, 0, "DATUM", "PM_ORDGSTRP", "Basic Start Date"),
        ("GLTRP", 4, "", "DATS", 8, 0, "DATUM", "CO_GLTRP", "Basic finish date"),
        ("GAMNG", 5, "", "QUAN", 13, 3, "MENGV13", "GAMNG", "Total order quantity"),
        ("PLNBEZ", 6, "", "CHAR", 40, 0, "MATNR", "MATNR", "Material Number"),
    ]),
    "JEST": ("TRANSP", "Individual Object Status", [
        ("MANDT", 1, "X", "CLNT", 3, 0, "MANDT", "MANDT", "Client"),
        ("OBJNR", 2, "X", "CHAR", 22, 0, "J_OBJNR", "J_OBJNR", "Object number"),
        ("STAT", 3, "X", "CHAR", 5, 0, "J_STATUS", "J_STATUS", "Object status"),
        ("INACT", 4, "", "CHAR", 1, 0, "XFELD", "J_INACT", "Indicator: Status Is Inactive"),
        ("CHGNR", 5, "", "NUMC", 3, 0, "J_CHGNR", "J_CHGNR", "Change number"),
    ]),
    "ACDOCA": ("TRANSP", "Universal Journal Entry Line Items", [
        ("RCLNT", 1, "X", "CLNT", 3, 0, "MANDT", "MANDT", "Client"),
        ("RLDNR", 2, "X", "CHAR", 2, 0, "FINS_LEDGER", "FINS_LEDGER", "Ledger"),
        ("RBUKRS", 3, "X", "CHAR", 4, 0, "BUKRS", "BUKRS", "Company Code"),
        ("GJAHR", 4, "X", "NUMC", 4, 0, "GJAHR", "GJAHR", "Fiscal Year"),
        ("BELNR", 5, "X", "CHAR", 10, 0, "BELNR", "BELNR_D", "Journal Entry"),
        ("DOCLN", 6, "X", "CHAR", 6, 0, "DOCLN6", "DOCLN6", "Journal Entry Line"),
        ("BUDAT", 7, "", "DATS", 8, 0, "DATUM", "BUDAT", "Posting Date"),
        ("TIMESTAMP", 8, "", "DEC", 15, 0, "TZNTSTMPS", "TIMESTAMP", "UTC Time Stamp"),
    ]),
}

_COND = re.compile(r"(\w+)\s*(=|<>|>=|<=|LIKE|IN)\s*(\([^)]*\)|'(?:[^']|'')*')", re.I)


def _lit(v: str) -> str:
    return v.strip()[1:-1].replace("''", "'")


_OR_GROUP = re.compile(r"\(([^()]*\bOR\b[^()]*)\)")


def _where(where: str):
    # "( a OR b OR c )" groups: the row must match at least one alternative
    groups = [[_where(alt) for alt in re.split(r"\bOR\b", g)] for g in _OR_GROUP.findall(where)]
    plain = _OR_GROUP.sub(" ", where)
    base = _where_and(plain)
    return lambda row: base(row) and all(any(m(row) for m in g) for g in groups)


def _where_and(where: str):
    conds = []
    for f, op, val in _COND.findall(where):
        op = op.upper()
        if op == "IN":
            vals = {_lit(x) for x in re.findall(r"'(?:[^']|'')*'", val)}
            conds.append((f.upper(), "IN", vals))
        else:
            conds.append((f.upper(), op, _lit(val)))

    def match(row: dict[str, str]) -> bool:
        for f, op, v in conds:
            x = row.get(f, "")
            if op == "=" and x != v: return False
            if op == "<>" and x == v: return False
            if op == ">=" and x < v: return False
            if op == "<=" and x > v: return False
            if op == "IN" and x not in v: return False
            if op == "LIKE" and not re.fullmatch(re.escape(v).replace("%", ".*").replace("_", "."), x): return False
        return True
    return match


def _rows(table: str) -> list[dict[str, str]]:
    if table == "DD02L":
        return [{"TABNAME": t, "AS4LOCAL": "A", "AS4VERS": "0000", "TABCLASS": c} for t, (c, _, _) in _DDIC.items()]
    if table == "DD02T":
        return [{"TABNAME": t, "DDLANGUAGE": "E", "AS4LOCAL": "A", "AS4VERS": "0000", "DDTEXT": x} for t, (_, x, _) in _DDIC.items()]
    if table == "DD03L":
        out = []
        for t, (_, _, cols) in _DDIC.items():
            for (f, pos, key, typ, leng, dec, dom, roll, _) in cols:
                out.append({"TABNAME": t, "FIELDNAME": f, "AS4LOCAL": "A", "AS4VERS": "0000", "POSITION": f"{pos:04d}",
                            "KEYFLAG": key, "DATATYPE": typ, "LENG": f"{leng:06d}", "DECIMALS": f"{dec:06d}",
                            "DOMNAME": dom, "ROLLNAME": roll})
        return out
    if table == "DD04T":
        seen, out = set(), []
        for _, (_, _, cols) in _DDIC.items():
            for c in cols:
                if c[7] not in seen:
                    seen.add(c[7])
                    out.append({"ROLLNAME": c[7], "DDLANGUAGE": "E", "AS4LOCAL": "A", "AS4VERS": "0000", "DDTEXT": c[8]})
        return out
    if table == "T000":
        return [{"MANDT": "100", "MTEXT": "Production"}]
    if table in _DDIC:
        return []
    raise SapAbapError(f"TABLE_NOT_AVAILABLE: {table}", "TABLE_NOT_AVAILABLE")


class FakeSapSession(SapSession):
    def __init__(self, params: dict):
        self.params = params
        self.calls: list[str] = []

    def call(self, function: str, **p: Any) -> dict:
        self.calls.append(function)
        if function == "RFC_PING":
            return {}
        if function == "BBP_RFC_READ_TABLE" and self.params.get("_no_bbp"):
            raise SapAbapError("Function module BBP_RFC_READ_TABLE not found", "FU_NOT_FOUND")
        if function not in ("BBP_RFC_READ_TABLE", "RFC_READ_TABLE"):
            raise SapAbapError(f"Function module {function} not found", "FU_NOT_FOUND")
        where = " ".join(o["TEXT"] for o in p.get("OPTIONS", []))
        fields = [f["FIELDNAME"] for f in p.get("FIELDS", [])]
        rows = [r for r in _rows(p["QUERY_TABLE"]) if _where(where)(r)]
        if p.get("ROWCOUNT"):
            rows = rows[: p["ROWCOUNT"]]
        return {"DATA": [{"WA": "|".join(r.get(f, "") for f in fields)} for r in rows]}

    def attributes(self) -> dict:
        return {"sysId": "FAK", "partnerRelease": "754", "client": self.params.get("client", "")}

    def close(self) -> None:
        pass


class FakeSapGateway(SapGateway):
    def open(self, params: dict[str, str]) -> SapSession:
        host = (params.get("ashost") or "").lower()
        if "unreachable" in host:
            raise SapCommunicationError(f"partner '{host}:33{params.get('sysnr', '00')}' not reached")
        if params.get("passwd") == "wrong":
            raise SapLogonError("Name or password is incorrect (repeat logon)")
        return FakeSapSession(params)


class FakePgGateway(PgGateway):
    def probe(self, params: dict, schema: str, table_like: str | None = None) -> dict:
        if "unreachable" in (params.get("host") or ""):
            raise PgError("COMMUNICATION_FAILURE", f"could not connect to server at {params.get('host')}: timeout")
        if params.get("password") == "wrong":
            raise PgError("AUTH_FAILED", f'password authentication failed for user "{params.get("user")}"')
        exists = schema in {"sap_stg_ecc", "sap_stg_hana", "public"}
        return {"serverVersion": "16.4 (fake)", "database": params.get("dbname"), "user": params.get("user"),
                "schemaExists": exists, "canCreateInSchema": exists, "canUseSchema": exists, "canCreateInDb": True}
