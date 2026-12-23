"""Open-water swims: which swim of a week can go to open water, and when the water can be swum in.

Open water is a place the athlete gives hours in Settings (`Facility.OPEN_WATER`); without them nothing here applies.
In Build and Peak, one easy endurance swim a week (never a test, a hard set or drills, which need walls and a clock)
gets an open-water version (`version`), which the scheduler prefers while the water is open (`options.ways`). It
carries the hours it can be swum in this week: the place's hours, in its season, between sunrise and sunset, without
the forecast hours over a limit (`shut_hours`). Bad weather leaves the swim in the pool, or placed by the usual rules
when the pool is closed.

The app doesn't know the water: no source it reads has the temperature, currents or quality of a lake or a beach
(docs/training-science.md, "Open-water swims"). The workout says so (`workouts.OPEN_WATER_NOTE`).

`candidate` is the swim that can go there, `open_spans` when the water is open. The scheduler's preference is
`OPEN_WATER_BONUS`, `Session.water` holds the minutes, `planner.water_move` says when the weather sends the swim to
the pool, and `activity.is_open_water` keeps a synced one's pace out of targets, zones, CSS and load. Pure.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from ..core.settings import Facility, Settings, in_months
from .conditions import STORM_CODES, Condition, Forecast, HourWeather, feels, span_weather
from .options import day_light
from .races import race_type
from .sessions import OPEN_WATER_SWIM, Phase, Session, Sport, Week
from .week_types import minute_of

PHASES = (Phase.BUILD, Phase.PEAK)
# The pool session that can go to open water: easy and steady, the closest to the race's swim.
FROM = "Endurance swim"
# A thunderstorm shuts the water for this long after its last hour as well: 30 minutes after the last thunder
# (docs/training-science.md), and the forecast is by the hour.
AFTER_STORM = timedelta(hours=1)


def races_a_swim(settings: Settings) -> bool:
    return any(leg.sport is Sport.SWIM and leg.km > 0 for leg in race_type(settings).legs)


def shut_hours(settings: Settings, forecast: Forecast | None, week_start: date, today: date) -> dict:
    """``{(day, hour): HourWeather}`` for the week's hours the forecast shuts open water: a thunderstorm and the hour
    after it, and the wind and cold limits in Settings. Empty without a forecast or open water."""
    out: dict[tuple[int, int], HourWeather] = {}
    if forecast is None or not settings.has_open_water:
        return out
    limits, tz = settings.open_water, settings.zone()

    def shut(at, condition: Condition) -> None:
        local = at.astimezone(tz)
        day = (local.date() - week_start).days
        if 0 <= day <= 6 and local.date() >= today:
            out.setdefault((day, local.hour), HourWeather(1, condition))

    for h in forecast.hours:
        if h.code in STORM_CODES:
            shut(h.at, Condition.STORM)
            shut(h.at + AFTER_STORM, Condition.STORM)
    for h in forecast.hours:
        if h.wind >= limits.wind_kmh:
            shut(h.at, Condition.WIND)
        if (f := feels(h)) is not None and f < limits.feels_c:
            shut(h.at, Condition.COOL)
    return out


def open_spans(
    settings: Settings, week_start: date, shut: dict, closed_days: set[int] | frozenset[int] = frozenset()
) -> tuple[tuple[int, int, int], ...]:
    """When open water can be swum in this week, as (day, start, end) in minutes: its hours, in its season, in
    daylight, without the ``shut`` hours. Nothing on ``closed_days`` (away from home) nor without a location: the app
    can't tell when it is dark there."""
    hours = settings.facilities.get(Facility.OPEN_WATER)
    if hours is None or settings.location is None:
        return ()
    out: list[tuple[int, int, int]] = []
    for day in range(7):
        if day in closed_days or not in_months(settings.open_water_months, (week_start + timedelta(days=day)).month):
            continue
        rise, set_ = day_light(settings, week_start, day)
        for r in hours.on(day):
            at, end = max(minute_of(r.start), rise), min(minute_of(r.end), set_)
            for hour in sorted(h for d, h in shut if d == day):
                if hour * 60 >= end:
                    break
                if at < hour * 60:
                    out.append((day, at, hour * 60))
                at = max(at, (hour + 1) * 60)
            if at < end:
                out.append((day, at, end))
    return tuple(out)


def why_none(settings: Settings, weeks: list[Week], today: date) -> str | None:
    """Why no swim can go to open water although it has hours, for its card in Settings: a race without a swim, or no
    day ahead in a Build or Peak week when it can be swum in. None when one can, without hours, or without a location
    (the card asks for that itself)."""
    if not settings.has_open_water or settings.location is None:
        return None
    if not races_a_swim(settings):
        return "No swims go there: your race has no swim."
    ahead = [w for w in weeks if w.phase in PHASES and w.start + timedelta(days=6) >= today]
    if not ahead:
        return "No swims go there: only Build and Peak weeks have them, and none are left before your race."
    if any(w.start + timedelta(days=day) >= today for w in ahead for day, _, _ in open_spans(settings, w.start, {})):
        return None
    first, last = max(ahead[0].start, today), ahead[-1].start + timedelta(days=6)
    months = f"{first:%B}" if (first.year, first.month) == (last.year, last.month) else f"{first:%B} to {last:%B}"
    return f"No swims go there: your Build and Peak weeks are in {months}, with no day in this season and these hours."


def candidate(settings: Settings, week: Week, sessions: list[Session]) -> Session | None:
    """The one swim of the week that can go to open water: the longest easy endurance swim of a Build or Peak week,
    for a race with a swim. None in a week off or easing back in, or with one there already."""
    if not settings.has_open_water or week.phase not in PHASES or week.paused or not races_a_swim(settings):
        return None
    if any(s.open_water for s in sessions):
        return None
    return max((s for s in sessions if s.name == FROM and not s.test and not s.hard), key=_length, default=None)


def _length(s: Session) -> int:
    return s.minutes


def version(s: Session, water: tuple[tuple[int, int, int], ...], variant: int) -> Session:
    """The swim ``s`` as an open-water swim of the same length."""
    return replace(s, name=OPEN_WATER_SWIM, variant=variant, water=water, work=0)


def shut_reason(shut: dict, day: int, start: int, end: int) -> str | None:
    """ "Thunderstorms forecast 9:00–11:00." when the forecast shuts open water in those minutes of a day."""
    found = span_weather(shut, day, start, end)
    return found.reason if found is not None else None


def warning(settings: Settings, forecast: Forecast | None, day: date, start: int, end: int) -> str | None:
    """What the forecast now says against an open-water swim already planned: `shut_reason` for its own hours."""
    monday = day - timedelta(days=day.weekday())
    return shut_reason(shut_hours(settings, forecast, monday, day), day.weekday(), start, end)
