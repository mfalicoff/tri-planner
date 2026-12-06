"""Season plan: phases counted back from race day, weekly hours, and each week's sessions.

Structure follows common long-course practice (Friel, *The Triathlete's Training Bible*):
Prep, Base, Build, Peak and Taper, three loading weeks then a recovery week, and about
80% of the time at easy intensity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum

from .settings import Settings, StrengthStyle


class Phase(StrEnum):
    PREP = "Prep"
    BASE = "Base"
    BUILD = "Build"
    PEAK = "Peak"
    TAPER = "Taper"


class Sport(StrEnum):
    SWIM = "swim"
    BIKE = "bike"
    RUN = "run"
    BRICK = "brick"
    STRENGTH = "strength"


class Intensity(StrEnum):
    EASY = "easy"
    MODERATE = "moderate"
    HARD = "hard"


@dataclass(frozen=True)
class Session:
    id: str
    sport: Sport
    name: str
    minutes: int
    intensity: Intensity = Intensity.EASY
    key: bool = False
    long: bool = False
    legs: bool = False  # strength that loads the legs
    priority: int = 20  # cost of dropping it

    @property
    def endurance(self) -> bool:
        return self.sport is not Sport.STRENGTH

    @property
    def hard(self) -> bool:
        return self.intensity is Intensity.HARD


@dataclass(frozen=True)
class Week:
    index: int  # 0-based
    start: date  # Monday
    phase: Phase
    hours: float
    recovery: bool
    race_week: bool

    @property
    def number(self) -> int:
        return self.index + 1


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _round_half(x: float) -> float:
    return round(x * 2) / 2


def season(settings: Settings) -> list[Week]:
    """Weeks from the plan start to race week, with phase, hours and recovery flags."""
    first = monday_of(settings.plan_start)
    race_monday = monday_of(settings.race_date)
    total = (race_monday - first).days // 7 + 1
    if total < 6:
        raise ValueError("The plan needs at least 6 weeks before race day.")

    taper = 2
    peak = 2 if total >= 10 else 1
    rest = total - taper - peak
    build = min(8, rest // 2 if rest < 16 else 8)
    rest -= build
    base = min(12, rest)
    prep = rest - base
    phases = [Phase.PREP] * prep + [Phase.BASE] * base + [Phase.BUILD] * build
    phases += [Phase.PEAK] * peak + [Phase.TAPER] * taper

    lo, hi = settings.min_hours, settings.max_hours
    weeks: list[Week] = []
    position = {p: 0 for p in Phase}
    previous = lo
    for i, phase in enumerate(phases):
        k = position[phase]
        position[phase] += 1
        recovery = phase in (Phase.PREP, Phase.BASE, Phase.BUILD) and k % 4 == 3
        race_week = i == total - 1
        if recovery:
            hours = lo - 3 if phase is Phase.PREP else _round_half(previous * 0.7)
        elif phase is Phase.PREP:
            hours = lo - 2 if k == 0 else lo - 1
        elif phase is Phase.BASE:
            block, w = divmod(k, 4)
            hours = min(lo + 0.5 * (block + w), hi - 1)
        elif phase is Phase.BUILD:
            block, w = divmod(k, 4)
            hours = min(lo + 2 + 0.5 * (block + w), hi)
        elif phase is Phase.PEAK:
            hours = hi if k == 0 else hi - 2
        else:
            hours = _round_half(hi * 0.4) if race_week else round(hi * 0.67)
        hours = max(hours, 3.0)
        previous = hours
        weeks.append(
            Week(
                index=i,
                start=first + timedelta(weeks=i),
                phase=phase,
                hours=hours,
                recovery=recovery,
                race_week=race_week,
            )
        )
    return weeks


def week_for(settings: Settings, monday: date) -> Week | None:
    for week in season(settings):
        if week.start == monday:
            return week
    return None


MAX_LONG_RIDE = 240
MAX_BRICK_RIDE = 210
MAX_LONG_RUN = 120


def _m(x: float) -> int:
    """Round minutes to the nearest 5."""
    return max(15, int(round(x / 5) * 5))


@dataclass
class _Builder:
    sessions: list[Session] = field(default_factory=list)

    def add(self, sport: Sport, name: str, minutes: float, **kw) -> None:
        n = sum(1 for s in self.sessions if s.sport is sport)
        self.sessions.append(Session(id=f"{sport.value}-{n + 1}", sport=sport, name=name, minutes=_m(minutes), **kw))

    def fill(self, sport: Sport, name: str, minutes: float, longest: int) -> None:
        """Spread the remaining easy minutes over as few sessions as fit in `longest` minutes."""
        if minutes < 20:
            return
        count = math.ceil(minutes / longest)
        for _ in range(count):
            self.add(sport, name, minutes / count, priority=15)


def _split(settings: Settings, phase: Phase) -> tuple[float, float, float]:
    if phase in (Phase.PREP, Phase.BASE):
        return settings.split_base
    if phase is Phase.BUILD:
        return settings.split_build
    return settings.split_peak


def sessions_for(settings: Settings, week: Week) -> list[Session]:
    """The sessions the scheduler must place this week."""
    total = week.hours * 60
    swim_share, bike_share, run_share = _split(settings, week.phase)
    swim, bike, run = total * swim_share, total * bike_share, total * run_share
    hard = Intensity.EASY if week.recovery else Intensity.HARD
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
    b.add(Sport.SWIM, "Endurance swim", swim * 0.36, priority=25)
    b.add(Sport.SWIM, "Threshold intervals (CSS)", swim * 0.37, intensity=hard, key=key, priority=50)

    if week.phase in (Phase.PREP, Phase.BASE):
        long_ride = min(bike * 0.5, MAX_LONG_RIDE)
        intervals = min(bike * 0.25, 90)
        b.add(Sport.BIKE, "Long ride", long_ride, key=True, long=True, priority=100)
        b.add(Sport.BIKE, "Sweet-spot intervals", intervals, intensity=hard, key=key, priority=50)
        b.fill(Sport.BIKE, "Endurance ride", bike - long_ride - intervals, 90)
        long_run = min(run * 0.4, MAX_LONG_RUN)
        tempo = min(run * 0.25, 60)
        b.add(Sport.RUN, "Long run", long_run, key=True, long=True, priority=100)
        b.add(Sport.RUN, "Tempo or hills", tempo, intensity=hard, key=key, priority=50)
        b.fill(Sport.RUN, "Easy run with strides", run - long_run - tempo, 60)
    elif week.phase is Phase.TAPER:
        b.add(Sport.BIKE, "Race-pace ride", bike * 0.55, intensity=Intensity.MODERATE, key=True, priority=60)
        b.fill(Sport.BIKE, "Easy ride", bike * 0.45, 90)
        b.add(Sport.RUN, "Race-pace run", run * 0.55, intensity=Intensity.MODERATE, key=True, priority=60)
        b.fill(Sport.RUN, "Easy run", run * 0.45, 60)
    else:  # Build and Peak: the long ride becomes a brick.
        brick_ride = min(bike * 0.45, MAX_BRICK_RIDE)
        brick_run = min(run * 0.2, 40)
        name = "Race rehearsal brick" if week.phase is Phase.PEAK else "Brick: long ride then run"
        b.add(
            Sport.BRICK, name, brick_ride + brick_run, intensity=Intensity.MODERATE, key=True, long=True, priority=100
        )
        intervals = min(bike * 0.25, 100)
        b.add(Sport.BIKE, "Race-pace intervals", intervals, intensity=hard, key=key, priority=50)
        b.fill(Sport.BIKE, "Endurance ride", bike - brick_ride - intervals, 90)
        rest = run - brick_run
        long_run = min(rest * 0.45, MAX_LONG_RUN)
        race_pace = min(rest * 0.3, 60)
        b.add(Sport.RUN, "Long run", long_run, key=True, long=True, priority=100)
        b.add(Sport.RUN, "Race-pace run", race_pace, intensity=hard, key=key, priority=50)
        b.fill(Sport.RUN, "Easy run", rest - long_run - race_pace, 60)

    for i, (minutes, legs) in enumerate(_strength(settings, week)):
        name = "Strength, full body" if legs else "Strength, upper body and core"
        b.sessions.append(
            Session(id=f"strength-{i + 1}", sport=Sport.STRENGTH, name=name, minutes=minutes, legs=legs, priority=35)
        )
    return b.sessions


def _strength(settings: Settings, week: Week) -> list[tuple[int, bool]]:
    """(minutes, loads legs) for each strength session this week."""
    if week.phase in (Phase.PREP, Phase.BASE):
        count, minutes = (2 if week.recovery else 3), 60
    elif week.phase is Phase.BUILD:
        count, minutes = (2 if week.recovery or week.hours >= settings.max_hours else 3), 45
    elif week.phase is Phase.PEAK:
        count, minutes = 2, 30
    else:
        count, minutes = 1, 30
    legs = [True] * count
    if settings.strength_style is StrengthStyle.ONE_UPPER and count >= 2:
        legs[-1] = False
    return [(minutes, leg) for leg in legs]
