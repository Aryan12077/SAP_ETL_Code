"""Set up the portal's own PostgreSQL database, and move the records of the JSON store into it.

    cd portal\\backend
    ..\\..\\venv\\Scripts\\python.exe db\\portal_database\\setup_database.py            create the database and its tables
    ..\\..\\venv\\Scripts\\python.exe db\\portal_database\\setup_database.py --import   the same, then copy data\\portal_store.json
    ..\\..\\venv\\Scripts\\python.exe db\\portal_database\\setup_database.py --verify   compare the database with the JSON store
    ..\\..\\venv\\Scripts\\python.exe db\\portal_database\\setup_database.py --export my_copy.json   database -> JSON store file
    ..\\..\\venv\\Scripts\\python.exe db\\portal_database\\setup_database.py --start-empty   new portal, ignore the JSON store

Add --dry-run to --import to try it without saving anything. Stop the portal API before importing.

Connection: PORTAL_DB_HOST / PORT / NAME / USER / PASSWORD from the environment or the PICFARE .env; host, port, user
and password fall back to PG_*. The database is called sap_integration_portal unless PORTAL_DB_NAME says otherwise.

The JSON store is only read. The import goes into empty tables only, in one transaction, and is kept only if every
record reads back exactly as it was.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))          # portal/backend

from portal_api.errors import ApiError  # noqa: E402
from portal_api.gateways.legacy import psycopg2 as load_driver  # noqa: E402
from portal_api.repository import COLLECTIONS  # noqa: E402
from portal_api.repository.postgres_store import (  # noqa: E402
    PostgresRepository, _clean, _same, connection_settings)
from portal_api.settings import load_settings  # noqa: E402

#: a record comes after the ones it points to
ORDER = ("clients", "sapConnections", "pgConnections", "users", "sessions", "sqlTemplates", "pipelines",
         "pipelineVersions", "transformations", "executions", "logs", "activity")
assert sorted(ORDER) == sorted(COLLECTIONS)


class Stop(Exception):
    """Ends the run with a message; an open transaction is undone."""


class DryRunDone(Exception):
    pass


def create_database(pg, settings: Dict[str, Any]) -> None:
    try:
        pg.connect(**settings).close()
        print(f"Database {settings['dbname']} on {settings['host']}:{settings['port']} exists.")
        return
    except pg.OperationalError as exc:
        first = exc
    try:
        conn = pg.connect(**{**settings, "dbname": "postgres"})
    except pg.OperationalError:
        raise Stop(f"Cannot connect to PostgreSQL: {str(first).strip()}")
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (settings["dbname"],))
            if cur.fetchone():
                raise Stop(f"Cannot open database {settings['dbname']}: {str(first).strip()}")
            from psycopg2 import sql
            cur.execute(sql.SQL("CREATE DATABASE {} ENCODING 'UTF8' TEMPLATE template0").format(
                sql.Identifier(settings["dbname"])))
        print(f"Database {settings['dbname']} created on {settings['host']}:{settings['port']}.")
    finally:
        conn.close()


def create_tables(pg, settings: Dict[str, Any]) -> None:
    conn = pg.connect(**settings)
    try:
        conn.autocommit = True            # the file has its own BEGIN / COMMIT
        with conn.cursor() as cur:
            cur.execute((HERE / "01_portal_schema.sql").read_text(encoding="utf-8"))
        print("Tables in schema portal are ready.")
    finally:
        conn.close()


def read_store(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise Stop(f"There is no JSON store at {path}.")
    data = json.loads(path.read_text(encoding="utf-8"))
    unknown = sorted(set(data) - set(COLLECTIONS) - {"storeVersion", "meta"})
    if unknown:
        raise Stop(f"{path.name} holds records this script does not know: {', '.join(unknown)}. Nothing was imported.")
    for c in COLLECTIONS:
        ids = [r["id"] for r in data.get(c) or []]
        twice = sorted({i for i in ids if ids.count(i) > 1}) if len(set(ids)) != len(ids) else []
        if twice:
            raise Stop(f"{path.name}: {c} has the same id more than once ({', '.join(twice[:5])}).")
    return data


def differences(repo: PostgresRepository, data: Dict[str, Any]) -> List[str]:
    out = []
    for c in ORDER:
        want, have = _clean(data.get(c) or []), repo.list(c)
        if [r["id"] for r in want] != [r["id"] for r in have]:
            out.append(f"{c}: {len(want)} records in the JSON store, {len(have)} in the database, or in another order")
            continue
        out += [f"{c}: {w['id']} is different" for w, h in zip(want, have) if not _same(w, h)]
    if not _same(_clean(data.get("meta") or {}), repo.all_meta()):
        out.append("meta: the settings are different")
    return out


def import_store(repo: PostgresRepository, path: Path, dry_run: bool) -> None:
    data = read_store(path)
    try:
        with repo.transaction():
            filled = [c for c in ORDER if repo.list(c)] + (["meta"] if repo.all_meta() else [])
            if filled:
                raise Stop(f"The database already holds records ({', '.join(filled)}). Nothing was imported.")
            for c in ORDER:
                repo.insert_many(c, data.get(c) or [])
                print(f"  {c:<18}{len(data.get(c) or []):>7}")
            for k, v in (data.get("meta") or {}).items():
                repo.set_meta(k, v)
            print(f"  {'settings':<18}{len(data.get('meta') or {}):>7}")
            repo.forget()                     # compare with what the tables hold, not with what is in memory
            diff = differences(repo, data)
            if diff:
                raise Stop("Not imported, these records did not read back the same:\n  " + "\n  ".join(diff[:20]))
            if dry_run:
                raise DryRunDone
    except DryRunDone:
        print("Dry run: every record fits and reads back exactly the same. Nothing was saved.")
    else:
        print("Imported. Every record reads back exactly the same. The JSON store was not changed.\n"
              "Next: set PORTAL_STORE=postgres in the PICFARE .env and start the portal API.")


def export_store(repo: PostgresRepository, target: Path) -> None:
    if target.exists():
        raise Stop(f"{target} exists already. Give a new file name.")
    with repo.transaction():
        data = {"storeVersion": 1, "meta": repo.all_meta(), **{c: repo.list(c) for c in COLLECTIONS}}
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Written to {target} (it holds password hashes and sessions like the JSON store: keep it private).")


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Set up the SAP Integration Portal's own database.")
    what = ap.add_mutually_exclusive_group()
    what.add_argument("--import", dest="import_", action="store_true", help="copy the JSON store into the empty tables")
    what.add_argument("--verify", action="store_true", help="compare the database with the JSON store")
    what.add_argument("--export", type=Path, metavar="FILE", help="write the database's records to a new JSON store file")
    what.add_argument("--start-empty", action="store_true", help="let the API start with an empty database")
    ap.add_argument("--store", type=Path, help="JSON store (default: the portal's own)")
    ap.add_argument("--dry-run", action="store_true", help="with --import: check everything, save nothing")
    a = ap.parse_args(argv)
    if a.dry_run and not a.import_:
        ap.error("--dry-run goes with --import")
    settings = load_settings()                # loads the PICFARE .env
    store = a.store or settings.store_path
    pg = load_driver(settings.picfare_root)
    db = connection_settings()
    repo = None
    try:
        if not (a.verify or a.export):
            create_database(pg, db)
            create_tables(pg, db)
        if a.import_ or a.verify or a.export or a.start_empty:
            repo = PostgresRepository(lambda: pg.connect(**db), exclusive=a.import_ or a.start_empty)
        if a.import_:
            import_store(repo, store, a.dry_run)
        elif a.verify:
            diff = differences(repo, read_store(store))
            print("\n".join(diff[:50]) if diff else "The database and the JSON store hold exactly the same records.")
            return 1 if diff else 0
        elif a.export:
            export_store(repo, a.export)
        elif a.start_empty:
            repo.set_meta("startedEmpty", True)
            print("The API will start with this empty database.")
    except (Stop, ApiError) as exc:
        hint = getattr(exc, "hint", None)
        print(f"STOPPED: {exc}" + (f"\n{hint}" if hint else ""), file=sys.stderr)
        return 1
    except pg.Error as exc:
        print(f"STOPPED: PostgreSQL said: {str(exc).strip()}", file=sys.stderr)
        return 1
    finally:
        if repo:
            repo.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
