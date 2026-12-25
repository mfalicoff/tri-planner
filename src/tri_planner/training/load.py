"""Training load: a training stress score (TSS) per activity, and fitness, fatigue and form per day.

TSS puts every session on one scale: 100 is one hour at threshold. Each activity is scored with the best data it
has (see ``activity_stress``); a planned session is scored as it will be once done to its targets (``session_tss``), or
from its duration and intensity when it will be logged by hand. Fitness is the
exponentially weighted average of daily TSS over 42 days, fatigue over 7 days, and form is fitness minus fatigue
(the fitness–fatigue model). The backing and evidence level of each formula is in docs/training-science.md; keep the
two in step.

Thresholds (FTP, run threshold pace, swim CSS, threshold heart rate) come from the athlete's test results in
Settings. Without them endurance activities are scored from heart rate against Garmin's zones, and anything without
power, pace or heart rate from duration times a perceived effort: the athlete's own out of 10 when they gave one,
in the app or on the watch (``feel.py``), else an assumed one. Run pace is grade-adjusted when the FIT file has
altitude, so a hilly run scores what it cost.

A session the athlete logged by hand is scored from its minutes and their effort out of 10 (``logged_tss``). Without
any synced activity the athlete's past is what they logged, and the plan for what they didn't (``no_source_days``),
and fitness and fatigue start from the training they did before the plan instead of from zero.

The load of a few days reads only their activities (`actual_by_day` with a date range), and the FIT summaries in one
query (`fit_summaries`). Days ahead are projected from the solved weeks (`seed_load` is where they start without a
data source). What a planned session scores from its length and intensity alone, and the factors behind it, are in
`planning/planned_load.py` (the plan needs them too) and keep their names here.
"""

from __future__ import annotations

import io
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum
from statistics import median

import fitdecode

from ..core.settings import Settings
from ..planning.activity import PLANNED_EFFORT, Activity, SessionLog, is_multisport, log_day
from ..planning.course import FLAT_COST, running_cost
from ..planning.plan import race_pace, starting_hours
from ..planning.planned_load import (
    FITNESS_DAYS,
    effort_tss,
    fixed_tss,
    placement_tss,
    tss,
)
from ..planning.plans import SessionSettings
from ..planning.races import RaceEffort
from ..planning.sessions import Intensity, Session, Sport, Week
from ..planning.week_types import Placement, Schedule
from ..planning.workouts import SWIM_ZONE_PACE_S, ZONE_IF, Step, Target, for_session, zones_of
from ..sources.hr_zones import HeartRateZones, _number, _positive, heart_rate_zones
from ..sources.macrofactor import without_duplicates
from ..storage.jobs import Job
from ..storage.store import Store
from .feel import NO_FEEL, feels
from .matching import kept_logs

FATIGUE_DAYS = 7
FORM_FLOOR = -30  # the red line on the chart: form below it is a sign of too much fatigue

# An effort this many points over the plan's is well above what the session is for (docs/training-science.md).
EFFORT_ABOVE = 2

# The 30-second rolling average behind normalised power.
NP_WINDOW_S = 30
# A gap between FIT records longer than this is a pause, not riding or running.
MAX_GAP_S = 10
MOVING_SPEED = 0.5  # m/s; slower counts as stopped
# Grade adjustment: the grade is measured over at least this much distance, to ride out altitude noise.
GRADE_SEGMENT_M = 20.0


# Thresholds


@dataclass(frozen=True)
class Thresholds:
    """What an activity is scored against. Any of them may be unknown."""

    ftp_w: float | None = None
    run_pace_s_per_km: float | None = None  # threshold pace
    swim_css_s_per_100m: float | None = None  # critical swim speed, as a pace
    threshold_hr: float | None = None
    resting_hr: float | None = None


def thresholds_for(
    sport: str, zones: dict[str, HeartRateZones], resting_hr: float | None, settings: Settings | None = None
) -> Thresholds:
    """Thresholds for a sport: the athlete's from Settings, and heart rate from the threshold heart rate in Settings,
    else the sport's own Garmin zones, else the default ones."""
    z = zones.get(sport) or zones.get("default") or HeartRateZones()
    default = zones.get("default") or HeartRateZones()
    threshold = (settings.threshold_hr if settings else None) or z.threshold() or default.threshold()
    return Thresholds(
        ftp_w=settings.ftp_w if settings else None,
        run_pace_s_per_km=settings.run_threshold_s_per_km if settings else None,
        swim_css_s_per_100m=settings.swim_css_s_per_100m if settings else None,
        threshold_hr=threshold,
        resting_hr=z.resting_hr or default.resting_hr or resting_hr,
    )


def threshold_hr_source(sport: str, zones: dict[str, HeartRateZones], settings: Settings) -> str:
    """Where the threshold heart rate of `thresholds_for` comes from, in the pages' words; "" without one."""
    if settings.threshold_hr:
        return "from Settings"
    z = next((z for z in (zones.get(sport), zones.get("default")) if z and z.threshold()), None)
    if z is None:
        return ""
    return "from Garmin" if z.threshold_hr else "estimated from your heart rate zones in Garmin"


def recent_resting_hr(store: Store, today: date, days: int = 14) -> float | None:
    """The median resting heart rate over the last two weeks, from any source."""
    since = today - timedelta(days=days)
    values = [h.resting_hr for h in store.health() if h.resting_hr and since <= h.day <= today]
    return float(median(values)) if values else None


# Formulas


def power_tss(seconds: float, normalized_power: float, ftp_w: float) -> float:
    """Coggan's TSS from normalised power: IF = NP / FTP."""
    return tss(seconds, normalized_power / ftp_w)


def run_pace_tss(seconds: float, speed_mps: float, threshold_pace_s_per_km: float) -> float:
    """Run TSS from pace: IF = speed / threshold speed."""
    return tss(seconds, speed_mps / (1000 / threshold_pace_s_per_km))


def swim_tss(seconds: float, speed_mps: float, css_s_per_100m: float) -> float:
    """Swim TSS from pace against CSS. Water resistance grows steeply with speed, so IF is cubed: hours × IF³ × 100."""
    intensity_factor = speed_mps / (100 / css_s_per_100m)
    return seconds / 3600 * intensity_factor**3 * 100


def heart_rate_tss(seconds: float, avg_hr: float, threshold_hr: float, resting_hr: float) -> float:
    """TSS from heart rate: IF is the average's share of the heart rate reserve up to threshold."""
    if threshold_hr <= resting_hr:
        raise ValueError("Threshold heart rate must be above resting heart rate.")
    intensity_factor = min(max((avg_hr - resting_hr) / (threshold_hr - resting_hr), 0.0), 1.5)
    return tss(seconds, intensity_factor)


def effort_factor(effort: int) -> float:
    """The intensity factor of a logged effort, 1 (very easy) to 10 (all out)."""
    return 0.5 + 0.05 * effort


class EffortFelt(StrEnum):
    NORMAL = "normal"
    ABOVE = "above"
    UNKNOWN = "unknown"


def effort_felt(effort: int | None, intensity: Intensity | str | None, all_out: bool = False) -> EffortFelt:
    """Whether a done session's effort was normal for what the session was for, or well above it. Unknown without an
    effort or an ``intensity`` (a workout that wasn't planned). An ``all_out`` session (a threshold test) is meant to
    be as hard as it can be, so no effort is above it."""
    if effort is None or intensity is None:
        return EffortFelt.UNKNOWN
    if not all_out and effort >= PLANNED_EFFORT[str(intensity)] + EFFORT_ABOVE:
        return EffortFelt.ABOVE
    return EffortFelt.NORMAL


def logged_tss(log: SessionLog) -> float:
    """TSS of a session logged done: its minutes at its effort (moderate when none was given)."""
    return tss(log.minutes * 60, effort_factor(log.effort or PLANNED_EFFORT["moderate"]))


def graded_distance(points: Sequence[tuple[float, float]]) -> float | None:
    """Flat-ground distance that would cost as much as a course of (distance m, altitude m) points.

    Each stretch of at least 20 m counts its distance times the cost of running at its grade over the cost on the
    flat. None without at least two points.
    """
    if len(points) < 2:
        return None
    total = 0.0
    start_d, start_alt = points[0]
    for d, alt in points[1:]:
        run = d - start_d
        if run < GRADE_SEGMENT_M:
            continue
        total += run * running_cost((alt - start_alt) / run) / FLAT_COST
        start_d, start_alt = d, alt
    rest = points[-1][0] - start_d
    if rest > 0:
        total += rest  # a last stretch too short to measure a grade on counts as flat
    return total


def normalized_power(samples: Sequence[tuple[float, float]]) -> float | None:
    """Normalised power from (seconds since start, watts) samples, recorded every second or less often.

    Each sample holds until the next one (pauses longer than 10 s are left out), then the 30-second rolling
    average is raised to the 4th power, averaged, and its 4th root taken.
    """
    per_second: list[float] = []
    for (t, watts), (t_next, _) in zip(samples, samples[1:], strict=False):
        gap = round(t_next - t)
        if 0 < gap <= MAX_GAP_S:
            per_second.extend([max(watts, 0.0)] * gap)
    if len(per_second) < NP_WINDOW_S:
        return None
    window = sum(per_second[:NP_WINDOW_S])
    rolling = [window / NP_WINDOW_S]
    for i in range(NP_WINDOW_S, len(per_second)):
        window += per_second[i] - per_second[i - NP_WINDOW_S]
        rolling.append(window / NP_WINDOW_S)
    return (sum(r**4 for r in rolling) / len(rolling)) ** 0.25


# FIT files


@dataclass(frozen=True)
class FitSummary:
    """What load needs from an activity's FIT file. None where the file doesn't have it."""

    normalized_power: float | None = None
    moving_s: float | None = None
    distance_m: float | None = None
    # The flat-ground distance that would cost as much (see `graded_distance`); None without altitude.
    graded_distance_m: float | None = None
    # The laps in order, as (timer seconds, metres): a watch following a workout records one per step.
    laps: tuple[tuple[float, float], ...] = ()
    # The effort the athlete gave on the watch at the end of the workout, 1 to 10 (`watch_effort`).
    effort: int | None = None


# What an activity's sport is called in a FIT file's session message.
FIT_SPORTS = {"swimming": "swim", "cycling": "bike", "running": "run", "training": "strength"}
# A leg's session starts with its activity, give or take the watch's rounding.
LEG_STARTS_WITHIN = timedelta(minutes=2)


@dataclass(frozen=True)
class FitSession:
    """What a FIT file's session message says about the effort: one per file, or one per leg of a multisport one."""

    sport: str
    start: datetime | None
    rpe: object  # the CR-10 rating times 10


def rpe_effort(rpe: object) -> int | None:
    """A FIT ``workout_rpe`` (the CR-10 rating times 10) as an effort from 1 to 10; None for none given (0) and
    anything out of range."""
    value = _number(rpe)
    if value is None or not 0 < value <= 100:
        return None
    return int(value / 10 + 0.5) or None


def watch_effort(sessions: Sequence[FitSession], activity: Activity | None = None) -> int | None:
    """The effort given on the watch for ``activity``: the file's own when it has one session, else that of the
    activity's leg, by sport and, with several of its sport, by start. None when the leg can't be told, and for a whole
    multisport activity."""
    if len(sessions) == 1:
        return rpe_effort(sessions[0].rpe)
    if activity is None or is_multisport(activity):
        return None
    legs = [s for s in sessions if FIT_SPORTS.get(s.sport) == activity.sport]
    if len(legs) > 1:
        legs = [s for s in legs if s.start and abs(s.start - activity.start) <= LEG_STARTS_WITHIN]
    return rpe_effort(legs[0].rpe) if len(legs) == 1 else None


def read_fit(data: bytes, activity: Activity | None = None) -> FitSummary | None:
    """Normalised power, moving time, distance, laps and the effort given on the watch from a FIT file; None if it
    can't be read. ``activity`` tells which leg's effort to take from a multisport file (`watch_effort`)."""
    sessions: list[FitSession] = []
    power: list[tuple[float, float]] = []
    laps: list[tuple[float, float]] = []
    course: list[tuple[float, float]] = []  # (distance, altitude)
    moving = 0.0
    distance = None
    session_np = None
    previous: tuple[float, float | None] | None = None  # (time, speed)
    start = None
    try:
        with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.DISABLED) as fit:
            for frame in fit:
                if frame.frame_type != fitdecode.FIT_FRAME_DATA:
                    continue
                if frame.name == "lap":
                    seconds = _number(frame.get_value("total_timer_time", fallback=None))
                    if seconds is not None:
                        laps.append((seconds, _number(frame.get_value("total_distance", fallback=None)) or 0.0))
                    continue
                if frame.name == "session":
                    began = frame.get_value("start_time", fallback=None)
                    sessions.append(
                        FitSession(
                            str(frame.get_value("sport", fallback="")),
                            began if isinstance(began, datetime) else None,
                            frame.get_value("workout_rpe", fallback=None),
                        )
                    )
                    session_np = _positive(frame.get_value("normalized_power", fallback=None))
                    distance = _positive(frame.get_value("total_distance", fallback=None)) or distance
                if frame.name != "record":
                    continue
                stamp = frame.get_value("timestamp", fallback=None)
                if stamp is None:
                    continue
                start = start or stamp
                t = (stamp - start).total_seconds()
                speed = _number(frame.get_value("enhanced_speed", fallback=None))
                if speed is None:
                    speed = _number(frame.get_value("speed", fallback=None))
                if previous is not None and previous[1] is not None and previous[1] >= MOVING_SPEED:
                    if 0 < t - previous[0] <= MAX_GAP_S:
                        moving += t - previous[0]
                previous = (t, speed)
                watts = _number(frame.get_value("power", fallback=None))
                if watts is not None:
                    power.append((t, watts))
                d = _positive(frame.get_value("distance", fallback=None))
                if d is not None:
                    distance = max(distance or 0.0, d)
                    altitude = _number(frame.get_value("enhanced_altitude", fallback=None))
                    if altitude is None:
                        altitude = _number(frame.get_value("altitude", fallback=None))
                    if altitude is not None and (not course or d >= course[-1][0]):
                        course.append((d, altitude))
    except (fitdecode.FitError, ValueError, TypeError, OverflowError):
        return None
    effort = watch_effort(sessions, activity)
    if start is None and session_np is None and effort is None:
        return None
    return FitSummary(
        normalized_power=normalized_power(power) or session_np,
        moving_s=moving or None,
        distance_m=distance,
        graded_distance_m=_graded_total(course, distance),
        laps=tuple(laps),
        effort=effort,
    )


def _graded_total(course: list[tuple[float, float]], distance: float | None) -> float | None:
    """The whole activity's graded distance: the course's grade factor applied to its full distance."""
    graded = graded_distance(course)
    span = course[-1][0] - course[0][0] if course else 0.0
    if graded is None or span <= 0 or not distance:
        return None
    return distance * graded / span


# The summary kept for a file that can't be read, so it isn't read again.
UNREADABLE = {"effort": None}


def fit_summary(store: Store, activity: Activity) -> FitSummary | None:
    """The activity's FIT summary, read once and kept."""
    return fit_summaries(store, [activity])[_key(activity)]


def fit_summaries(store: Store, activities: Iterable[Activity]) -> dict[tuple[str, str], FitSummary | None]:
    """Each activity's FIT summary (`fit_summary`) by ``(source, source_id)``: the kept ones read in one query, the
    rest read from their FIT files and kept together. One kept before the watch's effort was read is used as it is:
    reading many files again would hold up a page, so `read_fits` does that in the background."""
    activities = list(activities)
    saved = store.fit_summaries(_key(a) for a in activities)
    found: dict[tuple[str, str], FitSummary | None] = {}
    fresh: dict[tuple[str, str], dict] = {}
    for a in activities:
        key = _key(a)
        summary = saved.get(key)
        stale = _stale(summary, a)
        if summary in ({}, UNREADABLE):
            found[key] = None
        elif summary is not None and not stale:
            found[key] = FitSummary(**{**summary, "laps": tuple(tuple(lap) for lap in summary["laps"])})
        else:
            data = store.activity_fit(*key)
            found[key] = read_fit(data, a) if data else None
            fresh[key] = vars(found[key]) if found[key] else UNREADABLE if data else {}
    if fresh:
        store.save_fit_summaries(fresh)
    return found


def _stale(summary: dict | None, a: Activity) -> bool:
    """Summaries saved before grade adjustment (runs) or before laps were kept are read again."""
    return bool(summary) and ("laps" not in summary or (a.sport == "run" and "graded_distance_m" not in summary))


def fits_waiting(store: Store) -> bool:
    """Whether `season_load` would open a FIT file now, for a page that shouldn't: `read_fits_job` reads them soon."""
    activities = [a for a in store.activities() if a.sport in ("bike", "run", "swim")]
    saved = store.fit_summaries(_key(a) for a in activities)
    return any(
        ((summary := saved.get(_key(a))) is None or _stale(summary, a)) and store.has_fit(*_key(a)) for a in activities
    )


def read_fits(store: Store, activities: Iterable[Activity]) -> None:
    """Read the FIT files of the ``activities`` whose summary was kept before the watch's effort was read, or that have
    none (strength and other activities, which the load reads nothing else from)."""
    activities = list(activities)
    saved = store.fit_summaries(_key(a) for a in activities)
    for a in activities:
        if "effort" in saved.get(_key(a), {}):
            continue
        if (data := store.activity_fit(*_key(a))) is None:
            continue
        summary = read_fit(data, a)
        with store.db:  # nothing kept for an activity deleted while its file was read
            if store.has_activity(*_key(a)):
                store.save_fit_summary(*_key(a), vars(summary) if summary else UNREADABLE)


# A sync reads the files it just brought itself, so the rules that run after it know their effort; the job reads the
# rest.
READ_AFTER_SYNC = 20
READ_FITS_JOB = "watch-efforts"


def read_fits_job(store: Store) -> Job:
    """Reads the stored FIT files not read for the watch's effort yet (all of them, once, after the update that reads
    it), the latest first, resting as long as it works so the pages stay quick. Nothing to do, it doesn't run."""

    def run() -> None:
        while waiting := store.unread_fits():
            began = time.monotonic()
            read_fits(store, waiting)
            time.sleep(min(time.monotonic() - began, 5.0))

    return Job(READ_FITS_JOB, run, every=timedelta(hours=1), active=lambda: bool(store.unread_fits()), listed=False)


def _key(activity: Activity) -> tuple[str, str]:
    return activity.source, activity.source_id


# Scoring an activity


@dataclass(frozen=True)
class Stress:
    tss: float
    method: str  # power, pace, heart rate or effort


def activity_stress(
    activity: Activity,
    thresholds: Thresholds,
    fit: FitSummary | None = None,
    effort: str = "moderate",
    rated: int | None = None,
) -> Stress:
    """Score one activity with the best data it has.

    Rides use power when there is an FTP and power data; runs and swims use pace when their threshold is known;
    then heart rate against threshold and resting heart rate. Strength and other activities, and anything left,
    use duration times effort: the athlete's own out of 10 (``rated``), else the assumed ``effort`` (easy, moderate
    or hard).
    """
    seconds = activity.duration_s
    by_effort = Stress(tss(seconds, effort_factor(rated)) if rated else effort_tss(seconds, effort), "effort")
    if activity.sport in ("strength", "other"):
        return by_effort
    th = thresholds
    distance = (fit.distance_m if fit else None) or activity.distance_m
    moving = (fit.moving_s if fit else None) or seconds
    speed = distance / moving if distance and moving else None
    if activity.sport == "bike" and th.ftp_w:
        watts = (fit.normalized_power if fit else None) or activity.avg_power
        if watts:
            return Stress(power_tss(seconds, watts, th.ftp_w), "power")
    if activity.sport == "run" and th.run_pace_s_per_km and speed:
        graded = fit.graded_distance_m if fit else None
        if graded:
            speed = graded / moving
        return Stress(run_pace_tss(seconds, speed, th.run_pace_s_per_km), "pace")
    # Not in open water: waves, currents and no walls put its pace apart from a pool's CSS.
    if activity.sport == "swim" and th.swim_css_s_per_100m and speed and "open_water" not in activity.type_key:
        return Stress(swim_tss(seconds, speed, th.swim_css_s_per_100m), "pace")
    if activity.avg_hr and th.threshold_hr and th.resting_hr and th.threshold_hr > th.resting_hr:
        return Stress(heart_rate_tss(seconds, activity.avg_hr, th.threshold_hr, th.resting_hr), "heart rate")
    return by_effort


def activity_effort(activity: Activity, settings: Settings) -> str:
    """The perceived effort of an activity scored without data: an other activity's intensity when its name
    matches one in Settings, moderate for strength and other activities, easy for swim, bike and run (most
    endurance training is easy)."""
    if activity.sport in ("strength", "other"):
        text = f"{activity.name or ''} {activity.type_key}".lower().replace("_", " ")
        for other in settings.activities:
            words = [w for w in other.name.lower().split() if len(w) > 2]
            if words and any(w in text for w in words):
                return other.intensity.value
        return "moderate"
    return "easy"


# Planned load

# A run's speed in each zone as a share of threshold speed: the middle of zones 2 to 4 (`zones.RUN_PACE_BOUNDS`), and
# a little past the edge of the open ones. Swims have theirs in `workouts.SWIM_ZONE_PACE_S`, rides in `ZONE_IF`.
RUN_ZONE_SPEED = {1: 1 / 1.35, 2: 1 / 1.215, 3: 1 / 1.10, 4: 1 / 1.025, 5: 1 / 0.96}


def _step_factor(sport: Sport, target: Target, settings: Settings, race: RaceEffort, by_zone: bool) -> float:
    """What a target asks for, as a share of threshold power or speed; ``by_zone``: of threshold by its zone alone."""
    zone = zones_of(sport, target, race)[1]
    if sport is Sport.BIKE:
        return race.bike_ftp if target.race else sum(target.ftp) / 2 if target.ftp else ZONE_IF[zone]
    if by_zone:
        return ZONE_IF[zone]
    if sport is Sport.RUN:
        return race.run_threshold if target.race else RUN_ZONE_SPEED[zone]
    css = settings.swim_css_s_per_100m or 0
    return css / (css + (race.swim_css_plus_s if target.race else SWIM_ZONE_PACE_S[zone]))


def _legs_tss(sport: Sport, steps: Sequence[Step], settings: Settings, race: RaceEffort, by_feel: bool) -> float:
    paced = settings.run_threshold_s_per_km if sport is Sport.RUN else settings.swim_css_s_per_100m
    by_zone = sport is not Sport.BIKE and (by_feel or not paced)
    blocks: list[tuple[int, float]] = []  # (seconds, factor)
    for s in steps:
        if s.target is not None:
            blocks.append((s.repeats * s.seconds, _step_factor(sport, s.target, settings, race, by_zone)))
        rest = _step_factor(sport, s.rest, settings, race, by_zone) if s.rest else 0.0
        blocks.append(((s.repeats - 1) * s.rest_seconds, rest))
    seconds = sum(t for t, _ in blocks)
    if not seconds:
        return 0.0
    if sport is Sport.BIKE and settings.ftp_w:  # normalised power, for blocks much longer than its 30 seconds
        return tss(seconds, (sum(t * f**4 for t, f in blocks) / seconds) ** 0.25)
    average = sum(t * f for t, f in blocks) / seconds
    if sport is Sport.SWIM and not by_zone:
        return seconds / 3600 * average**3 * 100
    return tss(seconds, average)


def session_tss(session: Session, minutes: int, settings: Settings, race: RaceEffort) -> float:
    """TSS a session is expected to score when done to its targets, by the formulas `activity_stress` scores it with:
    normalised power for a ride, the average pace of a run or a swim (rests included), and the average intensity by
    zone without that threshold. So planned and done compare, and one done as asked is neither under nor over."""
    workout = for_session(session, minutes, settings.swim_css_s_per_100m, settings.pool)
    sports = {s.sport for s in workout.steps if s.target is not None}
    if not sports or not sports <= {Sport.SWIM, Sport.BIKE, Sport.RUN}:
        return placement_tss(minutes, session.intensity)
    return sum(
        _legs_tss(sport, [s for s in workout.steps if s.sport is sport], settings, race, workout.by_feel)
        for sport in sports
    )


def synced_sports(store: Store) -> frozenset[str]:
    """The sports with any synced activity: their planned sessions are expected to be synced, not logged by hand."""
    return frozenset(sport for _, sport in store.first_days())


def planned_tss(p: Placement, day: date, settings: Settings, synced: frozenset[str]) -> float:
    """What a planned session is expected to score: `session_tss` when its sport is ``synced``, else what logging it
    by hand as planned gives."""
    sports = {"bike", "run"} if p.session.sport is Sport.BRICK else {p.session.sport.value}
    if not sports <= synced:
        return placement_tss(p.total_minutes, p.session.intensity)
    if p.session.sport is Sport.STRENGTH:  # as `activity_effort` scores one that wasn't rated
        return placement_tss(p.total_minutes, Intensity.MODERATE)
    return session_tss(p.session, p.total_minutes, settings, race_pace(settings, day))


def planned_by_day(
    schedules: Iterable[Schedule],
    settings: Settings,
    synced: frozenset[str] = frozenset(),
    targets: SessionSettings | None = None,
) -> dict[date, float]:
    """The planned TSS per day; ``synced`` as `planned_tss` reads it. ``targets``: each session scored at its own
    plan's goal (`Store.session_settings`), where there are several plans."""
    days: dict[date, float] = defaultdict(float)
    for s in schedules:
        for p in s.placements:
            day = s.week_start + timedelta(days=p.day)
            mine = targets.of(p.session, s.plan, settings) if targets is not None else settings
            days[day] += planned_tss(p, day, mine, synced)
        for f in s.fixed:
            days[s.week_start + timedelta(days=f.day)] += fixed_tss(f)
    return dict(days)


# Fitness, fatigue and form


@dataclass(frozen=True)
class LoadDay:
    day: date
    tss: float
    fitness: float
    fatigue: float
    projected: bool

    @property
    def form(self) -> float:
        return self.fitness - self.fatigue


def load_series(
    daily_tss: dict[date, float], start: date, end: date, projected_after: date, seed: float = 0.0
) -> list[LoadDay]:
    """Fitness and fatigue for each day from ``start`` to ``end``, both starting from ``seed`` (zero by default).

    Each day moves fitness 1/42 and fatigue 1/7 of the way towards that day's TSS. Days after
    ``projected_after`` are marked projected.
    """
    fitness = fatigue = seed
    days = []
    d = start
    while d <= end:
        value = daily_tss.get(d, 0.0)
        fitness += (value - fitness) / FITNESS_DAYS
        fatigue += (value - fatigue) / FATIGUE_DAYS
        days.append(LoadDay(d, value, fitness, fatigue, d > projected_after))
        d += timedelta(days=1)
    return days


@dataclass(frozen=True)
class SeasonLoad:
    days: list[LoadDay]  # the plan, first Monday to race day
    today: LoadDay | None  # None when today is outside the plan
    race: LoadDay  # going into race day: the end of the day before, without the race's own stress
    has_activities: bool
    methods: dict[str, int]  # how many activities each method scored
    # No synced activity: the past is what was logged, and the plan for the rest (`no_source_days`).
    from_logs: bool = False
    seed_hours: float = 0.0  # the weekly hours fitness starts from then
    # Whether fitness has had its 42 days: from zero it says little before (`adaptation.signals` waits for them too).
    settled: bool = True


def actual_by_day(
    store: Store,
    settings: Settings,
    today: date,
    tz: tzinfo,
    first: date | None = None,
    last: date | None = None,
) -> tuple[dict[date, float], dict[str, int]]:
    """TSS per local day from every synced activity, and how many activities each method scored; with ``first`` and
    ``last``, only the local days from ``first`` to ``last`` (both included), reading only their activities."""
    zones = heart_rate_zones(store)
    resting = recent_resting_hr(store, today)
    days: dict[date, float] = defaultdict(float)
    methods: dict[str, int] = defaultdict(int)
    ranged = first is not None and last is not None
    activities = without_duplicates(store.activities_done(first, last, tz) if ranged else store.activities(), tz)
    fits = fit_summaries(store, (a for a in activities if a.sport in ("bike", "run", "swim")))
    logs, links = store.logs(), store.links()
    felt = feels(store, activities, tz, logs, links)
    for a in activities:
        fit = fits.get(_key(a))
        th = thresholds_for(a.sport, zones, resting, settings)
        stress = activity_stress(a, th, fit, activity_effort(a, settings), felt.get(_key(a), NO_FEEL).effort)
        days[a.local_start(tz).date()] += stress.tss
        methods[stress.method] += 1
    for log in kept_logs(logs, activities, tz, store.schedules(), set(links.values())):
        if log.done and (not ranged or first <= log_day(log, tz) <= last):
            days[log_day(log, tz)] += logged_tss(log)
            methods["effort"] += 1
    return dict(days), dict(methods)


def no_source_days(store: Store, tz: tzinfo) -> dict[date, float]:
    """TSS per day for an athlete with no synced activity: a logged session as logged (nothing when skipped), every
    other session and other activity as planned, past or ahead."""
    logs = {(log.monday, log.session_id): log for log in store.logs()}
    days: dict[date, float] = defaultdict(float)
    for s in store.schedules().values():
        for p in s.placements:
            log = logs.get((s.week_start, p.session.id))
            if log is None:
                days[s.week_start + timedelta(days=p.day)] += placement_tss(p.total_minutes, p.session.intensity)
            elif log.done:
                days[log_day(log, tz)] += logged_tss(log)
        for f in s.fixed:
            days[s.week_start + timedelta(days=f.day)] += fixed_tss(f)
    return dict(days)


def seed_load(store: Store, settings: Settings, plan_start: date) -> float:
    """The daily TSS fitness and fatigue start from without synced history: the weekly hours the plan starts from
    (`plan.starting_hours`) at the load per hour of the plan's first week, as if trained steadily before it."""
    first = store.schedules().get(plan_start)
    minutes = sum(p.total_minutes for p in first.placements) if first else 0
    per_hour = (
        # No sport is synced here, so each session scores by its minutes and intensity, whatever its plan's goal.
        sum(planned_by_day([first], settings).values()) / (minutes / 60) if first and minutes else tss(3600, 0.65)
    )
    return starting_hours(settings) * per_hour / 7


def past_load(store: Store, settings: Settings, today: date) -> tuple[dict[date, float], date | None, float]:
    """What the rules that read form go by: TSS per day, the day the series starts and the load it starts from.
    Synced activities and logs from the first of them, from zero; without any synced activity, `no_source_days`
    from the plan's first day, from `seed_load`."""
    tz = settings.zone()
    if store.tracked_from() is None and (schedules := store.schedules()):
        plan_start = min(schedules)
        return no_source_days(store, tz), plan_start, seed_load(store, settings, plan_start)
    actual, _ = actual_by_day(store, settings, today, tz)
    return actual, min(actual) if actual else None, 0.0


def season_load(store: Store, settings: Settings, weeks: list[Week], today: date) -> SeasonLoad:
    """Fitness, fatigue and form over the plan: actual up to today, then projected from the solved weeks.

    Today counts what was done if anything was, else what is planned. The series starts at the earliest synced
    activity (or the plan start) so the plan's first day already carries earlier training.
    """
    actual, methods = actual_by_day(store, settings, today, settings.zone())
    plan_start, race_day = weeks[0].start, settings.race_date
    if store.tracked_from() is None:
        # No data source: what was logged, the plan for the rest, from the training done before the plan.
        seed = seed_load(store, settings, plan_start)
        daily, start = no_source_days(store, settings.zone()), plan_start
    else:
        seed = 0.0
        planned = planned_by_day(store.schedules().values(), settings, synced_sports(store), store.session_settings())
        daily = {d: v for d, v in actual.items() if d < today or (d == today and v > 0)}
        for d, v in planned.items():
            if d > today or (d == today and today not in daily):
                daily[d] = v
        start = min([plan_start, *actual])
    series = load_series(daily, start, max(race_day, plan_start), projected_after=today, seed=seed)
    shown = [d for d in series if plan_start <= d.day <= race_day]
    now = next((d for d in shown if d.day == today), None)
    race = next((d for d in reversed(series) if d.day < race_day), series[0])
    from_logs = store.tracked_from() is None
    hours = starting_hours(settings) if from_logs else 0.0
    settled = bool(seed) or (today - start).days >= FITNESS_DAYS
    return SeasonLoad(shown, now, race, bool(actual), methods, from_logs, hours, settled)


# The load budget of a week of several plans reads this many days before the week (`several_plans.budget`): two
# fitness time constants, so where the series starts no longer matters.
RECENT_DAYS = 84


def recent_load(store: Store, settings: Settings, before: date, today: date) -> dict[date, float]:
    """Each day's training stress up to the eve of ``before``, for the load budget of a week of several plans
    (`several_plans.budget`): what was done up to today, every synced activity and logged session counted (strength
    and other activities too, as the plan counts them), and what is planned for the days still ahead, and for today
    while nothing is done on it. Every day from the first one known has a figure, 0 for a rest day; {} with nothing
    known. Without a data source the past is what was logged and the plan for the rest (`no_source_days`)."""
    tz, eve = settings.zone(), before - timedelta(days=1)
    first = before - timedelta(days=RECENT_DAYS)
    tracked = store.tracked_from()
    if tracked is None:
        daily = no_source_days(store, tz)
        known = min(daily, default=None)
    else:
        actual, _ = actual_by_day(store, settings, today, tz, first, min(today, eve))
        daily = {d: v for d, v in actual.items() if d < today or (d == today and v > 0)}
        ahead = [s for m, s in store.schedules().items() if m + timedelta(days=7) > today and m < before]
        for d, v in planned_by_day(ahead, settings, synced_sports(store), store.session_settings()).items():
            if d > today or (d == today and today not in daily):
                daily[d] = v
        known = tracked
    if known is None or known > eve:
        return {}
    start = max(first, known)
    return {
        start + timedelta(days=i): round(daily.get(start + timedelta(days=i), 0.0), 1)
        for i in range((eve - start).days + 1)
    }
