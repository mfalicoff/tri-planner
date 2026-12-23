"""MacroFactor export import, and a generic CSV of workouts for athletes who log lifts elsewhere.

MacroFactor's data export is an ``.xlsx`` workbook. The sheets read here:

- **Quick Export**: one row per day: ``Date``, ``Expenditure``, ``Trend Weight (lb)``, ``Weight (lb)``,
  ``Calories (kcal)``, ``Protein (g)``, ``Fat (g)``, ``Carbs (g)``, ``Steps``, then micronutrients (ignored).
  Stored in ``nutrition_days`` (``health_import``) under the source ``macrofactor``; ``health_import.daily``
  merges it with Apple Health so a day both sent is read once.
- **Workout Log**: one row per set: ``Date``, ``Workout Duration`` (seconds, on every row of the workout),
  ``Workout``, ``Exercise``, ``Set Type``, ``Weight (lb)``, ``Reps``, ``RIR``. Each workout is stored as a
  strength activity (so planned-against-done matches it to the day's strength session and training load counts
  it) with its sets in ``strength_sets``. The export has no time of day, so a workout starts at local noon.
- **Muscle Groups - Sets** and **Muscle Groups - Volume**: one row per day, a column per muscle. The leg
  muscles' sets and volume are stored per day in ``strength_days``. The scheduler reads the sets
  (``leg_sets_done``); training load doesn't (docs/training-science.md, "Training load").
  Without these sheets (and for the CSV), leg sets are counted from exercise names.

Warm-up sets are stored but don't count toward working sets, volume or leg sets counted from exercise names.
Units come from the column headers (``(lb)`` or ``(kg)``, ``(kcal)`` or ``(kJ)``); everything is stored in
metric. A weight column without a unit is ignored in the export and taken as kilograms in the CSV.

Importing replaces, for the days the file covers (first to last date in it), everything earlier imports from the
same source stored for those days: an overlapping export adds nothing twice.

The CSV has a header row with ``date`` and ``exercise``, and optionally ``sets`` (each row is that many sets),
``reps``, ``weight (kg)`` or ``weight (lb)``, ``workout`` (its name) and ``duration`` (minutes). Without a
duration, a workout counts 3 minutes a set, rest included.

When another source (a watch) also recorded a strength activity on a day, ``without_duplicates`` drops as many
imported workouts on that day, so a workout is matched and counted once.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, tzinfo
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import UploadFile

from .activity import Activity
from .health_import import ALL_FIELDS, plausible
from .health_import import ensure_tables as ensure_nutrition_tables
from .store import Store

SOURCE = "macrofactor"
CSV_SOURCE = "workouts-csv"
IMPORTED = (SOURCE, CSV_SOURCE)
TYPE_KEY = "strength_training"
PATH = "/settings/macrofactor/import"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
SECONDS_PER_SET = 180  # a workout without a duration: about 3 minutes a set, rest included
LB = 0.45359237
STATE_KEY = "macrofactor.last_import"

SCHEMA = """
create table if not exists strength_sets (
    source text not null,
    workout_id text not null,
    position integer not null,
    exercise text not null,
    set_type text,
    warmup integer not null,
    weight_kg real,
    reps real,
    rir real,
    primary key (source, workout_id, position)
);
create table if not exists strength_days (
    source text not null,
    day text not null,
    leg_sets real not null,
    leg_volume_kg real,
    primary key (source, day)
);
"""

LEG_MUSCLES = ("quads", "glutes", "hamstrings", "calves", "abductors", "adductors", "tibialis")
# Exercises that train the legs, for leg sets without MacroFactor's muscle-group sheets.
LEG_WORDS = (
    "squat",
    "lunge",
    "leg press",
    "leg extension",
    "leg curl",
    "hamstring",
    "deadlift",
    "rdl",
    "romanian",
    "step up",
    "step-up",
    "split squat",
    "hip thrust",
    "glute",
    "calf",
    "calves",
    "hack",
    "good morning",
    "nordic",
    "abductor",
    "adductor",
    "tibialis",
    "sled",
    "box jump",
    "pistol",
)

ENERGY_UNITS = {"": 1.0, "kcal": 1.0, "cal": 1.0, "kj": 1 / 4.184}
WEIGHT_UNITS = {"kg": 1.0, "kgs": 1.0, "lb": LB, "lbs": LB}
PLAIN_UNITS = {"": 1.0, "g": 1.0, "steps": 1.0}
# Quick Export column (lower case, without its unit) -> (field, units it may come in).
DAILY_COLUMNS = {
    "expenditure": ("expenditure_kcal", ENERGY_UNITS),
    "trend weight": ("trend_weight_kg", WEIGHT_UNITS),
    "weight": ("weight_kg", WEIGHT_UNITS),
    "scale weight": ("weight_kg", WEIGHT_UNITS),
    "calories": ("calories_kcal", ENERGY_UNITS),
    "energy": ("calories_kcal", ENERGY_UNITS),
    "protein": ("protein_g", PLAIN_UNITS),
    "fat": ("fat_g", PLAIN_UNITS),
    "carbs": ("carbohydrate_g", PLAIN_UNITS),
    "carbohydrates": ("carbohydrate_g", PLAIN_UNITS),
    "steps": ("steps", PLAIN_UNITS),
}

_HEADER = re.compile(r"^\s*(.*?)\s*(?:\(([^()]*)\))?\s*$")
_DAY = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})")


class ImportRejected(Exception):
    """The file couldn't be imported. The message is written for the athlete."""


@dataclass(frozen=True)
class StrengthSet:
    exercise: str
    set_type: str | None
    weight_kg: float | None
    reps: float | None
    rir: float | None = None

    @property
    def warmup(self) -> bool:
        return "warm" in (self.set_type or "").lower()

    @property
    def legs(self) -> bool:
        name = self.exercise.lower().replace("_", " ")
        return any(w in name for w in LEG_WORDS)


@dataclass(frozen=True)
class Workout:
    day: date
    name: str
    duration_s: float
    sets: tuple[StrengthSet, ...]

    @property
    def working_sets(self) -> list[StrengthSet]:
        return [s for s in self.sets if not s.warmup]

    @property
    def volume_kg(self) -> float:
        return round(sum((s.weight_kg or 0) * (s.reps or 0) for s in self.working_sets), 1)


@dataclass(frozen=True)
class LegDay:
    """Leg training on one day: working sets (fractional when a muscle-group sheet splits a set) and volume."""

    day: date
    leg_sets: float
    leg_volume_kg: float | None = None
    source: str = SOURCE


@dataclass
class Export:
    """What one file holds. ``first`` and ``last`` are the days it covers; sheets it lacks are None."""

    source: str
    first: date
    last: date
    nutrition: dict[date, dict[str, float]] | None = None
    workouts: list[Workout] | None = None
    legs: dict[date, LegDay] = field(default_factory=dict)


@dataclass(frozen=True)
class LastImport:
    at: datetime
    source: str
    first: date
    last: date
    workouts: int
    days: int
    # Nutrition values skipped: no person can have them (`health_import.plausible`), or their day is after today.
    skipped: int = 0

    def text(self) -> str:
        """ "Last import Feb 14: Jan 1 – Feb 14, 31 workouts", as Settings shows it."""
        first = _short_date(self.first, with_year=self.first.year != self.last.year)
        span = first if self.first == self.last else f"{first} – {_short_date(self.last)}"
        parts = [span]
        if self.workouts or self.days == 0:
            parts.append(f"{self.workouts} workout{'s' if self.workouts != 1 else ''}")
        else:
            parts.append(f"{self.days} day{'s' if self.days != 1 else ''} of nutrition")
        return f"Last import {_short_date(self.at.date())}: {', '.join(parts)}"


def _short_date(d: date, with_year: bool = False) -> str:
    return f"{d:%b} {d.day}" + (f", {d.year}" if with_year else "")


# Reading cells


def _header(value: object) -> tuple[str, str]:
    """``"Trend Weight (lb)"`` -> ``("trend weight", "lb")``."""
    m = _HEADER.match(str(value or ""))
    assert m is not None  # the pattern matches any text
    return re.sub(r"\s+", " ", m[1]).lower(), (m[2] or "").strip().lower()


def _date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and (m := _DAY.match(value)):
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip().replace(",", ""))
        except ValueError:
            return None
    else:
        return None
    return number if number == number and abs(number) != float("inf") and number >= 0 else None


def _text(value: object) -> str:
    return str(value).strip() if value is not None else ""


# The MacroFactor workbook


SHEETS = ("quick export", "workout log", "muscle groups - sets", "muscle groups - volume")


def _sheets(data: bytes) -> dict[str, list[tuple]]:
    """The rows of the sheets read here (the food log, the largest, is never read)."""
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # a damaged or foreign file fails in many ways inside openpyxl
        raise ImportRejected("This file couldn't be opened as an .xlsx workbook.") from e
    try:
        sheets = {}
        for ws in book.worksheets:
            title = re.sub(r"\s+", " ", ws.title).strip().lower()
            if title in SHEETS:
                sheets[title] = list(ws.iter_rows(values_only=True))
        return sheets
    except Exception as e:
        raise ImportRejected("This workbook couldn't be read.") from e
    finally:
        book.close()


def _table(rows: Sequence[tuple]) -> tuple[list[tuple[str, str]], list[tuple]]:
    if not rows:
        return [], []
    return [_header(h) for h in rows[0]], [r for r in rows[1:] if any(c not in (None, "") for c in r)]


def _column(headers: list[tuple[str, str]], *names: str) -> int | None:
    return next((i for i, (name, _) in enumerate(headers) if name in names), None)


def _quick_export(rows: Sequence[tuple]) -> dict[date, dict[str, float]]:
    headers, body = _table(rows)
    day_col = _column(headers, "date")
    if day_col is None:
        raise ImportRejected("The Quick Export sheet has no Date column.")
    columns: dict[int, tuple[str, float]] = {}
    for i, (name, unit) in enumerate(headers):
        if name in DAILY_COLUMNS:
            target, units = DAILY_COLUMNS[name]
            if unit in units and target not in {t for t, _ in columns.values()}:
                columns[i] = (target, units[unit])
    days: dict[date, dict[str, float]] = {}
    for row in body:
        day = _date(row[day_col] if day_col < len(row) else None)
        if day is None:
            continue
        values = {}
        for i, (target, factor) in columns.items():
            number = _number(row[i]) if i < len(row) else None
            if number is not None:
                values[target] = round(number * factor, 2)
        days[day] = values
    return days


def _workout_log(rows: Sequence[tuple]) -> list[Workout]:
    headers, body = _table(rows)
    col = {
        "day": _column(headers, "date"),
        "duration": _column(headers, "workout duration"),
        "workout": _column(headers, "workout"),
        "exercise": _column(headers, "exercise"),
        "type": _column(headers, "set type"),
        "reps": _column(headers, "reps"),
        "rir": _column(headers, "rir"),
    }
    if col["day"] is None or col["exercise"] is None:
        raise ImportRejected("The Workout Log sheet has no Date or Exercise column.")
    weight = next(
        ((i, WEIGHT_UNITS[u]) for i, (name, u) in enumerate(headers) if name == "weight" and u in WEIGHT_UNITS), None
    )

    def cell(row: tuple, key: str) -> object:
        i = col[key]
        return row[i] if i is not None and i < len(row) else None

    groups: list[tuple[tuple, list[StrengthSet]]] = []
    for row in body:
        day = _date(cell(row, "day"))
        exercise = _text(cell(row, "exercise"))
        if day is None or not exercise:
            continue
        key = (day, _text(cell(row, "workout")), _number(cell(row, "duration")))
        kg = None
        if weight is not None and weight[0] < len(row) and (lifted := _number(row[weight[0]])) is not None:
            kg = round(lifted * weight[1], 2)
        set_type = _text(cell(row, "type")) or None
        s = StrengthSet(exercise, set_type, kg, _number(cell(row, "reps")), _number(cell(row, "rir")))
        if groups and groups[-1][0] == key:
            groups[-1][1].append(s)
        else:
            groups.append((key, [s]))
    return [_workout(day, name, seconds, sets) for (day, name, seconds), sets in groups]


def _workout(day: date, name: str, seconds: float | None, sets: list[StrengthSet]) -> Workout:
    if not seconds:
        seconds = SECONDS_PER_SET * max(1, sum(1 for s in sets if not s.warmup))
    return Workout(day, name or "Strength", float(seconds), tuple(sets))


def _muscle_sheet(rows: Sequence[tuple], volume: bool) -> dict[date, float]:
    """Each day's total over the leg muscles' columns (sets, or volume in kg)."""
    headers, body = _table(rows)
    day_col = _column(headers, "date")
    if day_col is None:
        return {}
    legs = []
    for i, (name, unit) in enumerate(headers):
        if name in LEG_MUSCLES:
            if not volume:
                legs.append((i, 1.0))
            elif unit in WEIGHT_UNITS:
                legs.append((i, WEIGHT_UNITS[unit]))
    if not legs:
        return {}
    totals = {}
    for row in body:
        day = _date(row[day_col] if day_col < len(row) else None)
        if day is not None:
            totals[day] = round(sum((_number(row[i]) or 0) * f for i, f in legs if i < len(row)), 2)
    return totals


def _legs_from_names(workouts: Iterable[Workout], source: str) -> dict[date, LegDay]:
    sets: dict[date, float] = defaultdict(float)
    volume: dict[date, float] = defaultdict(float)
    for w in workouts:
        for s in w.working_sets:
            if s.legs:
                sets[w.day] += 1
                volume[w.day] += (s.weight_kg or 0) * (s.reps or 0)
    return {d: LegDay(d, n, round(volume[d], 1), source) for d, n in sets.items()}


def read_export(data: bytes) -> Export:
    sheets = _sheets(data)
    quick = sheets.get("quick export")
    log = sheets.get("workout log")
    sets_sheet = sheets.get("muscle groups - sets")
    volume_sheet = sheets.get("muscle groups - volume")
    if quick is None and log is None and sets_sheet is None:
        raise ImportRejected("This isn't a MacroFactor export: it has no Quick Export or Workout Log sheet.")
    nutrition = _quick_export(quick) if quick is not None else None
    workouts = _workout_log(log) if log is not None else None
    legs: dict[date, LegDay] = {}
    muscle_days: dict[date, float] = {}
    if sets_sheet is not None:
        muscle_days = _muscle_sheet(sets_sheet, volume=False)
        volume = _muscle_sheet(volume_sheet, volume=True) if volume_sheet is not None else {}
        legs = {d: LegDay(d, n, volume.get(d), SOURCE) for d, n in muscle_days.items() if n > 0 or volume.get(d)}
    if workouts:
        # Days the muscle-group sheets don't cover are counted from exercise names.
        for d, leg in _legs_from_names(workouts, SOURCE).items():
            legs.setdefault(d, leg)
    days = [*(nutrition or {}), *(w.day for w in workouts or ()), *muscle_days, *legs]
    if not days:
        raise ImportRejected("The export has no days in it.")
    return Export(SOURCE, min(days), max(days), nutrition, workouts, legs)


# The CSV fallback


def read_csv(data: bytes) -> Export:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ImportRejected("Upload a MacroFactor .xlsx export or a CSV file saved as UTF-8.") from e
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    headers, body = _table([tuple(r) for r in rows])
    col = {key: _column(headers, *names) for key, names in CSV_COLUMNS.items()}
    if col["day"] is None or col["exercise"] is None:
        raise ImportRejected("The CSV needs a header row with at least date and exercise columns.")
    weight = next(
        ((i, WEIGHT_UNITS.get(unit or "kg")) for i, (name, unit) in enumerate(headers) if name == "weight"), None
    )
    if weight is not None and weight[1] is None:
        raise ImportRejected("Give the weight column a unit: weight (kg) or weight (lb).")

    def cell(row: tuple, key: str) -> object:
        i = col[key]
        return row[i] if i is not None and i < len(row) else None

    grouped: dict[tuple[date, str], list[StrengthSet]] = defaultdict(list)
    minutes: dict[tuple[date, str], float] = {}
    for row in body:
        day = _date(cell(row, "day"))
        exercise = _text(cell(row, "exercise"))
        if day is None or not exercise:
            continue
        key = (day, _text(cell(row, "workout")))
        kg = None
        if weight is not None and weight[0] < len(row) and (lifted := _number(row[weight[0]])) is not None:
            kg = round(lifted * weight[1], 2)
        count = int(_number(cell(row, "sets")) or 1)
        reps = _number(cell(row, "reps"))
        grouped[key].extend(StrengthSet(exercise, None, kg, reps) for _ in range(max(1, min(count, 50))))
        if (m := _number(cell(row, "duration"))) is not None:
            minutes[key] = max(minutes.get(key, 0), m)
    if not grouped:
        raise ImportRejected("The CSV has no rows with a date (YYYY-MM-DD) and an exercise.")
    workouts = [
        _workout(day, name, minutes[(day, name)] * 60 if minutes.get((day, name)) else None, sets)
        for (day, name), sets in sorted(grouped.items())
    ]
    days = [w.day for w in workouts]
    return Export(CSV_SOURCE, min(days), max(days), None, workouts, _legs_from_names(workouts, CSV_SOURCE))


CSV_COLUMNS = {
    "day": ("date", "day"),
    "exercise": ("exercise", "exercise name"),
    "sets": ("sets",),
    "reps": ("reps", "repetitions"),
    "workout": ("workout", "workout name"),
    "duration": ("duration", "duration (min)", "minutes"),
}


def read_file(data: bytes) -> Export:
    """An export or a CSV, told apart by content (an .xlsx file is a zip archive)."""
    if not data.strip():
        raise ImportRejected("The file is empty.")
    return read_export(data) if data[:2] == b"PK" else read_csv(data)


# Storage


def ensure_tables(store: Store) -> None:
    ensure_nutrition_tables(store)
    store.db.executescript(SCHEMA)


def workout_id(day: date, n: int) -> str:
    return f"{day.isoformat()}#{n}"


def _workout_ids(export: Export) -> list[str]:
    """Each workout's id, in the file's order: its day and its number that day."""
    per_day: dict[date, int] = defaultdict(int)
    ids = []
    for w in export.workouts or ():
        per_day[w.day] += 1
        ids.append(workout_id(w.day, per_day[w.day]))
    return ids


def save(
    store: Store, export: Export, tz: tzinfo, now: datetime | None = None, today: date | None = None
) -> LastImport:
    """Replace what earlier imports from the same source stored for the days the file covers.

    Nutrition values no person can have (`health_import.plausible`) and, with `today`, days after it are skipped
    and counted.
    """
    now = now or datetime.now().astimezone()
    source, span = export.source, (export.first.isoformat(), export.last.isoformat())
    nutrition_days = skipped = 0
    with store.db:
        if export.nutrition is not None:
            store.db.execute("delete from nutrition_days where source = ? and day between ? and ?", (source, *span))
            for day, sent in sorted(export.nutrition.items()):
                if today is not None and day > today:
                    skipped += len(sent)
                    continue
                values = {f: v for f, v in sent.items() if plausible(f, v)}
                skipped += len(sent) - len(values)
                if not values:
                    continue
                nutrition_days += 1
                store.db.execute(
                    f"insert into nutrition_days (source, day, {', '.join(ALL_FIELDS)}, updated_at) "
                    f"values (?, ?, {', '.join('?' for _ in ALL_FIELDS)}, ?)",
                    (source, day.isoformat(), *(values.get(f) for f in ALL_FIELDS), now.isoformat()),
                )
            if today is not None:  # days after today an earlier import stored
                store.db.execute("delete from nutrition_days where source = ? and day > ?", (source, today.isoformat()))
        if export.workouts is not None:
            # A workout the file has again is updated below, not deleted: what the athlete added to it (a link to a
            # session, its effort and note) would go with it.
            store.db.execute(
                "delete from activities where source = ? and substr(source_id, 1, 10) between ? and ? "
                "and source_id not in (select value from json_each(?))",
                (source, *span, json.dumps(_workout_ids(export))),
            )
            store.db.execute(
                "delete from strength_sets where source = ? and substr(workout_id, 1, 10) between ? and ?",
                (source, *span),
            )
        if export.workouts is not None or export.legs:
            store.db.execute("delete from strength_days where source = ? and day between ? and ?", (source, *span))
            for leg in export.legs.values():
                store.db.execute(
                    "insert into strength_days (source, day, leg_sets, leg_volume_kg) values (?, ?, ?, ?)",
                    (source, leg.day.isoformat(), leg.leg_sets, leg.leg_volume_kg),
                )
    for w, wid in zip(export.workouts or (), _workout_ids(export), strict=True):
        store.save_activity(
            Activity(
                source=source,
                source_id=wid,
                sport="strength",
                type_key=TYPE_KEY,
                name=w.name,
                start=datetime.combine(w.day, time(12), tz),
                duration_s=w.duration_s,
            )
        )
        with store.db:
            store.db.executemany(
                "insert into strength_sets (source, workout_id, position, exercise, set_type, warmup, weight_kg, "
                "reps, rir) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (source, wid, i, s.exercise, s.set_type, int(s.warmup), s.weight_kg, s.reps, s.rir)
                    for i, s in enumerate(w.sets)
                ],
            )
    last = LastImport(now, source, export.first, export.last, len(export.workouts or ()), nutrition_days, skipped)
    store.set_state(
        STATE_KEY,
        json.dumps(
            {
                "at": now.isoformat(),
                "source": source,
                "first": export.first.isoformat(),
                "last": export.last.isoformat(),
                "workouts": last.workouts,
                "days": nutrition_days,
                "skipped": skipped,
            }
        ),
    )
    return last


def last_import(store: Store) -> LastImport | None:
    value = store.state(STATE_KEY)
    if not value:
        return None
    d = json.loads(value)
    return LastImport(
        datetime.fromisoformat(d["at"]),
        d["source"],
        date.fromisoformat(d["first"]),
        date.fromisoformat(d["last"]),
        d["workouts"],
        d["days"],
        d.get("skipped", 0),
    )


def workout_sets(store: Store, source: str, source_id: str) -> list[StrengthSet]:
    rows = store.db.execute(
        "select exercise, set_type, weight_kg, reps, rir from strength_sets "
        "where source = ? and workout_id = ? order by position",
        (source, source_id),
    )
    return [StrengthSet(*r) for r in rows]


def leg_days(store: Store) -> dict[date, LegDay]:
    """Leg sets and volume per day, one source per day (MacroFactor's own figures first)."""
    rank = {s: i for i, s in enumerate(IMPORTED)}
    rows = store.db.execute("select source, day, leg_sets, leg_volume_kg from strength_days")
    days: dict[date, LegDay] = {}
    for source, day, sets, volume in sorted(rows, key=lambda r: rank.get(r[0], len(rank)), reverse=True):
        d = date.fromisoformat(day)
        days[d] = LegDay(d, sets, volume, source)
    return dict(sorted(days.items()))


def leg_sets_done(store: Store, first: date, last: date) -> dict[date, float]:
    """The working leg sets of each day from ``first`` to ``last`` with imported strength, 0 when none was for the
    legs. A day without an import isn't there: nothing is known about it."""
    if not store.db.execute("select 1 from sqlite_master where name = 'strength_days'").fetchone():
        return {}  # nothing was ever imported
    rows = store.db.execute(
        "select distinct substr(workout_id, 1, 10) from strength_sets where substr(workout_id, 1, 10) between ? and ?",
        (first.isoformat(), last.isoformat()),
    )
    days = {date.fromisoformat(day): 0.0 for (day,) in rows}
    days.update({d: leg.leg_sets for d, leg in leg_days(store).items() if first <= d <= last})
    return dict(sorted(days.items()))


def without_duplicates(activities: Sequence[Activity], tz: tzinfo) -> list[Activity]:
    """Drop imported workouts on days where another source (a watch) recorded as many strength activities.

    The watch's record has the real start time and heart rate; the import's sets stay in ``strength_sets``.
    """
    timed: dict[date, int] = defaultdict(int)
    for a in activities:
        if a.sport == "strength" and a.source not in IMPORTED:
            timed[a.local_start(tz).date()] += 1
    if not timed:
        return list(activities)
    kept = []
    for a in activities:
        day = a.local_start(tz).date()
        if a.sport == "strength" and a.source in IMPORTED and timed.get(day, 0) > 0:
            timed[day] -= 1
            continue
        kept.append(a)
    return kept


# The upload


@dataclass(frozen=True)
class UploadStatus:
    """What Settings shows in the MacroFactor block."""

    last: LastImport | None
    imported: bool = False
    error: str | None = None


def status(store: Store, request: Request) -> UploadStatus:
    error = request.query_params.get("macrofactor_error")
    return UploadStatus(last_import(store), request.query_params.get("macrofactor") == "imported", error)


async def _read_upload(upload: UploadFile) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while chunk := await upload.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            raise ImportRejected("The file is too large (over 50 MB).")
        chunks.append(chunk)
    return b"".join(chunks)


def install(app: FastAPI, store: Store, today: Callable[[], date]) -> None:
    """Create the tables and add the upload, ``POST /settings/macrofactor/import``."""
    ensure_tables(store)

    def back(query: str) -> RedirectResponse:
        return RedirectResponse(f"/settings/connections/macrofactor?{query}", status_code=303)

    @app.post(PATH)
    async def upload(request: Request) -> RedirectResponse:
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_UPLOAD_BYTES + 64 * 1024:
            return back("macrofactor_error=" + quote("The file is too large (over 50 MB)."))
        from .service import adapt_after_sync, recent_leg_sets, replan_leg_sets

        legs = recent_leg_sets(store, today())
        form = await request.form()
        file = form.get("file")
        try:
            if not isinstance(file, UploadFile):
                raise ImportRejected("Choose a file to upload.")
            export = read_file(await _read_upload(file))
            save(store, export, store.settings().zone(), today=today())
        except ImportRejected as e:
            return back("macrofactor_error=" + quote(str(e)[:200]))
        adapt_after_sync(store, today(), request.app.state.jobs.now())
        replan_leg_sets(store, legs, today(), request.app.state.jobs.now())
        return back("macrofactor=imported")
