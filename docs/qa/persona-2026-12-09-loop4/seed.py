"""Synthetic data for persona QA loop run 4, persona G (the jet-lagged commuter). Everything is invented.

Writes what the fake Garmin (``serve_with_stubs.py``) answers, in ``$QA_DIR/garmin.json``; the app's own sync
(Settings › Sync now) reads it. Run it under the same fake clock as the app (libfaketime): "today" is the system date.

    seed.py pre                      # 6 weeks before the plan: about 3 h a week, mostly weekends
    seed.py done [KEEP]              # every day since the last "done" up to yesterday, as the watch recorded it:
                                     # by default only Friday to Sunday's sessions are done (trip days are missed);
                                     # KEEP=all does them all, KEEP=none none, KEEP=2027-01-09,2027-01-10 those days
    seed.py add DAY SPORT HH:MM MIN  # one activity at a local time in the athlete's current time zone
    seed.py poor 2027-01-04,2027-01-05:meh   # poor (and middling, ``:meh``) nights the fake Garmin reports
"""

from __future__ import annotations

import json
import os
import random
import sys
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

R = random.Random(3554)
QA_DIR = os.environ.get("QA_DIR", "/tmp/qaL4/g")
GARMIN = os.path.join(QA_DIR, "garmin.json")
PLAN_START = date.fromisoformat(os.environ.get("QA_PLAN_START", "2026-12-14"))
TYPE = {"swim": "lap_swimming", "bike": "indoor_cycling", "run": "running", "strength": "strength_training"}


def store():
    from tri_planner.store import Store

    return Store(os.environ["TRI_PLANNER_DB"])


def zone() -> ZoneInfo:
    return ZoneInfo(store().settings().timezone)


def _load() -> list[dict]:
    return json.load(open(GARMIN)) if os.path.exists(GARMIN) else []


def _save(rows: list[dict]) -> None:
    json.dump(rows, open(GARMIN, "w"), indent=0)


def row(n: int, sport: str, start: datetime, minutes: float, intensity: str = "easy", name=None, type_key=None):
    hr = {"easy": 132, "moderate": 146, "hard": 160}.get(intensity, 140) + R.randint(-3, 3)
    r = {
        "activityId": n,
        "activityName": name or f"Synthetic {sport}",
        "activityType": {"typeKey": type_key or TYPE.get(sport, "other")},
        "startTimeGMT": start.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "duration": round(minutes * 60.0, 1),
        "averageHR": hr,
        "maxHR": hr + 18,
        "calories": round(minutes * 10),
    }
    if sport == "run":
        r["distance"] = minutes * 60 / 360 * 1000
    elif sport == "swim":
        r["distance"] = minutes * 60 / 130 * 100
    elif sport == "bike":
        r["distance"] = minutes / 60 * 26000
    return r


def pre() -> None:
    """Six weeks before the plan: a beginner at about 3 h a week, nearly all of it at weekends."""
    rows = []
    n = 5_000
    tz = ZoneInfo("Europe/London")
    first = PLAN_START - timedelta(weeks=6)
    for week in range(6):
        monday = first + timedelta(weeks=week)
        for day, sport, minutes, hour in [
            (1, "run", 30, 6),  # a hotel treadmill run
            (5, "bike", 75, 9),
            (5, "swim", 30, 15),
            (6, "run", 45, 8),
        ]:
            n += 1
            start = datetime.combine(monday + timedelta(days=day), time(hour), tzinfo=tz)
            rows.append(row(n, sport, start, minutes + R.randint(-4, 4)))
    _save(rows)
    print(f"pre-plan: {len(rows)} activities in {GARMIN}")


def done(keep: str = "") -> None:
    s = store()
    tz = zone()
    today = date.today()
    rows = _load()
    last = s.state("qa-seed-done-through")
    day = date.fromisoformat(last) + timedelta(days=1) if last else PLAN_START
    first = day
    days = {date.fromisoformat(d) for d in keep.split(",") if d and d not in ("all", "none")}
    n = max([r["activityId"] for r in rows] + [10_000]) + 1
    added = 0
    while day < today:
        wanted = keep == "all" or day in days or (not keep and day.weekday() >= 4)
        monday = day - timedelta(days=day.weekday())
        schedule = s.schedule(monday)
        for p in [p for p in (schedule.placements if schedule else []) if p.day == day.weekday()] if wanted else []:
            begin = p.legs[0].start if p.legs and not p.minutes else p.start
            sport = str(p.session.sport.value)
            start = datetime.combine(day, begin, tzinfo=tz)
            if sport == "brick":
                rows.append(row(n, "bike", start, p.session.minutes * 0.7, "moderate", "Brick ride"))
                n += 1
                start += timedelta(minutes=p.session.minutes * 0.7 + 3)
                rows.append(row(n, "run", start, p.session.minutes * 0.3, "moderate", "Brick run"))
            else:
                rows.append(row(n, sport, start, p.session.minutes, p.session.intensity.value, p.session.name))
            n += 1
            added += 1
        day += timedelta(days=1)
    _save(rows)
    s.set_state("qa-seed-done-through", (today - timedelta(days=1)).isoformat())
    print(f"recorded {first} to {today - timedelta(days=1)}: {added} sessions; {len(rows)} activities in all")


def add(day: str, sport: str, hhmm: str, minutes: str, tzname: str = "") -> None:
    rows = _load()
    n = max([r["activityId"] for r in rows] + [10_000]) + 1
    h, m = (int(x) for x in hhmm.split(":"))
    tz = ZoneInfo(tzname) if tzname else zone()
    start = datetime.combine(date.fromisoformat(day), time(h, m), tzinfo=tz)
    rows.append(row(n, sport, start, float(minutes), "moderate", f"Synthetic {sport}"))
    _save(rows)
    print("added", rows[-1]["activityId"], sport, start.isoformat(), minutes, "min")


def poor(days: str) -> None:
    open(os.path.join(QA_DIR, "poor.txt"), "w").write("\n".join(days.split(",")))
    print("poor nights:", days)


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    {"pre": pre, "done": done, "add": add, "poor": poor}[cmd](*args)
