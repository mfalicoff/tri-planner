"""Synthetic data for persona QA loop run 3, persona F (the desert long-course athlete). Everything is invented.

Unlike earlier runs this doesn't write activities into the database: it writes what the fake Garmin
(``serve_with_stubs.py``) answers, in ``$QA_DIR/garmin.json``, and the app's own sync (Settings › Sync now, or a
key save) reads it. Run it under the same fake clock as the app (libfaketime): "today" is the system date.

    seed.py pre              # 8 weeks of training before the plan (about 13 h a week, the club ride and squad included)
    seed.py done [DUPES]     # every day since the last "done" up to yesterday, as the watch recorded it
    seed.py heat [DAYS]      # a desert forecast: 40-46 °C afternoons, a monsoon storm, a dust storm
    seed.py poor 2027-01-04,2027-01-05   # poor nights the fake Garmin reports
    seed.py mf out.xlsx      # a MacroFactor export with gaps (missing days, a week with nothing, weights missing)

``done`` stores each planned session where the solved week placed it (read from the database), the club ride and the
swim squad, and the duplicates in ``DUPES`` (``2026-12-15`` = that day's run recorded twice, by the watch and the
phone; ``2026-12-16:overlap`` = an indoor ride recorded as two overlapping activities).
"""

from __future__ import annotations

import json
import os
import random
import sys
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

R = random.Random(3553)
TZ = ZoneInfo("America/Phoenix")
QA_DIR = os.environ.get("QA_DIR", "/tmp/qaL3/f")
GARMIN = os.path.join(QA_DIR, "garmin.json")
PLAN_START = date.fromisoformat(os.environ.get("QA_PLAN_START", "2026-12-14"))
TYPE = {"swim": "lap_swimming", "bike": "indoor_cycling", "run": "running", "strength": "strength_training"}


def store():
    from tri_planner.store import Store

    return Store(os.environ["TRI_PLANNER_DB"])


def _load() -> list[dict]:
    return json.load(open(GARMIN)) if os.path.exists(GARMIN) else []


def _save(rows: list[dict]) -> None:
    json.dump(rows, open(GARMIN, "w"), indent=0)


def row(n: int, sport: str, start: datetime, minutes: float, intensity: str = "easy", name=None, type_key=None):
    hr = {"easy": 138, "moderate": 152, "hard": 168}[intensity] + R.randint(-3, 3)
    r = {
        "activityId": n,
        "activityName": name or f"Synthetic {sport}",
        "activityType": {"typeKey": type_key or TYPE.get(sport, "other")},
        "startTimeGMT": start.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "duration": round(minutes * 60.0, 1),
        "averageHR": hr,
        "maxHR": hr + 16,
        "calories": round(minutes * 11),
    }
    if sport == "run":
        r["distance"] = minutes * 60 / (285 if intensity == "easy" else 245) * 1000
    elif sport == "swim":
        r["distance"] = minutes * 60 / 95 * 100
    elif sport == "bike":
        r["distance"] = minutes / 60 * 34000
        r["avgPower"] = {"easy": 205, "moderate": 245, "hard": 285}[intensity] + R.randint(-6, 6)
    return r


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=TZ)


def pre() -> None:
    """Eight weeks before the plan: a fit athlete at about 13 h a week."""
    rows = []
    n = 5_000
    first = PLAN_START - timedelta(weeks=8)
    for week in range(8):
        monday = first + timedelta(weeks=week)
        for day, sport, minutes, hour, intensity, name, key in [
            (0, "run", 50, 5, "easy", "Easy run", None),
            (0, "swim", 50, 12, "moderate", "Pool swim", None),
            (1, "swim", 75, 5, "moderate", "Swim squad", None),
            (1, "bike", 75, 18, "hard", "Trainer intervals", None),
            (2, "run", 60, 5, "hard", "Tempo run", None),
            (2, "strength", 45, 12, "moderate", "Gym", None),
            (3, "swim", 75, 5, "moderate", "Swim squad", None),
            (3, "bike", 60, 18, "easy", "Easy spin", None),
            (4, "run", 45, 5, "easy", "Easy run", None),
            (5, "bike", 180, 6, "hard", "Club ride", "road_biking"),
            (6, "run", 95, 5, "easy", "Long run", None),
            (6, "strength", 40, 14, "moderate", "Gym", None),
        ]:
            n += 1
            rows.append(
                row(n, sport, at(monday + timedelta(days=day), hour), minutes + R.randint(-4, 4), intensity, name, key)
            )
    _save(rows)
    print(f"pre-plan: {len(rows)} activities in {GARMIN}")


def done(dupes: str = "") -> None:
    s = store()
    today = date.today()
    rows = _load()
    last = s.state("qa-seed-done-through")
    day = date.fromisoformat(last) + timedelta(days=1) if last else PLAN_START
    first = day
    extra = {}
    for item in [d for d in dupes.split(",") if d]:
        d, _, kind = item.partition(":")
        extra[date.fromisoformat(d)] = kind or "double"
    n = max([r["activityId"] for r in rows] + [10_000]) + 1
    added = 0
    while day < today:
        monday = day - timedelta(days=day.weekday())
        schedule = s.schedule(monday)
        for p in [p for p in (schedule.placements if schedule else []) if p.day == day.weekday()]:
            begin = p.legs[0].start if p.legs and not p.minutes else p.start
            sport = str(p.session.sport.value)
            if sport == "brick":
                rows.append(
                    row(n, "bike", at(day, begin.hour, begin.minute), p.session.minutes * 0.7, "moderate", "Brick ride")
                )
                n += 1
                b2 = at(day, begin.hour, begin.minute) + timedelta(minutes=p.session.minutes * 0.7 + 3)
                rows.append(row(n, "run", b2, p.session.minutes * 0.3, "moderate", "Brick run"))
            else:
                rows.append(
                    row(
                        n,
                        sport,
                        at(day, begin.hour, begin.minute),
                        p.session.minutes,
                        p.session.intensity.value,
                        p.session.name,
                    )
                )
            n += 1
            added += 1
            kind = extra.get(day)
            if kind == "double" and sport == "run":  # the phone recorded the same run as the watch
                dup = row(
                    n,
                    "run",
                    at(day, begin.hour, begin.minute) + timedelta(seconds=40),
                    p.session.minutes - 1,
                    "easy",
                    "Phone run",
                )
                rows.append(dup)
                n += 1
            if kind == "overlap" and sport == "bike":  # Zwift and the head unit both uploaded
                dup = row(
                    n,
                    "bike",
                    at(day, begin.hour, begin.minute) + timedelta(minutes=5),
                    p.session.minutes + 10,
                    "moderate",
                    "Virtual ride",
                    "virtual_ride",
                )
                rows.append(dup)
                n += 1
        for f in schedule.fixed if schedule else []:
            if f.day == day.weekday() and f.kind.value == "activity":
                name = getattr(f, "name", None) or getattr(f, "label", "") or ""
                if "ride" in str(name).lower() or day.weekday() == 5:
                    rows.append(
                        row(n, "bike", at(day, f.start.hour, f.start.minute), 180, "hard", "Club ride", "road_biking")
                    )
                else:
                    rows.append(row(n, "swim", at(day, f.start.hour, f.start.minute), 75, "moderate", "Swim squad"))
                n += 1
        day += timedelta(days=1)
    _save(rows)
    s.set_state("qa-seed-done-through", (today - timedelta(days=1)).isoformat())
    print(f"recorded {first} to {today - timedelta(days=1)}: {added} sessions; {len(rows)} activities in all")


def heat(days: str = "") -> None:
    """A desert forecast from local midnight today: hot afternoons (40-46 °C), warm mornings, a storm, a dust storm."""
    start = date.today()
    hourly: dict[str, list] = {
        k: []
        for k in (
            "time",
            "temperature_2m",
            "apparent_temperature",
            "precipitation_probability",
            "precipitation",
            "snowfall",
            "wind_speed_10m",
            "weather_code",
        )
    }
    first = datetime.combine(start, time(0), tzinfo=TZ)
    storm_day = start + timedelta(days=2)
    dust_day = start + timedelta(days=4)
    for i in range(16 * 24):
        t = first + timedelta(hours=i)
        h = t.hour
        peak = 46 if (t.date() - start).days in (1, 3, 5) else 42
        # Coolest around 5:00, hottest around 16:00.
        frac = max(0.0, min(1.0, (h - 5) / 11)) if h <= 16 else max(0.0, 1 - (h - 16) / 13)
        temp = round(29 + (peak - 29) * frac, 1)
        code, rain_p, rain, wind = 0, 0, 0.0, 12.0
        if t.date() == storm_day and 15 <= h <= 19:
            code, rain_p, rain, wind = 95, 70, 8.0, 65.0
        if t.date() == dust_day and 13 <= h <= 18:
            code, wind = 3, 75.0
        hourly["time"].append(int(t.timestamp()))
        hourly["temperature_2m"].append(temp)
        hourly["apparent_temperature"].append(round(temp + 2, 1))
        hourly["precipitation_probability"].append(rain_p)
        hourly["precipitation"].append(rain)
        hourly["snowfall"].append(0.0)
        hourly["wind_speed_10m"].append(wind)
        hourly["weather_code"].append(code)
    json.dump(
        {"latitude": 33.0, "longitude": -112.0, "hourly": hourly}, open(os.path.join(QA_DIR, "forecast.json"), "w")
    )
    print("forecast written: hottest", max(hourly["temperature_2m"]), "°C; storm", storm_day, "dust", dust_day)


def poor(days: str) -> None:
    open(os.path.join(QA_DIR, "poor.txt"), "w").write("\n".join(days.split(",")))
    print("poor nights:", days)


def mf(path: str) -> None:
    """A MacroFactor export with the gaps a real one has: days not logged, a week away, weigh-ins skipped."""
    from openpyxl import Workbook

    book = Workbook()
    quick = book.active
    quick.title = "Quick Export"
    quick.append(
        [
            "Date",
            "Expenditure",
            "Trend Weight (kg)",
            "Weight (kg)",
            "Calories (kcal)",
            "Protein (g)",
            "Fat (g)",
            "Carbs (g)",
            "Steps",
            "Alcohol (g)",
            "Fiber (g)",
            "Sodium (mg)",
        ]
    )
    first = PLAN_START - timedelta(weeks=6)
    weight = 68.4
    for i in range((date.today() - first).days):
        d = first + timedelta(days=i)
        weight -= 0.035  # cutting toward race weight
        if d.weekday() == 6 and i % 3 == 0:
            continue  # a Sunday not logged at all
        if first + timedelta(days=21) <= d < first + timedelta(days=28):
            continue  # a week with nothing logged (holidays)
        logged_weight = round(weight + R.uniform(-0.5, 0.5), 1) if d.weekday() in (0, 2, 4) else None
        kcal = 2600 + R.randint(-200, 200) if i % 5 else None  # some days the food log is empty but weight is in
        quick.append(
            [
                datetime.combine(d, time()),
                3400 + R.randint(-150, 150),
                round(weight, 2),
                logged_weight,
                kcal,
                150 if kcal else None,
                70 if kcal else None,
                330 if kcal else None,
                11000,
                0,
                30,
                2600 if kcal else None,
            ]
        )
    book.save(path)
    print("wrote", path)


if __name__ == "__main__":
    cmd, arg = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "")
    {
        "pre": lambda: pre(),
        "done": lambda: done(arg),
        "heat": lambda: heat(arg),
        "poor": lambda: poor(arg),
        "mf": lambda: mf(arg),
    }[cmd]()
