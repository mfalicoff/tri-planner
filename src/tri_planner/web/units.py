"""Settings values in the athlete's units: weather thresholds, race legs and weights, shown and stored."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..core.settings import (
    DistanceUnit,
    FieldError,
    Settings,
    TemperatureUnit,
)
from .form_fields import read_number

WEATHER_LABELS = {
    "rain_probability": "Rain likely from (%)",
    "rain_mm_per_hour": "Or rain over (mm per hour)",
    "wind_kmh": "Wind over (km/h)",
    "snow_cm_per_hour": "Snowfall over (cm per hour)",
    "wind_chill_c": "Wind chill below (°C)",
    "heat_feels_c": "Heat: feels like over (°C)",
    "rain_penalty": "Penalty: rain",
    "storm_penalty": "Penalty: thunderstorm or strong wind",
    "snow_penalty": "Penalty: heavy snow or extreme cold",
    "freezing_rain_penalty": "Penalty: freezing rain",
    "heat_penalty": "Penalty: heat",
}

# Weather thresholds are stored in metric. In miles they show in mph and inches, in °F as °F.
IMPERIAL_WEATHER_LABELS = {
    "rain_mm_per_hour": "Or rain over (inches per hour)",
    "wind_kmh": "Wind over (mph)",
    "snow_cm_per_hour": "Snowfall over (inches per hour)",
}
FAHRENHEIT_WEATHER_LABELS = {"wind_chill_c": "Wind chill below (°F)", "heat_feels_c": "Heat: feels like over (°F)"}
KM_PER_MILE = 1.609344
M_PER_FOOT = 0.3048
MM_PER_INCH = 25.4


def weather_labels(settings: Settings) -> dict[str, str]:
    labels = dict(WEATHER_LABELS)
    if settings.distance_unit is DistanceUnit.MILES:
        labels.update(IMPERIAL_WEATHER_LABELS)
    if settings.temperature_unit is TemperatureUnit.FAHRENHEIT:
        labels.update(FAHRENHEIT_WEATHER_LABELS)
    return labels


def _weather_converters(settings: Settings, key: str) -> tuple[Callable[[float], float], Callable[[float], float]]:
    """(metric to display, display to metric) for one threshold in the athlete's units."""
    miles = settings.distance_unit is DistanceUnit.MILES
    if key == "wind_kmh" and miles:
        return (lambda v: v / KM_PER_MILE), (lambda v: v * KM_PER_MILE)
    if key == "rain_mm_per_hour" and miles:
        return (lambda v: v / MM_PER_INCH), (lambda v: v * MM_PER_INCH)
    if key == "snow_cm_per_hour" and miles:
        return (lambda v: v * 10 / MM_PER_INCH), (lambda v: v * MM_PER_INCH / 10)
    if key in ("wind_chill_c", "heat_feels_c") and settings.temperature_unit is TemperatureUnit.FAHRENHEIT:
        return (lambda v: v * 9 / 5 + 32), (lambda v: (v - 32) * 5 / 9)
    return (lambda v: v), (lambda v: v)


def weather_display(settings: Settings, key: str) -> str:
    """A threshold as the Settings form shows it, in the athlete's units."""
    value = getattr(settings.weather, key)
    to_display, _ = _weather_converters(settings, key)
    shown = to_display(value)
    if shown == value:
        return str(value)
    return f"{round(shown, 2):g}"


def kg_of(current: Settings, shown: float | None, kept: float | None) -> float | None:
    """A weight typed in the athlete's unit, in kg: ``kept`` (the stored one) when it was left as the page showed it,
    so pounds don't drift on every save."""
    if shown is None:
        return None
    if kept is not None and shown == current.weight_shown(kept):
        return kept
    return current.weight_stored(shown)


@dataclass(frozen=True)
class Measure:
    """A field of the race's course (Settings → Race) in the athlete's unit: `shown` = metric × `scale` + `offset`."""

    unit: str
    low: float  # the limits, in metric
    high: float
    scale: float = 1.0
    offset: float = 0.0

    def show(self, metric: float | None) -> str:
        return "" if metric is None else f"{round(metric * self.scale + self.offset):d}"

    def read(self, form, name: str, kept: float | None) -> float | None:
        """The field as typed, in metric; None when empty, and ``kept`` when it was left as the page showed it."""
        if not str(form.get(name) or "").strip():
            return None
        shown = read_number(form, name)
        if kept is not None and f"{shown:g}" == self.show(kept):
            return kept
        metric = (shown - self.offset) / self.scale
        if not self.low <= metric <= self.high:  # (not a number fails too)
            raise FieldError(f"Give a figure from {self.show(self.low)} to {self.show(self.high)} {self.unit}.", name)
        return metric


def course_measures(settings: Settings) -> dict[str, Measure]:
    miles, fahrenheit = settings.miles, settings.temperature_unit is TemperatureUnit.FAHRENHEIT
    climb = ("ft", 1 / M_PER_FOOT) if miles else ("m", 1.0)
    return {
        "bike_climb": Measure(climb[0], 0, 10000, climb[1]),
        "run_climb": Measure(climb[0], 0, 5000, climb[1]),
        "temperature": Measure("°F", -20, 50, 9 / 5, 32) if fahrenheit else Measure("°C", -20, 50),
        "humidity": Measure("%", 0, 100),
        "wind": Measure("mph", 0, 100, 1 / KM_PER_MILE) if miles else Measure("km/h", 0, 100),
    }


def open_water_measures(settings: Settings) -> dict[str, Measure]:
    """The open-water limits (`settings.OpenWater`) in the athlete's units."""
    fahrenheit = settings.temperature_unit is TemperatureUnit.FAHRENHEIT
    return {
        "wind_kmh": Measure("mph", 5, 60, 1 / KM_PER_MILE) if settings.miles else Measure("km/h", 5, 60),
        "feels_c": Measure("°F", -10, 30, 9 / 5, 32) if fahrenheit else Measure("°C", -10, 30),
    }


def leg_shown(settings: Settings, leg: str) -> float:
    """A custom leg's distance in the athlete's unit, as the race form shows it (3 decimals in miles)."""
    km = settings.custom_legs_km[leg]
    return round(km / KM_PER_MILE, 3) if settings.miles else km


def leg_stored(settings: Settings, leg: str, shown: float) -> float:
    """A custom leg typed in the athlete's unit, in km; the stored distance when it was left as shown."""
    if not settings.miles:
        return shown
    return settings.custom_legs_km[leg] if shown == leg_shown(settings, leg) else round(shown * KM_PER_MILE, 3)
