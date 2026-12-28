"""Planned sessions as watch workouts: steps with a duration or a distance and a numeric target.

The workout library (`workouts.py`) gives each session's structure with zone targets. Here each step gets the numbers a
watch holds it to, from the athlete's thresholds (`zones.py`): watts from FTP, heart rate from threshold heart rate,
run pace from threshold pace and swim pace from CSS. A sport with no threshold gets an open target and the perceived
effort (RPE) as the step's cue. Swim steps are in metres when there is a CSS.

Only swim, bike and run are sent: a brick becomes a ride and a run, strength and other activities are not sent.
Everything here is pure, so the FIT writer (`fit_workout.py`) and the sender (`send_workouts.py`) share it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..core.pool import DEFAULT_POOL
from ..core.settings import DistanceUnit, Settings
from ..core.zones import HEART_RATE_BOUNDS, KM_PER_MILE, POWER_BOUNDS, RUN_PACE_BOUNDS, format_pace, swim_bounds
from ..planning.races import RaceEffort
from ..planning.sessions import Session, Sport
from ..planning.workouts import (
    RACE_BAND,
    RACE_SWIM_BAND_S,
    RPE,
    Part,
    Step,
    Target,
    Workout,
    swim_metres,
    workout,
    zones_of,
)
from ..training.nutrition import SessionFuelling

SENT_SPORTS = (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.BRICK)

# The open end of zone 1 and zone 5, which `zones.py` leaves open ("under 135 W"), as a share of the threshold.
POWER_OPEN = (0.40, 1.50)
HEART_RATE_OPEN = (0.55, 1.10)
RUN_PACE_OPEN = (1.45, 0.90)
# Seconds per 100 m over CSS.
SWIM_OPEN_S = (30, -8)


class Kind(StrEnum):
    """What a step is held to. Pace is seconds per km (run) or per 100 m (swim)."""

    POWER = "power"
    HEART_RATE = "heart_rate"
    PACE = "pace"
    OPEN = "open"


class StepKind(StrEnum):
    WARM_UP = "warmup"
    ACTIVE = "active"
    REST = "rest"
    COOL_DOWN = "cooldown"


@dataclass(frozen=True)
class Goal:
    """A step's target from its easier edge to its harder one: watts or heart rate rise, paces (seconds) fall.
    ``rpe`` is the perceived effort, the only guide when the target is open."""

    kind: Kind
    easier: float = 0
    harder: float = 0
    rpe: str = ""


@dataclass(frozen=True)
class WatchStep:
    kind: StepKind
    seconds: int
    goal: Goal
    label: str
    metres: float | None = None  # a swim step in metres; ``seconds`` is then its expected length
    note: str = ""


@dataclass(frozen=True)
class Repeat:
    """``count`` × the steps (the work, then the rest after it)."""

    count: int
    steps: tuple[WatchStep, ...]


@dataclass(frozen=True)
class WatchWorkout:
    sport: Sport  # swim, bike or run
    name: str
    steps: tuple[WatchStep | Repeat, ...]
    notes: str
    # Part of a brick ("bike" or "run"), so each part is its own workout; empty for other sessions.
    part: str = ""

    @property
    def seconds(self) -> int:
        total = 0
        for s in self.steps:
            if isinstance(s, Repeat):
                total += s.count * sum(x.seconds for x in s.steps)
            else:
                total += s.seconds
        return total


def is_sent(session: Session) -> bool:
    """Whether a session goes to the watch. Not an open-water swim: a watch's swim workouts are for a pool."""
    return session.sport in SENT_SPORTS and not session.open_water


def goal(sport: Sport, target: Target | None, settings: Settings, effort: RaceEffort) -> Goal:
    """The target in numbers: what a watch alerts on."""
    if target is None:
        return Goal(Kind.OPEN, rpe="RPE 1–2")
    low, high = zones_of(sport, target, effort)
    rpe = f"RPE {RPE[low][0]}–{RPE[high][1]}"
    if sport is Sport.BIKE and settings.ftp_w:
        ftp = settings.ftp_w
        share = (effort.bike_ftp - RACE_BAND, effort.bike_ftp + RACE_BAND) if target.race else target.ftp
        if share:
            return Goal(Kind.POWER, round(ftp * share[0]), round(ftp * share[1]), rpe)
        return Goal(Kind.POWER, *_rising([round(ftp * b) for b in POWER_BOUNDS], low, high, ftp, POWER_OPEN), rpe)
    if sport is Sport.RUN and settings.run_threshold_s_per_km:
        threshold = settings.run_threshold_s_per_km
        if target.race:
            s = effort.run_threshold
            return Goal(Kind.PACE, round(threshold / (s - RACE_BAND)), round(threshold / (s + RACE_BAND)), rpe)
        paces = [round(threshold * b) for b in RUN_PACE_BOUNDS]
        slow, fast = _falling(paces, low, high)
        slow = slow if slow is not None else round(threshold * RUN_PACE_OPEN[0])
        fast = fast if fast is not None else round(threshold * RUN_PACE_OPEN[1])
        return Goal(Kind.PACE, slow, fast, rpe)
    if sport is Sport.SWIM and settings.swim_css_s_per_100m:
        css, pool = settings.swim_css_s_per_100m, settings.pool

        # Whole seconds in the pool's unit, as the pages show them, kept per 100 m.
        def edge(pace: float) -> float:
            return pool.pace_stored(round(pool.pace_shown(pace)))

        if target.race:
            pace = css + effort.swim_css_plus_s
            return Goal(Kind.PACE, edge(pace + RACE_SWIM_BAND_S), edge(pace - RACE_SWIM_BAND_S), rpe)
        slow, fast = _falling(swim_bounds(settings), low, high)
        return Goal(
            Kind.PACE,
            pool.pace_stored(slow) if slow is not None else edge(css + SWIM_OPEN_S[0]),
            pool.pace_stored(fast) if fast is not None else edge(css + SWIM_OPEN_S[1]),
            rpe,
        )
    if sport is not Sport.SWIM and settings.threshold_hr:
        thr = settings.threshold_hr
        bpm = [round(thr * b) for b in HEART_RATE_BOUNDS]
        return Goal(Kind.HEART_RATE, *_rising(bpm, low, high, thr, HEART_RATE_OPEN), rpe)
    return Goal(Kind.OPEN, rpe=rpe)


def _rising(values: list[int], low: int, high: int, threshold: int, open_: tuple[float, float]) -> tuple[int, int]:
    """Zones ``low`` to ``high`` of a value that rises with effort, as `workouts.target_text` draws them."""
    lo = values[low - 2] if low > 1 else round(threshold * open_[0])
    hi = round(threshold * open_[1]) if high == 5 else values[3] if high == 4 else values[high - 1] - 1
    return lo, hi


def _falling(values: list[int], low: int, high: int) -> tuple[int | None, int | None]:
    """Zones ``low`` to ``high`` of a pace (seconds fall with effort); None where the zone is open."""
    slow = values[low - 2] if low > 1 else None
    fast = None if high == 5 else values[3] if high == 4 else values[high - 1] + 1
    return slow, fast


_KINDS = {Part.WARM_UP: StepKind.WARM_UP, Part.MAIN: StepKind.ACTIVE, Part.COOL_DOWN: StepKind.COOL_DOWN}


def _amount(step: Step, seconds: int, target: Target | None, settings: Settings, effort: RaceEffort) -> float | None:
    if step.sport is not Sport.SWIM:
        return None
    return step.distance_m or swim_metres(seconds, target, settings, effort)


def _steps(step: Step, settings: Settings, effort: RaceEffort) -> WatchStep | Repeat:
    work = WatchStep(
        _KINDS[step.part],
        step.seconds,
        goal(step.sport, step.target, settings, effort),
        step.label,
        _amount(step, step.seconds, step.target, settings, effort),
        step.note,
    )
    if step.repeats == 1:
        return work
    if not step.rest_seconds:
        return Repeat(step.repeats, (work,))
    rest_goal = goal(step.sport, step.rest, settings, effort) if step.rest else Goal(Kind.OPEN, rpe="")
    label = "walk" if step.rest_label == "walk" else "easy" if step.rest else "rest"
    rest = WatchStep(StepKind.REST, step.rest_seconds, rest_goal, label)
    return Repeat(step.repeats, (work, rest))


def _ending_rest_folded(steps: tuple[WatchStep | Repeat, ...]) -> tuple[WatchStep | Repeat, ...]:
    """A watch repeats the rest after the last repeat too, so the step after a repeat starts that much later: it
    is shortened by the rest, which keeps the workout its planned length (the last rest is easy, like what follows).
    """
    out = list(steps)
    i = 0
    while i < len(out):
        s = out[i]
        left = s.steps[-1].seconds if isinstance(s, Repeat) and len(s.steps) > 1 else 0
        # A step shorter than the rest goes (a two-part cool-down's first part), and the rest comes off the next.
        while left and i + 1 < len(out) and isinstance(nxt := out[i + 1], WatchStep) and nxt.metres is None:
            if nxt.seconds > left:
                out[i + 1] = WatchStep(nxt.kind, nxt.seconds - left, nxt.goal, nxt.label, nxt.metres, nxt.note)
                break
            left -= nxt.seconds
            del out[i + 1]
        i += 1
    return tuple(out)


def from_workout(
    name: str,
    w: Workout,
    settings: Settings,
    effort: RaceEffort | None = None,
    fuelling: SessionFuelling | None = None,
) -> list[WatchWorkout]:
    """One workout per sport in ``w`` (two for a brick), in order."""
    effort = effort or RaceEffort()
    sports: list[Sport] = []
    for s in w.steps:
        if s.sport not in sports:
            sports.append(s.sport)
    fuel = f"Fuelling: {fuelling.detail}" if fuelling is not None and fuelling.card else ""
    out = []
    for sport in sports:
        if sport not in (Sport.SWIM, Sport.BIKE, Sport.RUN):
            continue
        part = sport.value if len(sports) > 1 else ""
        steps = _ending_rest_folded(tuple(_steps(s, settings, effort) for s in w.steps if s.sport is sport))
        title = f"{name} ({'ride' if sport is Sport.BIKE else 'run'})" if part else name
        # Fuelling goes with the first part of a brick: the ride is where the athlete eats.
        notes = " ".join(n for n in (w.note, fuel if sport is sports[0] else "") if n)
        out.append(WatchWorkout(sport, title, steps, notes, part))
    return out


def for_session(
    session: Session,
    minutes: int,
    settings: Settings,
    effort: RaceEffort | None = None,
    fuelling: SessionFuelling | None = None,
) -> list[WatchWorkout]:
    """A planned session's watch workouts at its placed length; none for strength."""
    if not is_sent(session):
        return []
    if session.built is not None:  # built by the athlete from steps (`added.py`)
        return from_workout(session.name, session.built, settings, effort, fuelling)
    w = workout(
        session.name,
        session.sport,
        session.intensity,
        minutes,
        settings.swim_css_s_per_100m,
        session.variant,
        session.work,
        settings.pool,
    )
    return from_workout(session.name, w, settings, effort, fuelling)


# The intervals.icu workout text (its workout builder's format)

_HEADINGS = {StepKind.WARM_UP: "Warmup", StepKind.ACTIVE: "Main set", StepKind.COOL_DOWN: "Cooldown"}


def _duration(seconds: int) -> str:
    """1h2m30s, 12m, 20s."""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return "".join(f"{v}{u}" for v, u in ((h, "h"), (m, "m"), (s, "s")) if v) or "0s"


def _pace(seconds: float, unit: str) -> str:
    return f"{format_pace(seconds)}{unit}"


def target_words(sport: Sport, g: Goal, settings: Settings) -> str:
    """The target in intervals.icu's words: "216-228w", "68-83% LTHR", "4:50/km-5:10/km Pace"."""
    if g.kind is Kind.POWER:
        return f"{g.easier}-{g.harder}w"
    if g.kind is Kind.HEART_RATE:
        thr = settings.threshold_hr or 1
        return f"{round(g.easier / thr * 100)}-{round(g.harder / thr * 100)}% LTHR"
    if g.kind is Kind.PACE:
        if sport is Sport.SWIM:
            pool = settings.pool
            unit = "/100y" if pool.yards else "/100m"
            return f"{_pace(pool.pace_shown(g.harder), unit)}-{_pace(pool.pace_shown(g.easier), unit)} Pace"
        miles = settings.distance_unit is DistanceUnit.MILES
        unit, scale = ("/mi", KM_PER_MILE) if miles else ("/km", 1)
        return f"{_pace(g.harder * scale, unit)}-{_pace(g.easier * scale, unit)} Pace"
    return ""


def _line(sport: Sport, s: WatchStep, settings: Settings) -> str:
    if s.metres:
        # A bare "m" would be minutes: metres are "mtr", yards "y".
        amount = f"{settings.pool.exact(s.metres):.10g}{'y' if settings.pool.yards else 'mtr'}"
    else:
        amount = _duration(s.seconds)
    if s.kind is StepKind.REST and s.label == "rest":
        # A full rest: without this marker "rest" is only a label, and Garmin gets the step as swimming.
        return f"- {amount} intensity=rest"
    target = target_words(sport, s.goal, settings)
    cue = s.label if target or not s.goal.rpe else f"{s.label}, {s.goal.rpe}"
    if s.note:
        cue = f"{cue}. {s.note}"
    return " ".join(p for p in ("-", amount, target, cue) if p)


def intervals_text(w: WatchWorkout, settings: Settings) -> str:
    """The workout as intervals.icu's workout builder writes it: notes first, then a block per part, repeats as
    "3x" over their steps. intervals.icu turns this into the structured workout it sends to Garmin. A swim ends with
    the pool's length ("pool length: 25y"), except in a 25 m pool, which intervals.icu takes when there is none."""
    lines: list[str] = []
    if w.notes:
        lines += [w.notes, ""]
    heading = None
    for s in w.steps:
        if isinstance(s, Repeat):
            if lines and lines[-1]:
                lines.append("")
            lines.append(f"{s.count}x")
            lines += [_line(w.sport, x, settings) for x in s.steps]
            lines.append("")
            heading = None
            continue
        if s.kind is not heading:
            if lines and lines[-1]:
                lines.append("")
            lines.append(_HEADINGS.get(s.kind, ""))
            heading = s.kind
        lines.append(_line(w.sport, s, settings))
    if w.sport is Sport.SWIM and settings.pool != DEFAULT_POOL:
        lines += ["", f"pool length: {settings.pool.length:g}{'y' if settings.pool.yards else 'm'}"]
    return "\n".join(lines).strip() + "\n"
