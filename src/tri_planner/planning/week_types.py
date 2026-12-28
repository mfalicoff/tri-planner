"""The week as the solver takes it and gives it back: what is already in the days (`FixedEvent`), the day before the
week (`DayBefore`), the request (`ScheduleRequest`), and the solved week (`Schedule`) with its sessions in place
(`Placement`, its commute `Leg`s and `Part`s) and the places they are held at (`Pin`).

Each day has its windows (`settings.Window`). A window holds any number of sessions one after another, each with a
start time, with the changeover between them; other activities and blocked time sit in the day at their own times
(`busy_spans`). An activity past midnight keeps the next morning (`night_after`, `NIGHT_REST`).

`planner.py` builds the request, `solver.py` solves it, and the store keeps the solved week: what was saved in an
older shape is read here too (`from_dict`). Nothing here decides anything: where a session can be is `venues.py`'s,
the rules are `week_rules.py`'s and the costs `options.py`'s. Pure.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, time
from enum import StrEnum

from ..core.settings import (
    DIRECTION_LABELS,
    ActivityIntensity,
    Commute,
    Direction,
    Settings,
    SlotName,
    TimeRange,
    Window,
    default_slot_times,
    window_at,
)
from . import tune_ups
from .sessions import ALL_MUSCLES, FIRST_PLAN, Intensity, Session, Sport
from .workouts import brick_run

DAY_MINUTES = 24 * 60


# The window name of a session the commute legs cover whole: it has no part in a training window.
COMMUTE = "Commute"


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


# How a session the athlete added on top of the plan (`added.py`) names itself in its event's ``activity``:
# "added:<sport>:<id>", which no other activity's id can be. Its session id is `added.session_id`'s.
ADDED = "added:"
# What an added session's id starts with as a session, where a planned one has its sport ("run-1"): "added-1".
ADDED_SESSION = "added-"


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
    def added(self) -> str:
        """The id of the session the athlete added that this is (`added.Added.id`); empty for anything else. It is the
        athlete's, on top of the plan: an other activity to the solver, a session on the pages."""
        return self.activity.rsplit(":", 1)[-1] if self.activity.startswith(ADDED) else ""

    @property
    def added_sport(self) -> str:
        """An added session's sport ("run"); empty for anything else."""
        return self.activity.split(":")[1] if self.added else ""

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
    # Strength sessions dropped because a threshold test took the day they fit (`solver._test_drops`): the test's day,
    # by session id.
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
    # The same for each secondary plan of a week solved over several, by plan id (`several_plans`); its session ids
    # are the plan's own, without the plan's id. Stored only when there is any (`store._schedule_to_json`).
    plans_raced: dict[str, dict] = field(default_factory=dict)
    # The lines under Trade-offs that are between the plans of a week solved over several (`several_plans.report`:
    # which plan holds its volume, the load budget, which gave something up), first among ``tradeoffs``. Kept on
    # their own so trade-offs made again from the stored week keep them (`calendar_sync._relabelled`). Stored only
    # when there is any.
    plan_notes: list[str] = field(default_factory=list)
    # The week's own plan, by id (`plans.Plan`): the one whose sessions carry no plan's id in theirs
    # (`sessions.Session.plan`), which is the plan that came first when the week was first solved and stays the same
    # through every re-solve, so nothing that names a session (a log, a link, an edit, the watch) changes when the
    # plans' priorities do. Stored only when it isn't the first plan (`store._schedule_to_json`).
    plan: str = FIRST_PLAN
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
    def added(self) -> list[Placement]:
        """The sessions the athlete added on top of the plan (`added.py`), each as a placement at its own time, for
        what reads a session: what was done of it, its page, the watch. They are in ``fixed``, never among
        ``placements``: the plan didn't place them and counts them in nothing. Without the workout of one built from
        steps, which the week's edits hold (`added.placements`)."""
        return [
            Placement(
                Session(
                    f"{ADDED_SESSION}{f.added}",
                    Sport(f.added_sport),
                    f.label,
                    f.minutes,
                    Intensity(f.intensity.value) if f.intensity else Intensity.EASY,
                ),
                f.day,
                "",
                f.start,
                f.minutes,
                indoor=Sport(f.added_sport) in (Sport.SWIM, Sport.STRENGTH),
                shortened=False,
            )
            for f in self.fixed
            if f.added
        ]

    @property
    def added_minutes(self) -> int:
        """The minutes of the sessions the athlete added, beside the planned ones."""
        return sum(f.minutes for f in self.fixed if f.added)

    @property
    def planned_minutes(self) -> int:
        """Swim, bike and run minutes planned: the sessions placed, and the other activities that count as one of
        those sports (a club ride), as done hours count them."""
        counted = sum(sum(f.by_sport.values()) for f in self.fixed)
        return sum(p.total_minutes for p in self.placements if p.session.endurance) + counted


@dataclass
class ScheduleRequest:
    week_start: date
    sessions: list[Session]
    # In a week of several plans, the primary plan as its sessions name it (`Session.plan`: "" is the week's own).
    primary: str = ""
    # The week's windows, Monday first (`Settings.windows`, with the week's own changes).
    windows: list[list[Window]] = field(default_factory=list)
    fixed: list[FixedEvent] = field(default_factory=list)
    # Penalty for being outdoors in each (day, hour), already scaled for forecast distance.
    weather: dict[tuple[int, int], int] = field(default_factory=dict)
    # Where the last solve put each session (day, window), to keep the week stable.
    previous: dict[str, tuple[int, str]] = field(default_factory=dict)
    # Where, when and how exactly the last solve had each session: among weeks that cost the same, it stays so
    # (`solver._nothing_moves`). Only a tie-breaker, never a cost.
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
    # (`solver._test_day_strength`) doesn't hold them.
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


def version_of(s: Session) -> str:
    """The name of a session's version for a day away, a test's day or open water; empty for the session as planned."""
    return s.name if s.switched_from or s.swapped_from or s.open_water else ""


def _uses(session: Session) -> set[Sport]:
    if session.sport is Sport.BRICK:
        return {Sport.BIKE, Sport.RUN}
    return {session.sport}


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def window_of(windows: list[Window], t: time) -> Window | None:
    """The window a time falls in, or the nearest one that day."""
    return window_at(windows, t)
