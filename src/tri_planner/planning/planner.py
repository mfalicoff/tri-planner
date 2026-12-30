"""Builds a week's solver request from settings, the week's own edits and the week before.

- **Today** (`opens_at`): a session already started stays and nothing new starts before now, unless the athlete moved
  it, not done, to a place still ahead (`_pin_ahead`).
- **Days away from home**, for one week (`Away`): what is there, the place's time zone, and the other activities it
  takes off unless kept; the clock the athlete lives on now (`zone_now`: a trip's while there); and the versions of
  sessions for them (`away_swaps`).
- **Versions**: each session's workout version for the week (`variant_of`), and strength's for a threshold test, upper
  body and core or lower body and core (`strength_versions`).
- **Other activities that count as a sport** (a club ride, a swim squad) take the place of the planned session of that
  sport they are closest to (`count_activities`). What was done or over when a week's races or those activities last
  changed stays as it was (`Raced`, kept in `Schedule.raced`, chosen again only when `race_key` changes).
- **Several plans**: `plan_week` solves one plan's week; with ``several`` (`Several`, `several_plans.plan_weeks`) it
  solves every plan's sessions at once, the other plans' joining this one's where the week is put together.
"""

from __future__ import annotations

import hashlib
import math
import secrets
import zlib
from collections.abc import Callable, Collection
from dataclasses import replace
from datetime import date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from pydantic import BaseModel, Field, field_validator, model_validator

from ..core import breaks
from ..core.settings import (
    BREAK_SPORTS,
    DAY_FULL,
    DAY_NAMES,
    FACILITY_LABELS,
    LEGACY_HOCKEY,
    ActivityIntensity,
    ActivitySport,
    Facility,
    FacilityHours,
    Settings,
    SlotName,
    TimeRange,
    TrainingBreak,
    Window,
    check_windows,
    default_slot_times,
    merge_ranges,
    window_at,
)
from ..core.wording import format_clock
from . import (
    calendars,
    decisions,
    open_water,
    tune_up_week,
    tune_ups,
)
from .activity import local_day
from .actuals import WeekActuals
from .added import Added
from .added import event as added_event
from .conditions import describe_commute_off, describe_move
from .easier import _eased, _least, _sports_of, _without, easy_version
from .options import GRID, leg_penalty, span_penalty
from .plan import season, sessions_for
from .races import (
    BODY_WEIGHT,
    TEST_MINUTES,
    body_weight,
    has_race,
    home_versions,
    race_type,
    test_name,
)
from .sessions import (
    LOWER_AND_CORE,
    OPEN_WATER_SWIM,
    STRENGTH_PREFIX,
    UPPER_AND_CORE,
    Intensity,
    Phase,
    Session,
    Sport,
    Week,
    without_no_day,
)
from .solver import solve
from .trade_offs import explain
from .venues import closed, indoor_place, session_ranges
from .week_rules import break_refusal, hard_effort, leg_lift
from .week_types import (
    LEG_SETS,
    LEGACY_WINDOW_NAMES,
    DayBefore,
    FixedEvent,
    FixedKind,
    Leg,
    Pin,
    Placement,
    Schedule,
    ScheduleRequest,
    minute_of,
    morning_after,
    version_of,
)
from .workouts import variant_count


def _from_slot(data, *, window: str | None = "window", end: str | None = None):
    """Read a week edit saved in a slot before training windows: the slot's window name and hours."""
    if not isinstance(data, dict) or data.get("slot") is None:
        if isinstance(data, dict) and "slot" in data:
            data = {k: v for k, v in data.items() if k != "slot"}
        return data
    data = dict(data)
    slot = SlotName(data.pop("slot"))
    hours = default_slot_times()[slot]
    data.setdefault("start", hours.start)
    if window:
        data.setdefault(window, LEGACY_WINDOW_NAMES[slot])
    if end:
        data.setdefault(end, hours.end)
    return data


class BlockedTime(BaseModel):
    """Time blocked on one day of one week: nothing is placed from ``start`` to ``end``."""

    weekday: int = Field(ge=0, le=6)
    start: time
    end: time

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data):
        return _from_slot(data, window=None, end="end")

    @model_validator(mode="after")
    def _ends_after_start(self) -> BlockedTime:
        if self.end <= self.start:
            raise ValueError("Blocked time has to end after it starts.")
        return self

    @property
    def minutes(self) -> int:
        return minute_of(self.end) - minute_of(self.start)


class Occurrence(BaseModel):
    """One time an other activity happens in a week."""

    activity: str
    weekday: int = Field(ge=0, le=6)
    start: time
    # The activity's usual length when not set.
    minutes: int | None = Field(default=None, ge=15, le=600)

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data):
        return _from_slot(data, window=None)

    def same_time(self, other: Occurrence) -> bool:
        return (self.activity, self.weekday, self.start) == (other.activity, other.weekday, other.start)


class Rule(StrEnum):
    """The rules that change the plan (`adaptation.py`)."""

    MISSED = "missed"
    READINESS = "readiness"
    FATIGUE = "fatigue"
    RAMP = "ramp"
    FUELLING = "fuelling"
    STEP_UP = "step-up"  # a longer hard set the athlete took on when theirs felt easy (`step_up.py`)
    PACES = "paces"  # a threshold test the athlete asked for when a new threshold was suggested (`pace_check.py`)


class ChangeKind(StrEnum):
    EASIER = "easier"  # a hard session became its easy version
    RETRY = "retry"  # a missed session goes back into the open days
    HOURS = "hours"  # the week's hours are capped
    POSTPONE = "postpone"  # a threshold test on a low-readiness day goes to a later day of its week
    # A test postponed past the end of last week, or one the athlete asked for, takes the place of this week's hard
    # session of its sport.
    TEST = "test"
    HARDER = "harder"  # a hard session gets more work at the same intensity, and the minutes it takes


class Change(BaseModel):
    """A change a rule made to one week, with its reason. Undone changes stay, so the rule doesn't act again."""

    rule: Rule
    kind: ChangeKind
    reason: str
    # EASIER and RETRY: the session, and where it was (day, window, start time, indoors) when the rule acted.
    session: str | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    window: str | None = None
    start: time | None = None
    indoor: bool | None = None
    # What the session was: "sweet-spot intervals (75 min, hard)".
    was: str | None = None
    # HOURS: the most hours the week may hold, the running it holds back counted (`adjusted_week`). With `carbs`, the
    # week's carbohydrate targets are raised a little
    # (`nutrition.raised_carbs`).
    hours: float | None = None
    carbs: bool = False
    # HARDER: the minutes the session gets longer by.
    extra: int = Field(default=0, ge=0, le=30)
    # TEST: the sport whose test came from last week ("run").
    sport: str | None = None
    undone: bool = False

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data):
        return _from_slot(data)

    @property
    def pin(self) -> Pin | None:
        if self.weekday is None or self.window is None or self.start is None:
            return None
        return Pin(self.weekday, self.window, self.start, None, bool(self.indoor))

    @property
    def key(self) -> str:
        if self.kind is ChangeKind.POSTPONE:
            # A test postponed again (still low readiness on its new day) is a change of its own.
            return f"{self.rule.value}-{self.session}-{self.weekday}"
        if self.kind is ChangeKind.TEST:
            return f"{self.rule.value}-test-{self.sport}"
        return f"{self.rule.value}-{self.session}" if self.session else self.rule.value


class Keep(BaseModel):
    """Undo of a change the app made: the session stays in this window at this time, as it was, through every
    re-solve."""

    session: str
    weekday: int = Field(ge=0, le=6)
    window: str
    start: time
    indoor: bool
    # The commute legs it was done on, if any (`window` and `start` are then the rest in a window).
    legs: list[Leg] = Field(default_factory=list)
    # Put back with Undo of a weather move: the athlete keeps it there whatever the forecast, so the evening re-plan
    # leaves it. Any other kept session (a draft move applied, a missed session put back) the re-plan takes indoors
    # at its day and time when the forecast forces it (`service.weather_replan`).
    weather_ok: bool = False
    # The version it was kept as (`week_types.version_of`): body weight on a day away, other muscles by a test.
    version: str = ""

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data):
        return _from_slot(data)

    @property
    def pin(self) -> Pin:
        return Pin(self.weekday, self.window, self.start, None, self.indoor, tuple(self.legs), version=self.version)

    @classmethod
    def of(cls, p: Placement) -> Keep:
        """Keep a session where it is placed, commute legs included."""
        return cls(
            session=p.session.id,
            weekday=p.day,
            window=p.window,
            start=p.start,
            indoor=p.indoor,
            legs=p.legs,
            version=version_of(p.session),
        )


class DraftMove(BaseModel):
    """One move the athlete made in a draft week: a session, or an other activity, put in a day's window at a start
    time. Moving the same thing again replaces its move, so ``from_*`` stays where it was in the week."""

    session: str | None = None
    # An other activity as it is in the week (`occurrences_for`); moving it changes it for this week only.
    activity: Occurrence | None = None
    weekday: int = Field(ge=0, le=6)
    window: str
    start: time
    from_weekday: int = Field(ge=0, le=6)
    from_start: time
    # A swap: the session this one traded places with (each of the two moves names the other).
    swap: str | None = None
    # Put at a time the athlete chose (dragged to it, or picked in Move…): the re-plan keeps that time, not only the
    # window (`Pin.exact`).
    at_time: bool = False

    @property
    def key(self) -> str:
        """ "s:bike-2" for a session, "a:hockey-game@1@19:30" for an other activity."""
        if self.activity is not None:
            return activity_key(self.activity)
        return f"s:{self.session}"

    @property
    def pin(self) -> Pin:
        return Pin(self.weekday, self.window, self.start, exact=self.at_time)


def activity_key(o: Occurrence) -> str:
    return f"a:{o.activity}@{o.weekday}@{format_clock(o.start)}"


class Draft(BaseModel):
    """A draft week (`draft.py`): the athlete's moves so far, in order. The week itself changes only on Apply."""

    moves: list[DraftMove] = Field(default_factory=list)
    # Names this draft from when it opens until it is applied or discarded, so a form from a page left open in
    # another tab can say what became of it (`draft.Stale`).
    id: str = Field(default_factory=lambda: secrets.token_hex(6))

    def move(self, key: str) -> DraftMove | None:
        return next((m for m in self.moves if m.key == key), None)


class Choice(BaseModel):
    """The athlete's answer to a decision (Your call, `decisions.py`): ``action`` is keep (it stays where it is, with
    its cost), move (to the place they picked), free (the sessions they kept in place come loose to make room for it)
    or skip (not this week). ``rules`` are the asking rules accepted with it (`settings.ASK_RULES` names): the session
    isn't asked about them again this week. Undo under "Changes the app made" takes it back.

    ``action`` rearrange is Week ⋯ → Let the planner rearrange this week (MAZ-474): every keep on a day still open came
    off (``freed``), with the answers that kept or moved a session (``restored``), which its Undo puts back.

    ``action`` skip_activity answers tired legs by skipping the other activity that tired them this week (MAZ-476):
    ``activity`` is the time taken off the week's activities, which its Undo puts back; the activity stays in
    Settings. ``session`` is the session the decision was about.

    ``action`` reset is Week ⋯ → Reset this week (`service.reset_week`): everything the athlete changed came off.
    ``before`` holds the edits as they were, ``draft`` the draft that was open and ``placed_before`` where each
    session was, which its Undo puts back while nothing else has changed since."""

    session: str
    action: str
    name: str = ""
    rules: list[str] = Field(default_factory=list)
    # keep and move: where it went, and the keep that held the session before, if any, for Undo.
    weekday: int | None = Field(default=None, ge=0, le=6)
    start: time | None = None
    keep_before: Keep | None = None
    # skip: the sport and minutes of the session it took out, when it had a place in the week. One the planner had no
    # place for has none: skipping it only says so.
    took_sport: str = ""
    took_minutes: int = Field(default=0, ge=0)
    # free and rearrange: the keeps that came off, for Undo.
    freed: list[Keep] = Field(default_factory=list)
    # rearrange: the answers that kept or moved a session, taken back with their keeps, for Undo.
    restored: list[Choice] = Field(default_factory=list)
    # skip_activity: the time skipped, and whether the week had its usual activities before (Undo goes back to them).
    activity: Occurrence | None = None
    usual_activities: bool = False
    # reset: the week's edits before it (`WeekEdits` as JSON), its draft, and where the sessions were, for Undo.
    before: dict | None = None
    draft: Draft | None = None
    placed_before: list[Keep] = Field(default_factory=list)
    # What it cost, in words, for the row.
    cost: str = ""


class AppliedDraft(BaseModel):
    """A draft the athlete applied, with what Undo needs: the keeps and other activities the week had before, and
    where each session the draft changed was."""

    moves: list[DraftMove]
    # The sessions the app moved to make room, by name ("long ride"), and why, where a rule says so (by name).
    made_room: list[str] = Field(default_factory=list)
    why: dict[str, str] = Field(default_factory=dict)
    # The sessions the re-plan dropped, by name.
    dropped: list[str] = Field(default_factory=list)
    # The draft's `Draft.id`.
    draft: str = ""
    keep_before: list[Keep] = Field(default_factory=list)
    activities_before: list[Occurrence] | None = None
    back: list[Keep] = Field(default_factory=list)
    # Those of ``back`` whose time today was already over when the draft was applied, as they stood (placements, by
    # session): Undo the same day puts them back there. Empty in a draft applied before this was recorded.
    over: dict[str, dict] = Field(default_factory=dict)
    # The keeps this draft set (one per session it placed): Undo takes back only these, never a later draft's.
    kept: list[Keep] = Field(default_factory=list)

    def own_keeps(self) -> list[Keep]:
        """The keeps this draft set. One applied before they were recorded: its moved sessions where it put them."""
        if self.kept:
            return self.kept
        return [
            Keep(session=m.session, weekday=m.weekday, window=m.window, start=m.start, indoor=False)
            for m in self.moves
            if m.session
        ]

    def own_activities(self) -> list[DraftMove]:
        return [m for m in self.moves if m.activity is not None]


class AwayThing(StrEnum):
    """What there is on days away from home: the home facilities and equipment in Settings don't count there."""

    RUN_OUTDOORS = "run_outdoors"
    TREADMILL = "treadmill"
    GYM = "gym"
    POOL = "pool"
    INDOOR_BIKE = "indoor_bike"
    BIKE = "bike"


# The Week page's words for each, in the editor's order.
AWAY_LABELS = {
    AwayThing.RUN_OUTDOORS: "Running outdoors",
    AwayThing.TREADMILL: "Treadmill",
    AwayThing.GYM: "Gym",
    AwayThing.POOL: "Pool",
    AwayThing.INDOOR_BIKE: "Indoor bike",
    AwayThing.BIKE: "Your bike",
}


class Away(BaseModel):
    """Days of one week away from home (consecutive weekdays, Monday 0), and what there is there. Their windows
    this week are in `WeekEdits.windows`, like any day's."""

    days: list[int]
    there: list[AwayThing] = Field(default_factory=list)
    # Where each session was just before the trip, so Undo of it puts the week back as it was (`plan_week`'s
    # ``previous``) instead of a re-solve from scratch that may trade equally good days.
    placed_before: list[Keep] = Field(default_factory=list)
    # The other activities on these days the trip took off the week (they happen at home); Undo of it brings them
    # back. One the athlete kept for the trip stays in the week and isn't here.
    dropped: list[Occurrence] = Field(default_factory=list)
    # The place's time zone (an IANA name such as "America/New_York"); None: the same clock as home. The windows and
    # every planned time on these days are in it, and "now" and "today" follow it while the athlete is there
    # (`zone_now`). Done activities keep the clock they were done in (`activity.Activity.local_start`).
    timezone: str | None = None

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is not None and value not in available_timezones():
            raise ValueError(f"unknown time zone {value!r}")
        return value

    def zone(self) -> tzinfo | None:
        """The place's clock, or None for home's."""
        try:
            return ZoneInfo(self.timezone) if self.timezone else None
        except ZoneInfoNotFoundError:
            return None

    @field_validator("days")
    @classmethod
    def _days(cls, value: list[int]) -> list[int]:
        days = sorted({d for d in value if 0 <= d <= 6})
        if not days:
            raise ValueError("an away needs a day")
        if days != list(range(days[0], days[-1] + 1)):
            raise ValueError("away days follow each other")
        return days

    @field_validator("there")
    @classmethod
    def _there(cls, value: list[AwayThing]) -> list[AwayThing]:
        return [t for t in AwayThing if t in value]


class PreTripDay(BaseModel):
    """A day as it was this week just before a trip took it over (`WeekEdits.before_away`), so Undo of the trip puts
    it back: its windows for the week (None: the usual ones), its blocked time, the blocked time it had before its
    windows changed, and whether the athlete kept its commute."""

    windows: list[Window] | None = None
    blocked: list[BlockedTime] = Field(default_factory=list)
    replaced_blocked: list[BlockedTime] | None = None
    commute_kept: bool = False


class Paused(BaseModel):
    """A week as it was when days off ill or injured began or grew into it (`Settings.breaks`): where each session
    was, for what comes off it (`on_break`), and the week and draft that Undo puts back."""

    break_id: str
    week: dict
    # The sessions done by then: they stay.
    done: list[str] = Field(default_factory=list)
    draft: Draft | None = None

    def days(self) -> dict[str, int]:
        return {p["session"]["id"]: p["day"] for p in self.week.get("placements", [])}


class Raced(BaseModel):
    """A week with races on the way (`Settings.tune_ups`) or other activities that count as a sport, as it stood when
    they last changed: the sessions done or over by then, which stay as they were whatever the races and activities now
    are (`tune_up_week.stand`). Kept with the solved week (`Schedule.raced`), so one more session done changes nothing:
    every later re-plan chooses from the same."""

    key: str  # the races, the activities and the planned sessions they were fitted to (`race_key`)
    first_open: int = 0
    sessions: list[Session] = Field(default_factory=list)
    # The planned session each activity over by then had taken the place of, by the activity's key (`_counted`).
    counted: dict[str, Session] = Field(default_factory=dict)

    def stored(self) -> dict:
        """As a solved week keeps it (`Schedule.raced`): a session without a day of its own has none there either
        (`sessions.without_no_day`)."""
        return without_no_day(self.model_dump(mode="json"))


class Several(Protocol):
    """The other plans of a week solved over several (`several_plans.Shared`): what `plan_week` asks of them while it
    puts the week together around its own plan's sessions."""

    # The primary plan as the week's sessions name it (`Session.plan`): "" when it is the week's own.
    first: str

    def sessions(
        self,
        own: list[Session],
        edits: WeekEdits | None,
        last: Schedule | None,
        actuals: WeekActuals | None,
        first_open: int,
        opens: int,
    ) -> list[Session]:
        """Every plan's sessions: the primary plan's ``own`` and the others', as the week stands."""
        ...

    def fixed(self, own: list[FixedEvent], edits: WeekEdits | None) -> list[FixedEvent]:
        """The week's fixed events with the other plans' races."""
        ...

    def light(self, own: dict[int, tune_ups.LightDay]) -> dict[int, tune_ups.LightDay]:
        """The week's lighter days with those around the other plans' B races."""
        ...

    def fit(self, sessions: list[Session], held: set[str], fixed: list[FixedEvent]) -> list[Session]:
        """The sessions the week's load budget leaves; those in ``held`` (done, over, or where the athlete put them)
        stay as they are."""
        ...

    def raced(self) -> dict[str, dict]:
        """What stood when each other plan's races or counted activities last changed (`Schedule.plans_raced`)."""
        ...


# The home trainer and treadmill among the places of `WeekEdits.hours`: the home training hours (`Settings.home_hours`).
HOME = "home"
HOURS_PLACES = (*(f.value for f in Facility), HOME)
# "Any time" at home on one day, as hours.
ALL_DAY = TimeRange(start=time(0), end=time(23, 59))


class WeekEdits(BaseModel):
    """Changes to one week. `activities` replaces the usual week's other activities when set.

    `changes` are what the rules did (`adaptation.py`); `keep` holds sessions the athlete put back with Undo.
    """

    activities: list[Occurrence] | None = None
    blocked: list[BlockedTime] = Field(default_factory=list)
    # A place's opening hours on single days of this week, by place (a `Facility` value, or `HOME` for the home
    # training hours) and weekday; no hours: closed that day. The hours in Settings stay as they are, and every reader
    # of opening hours gets these through `week_settings`.
    hours: dict[str, dict[int, list[TimeRange]]] = Field(default_factory=dict)
    # Where each session was just before the week's hours first changed: Undo of the last change puts the week back
    # as it was (`plan_week`'s ``previous`` and ``hold``), as Undo of days away does.
    hours_before: list[Keep] = Field(default_factory=list)
    # A day's windows this week only, by weekday; the usual routine in Settings stays as it is.
    windows: dict[int, list[Window]] = Field(default_factory=dict)
    # The blocked time a day had before its windows changed, so Undo puts it back.
    replaced_blocked: dict[int, list[BlockedTime]] = Field(default_factory=dict)
    # Days whose windows changed together, in one editor (Same windows on): one change, with one Undo.
    window_groups: list[list[int]] = Field(default_factory=list)
    changes: list[Change] = Field(default_factory=list)
    keep: list[Keep] = Field(default_factory=list)
    # "Try another version": the workout version the athlete picked for a session, by session id.
    variants: dict[str, int] = Field(default_factory=dict)
    # A strength session's length and any session's saved place, set on its page for this week, by session id.
    lengths: dict[str, int] = Field(default_factory=dict)
    places: dict[str, str] = Field(default_factory=dict)
    # Drafts the athlete applied to this week, in order (`draft.apply`), each with Undo.
    applied: list[AppliedDraft] = Field(default_factory=list)
    # Sessions the athlete added on top of the plan this week (`added.py`): theirs, at the day and time they chose.
    added: list[Added] = Field(default_factory=list)
    # Days this week the athlete skipped the commute: their sessions go whole into a window.
    commute_off: list[int] = Field(default_factory=list)
    # The sessions that were on each skipped day's commute when the athlete skipped it, by weekday: they go into a
    # window, not onto another day's commute, and "Changes the app made" names them.
    commute_skipped: dict[int, list[str]] = Field(default_factory=dict)
    # Days whose windows changed for the week with none of the usual ones left, where the athlete kept the commute
    # anyway (Undo on "no commute": see `windows_off_commute`).
    commute_kept: list[int] = Field(default_factory=list)
    # Days away from home this week, each with what there is there (`Away`).
    away: list[Away] = Field(default_factory=list)
    # Each day away as it was just before the trip, by weekday: Undo of the trip restores it (`PreTripDay`).
    before_away: dict[int, PreTripDay] = Field(default_factory=dict)
    # Sessions the athlete put back as they were after the app swapped them for a day away (Undo): no swap for them.
    unswapped: list[str] = Field(default_factory=list)
    # Strength sessions the athlete kept as planned on a threshold test's day (Undo of the switch or the drop, see
    # `strength_versions`): no other muscles for them, and the test-day rule doesn't move them.
    as_planned: list[str] = Field(default_factory=list)
    # The athlete's answers to this week's decisions (Your call), in order (`Choice`).
    choices: list[Choice] = Field(default_factory=list)
    # What changed in the athlete's own calendars this week, and what the re-plan moved (`calendar_sync`).
    calendar_notes: list[calendars.Note] = Field(default_factory=list)
    # This week's events from those calendars, and the hidden ones, as they are now: put here when the edits are
    # read (`Store.edits`), never saved with them. `with_past` sets the days that are over (`calendar_from`: the
    # first that isn't) back to what the last solve had, and notes the activities entered by hand it had on them
    # (`calendar_stood`: weekday and activity).
    calendar: list[calendars.Item] = Field(default_factory=list, exclude=True)
    calendar_hidden: list[calendars.Item] = Field(default_factory=list, exclude=True)
    calendar_from: int = Field(default=0, exclude=True)
    calendar_stood: set[tuple[int, str]] = Field(default_factory=set, exclude=True)
    # What stood when the week's races or activities last changed: from the solved week, put here when the edits are
    # read (`Store.edits`), never saved with them.
    raced: Raced | None = Field(default=None, exclude=True)

    def with_past(self, last: Schedule | None, first_open: int, opens: int) -> WeekEdits:
        """These edits with the calendar events that are over as the last solve had them: whatever changed in the
        calendar since, or was hidden, a finished day stays as it was."""
        if last is None or not (first_open or opens) or not (self.calendar or any(f.calendar for f in last.fixed)):
            return self

        def over(day: int, end: int) -> bool:
            return (day, end) <= (first_open, opens) if day == first_open else day < first_open

        past = [
            calendars.Item(
                key=f.calendar,
                calendar="",
                source="",
                title=f.label,
                weekday=f.day,
                start=f.start,
                minutes=f.minutes,
                activity=f.kind is FixedKind.ACTIVITY,
                intensity=f.intensity,
                legs=f.legs,
                sport=ActivitySport(f.sport) if f.sport else None,
                same=f.activity,
            )
            for f in last.fixed
            if f.calendar and over(f.day, minute_of(f.start) + f.minutes)
        ]
        ahead = [i for i in self.calendar if not over(i.weekday, i.end)]
        stood = {(f.day, f.activity) for f in last.fixed if f.activity and not f.calendar and f.day < first_open}
        update = {"calendar": past + ahead, "calendar_from": first_open, "calendar_stood": stood}
        return self.model_copy(update=update)

    # The week before each break ill or injured that touched it (`service.start_break`).
    paused: list[Paused] = Field(default_factory=list)

    def paused_for(self, break_id: str) -> Paused | None:
        return next((p for p in self.paused if p.break_id == break_id), None)

    def skipped(self) -> set[str]:
        """Sessions the athlete skipped this week (Your call): not in the week."""
        return {c.session for c in self.choices if c.action == "skip"}

    def skip(self, session: str, placed: Placement | None, name: str, cost: str) -> None:
        """Take a session out of the week as the athlete asked, with what it was where it had a place."""
        before = self.kept(session)
        self.keep = [k for k in self.keep if k.session != session]
        took = {"took_sport": placed.session.sport.value, "took_minutes": placed.total_minutes} if placed else {}
        self.choices.append(Choice(session=session, action="skip", name=name, keep_before=before, cost=cost, **took))

    def accepted(self) -> dict[str, set[str]]:
        """The asking rules the athlete accepted for each session this week (Your call)."""
        out: dict[str, set[str]] = {}
        for c in self.choices:
            out.setdefault(c.session, set()).update(c.rules)
        return out

    @field_validator("hours")
    @classmethod
    def _day_hours(cls, value: dict[str, dict[int, list[TimeRange]]]) -> dict[str, dict[int, list[TimeRange]]]:
        out = {}
        for place in HOURS_PLACES:
            days = {d: merge_ranges(r) for d, r in sorted(value.get(place, {}).items()) if 0 <= d <= 6}
            if days:
                out[place] = days
        return out

    def hours_days(self) -> set[int]:
        """The days some place's opening hours change on this week."""
        return {d for days in self.hours.values() for d in days}

    @field_validator("windows")
    @classmethod
    def _ordered_windows(cls, value: dict[int, list[Window]]) -> dict[int, list[Window]]:
        return {d: check_windows(w) for d, w in sorted(value.items()) if 0 <= d <= 6}

    def away_on(self, day: int) -> Away | None:
        return next((a for a in self.away if day in a.days), None)

    def away_days(self) -> set[int]:
        return {d for a in self.away for d in a.days}

    def zone_on(self, day: int, home: tzinfo) -> tzinfo:
        """The clock a day's planned times are in: the trip's on a day away in another time zone, else ``home``."""
        away = self.away_on(day)
        return (away.zone() if away else None) or home

    def elsewhere(self, home: tzinfo, week_start: date) -> set[int]:
        """Days away in another time zone than home's (at noon that day): home's forecast and daylight aren't
        theirs."""
        out = set()
        for a in self.away:
            zone = a.zone()
            for d in a.days if zone is not None else ():
                noon = datetime.combine(week_start + timedelta(days=d), time(12), tzinfo=home)
                if noon.utcoffset() != noon.astimezone(zone).utcoffset():
                    out.add(d)
        return out

    def away_map(self) -> dict[int, frozenset[str]]:
        """What there is on each day away, for the solver (`ScheduleRequest.away`)."""
        return {d: frozenset(t.value for t in a.there) for a in self.away for d in a.days}

    def windows_off_commute(self, settings: Settings) -> set[int]:
        """Days with no commute because their windows changed for the week: none of the day's usual windows is left
        (by name), so the day isn't the usual work day (a trip, a day off). A day partly changed, with at least one
        usual window still there at any hours, keeps its commute. The athlete can keep it anyway (`commute_kept`);
        days away from home have none either way."""
        commute = settings.commute
        if commute is None:
            return set()
        out = set()
        for day, now in self.windows.items():
            usual = {w.name for w in settings.windows(day)}
            if day in commute.days and usual and not usual & {w.name for w in now} and day not in self.commute_kept:
                out.add(day)
        return out - self.away_days()

    def no_commute(self, settings: Settings) -> set[int]:
        """Days without a commute this week: skipped by the athlete, away from home, or with every usual window
        changed (`windows_off_commute`)."""
        return set(self.commute_off) | self.away_days() | self.windows_off_commute(settings)

    def skipped_sessions(self) -> set[str]:
        """Sessions taken off a skipped commute: they go into a window this week."""
        return {sid for d in self.commute_off for sid in self.commute_skipped.get(d, [])}

    def active(self, kind: ChangeKind | None = None) -> list[Change]:
        return [c for c in self.changes if not c.undone and (kind is None or c.kind is kind)]

    def change(self, key: str) -> Change | None:
        return next((c for c in self.changes if c.key == key), None)

    def kept(self, session: str) -> Keep | None:
        return next((k for k in self.keep if k.session == session), None)

    def window_group(self, day: int) -> list[int]:
        """The days whose windows changed with ``day``'s in one change (Same windows on), in order, while each still
        has its change and no trip took it over; ``[day]`` when it changed on its own."""
        away = self.away_days()
        for group in self.window_groups:
            if day in group:
                days = [d for d in group if d in self.windows and d not in away]
                if day in days and len(days) > 1:
                    return days
        return [day]

    def ungroup(self, days: set[int]) -> None:
        """These days no longer change with others: a group keeps its other days while it has two."""
        groups = [[d for d in g if d not in days] for g in self.window_groups]
        self.window_groups = [g for g in groups if len(g) > 1]

    def keep_session(self, keep: Keep) -> None:
        self.keep = [k for k in self.keep if k.session != keep.session] + [keep]

    def placed_by_athlete(self) -> set[str]:
        """The sessions whose keep the athlete made themselves (MAZ-474): moved in a draft they applied, put back with
        Undo of a weather move or of a missed or postponed session moved, or kept or moved answering a decision. Not
        a session an Undo of a draft put back where it was before #175 kept them (`clean_keeps`)."""
        out = {k.session for a in self.applied for k in a.own_keeps() if k.session}
        out |= {k.session for k in self.keep if k.weather_ok}
        out |= {c.session for c in self.choices if c.action in ("keep", "move")}
        out |= {
            c.session
            for c in self.changes
            if c.undone and c.session and c.kind in (ChangeKind.RETRY, ChangeKind.POSTPONE) and c.pin is not None
        }
        return out

    def clean_keeps(self) -> bool:
        """Keep only the keeps the athlete made (`placed_by_athlete`); whether any came off. Once, for keeps saved
        before #175, when an Undo of a draft kept every session it had moved to make room, freezing the week."""
        mine = self.placed_by_athlete()
        kept = [k for k in self.keep if k.session in mine]
        if len(kept) == len(self.keep):
            return False
        self.keep = kept
        return True

    def can_rearrange(self, first_open: int) -> bool:
        """Whether Let the planner rearrange this week has anything to free: a keep on a day still open."""
        return any(k.weekday >= first_open for k in self.keep)

    def rearrange(self, first_open: int) -> None:
        """Let the planner rearrange this week (MAZ-474): every keep on a day still open comes off, with the answers
        that kept or moved those sessions, as one `Choice` the athlete can undo. Days that are over stay as they
        were."""
        freed = [k for k in self.keep if k.weekday >= first_open]
        ids = {k.session for k in freed}
        restored = [c for c in self.choices if c.action in ("keep", "move") and c.session in ids]
        self.keep = [k for k in self.keep if k.session not in ids]
        self.choices = [c for c in self.choices if not any(c is r for r in restored)]
        self.choices.append(Choice(session="", action="rearrange", freed=freed, restored=restored))

    def reset(self, settings: Settings, first_open: int, opens: int, over: set[str], done: set[str]) -> WeekEdits:
        """These edits without anything the athlete changed that is still ahead (Week ⋯ → Reset this week): moves and
        keeps, answers and skips, other activities, blocked time, windows, places' hours, days away, commutes, versions,
        and the Undo of a rule's change where it can still act (the change counts again). The rules' own changes stay.
        Days before ``first_open``, what started today before ``opens`` and the sessions in ``over`` (done, under way,
        or on a day that is over) stay as they were. ``done`` are the sessions done."""

        def past(day: int, start: time) -> bool:
            return (day, minute_of(start)) < (first_open, opens)

        def comes_back(c: Change) -> bool:
            if c.kind is ChangeKind.HOURS:
                return True
            if c.kind is ChangeKind.RETRY:  # missed on a day that is over: it goes into the open days again
                return c.session not in done
            if c.kind is ChangeKind.TEST:  # it replaces a session of the week, which may be done by now
                return first_open == 0
            return c.weekday is not None and c.weekday >= first_open and c.session not in over

        changes = [c.model_copy(update={"undone": c.undone and not comes_back(c)}) for c in self.changes]
        again = {c.session for c, was in zip(changes, self.changes, strict=True) if was.undone and not c.undone}
        activities = None
        if self.activities is not None:
            usual = usual_occurrences(settings)
            activities = [o for o in self.activities if past(o.weekday, o.start)]
            activities += [o for o in usual if not past(o.weekday, o.start)]
            if occurrences_for(settings, WeekEdits(activities=activities)) == occurrences_for(settings, None):
                activities = None
        away = []
        for a in self.away:
            if days := [d for d in a.days if d < first_open]:
                dropped = [o for o in a.dropped if o.weekday < first_open]
                away.append(a.model_copy(update={"days": days, "dropped": dropped}))
        groups = [[d for d in g if d < first_open] for g in self.window_groups]
        hours = {place: {d: r for d, r in days.items() if d < first_open} for place, days in self.hours.items()}
        return WeekEdits(
            activities=activities,
            blocked=[b for b in self.blocked if past(b.weekday, b.start)],
            added=[a for a in self.added if past(a.weekday, a.start)],
            hours={place: days for place, days in hours.items() if days},
            hours_before=self.hours_before if any(hours.values()) else [],
            windows={d: w for d, w in self.windows.items() if d < first_open},
            replaced_blocked={d: b for d, b in self.replaced_blocked.items() if d < first_open},
            window_groups=[g for g in groups if len(g) > 1],
            changes=changes,
            keep=[k for k in self.keep if (k.weekday < first_open or k.session in over) and k.session not in again],
            variants={sid: v for sid, v in self.variants.items() if sid in over},
            lengths={sid: m for sid, m in self.lengths.items() if sid in over},
            places={sid: x for sid, x in self.places.items() if sid in over},
            commute_off=[d for d in self.commute_off if d < first_open],
            commute_skipped={d: s for d, s in self.commute_skipped.items() if d < first_open},
            commute_kept=[d for d in self.commute_kept if d < first_open],
            away=away,
            before_away={d: b for d, b in self.before_away.items() if d < first_open},
            unswapped=[sid for sid in self.unswapped if sid in over],
            as_planned=[sid for sid in self.as_planned if sid in over],
            choices=[c for c in self.choices if c.action in ("keep", "move") and c.session in over],
            # The athlete's calendars, and what they hid of them, aren't the week's own changes: they stay.
            calendar_notes=self.calendar_notes,
            calendar=self.calendar,
            calendar_hidden=self.calendar_hidden,
            paused=self.paused,
            raced=self.raced,
        )

    @model_validator(mode="before")
    @classmethod
    def _migrate_hockey(cls, data):
        # Week edits saved before other activities held hockey games and practices.
        if isinstance(data, dict) and "hockey" in data:
            data = dict(data)
            hockey = data.pop("hockey")
            if "activities" not in data and hockey is not None:
                data["activities"] = [
                    {
                        "activity": LEGACY_HOCKEY.get(h.get("kind"), LEGACY_HOCKEY["game"]),
                        "weekday": h["weekday"],
                        "slot": h.get("slot"),
                        "minutes": h.get("minutes"),
                    }
                    for h in hockey
                ]
        return data


def usual_occurrences(settings: Settings) -> list[Occurrence]:
    return [Occurrence(activity=a.id, weekday=t.weekday, start=t.start) for a in settings.activities for t in a.times]


def occurrences_for(settings: Settings, edits: WeekEdits | None) -> list[Occurrence]:
    """This week's other activities by day and time. Ones whose activity was deleted in settings are left out."""
    chosen = edits.activities if edits is not None and edits.activities is not None else usual_occurrences(settings)
    known = {a.id for a in settings.activities}
    return sorted((o for o in chosen if o.activity in known), key=lambda o: (o.weekday, o.start))


def entered_by_hand(settings: Settings, edits: WeekEdits | None) -> list[Occurrence]:
    """This week's other activities without those that come from the athlete's calendar instead (`calendars.instead`):
    the same game never counts twice."""
    out = occurrences_for(settings, edits)
    if edits is None or not (edits.calendar or edits.calendar_hidden):
        return out

    def doubled(o: Occurrence) -> bool:
        a = settings.activity(o.activity)
        minutes = o.minutes or (a.minutes if a else 0)
        return calendars.instead(
            o.activity,
            o.weekday,
            minute_of(o.start),
            minutes,
            edits.calendar,
            edits.calendar_hidden,
            edits.calendar_from if (o.weekday, o.activity) in edits.calendar_stood else 0,
        )

    return [o for o in out if not doubled(o)]


def week_settings(settings: Settings, edits: WeekEdits | None) -> Settings:
    """The settings as this week has them: each place's opening hours, and the home training hours, with the days this
    week changes (`WeekEdits.hours`) as those days' own hours. A day's own hours win over its group's, as a day named
    in Settings does (`FacilityHours.days`); nothing else differs, and the settings given aren't touched."""
    if edits is None or not edits.hours:
        return settings
    facilities = dict(settings.facilities)
    home = settings.home_hours
    for place, days in edits.hours.items():
        if place == HOME:
            home = home.model_copy(update={"days": dict(sorted({**home.days, **days}.items()))})
        else:
            usual = facilities.get(Facility(place), FacilityHours())
            update = {"days": dict(sorted({**usual.days, **days}.items()))}
            facilities[Facility(place)] = usual.model_copy(update=update)
    return settings.model_copy(update={"facilities": facilities, "home_hours": home})


def week_windows(settings: Settings, edits: WeekEdits | None) -> list[list[Window]]:
    """The week's windows, Monday first: the usual routine, with the days this week changes."""
    changed = edits.windows if edits is not None else {}
    return [changed.get(d, settings.windows(d)) for d in range(7)]


def window_name(windows: list[Window], t: time) -> str:
    """The name of the window a time falls in, or of the nearest one ("" on a day without windows)."""
    w = window_at(windows, t)
    return w.name if w is not None else ""


# An activity at least this share of the week's long session of its sport counts as that long session.
LONG_SHARE = 0.9


def _replaceable(session: Session, sport: Sport) -> bool:
    """A planned session an other activity of ``sport`` may take the place of: never a threshold test, the race
    rehearsal, race week's openers, or a race-pace session (the taper's and race week's, moderate and key), which are
    planned around it."""
    if session.sport is not sport or session.test or session.rehearsal or session.eve:
        return False
    return not (session.key and session.intensity is Intensity.MODERATE)


def count_activities(
    sessions: list[Session],
    counted: list[tuple[str, Sport, int, bool]],
    stood: dict[str, int] = tune_up_week.NONE_STOOD,
    held: dict[str, Session] | None = None,
) -> tuple[list[Session], dict[str, Session]]:
    """The week's sessions with each other activity that counts as a sport (a club ride, a swim squad) in the place of
    the planned session of that sport it is closest to, and which session each one took the place of, by its key.

    ``counted`` holds each such activity this week: its key, sport, minutes and whether it is hard. The longest go
    first. One at least `LONG_SHARE` of the sport's long session is the long session; a hard one takes the place of a
    hard session, an easy or moderate one of an easy one (the nearest in length), else of any other session of its
    sport but the long one (never a key hard one, for an easy or moderate activity); with none, it replaces nothing.
    Minutes it runs over the session it replaced come off the sport's easy sessions, longest first, and one cut below
    its shortest useful length goes (`races.shortest`): the week's hours stay about what the plan says
    (docs/training-science.md, "Club sessions count as their sport"). Sessions in ``stood`` stay as they were, and an
    activity in ``held`` keeps the place it had taken (`Raced`)."""
    held = held or {}
    left = list(sessions)
    took: dict[str, Session] = {}
    for key, sport, minutes, hard in sorted(counted, key=lambda c: (c[0] not in held, -c[2])):
        if key in held:
            took[key] = held[key]
            left = [s for s in left if s.id != held[key].id]
            left = tune_up_week.without_minutes(left, sport, minutes - held[key].minutes, stood)
            continue
        pool = [s for s in left if _replaceable(s, sport) and s.id not in stood]
        if not pool:
            continue
        long = next((s for s in pool if s.long), None)
        if long is not None and minutes >= long.minutes * LONG_SHARE:
            chosen = long
        else:
            shorter = [s for s in pool if not s.long]
            # An easy or moderate activity never takes the place of a key hard session: it can't do its work.
            alike = [s for s in shorter if s.hard == hard] or [s for s in shorter if hard or not (s.key and s.hard)]
            if not alike:
                continue
            chosen = min(alike, key=lambda s: (abs(s.minutes - minutes), s.id))
        took[key] = chosen
        left.remove(chosen)
        left = tune_up_week.without_minutes(left, sport, minutes - chosen.minutes, stood)
    return left, took


def occurrence_key(o: Occurrence) -> str:
    return f"{o.activity}@{o.weekday}@{format_clock(o.start)}"


def held_occurrences(settings: Settings, edits: WeekEdits | None, monday: date) -> list[Occurrence]:
    """This week's other activities entered by hand (`entered_by_hand`) without those that come off on days off ill or
    injured (`_comes_off`)."""
    off, racing = breaks.sports_off(settings, monday), _raced_over(settings, monday)

    def held(o: Occurrence) -> bool:
        a = settings.activity(o.activity)
        if a is not None and racing(o.weekday, o.start, o.minutes or a.minutes):
            return False
        return a is None or not _comes_off(off.get(o.weekday, frozenset()), a.sport, a.intensity)

    return [o for o in entered_by_hand(settings, edits) if held(o)]


def held_calendar(settings: Settings, edits: WeekEdits | None, monday: date) -> list[calendars.Item]:
    """This week's events from the athlete's calendars without the activities that come off on days off ill or injured,
    by the same rule as the other activities. Busy time stays: the athlete is still busy. Nothing is hidden, so they
    are back when the days off are undone."""
    off = breaks.sports_off(settings, monday)
    items = edits.calendar if edits is not None else []
    racing = _raced_over(settings, monday)
    items = [i for i in items if not (i.activity and racing(i.weekday, i.start, i.minutes))]
    return [i for i in items if not (i.activity and _comes_off(off.get(i.weekday, frozenset()), i.sport, i.intensity))]


def _comes_off(off: frozenset[str], sport: ActivitySport | None, intensity: ActivityIntensity | None) -> bool:
    """Whether an activity comes off on a day with these sports off ill or injured: one that counts as a sport that is
    off, and with every sport off, any that isn't easy (a hockey game, not a family evening)."""
    if not off:
        return False
    if sport is not None:
        return bool(_sports_of(Sport(sport.value)) & off)
    return intensity is not ActivityIntensity.EASY and set(BREAK_SPORTS) <= off


def not_easy_while_easing(settings: Settings, week: Week, edits: WeekEdits | None) -> list[FixedEvent]:
    """This week's other activities that aren't easy and fall on the easy days of a return from days off ill or
    injured, in order: any with every sport easing back in; else one that counts as a sport that is, or that loads the
    legs while running or cycling is. They stay in the week: the athlete is told, and decides."""
    easing = breaks.sports_easy(settings, week.start)

    def said(f: FixedEvent) -> bool:
        sports = easing.get(f.day, frozenset())
        if f.kind is not FixedKind.ACTIVITY or f.intensity is ActivityIntensity.EASY or not sports:
            return False
        if set(BREAK_SPORTS) <= sports or (f.legs and sports & {"run", "bike"}):
            return True
        return bool(set(f.by_sport) & sports)

    return [f for f in fixed_events(settings, week, edits) if said(f)] if easing else []


def _counted(settings: Settings, edits: WeekEdits | None, week: Week) -> list[tuple[str, Sport, int, bool]]:
    """This week's other activities that count as a sport: key, sport, minutes and whether hard."""
    out = []
    for o in held_occurrences(settings, edits, week.start):
        a = settings.activity(o.activity)
        if a is not None and a.sport is not None:
            out.append((occurrence_key(o), Sport(a.sport.value), o.minutes or a.minutes, a.hard))
    for i in held_calendar(settings, edits, week.start):
        if i.activity and i.sport is not None:
            out.append((f"{i.key}@{i.weekday}", Sport(i.sport.value), i.minutes, i.hard))
    return out


def _library_sessions(settings: Settings, week: Week, edits: WeekEdits | None) -> list[Session]:
    return home_versions(settings, sessions_for(settings, adjusted_week(week, edits)), week.start)


def _base_sessions(settings: Settings, week: Week, edits: WeekEdits | None) -> list[Session]:
    """The week's sessions with its races on the way (`tune_up_week.fit`)."""
    return _raced(settings, week, edits)[0]


def _raced(
    settings: Settings, week: Week, edits: WeekEdits | None
) -> tuple[list[Session], dict[str, dict[Sport, Session]], dict[str, int]]:
    """The week's sessions with its races on the way, and what each C race took the place of (`tune_up_week.fit`). What
    was done or over when they last changed stays as it was (`Raced`); it is last, by id, with the minutes it had
    lost."""
    sessions, raced = _library_sessions(settings, week, edits), edits.raced if edits else None
    if raced is None:
        return *tune_up_week.fit(settings, adjusted_week(week, edits), sessions), {}
    over = {s.id for s in raced.counted.values()}
    stood: dict[str, int] = {}
    if raced.sessions:
        easier = {s.id for s in raced.sessions} if week.paused else {c.session for c in edits.active(ChangeKind.EASIER)}
        sessions, stood = tune_up_week.stand(sessions, raced.sessions, easier, over)
    # No race takes the place of a session that an activity already over took.
    stood |= dict.fromkeys(over - stood.keys(), 0)
    return *tune_up_week.fit(settings, adjusted_week(week, edits), sessions, stood, raced.first_open), stood


def _with_activities(
    settings: Settings, week: Week, edits: WeekEdits | None
) -> tuple[list[Session], dict[str, Session]]:
    """The week's sessions with its races and the activities that count as a sport, and what each activity took the
    place of (`count_activities`)."""
    sessions, _, stood = _raced(settings, week, edits)
    counted = _counted(settings, edits, week)
    held = edits.raced.counted if edits is not None and edits.raced is not None else None
    return count_activities(sessions, counted, stood, held) if counted else (sessions, {})


def race_key(settings: Settings, week: Week, edits: WeekEdits | None) -> str:
    """What the choices for a week's races on the way and its other activities that count as a sport are made from: the
    races, their lighter days, the planned sessions and the activities."""
    races = [
        (r.id, r.day, r.priority.value, tune_ups.legs(settings, r)) for r in tune_ups.in_week(settings, week.start)
    ]
    light = sorted((day, d.when) for day, d in tune_ups.light_days(settings, week.start).items())
    planned = [(s.id, s.sport.value, s.name, s.minutes) for s in _library_sessions(settings, week, edits)]
    made_from = (races, light, planned)
    if counted := sorted(_counted(settings, edits, week)):
        made_from += (counted,)
    return hashlib.sha256(repr(made_from).encode()).hexdigest()[:16]


def _races_changed(
    settings: Settings,
    week: Week,
    edits: WeekEdits | None,
    last: Schedule | None,
    actuals: WeekActuals | None,
    first_open: int,
    opens: int,
) -> Raced | None:
    """What stood when the week's races or the activities that count as a sport last changed: as the last solve had it,
    or, when they changed since, now. None for a week without any. A missed session a rule sends back into the week is
    still ahead."""
    before = Raced.model_validate(last.raced) if last is not None and last.raced else None
    counted = {key for key, *_ in _counted(settings, edits, week)}
    was_counted = [f for f in last.fixed if f.counts_as and not f.race] if last is not None else []
    reached = (
        counted or was_counted or tune_ups.in_week(settings, week.start) or tune_ups.light_days(settings, week.start)
    )
    if before is None and not reached:
        return None
    key = race_key(settings, week, edits)
    if before is not None and before.key == key:
        return before
    again = {(c.session, c.weekday, c.window) for c in edits.active(ChangeKind.RETRY)} if edits else set()
    stood = [
        p.session
        for p in (last.placements if last is not None else [])
        if (actuals is not None and actuals.session(p).done)
        or ((p.day, first_minute(p)) < (first_open, opens) and (p.session.id, p.day, p.window) not in again)
    ]
    # An activity that is over keeps the place of the session it took.
    placed = {p.session.id for p in last.placements} if last is not None else set()
    left = [s for s in _library_sessions(settings, week, edits) if s.id not in placed]
    held: dict[str, Session] = {}
    for f in was_counted:
        key_of = f"{f.calendar}@{f.day}" if f.calendar else f"{f.activity}@{f.day}@{format_clock(f.start)}"
        if key_of not in counted or (f.day, minute_of(f.start)) >= (first_open, opens):
            continue
        took = before.counted.get(key_of) if before is not None else None
        took = took or next((s for s in left if (s.name, s.sport.value) == (f.counts_as, f.sport)), None)
        if took is not None:
            held[key_of] = took
            left = [s for s in left if s.id != took.id]
    return Raced(key=key, first_open=first_open, sessions=stood, counted=held)


def stand_ins(settings: Settings, week: Week, edits: WeekEdits | None, event: FixedEvent) -> list[tuple[Session, int]]:
    """The planned sessions an other activity that counts as a sport took the place of, from Settings or from the
    athlete's calendar alike, or a C race its sports' sessions, each with the minutes it did instead; empty when it
    took no session's place."""
    if event.race:
        took = _raced(settings, week, edits)[1]
        per_sport = dict(event.parts)
        return [(s, per_sport[sport.value]) for sport, s in took.get(event.activity, {}).items()]
    if not event.counts_as:
        return []
    planned = _base_sessions(settings, week, edits)
    found = next((s for s in planned if (s.name, s.sport.value) == (event.counts_as, event.sport)), None)
    return [(found, event.minutes)] if found is not None else []


def _races(settings: Settings, week: Week, edits: WeekEdits | None) -> list[FixedEvent]:
    """The week's races on the way to the main one (`Settings.tune_ups`): each hard, at its own time."""
    races = tune_ups.in_week(settings, week.start)
    if not races:
        return []
    took = _raced(settings, week, edits)[1]
    events = []
    for race in races:
        parts = tune_ups.legs(settings, race)
        replaced = {s.id: s for s in took.get(race.id, {}).values()}
        events.append(
            FixedEvent(
                race.day.weekday(),
                race.start,
                sum(parts.values()),
                FixedKind.ACTIVITY,
                race.name,
                intensity=ActivityIntensity.HARD,
                legs=bool({Sport.BIKE, Sport.RUN} & set(parts)),
                sport=next(iter(parts)).value if len(parts) == 1 else None,
                counts_as=" and ".join(s.name for s in replaced.values()),
                long=any(s.long for s in replaced.values()),
                activity=race.id,
                race=race.priority.value,
                parts=tuple((s.value, m) for s, m in parts.items()),
                alone=tuple(s.value for s in parts if s not in took[race.id]) if race.id in took else (),
            )
        )
    return events


def _raced_over(settings: Settings, monday: date) -> Callable[[int, time, int], bool]:
    """Whether something else is at a race's time: the athlete is racing then."""
    races = [
        (r.day.weekday(), minute_of(r.start), tune_ups.minutes(settings, r)) for r in tune_ups.in_week(settings, monday)
    ]

    def over(day: int, start: time, minutes: int) -> bool:
        at = minute_of(start)
        return any(day == d and at < a + m and a < at + minutes for d, a, m in races)

    return over


def fixed_events(settings: Settings, week: Week, edits: WeekEdits | None) -> list[FixedEvent]:
    events: list[FixedEvent] = []
    took = _with_activities(settings, week, edits)[1]
    for o in held_occurrences(settings, edits, week.start):
        a = settings.activity(o.activity)
        assert a is not None
        replaced = took.get(occurrence_key(o))
        events.append(
            FixedEvent(
                o.weekday,
                o.start,
                o.minutes or a.minutes,
                FixedKind.ACTIVITY,
                a.name,
                intensity=a.intensity,
                legs=a.legs,
                sport=a.sport.value if a.sport else None,
                counts_as=replaced.name if replaced else "",
                long=bool(replaced and replaced.long),
                activity=a.id,
            )
        )
    for b in edits.blocked if edits else []:
        events.append(FixedEvent(b.weekday, b.start, b.minutes, FixedKind.BLOCKED, "Blocked"))
    events += [added_event(a) for a in (edits.added if edits else [])]
    for i in held_calendar(settings, edits, week.start):
        replaced = took.get(f"{i.key}@{i.weekday}")
        events.append(
            FixedEvent(
                i.weekday,
                i.start,
                i.minutes,
                FixedKind.ACTIVITY if i.activity else FixedKind.BLOCKED,
                i.title,
                intensity=i.intensity,
                legs=i.legs,
                sport=i.sport.value if i.sport else None,
                counts_as=replaced.name if replaced else "",
                long=bool(replaced and replaced.long),
                activity=i.same,
                calendar=i.key,
            )
        )
    events += _races(settings, week, edits)
    if week.race_week:
        # Race day holds the race and nothing else.
        race_day = settings.race_date.weekday()
        race_minutes = race_type(settings).race_minutes(settings.goal_seconds)
        windows = week_windows(settings, edits)[race_day]
        start = windows[0].start if windows else time(7)
        events = [e for e in events if e.day != race_day]
        events.append(FixedEvent(race_day, start, race_minutes, FixedKind.RACE, settings.race_name))
    # The same event twice at one time counts once.
    unique = {(e.day, e.start, e.kind, e.label): e for e in events}
    return sorted(unique.values(), key=lambda e: (e.day, e.start))


def _capped_share(cap: float, hours: float) -> float:
    """What a cap leaves of ``hours``. Caps are kept to 0.1 h, so one that only rounds the hours takes nothing off."""
    return 1.0 if cap >= round(hours, 1) else cap / hours


def adjusted_week(week: Week, edits: WeekEdits | None) -> Week:
    """The week with its hours capped by the rules' changes. A cap is on the week with the running it holds back
    (`Week.whole_hours`), and takes the same share off the week without it: undoing either leaves the other as it
    was, and the swim and the bike never make up for the running held back."""
    caps = [c.hours for c in edits.active(ChangeKind.HOURS) if c.hours is not None] if edits else []
    if not caps:
        return week
    if week.run_held:
        share = _capped_share(min(caps), week.whole_hours)
        # With days off, the sessions are made from the week without them (`Week.sized`) and then eased.
        paused = week.paused and week.sized is not None
        made = _capped_share(min(caps), week.sized + week.run_held) if paused else share
        return replace(
            week,
            hours=round(week.hours * share, 2),
            sized=None if week.sized is None else week.sized * made,
            run_held=week.run_held * made,
            run_hours=None if week.run_hours is None else week.run_hours * made,
        )
    sized = min([week.sized, *caps]) if week.sized is not None else None
    return replace(week, hours=min([week.hours, *caps]), sized=sized)


def _scaled(s: Session, share: float) -> Session:
    return replace(s, minutes=max(_least(s), int(s.minutes * share // 5) * 5), work=0) if share < 1 else s


def on_break(settings: Settings, week: Week, sessions: list[Session], edits: WeekEdits | None) -> list[Session]:
    """The week's sessions with its days off ill or injured, and the return after them (`breaks.py`,
    docs/training-science.md, "Days off ill or injured"). Nothing is made up: what was on a day off is gone.

    The week a break started in holds the sessions where they were then (`Paused`): those on the days off come off,
    and those on the return's days get shorter, and easy on its easy days. A week after it holds its usual sessions
    for the days and the share of training the return gives it (`_returning`). Sports not off stay as they are."""
    for b in breaks.touching(settings, week.start):
        paused = edits.paused_for(b.id) if edits else None
        if paused is not None and b.start >= week.start:
            sessions = _started(settings, b, week, sessions, paused)
        else:
            # A break said late, with something of this week done already: that stays as it was planned.
            done = set(paused.done) if paused is not None else set()
            left = {s.id: s for s in _returning(settings, b, week, [s for s in sessions if s.id not in done])}
            sessions = [s if s.id in done else left[s.id] for s in sessions if s.id in done or s.id in left]
    return sessions


def _started(
    settings: Settings, b: TrainingBreak, week: Week, sessions: list[Session], paused: Paused
) -> list[Session]:
    days, out = paused.days(), []
    for s in sessions:
        if not _sports_of(s.sport) & set(b.sports) or s.id in paused.done:
            out.append(s)
            continue
        if s.id not in days:
            continue  # it had no place before the break either
        day = week.start + timedelta(days=days[s.id])
        if breaks.is_off(b, day):
            if (left := _without(s, set(b.sports))) is not None:
                out.append(left)
            continue
        if breaks.is_easy(settings, b, day):
            s = _eased(s)
        out.append(_scaled(s, breaks.level(settings, b, day)))
    return out


def _returning(settings: Settings, b: TrainingBreak, week: Week, sessions: list[Session]) -> list[Session]:
    off = set(b.sports)
    # Race day holds the race alone; a plan that only ends that day (`races.has_race`) trains on it.
    last = settings.race_date if has_race(settings) else settings.race_date + timedelta(days=1)
    days = [d for d in breaks.week_days(week.start)[week.first_day :] if d < last]
    if not days:
        return sessions
    levels = [breaks.level(settings, b, d) for d in days]
    open_days = [d for d, x in zip(days, levels, strict=True) if x > 0]
    harder = any(not breaks.is_easy(settings, b, d) for d in open_days)
    pools: dict[Sport, list[Session]] = {}
    out: list[Session] = []
    for s in sessions:
        if _sports_of(s.sport) & off and not (_sports_of(s.sport) <= off and open_days):
            # Off all week, or a brick with one of its sports out: it stays the other sport's while running or
            # riding comes back on its own first.
            if (left := _without(s, off)) is not None:
                out.append(left)
        elif _sports_of(s.sport) & off:
            if s.sport is Sport.BRICK and any(breaks.is_easy(settings, b, d) for d in open_days):
                s = _without(s, {"run"}) or s
            pools.setdefault(Sport.BIKE if s.sport is Sport.BRICK else s.sport, []).append(s)
        else:
            out.append(s)
    back: list[Session] = []
    for pool in pools.values():
        back += _fewer(pool, len(open_days) / len(days), sum(levels) / len(days), harder)
    if not harder:
        back = [_eased(s) for s in back]
    elif any(breaks.is_easy(settings, b, d) for d in open_days):
        # The week its easy days end in holds one hard session, the bike's first: it loads the body least.
        hard = [s for s in back if s.endurance and s.intensity is not Intensity.EASY and not s.long]
        one = min(hard, key=lambda s: s.sport is not Sport.BIKE, default=None)
        back = [_eased(s) if s in hard and s is not one else s for s in back]
    if len(open_days) <= 3:
        # Two or three days of training again: about a session a day, not one of everything.
        order = [Sport.BIKE, Sport.BRICK, Sport.RUN, Sport.SWIM, Sport.STRENGTH]
        firsts = sorted((s for s in back if s is _first(back, s.sport)), key=lambda s: order.index(s.sport))
        back = (firsts + [s for s in back if s not in firsts])[: len(open_days)]
    kept = {s.id: s for s in out + back}
    return [kept[s.id] for s in sessions if s.id in kept]


def _first(sessions: list[Session], sport: Sport) -> Session | None:
    return next((s for s in sessions if s.sport is sport), None)


def _fewer(pool: list[Session], days: float, share: float, harder: bool) -> list[Session]:
    """One sport's sessions for the ``days`` of the week (a share) that are open, in ``share`` of its minutes. With
    days past the easy ones (``harder``), its long session and one hard one stay; else the easy ones come first."""
    budget = sum(s.minutes for s in pool) * share
    if harder:
        hard = next((s for s in pool if s.key and not s.long and s.intensity is not Intensity.EASY), None)
        pool = [s if s.long or s is hard else _eased(s) for s in pool]
        ranked = sorted(pool, key=lambda s: (not s.long, s.intensity is Intensity.EASY, -s.minutes))
    else:
        ranked = sorted(pool, key=lambda s: (s.long or s.key, -s.minutes))
    chosen = ranked[: max(1, math.ceil(len(pool) * days))]
    while len(chosen) > 1 and sum(_least(s) for s in chosen) > budget:
        chosen.pop()
    factor = min(1.0, budget / sum(s.minutes for s in chosen))
    return [_scaled(s, factor) for s in chosen]


def longer(s: Session, extra: int) -> Session:
    """A hard session ``extra`` minutes longer, all of them for its hard set."""
    return replace(s, minutes=s.minutes + extra, work=s.work + extra if s.work else 0)


def week_sessions(settings: Settings, week: Week, edits: WeekEdits | None) -> list[Session]:
    """The week's sessions after the rules' changes: hours capped, hard sessions made easy, each with the version of
    its workout this week. Strength is body weight without a gym, and runs are run-walk while running is limited
    (`races.home_versions`)."""
    sessions = _with_activities(settings, week, edits)[0]
    weeks = season(settings)
    sessions = [replace(s, variant=variant_of(weeks, week, s, edits)) for s in sessions]
    easier = {c.session for c in edits.active(ChangeKind.EASIER)} if edits else set()
    sessions = [easy_version(s) if s.id in easier and s.hard else s for s in sessions]
    # Never one a rule made easy, nor in a week that got lighter since (its hours held or cut).
    extra = {c.session: c.extra for c in edits.active(ChangeKind.HARDER)} if edits else {}
    if extra and not edits.active(ChangeKind.HOURS):
        sessions = [longer(s, extra[s.id]) if s.id in extra and s.hard and not s.test else s for s in sessions]
    for c in edits.active(ChangeKind.TEST) if edits else []:
        sessions = carried_test(
            settings, sessions, Sport(c.sport), {s.id for s in edits.raced.sessions} if edits.raced else ()
        )
    if edits and edits.lengths:
        sessions = [
            replace(s, minutes=edits.lengths[s.id]) if s.id in edits.lengths and s.sport is Sport.STRENGTH else s
            for s in sessions
        ]
    if edits and edits.places:
        sessions = [replace(s, place=edits.places.get(s.id, "")) for s in sessions]
    if edits and (skipped := edits.skipped()):
        # Skipped this week by the athlete (Your call).
        sessions = [s for s in sessions if s.id not in skipped]
    if week.paused:
        sessions = on_break(settings, week, sessions, edits)
    return sessions


def carried_test(
    settings: Settings, sessions: list[Session], sport: Sport, stood: Collection[str] = ()
) -> list[Session]:
    """The week's sessions with a test postponed from last week (`adaptation.carried_tests`) in place of the sport's
    hard session (else another of its sessions that isn't long), at least the test's length. A week that already
    tests the sport keeps its own."""
    mine = [s for s in sessions if s.sport is sport]
    if any(s.test for s in mine):
        return sessions
    mine = [s for s in mine if s.id not in stood]
    pick = next((s for s in mine if s.key and s.hard and not s.long), None) or next(
        (s for s in mine if not s.long), None
    )
    if pick is None:
        return sessions
    test = replace(
        pick,
        name=test_name(settings, sport),
        minutes=max(pick.minutes, TEST_MINUTES[sport]),
        intensity=Intensity.HARD,
        key=True,
        priority=60,
        test=True,
        variant=0,
        commute=False,
        work=0,
    )
    return [test if s is pick else s for s in sessions]


def fixed_week(week: Week) -> bool:
    """A week whose sessions keep their base version: recovery, test, race and taper weeks stay simple."""
    return week.recovery or week.test or week.race_week or week.phase is Phase.TAPER


def variant_of(weeks: list[Week], week: Week, s: Session, edits: WeekEdits | None = None) -> int:
    """The version of a session's workout in ``week``: the athlete's pick, else the season's rotation."""
    n = variant_count(s.name, s.sport)
    if n < 2:
        return 0
    if edits is not None and s.id in edits.variants:
        return edits.variants[s.id] % n
    return rotation(weeks, f"{s.name}/{s.id}", n).get(week.index, 0)


def rotation(weeks: list[Week], key: str, n: int) -> dict[int, int]:
    """Week index → version, for ``n`` versions over the season. Deterministic (a re-solve never reshuffles it):
    fixed weeks take the base version 0, and other weeks step through the versions from a start set by ``key``,
    never repeating the previous week's and leaving the base for a week next to a fixed one."""
    out: dict[int, int] = {}
    turn = zlib.crc32(key.encode()) % n
    previous = None
    for i, w in enumerate(weeks):
        if fixed_week(w):
            out[w.index] = previous = 0
            continue
        next_fixed = i + 1 < len(weeks) and fixed_week(weeks[i + 1])
        for step in range(n):
            choice = (turn + step) % n
            if choice != previous and not (choice == 0 and next_fixed):
                break
        out[w.index] = previous = choice
        turn = choice + 1
    return out


def day_before(
    previous_week: Schedule | None, changeover: int = 0, leg_sets: float | None = None, over: bool = True
) -> DayBefore | None:
    """The last day of the previous week. ``leg_sets`` are Sunday's imported leg sets (None: nothing imported). Once
    Sunday is ``over`` they say whether its strength tired the legs, whatever was planned."""
    tiring = leg_sets if leg_sets is not None and leg_sets >= LEG_SETS else 0
    if previous_week is None:
        return DayBefore(legs=True, leg_sets=tiring) if tiring else None
    sunday = [p for p in previous_week.placements if p.day == 6]
    fixed = [f for f in previous_week.fixed if f.day == 6]
    lifted = any(leg_lift(p.session) for p in sunday) and (leg_sets is None or not over)
    return DayBefore(
        hard=any(hard_effort(p.session) for p in sunday) or any(f.hard for f in fixed),
        strength=any(p.session.sport is Sport.STRENGTH for p in sunday),
        strength_muscles=tuple(sorted({m for p in sunday for m in p.session.muscles})),
        hard_activity=any(f.hard_activity for f in fixed),
        legs=bool(tiring) or lifted or any(f.legs for f in fixed),
        leg_sets=tiring,
        long=any(p.session.long for p in sunday),
        # Sunday's activity running past midnight keeps Monday morning free (`week_types.night_after`).
        busy_until=max((morning_after(f, changeover) for f in fixed), default=0),
    )


def _where_missed(session: Session, change: Change, p: Placement | None) -> Placement:
    """A missed session put back where it was missed, as the last solve had it there or as the change recorded it."""
    if p is not None:
        return p
    return Placement(session, change.weekday, change.window, change.start, session.minutes, bool(change.indoor), False)


def _as_lifted(
    settings: Settings,
    week: Week,
    sessions: list[Session],
    placements: dict[str, Placement],
    actuals: WeekActuals | None,
    first_open: int,
    leg_sets: dict[int, float],
) -> list[Session]:
    """The week's sessions with leg strength that is over counted as what was lifted, by the imported ``leg_sets`` of
    each day: one done with few leg sets, or on another day (its sets count there), isn't leg strength. A day without
    an import keeps its session as planned."""

    def tired(s: Session) -> bool:
        p = placements.get(s.id)
        if p is None:
            return True
        result = actuals.session(p) if actuals is not None else None
        done = result is not None and result.done
        if not done and p.day >= first_open:
            return True
        day = p.day
        if done and result.activities:
            day = (local_day(result.activities[0], settings.zone()) - week.start).days
        return day not in leg_sets or (day == p.day and leg_sets[day] >= LEG_SETS)

    return [replace(s, legs=False) if leg_lift(s) and not tired(s) else s for s in sessions]


def opens_at(week: Week, today: date, now: datetime | None) -> int:
    """The first minute anything new can start on the week's first open day: on today, now (in the athlete's time
    zone) rounded up to the grid; 0 on a week that hasn't started, or without a clock that agrees with ``today``."""
    if now is None or now.date() != today or not 0 <= (today - week.start).days < 7:
        return 0
    minute = now.hour * 60 + now.minute + (1 if now.second or now.microsecond else 0)
    return -(-minute // GRID) * GRID


def local_now(settings: Settings, week: Week, edits: WeekEdits | None, today: date | None, now: datetime) -> datetime:
    """``now`` on the athlete's clock: a trip's on its days there (`zone_now`), else home's."""
    home = settings.zone()
    on_trip = edits is not None and today is not None and 0 <= (today - week.start).days < 7
    return now.astimezone(edits.zone_on(today.weekday(), home) if on_trip else home)


def open_from(
    settings: Settings, week: Week, edits: WeekEdits | None, today: date | None, now: datetime | None
) -> tuple[int, int]:
    """The week's first open day and the first minute open on it. The days that are over, and the part of today that
    is, take nothing new, from the week's first solve on (a plan created on a Tuesday evening), and nothing goes
    before the plan starts."""
    first_open = opens = 0
    if today is not None:
        if now is not None and now.tzinfo is not None:
            now = local_now(settings, week, edits, today, now)
        first_open = max(0, min(7, (today - week.start).days))
        opens = opens_at(week, today, now)
    return (week.first_day, 0) if week.first_day > first_open else (first_open, opens)


def zone_now(home: tzinfo, edits_for: Callable[[date], WeekEdits], now: datetime) -> tzinfo:
    """The clock the athlete lives on at ``now``: a trip's (`Away.timezone`) while it is one of its days there, else
    home's. ``edits_for`` gives a week's edits by its Monday. Today, what's over and the part of today that's gone
    (`opens_at`) are read on this clock, so an evening at a hotel behind home isn't tomorrow yet."""
    local = now.astimezone(home)
    for shift in (0, -1, 1):
        day = local.date() + timedelta(days=shift)
        away = edits_for(day - timedelta(days=day.weekday())).away_on(day.weekday())
        zone = away.zone() if away else None
        if zone is not None and now.astimezone(zone).date() == day:
            return zone
    return home


def first_minute(p: Placement) -> int:
    """When a session's first part starts: its first commute leg or its time in a window."""
    starts = [minute_of(leg.start) for leg in p.legs]
    if p.minutes or not starts:
        starts.append(minute_of(p.start))
    return min(starts)


def _pin_ahead(pin: Pin, first_open: int, opens: int) -> bool:
    """Whether a pin's place hasn't started yet: a day still to come, or later today than now (``opens``)."""
    if pin.day != first_open:
        return pin.day > first_open
    starts = [minute_of(leg.start) for leg in pin.legs] or [minute_of(pin.start)]
    return min(starts) >= opens


def plan_week(
    settings: Settings,
    week: Week,
    edits: WeekEdits | None = None,
    *,
    last_solve: Schedule | None = None,
    previous_week: Schedule | None = None,
    today: date | None = None,
    weather: dict | None = None,
    weather_reasons: dict | None = None,
    actuals: WeekActuals | None = None,
    open_through: int | None = None,
    pinned: dict[str, Pin] | None = None,
    recover_days: set[int] | None = None,
    now: datetime | None = None,
    red_days: set[int] | None = None,
    movable: set[str] | None = None,
    stay: bool = False,
    no_hard_days: set[int] | None = None,
    previous: dict[str, tuple[int, str]] | None = None,
    hold: dict[str, Pin] | None = None,
    afresh: bool = False,
    leg_sets: dict[date, float] | None = None,
    water_shut: dict | None = None,
    move_cost: int = 0,
    several: Several | None = None,
) -> Schedule:
    """Solve one week. Days before `today` are locked to what happened; so is a session already done today.

    `actuals` is the last solve matched against synced activities (`matching.match_week`). Days that are over
    keep their sessions where they were, done, partly done or missed, and nothing new is placed there.
    A session done today stays where it was done, so a re-solve later in the day doesn't move it.

    `weather` is the penalty for being outdoors in each (day, slot) and `weather_reasons` says why
    (`weather.slot_weather`). A session the weather moves from where the last solve put it, or takes indoors,
    says so. With `open_through`, sessions the last solve put after that day stay where they are: the evening
    re-plan only reconsiders the next few days.

    `pinned` holds where the athlete put sessions in a draft week (`draft.py`): soft pins that override a session's
    earlier keep, and that only a hard rule breaks (`Schedule.not_kept` says which).

    `recover_days` are the week's red readiness days and the day after each (`service.recover_days`): a missed hard
    session a rule sends back doesn't go there, nor onto the long-session day. If no open day is left for it, it
    stays where it was missed: dropped.

    `now` closes the part of today that is over: nothing new starts before it, and a session that started before it
    stays where it was (`opens_at`). `red_days` are the open days with red readiness (today, when it's red): no
    session the last solve had elsewhere goes there, so a re-plan never adds training to a day meant for recovery.

    With `movable` (the evening re-plan, `service.weather_replan`), only those sessions may move: every other one the
    last solve placed stays exactly there, and one it dropped stays dropped. `stay` keeps the movable sessions on the
    day the last solve had them (indoors, or at another time). A hard movable session goes on none of `no_hard_days`
    other than its own (the day after red readiness, `service.recover_days`).

    `previous` overrides where the last solve had some sessions (day and window), the places the solve keeps the
    week stable around: Undo of days away passes where they were before the trip.

    `hold` (Undo) has the exact places to put sessions back at, for this solve only: only a hard rule, or something
    else there, keeps one from it (`solver.solve`). A session that is done, over or kept stays as that says.

    ``afresh`` (Reset this week) keeps nothing stable: the sessions still ahead go where the planner would put them
    whatever the last solve had, and none is marked as moved from there.

    ``leg_sets`` are the working leg sets done on each day a strength import covers, 0 on a day it had strength but
    none for the legs (`macrofactor.leg_sets_done`), the Sunday before included: `LEG_SETS` or more count as leg
    strength, planned or not, and strength done with fewer doesn't.

    ``water_shut`` are the forecast hours that keep a swim out of open water (`open_water.shut_hours`).

    ``move_cost`` is what moving a session costs when more than `Penalties.moved` (a steady re-plan, `service.plan`).

    ``several`` (a week solved over several plans, `several_plans.plan_weeks`) adds the other plans' sessions, races
    and lighter days to this plan's own, and applies the load budget to the sessions still open. ``settings`` and
    ``week`` are those of the week's own plan; in ``last_solve`` each plan keeps what is its own.

    A place's opening hours on single days of this week (`WeekEdits.hours`) are the hours the week is solved with
    (`week_settings`).
    """
    settings = week_settings(settings, edits)
    if now is not None and now.tzinfo is not None:
        now = local_now(settings, week, edits, today, now)
    first_open, opens = open_from(settings, week, edits, today, now)
    locked: dict[str, Pin] = {}
    # Missed sessions a rule sends back into the open days, while still where they were missed.
    retries = {c.session: c for c in edits.active(ChangeKind.RETRY)} if edits else {}
    retry = {(c.session, c.weekday, c.window) for c in retries.values()}
    retried: dict[str, Placement] = {}
    if edits is not None:
        edits = edits.with_past(last_solve, first_open, opens)
    # What stood when this plan's races last changed is its own sessions: another plan's are that plan's.
    own_last = last_solve
    if several is not None and last_solve is not None:
        own_last = replace(last_solve, placements=[p for p in last_solve.placements if not p.session.plan])
    raced = _races_changed(settings, week, edits, own_last, actuals, first_open, opens)
    if raced is not None or (edits is not None and edits.raced is not None):
        edits = (edits or WeekEdits()).model_copy(update={"raced": raced})
    sessions = week_sessions(settings, week, edits)
    if several is not None:
        sessions = several.sessions(sessions, edits, last_solve, actuals, first_open, opens)
    # Where the athlete put a session that started earlier today and isn't done (Move… offers it, `draft.movables`):
    # a draft's pin, or the keep an applied draft left, at a place still ahead. It goes there instead of staying.
    put_ahead = {
        sid
        for sid, pin in [*(pinned or {}).items(), *((k.session, k.pin) for k in (edits.keep if edits else []))]
        if _pin_ahead(pin, first_open, opens)
    }
    if today is not None and last_solve is not None:
        planned = {s.id: s for s in sessions}
        ids = set(planned)

        def stays(p: Placement) -> None:
            """Hold it where it was, as what it was: its test-day version, or the session of a week whose sessions
            changed since (the race moved, and a test week became a Prep week)."""
            nonlocal sessions
            locked[p.session.id] = p.pin
            now_is = planned[p.session.id]
            changed = (p.session.sport, p.session.name) != (now_is.sport, now_is.name) and not p.session.swapped_from
            if p.session.switched_from or changed:
                sessions = [p.session if s.id == p.session.id else s for s in sessions]

        for p in last_solve.placements:
            if p.session.id not in ids:
                continue
            done = actuals is not None and actuals.session(p).done
            if movable is not None and p.session.id not in movable:
                stays(p)
            elif p.day < first_open and not done and (p.session.id, p.day, p.window) in retry:
                retried[p.session.id] = p
            elif (
                p.day < first_open
                or done
                or (open_through is not None and p.day > open_through)
                or (p.day == first_open and first_minute(p) < opens and p.session.id not in put_ahead)
            ):
                stays(p)
    lifted = {(d - week.start).days: n for d, n in (leg_sets or {}).items() if today is None or d <= today}
    if lifted and last_solve is not None:
        was = {p.session.id: p for p in last_solve.placements}
        sessions = _as_lifted(settings, week, sessions, was, actuals, first_open, lifted)
    # A session made easy for low readiness stays where the hard one was, and its day takes no other hard session.
    # A test postponed for low readiness goes to a later open day, never one after red readiness (as a missed key
    # session does), and its day takes no hard session either.
    easier = [c for c in edits.active(ChangeKind.EASIER) if c.weekday is not None] if edits else []
    postponed = {c.session for c in edits.active(ChangeKind.POSTPONE) if c.session} if edits else set()
    easier += [c for c in edits.active(ChangeKind.POSTPONE) if c.weekday is not None] if edits else []
    pins = {c.session: c.pin for c in easier if c.pin is not None and c.kind is ChangeKind.EASIER}
    pins.update({k.session: k.pin for k in (edits.keep if edits else [])})
    drags = {sid: pin for sid, pin in (pinned or {}).items() if sid not in locked}
    off, gentle = breaks.sports_off(settings, week.start), breaks.sports_easy(settings, week.start)
    light = tune_ups.light_days(settings, week.start)
    if several is not None:
        light = several.light(light)
    if off or gentle or light:
        # A session kept on a day that is off or easy only now goes elsewhere.
        named = {s.id: s for s in sessions}
        pins = {
            sid: pin
            for sid, pin in pins.items()
            if sid not in named or break_refusal(off, gentle, named[sid], pin.day, light) is None
        }
    kept = {sid: pin for sid, pin in pins.items() if sid not in locked and sid not in retried and sid not in drags}
    solved = {p.session.id: (p.day, p.window) for p in last_solve.placements} if last_solve else {}
    fixed = fixed_events(settings, week, edits)
    if several is not None:
        fixed = several.fixed(fixed, edits)
        # The load budget takes only what is still open and the planner's to place: never a session done or over,
        # one the athlete put or kept somewhere, nor, in the evening re-plan, one the last solve placed.
        mine = {*locked, *retries, *retried, *kept, *drags, *(hold or {}), *(solved if movable is not None else ())}
        sessions = several.fit(sessions, mine, fixed)
    # Afresh, only a session already on a red readiness day counts as there: nothing else may be added to that day.
    settled = {sid: at for sid, at in solved.items() if at[0] in (red_days or set())} if afresh else solved
    stable = {**settled, **(previous or {})}
    weather = weather or {}
    elsewhere = edits.elsewhere(settings.zone(), week.start) if edits else set()
    # Only the movable sessions change: one the last solve dropped stays dropped.
    left_out = [s for s in sessions if s.id not in solved] if movable is not None and last_solve else []
    sessions = [s for s in sessions if s not in left_out]
    red = set(red_days or set())
    easy = {c.weekday for c in easier if c.weekday is not None}
    if movable is not None and stay:
        red |= set(range(7))  # nothing goes on a day the last solve didn't have it on
    if movable is not None and no_hard_days:
        own = {solved[sid][0] for sid in movable if sid in solved}
        easy |= set(no_hard_days) - own
    request = ScheduleRequest(
        week_start=week.start,
        sessions=sessions,
        primary=several.first if several is not None else "",
        windows=week_windows(settings, edits),
        fixed=fixed,
        # Home's forecast isn't the weather on a day away in another time zone.
        weather={k: v for k, v in weather.items() if k[0] not in elsewhere},
        previous=stable,
        move_cost=move_cost,
        # Not afresh, nor where ``previous`` says the session was somewhere else.
        stood={
            p.session.id: replace(Keep.of(p).pin, minutes=p.minutes)
            for p in (last_solve.placements if last_solve and not afresh else [])
            if p.session.id not in (previous or {})
        },
        locked=locked,
        first_open_day=first_open,
        opens=opens,
        red_days={d for d in red if d >= first_open},
        before=day_before(
            previous_week, settings.changeover_minutes, lifted.get(-1), today is None or today >= week.start
        ),
        leg_sets={d: n for d, n in lifted.items() if 0 <= d <= 6 and n >= LEG_SETS},
        kept=kept,
        # The evening re-plan: a kept session the forecast forces may go indoors at its day and time.
        kept_indoors={sid for sid in kept if sid in movable} if movable is not None else set(),
        pinned=drags,
        easy_days={d for d in easy if d >= first_open},
        # Where the athlete put or kept a session, it goes there.
        retried={sid for sid in {*retries, *postponed} if sid not in locked and sid not in kept and sid not in drags},
        recover_days={d for d in (recover_days or set()) if d >= first_open},
        changeover=settings.changeover_minutes,
        commute_off=edits.no_commute(settings) if edits else set(),
        # A session taken off a skipped commute goes into a window, unless the athlete put it somewhere.
        window_only={sid for sid in edits.skipped_sessions() if sid not in kept and sid not in drags}
        if edits
        else set(),
        away=edits.away_map() if edits else {},
        swaps=away_swaps(sessions, edits) if edits else {},
        off=off,
        gentle=gentle,
        light=light,
        raced=raced.stored() if raced is not None else None,
        switches=strength_versions(settings, [s for s in sessions if s.id not in locked], edits),
        as_planned=set(edits.as_planned) if edits else set(),
        runs_apart=settings.run_limit is not None,
        elsewhere=elsewhere,
        water=_open_water(settings, week, sessions, edits, locked, elsewhere, water_shut or {}),
    )
    schedule = solve(settings, request, hold={i: p for i, p in (hold or {}).items() if i not in locked | kept | drags})
    schedule.dropped += left_out
    if several is not None:
        schedule.plans_raced = several.raced()
    # A draft's pin on a session that has to stay (done, or started where the pin is already over) is never silently
    # lost: Review says it wasn't kept, and why.
    for sid in (pinned or {}).keys() & locked.keys():
        schedule.not_kept.setdefault(sid, "it has already started or is done, so it stays where it was")
    if last_solve is not None:
        before = {p.session.id: p for p in last_solve.placements}
        schedule.placements = [
            p
            if p.session.id in drags
            else water_move(week, _carried(p, before.get(p.session.id)), before.get(p.session.id), water_shut or {})
            if p.session.id in kept or (afresh and p.session.id in locked)
            else p
            if afresh
            else _weather_move(
                week,
                water_move(week, p, before.get(p.session.id), water_shut or {}),
                before.get(p.session.id),
                weather,
                weather_reasons or {},
                _place_words(settings, p),
            )
            for p in schedule.placements
        ]
    if last_solve is not None:
        changed = (set(edits.windows) | edits.away_days() | edits.hours_days()) if edits else set()
        hours_days = edits.hours_days() if edits else set()

        def fits(p: Placement, w: Window) -> bool:
            if closed(settings, p.session, p.day, w, request.away) is not None:
                return False
            if p.day not in hours_days:
                return True
            # Where a place's hours changed this week, the session's own time has to be inside them still.
            ranges = session_ranges(settings, request.away, p.session, p.day, p.span, p.indoor)
            return any(r.start <= p.start and p.end <= r.end for r in ranges)

        schedule.placements = _window_marks(schedule.placements, last_solve, changed, request.windows, fits)
    if request.away:
        schedule.placements = [_away_mark(p, request.away) for p in schedule.placements]
        schedule.tradeoffs = explain(settings, schedule, elsewhere=request.elsewhere, kept=set(request.kept))
    schedule.placements = [_switch_mark(p) for p in schedule.placements]
    # A retried session that no open day fits stays where it was missed.
    back = [
        _where_missed(s, retries[s.id], retried.get(s.id))
        for s in schedule.dropped
        if s.id in retried or (s.id in retries and (retries[s.id].weekday or 0) < first_open)
    ]
    if back:
        ids = {p.session.id for p in back}
        schedule.placements = sorted(schedule.placements + back, key=lambda p: (p.day, minute_of(p.start)))
        schedule.dropped = [s for s in schedule.dropped if s.id not in ids]
        schedule.tradeoffs = explain(settings, schedule, elsewhere=request.elsewhere, kept=set(request.kept))
    # Your call: what the athlete decides, with what they already answered this week.
    schedule.decisions = [
        d.as_dict()
        for d in decisions.find(
            settings, request, schedule, edits.accepted() if edits else None, edits.skipped() if edits else None
        )
    ]
    return schedule


def _window_marks(
    placements: list[Placement],
    last: Schedule,
    changed: set[int],
    windows: list[list[Window]],
    fits=lambda p, w: True,
) -> list[Placement]:
    """Mark the sessions a change to a day's windows (or a day away from home) moved ("Moved · was 6:00") or
    shortened ("Shorter · was 60 min at 19:15"): those whose last place no longer fits that day's windows, or what
    ``fits`` there. A mark stays while the session stays put and the week still changes some day; a session moved
    again keeps the mark from its first move, so "was" names where it was before the athlete's first change."""

    def still_fits(p: Placement) -> bool:
        if not p.minutes:  # wholly on the commute: no window to change
            return True
        w = next((w for w in windows[p.day] if w.name == p.window), None)
        return w is not None and w.start <= p.start and p.end <= w.end and fits(p, w)

    if not changed:
        return [
            replace(p, mark=None, mark_from=None, first_day=None, first_start=None, first_minutes=None)
            if p.mark or p.first_day is not None
            else p
            for p in placements
        ]
    before = {p.session.id: p for p in last.placements}
    out = []
    for p in placements:
        was = before.get(p.session.id)
        if was is None:
            out.append(p)
            continue
        # Where it was before the athlete's first change to the week's windows, carried through every re-plan since.
        if was.first_day is not None and was.first_start is not None and was.first_minutes is not None:
            day, at, minutes = was.first_day, was.first_start, was.first_minutes
        else:
            day, at, minutes = was.day, was.start, was.minutes
        p = replace(p, first_day=day, first_start=at, first_minutes=minutes)
        if (was.day, was.window, was.start, was.minutes) == (p.day, p.window, p.start, p.minutes):
            out.append(replace(p, mark=was.mark, mark_from=was.mark_from))
        elif (day, at, minutes) == (p.day, p.start, p.minutes) or (
            not was.mark and (was.day not in changed or still_fits(was))
        ):
            out.append(replace(p, mark=None, mark_from=None))
        else:
            where = format_clock(at) if day == p.day else f"{DAY_NAMES[day]} {format_clock(at)}"
            if p.minutes < minutes:
                out.append(replace(p, mark="Shorter", mark_from=f"was {minutes} min at {where}"))
            else:
                out.append(replace(p, mark="Moved", mark_from=f"was {where}"))
    return out


def _switch_mark(p: Placement) -> Placement:
    """A strength session switched to other muscles for a threshold test says what it was (`strength_versions`)."""
    if p.session.switched_from:
        return replace(p, mark="Switched", mark_from=f"was {p.session.switched_from}")
    return p


def _away_mark(p: Placement, away: dict[int, frozenset[str]]) -> Placement:
    """A session on a day away says so (`Placement.away`), and a version swapped in for it says what it was."""
    if p.day in away and not p.away:
        p = replace(p, away=True)
    if p.session.swapped_from:
        p = replace(p, mark="Swapped", mark_from=f"was {p.session.swapped_from}")
    return p


def away_swaps(sessions: list[Session], edits: WeekEdits) -> dict[str, Session]:
    """The versions of this week's sessions for its days away, by session id: gym strength as body-weight strength
    where there is no gym, and an easy or moderate ride as an easy run where there is no bike but running. Hard, key
    and long sessions and tests aren't swapped: they move to days at home. Not for sessions the athlete put back."""
    if not edits.away:
        return {}
    there = [set(a.there) for a in edits.away]
    no_gym = any(AwayThing.GYM not in t for t in there)
    runs = any(t & {AwayThing.RUN_OUTDOORS, AwayThing.TREADMILL} for t in there)
    out: dict[str, Session] = {}
    for s in sessions:
        if s.id in edits.unswapped:
            continue
        if s.sport is Sport.STRENGTH and no_gym and s.name != BODY_WEIGHT:
            out[s.id] = body_weight(s, swapped_from=f"gym, {s.minutes} min")
        elif s.sport is Sport.BIKE and runs and not (s.hard or s.key or s.long or s.test):
            minutes = max(20, round(s.minutes * RUN_FOR_RIDE / 5) * 5)
            what = s.name[:1].lower() + s.name[1:]
            out[s.id] = Session(
                s.id, Sport.RUN, "Easy run", minutes, Intensity.EASY, priority=s.priority,
                swapped_from=f"{what}, {s.minutes} min",
            )  # fmt: skip
    return out


def strength_versions(settings: Settings, sessions: list[Session], edits: WeekEdits | None) -> dict[str, list[Session]]:
    """The versions of this week's strength sessions for its threshold tests, by session id: upper body and core
    for a session that loads the legs (by a bike or run test), lower body and core for one that loads the arms,
    shoulders and back (by a swim test). The scheduler places one on a test's day or the day before
    (`solver._test_day_strength`). None with a fixed strength program, nor for sessions the athlete kept as
    planned (docs/training-science.md)."""
    tests = {s.sport for s in sessions if s.test}
    if not tests or settings.strength_fixed:
        return {}
    kept = set(edits.as_planned) if edits else set()
    out: dict[str, list[Session]] = {}
    for s in sessions:
        if s.sport is not Sport.STRENGTH or s.id in kept or s.switched_from:
            continue
        versions = []
        # Body-weight strength (no gym) keeps to body weight in its versions too.
        prefix = f"{BODY_WEIGHT}, " if s.name == BODY_WEIGHT else STRENGTH_PREFIX
        if s.legs and tests & {Sport.BIKE, Sport.RUN}:
            versions.append(replace(s, name=prefix + UPPER_AND_CORE, legs=False, switched_from=s.part))
        if s.upper and Sport.SWIM in tests:
            versions.append(replace(s, name=prefix + LOWER_AND_CORE, legs=True, switched_from=s.part))
        if versions:
            out[s.id] = versions
    return out


# A ride as a run: running costs more per minute (impact, a higher heart rate at the same effort), so three
# quarters of the time is about the same load (docs/training-science.md).
RUN_FOR_RIDE = 3 / 4


def _where(was: Placement, now: Placement) -> str:
    """ "6:00" on the same day, "Thu 6:00" from another."""
    return format_clock(was.start) if was.day == now.day else f"{DAY_NAMES[was.day]} {format_clock(was.start)}"


def _off_commute(week: Week, p: Placement, last: Placement, weather: dict, reasons, place: str) -> Placement:
    """The placement, saying so when bad weather on the commute legs took the session off them ("Thursday: commute
    run moved to the treadmill at 7:10"), with where it was for Undo."""
    before = leg_penalty(weather, last.day, last.legs)
    if before <= 0 or leg_penalty(weather, p.day, p.legs) >= before:
        return p
    bad = [leg for leg in last.legs if leg_penalty(weather, last.day, (leg,)) > 0]
    start, end = minute_of(bad[0].start), minute_of(bad[-1].start) + bad[-1].minutes
    reason = reasons(last.day, start, end) if callable(reasons) else reasons.get((last.day, start // 60))
    if reason and len(bad) > 1:
        reason = reason.replace(" forecast ", " forecast for both legs, ", 1)
    return replace(
        p,
        weather_change=describe_commute_off(
            week.start, p.session.sport.value, last.day, (p.day, p.window), bool(p.legs), place, p.start
        ),
        weather_reason=reason,
        was_day=last.day,
        was_window=last.window,
        was_start=last.start,
        was_indoor=last.indoor,
        was_legs=last.legs,
    )


def _place_words(settings: Settings, p: Placement) -> str:
    """Where a session moved, in a sentence: "the treadmill", "the trainer", "the evening"."""
    if not p.indoor:
        return f"the {p.window.lower()}"
    if (there := indoor_place(settings, p)) is not None:  # outside the home training hours, or nothing at home
        return f"the {FACILITY_LABELS[there].lower()}"
    if p.session.sport is Sport.RUN:
        return "the treadmill" if settings.home_treadmill else "an indoor run"
    return "the trainer" if settings.home_trainer else "an indoor ride"


def describe_windows(settings: Settings, day: int, windows: list[Window]) -> str:
    """How a day's windows this week differ from the usual ones: "no morning window, evening 19:00–21:00"."""
    usual = settings.windows(day)
    now = {w.name: w for w in windows}
    parts = []
    for w in usual:
        if w.name not in now:
            parts.append(f"no {w.name.lower()} window")
        elif (now[w.name].start, now[w.name].end) != (w.start, w.end):
            parts.append(f"{w.name.lower()} {now[w.name]}")
    names = {w.name for w in usual}
    parts += [f"{w.name.lower()} {w}" for w in windows if w.name not in names]
    return ", ".join(parts) or "the usual windows"


def _carried(p: Placement, last: Placement | None) -> Placement:
    """A kept session where the last solve had it: a move the weather made earlier (the evening re-plan took it
    indoors at its day and time) still shows, with its Undo."""
    if last is None or (last.day, last.window, last.start, last.indoor, last.legs) != (
        p.day,
        p.window,
        p.start,
        p.indoor,
        p.legs,
    ):
        return p
    return replace(
        p,
        weather_change=last.weather_change,
        weather_reason=last.weather_reason,
        was_day=last.was_day,
        was_window=last.was_window,
        was_start=last.was_start,
        was_indoor=last.was_indoor,
        was_legs=last.was_legs,
    )


def _open_water(
    settings: Settings,
    week: Week,
    sessions: list[Session],
    edits: WeekEdits | None,
    locked: dict[str, Pin],
    elsewhere: set[int],
    shut: dict,
) -> dict[str, Session]:
    """The open-water version of the week's one swim that can go there (`open_water.candidate`), by session id. None
    when that swim is already done or over, in the pool."""
    s = open_water.candidate(settings, week, sessions)
    if s is None or s.id in locked:
        return {}
    away = edits.away_days() if edits else set()
    spans = open_water.open_spans(settings, week.start, shut, elsewhere | away)
    if not spans:
        return {}
    wet = replace(s, name=OPEN_WATER_SWIM)
    return {s.id: open_water.version(s, spans, variant_of(season(settings), week, wet, edits))}


def water_move(week: Week, p: Placement, last: Placement | None, shut: dict) -> Placement:
    """The placement, saying so when the forecast took a swim out of open water: "Saturday: Open-water swim moved to
    the pool", with the forecast. No Undo (no place it was): the water stays shut in those hours."""
    if last is None or not last.in_open_water or p.weather_change:
        return p
    start = minute_of(last.start)
    reason = open_water.shut_reason(shut, last.day, start, start + last.minutes)
    if reason is None or (p.day, p.start, p.indoor) == (last.day, last.start, last.indoor):
        return p
    where = "to the pool" if p.indoor else ""
    if p.day != last.day:
        where = f"to {DAY_FULL[p.day]} {format_clock(p.start)}" + (", in the pool" if p.indoor else "")
    elif p.start != last.start:
        where = f"{where} at {format_clock(p.start)}" if where else f"to {format_clock(p.start)}"
    return replace(p, weather_change=f"{DAY_FULL[last.day]}: {last.session.name} moved {where}", weather_reason=reason)


def _weather_move(
    week: Week, p: Placement, last: Placement | None, weather: dict, reasons, place: str = "a window"
) -> Placement:
    """The placement, saying so if bad weather moved it from where the last solve put it or took it indoors.

    ``weather`` is the outdoor penalty per (day, hour); ``reasons(day, start, end)`` says what the forecast is
    for those hours of a day ("Freezing rain forecast 6:00–9:00."), or a dict of them by (day, hour).
    """
    if last is None:
        return p
    if last.legs and (last.legs != p.legs or last.day != p.day):
        # Off its legs, or onto the same legs of another day: the legs' own hours say why.
        return _off_commute(week, p, last, weather, reasons, place)
    if p.weather_change:  # said already (`water_move`)
        return p
    was, now = (last.day, last.window), (p.day, p.window)
    if was == now and last.indoor == p.indoor and last.legs == p.legs:
        # Unchanged: a move the weather made earlier still shows.
        return replace(
            p,
            weather_change=last.weather_change,
            weather_reason=last.weather_reason,
            was_day=last.was_day,
            was_window=last.was_window,
            was_start=last.was_start,
            was_indoor=last.was_indoor,
            was_legs=last.was_legs,
        )
    # The forecast over the hours each is outdoors: the part in a window, or an indoor brick's run off the bike.
    spans = last.outdoor_spans
    before = max((span_penalty(weather, last.day, a, b) for a, b in spans), default=0)
    after = max((span_penalty(weather, p.day, a, b) for a, b in p.outdoor_spans), default=0)
    if spans and before > 0 and (after < before or (p.indoor and not last.indoor)):
        bad = next((sp for sp in spans if span_penalty(weather, last.day, *sp) > 0), spans[0])
        if callable(reasons):
            reason = reasons(last.day, *bad)
        else:
            reason = reasons.get((last.day, bad[0] // 60))
        return replace(
            p,
            weather_change=describe_move(
                week.start,
                p.session.name,
                (*was, last.start),
                (*now, p.start),
                p.indoor,
                run_outdoors=p.run_outdoors,
            ),
            weather_reason=reason,
            was_day=last.day,
            was_window=last.window,
            was_start=last.start,
            was_indoor=last.indoor,
        )
    return p
