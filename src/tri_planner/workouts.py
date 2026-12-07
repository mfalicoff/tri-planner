"""The workout library: the structure of every session the plan holds, scaled to its minutes.

Each session name in the plan (`races.py`, `plan.py`) has a builder here that lays out a warm-up, a main set and a
cool-down for a given length. Structures are pure data: durations in seconds and targets as training zones (1 to 5),
a share of FTP for targets narrower than a zone, or the race's own pace. Nothing here reads the database, so the same
structures can later be sent to a watch.

`describe` turns a structure into words in the athlete's own numbers: watts from FTP, paces from threshold pace and
CSS, heart rate from threshold heart rate, and perceived effort (RPE) when there is no threshold at all. The zone
boundaries are the ones in `zones.py`; the reasoning behind the structures is in docs/training-science.md
("Workouts").
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from .plan import Intensity, Session, Sport
from .races import RaceEffort
from .settings import Settings
from .zones import (
    HEART_RATE_BOUNDS,
    POWER_BOUNDS,
    RUN_PACE_BOUNDS,
    SWIM_OFFSETS_S,
    format_pace,
    run_pace_shown,
    run_pace_unit,
)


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
    distance_m: int | None = None

    @property
    def total_seconds(self) -> int:
        return self.repeats * self.seconds + (self.repeats - 1) * self.rest_seconds


@dataclass(frozen=True)
class Workout:
    steps: tuple[Step, ...]
    # A line about the whole workout, for example why a recovery week's interval session is easy.
    note: str = ""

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


def _clamp(x: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, round(x))))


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
        steps.append(Step(Part.COOL_DOWN, sport, cool * 60, EASY, "easy"))
    return Workout(tuple(steps))


def _reps(available_s: int, rep_s: int, rest_s: int, least: int = 2, most: int = 12) -> tuple[int, int]:
    """How many repeats of ``rep_s`` (with ``rest_s`` between) fit in ``available_s``, and the repeat length:
    at least ``least`` repeats, shortened when even those don't fit."""
    count = max(least, min(most, (available_s + rest_s) // (rep_s + rest_s)))
    if count * rep_s + (count - 1) * rest_s > available_s:
        rep_s = max(60, (available_s - (count - 1) * rest_s) // count // 60 * 60)
    return count, rep_s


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
    warm_target: Target = EASY_2,
    note: str = "",
    least: int = 2,
    most: int = 12,
) -> Workout:
    """Warm up for ``warm`` minutes, as many ``rep``-minute repeats as fit, and cool down for the rest."""
    rep_s, rest_s = round(rep * 60), round(rest * 60)
    available = (minutes - warm - cool_least) * 60
    count, rep_s = _reps(available, rep_s, rest_s, least, most)
    main = Step(Part.MAIN, sport, rep_s, target, label, count, rest_s, rest_target, note)
    cool = minutes * 60 - warm * 60 - main.total_seconds
    steps = [Step(Part.WARM_UP, sport, warm * 60, warm_target, "building"), main]
    if cool > 0:
        steps.append(Step(Part.COOL_DOWN, sport, cool, EASY, "easy"))
    return Workout(tuple(steps))


# Swim


def technique(minutes: int) -> Workout:
    warm = _clamp(minutes * 0.2, 5, 10)
    cool = _clamp(minutes * 0.1, 3, 8)
    builds = 4 * 60 + 3 * 30
    drills = minutes * 60 - (warm + cool) * 60 - builds
    count, rep = _reps(drills, 120, 20, least=3, most=15)
    drills_step = Step(
        Part.MAIN,
        Sport.SWIM,
        rep,
        EASY_2,
        "drill, then swim",
        count,
        20,
        None,
        "Pick 2 or 3 drills; swim each length smoothly.",
    )
    used = (warm + cool) * 60 + drills_step.total_seconds + builds
    cool_s = cool * 60 + minutes * 60 - used
    return Workout(
        (
            Step(Part.WARM_UP, Sport.SWIM, warm * 60, EASY_2, "easy"),
            drills_step,
            Step(Part.MAIN, Sport.SWIM, 60, TEMPO, "build", 4, 30, None, "Easy to strong within each one."),
            Step(Part.COOL_DOWN, Sport.SWIM, cool_s, EASY, "easy choice"),
        )
    )


def endurance_swim(minutes: int) -> Workout:
    return _intervals(
        Sport.SWIM,
        minutes,
        warm=_clamp(minutes * 0.15, 5, 10),
        rep=8,
        rest=0.5,
        target=STEADY,
        label="steady",
        rest_target=None,
        warm_target=EASY_2,
        least=1,
    )


def css_intervals(minutes: int) -> Workout:
    return _intervals(
        Sport.SWIM,
        minutes,
        warm=_clamp(minutes * 0.25, 8, 15),
        rep=3.5,
        rest=1 / 3,
        target=THRESHOLD,
        label="at CSS",
        rest_target=None,
        note="Hold the same pace on every repeat.",
        least=3,
    )


def _around(minutes: int, core: int, warm_most: int, cool_least: int = 5) -> tuple[int, int]:
    """Warm-up and cool-down minutes around a ``core`` that must stay whole (a test)."""
    spare = minutes - core
    warm = min(warm_most, max(0, spare - cool_least))
    return warm, spare - warm


def _too_short_for_test(sport: Sport, minutes: int) -> Workout:
    return _steady(sport, minutes, THRESHOLD, "hard")


def swim_test(minutes: int) -> Workout:
    tt400, tt200 = 7 * 60, 4 * 60
    gap = 10 if minutes >= 45 else 5
    if minutes < 11 + gap + 10:
        return _too_short_for_test(Sport.SWIM, minutes)
    warm, cool = _around(minutes, 11 + gap, 15)
    gap, cool = gap * 60, cool * 60
    note = "Your best even effort. Your CSS comes from the two times."
    return Workout(
        (
            Step(Part.WARM_UP, Sport.SWIM, warm * 60, EASY_2, "easy, with a few builds"),
            Step(Part.MAIN, Sport.SWIM, tt400, HARD, "time trial", note=note, distance_m=400),
            Step(Part.MAIN, Sport.SWIM, gap, EASY, "easy"),
            Step(Part.MAIN, Sport.SWIM, tt200, HARD, "time trial", note=note, distance_m=200),
            Step(Part.COOL_DOWN, Sport.SWIM, cool, EASY, "easy"),
        )
    )


def race_pace_swim(minutes: int) -> Workout:
    return _intervals(
        Sport.SWIM,
        minutes,
        warm=_clamp(minutes * 0.3, 5, 10),
        rep=2,
        rest=0.5,
        target=RACE,
        label="at race pace",
        rest_target=None,
        most=4,
    )


# Bike


def sweet_spot(minutes: int) -> Workout:
    return _intervals(
        Sport.BIKE,
        minutes,
        warm=_clamp(minutes * 0.2, 10, 15),
        rep=12,
        rest=4,
        target=SWEET_SPOT,
        label="sweet spot",
        cool_least=8,
        note="Cadence 85–95.",
        most=5,
    )


def race_pace_intervals(minutes: int) -> Workout:
    return _intervals(
        Sport.BIKE, minutes, warm=15, rep=15, rest=5, target=RACE, label="at race pace", cool_least=10, most=5
    )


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
            Step(Part.WARM_UP, Sport.BIKE, warm * 60, EASY_2, "building"),
            Step(Part.MAIN, Sport.BIKE, steady, STEADY, "steady", note="Cadence 85–95."),
            efforts,
            Step(Part.COOL_DOWN, Sport.BIKE, cool * 60, EASY, "easy"),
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
            Step(Part.COOL_DOWN, Sport.BIKE, cool * 60, EASY, "easy"),
        )
    )


# Run


def strides(minutes: int) -> Workout:
    warm, cool = (5, 5) if minutes >= 25 else (0, 3)
    strides = Step(Part.MAIN, Sport.RUN, 20, SPRINT, "strides", 6, 60, EASY, "Fast and relaxed, not a sprint.")
    easy = minutes * 60 - (warm + cool) * 60 - strides.total_seconds
    steps = [Step(Part.WARM_UP, Sport.RUN, warm * 60, EASY, "easy")] if warm else []
    steps += [
        Step(Part.MAIN, Sport.RUN, easy, STEADY, "easy"),
        strides,
        Step(Part.COOL_DOWN, Sport.RUN, cool * 60, EASY, "easy"),
    ]
    return Workout(tuple(steps))


def tempo(minutes: int) -> Workout:
    return _intervals(
        Sport.RUN,
        minutes,
        warm=15,
        rep=8,
        rest=2,
        target=TEMPO,
        label="tempo",
        cool_least=10,
        note="Or the same efforts up a steady hill, jogging down.",
        most=5,
    )


def race_pace_run(minutes: int) -> Workout:
    return _steady(Sport.RUN, minutes, RACE, "at race pace")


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
            Step(Part.COOL_DOWN, Sport.RUN, cool * 60, EASY, "easy"),
        )
    )


# Brick


def brick(minutes: int, race: bool = False) -> Workout:
    run = _clamp(minutes * 0.2 / 5, 3, 8) * 5
    warm = 15
    ride = minutes - run - warm
    cool = 5
    effort = RACE if race else STEADY
    return Workout(
        (
            Step(Part.WARM_UP, Sport.BIKE, warm * 60, EASY_2, "building"),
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
            Step(Part.COOL_DOWN, Sport.RUN, cool * 60, EASY, "walk or jog"),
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
}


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
    build: Callable[[int], Workout]
    # A hard session's structure; a recovery week's easy version of it is a steady session instead.
    hard: bool = False


def _easy(sport: Sport) -> Callable[[int], Workout]:
    return lambda m: _steady(sport, m, EASY_2, "easy")


def _endurance(sport: Sport, note: str = "") -> Callable[[int], Workout]:
    return lambda m: _steady(sport, m, STEADY, "steady", note)


# Session name → its structure. Names are the ones `races.py` gives sessions; tests check every name has an entry.
LIBRARY: dict[str, Entry] = {
    # Swim
    "Technique and drills": Entry(technique),
    "Endurance swim": Entry(endurance_swim),
    "Threshold intervals (CSS)": Entry(css_intervals, hard=True),
    "Threshold swim (CSS)": Entry(css_intervals, hard=True),  # the designs' name for the same session
    "Swim test: 400 m and 200 m time trials (CSS)": Entry(swim_test, hard=True),
    "Easy swim with race-pace efforts": Entry(race_pace_swim),
    "Short swim": Entry(_easy(Sport.SWIM)),
    # Bike
    "Long ride": Entry(_endurance(Sport.BIKE, "Cadence 85–95. Eat and drink from the first 20 minutes.")),
    "Endurance ride": Entry(_endurance(Sport.BIKE, "Cadence 85–95.")),
    "Easy ride": Entry(_easy(Sport.BIKE)),
    "Sweet-spot intervals": Entry(sweet_spot, hard=True),
    "Race-pace intervals": Entry(race_pace_intervals, hard=True),
    "Race-pace ride": Entry(race_pace_ride),
    "Ride with race-pace openers": Entry(openers),
    "Long ride with race-pace efforts": Entry(long_ride_with_efforts),
    "Bike test: 20-minute time trial (FTP)": Entry(bike_test, hard=True),
    # Run
    "Long run": Entry(_endurance(Sport.RUN, "Keep it conversational; walk the steep hills.")),
    "Easy run": Entry(_easy(Sport.RUN)),
    "Short shakeout run": Entry(_easy(Sport.RUN)),
    "Easy run with strides": Entry(strides),
    "Run with strides": Entry(strides),
    "Tempo or hills": Entry(tempo, hard=True),
    "Race-pace run": Entry(race_pace_run, hard=True),
    "Run test: 30-minute time trial (threshold pace)": Entry(run_test, hard=True),
    # Brick
    "Brick: long ride then run": Entry(brick),
    "Race rehearsal brick": Entry(lambda m: brick(m, race=True)),
}

STRENGTH_PREFIX = "Strength: "
RECOVERY_NOTE = "Recovery week: easy throughout, no hard efforts."
_BY_INTENSITY = {Intensity.EASY: EASY_2, Intensity.MODERATE: TEMPO, Intensity.HARD: THRESHOLD}


def workout(name: str, sport: Sport, intensity: Intensity, minutes: int) -> Workout:
    """The structure of a session called ``name``, ``minutes`` long.

    A hard session made easy (a recovery week keeps the name but not the intensity) becomes a steady one. A name
    the library doesn't know is held at its intensity between a warm-up and a cool-down.
    """
    if sport is Sport.STRENGTH:
        return strength(name.removeprefix(STRENGTH_PREFIX).strip().lower(), minutes)
    entry = LIBRARY.get(name)
    if entry is not None and entry.hard and intensity is Intensity.EASY:
        easy = _steady(Sport.BIKE if sport is Sport.BRICK else sport, minutes, STEADY, "steady")
        return Workout(easy.steps, RECOVERY_NOTE)
    main = Sport.BIKE if sport is Sport.BRICK else sport
    if entry is not None:
        built = entry.build(minutes)
        # Far shorter than the plan ever makes it, a structure may not fit: hold the intensity instead.
        if built.total_seconds == minutes * 60 and all(st.seconds > 0 and st.rest_seconds >= 0 for st in built.steps):
            return built
    return _steady(main, minutes, _BY_INTENSITY[intensity], "steady" if intensity is Intensity.EASY else "")


def for_session(session: Session, minutes: int | None = None) -> Workout:
    """The structure of a planned session, at its placed length (a shortened session is scaled down)."""
    return workout(session.name, session.sport, session.intensity, minutes or session.minutes)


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
    """A swim or run target as paces, slow edge first (seconds per 100 m, or per km or mile as the athlete reads
    them; None: open), as `target_text` words them; None without the threshold."""
    if sport is Sport.RUN and settings.run_threshold_s_per_km:
        threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
        if target.race:
            s = effort.run_threshold
            return threshold / (s - RACE_BAND), threshold / (s + RACE_BAND)
        low, high = zones_of(sport, target, effort)
        return _pace_between([round(threshold * b) for b in RUN_PACE_BOUNDS], low, high)
    if sport is Sport.SWIM and settings.swim_css_s_per_100m:
        css = settings.swim_css_s_per_100m
        if target.race:
            plus = effort.swim_css_plus_s
            return css + plus + RACE_SWIM_BAND_S, css + plus - RACE_SWIM_BAND_S
        low, high = zones_of(sport, target, effort)
        return _pace_between([css + o for o in SWIM_OFFSETS_S], low, high)
    return None


def target_text(sport: Sport, target: Target, settings: Settings, effort: RaceEffort) -> str:
    """The target in the athlete's numbers: "216–228 W (88–93% FTP)", "5:35–6:10 /km", "RPE 3–4"."""
    low, high = zones_of(sport, target, effort)
    if sport is Sport.BIKE and settings.ftp_w:
        ftp = settings.ftp_w
        share = target.ftp
        if target.race:
            share = (effort.bike_ftp - RACE_BAND, effort.bike_ftp + RACE_BAND)
        if share:
            pct = f"{round(share[0] * 100)}–{round(share[1] * 100)}% FTP"
            return f"{round(ftp * share[0])}–{round(ftp * share[1])} W ({pct})"
        lo, hi = _between([round(ftp * b) for b in POWER_BOUNDS], low, high)
        return _span(lo, hi, "W")
    if sport is Sport.RUN and settings.run_threshold_s_per_km:
        threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
        unit = run_pace_unit(settings)
        if target.race:
            s = effort.run_threshold
            return _pace_span(threshold / (s - RACE_BAND), threshold / (s + RACE_BAND), unit)
        return _pace_span(*_pace_between([round(threshold * b) for b in RUN_PACE_BOUNDS], low, high), unit)
    if sport is Sport.SWIM and settings.swim_css_s_per_100m:
        css = settings.swim_css_s_per_100m
        if target.race:
            plus = effort.swim_css_plus_s
            return _pace_span(css + plus + RACE_SWIM_BAND_S, css + plus - RACE_SWIM_BAND_S, "/100 m")
        return _pace_span(*_pace_between([css + o for o in SWIM_OFFSETS_S], low, high), "/100 m")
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
        return f"CSS {format_pace(settings.swim_css_s_per_100m)} /100 m"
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


# Typical swim pace in each zone, as seconds per 100 m over CSS, to turn swim time into metres.
SWIM_ZONE_PACE_S = {1: 22, 2: 12, 3: 5, 4: 0, 5: -4}


def swim_metres(seconds: int, target: Target | None, settings: Settings, effort: RaceEffort) -> int | None:
    """Metres swum in ``seconds`` at the target's pace, rounded to 50 m (25 m under 100 m); None without a CSS."""
    if not settings.swim_css_s_per_100m:
        return None
    if target is None:
        plus = SWIM_ZONE_PACE_S[1]
    elif target.race:
        plus = effort.swim_css_plus_s
    else:
        plus = SWIM_ZONE_PACE_S[target.high]
    metres = seconds / (settings.swim_css_s_per_100m + plus) * 100
    step = 25 if metres < 100 else 50
    return max(step, round(metres / step) * step)


def amount(step: Step, seconds: int, target: Target | None, settings: Settings, effort: RaceEffort) -> str:
    if step.distance_m:
        return f"{step.distance_m} m"
    if step.sport is Sport.SWIM and (metres := swim_metres(seconds, target, settings, effort)):
        return f"{metres:,} m"
    return duration_text(seconds)


@dataclass(frozen=True)
class StepText:
    part: str
    sport: Sport
    what: str  # "3 × 12 min sweet spot"
    target: str  # "216–228 W (88–93% FTP), with 4 min easy (under 135 W) between"
    zone: str  # "Z3–Z4"; empty for strength
    main: bool
    brief: str = ""  # the target without its cue or note, for the one-line summary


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


def _step_text(step: Step, settings: Settings, effort: RaceEffort) -> StepText:
    if step.target is None:  # strength
        what = step.label[0].upper() + step.label[1:]
        what = f"{duration_text(step.total_seconds)} {step.label}" if step.part is not Part.MAIN else what
        return StepText(step.part.value, step.sport, what, step.note, "", step.part is Part.MAIN)
    one = amount(step, step.seconds, step.target, settings, effort)
    what = f"{step.repeats} × {one}" if step.repeats > 1 else one
    what = f"{what} {step.label}".strip()
    target = target_text(step.sport, step.target, settings, effort)
    rest = ""
    if step.repeats > 1 and step.rest_seconds:
        gap = duration_text(step.rest_seconds)
        if step.rest is None:  # at the wall: "6 × 200 m at CSS, 20 s rest"
            what += f", {gap} rest"
        else:
            rest = f", with {gap} easy at {target_text(step.sport, step.rest, settings, effort)} between"
    brief = target + rest
    if step.part is Part.MAIN:
        target += _basis_of(step, settings, effort)
    if _is_cue(step.note):  # "216–228 W (88–93% FTP), cadence 85–95, with 4 min easy at under 135 W between"
        target = f"{target}, {step.note[0].lower()}{step.note[1:-1]}{rest}"
    else:
        target = f"{target}{rest}. {step.note}" if step.note else target + rest
    low, high = zones_of(step.sport, step.target, effort)
    main = step.part is Part.MAIN
    return StepText(step.part.value, step.sport, what, target, zone_label(low, high), main, brief)


def _basis_of(step: Step, settings: Settings, effort: RaceEffort) -> str:
    """How a main set's swim or run pace relates to the threshold: " (CSS + 8–18 s)", " (zone 2)"."""
    if step.target is None or step.target.race:
        return ""
    if step.sport is Sport.SWIM and settings.swim_css_s_per_100m:
        slow, fast = pace_range(step.sport, step.target, settings, effort) or (None, None)
        css = settings.swim_css_s_per_100m
        if slow is not None and fast is not None and fast > css:
            return f" (CSS + {round(fast - css)}–{round(slow - css)} s)"
    if step.sport is Sport.RUN and settings.run_threshold_s_per_km and step.target.low == step.target.high:
        return f" (zone {step.target.low})"
    return ""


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


def _summary(steps: tuple[StepText, ...], w: Workout) -> str:
    parts = []
    for s, t in zip(w.steps, steps, strict=True):
        if s.target is None:
            continue
        if s.part is Part.MAIN:
            target = (t.brief or t.target).split(". ")[0]
            what = t.what
            if s.repeats > 1 and s.rest_seconds and s.rest is None:  # the rest at the wall after the target
                what, rest = what.rsplit(", ", 1)
                target = f"{target}, {rest}"
            if s.label.startswith("at "):
                parts.append(f"{what}: {target}")
            elif target.startswith(("faster", "under", "over")):
                parts.append(f"{what} {target}")
            else:
                parts.append(f"{what} at {target}")
        elif s.total_seconds:
            parts.append(f"{duration_text(s.total_seconds)} {s.part.value.lower()}")
    if not parts:
        main = next((t for t in steps if t.main), None)
        return f"{main.what}. {main.target}" if main else ""
    text = ", ".join(parts)
    return text[0].upper() + text[1:] + "."


def describe(w: Workout, sport: Sport, settings: Settings, effort: RaceEffort | None = None) -> Described:
    """The workout in the athlete's numbers, its profile and a one-line summary."""
    effort = effort or RaceEffort()
    steps = tuple(_step_text(s, settings, effort) for s in w.steps)
    minutes = math.ceil(w.total_seconds / 60)
    return Described(
        steps=steps,
        profile=_profile(w, effort),
        summary=_summary(steps, w),
        basis=basis(sport, settings),
        note=w.note,
        minutes=minutes,
        ticks=ticks(minutes),
    )
