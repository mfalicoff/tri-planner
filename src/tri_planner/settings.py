"""User settings. Everything the planner and the solver use lives here and is edited in the app."""

from __future__ import annotations

from datetime import date, datetime, time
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


class TimeRange(BaseModel):
    """A stretch of a day in clock time, for example 6:00 to 8:30. Ends after it starts, on the same day."""

    start: time
    end: time

    @model_validator(mode="after")
    def _ends_after_start(self) -> TimeRange:
        if self.end <= self.start:
            raise ValueError(f"{format_clock(self.end)} is not after {format_clock(self.start)}.")
        return self

    @property
    def minutes(self) -> int:
        return _minutes(self.end) - _minutes(self.start)

    def overlap(self, other: TimeRange) -> int:
        """Minutes both ranges share."""
        return max(0, min(_minutes(self.end), _minutes(other.end)) - max(_minutes(self.start), _minutes(other.start)))

    def __str__(self) -> str:
        return f"{format_clock(self.start)}–{format_clock(self.end)}"


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def format_clock(t: time) -> str:
    """6:00, 13:30."""
    return f"{t.hour}:{t.minute:02d}"


def format_ranges(ranges: list[TimeRange]) -> str:
    """ "6:00–8:30, 11:30–13:30", or "Closed" for none."""
    return ", ".join(str(r) for r in ranges) or "Closed"


def parse_clock(text: str) -> time:
    """ "6", "6:30", "06:30" or "6h30" as a time of day."""
    cleaned = text.strip().lower().replace("h", ":").replace(".", ":")
    hours, _, minutes = cleaned.partition(":")
    try:
        return time(int(hours), int(minutes or 0))
    except ValueError as e:
        raise ValueError(f"{text.strip() or 'An empty time'} is not a time of day. Write it like 6:30.") from e


def parse_ranges(text: str) -> list[TimeRange]:
    """ "6:00–8:30, 11:30–13:30" (a hyphen or "to" works too). Empty or "closed" is none."""
    text = text.strip()
    if not text or text.lower() == "closed":
        return []
    ranges = []
    for part in text.split(","):
        bounds = part.replace("–", "-").replace("—", "-").replace(" to ", "-").split("-")
        if len(bounds) != 2:
            raise ValueError(f"Write opening hours like 6:00–8:30, not {part.strip()}.")
        ranges.append(TimeRange(start=parse_clock(bounds[0]), end=parse_clock(bounds[1])))
    return merge_ranges(ranges)


def merge_ranges(ranges: list[TimeRange]) -> list[TimeRange]:
    """Sorted, with overlapping or touching ranges joined."""
    merged: list[TimeRange] = []
    for r in sorted(ranges, key=lambda r: r.start):
        if merged and r.start <= merged[-1].end:
            if r.end > merged[-1].end:
                merged[-1] = TimeRange(start=merged[-1].start, end=r.end)
        else:
            merged.append(r)
    return merged


def default_slot_times() -> dict[SlotName, TimeRange]:
    """When each slot is, in clock time. The weekly routine's minutes are free time inside these hours;
    opening hours (and the weather forecast) are matched to slots through them."""
    return {
        SlotName.AM: TimeRange(start=time(6), end=time(9)),
        SlotName.MID: TimeRange(start=time(11), end=time(14)),
        SlotName.PM: TimeRange(start=time(17), end=time(21)),
    }


# A place counts as open in a slot when it is open for at least this long inside the slot's hours.
MIN_OPEN_MINUTES = 30


class Facility(StrEnum):
    POOL = "pool"
    GYM = "gym"
    TRACK = "track"


FACILITY_LABELS = {Facility.POOL: "Pool", Facility.GYM: "Gym", Facility.TRACK: "Indoor track"}


class FacilityHours(BaseModel):
    """When a place is open: on weekdays (Monday to Friday) and at weekends. No hours: closed, or not used."""

    weekdays: list[TimeRange] = Field(default_factory=list)
    weekends: list[TimeRange] = Field(default_factory=list)

    @field_validator("weekdays", "weekends")
    @classmethod
    def _merged(cls, value: list[TimeRange]) -> list[TimeRange]:
        return merge_ranges(value)

    @property
    def used(self) -> bool:
        return bool(self.weekdays or self.weekends)

    def on(self, weekday: int) -> list[TimeRange]:
        return self.weekdays if weekday < 5 else self.weekends


def _hours(weekdays: str, weekends: str) -> FacilityHours:
    return FacilityHours(weekdays=parse_ranges(weekdays), weekends=parse_ranges(weekends))


def default_facilities() -> dict[Facility, FacilityHours]:
    return {
        Facility.POOL: _hours("6:00–8:30, 11:30–13:30", "7:00–10:00"),
        Facility.GYM: _hours("5:30–22:00", "5:30–22:00"),
        Facility.TRACK: _hours("17:00–21:00", "11:00–14:00"),
    }


def _ticked(day, slot: SlotName, place: Facility) -> bool:
    if not isinstance(day, dict):
        return False
    cfg = day.get(slot, day.get(slot.value))
    if isinstance(cfg, dict):
        return bool(cfg.get(place.value)) and bool(cfg.get("minutes", 1))
    return bool(cfg is not None and getattr(cfg, place.value, False) and cfg.minutes)


def facilities_from_slot_flags(slots: list, slot_times: dict[SlotName, TimeRange]) -> dict[str, dict]:
    """Opening hours for settings saved before places had them: a slot's hours wherever the place was
    ticked on a day of that group with time free."""
    result = {}
    for place in Facility:
        hours = {}
        for group, days in (("weekdays", range(5)), ("weekends", range(5, 7))):
            ranges = [
                slot_times[slot]
                for slot in SlotName
                if any(_ticked(slots[d], slot, place) for d in days if d < len(slots))
            ]
            hours[group] = [r.model_dump() for r in merge_ranges(ranges)]
        result[place.value] = hours
    return result


class SlotSettings(BaseModel):
    """One time slot on one weekday: how long it is and what is open.

    What is open follows ``Settings.facilities`` and ``Settings.slot_times``: the flags are worked out from
    them whenever settings are validated.
    """

    minutes: int = Field(ge=0, le=600)
    pool: bool = False
    gym: bool = False
    track: bool = False


class ActivityIntensity(StrEnum):
    EASY = "easy"
    MODERATE = "moderate"
    HARD = "hard"


class ActivityTime(BaseModel):
    """A usual time for an other activity: a weekday and a slot, and its clock time if the athlete gave one."""

    weekday: int = Field(ge=0, le=6)
    slot: SlotName
    start: time | None = None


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


class ReadinessThresholds(BaseModel):
    """When a readiness signal counts as clearly off (see `readiness.py` and docs/training-science.md)."""

    # Nights of history the baselines look back over, and how many of them each baseline needs.
    baseline_days: int = Field(default=28, ge=14, le=90)
    min_nights: int = Field(default=14, ge=3, le=60)
    # HRV is low below its normal range: the baseline mean minus this many standard deviations.
    hrv_sd: float = Field(default=1.0, ge=0.25, le=3.0)
    # Sleep is short this many minutes under the athlete's usual (the median night).
    sleep_short_minutes: int = Field(default=60, ge=15, le=240)
    # Resting heart rate is up this many beats a minute over its baseline.
    resting_hr_up_bpm: int = Field(default=5, ge=2, le=30)
    # Body battery is low under this in the morning.
    body_battery_low: int = Field(default=25, ge=5, le=90)


class AdaptationThresholds(BaseModel):
    """When the plan adapts after a sync (see `adaptation.py` and docs/training-science.md)."""

    # Readiness: red today, or yellow (or worse) this many days running, makes today's hard session easy.
    yellow_days: int = Field(default=2, ge=1, le=7)
    # Deep fatigue: form below this cuts next week's hours by `fatigue_cut_percent`.
    form_floor: float = Field(default=-30.0, ge=-100, le=0)
    fatigue_cut_percent: int = Field(default=10, ge=0, le=50)
    # Fast ramp: fitness rising more than this in 7 days holds next week at this week's hours.
    ramp_per_week: float = Field(default=7.0, ge=1, le=30)
    # Under-fuelling: more than `low_balance_kcal` under expenditure on `low_days` of the last 7 days holds next
    # week's hours and raises its carbohydrate targets to the top of each day's range.
    low_balance_kcal: int = Field(default=500, ge=100, le=2000)
    low_days: int = Field(default=3, ge=1, le=7)
    # Weight dropping: the 7-day average falling more than this share of body weight a week, `fast_loss_weeks`
    # weeks running, shows a warning.
    fast_loss_percent: float = Field(default=1.0, ge=0.25, le=5)
    fast_loss_weeks: int = Field(default=2, ge=1, le=8)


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


class ThresholdRecord(BaseModel):
    """The swim, bike and run thresholds as they were set on one day: the Season page's goal trend reads them."""

    day: date
    ftp_w: int | None = None
    run_threshold_s_per_km: int | None = None
    swim_css_s_per_100m: int | None = None


class SweatTest(BaseModel):
    """Body weight before and after one session, and what was drunk during it: a personal sweat rate."""

    before_kg: float = Field(ge=20, le=300)
    after_kg: float = Field(ge=20, le=300)
    drunk_ml: int = Field(default=0, ge=0, le=10000)
    minutes: int = Field(ge=20, le=600)

    @property
    def litres_per_hour(self) -> float:
        """Sweat lost per hour: the weight lost plus what was drunk (1 kg of sweat is about 1 L)."""
        return max(self.before_kg - self.after_kg + self.drunk_ml / 1000, 0) / (self.minutes / 60)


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
    # When each slot is in clock time, and when each place is open. Together they set each slot's
    # pool, gym and track flags.
    slot_times: dict[SlotName, TimeRange] = Field(default_factory=default_slot_times)
    facilities: dict[Facility, FacilityHours] = Field(default_factory=default_facilities)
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
    readiness: ReadinessThresholds = Field(default_factory=ReadinessThresholds)
    adaptation: AdaptationThresholds = Field(default_factory=AdaptationThresholds)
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
    # Optional, for energy availability on the Nutrition page (per kg of fat-free mass).
    body_fat_percent: float | None = Field(default=None, ge=3, le=60)
    # Optional, for a personal fluid target during sessions.
    sweat_test: SweatTest | None = None
    # Weeks that were over when the plan last changed, kept as they were, oldest first.
    finished_weeks: list[FinishedWeek] = Field(default_factory=list)
    # Thresholds from the athlete's tests, all optional (see `zones.py` and `load.py`). Paces are stored in
    # seconds per km and per 100 m whatever the display units.
    ftp_w: int | None = Field(default=None, ge=50, le=700)
    threshold_hr: int | None = Field(default=None, ge=80, le=230)
    run_threshold_s_per_km: int | None = Field(default=None, ge=120, le=720)
    swim_css_s_per_100m: int | None = Field(default=None, ge=50, le=300)
    # The day the thresholds last changed; None until they are first set.
    thresholds_updated: date | None = None
    # Every day the swim, bike or run threshold changed, oldest first (see `threshold_records`).
    threshold_history: list[ThresholdRecord] = Field(default_factory=list)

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

    @model_validator(mode="before")
    @classmethod
    def _migrate_facility_hours(cls, data):
        # Settings saved before opening hours ticked pool, gym and track per slot and day.
        if isinstance(data, dict) and "facilities" not in data and "slots" in data:
            data = dict(data)
            saved = data.get("slot_times")
            times = (
                {SlotName(k): TimeRange.model_validate(v) for k, v in saved.items()} if saved else default_slot_times()
            )
            data["facilities"] = facilities_from_slot_flags(data["slots"], times)
        return data

    @model_validator(mode="after")
    def _open_slots(self) -> Settings:
        # Each slot's pool, gym and track flags follow the opening hours.
        for day, slots in enumerate(self.slots):
            for slot, cfg in slots.items():
                window = self.slot_times[slot]
                for place in Facility:
                    hours = self.facilities.get(place)
                    is_open = hours is not None and any(r.overlap(window) >= MIN_OPEN_MINUTES for r in hours.on(day))
                    setattr(cfg, place.value, is_open)
        return self

    @field_validator("slot_times")
    @classmethod
    def _slots_in_order(cls, value: dict[SlotName, TimeRange]) -> dict[SlotName, TimeRange]:
        if set(value) != set(SlotName):
            raise ValueError("Each slot needs its hours.")
        ordered = [value[s] for s in SlotName]
        for earlier, later in zip(ordered, ordered[1:], strict=False):
            if later.start < earlier.end:
                raise ValueError("Morning, midday and evening must follow each other without overlapping.")
        return value

    def open_minutes(self, day: int, slot: SlotName, place: Facility) -> int:
        """The longest stretch a place is open inside a slot's hours on a weekday, in minutes (0: closed).

        A session there has to fit in it, so a 75-minute swim doesn't land where the pool opens for an hour.
        """
        hours = self.facilities.get(place)
        if hours is None:
            return 0
        window = self.slot_times[slot]
        return max((r.overlap(window) for r in hours.on(day)), default=0)

    def slot_at(self, t: time) -> SlotName:
        """The slot a clock time falls in, or the nearest one."""
        m = _minutes(t)

        def distance(slot: SlotName) -> int:
            r = self.slot_times[slot]
            return max(_minutes(r.start) - m, m - _minutes(r.end) + 1, 0)

        return min(SlotName, key=distance)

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


def threshold_records(settings: Settings) -> list[ThresholdRecord]:
    """The thresholds' history, oldest first. Thresholds set before the history was kept count from the day they
    were last updated."""
    if settings.threshold_history:
        return list(settings.threshold_history)
    current = current_record(settings, settings.thresholds_updated)
    return [current] if current is not None else []


def current_record(settings: Settings, day: date | None) -> ThresholdRecord | None:
    """Today's swim, bike and run thresholds as a record dated `day`; None without a day or any threshold."""
    values = (settings.ftp_w, settings.run_threshold_s_per_km, settings.swim_css_s_per_100m)
    if day is None or not any(values):
        return None
    return ThresholdRecord(
        day=day,
        ftp_w=settings.ftp_w,
        run_threshold_s_per_km=settings.run_threshold_s_per_km,
        swim_css_s_per_100m=settings.swim_css_s_per_100m,
    )
