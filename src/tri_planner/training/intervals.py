"""Each work interval of a done session against its target: what the session page's pace and power verdicts come from.

`compare` takes a workout's steps and the laps the watch recorded, and says for each work interval what was asked and
what was done (`Interval`), or why there is no verdict (`SetResult.reason`). The laps are matched to the steps as the
watch records them, in order (`matching.match_laps`); laps that don't match get no verdict rather than a guess. Warm-up,
cool-down and rests never count, nor do blocks done by feel (strides, run-walk), which have no numbers to meet.

`pace_check` reads several sessions of these to suggest a new threshold. Pure, and worked out when it is asked for:
nothing is stored. The rules are in docs/training-science.md ("Intervals against their targets").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from ..core.settings import Settings
from ..core.zones import run_pace_shown, run_pace_unit
from ..planning.races import RaceEffort
from ..planning.sessions import Sport
from ..planning.workouts import Part, Step, amount, pace_range, power_range, target_text
from .matching import STEP_DONE, match_laps
from .workout_stats import Lap

# A main set is on target when at least this share of its intervals is.
ON_TARGET_SHARE = 0.75
JUDGED_SPORTS = (Sport.SWIM, Sport.BIKE, Sport.RUN)


class Verdict(StrEnum):
    ON_TARGET = "on target"
    TOO_EASY = "too easy"  # slower, or fewer watts
    TOO_HARD = "too hard"
    CUT_SHORT = "cut short"
    NOT_DONE = "not done"


class Reason(StrEnum):
    """Why a main set has no verdict."""

    NO_TARGET = "no target"  # no threshold for the sport, or a main set by feel
    NOT_ONE = "not one"  # the sport's part isn't one activity
    NO_LAPS = "no laps"
    UNMATCHED = "unmatched"
    NO_VALUE = "no value"  # no power, or no distance


@dataclass(frozen=True)
class Interval:
    """One work interval. ``easier`` and ``harder`` are the target's edges and ``done`` what was done, all in ``unit``
    as the athlete reads them: watts, or seconds per 100 m or yd, km or mile (None: an open edge, or nothing done)."""

    step: int  # the workout step it belongs to, by index in the sport's steps
    amount: str  # "500 m"
    label: str  # "steady"
    target: str  # "2:00–2:10 /100 m"
    easier: float | None
    harder: float | None
    unit: str
    verdict: Verdict
    done: float | None = None
    seconds: float = 0
    metres: float = 0
    hr: float | None = None  # the lap's average heart rate


@dataclass(frozen=True)
class SetResult:
    """The work intervals of one sport of a session, or the ``reason`` there is no verdict."""

    sport: Sport
    intervals: tuple[Interval, ...] = ()
    reason: Reason | None = None

    @property
    def on_target(self) -> int:
        return sum(i.verdict is Verdict.ON_TARGET for i in self.intervals)

    @property
    def met(self) -> bool:
        """The main set as a whole was on target."""
        return bool(self.intervals) and self.on_target >= len(self.intervals) * ON_TARGET_SHARE


def work_steps(steps: Sequence[Step], settings: Settings, effort: RaceEffort) -> dict[int, tuple]:
    """The steps whose repeats are work intervals, by index, with their target's (easier, harder) edges: the main set's,
    without what is done by feel and the easy stretches between harder blocks."""
    main = [s for s in steps if s.part is Part.MAIN and s.target]
    hardest = max((s.target.high for s in main), default=0)
    out = {}
    for i, s in enumerate(steps):
        if s.part is not Part.MAIN or s.target is None or s.cue or s.target.high == 1 < hardest:
            continue
        if s.sport is Sport.BIKE:
            edges = power_range(s.target, settings, effort)
        else:
            edges = pace_range(s.sport, s.target, settings, effort)
        if edges is not None:
            out[i] = edges
    return out


def compare(
    sport: Sport, steps: Sequence[Step], laps: Sequence[Lap], settings: Settings, effort: RaceEffort
) -> SetResult:
    """The work intervals of ``sport``'s ``steps`` against the ``laps`` of the one activity that followed them."""
    work = work_steps(steps, settings, effort)
    if sport not in JUDGED_SPORTS or not work:
        return SetResult(sport, reason=Reason.NO_TARGET)
    if not laps:
        return SetResult(sport, reason=Reason.NO_LAPS)
    matched = match_laps(tuple(steps), tuple((x.seconds, x.metres) for x in laps), tuple(x.rest for x in laps))
    if matched is None:
        return SetResult(sport, reason=Reason.UNMATCHED)
    found = []
    for m in matched:
        if not m.work or m.step not in work:
            continue
        step, (easier, harder) = steps[m.step], work[m.step]
        lap = laps[m.lap] if m.lap is not None else None
        done, unit = _done(sport, lap, settings)
        if lap is not None and lap.rest:
            return SetResult(sport, reason=Reason.UNMATCHED)
        if lap is not None and done is None:
            return SetResult(sport, reason=Reason.NO_VALUE)
        if lap is None:
            verdict = Verdict.NOT_DONE
        elif (lap.metres if m.metres else lap.seconds) < m.planned * STEP_DONE:
            verdict = Verdict.CUT_SHORT
        else:
            verdict = judge(sport, done, easier, harder)
        found.append(
            Interval(
                step=m.step,
                amount=amount(step, step.seconds, step.target, settings, effort),
                label=step.label,
                target=target_text(sport, step.target, settings, effort).split(" (")[0],
                easier=easier,
                harder=harder,
                unit=unit,
                verdict=verdict,
                done=done,
                seconds=lap.seconds if lap else 0,
                metres=lap.metres if lap else 0,
                hr=lap.avg_hr if lap else None,
            )
        )
    return SetResult(sport, tuple(found))


def judge(sport: Sport, done: float, easier: float | None, harder: float | None) -> Verdict:
    """A done pace or power against its target's edges, in the whole seconds or watts the page shows: the target is
    already a range, so no tolerance is added to it."""
    sign = 1 if sport is Sport.BIKE else -1  # watts rise with effort, paces fall
    value = sign * round(done)
    if easier is not None and value < sign * round(easier):
        return Verdict.TOO_EASY
    if harder is not None and value > sign * round(harder):
        return Verdict.TOO_HARD
    return Verdict.ON_TARGET


def _done(sport: Sport, lap: Lap | None, settings: Settings) -> tuple[float | None, str]:
    """What a lap was done at, as the athlete reads it, and its unit."""
    if sport is Sport.BIKE:
        return (lap.avg_power or None if lap else None), "W"
    if sport is Sport.RUN:
        pace = run_pace_shown(settings, lap.seconds / lap.metres * 1000) if lap and lap.metres else None
        return pace, run_pace_unit(settings)
    pace = settings.pool.pace_shown(lap.seconds / lap.metres * 100) if lap and lap.metres else None
    return pace, settings.pool.pace_unit
