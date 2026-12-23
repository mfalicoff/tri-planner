"""Weather: the hourly forecast from Open-Meteo (no key), turned into penalties for outdoor sessions.

Every 3 hours the ``forecast`` job fetches the hourly forecast for the athlete's location and keeps it. Only the
coordinates go to Open-Meteo: times come back in UTC and are read in the athlete's time zone here. Never log the
location or the coordinates.

Each forecast hour gets a penalty from the weather thresholds in Settings: rain, a thunderstorm or strong
wind, heavy snow or extreme cold, freezing rain, heat (the "feels like" temperature). Days more than 3 days ahead
count half, since the forecast is less sure. An outdoor session's own hours (its start to its end) take the worst of
theirs, and the scheduler weighs that penalty against another start time, moving the session or taking it indoors (a
threshold test weighs it double).

At 6 pm the ``replan`` job re-solves the next 3 days if the forecast for a planned outdoor session crossed a
threshold since the last solve.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .jobs import Job
from .settings import DistanceUnit, Settings, TemperatureUnit, TimeRange, Window, format_clock

log = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY = (
    "temperature_2m",
    "apparent_temperature",
    "precipitation_probability",
    "precipitation",
    "snowfall",
    "wind_speed_10m",
    "weather_code",
)
FORECAST_DAYS = 16
STATE_KEY = "forecast"
FORECAST_JOB = "forecast"
REPLAN_JOB = "replan"
FORECAST_EVERY = timedelta(hours=3)
REPLAN_AT = time(18)
# A forecast older than this is not used: a stale forecast would move sessions for weather that has passed.
MAX_AGE = timedelta(hours=24)
# Forecasts further ahead than this count half.
SURE_DAYS = 3
# The evening re-plan looks at today and this many days after it.
REPLAN_DAYS = 3

# WMO weather codes.
FREEZING_CODES = frozenset({56, 57, 66, 67})
STORM_CODES = frozenset({95, 96, 97, 98, 99})
# Under this much snow an hour, the forecast line says "light snow".
LIGHT_SNOW_CM_PER_HOUR = 0.5
SNOW_CODES = frozenset({71, 73, 75, 77, 85, 86})
RAIN_CODES = frozenset({51, 53, 55, 61, 63, 65, 80, 81, 82})


class ForecastError(Exception):
    """The forecast service did not answer, or answered with something unreadable."""


@dataclass(frozen=True)
class Hour:
    """One forecast hour, starting at ``at`` (UTC). Missing values read as calm, dry and mild."""

    at: datetime
    temperature: float | None
    apparent: float | None
    rain_probability: float
    precipitation: float
    snowfall: float
    wind: float
    code: int


@dataclass(frozen=True)
class Forecast:
    fetched_at: datetime
    latitude: float
    longitude: float
    hours: list[Hour]

    def for_settings(self, settings: Settings, now: datetime) -> Forecast | None:
        """This forecast if it is for the athlete's current location and recent enough to use."""
        loc = settings.location
        if loc is None or (round(loc.latitude, 4), round(loc.longitude, 4)) != (
            round(self.latitude, 4),
            round(self.longitude, 4),
        ):
            return None
        if now - self.fetched_at > MAX_AGE:
            return None
        return self

    def to_json(self) -> str:
        return json.dumps(
            {
                "fetched_at": self.fetched_at.isoformat(),
                "latitude": self.latitude,
                "longitude": self.longitude,
                "hours": [
                    [
                        int(h.at.timestamp()),
                        h.temperature,
                        h.apparent,
                        h.rain_probability,
                        h.precipitation,
                        h.snowfall,
                        h.wind,
                        h.code,
                    ]
                    for h in self.hours
                ],
            }
        )

    @classmethod
    def from_json(cls, text: str) -> Forecast:
        d = json.loads(text)
        return cls(
            fetched_at=datetime.fromisoformat(d["fetched_at"]),
            latitude=d["latitude"],
            longitude=d["longitude"],
            hours=[
                Hour(datetime.fromtimestamp(row[0], UTC), row[1], row[2], row[3], row[4], row[5], row[6], row[7])
                for row in d["hours"]
            ],
        )


def _number(values: list, i: int, default: float | None = 0.0) -> float | None:
    if i >= len(values) or values[i] is None:
        return default
    return float(values[i])


def parse_open_meteo(data: dict, fetched_at: datetime, latitude: float, longitude: float) -> Forecast:
    """Read Open-Meteo's hourly answer (``timeformat=unixtime``, UTC)."""
    try:
        hourly = data["hourly"]
        times = hourly["time"]
    except (KeyError, TypeError) as e:
        raise ForecastError("The forecast service sent no hourly forecast.") from e
    cols = {name: hourly.get(name) or [] for name in HOURLY}
    hours = []
    for i, t in enumerate(times):
        hours.append(
            Hour(
                at=datetime.fromtimestamp(int(t), UTC),
                temperature=_number(cols["temperature_2m"], i, None),
                apparent=_number(cols["apparent_temperature"], i, None),
                rain_probability=_number(cols["precipitation_probability"], i) or 0.0,
                precipitation=_number(cols["precipitation"], i) or 0.0,
                snowfall=_number(cols["snowfall"], i) or 0.0,
                wind=_number(cols["wind_speed_10m"], i) or 0.0,
                code=int(_number(cols["weather_code"], i) or 0),
            )
        )
    return Forecast(fetched_at=fetched_at, latitude=latitude, longitude=longitude, hours=hours)


Fetch = Callable[[float, float], dict]


def open_meteo_fetch(latitude: float, longitude: float, timeout: float = 20.0) -> dict:
    """The raw hourly forecast. Sends only the coordinates; times come back in UTC."""
    query = urlencode(
        {
            "latitude": f"{latitude:.4f}",
            "longitude": f"{longitude:.4f}",
            "hourly": ",".join(HOURLY),
            "forecast_days": FORECAST_DAYS,
            "timeformat": "unixtime",
        }
    )
    request = Request(f"{FORECAST_URL}?{query}", headers={"User-Agent": "tri-planner"})
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 (fixed https URL)
            return json.load(response)
    except (URLError, TimeoutError, ValueError) as e:
        # The exception text can hold the URL, and so the coordinates: don't pass it on.
        raise ForecastError(f"The forecast service did not answer ({type(e).__name__}).") from None


def saved_forecast(store) -> Forecast | None:
    text = store.state(STATE_KEY)
    if text is None:
        return None
    try:
        return Forecast.from_json(text)
    except (ValueError, KeyError, TypeError, IndexError):
        log.warning("The saved forecast could not be read; waiting for the next one.")
        return None


def current_forecast(store, settings: Settings, now: datetime | None = None) -> Forecast | None:
    """The saved forecast, if it is for the athlete's location and recent."""
    forecast = saved_forecast(store)
    if forecast is None:
        return None
    return forecast.for_settings(settings, now or datetime.now(UTC))


def refresh(store, fetch: Fetch, now: datetime | None = None) -> Forecast | None:
    """Fetch and keep the forecast. Without a location there is nothing to fetch."""
    from . import session_weather

    loc = store.settings().location
    if loc is None:
        return None
    data = fetch(loc.latitude, loc.longitude)
    forecast = parse_open_meteo(data, now or datetime.now(UTC), loc.latitude, loc.longitude)
    store.set_state(STATE_KEY, forecast.to_json())
    session_weather.remember(store, forecast)
    return forecast


# From forecast hours to slot penalties


class Condition(StrEnum):
    RAIN = "rain"
    WIND = "wind"
    STORM = "storm"
    SNOW = "snow"
    COLD = "cold"
    FREEZING_RAIN = "freezing_rain"
    HEAT = "heat"
    COOL = "cool"  # only for open water (`open_water.shut_hours`)


CONDITION_WORDS = {
    Condition.RAIN: "Rain",
    Condition.WIND: "Strong wind",
    Condition.STORM: "Thunderstorms",
    Condition.SNOW: "Heavy snow",
    Condition.COLD: "Extreme cold",
    Condition.FREEZING_RAIN: "Freezing rain",
    Condition.HEAT: "Heat",
    Condition.COOL: "Cold air",
}


def condition_penalty(settings: Settings, condition: Condition) -> int:
    t = settings.weather
    return {
        Condition.RAIN: t.rain_penalty,
        Condition.WIND: t.storm_penalty,
        Condition.STORM: t.storm_penalty,
        Condition.SNOW: t.snow_penalty,
        Condition.COLD: t.snow_penalty,
        Condition.FREEZING_RAIN: t.freezing_rain_penalty,
        Condition.HEAT: t.heat_penalty,
    }[condition]


def hour_condition(settings: Settings, h: Hour) -> Condition | None:
    """The worst threshold this hour crosses, or None."""
    t = settings.weather
    if h.code in FREEZING_CODES:
        return Condition.FREEZING_RAIN
    found: list[Condition] = []
    if h.snowfall >= t.snow_cm_per_hour:
        found.append(Condition.SNOW)
    if h.apparent is not None and h.apparent <= t.wind_chill_c:
        found.append(Condition.COLD)
    if hot(settings, h):
        found.append(Condition.HEAT)
    if h.code in STORM_CODES:
        found.append(Condition.STORM)
    if h.wind >= t.wind_kmh:
        found.append(Condition.WIND)
    if h.rain_probability >= t.rain_probability or h.precipitation >= t.rain_mm_per_hour:
        found.append(Condition.RAIN)
    if not found:
        return None
    return max(found, key=lambda c: condition_penalty(settings, c))


def feels(h: Hour) -> float | None:
    """How hot or cold the hour feels: the "feels like" temperature, or the air's without one."""
    return h.apparent if h.apparent is not None else h.temperature


def hot(settings: Settings, h: Hour) -> bool:
    """Whether the hour feels at least as hot as the heat limit in Settings."""
    f = feels(h)
    return f is not None and f >= settings.weather.heat_feels_c


@dataclass(frozen=True)
class HourWeather:
    """One bad forecast hour of the week: its penalty (already halved for far days) and what caused it."""

    penalty: int
    condition: Condition


@dataclass(frozen=True)
class SpanWeather:
    """The forecast for some hours of a day: the worst penalty and what caused it, and when it is bad."""

    penalty: int
    condition: Condition | None
    first: time | None = None  # start of the first bad hour, inside the span
    last: time | None = None  # end of the last bad hour, inside the span

    @property
    def reason(self) -> str | None:
        """For example "Freezing rain forecast 6:00–9:00."."""
        if self.condition is None or self.first is None or self.last is None:
            return None
        return f"{CONDITION_WORDS[self.condition]} forecast {format_span(self.first, self.last)}."


def format_span(first: time, last: time) -> str:
    """ "6:00–9:00", or "at 8:15" when the span is a single moment."""
    if first == last:
        return f"at {format_clock(first)}"
    return f"{format_clock(first)}–{format_clock(last)}"


def _hours_in(forecast: Forecast, settings: Settings, day: date, start: time, end: time) -> list[tuple[datetime, Hour]]:
    """Forecast hours that overlap ``start``–``end`` on ``day`` in the athlete's time zone, with their local start."""
    tz = settings.zone()
    first = datetime.combine(day, start, tzinfo=tz)
    last = datetime.combine(day, end, tzinfo=tz)
    out = []
    for h in forecast.hours:
        local = h.at.astimezone(tz)
        if local < last and local + timedelta(hours=1) > first:
            out.append((local, h))
    return out


def hour_weather(settings: Settings, forecast: Forecast | None, week_start: date, today: date) -> dict:
    """``{(day, hour): HourWeather}`` for the hours of the week with a bad forecast. Past days are left out."""
    result: dict[tuple[int, int], HourWeather] = {}
    if forecast is None:
        return result
    tz = settings.zone()
    for h in forecast.hours:
        local = h.at.astimezone(tz)
        day = (local.date() - week_start).days
        ahead = (local.date() - today).days
        if not 0 <= day <= 6 or ahead < 0:
            continue
        condition = hour_condition(settings, h)
        if condition is None:
            continue
        penalty = condition_penalty(settings, condition)
        if ahead > SURE_DAYS:
            penalty = math.ceil(penalty / 2)
        if penalty > 0:
            key = (day, local.hour)
            if key not in result or result[key].penalty < penalty:
                result[key] = HourWeather(penalty, condition)
    return result


def span_weather(weather: dict, day: int, start: int, end: int) -> SpanWeather | None:
    """The forecast for ``start``–``end`` (minutes after midnight) on a day of the week, from ``hour_weather``;
    None when none of those hours is bad."""
    bad = [
        (h, w)
        for h in range(start // 60, (max(end, start + 1) - 1) // 60 + 1)
        if (w := weather.get((day, h))) is not None and w.penalty > 0
    ]
    if not bad:
        return None
    worst = max(bad, key=lambda b: b[1].penalty)[1]
    first = max(bad[0][0] * 60, start)
    last = min((bad[-1][0] + 1) * 60, end)
    return SpanWeather(worst.penalty, worst.condition, _at(first), _at(last))


def _at(minutes: int) -> time:
    minutes = max(0, min(minutes, 24 * 60 - 1))
    return time(minutes // 60, minutes % 60)


def penalties(weather: dict) -> dict[tuple[int, int], int]:
    return {k: w.penalty for k, w in weather.items()}


def reasons(weather: dict) -> Callable[[int, int, int], str | None]:
    """What the forecast is for some hours of a day: "Freezing rain forecast 6:00–9:00."."""

    def reason(day: int, start: int, end: int) -> str | None:
        found = span_weather(weather, day, start, end)
        return found.reason if found else None

    return reason


# What the week page shows


def _temperature(settings: Settings, celsius: float) -> int:
    value = celsius * 9 / 5 + 32 if settings.temperature_unit is TemperatureUnit.FAHRENHEIT else celsius
    return round(value)


def _signed(n: int) -> str:
    return f"−{-n}" if n < 0 else str(n)


def _wind(settings: Settings, kmh: float) -> str:
    if settings.distance_unit is DistanceUnit.MILES:
        return f"{round(kmh / 1.609344)} mph"
    return f"{round(kmh)} km/h"


def _icon(code: int, condition: Condition | None) -> str:
    if condition is Condition.HEAT:
        return "sun"
    if condition is Condition.WIND:
        return "wind"
    if condition is Condition.COOL:
        return "cloud"
    if condition is Condition.STORM or code in STORM_CODES:
        return "storm"
    if condition is Condition.FREEZING_RAIN or code in FREEZING_CODES:
        return "rain"
    if condition is Condition.SNOW or code in SNOW_CODES:
        return "snow"
    if condition is Condition.RAIN or code in RAIN_CODES:
        return "rain"
    if code <= 1:
        return "sun"
    return "cloud"


@dataclass(frozen=True)
class DayForecast:
    icon: str  # sun, cloud, rain, snow, wind or storm (the ``i-`` icons in tokens.css)
    bad: bool
    text: str  # "−2°", "0° freezing rain", "45 km/h"
    # The phone week's day head: the temperature with its unit ("−2 °C"), or what crosses a limit ("Freezing rain").
    phone: str = ""


def day_forecast(
    settings: Settings, forecast: Forecast | None, d: date, windows: list[Window] | None = None
) -> DayForecast | None:
    """The week grid's forecast for a day: its training hours (first window to last) at a glance."""
    if forecast is None:
        return None
    windows = settings.windows(d.weekday()) if windows is None else windows
    start, end = (windows[0].start, windows[-1].end) if windows else (time(6), time(21))
    hours = [h for _, h in _hours_in(forecast, settings, d, start, end)]
    if not hours:
        return None
    temps = [h.temperature for h in hours if h.temperature is not None]
    temp = f"{_signed(_temperature(settings, max(temps)))}°" if temps else ""
    conditions = [c for h in hours if (c := hour_condition(settings, h)) is not None]
    worst = max(conditions, key=lambda c: condition_penalty(settings, c)) if conditions else None
    code = max(h.code for h in hours)
    icon = _icon(code, worst)
    if worst is Condition.WIND:
        text = _wind(settings, max(h.wind for h in hours))
    elif worst is not None:
        text = f"{temp} {CONDITION_WORDS[worst].lower()}".strip()
    else:
        text = temp
    unit = "°F" if settings.temperature_unit is TemperatureUnit.FAHRENHEIT else "°C"
    phone = CONDITION_WORDS[worst] if worst is not None else f"{temp[:-1]} {unit}" if temp else ""
    return DayForecast(icon=icon, bad=worst is not None, text=text, phone=phone)


def reason_icon(reason: str | None) -> str:
    """The icon for a weather change, from its reason ("Freezing rain forecast …")."""
    for condition, words in CONDITION_WORDS.items():
        if reason and reason.startswith(words):
            return _icon(0, condition)
    return "cloud"


# Moves the weather made


def describe_move(
    week_start: date,
    name: str,
    before: tuple,
    after: tuple,
    indoor: bool,
    *,
    run_outdoors: bool = False,
) -> str:
    """What a weather move did, from where the session was (day, window[, start]) to where it is now: "Friday: Hill
    repeats moved indoors", "Sunday: Long run moved to 7:00" (the same window, still outdoors), or "Friday: Hill
    repeats moved to Saturday morning". It says indoors only when the session is indoors now, and for a brick whose
    run off the bike is outdoors (`Placement.run_outdoors`) that the run still is."""
    day_name = (week_start + timedelta(days=before[0])).strftime("%A")
    brick = indoor and run_outdoors
    if tuple(before[:2]) == tuple(after[:2]):
        moved = len(after) > 2 and len(before) > 2 and after[2] != before[2]
        if indoor and not brick:
            return f"{day_name}: {name} moved indoors" + (f" at {format_clock(after[2])}" if moved else "")
        where = f"to {format_clock(after[2])}" if moved else ""
    else:
        to_day = (week_start + timedelta(days=after[0])).strftime("%A")
        where = f"to {to_day} {after[1].lower()}".strip()
    if brick:
        if where:
            return f"{day_name}: {name} moved {where}: ride indoors, run off the bike still outdoors"
        return f"{day_name}: {name}: ride moved indoors, run off the bike still outdoors"
    if not where:
        return f"{day_name}: {name} moved"
    return f"{day_name}: {name} moved {where}{', indoors' if indoor else ''}"


def describe_commute_off(
    week_start: date, sport: str, day: int, after: tuple[int, str], legs: bool, place: str, start
) -> str:
    """ "Thursday: commute run moved to the treadmill at 7:10", or "… moved to Wednesday's commute"."""
    day_name = (week_start + timedelta(days=day)).strftime("%A")
    what = f"commute {'ride' if sport == 'bike' else sport}"
    if legs and after[0] != day:
        to_day = (week_start + timedelta(days=after[0])).strftime("%A")
        return f"{day_name}: {what} moved to {to_day}'s commute"
    if legs:
        return f"{day_name}: {what} moved to other legs"
    at = f"{start.hour}:{start.minute:02d}"
    if after[0] == day:
        return f"{day_name}: {what} moved to {place} at {at}"
    to_day = (week_start + timedelta(days=after[0])).strftime("%A")
    return f"{day_name}: {what} moved to {place}, {to_day} {at}"


# Jobs


def forecast_job(store, fetch: Fetch, now: Callable[[], datetime] | None = None) -> Job:
    def run() -> None:
        from .session_weather import keep_after

        moment = now() if now else datetime.now(UTC)
        refresh(store, fetch, moment)
        keep_after(store, moment)  # activities synced before their hours' forecast was here

    return Job(FORECAST_JOB, run, every=FORECAST_EVERY)


def outdoor_crossed(settings: Settings, schedule, weather: dict, first_day: int, last_day: int) -> bool:
    """Whether the forecast for a planned outdoor session in the days crossed a threshold since the last solve."""
    for p in schedule.placements:
        if not first_day <= p.day <= last_day:
            continue
        # Commute legs are outdoors; the rest in a window only when it is, and an indoor brick's run off the bike
        # when that is (`Placement.outdoor_spans`).
        spans = p.outdoor_spans
        bad = False
        for start, end in spans:
            now = span_weather(weather, p.day, start, end)
            bad |= now is not None and now.penalty > 0
        if spans and bad != (p.weather_penalty > 0):
            return True
    return False


def evening_replan(store, today: date, now: datetime | None = None) -> list[date]:
    """Re-plan the next days of each week where an outdoor session's forecast crossed a threshold.

    Returns the Mondays of the weeks re-solved.
    """
    from .open_water import shut_hours
    from .plan import is_past, week_for
    from .service import extend_break, water_shut, weather_replan

    # A break ill or injured still on takes the week after this one off too, whether or not a page is opened.
    extend_break(store, today, now)
    settings = store.settings()
    forecast = current_forecast(store, settings, now)
    if forecast is None:
        return []
    last = today + timedelta(days=REPLAN_DAYS)
    mondays = sorted({today - timedelta(days=today.weekday()), last - timedelta(days=last.weekday())})
    solved = []
    for monday in mondays:
        week = week_for(settings, monday)
        schedule = store.schedule(monday)
        if week is None or schedule is None or is_past(week, today):
            continue
        weather = hour_weather(settings, forecast, monday, today)
        first_day = max(0, (today - monday).days)
        last_day = min(6, (last - monday).days)
        # Only what the forecast forces moves; nothing goes in the part of today that is over, onto a red readiness
        # day, or (a hard session) onto the day after one (`service.weather_replan`).
        shut = shut_hours(settings, forecast, monday, today)
        crossed = outdoor_crossed(settings, schedule, weather, first_day, last_day) or any(
            water_shut(p, shut) for p in schedule.placements if first_day <= p.day <= last_day
        )
        if crossed and weather_replan(store, week, today, first_day, last_day, now):
            solved.append(monday)
    if solved:
        log.info("Evening re-plan: re-solved %d week(s) for the forecast", len(solved))
    return solved


def replan_job(store, today: Callable[[], date], now: Callable[[], datetime] | None = None) -> Job:
    def run() -> None:
        from .notifications import watching

        moment = now() if now else datetime.now(UTC)
        with watching(store, today(), moment, "weather"):
            evening_replan(store, today(), moment)

    return Job(REPLAN_JOB, run, at=REPLAN_AT)


# What Today and the session details show


@dataclass(frozen=True)
class SessionForecast:
    """The forecast for one session's own hours, as Today's line and the session page's Forecast card show it."""

    icon: str
    line: str  # "Freezing rain forecast 8:00–9:00 · 0 °C, feels −4 · wind 10 km/h"
    rows: tuple[tuple[str, str], ...]  # ("Temperature", "−2 °C, feels like −7 °C"), …
    hours: str  # "6:00–9:00"
    days_out: int
    condition: str | None  # "Freezing rain" when an hour crosses a limit
    brief: str = ""  # the phone week's line: "−6 °C · light snow 30%"
    # What crosses a limit in the session's hours and when, as the week's day header says it:
    # "Freezing rain forecast 8:00–9:00, 0 °C".
    warning: str | None = None
    temperature: str = ""  # the coldest hour: "0 °C"; the hottest on a hot day: "41 °C"
    precipitation: str = ""  # "light snow 30%"; empty with no chance of rain or snow
    icy: bool = False  # freezing rain, snow, or rain at or below freezing: the footing may be icy
    # The evening the re-plan first looks at the day, while a bad forecast is further out than it reaches.
    replan_on: date | None = None
    # An hour of the session feels as hot as the heat limit: more to drink, and sodium from an hour
    # (`nutrition.session_fuelling`).
    hot: bool = False

    @property
    def replan_note(self) -> str | None:
        """ "Re-planned Tuesday evening if it holds." while the evening re-plan hasn't reached the day yet."""
        return f"Re-planned {self.replan_on.strftime('%A')} evening if it holds." if self.replan_on else None

    def at(self, start: time) -> str:
        """One commute leg's forecast: "−6 °C at 8:30, light snow 30%", "−5 °C at 8:30, dry", or
        "0 °C at 8:10, freezing rain forecast 8:00–9:00"."""
        out = f"{self.temperature} at {format_clock(start)}" if self.temperature else f"At {format_clock(start)}"
        if self.warning:
            what = self.warning.split(", ")[0]
            return f"{out}, {what[:1].lower()}{what[1:]}"
        return f"{out}, {self.precipitation or 'dry'}"


def _icy(h: Hour) -> bool:
    """Freezing rain, snow, or rain at or below freezing."""
    cold = h.temperature is not None and h.temperature <= 0
    return h.code in FREEZING_CODES or h.code in SNOW_CODES or h.snowfall > 0 or (cold and h.precipitation > 0)


def session_forecast(settings: Settings, forecast: Forecast | None, d: date, window: TimeRange, today: date):
    """The forecast for the hours ``window`` on ``d`` (a session's start to end), or None without a forecast."""
    if forecast is None:
        return None
    timed = _hours_in(forecast, settings, d, window.start, window.end)
    hours = [h for _, h in timed]
    if not hours:
        return None
    unit = "°F" if settings.temperature_unit is TemperatureUnit.FAHRENHEIT else "°C"
    temps = [h.temperature for h in hours if h.temperature is not None]
    felt = [h.apparent for h in hours if h.apparent is not None]
    conditions = [c for h in hours if (c := hour_condition(settings, h)) is not None]
    worst = max(conditions, key=lambda c: condition_penalty(settings, c)) if conditions else None
    wind = _wind(settings, max(h.wind for h in hours))
    chance = round(max(h.rain_probability for h in hours))
    snowing = any(h.snowfall > 0 or h.code in SNOW_CODES for h in hours)
    line: list[str] = []
    rows: list[tuple[str, str]] = []
    coldest = precipitation = ""
    heat = any(hot(settings, h) for h in hours)
    # The coldest hour, or on a hot day the hottest: what the athlete dresses and drinks for.
    pick = max if heat else min
    if temps:
        t = _signed(_temperature(settings, pick(temps)))
        f = _signed(_temperature(settings, pick(felt))) if felt else None
        coldest = f"{t} {unit}"
        line.append(coldest + (f", feels {f}" if f is not None and f != t else ""))
        rows.append(("Temperature", coldest + (f", feels like {f} {unit}" if f is not None and f != t else "")))
    if chance:
        what = "snow" if snowing else "rain"
        light = snowing and max(h.snowfall for h in hours) < LIGHT_SNOW_CM_PER_HOUR
        precipitation = f"{'light snow' if light else what} {chance}%"
        line.append(precipitation)
        total = sum(h.snowfall if snowing else h.precipitation for h in hours)
        unit = "cm" if snowing else "mm"
        amount = "" if total <= 0 else f", under 1 {unit}" if total < 1 else f", {round(total)} {unit}"
        rows.append((what.capitalize(), f"{chance}%{amount}"))
    brief = list(line)
    if brief:
        brief[0] = brief[0].split(",")[0]
    line.append(f"wind {wind}")
    rows.append(("Wind", wind))
    warning = None
    if worst is not None:
        # The forecast hours that cross a limit, whole hours as the week's day header shows them.
        bad = [at for at, h in timed if hour_condition(settings, h) is not None]
        span = format_span(bad[0].time(), (bad[-1] + timedelta(hours=1)).time())
        warning = f"{CONDITION_WORDS[worst]} forecast {span}" + (f", {coldest}" if coldest else "")
        line.insert(0, f"{CONDITION_WORDS[worst]} forecast {span}")
    days_out = (d - today).days
    return SessionForecast(
        icon=_icon(max(h.code for h in hours), worst),
        line=" · ".join(line),
        rows=tuple(rows),
        hours=str(window),
        days_out=days_out,
        condition=CONDITION_WORDS[worst] if worst else None,
        brief=" · ".join(brief),
        warning=warning,
        temperature=coldest,
        precipitation=precipitation,
        icy=any(_icy(h) for h in hours),
        replan_on=d - timedelta(days=REPLAN_DAYS) if worst is not None and days_out > REPLAN_DAYS else None,
        hot=heat,
    )
