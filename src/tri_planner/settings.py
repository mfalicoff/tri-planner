"""User settings. Everything the planner and the solver use lives here and is edited in the app."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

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


class ActivityIntensity(StrEnum):
    EASY = "easy"
    MODERATE = "moderate"
    HARD = "hard"


class ActivityTime(BaseModel):
    """A usual time for an other activity: a weekday and a slot."""

    weekday: int = Field(ge=0, le=6)
    slot: SlotName


class OtherActivity(BaseModel):
    """A sport or commitment the week is planned around: hockey, climbing, coaching, a family evening.

    Hard ones count as hard days, and a key session the day after one costs a penalty. Ones that
    load the legs follow the leg-strength rule: never the day before a long session.
    """

    id: str = Field(default_factory=lambda: uuid4().hex[:12], min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    intensity: ActivityIntensity = ActivityIntensity.MODERATE
    legs: bool = False
    minutes: int = Field(default=60, ge=15, le=600)
    times: list[ActivityTime] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("An activity needs a name.")
        return value

    @property
    def hard(self) -> bool:
        return self.intensity is ActivityIntensity.HARD


# Settings and week edits from before other activities held hockey games and practices. They are
# read as these two activities.
LEGACY_HOCKEY = {"game": "hockey-game", "practice": "hockey-practice"}


def legacy_hockey_activities(events: list[dict]) -> list[dict]:
    """Old ``hockey`` events (weekday, slot, kind ``game`` or ``practice``, minutes) as activities."""
    activities = []
    for kind, intensity in (("game", ActivityIntensity.HARD), ("practice", ActivityIntensity.MODERATE)):
        mine = [e for e in events if e.get("kind") == kind]
        activities.append(
            {
                "id": LEGACY_HOCKEY[kind],
                "name": f"Hockey {kind}",
                "intensity": intensity,
                "legs": True,
                "minutes": max((int(e.get("minutes", 75)) for e in mine), default=75),
                "times": [{"weekday": e["weekday"], "slot": e["slot"]} for e in mine],
            }
        )
    return activities


class StrengthSplit(StrEnum):
    """How the week's strength sessions divide the body. Sessions that train legs follow the leg rules."""

    FULL_BODY = "full_body"
    UPPER_LOWER = "upper_lower"
    PUSH_PULL_LEGS = "push_pull_legs"


# The sports an athlete can call weaker. A weaker sport gets more of the week (see `races.suggested_split`).
SPORTS = ("swim", "bike", "run")
# The split every athlete had before weaker sports, set for someone weaker at swim and bike.
_OLD_SPLITS = {
    "split_base": (0.24, 0.48, 0.28),
    "split_build": (0.20, 0.52, 0.28),
    "split_peak": (0.18, 0.52, 0.30),
}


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


class DistanceUnit(StrEnum):
    KM = "km"
    MILES = "mi"


class TemperatureUnit(StrEnum):
    CELSIUS = "c"
    FAHRENHEIT = "f"


class WeekStart(StrEnum):
    MONDAY = "monday"
    SUNDAY = "sunday"


class Location(BaseModel):
    """Where the athlete trains: the place name they typed, resolved once to coordinates.

    Only the coordinates are sent to the forecast service. Never log a location.
    """

    name: str = Field(min_length=1, max_length=120)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)

    def coordinates(self) -> str:
        """For example "44.6°N, 79.4°W"."""
        lat = f"{abs(self.latitude):.1f}°{'N' if self.latitude >= 0 else 'S'}"
        lon = f"{abs(self.longitude):.1f}°{'E' if self.longitude >= 0 else 'W'}"
        return f"{lat}, {lon}"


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


def default_activities() -> list[OtherActivity]:
    return [
        OtherActivity(
            id=LEGACY_HOCKEY["game"],
            name="Hockey game",
            intensity=ActivityIntensity.HARD,
            legs=True,
            minutes=75,
            times=[ActivityTime(weekday=3, slot=SlotName.PM)],
        ),
        OtherActivity(
            id=LEGACY_HOCKEY["practice"],
            name="Hockey practice",
            intensity=ActivityIntensity.MODERATE,
            legs=True,
            minutes=75,
            times=[ActivityTime(weekday=1, slot=SlotName.PM)],
        ),
    ]


class FinishedWeek(BaseModel):
    """A week that was over when the plan last changed, kept as it was planned.

    Changing the start or race date re-plans from the current week; finished weeks keep their
    phase, target hours and recovery flag (see `plan.keep_finished_weeks`).
    """

    start: date  # Monday
    phase: str
    hours: float
    recovery: bool = False


class Settings(BaseModel):
    race_name: str = "Half Ironman"
    race_date: date = date(2027, 6, 20)
    # A key of `races.REGISTRY`, or "custom" with `custom_legs_km` (sport value to km).
    race_type: str = "70.3"
    custom_legs_km: dict[str, float] = Field(default_factory=lambda: {"swim": 1.9, "bike": 90.0, "run": 21.1})
    # Optional goal finish time, in seconds.
    goal_seconds: int | None = Field(default=None, ge=60, le=24 * 3600)
    # 6 to 52 weeks before race week; it may be in the past, to join a plan midway.
    plan_start: date = date(2026, 12, 7)
    min_hours: float = Field(default=12.0, ge=3, le=30)
    max_hours: float = Field(default=15.0, ge=3, le=30)
    # Sports the athlete is weaker at (values of `SPORTS`); empty for none.
    weaker_sports: list[str] = Field(default_factory=list)
    # The athlete's own share of triathlon time per sport (swim, bike, run), by phase group.
    # None follows the split suggested for the race distance and the weaker sports.
    split_base: tuple[float, float, float] | None = None
    split_build: tuple[float, float, float] | None = None
    split_peak: tuple[float, float, float] | None = None
    slots: list[dict[SlotName, SlotSettings]] = Field(default_factory=default_slots)
    activities: list[OtherActivity] = Field(default_factory=default_activities)
    # Strength sessions in a full week; the phases lower it (see `plan._strength`).
    strength_sessions: int = Field(default=3, ge=0, le=6)
    strength_split: StrengthSplit = StrengthSplit.FULL_BODY
    # Rides default to indoors outside these months (1 = January).
    outdoor_ride_months: tuple[int, int] = (5, 10)
    # Home equipment. With a trainer, rides can go indoors in any slot; without one they need a gym
    # (spin bike), and winter rides with neither go outdoors under the weather rules. With a
    # treadmill, runs can go indoors in any slot; without one they need a track or a gym.
    home_trainer: bool = True
    home_treadmill: bool = False
    max_sessions_per_day: int = Field(default=3, ge=1, le=4)
    penalties: Penalties = Field(default_factory=Penalties)
    weather: WeatherThresholds = Field(default_factory=WeatherThresholds)
    # The athlete's time zone (IANA name). Background jobs run at times of day in this zone.
    timezone: str = "UTC"
    # Display units. Everything is stored in metric (weather thresholds included) and converted for display.
    distance_unit: DistanceUnit = DistanceUnit.KM
    temperature_unit: TemperatureUnit = TemperatureUnit.CELSIUS
    week_start: WeekStart = WeekStart.MONDAY
    # Resolved from the place name the athlete types; None until they set one.
    location: Location | None = None
    # Used when no data source sends a weight.
    body_weight_kg: float | None = Field(default=None, ge=20, le=300)
    # Weeks that were over when the plan last changed, kept as they were, oldest first.
    finished_weeks: list[FinishedWeek] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_hockey(cls, data):
        # Settings saved before other activities had a list of hockey games and practices.
        if isinstance(data, dict) and "hockey" in data:
            data = dict(data)
            hockey = data.pop("hockey")
            if "activities" not in data:
                data["activities"] = legacy_hockey_activities(hockey if isinstance(hockey, list) else [])
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_split_and_strength(cls, data):
        # Settings saved before weaker sports and the strength split. A saved split stays as the
        # athlete's own; the old fixed one was set for someone weaker at swim and bike. One
        # upper-body session among full-body ones is closest to upper/lower.
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if "weaker_sports" not in data and any(k in data for k in _OLD_SPLITS):
            if all(tuple(data.get(k) or ()) == v for k, v in _OLD_SPLITS.items()):
                data["weaker_sports"] = ["swim", "bike"]
        style = data.pop("strength_style", None)
        if style is not None and "strength_split" not in data:
            data["strength_split"] = StrengthSplit.UPPER_LOWER if style == "one_upper" else StrengthSplit.FULL_BODY
        return data

    @field_validator("weaker_sports")
    @classmethod
    def _known_sports(cls, value: list[str]) -> list[str]:
        for sport in value:
            if sport not in SPORTS:
                raise ValueError(f"Unknown sport: {sport}")
        return [s for s in SPORTS if s in value]

    @field_validator("split_base", "split_build", "split_peak")
    @classmethod
    def _adds_up(cls, value: tuple[float, float, float] | None) -> tuple[float, float, float] | None:
        if value is not None and (min(value) < 0 or abs(sum(value) - 1) > 0.011):
            raise ValueError("Each row of the sport split must add up to 100%.")
        return value

    @field_validator("activities")
    @classmethod
    def _unique_ids(cls, value: list[OtherActivity]) -> list[OtherActivity]:
        if len({a.id for a in value}) != len(value):
            raise ValueError("Two activities share an id.")
        return value

    def activity(self, activity_id: str) -> OtherActivity | None:
        return next((a for a in self.activities if a.id == activity_id), None)

    @field_validator("race_type")
    @classmethod
    def _known_race_type(cls, value: str) -> str:
        from .races import CUSTOM, REGISTRY

        if value != CUSTOM and value not in REGISTRY:
            raise ValueError(f"Unknown race distance: {value}")
        return value

    @field_validator("custom_legs_km")
    @classmethod
    def _positive_legs(cls, value: dict[str, float]) -> dict[str, float]:
        for leg, km in value.items():
            if not 0 < km <= 1000:
                raise ValueError(f"The {leg} distance must be more than 0 km.")
        return value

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

    def today(self) -> date:
        """Today in the athlete's time zone, not the server's."""
        return datetime.now(self.zone()).date()

    def ride_outdoors(self, month: int) -> bool:
        first, last = self.outdoor_ride_months
        if first <= last:
            return first <= month <= last
        return month >= first or month <= last
