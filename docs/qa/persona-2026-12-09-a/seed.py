"""Seed a throwaway Tri Planner instance with a synthetic athlete's history, for the persona QA run.

Everything here is invented: no real activities, health data, places or keys. It stands in for the Garmin sync
(which needs a real key and the network): it stores activities and daily health the way the sync does, then runs
the same step the sync runs afterwards (``adapt_after_sync``).

    export TRI_PLANNER_DB=/tmp/qa/tri.db
    uv run python docs/qa/persona-2026-12-09-a/seed.py pre          # on the plan's first Monday
    uv run python docs/qa/persona-2026-12-09-a/seed.py sync         # later: every day since the last sync, as done
    uv run python docs/qa/persona-2026-12-09-a/seed.py forecast     # a stubbed snowy forecast, then the re-plan
    uv run python docs/qa/persona-2026-12-09-a/seed.py macrofactor out.xlsx

Run it under the same fake clock as the app (libfaketime): "today" is the system date.

``pre``: 8 weeks of training before the plan, two hockey games a week, and daily health.
``sync``: every day since the last sync as the watch recorded it: the plan's sessions where they were placed, with the
misses in ``SCENARIO``, hockey, and health with poor nights on the dates in ``POOR_NIGHTS``.
``forecast``: a stubbed forecast (no network) with a cold, snowy stretch, then the evening re-plan.
``macrofactor``: writes a synthetic MacroFactor export (daily nutrition and three strength workouts a week) to
upload through Settings.
"""

from __future__ import annotations

import os
import random
import sys
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from tri_planner import forecast_replan

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tests"))

R = random.Random(355)
TZ = ZoneInfo(os.environ.get("QA_TZ", "America/Toronto"))
PLAN_START = date.fromisoformat(os.environ.get("QA_PLAN_START", "2026-11-02"))

TYPE_KEYS = {"swim": "lap_swimming", "bike": "indoor_cycling", "run": "running", "strength": "strength_training"}


def store():
    from tri_planner.store import Store

    return Store(os.environ["TRI_PLANNER_DB"])


def activity(n: int, sport: str, start: datetime, minutes: float, intensity: str = "easy", name: str | None = None):
    from tri_planner.activity import Activity

    hr = {"easy": 132, "moderate": 148, "hard": 162}[intensity] + R.randint(-4, 4)
    distance = None
    power = None
    if sport == "run":
        distance = minutes * 60 / (330 if intensity == "easy" else 295) * 1000
    elif sport == "swim":
        distance = minutes * 60 / 130 * 100
    elif sport == "bike":
        power = {"easy": 150, "moderate": 185, "hard": 215}[intensity] + R.randint(-8, 8)
        distance = minutes / 60 * 30000
    return Activity(
        source="garmin",
        source_id=f"qa-{n}",
        sport=sport if sport in TYPE_KEYS else "other",
        type_key=TYPE_KEYS.get(sport, "ice_hockey"),
        name=name,
        start=start.astimezone(UTC),
        duration_s=minutes * 60,
        distance_m=distance,
        avg_hr=hr,
        max_hr=hr + 18,
        avg_power=power,
        calories=minutes * 9,
    )


POOR_NIGHTS = {date(2026, 11, 20), date(2026, 11, 21), date(2026, 11, 22), date(2026, 12, 6), date(2026, 12, 7)} | {
    date.fromisoformat(d) for d in os.environ.get("QA_POOR", "").split(",") if d
}


def _health(s, first: date, last: date) -> None:
    from tri_planner.store import HealthDay

    day = first
    while day <= last:
        poor = day in POOR_NIGHTS
        s.save_health(
            HealthDay(
                source="garmin",
                day=day,
                hrv_ms=(44 if poor else 66) + R.uniform(-3, 3),
                sleep_seconds=int((5.3 if poor else 7.6) * 3600 + R.randint(-900, 900)),
                sleep_score=48 if poor else 80 + R.randint(-5, 5),
                resting_hr=(59 if poor else 49) + R.randint(-1, 1),
                body_battery_high=40 if poor else 85 + R.randint(-5, 5),
                body_battery_low=8 if poor else 25,
                stress_avg=45 if poor else 28,
                steps=9000 + R.randint(-2000, 2000),
            )
        )
        day += timedelta(days=1)


def _after_sync(s, first: date) -> None:
    """What the Garmin sync does once it has stored everything."""
    from tri_planner import readiness
    from tri_planner.service import adapt_after_sync

    today = date.today()
    readiness.refresh(s, first, today)
    adapt_after_sync(s, today)


def pre() -> None:
    """Eight weeks of training before the plan starts (about 6 h a week), hockey twice a week, and daily health."""
    s = store()
    today = date.today()
    n = 0
    first = today - timedelta(weeks=8)
    for week in range(8, 0, -1):
        monday = today - timedelta(weeks=week)
        for day, sport, minutes, hour in [
            (0, "swim", 40, 6),
            (2, "bike", 60, 18),
            (3, "run", 40, 6),
            (5, "bike", 90, 9),
            (6, "run", 70, 8),
        ]:
            n += 1
            start = datetime.combine(monday + timedelta(days=day), time(hour), tzinfo=TZ)
            s.save_activity(activity(n, sport, start, minutes + R.randint(-5, 5)))
        for day, hour in [(1, 20), (R.choice([3, 4, 6]), 21)]:
            n += 1
            start = datetime.combine(monday + timedelta(days=day), time(hour, 30), tzinfo=TZ)
            s.save_activity(activity(n, "hockey", start, 70, "hard", "Hockey"))
    _health(s, first, today)
    _after_sync(s, first)
    print(f"pre-plan: {n} activities")


# What happens in each plan week, by its Monday: sessions skipped (by name, or "hard" for every hard one), sessions
# cut short, and extra unplanned activities (day, sport, minutes, hour).
SCENARIO = {
    date(2026, 11, 2): {"skip": set(), "short": set(), "extra": []},
    date(2026, 11, 9): {"skip": {"Long ride"}, "short": {"Long run"}, "extra": []},
    date(2026, 11, 16): {"skip": {"hard"}, "short": set(), "extra": []},
    date(2026, 11, 23): {"skip": set(), "short": set(), "extra": [(5, "run", 50, 11)]},
    date(2026, 11, 30): {"skip": {"Endurance swim"}, "short": set(), "extra": []},
}


def sync() -> None:
    """Every day from the last sync up to yesterday as the watch recorded it: the plan's sessions where they were
    placed, with the misses in ``SCENARIO``, the other activities, and health up to last night. The last synced day
    is kept in the database's own state, as the Garmin sync keeps its own."""
    s = store()
    today = date.today()
    last = s.state("qa-seed-synced-through")
    day = date.fromisoformat(last) + timedelta(days=1) if last else PLAN_START
    first = day
    done = skipped = 0
    n = int(day.strftime("%Y%m%d")) * 1000
    while day < today:
        monday = day - timedelta(days=day.weekday())
        schedule = s.schedule(monday)
        plan = SCENARIO.get(monday, {"skip": set(), "short": set(), "extra": []})
        for p in [p for p in (schedule.placements if schedule else []) if p.day == day.weekday()]:
            name = p.session.name
            if name in plan["skip"] or ("hard" in plan["skip"] and p.session.hard):
                skipped += 1
                continue
            minutes = round(p.session.minutes * (0.55 if name in plan["short"] else 1))
            begin = p.legs[0].start if p.legs and not p.minutes else p.start
            n += 1
            start = datetime.combine(day, begin, tzinfo=TZ)
            s.save_activity(activity(n, str(p.session.sport.value), start, minutes, p.session.intensity.value, name))
            done += 1
        for f in schedule.fixed if schedule else []:
            if f.day == day.weekday() and f.kind.value == "activity":
                n += 1
                s.save_activity(activity(n, "hockey", datetime.combine(day, f.start, tzinfo=TZ), 70, "hard", "Hockey"))
        for weekday, sport, minutes, hour in plan["extra"]:
            if weekday == day.weekday():
                n += 1
                start = datetime.combine(day, time(hour), tzinfo=TZ)
                s.save_activity(activity(n, sport, start, minutes, "moderate", "Unplanned run with friends"))
        day += timedelta(days=1)
    s.set_state("qa-seed-synced-through", (today - timedelta(days=1)).isoformat())
    _health(s, first, today)
    _after_sync(s, first)
    print(f"synced {first} to {today - timedelta(days=1)}: {done} done, {skipped} skipped")


def forecast() -> None:
    from forecasts import FREEZING_RAIN, HEAVY_SNOW, forecast_json

    from tri_planner import weather
    from tri_planner.settings import Location

    s = store()
    settings = s.settings()
    if settings.location is None:
        # An invented place: the stub below never sends the coordinates anywhere.
        s.save_settings(settings.model_copy(update={"location": Location(name="Testville", latitude=10, longitude=20)}))
    cold = {
        date.today() + timedelta(days=2): HEAVY_SNOW,
        date.today() + timedelta(days=3): HEAVY_SNOW,
        (date.today() + timedelta(days=4), 7): FREEZING_RAIN,
        (date.today() + timedelta(days=4), 8): FREEZING_RAIN,
        date.today() + timedelta(days=6): HEAVY_SNOW,
    }
    if os.environ.get("QA_BAD"):
        # QA_BAD="5:snow,4:freezing:7" -> days from today, what, and optionally one hour
        kinds = {"snow": HEAVY_SNOW, "freezing": FREEZING_RAIN}
        cold = {}
        for item in os.environ["QA_BAD"].split(","):
            parts = item.split(":")
            day = date.today() + timedelta(days=int(parts[0]))
            cold[(day, int(parts[2])) if len(parts) > 2 else day] = kinds[parts[1]]
    data = forecast_json(date.today(), tz="America/Toronto", bad=cold)
    weather.refresh(s, lambda lat, lon: data)
    print("re-planned:", forecast_replan.evening_replan(s, date.today()))


def macrofactor(path: str) -> None:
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
    log = book.create_sheet("Workout Log")
    log.append(
        [
            "Date",
            "Workout Duration",
            "Workout",
            "Exercise",
            "Exercise Base Weight (kg)",
            "Set Type",
            "Weight (kg)",
            "Reps",
            "RIR",
            "Duration",
            "Distance short (m)",
            "Distance long (km)",
        ]
    )
    first = PLAN_START - timedelta(weeks=8)
    weight = 75.5
    for i in range((date.today() - first).days):
        d = first + timedelta(days=i)
        weight -= 0.02
        low = (date.today() - d).days <= 10  # a stressful fortnight: eating far under expenditure
        kcal = 1900 if low else 2700 + R.randint(-150, 150)
        quick.append(
            [
                datetime.combine(d, time()),
                2950 + R.randint(-100, 100),
                round(weight, 1),
                round(weight + R.uniform(-0.6, 0.6), 1),
                kcal,
                130 if low else 150,
                70,
                190 if low else 340,
                9000,
                0,
                30,
                2200,
            ]
        )
        if d.weekday() in (0, 3, 6):
            name = "Full body"
            for exercise, kg, reps in [("Back Squat", 80, 6), ("Romanian Deadlift", 70, 8), ("Bench Press", 60, 8)]:
                for _ in range(3):
                    log.append([d.isoformat(), 3300, name, exercise, 20, "Standard Set", kg, reps, 2, None, None, None])
    book.save(path)
    print("wrote", path)


if __name__ == "__main__":
    {"pre": pre, "sync": sync, "forecast": forecast}.get(sys.argv[1], lambda: macrofactor(sys.argv[2]))()
