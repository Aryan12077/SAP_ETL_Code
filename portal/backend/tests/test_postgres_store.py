"""The portal's own database: records come back exactly as saved, and the rules the database enforces.
Needs TEST_PG_DSN (a server where test databases may be created)."""
import copy
import importlib.util
import json
import os
import random
import threading
import time
from pathlib import Path

import pytest

from portal_api.errors import ApiError
from portal_api.repository import DELETE, JsonRepository

pytestmark = pytest.mark.skipif(not os.getenv("TEST_PG_DSN"), reason="TEST_PG_DSN is not set")
TS = "2026-12-22T06:00:00Z"
SETUP = Path(__file__).resolve().parents[1] / "db" / "portal_database" / "setup_database.py"


@pytest.fixture
def repo(portal_db):
    from portal_api.repository.postgres_store import PostgresRepository
    r = PostgresRepository(portal_db)
    yield r
    r.close()


@pytest.fixture
def sql(portal_db):
    conn = portal_db()
    conn.autocommit = True

    def run(q, *args):
        with conn.cursor() as cur:
            cur.execute(q, args or None)
            return cur.fetchall() if cur.description else cur.rowcount
    yield run
    conn.close()


def client(i="cl_1", **kw):
    return {"id": i, "name": f"Client {i}", "code": i.upper(), "description": "", "active": True, "createdAt": TS, **kw}


def pipeline(i="pl_1", **kw):
    return {"id": i, "clientId": "cl_1", "name": f"Pipeline {i}", "module": "SD", "tcode": "F.01", "description": "",
            "report": "", "templateId": None, "status": "draft", "version": 1, "createdAt": TS, "updatedAt": TS,
            "source": {"connectionId": "", "systemType": "ECC"},
            "target": {"connectionId": "", "schema": "s", "tableNamePattern": "x", "prefix": "p", "loadProcedure": ""},
            "selection": {"unitType": "none", "units": [], "dateFrom": "", "dateTo": "", "language": "E", "periodSplit": "none"},
            "schedule": {"frequency": "manual", "time": "02:00"},
            "tables": [{"sapTable": "VBAK", "selectedColumns": ["VBELN", "ERDAT"], "allColumns": False, "dependsOn": None,
                        "extractionOrder": 1, "filters": [{"field": "VBTYP", "values": ["C"]}], "full": {"mode": "truncate"}},
                       {"sapTable": "VBAP", "selectedColumns": [], "allColumns": True, "extractionOrder": 2,
                        "dependsOn": {"parentTable": "VBAK", "parentField": "VBELN", "childField": "VBELN"}}], **kw}


def run(i="ex_1", **kw):
    return {"id": i, "pipelineId": "pl_1", "status": "succeeded", "trigger": "manual", "startedAt": TS, "tables": [], **kw}


def log(i, **kw):
    return {"id": i, "ts": TS, "level": "INFO", "executionId": "ex_1", "message": i, **kw}


def reread(repo, coll, rid):
    repo.forget()
    return repo.get(coll, rid)


# ------------------------------------------------------------------ records
def test_odd_values_come_back_as_saved(repo):
    repo.insert("clients", client())
    p = pipeline(newField={"a": [1, 1.0, True, None]}, updatedAt="2026-12-22T06:00:00.123456+05:30", version=3)
    p["schedule"] = None                                    # an object that is not there
    p["target"].update({"a/b~c": 1, "prefix": 7})           # an unknown key, and a value of another type
    p["tables"][0].update(extractionOrder="1", dependsOn={}, note="ä ₹ 你")
    p["tables"][1]["selectedColumns"] = ["A", 5]
    want = copy.deepcopy(p)
    repo.insert("pipelines", p)
    assert repo.get("pipelines", "pl_1") == want and reread(repo, "pipelines", "pl_1") == want
    assert json.dumps(reread(repo, "pipelines", "pl_1"), sort_keys=True) == json.dumps(want, sort_keys=True)


def test_random_changes_behave_like_the_json_store(repo, tmp_path):
    """The same 400 random operations on both stores give the same records in the same order."""
    rnd, js = random.Random(7), JsonRepository(tmp_path / "s.json")
    both = (js, repo)
    for r in both:
        r.insert("clients", client())
    values = [None, "", "x", 0, 5, 1.5, True, False, [], ["a"], {}, {"mode": "full"}, TS, "not a date", 2 ** 70]
    keys = ["description", "module", "templateId", "load", "loadState", "report", "schedule", "zzz", "createdAt"]
    ids = []
    for n in range(400):
        op = rnd.random()
        if op < .25 or not ids:
            ids.append(f"pl_{n}")
            for r in both:
                r.insert("pipelines", pipeline(ids[-1]))
        elif op < .35:
            i = ids.pop(rnd.randrange(len(ids)))
            assert [r.delete("pipelines", i) for r in both] == [True, True]
        else:
            i, change = rnd.choice(ids), {rnd.choice(keys): copy.deepcopy(rnd.choice(values)) for _ in range(2)}
            if rnd.random() < .3:
                change[rnd.choice(keys)] = DELETE
            if rnd.random() < .4:
                t = pipeline()["tables"]
                t[0][rnd.choice(["filters", "loadType", "allColumns", "dependsOn", "full"])] = copy.deepcopy(rnd.choice(values))
                change["tables"] = rnd.choice([t, t[:1], []])
            a, b = (r.update("pipelines", i, change) for r in both)
            assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
        if n % 40 == 0:
            repo.forget()
        assert json.dumps(js.list("pipelines"), sort_keys=True) == json.dumps(repo.list("pipelines"), sort_keys=True)


def test_update_and_delete_unknown_record(repo):
    with pytest.raises(KeyError):
        repo.update("clients", "nope", {"name": "x"})
    assert repo.delete("clients", "nope") is False and repo.get("clients", "nope") is None
    with pytest.raises(KeyError):
        repo.list("nope")


def test_returned_records_are_copies(repo):
    repo.insert("clients", client())
    repo.get("clients", "cl_1")["name"] = "changed"
    repo.list("clients")[0]["name"] = "changed"
    assert repo.get("clients", "cl_1")["name"] == "Client cl_1"


def test_nul_characters_do_not_stop_the_log(repo):
    repo.insert("executions", run())
    repo.insert_many("logs", [log("lg_1", message="a\x00b\ud800")])
    assert reread(repo, "logs", "lg_1")["message"] == "ab?"


def test_meta(repo):
    repo.set_meta("scheduleState", {"b": 1, "a": [None]})
    repo.set_meta("nothing", None)
    repo.forget()
    assert repo.get_meta("scheduleState") == {"b": 1, "a": [None]}
    assert repo.get_meta("nothing", "default") is None and repo.get_meta("other", "default") == "default"


# ------------------------------------------------------------------ changes made in SQL
def test_changes_made_in_sql_are_seen(repo, sql):
    repo.insert("clients", client())
    repo.insert("pipelines", pipeline())
    repo.insert("executions", run())
    repo.insert_many("logs", [log("lg_1")])
    assert repo.get("pipelines", "pl_1")["source"]["connectionId"] == "" and len(repo.list("logs")) == 1
    sql("INSERT INTO portal.sap_connection (connection_id, client_id, connection_name) VALUES ('sap_1', 'cl_1', 'E')")
    sql("UPDATE portal.pipeline SET source_connection_id = 'sap_1', description = 'by SQL'")
    sql("UPDATE portal.pipeline_table_column SET column_name = 'AUART' WHERE column_name = 'ERDAT'")
    sql("INSERT INTO portal.run_log (log_id, run_id, message) VALUES ('lg_2', 'ex_1', 'by SQL')")
    p = repo.get("pipelines", "pl_1")
    assert p["source"]["connectionId"] == "sap_1" and p["description"] == "by SQL"
    assert p["tables"][0]["selectedColumns"] == ["VBELN", "AUART"]
    assert [l["message"] for l in repo.list("logs")] == ["lg_1", "by SQL"]


# ------------------------------------------------------------------ rules
def test_all_or_nothing(repo):
    repo.insert("clients", client())
    repo.insert("pipelines", pipeline())
    repo.insert("pipelineVersions", {"id": "pl_1@1", "pipelineId": "pl_1", "version": 1, "snapshot": {"b": 1, "a": 2}})
    with pytest.raises(RuntimeError):
        with repo.transaction():
            repo.delete("pipelines", "pl_1")
            assert repo.list("pipelineVersions") == []       # goes with the pipeline
            repo.insert("clients", client("cl_2"))
            raise RuntimeError
    assert len(repo.list("pipelines")) == len(repo.list("pipelineVersions")) == len(repo.list("clients")) == 1
    repo.insert("clients", client("cl_3"))
    assert [c["id"] for c in repo.list("clients")] == ["cl_1", "cl_3"] and len(repo.list("pipelineVersions")) == 1


@pytest.mark.parametrize("what", ["name", "client", "running", "client_used"])
def test_conflicts_are_409(repo, what):
    repo.insert("clients", client())
    repo.insert("pipelines", pipeline())
    repo.insert("executions", run(status="running"))
    with pytest.raises(ApiError) as e:
        if what == "name":
            repo.insert("pipelines", pipeline("pl_2", name=" pipeline PL_1 "))
        elif what == "client":
            repo.insert("pipelines", pipeline("pl_2", clientId="cl_9"))
        elif what == "running":
            repo.insert("executions", run("ex_2", status="queued"))
        else:
            repo.delete("clients", "cl_1")
    assert e.value.status == 409
    assert len(repo.list("clients")) == len(repo.list("pipelines")) == len(repo.list("executions")) == 1


def test_run_history_survives_and_history_is_read_only(repo, sql):
    import psycopg2
    repo.insert("clients", client())
    repo.insert("pipelines", pipeline())
    repo.insert("pipelineVersions", {"id": "pl_1@1", "pipelineId": "pl_1", "version": 1, "snapshot": {}})
    repo.insert("executions", run())
    repo.insert("activity", {"id": "ac_1", "ts": TS, "action": "x"})
    for q in ("UPDATE portal.activity_log SET action = 'y'", "DELETE FROM portal.activity_log",
              "UPDATE portal.pipeline_version SET version = 2"):
        with pytest.raises(psycopg2.Error):
            sql(q)
    repo.delete("pipelines", "pl_1")
    assert repo.get("executions", "ex_1") and not repo.list("pipelineVersions")


def test_no_password_columns(repo):
    for bad in ({"params": {"ashost": "h", "passwd": "secret"}}, {"secretRef": "secret"}):
        repo_client = repo.get("clients", "cl_1") or repo.insert("clients", client())
        with pytest.raises(Exception):
            repo.insert("sapConnections", {"id": "sap_1", "clientId": repo_client["id"], "name": "x", **bad})
    assert repo.list("sapConnections") == []


# ------------------------------------------------------------------ connection
def test_lost_connection_is_opened_again(repo, sql):
    repo.insert("clients", client())
    kill = "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
    sql(kill)
    assert len(repo.list("clients")) == 1
    sql(kill)
    repo.insert("clients", client("cl_2"))
    assert len(reread(repo, "clients", "cl_2")) and len(repo.list("clients")) == 2


def test_database_down_is_a_503(repo):
    import psycopg2

    def down():
        raise psycopg2.OperationalError("connection refused")
    up, repo._connect = repo._connect, down
    repo._conn.close()
    with pytest.raises(ApiError) as e:
        repo.list("clients")
    assert e.value.status == 503 and "refused" not in e.value.message
    repo._connect = up
    assert repo.list("clients") == []


def test_only_one_api_per_database(repo, portal_db):
    from portal_api.repository.postgres_store import PostgresRepository
    with pytest.raises(ApiError) as e:
        PostgresRepository(portal_db)
    assert e.value.code == "DATABASE_IN_USE"
    PostgresRepository(portal_db, exclusive=False).close()
    repo.close()
    PostgresRepository(portal_db).close()


def test_threads(repo):
    """Run followers, the scheduler and requests share the store."""
    repo.insert("executions", run())
    errors = []

    def work(n):
        try:
            for i in range(25):
                repo.insert_many("logs", [log(f"lg_{n}_{i}_{k}") for k in range(3)])
                repo.update("executions", "ex_1", {f"t{n}": i})
                repo.list("logs", lambda l: l["message"].startswith(f"lg_{n}_"))
        except Exception as exc:
            errors.append(exc)
    ts = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    before = repo.list("logs")
    repo.forget()
    assert len(before) == 450 and before == repo.list("logs")
    assert all(repo.get("executions", "ex_1")[f"t{n}"] == 24 for n in range(6))


def test_speed_with_a_large_history(repo):
    repo.insert("executions", run())
    repo.insert_many("logs", [log(f"lg_{i}") for i in range(50000)])
    repo.list("logs", lambda l: False)
    t = time.perf_counter()
    for i in range(20):
        repo.insert_many("logs", [log(f"new_{i}")])
        assert repo.list("logs", lambda l: l["id"] == f"new_{i}")
    assert time.perf_counter() - t < 3


# ------------------------------------------------------------------ setup script
@pytest.fixture
def setup(portal_db, monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("setup_database", SETUP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn = portal_db()
    p = conn.get_dsn_parameters()
    conn.close()
    monkeypatch.setenv("PICFARE_ROOT", str(tmp_path))       # no .env there
    for k, v in (("HOST", p["host"]), ("PORT", p["port"]), ("NAME", p["dbname"]), ("USER", p["user"]), ("PASSWORD", "x")):
        monkeypatch.setenv(f"PORTAL_DB_{k}", os.getenv("TEST_PG_PASSWORD", v) if k == "PASSWORD" else v)
    return mod


def store_file(tmp_path, **more):
    r = JsonRepository(tmp_path / "store.json")
    r.insert("clients", client())
    r.insert("pipelines", pipeline())
    r.insert("executions", run())
    r.insert("logs", log("lg_1", table="VBAK"))
    r.set_meta("seededFromEnv", TS)
    for c, rec in more.items():
        r.insert(c, rec)
    return tmp_path / "store.json"


def test_import_verify_export(setup, tmp_path, sql, capsys):
    f = store_file(tmp_path)
    before = f.read_bytes()
    assert setup.main(["--import", "--dry-run", "--store", str(f)]) == 0
    assert sql("SELECT count(*) FROM portal.client") == [(0,)]
    assert setup.main(["--import", "--store", str(f)]) == 0
    assert setup.main(["--verify", "--store", str(f)]) == 0
    assert setup.main(["--import", "--store", str(f)]) == 1 and "already holds" in capsys.readouterr().err
    out = tmp_path / "copy.json"
    assert setup.main(["--export", str(out)]) == 0 and setup.main(["--export", str(out)]) == 1
    assert json.loads(out.read_text(encoding="utf-8")) == json.loads(before.decode("utf-8")) and f.read_bytes() == before
    sql("UPDATE portal.client SET client_name = 'Other'")
    assert setup.main(["--verify", "--store", str(f)]) == 1


def test_import_of_a_broken_store_saves_nothing(setup, tmp_path, sql, capsys):
    f = store_file(tmp_path, pipelineVersions={"id": "pl_9@1", "pipelineId": "pl_9", "version": 1, "snapshot": {}})
    assert setup.main(["--import", "--store", str(f)]) == 1
    assert sql("SELECT count(*) FROM portal.client") == [(0,)] and "STOPPED" in capsys.readouterr().err


def test_api_refuses_an_empty_database_while_a_json_store_exists(setup, tmp_path):
    from portal_api.repository.postgres_store import open_store
    f = store_file(tmp_path)
    with pytest.raises(ApiError) as e:
        open_store(tmp_path, f)
    assert e.value.code == "DATABASE_EMPTY"
    assert setup.main(["--start-empty"]) == 0
    open_store(tmp_path, f).close()


# ------------------------------------------------------------------ runs
def test_run_survives_a_database_outage(repo, tmp_path, env, monkeypatch):
    """The database goes away while the extractor runs: the run is followed to its end and written afterwards."""
    import sys
    import psycopg2
    from portal_api.services import runner as rn
    monkeypatch.setattr(rn, "SETTLE_STEP_S", 0.2)
    e = run(status="queued", pipelineName="P", progress=0, finishedAt=None, rowsLoaded=None, durationMs=None, transforms=[],
            tables=[{"sapTable": "T000", "targetTable": "t", "status": "pending", "rowsExtracted": None,
                     "rowsLoaded": None, "durationMs": None}])
    repo.insert("executions", e)
    script = ("import json,time\n"
              "def ev(**k): print('@@EVENT '+json.dumps(k), flush=True)\n"
              "ev(type='table_start', table='T000')\n"
              "for i in range(4000): print('line %d ' % i + 'x' * 100, flush=True)\n"
              "ev(type='table_done', table='T000', rowsExtracted=5, rowsLoaded=5, durationMs=1)\n"
              "ev(type='run_done', status='succeeded', rowsLoaded=5, durationMs=1)\n")
    proc = __import__("subprocess").Popen([sys.executable, "-c", script], stdout=-1, stderr=-2, text=True)
    runner = rn.Runner(repo, tmp_path, tmp_path / "runs", "test", fake=True)
    r = rn._Run(copy.deepcopy(e), proc)
    up = repo._connect

    def down():
        raise psycopg2.OperationalError("down")
    repo._connect = down
    repo._conn.close()
    t = threading.Thread(target=runner._follow, args=(r,))
    t.start()
    proc.wait(timeout=30)                    # not blocked by an unread pipe
    time.sleep(0.5)
    assert t.is_alive()
    repo._connect = up
    t.join(timeout=30)
    got = reread(repo, "executions", "ex_1")
    assert not t.is_alive() and got["status"] == "succeeded" and got["tables"][0]["rowsLoaded"] == 5
    assert len(repo.list("logs")) == rn.MAX_LOGS_PER_RUN


# ------------------------------------------------------------------ columns for everything the screens save
def _filled(t):
    """A value for every field of a request model (portal_api/models.py)."""
    import typing
    from pydantic import BaseModel
    if hasattr(t, "__metadata__"):
        return _filled(typing.get_args(t)[0])
    args = typing.get_args(t)
    if typing.get_origin(t) is typing.Union:
        return _filled(next(a for a in args if a is not type(None)))
    if typing.get_origin(t) is typing.Literal:
        return args[-1]
    if typing.get_origin(t) is list:
        return [_filled(args[0])]
    if typing.get_origin(t) is dict:
        return {"k": "v"}
    if isinstance(t, type) and issubclass(t, BaseModel):
        return {f.alias or n: _filled(f.annotation) for n, f in t.model_fields.items()}
    return {int: 7, bool: True}.get(t, "val")


@pytest.mark.parametrize("coll, model, not_saved", [
    ("clients", "ClientInput", []), ("sapConnections", "SapConnectionInput", ["password"]),
    ("pgConnections", "PgConnectionInput", ["password"]), ("pipelines", "PipelineInput", []),
    ("sqlTemplates", "TemplateInput", ["rebase"]), ("transformations", "StepInput", ["edited"]),
    ("users", "UserCreate", ["password"])])
def test_every_input_field_has_a_column(coll, model, not_saved):
    from portal_api import models
    from portal_api.repository.postgres_store import MODELS
    rec = {k: v for k, v in _filled(getattr(models, model)).items() if k not in not_saved}
    vals, kids = MODELS[coll].encode(rec)
    assert not (vals[-1] or {}).get("set"), "no column for these: add one to the schema and to MODELS"
    for entries in kids:
        assert all(not (v[-1] or {}).get("set") for v, _ in entries)


def test_schema_file_upgrades_version_1(repo, sql):
    repo.insert("clients", client())
    repo.insert("sapConnections", {"id": "sap_1", "clientId": "cl_1", "name": "UPS", "stagingSchema": "sap_stg_ups", "zz": 1})
    want = repo.get("sapConnections", "sap_1")
    sql("""UPDATE portal.sap_connection SET extra_fields = jsonb_set(extra_fields, '{set,/stagingSchema}', '"sap_stg_ups"');
           ALTER TABLE portal.sap_connection DROP COLUMN staging_schema; UPDATE portal.schema_info SET version = 1""")
    for _ in range(2):
        sql((SETUP.parent / "01_portal_schema.sql").read_text(encoding="utf-8"))
        assert reread(repo, "sapConnections", "sap_1") == want
    assert sql("SELECT staging_schema FROM portal.sap_connection") == [("sap_stg_ups",)]
