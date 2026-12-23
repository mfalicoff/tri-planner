"""Workout stats (docs/design/screens/workout.html): what a finished workout's own recording says.

A done session's page shows them under Planned and done, one block per activity (a brick has two); an activity that
wasn't planned has a page of its own (``/activity/<source>/<id>``). Everything comes from the activity's stored FIT
file, read when the page opens (`read`, the last few kept in memory), so no sync is needed. Only the laps are stored
(`kept_laps`), for what looks at many workouts at once.
What a recording lacks is left out rather than guessed: an activity without a FIT file shows its synced totals.

The timeline is one value per second of training: pauses (the timer stopped, or a long gap between records) and what
the watch recorded after the end are left out. Swims count the time swum, not the rests at the wall. The measures are
described in docs/training-science.md ("Workout stats"); they inform only, and the plan never reads them.

`time_in_zones` (pure, for any workout) is the time by pace or power and by heart rate. The page also has best
efforts, the laps with their rests or a run's splits, imported strength sets, and the charts as SVG with the values at
each point that `static/workout.js` shows under the pointer (`_readings`). `templates/_workout_stats.html` draws it,
on a done session's details and on the activity's own page (`web/activity_routes.py`).
"""

from __future__ import annotations

import io
import logging
import math
import statistics
import time as clock
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from functools import lru_cache
from urllib.parse import quote

import fitdecode

from ..core.settings import DistanceUnit, Settings
from ..core.zones import (
    KM_PER_MILE,
    POWER_BOUNDS,
    RUN_PACE_BOUNDS,
    ZONE_NAMES,
    format_pace,
    heart_rate_bounds,
    heart_rate_ranges,
    run_pace_shown,
    run_pace_unit,
    swim_bounds,
    swim_pace_text,
    zones,
)
from ..planning.activity import Activity, is_open_water
from ..sources import hr_zones, macrofactor
from ..storage.jobs import Job
from ..storage.store import Store
from . import load, route
from .feel import feel_of
from .session_weather import INDOOR_WORDS

log = logging.getLogger(__name__)

# A longer gap between records is a pause, not training. A pool swim is recorded at each wall, so its gaps are longer.
MAX_GAP_S = 10
SWIM_GAP_S = 90
MOVING_SPEED = load.MOVING_SPEED
# Heart rate drift and efficiency need this much training; drift also needs a steady effort: its minutes vary by at
# most this share of their mean (intervals, a stop-and-go ride and hills don't compare half with half), and its halves
# by at most `SAME_EFFORT`. Drift leaves the warm-up and the end out: heart rate is still rising, or already falling.
LONG_ENOUGH_S = 20 * 60
STEADY = 0.10
SAME_EFFORT = 0.05
WARM_UP_S = 10 * 60
COOL_DOWN_S = 5 * 60
# Elevation gain counts a climb once it is this high, so the sensor's noise adds nothing.
CLIMB_M = 3.0
PACE_SMOOTHING_S = 15
# Time in heart rate zones says how much of the workout it covers when it is under this share.
NEARLY_ALL = 0.95
POWER_BESTS = ((5, "5 s"), (60, "1 min"), (300, "5 min"), (1200, "20 min"))
RUN_BESTS = ((1000.0, "1 km"), (KM_PER_MILE * 1000, "1 mile"), (5000.0, "5 km"), (10000.0, "10 km"))
CHART_POINTS = 240
FEET_PER_M = 3.28084
KEPT_IN_MEMORY = 16


# Reading the FIT file


@dataclass(frozen=True)
class Lap:
    seconds: float
    metres: float
    rest: bool
    avg_hr: float | None = None
    avg_power: float | None = None


@dataclass(frozen=True)
class Recording:
    """An activity second by second of training. A column is None when the file never has it."""

    seconds: int
    hr: tuple[float | None, ...] | None = None
    power: tuple[float | None, ...] | None = None
    speed: tuple[float | None, ...] | None = None  # m/s
    distance: tuple[float | None, ...] | None = None  # m from the start
    altitude: tuple[float | None, ...] | None = None
    cadence: tuple[float | None, ...] | None = None  # as recorded: one leg's steps a minute on foot
    lat: tuple[float | None, ...] | None = None  # degrees, the wild ones left out (`route.cleaned`)
    long: tuple[float | None, ...] | None = None  # degrees, past 180 rather than jumping to -180
    breaks: tuple[int, ...] = ()  # the seconds training started again after a pause
    laps: tuple[Lap, ...] = ()
    swum_s: float | None = None  # pool lengths swum, without the rests
    ascent_m: float | None = None


COLUMNS = ("hr", "power", "speed", "distance", "altitude", "cadence", "lat", "long")


def _value(frame, *names: str) -> float | None:
    for name in names:
        value = frame.get_value(name, fallback=None)
        if isinstance(value, int | float) and math.isfinite(value):
            return float(value)
    return None


@lru_cache(maxsize=KEPT_IN_MEMORY)
def read(data: bytes) -> Recording | None:
    """The recording in a FIT file; None when it can't be read or holds no records."""
    rows: list[tuple[datetime, dict[str, float | None]]] = []
    stops: list[tuple[datetime, bool]] = []  # (when, the timer stopped)
    places: list[tuple[datetime, route.Position | None]] = []
    laps: list[Lap] = []
    swum = 0.0
    ascent = None
    swim = False
    try:
        with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.DISABLED) as fit:
            for frame in fit:
                if frame.frame_type != fitdecode.FIT_FRAME_DATA:
                    continue
                if frame.name == "record":
                    stamp = frame.get_value("timestamp", fallback=None)
                    if isinstance(stamp, datetime):
                        place = _value(frame, "position_lat"), _value(frame, "position_long")
                        places.append((stamp, route.position(*place)))
                        rows.append(
                            (
                                stamp,
                                {
                                    "hr": _value(frame, "heart_rate") or None,
                                    "power": _value(frame, "power"),
                                    "speed": _value(frame, "enhanced_speed", "speed"),
                                    "distance": _value(frame, "distance"),
                                    "altitude": _value(frame, "enhanced_altitude", "altitude"),
                                    "cadence": _value(frame, "cadence"),
                                },
                            )
                        )
                elif frame.name == "event" and frame.get_value("event", fallback=None) == "timer":
                    stamp = frame.get_value("timestamp", fallback=None)
                    kind = str(frame.get_value("event_type", fallback=""))
                    if isinstance(stamp, datetime):
                        stops.append((stamp, kind.startswith("stop")))
                elif frame.name == "lap":
                    seconds = _value(frame, "total_timer_time")
                    if seconds:
                        laps.append(
                            Lap(
                                seconds,
                                _value(frame, "total_distance") or 0.0,
                                str(frame.get_value("intensity", fallback="")) == "rest",
                                _value(frame, "avg_heart_rate") or None,
                                _value(frame, "avg_power"),
                            )
                        )
                elif frame.name == "length":
                    if str(frame.get_value("length_type", fallback="")) == "active":
                        swum += _value(frame, "total_timer_time", "total_elapsed_time") or 0.0
                elif frame.name == "session":
                    ascent = _value(frame, "total_ascent")
                    swim = swim or frame.get_value("sport", fallback=None) == "swimming"
    except (fitdecode.FitError, ValueError, TypeError, OverflowError):
        return None
    if not rows:
        return None
    rows.sort(key=lambda r: r[0])
    places.sort(key=lambda p: p[0])
    clean = route.cleaned([stamp for stamp, _ in places], [place for _, place in places])
    for (_, values), place in zip(rows, clean, strict=True):
        values["lat"], values["long"] = place or (None, None)
    columns, breaks = _seconds(rows, _pauses(stops), SWIM_GAP_S if swim or swum else MAX_GAP_S)
    found = {
        name: tuple(values) if any(v is not None for v in values) else None
        for name, values in zip(COLUMNS, columns, strict=True)
    }
    return Recording(
        seconds=len(columns[0]), laps=tuple(laps), swum_s=swum or None, ascent_m=ascent, breaks=tuple(breaks), **found
    )


def _pauses(stops: list[tuple[datetime, bool]]) -> list[tuple[datetime, datetime | None]]:
    """The times the timer was stopped; the last one is open when it never started again (the end)."""
    out: list[tuple[datetime, datetime | None]] = []
    since = None
    for stamp, stopped in sorted(stops, key=lambda s: s[0]):
        if stopped:
            since = since or stamp
        elif since is not None:
            out.append((since, stamp))
            since = None
    if since is not None:
        out.append((since, None))
    return out


def _seconds(rows, pauses, max_gap: int) -> tuple[list[list[float | None]], list[int]]:
    """One value per second of training in each of `COLUMNS`, and the seconds that follow a pause. A record's values
    hold until the next; distance and position are drawn straight between them."""
    out: list[list[float | None]] = [[] for _ in COLUMNS]
    breaks: list[int] = []
    before = None
    distance, *place = (COLUMNS.index(name) for name in ("distance", "lat", "long"))
    for i, (stamp, values) in enumerate(rows):
        after = rows[i + 1] if i + 1 < len(rows) else None
        gap = round((after[0] - stamp).total_seconds()) if after else 1
        if not 0 < gap <= max_gap:
            continue
        start, end = values["distance"], after[1]["distance"] if after else None
        for k in range(gap):
            moment = stamp + timedelta(seconds=k)
            if any(a <= moment and (b is None or moment < b) for a, b in pauses):
                continue
            if before is not None and (moment - before).total_seconds() > 1.5:
                breaks.append(len(out[0]))
            before = moment
            for column, name in zip(out, COLUMNS, strict=True):
                column.append(values[name])
            if start is not None and end is not None and end >= start:
                out[distance][-1] = start + (end - start) * k / gap
            if k:
                for at in place:
                    here, there = values[COLUMNS[at]], after[1][COLUMNS[at]]
                    # A swim's records can be further apart than a dropout is long.
                    known = here is not None and there is not None and gap <= MAX_GAP_S
                    out[at][-1] = here + (there - here) * k / gap if known else None
    return out, breaks


# The measures


def _known(values: Sequence[float | None] | None) -> list[float]:
    return [v for v in values or () if v is not None]


def _mean(values: Sequence[float | None] | None) -> float | None:
    known = _known(values)
    return sum(known) / len(known) if known else None


def _output(r: Recording, sport: str) -> tuple[float | None, ...] | None:
    """What the effort bought each second: watts on a bike with a power meter, else the speed on foot."""
    if sport == "bike":
        return r.power
    return r.speed if sport == "run" else None


def efficiency(r: Recording, sport: str) -> float | None:
    """Metres (a run) or watts (a ride: per beat a minute) for each heartbeat, over the seconds that have both."""
    return per_beat_between(r, sport, 0, r.seconds) if r.seconds >= LONG_ENOUGH_S else None


def per_beat_between(r: Recording, sport: str, start: int, end: int) -> float | None:
    """What each heartbeat bought from ``start`` to ``end`` (`efficiency`); None when less than half of it has both."""
    output = _output(r, sport)
    if output is None or r.hr is None:
        return None
    pairs = [
        (o, h)
        for o, h in zip(output[start:end], r.hr[start:end], strict=True)
        if o is not None and h and (sport == "bike" or o >= MOVING_SPEED)
    ]
    if len(pairs) < (end - start) / 2:
        return None
    out, beats = sum(o for o, _ in pairs), sum(h for _, h in pairs)
    return out * (60 if sport == "run" else 1) / beats


def middle(r: Recording) -> tuple[int, int]:
    """The seconds between the warm-up and the cool-down, from and to; nothing between them in a short workout."""
    return WARM_UP_S, max(r.seconds - COOL_DOWN_S, WARM_UP_S)


def variation(r: Recording, sport: str, start: int, end: int) -> float | None:
    """How much the effort's minutes vary, as a share of their mean (a standard deviation). A run's standing still is
    left out."""
    output = _output(r, sport)
    if output is None:
        return None
    if sport == "run":
        output = tuple(v if v is not None and v >= MOVING_SPEED else None for v in output[start:end])
    else:
        output = output[start:end]
    minutes = _known([_mean(output[i : i + 60]) for i in range(0, len(output) - 59, 60)])
    if len(minutes) < 2 or statistics.mean(minutes) <= 0:
        return None
    return statistics.pstdev(minutes) / statistics.mean(minutes)


def drift(r: Recording, sport: str) -> float | None:
    """How much less each heartbeat bought in the second half than in the first, between the warm-up and the cool-down,
    as a share: positive when heart rate drifted up. None for a short workout or an effort that wasn't steady."""
    start, end = middle(r)
    varied = variation(r, sport, start, end)
    if end - start < LONG_ENOUGH_S or varied is None or varied > STEADY:
        return None
    half = (start + end) // 2
    first, second = per_beat_between(r, sport, start, half), per_beat_between(r, sport, half, end)
    before, after = mean_output(r, sport, start, half), mean_output(r, sport, half, end)
    if not first or second is None or not before or after is None or abs(after / before - 1) > SAME_EFFORT:
        return None
    return (first - second) / first


def mean_output(r: Recording, sport: str, start: int, end: int) -> float | None:
    """The average watts, or the average speed while moving, from ``start`` to ``end``."""
    output = _output(r, sport)
    return _mean(
        [v for v in output[start:end] if v is None or sport == "bike" or v >= MOVING_SPEED] if output else None
    )


def climbed(altitude: Sequence[float | None] | None) -> float | None:
    """Metres climbed, a rise counted once it reaches `CLIMB_M`."""
    known = _known(altitude)
    if not known:
        return None
    total, low = 0.0, known[0]
    for a in known:
        if a < low:
            low = a
        elif a - low >= CLIMB_M:
            total += a - low
            low = a
    return total


def best_average(values: Sequence[float | None] | None, window: int) -> float | None:
    """The best average over ``window`` seconds of training, a second without a value counting as nothing."""
    if values is None or len(values) < window:
        return None
    filled = [v or 0.0 for v in values]
    total = best = sum(filled[:window])
    for i in range(window, len(filled)):
        total += filled[i] - filled[i - window]
        best = max(best, total)
    return best / window


def fastest(distance: Sequence[float | None] | None, metres: float) -> int | None:
    """The fewest seconds of training that covered ``metres``."""
    known = _known(distance)
    best, i = None, 0
    for j, d in enumerate(known):
        while i + 1 < j and d - known[i + 1] >= metres:
            i += 1
        if d - known[i] >= metres and (best is None or j - i < best):
            best = j - i
    return best


def smooth(values: Sequence[float | None], window: int) -> list[float | None]:
    """The mean of the last ``window`` seconds that have a value."""
    out: list[float | None] = []
    total, count = 0.0, 0
    for i, v in enumerate(values):
        if v is not None:
            total, count = total + v, count + 1
        if i >= window and (old := values[i - window]) is not None:
            total, count = total - old, count - 1
        out.append(total / count if count else None)
    return out


# What the pages show


@dataclass(frozen=True)
class Tile:
    label: str
    value: str
    unit: str = ""
    note: str = ""


@dataclass(frozen=True)
class ZoneRow:
    number: int
    name: str
    range: str
    time: str
    percent: int


@dataclass(frozen=True)
class ZoneView:
    """Time in zones by one basis; a workout with two has a switch between them."""

    key: str
    label: str
    basis: str
    rows: list[ZoneRow]
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LapRow:
    number: int
    time: str
    distance: str
    pace: str
    hr: str
    rest: str


@dataclass(frozen=True)
class StrengthRow:
    exercise: str
    sets: str


@dataclass(frozen=True)
class Stats:
    """One activity's stats, ready for ``templates/_workout_stats.html``."""

    name: str
    sport: str
    href: str
    tiles: list[Tile] = field(default_factory=list)
    route: route.Route | None = None
    charts: dict | None = None
    zones: list[ZoneView] = field(default_factory=list)
    lap_title: str = "Laps"
    lap_pace: str = "Pace"
    laps: list[LapRow] = field(default_factory=list)
    bests: list[Tile] = field(default_factory=list)
    strength: list[StrengthRow] = field(default_factory=list)
    # Why there is little to show, when the activity has no recording.
    missing: str = ""

    @property
    def recorded(self) -> bool:
        return not self.missing and bool(self.tiles or self.strength)


def activity_href(activity: Activity) -> str:
    return f"/activity/{quote(activity.source, safe='')}/{quote(activity.source_id, safe='')}"


def clock_time(seconds: float) -> str:
    """45 s as 0:45, an hour and a bit as 1:02:03."""
    whole = round(seconds)
    if whole >= 3600:
        return f"{whole // 3600}:{whole // 60 % 60:02d}:{whole % 60:02d}"
    return f"{whole // 60}:{whole % 60:02d}"


def _miles(settings: Settings) -> bool:
    return settings.distance_unit is DistanceUnit.MILES


def _speed(settings: Settings, mps: float) -> tuple[float, str]:
    return (mps * 3.6 / KM_PER_MILE, "mph") if _miles(settings) else (mps * 3.6, "km/h")


def _height(settings: Settings, metres: float) -> tuple[int, str]:
    return (round(metres * FEET_PER_M), "ft") if _miles(settings) else (round(metres), "m")


def _distance(settings: Settings, sport: str, metres: float) -> tuple[str, str]:
    if sport == "swim":
        return f"{settings.pool.shown(metres):,}", settings.pool.unit.value
    return (f"{metres / 1000 / KM_PER_MILE:.2f}", "mi") if _miles(settings) else (f"{metres / 1000:.2f}", "km")


def _pace(settings: Settings, sport: str, mps: float) -> tuple[str, str]:
    """A speed as the sport shows it: /100 m (or yd), /km or /mi, or km/h or mph on a bike."""
    if sport == "swim":
        return format_pace(settings.pool.pace_shown(100 / mps)), settings.pool.pace_unit
    if sport == "run":
        return format_pace(run_pace_shown(settings, 1000 / mps)), run_pace_unit(settings)
    value, unit = _speed(settings, mps)
    return f"{value:.1f}", unit


def stats(store: Store, activity: Activity, settings: Settings, whole: bool = True) -> Stats:
    """The activity's stats. ``whole`` adds the time, distance and load, which a session's page already compares with
    the plan."""
    sport = activity.sport
    data = store.activity_fit(activity.source, activity.source_id)
    r = read(data) if data else None
    fit = load.fit_summary(store, activity)
    sets = _strength(store, activity, settings)
    title, zone_views = "Laps", []
    if r is not None:
        garmin = hr_zones.heart_rate_zones(store)
        threshold_hr = load.thresholds_for(sport, garmin, None, settings).threshold_hr
        source = load.threshold_hr_source(sport, garmin, settings)
        # An open-water swim's pace isn't put in the pool's zones.
        zone_views = [] if is_open_water(activity) else _zone_views(r, sport, settings, threshold_hr, source)
        title, lap_rows = _laps(r, sport, settings)
    else:
        lap_rows = []
    return Stats(
        name=activity.name or sport.capitalize(),
        sport=sport if sport in ("swim", "bike", "run", "strength") else "other",
        href=activity_href(activity),
        tiles=_tiles(store, activity, r, fit, settings, whole),
        route=_route(activity, r, fit, settings) if r is not None else None,
        charts=_charts(r, sport, settings) if r is not None else None,
        zones=zone_views,
        lap_title=title,
        lap_pace="Pace" if sport in ("run", "swim") else "Power" if r and _known(r.power) else "Speed",
        laps=lap_rows,
        bests=_bests(r, sport, settings) if r is not None else [],
        strength=sets,
        missing=""
        if r is not None or sets
        else "There is no recording to read for this activity, "
        "only its totals: the charts, zones and laps need the watch's file.",
    )


def _tiles(store: Store, a: Activity, r: Recording | None, fit, settings: Settings, whole: bool) -> list[Tile]:
    tiles: list[Tile] = []
    distance = a.distance_m or (fit.distance_m if fit else None)
    moving = fit.moving_s if fit and fit.moving_s and a.sport in ("bike", "run") else None
    if whole:
        stopped = moving is not None and a.duration_s - moving >= 60
        tiles.append(Tile("Time", clock_time(a.duration_s), "", f"{clock_time(moving)} moving" if stopped else ""))
        if distance:
            tiles.append(Tile("Distance", *_distance(settings, a.sport, distance)))
    if distance and a.sport in ("swim", "bike", "run"):
        swum = _swum(r) if r is not None and a.sport == "swim" else None
        seconds = swum or moving or a.duration_s
        label = "Speed" if a.sport == "bike" else "Pace"
        tiles.append(
            Tile(label, *_pace(settings, a.sport, distance / seconds), "swimming, without the rests" if swum else "")
        )
    power = a.avg_power or (_mean(r.power) if r else None)
    if power and a.sport in ("bike", "run"):
        normalized = fit.normalized_power if fit else None
        tiles.append(
            Tile("Power", f"{round(power)}", "W avg", f"{round(normalized)} W normalised" if normalized else "")
        )
    heart = a.avg_hr or (_mean(r.hr) if r else None)
    if heart:
        top = a.max_hr or max(_known(r.hr if r else None), default=None)
        tiles.append(Tile("Heart rate", f"{round(heart)}", "bpm avg", f"{round(top)} at most" if top else ""))
    if r is not None and a.sport in ("bike", "run"):
        climb = r.ascent_m if r.ascent_m is not None else climbed(r.altitude)
        if climb is not None:
            height, unit = _height(settings, climb)
            tiles.append(Tile("Climbing", f"{height:,}", unit))
        turning = [c for c in _known(r.cadence) if c > 0]
        if turning:
            steps = a.sport == "run"
            tiles.append(
                Tile(
                    "Cadence",
                    f"{round(statistics.mean(turning) * (2 if steps else 1))}",
                    "steps/min" if steps else "rpm",
                )
            )
        if (per_beat := efficiency(r, a.sport)) is not None:
            unit = "m per beat" if a.sport == "run" else "W per bpm"
            tiles.append(Tile("Efficiency", f"{per_beat:.2f}", unit))
        if (drifted := drift(r, a.sport)) is not None:
            words = "less" if drifted >= 0 else "more"
            what = "pace" if a.sport == "run" else "power"
            tiles.append(
                Tile(
                    "Heart rate drift",
                    f"{drifted * 100:.1f}".replace("-", "−"),
                    "%",
                    f"{words} {what} per beat in the second half, warm-up left out",
                )
            )
    if whole:
        resting = load.recent_resting_hr(store, a.local_start(settings.zone()).date())
        th = load.thresholds_for(a.sport, hr_zones.heart_rate_zones(store), resting, settings)
        rated = feel_of(store, a, settings.zone()).effort
        stress = load.activity_stress(a, th, fit, load.activity_effort(a, settings), rated)
        tiles.append(Tile("Load", f"{round(stress.tss)}", "TSS", f"from {stress.method}"))
    if a.calories:
        tiles.append(Tile("Energy", f"{round(a.calories):,}", "kcal"))
    return tiles


def _route(a: Activity, r: Recording, fit, settings: Settings) -> route.Route | None:
    """Where an outdoor workout went. A virtual ride's positions are an invented place's, and a pool's are noise."""
    kind = a.type_key.lower().replace(" ", "_")
    if r.swum_s or any(word in kind for word in INDOOR_WORDS):
        return None
    distance = a.distance_m or (fit.distance_m if fit else None)
    return route.route(
        r.lat,
        r.long,
        r.breaks,
        min(CHART_POINTS, r.seconds),
        " ".join(_distance(settings, a.sport, distance)) if distance else "",
        _miles(settings),
        route.tiles_from_env() if settings.route_streets else None,
    )


def _swum(r: Recording) -> float | None:
    """The seconds swum: the pool lengths', else the laps that covered distance."""
    return r.swum_s or sum(lap.seconds for lap in r.laps if lap.metres and not lap.rest) or None


# Time in zones


def _zone(value: float, bounds: Sequence[float], faster_is_lower: bool) -> int:
    """The zone (0 to 4) a value falls in, as Settings shows them: a boundary starts the harder zone, except the last,
    which ends zone 4."""
    if faster_is_lower:
        return sum(value <= b for b in bounds[:3]) + (value < bounds[3])
    return sum(value >= b for b in bounds[:3]) + (value > bounds[3])


class Basis(StrEnum):
    """What time in zones goes by."""

    POWER = "power"
    PACE = "pace"
    HEART_RATE = "heart"


@dataclass(frozen=True)
class ZoneTime:
    """The seconds in each of the five zones by one basis, and how many the recording had."""

    basis: Basis
    seconds: tuple[float, ...]
    of: float

    @property
    def counted(self) -> float:
        return sum(self.seconds)


def time_in_zones(r: Recording, sport: str, settings: Settings, threshold_hr: float | None) -> list[ZoneTime]:
    """The time in the athlete's zones by each basis the recording and the thresholds allow, the default first: power or
    pace, then heart rate for a run or a ride. Pure, for any workout; nothing here is stored."""
    found: list[ZoneTime] = []

    def add(basis: Basis, values, bounds: Sequence[float], faster_is_lower: bool = False, of: float = r.seconds):
        """``values``: (a value as shown, the seconds it held)."""
        seconds = [0.0] * 5
        for value, held in values:
            seconds[_zone(round(value), bounds, faster_is_lower)] += held
        if sum(seconds):
            found.append(ZoneTime(basis, tuple(seconds), of))

    if sport == "bike" and settings.ftp_w:
        add(Basis.POWER, ((v, 1) for v in _known(r.power)), [round(settings.ftp_w * b) for b in POWER_BOUNDS])
    elif sport == "run" and settings.run_threshold_s_per_km and r.speed:
        threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
        paces = [
            (run_pace_shown(settings, 1000 / v), 1)
            for v in smooth(r.speed, PACE_SMOOTHING_S)
            if v is not None and v >= MOVING_SPEED
        ]
        add(Basis.PACE, paces, [round(threshold * b) for b in RUN_PACE_BOUNDS], True, len(paces))
    elif sport == "swim" and settings.swim_css_s_per_100m:
        laps = [lap for lap in r.laps if lap.metres and not lap.rest]
        paces = [(settings.pool.pace_shown(lap.seconds / lap.metres * 100), lap.seconds) for lap in laps]
        add(Basis.PACE, paces, swim_bounds(settings), True, sum(lap.seconds for lap in laps))
    if sport in ("run", "bike") and threshold_hr:
        add(Basis.HEART_RATE, ((v, 1) for v in _known(r.hr)), heart_rate_bounds(sport, threshold_hr))
    return found


def _zone_views(
    r: Recording, sport: str, settings: Settings, threshold_hr: float | None, source: str
) -> list[ZoneView]:
    """Time in zones as the page shows it, a view for each basis; with today's thresholds, as in Settings."""
    return [
        _zone_view(t, sport, settings, threshold_hr, source) for t in time_in_zones(r, sport, settings, threshold_hr)
    ]


def _zone_view(t: ZoneTime, sport: str, settings: Settings, threshold_hr: float | None, source: str) -> ZoneView:
    whole, notes = t.counted, []
    if t.basis is Basis.HEART_RATE:
        label, words = "Heart rate", f"By heart rate, threshold {round(threshold_hr)} bpm {source}"
        ranges = heart_rate_ranges(sport, threshold_hr)
        note = "Heart rate lags at the start of each effort, so short intervals look easier than they were."
        if settings.threshold_hr:
            note += (
                " Settings has one threshold heart rate for runs and rides; yours may differ a little between the two."
            )
        notes.append(note)
        if t.counted < NEARLY_ALL * t.of:
            whole = t.of
            notes.insert(
                0,
                f"Heart rate was recorded for {clock_time(t.counted)} of {clock_time(t.of)}. "
                "The percentages are of the whole workout.",
            )
    else:
        ranges = [getattr(z, sport) for z in zones(settings)]
        if t.basis is Basis.POWER:
            label, words = "Power", f"By power, FTP {settings.ftp_w} W"
        elif sport == "run":
            threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
            label, words = "Pace", f"By pace, threshold {format_pace(threshold)} {run_pace_unit(settings)}"
        else:
            css = swim_pace_text(settings, settings.swim_css_s_per_100m)
            label, words = "Pace", f"By pace of each lap, CSS {css}"
    rows = [
        ZoneRow(i + 1, ZONE_NAMES[i], ranges[i], clock_time(s), round(s / whole * 100)) for i, s in enumerate(t.seconds)
    ]
    return ZoneView(t.basis.value, label, words, rows, notes)


# Laps


def averaged(r: Recording, laps: Sequence[Lap]) -> list[Lap]:
    """The laps with their average heart rate and power, from the recording's seconds where the watch gave none."""
    out, at = [], 0.0
    for lap in laps:
        start, at = at, at + lap.seconds
        span = slice(round(start), round(at))
        heart = lap.avg_hr or (_mean(r.hr[span]) if r.hr else None)
        power = lap.avg_power or (_mean(r.power[span]) if r.power else None)
        out.append(replace(lap, avg_hr=heart, avg_power=power))
    return out


def recorded_laps(store: Store, activity: Activity) -> list[Lap]:
    """The activity's laps from its recording, or as they were kept for training load without one."""
    data = store.activity_fit(activity.source, activity.source_id)
    if data and (r := read(data)) is not None:
        return averaged(r, r.laps)
    fit = load.fit_summary(store, activity)
    return [Lap(seconds, metres, False) for seconds, metres in fit.laps] if fit else []


def kept_laps(store: Store, activity: Activity, *, read: bool = True) -> list[Lap] | None:
    """`recorded_laps`, kept once read: a recording takes about a second to read. With ``read`` off, None instead of
    reading a file, for a page; `read_laps_job` reads them in the background."""
    rows = store.activity_laps(activity.source, activity.source_id)
    if rows is not None:
        return [Lap(*row) for row in rows]
    has_file = store.has_fit(activity.source, activity.source_id)
    if has_file and not read:
        return None
    laps = recorded_laps(store, activity)
    if has_file:
        rows = [[x.seconds, x.metres, x.rest, x.avg_hr, x.avg_power] for x in laps]
        store.save_activity_laps(activity.source, activity.source_id, rows)
    return laps


READ_LAPS_JOB = "workout-laps"
READ_LAPS_SECONDS = 60  # a run's length; with more to read, the next run starts right after


def read_laps_job(store: Store) -> Job:
    """Reads the laps of the plan's swims, rides and runs not read yet, the latest first, resting as long as it works
    so the pages stay quick. Nothing to read, it doesn't run."""

    def waiting() -> Activity | None:
        first = store.first_planned_week()
        return store.unread_laps(first) if first else None

    def run() -> None:
        until = clock.monotonic() + READ_LAPS_SECONDS
        while clock.monotonic() < until and (activity := waiting()) is not None:
            began = clock.monotonic()
            try:
                kept_laps(store, activity)
            except (ArithmeticError, ValueError):  # one odd file doesn't keep the rest waiting
                log.warning("An activity's laps could not be read.")
                store.save_activity_laps(activity.source, activity.source_id, [])
            clock.sleep(min(clock.monotonic() - began, 5.0))

    return Job(
        READ_LAPS_JOB,
        run,
        every=timedelta(hours=1),
        due=lambda: waiting() is not None,
        active=lambda: waiting() is not None,
        listed=False,
    )


def _laps(r: Recording, sport: str, settings: Settings) -> tuple[str, list[LapRow]]:
    """The laps the watch recorded, a rest shown beside the lap before it; a run recorded as one lap is split by
    kilometre or mile."""
    title = "Laps"
    laps = list(r.laps)
    if sum(1 for lap in laps if not _is_rest(lap, sport)) < 2:
        if sport != "run":
            return title, []
        title, laps = "Splits", _splits(r, KM_PER_MILE * 1000 if _miles(settings) else 1000.0)
        if len(laps) < 2:
            return title, []
    rows: list[LapRow] = []
    for lap in averaged(r, laps):
        if _is_rest(lap, sport):
            if rows and not rows[-1].rest:
                last = rows.pop()
                rows.append(LapRow(last.number, last.time, last.distance, last.pace, last.hr, clock_time(lap.seconds)))
            continue
        if sport == "bike" and lap.avg_power:
            pace = f"{round(lap.avg_power)} W"
        else:
            pace = " ".join(_pace(settings, sport, lap.metres / lap.seconds)) if lap.metres else ""
        rows.append(
            LapRow(
                number=len(rows) + 1,
                time=clock_time(lap.seconds),
                distance=" ".join(_distance(settings, sport, lap.metres)) if lap.metres else "",
                pace=pace,
                hr=f"{round(lap.avg_hr)}" if lap.avg_hr else "",
                rest="",
            )
        )
    return title, rows


def _is_rest(lap: Lap, sport: str) -> bool:
    return lap.rest or (sport == "swim" and not lap.metres)


def _splits(r: Recording, metres: float) -> list[Lap]:
    """A run cut every ``metres``; the last piece is left out when it is under 50 m."""
    out: list[Lap] = []
    start, base, last = 0, None, 0.0
    for i, d in enumerate(r.distance or ()):
        if d is None:
            continue
        base = d if base is None else base
        last = d
        if d - base >= metres:
            out.append(Lap(i - start, d - base, False))
            start, base = i, d
    if base is not None and last - base >= 50 and r.seconds > start:
        out.append(Lap(r.seconds - start, last - base, False))
    return out


def _bests(r: Recording, sport: str, settings: Settings) -> list[Tile]:
    if sport == "bike":
        best = ((label, best_average(r.power, window)) for window, label in POWER_BESTS)
        return [Tile(label, f"{round(watts)}", "W") for label, watts in best if watts]
    if sport != "run":
        return []
    out = []
    for metres, label in RUN_BESTS:
        if (label == "1 km" and _miles(settings)) or (label == "1 mile" and not _miles(settings)):
            continue
        if seconds := fastest(r.distance, metres):
            out.append(Tile(label, clock_time(seconds), "", " ".join(_pace(settings, sport, metres / seconds))))
    return out


def _strength(store: Store, a: Activity, settings: Settings) -> list[StrengthRow]:
    """The working sets of an imported strength workout, by exercise in the order done: "8 × 60 kg, 8 × 62.5 kg"."""
    if a.sport != "strength":
        return []
    pounds = _miles(settings)
    done: dict[str, list[str]] = {}
    for s in macrofactor.workout_sets(store, a.source, a.source_id):
        if s.warmup:
            continue
        weight = s.weight_kg * 2.20462 if s.weight_kg and pounds else s.weight_kg
        parts = [f"{s.reps:g}" if s.reps else "", f"{round(weight, 1):g} {'lb' if pounds else 'kg'}" if weight else ""]
        done.setdefault(s.exercise, []).append(" × ".join(p for p in parts if p) or "1 set")
    return [StrengthRow(name, ", ".join(sets)) for name, sets in done.items()]


# The charts: a panel each for pace or power, heart rate and elevation, over the same minutes


@dataclass(frozen=True)
class Frame:
    width: int
    left: float
    right: float
    panel: float  # a panel's height
    ticks: int  # about this many times along the bottom


DESKTOP = Frame(760, 46, 752, 92, 8)
PHONE = Frame(326, 40, 320, 80, 4)
HEAD = 24  # a panel's label
GAP = 14


def _r(x: float) -> str:
    return f"{round(x, 1):g}"


def _points(values: Sequence[float | None], count: int) -> list[tuple[float, float | None]]:
    """``count`` equal stretches of the workout: (the middle as a share of it, the mean)."""
    n = len(values)
    count = min(count, n)
    return [((i + 0.5) / count, _mean(values[i * n // count : (i + 1) * n // count])) for i in range(count)]


def _nice(low: float, high: float, steps: Sequence[float]) -> tuple[float, float, float]:
    """An axis around ``low`` to ``high`` with at most four steps between its ends."""
    step = next((s for s in steps if (high - low) / s <= 3), steps[-1])
    first = math.floor(low / step) * step
    last = math.ceil(high / step) * step
    return first, max(last, first + step), step


NUMBER_STEPS = (5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000)
PACE_STEPS = (10, 15, 30, 60, 120, 300, 600)


@dataclass(frozen=True)
class Series:
    title: str
    css: str
    values: Sequence[float | None]
    steps: Sequence[float]
    fmt: Callable[[float], str]
    flipped: bool = False  # a faster pace is a lower number, drawn higher
    area: bool = False


def _series(r: Recording, sport: str, settings: Settings) -> list[Series]:
    out: list[Series] = []
    whole = lambda v: f"{round(v):,}"  # noqa: E731
    if sport == "bike" and _known(r.power):
        out.append(Series("Power, W", "effort", smooth(r.power, PACE_SMOOTHING_S), NUMBER_STEPS, whole))
    elif sport == "bike" and r.speed:
        shown = [None if v is None else _speed(settings, v)[0] for v in r.speed]
        out.append(Series(f"Speed, {_speed(settings, 1)[1]}", "effort", shown, NUMBER_STEPS, whole))
    elif sport == "run" and r.speed:
        paces = [
            run_pace_shown(settings, 1000 / v) if v is not None and v >= MOVING_SPEED else None
            for v in smooth(r.speed, PACE_SMOOTHING_S)
        ]
        out.append(Series(f"Pace, {run_pace_unit(settings)}", "effort", paces, PACE_STEPS, format_pace, flipped=True))
    if r.hr:
        out.append(Series("Heart rate, bpm", "heart", r.hr, NUMBER_STEPS, whole))
    if r.altitude and sport in ("bike", "run"):
        high = [None if v is None else v * (FEET_PER_M if _miles(settings) else 1) for v in r.altitude]
        out.append(Series(f"Elevation, {_height(settings, 0)[1]}", "height", high, NUMBER_STEPS, whole, area=True))
    return [s for s in out if len(_known(s.values)) >= 2]


def _charts(r: Recording, sport: str, settings: Settings) -> dict | None:
    series = _series(r, sport, settings) if r.seconds >= 60 else []
    if not series:
        return None
    return {
        "points": _readings(series, r, settings),
        "desktop": _chart(series, r.seconds, DESKTOP),
        "phone": _chart(series, r.seconds, PHONE),
        "label": f"{', '.join(s.title.split(',')[0] for s in series)} over {clock_time(r.seconds)}",
    }


def _readings(series: list[Series], r: Recording, settings: Settings) -> dict:
    """What the page says at each point of the charts (`static/workout.js`): the time into the workout, how far, and
    each line's value there, the same mean the line is drawn from."""
    at = [share for share, _ in _points(series[0].values, CHART_POINTS)]
    far = [v for _, v in _points(r.distance, CHART_POINTS)] if r.distance else [None] * len(at)
    return {
        "at": [clock_time(share * r.seconds) for share in at],
        "far": ["" if v is None else " ".join(_distance(settings, "", v)) for v in far],
        "rows": [
            {
                "name": s.title.split(", ")[0],
                "css": s.css,
                "values": ["–" if v is None else f"{s.fmt(v)} {unit}" for _, v in _points(s.values, CHART_POINTS)],
            }
            for s in series
            for unit in [s.title.split(", ")[1]]
        ],
    }


def _chart(series: list[Series], seconds: int, f: Frame) -> dict:
    panels, top = [], 0.0
    for s in series:
        points = _points(s.values, CHART_POINTS)
        known = sorted(_known([v for _, v in points]))
        # The slowest and fastest 2% (a stop, a jump in the signal) don't stretch the axis; the line is cut there.
        cut = len(known) // 50 if not s.area else 0
        first, last, step = _nice(known[cut], known[-1 - cut], s.steps)
        y0, y1 = top + HEAD, top + HEAD + f.panel

        def y(v: float, first=first, last=last, y0=y0, y1=y1, flipped=s.flipped) -> float:
            share = (min(max(v, first), last) - first) / (last - first)
            return y0 + (y1 - y0) * (share if flipped else 1 - share)

        lines: list[list[tuple[float, float]]] = [[]]
        for share, v in points:
            if v is None:
                if lines[-1]:
                    lines.append([])
            else:
                lines[-1].append((f.left + (f.right - f.left) * share, y(v)))
        path = " ".join(
            f"{'M' if i == 0 else 'L'}{_r(px)} {_r(py)}" for line in lines for i, (px, py) in enumerate(line)
        )
        area = " ".join(
            f"M{_r(line[0][0])} {_r(y1)} "
            + " ".join(f"L{_r(px)} {_r(py)}" for px, py in line)
            + f" L{_r(line[-1][0])} {_r(y1)} Z"
            for line in lines
            if s.area and line
        )
        ticks = [first + step * i for i in range(round((last - first) / step) + 1)]
        panels.append(
            {
                "title": s.title,
                "css": s.css,
                "title_y": _r(top + 12),
                "ys": [None if v is None else round(y(v), 1) for _, v in points],
                "path": path,
                "area": area,
                "grid": [(_r(y(t)), s.fmt(t)) for t in ticks],
            }
        )
        top = y1 + GAP
    minute = next(m for m in (1, 2, 5, 10, 15, 20, 30, 60, 120, 240, 600) if seconds / 60 / m <= f.ticks or m == 600)
    times = [
        (
            _r(f.left + (f.right - f.left) * m * 60 / seconds),
            f"{m // 60}:{m % 60:02d}" if seconds >= 5400 else f"{m} min" if m else "0",
        )
        for m in range(0, int(seconds // 60) + 1, minute)
        if m * 60 <= seconds * 0.97
    ]
    return {
        "width": f.width,
        "height": _r(top + 10),
        "left": f.left,
        "right": f.right,
        "panels": panels,
        "times": times,
        "times_y": _r(top + 4),
    }
