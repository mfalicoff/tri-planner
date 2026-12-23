"""Weather: the hourly forecast from Open-Meteo (no key), fetched and kept.

Every 3 hours the ``forecast`` job fetches the hourly forecast for the athlete's location and keeps it, and with it the
hours just past at that place for a week (`remember`), for the activities done in them (`session_weather.py`). Only the
coordinates go to Open-Meteo: times come back in UTC and are read in the athlete's time zone here. Never log the
location or the coordinates.

What the forecast means for the plan is in `conditions.py`; the re-plan for it at 6 pm in `forecast_replan.py`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..core.settings import Settings
from ..planning.conditions import MAX_AGE, Forecast, Hour
from ..storage.jobs import Job
from ..storage.store import Store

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
FORECAST_EVERY = timedelta(hours=3)
RECENT_KEY = "recent_weather"
# How long past hours wait for their activity: a watch synced a few days late still gets its weather.
RECENT_DAYS = 7


class ForecastError(Exception):
    """The forecast service did not answer, or answered with something unreadable."""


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
    loc = store.settings().location
    if loc is None:
        return None
    data = fetch(loc.latitude, loc.longitude)
    forecast = parse_open_meteo(data, now or datetime.now(UTC), loc.latitude, loc.longitude)
    store.set_state(STATE_KEY, forecast.to_json())
    remember(store, forecast)
    return forecast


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


# Jobs


def forecast_job(
    store, fetch: Fetch, now: Callable[[], datetime] | None = None, *, then: Callable[[Store, datetime], None]
) -> Job:
    """``then`` is what a new forecast is for besides the plan (`session_weather.keep_after`)."""

    def run() -> None:
        moment = now() if now else datetime.now(UTC)
        refresh(store, fetch, moment)
        then(store, moment)  # activities synced before their hours' forecast was here

    return Job(FORECAST_JOB, run, every=FORECAST_EVERY)
