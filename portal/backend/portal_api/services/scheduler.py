"""Built-in scheduler: starts active pipelines at their scheduled time (IST) and reports what went wrong by e-mail.

A background thread wakes every `tick_s` seconds:

* For each active pipeline with a schedule (not "manual", not paused), the latest due time is compared with the
  last one handled (meta "scheduleState"). A due time reached within `grace_min` minutes starts a run, exactly
  like "Run now" (trigger "schedule"); report steps run after the extraction as usual.
* Due times that passed while the API was not running (laptop off, asleep, window closed) are **missed**: they are
  recorded and e-mailed. With "catchUpMissed" on, the pipeline also runs once for them.
* A due run whose pipeline is still running from before is **skipped**; one that cannot start (connection deleted,
  pipeline invalid …) is **not started**. Both are recorded and e-mailed.
* At most `maxConcurrent` scheduled runs at a time (SAP load); the rest wait in a queue that survives restarts.
* Runs it started are watched; a failed or cancelled one is recorded and e-mailed with its error and hint.

A new or changed schedule starts counting from its next due time; it never fires for times before it was saved.
"""
from __future__ import annotations

import logging
import threading
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional

from ..errors import ApiError
from .common import new_id, now
from .schedule_time import (TZ_LABEL, describe, fmt, from_iso, is_scheduled, next_slots, now_local, previous_slot,
                            slots_between, to_iso)

log = logging.getLogger("portal_api.scheduler")

SETTINGS_DEFAULTS: Dict[str, Any] = {"enabled": True, "maxConcurrent": 2, "catchUpMissed": False, "graceMinutes": 10}
EVENTS_KEEP = 1000


def _sig(s: Dict[str, Any]) -> str:
    return "|".join(str(s.get(k) or "") for k in ("frequency", "time", "weekday", "dayOfMonth"))


class Scheduler:
    def __init__(self, repo, start_run: Callable[[str], Dict[str, Any]], is_running: Callable[[str], bool],
                 notifier, activity=None, tick_s: int = 30, clock: Callable = now_local):
        self._repo, self._start, self._is_running = repo, start_run, is_running
        self._notifier, self._activity, self._tick_s, self._clock = notifier, activity, tick_s, clock
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.last_tick: Optional[str] = None
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------ settings
    def settings(self) -> Dict[str, Any]:
        return {**SETTINGS_DEFAULTS, **(self._repo.get_meta("schedulerSettings") or {})}

    def save_settings(self, data: Dict[str, Any]) -> Dict[str, Any]:
        s = self.settings()
        mc = int(data.get("maxConcurrent", s["maxConcurrent"]))
        if not 1 <= mc <= 10:
            raise ApiError(422, "VALIDATION_FAILED", "Runs at the same time must be between 1 and 10.")
        s.update({"enabled": bool(data.get("enabled", s["enabled"])), "maxConcurrent": mc,
                  "catchUpMissed": bool(data.get("catchUpMissed", s["catchUpMissed"]))})
        self._repo.set_meta("schedulerSettings", s)
        return s

    # ------------------------------------------------------------ thread
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()
        log.info("Scheduler started (%s, every %ss).", TZ_LABEL, self._tick_s)

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
                self.last_error = None
            except Exception as exc:  # never let the thread die
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("Scheduler tick failed")
            self._stop.wait(self._tick_s)

    # ------------------------------------------------------------ state
    def _state(self) -> Dict[str, Any]:
        st = self._repo.get_meta("scheduleState") or {}
        st.setdefault("pipelines", {})
        st.setdefault("queue", [])
        st.setdefault("watch", [])
        return st

    def _event(self, kind: str, p: Dict[str, Any], slot: Optional[str], reason: str = "", hint: str = "",
               execution_id: Optional[str] = None) -> Dict[str, Any]:
        ev = {"id": new_id("se"), "ts": now(), "kind": kind, "pipelineId": p["id"], "pipelineName": p["name"],
              "slot": slot, "reason": reason, "hint": hint, "executionId": execution_id}
        evs = (self._repo.get_meta("scheduleEvents") or []) + [ev]
        self._repo.set_meta("scheduleEvents", evs[-EVENTS_KEEP:])
        return ev

    def events(self, pipeline_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        evs = [e for e in (self._repo.get_meta("scheduleEvents") or []) if not pipeline_id or e["pipelineId"] == pipeline_id]
        return list(reversed(evs))[:limit]

    # ------------------------------------------------------------ one pass
    def tick(self) -> Dict[str, Any]:
        with self._lock:
            return self._tick()

    def _tick(self) -> Dict[str, Any]:
        cfg = self.settings()
        nowl = self._clock()
        self.last_tick = to_iso(nowl)
        st = self._state()
        alerts: List[Dict[str, Any]] = []
        grace = timedelta(minutes=int(cfg.get("graceMinutes") or 10))
        pipelines = {p["id"]: p for p in self._repo.list("pipelines")}

        # 1. finished runs started by the scheduler
        still: List[Dict[str, Any]] = []
        for w in st["watch"]:
            e = self._repo.get("executions", w["executionId"])
            p = pipelines.get(w["pipelineId"], {"id": w["pipelineId"], "name": w.get("pipelineName", w["pipelineId"])})
            if e is None or e["status"] in ("queued", "running"):
                if e is not None:
                    still.append(w)
                continue
            if e["status"] in ("failed", "cancelled"):
                err = e.get("error") or {}
                bad = [t["sapTable"] for t in e.get("tables") or [] if t.get("status") == "failed"]
                badt = [t["name"] for t in e.get("transforms") or [] if t.get("status") == "failed"]
                reason = err.get("message") or e["status"]
                if bad:
                    reason += f" (failed table{'s' if len(bad) > 1 else ''}: {', '.join(bad)})"
                if badt:
                    reason += f" (failed step{'s' if len(badt) > 1 else ''}: {', '.join(badt)})"
                alerts.append(self._event("failed", p, w.get("slot"), reason, err.get("hint") or "", e["id"]))
            else:
                self._event("succeeded", p, w.get("slot"), f"{e.get('rowsLoaded') or 0} rows loaded", "", e["id"])
        st["watch"] = still

        # 2. due times
        if cfg["enabled"]:
            for p in pipelines.values():
                s = p.get("schedule") or {}
                ps = st["pipelines"].get(p["id"])
                if p.get("status") != "active" or not is_scheduled(s) or s.get("paused"):
                    if ps:      # restart counting from the next due time when it is resumed / reactivated
                        ps["lastSlot"] = None
                    continue
                prev = previous_slot(s, nowl)
                if ps is None or ps.get("sig") != _sig(s) or not ps.get("lastSlot"):
                    st["pipelines"][p["id"]] = {"sig": _sig(s), "lastSlot": to_iso(prev)}
                    continue
                last = from_iso(ps["lastSlot"])
                if prev is None or last is None or prev <= last:
                    continue
                slots = slots_between(s, last, prev)
                late = nowl - prev > grace
                missed = slots[:-1] + ([prev] if late else [])
                for m in missed:
                    alerts.append(self._event(
                        "missed", p, fmt(m), "The portal API was not running at the scheduled time "
                        "(laptop off or asleep, or the API window closed).",
                        "Run the API as a background task that starts with Windows (see the portal README)."))
                if not late or (missed and cfg.get("catchUpMissed")):
                    st["queue"].append({"pipelineId": p["id"], "slot": fmt(prev), "catchUp": late, "queuedAt": now()})
                ps["lastSlot"] = to_iso(prev)
            for pid in [k for k in st["pipelines"] if k not in pipelines]:
                del st["pipelines"][pid]

        # 3. start queued runs, at most maxConcurrent scheduled runs at a time
        queue, active = [], len(st["watch"])
        for q in st["queue"]:
            p = pipelines.get(q["pipelineId"])
            if p is None or p.get("status") != "active":
                continue
            if active >= int(cfg["maxConcurrent"]):
                queue.append(q)
                continue
            if self._is_running(p["id"]):
                alerts.append(self._event("skipped", p, q["slot"], "The previous run of this pipeline was still "
                                          "running at the scheduled time.", "Spread the schedule or shorten the run."))
                continue
            try:
                e = self._start(p["id"])
            except ApiError as exc:
                alerts.append(self._event("not_started", p, q["slot"], exc.message, exc.hint or ""))
                continue
            except Exception as exc:  # pragma: no cover - defensive
                alerts.append(self._event("not_started", p, q["slot"], f"{type(exc).__name__}: {exc}"))
                continue
            active += 1
            st["watch"].append({"executionId": e["id"], "pipelineId": p["id"], "pipelineName": p["name"],
                                "slot": q["slot"]})
            self._event("started", p, q["slot"], "Catch-up run for a missed time" if q.get("catchUp") else "", "",
                        e["id"])
            if self._activity:
                self._activity.record(None, None, "run.started", entity_type="pipeline", entity_id=p["id"],
                                      entity_name=p["name"], username="scheduler",
                                      details={"executionId": e["id"], "trigger": "schedule", "slot": q["slot"]})
        st["queue"] = queue
        self._repo.set_meta("scheduleState", st)

        # 4. e-mail
        if alerts:
            items = [dict(a, kind=a["kind"]) for a in alerts]
            try:
                self._notifier.send_alert(items)
            except ApiError as exc:
                log.warning("Scheduler alert e-mail not sent: %s", exc.message)
            for a in alerts:
                log.warning("Schedule %s: %s at %s — %s", a["kind"], a["pipelineName"], a["slot"], a["reason"])
        return {"alerts": alerts, "queue": len(st["queue"]), "watching": len(st["watch"])}

    # ------------------------------------------------------------ views
    def overview(self) -> Dict[str, Any]:
        nowl = self._clock()
        st = self._state()
        rows = []
        for p in self._repo.list("pipelines"):
            s = p.get("schedule") or {}
            if not is_scheduled(s):
                continue
            nxt = next_slots(s, nowl, 1)
            rows.append({"pipelineId": p["id"], "pipelineName": p["name"], "status": p.get("status"),
                         "schedule": describe(s), "paused": bool(s.get("paused")),
                         "nextRun": to_iso(nxt[0]) if nxt and p.get("status") == "active" and not s.get("paused") else None})
        rows.sort(key=lambda r: r["nextRun"] or "9999")
        return {"timezone": TZ_LABEL, "now": to_iso(nowl), "running": self.running, "lastTick": self.last_tick,
                "lastError": self.last_error, "settings": self.settings(), "pipelines": rows,
                "queue": st["queue"], "active": [w["executionId"] for w in st["watch"]],
                "events": self.events(limit=30)}

    def pipeline_view(self, p: Dict[str, Any]) -> Dict[str, Any]:
        s = p.get("schedule") or {}
        nowl = self._clock()
        on = is_scheduled(s) and p.get("status") == "active" and not s.get("paused")
        return {"timezone": TZ_LABEL, "description": describe(s), "schedule": s, "active": on,
                "nextRuns": [to_iso(d) for d in next_slots(s, nowl, 5)] if on else [],
                "schedulerRunning": self.running, "schedulerEnabled": self.settings()["enabled"],
                "events": self.events(p["id"], 30)}
