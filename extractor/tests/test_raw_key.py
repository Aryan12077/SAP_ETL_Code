"""S/4HANA VBFA: the primary key is MANDT + RUUID, a RAW(16) GUID. BBP_RFC_READ_TABLE / RFC_READ_TABLE return only
its first 16 of 32 hex characters, so flow rows created together share one cut-off key and the key scan stops with
"repeated keys". RAW_KEY_REPLACEMENTS makes the engine key VBFA on VBELV/POSNV/VBELN/POSNN/VBTYP_N instead and leave
RUUID out. The demo SAP cuts values to the field length exactly like SAP does, so it reproduces the real failure."""
import copy

import pytest

from extractor import extractor as ex
from extractor import fake_sap as fs
from extractor.extractor import Column, replace_raw_key
from extractor.tests import fake_sales
from extractor.tests.test_incremental_engine import run, va05

FLOW_COLS = ["VBELV", "POSNV", "VBELN", "POSNN", "VBTYP_N"]


@pytest.fixture(autouse=True, scope="module")
def s4_vbfa():
    """Sales demo data with VBFA shaped like S/4HANA: RUUID RAW(16), several flow rows per order (delivery, goods
    issue, invoice) whose GUIDs share the first 16 hex characters, as in SE16N."""
    schema, data = copy.deepcopy(fs.SCHEMA), copy.deepcopy(fs.DATA)
    fake_sales.install()
    fs.SCHEMA["VBFA"] = [("RUUID" if f == "RUUID" else f, k, "RAW" if f == "RUUID" else t, 16 if f == "RUUID" else n, d)
                         for f, k, t, n, d in fs.SCHEMA["VBFA"]]
    rows, seq = [], 0
    for r in fs.DATA["VBFA"]:
        for cat, follow in (("J", r["VBELN"]), ("R", "49" + r["VBELN"][2:]), ("M", "90" + r["VBELN"][2:])):
            for posnv in ("000010", "000020"):
                seq += 1
                rows.append(dict(r, RUUID="0634D8C78BF71FE1" + f"{seq:016X}", POSNV=posnv, POSNN=posnv,
                                 VBELN=follow, VBTYP_N=cat))
    fs.DATA["VBFA"] = rows
    yield
    fs.SCHEMA.clear(); fs.SCHEMA.update(schema)
    fs.DATA.clear(); fs.DATA.update(data)


def _staged_flow(query, p):
    t = next(t for t in p["tables"] if t["sapTable"] == "VBFA")
    return sorted(query(f'SELECT {", ".join(c.lower() for c in FLOW_COLS)} '
                        f'FROM "{p["target"]["schema"]}"."{t["targetTable"]}"'))


def _expected_flow(p):
    vbak = {r["VBELN"] for r in fs.DATA["VBAK"] if r["BUKRS_VF"] in p["selection"]["units"]
            and "20250101" <= r["AUDAT"] <= "20250131"}
    return sorted(tuple(r[c] for c in FLOW_COLS) for r in fs.DATA["VBFA"] if r["VBELV"] in vbak)


def test_s4_vbfa_without_the_rule_fails_with_repeated_keys(pg_params, schema, query, registry, monkeypatch):
    monkeypatch.setattr(ex, "RAW_KEY_REPLACEMENTS", {})
    res, _ = run(va05(schema), pg_params)
    assert res.status == "failed"
    assert "repeated keys" in str(res.error)


def test_s4_vbfa_is_keyed_on_the_business_key_and_complete(pg_params, schema, query, registry):
    p = va05(schema)
    res, _ = run(p, pg_params)
    assert res.status == "succeeded", res.error
    exp = _expected_flow(p)
    assert len(exp) > 50
    assert _staged_flow(query, p) == exp                       # every flow row, none merged away
    cols = {r[0] for r in query("SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = %s AND table_name = 'stg_sap_va05_vbfa'", (schema,))}
    assert "ruuid" not in cols                                  # the cut-off GUID is not stored
    # an incremental rerun (documents replaced in staging) keeps exactly the same rows
    res, plan = run(p, pg_params)
    assert res.status == "succeeded", res.error
    assert plan.mode == "incremental"
    assert _staged_flow(query, p) == exp


def test_rule_only_applies_to_a_raw_key():
    def cols(ruuid_type):
        return {c.name: c for c in [
            Column("MANDT", 1, True, "CLNT", 3, 0), Column("RUUID", 2, True, ruuid_type, 16, 0),
            Column("VBELV", 3, False, "CHAR", 10, 0), Column("POSNV", 4, False, "NUMC", 6, 0),
            Column("VBELN", 5, False, "CHAR", 10, 0), Column("POSNN", 6, False, "NUMC", 6, 0),
            Column("VBTYP_N", 7, False, "CHAR", 4, 0)]}
    out, raw = replace_raw_key("VBFA", cols("RAW"))
    assert raw == ("RUUID",)
    assert [n for n, c in out.items() if c.key] == ["MANDT", "VBELV", "POSNV", "VBELN", "POSNN", "VBTYP_N"]
    # CHAR RUUID (as in the demo data of the other tests), ECC VBFA and other tables: unchanged
    same = cols("CHAR")
    assert replace_raw_key("VBFA", same) == (same, ())
    ecc = {c.name: c for c in [Column("MANDT", 1, True, "CLNT", 3, 0), Column("VBELV", 2, True, "CHAR", 10, 0)]}
    assert replace_raw_key("VBFA", ecc) == (ecc, ())
    assert replace_raw_key("VBAK", cols("RAW")) == (cols("RAW"), ())


def test_s4_matdoc_is_keyed_on_the_document_item():
    parts = [Column(f"KEY{i}", i + 1, True, "RAW", n, 0) for i, n in enumerate((4, 4, 5, 1, 1, 1), 1)]
    cols = {c.name: c for c in [
        Column("MANDT", 1, True, "CLNT", 3, 0), *parts, Column("RECORD_TYPE", 8, False, "CHAR", 30, 0),
        Column("HEADER_COUNTER", 9, False, "INT4", 10, 0), Column("BUDAT", 10, False, "DATS", 8, 0),
        Column("MBLNR", 11, False, "CHAR", 10, 0), Column("MJAHR", 12, False, "NUMC", 4, 0),
        Column("ZEILE", 13, False, "NUMC", 4, 0)]}
    out, raw = replace_raw_key("MATDOC", cols)
    assert raw == ("KEY1", "KEY2", "KEY3", "KEY4", "KEY5", "KEY6")
    # MBLNR first: large reads are split into MBLNR ranges
    assert [n for n, c in out.items() if c.key] == ["MANDT", "MBLNR", "MJAHR", "ZEILE", "RECORD_TYPE", "HEADER_COUNTER"]
    assert set(out) == set(cols)
    no_item = {n: c for n, c in cols.items() if n != "ZEILE"}
    assert replace_raw_key("MATDOC", no_item) == (no_item, ())
