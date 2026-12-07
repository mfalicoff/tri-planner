"""Synthetic hourly forecasts shaped like Open-Meteo's answer (``timeformat=unixtime``). No network."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

CALM = {
    "temperature_2m": 12.0,
    "apparent_temperature": 11.0,
    "precipitation_probability": 0,
    "precipitation": 0.0,
    "snowfall": 0.0,
    "wind_speed_10m": 10.0,
    "weather_code": 1,
}
FREEZING_RAIN = {"temperature_2m": 0.0, "apparent_temperature": -4.0, "weather_code": 66, "precipitation": 1.5}
RAIN = {"precipitation_probability": 80, "precipitation": 2.0, "weather_code": 63}
STORM = {"weather_code": 95, "precipitation_probability": 40}
WIND = {"wind_speed_10m": 55.0, "weather_code": 3}
HEAVY_SNOW = {"temperature_2m": -3.0, "apparent_temperature": -8.0, "snowfall": 3.0, "weather_code": 75}
EXTREME_COLD = {"temperature_2m": -24.0, "apparent_temperature": -33.0, "weather_code": 0}


def forecast_json(start: date, days: int = 16, tz: str = "UTC", bad: dict | None = None) -> dict:
    """``days`` of calm hours from local midnight on ``start``. ``bad`` maps (date, hour) or a date to overrides."""
    zone = ZoneInfo(tz)
    bad = bad or {}
    hourly: dict[str, list] = {"time": [], **{k: [] for k in CALM}}
    first = datetime.combine(start, time(0), tzinfo=zone)
    for i in range(days * 24):
        local = (first + timedelta(hours=i)).astimezone(zone)
        values = {**CALM, **bad.get(local.date(), {}), **bad.get((local.date(), local.hour), {})}
        hourly["time"].append(int(local.timestamp()))
        for k in CALM:
            hourly[k].append(values[k])
    return {"latitude": 10.0, "longitude": 20.0, "hourly": hourly}
