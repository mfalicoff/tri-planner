"""Synthetic data for persona QA loop run 5, persona H (the comeback power user). Everything is invented.

Writes what the fake Garmin (``serve_with_stubs.py``) answers, in ``$QA_DIR/garmin.json``; the app's own sync
(Settings › Sync now) reads it. Run it under the same fake clock as the app (libfaketime): "today" is the system date.

    seed.py history [YEARS]          # YEARS (default 4) of training before the plan, about 8-9 activities a week,
                                     # with a calf strain 5 weeks before the plan (runs stop, then nothing)
    seed.py store [YEARS]            # the same history saved straight into the database as if synced over the years
                                     # (activities and daily health), plus Garmin's "synced through" yesterday
    seed.py done [KEEP]              # every day since the last "done" up to yesterday, as the watch recorded it
                                     # (KEEP=all default; none; or a list of days to do)
    seed.py add DAY SPORT HH:MM MIN  # one activity at a local time
    seed.py poor 2027-01-04,2027-01-05:meh   # poor (and middling, ``:meh``) nights the fake Garmin reports
    seed.py wx KIND [DAY]            # a forecast from local midnight today: KIND is snow, cold, wind, rain, freezing,
                                     # storm, heat, mixed or clear; the bad weather falls on DAY (default tomorrow)
"""

from __future__ import annotations

import json
import os
import random
import sys
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

R = random.Random(5355)
QA_DIR = os.environ.get("QA_DIR", "/tmp/qaL5/h")
GARMIN = os.path.join(QA_DIR, "garmin.json")
PLAN_START = date.fromisoformat(os.environ.get("QA_PLAN_START", "2026-12-14"))
TYPE = {"swim": "lap_swimming", "bike": "indoor_cycling", "run": "running", "strength": "strength_training"}
HOME = ZoneInfo("America/Toronto")


def store():
    from tri_planner.store import Store

    return Store(os.environ["TRI_PLANNER_DB"])


def zone() -> ZoneInfo:
    return ZoneInfo(store().settings().timezone)


def _load() -> list[dict]:
    return json.load(open(GARMIN)) if os.path.exists(GARMIN) else []


def _save(rows: list[dict]) -> None:
    json.dump(rows, open(GARMIN, "w"))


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
        r["distance"] = minutes * 60 / 320 * 1000
    elif sport == "swim":
        r["distance"] = minutes * 60 / 115 * 100
    elif sport == "bike":
        r["distance"] = minutes / 60 * 30000
        r["averagePower"] = 190 + R.randint(-15, 25) if intensity != "easy" else 150 + R.randint(-10, 10)
    return r


# A usual week of the years before: (weekday, sport, minutes, hour, intensity). About 8.5 h.
WEEK = [
    (0, "swim", 50, 6, "moderate"),
    (0, "strength", 40, 18, "moderate"),
    (1, "bike", 75, 18, "hard"),
    (2, "run", 50, 6, "moderate"),
    (3, "swim", 55, 6, "hard"),
    (3, "strength", 40, 18, "moderate"),
    (4, "run", 40, 17, "easy"),
    (5, "bike", 150, 8, "easy"),
    (6, "run", 85, 8, "easy"),
]


def _history(years: int) -> list[dict]:
    """``years`` of training before the plan, oldest first. Summers ride outdoors and race; a calf strain 5 weeks
    before the plan stops the runs, then two weeks of nothing."""
    rows = []
    n = 1_000_000
    first = PLAN_START - timedelta(weeks=52 * years)
    strain = PLAN_START - timedelta(weeks=5)
    for week in range(52 * years):
        monday = first + timedelta(weeks=week)
        scale = 0.8 + 0.4 * ((monday.month - 1) / 11)  # bigger in summer/autumn, so the years have shape
        off = monday >= strain - timedelta(days=1) and monday < strain + timedelta(weeks=2)
        for day, sport, minutes, hour, intensity in WEEK:
            if off:
                continue
            if monday >= strain and sport == "run":
                continue
            if R.random() < 0.08:  # a missed session now and then
                continue
            n += 1
            start = datetime.combine(monday + timedelta(days=day), time(hour, R.choice((0, 5, 10))), tzinfo=HOME)
            kind = "road_biking" if sport == "bike" and 5 <= monday.month <= 9 else None
            rows.append(row(n, sport, start, minutes * scale + R.randint(-5, 5), intensity, type_key=kind))
        if not off and R.random() < 0.3:  # the odd hike or ski
            n += 1
            start = datetime.combine(monday + timedelta(days=6), time(13), tzinfo=HOME)
            kind = "backcountry_skiing" if monday.month in (12, 1, 2, 3) else "hiking"
            rows.append(row(n, "other", start, 120, "easy", name=f"Synthetic {kind}", type_key=kind))
    return rows


def history(years: str = "4") -> None:
    rows = _history(int(years))
    _save(rows)
    print(f"history: {len(rows)} activities from {rows[0]['startTimeGMT'][:10]} in {GARMIN}")


def store_history(years: str = "4") -> None:
    """The history saved as if the app had synced it hourly for years: activities and daily health."""
    from tri_planner import garmin
    from tri_planner.store import HealthDay

    s = store()
    rows = _history(int(years))
    _save(rows)
    for r in rows:
        a = garmin.parse_activity(r, HOME)
        if a is not None:
            s.save_activity(a, None)
    d = date.fromisoformat(rows[0]["startTimeGMT"][:10])
    end = date.today() - timedelta(days=1)
    k = 0
    while d <= end:
        hrv = 62 + (d.day % 7) - (4 if d.month in (1, 2) else 0)
        s.save_health(
            HealthDay(
                source="garmin",
                day=d,
                hrv_ms=hrv,
                sleep_seconds=26000 + (d.day % 5) * 400,
                sleep_score=78 + d.day % 6,
                resting_hr=50 + d.day % 3,
                body_battery_high=80 + d.day % 10,
                body_battery_low=15,
                stress_avg=25,
                steps=9000 + d.day * 50,
                vo2max_run=52.0,
                vo2max_bike=50.0,
            )
        )
        d += timedelta(days=1)
        k += 1
    s.set_state(garmin.SYNCED_THROUGH, end.isoformat())
    print(f"stored {len(rows)} activities and {k} health days; Garmin synced through {end}")


def done(keep: str = "all") -> None:
    s = store()
    tz = zone()
    today = date.today()
    rows = _load()
    last = s.state("qa-seed-done-through")
    day = date.fromisoformat(last) + timedelta(days=1) if last else PLAN_START
    first = day
    days = {date.fromisoformat(d) for d in keep.split(",") if d and d not in ("all", "none")}
    n = max([r["activityId"] for r in rows] + [10_000_000]) + 1
    added = 0
    while day < today:
        wanted = keep == "all" or day in days
        monday = day - timedelta(days=day.weekday())
        schedule = s.schedule(monday)
        for p in [p for p in (schedule.placements if schedule else []) if p.day == day.weekday()] if wanted else []:
            sport = str(p.session.sport.value)
            if p.legs:  # a commute: each leg, then the rest in a window
                for leg in p.legs:
                    rows.append(row(n, sport, datetime.combine(day, leg.start, tzinfo=tz), leg.minutes, "easy"))
                    n += 1
                if p.minutes:
                    start = datetime.combine(day, p.start, tzinfo=tz)
                    rows.append(row(n, sport, start, p.minutes, "easy", p.session.name))
                    n += 1
                added += 1
                continue
            start = datetime.combine(day, p.start, tzinfo=tz)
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


def add(day: str, sport: str, hhmm: str, minutes: str) -> None:
    rows = _load()
    n = max([r["activityId"] for r in rows] + [10_000_000]) + 1
    h, m = (int(x) for x in hhmm.split(":"))
    start = datetime.combine(date.fromisoformat(day), time(h, m), tzinfo=zone())
    rows.append(row(n, sport, start, float(minutes), "moderate", f"Synthetic {sport}"))
    _save(rows)
    print("added", rows[-1]["activityId"], sport, start.isoformat(), minutes, "min")


def poor(days: str) -> None:
    open(os.path.join(QA_DIR, "poor.txt"), "w").write("\n".join(days.split(",")))
    print("poor nights:", days)


def wx(kind: str, day: str = "") -> None:
    """A 16-day forecast from local midnight today: a mild winter (-6 to 2 °C), with ``kind`` on ``day``."""
    start = date.today()
    bad = date.fromisoformat(day) if day else start + timedelta(days=1)
    cols = (
        "time",
        "temperature_2m",
        "apparent_temperature",
        "precipitation_probability",
        "precipitation",
        "snowfall",
        "wind_speed_10m",
        "weather_code",
    )
    hourly: dict[str, list] = {k: [] for k in cols}
    first = datetime.combine(start, time(0), tzinfo=HOME)
    for i in range(16 * 24):
        t = first + timedelta(hours=i)
        h = t.hour
        frac = max(0.0, min(1.0, (h - 5) / 10)) if h <= 15 else max(0.0, 1 - (h - 15) / 14)
        temp = round(-6 + 8 * frac, 1)
        app, code, rain_p, rain, snow, wind = temp - 4, 3, 10, 0.0, 0.0, 15.0
        on = t.date() == bad or (kind == "mixed" and (t.date() - bad).days in (0, 1, 2))
        k = kind
        if kind == "mixed":
            k = ("snow", "wind", "rain")[(t.date() - bad).days] if on else ""
        if on and k == "snow":
            code, snow, rain_p = 75, 3.5, 90
        if on and k == "cold":
            temp, app, code = -27.0, -38.0, 0
        if on and k == "wind":
            code, wind = 3, 62.0
        if on and k == "rain" and 5 <= h <= 21:
            temp, app, code, rain_p, rain = 6.0, 3.0, 63, 90, 3.0
        if on and k == "freezing":
            temp, app, code, rain_p, rain = -1.0, -6.0, 67, 95, 2.0
        if on and k == "storm" and 14 <= h <= 20:
            temp, app, code, rain_p, rain, wind = 18.0, 18.0, 95, 80, 9.0, 55.0
        if on and k == "heat":
            temp = round(26 + 12 * frac, 1)
            app, code = temp + 4, 0
        hourly["time"].append(int(t.timestamp()))
        hourly["temperature_2m"].append(temp)
        hourly["apparent_temperature"].append(app)
        hourly["precipitation_probability"].append(rain_p)
        hourly["precipitation"].append(rain)
        hourly["snowfall"].append(snow)
        hourly["wind_speed_10m"].append(wind)
        hourly["weather_code"].append(code)
    json.dump(
        {"latitude": 46.1, "longitude": -73.9, "hourly": hourly}, open(os.path.join(QA_DIR, "forecast.json"), "w")
    )
    print("forecast written:", kind, "on", bad)


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    {"history": history, "store": store_history, "done": done, "add": add, "poor": poor, "wx": wx}[cmd](*args)
