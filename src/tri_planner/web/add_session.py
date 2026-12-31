"""Add a session on top of the plan (docs/design/screens/week-add-session.html): the Week page's dialog, a sheet on a
phone, and the form it posts. The rules are `planning/added.py`'s.

The dialog is one form that the page draws again after each choice (`?add=`): the day and start, the sport, the
length, and either the library's workouts at that length or the builder's steps (`build=1`). Each control that
changes what is listed is a button named ``go`` (`_apply`): without a script the page loads again with the dialog
open, and `static/week-add.js` swaps only the dialog, keeping what is pressed or typed meanwhile: a new kind of press
that moves the builder's rows needs a line in its `row`. **Add session** posts the same fields (`read`).

`State` is what the fields say, made to fit: a start inside the day's free time (`added.free_spans`), a length that
ends inside it. `context` is what the template shows of it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time

from ..core.settings import Settings, Window
from ..core.wording import format_clock
from ..planning import added
from ..planning.added import SPORTS, STEP_MINUTES, Added, BuiltStep
from ..planning.options import day_light
from ..planning.races import RaceEffort
from ..planning.sessions import STRENGTH_PREFIX, Intensity, Sport, Week
from ..planning.week_types import Schedule, clock
from ..planning.workouts import Target, describe, duration_text, summary, target_text, workout
from .words import DAY_FULL_NAMES

SPORT_WORDS = {Sport.RUN: "Run", Sport.BIKE: "Bike", Sport.SWIM: "Swim", Sport.STRENGTH: "Strength"}
BUILD_WORDS = {Sport.RUN: "run", Sport.BIKE: "ride", Sport.SWIM: "swim"}
# The builder opens with a warm-up, four repeats and a cool-down, in minutes (a swim's in metres, rests in seconds).
FIRST_STEPS = {
    Sport.RUN: (
        BuiltStep(amount=10, zone=2),
        BuiltStep(amount=4, zone=4, repeats=4, rest=2),
        BuiltStep(amount=10, zone=2),
    ),
    Sport.BIKE: (
        BuiltStep(amount=10, zone=2),
        BuiltStep(amount=5, zone=4, repeats=4, rest=3),
        BuiltStep(amount=10, zone=2),
    ),
    Sport.SWIM: (
        BuiltStep(amount=300, zone=2),
        BuiltStep(amount=100, zone=4, repeats=6, rest=20),
        BuiltStep(amount=200, zone=1),
    ),
}
NEW_STEP = {Sport.RUN: BuiltStep(amount=10, zone=2), Sport.BIKE: BuiltStep(amount=10, zone=2)}
NEW_STEP[Sport.SWIM] = BuiltStep(amount=200, zone=2)
NEW_REPEATS = {
    Sport.RUN: BuiltStep(amount=3, zone=4, repeats=4, rest=2),
    Sport.BIKE: BuiltStep(amount=4, zone=4, repeats=4, rest=3),
    Sport.SWIM: BuiltStep(amount=100, zone=4, repeats=4, rest=20),
}


@dataclass
class State:
    day: int
    start: int
    sport: Sport = Sport.RUN
    minutes: int = added.USUAL
    workout: str = ""
    build: bool = False
    name: str = ""
    steps: list[BuiltStep] = field(default_factory=list)


def _int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _clock(text: str) -> int | None:
    hours, _, minutes = text.partition(":")
    if hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60:
        return int(hours) * 60 + int(minutes)
    return None


def _many(params, name: str) -> list[str]:
    return list(params.getlist(name)) if hasattr(params, "getlist") else []


def _steps(params) -> list[BuiltStep]:
    """The builder's rows as posted: for each row its amount ``a``, zone ``z``, repeats ``n``, rest ``b`` and the
    rest's zone ``y``. A row that makes no step (an empty or absurd number) is given the least it can be."""
    cols = [_many(params, k) for k in ("a", "z", "n", "b", "y")]
    out = []
    for a, z, n, b, y in zip(*cols, strict=False):
        out.append(
            BuiltStep(
                amount=min(max(_int(a, 1), 1), 10000),
                zone=min(max(_int(z, 2), 1), 5),
                repeats=min(max(_int(n, 1), 1), added.MOST_REPEATS),
                rest=min(max(_int(b, 0), 0), 10000),
                rest_zone=min(max(_int(y, 1), 1), 5),
            )
        )
    return out[: added.MOST_STEPS]


def parse(params) -> State | None:
    """What the dialog's fields say, before it is made to fit the day; None when ``add`` names no day."""
    day, _, at = str(params.get("add") or "").partition("@")
    if day not in ("0", "1", "2", "3", "4", "5", "6"):
        return None
    start = _clock(at)
    sport = next((s for s in SPORTS if s.value == params.get("sport")), Sport.RUN)
    return State(
        day=int(day),
        start=start if start is not None else -1,
        sport=sport,
        minutes=_int(params.get("minutes"), added.USUAL),
        workout=str(params.get("workout") or ""),
        build=params.get("build") == "1" and sport in FIRST_STEPS,
        name=str(params.get("name") or "").strip()[:80],
        steps=_steps(params),
    )


def _apply(s: State, go: str) -> None:
    """One press of a control of the dialog."""
    what, _, arg = go.partition(":")
    if what == "sport":
        was = s.sport
        s.sport = next((x for x in SPORTS if x.value == arg), s.sport)
        if s.sport is not was:
            s.workout, s.steps, s.name = "", [], ""
            s.build = s.build and s.sport in FIRST_STEPS
    elif what == "start":
        s.start += _int(arg, 0)
    elif what == "len":
        s.minutes += _int(arg, 0)
    elif what == "build":
        s.build = s.sport in FIRST_STEPS
    elif what == "list":
        s.build = False
    elif what == "step" and len(s.steps) < added.MOST_STEPS:
        s.steps.append(NEW_STEP[s.sport])
    elif what == "reps" and len(s.steps) < added.MOST_STEPS:
        s.steps.append(NEW_REPEATS[s.sport])
    elif what == "rm" and arg.isdigit() and int(arg) < len(s.steps) and len(s.steps) > 1:
        del s.steps[int(arg)]
    elif what == "n":
        index, _, by = arg.partition(":")
        if index.isdigit() and int(index) < len(s.steps):
            step = s.steps[int(index)]
            count = min(max(step.repeats + _int(by, 0), 2), added.MOST_REPEATS)
            s.steps[int(index)] = step.model_copy(update={"repeats": count})


def _first_steps(sport: Sport, minutes: int) -> list[BuiltStep]:
    """The steps the builder opens with: a run's or a ride's cool-down takes what is left of the length picked."""
    steps = list(FIRST_STEPS[sport])
    if sport is not Sport.SWIM:
        before = sum(s.amount * s.repeats + s.rest * (s.repeats - 1) for s in steps[:-1])
        steps[-1] = steps[-1].model_copy(update={"amount": max(5, minutes - before)})
    return steps


def _default_name(sport: Sport, steps: list[BuiltStep]) -> str:
    reps = next((s for s in steps if s.repeats > 1), None)
    if reps is None:
        return f"My {BUILD_WORDS[sport]}"
    unit = "m" if sport is Sport.SWIM else "min"
    words = added.ZONE_WORDS[reps.zone]
    return f"{reps.repeats} × {reps.amount} {unit} {'at ' if reps.zone in (3, 4) else ''}{words}"


def fit(s: State, spans: list[tuple[int, int]], settings: Settings) -> tuple[int, int] | None:
    """Make the state fit the day's free time: its start inside a free stretch, on a quarter hour, and its length
    ending inside it. The stretch it is in, or None when the day has no free time."""
    if not spans:
        return None
    if s.start < 0:
        s.start = spans[0][0]
    s.start = -(-s.start // STEP_MINUTES) * STEP_MINUTES
    span = added.span_at(spans, s.start)
    if span is None:
        # The nearest free stretch: a press of "earlier" or "later" past the edge of one stays in it.
        span = min(spans, key=lambda x: min(abs(x[0] - s.start), abs(x[1] - s.start)))
        s.start = span[0] if s.start < span[0] else span[1] - added.SHORTEST
        s.start = max(span[0], s.start // STEP_MINUTES * STEP_MINUTES)
    first = -(-span[0] // STEP_MINUTES) * STEP_MINUTES
    s.start = max(s.start, first) if first + added.SHORTEST <= span[1] else span[0]
    if s.build:
        if not s.steps:
            s.steps = _first_steps(s.sport, s.minutes)
        s.minutes = added.built_minutes(s.sport, s.steps, settings.swim_css_s_per_100m, settings.pool)
        s.name = s.name or _default_name(s.sport, s.steps)
        return span
    room = (span[1] - s.start) // STEP_MINUTES * STEP_MINUTES
    if room < added.SHORTEST:
        s.start = max(span[0], span[1] - added.SHORTEST)
        room = span[1] - s.start
    s.minutes = max(added.SHORTEST, min(s.minutes // STEP_MINUTES * STEP_MINUTES, room, added.LONGEST))
    names = [n for n, _ in added.offered(s.sport, s.minutes)]
    if s.workout not in names:
        s.workout = names[0]
    return span


def _span_words(at: int, end: int) -> str:
    return f"{format_clock(clock(at))}–{format_clock(clock(end))}"


def _hard_note(schedule: Schedule, day: int, intensity: Intensity) -> dict | None:
    """What a hard workout costs beside a hard day: the plan doesn't refuse it, it says so."""
    if intensity is not Intensity.HARD:
        return None
    found = added.hard_beside(schedule, day)
    if found is None:
        return None
    on, name, what = found
    if on == day:
        return {
            "lead": f"{DAY_FULL_NAMES[day]} already has {name}, {what}.",
            "rest": "That makes two hard sessions in a day.",
        }
    return {"lead": f"{DAY_FULL_NAMES[on]} has {name}, {what}.", "rest": "That makes two hard days in a row."}


def _label(name: str) -> str:
    return name.removeprefix(STRENGTH_PREFIX).capitalize() if name.startswith(STRENGTH_PREFIX) else name


def _zones(sport: Sport, settings: Settings) -> list[tuple[int, str]]:
    effort = RaceEffort()
    return [(z, f"Zone {z} · {target_text(sport, Target(z, z), settings, effort)}") for z in range(1, 6)]


def context(
    settings: Settings, week: Week, schedule: Schedule, windows: list[list[Window]], first_open: int, opens: int, params
) -> dict | None:
    """The dialog as the page shows it, or None when ``?add=`` opens none (no such day, or one that is over)."""
    s = parse(params)
    if s is None or s.day < first_open:
        return None
    _apply(s, str(params.get("go") or ""))
    spans = added.free_spans(windows[s.day], schedule, s.day, opens if s.day == first_open else 0)
    span = fit(s, spans, settings)
    monday = week.start.isoformat()
    day = week.start.fromordinal(week.start.toordinal() + s.day)
    out: dict = {
        "day": s.day,
        "date": f"{DAY_FULL_NAMES[s.day]}, {day.strftime('%B')} {day.day}",
        "close": f"/week/{monday}?on={s.day}",
        "action": f"/week/{monday}",
        "post": f"/week/{monday}/added",
        "error": None,
        "free": span is not None,
        "sports": [{"value": x.value, "name": SPORT_WORDS[x], "on": x is s.sport} for x in SPORTS],
        "sport": s.sport.value,
        "can_build": s.sport in FIRST_STEPS,
    }
    if span is None:
        return out
    end = s.start + s.minutes
    fits = end <= span[1]
    out |= {
        "add": f"{s.day}@{s.start // 60}:{s.start % 60:02d}",
        "at": s.start,
        "minutes": s.minutes,
        "start": format_clock(clock(s.start)),
        "length": duration_text(s.minutes * 60),
        "times": _span_words(s.start, min(end, 24 * 60 - 1)),
        "free_from": format_clock(clock(span[0])),
        "free_to": format_clock(clock(min(span[1], 24 * 60 - 1))),
        "free_until": format_clock(clock(span[1])),
        "fits": fits,
        "over": end - span[1] if not fits else 0,
        "earlier": s.start - STEP_MINUTES >= span[0],
        "later": s.start + STEP_MINUTES + (added.SHORTEST if s.build else s.minutes) <= span[1],
        "build": s.build,
    }
    css, pool = settings.swim_css_s_per_100m, settings.pool
    if s.build:
        w = added.built(s.sport, s.steps, css, pool)
        shown = describe(w, s.sport, settings)
        intensity = added.built_intensity(w)
        zones = added.zone_minutes(w)
        top = max((z for z in (3, 4, 5) if zones[z] >= 1), default=None)
        swim = s.sport is Sport.SWIM
        rows = []
        for i, st in enumerate(s.steps):
            single = st.repeats == 1
            if single and i == 0 and len(s.steps) > 1:
                name = "Warm-up"
            elif single and i == len(s.steps) - 1 and len(s.steps) > 1:
                name = "Cool-down"
            else:
                name = "Step" if single else "Repeats"
            rows.append({"name": name, "step": st, "single": single, "index": i})
        out |= {
            "name": s.name,
            "noun": BUILD_WORDS[s.sport],
            "rows": rows,
            "unit": "m" if swim else "min",
            "rest_unit": "s" if swim else "min",
            "swim": swim,
            "zones": _zones(s.sport, settings),
            "profile": [{"zone": b.zone, "work": b.work, "flex": max(1, round(b.seconds / 30))} for b in shown.profile],
            "profile_words": shown.summary,
            "intensity": intensity.value,
            "zone_line": f"{round(zones[top])} min in zone {top}" if top else "",
            "can_remove": len(s.steps) > 1,
            "can_grow": len(s.steps) < added.MOST_STEPS,
            "hard": _hard_note(schedule, s.day, intensity),
        }
        return out
    choices = []
    for name, intensity in added.offered(s.sport, s.minutes):
        w = workout(name, s.sport, intensity, s.minutes, css, pool=pool)
        choices.append(
            {
                "value": name,
                "name": _label(name),
                "intensity": intensity.value,
                "summary": summary(w, settings),
                "on": name == s.workout,
            }
        )
    picked = next((i for n, i in added.offered(s.sport, s.minutes) if n == s.workout), Intensity.EASY)
    out |= {
        "choices": choices,
        "shorter": s.minutes - STEP_MINUTES >= added.SHORTEST,
        "longer": s.minutes + STEP_MINUTES <= min(added.LONGEST, span[1] - s.start),
        "hard": _hard_note(schedule, s.day, picked),
    }
    return out


def read(
    settings: Settings,
    week: Week,
    schedule: Schedule,
    windows: list[list[Window]],
    first_open: int,
    opens: int,
    form,
    taken: list[Added],
) -> Added:
    """The session the posted dialog asks for, or ValueError with why it can't be added, in plain words."""
    s = parse(form)
    if s is None or s.day < first_open:
        raise ValueError("That day is over: a session can be added from today on.")
    spans = added.free_spans(windows[s.day], schedule, s.day, opens if s.day == first_open else 0)
    asked, length, picked = s.start, s.minutes, s.workout
    span = fit(s, spans, settings)
    if span is None or (asked >= 0 and asked != s.start):
        raise ValueError("That time isn't free any more: pick a free time in one of the day's training windows.")
    if not s.build and s.minutes != length:
        raise ValueError(f"Only {span[1] - s.start} min are free from {format_clock(clock(s.start))}: make it shorter.")
    if not s.build and s.workout != picked:
        raise ValueError("Pick a workout.")
    if why := added.refusal(spans, s.start, s.minutes):
        raise ValueError(why)
    light = day_light(settings, week.start, s.day)
    base = {
        "id": added.new_id(taken),
        "weekday": s.day,
        "start": time(s.start // 60, s.start % 60),
        "minutes": s.minutes,
        "sport": s.sport,
        "indoor": added.indoors(s.sport, s.start, s.minutes, light),
    }
    if s.build:
        w = added.built(s.sport, s.steps, settings.swim_css_s_per_100m, settings.pool)
        return Added(**base, name=s.name, intensity=added.built_intensity(w), steps=s.steps)
    intensity = next((i for n, i in added.offered(s.sport, s.minutes) if n == s.workout), None)
    if intensity is None:
        raise ValueError("Pick a workout.")
    return Added(**base, name=s.workout, intensity=intensity)


def free_by_day(schedule: Schedule, windows: list[list[Window]], first_open: int, opens: int) -> dict[int, str]:
    """Each open day's free time for the grid, as the script reads it: "960-1200 1230-1260"."""
    out = {}
    for day in range(first_open, 7):
        spans = added.free_spans(windows[day], schedule, day, opens if day == first_open else 0)
        if spans:
            out[day] = " ".join(f"{a}-{b}" for a, b in spans)
    return out
