"""Copy the interim JSON store into the EVA_CONFIG portal tables.

    python db\\import_json_store.py                       # uses PG_* from the PICFARE .env
    python db\\import_json_store.py --dry-run             # everything, then ROLLBACK
    python db\\import_json_store.py --store path\\to\\portal_store.json --dsn "host=... dbname=... user=..."

- Idempotent: rows are upserted by their portal ids, so it can be re-run.
- One transaction: any error leaves the database unchanged.
- Copies secret *references* only. Passwords stay where they are (.env / Credential Manager).
Prerequisites: 01_migration_report_master.sql and 10_portal_tables.sql.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
PICFARE_ROOT = Path(os.getenv("PICFARE_ROOT", str(BACKEND.parent.parent)))

S = '"EVA_CONFIG"'


def _connect(dsn: str | None):
    if dsn:
        import psycopg2
        return psycopg2.connect(dsn)
    sys.path.insert(0, str(PICFARE_ROOT))
    from connections import get_postgres_connection  # same connection the extractors use
    return get_postgres_connection()


def _j(v):
    from psycopg2.extras import Json
    return None if v is None else Json(v)


def upsert(cur, table: str, row: dict, keys: tuple[str, ...], insert_only: bool = False) -> None:
    cols = list(row)
    sets = [] if insert_only else [c for c in cols if c not in keys]
    q = lambda name: '"' + name + '"'
    sql = (f'INSERT INTO {S}.{q(table)} ({", ".join(q(c) for c in cols)}) '
           f'VALUES ({", ".join(["%s"] * len(cols))}) '
           f'ON CONFLICT ({", ".join(q(k) for k in keys)}) ')
    sql += ("DO UPDATE SET " + ", ".join(f"{q(c)} = EXCLUDED.{q(c)}" for c in sets)) if sets else "DO NOTHING"
    cur.execute(sql, [row[c] for c in cols])


def import_store(conn, store: dict) -> dict[str, int]:
    n = {k: 0 for k in ("clients", "connections", "pipelines", "tables", "versions", "runs", "logs")}
    with conn.cursor() as cur:
        for c in store.get("clients", []):
            upsert(cur, "Extraction_Client", {
                "Client_ID": c["id"], "Client_Code": c["code"], "Client_Name": c["name"],
                "Description": c.get("description"), "Active_Flag": c.get("active", True),
                "Created_At": c.get("createdAt")}, ("Client_ID",))
            n["clients"] += 1

        def last_test(c):
            lt = c.get("lastTest")
            return {"Last_Test_JSON": _j(lt), "Last_Test_Ok": None if lt is None else bool(lt.get("ok")),
                    "Last_Tested_At": None if lt is None else lt.get("testedAt")}

        for c in store.get("sapConnections", []):
            upsert(cur, "Extraction_Connection", {
                "Connection_ID": c["id"], "Conn_Kind": "SAP", "Client_ID": c["clientId"], "Connection_Name": c["name"],
                "System_Type": c["systemType"], "Connector_Type": c["connectorType"], "Params_JSON": _j(c.get("params") or {}),
                "User_Name": c.get("user") or "", "Secret_Ref": c.get("secretRef"), "Env_Profile": c.get("envProfile"),
                **last_test(c), "Created_At": c.get("createdAt"), "Updated_At": c.get("updatedAt")}, ("Connection_ID",))
            n["connections"] += 1
        for c in store.get("pgConnections", []):
            upsert(cur, "Extraction_Connection", {
                "Connection_ID": c["id"], "Conn_Kind": "POSTGRES", "Client_ID": c.get("clientId"),
                "Connection_Name": c["name"], "Host": c["host"], "Port": c.get("port", 5432),
                "Database_Name": c["database"], "Default_Schema": c.get("defaultSchema") or "public",
                "Ssl_Mode": c.get("sslMode") or "prefer", "User_Name": c.get("user") or "",
                "Secret_Ref": c.get("secretRef"), "Env_Profile": c.get("envProfile"), **last_test(c),
                "Created_At": c.get("createdAt"), "Updated_At": c.get("updatedAt")}, ("Connection_ID",))
            n["connections"] += 1

        for p in store.get("pipelines", []):
            src, tgt, sel = p.get("source") or {}, p.get("target") or {}, p.get("selection") or {}
            upsert(cur, "Extraction_Pipeline", {
                "Pipeline_ID": p["id"], "Client_ID": p["clientId"], "Pipeline_Name": p["name"],
                "Module_Name": p.get("module") or None, "Tcode": p.get("tcode") or None,
                "Description": p.get("description"),
                "Report_Name": p.get("report") or None, "Template_ID": p.get("templateId") or None,
                "Source_Connection_ID": src.get("connectionId") or None, "Source_System": src.get("systemType"),
                "Target_Connection_ID": tgt.get("connectionId") or None, "Target_Schema": tgt.get("schema") or None,
                "Table_Name_Pattern": tgt.get("tableNamePattern") or "stg_sap_{prefix}_{table}",
                "Staging_Prefix": tgt.get("prefix") or None, "Load_Procedure": tgt.get("loadProcedure") or None,
                "Selection_JSON": _j(sel), "Schedule_JSON": _j(p.get("schedule") or {"frequency": "manual"}),
                "Status": p["status"], "Current_Version": p["version"],
                "Runner_Kind": p.get("runnerKind", "legacy_orchestrator"), "Legacy_Script": p.get("legacyScript"),
                "Created_At": p.get("createdAt"), "Updated_At": p.get("updatedAt")}, ("Pipeline_ID",))
            n["pipelines"] += 1
            # tables removed from the pipeline go (with their watermarks); the rest are upserted below
            cur.execute(f'DELETE FROM {S}."Extraction_Pipeline_Table" WHERE "Pipeline_ID" = %s '
                        f'AND NOT ("Sap_Table" = ANY(%s))', (p["id"], [t["sapTable"] for t in p.get("tables", [])]))
            for t in p.get("tables", []):
                dep = t.get("dependsOn") or {}
                upsert(cur, "Extraction_Pipeline_Table", {
                    "Pipeline_ID": p["id"], "Sap_Table": t["sapTable"], "Extraction_Order": t.get("extractionOrder", 1),
                    "Description": t.get("description"), "Metadata_Source": t.get("metadataSource", "registry"),
                    "Selected_Columns": t.get("selectedColumns") or [], "All_Columns": bool(t.get("allColumns")), "Target_Table": t.get("targetTable") or None,
                    "Load_Type": t.get("loadType", "full"), "Full_Mode": (t.get("full") or {}).get("mode", "truncate_reload"),
                    "Frequency": t.get("frequency", "pipeline"), "Depends_On_Table": dep.get("parentTable"),
                    "Depends_Parent_Field": dep.get("parentField"), "Depends_Child_Field": dep.get("childField"),
                    "Filters_JSON": _j(t.get("filters") or []), "Incremental_JSON": _j(t.get("incremental"))},
                    ("Pipeline_ID", "Sap_Table"))
                n["tables"] += 1

        for v in store.get("pipelineVersions", []):
            upsert(cur, "Extraction_Pipeline_Version", {
                "Pipeline_ID": v["pipelineId"], "Version": v["version"], "Status": v.get("status", "draft"),
                "Snapshot_JSON": _j(v["snapshot"]), "Saved_At": v.get("savedAt")}, ("Pipeline_ID", "Version"),
                   insert_only=True)  # version history is immutable
            n["versions"] += 1

        for e in store.get("executions", []):
            err = e.get("error") or {}
            upsert(cur, "Extraction_Run", {
                "Run_ID": e["id"], "Pipeline_ID": e["pipelineId"], "Pipeline_Version": e.get("pipelineVersion", 1),
                "Client_ID": e["clientId"], "Status": e["status"], "Trigger_Type": e.get("trigger", "manual"),
                "Runner_Kind": e.get("runnerKind", "legacy_orchestrator"), "Script_Path": e.get("scriptPath"),
                "Uses_Portal_Config": bool(e.get("usesPortalConfig", False)), "Params_JSON": _j(e.get("params") or {}),
                "Progress_Pct": e.get("progress", 0), "Rows_Loaded": e.get("rowsLoaded"),
                "Started_At": e["startedAt"], "Finished_At": e.get("finishedAt"), "Duration_Ms": e.get("durationMs"),
                "Error_Code": err.get("code"), "Error_Message": err.get("message"), "Error_Hint": err.get("hint"),
                "Simulated": bool(e.get("simulated", False))}, ("Run_ID",))
            for t in e.get("tables", []):
                upsert(cur, "Extraction_Run_Table", {
                    "Run_ID": e["id"], "Sap_Table": t["sapTable"], "Target_Table": t.get("targetTable"),
                    "Status": t["status"], "Rows_Extracted": t.get("rowsExtracted"), "Rows_Loaded": t.get("rowsLoaded"),
                    "Duration_Ms": t.get("durationMs"), "Error_Text": t.get("error")}, ("Run_ID", "Sap_Table"))
            n["runs"] += 1

        for lg in store.get("logs", []):
            cur.execute(f'INSERT INTO {S}."Extraction_Run_Log" ("Run_ID", "Logged_At", "Log_Level", "Sap_Table", "Message") '
                        f'SELECT %s, %s, %s, %s, %s WHERE NOT EXISTS (SELECT 1 FROM {S}."Extraction_Run_Log" '
                        f'WHERE "Run_ID" = %s AND "Logged_At" = %s AND "Message" = %s)',
                        (lg["executionId"], lg["ts"], lg["level"], lg.get("table"), lg["message"],
                         lg["executionId"], lg["ts"], lg["message"]))
            n["logs"] += cur.rowcount
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", default=str(BACKEND / "data" / "portal_store.json"))
    ap.add_argument("--dsn", help="libpq connection string; default: PG_* from the PICFARE .env via connections.py")
    ap.add_argument("--dry-run", action="store_true", help="import, report, then roll back")
    a = ap.parse_args()
    store = json.loads(Path(a.store).read_text(encoding="utf-8"))
    conn = _connect(a.dsn)
    try:
        counts = import_store(conn, store)
        if a.dry_run:
            conn.rollback()
            print("DRY RUN (rolled back):", counts)
        else:
            conn.commit()
            print("Imported:", counts)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
