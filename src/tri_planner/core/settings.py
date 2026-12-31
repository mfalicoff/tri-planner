"""User settings. Everything the planner and the solver use lives here and is edited in the app.

Among them: the training windows (`Routine`), the commute (`Commute`), facility hours by day group or for named days
(`parse_hours`), the home training hours (`home_on`), the travel from home to each place and the places in one
building (`travel_to`, `building`), running limited after an injury (`RunLimit`), easy runs outdoors after dark
(`easy_runs_after_dark`), the outdoor riding months by hemisphere (`outdoor_months_for`) and body weight in pounds
with miles (`weight_shown`). Settings saved with three fixed slots a day are read into training windows. A plan that
isn't a triathlon has its own inputs here too: a running plan's (`RunPlan`, with `GoalType`), and how fast a plan
builds (`TrainingCurve`). What the athlete has for each sport is `Equipment`, and `ADDED_SINCE_DRAFTS` names the fields
a draft's basis leaves out while they say nothing.
"""

from __future__ import annotations

import re
import secrets
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

from .pool import Pool
from .wording import format_clock

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DAY_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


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


def format_ranges(ranges: list[TimeRange]) -> str:
    """ "6:00–8:30, 11:30–13:30", or "Closed" for none."""
    return ", ".join(str(r) for r in ranges) or "Closed"


class FieldError(ValueError):
    """A value from a form that can't be used, with the name of the field it came from (Settings shows the message
    next to that field)."""

    def __init__(self, message: str, field: str) -> None:
        super().__init__(message)
        self.field = field


def parse_clock(text: str) -> time:
    """ "6", "6:30", "06:30", "06:30:00" (a time field) or "6h30" as a time of day."""
    cleaned = text.strip().lower().replace("h", ":").replace(".", ":")
    parts = cleaned.split(":")
    try:
        if len(parts) > 3 or (len(parts) == 3 and int(parts[2])):
            raise ValueError(text)
        return time(int(parts[0]), int(parts[1] or 0) if len(parts) > 1 else 0)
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


# Day names an opening-hours text may start with ("Mon, Wed, Fri 6:00–7:30"), by their first three letters.
_DAY_KEYS = [d.lower() for d in DAY_NAMES]
_DAY_WORD = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?"
_DAYS_LEAD = re.compile(rf"^\s*({_DAY_WORD}(?:\s*(?:,|&|and|-|–|—|to)\s*{_DAY_WORD})*)\s*:?\s*(.*)$", re.IGNORECASE)
WEEKDAYS = range(5)
WEEKENDS = range(5, 7)


def _day_list(text: str, group: range) -> list[int]:
    """ "Mon, Wed, Fri", "Mon–Thu", "Sat and Sun" as weekday numbers, all in ``group``."""
    days: list[int] = []
    for piece in re.split(r"\s*(?:,|&|\band\b)\s*", text.strip()):
        ends = [e for e in re.split(r"\s*(?:-|–|—|\bto\b)\s*", piece) if e]
        found = []
        for e in ends:
            key = e.strip().rstrip(".").lower()[:3]
            if key not in _DAY_KEYS:
                raise ValueError(f"{e.strip()} is not a day. Write days like Mon, Wed, Fri.")
            found.append(_DAY_KEYS.index(key))
        span = range(found[0], found[-1] + 1) if len(found) == 2 else found
        for d in span:
            if d not in group:
                which = "weekdays" if group == WEEKDAYS else "weekends"
                raise ValueError(f"{DAY_FULL[d]} isn't one of the {which}: write it with the other day group.")
            days.append(d)
    return sorted(set(days))


def parse_hours(text: str, group: range) -> tuple[list[TimeRange], dict[int, list[TimeRange]]]:
    """A day group's hours: "6:00–8:30, 11:30–13:30" on every day of ``group``, or, with day names in front, only on
    the days named ("Mon, Wed, Fri 6:00–7:30"; several parts with semicolons: "Mon, Wed 6:00–7:30; Tue 12:00–13:00"),
    the group's other days closed. Returns the hours for every day of the group and the hours of each day when days
    are named (empty when they aren't)."""
    text = text.strip()
    if not text or text.lower() == "closed":
        return [], {}
    parts = [part.strip() for part in text.split(";") if part.strip()]
    named = [_DAYS_LEAD.match(part) for part in parts]
    if not any(named):
        if len(parts) > 1:
            raise ValueError("Join hours with a comma, or name the days of each part: Mon 6:00–7:30; Tue 12:00–13:00.")
        return parse_ranges(text), {}
    days: dict[int, list[TimeRange]] = {d: [] for d in group}
    for part, match in zip(parts, named, strict=True):
        if match is None:
            raise ValueError(f"Name the days of each part: {part} has none.")
        ranges = parse_ranges(match.group(2))
        if not ranges:
            raise ValueError(f"Add the hours after {match.group(1).strip()}, like 6:00–7:30.")
        for d in _day_list(match.group(1), group):
            days[d] = merge_ranges(days[d] + ranges)
    return [], days


def format_hours(group_ranges: list[TimeRange], days: dict[int, list[TimeRange]], group: range) -> str:
    """A day group's hours as `parse_hours` reads them: "6:00–8:30", "Mon, Wed, Fri 6:00–7:30", or "Closed"."""
    if not any(d in days for d in group):
        return format_ranges(group_ranges)
    by_hours: dict[str, list[int]] = {}
    for d in group:
        if days.get(d):
            by_hours.setdefault(format_ranges(days[d]), []).append(d)
    if not by_hours:
        return "Closed"
    return "; ".join(f"{', '.join(DAY_NAMES[d] for d in ds)} {hours}" for hours, ds in by_hours.items())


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
    # A lake, the sea or a river, for the swims of `open_water.py`. No hours: no open water, the default.
    OPEN_WATER = "open_water"


# The longest one-way trip to a place a setting takes, in minutes.
MOST_TRAVEL = 120

# A strength session's length the athlete sets, in minutes: the usual one in Settings, or one session's this week.
STRENGTH_MINUTES = (15, 180)

FACILITY_LABELS = {
    Facility.POOL: "Pool",
    Facility.GYM: "Gym",
    Facility.TRACK: "Indoor track",
    Facility.OPEN_WATER: "Open water",
}


class FacilityHours(BaseModel):
    """When a place is open: on weekdays (Monday to Friday) and at weekends, or on single days (`days`, a place open
    some days only: "Mon, Wed, Fri 6:00–7:30"). No hours: closed, or not used."""

    weekdays: list[TimeRange] = Field(default_factory=list)
    weekends: list[TimeRange] = Field(default_factory=list)
    # A day's own hours (0 = Monday), over its group's: a day of a group that names days and isn't named is here
    # with no hours (closed).
    days: dict[int, list[TimeRange]] = Field(default_factory=dict)

    @field_validator("weekdays", "weekends")
    @classmethod
    def _merged(cls, value: list[TimeRange]) -> list[TimeRange]:
        return merge_ranges(value)

    @field_validator("days")
    @classmethod
    def _days_merged(cls, value: dict[int, list[TimeRange]]) -> dict[int, list[TimeRange]]:
        if any(not 0 <= d < 7 for d in value):
            raise ValueError("A day is 0 (Monday) to 6 (Sunday).")
        return {d: merge_ranges(r) for d, r in sorted(value.items())}

    @classmethod
    def from_text(cls, weekdays: str, weekends: str) -> FacilityHours:
        """The hours as typed for each day group (`parse_hours`)."""
        wd, wd_days = parse_hours(weekdays, WEEKDAYS)
        we, we_days = parse_hours(weekends, WEEKENDS)
        return cls(weekdays=wd, weekends=we, days={**wd_days, **we_days})

    @property
    def used(self) -> bool:
        return bool(self.weekdays or self.weekends or any(self.days.values()))

    def named(self, weekday: int) -> bool:
        """Whether ``weekday`` has its own hours (its group names days)."""
        return weekday in self.days

    def on(self, weekday: int) -> list[TimeRange]:
        if weekday in self.days:
            return self.days[weekday]
        return self.weekdays if weekday < 5 else self.weekends

    def text(self, group: range) -> str:
        """A day group's hours as typed (`format_hours`): "6:00–8:30", "Mon, Wed, Fri 6:00–7:30" or "Closed"."""
        return format_hours(self.weekdays if group == WEEKDAYS else self.weekends, self.days, group)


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
    return bool(cfg is not None and getattr(cfg, place.value, False) and getattr(cfg, "minutes", 0))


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


class Window(TimeRange):
    """A training window: a named stretch of a day the athlete can train in, for example Morning 5:45–8:30.

    The plan puts sessions inside it one after another, each with a start time, with a changeover between them.
    """

    name: str = Field(min_length=1, max_length=30)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("A window needs a name.")
        return value

    @property
    def span(self) -> TimeRange:
        return TimeRange(start=self.start, end=self.end)


def _window(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def check_windows(windows: list[Window], where: str = "A day") -> list[Window]:
    """Sorted by start time; two windows on one day neither overlap nor share a name."""
    ordered = sorted(windows, key=lambda w: w.start)
    for earlier, later in zip(ordered, ordered[1:], strict=False):
        if later.start < earlier.end:
            raise ValueError(f"{where}: {earlier.name} and {later.name} overlap.")
    names = [w.name.lower() for w in ordered]
    if len(set(names)) != len(names):
        raise ValueError(f"{where}: two windows share a name.")
    return ordered


class WindowMode(StrEnum):
    """How the athlete sets windows in Settings: the same every day, weekdays and weekends, or each day."""

    EVERY_DAY = "every_day"
    GROUPS = "groups"
    EACH_DAY = "each_day"


class Routine(BaseModel):
    """The training windows of a usual week.

    ``weekdays`` holds Monday to Friday (every day, in ``every_day`` mode) and ``weekends`` Saturday and Sunday.
    ``days`` holds the days that differ from their group by weekday number (every day, in ``each_day`` mode).
    A day with no windows gets no sessions.
    """

    mode: WindowMode = WindowMode.GROUPS
    weekdays: list[Window] = Field(default_factory=list)
    weekends: list[Window] = Field(default_factory=list)
    days: dict[int, list[Window]] = Field(default_factory=dict)

    @field_validator("weekdays", "weekends")
    @classmethod
    def _ordered(cls, value: list[Window], info) -> list[Window]:
        return check_windows(value, "Weekdays" if info.field_name == "weekdays" else "Weekends")

    @field_validator("days")
    @classmethod
    def _ordered_days(cls, value: dict[int, list[Window]]) -> dict[int, list[Window]]:
        out = {}
        for day, windows in sorted(value.items()):
            if not 0 <= day <= 6:
                raise ValueError(f"No weekday {day}.")
            out[day] = check_windows(windows, DAY_NAMES[day])
        return out

    def group(self, day: int) -> list[Window]:
        """The windows of the day's group (weekdays or weekends; every day in ``every_day`` mode)."""
        return self.weekdays if self.mode is WindowMode.EVERY_DAY or day < 5 else self.weekends

    def on(self, day: int) -> list[Window]:
        """The day's windows, in order."""
        if day in self.days:
            return self.days[day]
        if self.mode is WindowMode.EACH_DAY:
            return []
        return self.group(day)

    def week(self) -> list[list[Window]]:
        return [self.on(d) for d in range(7)]


def default_routine() -> Routine:
    """Morning, midday and evening, the slots every athlete had before training windows."""
    return Routine(
        weekdays=[
            _window("Morning", "6:00", "7:15"),
            _window("Midday", "12:00", "13:00"),
            _window("Evening", "17:00", "19:00"),
        ],
        weekends=[
            _window("Morning", "7:00", "12:00"),
            _window("Midday", "12:30", "14:00"),
            _window("Evening", "17:00", "19:00"),
        ],
    )


def routine_from_slots(slots: list, slot_times: dict[SlotName, TimeRange]) -> Routine:
    """The routine for settings saved before training windows: each slot with free time becomes a window named
    after it, starting at the slot's start (or where the previous one ends) and as long as its free minutes."""
    days: list[list[Window]] = []
    for d in range(7):
        day = slots[d] if d < len(slots) and isinstance(slots[d], dict) else {}
        windows: list[Window] = []
        for slot in SlotName:
            cfg = day.get(slot, day.get(slot.value))
            minutes = cfg.get("minutes", 0) if isinstance(cfg, dict) else getattr(cfg, "minutes", 0)
            if not minutes:
                continue
            begin = _minutes(slot_times[slot].start)
            if windows:
                begin = max(begin, _minutes(windows[-1].end))
            finish = min(begin + int(minutes), 23 * 60 + 59)
            if finish <= begin:
                continue
            windows.append(Window(name=SLOT_LABELS[slot], start=_clock(begin), end=_clock(finish)))
        days.append(windows)
    return routine_of(days)


def routine_of(days: list[list[Window]]) -> Routine:
    """A routine holding these windows per day: each group takes its most common day, the rest differ."""

    def key(windows: list[Window]) -> str:
        return "|".join(f"{w.name}{w.start}{w.end}" for w in windows)

    groups = {}
    for name, members in (("weekdays", range(5)), ("weekends", range(5, 7))):
        keys = [key(days[d]) for d in members]
        usual = max(keys, key=lambda k: (keys.count(k), -keys.index(k)))
        groups[name] = days[members[keys.index(usual)]]
    differ = {d: days[d] for d in range(7) if key(days[d]) != key(groups["weekdays" if d < 5 else "weekends"])}
    return Routine(weekdays=groups["weekdays"], weekends=groups["weekends"], days=differ)


def _clock(minutes: int) -> time:
    return time(minutes // 60, minutes % 60)


def window_named(windows: list[Window], name: str) -> Window | None:
    return next((w for w in windows if w.name == name), None)


def window_at(windows: list[Window], t: time) -> Window | None:
    """The window a clock time falls in, or the nearest one (None on a day without windows)."""
    if not windows:
        return None
    m = _minutes(t)

    def distance(w: Window) -> int:
        return max(_minutes(w.start) - m, m - _minutes(w.end) + 1, 0)

    return min(windows, key=distance)


class CommuteLegs(StrEnum):
    """Whether a commute day has both legs: always, or one is fine (run or ride in and take transit home, or the
    other way)."""

    BOTH = "both"
    EITHER = "either"


class Direction(StrEnum):
    """A commute leg: to work in the morning, or home after work."""

    TO_WORK = "to_work"
    HOME = "home"


DIRECTION_LABELS = {Direction.TO_WORK: "To work", Direction.HOME: "Home"}


class Commute(BaseModel):
    """Running or riding to work and home: easy runs and rides on the way, as two fixed-length legs.

    A leg always takes the usual time door to door (``run_minutes``, ``bike_minutes``): the plan never stretches
    one. An easy session is covered by the legs as far as they go, and the rest goes in a window that day, at
    least ``min_remainder`` minutes (`options._commute_options`). Legs alone carry a session only when they come
    close to its length (`options.commute_slack`); minutes over come off another easy session of the sport.
    """

    route: str = Field(default="Home to work", min_length=1, max_length=60)
    km: float | None = Field(default=None, gt=0, le=200)
    run: bool = True
    run_minutes: int = Field(default=15, ge=5, le=120)
    bike: bool = False
    bike_minutes: int = Field(default=10, ge=5, le=120)
    # When the leg to work starts (leaving home), and when the leg home starts (leaving work).
    leave_home: time = time(8, 30)
    leave_work: time = time(17)
    # The days a commute is possible, by weekday number.
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    # The most commute days in a week.
    max_days: int = Field(default=2, ge=1, le=7)
    legs: CommuteLegs = CommuteLegs.EITHER
    # Without a shower at work, a commute day has the leg home only.
    shower: bool = True
    # Off: no leg when the forecast for its hours crosses a weather limit; the session goes whole into a window.
    bad_weather: bool = False
    # The shortest rest of a session in a window. Shorter, the plan uses fewer legs or none.
    min_remainder: int = Field(default=20, ge=5, le=60)

    @field_validator("route")
    @classmethod
    def _strip_route(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("A commute needs a route name.")
        return value

    @field_validator("days")
    @classmethod
    def _weekdays(cls, value: list[int]) -> list[int]:
        if any(not 0 <= d <= 6 for d in value):
            raise ValueError("A commute day is a weekday from Monday to Sunday.")
        if not value:
            raise ValueError("Pick at least one day a commute is possible.")
        return sorted(set(value))

    @model_validator(mode="after")
    def _consistent(self) -> Commute:
        if not (self.run or self.bike):
            raise ValueError("A commute is a run or a ride: tick at least one.")
        if not self.shower and self.legs is CommuteLegs.BOTH:
            raise ValueError("Without a shower at work, a commute day has the leg home only: choose One is fine.")
        longest = max(self.run_minutes if self.run else 0, self.bike_minutes if self.bike else 0)
        if _minutes(self.leave_home) + longest > _minutes(self.leave_work):
            raise ValueError("You leave work after the leg to work ends.")
        if _minutes(self.leave_work) + longest >= 24 * 60:
            raise ValueError("The leg home ends before midnight.")
        return self

    def minutes(self, sport: str) -> int | None:
        """A leg's length for a sport ("run", "bike"), or None when the commute isn't done that way."""
        if sport == "run" and self.run:
            return self.run_minutes
        if sport == "bike" and self.bike:
            return self.bike_minutes
        return None

    def leaves(self, direction: Direction) -> time:
        return self.leave_home if direction is Direction.TO_WORK else self.leave_work

    def leg_sets(self) -> list[tuple[Direction, ...]]:
        """The legs a commute day can have: both, or (one is fine) either one; the leg home only without a shower."""
        if not self.shower:
            return [(Direction.HOME,)]
        both = (Direction.TO_WORK, Direction.HOME)
        if self.legs is CommuteLegs.BOTH:
            return [both]
        return [both, (Direction.TO_WORK,), (Direction.HOME,)]


class ActivityIntensity(StrEnum):
    EASY = "easy"
    MODERATE = "moderate"
    HARD = "hard"


class ActivitySport(StrEnum):
    """What an other activity counts as: a club ride as riding, a swim squad as swimming (`OtherActivity.sport`)."""

    SWIM = "swim"
    BIKE = "bike"
    RUN = "run"


# "Counts as" in Settings and setup: each choice's value and label; "" is Nothing.
ACTIVITY_SPORTS = (("", "Nothing"), ("swim", "Swim"), ("bike", "Bike"), ("run", "Run"))
# The badge on an activity that counts as a sport: "Counts as a swim".
COUNTS_AS = {"swim": "a swim", "bike": "a ride", "run": "a run"}
# The hint under Counts as, for the sport picked: what counting means, then (Settings only) when it is the long session.
COUNTS_AS_HINT = {
    "swim": (
        "A swim at its length and intensity: it counts toward the week's swimming, "
        "and the plan's other swims fit around it.",
        "",
    ),
    "bike": (
        "A ride at its length and intensity: it counts toward the week's riding, "
        "and the plan's other rides fit around it.",
        "A ride as long as the week's long ride counts as the long ride.",
    ),
    "run": (
        "A run at its length and intensity: it counts toward the week's running, "
        "and the plan's other runs fit around it.",
        "A run as long as the week's long run counts as the long run.",
    ),
}


class ActivityTime(BaseModel):
    """A usual time for an other activity: a weekday and its start time."""

    weekday: int = Field(ge=0, le=6)
    start: time

    @model_validator(mode="before")
    @classmethod
    def _from_slot(cls, data):
        # Saved before start times: a slot, and a clock time only if the athlete gave one.
        if isinstance(data, dict) and "slot" in data:
            data = dict(data)
            slot = data.pop("slot")
            if not data.get("start"):
                data["start"] = default_slot_times()[SlotName(slot)].start
        return data


class OtherActivity(BaseModel):
    """A sport or commitment the week is planned around: hockey, climbing, coaching, a family evening.

    Hard ones count as hard days, and a key session the day after one costs a penalty. Ones that
    load the legs follow the leg-strength rule (`Penalties.tired_legs`): no long session later that day or the next.

    With a ``sport`` (a club ride, a swim squad), it counts as a session of that sport at its length and intensity:
    toward the week's and the sport's hours, in place of the planned session of that sport it is closest to
    (`planner.count_activities`). None: it counts as nothing, as hockey or climbing.
    """

    id: str = Field(default_factory=lambda: uuid4().hex[:12], min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    intensity: ActivityIntensity = ActivityIntensity.MODERATE
    legs: bool = False
    minutes: int = Field(default=60, ge=15, le=600)
    times: list[ActivityTime] = Field(default_factory=list)
    sport: ActivitySport | None = None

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


def legacy_slot_times(saved) -> dict[SlotName, TimeRange]:
    """The slots' clock times as saved before training windows, or the defaults."""
    if not saved:
        return default_slot_times()
    times = default_slot_times()
    for k, v in saved.items():
        times[SlotName(k)] = v if isinstance(v, TimeRange) else TimeRange.model_validate(v)
    return times


def _time_from_slot(t, times: dict[SlotName, TimeRange]):
    if isinstance(t, dict) and "slot" in t:
        t = dict(t)
        slot = SlotName(t.pop("slot"))
        if not t.get("start"):
            t["start"] = times[slot].start
    return t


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
    """Soft-rule weights. A dropped session costs more than any of them (`options.drop_cost`)."""

    key_after_game: int = 4
    hard_back_to_back: int = 5
    hard_with_long: int = 4
    strength_on_easy_day: int = 3
    # A long session on a weekday: weekends hold them. Above a hard day back to back plus a key session after a hard
    # activity, so a crowded week (a hard activity, the race rehearsal) moves a hard session next to another rather
    # than the long run to a weekday morning (MAZ-468).
    long_on_weekday: int = 10
    third_session: int = 2
    shortened: int = 3
    indoor: int = 1
    long_run_indoor: int = 2
    moved: int = 1
    # Taken off for each session on a commute: it frees a window and saves the athlete the time of a session
    # (`options._commute_options`). Above a move and a week grown by legs over a session, so a commute day takes
    # an easy run or ride whenever one fits (MAZ-468).
    commute_bonus: int = 3
    # A threshold test the day after leg strength, a long session or a hard or leg-loading activity, or after such
    # an activity earlier the same day: a test on tired legs reads low and sets every zone too easy
    # (docs/training-science.md). Above the other soft rules, below dropping the test or a strength session.
    test_not_fresh: int = 12
    # A threshold test on a full day, with two other things (sessions or other activities):
    # a max effort goes best on a quiet day. Below `test_not_fresh`: fresh legs matter more than a quiet day.
    test_day_full: int = 6
    # A strength session switched to muscles a threshold test doesn't use, on the test's day or the day before:
    # below `test_not_fresh`, so a session the day before a test switches rather than tiring it, and below dropping.
    test_day_switch: int = 4
    # A key interval session after leg strength earlier the same day: strength goes after it, or on another day.
    key_after_strength: int = 4
    # An outdoor run or ride (or the part of it in a window) before sunrise or after sunset at the athlete's location
    # (`daylight.py`); nothing without a location. Commute legs are at the commute's own times and don't count.
    outdoors_after_dark: int = 2
    # Fast running (`workouts.fast_running`: tempo or hills, intervals, race pace, tests, strides, a race-pace
    # brick's run) outdoors in the dark: pacing, footing and being seen. Above every other soft rule, so it goes in
    # daylight or indoors whenever a slot is free, but always one below the run's own priority (`options.dark_cost`):
    # as a last resort it goes out in the dark, said under Trade-offs, rather than being dropped.
    fast_run_after_dark: int = 30
    # A long session starting at noon or later: long sessions go in the morning when a window there is free.
    long_late: int = 2
    # A long session after upper-body strength the same day: strength goes after it, or on another day. Leg strength
    # is `tired_legs` instead.
    long_after_strength: int = 3
    # Tired legs (MAZ-474): a long session or a bike or run test after leg strength or a leg-loading other activity
    # earlier the same day or the day before, the same either way. As high as a test on tired legs: the planner avoids
    # it whenever another place costs less, and it is the athlete's call (Your call) when it can't
    # (docs/training-science.md).
    tired_legs: int = 12
    # "Hard session on a hard activity's day": a hard swim, ride or run on the day of a hard other activity (a hockey
    # game), before or after it. Two maximal efforts in one day: the second is done on tired legs, and the day's
    # recovery is cut short (docs/training-science.md, "Other activities"). Above the other soft rules except the
    # test and dark-running ones, so a hard session takes the day only when no other day has room (Trade-offs says
    # so), and below dropping it.
    hard_on_activity_day: int = 10

    @model_validator(mode="before")
    @classmethod
    def _migrate_defaults(cls, data):
        # Saved before the hard-activity-day rule, when a long session on a weekday cost 6 by default: a week with a
        # hard activity and the race rehearsal put the long run on a weekday morning to save a hard day back to back.
        # The default is now 10; a 6 saved then was the default (the Rules table never told them apart).
        # Likewise a session on a commute was taken 2 off, now 3.
        if isinstance(data, dict) and "hard_on_activity_day" not in data:
            if data.get("long_on_weekday") == 6:
                data = {**data, "long_on_weekday": 10}
            if data.get("commute_bonus") == 2:
                data = {**data, "commute_bonus": 3}
        return data


# Your call (docs/training-science.md, "Your call"): each rule a session's best place may break, with the soft rules
# (`Penalties` names, or the scheduler's in lower case) it covers, in Settings → Rules' order. A rule set to ask puts
# the session there marked Your call and the athlete keeps it, moves it or skips it; an automatic one is said under
# Trade-offs. Dropping a session always asks and has no switch.
ASK_RULES: dict[str, tuple[str, ...]] = {
    "hard_back_to_back": ("hard_back_to_back",),
    "hard_activity": ("key_after_game", "hard_on_activity_day"),
    "hard_with_long": ("hard_with_long",),
    "long_on_weekday": ("long_on_weekday", "long_off_day"),
    "test": ("test_not_fresh", "test_day_full"),
    "tired_legs": ("tired_legs",),
    "dark": ("fast_run_after_dark", "outdoors_after_dark"),
    "shortened": ("shortened",),
    "indoor": ("indoor", "long_run_indoor"),
    "third_session": ("third_session",),
    "strength": ("strength_on_easy_day", "long_after_strength", "key_after_strength", "test_day_switch"),
    "moved": ("moved",),
    "long_late": ("long_late",),
    "race_week": ("race_week_cost",),
    "commute": ("commute_bonus", "commute_over", "trim"),
    "away": ("swap_cost",),
}
ASK_LABELS: dict[str, tuple[str, str]] = {
    "hard_back_to_back": ("Hard days back to back", "A hard other activity, like a game, counts as a hard day."),
    "hard_activity": ("A hard or key session on or after a hard activity's day", ""),
    "hard_with_long": ("A hard and a long session the same day", ""),
    "long_on_weekday": ("A long session on a weekday", ""),
    "test": ("A threshold test not on fresh legs, or on a full day", ""),
    "tired_legs": (
        "Leg strength before a long session or a test",
        "Earlier the same day or the day before; a leg-loading other activity too.",
    ),
    "dark": (
        "Outdoors in the dark when you haven't allowed it",
        "Fast running; easy runs unless “Easy runs after dark” is on; rides.",
    ),
    "shortened": ("A session shortened", "To 80% at most."),
    "indoor": ("Indoors when it could be outdoors", "Including a long run. Moves for the weather stay automatic."),
    "third_session": ("A third session in a day", ""),
    "strength": (
        "Strength's order and days",
        "On an easy day, before a long or key session the same day, or switched to other muscles for a test.",
    ),
    "moved": ("A session moved within its day", ""),
    "long_late": ("A long session at noon or later", ""),
    "race_week": ("Race week's order", ""),
    "commute": ("Commute legs", ""),
    "away": ("A session's version for days away", ""),
}


class AskRules(BaseModel):
    """Which rules ask the athlete (Your call) and which the planner decides (Trade-offs), by `ASK_RULES` name. The
    defaults are the owner's list (docs/training-science.md, "Your call")."""

    hard_back_to_back: bool = True
    hard_activity: bool = True
    hard_with_long: bool = True
    long_on_weekday: bool = True
    test: bool = True
    tired_legs: bool = True
    dark: bool = True
    shortened: bool = True
    indoor: bool = True
    third_session: bool = True
    strength: bool = True
    moved: bool = False
    long_late: bool = False
    race_week: bool = False
    commute: bool = False
    away: bool = False

    def asks(self, term: str) -> bool:
        """Whether a soft rule's cost (a `Penalties` name) asks the athlete."""
        return any(getattr(self, rule) for rule, terms in ASK_RULES.items() if term in terms)

    def rule_of(self, term: str) -> str | None:
        return next((rule for rule, terms in ASK_RULES.items() if term in terms), None)


class WeatherThresholds(BaseModel):
    rain_probability: int = 60
    rain_mm_per_hour: float = 1.0
    wind_kmh: float = 40.0
    snow_cm_per_hour: float = 2.0
    wind_chill_c: float = -25.0
    # Heat: the forecast's "feels like" temperature from this (docs/training-science.md, Heat). An outdoor session in
    # those hours goes to cooler ones or indoors; a threshold test weighs it double (`options.TEST_WEATHER`).
    heat_feels_c: float = 32.0
    rain_penalty: int = 3
    storm_penalty: int = 5
    snow_penalty: int = 6
    freezing_rain_penalty: int = 8
    heat_penalty: int = 5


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
    # Warnings on Today only (`readiness.sleep_warnings`): they change neither the scoring nor the plan.
    # A very short night: this many minutes or more under the usual, or under this many hours whatever the usual.
    very_short_night_minutes: int = Field(default=120, ge=30, le=360)
    very_short_night_hours: float = Field(default=4.0, ge=0, le=8)
    # Poor sleep quality: a Garmin sleep score (0-100) under this.
    sleep_score_low: int = Field(default=50, ge=0, le=100)
    # Usually short of sleep: the usual night is under this many hours.
    usual_sleep_low_hours: float = Field(default=6.0, ge=0, le=9)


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
    # week's hours and raises its carbohydrate targets a little.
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


class RunLimit(BaseModel):
    """Running limited after an injury (back from injury, run-walk only). While it is set every run is easy
    run-walk (`run_minutes` running, then `walk_minutes` walking, repeated), with no run test and no race-pace or
    hard run, and no run longer than the longest run, which grows by `RUN_LIMIT_GROWTH` a week from `since`
    (docs/training-science.md, "Returning to running")."""

    # The longest run the athlete can do now, in minutes.
    longest_minutes: int = Field(default=20, ge=5, le=120)
    run_minutes: int = Field(default=4, ge=1, le=30)
    # 0: runs without walk breaks, still easy and capped.
    walk_minutes: int = Field(default=1, ge=0, le=10)
    # The day the longest run was set: the cap grows week by week from here.
    since: date

    def longest(self, on: date) -> int:
        """The longest run in minutes in the week of ``on``: `longest_minutes`, then about 10% more each week."""
        weeks = max(0, (on - self.since).days // 7)
        return int(self.longest_minutes * RUN_LIMIT_GROWTH**weeks)


# How much the longest run grows each week while running is limited (docs/training-science.md).
RUN_LIMIT_GROWTH = 1.10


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


KG_PER_LB = 0.45359237

# Rides go outdoors by default from May to October north of the equator, October to April south of it (the range
# wraps around the new year, `Settings.ride_outdoors`): the warmer, lighter half of the year where the athlete is.
NORTH_RIDE_MONTHS = (5, 10)
SOUTH_RIDE_MONTHS = (10, 4)


def outdoor_months_for(location: Location | None) -> tuple[int, int]:
    """The default outdoor riding months for a place: by its hemisphere, the north's without one."""
    return SOUTH_RIDE_MONTHS if location is not None and location.latitude < 0 else NORTH_RIDE_MONTHS


# When open water is swum by default: June to September north of the equator, December to March south of it, the
# months lakes and seas are usually warmest (docs/training-science.md, "Open-water swims"; the athlete sets their own).
NORTH_SWIM_MONTHS = (6, 9)
SOUTH_SWIM_MONTHS = (12, 3)


def in_months(months: tuple[int, int], month: int) -> bool:
    """Whether a month is in a season, which may wrap around the new year (October to April)."""
    first, last = months
    return first <= month <= last if first <= last else month >= first or month <= last


class OpenWater(BaseModel):
    """The season and the weather limits of open-water swims (`open_water.py`). The hours and the trip are the
    facility's (`Facility.OPEN_WATER`); without hours there is no open water in the plan."""

    # First and last month (1 = January); None: by hemisphere (`Settings.open_water_months`).
    months: tuple[int, int] | None = None
    # A forecast hour with this wind or more, or that feels colder than this, sends the swim to the pool. Judgment,
    # not a safety line: the athlete's own water decides (docs/training-science.md).
    wind_kmh: float = Field(default=25, ge=5, le=60)
    feels_c: float = Field(default=10, ge=-10, le=30)

    @field_validator("months")
    @classmethod
    def _real_months(cls, value: tuple[int, int] | None) -> tuple[int, int] | None:
        if value is not None and not all(1 <= m <= 12 for m in value):
            raise ValueError("A month is 1 (January) to 12 (December).")
        return value


def default_activities() -> list[OtherActivity]:
    return [
        OtherActivity(
            id=LEGACY_HOCKEY["game"],
            name="Hockey game",
            intensity=ActivityIntensity.HARD,
            legs=True,
            minutes=75,
            times=[ActivityTime(weekday=3, start=time(17))],
        ),
        OtherActivity(
            id=LEGACY_HOCKEY["practice"],
            name="Hockey practice",
            intensity=ActivityIntensity.MODERATE,
            legs=True,
            minutes=75,
            times=[ActivityTime(weekday=1, start=time(17))],
        ),
    ]


class PlaceUse(StrEnum):
    """What happens at a saved place unless the athlete picks another for a session (`places.use_of`)."""

    POOL = "pool"
    GYM = "gym"
    TRACK = "track"
    HOME = "home"
    RIDE = "ride"
    RUN = "run"
    OPEN_WATER = "open_water"


PLACE_USE_LABELS = {
    PlaceUse.POOL: "Pool sessions",
    PlaceUse.GYM: "Gym sessions",
    PlaceUse.TRACK: "Indoor track",
    PlaceUse.HOME: "Training at home",
    PlaceUse.RIDE: "Outdoor rides",
    PlaceUse.RUN: "Outdoor runs",
    PlaceUse.OPEN_WATER: "Open-water swims",
}


class SavedPlace(BaseModel):
    """A place the athlete trains at ("Work gym"), with the address their calendar shows. Only a label: hours and
    travel are the facility's."""

    id: str = Field(default_factory=lambda: uuid4().hex[:12], min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    address: str = Field(default="", max_length=200)
    usual_for: list[PlaceUse] = Field(default_factory=list)

    @property
    def text(self) -> str:
        """ "Work gym, 12 Example Street": the calendar event's location."""
        return f"{self.name}, {self.address}" if self.address else self.name


class LegCourse(BaseModel):
    """The bike or run leg's hills, for the race estimate (`course.py`): its climbing as typed, or the slopes read from
    a GPX file (only those, never where the course goes)."""

    climb_m: float = Field(default=0, ge=0, le=10000)
    # From a file: each grade (rise over distance) and its share of the distance, and how long the file's course is.
    slopes: list[tuple[float, float]] = Field(default_factory=list, max_length=100)
    file_km: float | None = Field(default=None, gt=0)


class RaceCourse(BaseModel):
    """The race's course and the weather to expect there, all optional: what isn't given changes nothing in the race
    estimate (`races.estimate`)."""

    bike: LegCourse | None = None
    run: LegCourse | None = None
    # Where the race is, resolved like `Location`: its forecast replaces the typical weather close to race day
    # (`race_forecast.py`).
    place: Location | None = None
    # Typical for the place and date, in the race's hours.
    temperature_c: float | None = Field(default=None, ge=-20, le=50)
    humidity_percent: float | None = Field(default=None, ge=0, le=100)
    wind_kmh: float | None = Field(default=None, ge=0, le=100)


class FinishedWeek(BaseModel):
    """A week that was over when the plan last changed, kept as it was planned.

    Changing the start or race date re-plans from the current week; finished weeks keep their
    phase, target hours and recovery flag (see `plan.keep_finished_weeks`).
    """

    start: date  # Monday
    phase: str
    hours: float
    recovery: bool = False
    # Its days in the plan: fewer than 7 in a first week that started after its Monday, whose hours stand for a whole
    # week of `hours * 7 / days` where the plan ramps on from it.
    days: int = Field(default=7, ge=1, le=7)
    # Its hours without the days off ill or injured, when it had some (`sessions.Week.sized`).
    sized: float | None = None
    # The hours it gave up while running built up again (`sessions.Week.run_held`): the plan ramps on from it with them.
    # Left out of the JSON at 0, so the weeks stored before it are written as they were.
    run_held: float = Field(default=0, ge=0, exclude_if=lambda hours: not hours)
    # The sport that had priority that week, with its points (`sessions.Week.priority`).
    priority: Literal["swim", "bike", "run"] | None = Field(default=None, exclude_if=lambda sport: sport is None)
    priority_points: float = Field(default=0, ge=0, exclude_if=lambda points: not points)
    # Running was limited after an injury then (`Settings.run_limit`): a hold on running that fell behind waited for it
    # to end, and goes on after it. Left out of the JSON when it wasn't.
    run_limited: bool = Field(default=False, exclude_if=lambda limited: not limited)


class RunResume(BaseModel):
    """Running fell behind its plan (`service.resume_running`): from the week ``start`` on, the plan's running goes on
    from what the athlete ran, not from what was planned (`plan.season`)."""

    start: date  # Monday
    # The hours a week it goes on from: what the athlete ran (``ran``), at least one short run.
    hours: float = Field(ge=0, le=60)
    # The hours a week the athlete ran, on average over the last ``weeks`` finished weeks that count.
    ran: float = Field(ge=0, le=60)
    weeks: int = Field(ge=1, le=12)
    # The day the athlete undid it: it changes nothing, and stays so the rule doesn't act again on weeks before then.
    undone: date | None = None


# The most weeks one sport can have priority for (`SportPriority`).
PRIORITY_WEEKS_MOST = 8


class SportPriority(BaseModel):
    """One sport gets a little more of the week from the week ``start`` on, for ``weeks`` weeks, out of the other
    sports' time (`races.PRIORITY_POINTS`, `plan.season`). It ends by itself."""

    sport: Literal["swim", "bike", "run"]
    start: date  # Monday
    weeks: int = Field(ge=1, le=PRIORITY_WEEKS_MOST)
    # The day the athlete ended it early: that week and the ones after it have the plan's own split again.
    ended: date | None = None

    @property
    def until(self) -> date:
        """The Monday it no longer holds on."""
        end = self.start + timedelta(weeks=self.weeks)
        return end if self.ended is None else min(end, self.ended - timedelta(days=self.ended.weekday()))

    def holds(self, monday: date) -> bool:
        return self.start <= monday < self.until


BREAK_SPORTS = ("swim", "bike", "run", "strength")


class BreakKind(StrEnum):
    ILL = "ill"
    INJURED = "injured"


class TrainingBreak(BaseModel):
    """Days the athlete can't train, ill or injured (`breaks.py`): from ``start`` until the day before ``end``, the
    first day back (None while it is on). Illness takes every sport off, an injury the ones it names."""

    id: str = Field(default_factory=lambda: secrets.token_hex(6))
    kind: BreakKind
    start: date
    end: date | None = None
    # The day the athlete said so. What was planned from a first day back already past until then stays off.
    said: date | None = None
    # While it is on: the last day the plan takes off so far (`breaks.horizon`), moved on each week.
    through: date
    sports: list[str] = Field(default_factory=lambda: list(BREAK_SPORTS))

    @model_validator(mode="after")
    def _consistent(self) -> TrainingBreak:
        named = [s for s in BREAK_SPORTS if s in self.sports]
        self.sports = list(BREAK_SPORTS) if self.kind is BreakKind.ILL else named
        if not self.sports:
            raise ValueError("Pick at least one sport the injury keeps you from.")
        if self.end is not None and self.end <= self.start:
            raise ValueError("The first day back is after the first day off.")
        if self.through < self.start:
            self.through = self.start
        return self


class PostRace(BaseModel):
    """The race that ended the season before this one: the weeks after it are easy recovery weeks without tests
    (`plan.season`)."""

    race_name: str = ""
    race_date: date
    # Recovery weeks after it: 1 after a sprint or Olympic, 2 after a 70.3 or longer (`plan.recovery_weeks_after`).
    weeks: int = Field(default=1, ge=0, le=2)


class GoalType(StrEnum):
    """What a plan from a catalogue is for (`catalogue.Template.goals`)."""

    EVENT = "event"  # a race on a date
    PERFORMANCE = "performance"  # a time, or a threshold, by a date
    HABIT = "habit"  # the training itself, to an end date or open-ended


class TrainingCurve(StrEnum):
    """How fast a plan builds (docs/training-science.md, "Training curve"): the athlete's choice for each plan. What
    each changes for a plan type is with that type (`catalogue.Curve`, `running.CURVES`)."""

    GENTLE = "gentle"
    STANDARD = "standard"
    FAST = "fast"


class FtpTest(StrEnum):
    TWENTY_MINUTES = "20-minute"
    RAMP = "ramp"


class CssTest(StrEnum):
    TIME_TRIALS = "400-200"  # a 400 m and a 200 m time trial
    THIRTY_MINUTES = "30-minute"


class Equipment(BaseModel):
    """What the athlete has for each sport (docs/training-science.md, "Cycling: what Settings asks" and "Swimming:
    equipment"). A plan uses it only where its rules say, and every plan is complete without any of it, so all of it
    is off until the athlete says otherwise. The indoor trainer itself is `Settings.home_trainer`. No plan reads these
    yet: the cycling and swimming catalogues will, and their Settings page waits for its design."""

    # Cycling.
    power_meter: bool = False
    trainer_power: bool = False  # the indoor trainer measures power
    heart_rate: bool = False  # a heart rate strap or watch
    aero_bars: bool = False  # aero bars or a time trial bike
    climb: bool = False  # a climb of 5 minutes or more in reach
    ftp_test: FtpTest = FtpTest.TWENTY_MINUTES
    # Swimming. Paddles are used in sets only with ``paddle_sets`` on too.
    fins: bool = False
    snorkel: bool = False
    pull_buoy: bool = False
    paddles: bool = False
    paddle_sets: bool = False
    css_test: CssTest = CssTest.TIME_TRIALS

    @model_validator(mode="after")
    def _paddle_sets_need_paddles(self) -> Equipment:
        if self.paddle_sets and not self.paddles:
            raise ValueError("Paddles in sets need paddles.")
        if self.ftp_test is FtpTest.RAMP and not self.trainer_power:
            raise ValueError("The ramp test needs a trainer that measures power.")
        return self


class RecentRace(BaseModel):
    """A recent race or time trial: its distance and finish time. A running plan reads its paces from it when no
    threshold pace is set (`running.threshold_from`)."""

    distance_km: float = Field(gt=0, le=100)
    seconds: int = Field(ge=60, le=24 * 3600)


class RunPlan(BaseModel):
    """A running plan's template and what it asks the runner (docs/training-science.md, "Running plans";
    `running.py`). Its dates are the settings': `Settings.plan_start`, and `Settings.race_date` for its last day, the
    race's day when it ends with one (`running.settings_for` puts them together)."""

    # One of `RUN_TEMPLATES`.
    template: str
    # What it is for, or None: the template's first goal type. An event ends with a race on `Settings.race_date`; a
    # performance or a habit ends that day without one.
    goal: GoalType | None = None
    # Runs a week, or None: the template's usual (`catalogue.Template.days`).
    days: int | None = Field(default=None, ge=2, le=7)
    # The day the long run goes on (0 Monday to 6 Sunday), or None: a weekend day.
    long_run_day: int | None = Field(default=None, ge=0, le=6)
    # The race or time trial distance of a first 5 km or 10 km, or a personal best.
    distance_km: float | None = Field(default=None, gt=0, le=100)
    # Marathon: the biggest week's distance. Base building: the weekly distance to reach.
    weekly_km: float | None = Field(default=None, gt=0, le=250)
    # Start running: how many minutes the runner can run without stopping now (0: none yet).
    run_minutes: int | None = Field(default=None, ge=0, le=60)
    # Return to running: weeks without running.
    weeks_off: int | None = Field(default=None, ge=0, le=104)
    # A recent race or time trial.
    recent_race: RecentRace | None = None

    @field_validator("template")
    @classmethod
    def _known_template(cls, value: str) -> str:
        if value not in RUN_TEMPLATES:
            raise ValueError("Unknown running plan.")
        return value


class StartingVolume(BaseModel):
    """The athlete's recent training when the plan was made or its dates last changed: average weekly swim, bike and
    run hours over the last weeks of synced activities, plus other cardio at a reduced weight (`service.recent_volume`).
    The plan starts near it (`plan.season`)."""

    # Swim, bike and run hours plus `other_hours`.
    hours: float = Field(ge=0, le=60)
    weeks: int = Field(ge=1, le=12)
    # Other cardio (synced rowing, hiking or team sports, and the athlete's other activities) after its weight,
    # included in `hours`.
    other_hours: float = Field(default=0, ge=0, le=60)
    # Running alone, which the run ramp starts from. None when no runs were synced, or the figure was measured before
    # running was counted apart: the run then starts from its share of the starting hours.
    run_hours: float | None = Field(default=None, ge=0, le=60)
    # The Monday of the first week planned from it.
    before: date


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


class RacePriority(StrEnum):
    """How much a race on the way to the main one counts (`TuneUpRace`)."""

    B = "B"  # a few lighter days before it, and recovery after it
    C = "C"  # trained through


# The race distances a plan can be for: the keys of `races.REGISTRY`, which has what the plan reads for each, or
# `CUSTOM` with its own distances.
RACE_TYPES = ("sprint", "olympic", "70.3", "ironman")
CUSTOM = "custom"
# The running plans a plan can be instead (`RunPlan.template`): the keys of `running.TEMPLATES`, which has what the
# plan reads for each. A running plan's `Settings.race_type` is its template.
RUN_TEMPLATES = (
    "start-running",
    "5k-10k",
    "personal-best",
    "half-marathon",
    "marathon",
    "base-building",
    "return-to-running",
)
# What a race on the way can be: a `races.REGISTRY` triathlon, one sport, or any mix of the three.
TUNE_UP_TYPES = {
    "sprint": "Sprint triathlon",
    "olympic": "Olympic triathlon",
    "70.3": "70.3",
    "ironman": "Ironman",
    "run": "Running race",
    "bike": "Bike race or sportive",
    "swim": "Swim",
    "custom": "Custom",
}


class TuneUpRace(BaseModel):
    """A race on the way to the season's main one (`tune_ups.py`)."""

    id: str = Field(default_factory=lambda: uuid4().hex[:12], min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    day: date
    start: time = time(8)
    # A key of `TUNE_UP_TYPES`; ``legs_km`` (sport value to km) for one that isn't a set distance.
    type: str = "sprint"
    legs_km: dict[str, float] = Field(default_factory=dict)
    priority: RacePriority = RacePriority.C
    # How long the athlete expects it to take; None: estimated (`tune_ups.minutes`).
    minutes: int | None = Field(default=None, ge=10, le=24 * 60)

    @model_validator(mode="after")
    def _has_distances(self) -> TuneUpRace:
        if self.type not in TUNE_UP_TYPES:
            raise ValueError(f"Unknown kind of race: {self.type}")
        if any(sport not in SPORTS or not 0 < km <= 1000 for sport, km in self.legs_km.items()):
            raise ValueError("Each distance must be more than 0.")
        if self.type in SPORTS and set(self.legs_km) != {self.type}:
            raise ValueError("Write how far the race is.")
        if self.type == "custom" and not self.legs_km:
            raise ValueError("Write at least one distance.")
        return self


class Settings(BaseModel):
    race_name: str = "Half Ironman"
    # Race day. A running plan without a race (`RunPlan.goal`) ends on this day.
    race_date: date = date(2027, 6, 20)
    # A key of `races.REGISTRY`, or "custom" with `custom_legs_km` (sport value to km); a running plan's template.
    race_type: str = "70.3"
    # A running plan's template and inputs, or None for a triathlon (`RunPlan`).
    run_plan: RunPlan | None = None
    # How fast the plan builds. Running plans read it (`running.CURVES`); the triathlon builds at Standard whatever
    # it says, until it adopts the curve.
    training_curve: TrainingCurve = TrainingCurve.STANDARD
    # The most this plan's biggest week may hold, in hours, when it shares the athlete's weekly hours with the plans
    # that come before it (`plans.settings_of`, docs/training-science.md, "Several plans"); None for a plan alone and
    # for the primary plan. Never stored: it follows the other plans.
    hours_left: float | None = Field(default=None, ge=0, le=30)
    custom_legs_km: dict[str, float] = Field(default_factory=lambda: {"swim": 1.9, "bike": 90.0, "run": 21.1})
    # Other races on the way to it, by date (`tune_ups.py`).
    tune_ups: list[TuneUpRace] = Field(default_factory=list)
    # Optional goal finish time, in seconds.
    goal_seconds: int | None = Field(default=None, ge=60, le=24 * 3600)
    # The course's hills and the expected weather, or None: flat, calm and cool (`RaceCourse`).
    course: RaceCourse | None = None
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
    # The training windows of a usual week; each week can change a day's windows (`planner.WeekEdits.windows`).
    routine: Routine = Field(default_factory=default_routine)
    # Minutes between two sessions, or a session and an other activity, in one window.
    changeover_minutes: int = Field(default=10, ge=0, le=60)
    # When each place is open. A pool, gym or track session fits inside the opening hours and its window.
    facilities: dict[Facility, FacilityHours] = Field(default_factory=default_facilities)
    activities: list[OtherActivity] = Field(default_factory=default_activities)
    # Strength sessions in a full week; the phases lower it (see `plan._strength`).
    strength_sessions: int = Field(default=3, ge=0, le=6)
    strength_split: StrengthSplit = StrengthSplit.FULL_BODY
    # The athlete's usual strength session, in minutes; None: by phase (`plan.strength_minutes`).
    strength_minutes: int | None = Field(default=None, ge=STRENGTH_MINUTES[0], le=STRENGTH_MINUTES[1])
    # A fixed strength program (a coach's, a class): the app never switches a session to other muscles on a
    # threshold test's day; it moves the session or drops it instead (`planner.strength_versions`).
    strength_fixed: bool = False
    # Rides default to indoors outside these months (1 = January). They follow the hemisphere when the place is set,
    # unless the athlete changed them (`outdoor_months_for`).
    outdoor_ride_months: tuple[int, int] = NORTH_RIDE_MONTHS
    # Home equipment. With a trainer, rides can go indoors in any slot; without one they need a gym with indoor
    # bikes, and winter rides with neither go outdoors under the weather rules. With a treadmill, runs can go indoors
    # in any slot; without one they need an indoor track or a gym with treadmills.
    home_trainer: bool = True
    home_treadmill: bool = False
    # What the athlete has for each sport beside that (`Equipment`).
    equipment: Equipment = Field(default_factory=Equipment)
    # What the gym has for indoor rides and runs: never assumed (MAZ-465), so a ride outside the home training hours
    # doesn't go to a gym with no bike for it. The indoor track is a place to run whatever these say.
    gym_bikes: bool = False
    gym_treadmills: bool = False
    # When the trainer and treadmill at home can be used, for quiet hours in an apartment: a session on them starts
    # and ends inside these hours. A day group with no hours: any time (`home_on`). Days away aren't affected.
    home_hours: FacilityHours = Field(default_factory=FacilityHours)
    # The time to get from home to each place, one way, in minutes; a place not named is next door (0). Two sessions
    # in a window at different places leave the trip between them (via home) plus the changeover, and a session at a
    # place leaves the trip there after its window opens and home before it closes (`venues.session_place`).
    travel_minutes: dict[Facility, int] = Field(default_factory=dict)
    # Places in one building (a pool and a gym at one sports centre): going between them takes only the changeover.
    same_building: list[tuple[Facility, Facility]] = Field(default_factory=list)
    # Open water to swim in (`Facility.OPEN_WATER` has its hours): its season and weather limits.
    open_water: OpenWater = Field(default_factory=OpenWater)
    # The pool's length, in metres or yards: swims are written in whole lengths of it, and shown in its unit. The CSS
    # stays per 100 m (`pool.Pool`).
    pool: Pool = Field(default_factory=Pool)
    # Running limited after an injury, or None (`RunLimit`).
    # Where the athlete trains, by name, for the pages and the calendar (`places.saved_place`).
    saved_places: list[SavedPlace] = Field(default_factory=list)
    run_limit: RunLimit | None = None
    # Running or riding to work, or None (`Commute`).
    commute: Commute | None = None
    # Other activities count.
    max_sessions_per_day: int = Field(default=3, ge=1, le=4)
    penalties: Penalties = Field(default_factory=Penalties)
    # Which rules ask the athlete (Your call) and which stay automatic (`AskRules`).
    ask: AskRules = Field(default_factory=AskRules)
    weather: WeatherThresholds = Field(default_factory=WeatherThresholds)
    readiness: ReadinessThresholds = Field(default_factory=ReadinessThresholds)
    adaptation: AdaptationThresholds = Field(default_factory=AdaptationThresholds)
    # The athlete's time zone (IANA name). Background jobs run at times of day in this zone.
    timezone: str = "UTC"
    # Display units. Everything is stored in metric (weather thresholds included) and converted for display.
    distance_unit: DistanceUnit = DistanceUnit.KM
    temperature_unit: TemperatureUnit = TemperatureUnit.CELSIUS
    # Not offered until weeks can start on Sunday: every page and the plan run Monday to Sunday. Kept so a value saved
    # earlier stays.
    week_start: WeekStart = WeekStart.MONDAY
    # Resolved from the place name the athlete types; None until they set one.
    location: Location | None = None
    # Easy and long runs (and run-walk, and an endurance brick's run off the bike) can be outdoors after sunset or
    # before sunrise, with lights, at no cost; off, they keep to daylight like every outdoor session. Fast running
    # stays in daylight or indoors either way (`workouts.fast_running`, docs/training-science.md, "Running in the
    # dark"). Rides aren't changed.
    easy_runs_after_dark: bool = False
    # Streets behind a finished workout's route (`route.py`): the browser then loads map pictures from a map service,
    # which sees roughly where the athlete trains and their IP address. Off, the app draws the route and asks no one.
    route_streets: bool = False
    # Planner details (`planner_details.py`): each solve keeps why it put every session where it did and what else it
    # weighed, shown from the Week page's week menu. Off: no solve spends the time on it.
    show_planner_details: bool = False
    # Used when no data source sends a weight.
    body_weight_kg: float | None = Field(default=None, ge=20, le=300)
    # Optional, for energy availability on the Nutrition page (per kg of fat-free mass).
    body_fat_percent: float | None = Field(default=None, ge=3, le=60)
    # Optional, for a personal fluid target during sessions.
    sweat_test: SweatTest | None = None
    # Weeks that were over when the plan last changed, kept as they were, oldest first.
    finished_weeks: list[FinishedWeek] = Field(default_factory=list)
    # Where running went on from what was done after it fell behind, oldest first. Left out of the JSON while there is
    # none, so settings and plans stored before it are written as they were.
    run_resumes: list[RunResume] = Field(default_factory=list, exclude_if=lambda found: not found)
    # One sport's priority for a few weeks (`service.set_priority`), oldest first; also left out while there is none.
    priorities: list[SportPriority] = Field(default_factory=list, exclude_if=lambda found: not found)
    # Days off ill or injured, oldest first (`breaks.py`).
    breaks: list[TrainingBreak] = Field(default_factory=list)
    # The race the season before this one ended with, when this season follows it (`service.next_season`): the
    # season's first weeks are recovery after it.
    post_race: PostRace | None = None
    # Recent training when the plan was made or its dates changed; None without synced history (`service`).
    starting_volume: StartingVolume | None = None
    # The athlete's own starting figure in hours a week, for someone fitter than their synced history shows. The plan
    # starts from it instead of `starting_volume`.
    starting_hours_override: float | None = Field(default=None, ge=0, le=40)
    # Thresholds from the athlete's tests, all optional (see `zones.py` and `load.py`). Paces are stored in
    # seconds per km and per 100 m whatever the display units.
    ftp_w: int | None = Field(default=None, ge=50, le=700)
    threshold_hr: int | None = Field(default=None, ge=80, le=230)
    run_threshold_s_per_km: int | None = Field(default=None, ge=120, le=720)
    swim_css_s_per_100m: int | None = Field(default=None, ge=50, le=300)
    # The day each threshold last changed, by its field's name (`THRESHOLDS`); one never dated has none.
    threshold_dates: dict[str, date] = Field(default_factory=dict)
    # The latest of them. What reads a threshold's date reads its own, above: this one is only for settings saved
    # before each had one (`_date_thresholds`).
    thresholds_updated: date | None = None
    # Every day the swim, bike or run threshold changed, oldest first (see `threshold_records`).
    threshold_history: list[ThresholdRecord] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_home_hours(cls, data):
        # Home training hours saved with every day of a group listed and none of them with hours: nothing was set
        # for that group, so it is any time, not closed (MAZ-465). A group with some days named keeps the others
        # closed, as the athlete wrote it.
        if not isinstance(data, dict) or not isinstance(data.get("home_hours"), dict):
            return data
        hours = data["home_hours"]
        days = hours.get("days")
        if not isinstance(days, dict) or not days:
            return data
        days = {int(d): r for d, r in days.items()}
        for group in (WEEKDAYS, WEEKENDS):
            if any(d in days for d in group) and not any(days.get(d) for d in group):
                days = {d: r for d, r in days.items() if d not in group}
        return {**data, "home_hours": {**hours, "days": days}}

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
    def _migrate_slots(cls, data):
        # Settings saved before training windows had three fixed slots per day, each with its free minutes,
        # and the slots' clock times. Before opening hours, they also ticked pool, gym and track per slot.
        if not isinstance(data, dict) or ("slots" not in data and "slot_times" not in data):
            return data
        data = dict(data)
        times = legacy_slot_times(data.pop("slot_times", None))
        slots = data.pop("slots", None)
        if slots is not None and "facilities" not in data:
            data["facilities"] = facilities_from_slot_flags(slots, times)
        if slots is not None and "routine" not in data:
            data["routine"] = routine_from_slots(slots, times)
        if "hockey" in data and "activities" not in data:
            hockey = data.pop("hockey")
            data["activities"] = legacy_hockey_activities(hockey if isinstance(hockey, list) else [])
        activities = []
        for a in data.get("activities") or []:
            if isinstance(a, dict):
                a = {**a, "times": [_time_from_slot(t, times) for t in a.get("times", [])]}
            activities.append(a)
        if "activities" in data:
            data["activities"] = activities
        return data

    @model_validator(mode="after")
    def _date_thresholds(self) -> Settings:
        # Settings saved when the thresholds shared one date: each sport's comes from the history, which starts from
        # the shared date when it wasn't kept yet. Threshold heart rate isn't in the history.
        if not self.threshold_dates:
            self.threshold_history = threshold_records(self)
            self.threshold_dates = _dates_from(self.threshold_history)
            if self.threshold_hr and self.thresholds_updated is not None:
                self.threshold_dates["threshold_hr"] = self.thresholds_updated
        return self

    def windows(self, day: int) -> list[Window]:
        """The day's windows in a usual week, in order."""
        return self.routine.on(day)

    def open_ranges(self, day: int, span: TimeRange, place: Facility) -> list[TimeRange]:
        """When a place is open inside ``span`` on a weekday: a session there fits inside one of these."""
        hours = self.facilities.get(place)
        if hours is None:
            return []
        out = []
        for r in hours.on(day):
            start, end = max(r.start, span.start), min(r.end, span.end)
            if end > start:
                out.append(TimeRange(start=start, end=end))
        return out

    def travel_to(self, place: Facility | None) -> int:
        """Minutes from home to ``place``, one way; 0 at home or for a place with no travel time set."""
        return self.travel_minutes.get(place, 0) if place is not None else 0

    def building(self, place: Facility | None) -> Facility | None:
        """The building ``place`` is in, named by its first place (`Facility` order) of the places in it
        (`same_building`); None at home."""
        if place is None:
            return None
        group = {place}
        grew = True
        while grew:
            more = {b for a, b in self.same_building if a in group} | {a for a, b in self.same_building if b in group}
            grew = not more <= group
            group |= more
        return min(group, key=list(Facility).index)

    @field_validator("travel_minutes")
    @classmethod
    def _travel_range(cls, v: dict[Facility, int]) -> dict[Facility, int]:
        for place, minutes in v.items():
            if not 0 <= minutes <= MOST_TRAVEL:
                raise ValueError(f"{FACILITY_LABELS[place]}: travel from home is 0 to {MOST_TRAVEL} minutes")
        return {place: minutes for place, minutes in v.items() if minutes}

    @property
    def travels(self) -> bool:
        """Whether any place takes time to get to: without, sessions are planned as if everything were next door."""
        return any(m > 0 for m in self.travel_minutes.values())

    @property
    def has_gym(self) -> bool:
        """Whether there is a gym at all. Without one, strength is body weight at home."""
        hours = self.facilities.get(Facility.GYM)
        return hours is not None and hours.used

    def home_on(self, day: int) -> list[TimeRange] | None:
        """When the trainer and treadmill at home can be used on a weekday; None: any time."""
        hours = self.home_hours
        if day in hours.days:
            return hours.days[day]
        return hours.on(day) or None

    def home_ranges(self, day: int, span: TimeRange) -> list[TimeRange]:
        """When the home trainer and treadmill can be used inside ``span`` on a weekday."""
        hours = self.home_on(day)
        if hours is None:
            return [span]
        out = []
        for r in hours:
            start, end = max(r.start, span.start), min(r.end, span.end)
            if end > start:
                out.append(TimeRange(start=start, end=end))
        return out

    def open_minutes(self, day: int, span: TimeRange, place: Facility) -> int:
        """The longest stretch a place is open inside ``span`` on a weekday, in minutes (0: closed)."""
        return max((r.minutes for r in self.open_ranges(day, span, place)), default=0)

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

    @field_validator("tune_ups")
    @classmethod
    def _one_race_a_day(cls, value: list[TuneUpRace]) -> list[TuneUpRace]:
        if len({r.id for r in value}) != len(value):
            raise ValueError("Two races share an id.")
        if len({r.day for r in value}) != len(value):
            raise ValueError("Two races are on the same day.")
        return sorted(value, key=lambda r: r.day)

    def activity(self, activity_id: str) -> OtherActivity | None:
        return next((a for a in self.activities if a.id == activity_id), None)

    @field_validator("race_type")
    @classmethod
    def _known_race_type(cls, value: str) -> str:
        if value != CUSTOM and value not in RACE_TYPES and value not in RUN_TEMPLATES:
            raise ValueError(f"Unknown race distance: {value}")
        return value

    @model_validator(mode="after")
    def _running_plan(self) -> Settings:
        """A running template is the race type of a running plan, and a running plan's race type is its template."""
        if self.run_plan is None and self.race_type in RUN_TEMPLATES:
            raise ValueError(f"Unknown race distance: {self.race_type}")
        if self.run_plan is not None and self.race_type != self.run_plan.template:
            raise ValueError("A running plan's race type is its template.")
        return self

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

    @property
    def miles(self) -> bool:
        return self.distance_unit is DistanceUnit.MILES

    @property
    def weight_unit(self) -> str:
        """Body weight follows the distance unit: pounds with miles, else kilograms. Stored in kilograms."""
        return "lb" if self.miles else "kg"

    def weight_shown(self, kg: float) -> float:
        """A weight in kilograms, in the athlete's unit (one decimal)."""
        return round(kg / KG_PER_LB, 1) if self.miles else round(kg, 1)

    def weight_stored(self, shown: float) -> float:
        """A weight typed in the athlete's unit, in kilograms."""
        return round(shown * KG_PER_LB, 2) if self.miles else shown

    def distance_unit_word(self) -> str:
        return "mi" if self.miles else "km"

    def ride_outdoors(self, month: int) -> bool:
        return in_months(self.outdoor_ride_months, month)

    @property
    def has_open_water(self) -> bool:
        """Whether the athlete gave open water any hours."""
        hours = self.facilities.get(Facility.OPEN_WATER)
        return hours is not None and hours.used

    @property
    def open_water_months(self) -> tuple[int, int]:
        """The first and last month open water is swum: the athlete's, else by hemisphere."""
        if self.open_water.months is not None:
            return self.open_water.months
        south = self.location is not None and self.location.latitude < 0
        return SOUTH_SWIM_MONTHS if south else NORTH_SWIM_MONTHS


# The thresholds: the swim, bike and run ones, kept in `Settings.threshold_history`, and threshold heart rate.
# Settings fields added since drafts kept a basis (`draft.basis`, a hash of the settings among others): one that still
# says nothing (its default) is left out of it, so a draft open during an upgrade is not solved again for a field
# nobody set. A new field goes here.
ADDED_SINCE_DRAFTS = ("run_plan", "training_curve", "hours_left", "equipment", "run_resumes", "priorities")


def basis_json(settings: Settings) -> str:
    """The settings as a draft's basis reads them: their JSON, without the `ADDED_SINCE_DRAFTS` at their defaults."""
    fields = type(settings).model_fields
    quiet = {
        name
        for name in ADDED_SINCE_DRAFTS
        if getattr(settings, name) == fields[name].get_default(call_default_factory=True)
    }
    return settings.model_dump_json(exclude=quiet)


RECORDED_THRESHOLDS = ("ftp_w", "run_threshold_s_per_km", "swim_css_s_per_100m")
THRESHOLDS = (*RECORDED_THRESHOLDS, "threshold_hr")


def threshold_update(current: Settings, values: dict, today: date) -> dict:
    """What setting the thresholds in ``values`` also changes: the dates of those that differ from now, and the
    history when a swim, bike or run one does. Empty when none differs."""
    changed = [k for k in THRESHOLDS if k in values and values[k] != getattr(current, k)]
    if not changed:
        return {}
    dates = current.threshold_dates | dict.fromkeys(changed, today)
    out = {"threshold_dates": dates, "thresholds_updated": today}
    if any(k in RECORDED_THRESHOLDS for k in changed):
        record = current_record(current.model_copy(update={k: values[k] for k in changed}), today)
        kept = [r for r in threshold_records(current) if r.day != today]
        out["threshold_history"] = kept + ([record] if record is not None else [])
    return out


def _dates_from(records: list[ThresholdRecord]) -> dict[str, date]:
    """The day each swim, bike and run threshold last changed, from the history."""
    dates, before = {}, None
    for r in records:
        changed = [k for k in RECORDED_THRESHOLDS if getattr(r, k) != getattr(before, k, None)]
        # A day that changed nothing had a threshold set and put back. Which one isn't known, so it counts for all.
        for k in changed or [k for k in RECORDED_THRESHOLDS if getattr(r, k)]:
            dates[k] = r.day
        before = r
    return dates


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
