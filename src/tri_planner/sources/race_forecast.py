"""The forecast for race day where the race is, for the race estimate only.

From `DAYS` before a race whose place is in Settings → Race, the forecast job also asks Open-Meteo for that one day
there: only the place's coordinates and the date go out. What is kept is the average over the race's hours (from the
start time on the race-day plan, `race_plan.py`), and it stands in for the typical weather the athlete entered. It
moves no session and no race-pace target. Never log the place or the coordinates.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..core.settings import RaceCourse, Settings
from ..planning.conditions import MAX_AGE
from ..planning.races import has_race, race_type
from ..storage import race_plan_saved
from ..storage.jobs import Job
from .weather import FORECAST_URL, ForecastError

STATE_KEY = "race_forecast"
# Further ahead a forecast says little more than what is typical (docs/training-science.md, "Course and weather").
DAYS = 7
# Most triathlons start around now, in the race's own time zone: used until the race-day plan has a start time.
START_HOUR = 7
HOURLY = ("temperature_2m", "relative_humidity_2m", "wind_speed_10m")
FEELS = "apparent_temperature"

Fetch = Callable[[float, float, date], dict]


@dataclass(frozen=True)
class RaceForecast:
    """Race day's forecast, averaged over the race's hours."""

    day: str
    latitude: float
    longitude: float
    fetched_at: str
    temperature_c: float
    humidity_percent: float
    wind_kmh: float
    last_hour: int  # the end of the hours averaged, from first_hour
    first_hour: int = START_HOUR
    # The hottest "feels like" of those hours; None in a forecast kept from before it was asked for.
    feels_c: float | None = None

    @property
    def hours(self) -> str:
        return f"{self.first_hour}:00–{self.last_hour}:00"

    def hot(self, settings: Settings) -> bool:
        """Whether an hour of it feels as hot as the heat limit in Settings (`conditions.hot`)."""
        felt = self.temperature_c if self.feels_c is None else self.feels_c
        return felt >= settings.weather.heat_feels_c

    def on(self, settings: Settings) -> Settings:
        """The settings with this weather in place of the typical one, for the estimate."""
        course = settings.course or RaceCourse()
        weather = {k: getattr(self, k) for k in ("temperature_c", "humidity_percent", "wind_kmh")}
        return settings.model_copy(update={"course": course.model_copy(update=weather)})


def open_meteo_fetch(latitude: float, longitude: float, day: date, timeout: float = 20.0) -> dict:
    """The hourly forecast of one day at a place, in the place's own time. Sends only the coordinates and the day."""
    query = urlencode(
        {
            "latitude": f"{latitude:.4f}",
            "longitude": f"{longitude:.4f}",
            "hourly": ",".join((*HOURLY, FEELS)),
            "start_date": day.isoformat(),
            "end_date": day.isoformat(),
            "timezone": "auto",
        }
    )
    request = Request(f"{FORECAST_URL}?{query}", headers={"User-Agent": "tri-planner"})
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 (fixed https URL)
            return json.load(response)
    except (URLError, TimeoutError, ValueError) as e:
        # The exception text can hold the URL, and so the coordinates: don't pass it on.
        raise ForecastError(f"The forecast service did not answer ({type(e).__name__}).") from None


def _wanted(settings: Settings, today: date) -> bool:
    """Whether there is a race, with a place, close enough to forecast. A plan that only ends on its last day has
    none (`races.has_race`)."""
    near = 0 <= (settings.race_date - today).days <= DAYS
    return has_race(settings) and bool(settings.course and settings.course.place) and near


def refresh(store, fetch: Fetch, today: date, now: datetime | None = None) -> RaceForecast | None:
    """Fetch and keep race day's forecast, when it is wanted."""
    settings = store.settings()
    if not _wanted(settings, today):
        return None
    place = settings.course.place
    data = fetch(place.latitude, place.longitude, settings.race_date)
    minutes = race_type(settings).race_minutes(settings.goal_seconds)
    start = race_plan_saved.load(store, settings.race_date).start
    first = start.hour if start else START_HOUR
    last = min(first + max(1, round(minutes / 60)), 24)
    try:
        # 24 hourly values, from the place's midnight.
        temperature, humidity, wind = (
            [float(v) for v in data["hourly"][name][first:last] if v is not None] for name in HOURLY
        )
        felt = [float(v) for v in data["hourly"].get(FEELS, [])[first:last] if v is not None]
        found = RaceForecast(
            day=settings.race_date.isoformat(),
            latitude=place.latitude,
            longitude=place.longitude,
            fetched_at=(now or datetime.now(UTC)).isoformat(),
            temperature_c=round(sum(temperature) / len(temperature), 1),
            humidity_percent=round(sum(humidity) / len(humidity)),
            wind_kmh=round(sum(wind) / len(wind), 1),
            last_hour=last,
            first_hour=first,
            feels_c=round(max(felt), 1) if felt else None,
        )
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as e:
        raise ForecastError("The forecast service sent no forecast for race day.") from e
    store.set_state(STATE_KEY, json.dumps(asdict(found)))
    return found


def current(store, settings: Settings, today: date, now: datetime) -> RaceForecast | None:
    """The saved forecast, if it is for this race's day and place, recent, and the race close enough."""
    text = store.state(STATE_KEY)
    if text is None or not _wanted(settings, today):
        return None
    try:
        found = RaceForecast(**json.loads(text))
        age = now - datetime.fromisoformat(found.fetched_at)
    except (ValueError, TypeError):
        return None
    place = settings.course.place
    same = (found.day, found.latitude, found.longitude) == (
        settings.race_date.isoformat(),
        place.latitude,
        place.longitude,
    )
    return found if same and age <= MAX_AGE else None


def with_race_day(job: Job, store, fetch: Fetch, today: Callable[[], date]) -> Job:
    """The forecast job, fetching race day's forecast too once the race is close."""

    def run() -> None:
        job.run()
        refresh(store, fetch, today())

    return replace(job, run=run)
