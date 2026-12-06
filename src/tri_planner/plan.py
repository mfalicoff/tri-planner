"""Season plan: phases counted back from race day, weekly hours, and each week's sessions.

Structure follows common long-course practice (Friel, *The Triathlete's Training Bible*):
Prep, Base, Build, Peak and Taper, three loading weeks then a recovery week, and about
80% of the time at easy intensity.

Everything that depends on the race (its sports, phase and taper lengths, caps on long
sessions, and the sessions each phase holds) comes from its race type in `races.py`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from .settings import Settings, StrengthStyle

if TYPE_CHECKING:
    from .races import RaceType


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

    race = race_type(settings)
    taper = race.taper(total)
    peak = race.peak(total)
    rest = total - taper - peak
    most = race.max_build_weeks
    build = min(most, rest // 2 if rest < 2 * most else most)
    rest -= build
    base = min(race.max_base_weeks, rest)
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
        elif race_week:
            hours = _round_half(hi * 0.4)
        else:  # taper: the last week before race week at two thirds, any earlier one at 80%
            hours = round(hi * (0.67 if i == total - 2 else 0.8))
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


def sessions_for(settings: Settings, week: Week) -> list[Session]:
    """The sessions the scheduler must place this week: the race type's, then strength."""
    race = race_type(settings)
    sessions = race.library(race, settings, week)
    if week.race_week:
        return sessions
    for i, (minutes, legs) in enumerate(_strength(settings, week)):
        name = "Strength, full body" if legs else "Strength, upper body and core"
        sessions.append(
            Session(id=f"strength-{i + 1}", sport=Sport.STRENGTH, name=name, minutes=minutes, legs=legs, priority=35)
        )
    return sessions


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


def race_type(settings: Settings) -> RaceType:
    """The settings' race type (see `races.py`, which builds on the types here)."""
    from .races import race_type as lookup

    return lookup(settings)
