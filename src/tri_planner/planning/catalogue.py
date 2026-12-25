"""What the plan catalogues share: a plan type, the training curve's figures, and the arithmetic of a plan's weeks.

A catalogue (`running.py`; cycling and swimming come next) is a set of plan types (`Template`), each with its goal
types (`GoalType`), its length and what it asks the athlete. Its weeks are built from the same parts, whatever the
sport, and its own module has only the figures and the sessions:

- **Length** (`length`): the weeks from the plan's start to its last day, within the template's fewest and most.
  A date outside them is refused, naming the rule.
- **Phases counted back** from the last week (`phases`): the last week, the taper, Peak, then Build and Base from
  what is left.
- **The training curve** (`Curve`, docs/training-science.md, "Training curve"): how fast the week and the long
  session grow (`grown`, `long_session`) and how often a week is lighter (`lighter`). A catalogue has one `Curve` for
  each `TrainingCurve`; what no curve changes is the catalogue's to keep (`running.RAMP_MOST`).
- **Minutes** are whole fives where the length is the plan's to choose (`five`, `alike`).

Nothing here knows a sport or a race. Pure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..core.settings import GoalType
from .sessions import Phase, monday_of

# An open-ended plan (a habit without an end date) is planned this many weeks ahead.
OPEN_WEEKS = 52


@dataclass(frozen=True)
class Template:
    """One plan type of a catalogue."""

    key: str
    label: str
    # The catalogue's line about it.
    summary: str
    # The goal types it takes, the first the one a plan has when it names none.
    goals: tuple[GoalType, ...]
    # Its fewest and most weeks, the last week included.
    weeks: tuple[int, int]
    # The distances in km it trains for, the first the default; () for none.
    distances: tuple[float, ...] = ()
    # Sessions of its sport a week when the athlete doesn't say, and the fewest and most they can ask for.
    days: int = 3
    days_range: tuple[int, int] = (2, 7)
    # Taper weeks before the last week.
    taper: int = 0
    # A threshold test in each lighter week of Base and Build, so the targets follow the athlete.
    tests: bool = False
    # Its weeks without a date: None for an open-ended plan (`OPEN_WEEKS`).
    default_weeks: int | None = None
    # Whether the Fast training curve is offered: not for a beginner's plan or a return (docs/training-science.md,
    # "Training curve").
    fast: bool = True

    @property
    def needs_race(self) -> bool:
        """An event is all it is for: it can't be planned without its race date."""
        return self.goals == (GoalType.EVENT,)

    def goal(self, asked: GoalType | None) -> GoalType:
        """The plan's goal type: the one asked for, else the template's first. ValueError when it doesn't take it."""
        if asked is None:
            return self.goals[0]
        if asked not in self.goals:
            raise ValueError(f"A {self.label} plan isn't for {_GOAL_WORDS[asked]}.")
        return asked

    def sessions_a_week(self, asked: int | None) -> int:
        """The sessions a week asked for, else the template's usual. ValueError outside what it takes."""
        if asked is None:
            return self.days
        lo, hi = self.days_range
        if not lo <= asked <= hi:
            raise ValueError(f"A {self.label} plan has {lo} to {hi} sessions a week.")
        return asked


_GOAL_WORDS = {
    GoalType.EVENT: "a race",
    GoalType.PERFORMANCE: "a time by a date",
    GoalType.HABIT: "training without a race",
}


@dataclass(frozen=True)
class Curve:
    """One training curve's figures for a plan type (docs/training-science.md, "Training curve")."""

    # The week grows by at most this share a week, or by `least` minutes when that is more.
    ramp: float
    # The long session grows by at most this share a week, or by `long_least` minutes when that is more.
    long_ramp: float
    # Every this-many-th week of Base and Build is lighter.
    lighter_every: int
    least: int = 0
    long_least: int = 0


def five(minutes: float) -> int:
    """Minutes to the nearest five, at least five."""
    return max(5, int(round(minutes / 5) * 5))


def length(template: Template, start: date, last: date) -> int:
    """A plan's weeks from the week of ``start`` to the week of ``last``, both included. ValueError, naming the rule,
    when the template doesn't run that long."""
    total = (monday_of(last) - monday_of(start)).days // 7 + 1
    lo, hi = template.weeks
    if not lo <= total <= hi:
        raise ValueError(
            f"A {template.label} plan runs {lo} to {hi} weeks, its last included. This plan would be {total} weeks."
        )
    return total


def phases(
    total: int, *, last: int, taper: int, peak_from: int = 10, build_most: int = 6, build_least: int = 0
) -> list[Phase]:
    """Each week's phase, counted back from the end: the ``last`` weeks (a race week, a test week) and the ``taper``
    weeks before them are Taper; Peak is 2 weeks in a plan of ``peak_from`` weeks or more, else 1; Build is half the
    weeks left, between ``build_least`` and ``build_most``; Base is the rest. A plan too short for its taper keeps
    four weeks of training before it."""
    taper = min(taper, max(total - last - 4, 0))
    peak = max(min(2 if total >= peak_from else 1, total - last - taper), 0)
    rest = total - last - taper - peak
    build = min(max(rest // 2, build_least), build_most, rest)
    base = rest - build
    return [Phase.BASE] * base + [Phase.BUILD] * build + [Phase.PEAK] * peak + [Phase.TAPER] * (taper + last)


def lighter(position: int, curve: Curve) -> bool:
    """Whether the week at ``position`` (0 for the first, counting the weeks so far) is a lighter one: every
    `Curve.lighter_every`-th."""
    return position % curve.lighter_every == curve.lighter_every - 1


def grown(before: float, curve: Curve, peak: float) -> float:
    """The week's minutes after a loading week of ``before``: up by the curve's ramp, as far as ``peak``, and never
    below ``before`` (a plan that starts above its peak holds it)."""
    most = max(before * (1 + curve.ramp), before + curve.least)
    return min(most, max(peak, before))


def long_session(want: float, before: float | None, curve: Curve, floor: int, cap: int) -> int:
    """The week's long session in whole minutes: ``want`` within ``floor`` and ``cap``, and never more than the
    curve's ramp over the last one (``before``). The floor gives way to the ramp: a plan that starts below it grows
    up to it, a step at a time."""
    want = min(max(want, floor), cap)
    if before is not None:
        want = min(want, max(before * (1 + curve.long_ramp), before + curve.long_least))
    return int(want)


def alike(minutes: int, count: int, most: int, exact: bool = False) -> list[int]:
    """``minutes`` over ``count`` sessions alike, the longest first: whole fives of ``most`` at most each, the odd
    minutes left out, or on the first one when ``exact``."""
    if count <= 0:
        return []
    each = min(minutes // count, most) // 5 * 5
    out = [each] * count
    spare = min(minutes, most * count) - each * count
    for i in range(count):
        if spare >= 5 and out[i] + 5 <= most:
            out[i] += 5
            spare -= 5
    if exact:
        out[0] += min(spare, most - out[0])
    return out
