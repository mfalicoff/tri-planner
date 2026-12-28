"""Sessions the athlete adds on top of the plan (docs/design/screens/week-add-session.html): a quick run in a free
hour, picked from the workout library at the length of the time chosen, or built from steps.

An added session is the athlete's, not the plan's (`Added`, kept in `planner.WeekEdits.added`). The plan never moves,
shortens or drops it, and it counts in no planned hours. To the solver it is something already in the day, as an
other activity is (`event`, a `FixedEvent` whose ``activity`` names it): a re-plan goes around its time, and a hard
one is a hard day to the rules between days. Adding one re-plans nothing (`replanning/service.py`'s `add_session`).

- **The library's workouts** (`choices`): the sessions of a sport the athlete can pick, each laid out for the minutes
  chosen (`workouts.workout`), easy ones first.
- **A built workout** (`BuiltStep`, `built`): steps in order, each a length and a zone, or repeats of a work and a
  recovery step. A swim's steps are in metres, whole lengths of the pool. The session is as long as its steps
  (`built_minutes`), and how hard it is comes from its zones (`built_intensity`).
- **Free time** (`free_spans`, `refusal`): inside the day's training windows, clear of every session, other activity
  and blocked time, and not before now.

Pure.
"""

from __future__ import annotations

import math
from datetime import time

from pydantic import BaseModel, Field

from ..core.pool import DEFAULT_POOL, Pool
from ..core.settings import ActivityIntensity, Window
from .sessions import STRENGTH_PREFIX, Intensity, Session, Sport
from .week_types import ADDED, ADDED_SESSION, FixedEvent, FixedKind, Placement, Schedule, minute_of, window_of
from .workouts import REFERENCE_CSS_S, Part, Step, Target, Workout, _pace, workout

# The sports a session can be added in, in the dialog's order.
SPORTS = (Sport.RUN, Sport.BIKE, Sport.SWIM, Sport.STRENGTH)
# Lengths in 15-minute steps: the shortest and longest session that can be added, and what the dialog opens with.
STEP_MINUTES = 15
SHORTEST, LONGEST, USUAL = 15, 240, 45
# A hard workout needs its warm-up and cool-down: under this it isn't offered.
HARD_FROM = 30
# The library's sessions offered for each sport, easy first. Sessions that need a race (race pace), a test or a
# long day are the plan's own.
OFFERED: dict[Sport, tuple[tuple[str, Intensity], ...]] = {
    Sport.RUN: (
        ("Easy run", Intensity.EASY),
        ("Easy run with strides", Intensity.EASY),
        ("Progression run", Intensity.MODERATE),
        ("Threshold intervals", Intensity.HARD),
        ("VO2max intervals", Intensity.HARD),
        ("Hill repeats", Intensity.HARD),
    ),
    Sport.BIKE: (
        ("Easy ride", Intensity.EASY),
        ("Endurance ride", Intensity.EASY),
        ("Sweet-spot intervals", Intensity.HARD),
    ),
    Sport.SWIM: (
        ("Easy swim", Intensity.EASY),
        ("Technique and drills", Intensity.EASY),
        ("Endurance swim", Intensity.EASY),
        ("Threshold swim (CSS)", Intensity.HARD),
    ),
    Sport.STRENGTH: (
        (f"{STRENGTH_PREFIX}full body", Intensity.EASY),
        (f"{STRENGTH_PREFIX}upper", Intensity.EASY),
        (f"{STRENGTH_PREFIX}lower", Intensity.EASY),
    ),
}
# The most steps a built workout holds, and the most repeats of one.
MOST_STEPS, MOST_REPEATS = 12, 30
# Minutes in zones 4 and 5 that make a built workout hard, and in zone 3 (or any above) that make it moderate.
HARD_MINUTES, MODERATE_MINUTES = 5, 5


class BuiltStep(BaseModel):
    """One step of a built workout: ``amount`` minutes (metres for a swim) in ``zone``; with ``repeats`` over 1, that
    many times with ``rest`` minutes in ``rest_zone`` between (a swim: seconds at the wall)."""

    amount: int = Field(ge=1, le=10000)
    zone: int = Field(ge=1, le=5)
    repeats: int = Field(default=1, ge=1, le=MOST_REPEATS)
    rest: int = Field(default=0, ge=0, le=10000)
    rest_zone: int = Field(default=1, ge=1, le=5)


class Added(BaseModel):
    """A session the athlete added to one week, at its day and time. ``steps`` empty: the library's workout called
    ``name`` at ``minutes``; else the workout built from them."""

    id: str
    weekday: int = Field(ge=0, le=6)
    start: time
    minutes: int = Field(ge=1, le=LONGEST * 2)
    sport: Sport
    name: str = Field(min_length=1, max_length=80)
    intensity: Intensity = Intensity.EASY
    steps: list[BuiltStep] = Field(default_factory=list)
    # Indoors (the trainer, a treadmill, the pool, the gym) or outdoors, set when it is added (`indoors`).
    indoor: bool = False

    @property
    def end_minute(self) -> int:
        return minute_of(self.start) + self.minutes

    def session(self, css: int | None = None, pool: Pool = DEFAULT_POOL) -> Session:
        """It as a session, for everything that reads one (its page, its workout, the watch)."""
        made = built(self.sport, self.steps, css, pool) if self.steps else None
        return Session(session_id(self.id), self.sport, self.name, self.minutes, self.intensity, built=made)

    def placement(self, css: int | None = None, pool: Pool = DEFAULT_POOL, window: str = "") -> Placement:
        """It as a placement at its own time, with its workout (`Schedule.added` has it without)."""
        return Placement(
            self.session(css, pool), self.weekday, window, self.start, self.minutes, indoor=self.indoor, shortened=False
        )


def placements(
    sessions: list[Added], windows: list[list[Window]], css: int | None = None, pool: Pool = DEFAULT_POOL
) -> list[Placement]:
    """A week's added sessions as placements, each in the window its start is in, with its workout."""
    out = []
    for a in sessions:
        w = window_of(windows[a.weekday], a.start)
        out.append(a.placement(css, pool, w.name if w else ""))
    return out


def indoors(sport: Sport, start: int, minutes: int, light: tuple[int, int] | None) -> bool:
    """Whether an added session is indoors: a swim and strength always, a run or ride when any of it is outside
    ``light`` (the day's first and last light, minutes after midnight; None: not known, and it is outdoors)."""
    if sport in (Sport.SWIM, Sport.STRENGTH):
        return True
    return light is not None and not (light[0] <= start and start + minutes <= light[1])


def session_id(added_id: str) -> str:
    """The session id an added session goes by on its page, in logs and on the watch."""
    return f"{ADDED_SESSION}{added_id}"


def added_id(session: str) -> str | None:
    """The added session a session id names, or None for a planned one."""
    return session.removeprefix(ADDED_SESSION) if session.startswith(ADDED_SESSION) else None


def event(a: Added) -> FixedEvent:
    """It as the solver and the week hold it: something already in the day."""
    intensity = {
        Intensity.HARD: ActivityIntensity.HARD,
        Intensity.MODERATE: ActivityIntensity.MODERATE,
        Intensity.EASY: ActivityIntensity.EASY,
    }[a.intensity]
    return FixedEvent(
        a.weekday,
        a.start,
        a.minutes,
        FixedKind.ACTIVITY,
        a.name,
        intensity=intensity,
        legs=a.sport is Sport.STRENGTH and "upper" not in a.name.lower(),
        activity=f"{ADDED}{a.sport.value}:{a.id}",
    )


def new_id(taken: list[Added]) -> str:
    """The next id of a week's added sessions: never one the week has had before among those it still holds."""
    return str(max((int(a.id) for a in taken if a.id.isdigit()), default=0) + 1)


# The library's workouts


def offered(sport: Sport, minutes: int) -> list[tuple[str, Intensity]]:
    """The sessions of ``sport`` that can be added at ``minutes``."""
    return [(n, i) for n, i in OFFERED.get(sport, ()) if i is not Intensity.HARD or minutes >= HARD_FROM]


def library_workout(a: Added, css: int | None = None, pool: Pool = DEFAULT_POOL) -> Workout:
    """An added session's workout: built from its steps, or the library's at its length."""
    if a.steps:
        return built(a.sport, a.steps, css, pool)
    return workout(a.name, a.sport, a.intensity, a.minutes, css, pool=pool)


# A built workout


def _seconds(sport: Sport, amount: int, zone: int, css: int | None) -> int:
    """How long ``amount`` takes: minutes, or a swim's metres at the zone's pace."""
    if sport is Sport.SWIM:
        return round(amount / 100 * _pace(css or REFERENCE_CSS_S, Target(zone, zone)))
    return amount * 60


def built(sport: Sport, steps: list[BuiltStep], css: int | None = None, pool: Pool = DEFAULT_POOL) -> Workout:
    """The workout a list of steps makes. The first single step is the warm-up and the last the cool-down when there
    is anything between them; the rest is the main set."""
    swim = sport is Sport.SWIM
    out: list[Step] = []
    for i, s in enumerate(steps):
        single = s.repeats == 1
        part = Part.MAIN
        if len(steps) > 1 and single and i == 0:
            part = Part.WARM_UP
        elif len(steps) > 1 and single and i == len(steps) - 1:
            part = Part.COOL_DOWN
        amount = pool.exact(s.amount) if swim else s.amount
        # A swim's rest is seconds at the wall; a run's or ride's is minutes moving, in its own zone.
        rest_seconds = s.rest if swim else s.rest * 60
        out.append(
            Step(
                part,
                sport,
                _seconds(sport, amount, s.zone, css),
                Target(s.zone, s.zone),
                ZONE_WORDS[s.zone] if part is Part.MAIN else "easy" if s.zone <= 2 else ZONE_WORDS[s.zone],
                repeats=s.repeats,
                rest_seconds=rest_seconds if s.repeats > 1 else 0,
                rest=Target(s.rest_zone, s.rest_zone) if s.repeats > 1 and s.rest and not swim else None,
                distance_m=float(amount) if swim else None,
            )
        )
    return Workout(tuple(out))


ZONE_WORDS = {1: "easy", 2: "steady", 3: "tempo", 4: "threshold", 5: "hard"}


def built_minutes(sport: Sport, steps: list[BuiltStep], css: int | None = None, pool: Pool = DEFAULT_POOL) -> int:
    """How long a built workout is, in whole minutes."""
    return math.ceil(built(sport, steps, css, pool).total_seconds / 60)


def zone_minutes(w: Workout) -> dict[int, float]:
    """A workout's minutes in each zone, its repeats' rests included."""
    out: dict[int, float] = dict.fromkeys(range(1, 6), 0.0)
    for s in w.steps:
        if s.target is not None:
            out[s.target.high] += s.repeats * s.seconds / 60
        if s.rest is not None:
            out[s.rest.high] += (s.repeats - 1) * s.rest_seconds / 60
    return out


def built_intensity(w: Workout) -> Intensity:
    """Hard with `HARD_MINUTES` in zones 4 and 5, moderate with `MODERATE_MINUTES` in zone 3 and above, else easy."""
    z = zone_minutes(w)
    if z[4] + z[5] >= HARD_MINUTES:
        return Intensity.HARD
    if z[3] + z[4] + z[5] >= MODERATE_MINUTES:
        return Intensity.MODERATE
    return Intensity.EASY


# Free time


def free_spans(
    windows: list[Window], schedule: Schedule, day: int, opens: int = 0, gap: int = 0
) -> list[tuple[int, int]]:
    """The stretches of a day a session can be added in, as minutes after midnight: inside its training windows,
    clear of every session (its commute legs too), other activity and blocked time, and from ``opens`` on. ``gap`` is
    not asked of an added session: the athlete knows how long they need between two."""
    taken: list[tuple[int, int]] = []
    for p in schedule.placements:
        if p.day != day:
            continue
        if p.minutes:
            taken.append((minute_of(p.start), minute_of(p.start) + p.minutes))
        taken += [(minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in p.legs]
    for f in schedule.fixed:
        if f.day == day:
            taken.append((minute_of(f.start), minute_of(f.start) + max(f.minutes, 1)))
        elif f.day == day - 1 and f.past_midnight:
            taken.append((0, f.past_midnight))
    taken.sort()
    out: list[tuple[int, int]] = []
    for w in sorted(windows, key=lambda w: w.start):
        at, end = max(minute_of(w.start), opens), minute_of(w.end)
        for a, b in taken:
            if b <= at or a >= end:
                continue
            if a > at:
                out.append((at, a))
            at = max(at, b)
        if at < end:
            out.append((at, end))
    return [(a, b) for a, b in out if b - a >= SHORTEST]


def span_at(spans: list[tuple[int, int]], at: int) -> tuple[int, int] | None:
    """The free stretch that holds a minute."""
    return next(((a, b) for a, b in spans if a <= at < b), None)


def refusal(spans: list[tuple[int, int]], start: int, minutes: int) -> str | None:
    """Why a session can't be added at a time, in plain words; None when it can."""
    if minutes < 1:
        return "Give the session a length."
    span = span_at(spans, start)
    if span is None:
        return "That time isn't free: pick a free time in one of the day's training windows."
    if start + minutes > span[1]:
        left = span[1] - start
        return f"Only {left} min are free from there: make it shorter or start earlier."
    return None


def hard_beside(schedule: Schedule, day: int, own: str = "") -> tuple[int, str, str] | None:
    """A hard session or activity on the day before, the same day or the day after ``day``: its day, name and what
    it is ("a hard ride"), the same day first. ``own``: an added session to leave out."""
    nouns = {Sport.SWIM: "swim", Sport.BIKE: "ride", Sport.RUN: "run", Sport.BRICK: "brick", Sport.STRENGTH: "session"}
    for d in (day, day + 1, day - 1):
        for p in schedule.placements:
            if p.day == d and p.session.hard:
                return d, p.session.name, f"a hard {nouns[p.session.sport]}"
        for f in schedule.fixed:
            if f.day == d and f.hard and f.added != own:
                return d, f.label, "the race" if f.kind is FixedKind.RACE else "a hard session"
    return None
