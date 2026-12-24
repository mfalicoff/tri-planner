"""What a planned session, a race or an other activity is expected to score, from its length and intensity alone, and
the fitness a run of days' load adds up to.

Training stress (TSS) puts every session on one scale: 100 is one hour at threshold. `training/load.py` scores what
was done with the best data it has and builds the fitness, fatigue and form the pages show; this is the part the plan
itself needs before anything is done (`several_plans.budget`), so it lives below it. The backing of each figure is in
docs/training-science.md, "Training load". Pure.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

from ..core.settings import ActivityIntensity
from .sessions import Intensity
from .week_types import FixedEvent, FixedKind

# Fitness is the exponentially weighted average of daily TSS over this many days.
FITNESS_DAYS = 42

# Intensity factor (fraction of threshold) for a planned session, and the perceived effort of an activity
# scored without data. TSS per hour is IF² × 100: easy 42, moderate 64, hard 81. Planned sessions of a synced sport go
# by their workout instead (`load.session_tss`).
INTENSITY_FACTOR = {"easy": 0.65, "moderate": 0.8, "hard": 0.9}

# A race is held at a lower fraction of threshold the longer it lasts: (up to this many minutes, IF).
RACE_FACTOR = ((90, 0.95), (180, 0.88), (360, 0.8), (math.inf, 0.7))


def tss(seconds: float, intensity_factor: float) -> float:
    """Training stress: hours × IF² × 100, so an hour at threshold (IF 1) is 100."""
    return seconds / 3600 * intensity_factor**2 * 100


def effort_tss(seconds: float, intensity: str) -> float:
    """TSS from duration times a perceived effort (easy, moderate or hard)."""
    return tss(seconds, INTENSITY_FACTOR[str(intensity)])


def race_tss(minutes: float) -> float:
    factor = next(f for limit, f in RACE_FACTOR if minutes <= limit)
    return tss(minutes * 60, factor)


def placement_tss(minutes: int, intensity: Intensity | str) -> float:
    """TSS of a session logged by hand as planned, or without targets (strength): duration × IF² × 100."""
    return effort_tss(minutes * 60, str(intensity))


def fixed_tss(event: FixedEvent) -> float:
    if event.kind is FixedKind.RACE or event.race:
        return race_tss(event.minutes)
    if event.kind is FixedKind.ACTIVITY and event.minutes:
        return effort_tss(event.minutes * 60, (event.intensity or ActivityIntensity.MODERATE).value)
    return 0.0


def fitness_after(daily_tss: dict[date, float], start: date, end: date, seed: float = 0.0) -> float:
    """Fitness at the end of ``end``, starting from ``seed`` before ``start``: each day moves it 1/`FITNESS_DAYS` of
    the way towards that day's TSS, as `load.load_series` does."""
    fitness = seed
    d = start
    while d <= end:
        fitness += (daily_tss.get(d, 0.0) - fitness) / FITNESS_DAYS
        d += timedelta(days=1)
    return fitness
