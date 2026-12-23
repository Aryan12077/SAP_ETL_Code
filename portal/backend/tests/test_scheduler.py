"""Built-in scheduler: due times in IST, missed runs, skipped runs, failures and the e-mail alert."""
from datetime import datetime, timedelta

from portal_api.services import schedule_time as stime
from portal_api.services.scheduler import Scheduler

from conftest import setup_admin
from test_api import _small_pipeline

B = "/api/v1"
IST = stime.IST


def at(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=IST)


def test_due_times():
    daily = {"frequency": "daily", "time": "02:00"}
    assert stime.previous_slot(daily, at(2026, 12, 15, 1, 59)) == at(2026, 12, 14, 2, 0)
    assert stime.previous_slot(daily, at(2026, 12, 15, 2, 0)) == at(2026, 12, 15, 2, 0)
    assert stime.next_slots(daily, at(2026, 12, 15, 2, 0), 2) == [at(2026, 12, 16, 2, 0), at(2026, 12, 17, 2, 0)]
    weekly = {"frequency": "weekly", "time": "03:30", "weekday": 6}          # Sunday
    assert stime.previous_slot(weekly, at(2026, 12, 15, 9, 0)) == at(2026, 12, 13, 3, 30)
    monthly = {"frequency": "monthly", "time": "01:00", "dayOfMonth": 28}
    assert stime.next_slots(monthly, at(2026, 12, 28, 1, 0), 2) == [at(2027, 1, 28, 1, 0), at(2027, 2, 28, 1, 0)]
    hourly = {"frequency": "hourly", "time": "00:15"}
    assert stime.previous_slot(hourly, at(2026, 12, 15, 9, 14)) == at(2026, 12, 15, 8, 15)
    assert stime.slots_between(daily, at(2026, 12, 12, 2, 0), at(2026, 12, 15, 9, 0)) == \
        [at(2026, 12, 13, 2, 0), at(2026, 12, 14, 2, 0), at(2026, 12, 15, 2, 0)]
    assert stime.previous_slot({"frequency": "manual"}, at(2026, 12, 15, 9, 0)) is None
    assert stime.describe(weekly) == "Every Sunday at 03:30 IST"


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Mail:
    def __init__(self):
        self.sent = []

    def send_alert(self, items):
        self.sent.append(items)
        return True


def _pipeline(api, name="Sched QA", schedule=None):
    body = dict(_small_pipeline(api), name=name, schedule=schedule or {"frequency": "daily", "time": "02:00"})
    r = api.post(f"{B}/pipelines", json=body, params={"activate": "true"})
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_scheduler_runs_on_time_and_reports_missed_skipped_failed(make_client):
    client, portal, _ = make_client()
    with client as api:
        setup_admin(api)
        p = _pipeline(api)
        clock, mail, started, running = Clock(at(2026, 12, 15, 1, 0)), Mail(), [], set()

        def start(pid):
            e = {"id": f"ex_{len(started)}", "pipelineId": pid, "status": "running", "tables": []}
            portal.repo.insert("executions", e)
            started.append(e["id"])
            return e

        s = Scheduler(portal.repo, start, lambda pid: pid in running, mail, None, clock=clock)
        s.tick()                                   # first sight: counts from the next due time, no run
        assert started == []
        clock.t = at(2026, 12, 15, 2, 0)
        s.tick()                                   # due → one run
        assert started == ["ex_0"] and mail.sent == []
        s.tick()                                   # same slot again → nothing
        assert started == ["ex_0"]
        # the run fails → e-mail with the reason
        portal.repo.update("executions", "ex_0", {"status": "failed", "error": {"message": "SAP down", "hint": "VPN"},
                                                  "tables": [{"sapTable": "T001", "status": "failed"}]})
        clock.t = at(2026, 12, 15, 2, 1)
        s.tick()
        assert mail.sent[-1][0]["kind"] == "failed" and "SAP down" in mail.sent[-1][0]["reason"] \
            and "T001" in mail.sent[-1][0]["reason"]
        # the API was down for two days → two missed times, no catch-up run by default
        clock.t = at(2026, 12, 17, 9, 0)
        s.tick()
        missed = mail.sent[-1]
        assert [m["kind"] for m in missed] == ["missed", "missed"] and started == ["ex_0"]
        assert {m["slot"] for m in missed} == {"16 Dec 2026, 02:00 IST", "17 Dec 2026, 02:00 IST"}
        # catch-up on → the next missed time also runs once
        s.save_settings({"catchUpMissed": True})
        clock.t = at(2026, 12, 18, 10, 0)
        s.tick()
        assert started == ["ex_0", "ex_1"]
        # still running at the next due time → skipped
        portal.repo.update("executions", "ex_1", {"status": "succeeded"})
        running.add(p["id"])
        clock.t = at(2026, 12, 19, 2, 0)
        s.tick()
        assert mail.sent[-1][0]["kind"] == "skipped" and started == ["ex_0", "ex_1"]
        # paused → nothing; resumed → counts again from the next due time
        api.put(f"{B}/pipelines/{p['id']}/schedule/pause", json={"paused": True})
        running.clear()
        clock.t = at(2026, 12, 20, 2, 0)
        s.tick()
        assert started == ["ex_0", "ex_1"]
        api.put(f"{B}/pipelines/{p['id']}/schedule/pause", json={"paused": False})
        clock.t = at(2026, 12, 20, 3, 0)
        s.tick()
        clock.t = at(2026, 12, 21, 2, 0)
        s.tick()
        assert started == ["ex_0", "ex_1", "ex_2"]
        kinds = [e["kind"] for e in s.events(p["id"], 50)]
        assert {"started", "failed", "missed", "skipped"} <= set(kinds)


def test_max_concurrent_queues_the_rest(make_client):
    client, portal, _ = make_client()
    with client as api:
        setup_admin(api)
        ps = [_pipeline(api, name=f"Sched {i}") for i in range(3)]
        clock, started = Clock(at(2026, 12, 15, 1, 0)), []

        def start(pid):
            e = {"id": f"ex_{len(started)}", "pipelineId": pid, "status": "running", "tables": []}
            portal.repo.insert("executions", e)
            started.append(pid)
            return e

        s = Scheduler(portal.repo, start, lambda pid: False, Mail(), None, clock=clock)
        s.save_settings({"maxConcurrent": 2})
        s.tick()
        clock.t = at(2026, 12, 15, 2, 0)
        s.tick()
        assert len(started) == 2
        portal.repo.update("executions", "ex_0", {"status": "succeeded"})
        clock.t = at(2026, 12, 15, 2, 1)
        s.tick()
        assert sorted(started) == sorted(p["id"] for p in ps)


def test_scheduler_and_notification_api(api):
    ov = api.get(f"{B}/scheduler").json()
    assert ov["timezone"].startswith("IST") and ov["settings"]["catchUpMissed"] is False
    caps = api.get(f"{B}/capabilities").json()
    assert caps["scheduling"]["status"] == "supported"
    r = api.put(f"{B}/admin/notifications", json={"enabled": True, "recipients": ["not-an-email"], "smtpHost": "x"})
    assert r.status_code == 422
    r = api.put(f"{B}/admin/notifications", json={"enabled": True, "recipients": [], "smtpHost": ""})
    assert r.status_code == 422
    r = api.put(f"{B}/admin/notifications", json={"enabled": True, "recipients": ["me@example.com"],
                                                  "smtpHost": "smtp.example.com", "smtpPort": 587,
                                                  "username": "me@example.com", "password": "app-pass-123"})
    assert r.status_code == 200 and r.json()["hasPassword"] and "app-pass-123" not in r.text
    r = api.post(f"{B}/admin/notifications/test")       # no SMTP server here
    assert r.status_code == 502 and r.json()["error"]["code"] == "EMAIL_FAILED"
    bad = api.post(f"{B}/pipelines", json={"name": "x", "schedule": {"frequency": "daily", "time": "25:00"}})
    assert bad.status_code == 422
