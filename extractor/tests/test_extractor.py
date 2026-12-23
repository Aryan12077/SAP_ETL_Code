import copy
import json
import uuid

import pytest

from extractor.extractor import (
    DryRunLoader, Engine, Events, FakeRegistryMetadata, RegistryMetadata, StagingLoader, Tuning, format_options,
    periods_for, plan_chunks, Column, main, uses_date_window,
)
from extractor.fake_sap import DATA, SCHEMA, FakeSapConnection


def T(name, cols, order, dep=None, filters=None):
    return {"sapTable": name, "description": "", "metadataSource": "DD03L", "selectedColumns": cols,
            "extractionOrder": order, "dependsOn": dep, "filters": filters or [], "loadType": "full",
            "full": {"mode": "truncate_reload"}, "incremental": None, "frequency": "pipeline",
            "targetTable": f"stg_sap_coois_{name.lower()}"}


def F(field, op, values=None, param=None):
    return {"id": field, "field": field, "operator": op, "values": values, "param": param}


def D(parent, pf, cf):
    return {"parentTable": parent, "parentField": pf, "childField": cf}


def coois(schema, split="none", proc=""):
    return {
        "id": "pl_test", "name": "COOIS test", "version": 3, "tcode": "COOIS", "clientId": "cl_1",
        "module": "Production & Maintenance",
        "source": {"connectionId": "sap_1", "systemType": "HANA"},
        "target": {"connectionId": "pg_1", "schema": schema, "tableNamePattern": "stg_sap_{prefix}_{table}",
                   "prefix": "coois", "loadProcedure": proc},
        "selection": {"unitType": "plant", "units": ["1102"], "dateFrom": "2026-10-01", "dateTo": "2026-10-31",
                      "language": "E", "periodSplit": split},
        "schedule": {"frequency": "manual", "time": "02:00"},
        "tables": [
            T("AUFK", ["AUFNR", "AUART", "AUTYP", "WERKS", "ERDAT", "KTEXT", "OBJNR", "LOEKZ", "PRCTR"], 1, filters=[
                F("WERKS", "IN", param="units"), F("AUTYP", "EQ", ["10"]), F("ERDAT", "GE", param="dateFrom"),
                F("ERDAT", "LE", param="dateTo"), F("LOEKZ", "EQ", [""])]),
            T("AFKO", ["AUFNR", "GSTRP", "GLTRP", "GAMNG", "GMEIN"], 2, D("AUFK", "AUFNR", "AUFNR")),
            T("AFPO", ["AUFNR", "POSNR", "MATNR", "PSMNG", "WEMNG", "MEINS"], 3, D("AUFK", "AUFNR", "AUFNR")),
            T("MAKT", ["MATNR", "SPRAS", "MAKTX"], 4, D("AFPO", "MATNR", "MATNR"), [F("SPRAS", "EQ", param="language")]),
            T("JEST", ["OBJNR", "STAT", "INACT"], 5, D("AUFK", "OBJNR", "OBJNR"), [F("INACT", "EQ", [""])]),
            T("TJ02T", ["ISTAT", "SPRAS", "TXT04", "TXT30"], 6, D("JEST", "STAT", "ISTAT"),
              [F("SPRAS", "EQ", param="language")]),
            T("T003P", ["SPRAS", "AUART", "TXT"], 7, D("AUFK", "AUART", "AUART"), [F("SPRAS", "EQ", param="language")]),
        ],
    }


def spec(pipeline, host="sap-demo"):
    return {"specVersion": 1, "executionId": "ex_test", "runUuid": str(uuid.uuid4()), "pipeline": pipeline,
            "sap": {"systemType": "HANA", "params": {"ashost": host, "sysnr": "00", "client": "100"}, "user": "U",
                    "secretRef": None},
            "postgres": {}, "keyringService": "test", "tables": [], "options": {}}


# set by the autouse fixture in conftest.py: tests that use the `registry` fixture read metadata from it
REGISTRY = {}


def run(s, pg_params, tuning=None, events=False, metadata=None, **kw):
    loader = StagingLoader(pg_params, s["runUuid"])
    if metadata is None:
        metadata = RegistryMetadata(REGISTRY["schema"], "sap_hana_metadata", pg_params)
    return Engine(s, tuning or Tuning(retry_delay_s=0), Events(events), FakeSapConnection, loader,
                  metadata=metadata, **kw).run()


def expected(d_from="20261001", d_to="20261031"):
    aufk = [r for r in DATA["AUFK"] if r["WERKS"] == "1102" and r["AUTYP"] == "10" and d_from <= r["ERDAT"] <= d_to
            and r["LOEKZ"] == ""]
    aufnr = {r["AUFNR"] for r in aufk}
    objnr = {r["OBJNR"] for r in aufk}
    afpo = [r for r in DATA["AFPO"] if r["AUFNR"] in aufnr]
    matnr = {r["MATNR"] for r in afpo}
    jest = [r for r in DATA["JEST"] if r["OBJNR"] in objnr and r["INACT"] == ""]
    stats = {r["STAT"] for r in jest}
    return {
        "AUFK": aufk, "AFKO": [r for r in DATA["AFKO"] if r["AUFNR"] in aufnr], "AFPO": afpo,
        "MAKT": [r for r in DATA["MAKT"] if r["MATNR"] in matnr and r["SPRAS"] == "E"], "JEST": jest,
        "TJ02T": [r for r in DATA["TJ02T"] if r["ISTAT"] in stats and r["SPRAS"] == "E"],
        "T003P": [r for r in DATA["T003P"] if r["AUART"] in {a["AUART"] for a in aufk} and r["SPRAS"] == "E"],
    }


def staged(query, schema, table, cols):
    rows = query(f'SELECT {", ".join(c.lower() for c in cols)} FROM "{schema}"."stg_sap_coois_{table.lower()}"')
    return sorted(tuple(r) for r in rows)


def expect_rows(exp, table, cols):
    return sorted(tuple(r[c] for c in cols) for r in exp[table])


def check_all(query, schema, pipeline, exp):
    for t in pipeline["tables"]:
        assert staged(query, schema, t["sapTable"], t["selectedColumns"]) == \
            expect_rows(exp, t["sapTable"], t["selectedColumns"]), t["sapTable"]


def test_full_run_matches_sap_exactly(pg_params, schema, query, registry):
    p = coois(schema)
    res = run(spec(p), pg_params)
    assert res.status == "succeeded", res.error
    exp = expected()
    assert len(exp["AUFK"]) > 20 and len(exp["MAKT"]) > 10
    check_all(query, schema, p, exp)
    # '|' and quotes inside texts survive (fixed-width parsing, no delimiter)
    texts = {r[0] for r in query(f'SELECT ktext FROM "{schema}".stg_sap_coois_aufk')}
    assert any("|" in t for t in texts) and any("'" in t for t in texts)
    # every row tagged with this run; load_ts filled
    assert query(f'SELECT count(DISTINCT extraction_id), count(*) FILTER (WHERE load_ts IS NULL) '
                 f'FROM "{schema}".stg_sap_coois_afpo')[0] == (1, 0)
    assert res.tables["AUFK"].rows_loaded == len(exp["AUFK"])


def test_chunks_windows_and_key_batches_give_the_same_result(pg_params, schema, query, registry):
    p = coois(schema)
    tuning = Tuning(max_buffer_width=64, window_rows=7, key_batch=5, retry_delay_s=0)
    before = FakeSapConnection.calls
    res = run(spec(p), pg_params, tuning)
    assert res.status == "succeeded", res.error
    check_all(query, schema, p, expected())
    assert FakeSapConnection.calls - before > 100   # really split into many calls


def test_rerun_truncates_instead_of_duplicating(pg_params, schema, query, registry):
    p = coois(schema)
    assert run(spec(p), pg_params).status == "succeeded"
    assert run(spec(p), pg_params).status == "succeeded"
    check_all(query, schema, p, expected())


def test_fortnight_batches_without_procedure_accumulate_and_deduplicate(pg_params, schema, query, registry):
    p = coois(schema, split="fortnight")
    res = run(spec(p), pg_params)
    assert res.status == "succeeded", res.error
    check_all(query, schema, p, expected())                 # same as one-shot: MAKT/TJ02T de-duplicated
    assert res.tables["MAKT"].rows_extracted > res.tables["MAKT"].rows_loaded


def test_fortnight_batches_with_procedure_hand_each_batch_over(pg_params, schema, query, registry):
    query(f'CREATE SCHEMA "{schema}"')
    query(f'CREATE TABLE "{schema}".proc_log (n int, aufk int, at timestamptz default clock_timestamp())')
    query(f'''CREATE PROCEDURE "{schema}".prc_load_test() LANGUAGE plpgsql AS $$
              BEGIN INSERT INTO "{schema}".proc_log (n, aufk)
                    SELECT (SELECT count(*) FROM "{schema}".proc_log) + 1, count(*) FROM "{schema}".stg_sap_coois_aufk;
              END $$''')
    p = coois(schema, split="fortnight", proc="prc_load_test")
    res = run(spec(p), pg_params)
    assert res.status == "succeeded", res.error
    calls = query(f'SELECT n, aufk FROM "{schema}".proc_log ORDER BY n')
    first, second = expected("20261001", "20261015"), expected("20261016", "20261031")
    assert calls == [(1, len(first["AUFK"])), (2, len(second["AUFK"]))]
    check_all(query, schema, p, second)                     # staging holds the last batch, as before


def test_missing_procedure_fails_with_hint(pg_params, schema, query, registry):
    p = coois(schema, proc="prc_does_not_exist")
    res = run(spec(p), pg_params)
    assert res.status == "failed" and res.error.code == "PROCEDURE_FAILED"
    assert "prc_does_not_exist" in str(res.error) and res.error.hint
    assert all(t.status == "succeeded" for t in res.tables.values())   # staging loaded, procedure failed


def test_leading_blank_key_and_wide_table(pg_params, schema, query, registry):
    p = coois(schema)
    p["tables"] = [T("MAKT", ["MATNR", "SPRAS", "MAKTX"], 1, filters=[F("SPRAS", "EQ", ["E"])]),
                   T("ZWIDE", ["ID"] + [f"TEXT{i:02d}" for i in range(1, 16)], 2)]
    res = run(spec(p), pg_params)
    assert res.status == "succeeded", res.error
    mats = [r[0] for r in query(f'SELECT matnr FROM "{schema}".stg_sap_coois_makt')]
    assert "MAT0001" in mats and " MAT0001" in mats and len(mats) == 61
    wide = query(f'SELECT id, text15 FROM "{schema}".stg_sap_coois_zwide ORDER BY id')
    assert len(wide) == 120 and wide[0] == ("W00001", "row 1 text 15 " + "x" * 20)


@pytest.mark.parametrize("host", ["sap-nobbp", "sap-noin"])
def test_read_function_and_syntax_fallbacks(pg_params, schema, query, registry, host):
    p = coois(schema)
    res = run(spec(p, host=host), pg_params)
    assert res.status == "succeeded", res.error
    check_all(query, schema, p, expected())


def test_failure_names_the_table_and_keeps_previous_staging(pg_params, schema, query, registry):
    p = coois(schema)
    assert run(spec(p), pg_params).status == "succeeded"
    before = query(f'SELECT count(*) FROM "{schema}".stg_sap_coois_jest')[0][0]
    broken = copy.deepcopy(p)
    broken["tables"][4]["selectedColumns"].append("NOPE")
    res = run(spec(broken), pg_params)
    assert res.status == "failed" and "NOPE" in str(res.error)
    st = {t: r.status for t, r in res.tables.items()}
    assert st["AUFK"] == "succeeded" and st["JEST"] == "failed" and st["TJ02T"] == "skipped"
    assert query(f'SELECT count(*) FROM "{schema}".stg_sap_coois_jest')[0][0] == before


def test_subset_needs_parents(pg_params, schema, registry):
    s = spec(coois(schema))
    s["tables"] = ["AFKO"]
    res = run(s, pg_params)
    assert res.status == "failed" and "parent" in (res.error.hint or "").lower() + str(res.error).lower()
    s["tables"] = ["AUFK", "AFKO"]
    assert run(s, pg_params).status == "succeeded"


def test_incremental_tables_are_refused(pg_params, schema, registry):
    p = coois(schema)
    p["tables"][1]["loadType"] = "incremental"
    res = run(spec(p), pg_params)
    assert res.status == "failed" and res.error.code == "NOT_SUPPORTED"


def test_dry_run_and_events(capsys):
    s = spec(coois("sap_stg_hana"))
    res = Engine(s, Tuning(retry_delay_s=0), Events(True), FakeSapConnection, DryRunLoader(s["runUuid"]),
                 metadata=FakeRegistryMetadata()).run()
    assert res.status == "succeeded"
    events = [json.loads(l[len("@@EVENT "):]) for l in capsys.readouterr().out.splitlines() if l.startswith("@@EVENT ")]
    types = [e["type"] for e in events]
    assert types[0] == "run_start" and types[-1] == "run_done" and types.count("table_done") == 7
    done = [e for e in events if e["type"] == "table_done"]
    assert done[0]["table"] == "AUFK" and done[0]["rowsLoaded"] == len(expected()["AUFK"])
    assert events[-1]["status"] == "succeeded" and events[-1]["error"] is None


def test_cli_with_store_fake_sap_dry_run(tmp_path, capsys):
    p = coois("sap_stg_hana")
    store = {"pipelines": [p],
             "sapConnections": [{"id": "sap_1", "systemType": "HANA", "params": {"ashost": "demo"}, "user": "U"}],
             "pgConnections": [{"id": "pg_1", "host": "localhost", "database": "x", "user": "u"}]}
    path = tmp_path / "portal_store.json"
    path.write_text(json.dumps(store))
    rc = main(["--pipeline", "pl_test", "--store", str(path), "--fake-sap", "--dry-run", "--events",
               "--date-from", "2026-10-01", "--date-to", "2026-10-15"])
    assert rc == 0
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1][len("@@EVENT "):])
    assert last["type"] == "run_done" and last["rowsLoaded"] > 0


def test_helpers():
    rows = format_options("WERKS IN ( '1101' , '1102' ) AND KTEXT = 'a long text with spaces that must stay together "
                          "inside one literal' AND X = 'it''s'")
    assert all(len(r["TEXT"]) <= 72 or r["TEXT"].startswith("'") for r in rows)
    assert any("'a long text with spaces that must stay together inside one literal'" in r["TEXT"] for r in rows)
    ps = periods_for({"dateFrom": "2026-10-03", "dateTo": "2026-12-20", "periodSplit": "fortnight"})
    assert [(p.date_from, p.date_to) for p in ps] == [
        ("2026-10-03", "2026-10-15"), ("2026-10-16", "2026-10-31"), ("2026-11-01", "2026-11-15"),
        ("2026-11-16", "2026-11-30"), ("2026-12-01", "2026-12-15"), ("2026-12-16", "2026-12-20")]
    assert len(periods_for({"dateFrom": "2026-01-01", "dateTo": "2026-12-31", "periodSplit": "month"})) == 12
    cols = [Column("MANDT", 1, True, "CLNT", 3, 0), Column("ID", 2, True, "CHAR", 10, 0)] + \
           [Column(f"T{i}", i + 3, False, "CHAR", 40, 0) for i in range(20)]
    chunks = plan_chunks(cols, 200)
    assert len(chunks) > 1 and all(c[:2] == ["MANDT", "ID"] for c in chunks)


def test_connection_drop_with_failed_reconnect_recovers():
    """Run ex_ecacf3396c93 (2026-12-03): the SAP connection dropped mid-MARC, the first reconnect failed, and the
    next call was made on a closed connection (AttributeError: 'NoneType' object has no attribute 'call').
    Now: a failed reconnect counts as a retry and the next call opens a new session."""
    from extractor.extractor import SapCommunicationError, SapConnection, TableReader

    state = {"opens": 0, "drop": 1}

    class Flaky(FakeSapConnection):
        def call(self, function, **p):
            if state["drop"]:
                state["drop"] -= 1
                raise SapCommunicationError("SAP connection lost: RFC_COMMUNICATION_FAILURE")
            return super().call(function, **p)

    def connect(params):
        state["opens"] += 1
        if state["opens"] == 2:          # the reconnect right after the drop: SAP/VPN still away
            raise SapCommunicationError("SAP not reachable: timeout")
        return Flaky(params)

    sap = SapConnection({}, connect, retries=3, retry_delay_s=0)
    reader = TableReader(sap, Tuning(retry_delay_s=0))
    rows = reader.read("AUFK", ["AUFNR"])
    assert rows and state["opens"] == 3      # initial, failed reconnect, successful lazy reconnect


def test_call_on_closed_connection_reconnects_instead_of_attribute_error():
    from extractor.extractor import SapConnection
    sap = SapConnection({}, FakeSapConnection)
    sap.close()
    assert sap.call("RFC_READ_TABLE", QUERY_TABLE="AUFK", FIELDS=[{"FIELDNAME": "AUFNR"}], OPTIONS=[],
                    ROWCOUNT=0, ROWSKIPS=0)["DATA"]


def test_rfc_timeout_is_passed_to_pyrfc_and_cancel_is_a_connection_error():
    import types
    from extractor.extractor import SapCommunicationError, SapConnection

    seen = {}

    class Conn:
        def __init__(self, config=None, **params):
            seen["config"] = config

        def call(self, *a, **k):
            e = Exception("RFC_CANCELED: call cancelled by client timeout")
            e.key = "RFC_CANCELED"
            raise e

        def close(self):
            pass

    class CommErr(Exception):
        pass
    mod = types.SimpleNamespace(Connection=Conn, CommunicationError=CommErr, LogonError=type("L", (Exception,), {}),
                                ABAPApplicationError=type("A", (Exception,), {}), ABAPRuntimeError=type("R", (Exception,), {}))
    sap = SapConnection.__new__(SapConnection)
    sap._params, sap._connect_fn, sap._retries, sap._delay = {}, None, 1, 0
    sap._timeout, sap._timeout_supported, sap._exc, sap.conn = 600, True, {}, None
    sap._pyrfc = lambda: mod
    sap._connect()
    assert seen["config"] == {"timeout": 600}
    with pytest.raises(SapCommunicationError):
        sap.call("RFC_READ_TABLE")
    assert sap.conn is None                   # the next call reconnects


def masters(schema, split="fortnight"):
    """A master-data pipeline: no filter uses the date window."""
    p = coois(schema, split=split)
    p.update(name="Masters test", module="Masters", tcode="")
    p["tables"] = [T("TJ02T", ["ISTAT", "SPRAS", "TXT04", "TXT30"], 1, filters=[F("SPRAS", "EQ", param="language")]),
                   T("T003P", ["SPRAS", "AUART"], 2, filters=[F("SPRAS", "EQ", param="language")])]
    p["target"]["prefix"] = "coois"
    return p


def test_without_date_filters_a_split_window_reads_each_table_once(pg_params, schema, query, registry, capsys):
    p = masters(schema, split="fortnight")                  # 2026-10-01 → 31: two 15-day periods
    res = run(spec(p), pg_params, events=True)
    assert res.status == "succeeded", res.error
    want = [r for r in DATA["TJ02T"] if r["SPRAS"] == "E"]
    assert res.tables["TJ02T"].rows_extracted == res.tables["TJ02T"].rows_loaded == len(want)   # read once, not twice
    starts = [json.loads(l[len("@@EVENT "):]) for l in capsys.readouterr().out.splitlines() if l.startswith("@@EVENT ")]
    run_start = next(e for e in starts if e["type"] == "run_start")
    assert len(run_start["batches"]) == 1 and run_start["batches"][0] == {"batch": 1, "dateFrom": "2026-10-01", "dateTo": "2026-10-31"}
    # the window is not checked at all when no filter uses it (a master pipeline with stale, reversed dates runs)
    p["selection"].update(dateFrom="2026-12-01", dateTo="2026-11-01")
    assert run(spec(p), pg_params).status == "succeeded"
    # with a date filter the split still applies (unchanged behaviour, see the fortnight tests above)
    assert uses_date_window(coois(schema)["tables"]) and not uses_date_window(p["tables"])


def test_entire_table_reads_every_registry_field_at_run_time(pg_params, schema, query, registry):
    p = masters(schema, split="none")
    t003p = p["tables"][1]
    t003p["allColumns"] = True                              # saved when only SPRAS, AUART were known/selected
    res = run(spec(p), pg_params)
    assert res.status == "succeeded", res.error
    cols = [r[0] for r in query(f"""SELECT column_name FROM information_schema.columns
                                    WHERE table_schema = '{schema}' AND table_name = 'stg_sap_coois_t003p'
                                    ORDER BY ordinal_position""")]
    fields = {f.lower() for f, *_ in SCHEMA["T003P"]}
    assert fields <= set(cols), (fields, cols)              # every field (TXT too), not just SPRAS/AUART
    want = sorted(tuple(r[f.upper()] for f in ("AUART", "TXT")) for r in DATA["T003P"] if r["SPRAS"] == "E")
    assert sorted(query(f'SELECT auart, txt FROM "{schema}".stg_sap_coois_t003p')) == want
    # a pipeline with "Entire table" and no saved columns is valid
    t003p["selectedColumns"] = []
    assert run(spec(p), pg_params).status == "succeeded"


def test_key_scan_splits_into_key_ranges_when_sap_runs_out_of_memory():
    """JEST-like table: the whole key set in one call dumps with TSV_TNEW_PAGE_ALLOC_FAILED; the scan is split
    by key ranges until each part fits, and every key is still read exactly once."""
    import re as _re
    from extractor.extractor import SapMemoryExceeded, TableExtractor, Tuning

    rows = [{"MANDT": "500", "OBJNR": f"OR{n:012d}", "STAT": st} for n in range(1, 400) for st in ("I0001", "I0002")]
    rows += [{"MANDT": "500", "OBJNR": f"IE{n:08d}", "STAT": "I0076"} for n in range(1, 60)]
    rows += [{"MANDT": "500", "OBJNR": " QM1", "STAT": "I0001"}]          # leading blank: below every split char
    limit = 150

    class Reader:
        calls = 0
        reconnects = 0

        def read(self, table, fields, where="", raw_fields=()):
            Reader.calls += 1
            lo = _re.search(r"OBJNR >= '([^']*)'", where)
            hi = _re.search(r"OBJNR < '([^']*)'", where)
            hit = [r for r in rows if (not lo or r["OBJNR"] >= lo.group(1)) and (not hi or r["OBJNR"] < hi.group(1))]
            if len(hit) > limit:
                raise SapMemoryExceeded("TSV_TNEW_PAGE_ALLOC_FAILED: 3", "TSV_TNEW_PAGE_ALLOC_FAILED")
            return [{f: r[f] for f in fields} for r in hit]

        def reconnect(self):
            Reader.reconnects += 1

    ex = TableExtractor(Reader(), Tuning())
    got = ex._scan_keys("JEST", ["MANDT", "OBJNR", "STAT"], "", "OBJNR")
    assert sorted((r["OBJNR"], r["STAT"]) for r in got) == sorted((r["OBJNR"], r["STAT"]) for r in rows)
    assert Reader.reconnects > 0

    # a table that cannot be split small enough fails with the filter / key-chain hint
    rows[:] = [{"MANDT": "500", "OBJNR": "OR1", "STAT": f"I{n:04d}"} for n in range(400)]
    with pytest.raises(SapMemoryExceeded) as e:
        ex._scan_keys("JEST", ["MANDT", "OBJNR", "STAT"], "", "OBJNR")
    assert "chain it to a parent table" in (e.value.hint or "")
