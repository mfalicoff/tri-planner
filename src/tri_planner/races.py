"""Race types: everything race-specific the plan reads.

A race type says which sports a race has, how its time splits into legs, how long its phases
and taper are, the caps on its long sessions, and which sessions each phase holds (its session
library). `plan.season` and `plan.sessions_for` read everything race-specific from here, so a
new kind of race (a running race, say) is a new `RaceType`, not a change to the plan.

Only the triathlon distances are defined now: Sprint, Olympic, 70.3, Ironman, and Custom, whose
caps, taper and hours are interpolated from its leg distances between the standard ones.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass

from .plan import Intensity, Phase, Session, Sport, Week, _Builder
from .settings import Settings

# Reference paces for a race's typical duration, used to split a goal time into legs.
# Minutes per km: swim 2:00 /100 m, bike 31 km/h, run 5:15 /km; a 70.3 comes to 5:30.
REFERENCE_PACE = {Sport.SWIM: 20.0, Sport.BIKE: 60 / 31, Sport.RUN: 5.25}


@dataclass(frozen=True)
class Leg:
    """One part of the race: a sport over a distance, or a transition (no sport)."""

    name: str
    sport: Sport | None = None
    km: float = 0.0
    minutes: float = 0.0  # a transition's typical length; legs with a sport use the reference pace

    @property
    def typical_minutes(self) -> float:
        if self.sport is None:
            return self.minutes
        return self.km * REFERENCE_PACE.get(self.sport, 6.0)


@dataclass(frozen=True)
class Caps:
    """Longest sessions, in minutes."""

    long_ride: int = 240
    brick_ride: int = 210
    long_run: int = 120
    brick_run: int = 40
    # The longest endurance swim; more endurance swimming becomes another swim.
    endurance_swim: int = 90


SessionLibrary = Callable[["RaceType", Settings, Week], list[Session]]
SportShares = Callable[[Settings, Phase], dict[Sport, float]]


@dataclass(frozen=True)
class RaceType:
    key: str
    label: str
    legs: tuple[Leg, ...]
    # Suggested weekly training hours (the athlete can change them).
    hours: tuple[float, float]
    library: SessionLibrary
    shares: SportShares
    caps: Caps = Caps()
    bricks: bool = False
    taper_weeks: int = 2
    # The taper on a plan shorter than `long_plan_weeks` (None: always `taper_weeks`).
    short_plan_taper_weeks: int | None = None
    long_plan_weeks: int = 20
    peak_weeks: int = 2
    max_build_weeks: int = 8
    max_base_weeks: int = 12
    # Share of the main sport's time in Build and Peak spent at race pace, per sport.
    race_pace: dict[Sport, float] | None = None
    # Shown under the distance picker.
    summary: str = ""

    @property
    def sports(self) -> tuple[Sport, ...]:
        seen: list[Sport] = []
        for leg in self.legs:
            if leg.sport is not None and leg.sport not in seen:
                seen.append(leg.sport)
        return tuple(seen)

    @property
    def km(self) -> float:
        return sum(leg.km for leg in self.legs)

    def taper(self, total_weeks: int) -> int:
        if self.short_plan_taper_weeks is not None and total_weeks < self.long_plan_weeks:
            return self.short_plan_taper_weeks
        return self.taper_weeks

    def peak(self, total_weeks: int) -> int:
        return self.peak_weeks if total_weeks >= 10 else 1

    def typical_minutes(self) -> float:
        return sum(leg.typical_minutes for leg in self.legs)

    def goal_split(self, goal_seconds: int) -> list[tuple[Leg, int]]:
        """The goal time split over the legs in proportion to their typical times."""
        total = self.typical_minutes()
        split: list[tuple[Leg, int]] = []
        used = 0
        for i, leg in enumerate(self.legs):
            if i == len(self.legs) - 1:
                seconds = goal_seconds - used
            else:
                seconds = round(goal_seconds * leg.typical_minutes / total)
            used += seconds
            split.append((leg, seconds))
        return split

    def race_minutes(self, goal_seconds: int | None) -> int:
        """How long race day's race takes: the goal time, or the typical time."""
        minutes = goal_seconds / 60 if goal_seconds else self.typical_minutes()
        return int(round(minutes / 5) * 5)


# --- Triathlon ---------------------------------------------------------------------------


def triathlon_shares(settings: Settings, phase: Phase) -> dict[Sport, float]:
    if phase in (Phase.PREP, Phase.BASE):
        split = settings.split_base
    elif phase is Phase.BUILD:
        split = settings.split_build
    else:
        split = settings.split_peak
    return dict(zip((Sport.SWIM, Sport.BIKE, Sport.RUN), split, strict=True))


def triathlon_sessions(race: RaceType, settings: Settings, week: Week) -> list[Session]:
    """Swim, bike and run sessions for one week of a triathlon plan."""
    total = week.hours * 60
    shares = race.shares(settings, week.phase)
    swim, bike, run = (total * shares[s] for s in (Sport.SWIM, Sport.BIKE, Sport.RUN))
    hard = Intensity.EASY if week.recovery else Intensity.HARD
    caps = race.caps
    pace = race.race_pace or {}
    b = _Builder()

    if week.race_week:
        b.add(Sport.SWIM, "Easy swim with race-pace efforts", 30, priority=10)
        b.add(Sport.SWIM, "Short swim", 20, priority=5)
        b.add(Sport.BIKE, "Ride with race-pace openers", 45, intensity=Intensity.MODERATE, priority=15)
        b.add(Sport.RUN, "Run with strides", 25, priority=10)
        b.add(Sport.RUN, "Short shakeout run", 15, priority=5)
        return b.sessions

    key = not week.recovery

    # Swim: technique, endurance, threshold (CSS).
    b.add(Sport.SWIM, "Technique and drills", swim * 0.27, priority=15)
    endurance = swim * 0.36
    count = math.ceil(endurance / caps.endurance_swim)
    for _ in range(count):
        b.add(Sport.SWIM, "Endurance swim", endurance / count, priority=25)
    b.add(Sport.SWIM, "Threshold intervals (CSS)", swim * 0.37, intensity=hard, key=key, priority=50)

    if week.phase in (Phase.PREP, Phase.BASE):
        long_ride = min(bike * 0.5, caps.long_ride)
        intervals = min(bike * 0.25, 90)
        b.add(Sport.BIKE, "Long ride", long_ride, key=True, long=True, priority=100)
        b.add(Sport.BIKE, "Sweet-spot intervals", intervals, intensity=hard, key=key, priority=50)
        b.fill(Sport.BIKE, "Endurance ride", bike - long_ride - intervals, 90)
        long_run = min(run * 0.4, caps.long_run)
        tempo = min(run * 0.25, 60)
        b.add(Sport.RUN, "Long run", long_run, key=True, long=True, priority=100)
        b.add(Sport.RUN, "Tempo or hills", tempo, intensity=hard, key=key, priority=50)
        b.fill(Sport.RUN, "Easy run with strides", run - long_run - tempo, 60)
    elif week.phase is Phase.TAPER:
        b.add(Sport.BIKE, "Race-pace ride", bike * 0.55, intensity=Intensity.MODERATE, key=True, priority=60)
        b.fill(Sport.BIKE, "Easy ride", bike * 0.45, 90)
        b.add(Sport.RUN, "Race-pace run", run * 0.55, intensity=Intensity.MODERATE, key=True, priority=60)
        b.fill(Sport.RUN, "Easy run", run * 0.45, 60)
    else:  # Build and Peak: the long ride becomes a brick, if the race has them.
        if race.bricks:
            brick_ride = min(bike * 0.45, caps.brick_ride)
            brick_run = min(run * 0.2, caps.brick_run)
            name = "Race rehearsal brick" if week.phase is Phase.PEAK else "Brick: long ride then run"
            b.add(
                Sport.BRICK,
                name,
                brick_ride + brick_run,
                intensity=Intensity.MODERATE,
                key=True,
                long=True,
                priority=100,
            )
        else:
            brick_ride = min(bike * 0.45, caps.long_ride)
            brick_run = 0.0
            b.add(Sport.BIKE, "Long ride with race-pace efforts", brick_ride, key=True, long=True, priority=100)
        intervals = min(bike * pace.get(Sport.BIKE, 0.25), 100)
        b.add(Sport.BIKE, "Race-pace intervals", intervals, intensity=hard, key=key, priority=50)
        b.fill(Sport.BIKE, "Endurance ride", bike - brick_ride - intervals, 90)
        rest = run - brick_run
        long_run = min(rest * 0.45, caps.long_run)
        race_pace = min(rest * pace.get(Sport.RUN, 0.3), 60)
        b.add(Sport.RUN, "Long run", long_run, key=True, long=True, priority=100)
        b.add(Sport.RUN, "Race-pace run", race_pace, intensity=hard, key=key, priority=50)
        b.fill(Sport.RUN, "Easy run", rest - long_run - race_pace, 60)
    return b.sessions


def _triathlon(
    key: str,
    label: str,
    swim: float,
    bike: float,
    run: float,
    t1: float,
    t2: float,
    **kw,
) -> RaceType:
    legs = (
        Leg("Swim", Sport.SWIM, swim),
        Leg("T1", minutes=t1),
        Leg("Bike", Sport.BIKE, bike),
        Leg("T2", minutes=t2),
        Leg("Run", Sport.RUN, run),
    )
    summary = f"{_km(swim)} swim, {_km(bike)} bike, {_km(run)} run."
    return RaceType(
        key=key,
        label=label,
        legs=legs,
        library=triathlon_sessions,
        shares=triathlon_shares,
        bricks=True,
        summary=summary,
        **kw,
    )


def _km(km: float) -> str:
    return f"{km:g} km"


SPRINT = _triathlon(
    "sprint",
    "Sprint",
    0.75,
    20,
    5,
    t1=3,
    t2=2,
    hours=(4.0, 7.0),
    caps=Caps(long_ride=90, brick_ride=60, long_run=60, brick_run=15, endurance_swim=60),
    taper_weeks=1,
    race_pace={Sport.BIKE: 0.3, Sport.RUN: 0.35},
)
OLYMPIC = _triathlon(
    "olympic",
    "Olympic",
    1.5,
    40,
    10,
    t1=3,
    t2=2,
    hours=(6.0, 10.0),
    caps=Caps(long_ride=150, brick_ride=90, long_run=90, brick_run=20, endurance_swim=75),
    taper_weeks=1,
    race_pace={Sport.BIKE: 0.3, Sport.RUN: 0.35},
)
HALF = _triathlon(
    "70.3",
    "70.3",
    1.9,
    90,
    21.1,
    t1=4,
    t2=3,
    hours=(12.0, 15.0),
    caps=Caps(long_ride=240, brick_ride=210, long_run=120, brick_run=40, endurance_swim=90),
    taper_weeks=2,
    race_pace={Sport.BIKE: 0.25, Sport.RUN: 0.3},
)
FULL = _triathlon(
    "ironman",
    "Ironman",
    3.8,
    180,
    42.2,
    t1=6,
    t2=4,
    hours=(14.0, 20.0),
    caps=Caps(long_ride=360, brick_ride=300, long_run=180, brick_run=60, endurance_swim=75),
    taper_weeks=3,
    short_plan_taper_weeks=2,
    race_pace={Sport.BIKE: 0.2, Sport.RUN: 0.25},
)

TRIATHLONS = (SPRINT, OLYMPIC, HALF, FULL)
CUSTOM = "custom"
DEFAULT = HALF.key

# Every distance the Race settings offer, in order.
CHOICES: list[tuple[str, str]] = [(r.key, r.label) for r in TRIATHLONS] + [(CUSTOM, "Custom")]


def _interpolate(x: float, xs: list[float], ys: list[float]) -> float:
    """Piecewise-linear, clamped to the ends."""
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect_left(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def _by(leg: Sport, values: Callable[[RaceType], float], x: float) -> float:
    xs = [next(lg.km for lg in r.legs if lg.sport is leg) for r in TRIATHLONS]
    return _interpolate(x, xs, [values(r) for r in TRIATHLONS])


def _five(x: float) -> int:
    return int(round(x / 5) * 5)


def _half_hour(x: float) -> float:
    return round(x * 2) / 2


def custom_triathlon(swim: float, bike: float, run: float) -> RaceType:
    """A triathlon over any distances: caps follow the bike and run legs, the rest the total."""
    total = swim + bike + run
    kms = [r.km for r in TRIATHLONS]

    def over_total(values: Callable[[RaceType], float]) -> float:
        return _interpolate(total, kms, [values(r) for r in TRIATHLONS])

    caps = Caps(
        long_ride=_five(_by(Sport.BIKE, lambda r: r.caps.long_ride, bike)),
        brick_ride=_five(_by(Sport.BIKE, lambda r: r.caps.brick_ride, bike)),
        long_run=_five(_by(Sport.RUN, lambda r: r.caps.long_run, run)),
        brick_run=_five(_by(Sport.RUN, lambda r: r.caps.brick_run, run)),
        endurance_swim=_five(_by(Sport.SWIM, lambda r: r.caps.endurance_swim, swim)),
    )
    taper = 1 if total < 80 else 2 if total < 170 else 3
    return _triathlon(
        CUSTOM,
        "Custom",
        swim,
        bike,
        run,
        t1=round(over_total(lambda r: r.legs[1].minutes)),
        t2=round(over_total(lambda r: r.legs[3].minutes)),
        hours=(_half_hour(over_total(lambda r: r.hours[0])), _half_hour(over_total(lambda r: r.hours[1]))),
        caps=caps,
        taper_weeks=taper,
        short_plan_taper_weeks=2 if taper == 3 else None,
        race_pace={
            Sport.BIKE: round(_by(Sport.BIKE, lambda r: (r.race_pace or {})[Sport.BIKE], bike), 3),
            Sport.RUN: round(_by(Sport.RUN, lambda r: (r.race_pace or {})[Sport.RUN], run), 3),
        },
    )


REGISTRY: dict[str, RaceType] = {r.key: r for r in TRIATHLONS}


def race_type(settings: Settings) -> RaceType:
    """The race type the settings describe."""
    if settings.race_type == CUSTOM:
        legs = settings.custom_legs_km
        return custom_triathlon(legs.get("swim", 1.9), legs.get("bike", 90.0), legs.get("run", 21.1))
    return REGISTRY[settings.race_type]


def all_types(settings: Settings) -> list[RaceType]:
    """Every distance the Race settings offer, Custom with the settings' leg distances."""
    legs = settings.custom_legs_km
    custom = custom_triathlon(legs.get("swim", 1.9), legs.get("bike", 90.0), legs.get("run", 21.1))
    return [*TRIATHLONS, custom]


def format_km(km: float) -> str:
    return f"{round(km):d} km" if km >= 100 else f"{round(km, 1):g} km"


def format_goal(seconds: int | None, *, short: bool = False) -> str:
    """5:45:00, or 5:45 with `short` when there are no seconds."""
    if seconds is None:
        return ""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    if short and s == 0:
        return f"{h}:{m:02d}"
    return f"{h}:{m:02d}:{s:02d}"


def parse_goal(text: str) -> int | None:
    """Seconds from "h:mm:ss" or "h:mm"; empty means no goal."""
    text = text.strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        raise ValueError("Write the goal time as h:mm:ss, for example 5:45:00.")
    h, m, s = (int(p) for p in [*parts, "0"][:3])
    if m >= 60 or s >= 60:
        raise ValueError("Write the goal time as h:mm:ss, for example 5:45:00.")
    return h * 3600 + m * 60 + s
