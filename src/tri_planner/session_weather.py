"""The weather each outdoor swim, ride and run was done in, kept with the activity so a session in heat can be told
from a cool one long after its forecast is gone.

The forecast job keeps the hours just past at the athlete's place for a week (`remember`: `RECENT_KEY`, each hour from
the last forecast that had it). After every Garmin sync and every new forecast, `keep` stores the hours of each recent
activity done outdoors that has none yet, planned or not (the `activity_weather` table).

Nothing is stored rather than the wrong weather: not on days away from home nor on a clock other than home's (the
forecast is for home), not for hours before the place in Settings changed, nor when an hour is missing. An indoor
activity has none: told by its type, or, when the type doesn't say, by the planned session it was done for.

`felt_hot` answers "was this activity done in heat?" from the stored hours (`hours_of`).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from .matching import WeekActuals
from .scheduler import Placement, minute_of
from .sessions import Sport, monday_of
from .settings import Settings, TemperatureUnit
from .store import Activity, Store, offset_minutes
from .weather import MAX_AGE, Forecast, Hour, _signed, _temperature, _wind, feels, hot

log = logging.getLogger(__name__)

RECENT_KEY = "recent_weather"
# How long past hours wait for their activity: a watch synced a few days late still gets its weather.
RECENT_DAYS = 7
SPORTS = ("swim", "bike", "run")
HOUR = timedelta(hours=1)
NBSP = "\u00a0"

# Words in a source's activity type that say where it was done. A plain "running" or "cycling" doesn't.
INDOOR_WORDS = ("indoor", "treadmill", "virtual", "spinning", "lap_swimming", "pool")
OUTDOOR_WORDS = ("open_water", "trail", "road", "street", "gravel", "mountain", "cyclocross", "downhill", "commut")


# The hours just past


def recent(store: Store) -> Forecast | None:
    text = store.state(RECENT_KEY)
    if text is None:
        return None
    try:
        return Forecast.from_json(text)
    except (ValueError, KeyError, TypeError, IndexError):
        log.warning("The saved recent weather could not be read; starting again from this forecast.")
        return None


def _place(forecast: Forecast) -> tuple[float, float]:
    return round(forecast.latitude, 4), round(forecast.longitude, 4)


def merged(before: Forecast | None, forecast: Forecast) -> Forecast:
    """The recent hours with a new forecast's: those it has up to `MAX_AGE` ahead (later ones are too unsure to stand
    for what the weather was), and older ones of the last `RECENT_DAYS` from ``before``. A forecast for another place
    starts afresh from now: its earlier hours aren't where the athlete was."""
    since = None
    old: list[Hour] = []
    if before is not None and _place(before) == _place(forecast):
        old = before.hours
        since = old[0].at if old else None
    elif before is not None:
        since = forecast.fetched_at
    new = [h for h in forecast.hours if h.at < forecast.fetched_at + MAX_AGE and (since is None or h.at >= since)]
    by_time = {h.at: h for h in [*old, *new]}
    oldest = forecast.fetched_at - timedelta(days=RECENT_DAYS)
    return replace(forecast, hours=[by_time[at] for at in sorted(by_time) if at >= oldest])


def remember(store: Store, forecast: Forecast) -> None:
    """Keep a new forecast's hours around now, for the activities done in them (`weather.refresh`)."""
    store.set_state(RECENT_KEY, merged(recent(store), forecast).to_json())


# Which activities were outdoors


def type_says(activity: Activity) -> bool | None:
    """Whether the activity's own type says it was outdoors; None when it doesn't say."""
    key = activity.type_key.lower().replace(" ", "_")
    if any(w in key for w in INDOOR_WORDS):
        return False
    if any(w in key for w in OUTDOOR_WORDS):
        return True
    # A swim is in a pool unless it says open water.
    return False if activity.sport == "swim" else None


def _planned_outdoors(settings: Settings, activity: Activity, p: Placement) -> bool:
    """Whether the part of the planned session the activity was done for was outdoors: the nearest commute leg or time
    in a window, or an indoor brick's run off the bike when that is outdoors."""
    local = activity.local_start(settings.zone())
    minute = local.hour * 60 + local.minute
    part = min(p.parts, key=lambda part: abs(minute_of(part.start) - minute), default=None)
    if not p.indoor or (part is not None and part.leg is not None):
        return True
    return p.session.sport is Sport.BRICK and p.run_outdoors and activity.sport == "run"


def _overlaps(a: Activity, b: Activity) -> bool:
    return a.start < _end(b) and b.start < _end(a)


def _end(activity: Activity) -> datetime:
    return activity.start + timedelta(seconds=activity.duration_s)


class _Outdoors:
    """Whether recent activities were outdoors, at home's place, reading each week's plan once."""

    def __init__(self, store: Store, settings: Settings, activities: list[Activity], now: datetime) -> None:
        self.store = store
        self.settings = settings
        self.today = now.astimezone(settings.zone()).date()
        self.indoor = [a for a in activities if type_says(a) is False]
        self.weeks: dict = {}

    def _week(self, monday) -> tuple[list[Placement], WeekActuals | None]:
        if monday not in self.weeks:
            from .service import actuals_for

            schedule = self.store.schedule(monday)
            actuals = actuals_for(self.store, schedule, self.today) if schedule is not None else None
            self.weeks[monday] = (schedule.placements if schedule is not None else [], actuals)
        return self.weeks[monday]

    def _placement(self, activity: Activity) -> Placement | None:
        day = activity.local_start(self.settings.zone()).date()
        placements, actuals = self._week(monday_of(day))
        key = (activity.source, activity.source_id)
        for p in placements if actuals is not None else []:
            if any((a.source, a.source_id) == key for a in actuals.session(p).activities):
                return p
        return None

    def __call__(self, activity: Activity) -> bool:
        said = type_says(activity)
        if activity.sport not in SPORTS or said is False or self.away(activity):
            return False
        # A second recording of an indoor one (the head unit's of a virtual ride).
        if any(a.sport == activity.sport and _overlaps(a, activity) for a in self.indoor):
            return False
        p = self._placement(activity) if said is None else None
        return p is None or _planned_outdoors(self.settings, activity, p)

    def away(self, activity: Activity) -> bool:
        start = activity.local_start(self.settings.zone())
        days = {start.date(), (start + timedelta(seconds=activity.duration_s)).date()}
        return any(self.store.edits(monday_of(d)).away_on(d.weekday()) is not None for d in days)


# Keeping them


def _hours_during(weather: Forecast, activity: Activity) -> list[Hour]:
    """The hours the activity was done in, or none when one is missing."""
    end = _end(activity)
    hours = [h for h in weather.hours if h.at < end and h.at + HOUR > activity.start]
    at = activity.start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    wanted = []
    while at < end:
        wanted.append(at)
        at += HOUR
    return hours if wanted and [h.at for h in hours] == wanted else []


def keep(store: Store, now: datetime) -> int:
    """Store the weather of the last days' outdoor activities that have none, and forget it for one that turned out
    to be indoors or on a day away (its type corrected, a trip entered late). How many were stored."""
    settings = store.settings()
    recent_weather = recent(store)
    day = now.astimezone(UTC).date()
    activities = [
        a
        for a in store.activities(every=True)
        if a.sport in SPORTS and a.start.astimezone(UTC).date() >= day - timedelta(days=RECENT_DAYS)
    ]
    # Only for the place in Settings now, as the forecast itself (`Forecast.for_settings`).
    here = recent_weather.for_settings(settings, recent_weather.fetched_at) if recent_weather else None
    outdoors = _Outdoors(store, settings, activities, now)
    stored = 0
    for a in activities:
        has = store.activity_weather(a.source, a.source_id) is not None
        if not outdoors(a):
            if has:
                store.delete_activity_weather(a.source, a.source_id)
            continue
        # On another clock than home's: elsewhere, whatever the week says.
        elsewhere = a.utc_offset_min is not None and a.utc_offset_min != offset_minutes(a.start, settings.zone())
        if has or here is None or elsewhere:
            continue
        if hours := _hours_during(here, a):
            store.save_activity_weather(a.source, a.source_id, [_to_dict(h) for h in hours])
            stored += 1
    return stored


def keep_after(store: Store, now: datetime | None = None) -> None:
    """`keep` after a sync or a new forecast, logging instead of failing the job that ran it."""
    try:
        keep(store, now or datetime.now(UTC))
    except Exception:
        log.exception("Keeping the weather of the last activities failed")


def _to_dict(h: Hour) -> dict:
    return {
        "at": h.at.isoformat(),
        "temperature_c": h.temperature,
        "feels_like_c": h.apparent,
        "rain_mm": h.precipitation,
        "snow_cm": h.snowfall,
        "wind_kmh": h.wind,
        "code": h.code,
    }


def _from_dict(d: dict) -> Hour:
    return Hour(
        at=datetime.fromisoformat(d["at"]),
        temperature=d["temperature_c"],
        apparent=d["feels_like_c"],
        rain_probability=0.0,  # it is over: only what fell is kept
        precipitation=d["rain_mm"],
        snowfall=d["snow_cm"],
        wind=d["wind_kmh"],
        code=d["code"],
    )


# Reading them


def hours_of(store: Store, activity: Activity) -> list[Hour]:
    """The hours the activity was done in; empty when its weather isn't known (indoors, away, no forecast)."""
    return [_from_dict(d) for d in store.activity_weather(activity.source, activity.source_id) or []]


def felt_hot(settings: Settings, hours: Iterable[Hour]) -> bool:
    """Whether an activity done in these hours (`hours_of`) was done in heat: one of them felt as hot as the heat
    limit in Settings. Without hours, no: nothing says it was."""
    return any(hot(settings, h) for h in hours)


def compare_rows(store: Store, settings: Settings, activities: Sequence[Activity]) -> list[tuple[str, str, str, str]]:
    """The Weather row of the session page's Planned and done, as `today._comparison`'s rows, or none:
    "12 °C, feels 9 · wind 18 km/h · rain 2 mm", and "Hot: 33 °C, feels 36 · wind 8 km/h" in heat."""
    hours = [h for a in activities for h in hours_of(store, a)]
    if not hours:
        return []
    heat = felt_hot(settings, hours)
    facts = []
    known = [h for h in hours if feels(h) is not None]
    if known:
        # The hour that felt coldest, or in heat the hottest, as the forecast's line does.
        h = (max if heat else min)(known, key=feels)
        shown = [_signed(_temperature(settings, t)) for t in (h.temperature, h.apparent) if t is not None]
        unit = "°F" if settings.temperature_unit is TemperatureUnit.FAHRENHEIT else "°C"
        facts.append(f"{shown[0]} {unit}" + (f", feels {shown[1]}" if len(set(shown)) > 1 else ""))
    facts.append(f"wind {_wind(settings, max(h.wind for h in hours))}")
    by_time = {h.at: h for h in hours}.values()  # a ride and its run can share an hour
    for what, total, amount in (
        ("snow", sum(h.snowfall for h in by_time), "cm"),
        ("rain", sum(h.precipitation for h in by_time if not h.snowfall), "mm"),
    ):
        if total > 0:
            facts.append(f"{what} {'under 1' if total < 1 else round(total)} {amount}")
    # On a phone it wraps between the facts, never inside one.
    text = " · ".join(fact.replace(" ", NBSP) for fact in facts)
    return [("Weather", "", ("Hot: " if heat else "") + text, "under" if heat else "")]
