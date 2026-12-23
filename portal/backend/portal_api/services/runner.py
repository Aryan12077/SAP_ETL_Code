"""Starts pipeline runs: the generic extractor (PICFARE/extractor) as a subprocess.

    Run button -> POST /pipelines/{id}/executions -> Runner.start()
      1. writes data/runs/<execution>.json (pipeline snapshot + connection fields + secret *references*)
      2. starts  python -u -m extractor.extractor --run-file <file> --events   (cwd = PICFARE root)
      3. a reader thread turns the extractor's @@EVENT lines into execution / table / log records,
         which the UI polls every 1.5 s.
Cancel terminates the process: the table being loaded is rolled back (one transaction per table).

After a successful extraction the pipeline's active transformation steps run in order (services/transforms.py);
the run stays "running" (phase "transform") until they finish. `start_transforms` runs only the steps.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..errors import ApiError
from ..repository import Repository
from .common import new_id, now

log = logging.getLogger("portal_api.runner")

EVENT_PREFIX = "@@EVENT "
MAX_LOGS_PER_RUN = 3000
LOG_FLUSH_S = 1.0
# How long a finished run waits for the portal database to come back, and how often it tries
SETTLE_S = 1800
SETTLE_STEP_S = 5


def _summary(e: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in e.items() if k not in ("tables", "progress", "error")}


class _Run:
    """In-memory state of one running extraction."""

    def __init__(self, execution: Dict[str, Any], proc: Optional[subprocess.Popen]):
        self.e = execution
        self.proc = proc
        self.total_steps = max(1, len(execution["tables"]))
        self.done_steps = 0
        self.got_run_done = False
        self.cancel_requested = False
        self.logs: List[Dict[str, Any]] = []
        self.log_count = 0
        self.tail: List[str] = []
        self.t0 = time.time()
        self.unsaved = False          # the last state could not be written (portal database away)


class Runner:
    def __init__(self, repo: Repository, picfare_root: Path, runs_dir: Path, keyring_service: str,
                 fake: bool, python: Optional[str] = None,
                 transform_plan: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
                 transform_run: Optional[Callable[..., List[Dict[str, Any]]]] = None):
        self._repo = repo
        self._root = picfare_root
        self._runs_dir = runs_dir
        self._keyring = keyring_service
        self._fake = fake
        self._python = python or sys.executable
        self._runs: Dict[str, _Run] = {}
        self._plan = transform_plan or (lambda pid: [])
        self._transform = transform_run
        self._lock = threading.Lock()

    # ------------------------------------------------------------ lifecycle
    def recover(self) -> None:
        """Runs left 'queued'/'running' by a previous API process can no longer be followed."""
        for e in self._repo.list("executions", lambda x: x["status"] in ("queued", "running")):
            self._repo.update("executions", e["id"], {
                "status": "failed", "finishedAt": now(),
                "error": {"code": "API_RESTARTED", "message": "The portal API restarted while this run was active.",
                          "hint": "Check the extractor log in PICFARE/extractor/logs, then start the run again."},
                "tables": [dict(t, status="skipped") if t["status"] in ("pending", "running") else t
                           for t in e.get("tables", [])],
                "phase": None,
                "transforms": [dict(t, status="skipped") if t["status"] in ("pending", "running") else t
                               for t in e.get("transforms") or []]})

    def is_running(self, pipeline_id: str) -> bool:
        with self._lock:
            return any(r.e["pipelineId"] == pipeline_id for r in self._runs.values())

    def _extractor_module(self):
        if str(self._root) not in sys.path:
            sys.path.insert(0, str(self._root))
        try:
            from extractor import extractor as ex  # PICFARE/extractor
        except ImportError as exc:
            raise ApiError(500, "EXTRACTOR_MISSING", "The generic extractor was not found.",
                           f"Expected {self._root / 'extractor' / 'extractor.py'}.") from exc
        return ex

    # ------------------------------------------------------------ start
    def start(self, pipeline: Dict[str, Any], sap: Dict[str, Any], pg: Dict[str, Any],
              tables: Optional[List[str]] = None, load_mode: str = "auto", trigger: str = "manual") -> Dict[str, Any]:
        ex = self._extractor_module()
        eid = new_id("ex")
        incremental = ((pipeline.get("load") or {}).get("mode") or "full") == "incremental"
        try:
            spec = ex.build_spec(pipeline, sap, pg, eid, keyring_service=self._keyring, tables=tables or [],
                                 fake_sap=self._fake, dry_run=self._fake, load_mode=load_mode)
        except TypeError as exc:          # extractor older than 1.1: no load modes
            if incremental:
                raise ApiError(500, "EXTRACTOR_OUTDATED", "The extractor does not support incremental loads.",
                               "Update PICFARE/extractor/extractor.py to version 1.1 or later.") from exc
            spec = ex.build_spec(pipeline, sap, pg, eid, keyring_service=self._keyring, tables=tables or [],
                                 fake_sap=self._fake, dry_run=self._fake)
        selected = [t for t in sorted(pipeline["tables"], key=lambda t: t.get("extractionOrder", 0))
                    if not tables or t["sapTable"] in {x.upper() for x in tables}]
        sel = pipeline.get("selection") or {}
        execution = {
            "id": eid, "pipelineId": pipeline["id"], "pipelineName": pipeline["name"], "clientId": pipeline["clientId"],
            "status": "queued", "trigger": trigger, "startedAt": now(), "finishedAt": None, "durationMs": None,
            "rowsLoaded": None, "progress": 0, "simulated": self._fake,
            "pipelineVersion": pipeline.get("version", 1), "runnerKind": "config_engine", "usesPortalConfig": True,
            "scriptPath": "extractor/extractor.py",
            "params": {"dateFrom": sel.get("dateFrom"), "dateTo": sel.get("dateTo"), "units": sel.get("units"),
                       "periodSplit": sel.get("periodSplit"), "tables": [t["sapTable"] for t in selected],
                       "loadMode": load_mode if incremental else None},
            "load": {"pipelineMode": "incremental", "requested": load_mode, "mode": None} if incremental else None,
            "tables": [{"sapTable": t["sapTable"], "targetTable": t["targetTable"], "status": "pending",
                        "rowsExtracted": None, "rowsLoaded": None, "durationMs": None} for t in selected],
            "transforms": self._plan(pipeline["id"]),
        }
        self._runs_dir.mkdir(parents=True, exist_ok=True)
        run_file = self._runs_dir / f"{eid}.json"
        run_file.write_text(json.dumps(spec, indent=2), encoding="utf-8")

        cmd = [self._python, "-u", "-m", "extractor.extractor", "--run-file", str(run_file), "--events"]
        env = dict(os.environ, PICFARE_ROOT=str(self._root), PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._repo.insert("executions", execution)
        try:
            proc = subprocess.Popen(cmd, cwd=str(self._root), env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                                    encoding="utf-8", errors="replace", bufsize=1, creationflags=flags)
        except OSError as exc:
            self._repo.update("executions", eid, {"status": "failed", "finishedAt": now(), "error": {
                "code": "EXTRACTOR_NOT_STARTED", "message": f"The extractor could not be started: {exc}",
                "hint": f"Check that {self._python} exists."}})
            raise ApiError(500, "EXTRACTOR_NOT_STARTED", f"The extractor could not be started: {exc}")
        run = _Run(execution, proc)
        with self._lock:
            self._runs[eid] = run
        threading.Thread(target=self._follow, args=(run,), name=f"run-{eid}", daemon=True).start()
        log.info("Run %s started for pipeline %s (pid %s)", eid, pipeline["id"], proc.pid)
        return dict(execution)

    def start_transforms(self, pipeline: Dict[str, Any]) -> Dict[str, Any]:
        """Run only the transformation steps (staging is used as it is)."""
        eid = new_id("ex")
        execution = {
            "id": eid, "pipelineId": pipeline["id"], "pipelineName": pipeline["name"], "clientId": pipeline["clientId"],
            "status": "running", "phase": "transform", "trigger": "transform", "startedAt": now(), "finishedAt": None,
            "durationMs": None, "rowsLoaded": None, "progress": 0, "simulated": False,
            "pipelineVersion": pipeline.get("version", 1), "runnerKind": "transform", "usesPortalConfig": True,
            "params": {"tables": []}, "tables": [], "transforms": self._plan(pipeline["id"]),
        }
        self._repo.insert("executions", execution)
        run = _Run(execution, None)
        with self._lock:
            self._runs[eid] = run

        def work() -> None:
            try:
                self._log(run, "INFO", None, f"Transformations only — {len(execution['transforms'])} step(s); "
                                             "staging tables are used as they are.")
                self._run_transforms(run)
            except Exception as exc:      # never leave the run "running"
                self._transforms_stopped(run, exc)
            finally:
                self._flush_logs(run)
                self._settle(run)
                with self._lock:
                    self._runs.pop(eid, None)
        threading.Thread(target=work, name=f"transform-{eid}", daemon=True).start()
        return dict(execution)

    def cancel(self, eid: str) -> None:
        with self._lock:
            run = self._runs.get(eid)
        if run is None:
            return
        if run.proc is None or run.proc.poll() is not None:
            run.cancel_requested = True      # transformations: the running step finishes, later ones are skipped
            return
        run.cancel_requested = True
        log.info("Cancelling run %s", eid)
        run.proc.terminate()
        try:
            run.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            run.proc.kill()

    # ------------------------------------------------------------ follow the process
    def _follow(self, run: _Run) -> None:
        last_flush = time.time()
        try:
            assert run.proc.stdout is not None
            for line in run.proc.stdout:
                line = line.rstrip("\r\n")
                if not line:
                    continue
                if line.startswith(EVENT_PREFIX):
                    try:
                        self._event(run, json.loads(line[len(EVENT_PREFIX):]))
                    except ValueError:
                        self._log(run, "WARNING", None, line)
                else:
                    run.tail = (run.tail + [line])[-15:]
                    level = "ERROR" if ("Traceback" in line or "Error" in line) else "INFO"
                    self._log(run, level, None, line)
                if time.time() - last_flush >= LOG_FLUSH_S:
                    self._flush_logs(run)
                    last_flush = time.time()
        finally:
            code = run.proc.wait()
            self._finish(run, code)
            if run.e.get("phase") == "transform" and not run.cancel_requested:
                try:
                    self._run_transforms(run)
                except Exception as exc:      # never leave the run "running"
                    self._transforms_stopped(run, exc)
            self._flush_logs(run)
            self._settle(run)
            with self._lock:
                self._runs.pop(run.e["id"], None)

    def _table(self, run: _Run, name: Optional[str]) -> Optional[Dict[str, Any]]:
        return next((t for t in run.e["tables"] if t["sapTable"] == name), None)

    def _save(self, run: _Run) -> None:
        e = run.e
        changes = {k: e[k] for k in ("status", "progress", "tables", "rowsLoaded", "durationMs", "finishedAt",
                                     "phase", "transforms", "extractDurationMs", "load") if k in e}
        if "error" in e:
            changes["error"] = e["error"]
        try:
            self._repo.update("executions", e["id"], changes)
            run.unsaved = False
        except ApiError as exc:
            if exc.status != 503:
                raise
            # The portal database is away: keep following the extractor (it would block if nobody read its output).
            # The next save writes the whole state again.
            run.unsaved = True
            log.warning("Run %s: progress not saved yet (%s)", e["id"], exc.message)

    def _transforms_stopped(self, run: _Run, exc: Exception) -> None:
        log.error("Transformations of %s failed", run.e["id"], exc_info=exc)
        run.e.update(status="failed", phase=None, finishedAt=now(), error={
            "code": "TRANSFORM_FAILED", "message": f"Transformations stopped: {exc}"})
        self._save(run)

    def _settle(self, run: _Run) -> None:
        """The end of a run that finished while the portal database was away: try again for a while."""
        end = time.time() + SETTLE_S
        while (run.unsaved or run.logs) and time.time() < end:
            time.sleep(SETTLE_STEP_S)
            if run.unsaved:
                self._save(run)
            if not run.unsaved:
                self._flush_logs(run)

    def _event(self, run: _Run, ev: Dict[str, Any]) -> None:
        typ, e = ev.get("type"), run.e
        if e.get("status") == "queued":
            # the extractor is working (planning, finding changed documents): show the run as running
            e["status"] = "running"
            self._save(run)
        if typ == "log":
            self._log(run, ev.get("level", "INFO"), ev.get("table"), ev.get("message", ""), ev.get("ts"))
            return
        if typ == "load_plan":
            e["load"] = dict(e.get("load") or {}, pipelineMode="incremental", mode=ev.get("mode"),
                             reason=ev.get("reason"), since=ev.get("since"), watermarkBefore=ev.get("watermark"),
                             documents=ev.get("documents"), signals=ev.get("signals"))
        elif typ == "load_state":
            e["load"] = dict(e.get("load") or {}, watermark=ev.get("watermark"))
            try:
                self._repo.update("pipelines", e["pipelineId"], {"loadState": {
                    "watermark": ev.get("watermark"), "lastMode": ev.get("mode"), "executionId": e["id"],
                    "updatedAt": now()}})
            except Exception:             # pipeline deleted meanwhile: the watermark is in PostgreSQL anyway
                log.warning("Could not store the watermark on pipeline %s", e["pipelineId"])
        elif typ == "run_start":
            batches = max(1, len(ev.get("batches") or [1]))
            run.total_steps = max(1, batches * len(e["tables"]))
            e["status"] = "running"
        elif typ == "table_start":
            t = self._table(run, ev.get("table"))
            if t:
                t["status"] = "running"
            e["status"] = "running"
        elif typ == "table_done":
            t = self._table(run, ev.get("table"))
            if t:
                t["status"] = "succeeded"
                t["rowsExtracted"] = (t["rowsExtracted"] or 0) + int(ev.get("rowsExtracted") or 0)
                t["rowsLoaded"] = (t["rowsLoaded"] or 0) + int(ev.get("rowsLoaded") or 0)
                t["durationMs"] = (t["durationMs"] or 0) + int(ev.get("durationMs") or 0)
            run.done_steps += 1
            e["progress"] = min(99, int(100 * run.done_steps / run.total_steps))
            e["rowsLoaded"] = sum(x["rowsLoaded"] or 0 for x in e["tables"])
        elif typ == "table_failed":
            t = self._table(run, ev.get("table"))
            if t:
                t["status"] = "failed"
                t["error"] = ev.get("message")
        elif typ == "run_done":
            run.got_run_done = True
            e["status"] = ev.get("status", "failed")
            e["rowsLoaded"] = ev.get("rowsLoaded")
            e["durationMs"] = ev.get("durationMs")
            e["finishedAt"] = now()
            if ev.get("error"):
                e["error"] = ev["error"]
            if e["status"] == "succeeded" and e.get("transforms"):
                # extraction done; the transformation steps follow when the process has exited
                e.update(status="running", phase="transform", extractDurationMs=e["durationMs"], finishedAt=None,
                         progress=95)
            elif e.get("transforms"):
                for t in e["transforms"]:
                    t["status"] = "skipped"
            if e["status"] == "succeeded":
                e["progress"] = 100
            for t in e["tables"]:
                if t["status"] in ("pending", "running"):
                    t["status"] = "skipped" if e["status"] != "succeeded" else "succeeded"
        else:
            return
        self._save(run)

    def _finish(self, run: _Run, code: int) -> None:
        e = run.e
        if run.cancel_requested:
            e.update(status="cancelled", finishedAt=now(), durationMs=int((time.time() - run.t0) * 1000),
                     error={"code": "CANCELLED", "message": "Cancelled by user.",
                            "hint": "The table that was loading was rolled back; tables finished before keep the new data."})
            e["phase"] = None
            for t in e.get("transforms") or []:
                if t["status"] in ("pending", "running"):
                    t["status"] = "skipped"
            for t in e["tables"]:
                if t["status"] in ("pending", "running"):
                    t["status"] = "skipped"
            self._log(run, "WARNING", None, "Run cancelled by user.")
        elif not run.got_run_done:
            e.update(status="failed", finishedAt=now(), durationMs=int((time.time() - run.t0) * 1000),
                     error={"code": "EXTRACTOR_CRASHED", "message": f"The extractor stopped unexpectedly (exit code {code}).",
                            "hint": "Last output: " + " | ".join(run.tail[-3:]) if run.tail else
                            "See PICFARE/extractor/logs for the run's log file."})
            for t in e["tables"]:
                if t["status"] in ("pending", "running"):
                    t["status"] = "failed" if t["status"] == "running" else "skipped"
            for t in e.get("transforms") or []:
                t["status"] = "skipped"
        else:
            return
        self._save(run)

    # ------------------------------------------------------------ transformations
    def _run_transforms(self, run: _Run) -> None:
        e = run.e
        steps = e.get("transforms") or []
        t0 = time.time()
        if self._transform is None or not steps:
            e.update(status="succeeded", phase=None, progress=100, finishedAt=now())
            self._save(run)
            return
        self._log(run, "INFO", None, f"Transformations: {len(steps)} step(s) in order.")
        base = e.get("progress") or 0

        def on_step(r: Dict[str, Any]) -> None:
            for i, x in enumerate(steps):
                if x["stepId"] == r["stepId"]:
                    steps[i] = dict(r)
            done = sum(1 for x in steps if x["status"] in ("succeeded", "failed", "skipped"))
            e["progress"] = min(99, base + int((100 - base) * done / max(1, len(steps))))
            self._save(run)
            self._flush_logs(run)

        results = self._transform(e["pipelineId"], log_fn=lambda lvl, msg: self._log(run, lvl, None, msg),
                                  on_step=on_step, cancelled=lambda: run.cancel_requested)
        if results:
            e["transforms"] = results
        failed = [r for r in e["transforms"] if r["status"] == "failed"]
        extract_ms = e.get("extractDurationMs") or 0
        e.update(phase=None, finishedAt=now(), progress=100,
                 durationMs=extract_ms + int((time.time() - t0) * 1000))
        if run.cancel_requested:
            e.update(status="cancelled", error={"code": "CANCELLED", "message": "Cancelled by user.",
                                                "hint": "Steps that had finished keep their new report tables."})
        elif failed:
            e.update(status="failed", error={"code": "TRANSFORM_FAILED",
                                             "message": f"Transformation “{failed[0]['name']}” failed: {failed[0].get('error')}",
                                             "hint": "Staging was loaded; the report table of the failed step was not changed."})
        else:
            e.update(status="succeeded")
        self._log(run, "INFO" if e["status"] == "succeeded" else "ERROR",
                  None, f"Transformations {e['status'].upper()}: "
                        f"{sum(1 for r in e['transforms'] if r['status'] == 'succeeded')} of {len(e['transforms'])} step(s).")
        self._save(run)

    # ------------------------------------------------------------ logs
    def _log(self, run: _Run, level: str, table: Optional[str], message: str, ts: Optional[str] = None) -> None:
        if run.log_count >= MAX_LOGS_PER_RUN:
            return
        run.log_count += 1
        if run.log_count == MAX_LOGS_PER_RUN:
            level, message = "WARNING", "Log limit reached in the portal; the full log is in PICFARE/extractor/logs."
        lvl = level if level in ("DEBUG", "INFO", "WARNING", "ERROR") else "INFO"
        entry = {"id": new_id("lg"), "ts": ts or now(), "level": lvl, "executionId": run.e["id"],
                 "pipelineId": run.e["pipelineId"], "pipelineName": run.e["pipelineName"], "message": message}
        if table:
            entry["table"] = table
        run.logs.append(entry)

    def _flush_logs(self, run: _Run) -> None:
        if run.logs:
            batch, run.logs = run.logs, []
            try:
                self._repo.insert_many("logs", batch)
            except ApiError as exc:
                if exc.status != 503:
                    raise
                run.logs = batch + run.logs          # written with the next flush
