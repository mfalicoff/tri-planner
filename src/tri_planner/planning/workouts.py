"""The workout library: the structure of every session the plan holds, scaled to its minutes.

Each session name in the plan (`races.py`, `plan.py`) has a builder here that lays out a warm-up, a main set and a
cool-down for a given length. Structures are pure data: durations in seconds and targets as training zones (1 to 5),
a share of FTP for targets narrower than a zone, or the race's own pace. Nothing here reads the database, so the same
structures can later be sent to a watch.

`describe` turns a structure into words in the athlete's own numbers: watts from FTP, paces from threshold pace and
CSS, heart rate from threshold heart rate, and perceived effort (RPE) when there is no threshold at all. The zone
boundaries are the ones in `zones.py`; the reasoning behind the structures is in docs/training-science.md
("Workouts").

Swims are in metres from the CSS, in whole lengths of the pool (`pool.py`). `describe` gives each swim repeat's time
and Today's one-line `summary` of the main set. A key session's extra folded minutes are a longer warm-up and
cool-down (`work`). `run_walk` is run-walk, `fast_running` whether a run holds any running above zone 2, `purpose`
what a session is for, and `variants` its other versions at the same load.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import lru_cache

from ..core.pool import DEFAULT_POOL, Pool
from ..core.settings import Settings
from ..core.zones import (
    HEART_RATE_BOUNDS,
    POWER_BOUNDS,
    RUN_PACE_BOUNDS,
    SWIM_OFFSETS_S,
    format_pace,
    run_pace_shown,
    run_pace_unit,
    swim_bounds,
    swim_pace_text,
)
from .races import RaceEffort
from .sessions import BIKE_THRESHOLD, BIKE_VO2MAX, OPEN_WATER_SWIM, Intensity, Session, Sport


class Part(StrEnum):
    WARM_UP = "Warm-up"
    MAIN = "Main set"
    COOL_DOWN = "Cool-down"


@dataclass(frozen=True)
class Target:
    """How hard: zones ``low`` to ``high`` (1 to 5). ``ftp`` narrows a bike target to a share of FTP (sweet spot);
    ``race`` means the race's own pace (``RaceEffort``) instead of zones."""

    low: int
    high: int
    ftp: tuple[float, float] | None = None
    race: bool = False


@dataclass(frozen=True)
class Step:
    """One block of a workout: ``repeats`` × ``seconds`` at ``target``, with ``rest_seconds`` at ``rest`` between
    repeats (no rest target: stand at the wall). ``distance_m`` fixes a swim distance (the tests); ``seconds`` is
    then its expected length. Strength steps have no target."""

    part: Part
    sport: Sport
    seconds: int
    target: Target | None
    label: str
    repeats: int = 1
    rest_seconds: int = 0
    rest: Target | None = None
    note: str = ""
    distance_m: float | None = None
    # Words shown instead of the numbers ("Relaxed"); the watch still gets the target.
    cue: str = ""
    # What the rest between repeats is: "easy" (at ``rest``), "walk", or at the wall when ``rest`` is None.
    rest_label: str = "easy"

    @property
    def total_seconds(self) -> int:
        return self.repeats * self.seconds + (self.repeats - 1) * self.rest_seconds


@dataclass(frozen=True)
class Workout:
    steps: tuple[Step, ...]
    # A line about the whole workout, for example why a recovery week's interval session is easy.
    note: str = ""
    # By time and effort whatever the thresholds: open water has no walls to count and no pace clock.
    by_feel: bool = False

    @property
    def total_seconds(self) -> int:
        return sum(s.total_seconds for s in self.steps)


# Building blocks

EASY = Target(1, 1)
EASY_2 = Target(1, 2)
STEADY = Target(2, 2)
TEMPO = Target(3, 3)
THRESHOLD = Target(4, 4)
HARD = Target(4, 5)
SPRINT = Target(5, 5)
RACE = Target(3, 3, race=True)
SWEET_SPOT = Target(3, 4, ftp=(0.88, 0.93))
# The bike's threshold and VO2max repeats: bands inside zones 4 and 5 (docs/training-science.md, "Workouts").
FTP_THRESHOLD = Target(4, 4, ftp=(0.95, 1.0))
FTP_VO2MAX = Target(5, 5, ftp=(1.06, 1.2))

# A swim or run cool-down is by feel; a bike cool-down keeps its numbers (the trainer holds them).
RELAXED = "Relaxed"
RELAXED_STRETCH = "Relaxed, then stretch"


def _clamp(x: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, round(x))))


def _cool_down(sport: Sport, seconds: int) -> list[Step]:
    """A bike cool-down of 10 minutes or more spins down from zone 2 to zone 1, as the designs draw it; a run
    cool-down is relaxed jogging, then stretching."""
    if sport is Sport.BIKE and seconds >= 10 * 60:
        first = seconds // 2 // 60 * 60
        return [
            Step(Part.COOL_DOWN, sport, first, STEADY, "easy"),
            Step(Part.COOL_DOWN, sport, seconds - first, EASY, "spinning"),
        ]
    cue = RELAXED_STRETCH if sport is Sport.RUN else ""
    return [Step(Part.COOL_DOWN, sport, seconds, EASY, "easy", cue=cue)]


def _warm_up(sport: Sport, seconds: int) -> list[Step]:
    """Before bike intervals, a third easy and the rest building into zone 2 (at least 10 minutes in all)."""
    if sport is Sport.BIKE and seconds >= 10 * 60:
        first = seconds // 3 // 60 * 60
        return [
            Step(Part.WARM_UP, sport, first, EASY, "easy"),
            Step(Part.WARM_UP, sport, seconds - first, STEADY, "building"),
        ]
    return [Step(Part.WARM_UP, sport, seconds, EASY_2, "building")]


def _steady(sport: Sport, minutes: int, target: Target = STEADY, label: str = "steady", note: str = "") -> Workout:
    """Warm up, hold one target, cool down."""
    warm = _clamp(minutes * 0.1, 5, 15) if minutes >= 20 else 0
    cool = _clamp(minutes * 0.1, 5, 10) if minutes >= 25 else 0
    main = minutes - warm - cool
    steps = []
    if warm:
        steps.append(Step(Part.WARM_UP, sport, warm * 60, EASY, "easy"))
    steps.append(Step(Part.MAIN, sport, main * 60, target, label, note=note))
    if cool:
        cue = RELAXED_STRETCH if sport is Sport.RUN else ""
        steps.append(Step(Part.COOL_DOWN, sport, cool * 60, EASY, "easy", cue=cue))
    return Workout(tuple(steps))


def _reps(available_s: int, rep_s: int, rest_s: int, least: int = 2, most: int = 12) -> tuple[int, int]:
    """How many repeats of ``rep_s`` (with ``rest_s`` between) fit in ``available_s``, and the repeat length:
    at least ``least`` repeats, shortened when even those don't fit."""
    count = max(least, min(most, (available_s + rest_s) // (rep_s + rest_s)))
    if count * rep_s + (count - 1) * rest_s > available_s:
        rep_s = max(60, (available_s - (count - 1) * rest_s) // count // 60 * 60)
    return count, rep_s


# Before hard work a warm-up is never under 10 minutes, a cool-down never under 5 (docs/training-science.md,
# "Workouts"). Together they take at most this share of a session: a short one shrinks them before its main set.
WARM_UP_LEAST = 10
COOL_DOWN_LEAST = 5
AROUND_SHARE = 0.45


def _shrink(minutes: int, warm: int, cool: int) -> tuple[int, int, bool]:
    """The warm-up and cool-down of an interval session, shrunk (the warm-up first, then the cool-down, to 10 and 5
    minutes at least) so they take at most `AROUND_SHARE` of it, and whether they were."""
    over = warm + cool - math.floor(minutes * AROUND_SHARE)
    if over <= 0:
        return warm, cool, False
    cut = min(over, max(0, warm - WARM_UP_LEAST))
    warm, over = warm - cut, over - cut
    cool -= min(over, max(0, cool - COOL_DOWN_LEAST))
    return warm, cool, True


def _intervals(
    sport: Sport,
    minutes: int,
    *,
    warm: int,
    rep: float,
    rest: float,
    target: Target,
    label: str,
    rest_target: Target | None = EASY,
    cool_least: int = 5,
    note: str = "",
    least: int = 2,
    most: int = 12,
    work: int | None = None,
    count: int | None = None,
) -> Workout:
    """Warm up for ``warm`` minutes, as many ``rep``-minute repeats as fit, and cool down for the rest. With
    ``work`` (seconds) and ``count``, that many repeats making up that much work instead (another version of a
    session), the rest between them shortened, to a minute at least, when they don't fit."""
    rep_s, rest_s = round(rep * 60), round(rest * 60)
    warm, cool_least, shrunk = _shrink(minutes, warm, cool_least)
    available = (minutes - warm - cool_least) * 60
    if work is not None and count is not None:
        rep_s = max(60, round(work / count / 60) * 60)
        if count > 1 and count * rep_s + (count - 1) * rest_s > available:
            rest_s = (available - count * rep_s) // (count - 1) // 30 * 30
        if (count > 1 and rest_s < 60) or count * rep_s + (count - 1) * rest_s > available:
            return Workout(())
    else:
        count, rep_s = _reps(available, rep_s, rest_s, least, most)
        if shrunk:  # a short session: the repeats fill the main set rather than leave a long cool-down
            rep_s = max(rep_s, (available - (count - 1) * rest_s) // count // 60 * 60)
    main = Step(Part.MAIN, sport, rep_s, target, label, count, rest_s, rest_target, note)
    cool = minutes * 60 - warm * 60 - main.total_seconds
    steps = [*_warm_up(sport, warm * 60), main]
    if cool > 0:
        steps += _cool_down(sport, cool)
    return Workout(tuple(steps))


# Swim
#
# Swims are laid out in metres, as a pool session is written: each piece's distance, and its expected time at the
# athlete's CSS (a reference CSS without one), so the session still fills its minutes. The easy swims of the
# warm-up and cool-down take up what the set leaves, rounded to 100 m (50 m under 300 m).

REFERENCE_CSS_S = 120
# Typical swim pace in each zone, as seconds per 100 m over CSS, to turn swim time into metres.
SWIM_ZONE_PACE_S = {1: 22, 2: 12, 3: 5, 4: 0, 5: -4}
# Seconds per 100 m over CSS for drills and kick, slower than easy swimming.
DRILL_PLUS_S = 25
KICK_PLUS_S = 45


def _pace(css: int, target: Target | None, plus: int | None = None) -> float:
    """Expected seconds per 100 m."""
    if plus is None:
        plus = SWIM_ZONE_PACE_S[target.high] if target and not target.race else SWIM_ZONE_PACE_S[3]
    return css + plus


def _piece(
    part: Part,
    css: int,
    pool: Pool,
    distance: int,
    target: Target,
    label: str,
    repeats: int = 1,
    rest: int = 0,
    *,
    plus: int | None = None,
    note: str = "",
    cue: str = "",
) -> Step:
    """``distance`` is in the pool's unit, swum in whole lengths (`Pool.fit`)."""
    metres = pool.fit(distance)
    seconds = max(1, round(metres / 100 * _pace(css, target, plus)))
    return Step(part, Sport.SWIM, seconds, target, label, repeats, rest, None, note, metres, cue)


def _rounded(metres: float, pool: Pool) -> float:
    """An easy swim's metres as a pool session writes them: to 50 (100 from 300), in even lengths."""
    return pool.rounded(pool.exact(metres), hundreds_from=300)


def _swim(minutes: int, css: int, pool: Pool, warm: list[Step], main: list[Step], cool: list[Step]) -> Workout:
    """The pieces, with the warm-up's first swim and the cool-down's first swim taking up the time left over, in
    proportion to their own length. Those two keep their exact seconds; their metres are rounded."""
    fixed = sum(s.total_seconds for s in (*warm[1:], *main, *cool[1:]))
    left = minutes * 60 - fixed
    a, b = warm[0].seconds, cool[0].seconds
    first = max(1, round(left * a / (a + b)))
    second = left - first
    if second <= 0:
        return Workout(())  # doesn't fit: `workout` holds the intensity instead
    out = []
    for s, seconds in ((warm[0], first), (cool[0], second)):
        metres = _rounded(seconds / _pace(css, s.target) * 100, pool)
        out.append(Step(s.part, s.sport, seconds, s.target, s.label, note=s.note, distance_m=metres, cue=s.cue))
    return Workout((out[0], *warm[1:], *main, out[1], *cool[1:]))


def _count(minutes: int, share: float, one: Step, least: int = 1, most: int = 12) -> int:
    """Repeats of ``one`` filling about ``share`` of the session."""
    n = (minutes * 60 * share + one.rest_seconds) / (one.seconds + one.rest_seconds)
    return _clamp(n, least, most)


def _repeated(step: Step, count: int) -> Step:
    return Step(
        step.part, step.sport, step.seconds, step.target, step.label, count, step.rest_seconds, step.rest,
        step.note, step.distance_m, step.cue,
    )  # fmt: skip


def technique(minutes: int, css: int | None = None, pool: Pool = DEFAULT_POOL) -> Workout:
    css = css or REFERENCE_CSS_S
    drill = _piece(
        Part.MAIN,
        css,
        pool,
        50,
        EASY_2,
        "drill",
        1,
        15,
        plus=DRILL_PLUS_S,
        note="Pick 2 or 3 drills; swim each smoothly.",
    )
    relaxed = _piece(Part.MAIN, css, pool, 100, STEADY, "relaxed", 1, 15)
    return _swim(
        minutes,
        css,
        pool,
        [_piece(Part.WARM_UP, css, pool, 300, EASY_2, "easy")],
        [
            _repeated(drill, _count(minutes, 0.3, drill, 4, 16)),
            _repeated(relaxed, _count(minutes, 0.3, relaxed, 3, 10)),
        ],
        [_piece(Part.COOL_DOWN, css, pool, 200, EASY, "easy choice", cue=RELAXED)],
    )


def endurance_swim(
    minutes: int,
    css: int | None = None,
    pool: Pool = DEFAULT_POOL,
    rep: int | None = None,
    rest: int = 30,
    count: int | None = None,
) -> Workout:
    css = css or REFERENCE_CSS_S
    rep = rep or (500 if minutes >= 50 else 400 if minutes >= 35 else 200)
    one = _piece(Part.MAIN, css, pool, rep, STEADY, "steady", 1, rest)
    count = count or _count(minutes, 0.7, one)
    return _swim(
        minutes,
        css,
        pool,
        [
            _piece(Part.WARM_UP, css, pool, 400, EASY_2, "easy"),
            _piece(Part.WARM_UP, css, pool, 50, EASY_2, "drill", 4, 15, plus=DRILL_PLUS_S),
        ],
        [_repeated(one, count)],
        [_piece(Part.COOL_DOWN, css, pool, 200, EASY, "easy choice", cue=RELAXED)],
    )


def css_intervals(
    minutes: int,
    css: int | None = None,
    pool: Pool = DEFAULT_POOL,
    rep: int = 200,
    rest: int = 20,
    count: int | None = None,
) -> Workout:
    """CSS repeats, about 40% of the session; with ``count``, that many ``rep`` repeats."""
    css = css or REFERENCE_CSS_S
    one = _piece(Part.MAIN, css, pool, rep, THRESHOLD, "at CSS", 1, rest)
    count = count or _count(minutes, 0.4, one, 3, 12)
    return _swim(
        minutes,
        css,
        pool,
        [
            _piece(Part.WARM_UP, css, pool, 400, EASY_2, "easy"),
            _piece(Part.WARM_UP, css, pool, 50, TEMPO, "build", 4, 15),
        ],
        [_repeated(one, count)],
        [
            _piece(Part.COOL_DOWN, css, pool, 300, EASY, "easy", cue=RELAXED),
            _piece(Part.COOL_DOWN, css, pool, 200, EASY, "kick", plus=KICK_PLUS_S),
        ],
    )


def race_pace_swim(minutes: int, css: int | None = None, pool: Pool = DEFAULT_POOL) -> Workout:
    css = css or REFERENCE_CSS_S
    one = _piece(Part.MAIN, css, pool, 200, RACE, "at race pace", 1, 30)
    return _swim(
        minutes,
        css,
        pool,
        [
            _piece(Part.WARM_UP, css, pool, 300, EASY_2, "easy"),
            _piece(Part.WARM_UP, css, pool, 50, TEMPO, "build", 4, 15),
        ],
        [_repeated(one, _count(minutes, 0.3, one, 2, 4))],
        [_piece(Part.COOL_DOWN, css, pool, 200, EASY, "easy", cue=RELAXED)],
    )


def speed_set(
    minutes: int,
    css: int | None = None,
    pool: Pool = DEFAULT_POOL,
    rep: int = 50,
    rest: int = 25,
    count: int | None = None,
) -> Workout:
    """Short repeats faster than CSS (zone 5) with rest about half as long as each, 400 to 800 m of them; with
    ``count``, that many ``rep`` repeats."""
    css = css or REFERENCE_CSS_S
    one = _piece(Part.MAIN, css, pool, rep, SPRINT, "fast", 1, rest, note="Fast and smooth: hold your stroke.")
    count = count or _count(minutes, 0.2, one, 8, 16)
    return _swim(
        minutes,
        css,
        pool,
        [
            _piece(Part.WARM_UP, css, pool, 400, EASY_2, "easy"),
            _piece(Part.WARM_UP, css, pool, 50, TEMPO, "build", 4, 15),
        ],
        [_repeated(one, count)],
        [
            _piece(Part.COOL_DOWN, css, pool, 300, EASY, "easy", cue=RELAXED),
            _piece(Part.COOL_DOWN, css, pool, 200, EASY, "kick", plus=KICK_PLUS_S),
        ],
    )


def race_pace_set(
    minutes: int,
    css: int | None = None,
    pool: Pool = DEFAULT_POOL,
    rep: int | None = None,
    rest: int = 30,
    count: int | None = None,
) -> Workout:
    """Long repeats at the race's swim pace with a short rest, about half of the session; with ``count``, that many
    ``rep`` repeats."""
    css = css or REFERENCE_CSS_S
    rep = rep or (400 if minutes >= 50 else 300 if minutes >= 35 else 200)
    one = _piece(Part.MAIN, css, pool, rep, RACE, "at race pace", 1, rest, note="Even pace: the last as the first.")
    count = count or _count(minutes, 0.5, one, 2, 8)
    return _swim(
        minutes,
        css,
        pool,
        [
            _piece(Part.WARM_UP, css, pool, 400, EASY_2, "easy"),
            _piece(Part.WARM_UP, css, pool, 50, TEMPO, "build", 4, 15),
        ],
        [_repeated(one, count)],
        [_piece(Part.COOL_DOWN, css, pool, 200, EASY, "easy", cue=RELAXED)],
    )


def easy_swim(minutes: int, css: int | None = None, pool: Pool = DEFAULT_POOL, note: str = "") -> Workout:
    css = css or REFERENCE_CSS_S
    one = _piece(Part.MAIN, css, pool, 200, EASY_2, "easy", 1, 20, note=note)
    return _swim(
        minutes,
        css,
        pool,
        [_piece(Part.WARM_UP, css, pool, 200, EASY_2, "easy")],
        [_repeated(one, _count(minutes, 0.6, one))],
        [_piece(Part.COOL_DOWN, css, pool, 100, EASY, "easy choice", cue=RELAXED)],
    )


def _around(minutes: int, core: int, warm_most: int, cool_least: int = 5) -> tuple[int, int]:
    """Warm-up and cool-down minutes around a ``core`` that must stay whole (a test)."""
    spare = minutes - core
    warm = min(warm_most, max(0, spare - cool_least))
    return warm, spare - warm


def _too_short_for_test(sport: Sport, minutes: int) -> Workout:
    return _steady(sport, minutes, THRESHOLD, "hard")


# On every open-water swim. The app knows nothing about the water itself (docs/training-science.md).
OPEN_WATER_NOTE = (
    "Never swim alone. The app doesn't know the water's temperature, currents or quality: check them on the day, and "
    "swim in the pool if in doubt. This swim isn't sent to your watch: start an open-water swim on it."
)
OPEN_WATER_SHORT = "Never swim alone."
SIGHTING = "Lift your eyes to sight a landmark every few strokes."


def _open_water(minutes: int, work: Step | None) -> Workout:
    """An open-water swim by time: warm up, ``work`` if any, then steady blocks with a minute easy between, and an
    easy finish. The minutes the blocks don't fill go to the warm-up."""
    cool = _clamp(minutes * 0.1, 5, 10) * 60
    warm = _clamp(minutes * 0.15, 5, 10) * 60
    left = minutes * 60 - warm - cool
    main = []
    if work is not None:
        easy = Step(Part.MAIN, Sport.SWIM, 60, EASY, "easy")
        main = [work, easy]
        left -= work.total_seconds + easy.total_seconds
    if left < 5 * 60:
        return Workout(())
    count, rep_s = _reps(left, 8 * 60, 60, least=1)
    steady = Step(Part.MAIN, Sport.SWIM, rep_s, STEADY, "steady", count, 60 if count > 1 else 0, EASY, SIGHTING)
    warm += left - steady.total_seconds
    return Workout(
        (
            Step(Part.WARM_UP, Sport.SWIM, warm, EASY, "easy", note="Get used to the water before you swim on."),
            *main,
            steady,
            Step(Part.COOL_DOWN, Sport.SWIM, cool, EASY, "easy", cue=RELAXED),
        ),
        OPEN_WATER_NOTE,
        by_feel=True,
    )


def open_water_swim(minutes: int) -> Workout:
    return _open_water(minutes, None)


def open_water_starts(minutes: int) -> Workout:
    note = "Start fast, then settle. Wear your wetsuit if you will race in one."
    return _open_water(minutes, Step(Part.MAIN, Sport.SWIM, 30, HARD, "race starts", 4, 60, EASY, note))


def open_water_race_effort(minutes: int) -> Workout:
    note = "By feel: the effort you will hold in the race."
    return _open_water(minutes, Step(Part.MAIN, Sport.SWIM, 120, RACE, "at race effort", 2, 60, EASY, note))


def swim_test(minutes: int, css: int | None = None, pool: Pool = DEFAULT_POOL) -> Workout:
    """The two time trials, the same length whatever the CSS (it is what they measure)."""
    far, near = pool.test_distances
    tt400, tt200 = 7 * 60, 4 * 60
    gap = 10 if minutes >= 45 else 5
    if minutes < 11 + gap + 10:
        return _too_short_for_test(Sport.SWIM, minutes)
    warm, cool = _around(minutes, 11 + gap, 15)
    gap, cool = gap * 60, cool * 60
    note = (
        f"Your best even effort. Note both times: your CSS per 100 {pool.unit.value} is "
        f"({pool.distance_text(far)} time − {pool.distance_text(near)} time) ÷ "
        f"{round(pool.exact(far - near) / 100, 2):g}, "
        "and Settings works it out from them."
    )
    return Workout(
        (
            Step(Part.WARM_UP, Sport.SWIM, warm * 60, EASY_2, "easy, with a few builds"),
            Step(Part.MAIN, Sport.SWIM, tt400, HARD, "time trial", note=note, distance_m=far),
            Step(Part.MAIN, Sport.SWIM, gap, EASY, "easy"),
            Step(Part.MAIN, Sport.SWIM, tt200, HARD, "time trial", note=note, distance_m=near),
            Step(Part.COOL_DOWN, Sport.SWIM, cool, EASY, "easy", cue=RELAXED),
        )
    )


# Bike


def sweet_spot(
    minutes: int, rep: float = 12, rest: float = 4, work: int | None = None, count: int | None = None
) -> Workout:
    return _intervals(
        Sport.BIKE,
        minutes,
        warm=_clamp(minutes * 0.2, 10, 15),
        rep=rep,
        rest=rest,
        target=SWEET_SPOT,
        label="sweet spot",
        cool_least=8,
        note="Cadence 85–95.",
        most=5,
        work=work,
        count=count,
    )


def race_pace_intervals(
    minutes: int, rep: float = 15, rest: float = 5, work: int | None = None, count: int | None = None
) -> Workout:
    return _intervals(
        Sport.BIKE,
        minutes,
        warm=15,
        rep=rep,
        rest=rest,
        target=RACE,
        label="at race pace",
        cool_least=10,
        most=5,
        work=work,
        count=count,
    )


def tempo_ride(
    minutes: int, rep: float = 15, rest: float = 5, work: int | None = None, count: int | None = None
) -> Workout:
    """Long repeats in zone 3 with easy riding between."""
    return _intervals(
        Sport.BIKE, minutes, warm=_clamp(minutes * 0.2, 10, 15), rep=rep, rest=rest, target=TEMPO, label="tempo",
        cool_least=8, note="Cadence 85–95.", most=4, work=work, count=count,
    )  # fmt: skip


def threshold_ride(
    minutes: int, rep: float = 8, rest: float = 2, work: int | None = None, count: int | None = None
) -> Workout:
    """Repeats at 95–100% of FTP with easy riding a quarter as long as each."""
    return _intervals(
        Sport.BIKE, minutes, warm=15, rep=rep, rest=rest, target=FTP_THRESHOLD, label="threshold", cool_least=10,
        note="Hold the power from the first repeat; don't start above it.", most=5, work=work, count=count,
    )  # fmt: skip


def vo2max_ride(
    minutes: int, rep: float = 4, rest: float = 4, work: int | None = None, count: int | None = None
) -> Workout:
    """Repeats at 106–120% of FTP with easy riding as long as each."""
    return _intervals(
        Sport.BIKE, minutes, warm=15, rep=rep, rest=rest, target=FTP_VO2MAX, label="hard", cool_least=10,
        note="Even repeats: the last as strong as the first. By heart rate, go by effort: very hard.", most=6,
        work=work, count=count,
    )  # fmt: skip


def race_pace_ride(minutes: int) -> Workout:
    return _intervals(
        Sport.BIKE, minutes, warm=15, rep=20, rest=5, target=RACE, label="at race pace", cool_least=10, least=1, most=4
    )


def openers(minutes: int) -> Workout:
    return _intervals(Sport.BIKE, minutes, warm=15, rep=3, rest=3, target=RACE, label="at race pace", most=3)


def long_ride_with_efforts(minutes: int) -> Workout:
    warm = _clamp(minutes * 0.1, 10, 20)
    cool = _clamp(minutes * 0.08, 10, 15)
    available = minutes - warm - cool
    count = _clamp(available * 0.4 / 30, 1, 4)
    efforts = Step(Part.MAIN, Sport.BIKE, 20 * 60, RACE, "at race pace", count, 10 * 60, STEADY)
    steady = available * 60 - efforts.total_seconds
    return Workout(
        (
            *_warm_up(Sport.BIKE, warm * 60),
            Step(Part.MAIN, Sport.BIKE, steady, STEADY, "steady", note="Cadence 85–95."),
            efforts,
            *_cool_down(Sport.BIKE, cool * 60),
        )
    )


def bike_test(minutes: int) -> Workout:
    settle, test = 5, 20
    if minutes < settle + test + 15:
        return _too_short_for_test(Sport.BIKE, minutes)
    warm, cool = _around(minutes, settle + test, 20)
    return Workout(
        (
            Step(Part.WARM_UP, Sport.BIKE, warm * 60, Target(1, 3), "building, with 3 × 1 min hard near the end"),
            Step(Part.MAIN, Sport.BIKE, settle * 60, EASY, "easy"),
            Step(
                Part.MAIN,
                Sport.BIKE,
                test * 60,
                HARD,
                "time trial",
                note="Your best even effort. Your FTP is 95% of the average power.",
            ),
            *_cool_down(Sport.BIKE, cool * 60),
        )
    )


# Run


STRIDES_CUE = {
    "strides": "Fast and relaxed, not a sprint",
    "hill strides": "Up a gentle hill, quick and tall; walk back down",
}
# Each kind of strides: repeats, seconds each, and the walk between.
STRIDES_SET = {"strides": (6, 20, 60), "hill strides": (8, 15, 60)}


def strides(minutes: int, kind: str = "strides") -> Workout:
    """An easy run, then 6 × 20 s strides with a minute's walk (or 8 × 15 s hill strides, walking back down), then
    a short jog. The progression version finishes the easy part with 5 minutes in zone 3 instead of the strides."""
    cool = 3 if minutes < 50 else 5
    if kind == "progression":
        easy = minutes * 60 - cool * 60 - 5 * 60
        finish = Step(Part.MAIN, Sport.RUN, 5 * 60, TEMPO, "progressing to steady", cue="Build to zone 3, smooth")
        main: tuple[Step, ...] = (Step(Part.MAIN, Sport.RUN, easy, STEADY, "easy"), finish)
    else:
        count, seconds, walk = STRIDES_SET[kind]
        rep = Step(
            Part.MAIN, Sport.RUN, seconds, SPRINT, kind, count, walk, EASY, cue=STRIDES_CUE[kind], rest_label="walk"
        )  # fmt: skip
        easy = minutes * 60 - cool * 60 - rep.total_seconds
        main = (Step(Part.MAIN, Sport.RUN, easy, STEADY, "easy"), rep)
    return Workout((*main, Step(Part.COOL_DOWN, Sport.RUN, cool * 60, EASY, "easy", cue=RELAXED)))


def tempo(minutes: int, rep: float = 8, rest: float = 2, work: int | None = None, count: int | None = None) -> Workout:
    return _intervals(
        Sport.RUN,
        minutes,
        warm=15,
        rep=rep,
        rest=rest,
        target=TEMPO,
        label="tempo",
        cool_least=10,
        note="Or the same efforts up a steady hill, jogging down.",
        most=5,
        work=work,
        count=count,
    )


def race_pace_run(minutes: int) -> Workout:
    return _steady(Sport.RUN, minutes, RACE, "at race pace")


# The running plans' sessions (`running.py`, docs/training-science.md, "Running plans").

# The longest continuous tempo block: past it a tempo run is a threshold session, not a comfortably hard one.
TEMPO_MOST = 30


def tempo_run(minutes: int) -> Workout:
    """A continuous tempo block between a 15-minute warm-up and a cool-down of 10 minutes at least: comfortably hard,
    a few words at a time, at most `TEMPO_MOST` minutes."""
    warm, cool, _ = _shrink(minutes, 15, 10)
    block = min(minutes - warm - cool, TEMPO_MOST)
    cool = minutes - warm - block
    return Workout(
        (
            *_warm_up(Sport.RUN, warm * 60),
            Step(Part.MAIN, Sport.RUN, block * 60, TEMPO, "tempo", cue="Comfortably hard, a few words at a time"),
            *_cool_down(Sport.RUN, cool * 60),
        )
    )


def threshold_run(
    minutes: int, rep: float = 6, rest: float = 1, work: int | None = None, count: int | None = None
) -> Workout:
    """Cruise intervals: repeats at threshold pace with a short jog between."""
    return _intervals(
        Sport.RUN, minutes, warm=15, rep=rep, rest=rest, target=THRESHOLD, label="threshold", cool_least=10, most=6,
        work=work, count=count,
    )  # fmt: skip


def vo2max_run(
    minutes: int, rep: float = 3, rest: float = 2, work: int | None = None, count: int | None = None
) -> Workout:
    """Repeats at about 3 to 5 km race effort with an equal-ish jog between."""
    return _intervals(
        Sport.RUN, minutes, warm=15, rep=rep, rest=rest, target=HARD, label="hard", cool_least=10, most=6,
        note="Even repeats: the last as fast as the first.", work=work, count=count,
    )  # fmt: skip


def hill_repeats(
    minutes: int, rep: float = 1.5, rest: float = 2, work: int | None = None, count: int | None = None
) -> Workout:
    """Hard efforts up a steady hill, jogging back down."""
    return _intervals(
        Sport.RUN, minutes, warm=15, rep=rep, rest=rest, target=HARD, label="uphill", cool_least=10, most=10,
        note="Up a steady hill, tall and quick; jog back down. A treadmill at 5–6% does the same.", work=work,
        count=count,
    )  # fmt: skip


def race_pace_repeats(
    minutes: int, rep: float = 4, rest: float = 2, work: int | None = None, count: int | None = None
) -> Workout:
    """Repeats at the goal race's pace, with a jog between: the 5 km and 10 km plans' race-specific session."""
    return _intervals(
        Sport.RUN, minutes, warm=15, rep=rep, rest=rest, target=RACE, label="at race pace", cool_least=10, most=8,
        work=work, count=count,
    )  # fmt: skip


def progression_run(minutes: int) -> Workout:
    """Easy, then steady, then the last part at tempo: about half, a third and a sixth of the main part."""
    warm = _clamp(minutes * 0.1, 5, 10)
    cool = 5
    main = minutes - warm - cool
    last = max(5, main // 6)
    middle = main // 3
    first = main - middle - last
    return Workout(
        (
            Step(Part.WARM_UP, Sport.RUN, warm * 60, EASY, "easy"),
            Step(Part.MAIN, Sport.RUN, first * 60, EASY_2, "easy"),
            Step(Part.MAIN, Sport.RUN, middle * 60, STEADY, "steady"),
            Step(Part.MAIN, Sport.RUN, last * 60, TEMPO, "tempo", cue="Build to it, smooth"),
            *_cool_down(Sport.RUN, cool * 60),
        )
    )


# The share of a long run with a race-pace finish run at race pace, and its most minutes.
RACE_FINISH_SHARE = 0.25
RACE_FINISH_MOST = 45


def long_run_race_finish(minutes: int) -> Workout:
    """A long run whose last quarter (45 minutes at most) is at the goal race's pace, then a short cool-down."""
    warm = _clamp(minutes * 0.1, 10, 15)
    cool = 5
    finish = min(int(minutes * RACE_FINISH_SHARE) // 5 * 5, RACE_FINISH_MOST)
    steady = minutes - warm - cool - finish
    return Workout(
        (
            Step(Part.WARM_UP, Sport.RUN, warm * 60, EASY, "easy"),
            Step(Part.MAIN, Sport.RUN, steady * 60, STEADY, "steady"),
            Step(Part.MAIN, Sport.RUN, finish * 60, RACE, "at race pace"),
            *_cool_down(Sport.RUN, cool * 60),
        )
    )


def time_trial(minutes: int, km: float) -> Workout:
    """A time trial over the plan's distance: a warm-up with strides, the distance at an even best effort, a jog."""
    warm, cool = 15, 10
    if minutes < warm + cool + 10:
        return _too_short_for_test(Sport.RUN, minutes)
    return Workout(
        (
            Step(Part.WARM_UP, Sport.RUN, warm * 60, EASY_2, "easy, with 3 strides"),
            Step(
                Part.MAIN, Sport.RUN, (minutes - warm - cool) * 60, HARD, f"{km:g} km time trial",
                note="Your best even effort over the distance. Your time sets your paces.",
            ),
            Step(Part.COOL_DOWN, Sport.RUN, cool * 60, EASY, "easy", cue=RELAXED_STRETCH),
        )
    )  # fmt: skip


def run_test(minutes: int) -> Workout:
    test = 30
    if minutes < test + 10:
        return _too_short_for_test(Sport.RUN, minutes)
    warm, cool = _around(minutes, test, 15)
    return Workout(
        (
            Step(Part.WARM_UP, Sport.RUN, warm * 60, EASY_2, "easy, with 3 strides"),
            Step(
                Part.MAIN,
                Sport.RUN,
                test * 60,
                HARD,
                "time trial",
                note="Your best even effort, alone. Threshold pace is your average over the 30 minutes.",
            ),
            Step(Part.COOL_DOWN, Sport.RUN, cool * 60, EASY, "easy", cue=RELAXED_STRETCH),
        )
    )


# Brick


def brick_run(minutes: int) -> int:
    """The minutes of a brick's run off the bike, its cool-down included: the last part of the session."""
    return _clamp(minutes * 0.2 / 5, 3, 8) * 5


def brick(minutes: int, race: bool = False) -> Workout:
    run = brick_run(minutes)
    warm = 15
    ride = minutes - run - warm
    cool = 5
    effort = RACE if race else STEADY
    return Workout(
        (
            *_warm_up(Sport.BIKE, warm * 60),
            Step(
                Part.MAIN,
                Sport.BIKE,
                ride * 60,
                effort,
                "at race pace" if race else "steady",
                note="Rehearse your race fuelling." if race else "Cadence 85–95.",
            ),
            Step(
                Part.MAIN,
                Sport.RUN,
                (run - cool) * 60,
                effort,
                "run off the bike",
                note="Change quickly, as in transition.",
            ),
            Step(Part.COOL_DOWN, Sport.RUN, cool * 60, EASY, "walk or jog", cue=RELAXED),
        )
    )


# Strength

EXERCISES = {
    "full body": "Squat, Romanian deadlift, push-up or bench press, row, plank",
    "lower": "Squat, Romanian deadlift, split squat, calf raise, side plank",
    "legs": "Squat, Romanian deadlift, split squat, calf raise, side plank",
    "upper": "Bench press or push-up, row, overhead press, pull-up, plank",
    "push": "Bench press or push-up, overhead press, dips, plank",
    "pull": "Row, pull-up, face pull, back extension, side plank",
    # A threshold test's versions (`planner.strength_versions`): no squats, deadlifts, lunges or jumps by a bike or
    # run test, no pulling, pressing or shoulder work by a swim test.
    "upper body and core": "Bench press or push-up, row, pull-up, plank, dead bug, side plank",
    "lower body and core": "Squat, Romanian deadlift, split squat, calf raise, dead bug, side plank",
    # No gym (a day away, or none at all): nothing but the floor, a chair and a towel.
    "body weight": "Squat, split squat, push-up, towel or table row, glute bridge, calf raise, plank",
    "body weight, upper body and core": "Push-up, towel or table row, pike push-up, plank, dead bug, side plank",
    "body weight, lower body and core": "Squat, split squat, glute bridge, calf raise, dead bug, side plank",
}


def run_walk(minutes: int, run: int = 4, walk: int = 1) -> Workout:
    """Running back from an injury (`Settings.run_limit`): ``run`` minutes of easy running and ``walk`` of walking,
    repeated, the last walk the cool-down; from 30 minutes, a 5-minute brisk walk first (docs/training-science.md,
    "Returning to running"). 20 minutes at 4 and 1 is 4 × (4 min run, 1 min walk)."""
    total = minutes * 60
    warm = 5 * 60 if minutes >= 30 else 0
    rep, rest = min(run * 60, total), walk * 60
    count = max(1, (total - warm) // (rep + rest))
    main = Step(
        Part.MAIN, Sport.RUN, rep, EASY_2, "run", count, rest if count > 1 else 0, EASY, cue="Easy: you can talk",
        rest_label="walk",
    )  # fmt: skip
    steps = [Step(Part.WARM_UP, Sport.RUN, warm, EASY, "brisk walk")] if warm else []
    steps.append(main)
    if cool := total - warm - main.total_seconds:
        steps.append(Step(Part.COOL_DOWN, Sport.RUN, cool, EASY, "walk"))
    note = "Stop if pain builds as you go. If it's worse the next morning, make the next run shorter."
    return Workout(tuple(steps), note)


RUN_WALK = re.compile(r"^Run-walk: (\d+) min run, (\d+) min walk$")


def strength(part: str, minutes: int) -> Workout:
    warm, cool = (10, 5) if minutes >= 40 else (5, 5)
    return Workout(
        (
            Step(Part.WARM_UP, Sport.STRENGTH, warm * 60, None, "mobility and activation"),
            Step(
                Part.MAIN,
                Sport.STRENGTH,
                (minutes - warm - cool) * 60,
                None,
                EXERCISES.get(part, EXERCISES["full body"]),
                note="3 sets of 6–10, stopping 2 reps short of failure.",
            ),
            Step(Part.COOL_DOWN, Sport.STRENGTH, cool * 60, None, "stretch"),
        )
    )


@dataclass(frozen=True)
class Entry:
    build: Callable[..., Workout]
    # A hard session's structure; a recovery week's easy version of it is a steady session instead.
    hard: bool = False
    # A swim laid out in metres from the athlete's CSS and pool: ``build(minutes, css, pool)``.
    swim: bool = False
    # Why it is in the plan, after the phase on session details: "Base · builds threshold".
    purpose: str = ""
    # Other versions of the same session, built like ``build``, with the same purpose and about the same load
    # (stress and time in zones 3 to 5 within `VARIANT_TOLERANCE` of the base, checked by the tests).
    variants: tuple[Callable[..., Workout], ...] = ()


def _easy(sport: Sport, note: str = "") -> Callable[[int], Workout]:
    return lambda m: _steady(sport, m, EASY_2, "easy", note)


def _endurance(sport: Sport, note: str = "") -> Callable[[int], Workout]:
    return lambda m: _steady(sport, m, STEADY, "steady", note)


LEGS_HEAVY = "Stop early if your legs feel heavy."


def _main_set(w: Workout) -> Step | None:
    """The base version's repeated set."""
    return max((s for s in w.steps if s.part is Part.MAIN), key=lambda s: s.repeats, default=None)


def _other_count(base: int, total: float, rep: float, more: bool, rounded: Callable[[float], float]) -> int:
    """How many repeats another version splits the base's ``total`` into: about ``total / rep``, but more than the
    base's ``base`` repeats for a version of shorter ones (``more``) and fewer for longer ones, so the version is a
    different set, not the base with other rests. Of the counts next to that, the one whose repeats, ``rounded``
    as they are written, add up nearest the total. 0: there is no fewer."""
    n = max(1, round(total / rep))
    n = max(n, base + 1) if more else min(n, base - 1)
    near = [c for c in (n - 1, n, n + 1) if c >= 1 and (c > base if more else c < base)]
    if not near:
        return 0
    return min(near, key=lambda c: (abs(c * rounded(total / c) - total), abs(c - n)))


def _same_work(build: Callable[..., Workout], rep: float, rest: float, more: bool) -> Callable[[int], Workout]:
    """Another version of an interval session: about ``rep``-minute repeats making up the base version's work,
    more of them than the base (``more``) or fewer, with rest in the same proportion to the repeat as
    ``rest`` to ``rep``."""

    def version(m: int) -> Workout:
        base = _main_set(build(m))
        if base is None:
            return Workout(())
        work = base.repeats * base.seconds
        count = _other_count(base.repeats, work, rep * 60, more, lambda x: max(60, round(x / 60) * 60))
        if count < 1:
            return Workout(())
        rest_min = max(1.0, round(rest / rep * work / count / 60 / 0.5) * 0.5)
        return build(m, rep, rest_min, work=work, count=count)

    return version


def _pyramid(build: Callable[..., Workout]) -> Callable[[int], Workout]:
    """Another version of an interval session: the base version's repeats as a pyramid, shorter at the ends and
    longer in the middle (5 × 6 minutes as 5, 6, 8, 6 and 5), the same work with the same easy time between. Two
    repeats step up instead (2 × 10 as 8 and 12). None when the base is one block or the steps would be no
    different."""

    def version(m: int) -> Workout:
        base = build(m)
        main = _main_set(base)
        if main is None or main.repeats < 2 or main.target is None:
            return Workout(())
        n, rep = main.repeats, main.seconds
        whole = 60 if rep >= 180 else 30
        height = [i for i in range(n)] if n == 2 else [min(i, n - 1 - i) for i in range(n)]
        raw = [n * h - sum(height) for h in height]
        scale = rep / 3 / max(raw)
        steps_s = [rep + round(x * scale / whole) * whole for x in raw]
        steps_s[n // 2] += n * rep - sum(steps_s)
        if min(steps_s) < whole or len(set(steps_s)) == 1:
            return Workout(())
        out: list[Step] = []
        for s in base.steps:
            if s is not main:
                out.append(s)
                continue
            for i, seconds in enumerate(steps_s):
                if i:
                    out.append(Step(Part.MAIN, main.sport, main.rest_seconds, main.rest or EASY, "easy"))
                out.append(replace(main, seconds=seconds, repeats=1, rest_seconds=0, note=main.note if not i else ""))
        return Workout(tuple(out), base.note)

    return version


# The easy jog between the blocks of a steady run in two blocks and in more, in minutes (shorter blocks need less, and
# the jogs come out of the work), and the shortest block.
BLOCK_JOG = 2
BLOCKS_JOG = 1
BLOCK_LEAST = 8


def _blocks(build: Callable[[int], Workout], blocks: int) -> Callable[[int], Workout]:
    """Another version of a run with one steady block (a tempo run, a race-pace run): ``blocks`` equal ones with a
    jog between (`BLOCK_JOG` minutes for two, `BLOCKS_JOG` for more). The jogs come out of the block, so the session
    is as long. None when a block would be under `BLOCK_LEAST` minutes."""
    jog = (BLOCK_JOG if blocks == 2 else BLOCKS_JOG) * 60

    def version(m: int) -> Workout:
        base = build(m)
        main = next((s for s in base.steps if s.part is Part.MAIN), None)
        if main is None:
            return Workout(())
        rep = (main.seconds - (blocks - 1) * jog) // blocks // 60 * 60
        if rep < BLOCK_LEAST * 60:
            return Workout(())
        split = replace(main, seconds=rep, repeats=blocks, rest_seconds=jog, rest=EASY)
        spare = main.seconds - split.total_seconds
        steps = [split if s is main else s for s in base.steps]
        # Whole minutes a block can't take go to the cool-down.
        if spare and steps[-1].part is Part.COOL_DOWN:
            steps[-1] = replace(steps[-1], seconds=steps[-1].seconds + spare)
        return Workout(tuple(steps), base.note)

    return version


def _same_metres(build: Callable[..., Workout], rep: int, rest: int, more: bool) -> Callable[..., Workout]:
    """Another version of a swim: repeats of about ``rep`` (in the pool's unit) making up the base version's
    distance, more of them than the base (``more``) or fewer."""

    def version(m: int, css: int | None = None, pool: Pool = DEFAULT_POOL) -> Workout:
        base = _main_set(build(m, css, pool))
        if base is None or not base.distance_m:
            return Workout(())
        total = base.repeats * pool.exact(base.distance_m)

        def whole(distance: float) -> float:  # to 50, or 100 from 400
            return pool.exact(pool.rounded(distance, hundreds_from=400))

        count = _other_count(base.repeats, total, whole(rep), more, whole)
        if count < 1:
            return Workout(())
        return build(m, css, pool, whole(total / count), rest, count=count)

    return version


# Versions shared by two names.
CSS_SETS = (_same_metres(css_intervals, 100, 15, more=True), _same_metres(css_intervals, 400, 30, more=False))
ENDURANCE_SWIMS = (
    _same_metres(endurance_swim, 300, 20, more=True),
    _same_metres(endurance_swim, 1000, 45, more=False),
)
STRIDES = (lambda m: strides(m, "hill strides"), lambda m: strides(m, "progression"))

# Session name → its structure. Names are the ones `races.py` and `running.py` give sessions, and the easy versions
# the rules swap in (`easier.EASY_NAMES`); tests check every name has an entry.
LIBRARY: dict[str, Entry] = {
    # Swim
    OPEN_WATER_SWIM: Entry(
        open_water_swim, purpose="open-water practice", variants=(open_water_starts, open_water_race_effort)
    ),
    "Technique and drills": Entry(technique, swim=True, purpose="technique"),
    "Endurance swim": Entry(endurance_swim, swim=True, purpose="builds endurance", variants=ENDURANCE_SWIMS),
    "Threshold intervals (CSS)": Entry(
        css_intervals, hard=True, swim=True, purpose="builds threshold", variants=CSS_SETS
    ),
    # The designs' name for the same session.
    "Threshold swim (CSS)": Entry(css_intervals, hard=True, swim=True, purpose="builds threshold", variants=CSS_SETS),
    "Swim test: 400 m and 200 m time trials (CSS)": Entry(swim_test, hard=True, swim=True, purpose="sets your zones"),
    # In a yard pool (`races.test_name`).
    "Swim test: 400 yd and 200 yd time trials (CSS)": Entry(swim_test, hard=True, swim=True, purpose="sets your zones"),
    "Speed set": Entry(
        speed_set,
        hard=True,
        swim=True,
        purpose="builds speed",
        variants=(_same_metres(speed_set, 100, 45, more=False),),
    ),
    "Race-pace swim": Entry(
        race_pace_set,
        hard=True,
        swim=True,
        purpose="race pace",
        variants=(_same_metres(race_pace_set, 200, 20, more=True), _same_metres(race_pace_set, 800, 45, more=False)),
    ),
    "Easy swim with race-pace efforts": Entry(race_pace_swim, swim=True, purpose="race pace"),
    "Short swim": Entry(easy_swim, swim=True, purpose="easy volume"),
    "Easy swim": Entry(
        lambda m, css=None, pool=DEFAULT_POOL: easy_swim(m, css, pool, LEGS_HEAVY), swim=True, purpose="recovery"
    ),
    # Bike
    "Long ride": Entry(
        _endurance(Sport.BIKE, "Cadence 85–95. Last 20 min may drift to the top of zone 2."), purpose="builds endurance"
    ),
    "Endurance ride": Entry(_endurance(Sport.BIKE, "Cadence 85–95."), purpose="builds endurance"),
    "Easy ride": Entry(_easy(Sport.BIKE), purpose="easy volume"),
    "Easy spin": Entry(_easy(Sport.BIKE, LEGS_HEAVY), purpose="recovery"),
    "Sweet-spot intervals": Entry(
        sweet_spot,
        hard=True,
        purpose="builds threshold",
        variants=(
            _same_work(sweet_spot, 9, 3, more=True),
            _same_work(sweet_spot, 18, 6, more=False),
            _pyramid(sweet_spot),
        ),
    ),
    "Race-pace intervals": Entry(
        race_pace_intervals,
        hard=True,
        purpose="race pace",
        variants=(
            _same_work(race_pace_intervals, 10, 3, more=True),
            _same_work(race_pace_intervals, 20, 6, more=False),
            _pyramid(race_pace_intervals),
        ),
    ),
    "Tempo ride": Entry(
        tempo_ride,
        hard=True,
        purpose="builds endurance at tempo",
        variants=(
            _same_work(tempo_ride, 20, 6, more=False),
            _same_work(tempo_ride, 10, 3, more=True),
            _pyramid(tempo_ride),
        ),
    ),
    BIKE_THRESHOLD: Entry(
        threshold_ride,
        hard=True,
        purpose="builds threshold",
        variants=(
            _same_work(threshold_ride, 12, 3, more=False),
            _same_work(threshold_ride, 5, 1.5, more=True),
            _pyramid(threshold_ride),
        ),
    ),
    BIKE_VO2MAX: Entry(
        vo2max_ride,
        hard=True,
        purpose="builds speed and VO2max",
        variants=(
            _same_work(vo2max_ride, 5, 5, more=False),
            _same_work(vo2max_ride, 3, 3, more=True),
            _pyramid(vo2max_ride),
        ),
    ),
    "Race-pace ride": Entry(race_pace_ride, purpose="race pace"),
    "Ride with race-pace openers": Entry(openers, purpose="race sharpening"),
    "Long ride with race-pace efforts": Entry(long_ride_with_efforts, purpose="race-specific endurance"),
    "Bike test: 20-minute time trial (FTP)": Entry(bike_test, hard=True, purpose="sets your zones"),
    # Run
    "Long run": Entry(
        _endurance(Sport.RUN, "Keep it conversational; walk the steep hills."), purpose="builds endurance"
    ),
    "Easy run": Entry(_easy(Sport.RUN), purpose="easy volume"),
    "Short shakeout run": Entry(_easy(Sport.RUN), purpose="race sharpening"),
    "Easy run with strides": Entry(strides, purpose="easy volume and leg speed", variants=STRIDES),
    "Run with strides": Entry(strides, purpose="easy volume and leg speed", variants=STRIDES),
    "Tempo or hills": Entry(
        tempo,
        hard=True,
        purpose="builds threshold",
        variants=(_same_work(tempo, 12, 3, more=False), _same_work(tempo, 6, 1.5, more=True), _pyramid(tempo)),
    ),
    "Race-pace run": Entry(
        race_pace_run,
        hard=True,
        purpose="race pace",
        variants=(_blocks(race_pace_run, 2), _blocks(race_pace_run, 3)),
    ),
    "Run test: 30-minute time trial (threshold pace)": Entry(run_test, hard=True, purpose="sets your zones"),
    # The running plans' sessions (`running.py`).
    "Recovery run": Entry(_easy(Sport.RUN, LEGS_HEAVY), purpose="recovery"),
    "Continuous 5 km run": Entry(
        _easy(Sport.RUN, "All of it running, no walk breaks: slow down rather than stop."), purpose="your first 5 km"
    ),
    "Tempo run": Entry(
        tempo_run, hard=True, purpose="builds threshold", variants=(_blocks(tempo_run, 2), _blocks(tempo_run, 3))
    ),
    "Threshold intervals": Entry(
        threshold_run,
        hard=True,
        purpose="builds threshold",
        variants=(
            _same_work(threshold_run, 10, 2, more=False),
            _same_work(threshold_run, 15, 3, more=False),
            _pyramid(threshold_run),
        ),
    ),
    "VO2max intervals": Entry(
        vo2max_run,
        hard=True,
        purpose="builds speed and VO2max",
        variants=(
            _same_work(vo2max_run, 5, 3, more=False),
            _same_work(vo2max_run, 2, 1.5, more=True),
            _pyramid(vo2max_run),
        ),
    ),
    "Hill repeats": Entry(
        hill_repeats,
        hard=True,
        purpose="builds strength and speed",
        variants=(
            _same_work(hill_repeats, 3, 3, more=False),
            _same_work(hill_repeats, 1, 1.5, more=True),
        ),
    ),
    "Race-pace repeats": Entry(
        race_pace_repeats,
        hard=True,
        purpose="race pace",
        variants=(
            _same_work(race_pace_repeats, 8, 3, more=False),
            _same_work(race_pace_repeats, 2, 1, more=True),
            _pyramid(race_pace_repeats),
        ),
    ),
    "Progression run": Entry(progression_run, purpose="builds endurance and pace control"),
    "Long run with race-pace finish": Entry(long_run_race_finish, purpose="race-specific endurance"),
    "5 km time trial": Entry(lambda m: time_trial(m, 5), hard=True, purpose="sets your paces"),
    "10 km time trial": Entry(lambda m: time_trial(m, 10), hard=True, purpose="sets your paces"),
    # Brick
    "Brick: long ride then run": Entry(brick, purpose="running off the bike"),
    "Race rehearsal brick": Entry(lambda m: brick(m, race=True), purpose="race rehearsal"),
}

STRENGTH_PREFIX = "Strength: "
STRENGTH_PURPOSE = "strength and durability"
RUN_WALK_PURPOSE = "back to running"
RECOVERY_PURPOSE = "recovery week"
# What a strength session asks for on a day readiness is red (the endurance sessions are made easy instead).
RED_DAY_STRENGTH = "Keep the loads, drop the last set of each exercise if it feels heavy."
RECOVERY_NOTE = "Recovery week: easy throughout, no hard efforts."
_BY_INTENSITY = {Intensity.EASY: EASY_2, Intensity.MODERATE: TEMPO, Intensity.HARD: THRESHOLD}


def _fits(w: Workout, minutes: int) -> bool:
    return (
        bool(w.steps)
        and w.total_seconds == minutes * 60
        and all(st.seconds > 0 and st.rest_seconds >= 0 for st in w.steps)
    )


def structure(w: Workout) -> tuple[tuple[str, int], ...]:
    """A workout's main set as an athlete tells versions apart: what each block is and how many repeats. Two
    versions that differ only in a repeat's length or its rest (2 × 11 min with 3 or 4 minutes easy) have the same
    structure."""
    return tuple((s.label, s.repeats) for s in w.steps if s.part is Part.MAIN)


def _versions(entry: Entry, minutes: int, css: int | None, pool: Pool) -> list[Workout]:
    """The versions of a session that fit ``minutes``, each a different structure: a version that doesn't fit, or
    comes out as an earlier one at this length, is left out."""
    out: list[Workout] = []
    for build in (entry.build, *entry.variants):
        built = build(minutes, css, pool) if entry.swim else build(minutes)
        if _fits(built, minutes) and all(structure(built) != structure(w) for w in out):
            out.append(built)
    return out


def variant_count(
    name: str,
    sport: Sport,
    intensity: Intensity | None = None,
    minutes: int | None = None,
    css: int | None = None,
    pool: Pool = DEFAULT_POOL,
) -> int:
    """How many versions a session's workout has (1: it doesn't vary, as tests and race rehearsals, or a hard
    session made easy, which is held steady). With ``minutes``, the versions that are distinct at that length; the
    season's rotation counts them all (`workout` folds a version left out at a length onto the others)."""
    entry = LIBRARY.get(name) if sport is not Sport.STRENGTH else None
    if entry is None or (entry.hard and intensity is Intensity.EASY):
        return 1
    if minutes is None:
        return 1 + len(entry.variants)
    return max(1, len(_versions(entry, minutes, css, pool)))


def _padded(w: Workout, extra_s: int, css: int | None, pool: Pool) -> Workout:
    """``w`` with ``extra_s`` more seconds of easy work: half on its first warm-up step, the rest on its first
    cool-down step (a swim's metres follow). Unchanged without both."""
    steps = list(w.steps)
    warm = next((i for i, s in enumerate(steps) if s.part is Part.WARM_UP and s.repeats == 1), None)
    cool = next((i for i, s in enumerate(steps) if s.part is Part.COOL_DOWN and s.repeats == 1), None)
    if warm is None or cool is None:
        return w
    first = extra_s // 2 // 60 * 60
    for i, more in ((warm, first), (cool, extra_s - first)):
        s = steps[i]
        seconds = s.seconds + more
        metres = s.distance_m
        if metres is not None:
            metres = _rounded(seconds / _pace(css or REFERENCE_CSS_S, s.target) * 100, pool)
        steps[i] = replace(s, seconds=seconds, distance_m=metres)
    return Workout(tuple(steps), w.note)


def workout(
    name: str,
    sport: Sport,
    intensity: Intensity,
    minutes: int,
    css: int | None = None,
    variant: int = 0,
    work: int = 0,
    pool: Pool = DEFAULT_POOL,
) -> Workout:
    """The structure of a session called ``name``, ``minutes`` long. ``css`` (seconds per 100 m) sets a swim's
    metres; without it they come from a reference CSS. They are whole lengths of ``pool``. ``variant`` picks one of
    its versions (0: the base), counted among those distinct at this length.

    A hard session made easy (a recovery week keeps the name but not the intensity) becomes a steady one. A name
    the library doesn't know is held at its intensity between a warm-up and a cool-down. With ``work`` shorter than
    ``minutes`` (a key session that easy minutes were folded into, `Session.work`), the hard set is the one for
    ``work`` minutes and the rest is a longer warm-up and cool-down: the extra minutes stay easy.
    """
    if sport is Sport.STRENGTH:
        return strength(name.removeprefix(STRENGTH_PREFIX).strip().lower(), minutes)
    if sport is Sport.RUN and (ratio := RUN_WALK.match(name)):
        return run_walk(minutes, int(ratio.group(1)), int(ratio.group(2)))
    entry = LIBRARY.get(name)
    main = Sport.BIKE if sport is Sport.BRICK else sport
    if entry is not None and entry.hard and intensity is Intensity.EASY:
        easy = endurance_swim(minutes, css, pool) if sport is Sport.SWIM else Workout(())
        if not _fits(easy, minutes):
            easy = _steady(main, minutes, STEADY, "steady")
        return Workout(easy.steps, RECOVERY_NOTE)
    if 0 < work < minutes:
        sized = workout(name, sport, intensity, work, css, variant, pool=pool)
        padded = _padded(sized, (minutes - work) * 60, css, pool)
        if padded.total_seconds == minutes * 60:
            return padded
    if entry is not None and variant == 0:
        base = entry.build(minutes, css, pool) if entry.swim else entry.build(minutes)
        if _fits(base, minutes):
            return base
    # Far shorter than the plan ever makes it, a structure may not fit at all: hold the intensity instead.
    if entry is not None and (versions := _versions(entry, minutes, css, pool)):
        return versions[variant % len(versions)]
    return _steady(main, minutes, _BY_INTENSITY[intensity], "steady" if intensity is Intensity.EASY else "")


def purpose(name: str, sport: Sport, intensity: Intensity) -> str:
    """Why a session is in the plan ("builds threshold"); empty for a name the library doesn't know."""
    if sport is Sport.STRENGTH:
        return STRENGTH_PURPOSE
    if sport is Sport.RUN and RUN_WALK.match(name):
        return RUN_WALK_PURPOSE
    entry = LIBRARY.get(name)
    if entry is None:
        return ""
    if entry.hard and intensity is Intensity.EASY:
        return RECOVERY_PURPOSE
    return entry.purpose


def for_session(
    session: Session, minutes: int | None = None, css: int | None = None, pool: Pool = DEFAULT_POOL
) -> Workout:
    """The structure of a planned session, at its placed length (a shortened session is scaled down). A session the
    athlete built from steps is as they built it (`Session.built`)."""
    if session.built is not None:
        return session.built
    return workout(
        session.name,
        session.sport,
        session.intensity,
        minutes or session.minutes,
        css,
        session.variant,
        session.work,
        pool,
    )


# The highest zone of easy running: zone 2, an endurance or long run's "steady". Anything above it (tempo, threshold,
# race pace, strides) is fast running, which stays in daylight or indoors (docs/training-science.md, "Running in the
# dark").
EASY_RUNNING_ZONE = 2


def fast_running(session: Session) -> bool:
    """Whether a run, or a brick's run off the bike, has fast running: a threshold test, or any running step above
    zone 2 (tempo or hills, intervals, race pace, strides, a progression's finish). Easy and recovery runs, long runs
    (zone 2 at most), run-walk and the endurance brick's run are easy; so is a hard run made easy for a recovery week
    or a red day. Rides, swims and strength have no running: never fast."""
    if session.sport not in (Sport.RUN, Sport.BRICK):
        return False
    if session.test:
        return True
    return _fast_running(session.name, session.sport, session.intensity, session.minutes, session.variant, session.work)


@lru_cache(maxsize=1024)
def _fast_running(name: str, sport: Sport, intensity: Intensity, minutes: int, variant: int, work: int) -> bool:
    w = workout(name, sport, intensity, minutes, None, variant, work)
    for step in w.steps:
        if step.sport is not Sport.RUN or step.target is None:
            continue
        if step.target.race or step.target.high > EASY_RUNNING_ZONE:
            return True
    return False


# How far a version may stray from the base: its stress and its minutes in zones 3 to 5, as a share, or by these
# few points or minutes on short sessions, where one repeat's rest is a large share.
VARIANT_TOLERANCE = 0.10
VARIANT_TOLERANCE_TSS = 5
VARIANT_TOLERANCE_MINUTES = 4
# Intensity factor by zone, for comparing versions (the middle of each zone as a share of threshold).
ZONE_IF = {1: 0.5, 2: 0.65, 3: 0.83, 4: 0.97, 5: 1.1}


def stress(w: Workout) -> tuple[float, float]:
    """A workout's stress (hours × IF² × 100, from each step's zone) and its minutes in zones 3 to 5. Rough, but
    the same for every version of a session, which is what comparing them needs."""
    tss = hard = 0.0
    for s in w.steps:
        if s.target is None:
            continue
        work = s.repeats * s.seconds
        rest = (s.repeats - 1) * s.rest_seconds
        factor = sum(s.target.ftp) / 2 if s.target.ftp else ZONE_IF[s.target.high]
        tss += work / 3600 * factor**2 * 100 + rest / 3600 * ZONE_IF[s.rest.high if s.rest else 1] ** 2 * 100
        if s.target.high >= 3 and s.part is not Part.WARM_UP:
            hard += work / 60
    return tss, hard


# In words


# Perceived effort on a 1–10 scale for each zone, used when there is no threshold.
RPE = {1: (1, 2), 2: (3, 4), 3: (5, 6), 4: (7, 8), 5: (9, 10)}
# The share of race pace either side of the race effort.
RACE_BAND = 0.02
RACE_SWIM_BAND_S = 2


def race_zone(sport: Sport, effort: RaceEffort) -> int:
    """The zone the race's pace falls in."""
    if sport is Sport.BIKE:
        return 1 + sum(1 for b in POWER_BOUNDS if effort.bike_ftp >= b)
    if sport is Sport.RUN:
        return 1 + sum(1 for b in RUN_PACE_BOUNDS if 1 / effort.run_threshold <= b)
    return 1 + sum(1 for o in SWIM_OFFSETS_S if effort.swim_css_plus_s <= o)


def zones_of(step_sport: Sport, target: Target, effort: RaceEffort) -> tuple[int, int]:
    if target.race:
        z = race_zone(step_sport, effort)
        return z, z
    return target.low, target.high


def zone_label(low: int, high: int) -> str:
    return f"Z{low}" if low == high else f"Z{low}–Z{high}"


def _between(values: list[int], low: int, high: int) -> tuple[int | None, int | None]:
    """The lower and upper edge of zones ``low`` to ``high`` from four ascending boundaries (None: open), as
    `zones.zones` draws them: a boundary starts the harder zone, except the last, which ends zone 4."""
    upper = None if high == 5 else values[3] if high == 4 else values[high - 1] - 1
    return (values[low - 2] if low > 1 else None), upper


def _pace_between(values: list[int], low: int, high: int) -> tuple[int | None, int | None]:
    """The slow and fast edge of zones ``low`` to ``high`` from four paces, slowest first, as `zones.zones` draws
    them (seconds; None: open)."""
    fast = None if high == 5 else values[3] if high == 4 else values[high - 1] + 1
    return (values[low - 2] if low > 1 else None), fast


def _span(lo: int | None, hi: int | None, unit: str) -> str:
    if lo is None and hi is None:
        return "any"
    if lo is None:
        return f"under {hi + 1} {unit}"
    if hi is None:
        return f"over {lo} {unit}"
    return f"{lo}–{hi} {unit}"


def _pace_span(slow: float | None, fast: float | None, unit: str) -> str:
    if slow is None and fast is None:
        return "any pace"
    if slow is None:  # zone 1: no slower limit
        return f"{format_pace(fast)} {unit} or easier"
    if fast is None:  # zone 5: no faster limit
        return f"faster than {format_pace(slow)} {unit}"
    return f"{format_pace(fast)}–{format_pace(slow)} {unit}"


def pace_range(sport: Sport, target: Target, settings: Settings, effort: RaceEffort) -> tuple | None:
    """A swim or run target as paces, slow edge first (seconds per 100 m or yards of the pool, or per km or mile as
    the athlete reads them; None: open), as `target_text` words them; None without the threshold."""
    if sport is Sport.RUN and settings.run_threshold_s_per_km:
        threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
        if target.race:
            s = effort.run_threshold
            return threshold / (s - RACE_BAND), threshold / (s + RACE_BAND)
        low, high = zones_of(sport, target, effort)
        return _pace_between([round(threshold * b) for b in RUN_PACE_BOUNDS], low, high)
    if sport is Sport.SWIM and settings.swim_css_s_per_100m:
        if target.race:
            pace = settings.swim_css_s_per_100m + effort.swim_css_plus_s
            shown = settings.pool.pace_shown
            return shown(pace + RACE_SWIM_BAND_S), shown(pace - RACE_SWIM_BAND_S)
        low, high = zones_of(sport, target, effort)
        return _pace_between(swim_bounds(settings), low, high)
    return None


def power_range(target: Target, settings: Settings, effort: RaceEffort) -> tuple | None:
    """A bike target in watts, low edge first (None: open), as `target_text` words it; None without an FTP."""
    if not settings.ftp_w:
        return None
    ftp = settings.ftp_w
    share = (effort.bike_ftp - RACE_BAND, effort.bike_ftp + RACE_BAND) if target.race else target.ftp
    if share:
        return round(ftp * share[0]), round(ftp * share[1])
    return _between([round(ftp * b) for b in POWER_BOUNDS], *zones_of(Sport.BIKE, target, effort))


def target_text(sport: Sport, target: Target, settings: Settings, effort: RaceEffort) -> str:
    """The target in the athlete's numbers: "216–228 W (88–93% FTP)", "5:35–6:10 /km", "RPE 3–4"."""
    low, high = zones_of(sport, target, effort)
    if sport is Sport.BIKE and settings.ftp_w:
        share = target.ftp
        if target.race:
            share = (effort.bike_ftp - RACE_BAND, effort.bike_ftp + RACE_BAND)
        if share:
            pct = f"{round(share[0] * 100)}–{round(share[1] * 100)}% FTP"
            return f"{_span(*power_range(target, settings, effort), 'W')} ({pct})"
        return _span(*power_range(target, settings, effort), "W")
    if sport is Sport.RUN and settings.run_threshold_s_per_km:
        threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
        unit = run_pace_unit(settings)
        if target.race:
            s = effort.run_threshold
            return _pace_span(threshold / (s - RACE_BAND), threshold / (s + RACE_BAND), unit)
        return _pace_span(*_pace_between([round(threshold * b) for b in RUN_PACE_BOUNDS], low, high), unit)
    if sport is Sport.SWIM and settings.swim_css_s_per_100m:
        return _pace_span(*pace_range(sport, target, settings, effort), settings.pool.pace_unit)
    if sport is not Sport.SWIM and settings.threshold_hr:
        lo, hi = _between([round(settings.threshold_hr * b) for b in HEART_RATE_BOUNDS], low, high)
        return _span(lo, hi, "bpm")
    a, b = RPE[low][0], RPE[high][1]
    return f"RPE {a}–{b}"


def basis(sport: Sport, settings: Settings) -> str:
    """What the targets are worked out from, as the Workout card's heading shows it."""
    if sport in (Sport.BIKE, Sport.BRICK) and settings.ftp_w:
        return f"FTP {settings.ftp_w} W"
    if sport is Sport.RUN and settings.run_threshold_s_per_km:
        pace = format_pace(run_pace_shown(settings, settings.run_threshold_s_per_km))
        return f"Threshold {pace} {run_pace_unit(settings)}"
    if sport is Sport.SWIM and settings.swim_css_s_per_100m:
        return f"CSS {swim_pace_text(settings, settings.swim_css_s_per_100m)}"
    if sport is Sport.STRENGTH:
        return ""
    if sport is not Sport.SWIM and settings.threshold_hr:
        return f"Threshold heart rate {settings.threshold_hr} bpm"
    return "By feel (RPE 1–10)"


def duration_text(seconds: int) -> str:
    """20 s, 12 min, 1 h 40, 2 h."""
    if seconds < 60:
        return f"{seconds} s"
    minutes = round(seconds / 60)
    if minutes < 120:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d}" if m else f"{h} h"


def swim_metres(seconds: int, target: Target | None, settings: Settings, effort: RaceEffort) -> float | None:
    """Metres swum in ``seconds`` at the target's pace, in even lengths of the pool (whole ones under four); None
    without a CSS."""
    if not settings.swim_css_s_per_100m:
        return None
    if target is None:
        plus = SWIM_ZONE_PACE_S[1]
    elif target.race:
        plus = effort.swim_css_plus_s
    else:
        plus = SWIM_ZONE_PACE_S[target.high]
    pool = settings.pool
    distance = pool.exact(seconds / (settings.swim_css_s_per_100m + plus) * 100)
    step = pool.length if distance < 4 * pool.length else 2 * pool.length
    return pool.metres(max(step, round(distance / step) * step))


def amount(step: Step, seconds: int, target: Target | None, settings: Settings, effort: RaceEffort) -> str:
    if step.distance_m:
        return settings.pool.distance_text(step.distance_m)
    if step.sport is Sport.SWIM and (metres := swim_metres(seconds, target, settings, effort)):
        return settings.pool.distance_text(metres)
    return duration_text(seconds)


@dataclass(frozen=True)
class StepText:
    part: str
    sport: Sport
    what: str  # "3 × 12 min sweet spot"
    target: str  # "216–228 W (88–93% FTP), with 4 min easy (under 135 W) between"
    zone: str  # "Z3–Z4"; empty for strength
    main: bool
    brief: str = ""  # the target without its cue or note
    steps: tuple[int, ...] = ()  # the workout's steps this line shows, by index


@dataclass(frozen=True)
class Block:
    """One bar of the workout profile: its share of the time, its zone, and whether it is work."""

    seconds: int
    zone: int
    work: bool


@dataclass(frozen=True)
class Described:
    steps: tuple[StepText, ...]
    profile: tuple[Block, ...]
    summary: str  # one line for the Today card
    basis: str
    note: str
    minutes: int
    ticks: tuple[str, ...] = field(default=())


CUE_LENGTH = 20
# Labels that say nothing a warm-up or cool-down's own name doesn't ("15 min building").
_PLAIN = ("easy", "building", "steady")


def _what(step: Step, settings: Settings, effort: RaceEffort) -> str:
    """ "6 × 200 m at CSS", "30 min easy"."""
    one = amount(step, step.seconds, step.target, settings, effort)
    what = f"{step.repeats} × {one}" if step.repeats > 1 else one
    return f"{what} {step.label}".strip()


def _at(words: str) -> str:
    """ "at 135–183 W", but "under 135 W" and "faster than 4:42 /km" as they are."""
    return words if words.startswith(("under", "over", "faster", "any")) else f"at {words}"


def per_repeat(step: Step, settings: Settings, effort: RaceEffort) -> str:
    """A hard swim repeat's time from its pace: "3:40–3:50 per 200 m"; empty for easier swims, other sports and
    100 m repeats, whose time is the pace itself."""
    if step.sport is not Sport.SWIM or not step.distance_m or step.target is None:
        return ""
    pool = settings.pool
    d = pool.shown(step.distance_m)
    if d == 100:
        return ""
    if not step.target.race and step.target.low < 3:
        return ""
    slow, fast = pace_range(Sport.SWIM, step.target, settings, effort) or (None, None)
    if slow is None or fast is None:
        return ""
    return f"{format_pace(fast * d / 100)}–{format_pace(slow * d / 100)} per {d} {pool.unit.value}"


def _step_text(step: Step, settings: Settings, effort: RaceEffort) -> StepText:
    if step.target is None:  # strength
        what = step.label[0].upper() + step.label[1:]
        what = f"{duration_text(step.total_seconds)} {step.label}" if step.part is not Part.MAIN else what
        return StepText(step.part.value, step.sport, what, step.note, "", step.part is Part.MAIN)
    what = _what(step, settings, effort)
    target = step.cue or target_text(step.sport, step.target, settings, effort)
    if not step.cue and (each := per_repeat(step, settings, effort)):
        target += f", {each}"
    rest = ""
    if step.repeats > 1 and step.rest_seconds:
        gap = duration_text(step.rest_seconds)
        if step.rest is None:  # at the wall: "6 × 200 m at CSS, 20 s rest"
            what += f", {gap} rest"
        elif step.rest_label == "walk":
            rest = f", with {gap} walk between"
        else:
            rest = f", with {gap} easy at {target_text(step.sport, step.rest, settings, effort)} between"
    brief = target + rest
    if step.part is Part.MAIN and not step.cue:
        target += _basis_of(step, settings, effort)
    if _is_cue(step.note):  # "216–228 W (88–93% FTP), cadence 85–95, with 4 min easy at under 135 W between"
        target = f"{target}, {step.note[0].lower()}{step.note[1:-1]}{rest}"
    else:
        target = f"{target}{rest}. {step.note}" if step.note else target + rest
    low, high = zones_of(step.sport, step.target, effort)
    main = step.part is Part.MAIN
    return StepText(step.part.value, step.sport, what, target, zone_label(low, high), main, brief)


def _group_text(steps: list[Step], settings: Settings, effort: RaceEffort) -> StepText:
    """A warm-up or cool-down of several pieces as one line: "400 m easy, 4 × 50 m build" for a swim; "15 min
    building" with "5 min under 135 W, then 10 min at 135–183 W" for a ride."""
    first = steps[0]
    zones = [zones_of(s.sport, s.target, effort) for s in steps if s.target is not None]
    low, high = min(z[0] for z in zones), max(z[1] for z in zones)
    if first.sport is Sport.SWIM:
        # The easy swim sets the line's pace; builds and kick are by feel within it.
        low, high = zones_of(first.sport, first.target, effort) if first.target else (low, high)
        what = ", ".join(_what(s, settings, effort) for s in steps)
        target = first.cue or target_text(first.sport, Target(low, high), settings, effort)
    else:
        total = sum(s.total_seconds for s in steps)
        what = f"{duration_text(total)} {'building' if first.part is Part.WARM_UP else 'easy'}"
        pieces = []
        for s in steps:
            label = "" if s.label in _PLAIN else f" {s.label}"
            words = target_text(s.sport, s.target, settings, effort) if s.target else ""
            pieces.append(f"{duration_text(s.total_seconds)}{label} {_at(words)}".strip())
        target = first.cue or ", then ".join(pieces)
    return StepText(first.part.value, first.sport, what, target, zone_label(low, high), False, target)


def _texts(w: Workout, settings: Settings, effort: RaceEffort) -> tuple[StepText, ...]:
    """One line per main-set step; a warm-up or cool-down of several pieces is one line."""
    out: list[StepText] = []
    i = 0
    while i < len(w.steps):
        step = w.steps[i]
        j = i + 1
        if step.part is not Part.MAIN and step.target is not None:
            while (
                j < len(w.steps)
                and w.steps[j].part is step.part
                and w.steps[j].sport is step.sport
                and w.steps[j].target is not None
            ):
                j += 1
        group = list(w.steps[i:j])
        text = _group_text(group, settings, effort) if len(group) > 1 else _step_text(step, settings, effort)
        out.append(replace(text, steps=tuple(range(i, j))))
        i = j
    return tuple(out)


def _basis_of(step: Step, settings: Settings, effort: RaceEffort) -> str:
    """How a main set's swim or run pace relates to the threshold: " (CSS + 8–18 s)", " (zone 2)"."""
    if step.target is None or step.target.race:
        return ""
    if step.sport is Sport.SWIM and settings.swim_css_s_per_100m:
        slow, fast = pace_range(step.sport, step.target, settings, effort) or (None, None)
        css = round(settings.pool.pace_shown(settings.swim_css_s_per_100m))
        if slow is not None and fast is not None and fast > css:
            return f" (CSS + {round(fast - css)}–{round(slow - css)} s)"
    if step.sport is Sport.RUN and settings.run_threshold_s_per_km and step.target.low == step.target.high:
        return f" (zone {step.target.low})"
    return ""


def _zone_words(step: Step, words: str, settings: Settings, effort: RaceEffort) -> str:
    """What the one-line summary puts after a target: "zone 2", "zone 2, 55–75% FTP", "CSS + 8–18 s"."""
    target = step.target
    if target is None or target.race or target.ftp or words.startswith("RPE"):
        return ""
    if step.sport is Sport.SWIM:
        return _basis_of(step, settings, effort).strip(" ()")
    low, high = target.low, target.high
    zone = f"zone {low}" if low == high else f"zone {low}–{high}"
    if step.sport is Sport.BIKE and settings.ftp_w and 1 < low and high < 5:
        share = f"{round(POWER_BOUNDS[low - 2] * 100)}–{round(POWER_BOUNDS[high - 1] * 100)}% FTP"
        zone = f"{zone}, {share}"
    return zone


def _is_cue(note: str) -> bool:
    """A short cue that reads inside the target ("Cadence 85–95."), rather than as a sentence after it."""
    return 0 < len(note) <= CUE_LENGTH and note.endswith(".") and ". " not in note and ";" not in note


def _profile(w: Workout, effort: RaceEffort) -> tuple[Block, ...]:
    blocks: list[Block] = []
    for s in w.steps:
        if s.target is None:
            return ()
        low, high = zones_of(s.sport, s.target, effort)
        work = s.part is Part.MAIN
        for i in range(s.repeats):
            if i and s.rest_seconds:
                blocks.append(Block(s.rest_seconds, s.rest.high if s.rest else 1, False))
            blocks.append(Block(s.seconds, high, work))
    return tuple(blocks)


def ticks(minutes: int) -> tuple[str, ...]:
    """Labels under the profile: 0, then every 10, 15, 20, 30 or 60 minutes, then the end ("75 min")."""
    step = next((s for s in (10, 15, 20, 30, 60, 120) if minutes / s <= 5), 120)
    marks = [str(m) for m in range(0, minutes, step) if minutes - m >= step / 2]
    return (*marks, f"{minutes} min")


def summary(w: Workout, settings: Settings, effort: RaceEffort | None = None) -> str:
    """The main set in one line, as Today shows it; the warm-up and cool-down are in the session details.

    "Steady at 135–183 W (zone 2, 55–75% FTP). Cadence 85–95." for one held effort; "30 min easy at 5:26–6:08 /km
    (zone 2), then 6 × 20 s strides with 1 min walk." for several parts.
    """
    effort, settings = effort or RaceEffort(), _by_feel(w, settings)
    mains = [s for s in w.steps if s.part is Part.MAIN]
    if not mains:
        return ""
    if mains[0].target is None:  # strength: the exercises and how hard
        first = mains[0]
        return f"{first.label}. {first.note}".strip() if first.note else f"{first.label}."
    held = len(mains) == 1 and mains[0].repeats == 1 and not mains[0].distance_m
    steps = stepped(mains)
    parts = []
    for s in mains[:1] if steps else mains:
        words = "" if s.cue else target_text(s.sport, s.target, settings, effort)
        if steps:
            what = f"{listed(steps[0])} {s.label}"
        elif held:
            label = s.label or "held"
            what = label[0].upper() + label[1:]
        else:
            what = _what(s, settings, effort)
        text = what
        if words:
            text += f": {words}" if s.label.startswith("at ") else f" {_at(words)}"
            if zone := _zone_words(s, words, settings, effort):
                text += f" ({zone})"
            if each := per_repeat(s, settings, effort):
                text += f", {each}"
        if steps:
            text += f", with {duration_text(steps[1])} easy between"
        if s.repeats > 1 and s.rest_seconds:
            gap = duration_text(s.rest_seconds)
            if s.rest is None:
                text += f", {gap} rest"
            elif s.rest_label == "walk":
                text += f" with {gap} walk"
            else:
                text += f", with {gap} easy between"
        parts.append(text)
    line = ", then ".join(parts)
    notes = list(dict.fromkeys(s.note for s in mains if s.note))
    return " ".join([line[0].upper() + line[1:] + ".", *notes, *([OPEN_WATER_SHORT] if w.by_feel else [])])


def stepped(mains: list[Step]) -> tuple[list[int], int] | None:
    """A pyramid's main set (`_pyramid`): its efforts' seconds, in order, and the easy seconds between them. None
    for any other main set."""
    work, easy = mains[::2], mains[1::2]
    if len(work) < 2 or len(easy) != len(work) - 1:
        return None
    first = work[0]
    same = all(
        s.repeats == 1 and (s.target, s.label, s.sport) == (first.target, first.label, first.sport) for s in work
    )
    gaps = {(s.seconds, s.label, s.repeats) for s in easy}
    if not same or len(gaps) != 1 or easy[0].label != "easy" or len({s.seconds for s in work}) == 1:
        return None
    return [s.seconds for s in work], easy[0].seconds


def listed(seconds: list[int]) -> str:
    """ "5, 6, 8, 6 and 5 min" for whole minutes; each length in full otherwise."""
    if all(s % 60 == 0 for s in seconds):
        each = [str(s // 60) for s in seconds]
        return f"{', '.join(each[:-1])} and {each[-1]} min"
    each = [duration_text(s) for s in seconds]
    return f"{', '.join(each[:-1])} and {each[-1]}"


def _by_feel(w: Workout, settings: Settings) -> Settings:
    """The settings to word a workout with: without the swim CSS for one swum by time and effort."""
    return settings.model_copy(update={"swim_css_s_per_100m": None}) if w.by_feel else settings


def describe(w: Workout, sport: Sport, settings: Settings, effort: RaceEffort | None = None) -> Described:
    """The workout in the athlete's numbers, its profile and a one-line summary."""
    effort, settings = effort or RaceEffort(), _by_feel(w, settings)
    minutes = math.ceil(w.total_seconds / 60)
    return Described(
        steps=_texts(w, settings, effort),
        profile=_profile(w, effort),
        summary=summary(w, settings, effort),
        basis=basis(sport, settings),
        note=w.note,
        minutes=minutes,
        ticks=ticks(minutes),
    )
