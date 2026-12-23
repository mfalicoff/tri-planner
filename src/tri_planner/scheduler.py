"""Weekly scheduler: places a week's sessions in the athlete's training windows with OR-Tools CP-SAT.

Each day has its windows (`settings.Window`). A window holds any number of sessions one after another, each with
a start time, with the changeover between them; other activities and blocked time sit in the day at their own times.
Hard rules are constraints. Soft rules are penalties in the objective. Every session may be dropped, at a cost above
any place it could take (`drop_cost`), so the solver always returns a week, and drops a session only when no place is
left for it; the athlete then decides (`decisions.py`).

Start times are on a 5-minute grid. Each way a session can happen (day, window, length, indoors or out, and for
outdoor sessions a stretch of start times with the same forecast) is one option with its own start variable,
limited to the starts where the session fits the window and, at a pool, gym or track, the opening hours. The
solver picks options and orders them; the start times are then packed as early as each window allows.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import date, time, timedelta
from enum import StrEnum
from time import perf_counter

from ortools.sat.python import cp_model

from . import tune_ups
from .daylight import dark, sun_times
from .races import BODY_WEIGHT, shortest
from .sessions import ALL_MUSCLES, Session, Sport
from .settings import (
    COUNTS_AS,
    DAY_FULL,
    DAY_NAMES,
    DIRECTION_LABELS,
    FACILITY_LABELS,
    ActivityIntensity,
    Commute,
    Direction,
    Facility,
    RacePriority,
    Settings,
    SlotName,
    TimeRange,
    Window,
    default_slot_times,
    format_clock,
    format_ranges,
    window_at,
)
from .workouts import brick_run, fast_running

SHORT_FACTOR = 0.8
# Start times the planner picks are on the quarter hour (:00, :15, :30, :45), so they read well in a calendar. A
# start fixed by something else (the end of an other activity or blocked time plus the changeover or the trip, a
# window or facility opening off the quarter hour) is used as it is only when the quarter hour after it leaves no
# room (`_grid_starts`); commute legs are at the leave times, and a session the athlete kept stays at its time.
GRID = 15
# Lengths change (a commute's trims) by this many minutes.
STEP = 5
DAY_MINUTES = 24 * 60
# What it costs not to keep a session where the athlete put it in a draft week (`ScheduleRequest.pinned`): above
# every soft-rule penalty Settings allows (50) and above dropping any one session (a long session, 100), so only a
# hard rule stops it.
DRAG_PIN = 150
# Dropping a session costs this and its priority at `DROP_PRIORITY` a point: above any sum of soft-rule costs a place
# can carry, so the planner never drops a session while a place exists (docs/training-science.md, "Your call").
# Between sessions that can't all fit, priority decides before how many go, and a key session outweighs every other
# session of the week together (`drop_cost`).
DROP = 1000
DROP_PRIORITY = 200
# The most priority a session has (a long session).
TOP_PRIORITY = 100
# Placing a session's version for a day away (a ride as a run, gym strength as body weight) instead of the session:
# above moving a session home, below dropping it.
SWAP_COST = 4
# Taken off for a swim in open water when it is open (`ScheduleRequest.water`): above a move and a third thing in a
# day, so it goes there over the pool, and below the rules that protect hard and long sessions.
OPEN_WATER_BONUS = 3
# A long session starting at this minute of the day or later is late (`Penalties.long_late`).
LATE = 12 * 60
# Race week: a key session (the race-pace ride and run) in the last two days before the race, or the openers and the
# shakeout on another day than the one before it, costs this much (docs/training-science.md, "Taper").
RACE_WEEK_COST = 3
# The window name of a session the commute legs cover whole: it has no part in a training window.
COMMUTE = "Commute"
# A set of commute legs carries a session alone when the legs come close to its length or run over it: under it,
# within the shorter of these minutes and this share of it; over it, up to double the session (`COMMUTE_OVER`), since
# the commute is the athlete's own transport and saves them a window (docs/training-science.md, commutes). Further
# off, the session goes in a window. Legs over the session take the extra from another easy session of the sport that
# week when there is one (`_trims`); otherwise the week's easy running or riding grows by it.
COMMUTE_SLACK = 10
COMMUTE_SLACK_SHARE = 0.2
# The most commute legs may carry, as a multiple of the easy session they replace.
COMMUTE_OVER = 2


def minute_of(t: time) -> int:
    return t.hour * 60 + t.minute


# After an other activity that runs past midnight, the next day's first session starts at least this long after it
# ends: a night's sleep (docs/training-science.md, "Activities past midnight"). Blocked time past midnight only
# keeps the changeover.
NIGHT_REST = 8 * 60


def night_after(fixed: list[FixedEvent], before: DayBefore | None, gap: int) -> dict[int, int]:
    """The minute each day's first session can start at the earliest, for days after something that ran past
    midnight: its real end plus a night's rest (`NIGHT_REST`) after an activity, or the changeover after blocked
    time. Monday's comes from the week before (`DayBefore.busy_until`)."""
    out: dict[int, int] = {}
    if before is not None and before.busy_until:
        out[0] = before.busy_until
    for f in fixed:
        if f.past_midnight and f.day < 6:
            out[f.day + 1] = max(out.get(f.day + 1, 0), morning_after(f, gap))
    return out


def morning_after(f: FixedEvent, gap: int) -> int:
    """The next day's first free minute after an event that ran past midnight (0 for one that didn't)."""
    if not f.past_midnight:
        return 0
    return f.past_midnight + (max(NIGHT_REST, gap) if f.kind is FixedKind.ACTIVITY else gap)


def busy_spans(fixed: list[FixedEvent], gap: int, before: DayBefore | None = None) -> dict[int, list[tuple[int, int]]]:
    """What the fixed events take of each day, with ``gap`` after each, including the morning after one that ran
    past midnight (`night_after`)."""
    spans: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for f in fixed:
        spans[f.day].append((minute_of(f.start), minute_of(f.start) + max(f.minutes, 1) + gap))
    for day, until in night_after(fixed, before, gap).items():
        spans[day].append((0, until))
    return spans


def clock(minutes: int) -> time:
    minutes = max(0, min(minutes, DAY_MINUTES - 1))
    return time(minutes // 60, minutes % 60)


def _time(value) -> time | None:
    if value is None or isinstance(value, time):
        return value
    return time.fromisoformat(value)


class FixedKind(StrEnum):
    ACTIVITY = "activity"
    RACE = "race"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class FixedEvent:
    """Something already in the day at its own time: an other activity, the race, or blocked time."""

    day: int
    start: time
    minutes: int
    kind: FixedKind
    label: str
    intensity: ActivityIntensity | None = None
    legs: bool = False
    # An activity that counts as a swim, ride or run (`OtherActivity.sport`): that sport's value, and the planned
    # session it takes the place of ("Long ride"; empty when it replaced none, `planner.count_activities`).
    sport: str | None = None
    counts_as: str = ""
    # It took the place of the week's long session of its sport: the long-session rules apply to its day.
    long: bool = False
    # Its activity's id, for skipping it this week.
    activity: str = ""
    # An event from the athlete's own calendar (`calendars.Item.key`), for hiding it; empty for anything else.
    calendar: str = ""
    # A race on the way to the main one (`Settings.tune_ups`): its priority, "B" or "C", and the minutes of each of its
    # sports. The main race is `FixedKind.RACE`.
    race: str = ""
    parts: tuple[tuple[str, int], ...] = ()
    # The sports of a C race that no planned session was left for it to take the place of.
    alone: tuple[str, ...] = ()

    @property
    def race_words(self) -> str:
        """ "Race" for the main one, "B race" or "C race" on the way to it; empty for anything else."""
        return f"{self.race} race" if self.race else "Race" if self.kind is FixedKind.RACE else ""

    @property
    def by_sport(self) -> dict[str, int]:
        """The minutes of training it counts as, by sport: an activity that counts as one, or a race's sports."""
        if self.kind is not FixedKind.ACTIVITY:
            return {}
        return dict(self.parts) if self.parts else {self.sport: self.minutes} if self.sport else {}

    @property
    def end(self) -> time:
        return clock(minute_of(self.start) + self.minutes)

    @property
    def span(self) -> TimeRange:
        return TimeRange(start=self.start, end=max(self.end, clock(minute_of(self.start) + 1)))

    @property
    def past_midnight(self) -> int:
        """The minutes it runs into the next day (a game from 23:30 for 2 hours: 90), else 0. ``end`` stops at the
        day's last minute; `real_end` is when it really ends."""
        return max(0, minute_of(self.start) + self.minutes - DAY_MINUTES)

    @property
    def real_end(self) -> time:
        """When it ends, on the next day's clock when it runs past midnight."""
        return clock(self.past_midnight) if self.past_midnight else self.end

    @property
    def hard(self) -> bool:
        return self.kind is FixedKind.RACE or (
            self.kind is FixedKind.ACTIVITY and self.intensity is ActivityIntensity.HARD
        )

    @property
    def hard_activity(self) -> bool:
        return self.kind is FixedKind.ACTIVITY and self.hard

    @property
    def counts_as_session(self) -> bool:
        return self.kind is not FixedKind.BLOCKED

    @classmethod
    def from_dict(cls, d: dict) -> FixedEvent:
        """Read a stored event, including ones saved in a slot, and as hockey games and practices."""
        d = dict(d)
        kind = d.pop("kind")
        intensity = d.pop("intensity", None)
        if kind in ("game", "practice"):
            kind = FixedKind.ACTIVITY
            intensity = ActivityIntensity.HARD if d.get("label", "").endswith("game") else ActivityIntensity.MODERATE
            d["legs"] = True
        if "slot" in d:  # saved before training windows: the slot's hours
            hours = default_slot_times()[SlotName(d.pop("slot"))]
            d["start"] = hours.start
            if kind == FixedKind.BLOCKED or not d.get("minutes"):
                d["minutes"] = hours.minutes
        return cls(
            **{
                **d,
                "start": _time(d["start"]),
                "minutes": int(d.get("minutes", 0)),
                "parts": tuple((sport, m) for sport, m in d.get("parts", ())),
                "alone": tuple(d.get("alone", ())),
            },
            kind=FixedKind(kind),
            intensity=ActivityIntensity(intensity) if intensity else None,
        )


# The working leg sets done in a day (imported, `macrofactor.leg_sets_done`) that count as leg strength
# (docs/training-science.md): fewer don't tire the legs.
LEG_SETS = 3


@dataclass(frozen=True)
class DayBefore:
    """The last day of the previous week, for the rules that cross into Monday."""

    hard: bool = False
    strength: bool = False
    # The muscle groups Sunday's strength worked (`Session.muscles`); empty with strength saved before they were
    # kept, which counts as every group.
    strength_muscles: tuple[str, ...] = ()
    # A hard other activity: a key session on Monday costs a penalty.
    hard_activity: bool = False
    # Leg strength or a leg-loading activity: no long session on Monday.
    legs: bool = False
    # Sunday's imported leg sets when they tired the legs (`LEG_SETS` or more), else 0.
    leg_sets: float = 0
    # A long session: a threshold test on Monday costs a penalty.
    long: bool = False
    # An activity or blocked time that ran past Sunday midnight: nothing on Monday starts before this minute
    # (`night_after`).
    busy_until: int = 0

    @classmethod
    def from_dict(cls, d: dict) -> DayBefore:
        d = dict(d)
        if "game" in d:  # saved before other activities
            d["hard_activity"] = d.pop("game")
        d["strength_muscles"] = tuple(d.get("strength_muscles") or ())
        return cls(**d)

    @property
    def muscles(self) -> frozenset[str]:
        """The muscle groups Sunday's strength worked: none without strength, every group when not known."""
        if not self.strength:
            return frozenset()
        return frozenset(self.strength_muscles) or ALL_MUSCLES


@dataclass(frozen=True)
class Leg:
    """A commute leg a session is partly or wholly done on: to work or home, at its fixed time and length."""

    direction: Direction
    start: time
    minutes: int

    @property
    def end(self) -> time:
        return clock(minute_of(self.start) + self.minutes)

    @property
    def label(self) -> str:
        """ "To work", "Home"."""
        return DIRECTION_LABELS[self.direction]

    @classmethod
    def from_dict(cls, d) -> Leg:
        if isinstance(d, Leg):
            return d
        return cls(Direction(d["direction"]), _time(d["start"]), int(d["minutes"]))


def _legs(value) -> tuple[Leg, ...]:
    return tuple(Leg.from_dict(leg) for leg in value or ())


@dataclass(frozen=True)
class Part:
    """One part of a placed session: a commute leg, or the time in a training window."""

    start: time
    minutes: int
    # The window's name, or the leg's ("To work", "Home").
    where: str
    leg: Leg | None = None

    @property
    def end(self) -> time:
        return clock(minute_of(self.start) + self.minutes)


@dataclass(frozen=True)
class Placement:
    session: Session
    day: int
    window: str
    start: time
    minutes: int
    indoor: bool
    shortened: bool
    weather_penalty: int = 0
    # Set when bad weather moved the session from where the last solve put it, or took it indoors:
    # what changed ("Friday: Hill repeats moved indoors") and why ("Freezing rain forecast 6:00–9:00.").
    weather_change: str | None = None
    weather_reason: str | None = None
    # Where the session was before the weather moved it, so Undo can put it back.
    was_day: int | None = None
    was_window: str | None = None
    was_start: time | None = None
    was_indoor: bool | None = None
    # Set when the athlete changed a day's windows for the week and that moved or shortened the session:
    # "Moved" or "Shorter", and from what ("was 6:00", "was 60 min at 19:15").
    mark: str | None = None
    mark_from: str | None = None
    # Where the session was before the athlete's first change to the week's windows (day, start, minutes), carried
    # through each re-plan while the week stays changed, so "was" names that place (`planner._window_marks`).
    first_day: int | None = None
    first_start: time | None = None
    first_minutes: int | None = None
    # On a day away from home (`ScheduleRequest.away`): an indoor run or ride is on what is there.
    away: bool = False
    # The commute legs the session is done on, in time order (`settings.Commute`). ``window``, ``start`` and
    # ``minutes`` are then the rest of it in a window that day; with no rest, ``window`` is `COMMUTE`, ``minutes`` 0
    # and ``start`` the first leg's.
    legs: tuple[Leg, ...] = ()
    # Where the commute legs were before the weather took the session off them, so Undo can put it back.
    was_legs: tuple[Leg, ...] = ()
    # Minutes taken off this session to make room for commute legs longer than another session of the sport.
    trimmed: int = 0
    # An indoor brick whose run off the bike is outdoors: no treadmill, gym or track for it then
    # (`brick_run_outdoors`). Its run meets the forecast; the ride is indoors.
    run_outdoors: bool = False

    @property
    def end(self) -> time:
        return clock(minute_of(self.start) + self.minutes)

    @property
    def outdoor_spans(self) -> list[tuple[int, int]]:
        """The minutes of the day (start, end) the session is outdoors: its commute legs, the part in a window when
        it is outdoors, or an indoor brick's run off the bike when that is outdoors. Sports that are never outdoors
        (swim, strength) have none."""
        if self.session.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            return []
        out = [(minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in self.legs]
        start, end = minute_of(self.start), minute_of(self.start) + self.minutes
        if self.minutes and not self.indoor:
            out.append((start, end))
        elif self.minutes and self.run_outdoors:
            out.append((end - brick_run(self.minutes), end))
        return sorted(out)

    @property
    def in_open_water(self) -> bool:
        """A swim in open water, not in a pool."""
        return self.session.open_water and not self.indoor

    @property
    def total_minutes(self) -> int:
        """The session's time: its commute legs and the rest in a window."""
        return self.minutes + sum(leg.minutes for leg in self.legs)

    @property
    def commute(self) -> bool:
        return bool(self.legs)

    @property
    def parts(self) -> list[Part]:
        """The legs and the time in a window, in time order."""
        out = [Part(leg.start, leg.minutes, leg.label, leg) for leg in self.legs]
        if self.minutes:
            out.append(Part(self.start, self.minutes, self.window))
        return sorted(out, key=lambda part: minute_of(part.start))

    @property
    def span(self) -> TimeRange:
        return TimeRange(start=self.start, end=max(self.end, clock(minute_of(self.start) + 1)))

    @property
    def pin(self) -> Pin:
        return Pin(
            self.day, self.window, self.start, self.minutes, self.indoor, self.legs, version=version_of(self.session)
        )

    @classmethod
    def from_dict(cls, d: dict, session: Session) -> Placement:
        """Read a stored placement, including ones saved in a slot before training windows."""
        d = {**d, "session": session}
        if "slot" in d:
            slot = SlotName(d.pop("slot"))
            d["window"] = LEGACY_WINDOW_NAMES[slot]
            d["start"] = default_slot_times()[slot].start
        was_slot = d.pop("was_slot", None)
        if was_slot:
            d["was_window"] = LEGACY_WINDOW_NAMES[SlotName(was_slot)]
            d["was_start"] = default_slot_times()[SlotName(was_slot)].start
        d["start"] = _time(d["start"])
        d["was_start"] = _time(d.get("was_start"))
        d["first_start"] = _time(d.get("first_start"))
        d["legs"] = _legs(d.get("legs"))
        d["was_legs"] = _legs(d.get("was_legs"))
        return cls(**d)


# The windows the three slots became (`settings.routine_from_slots`).
LEGACY_WINDOW_NAMES = {SlotName.AM: "Morning", SlotName.MID: "Midday", SlotName.PM: "Evening"}


@dataclass(frozen=True)
class Pin:
    """A session held at one place: its day, window, start time, length and whether indoors (None: either), and the
    commute legs it is done on, if any (then ``window``, ``start`` and ``minutes`` are the rest in a window)."""

    day: int
    window: str
    start: time
    minutes: int | None = None
    indoor: bool | None = None
    legs: tuple[Leg, ...] = ()
    # A draft pin at a time the athlete chose (`planner.DraftMove.at_time`): another start in its window costs as
    # much as another place (`DRAG_PIN`), so the re-plan keeps the time unless a hard rule stops it.
    exact: bool = False
    # The version of the session that was kept there (`version_of`): body weight on a day away, or other muscles by a
    # test. Empty: as planned.
    version: str = ""

    @property
    def place(self) -> tuple[int, str]:
        return (self.day, self.window)


@dataclass
class Schedule:
    week_start: date
    placements: list[Placement]
    fixed: list[FixedEvent]
    dropped: list[Session]
    tradeoffs: list[str]
    cost: int
    optimal: bool
    before: DayBefore | None = None
    # Sessions the athlete put somewhere in a draft (`ScheduleRequest.pinned`) that the solve couldn't keep there:
    # why, in plain words, by session id.
    not_kept: dict[str, str] = field(default_factory=dict)
    # Strength sessions dropped because a threshold test took the day they fit (`_test_drops`): the test's day, by
    # session id.
    test_drops: dict[str, int] = field(default_factory=dict)
    # Long sessions dropped because an other activity left no day for them (`blocked_by`): the activity's day and
    # start ("5@06:00"), by session id. The week says so and offers to skip that activity this week.
    blocked_by: dict[str, str] = field(default_factory=dict)
    # Why each other dropped session fit no day (`drop_reasons`): the rule or place that kept it off each day, by
    # session id.
    drop_reasons: dict[str, str] = field(default_factory=dict)
    # The trade-offs the athlete decides this week (Your call, `decisions.find`), JSON-ready: made by the re-plan
    # (`planner.plan`), which knows the athlete's earlier answers.
    decisions: list[dict] = field(default_factory=list)
    # What was done or over when the week's races on the way or the activities that count as a sport last changed
    # (`planner.Raced`), JSON-ready; None for a week without any.
    raced: dict | None = None
    # The request and the options this week was solved from (`solve`), for explaining it without making the options
    # again (`planner_details.Explainer.for_schedule`). Never stored.
    solved: tuple | None = field(default=None, repr=False, compare=False)
    # The planner details of this solve (`planner_details.build`), with "Show planner details" on: every choice and
    # the alternatives it was weighed against. Stored beside the week, not in it (`Store.save_schedule`).
    details: dict | None = field(default=None, repr=False, compare=False)

    def on(self, day: int) -> list[Placement | FixedEvent]:
        """Everything on a day, in time order."""
        items: list[Placement | FixedEvent] = [p for p in self.placements if p.day == day]
        items += [f for f in self.fixed if f.day == day]
        return sorted(items, key=lambda i: minute_of(i.start))

    def in_window(self, day: int, window: Window) -> list[Placement | FixedEvent]:
        """The sessions placed in a window, and the events that start inside it, in time order."""
        return [
            i
            for i in self.on(day)
            if (i.window == window.name if isinstance(i, Placement) else window.start <= i.start < window.end)
        ]

    @property
    def planned_minutes(self) -> int:
        """Swim, bike and run minutes planned: the sessions placed, and the other activities that count as one of
        those sports (a club ride), as done hours count them."""
        counted = sum(sum(f.by_sport.values()) for f in self.fixed)
        return sum(p.total_minutes for p in self.placements if p.session.endurance) + counted


@dataclass(frozen=True)
class _Option:
    session: Session
    day: int
    window: str
    minutes: int
    indoor: bool
    shortened: bool
    weather: int
    cost: int
    # The start times it may take, in minutes after midnight.
    starts: tuple[int, ...]
    # The commute legs it is partly or wholly done on; ``minutes`` is then the rest in the window (0: none).
    legs: tuple[Leg, ...] = ()
    # Minutes the legs run over the session (`commute_legs`), and minutes taken off a session to make up for that.
    over: int = 0
    trim: int = 0
    # Where it happens: the pool, gym or indoor track, or None at home, from the door or on a day away
    # (`session_place`). With travel times set, the trips there and back sit around it (`solve`).
    place: Facility | None = None
    # What ``cost`` is made of, by rule name (`Penalties` field names, or the scheduler's constants in lower case):
    # the planner details (`planner_details.py`) name each part. They add up to ``cost``.
    parts: tuple[tuple[str, int], ...] = ()


@dataclass
class ScheduleRequest:
    week_start: date
    sessions: list[Session]
    # The week's windows, Monday first (`Settings.windows`, with the week's own changes).
    windows: list[list[Window]] = field(default_factory=list)
    fixed: list[FixedEvent] = field(default_factory=list)
    # Penalty for being outdoors in each (day, hour), already scaled for forecast distance.
    weather: dict[tuple[int, int], int] = field(default_factory=dict)
    # Where the last solve put each session (day, window), to keep the week stable.
    previous: dict[str, tuple[int, str]] = field(default_factory=dict)
    # Where, when and how exactly the last solve had each session: among weeks that cost the same, it stays so
    # (`_nothing_moves`). Only a tie-breaker, never a cost.
    stood: dict[str, Pin] = field(default_factory=dict)
    # What moving a session from its ``previous`` place costs, when more than `Penalties.moved` (a steady re-plan).
    move_cost: int = 0
    # Sessions already done, pinned to where and when they happened.
    locked: dict[str, Pin] = field(default_factory=dict)
    # Sessions the athlete kept where they were by undoing a change the app made. A kept session goes only
    # there, with no weather or move penalty, even on a day that is over (a missed session put back). A place now
    # taken by a fixed event is ignored.
    kept: dict[str, Pin] = field(default_factory=dict)
    # Kept sessions the forecast now puts outdoors over a limit (the evening re-plan, `service.weather_replan`): each
    # may go indoors at its kept day and time instead, when it can, weighed against its weather penalty.
    kept_indoors: set[str] = field(default_factory=set)
    # Sessions the athlete put somewhere in a draft week: soft pins. Anywhere else costs `DRAG_PIN`, so the solver
    # keeps each one where it was put (in that window, at that start time if it can) unless a hard rule stops it,
    # and moves the rest of the week around it. Every pin it can't keep gets a reason (`Schedule.not_kept`).
    pinned: dict[str, Pin] = field(default_factory=dict)
    # Days that take no hard session (low readiness), unless one is already done there.
    easy_days: set[int] = field(default_factory=set)
    # Missed sessions a rule sends back into the open days (`adaptation.missed_sessions`). A hard one goes neither on
    # a day that holds a long session nor on a day in ``recover_days`` (a red readiness day and the day after it).
    retried: set[str] = field(default_factory=set)
    recover_days: set[int] = field(default_factory=set)
    # Days before this one are in the past: nothing new is placed there.
    first_open_day: int = 0
    # On ``first_open_day`` (today, in the week under way), nothing new starts before this minute (now): neither a
    # session in a window nor a commute leg.
    opens: int = 0
    # Red readiness days that are still open (today, when it's red): a session goes there only if the last solve
    # already had it there (`previous`) or the athlete put it there (`pinned`). A re-plan adds no training to them.
    red_days: set[int] = field(default_factory=set)
    # The last day of the previous week, so rules hold across the boundary.
    before: DayBefore | None = None
    # The working leg sets done on each day (imported) that tired the legs, `LEG_SETS` or more, planned or not.
    leg_sets: dict[int, float] = field(default_factory=dict)
    # Minutes between two things in a day.
    changeover: int = 10
    # The athlete's commute (`Settings.commute` when not given; set `no_commute` to plan without one).
    commute: Commute | None = None
    no_commute: bool = False
    # Days this week without a commute: skipped by the athlete, away from home, or with every usual window changed.
    commute_off: set[int] = field(default_factory=set)
    # Sessions that go into a window, never on the commute: taken off a commute the athlete skipped, by session id.
    window_only: set[str] = field(default_factory=set)
    # Days away from home, each with what there is there (`planner.AwayThing` values): the home facilities and
    # equipment in Settings don't count on them.
    away: dict[int, frozenset[str]] = field(default_factory=dict)
    # A version of a session for the days away (`Session.swapped_from`), by session id: placed there instead of
    # the session itself, at `SWAP_COST`.
    swaps: dict[str, Session] = field(default_factory=dict)
    # The open-water version of a swim (`open_water.version`), by session id: at `OPEN_WATER_BONUS` off, in the hours
    # it carries (`Session.water`), instead of the swim in the pool.
    water: dict[str, Session] = field(default_factory=dict)
    # Days away in another time zone (`planner.WeekEdits.elsewhere`): home's sunrise and sunset aren't theirs, so the
    # daylight rule leaves them alone.
    elsewhere: set[int] = field(default_factory=set)
    # The versions of each strength session for a threshold test (`planner.strength_versions`), by session id: placed
    # on a test's day or the day before, at `Penalties.test_day_switch`, instead of the session itself.
    switches: dict[str, list[Session]] = field(default_factory=dict)
    # Strength sessions the athlete kept as they were on a test's day (Undo of a switch or a drop): the test-day rule
    # (`_test_day_strength`) doesn't hold them.
    as_planned: set[str] = field(default_factory=set)
    # Running limited after an injury (`Settings.run_limit`): no runs on days in a row, a rest day between them.
    runs_apart: bool = False
    # Days off ill or injured (`breaks.py`): the sports off on each day, and the sports that are easy only on it, at the
    # start of the return.
    off: dict[int, frozenset[str]] = field(default_factory=dict)
    gentle: dict[int, frozenset[str]] = field(default_factory=dict)
    # The lighter days around a B race on the way, and its own day (`tune_ups.light_days`).
    light: dict[int, tune_ups.LightDay] = field(default_factory=dict)
    # What stood when the week's races or activities last changed, for the week it makes (`Schedule.raced`).
    raced: dict | None = None

    def the_commute(self, settings: Settings) -> Commute | None:
        if self.no_commute:
            return None
        return self.commute or settings.commute


def break_refusal(off: dict, gentle: dict, s: Session, day: int, light: dict | None = None) -> str | None:
    """Why a session can't go on a day off ill or injured, on an easy day of the return after it, or on a lighter day
    around a B race (`tune_ups.refusal`); None when it can."""
    sports = {"bike", "run"} if s.sport is Sport.BRICK else {s.sport.value}
    if sports & off.get(day, frozenset()):
        return f"{DAY_FULL[day]} is a day off: {_SPORT_OFF.get(s.sport, s.sport.value)} is off while you're out"
    easy = s.intensity.value == "easy" and not s.long
    if s.endurance and not easy and sports & gentle.get(day, frozenset()):
        return f"{DAY_FULL[day]} takes only easy, shorter sessions: you're easing back in"
    return tune_ups.refusal(light, s, day) if light else None


_SPORT_OFF = {Sport.SWIM: "swimming", Sport.BIKE: "cycling", Sport.RUN: "running", Sport.BRICK: "a brick"}


def drop_cost(req: ScheduleRequest, s: Session) -> int:
    """What leaving a session out of the week costs: `DROP` and its priority. A key session costs more than all the
    sessions that aren't key together, so none is dropped to make room for them, however many they are. One the
    athlete put somewhere in a draft is as safe as the week's most important key session, and a little more."""

    def by_priority(priority: int) -> int:
        return DROP + DROP_PRIORITY * priority

    pinned = s.id in req.pinned
    if not (s.key or pinned):
        return by_priority(s.priority)
    others = sum(by_priority(o.priority) for o in req.sessions if not o.key and o.id not in req.pinned)
    return others + (by_priority(max(s.priority, TOP_PRIORITY)) + DRAG_PIN if pinned else by_priority(s.priority))


def version_of(s: Session) -> str:
    """The name of a session's version for a day away, a test's day or open water; empty for the session as planned."""
    return s.name if s.switched_from or s.swapped_from or s.open_water else ""


def held_in_place(req: ScheduleRequest, options: list[_Option]) -> set[str]:
    """The kept sessions the week really holds where they were kept. One whose place can't take it any more is placed
    as usual (`_options`), and every rule applies to it as to any other session."""
    places: dict[str, set[tuple[int, str]]] = defaultdict(set)
    for o in options:
        places[o.session.id].add((o.day, o.window))
    return {sid for sid, pin in req.kept.items() if places.get(sid) == {pin.place}}


def _uses(session: Session) -> set[Sport]:
    if session.sport is Sport.BRICK:
        return {Sport.BIKE, Sport.RUN}
    return {session.sport}


def _merged(ranges: list[TimeRange]) -> list[TimeRange]:
    out: list[TimeRange] = []
    for r in sorted(ranges, key=lambda r: r.start):
        if out and r.start <= out[-1].end:
            if r.end > out[-1].end:
                out[-1] = TimeRange(start=out[-1].start, end=r.end)
        else:
            out.append(r)
    return out


def place_ranges(
    settings: Settings,
    day: int,
    span: TimeRange,
    sport: Sport,
    indoor: bool,
    away: frozenset[str] | None = None,
    body_weight: bool = False,
) -> list[TimeRange]:
    """Where in ``span`` a session can happen: outdoors anywhere in it; at a pool, gym or track only while open;
    at home (trainer, treadmill) only in the home training hours (`Settings.home_ranges`, any time without them).
    Strength without any gym is body weight at home, any time. Empty: it can't happen there that way.

    On a day ``away`` from home only what is there counts, at any time in the window: a pool, a gym, a treadmill,
    an indoor bike, running outdoors, the athlete's own bike. Body-weight strength needs nothing."""
    if away is not None:
        return [span] if _away_can(away, sport, indoor, body_weight) else []
    if sport is Sport.SWIM:
        return settings.open_ranges(day, span, Facility.POOL) if indoor else []
    if sport is Sport.STRENGTH:
        if not indoor:
            return []
        return settings.open_ranges(day, span, Facility.GYM) if settings.has_gym else [span]
    if not indoor:
        return [span]
    kit = settings.home_treadmill if sport is Sport.RUN else settings.home_trainer  # a ride or brick: the trainer
    home = settings.home_ranges(day, span) if kit else []
    away_from_home = [r for f in indoor_places(settings, sport) for r in settings.open_ranges(day, span, f)]
    return _merged(home + away_from_home)


def indoor_places(settings: Settings, sport: Sport) -> tuple[Facility, ...]:
    """The places away from home an indoor run, ride or brick can use: the indoor track for a run, and the gym only
    with the equipment the athlete ticked for it (`Settings.gym_bikes`, `Settings.gym_treadmills`), never assumed."""
    if sport is Sport.RUN:
        return (Facility.TRACK, Facility.GYM) if settings.gym_treadmills else (Facility.TRACK,)
    return (Facility.GYM,) if settings.gym_bikes else ()


def at_home(settings: Settings, day: int, sport: Sport, indoor: bool, away: frozenset[str] | None = None) -> bool:
    """Whether an indoor run, ride or brick on ``day`` can use the home treadmill or trainer."""
    if not indoor or away is not None:
        return False
    if sport is Sport.RUN:
        return settings.home_treadmill
    return sport in (Sport.BIKE, Sport.BRICK) and settings.home_trainer


def indoor_place(settings: Settings, p: Placement) -> Facility | None:
    """Where an indoor run, ride or brick at home happens: None on the home treadmill or trainer (it fits the home
    training hours), else the indoor track or gym open over its whole time, the place `place_ranges` let it go
    (MAZ-446: a 6:00 ride before home training starts is at the gym). None too when nothing else is open then."""
    sport = p.session.sport
    if not p.indoor or p.away or sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return None
    start, end = minute_of(p.start), minute_of(p.start) + p.minutes
    return _indoor_facility(settings, sport, p.day, start, end)


def _indoor_facility(settings: Settings, sport: Sport, day: int, start: int, end: int) -> Facility | None:
    """`indoor_place` for an indoor run, ride or brick at home from ``start`` to ``end``."""
    span = TimeRange(start=clock(start), end=clock(min(end, 24 * 60 - 1)))

    def covers(ranges: list[TimeRange]) -> bool:
        return any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in ranges)

    if at_home(settings, day, sport, True) and covers(settings.home_ranges(day, span)):
        return None
    return next((f for f in indoor_places(settings, sport) if covers(settings.open_ranges(day, span, f))), None)


def session_place(
    settings: Settings,
    away: dict[int, frozenset[str]] | None,
    s: Session,
    day: int,
    start: int,
    minutes: int,
    indoor: bool,
) -> Facility | None:
    """Where a session happens, for the travel to it: the pool or open water for a swim, the gym for strength
    (body weight is at home), the indoor track or gym for an indoor run or ride that isn't on the home
    treadmill or trainer (`indoor_place`); None at home, outdoors from the door, and on a day
    away, which keeps its own places."""
    if (away and day in away) or not minutes:
        return None
    if s.sport is Sport.SWIM:
        return Facility.OPEN_WATER if s.open_water and not indoor else Facility.POOL
    if s.sport is Sport.STRENGTH:
        body_weight = bool(s.swapped_from) or s.name == BODY_WEIGHT
        return Facility.GYM if settings.has_gym and not body_weight else None
    if not indoor:
        return None
    return _indoor_facility(settings, s.sport, day, start, start + minutes)


def travel_between(settings: Settings, a: Facility | None, b: Facility | None) -> int:
    """Minutes to get from place ``a`` to place ``b`` (None: home or the door): nothing within one building, else
    home from ``a`` and on to ``b``."""
    if settings.building(a) == settings.building(b):
        return 0
    return settings.travel_to(a) + settings.travel_to(b)


def placement_place(settings: Settings, p: Placement) -> Facility | None:
    """`session_place` of a placement."""
    if p.away:
        return None
    return session_place(settings, None, p.session, p.day, minute_of(p.start), p.minutes, p.indoor)


def home_hours_words(
    settings: Settings, session: Session, day: int, start: int, end: int, away: dict[int, frozenset[str]] | None = None
) -> str | None:
    """ "home training hours are 7:00–21:00" when a run, ride or brick could use the home treadmill or trainer but
    ``start``–``end`` (minutes after midnight) is outside the home training hours that day; None otherwise."""
    if not at_home(settings, day, session.sport, True, (away or {}).get(day)):
        return None
    hours = settings.home_on(day)
    if hours is None or any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in hours):
        return None
    if not hours:
        return f"no home training on {DAY_FULL[day]}"
    return f"home training hours are {format_ranges(hours)}"


def _away_can(there: frozenset[str], sport: Sport, indoor: bool, body_weight: bool) -> bool:
    if not there:  # nothing to train with: no training
        return False
    if sport is Sport.SWIM:
        return indoor and "pool" in there
    if sport is Sport.STRENGTH:
        return indoor and (body_weight or "gym" in there)
    run = ("treadmill" in there) if indoor else ("run_outdoors" in there)
    bike = ("indoor_bike" in there) if indoor else ("bike" in there)
    if sport is Sport.RUN:
        return run
    if sport is Sport.BIKE:
        return bike
    return bike and (run or "run_outdoors" in there)  # a brick: the ride, then the run (outdoors after an indoor ride)


def session_ranges(
    settings: Settings, away: dict[int, frozenset[str]] | None, s: Session, day: int, span: TimeRange, indoor: bool
) -> list[TimeRange]:
    """`place_ranges` for a session on a day of a week with days ``away`` (`ScheduleRequest.away`). A swim outdoors is
    in open water, in the hours its version carries (`Session.water`), never on a day away."""
    if s.sport is Sport.SWIM and not indoor:
        lo, hi = minute_of(span.start), minute_of(span.end)
        here = [(max(a, lo), min(b, hi)) for d, a, b in s.water if d == day and not (away and day in away)]
        return [TimeRange(start=clock(a), end=clock(b)) for a, b in here if a < b]
    body_weight = bool(s.swapped_from) or s.name == BODY_WEIGHT
    return place_ranges(settings, day, span, s.sport, indoor, (away or {}).get(day), body_weight)


def brick_run_outdoors(
    settings: Settings,
    away: dict[int, frozenset[str]] | None,
    s: Session,
    day: int,
    start: int,
    minutes: int,
    indoor: bool,
) -> bool:
    """Whether an indoor brick's run off the bike (its last `workouts.brick_run` minutes from ``start``) is outdoors:
    no home treadmill in its home training hours, no open gym or track, nor a treadmill on a day away. A brick is
    indoors only when both its parts are."""
    if s.sport is not Sport.BRICK or not indoor or not minutes:
        return False
    end = start + minutes
    run = (end - brick_run(minutes), end)
    ranges = place_ranges(
        settings, day, TimeRange(start=clock(run[0]), end=clock(run[1])), Sport.RUN, True, (away or {}).get(day)
    )
    return not any(
        minute_of(r.start) <= run[0] and (run[1] <= minute_of(r.end) or r.end == clock(run[1])) for r in ranges
    )


# An indoor run or ride at the gym or track rather than on the home trainer or treadmill costs this much: with the
# home training hours open later in the window, it goes there (MAZ-465), even with no travel time set.
AWAY_FROM_HOME = 1

# A threshold test outdoors weighs the forecast's penalty this many times: a test in heat, wind or rain reads low and
# sets every zone for the next block too easy (docs/training-science.md, Heat), so it goes to better hours or indoors
# before any other session would.
TEST_WEATHER = 2


def weather_weight(s: Session) -> int:
    """How many times a session outdoors weighs the forecast's penalty: a threshold test (`TEST_WEATHER`); a long
    session, out for hours in it, so freezing rain or heavy snow on the weekend still sends it indoors or to another
    day over `Penalties.long_on_weekday`; and a hard session, since heat strain and the risk of heat illness rise with
    intensity, so intervals go to cooler hours or indoors over a hard day back to back (MAZ-468)."""
    return TEST_WEATHER if s.test or s.long or s.hard else 1


def span_penalty(weather: dict[tuple[int, int], int], day: int, start: int, end: int) -> int:
    """The worst outdoor penalty of the hours ``start``–``end`` (minutes after midnight) touch on a day."""
    if not weather:
        return 0
    return max((weather.get((day, h), 0) for h in range(start // 60, (max(end, start + 1) - 1) // 60 + 1)), default=0)


def _grid_starts(
    ranges: list[TimeRange],
    minutes: int,
    busy: list[tuple[int, int]] | None = None,
    trips: tuple[int, ...] = (0,),
    at: int | None = None,
) -> list[int]:
    """The starts for ``minutes`` in each range: the quarter hours (`GRID`), and a start something else fixes when
    the quarter hour after it leaves no room before the range ends or the next thing ``busy`` starts. Those are the
    range's own start and the ends of ``busy`` (with its changeover) plus each of the ``trips``. ``at``: a start
    the athlete chose (a kept or pinned session's), taken as it is wherever it fits a range."""
    busy = busy or []
    starts: list[int] = []
    for r in ranges:
        a0, a1 = minute_of(r.start), minute_of(r.end)
        lo = math.ceil(a0 / GRID) * GRID
        hi = (a1 - minutes) // GRID * GRID
        starts.extend(range(lo, hi + 1, GRID))
        anchors = {a0} | {end + trip for _, end in busy for trip in trips}
        for a in sorted(anchors):
            if not a % GRID or not a0 <= a <= a1 - minutes:
                continue
            limit = min([a1] + [b0 for b0, _ in busy if b0 >= a])
            if a + minutes <= limit < math.ceil(a / GRID) * GRID + minutes:
                starts.append(a)
        if at is not None and a0 <= at <= a1 - minutes:
            starts.append(at)
    return sorted(set(starts))


def _union(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def ways(
    settings: Settings, away: dict[int, frozenset[str]] | None, s: Session, day: int, span: TimeRange, month: int
) -> list[tuple[bool, int]]:
    """(indoor, extra cost) for each way a session can happen in a window, in a week with days ``away``."""
    p = settings.penalties
    if s.open_water:
        return [(False, 0), (True, 0)]
    if s.sport in (Sport.SWIM, Sport.STRENGTH):
        return [(True, 0)]
    if s.sport is Sport.RUN:
        return [(False, 0), (True, p.long_run_indoor if s.long else p.indoor)]
    if settings.ride_outdoors(month) or not session_ranges(settings, away, s, day, span, True):
        return [(False, 0), (True, p.indoor)]
    return [(True, 0)]


def _window_options(
    settings: Settings,
    req: ScheduleRequest,
    s: Session,
    day: int,
    w: Window,
    minutes: int,
    cost: int,
    *,
    shortened: bool = False,
    legs: tuple[Leg, ...] = (),
    weather: int = 0,
    parts: tuple[tuple[str, int], ...] = (),
    at: int | None = None,
) -> list[_Option]:
    """The ways ``minutes`` of a session fit a window, each at ``cost`` plus its own: indoors, and outdoors one option
    per stretch of starts with the same forecast. ``legs`` and ``weather`` are the commute legs it comes with and
    their forecast's penalty. ``parts`` names what ``cost`` is made of (`_Option.parts`); ``at`` is a start the
    athlete chose there, kept even off the quarter hour."""
    p = settings.penalties
    month = (req.week_start + timedelta(days=day)).month
    light = None if day in req.elsewhere else day_light(settings, req.week_start, day)
    out: list[_Option] = []
    busy = busy_spans(req.fixed, req.changeover, req.before).get(day, [])
    for indoor, extra in ways(settings, req.away, s, day, w.span, month):
        ranges = session_ranges(settings, req.away, s, day, w.span, indoor)
        starts = _grid_starts(ranges, minutes, busy, trip_minutes(settings), at)
        if day == req.first_open_day and req.opens:
            starts = [st for st in starts if st >= req.opens]
        # Starts in a row with the same forecast, darkness, time of day and place are one option. A session at a
        # place leaves the trip there after the window opens and the trip home before it closes.
        groups: list[tuple[tuple, list[int]]] = []
        lo, hi = minute_of(w.start), minute_of(w.end)
        indoor_kit = indoor and s.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK)
        for st in starts:
            there = (
                session_place(settings, req.away, s, day, st, minutes, indoor)
                if settings.travels or indoor_kit
                else None
            )
            place = there if settings.travels else None  # the trips around it; none without travel times
            trip = settings.travel_to(place)
            if trip and (st - trip < lo or st + minutes + trip > hi):
                continue
            pen = 0 if indoor else span_penalty(req.weather, day, st, st + minutes) * weather_weight(s)
            # The home trainer or treadmill over the gym's or track's, where the home training hours allow it.
            terms: list[tuple[str, int]] = []
            if indoor_kit and there is not None:
                terms.append(("away_from_home", AWAY_FROM_HOME))
            if not indoor:
                terms.append(dark_term(settings, s, light, st, minutes, True))
            if brick_run_outdoors(settings, req.away, s, day, st, minutes, indoor):
                # The run off an indoor ride is outdoors: it meets the forecast and the dark.
                run = (st + minutes - brick_run(minutes), st + minutes)
                pen = span_penalty(req.weather, day, *run)
                terms.append(dark_term(settings, s, light, st, minutes, False))
            if s.long and st >= LATE:
                terms.append(("long_late", p.long_late))
            own = tuple(t for t in terms if t[1])
            key = (pen, own, place)
            if groups and groups[-1][0] == key and groups[-1][1][-1] == st - GRID:
                groups[-1][1].append(st)
            else:
                groups.append((key, [st]))
        for (pen, own, place), sts in groups:
            total = max(pen, weather)
            price = cost + extra + pen + weather + sum(c for _, c in own)
            way = (("long_run_indoor" if s.sport is Sport.RUN and s.long else "indoor", extra),)
            named = _named(*parts, *way, ("weather", pen), ("commute_weather", weather), *own)
            out.append(
                _Option(
                    s, day, w.name, minutes, indoor, shortened, total, price, tuple(sts), legs, place=place, parts=named
                )
            )
    return out


def _named(*parts: tuple[str, int]) -> tuple[tuple[str, int], ...]:
    """An option's cost parts (`_Option.parts`) without the zeros."""
    return tuple(t for t in parts if t[1])


def trip_minutes(settings: Settings) -> tuple[int, ...]:
    """The trips a session can start after, from the end of something fixed: none, and each place's travel time."""
    return (0, *sorted({m for m in settings.travel_minutes.values() if m > 0}))


def dark_cost(
    settings: Settings, s: Session, light: tuple[int, int] | None, start: int, minutes: int, ride_outdoors: bool
) -> int:
    """`dark_term`'s cost."""
    return dark_term(settings, s, light, start, minutes, ride_outdoors)[1]


def dark_term(
    settings: Settings, s: Session, light: tuple[int, int] | None, start: int, minutes: int, ride_outdoors: bool
) -> tuple[str, int]:
    """The daylight rule's cost of a session's outdoor minutes ``start``–``start + minutes`` (or of only an indoor
    brick's run off the bike, without ``ride_outdoors``), with the rule's name. Fast running in the dark
    (`workouts.fast_running`) costs `Penalties.fast_run_after_dark`, kept one below the session's priority so a last
    resort beats dropping it; easy running in the dark is free with `Settings.easy_runs_after_dark`; anything else
    outdoors in the dark (rides, a brick's ride, every run with the setting off) costs
    `Penalties.outdoors_after_dark`."""
    if light is None or not minutes or s.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return "outdoors_after_dark", 0
    p = settings.penalties
    end = start + minutes
    if s.sport is Sport.BRICK:
        ride, run = (start, end - brick_run(minutes)), (end - brick_run(minutes), end)
    elif s.sport is Sport.RUN:
        ride, run = None, (start, end)
    else:
        ride, run = (start, end), None
    ride_dark = ride_outdoors and ride is not None and dark(light, *ride)
    run_dark = run is not None and dark(light, *run)
    if run_dark and fast_running(s):
        return "fast_run_after_dark", max(min(p.fast_run_after_dark, s.priority - 1), p.outdoors_after_dark)
    if ride_dark or (run_dark and not settings.easy_runs_after_dark):
        return "outdoors_after_dark", p.outdoors_after_dark
    return "outdoors_after_dark", 0


def run_in_dark(settings: Settings, p: Placement, light: tuple[int, int] | None) -> bool:
    """Whether a placement's fast running is outdoors in the dark: the last resort Trade-offs owns up to."""
    if light is None or not p.minutes or not fast_running(p.session):
        return False
    if p.indoor and not p.run_outdoors:
        return False
    end = minute_of(p.start) + p.minutes
    start = end - brick_run(p.minutes) if p.session.sport is Sport.BRICK else minute_of(p.start)
    return dark(light, start, end)


def day_light(settings: Settings, week_start: date, day: int) -> tuple[int, int] | None:
    """Sunrise and sunset on a day of the week, in minutes after midnight; None without a location."""
    loc = settings.location
    if loc is None:
        return None
    return sun_times(week_start + timedelta(days=day), loc.latitude, loc.longitude, settings.zone())


def commute_eligible(session: Session) -> bool:
    """Easy aerobic runs and rides only: never hard, key or long sessions, or bricks."""
    return (
        session.commute
        and session.sport in (Sport.RUN, Sport.BIKE)
        and not (session.hard or session.key or session.long)
    )


def leg_penalty(weather: dict[tuple[int, int], int], day: int, legs: tuple[Leg, ...]) -> int:
    """The worst outdoor penalty of the legs' hours."""
    return max(
        (span_penalty(weather, day, minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in legs),
        default=0,
    )


def commute_slack(session: Session) -> int:
    """How far a session's commute legs may be from its length, over or under (`COMMUTE_SLACK`)."""
    return min(COMMUTE_SLACK, round(session.minutes * COMMUTE_SLACK_SHARE))


def commute_legs(commute: Commute, session: Session) -> list[tuple[tuple[Leg, ...], int]]:
    """Each set of legs a session can be done on, with the minutes left for a window (0: the legs carry it).

    Legs have a fixed length. A set uses only the legs the session needs (unless every commute day has both), and
    leaves nothing or at least the commute's ``min_remainder``. Legs within `commute_slack` under the session, or over
    it up to double its length (`COMMUTE_OVER`) when no set comes in at or under it, carry it alone. Bike legs don't
    follow the outdoor riding months: a commute is the athlete's own transport, ridden whenever they set it up
    (daylight and the weather still count).
    """
    leg = commute.minutes(session.sport.value)
    if leg is None:
        return []
    out = []
    for directions in commute.leg_sets():
        legs = tuple(Leg(d, commute.leaves(d), leg) for d in directions)
        if len(legs) > 1 and leg * (len(legs) - 1) >= session.minutes and len(commute.leg_sets()) > 1:
            continue  # one leg already covers it
        if commute_misfit(commute, session, len(legs)):
            continue
        rest = session.minutes - leg * len(legs)
        out.append((legs, rest if rest >= commute.min_remainder else 0))
    if any(leg * len(legs) <= session.minutes for legs, _ in out):
        # Legs over the session only when nothing comes in at or under it.
        out = [(legs, rest) for legs, rest in out if leg * len(legs) <= session.minutes]
    return out


def commute_misfit(commute: Commute, session: Session, legs: int) -> str | None:
    """Why ``legs`` legs don't carry the session (`commute_legs`): "would make it 80 min, more than double the 35
    planned", "would leave 15 min, too short on its own". None when they do, or with no leg for the sport."""
    leg = commute.minutes(session.sport.value)
    if leg is None:
        return None
    total = leg * legs
    rest = session.minutes - total
    if total > COMMUTE_OVER * session.minutes:
        return f"would make it {total} min, more than double the {session.minutes} planned"
    if commute_slack(session) < rest < commute.min_remainder:
        return f"would leave {rest} min, too short on its own"
    return None


def leg_in_dark(light: tuple[int, int] | None, leg: Leg) -> bool:
    """Whether a commute leg is before sunrise or after sunset (False without a location)."""
    if light is None:
        return False
    a = minute_of(leg.start)
    return a < light[0] or a + leg.minutes > light[1]


def _commute_options(
    settings: Settings,
    req: ScheduleRequest,
    s: Session,
    day: int,
    windows: list[Window],
    busy: list[tuple[int, int]],
    at: int | None = None,
) -> list[_Option]:
    """The ways a session can go on the commute on ``day``: its legs, and the rest in one of the day's windows."""
    commute = req.the_commute(settings)
    if commute is None or not commute_eligible(s) or day not in commute.days or day in req.commute_off:
        return []
    if s.id in req.window_only:
        return []
    p = settings.penalties
    moved = max(p.moved, req.move_cost)
    light = day_light(settings, req.week_start, day)
    out: list[_Option] = []
    for legs, rest in commute_legs(commute, s):
        spans = [(minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in legs]
        if any(_overlaps(a, b) for a in spans for b in busy):
            continue
        if day == req.first_open_day and any(a < req.opens for a, _ in spans):
            continue  # a leg already under way or over
        weather = leg_penalty(req.weather, day, legs)
        if weather and not commute.bad_weather:
            continue
        cost = -p.commute_bonus
        parts = [("commute_bonus", -p.commute_bonus)]
        if s.sport is Sport.BIKE and any(leg_in_dark(light, leg) for leg in legs):
            cost += p.outdoors_after_dark  # a ride home with lights: allowed, at the cost of any ride in the dark
            parts.append(("outdoors_after_dark", p.outdoors_after_dark))
        prev = req.previous.get(s.id)
        if not rest:
            if prev is not None and prev != (day, COMMUTE):
                cost += moved
                parts.append(("moved", moved))
            total = sum(leg.minutes for leg in legs)
            if total < s.minutes:
                cost += p.moved  # short of the planned length (legs over it pay for a trim): exact legs are better
                parts.append(("moved", p.moved))
            first = minute_of(legs[0].start)
            over = max(total - s.minutes, 0)
            cost += over // 10  # a point for each full 10 minutes over: legs closest to the session first
            parts.append(("commute_over", over // 10))
            named = _named(*parts, ("commute_weather", weather))
            out.append(
                _Option(
                    s, day, COMMUTE, 0, False, False, weather, cost + weather, (first,), legs, over=over, parts=named
                )
            )
            continue
        for w in windows:
            extra = moved if prev is not None and prev != (day, w.name) else 0
            out += _window_options(
                settings,
                req,
                s,
                day,
                w,
                rest,
                cost + extra,
                legs=legs,
                weather=weather,
                parts=(*parts, ("moved", extra)),
                at=at,
            )
    return out


def _rest(session: Session, legs: tuple[Leg, ...]) -> int:
    """The minutes of a session left for a window after its commute legs (all of it without legs)."""
    return max(session.minutes - sum(leg.minutes for leg in legs), 0) if legs else session.minutes


def _options(settings: Settings, req: ScheduleRequest) -> list[_Option]:
    p = settings.penalties
    moved = max(p.moved, req.move_cost)
    windows = req.windows or settings.routine.week()
    busy = busy_spans(req.fixed, 0, req.before)
    race_days = {f.day for f in req.fixed if f.kind is FixedKind.RACE}
    options: list[_Option] = []
    for s in req.sessions:
        if s.id in req.locked:
            pin = req.locked[s.id]
            swap = req.swaps.get(s.id)
            here = next((w for w in windows[pin.day] if w.name == pin.window), None) if pin.day < len(windows) else None
            if swap is not None and here is not None and closed(settings, s, pin.day, here, req.away) is not None:
                s = swap  # done or over on a day away: the version that was there
            options.append(
                _Option(
                    s,
                    pin.day,
                    pin.window,
                    pin.minutes if pin.minutes is not None else s.minutes,
                    bool(pin.indoor),
                    False,
                    0,
                    0,
                    (minute_of(pin.start),),
                    pin.legs,
                )
            )
            continue
        kept = req.kept.get(s.id) if s.id not in req.pinned else None
        if kept is not None:
            rest = _rest(s, kept.legs)
            here = [(minute_of(kept.start), minute_of(kept.start) + rest)] if rest else []
            here += [(minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in kept.legs]
            over = kept.day < req.first_open_day or (
                kept.day == req.first_open_day and minute_of(kept.start) < req.opens
            )
            raced = race_closes(req.fixed, kept.day) is not None and not over
            if raced or any(_overlaps(h, b) for h in here for b in busy[kept.day]):
                kept = None  # something else has its time, or the race moved to its day or before it
        first = len(options)
        lengths = [(s.minutes, False)]
        if s.long:
            lengths.append((int(round(s.minutes * SHORT_FACTOR / 5) * 5), True))
        mine = req.pinned.get(s.id) or kept
        for day in range(7):
            # The start the athlete chose that day, a valid start even off the quarter hour.
            chosen = minute_of(mine.start) if mine is not None and mine.day == day else None
            if kept is None or day != kept.day:
                if day < req.first_open_day or race_closes(req.fixed, day):
                    continue
                if day in req.easy_days and s.endurance and s.hard:
                    continue
                if day in req.recover_days and _retried_hard(req, s):
                    continue
                if break_refusal(req.off, req.gentle, s, day, req.light):
                    continue
                if day in req.red_days and _new_on(req, s, day):
                    continue
            today = windows[day] if day < len(windows) else []
            for w in today:
                for minutes, shortened in lengths:
                    cost = 0
                    parts = []
                    if shortened:
                        cost += p.shortened
                        parts.append(("shortened", p.shortened))
                    if s.long and day < 5:
                        cost += p.long_on_weekday
                        parts.append(("long_on_weekday", p.long_on_weekday))
                    cost += race_week_cost(s, day, race_days)
                    parts.append(("race_week_cost", race_week_cost(s, day, race_days)))
                    prev = req.previous.get(s.id)
                    if prev is not None and prev != (day, w.name):
                        cost += moved
                        parts.append(("moved", moved))
                    options += _window_options(
                        settings, req, s, day, w, minutes, cost, shortened=shortened, parts=tuple(parts), at=chosen
                    )
                    if (wet := req.water.get(s.id)) is not None and not shortened:
                        # The same swim in open water, where its version's hours allow it.
                        less = ("open_water_bonus", -OPEN_WATER_BONUS)
                        options += [
                            o
                            for o in _window_options(
                                settings,
                                req,
                                wet,
                                day,
                                w,
                                wet.minutes,
                                cost - OPEN_WATER_BONUS,
                                parts=(*parts, less),
                                at=chosen,
                            )
                            if not o.indoor
                        ]
            swap = req.swaps.get(s.id)
            if swap is not None and day in req.away and not break_refusal(req.off, req.gentle, swap, day, req.light):
                for w in today:
                    options += _window_options(
                        settings, req, swap, day, w, swap.minutes, SWAP_COST, parts=(("swap_cost", SWAP_COST),)
                    )
            for version in req.switches.get(s.id, []):
                for w in today:
                    options += _window_options(
                        settings,
                        req,
                        version,
                        day,
                        w,
                        version.minutes,
                        p.test_day_switch,
                        parts=(("test_day_switch", p.test_day_switch),),
                    )
            options += _commute_options(settings, req, s, day, today, busy[day], chosen)
        pin = req.pinned.get(s.id)
        if pin is not None:
            # Where the athlete put it, at their start time: no extra cost; elsewhere in that window (before or
            # after other sessions than they chose) as much as a move, or the drag pin for a time they chose;
            # anywhere else, or on the commute, the drag pin.
            at = minute_of(pin.start)
            exact = []
            for j in range(first, len(options)):
                o = options[j]
                if (o.day, o.window) == pin.place and not o.legs:
                    if at in o.starts:
                        exact.append(replace(o, starts=(at,)))
                    extra = ("drag_pin", DRAG_PIN) if pin.exact else ("moved", p.moved)
                    options[j] = replace(o, cost=o.cost + extra[1], parts=(*o.parts, extra))
                else:
                    options[j] = replace(o, cost=o.cost + DRAG_PIN, parts=(*o.parts, ("drag_pin", DRAG_PIN)))
            options += exact
        if kept is not None:
            # Only the kept place, as it was, with the soft costs it has there (MAZ-474: a keep means "don't move it
            # without asking", not "free"): a long session on a weekday, in the dark, indoors. Not a move, and the
            # forecast only as `_kept_weather` says. If it can't hold the session any more (a closed
            # facility, a shorter window, a leg that the weather or the commute settings rule out) the session is
            # placed as usual; on a day that is over it stays regardless.
            at = minute_of(kept.start)
            there = [
                o
                for o in options[first:]
                if (o.day, o.window) == kept.place
                and o.indoor == bool(kept.indoor)
                and not o.shortened
                and o.legs == kept.legs
                and (at in o.starts or (kept.legs and not o.minutes))
            ]
            # The version kept there; as planned when the week has no such version any more (home again, no test).
            versions = [v for v in (req.swaps.get(s.id), req.water.get(s.id), *req.switches.get(s.id, [])) if v]
            chose = next((v for v in versions if version_of(v) == kept.version), s)
            if not over and not any(version_of(o.session) == version_of(chose) for o in there):
                chose = s
            there = [o for o in there if version_of(o.session) == version_of(chose)]
            if there or over:
                # Indoors at the kept day and time, when the weather forces it and it can (`kept_indoors`).
                inside = [
                    replace(o, starts=(at,))
                    for o in options[first:]
                    if s.id in req.kept_indoors
                    and not over
                    and not kept.legs
                    and not kept.indoor
                    and (o.day, o.window) == kept.place
                    and o.indoor
                    and not o.shortened
                    and not o.legs
                    and at in o.starts
                    and o.weather == 0
                ]
                del options[first:]
                rest = _rest(chose, kept.legs)
                trim = 0
                if not kept.legs and kept.minutes is not None and kept.minutes < s.minutes and trimmable(s):
                    # Trimmed for commute legs (`_trims`): it stays as short, so the sport's minutes don't grow.
                    trim, rest = s.minutes - kept.minutes, kept.minutes
                indoor = bool(kept.indoor)
                # The forecast over its outdoor hours, so Trade-offs says when it is outdoors in bad weather. Only
                # with an indoor way to weigh it against does it cost anything.
                pen = 0 if over else _kept_weather(settings, req, chose, kept.day, at, rest, indoor, kept.legs)
                # The cheapest way there, as the place it is kept at (`session_place`: home over the gym when it can).
                own = (
                    ()
                    if over
                    else tuple(t for t in min(there, key=lambda o: o.cost).parts if t[0] not in _NOT_KEPT_COSTS)
                )
                options.append(
                    _Option(
                        chose,
                        kept.day,
                        kept.window,
                        rest,
                        indoor,
                        False,
                        pen,
                        (pen if inside else 0) + sum(c for _, c in own),
                        (at,),
                        kept.legs,
                        trim=trim,
                        parts=_named(*own, ("weather", pen if inside else 0)),
                        place=None
                        if over or not settings.travels
                        else session_place(settings, req.away, chose, kept.day, at, rest, indoor),
                    )
                )
                options += inside[:1]
            else:
                del options[first:]
                options += [o for o in _options(settings, _without_kept(req, s)) if o.session.id == s.id]
    return options + _trims(req, options)


# The costs of the kept place a kept session doesn't pay: it isn't a move, and the forecast is `_kept_weather`'s.
_NOT_KEPT_COSTS = frozenset({"moved", "drag_pin", "weather", "commute_weather"})


def _kept_weather(
    settings: Settings,
    req: ScheduleRequest,
    s: Session,
    day: int,
    start: int,
    minutes: int,
    indoor: bool,
    legs: tuple[Leg, ...],
) -> int:
    """The weather penalty of a kept session's outdoor hours: its legs, the part in a window when outdoors, or an
    indoor brick's run off the bike when that is outdoors."""
    if s.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return 0
    pen = leg_penalty(req.weather, day, legs) if legs else 0
    if minutes and not indoor:
        pen = max(pen, span_penalty(req.weather, day, start, start + minutes) * weather_weight(s))
    elif brick_run_outdoors(settings, req.away, s, day, start, minutes, indoor):
        pen = max(pen, span_penalty(req.weather, day, start + minutes - brick_run(minutes), start + minutes))
    return pen


def race_closes(fixed: list[FixedEvent], day: int) -> str | None:
    """Why the race leaves a day without training: it is race day, or comes after the race in race week (the week is
    built to lead up to it; docs/training-science.md, "Taper"). None when the day is open."""
    race = min((f.day for f in fixed if f.kind is FixedKind.RACE), default=None)
    if race is None or day < race:
        return None
    return "race day" if day == race else "after the race"


def race_week_cost(session: Session, day: int, race_days: set[int]) -> int:
    """Race week keeps the last days before the race light: the race-pace sessions early, the openers and the
    shakeout the day before."""
    race = min(race_days, default=None)
    if race is None or day > race:
        return 0
    if session.eve and day != race - 1:
        return RACE_WEEK_COST
    if session.key and day >= race - 2:
        return RACE_WEEK_COST
    return 0


def trimmable(session: Session) -> bool:
    """An easy run or ride that may give minutes to commute legs over another session (`_trims`)."""
    return session.sport in (Sport.RUN, Sport.BIKE) and not (
        session.hard or session.key or session.long or session.test
    )


def _trims(req: ScheduleRequest, options: list[_Option]) -> list[_Option]:
    """Shorter versions of the easy runs and rides in a window, 5 minutes at a time down to their shortest useful
    length, for each sport whose commute legs can run over a session: the legs' extra comes off one of them."""
    over: dict[Sport, int] = defaultdict(int)
    for o in options:
        over[o.session.sport] = max(over[o.session.sport], o.over)
    sessions = {s.id: s for s in req.sessions}
    out = []
    for o in options:
        s = o.session
        if not over[s.sport] or o.legs or o.shortened or o.trim or o.minutes != s.minutes:
            continue
        if sessions.get(s.id) is not s or s.id in req.locked or s.id in req.kept or not trimmable(s):
            continue
        for trim in range(STEP, over[s.sport] + STEP, STEP):
            if s.minutes - trim < shortest(s):
                break
            out.append(replace(o, minutes=s.minutes - trim, cost=o.cost + 1, trim=trim, parts=(*o.parts, ("trim", 1))))
    return out


def _new_on(req: ScheduleRequest, s: Session, day: int) -> bool:
    """Whether placing the session on ``day`` adds it there: the last solve had it on another day (or nowhere), and
    the athlete didn't put it there."""
    prev = req.previous.get(s.id)
    pin = req.pinned.get(s.id)
    return (prev is None or prev[0] != day) and (pin is None or pin.day != day)


def _retried_hard(req: ScheduleRequest, s: Session) -> bool:
    """A missed hard session a rule sends back into the open days."""
    return s.id in req.retried and s.endurance and s.hard


def _without_kept(req: ScheduleRequest, s: Session) -> ScheduleRequest:
    """The request for one session as if it had never been kept, everything else about the week the same."""
    return replace(req, sessions=[s], locked={}, kept={}, pinned={})


def solve(
    settings: Settings,
    req: ScheduleRequest,
    time_limit: float = 10.0,
    *,
    force: dict[int, int] | None = None,
    hold: dict[str, Pin] | None = None,
) -> Schedule:
    """The week: the options the solver picks (`_options`), with each hard rule a constraint and each soft rule a
    penalty. With "Show planner details" on (`Settings.show_planner_details`), the schedule carries why each choice
    was made (`planner_details.build`).

    ``force`` (for tests of the planner details) holds the options to place, by index in `_options`, each at its
    start: every other option is left out, so the solve only checks that week and prices it.

    ``hold`` (Undo) has places to put sessions back at, each at its exact start: only a hard rule, or something else
    there, keeps one from it. It is this solve's own preference, never a pin or a keep: no option carries its cost,
    so the week's cost, its reasons and Your call read as if the planner had chosen those places.

    Between weeks that cost the same, `_nothing_moves` takes the one closest to the last solve's
    (`ScheduleRequest.stood`).
    """
    began = perf_counter()
    pen = settings.penalties
    model = cp_model.CpModel()
    options = _options(settings, req)
    x = [model.new_bool_var(f"x{i}") for i in range(len(options))]
    start = [
        model.new_int_var_from_domain(cp_model.Domain.from_values(list(o.starts)), f"s{i}")
        for i, o in enumerate(options)
    ]

    by_session: dict[str, list[int]] = defaultdict(list)
    by_day: dict[int, list[int]] = defaultdict(list)
    for i, o in enumerate(options):
        by_session[o.session.id].append(i)
        by_day[o.day].append(i)

    objective: list = []
    placed: dict[str, cp_model.LinearExpr] = {}
    for s in req.sessions:
        idx = by_session.get(s.id, [])
        model.add(sum(x[i] for i in idx) <= 1)
        placed[s.id] = sum(x[i] for i in idx)
        if s.id in req.locked and idx:
            model.add(placed[s.id] == 1)
        # Dropping a session the athlete put somewhere costs as much as not keeping it there.
        objective.append(drop_cost(req, s) * (1 - placed[s.id]))

    # No two things at once in a day, with the changeover after each. Sessions already done stay where they
    # happened even if that overlaps something.
    gap = req.changeover
    fixed_spans = busy_spans(req.fixed, gap, req.before)
    for day in range(7):
        intervals = []
        # Each interval with the building it is in (None: home, the door, a leg, an activity or blocked time).
        placed_at: list[tuple[cp_model.IntervalVar, Facility | None]] = []
        # Fixed events can overlap each other (blocked time over an activity): they count as one stretch.
        taken = _union(fixed_spans[day])
        for a, b in taken:
            intervals.append(model.new_fixed_size_interval_var(a, b - a, f"f{day}_{a}"))
            placed_at.append((intervals[-1], None))
        # The trips to (there) and from (back) each building's sessions.
        there: dict[Facility, list[cp_model.IntervalVar]] = defaultdict(list)
        back: dict[Facility, list[cp_model.IntervalVar]] = defaultdict(list)
        for i in by_day.get(day, []):
            o = options[i]
            size = o.minutes + gap
            legs = [(minute_of(leg.start), minute_of(leg.start) + leg.minutes + gap) for leg in o.legs]
            locked = o.session.id in req.locked
            if locked:
                spans = legs + ([(o.starts[0], o.starts[0] + size)] if o.minutes else [])
                if any(_overlaps(here, t) for here in spans for t in taken):
                    continue
                taken.extend(spans)
            building = settings.building(o.place)
            if o.minutes:
                intervals.append(model.new_optional_fixed_size_interval_var(start[i], size, x[i], f"i{i}"))
                placed_at.append((intervals[-1], building))
                trip = settings.travel_to(o.place)
                if trip and not locked:
                    # The trip there before it, and the changeover and the trip home after it.
                    there[building].append(
                        model.new_optional_fixed_size_interval_var(start[i] - trip, trip, x[i], f"t{i}")
                    )
                    back[building].append(
                        model.new_optional_fixed_size_interval_var(start[i] + o.minutes, gap + trip, x[i], f"b{i}")
                    )
            for a, b in legs:
                intervals.append(model.new_optional_fixed_size_interval_var(a, b - a, x[i], f"l{i}_{a}"))
                placed_at.append((intervals[-1], None))
        if len(intervals) > 1:
            model.add_no_overlap(intervals)
        # Travel (`Settings.travel_minutes`): the trips to and from a building take time nothing elsewhere can use,
        # and the trip home from one building doesn't overlap the trip to another, so going from one place to
        # another takes both trips (via home) and the changeover. Within one building only the changeover counts:
        # its own trips may overlap its sessions and each other (a cumulative where each trip takes one unit and
        # anything elsewhere the whole capacity).
        buildings = sorted(set(there) | set(back), key=list(Facility).index)
        for building in buildings:
            own = there[building] + back[building]
            elsewhere = [iv for iv, b in placed_at if b != building]
            model.add_cumulative(own + elsewhere, [1] * len(own) + [len(own)] * len(elsewhere), len(own))
        for b1 in buildings:
            for b2 in buildings:
                if b1 != b2 and back[b1] and there[b2]:
                    model.add_no_overlap(back[b1] + there[b2])

    fixed_by_day: dict[int, list[FixedEvent]] = defaultdict(list)
    for f in req.fixed:
        fixed_by_day[f.day].append(f)

    def on_day(day: int, pred) -> cp_model.LinearExpr:
        return sum(x[i] for i in by_day.get(day, []) if pred(options[i]))

    # What is done stays as it was, whatever the rules say of it now (the most sessions a day lowered, the week's
    # sessions changed under it): a cap never asks less than what is done, and then the day takes nothing more.
    locked = [o for o in options if o.session.id in req.locked]

    def at_most_one(days: tuple[int, ...], pred) -> None:
        done = sum(1 for o in locked if o.day in days and pred(o))
        model.add(sum(on_day(day, pred) for day in days) <= max(1, done))

    hard_day = []
    strength = []
    for day in range(7):
        # One session per sport per day; a brick counts as a ride and a run, and an other activity that counts as a
        # sport (a club ride) as a session of it (sessions already done stay).
        counted = {sport for f in fixed_by_day[day] for sport in f.by_sport}
        for sport in (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH):
            at_most_one((day,), lambda o, sp=sport: sp in _uses(o.session))
            if sport.value in counted:
                model.add(
                    on_day(day, lambda o, sp=sport: sp in _uses(o.session) and o.session.id not in req.locked) == 0
                )
        at_most_one((day,), lambda o: o.session.endurance and o.session.hard)
        at_most_one((day,), lambda o: o.session.long)
        if any(f.long for f in fixed_by_day[day]):
            # An activity that is the week's long session (a club ride): no other long session that day.
            model.add(on_day(day, lambda o: o.session.long and o.session.id not in req.locked) == 0)

        fixed_count = sum(1 for f in fixed_by_day[day] if f.counts_as_session)
        count = on_day(day, lambda o: True) + fixed_count
        done_count = sum(1 for o in locked if o.day == day)
        model.add(count <= max(settings.max_sessions_per_day, fixed_count + done_count))
        third = model.new_int_var(0, 8, f"third{day}")
        model.add(third >= count - 2)
        objective.append(pen.third_session * third)

        h = model.new_bool_var(f"hard{day}")
        hard_sessions = [x[i] for i in by_day.get(day, []) if options[i].session.endurance and options[i].session.hard]
        # A hard day for the back-to-back rule: a hard session, a hard activity, or the race rehearsal (race effort).
        rehearsals = [x[i] for i in by_day.get(day, []) if options[i].session.rehearsal]
        if any(f.hard_activity for f in fixed_by_day[day]):
            # Hard session on a hard activity's day (`Penalties.hard_on_activity_day`); ones already done stay.
            objective.append(
                pen.hard_on_activity_day
                * sum(
                    x[i]
                    for i in by_day.get(day, [])
                    if hard_effort(options[i].session) and options[i].session.id not in req.locked
                )
            )
        if any(f.hard for f in fixed_by_day[day]):
            model.add(h == 1)
        else:
            for v in hard_sessions + rehearsals:
                model.add(h >= v)
            model.add(h <= sum(hard_sessions) + sum(rehearsals))
        hard_day.append(h)
        strength.append(on_day(day, lambda o: o.session.sport is Sport.STRENGTH))

        # A missed hard session made up never lands on the long-session day.
        for i in by_day.get(day, []):
            o = options[i]
            if _retried_hard(req, o.session):
                others = on_day(day, lambda q, sid=o.session.id: q.session.long and q.session.id != sid)
                model.add(x[i] + others <= 1)

        hard_and_long = model.new_bool_var(f"hardlong{day}")
        model.add(hard_and_long >= sum(hard_sessions) + on_day(day, lambda o: o.session.long) - 1)
        objective.append(pen.hard_with_long * hard_and_long)

        # Strength pairs with a hard day or a long day ("keep hard days hard").
        big = model.new_bool_var(f"big{day}")
        model.add(big >= h)
        for i in by_day.get(day, []):
            if options[i].session.long:
                model.add(big >= x[i])
        model.add(big <= h + on_day(day, lambda o: o.session.long))
        easy_strength = model.new_bool_var(f"easystr{day}")
        model.add(easy_strength >= strength[day] - big)
        objective.append(pen.strength_on_easy_day * easy_strength)

    before = req.before or DayBefore()
    if before.strength and req.first_open_day == 0:
        # No strength on Monday that works a muscle group Sunday's did. Once Monday is past, what happened there
        # stays, whatever last Sunday became.
        model.add(on_day(0, lambda o: bool(o.session.muscles & before.muscles) and o.session.id not in req.locked) == 0)
    if before.hard:
        objective.append(pen.hard_back_to_back * hard_day[0])
    if before.hard_activity:
        objective.append(pen.key_after_game * on_day(0, lambda o: o.session.key))

    for day in range(6):
        # Strength on two days running works different muscles (upper body one day, the legs the other): no muscle
        # group two days running (MAZ-471, docs/training-science.md).
        for group in ALL_MUSCLES:
            at_most_one((day, day + 1), lambda o, g=group: g in o.session.muscles)
        if req.runs_apart:
            # A run that can still move never comes the day before or after another run.
            for i in by_day.get(day, []) + by_day.get(day + 1, []):
                o = options[i]
                if Sport.RUN in _uses(o.session) and o.session.id not in req.locked:
                    other = day + 1 if o.day == day else day
                    model.add(x[i] + on_day(other, lambda q: Sport.RUN in _uses(q.session)) <= 1)

        both = model.new_bool_var(f"bb{day}")
        model.add(both >= hard_day[day] + hard_day[day + 1] - 1)
        objective.append(pen.hard_back_to_back * both)

        if any(f.hard_activity for f in fixed_by_day[day]):
            objective.append(pen.key_after_game * on_day(day + 1, lambda o: o.session.key))

    # The race rehearsal goes on fresh legs: no hard session and no long one the day before it (done sessions stay).
    def open_rehearsal(day: int) -> cp_model.LinearExpr:
        return on_day(day, lambda o: o.session.rehearsal and o.session.id not in req.locked)

    if before.hard or before.long:
        model.add(open_rehearsal(0) == 0)
    for day in range(6):
        # A day holds at most one long and one hard session: two at most, none with the rehearsal the next day.
        tiring = on_day(
            day,
            lambda o: o.session.id not in req.locked and (o.session.long or (o.session.endurance and o.session.hard)),
        )
        model.add(tiring + 2 * open_rehearsal(day + 1) <= 2)

    _long_run_longest(req, model, options, x)
    _fresh_legs(settings, req, model, options, x, start, by_day, fixed_by_day, on_day, objective)
    _test_day_strength(req, model, options, x, by_day)
    _long_first(settings, req, model, options, x, start, by_day, objective)
    _tired_legs(settings, req, model, options, x, start, by_day, fixed_by_day, objective)

    commute = req.the_commute(settings)
    if commute is not None:
        # The most commute days a week (more only when sessions already done on the commute have them).
        on_commute = [x[i] for i, o in enumerate(options) if o.legs]
        done = sum(1 for o in options if o.legs and o.session.id in req.locked)
        if on_commute:
            model.add(sum(on_commute) <= max(commute.max_days, done))
    # Legs over a session take their extra from another easy session of the sport when one can give it; otherwise
    # the week's easy running or riding grows by it (`COMMUTE_OVER`), at the cost of a move (as a trim costs). Nothing
    # is taken off beyond what the legs run over.
    for sport in {o.session.sport for o in options if o.over}:
        extra = sum(o.over * x[i] for i, o in enumerate(options) if o.over and o.session.sport is sport)
        given = sum(o.trim * x[i] for i, o in enumerate(options) if o.trim and o.session.sport is sport)
        most = sum(o.over for o in options if o.over and o.session.sport is sport)
        grew = model.new_bool_var(f"grew_{sport.value}")
        model.add(extra <= given + most * grew)
        model.add(given <= extra)
        objective.append(pen.moved * grew)

    objective.extend(o.cost * x[i] for i, o in enumerate(options) if o.cost)
    at_hold = [
        (i, minute_of(pin.start), model.new_bool_var(f"h{i}"))
        for i, o in enumerate(options)
        if (pin := (hold or {}).get(o.session.id)) is not None
        and (o.day, o.window, o.legs) == (pin.day, pin.window, tuple(pin.legs))
        and minute_of(pin.start) in o.starts
    ]
    # As the version it was there (a swim in the pool or in open water), when the week still has that one there.
    same = {i for i, _, _ in at_hold if version_of(options[i].session) == hold[options[i].session.id].version}
    kept_as = {options[i].session.id for i in same}
    at_hold = [h for h in at_hold if h[0] in same or options[h[0]].session.id not in kept_as]
    # Above what soft rules cost a place, and all of them together below dropping a session.
    hold_cost = min(DRAG_PIN, DROP // (len(at_hold) + 1))
    for i, at, here in at_hold:
        model.add_implication(here, x[i])
        model.add(start[i] == at).only_enforce_if(here)
        objective.append(-hold_cost * here)
    total = sum(objective)
    model.minimize(total)
    if force is not None:
        for i in range(len(options)):
            model.add(x[i] == (1 if i in force else 0))
            if i in force:
                model.add(start[i] == force[i])

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"Scheduler found no week: {solver.status_name(status)}")

    status_name, wall_time = solver.status_name(status), solver.wall_time
    stood = _nothing_moves(req, model, options, x, start, total, solver, time_limit) if force is None else None
    if stood is not None:
        solver, wall_time = stood, wall_time + stood.wall_time
    chosen = [(i, solver.value(start[i])) for i, _ in enumerate(options) if solver.boolean_value(x[i])]
    held = [i for i, _, here in at_hold if solver.boolean_value(here)]
    starts = _pack(
        settings, req, options, chosen, {*held, *(i for i, at in chosen if at == _stood_at(req, options[i]))}
    )
    placements = [
        Placement(
            o.session,
            o.day,
            o.window,
            clock(starts[i]),
            o.minutes,
            o.indoor,
            o.shortened,
            o.weather,
            legs=o.legs,
            trimmed=o.trim,
            run_outdoors=brick_run_outdoors(settings, req.away, o.session, o.day, starts[i], o.minutes, o.indoor),
        )
        for i, _ in chosen
        for o in [options[i]]
    ]
    placements.sort(key=lambda p: (p.day, minute_of(p.start)))
    done = {p.session.id for p in placements}
    dropped = [s for s in req.sessions if s.id not in done]
    schedule = Schedule(
        week_start=req.week_start,
        placements=placements,
        fixed=list(req.fixed),
        dropped=dropped,
        tradeoffs=[],
        cost=solver.value(total) + hold_cost * len(held),
        optimal=status == cp_model.OPTIMAL,
        before=req.before,
        raced=req.raced,
    )
    schedule.solved = (req, options)
    schedule.test_drops = _test_drops(req, options, schedule)
    schedule.blocked_by = blocked_by(req, schedule)
    schedule.drop_reasons = drop_reasons(settings, req, schedule)
    schedule.tradeoffs = explain(settings, schedule, elsewhere=req.elsewhere, kept=set(req.kept))
    schedule.not_kept = not_kept(settings, req, schedule)
    if settings.show_planner_details and force is None:
        from .planner_details import Solved, build  # it reads this module

        solved = Solved(status_name, schedule.cost, perf_counter() - began, wall_time)
        schedule.details = build(settings, req, options, {i: starts[i] for i, _ in chosen}, schedule, solved)
    return schedule


def _stood(req: ScheduleRequest, o: _Option) -> Pin | None:
    """Where the session of ``o`` stays as it was, when ``o`` is that place: where the athlete put it in a draft, else
    where the last solve had it. None for an option somewhere else."""
    pin = req.pinned.get(o.session.id) or req.stood.get(o.session.id)
    return pin if pin is not None and (o.day, o.window) == pin.place else None


def _stood_at(req: ScheduleRequest, o: _Option) -> int | None:
    """The start option ``o`` has when its session stays as it was; None when it can't start then, or is elsewhere."""
    pin = _stood(req, o)
    return at if pin is not None and (at := minute_of(pin.start)) in o.starts else None


def _as_it_was(o: _Option, pin: Pin) -> bool:
    """Whether ``o`` is the session as ``pin`` had it: its commute legs, length, indoors or out, and version."""
    return (
        o.legs == tuple(pin.legs)
        and pin.minutes in (None, o.minutes)
        and pin.indoor in (None, o.indoor)
        and version_of(o.session) == pin.version
    )


def _nothing_moves(req, model, options, x, start, total, solved, time_limit) -> cp_model.CpSolver | None:
    """The solved week again with the sessions as they were (`_stood`) wherever that costs the same: at their place,
    then at their start, then with the same legs, length and version. Sessions sharing a window can trade order at no
    cost, for example, and a re-plan with nothing changed would move them.

    Every session is where the solve put it or where it was, and the week costs no more (``total``), so an old place
    or start never wins over a rule, a better place or a time that has become worse: those are constraints and costs.
    It is a solve of its own rather than a cost in the first one, so no cost, reason or Planner details figure holds
    it. None when there is nothing to put back."""
    if not (req.stood or req.pinned):
        return None
    chosen = [i for i in range(len(options)) if solved.boolean_value(x[i])]
    if all(
        (pin := _stood(req, options[i])) is not None
        and _as_it_was(options[i], pin)
        and solved.value(start[i]) == minute_of(pin.start)
        for i in chosen
    ):
        return None
    best = solved.value(total)
    places = {(options[i].session.id, options[i].day, options[i].window) for i in chosen}
    same = []
    for i, o in enumerate(options):
        pin = _stood(req, o)
        if pin is None:
            if (o.session.id, o.day, o.window) not in places:
                model.add(x[i] == 0)
            continue
        same.append((4 + _as_it_was(o, pin)) * x[i])
        if (at := _stood_at(req, o)) is not None:
            here = model.new_bool_var(f"stay{i}")
            model.add_implication(here, x[i])
            model.add(start[i] == at).only_enforce_if(here)
            same.append(2 * here)
    if not same:
        return None
    model.add(total <= best)
    model.maximize(sum(same))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 1  # a few options a session: nothing to share out
    return solver if solver.solve(model) in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None


def _free_stretch(req: ScheduleRequest, day: int, events: list[FixedEvent]) -> int:
    """The longest stretch free of ``events`` in one of the day's windows, in minutes."""
    taken = _union([(minute_of(f.start), minute_of(f.start) + max(f.minutes, 1) + req.changeover) for f in events])
    best = 0
    for w in req.windows[day] if day < len(req.windows) else []:
        at, end = minute_of(w.start), minute_of(w.end)
        for a, b in taken:
            if b <= at or a >= end:
                continue
            best = max(best, a - at)
            at = max(at, b)
        best = max(best, end - at)
    return best


def blocked_by(req: ScheduleRequest, schedule: Schedule) -> dict[str, str]:
    """The dropped long sessions an other activity left no day for (MAZ-433): one that would fit on the activity's
    own day without it, or the day after it, which a leg-loading activity rules out (never the day before a long
    session). By session id, the activity's day and start ("5@06:00"); the first such activity, in time order."""
    out: dict[str, str] = {}
    activities = sorted(
        (f for f in req.fixed if f.kind is FixedKind.ACTIVITY), key=lambda f: (f.day, minute_of(f.start))
    )
    for s in schedule.dropped:
        if not (s.long and s.endurance) or s.id in req.locked:
            continue
        for f in activities:
            days = [f.day] + ([f.day + 1] if f.legs and f.day < 6 else [])
            for d in days:
                if d < req.first_open_day:
                    continue
                others = [g for g in req.fixed if g.day == d and g is not f]
                if d == f.day + 1 and any(g.legs for g in req.fixed if g.day == d - 1 and g is not f):
                    continue  # another leg-loading activity rules it out too
                if _free_stretch(req, d, others) >= s.minutes:
                    out[s.id] = f"{f.day}@{format_clock(f.start)}"
                    break
            if s.id in out:
                break
    return out


def hard_effort(session: Session) -> bool:
    """A hard swim, ride or run, or the race rehearsal brick (at race effort): never on a hard activity's day when
    another day has room (`Penalties.hard_on_activity_day`)."""
    return (session.endurance and session.hard) or session.rehearsal


def tires_legs(session: Session) -> bool:
    """Leg strength or a long session: what a session that needs fresh legs doesn't follow."""
    return session.long or (session.sport is Sport.STRENGTH and session.legs)


# An other activity's sport in words, for "counts as".
SPORT_NOUNS = {"swim": "swimming", "bike": "riding", "run": "running"}

# The muscles a threshold test needs fresh, in a sentence: "it would tire the legs the run test needs fresh".
MUSCLE_WORDS = {Sport.SWIM: "the arms and shoulders", Sport.BIKE: "the legs", Sport.RUN: "the legs"}


def named_test(session: Session) -> str:
    """ "the run test"."""
    return f"the {session.sport.value} test"


def swim_test(session: Session) -> bool:
    return session.test and session.sport is Sport.SWIM


def loads_test(strength: Session, test: Session) -> bool:
    """Whether a strength session loads the muscles a threshold test needs fresh: the legs for a bike or run test,
    the arms, shoulders and back for a swim test."""
    if strength.sport is not Sport.STRENGTH:
        return False
    return (leg_test(test) and strength.legs) or (swim_test(test) and strength.upper)


def _test_day_strength(req, model, options, x, by_day) -> None:
    """Strength on a threshold test's day (hard): none that loads the test's muscles (`loads_test`). The session
    switches to muscles the test doesn't use (`ScheduleRequest.switches`), goes on another day, or is dropped. A
    switched version only goes on a test's day or the day before one that needs it: with no test near, the session
    is as planned. Not for sessions the athlete kept as planned (`as_planned`), nor between two sessions already done
    or kept where they were, nor for a switched version already done, started or kept."""
    fixed_place = set(req.locked) | held_in_place(req, options)

    def tests_on(day: int, kind, fixed_too: bool = True) -> cp_model.LinearExpr:
        if not 0 <= day <= 6:
            return 0
        return sum(
            x[i]
            for i in by_day.get(day, [])
            if kind(options[i].session) and (fixed_too or options[i].session.id not in fixed_place)
        )

    for day in range(7):
        for i in by_day.get(day, []):
            s = options[i].session
            if s.sport is not Sport.STRENGTH:
                continue
            if s.switched_from and s.id not in fixed_place:
                # A switched version already done, started or kept there stays, even once the week holds no test near
                # it (the race moved and the week is no longer a test week).
                kind = leg_test if not s.legs else swim_test
                model.add(x[i] <= tests_on(day, kind) + tests_on(day + 1, kind))
            if s.id in req.as_planned:
                continue
            fixed_too = s.id not in fixed_place
            for kind, loads in ((leg_test, s.legs), (swim_test, s.upper)):
                if loads:
                    model.add(x[i] + tests_on(day, kind, fixed_too) <= 1)


def _test_drops(req: ScheduleRequest, options: list[_Option], schedule: Schedule) -> dict[str, int]:
    """The strength sessions dropped because of a test's day (`_test_day_strength`): it had a place on that day,
    loads the test's muscles, and no other strength session that day, or next to it working the same muscles, kept it
    off (one a day, no muscle group two days running). The test's day, by session id."""
    out: dict[str, int] = {}
    tests = [p for p in schedule.placements if p.session.test]
    lifts = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH]
    for s in schedule.dropped:
        if s.sport is not Sport.STRENGTH or s.id in req.as_planned:
            continue
        days = {o.day for o in options if o.session.id == s.id and not o.session.switched_from}
        days = {
            d
            for d in days
            if not any(p.day == d or (abs(p.day - d) == 1 and p.session.muscles & s.muscles) for p in lifts)
        }
        test = next((p for p in tests if p.day in days and loads_test(s, p.session)), None)
        if test is not None:
            out[s.id] = test.day
    return out


def _fresh_legs(settings, req, model, options, x, start, by_day, fixed_by_day, on_day, objective) -> None:
    """Tests and key interval sessions on fresh legs (`Session.fresh`, docs/training-science.md).

    Hard: a threshold test never comes after leg strength or a long session the same day; it goes first, or on
    another day. Soft (`test_not_fresh`): a test after a hard activity earlier the same day; a bike or run test the
    day after leg strength (hard too: `solve`), a long session or a hard or leg-loading activity, or after a
    leg-loading one earlier the same day (the swim test needs the arms more than the legs); a swim test the day after
    strength that loads the arms, shoulders and back. What comes later the same day doesn't tire the legs the test
    uses. Soft (`test_day_full`): a test on a full day, with two other things (sessions or activities). Soft
    (`key_after_strength`): a key interval session after leg strength the same day. A bike or run test after leg
    strength, earlier the same day or the day before, is `_tired_legs`. Sessions already done, or kept where they
    were, don't bind each other by the hard rule; a kept session still pays the soft costs (MAZ-474).
    """
    pen = settings.penalties
    fixed_place = set(req.locked) | held_in_place(req, options)
    done = set(req.locked)

    for day in range(7):
        idx = by_day.get(day, [])
        tired = [i for i in idx if tires_legs(options[i].session) and options[i].minutes]
        fresh = [i for i in idx if options[i].session.fresh and options[i].minutes]
        # Whether a key session follows leg strength today (there is at most one of each in a day).
        after_strength = None
        for j in fresh:
            sj = options[j].session
            for i in tired:
                si = options[i].session
                if si.id == sj.id:
                    continue
                if sj.test:
                    if leg_test(sj) and leg_lift(si):
                        continue  # tired legs (`_tired_legs`)
                    if si.id in fixed_place and sj.id in fixed_place:
                        continue
                    # The test starts before the other one does (they never overlap).
                    model.add(start[j] < start[i]).only_enforce_if([x[i], x[j]])
                elif si.sport is Sport.STRENGTH and not (si.id in done and sj.id in done):
                    if after_strength is None:
                        after_strength = model.new_bool_var(f"keyafterstr{day}")
                        objective.append(pen.key_after_strength * after_strength)
                    model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], after_strength.Not()])

        # A bike or run test before any other run, ride or strength session the same day (soft, `test_not_fresh`; a
        # swim is fine): it goes first, or Trade-offs says why not (`test_after`).
        second = None
        for j in idx:
            sj = options[j].session
            if not (leg_test(sj) and options[j].minutes):
                continue
            for i in idx:
                si = options[i].session
                if si.id == sj.id or not before_test(si) or (si.id in done and sj.id in done):
                    continue
                if tires_legs(si) and options[i].minutes:
                    continue  # already hard above, or tired legs
                if second is None:
                    second = model.new_bool_var(f"testsecond{day}")
                    objective.append(pen.test_not_fresh * second)
                begins = [minute_of(leg.start) for leg in options[i].legs]
                if options[i].minutes:
                    model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], second.Not()])
                for b in begins:
                    if min(options[j].starts) >= b:
                        model.add(x[i] + x[j] <= 1 + second)
                    elif max(options[j].starts) >= b:
                        model.add(start[j] < b).only_enforce_if([x[i], x[j], second.Not()])

        # A test after a hard activity earlier the same day; a bike or run test after a leg-loading one earlier
        # the same day or the day before. An activity later the same day doesn't count.
        for i in idx:
            o = options[i]
            if not (o.session.test and o.minutes):
                continue
            if _activity_reason(o.session, day, req.fixed, req.before, after=None) is not None:
                objective.append(pen.test_not_fresh * x[i])
                continue
            earliest = min((minute_of(f.start) for f in fixed_by_day[day] if _tires_test(o.session, f)), default=None)
            if earliest is None or max(o.starts) < earliest:
                continue
            if min(o.starts) >= earliest:
                objective.append(pen.test_not_fresh * x[i])
                continue
            late = model.new_bool_var(f"testlate{i}")
            model.add(start[i] < earliest).only_enforce_if([x[i], late.Not()])
            objective.append(pen.test_not_fresh * late)

        # A test on a full day: two other things that day (sessions or activities).
        if any(options[i].session.test and options[i].minutes for i in idx):
            tests = on_day(day, lambda o: o.session.test and bool(o.minutes))
            count = on_day(day, lambda o: True) + sum(1 for f in fixed_by_day[day] if f.counts_as_session)
            full = model.new_bool_var(f"testfull{day}")
            # A day holds at most one test (one hard session), and fewer than ten things.
            model.add(count <= 2 + 10 * full + 10 * (1 - tests))
            objective.append(pen.test_day_full * full)
        if day > 0:
            # A long session the day before (leg strength the day before is tired legs).
            both = model.new_bool_var(f"testafter{day}")
            model.add(
                both >= on_day(day, lambda o: leg_test(o.session)) + on_day(day - 1, lambda o: o.session.long) - 1
            )
            objective.append(pen.test_not_fresh * both)
            # A swim test the day after strength that loads the arms, shoulders and back.
            arms = model.new_bool_var(f"swimafter{day}")
            upper = on_day(day - 1, lambda o: o.session.sport is Sport.STRENGTH and o.session.upper)
            model.add(arms >= on_day(day, lambda o: swim_test(o.session)) + upper - 1)
            objective.append(pen.test_not_fresh * arms)


def _placed_minutes(o: _Option) -> int:
    """An option's minutes, its commute legs included."""
    return o.minutes + sum(leg.minutes for leg in o.legs)


def _long_run_longest(req, model, options, x) -> None:
    """The long run is the week's longest run (hard, docs/training-science.md): no other run is placed longer than
    it, so a shortened long run never ends up shorter than the race-pace or easy run the week kept. Sessions already
    done, or kept where they were, don't bind each other."""
    fixed_place = set(req.locked) | held_in_place(req, options)
    runs: dict[str, list[int]] = defaultdict(list)
    for i, o in enumerate(options):
        if o.session.sport is Sport.RUN:
            runs[o.session.id].append(i)
    for long in {o.session.id for o in options if o.session.sport is Sport.RUN and o.session.long}:
        for length in {_placed_minutes(options[i]) for i in runs[long]}:
            these = [x[i] for i in runs[long] if _placed_minutes(options[i]) == length]
            for other, idx in runs.items():
                if other == long or (other in fixed_place and long in fixed_place):
                    continue
                longer = [x[i] for i in idx if _placed_minutes(options[i]) > length]
                if longer:
                    model.add(sum(these) + sum(longer) <= 1)


def _long_first(settings, req, model, options, x, start, by_day, objective) -> None:
    """A long session before upper-body strength the same day (soft, `long_after_strength`): strength after it, or on
    another day (docs/training-science.md); leg strength before it is tired legs (`_tired_legs`). A day holds at most
    one of each. Sessions already done don't bind each other; a kept session pays it (MAZ-474)."""
    done = set(req.locked)
    for day in range(7):
        idx = by_day.get(day, [])
        longs = [i for i in idx if options[i].session.long and options[i].minutes]
        lifts = [i for i in idx if options[i].session.sport is Sport.STRENGTH and not options[i].session.legs]
        lifts = [i for i in lifts if options[i].minutes]
        after = None
        for j in longs:
            for i in lifts:
                if options[i].session.id in done and options[j].session.id in done:
                    continue
                if after is None:
                    after = model.new_bool_var(f"longafterstr{day}")
                    objective.append(settings.penalties.long_after_strength * after)
                model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], after.Not()])


def leg_lift(session: Session) -> bool:
    """Leg strength: what tires the legs a long session or a bike or run test needs (`_tired_legs`)."""
    return session.sport is Sport.STRENGTH and session.legs


def tired_target(session: Session) -> bool:
    """A session that wants rested legs: a long one, or a bike or run test (`_tired_legs`)."""
    return session.long or leg_test(session)


def _tired_legs(settings, req, model, options, x, start, by_day, fixed_by_day, objective) -> None:
    """Tired legs (soft, `Penalties.tired_legs`, MAZ-474): one rule for leg fatigue before a long session or a bike or
    run test. Leg strength earlier the same day or the day before costs the same, once a day; so does a leg-loading
    other activity before a long session (earlier the same day, the day before, or last Sunday), and leg strength
    before an activity that is the long session (a club ride). A leg-loading activity before a test is
    `test_not_fresh`. Leg sets done and imported (`ScheduleRequest.leg_sets`) count like leg strength, planned or
    not, on the day of a session still to do or the day before it. Sessions already done don't bind each other; a
    kept one pays it, and it asks (Your call)."""
    done = set(req.locked)
    before = req.before or DayBefore()
    for day in range(7):
        idx = by_day.get(day, [])
        targets = [i for i in idx if tired_target(options[i].session)]
        long_events = [f for f in fixed_by_day[day] if f.long]
        if not targets and not long_events:
            continue
        lifts = [i for i in idx if leg_lift(options[i].session)]
        lifts_before = [i for i in by_day.get(day - 1, []) if leg_lift(options[i].session)] if day else []
        loads = [f for f in fixed_by_day[day] if f.legs]
        loaded_before = (day > 0 and any(f.legs for f in fixed_by_day[day - 1])) or (day == 0 and before.legs)
        leg_sets_done = day in req.leg_sets or day - 1 in req.leg_sets
        # Once a day, whatever tired them (the solve leaves it 0 when nothing does).
        tired = model.new_bool_var(f"tiredlegs{day}")
        objective.append(settings.penalties.tired_legs * tired)
        for j in targets:
            oj = options[j]
            if leg_sets_done and oj.session.id not in done:
                model.add(tired >= x[j])
            for i in lifts_before:
                if not (oj.session.id in done and options[i].session.id in done):
                    model.add(tired >= x[i] + x[j] - 1)
            for i in lifts:
                if (oj.session.id in done and options[i].session.id in done) or not (oj.minutes and options[i].minutes):
                    continue
                # The long session or test goes first, or its legs are tired.
                model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], tired.Not()])
            if not oj.session.long or oj.session.id in done:
                continue
            if loaded_before:
                model.add(tired >= x[j])
            for f in loads:
                at = minute_of(f.start)
                if not oj.minutes or max(oj.starts) < at:
                    continue
                if min(oj.starts) > at:
                    model.add(tired >= x[j])
                else:
                    model.add(start[j] < at).only_enforce_if([x[j], tired.Not()])
        for f in long_events:
            at = minute_of(f.start)
            for i in lifts_before:
                if options[i].session.id not in done:
                    model.add(tired >= x[i])
            for i in lifts:
                o = options[i]
                if o.session.id in done or not o.minutes or min(o.starts) > at:
                    continue
                if max(o.starts) < at:
                    model.add(tired >= x[i])
                else:
                    model.add(start[i] > at).only_enforce_if([x[i], tired.Not()])


def before_test(session: Session) -> bool:
    """A session that shouldn't come before a bike or run test the same day: a run, a ride, a brick or strength (a
    swim is fine)."""
    return session.sport is not Sport.SWIM


def test_after(schedule: Schedule, p: Placement) -> Placement | None:
    """The run, ride or strength session before bike or run test ``p`` the same day (`before_test`), or None."""
    if not leg_test(p.session) or not p.minutes:
        return None
    at = minute_of(p.start)
    earlier = [
        q
        for q in schedule.placements
        if q.day == p.day
        and q is not p
        and before_test(q.session)
        and min([minute_of(t.start) for t in q.parts], default=at) < at
    ]
    return min(earlier, key=lambda q: min(minute_of(t.start) for t in q.parts), default=None)


def leg_test(session: Session) -> bool:
    """A bike or run test: the legs it needs fresh are the ones strength, long sessions and activities tire."""
    return session.test and session.sport in (Sport.BIKE, Sport.RUN)


def _loads_legs(f: FixedEvent) -> bool:
    return f.kind is FixedKind.ACTIVITY and (f.hard or f.legs)


def _tires_test(session: Session, f: FixedEvent) -> bool:
    """Whether activity ``f``, earlier the same day, keeps ``session`` (a test) from fresh legs: a hard activity for
    any test, a leg-loading one for a bike or run test."""
    return session.test and (f.hard_activity or (leg_test(session) and _loads_legs(f)))


def _activity_reason(
    session: Session, day: int, fixed: list[FixedEvent], before: DayBefore | None, *, after: int | None
) -> str | None:
    """What other activity keeps a test from fresh legs on ``day``: one earlier the same day that tires it
    (`_tires_test`; only those that start before minute ``after``, the test's start, and none with ``after`` None),
    a leg-loading one the day before or last Sunday (a bike or run test). An activity later the same day doesn't
    count: the test is done by then."""
    if not session.test:
        return None
    if after is not None:
        for f in fixed:
            if f.day == day and minute_of(f.start) < after and _tires_test(session, f):
                return f"{f.label} is earlier the same day"
    if not leg_test(session):
        return None
    for f in fixed:
        if _loads_legs(f) and f.day == day - 1:
            return f"{f.label} is the day before"
    before = before or DayBefore()
    if day == 0 and before.leg_sets:
        return f"{before.leg_sets:g} leg sets last Sunday tired the legs"
    if day == 0 and (before.legs or before.hard_activity or before.long):
        return "last Sunday tired the legs"
    return None


def not_fresh(schedule: Schedule, p: Placement) -> str | None:
    """Why a test isn't on fresh legs (what tired them, and when), or None."""
    if reason := _activity_reason(p.session, p.day, schedule.fixed, schedule.before, after=minute_of(p.start)):
        return reason
    if leg_test(p.session):
        for q in schedule.placements:
            if q.day == p.day - 1 and tires_legs(q.session):
                return f"{q.session.name} is the day before"
    if swim_test(p.session):
        for q in schedule.placements:
            if q.day == p.day - 1 and q.session.sport is Sport.STRENGTH and q.session.upper:
                return f"{q.session.name} is the day before"
    return None


def _and(parts: list[str]) -> str:
    """ "a, b and c"."""
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def full_day(schedule: Schedule, p: Placement) -> list[str] | None:
    """What fills a test's day (`test_day_full`): two other things, sessions or activities. None otherwise."""
    if not p.session.test:
        return None
    others = [q.session.name for q in schedule.placements if q.day == p.day and q is not p]
    others += [f.label for f in schedule.fixed if f.day == p.day and f.counts_as_session]
    return others if len(others) >= 2 else None


# What a session is called in a sentence: "the swim is already on Sunday".
SPORT_WORDS = {
    Sport.SWIM: "swim",
    Sport.BIKE: "ride",
    Sport.RUN: "run",
    Sport.STRENGTH: "strength",
    Sport.BRICK: "brick",
}
# What a session needs that a day away may not have, in "no pool where you are".
AWAY_NEEDS = {Sport.SWIM: "pool", Sport.STRENGTH: "gym", Sport.RUN: "treadmill or running", Sport.BIKE: "bike"}
FACILITY_NAMES = {
    Facility.POOL: "pool",
    Facility.GYM: "gym",
    Facility.TRACK: "track",
    Facility.OPEN_WATER: "open water",
}


def the(session: Session) -> str:
    """ "the swim", "strength"."""
    return "strength" if session.sport is Sport.STRENGTH else f"the {SPORT_WORDS[session.sport]}"


def day_conflict(
    settings: Settings,
    session: Session,
    day: int,
    others: list[Placement],
    fixed: list[FixedEvent],
    *,
    long: bool = True,
) -> str | None:
    """The hard rule a session would break on ``day`` next to what is already there (``others``, without the
    session itself, and the day's fixed events), from that day alone: one session per sport, one hard session, one
    long session (unless ``long`` is False: while dragging, the re-plan moves the other long session), the most
    sessions in a day. None when it fits."""
    name = DAY_FULL[day]
    for o in others:
        if _uses(o.session) & _uses(session):
            word = SPORT_WORDS[session.sport] if session.sport is not Sport.BRICK else "ride or run"
            return (
                f"{name} already has a {word}"
                if session.sport is not Sport.STRENGTH
                else (f"strength is already on {name}")
            )
    for f in fixed:
        # An other activity that counts as a sport (a club ride, a swim squad) is the day's session of it.
        if same := next((s for s in f.by_sport if Sport(s) in _uses(session)), None):
            return f"{f.label} on {name} counts as {COUNTS_AS[same]}"
        if f.long and session.long and long:
            return f"{f.label} on {name} is the week's long session"
    if session.endurance and session.hard:
        hard = next((o for o in others if o.session.endurance and o.session.hard), None)
        if hard is not None:
            return f"{hard.session.name} is already a hard session on {name}"
    if session.long and long:
        other = next((o for o in others if o.session.long), None)
        if other is not None:
            return f"{other.session.name} is on {name}, and a day holds one long session"
    count = len(others) + sum(1 for f in fixed if f.counts_as_session)
    if count >= settings.max_sessions_per_day:
        return f"{name} already has {count} sessions, the most in a day"
    return None


def closed(
    settings: Settings, session: Session, day: int, window: Window, away: dict[int, frozenset[str]] | None = None
) -> str | None:
    """Why a session can't happen in a window at all, whatever else is there: "the pool is closed", "the gym
    closes at 16:00", or on a day away "no pool where you are". None when some way of doing it is open then."""
    if any(session_ranges(settings, away, session, day, window.span, indoor) for indoor in (True, False)):
        return None
    if away and day in away:
        return f"no {AWAY_NEEDS.get(session.sport, 'bike')} where you are"
    place = {Sport.SWIM: Facility.POOL, Sport.STRENGTH: Facility.GYM}.get(session.sport, Facility.GYM)
    hours = settings.facilities.get(place)
    ranges = hours.on(day) if hours is not None else []
    word = FACILITY_NAMES[place]
    trip = settings.travel_to(place)
    if trip and any(r.overlap(window.span) for r in ranges):
        # Open in the window, but not long enough for the trip there, the session and the trip home.
        hours = ", ".join(str(r) for r in ranges)
        return f"the {word} is open {hours} and {trip} min away, too short a time there in the {window.name.lower()}"
    before = [r for r in ranges if r.end <= window.start]
    if before and not any(r.start >= window.end for r in ranges):
        return f"the {word} closes at {format_clock(max(r.end for r in before))}"
    return f"the {word} is closed then"


def _room(settings: Settings, req: ScheduleRequest, session: Session, pin: Pin, others: list[Placement]) -> str | None:
    """Whether the session fits anywhere in the pinned window next to what else is there, as it is or shortened."""
    windows = req.windows or settings.routine.week()
    w = next((w for w in windows[pin.day] if w.name == pin.window), None)
    if w is None:
        return f"{DAY_FULL[pin.day]} has no {pin.window.lower()} window this week"
    if reason := closed(settings, session, pin.day, w, req.away):
        return reason
    gap = req.changeover
    busy = list(busy_spans(req.fixed, gap, req.before).get(pin.day, []))
    busy += [(minute_of(o.start), minute_of(o.start) + o.minutes + gap) for o in others]
    lengths = [session.minutes] + ([int(round(session.minutes * SHORT_FACTOR / 5) * 5)] if session.long else [])
    for minutes in lengths:
        for indoor in (True, False):
            ranges = session_ranges(settings, req.away, session, pin.day, w.span, indoor)
            for st in _grid_starts(ranges, minutes, busy, trip_minutes(settings)):
                if not any(_overlaps((st, st + minutes + gap), b) for b in busy):
                    return None
    if by := _calendar_in_the_way(settings, req, session, pin.day, w):
        return f"{by}, from your calendar, leaves no room for {session.minutes} minutes"
    return f"the {w.name.lower()} window ({w}) has no room for {session.minutes} minutes"


def _calendar_in_the_way(settings: Settings, req: ScheduleRequest, session: Session, day: int, w: Window) -> str:
    """The calendar events (a day of work as one long event) that leave a window no room for a session it would hold
    without them, by name; "" when they aren't what is in the way."""
    lo, hi = minute_of(w.start), minute_of(w.end)
    theirs = [f for f in req.fixed if f.calendar and f.day == day]
    taking = [f for f in theirs if minute_of(f.start) < hi and minute_of(f.start) + f.minutes > lo]
    if not taking:
        return ""
    rest = [f for f in req.fixed if f not in theirs]
    busy = busy_spans(rest, req.changeover, req.before).get(day, [])
    for indoor in (True, False):
        ranges = session_ranges(settings, req.away, session, day, w.span, indoor)
        starts = _grid_starts(ranges, session.minutes, busy, trip_minutes(settings))
        spans = [(st, st + session.minutes + req.changeover) for st in starts]
        if any(not any(_overlaps(span, b) for b in busy) for span in spans):
            return _and(list(dict.fromkeys(f.label for f in taking)))
    return ""


def drop_reasons(settings: Settings, req: ScheduleRequest, schedule: Schedule) -> dict[str, str]:
    """Why each dropped session fit no day of the week: for each open day, the hard rule or place that kept it off
    (one session of a sport a day, strength next to strength that works the same muscles, leg strength the day before
    a long session or a test, the gym's hours and the trip there, no room in the windows), as one line naming each
    rule once with its days: "Mon and Wed: strength is already on that day; Sat: …". The sessions dropped for a
    test's day or an other activity have their own lines (`test_drops`, `blocked_by`)."""
    windows = req.windows or settings.routine.week()
    out: dict[str, str] = {}
    for s in schedule.dropped:
        if s.id in schedule.test_drops or s.id in schedule.blocked_by:
            continue
        reasons: dict[str, list[int]] = {}
        for day in range(req.first_open_day, 7):
            reasons.setdefault(_day_reason(settings, req, schedule, s, day, windows[day]), []).append(day)
        if reasons:
            out[s.id] = "; ".join(f"{_and([DAY_NAMES[d] for d in days])}: {why}" for why, days in reasons.items())
    return out


def _day_reason(
    settings: Settings, req: ScheduleRequest, schedule: Schedule, s: Session, day: int, windows: list[Window]
) -> str:
    """The hard rule or place that keeps a dropped session off ``day`` in the solved week (`drop_reasons`)."""
    name = DAY_FULL[day]
    if closes := race_closes(req.fixed, day):
        return closes
    if reason := break_refusal(req.off, req.gentle, s, day, req.light):
        return reason.split(": ", 1)[-1]
    others = [p for p in schedule.placements if p.session.id != s.id]
    on_day = [p for p in others if p.day == day]
    if reason := day_conflict(settings, s, day, on_day, [f for f in req.fixed if f.day == day]):
        # Without the day's name, so days with the same reason read as one: "strength is already on that day".
        return reason.replace(f"on {name}", "on that day").replace(f"{name} already", "that day already")
    if reason := across_days(s, day, others, req.fixed, req.before):
        return reason
    if not windows:
        return "no training window"
    found = []
    for w in windows:
        reason = _room(settings, req, s, Pin(day, w.name, w.start), on_day)
        if reason is None:
            return UNSAID
        found.append(reason)
    return found[0]


def why_not(settings: Settings, req: ScheduleRequest, schedule: Schedule, session: Session, pin: Pin) -> str:
    """Which hard rule keeps a session from where the athlete put it, given the rest of the solved week."""
    day = pin.day
    name = DAY_FULL[day]
    if day < req.first_open_day:
        return f"{name} is over"
    if day == req.first_open_day and minute_of(pin.start) < req.opens:
        return f"{format_clock(pin.start)} on {name} is already over"
    if closes := race_closes(req.fixed, day):
        return f"{name} is {closes}"
    if day in req.easy_days and session.endurance and session.hard:
        return f"{name} takes no hard session: readiness is low"
    if reason := break_refusal(req.off, req.gentle, session, day, req.light):
        return reason
    others = [p for p in schedule.placements if p.session.id != session.id]
    on_day = [p for p in others if p.day == day]
    if reason := day_conflict(settings, session, day, on_day, [f for f in req.fixed if f.day == day]):
        return reason
    # A rule across days before room: the window's other sessions could have moved to make room, but no
    # rearrangement of that day keeps strength off the day after strength.
    if reason := across_days(session, day, others, req.fixed, req.before):
        return reason
    if reason := _room(settings, req, session, pin, on_day):
        return reason
    at = minute_of(pin.start)
    if session.test and (
        tired := next((p for p in on_day if test_first(session, p.session) and minute_of(p.start) < at), None)
    ):
        return f"{tired.session.name} is earlier on {name}, and {_TEST_FIRST}"
    if test := next((p for p in on_day if test_first(p.session, session) and minute_of(p.start) > at), None):
        return f"{test.session.name} is later on {name}, and {_TEST_FIRST}"
    # Strength on a test's day doesn't load the test's muscles (`_test_day_strength`).
    clash = None
    if session.id not in req.as_planned:
        clash = next(((p, p.session) for p in on_day if loads_test(session, p.session)), None)
    if clash is None:
        clash = next(
            ((p, session) for p in on_day if p.session.id not in req.as_planned and loads_test(p.session, session)),
            None,
        )
    if clash is not None:
        there, test = clash
        return f"{there.session.name} is on {name}, and strength on a test's day spares {MUSCLE_WORDS[test.sport]}"
    if reason := _explained(settings, req, schedule, session, pin):
        return reason
    return UNSAID


UNSAID = "the rest of the week couldn't be planned around it without breaking a rule"
_TEST_FIRST = "a test goes before a long session the same day, and a swim test before leg strength"


def test_first(test: Session, other: Session) -> bool:
    """Whether ``test`` goes before ``other`` the same day by the hard rule (`_fresh_legs`): a long session, or leg
    strength before a swim test. Leg strength before a bike or run test is tired legs (`_tired_legs`), soft."""
    return test.test and test.endurance and tires_legs(other) and not (leg_test(test) and leg_lift(other))


def _explained(settings: Settings, req: ScheduleRequest, schedule: Schedule, session: Session, pin: Pin) -> str | None:
    """The hard rule the Planner details' explainer finds against a pin, with the rest of the week where it is, or the
    soft costs keeping it there would add, when the quick checks above name none (MAZ-470: a move not kept always
    says why)."""
    from .planner_details import Explainer  # the explainer reads this module

    ex = Explainer.for_schedule(settings, req, schedule)
    at = [a for a in ex.alternatives(session.id) if (a.day, a.window) == pin.place]
    forbidden = next((a for a in at if not a.allowed and a.rules), None)
    if at and all(not a.allowed for a in at) and forbidden is not None:
        return forbidden.rules[0].words
    allowed = next((a for a in at if a.allowed), None)
    if allowed is not None and (up := [c for c in allowed.changes if c.cost > 0]):
        return "keeping it there costs more than the place it went: " + "; ".join(dict.fromkeys(c.words for c in up))
    return None


def across_days(
    session: Session, day: int, others: list[Placement], fixed: list[FixedEvent], before: DayBefore | None
) -> str | None:
    """The hard rule across days a session would break on ``day`` next to ``others`` (the week's other placements),
    the week's ``fixed`` events and the last day of the week ``before``: strength doesn't go next to strength that
    works the same muscles. Leg strength the day before a long session or a test is tired legs, a soft cost the
    athlete decides (`_tired_legs`, MAZ-474). None when it fits."""
    before = before or DayBefore()

    def placed(d: int, pred) -> Placement | None:
        return next((p for p in others if p.day == d and pred(p.session)), None)

    if session.sport is Sport.STRENGTH:
        for d in (day - 1, day + 1):
            if 0 <= d < 7 and (other := placed(d, lambda s: bool(s.muscles & session.muscles))):
                return (
                    f"{other.session.name} on {DAY_FULL[d]} works the same muscles, and strength doesn't go on the"
                    " day next to strength that works the same muscles"
                )
        if day == 0 and session.muscles & before.muscles:
            return (
                "strength on Sunday worked the same muscles, and strength doesn't go on the day next to strength that"
                " works the same muscles"
            )
    return None


def not_kept(settings: Settings, req: ScheduleRequest, schedule: Schedule) -> dict[str, str]:
    """The pinned sessions the solve didn't keep where the athlete put them, each with the reason."""
    where = {p.session.id: (p.day, p.window) for p in schedule.placements}
    out: dict[str, str] = {}
    starts = {p.session.id: p.start for p in schedule.placements}
    for s in req.sessions:
        pin = req.pinned.get(s.id)
        if pin is not None and where.get(s.id) != pin.place:
            out[s.id] = why_not(settings, req, schedule, s, pin)
        elif pin is not None and pin.exact and starts.get(s.id) != pin.start:
            reason = why_not(settings, req, schedule, s, pin)
            if reason == UNSAID:
                reason = f"{format_clock(pin.start)} isn't free once the rest of the week is planned"
            out[s.id] = f"at {format_clock(starts[s.id])} instead of {format_clock(pin.start)}: {reason}"
    return out


def _pack(
    settings: Settings,
    req: ScheduleRequest,
    options: list[_Option],
    chosen: list[tuple[int, int]],
    held: Collection[int] = (),
) -> dict[int, int]:
    """Start times as early as each window allows, in the order the solver put the sessions. Those of ``held`` stay
    at the solver's (`solve`'s ``hold``).

    Taking the earliest start that fits, session by session in the solver's order, never ends one later than the
    solver had it, so every session still fits. Nothing moves in front of a session the solver put before it that
    day: the order rules (a test before leg strength, a long or key session before strength) hold as solved. The
    trips to and from a place stay clear as in the solve (`_spans`).
    """
    gap = req.changeover
    out: dict[int, int] = {}
    taken: dict[int, list[_Span]] = defaultdict(list)
    for day, spans in busy_spans(req.fixed, gap, req.before).items():
        taken[day] += [_Span(a, b) for a, b in spans]
    for i, at in chosen:
        o = options[i]
        for leg in o.legs:
            taken[o.day].append(_Span(minute_of(leg.start), minute_of(leg.start) + leg.minutes + gap))
        if o.session.id in req.locked or not o.minutes:
            out[i] = at
            if o.minutes:
                taken[o.day].append(_Span(at, at + o.minutes + gap))
    floor: dict[int, int] = defaultdict(int)
    for i, at in sorted(chosen, key=lambda c: (options[c[0]].day, c[1])):
        o = options[i]
        if o.session.id in req.locked or not o.minutes:
            continue
        best = next(
            (
                st
                for st in o.starts
                if floor[o.day] <= st <= at
                and i not in held
                and not any(a.clashes(b) for a in _spans(settings, o, st, gap) for b in taken[o.day])
            ),
            at,
        )
        out[i] = best
        floor[o.day] = best + 1
        taken[o.day] += _spans(settings, o, best, gap)
    return out


@dataclass(frozen=True)
class _Span:
    """Minutes of a day something takes: a session with its changeover, or a trip to or from ``building``."""

    start: int
    end: int
    building: Facility | None = None
    trip: bool = False

    def clashes(self, other: _Span) -> bool:
        """Two things that can't share time: a trip shares it only with its own building's sessions and trips."""
        if not _overlaps((self.start, self.end), (other.start, other.end)):
            return False
        return not ((self.trip or other.trip) and self.building == other.building)


def _spans(settings: Settings, o: _Option, st: int, gap: int) -> list[_Span]:
    """A session at ``st`` with its changeover, and the trips there and back when its place takes travel."""
    building = settings.building(o.place)
    out = [_Span(st, st + o.minutes + gap, building)]
    if trip := settings.travel_to(o.place):
        out += [
            _Span(st - trip, st, building, True),
            _Span(st + o.minutes, st + o.minutes + gap + trip, building, True),
        ]
    return out


def blocking_event(schedule: Schedule, session_id: str) -> FixedEvent | None:
    """The other activity that left no day for a dropped long session (`Schedule.blocked_by`), if any."""
    at = schedule.blocked_by.get(session_id)
    if at is None:
        return None
    day, start = at.split("@")
    return next(
        (
            f
            for f in schedule.fixed
            if f.kind is FixedKind.ACTIVITY and f.day == int(day) and format_clock(f.start) == start
        ),
        None,
    )


def comes_back(f: FixedEvent, what: str) -> str:
    """How to take an other activity out of this week, and ``what`` that does: one from the athlete's calendar is
    hidden, any other is removed under Other activities this week."""
    if f.race:
        return f"Change {f.label} under Other races in Settings {what}"
    if f.calendar:
        return f"Hide {f.label} (from your calendar) {what}"
    return f"Remove the {f.label} for this week under Other activities this week {what}"


def blocked_words(f: FixedEvent) -> str:
    """Why an activity left no day for a long session, in a phrase."""
    day = DAY_NAMES[f.day]
    if f.legs and f.day < 6:
        return (
            f"the {f.label} on {day} leaves no day for it: it tires the legs, so {DAY_NAMES[f.day + 1]} can't hold a"
            f" long session, and {day} has no room for it around the {f.label}"
        )
    return f"the {f.label} on {day} takes the only window long enough for it"


def race_eve_events(settings: Settings, schedule: Schedule) -> list[FixedEvent]:
    """Other activities the day before the race, or a B race on the way to it, that are hard or tire the legs
    (MAZ-433): the week says so and offers to skip them, so the race starts on fresh legs (docs/training-science.md,
    "Taper")."""
    races = [settings.race_date, *(r.day for r in tune_ups.planned(settings) if r.priority is RacePriority.B)]
    eves = {(day - timedelta(days=1) - schedule.week_start).days for day in races}
    return [
        f
        for f in schedule.fixed
        if f.kind is FixedKind.ACTIVITY and f.day in eves and (f.hard or f.legs) and not f.race
    ]


def race_note(f: FixedEvent) -> str:
    """The Trade-offs line of a race on the way to the main one."""
    day = DAY_NAMES[f.day]
    if f.race == "B":
        return f"{f.label} on {day} is a B race: nothing else goes on its day."
    if not f.counts_as:
        return (
            f"{f.label} on {day} is a C race, trained through: no planned session was left for it to take the place of."
        )
    *others, last = [name[:1].lower() + name[1:] for name in f.counts_as.split(" and ")]
    what = f"{', '.join(others)} and {last}" if others else last
    alone = " or ".join(SPORT_NOUNS[s] for s in f.alone)
    return f"{f.label} on {day} is a C race, trained through: it takes the place of the week's {what}." + (
        f" No planned session was left for its {alone}." if alone else ""
    )


def explain(
    settings: Settings,
    schedule: Schedule,
    *,
    elsewhere: set[int] | frozenset[int] = frozenset(),
    kept: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Plain-language list of every soft rule the week breaks. ``elsewhere``: days away in another time zone, where
    home's daylight doesn't apply (`ScheduleRequest.elsewhere`). ``kept``: the sessions the athlete kept where they
    are (`ScheduleRequest.kept`)."""
    notes: list[str] = []
    hard = [False] * 7
    hard_activity: list[str | None] = [None] * 7
    count = [0] * 7
    for f in schedule.fixed:
        hard[f.day] |= f.hard
        if f.hard_activity:
            hard_activity[f.day] = f.label
        count[f.day] += f.counts_as_session
    for p in schedule.placements:
        hard[p.day] |= hard_effort(p.session)
        count[p.day] += 1

    for s in [p.session for p in schedule.placements] + schedule.dropped:
        if s.trade_off:  # the plan folded a session too short to be worth doing into this one (`races.fit_sport`)
            notes.append(s.trade_off)
    notes += tune_ups.week_notes(settings, schedule.week_start, (schedule.raced or {}).get("first_open", 0))
    for f in schedule.fixed:
        if f.race:
            notes.append(race_note(f))
        elif f.kind is FixedKind.ACTIVITY and f.sport:
            noun = SPORT_NOUNS[f.sport]
            if f.counts_as:
                what = "the week's long session" if f.long else f.counts_as[:1].lower() + f.counts_as[1:]
                notes.append(f"{f.label} on {DAY_NAMES[f.day]} counts as {what}: {f.minutes} min of {noun}.")
            else:
                notes.append(
                    f"{f.label} on {DAY_NAMES[f.day]} adds {f.minutes} min of {noun}: no planned session was left for"
                    " it to take the place of."
                )
    for f in race_eve_events(settings, schedule):
        why = "hard and tires the legs" if f.hard and f.legs else "hard" if f.hard else "tires the legs"
        race = tune_ups.name_on(settings, schedule.week_start + timedelta(days=f.day + 1)) or "the race"
        notes.append(
            f"{f.label} on {DAY_NAMES[f.day]} is the day before {race}, and {why}. "
            f"{comes_back(f, 'to race on fresh legs')}."
        )
    tests = {p.day: p for p in schedule.placements if p.session.test}
    for s in schedule.dropped:
        if (day := schedule.test_drops.get(s.id)) is not None and day in tests:
            test = tests[day]
            needs = f"{MUSCLE_WORDS[test.session.sport]} {named_test(test.session)} on {DAY_NAMES[day]} needs fresh"
            why = f"it would tire {needs}, and no other day this week fit it"
            if settings.strength_fixed:
                why += "; your strength program is fixed, so it doesn't switch to other muscles"
            notes.append(f"Dropped: {s.name} ({s.minutes} min): {why}.")
            continue
        if settings.run_limit is not None and s.sport is Sport.RUN:
            why = "running is limited, so runs need a rest day between them, and no other day fit it"
            notes.append(f"Dropped: {s.name} ({s.minutes} min): {why}.")
            continue
        if (f := blocking_event(schedule, s.id)) is not None:
            notes.append(
                f"Dropped: {s.name} ({s.minutes} min): {blocked_words(f)}. {comes_back(f, 'and it comes back')}."
            )
            continue
        if why := schedule.drop_reasons.get(s.id):
            notes.append(f"Dropped: {s.name} ({s.minutes} min). {why}.")
        else:
            notes.append(f"Dropped: {s.name} ({s.minutes} min). No window fit it without breaking a rule.")
    for p in schedule.placements:
        day = DAY_NAMES[p.day]
        if p.shortened:
            notes.append(f"Shortened: {p.session.name} on {day} to {p.minutes} min to fit the window.")
        if p.session.long and p.day < 5:
            notes.append(f"{p.session.name} is on a weekday ({day}).")
        if p.weather_penalty and p.run_outdoors:
            notes.append(
                f"{p.session.name} on {day}: the run off the bike is outdoors despite a poor forecast, with no "
                "treadmill, gym or track for it then."
            )
        elif p.weather_penalty and p.session.id in kept:
            notes.append(f"{p.session.name} on {day} is outdoors despite a poor forecast, where you put it.")
        elif p.weather_penalty:
            notes.append(f"{p.session.name} on {day} is outdoors despite a poor forecast.")
        light = None if p.day in elsewhere else day_light(settings, schedule.week_start, p.day)
        month = (schedule.week_start + timedelta(days=p.day)).month
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        after_dark = None
        # Outdoors, would it be in the dark the daylight rule counts? Easy running in the dark with
        # `Settings.easy_runs_after_dark` isn't: the athlete chose it.
        if light is not None and dark_cost(settings, p.session, light, start, p.minutes, True):
            after_dark = dark_words(light, start, end)
        # Fast running out in the dark only as a last resort: said plainly.
        fast_dark = None
        if run_in_dark(settings, p, light) and light is not None:
            run_start = end - brick_run(p.minutes) if p.session.sport is Sport.BRICK else start
            words = dark_words(light, run_start, end)
            home = None if p.away else home_hours_words(settings, p.session, p.day, start, end)
            part = ": the run off the bike is" if p.session.sport is Sport.BRICK else " is"
            fast_dark = f"{p.session.name} on {day}{part} outdoors {words}: no daylight or treadmill time this week" + (
                f" ({home})." if home else "."
            )
        if p.indoor and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            if p.session.sport is Sport.RUN or settings.ride_outdoors(month):
                why = f": outdoors it would be {after_dark}" if after_dark else ""
                if p.run_outdoors:
                    notes.append(f"{p.session.name} on {day}: the ride is indoors{why}, the run off the bike outdoors.")
                else:
                    notes.append(f"{p.session.name} on {day} moved indoors{why}.")
            if fast_dark:
                notes.append(fast_dark)
            if not p.away and (hours := _home_edge(settings, p)):
                notes.append(f"{p.session.name} on {day} {hours}.")
            elif (
                not p.away
                and (there := indoor_place(settings, p)) is not None
                and (home := home_hours_words(settings, p.session, p.day, start, end))
            ):
                notes.append(f"{p.session.name} on {day} is at the {FACILITY_LABELS[there].lower()}: {home}.")
        elif fast_dark:
            notes.append(fast_dark)
        elif after_dark:
            home = None if p.away else home_hours_words(settings, p.session, p.day, start, end)
            notes.append(f"{p.session.name} on {day} is outdoors {after_dark}" + (f": {home}." if home else "."))
        elif (
            p.minutes
            and not p.away
            and p.session.sport in (Sport.BIKE, Sport.BRICK)
            and not settings.ride_outdoors(month)
            and (home := home_hours_words(settings, p.session, p.day, start, end))
        ):
            notes.append(f"{p.session.name} on {day} is outdoors out of season: {home}.")
        if p.session.long and p.minutes and minute_of(p.start) >= LATE:
            notes.append(f"{p.session.name} on {day} starts at {format_clock(p.start)}, not in the morning.")
        if p.session.long and p.minutes:
            lifted = next(
                (
                    q
                    for q in schedule.placements
                    if q.day == p.day
                    and q.session.sport is Sport.STRENGTH
                    and q.minutes
                    and minute_of(q.start) < minute_of(p.start)
                ),
                None,
            )
            if lifted is not None:
                notes.append(f"{p.session.name} on {day} comes after {lifted.session.name} the same day.")
        long_day = any(q.session.long for q in schedule.placements if q.day == p.day)
        if p.session.sport is Sport.STRENGTH and not hard[p.day] and not long_day:
            notes.append(f"Strength on {day} falls on an easy day.")
        if hard_effort(p.session) and (
            game := next((f for f in schedule.fixed if f.day == p.day and f.hard_activity), None)
        ):
            notes.append(hard_on_activity_note(schedule, p, game))
        if p.day > 0 and hard_activity[p.day - 1] and p.session.key and not p.session.test:
            notes.append(f"{p.session.name} on {day} comes the day after {hard_activity[p.day - 1]}, a hard activity.")
        if reason := not_fresh(schedule, p):
            fresh = "on fresh legs" if leg_test(p.session) else "fresh"
            notes.append(f"{p.session.name} on {day} isn't {fresh}: {reason}, so the result may read low.")
        elif (first := test_after(schedule, p)) is not None:
            other = first.session.name[:1].lower() + first.session.name[1:]
            notes.append(
                f"{p.session.name} on {day} comes after the {other} the same day, not first: the result may read low."
            )
        elif filled := full_day(schedule, p):
            note = f"{p.session.name} on {day} shares a full day with {_and(filled)}: a test goes best on a quiet day."
            switched = next((q for q in schedule.placements if q.day == p.day and q.session.switched_from), None)
            if switched is not None:
                note += f" Strength that day is {switched.session.part} instead of {switched.session.switched_from}"
                note += f", so it leaves {MUSCLE_WORDS[p.session.sport]} the test needs fresh."
            notes.append(note)
        if p.session.fresh and not p.session.test:
            earlier = next(
                (
                    q
                    for q in schedule.placements
                    if q.day == p.day
                    and q.session.sport is Sport.STRENGTH
                    and q.session.legs
                    and minute_of(q.start) < minute_of(p.start)
                ),
                None,
            )
            if earlier is not None:
                notes.append(f"{p.session.name} on {day} comes after {earlier.session.name} the same day.")
    before = schedule.before or DayBefore()
    if before.hard and hard[0]:
        notes.append("Hard days back to back: last Sunday and Monday.")
    for p in schedule.placements:
        if p.day == 0 and before.hard_activity and p.session.key and not p.session.test:
            notes.append(f"{p.session.name} on Mon comes the day after a hard activity.")
    for day in range(7):
        todays = [p for p in schedule.placements if p.day == day]
        long = next((p for p in todays if p.session.long), None)
        stacked = next((p for p in todays if p.session.endurance and p.session.hard and not p.session.long), None)
        if long is not None and stacked is not None:
            notes.append(hard_with_long_note(schedule, stacked, long))
    for day in range(6):
        if hard[day] and hard[day + 1]:
            notes.append(f"Hard days back to back: {DAY_NAMES[day]} and {DAY_NAMES[day + 1]}.")
    for day in range(7):
        if count[day] >= 3:
            notes.append(f"{DAY_NAMES[day]} has {count[day]} sessions.")
    notes += commute_notes(settings, schedule)
    notes += travel_notes(settings, schedule)
    if settings.location is None and any(outdoors(p) for p in schedule.placements):
        notes.append(NO_TOWN)
    return notes


def trip_words(settings: Settings, before: Placement, after: Placement) -> str | None:
    """ "15 min to the gym", "20 min home from the pool and 15 min to the gym": the travel between two sessions in a
    window, one after the other, at places in different buildings; None when there is none."""
    a, b = placement_place(settings, before), placement_place(settings, after)
    if settings.building(a) == settings.building(b):
        return None
    parts = []
    if back := settings.travel_to(a):
        parts.append(f"{back} min home from the {FACILITY_LABELS[a].lower()}")
    if there := settings.travel_to(b):
        parts.append(f"{there} min to the {FACILITY_LABELS[b].lower()}")
    return " and ".join(parts) or None


def travel_notes(settings: Settings, schedule: Schedule) -> list[str]:
    """Where the trip to or from a place sets a session's start: "Strength: full body on Tue at 7:25: 15 min to the
    gym after the easy run." (`Settings.travel_minutes`)."""
    if not settings.travels:
        return []
    gap = settings.changeover_minutes
    notes = []
    by_window: dict[tuple[int, str], list[Placement]] = defaultdict(list)
    for p in schedule.placements:
        if p.minutes and not p.away:
            by_window[(p.day, p.window)].append(p)
    for (day, _), placed in by_window.items():
        placed.sort(key=lambda p: p.start)
        for before, after in zip(placed, placed[1:], strict=False):
            words = trip_words(settings, before, after)
            if words is None:
                continue
            a, b = placement_place(settings, before), placement_place(settings, after)
            need = gap + settings.travel_to(a) + settings.travel_to(b)
            if minute_of(after.start) - (minute_of(before.start) + before.minutes) < need + STEP:
                other = before.session.name[:1].lower() + before.session.name[1:]
                notes.append(
                    f"{after.session.name} on {DAY_NAMES[day]} at {format_clock(after.start)}: {words} after the"
                    f" {other}."
                )
    return notes


def _home_edge(settings: Settings, p: Placement) -> str | None:
    """ "starts at 7:00: home training starts at 7:00" for a session at home placed at the edge of the home training
    hours where its window reaches past them, so the hours set its time; None otherwise."""
    hours = settings.home_on(p.day)
    if hours is None or not at_home(settings, p.day, p.session.sport, True):
        return None
    window = next((w for w in settings.windows(p.day) if w.name == p.window), None)
    if window is None:
        return None
    for r in hours:
        if p.start == r.start and window.start < r.start:
            return f"starts at {format_clock(p.start)}: home training starts at {format_clock(r.start)}"
        if p.end == r.end and window.end > r.end:
            return f"ends at {format_clock(p.end)}: home training ends at {format_clock(r.end)}"
    return None


def _kept_off(schedule: Schedule, p: Placement) -> list[str]:
    """What keeps a hard session off each other day of the week: "Mon and Sat already have a hard session"."""
    before = schedule.before or DayBefore()
    hard = [False] * 7
    for f in schedule.fixed:
        hard[f.day] |= f.hard
    for q in schedule.placements:
        if q is not p:
            hard[q.day] |= hard_effort(q.session)
    rehearsal = {q.day for q in schedule.placements if q.session.rehearsal}
    word = SPORT_WORDS[p.session.sport]
    # Each reason, singular and plural, with the days it keeps the session off.
    reasons: dict[tuple[str, str], list[int]] = {}
    for day in range(7):
        if day == p.day or race_closes(schedule.fixed, day):
            continue
        here = [q for q in schedule.placements if q.day == day]
        if hard[day]:
            why = ("already has a hard session", "already have a hard session")
        elif any(_uses(p.session) & _uses(q.session) for q in here):
            why = (f"already has a {word}", f"already have a {word}")
        elif day + 1 in rehearsal:
            why = ("is the day before the race rehearsal brick", "are the day before the race rehearsal brick")
        elif (day > 0 and hard[day - 1]) or (day == 0 and before.hard) or (day < 6 and hard[day + 1]):
            why = ("is next to a hard day", "are next to a hard day")
        else:
            why = ("has no window it fits without breaking another rule", "have no window it fits")
        reasons.setdefault(why, []).append(day)
    return [
        f"{_and([DAY_NAMES[d] for d in days])} {one if len(days) == 1 else many}"
        for (one, many), days in reasons.items()
    ]


def _lower(name: str) -> str:
    return name[:1].lower() + name[1:]


def hard_with_long_note(schedule: Schedule, p: Placement, long: Placement) -> str:
    """Why a hard session shares the long session's day: what keeps it off each other day of the week."""
    parts = _kept_off(schedule, p)
    note = f"{DAY_NAMES[p.day]} has {_lower(p.session.name)} on the same day as the {_lower(long.session.name)}"
    return f"{note}: {'; '.join(parts)}." if parts else f"{note}."


def hard_on_activity_note(schedule: Schedule, p: Placement, activity: FixedEvent) -> str:
    """Why a hard session (or the race rehearsal) shares a hard activity's day (`Penalties.hard_on_activity_day`):
    two hard efforts in one day, and what keeps it off each other day."""
    parts = _kept_off(schedule, p)
    note = (
        f"{p.session.name} on {DAY_NAMES[p.day]} shares the day with {activity.label}, a hard activity: two hard "
        "efforts in one day"
    )
    return f"{note}, because {'; '.join(parts)}." if parts else f"{note}."


# Daylight needs coordinates (`day_light`): without a town, outdoor sessions can land in the dark unremarked.
NO_TOWN = (
    "Outdoor runs and rides aren't kept in daylight this week: no town is set. "
    "Set one in Settings (Location and units) and they will be."
)


def outdoors(p: Placement) -> bool:
    """Whether a placement has an outdoor run or ride in a window: the part the daylight rule looks at."""
    return bool(p.minutes) and not p.indoor and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK)


def dark_words(light: tuple[int, int], start: int, end: int) -> str | None:
    """ "after dark (sunset 16:43)", "before sunrise (7:48)": when ``start``–``end`` isn't in daylight, or None."""
    rise, set_ = light
    if rise == set_:
        return "in the dark (the sun doesn't rise)"
    if start < rise:
        return f"before sunrise ({format_clock(clock(rise))})"
    if end > set_:
        return f"after dark (sunset {format_clock(clock(set_))})"
    return None


def describe_parts(p: Placement) -> str:
    """ "15 min to work, 25 min at 17:30": a session's commute legs and the rest in a window."""
    words = []
    for part in p.parts:
        if part.leg is not None:
            words.append(f"{part.minutes} min {part.leg.label.lower()}")
        else:
            words.append(f"{part.minutes} min at {format_clock(part.start)}")
    return ", ".join(words)


def commute_notes(settings: Settings, schedule: Schedule) -> list[str]:
    """Why sessions are, or aren't, on the commute this week."""
    commute = settings.commute
    if commute is None:
        return []
    notes = []
    for p in schedule.placements:
        if not p.legs:
            continue
        day = DAY_NAMES[p.day]
        note = f"{p.session.name} on {day} goes on the commute: {describe_parts(p)}."
        if p.total_minutes != p.session.minutes:
            note += f" That is {p.total_minutes} min (plan {p.session.minutes}): a leg always takes its usual time"
            gave = [q for q in schedule.placements if q.trimmed and q.session.sport is p.session.sport]
            if p.total_minutes > p.session.minutes and gave:
                note += ", so " + " and ".join(
                    f"{q.session.name} on {DAY_NAMES[q.day]} is {q.trimmed} min shorter" for q in gave
                )
            note += "."
        notes.append(note)
    light = [day_light(settings, schedule.week_start, d) for d in range(7)]
    for p in schedule.placements:
        if p.legs and p.session.sport is Sport.BIKE:
            dark = [leg for leg in p.legs if leg_in_dark(light[p.day], leg)]
            if dark:
                way = " and ".join(DIRECTION_LABELS[leg.direction].lower() for leg in dark)
                notes.append(f"{p.session.name} on {DAY_NAMES[p.day]}: the ride {way} is in the dark. Use lights.")
    return notes


def times_of(item: Placement | FixedEvent) -> str:
    """ "6:00–7:00", or "23:30–1:30" for an event that runs past midnight."""
    end = item.real_end if isinstance(item, FixedEvent) else item.end
    return f"{format_clock(item.start)}–{format_clock(end)}"


def window_of(windows: list[Window], t: time) -> Window | None:
    """The window a time falls in, or the nearest one that day."""
    return window_at(windows, t)
