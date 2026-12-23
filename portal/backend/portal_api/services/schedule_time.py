"""When a pipeline schedule is due, in the portal's time zone (IST, UTC+05:30, no daylight saving).

Python 3.8 has no zoneinfo, and IST never changes its offset, so a fixed offset is exact.

A schedule is {"frequency": manual|hourly|daily|weekly|monthly, "time": "HH:MM", "weekday": 0-6 (Mon=0),
"dayOfMonth": 1-28, "paused": bool}. Hourly runs at the minute of "time" past every hour.
"""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

IST = timezone(timedelta(hours=5, minutes=30), "IST")
TZ_LABEL = "IST (UTC+05:30)"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def now_local() -> datetime:
    return datetime.now(IST).replace(second=0, microsecond=0)


def is_scheduled(s: Optional[Dict[str, Any]]) -> bool:
    return bool(s) and (s.get("frequency") or "manual") != "manual"


def _hm(s: Dict[str, Any]) -> tuple:
    try:
        h, m = (s.get("time") or "02:00").split(":")[:2]
        return max(0, min(23, int(h))), max(0, min(59, int(m)))
    except (ValueError, AttributeError):
        return 2, 0


def _add_months(dt: datetime, n: int, day: int) -> datetime:
    y, m = divmod(dt.month - 1 + n, 12)
    y, m = dt.year + y, m + 1
    return dt.replace(year=y, month=m, day=min(day, calendar.monthrange(y, m)[1]))


def _step(s: Dict[str, Any], dt: datetime, n: int) -> datetime:
    f = s.get("frequency")
    if f == "hourly":
        return dt + timedelta(hours=n)
    if f == "daily":
        return dt + timedelta(days=n)
    if f == "weekly":
        return dt + timedelta(days=7 * n)
    return _add_months(dt, n, int(s.get("dayOfMonth") or 1))


def _anchor(s: Dict[str, Any], ref: datetime) -> datetime:
    h, m = _hm(s)
    f = s.get("frequency")
    if f == "hourly":
        return ref.replace(minute=m, second=0, microsecond=0)
    a = ref.replace(hour=h, minute=m, second=0, microsecond=0)
    if f == "weekly":
        return a - timedelta(days=(a.weekday() - int(s.get("weekday") or 0)) % 7)
    if f == "monthly":
        day = int(s.get("dayOfMonth") or 1)
        return a.replace(day=min(day, calendar.monthrange(a.year, a.month)[1]))
    return a


def previous_slot(s: Dict[str, Any], at: datetime) -> Optional[datetime]:
    """The latest due time at or before `at` (None for manual schedules)."""
    if not is_scheduled(s):
        return None
    c = _anchor(s, at)
    while c > at:
        c = _step(s, c, -1)
    while _step(s, c, 1) <= at:
        c = _step(s, c, 1)
    return c


def next_slots(s: Dict[str, Any], after: datetime, count: int = 5) -> List[datetime]:
    if not is_scheduled(s):
        return []
    c = previous_slot(s, after)
    out: List[datetime] = []
    while len(out) < count:
        c = _step(s, c, 1)
        out.append(c)
    return out


def slots_between(s: Dict[str, Any], after: datetime, until: datetime, limit: int = 50) -> List[datetime]:
    """Due times in (after, until], oldest first, at most `limit` (the newest ones)."""
    out: List[datetime] = []
    c = previous_slot(s, until)
    while c is not None and c > after and len(out) < limit:
        out.append(c)
        c = _step(s, c, -1)
    return list(reversed(out))


def describe(s: Optional[Dict[str, Any]]) -> str:
    if not is_scheduled(s):
        return "Manual runs only"
    h, m = _hm(s)
    f = s["frequency"]
    if f == "hourly":
        text = f"Every hour at :{m:02d}"
    elif f == "daily":
        text = f"Daily at {h:02d}:{m:02d}"
    elif f == "weekly":
        text = f"Every {WEEKDAYS[int(s.get('weekday') or 0)]} at {h:02d}:{m:02d}"
    else:
        text = f"Monthly on day {int(s.get('dayOfMonth') or 1)} at {h:02d}:{m:02d}"
    return f"{text} IST" + (" (paused)" if s.get("paused") else "")


def fmt(dt: Optional[datetime]) -> str:
    return dt.strftime("%d %b %Y, %H:%M IST") if dt else "—"


def to_iso(dt: datetime) -> str:
    return dt.isoformat()


def from_iso(v: Optional[str]) -> Optional[datetime]:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=IST)
