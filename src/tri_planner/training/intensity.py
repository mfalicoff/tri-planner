"""How easy training really was: the time done easy, moderate and hard against the plan's own split
(docs/training-science.md, "Easy, moderate and hard").

Easy is zones 1 and 2, moderate zone 3, hard zones 4 and 5, for the plan and for what was done. The plan's split is its
workouts' minutes by their targets (`planned`); a recording's is its seconds by the athlete's zones (`measure`), by
one basis per session. `facts` is what a recording keeps for it (`aerobic.Reading.effort`): the seconds at each watt,
speed and heart rate, never a zone, so a new threshold needs no file read again.

`easy_too_hard` says when easy sessions are regularly done too hard, and which. It informs only: nothing in the plan
reads it. Pure; the Season page's side is `intensity_page.py`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from ..core.settings import Settings
from ..core.zones import POWER_BOUNDS, RUN_PACE_BOUNDS, heart_rate_bounds, run_pace_shown, swim_bounds
from ..planning.races import RaceEffort
from ..planning.sessions import Sport
from ..planning.workouts import Step, zones_of
from . import workout_stats
from .workout_stats import MOVING_SPEED, Basis, Recording, _zone

SPORTS = ("swim", "bike", "run")
# Which of easy, moderate and hard (0 to 2) each of the five zones is.
BAND = (0, 0, 1, 2, 2)

# The figures and their backing are in docs/training-science.md; keep the two in step.
POWER_SMOOTHING_S = 30  # watts jump from second to second; the effort doesn't
KNOWN = 0.90  # the share of a session's seconds its basis must have
RESTS_IN_LAPS = 0.95  # a swim's lengths under this share of its unmarked laps: the rests are inside them
MOST_WATTS, MOST_SPEED, MOST_HR = 1500, 1200, 250  # the last bin of each: watts, cm/s, bpm

# Easy sessions regularly too hard.
EASY_SESSION = 0.85  # an easy session's plan holds at least this share of easy time
TOO_HARD = 0.50  # it was too hard with more than this share of its time above easy, beyond what its plan had
REGULARLY = 3  # sessions of one sport too hard in the window, and at least half of those judged
WINDOW_DAYS = 28


@dataclass(frozen=True)
class Split:
    """Seconds easy, moderate and hard."""

    easy: float = 0.0
    moderate: float = 0.0
    hard: float = 0.0

    @property
    def total(self) -> float:
        return self.easy + self.moderate + self.hard

    def __add__(self, other: Split) -> Split:
        return Split(self.easy + other.easy, self.moderate + other.moderate, self.hard + other.hard)

    @property
    def easy_share(self) -> float:
        return self.easy / self.total if self.total else 0.0

    @property
    def percents(self) -> tuple[int, int, int]:
        """Whole percentages that add up to 100, the rounding left with easy."""
        if not self.total:
            return 0, 0, 0
        moderate, hard = (round(100 * s / self.total) for s in (self.moderate, self.hard))
        return 100 - moderate - hard, moderate, hard


def together(splits: Iterable[Split]) -> Split:
    return sum(splits, Split())


# What a recording keeps


def _bins(values: Iterable[float | None], most: int) -> dict | None:
    """How many seconds at each whole value, from the lowest seen: ``{"from": 95, "s": [3, 0, 8]}``."""
    seen = Counter(min(round(v), most) for v in values if v is not None)
    if not seen:
        return None
    low = min(seen)
    return {"from": low, "s": [seen.get(v, 0) for v in range(low, max(seen) + 1)]}


def facts(r: Recording, sport: str) -> dict | None:
    """The seconds at each watt, speed (cm/s) and heart rate of a ride or run while moving, or a swim's laps without
    the rests, ``[seconds, metres]`` each. A ride's or run's ``of`` is the seconds they are out of."""
    if sport == "swim":
        laps = [lap for lap in r.laps if lap.metres and not lap.rest]
        total = sum(lap.seconds for lap in laps)
        if not total:
            return None
        # Laps nobody marked a rest in can hold the rests: only the lengths' share of them was swum.
        inside = r.swum_s and not any(lap.rest for lap in r.laps) and r.swum_s < RESTS_IN_LAPS * total
        swum = r.swum_s / total if inside else 1.0
        return {"laps": [[round(lap.seconds * swum, 1), round(lap.metres, 1)] for lap in laps]}
    if sport not in ("bike", "run"):
        return None
    speed = r.speed or (None,) * r.seconds
    power = r.power if sport == "bike" and r.power else (None,) * r.seconds
    moving = [i for i in range(r.seconds) if speed[i] is None or speed[i] >= MOVING_SPEED or power[i]]
    if len(moving) < r.seconds / 2:  # a trainer or a treadmill that says it stands still
        moving = list(range(r.seconds))
    found: dict = {"of": len(moving)}
    if r.hr:
        found["heart"] = _bins((r.hr[i] for i in moving), MOST_HR)
    if sport == "bike" and r.power:
        smooth = workout_stats.smooth(r.power, POWER_SMOOTHING_S)
        found["power"] = _bins((smooth[i] if power[i] is not None else None for i in moving), MOST_WATTS)
    if sport == "run" and r.speed:
        smooth = workout_stats.smooth(r.speed, workout_stats.PACE_SMOOTHING_S)
        # Slower than moving is standing still, as in the workout's own time in zones.
        found["speed"] = _bins(
            (100 * v if (v := smooth[i]) is not None and v >= MOVING_SPEED else None for i in moving), MOST_SPEED
        )
    return found


# Measured


def _split(values: Iterable[tuple[float, float]], bounds: Sequence[float], faster_is_lower: bool = False) -> Split:
    """``values``: (a value as the athlete reads it, the seconds at it)."""
    seconds = [0.0] * 3
    for value, held in values:
        seconds[BAND[_zone(round(value), bounds, faster_is_lower)]] += held
    return Split(*seconds)


def _values(found: dict, key: str) -> list[tuple[int, int]]:
    """The seconds at each value, or nothing when too much of the session has none."""
    kept = found.get(key)
    if not kept or sum(kept["s"]) < KNOWN * found["of"]:
        return []
    return [(kept["from"] + i, s) for i, s in enumerate(kept["s"]) if s]


def measure(
    found: dict | None,
    sport: str,
    settings: Settings,
    threshold_hr: float | None,
    *,
    indoors: bool = False,
    hilly: bool = False,
) -> tuple[Basis, Split] | None:
    """A session's easy, moderate and hard time by the athlete's zones, and what it went by; None when it has nothing
    to go by. A ride goes by power, a run by pace and a swim by its laps' pace, as their targets are set. Heart rate
    takes over on a ride without power, and on a run whose pace doesn't say the effort: on hills or a treadmill."""
    if not found:
        return None
    if sport == "swim":
        if not settings.swim_css_s_per_100m or not found.get("laps"):
            return None
        paces = [(settings.pool.pace_shown(s / m * 100), s) for s, m in found["laps"] if m]
        return Basis.PACE, _split(paces, swim_bounds(settings), True)
    if sport == "bike" and settings.ftp_w and (watts := _values(found, "power")):
        return Basis.POWER, _split(watts, [round(settings.ftp_w * b) for b in POWER_BOUNDS])
    flat = not indoors and not hilly
    if sport == "run" and flat and settings.run_threshold_s_per_km and (speeds := _values(found, "speed")):
        threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
        paces = [(run_pace_shown(settings, 100_000 / v), s) for v, s in speeds]
        return Basis.PACE, _split(paces, [round(threshold * b) for b in RUN_PACE_BOUNDS], True)
    if sport in ("bike", "run") and threshold_hr and (beats := _values(found, "heart")):
        return Basis.HEART_RATE, _split(beats, heart_rate_bounds(sport, threshold_hr))
    return None


# Planned


def planned(steps: Iterable[Step], effort: RaceEffort) -> dict[str, Split]:
    """A workout's easy, moderate and hard time per sport, by its steps' targets. A target over several zones is shared
    out over them; an easy rest between repeats is easy, and one at the wall is no training."""
    out: dict[str, Split] = {}
    for step in steps:
        if step.target is None or step.sport.value not in SPORTS:
            continue
        seconds = [0.0] * 3
        work = step.repeats * step.seconds
        for zone, share in _zone_shares(step, effort).items():
            seconds[BAND[zone - 1]] += work * share
        if step.rest is not None:
            seconds[BAND[step.rest.high - 1]] += (step.repeats - 1) * step.rest_seconds
        out[step.sport.value] = out.get(step.sport.value, Split()) + Split(*seconds)
    return out


def _zone_shares(step: Step, effort: RaceEffort) -> dict[int, float]:
    target = step.target
    if target.ftp and step.sport is Sport.BIKE:
        low, high = target.ftp
        edges = (0.0, *POWER_BOUNDS, 10.0)
        inside = {z: min(high, edges[z]) - max(low, edges[z - 1]) for z in range(1, 6)}
        return {z: width / (high - low) for z, width in inside.items() if width > 0}
    low, high = zones_of(step.sport, target, effort)
    return dict.fromkeys(range(low, high + 1), 1 / (high - low + 1))


# Easy sessions done too hard


@dataclass(frozen=True)
class EasySession:
    """A done session the plan had as easy. ``done`` is None when it couldn't be measured."""

    day: date
    sport: str
    name: str
    href: str
    plan: Split
    done: Split | None
    basis: Basis | None = None
    explained: bool = False  # on hills or in heat, which make an easy session harder

    @property
    def above(self) -> float:
        """The share of its time harder than easy."""
        return 1 - self.done.easy_share if self.done else 0.0

    @property
    def too_hard(self) -> bool:
        return self.above > TOO_HARD + (1 - self.plan.easy_share)


@dataclass(frozen=True)
class TooHard:
    """The easy sessions of one sport regularly done too hard."""

    sport: str
    sessions: tuple[EasySession, ...]  # the latest first
    judged: int
    explained: int
    basis: Basis


def easy_too_hard(sessions: Iterable[EasySession]) -> list[TooHard]:
    """Each sport whose easy sessions were regularly too hard, and nothing for the rest."""
    found = []
    every = [s for s in sessions if s.done is not None and s.done.total]
    for sport in SPORTS:
        mine = [s for s in every if s.sport == sport]
        judged = [s for s in mine if not s.explained]
        hard = sorted((s for s in judged if s.too_hard), key=lambda s: s.day, reverse=True)
        if len(hard) < REGULARLY or len(hard) * 2 < len(judged):
            continue
        basis = Counter(s.basis for s in hard).most_common(1)[0][0]
        found.append(TooHard(sport, tuple(hard), len(judged), len(mine) - len(judged), basis))
    return found
