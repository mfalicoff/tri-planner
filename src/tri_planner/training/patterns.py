"""How the athlete's key sessions went after short nights, low HRV, low readiness and too little carbohydrate, against
the rest (docs/training-science.md, "Patterns in key sessions").

Four comparisons, chosen in advance, with the limits the app already has: nothing here looks for the cut-off or the
pair that shows the most. `compare` splits the key sessions by one of them and says a pattern only when both sides have
enough sessions and chance alone would rarely make the difference; else that there is none, or that it is too early.
`patterns_page.py` gathers the sessions and words the result.

It informs only: neither the plan nor readiness reads it. Pure.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from math import comb

from .intervals import ON_TARGET_SHARE, SetResult, Verdict

# The figures and their backing are in docs/training-science.md; keep the two in step. The false alarms they leave are
# measured in tests/training/test_patterns.py.
WINDOW_DAYS = 365
MIN_SIDE = 8  # sessions on each side before a pattern can be said
PLENTY = 20  # on each side before "no clear difference" can be
RARE = 0.01  # how often chance alone may make a difference this big, for one comparison
MIN_GAP = 0.20  # the least difference worth saying, as a share of the sessions
BLOCK_DAYS = 56  # sessions are compared with others of their sport from the same eight weeks
UNEVEN = 0.25  # how much more of one side may be missing a result


class Factor(StrEnum):
    SLEEP = "sleep"
    HRV = "hrv"
    READINESS = "readiness"
    CARBS = "carbs"


@dataclass(frozen=True)
class KeySession:
    """One hard key session. ``reached`` is None without a result (skipped, or nothing to judge it by); ``low`` says
    for each factor whether the day was a low one, and leaves out what isn't known."""

    day: date
    sport: str
    reached: bool | None
    low: Mapping[Factor, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class Side:
    reached: int = 0
    judged: int = 0
    no_result: int = 0

    @property
    def share(self) -> float:
        return self.reached / self.judged if self.judged else 0.0

    @property
    def every(self) -> int:
        return self.judged + self.no_result

    @property
    def missing(self) -> float:
        return self.no_result / self.every if self.every else 0.0


class Said(StrEnum):
    NO_DATA = "no data"  # nothing known of the factor on any day with a result
    TOO_FEW = "too few"
    UNEVEN = "uneven"
    PATTERN = "pattern"
    UNCLEAR = "unclear"  # enough for a pattern to show, too few to say there is none
    NO_DIFFERENCE = "no difference"


@dataclass(frozen=True)
class Comparison:
    factor: Factor
    said: Said
    low: Side
    other: Side

    @property
    def worse(self) -> bool:
        """The low days went worse."""
        return self.low.share < self.other.share


def reached(result: SetResult) -> bool | None:
    """Whether a main set got to its targets: at least three quarters of its intervals on target or harder. Harder
    than asked is a pacing matter; the question here is whether the athlete could. None without a verdict."""
    if not result.intervals:
        return None
    there = sum(i.verdict in (Verdict.ON_TARGET, Verdict.TOO_HARD) for i in result.intervals)
    return there >= len(result.intervals) * ON_TARGET_SHARE


def compare(factor: Factor, sessions: Iterable[KeySession]) -> Comparison:
    known = [s for s in sessions if factor in s.low]
    low, other = (_side([s for s in known if s.low[factor] is is_low]) for is_low in (True, False))
    return Comparison(factor, _said(factor, known, low, other), low, other)


def _side(sessions: Sequence[KeySession]) -> Side:
    judged = [s for s in sessions if s.reached is not None]
    return Side(sum(s.reached for s in judged), len(judged), len(sessions) - len(judged))


def _said(factor: Factor, known: Sequence[KeySession], low: Side, other: Side) -> Said:
    fewest = min(low.judged, other.judged)
    if not low.judged and not other.judged:
        return Said.NO_DATA
    if fewest < MIN_SIDE:
        return Said.TOO_FEW
    if abs(low.missing - other.missing) > UNEVEN:
        return Said.UNEVEN
    chance, expected = by_chance(factor, known)
    gap = low.share - other.share
    # Within its sport and weeks the difference has to point the way the counts do.
    if chance <= RARE and abs(gap) >= MIN_GAP and (gap < 0) == (low.reached < expected):
        return Said.PATTERN
    return Said.NO_DIFFERENCE if fewest >= PLENTY else Said.UNCLEAR


def by_chance(factor: Factor, sessions: Iterable[KeySession]) -> tuple[float, float]:
    """How often chance alone would share the reached sessions out this unevenly, and how many the low days would have
    on average: Fisher's exact test, two-sided, within each sport and eight weeks and added up (the exact form of the
    Cochran-Mantel-Haenszel test). A sport, a phase or a threshold that makes sessions harder then counts for neither
    side."""
    groups: dict[tuple[str, int], list[KeySession]] = defaultdict(list)
    for s in sessions:
        if s.reached is not None:
            groups[s.sport, s.day.toordinal() // BLOCK_DAYS].append(s)
    ways = [1.0]  # the chance of each number of reached sessions on low days, over the groups so far
    found, expected = 0, 0.0
    for those in groups.values():
        n, good = len(those), sum(bool(s.reached) for s in those)
        low = sum(s.low[factor] for s in those)
        found += sum(s.low[factor] and bool(s.reached) for s in those)
        expected += low * good / n
        here = [comb(good, k) * comb(n - good, low - k) / comb(n, low) for k in range(min(low, good) + 1)]
        ways = [
            sum(ways[i - k] * p for k, p in enumerate(here) if 0 <= i - k < len(ways))
            for i in range(len(ways) + len(here) - 1)
        ]
    return min(1.0, 2 * min(sum(ways[: found + 1]), sum(ways[found:]))), expected
