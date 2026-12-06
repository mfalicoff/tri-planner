"""User settings. Everything the planner and the solver use lives here and is edited in the app."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class SlotName(StrEnum):
    AM = "am"
    MID = "mid"
    PM = "pm"


SLOT_LABELS = {SlotName.AM: "Morning", SlotName.MID: "Midday", SlotName.PM: "Evening"}


class SlotSettings(BaseModel):
    """One time slot on one weekday: how long it is and what is open."""

    minutes: int = Field(ge=0, le=600)
    pool: bool = False
    gym: bool = False
    track: bool = False


class HockeyKind(StrEnum):
    GAME = "game"
    PRACTICE = "practice"


class HockeyEvent(BaseModel):
    weekday: int = Field(ge=0, le=6)
    slot: SlotName
    kind: HockeyKind
    minutes: int = Field(default=75, ge=15, le=240)


class StrengthStyle(StrEnum):
    FULL_BODY = "full_body"
    ONE_UPPER = "one_upper"


class Penalties(BaseModel):
    """Soft-rule weights. A dropped session costs its own priority instead."""

    key_after_game: int = 4
    hard_back_to_back: int = 5
    hard_with_long: int = 4
    strength_on_easy_day: int = 3
    long_on_weekday: int = 6
    third_session: int = 2
    shortened: int = 3
    indoor: int = 1
    long_run_indoor: int = 2
    moved: int = 1


class WeatherThresholds(BaseModel):
    rain_probability: int = 60
    rain_mm_per_hour: float = 1.0
    wind_kmh: float = 40.0
    snow_cm_per_hour: float = 2.0
    wind_chill_c: float = -25.0
    rain_penalty: int = 3
    storm_penalty: int = 5
    snow_penalty: int = 6
    freezing_rain_penalty: int = 8


def _weekday_slots() -> dict[SlotName, SlotSettings]:
    return {
        SlotName.AM: SlotSettings(minutes=75, pool=True, gym=True),
        SlotName.MID: SlotSettings(minutes=60, pool=True, gym=True),
        SlotName.PM: SlotSettings(minutes=120, gym=True, track=True),
    }


def _weekend_slots() -> dict[SlotName, SlotSettings]:
    return {
        SlotName.AM: SlotSettings(minutes=300, pool=True, gym=True),
        SlotName.MID: SlotSettings(minutes=90, gym=True, track=True),
        SlotName.PM: SlotSettings(minutes=120, gym=True),
    }


def default_slots() -> list[dict[SlotName, SlotSettings]]:
    return [_weekday_slots() for _ in range(5)] + [_weekend_slots() for _ in range(2)]


def default_hockey() -> list[HockeyEvent]:
    return [
        HockeyEvent(weekday=1, slot=SlotName.PM, kind=HockeyKind.PRACTICE),
        HockeyEvent(weekday=3, slot=SlotName.PM, kind=HockeyKind.GAME),
    ]


class Settings(BaseModel):
    race_name: str = "Half Ironman"
    race_date: date = date(2027, 6, 20)
    plan_start: date = date(2026, 12, 7)
    min_hours: float = Field(default=12.0, ge=3, le=30)
    max_hours: float = Field(default=15.0, ge=3, le=30)
    # Share of triathlon time per sport, by phase group.
    split_base: tuple[float, float, float] = (0.24, 0.48, 0.28)
    split_build: tuple[float, float, float] = (0.20, 0.52, 0.28)
    split_peak: tuple[float, float, float] = (0.18, 0.52, 0.30)
    slots: list[dict[SlotName, SlotSettings]] = Field(default_factory=default_slots)
    hockey: list[HockeyEvent] = Field(default_factory=default_hockey)
    strength_style: StrengthStyle = StrengthStyle.FULL_BODY
    # Rides default to the indoor trainer outside these months (1 = January).
    outdoor_ride_months: tuple[int, int] = (5, 10)
    max_sessions_per_day: int = Field(default=3, ge=1, le=4)
    penalties: Penalties = Field(default_factory=Penalties)
    weather: WeatherThresholds = Field(default_factory=WeatherThresholds)
    # The athlete's time zone (IANA name). Background jobs run at times of day in this zone.
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"Unknown time zone: {value}") from e
        return value

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def ride_outdoors(self, month: int) -> bool:
        first, last = self.outdoor_ride_months
        if first <= last:
            return first <= month <= last
        return month >= first or month <= last
