"""Draft weeks: rearranging a week without changing it.

The athlete drags a session (or an other activity) into a window on the Week page, or picks a day and a time with
Move…. Each move goes into one draft per week, stored with the week solved around every move so far. A session the
athlete put somewhere is a strong soft pin (`ScheduleRequest.pinned`): only a hard rule keeps it from there, and the
draft then says which. The week itself changes only on Apply, which keeps the athlete's placements as week edits
(`Keep`, the same edit Undo of the app's changes uses), so later re-solves respect them; Discard deletes the draft.

While dragging, each window says straight away whether the session can go there, from that day and window alone
(`targets`): past days and the part of today that is over (`opens_at`), race day, facility hours, room in the window,
the rules within a day, and the rules across days next to what the re-plan can't move (`holds`). Each place in a
window shows the start the re-plan will use: an outdoor session after sunrise and before sunset where the window
allows, or why not. Other rules across days are found by the re-plan, so a move can be accepted and then not kept.

A day whose session of the same kind (a ride or run, the long session, the hard one) refuses the dragged session can
take it as a swap: that session goes where the dragged one was (`Swap`), when both fit there and the rules across
days hold, and the draft pins both. A drop where the session already is changes nothing, and a draft ends with its
week.

**Times**: `times` has each quarter hour a session or activity can start at in a window, and why not at the others;
one chosen is an exact pin (`DraftMove.at_time`, `week_types.Pin.exact`).

**Refusals**: a test before leg strength or a long session that stays where it is that day, while dragging and in a
swap's other half (`order_refusal`); a window with no room for the trips between places (`_trip_refusal`).
`why_not_on` says why the re-plan moved or dropped a session, by the rule it would break, and `knock_on` what a Move…
place would cost. A form from a tab left open, for a draft applied or discarded since, says so (`Stale`).

**Undo of Apply** (`undo_apply`) takes back only that draft's own moves. Each session goes back to the day and time it
had when that is still free and allowed (`solver.solve`'s `hold`, for that solve only, which Undo of a reset or of
days away uses too), never in a part of today that is over, but for a session whose time today was already over when
the draft was applied: it goes back the same day as it stood (`AppliedDraft.over`). It refuses, naming the later
draft, when a draft applied after it needs those moves or it would drop a session.

`static/week-drag.js` is its client on the Week grid: the drag, and the drop re-planned without leaving the page.
`skip_session` is Skip this week from a session's "…": any session that can still move, no draft open, the same answer
as Your call's skip, with its Undo.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta

from ..core import breaks
from ..core.settings import (
    DAY_FULL,
    DAY_NAMES,
    FACILITY_LABELS,
    Facility,
    Settings,
    TimeRange,
    Window,
    basis_json,
    format_ranges,
)
from ..core.wording import format_clock
from ..planning import tune_ups
from ..planning.decisions import skip_words
from ..planning.options import GRID, LATE, _grid_starts, dark_cost, day_light, ways
from ..planning.planner import (
    AppliedDraft,
    ChangeKind,
    Choice,
    Draft,
    DraftMove,
    Keep,
    Occurrence,
    WeekEdits,
    activity_key,
    first_minute,
    occurrences_for,
    open_from,
    week_settings,
    week_windows,
)
from ..planning.planner import (
    opens_at as opens_at,  # the draft targets and the solve share it
)
from ..planning.sessions import Session, Sport, Week
from ..planning.trade_offs import dark_words
from ..planning.venues import closed, home_hours_words, placement_place, session_place, session_ranges, travel_between
from ..planning.week_rules import across_days, break_refusal, day_conflict, hard_effort, race_closes, test_first, the
from ..planning.week_types import FixedEvent, FixedKind, Placement, Schedule, _uses, clock, minute_of
from ..storage.store import Store, _schedule_to_json, placement_from_dict, placement_to_dict
from ..training.matching import actuals_for
from .service import after_week_edit, places_of, plan, solve_week, week_at

Item = Placement | FixedEvent


def _clock(minutes: int) -> time:
    return time(minutes // 60, minutes % 60)


def where(day: int, start: time) -> str:
    """ "Wed 6:00"."""
    return f"{DAY_NAMES[day]} {format_clock(start)}"


def lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def named(session: Session) -> str:
    """ "the long run", "strength: upper body"."""
    name = lower_first(session.name)
    return name if session.sport is Sport.STRENGTH else f"the {name}"


def noun(item: Item) -> str:
    """How a neighbour is named in a slot: "the swim", "strength", "the hockey game", "the busy time"."""
    if isinstance(item, Placement):
        return the(item.session)
    if item.kind is FixedKind.BLOCKED:
        return "the busy time"
    return f"the {lower_first(item.label)}"


# What can be moved


def session_key(p: Placement) -> str:
    return f"s:{p.session.id}"


def occurrence_of(settings: Settings, edits: WeekEdits, event: FixedEvent) -> Occurrence | None:
    """The week's other activity a fixed event comes from (None for blocked time, a race, and an event from the
    athlete's calendar, which moves only there)."""
    if event.kind is not FixedKind.ACTIVITY or event.calendar or event.race:
        return None
    for o in occurrences_for(settings, edits):
        a = settings.activity(o.activity)
        if a is not None and o.weekday == event.day and o.start == event.start and a.name == event.label:
            return o
    return None


@dataclass
class Movable:
    """A session or an other activity the athlete can move: its key, what it is called, and where it is."""

    key: str
    name: str
    day: int
    start: time
    minutes: int
    placement: Placement | None = None
    event: FixedEvent | None = None
    occurrence: Occurrence | None = None


def movables(
    settings: Settings, schedule: Schedule, edits: WeekEdits, draft: Draft | None, first_open: int, done: set[str]
) -> dict[str, Movable]:
    """What can be moved in ``schedule`` (the draft's, or the week's): sessions and other activities on days that
    aren't over, and not done. A moved activity keeps the key of its move."""
    out: dict[str, Movable] = {}
    for p in schedule.placements:
        if p.day >= first_open and p.session.id not in done:
            key = session_key(p)
            out[key] = Movable(key, p.session.name, p.day, p.start, p.minutes, placement=p)
    for f in schedule.fixed:
        o = occurrence_of(settings, edits, f)
        if o is None or f.day < first_open:
            continue
        key = activity_key(o)
        for m in draft.moves if draft else []:
            if m.activity is not None and (m.activity.activity, m.weekday, m.start) == (o.activity, o.weekday, o.start):
                key = m.key
        out[key] = Movable(key, f.label, f.day, f.start, f.minutes, event=f, occurrence=o)
    return out


# Where it can go: drop targets with their slots


@dataclass
class Slot:
    """One place in a window: before or after what is there, at the start time the changeover gives."""

    position: int
    start: time
    end: time
    # "After the swim", "Before the swim", or the window's name in an empty one.
    label: str
    # "the swim moves to 6:55", "the swim stays at 6:00", or "".
    shifts: str
    # Why an outdoor session can't be in daylight there: "outdoors before sunrise (7:05)", "indoors: outdoors it
    # would be after dark (sunset 16:43)", or "".
    light: str = ""

    @property
    def times(self) -> str:
        return f"{format_clock(self.start)}–{format_clock(self.end)}"


@dataclass
class Swap:
    """The session a target swaps the dragged one with, and where that one goes: the dragged one's day."""

    placement: Placement
    day: int
    window: str
    start: time
    # Sessions of the same kind on the two days that the re-plan moves to make room (one ride a day...).
    displaced: list[Placement] = field(default_factory=list)

    @property
    def short(self) -> str:
        """ "Swap with the long run"."""
        return f"Swap with {named(self.placement.session)}"

    @property
    def text(self) -> str:
        """ "Swaps with the long run, which goes to Sunday 6:30"."""
        name = named(self.placement.session)
        return f"Swaps with {name}, which goes to {DAY_FULL[self.day]} {format_clock(self.start)}"


@dataclass
class Target:
    """A window as a drop target: whether the thing can go there and, if not, why ("No room for 60 min")."""

    day: int
    window: Window
    ok: bool
    reason: str | None = None
    # In a sentence, for Move…: "no room: busy until 19:00, then Cadence and recovery until 20:15".
    long_reason: str | None = None
    slots: list[Slot] = field(default_factory=list)
    # Set when going there swaps the thing with that day's session of the same kind.
    swap: Swap | None = None
    # What the re-plan would move because of it, with the rule: "Sunday's long run would move: leg strength doesn't
    # go the day before a long session".
    cost: list[str] = field(default_factory=list)
    # Each quarter hour it can start at in the window, and why not at the others (`times`).
    times: list[TimeChoice] = field(default_factory=list)


@dataclass
class TimeChoice:
    """A start on the quarter hour in a window: whether the thing can start then, and why not ("the hockey game is
    19:30–21:00"), or what it means there ("outdoors after dark (sunset 17:52)", "the swim moves")."""

    start: time
    end: time
    ok: bool
    reason: str = ""
    note: str = ""

    @property
    def times(self) -> str:
        return f"{format_clock(self.start)}–{format_clock(self.end)}"


def _in_window(item: Item, w: Window) -> bool:
    if isinstance(item, Placement):
        return item.window == w.name
    return item.start < w.end and item.end > w.start


def _after(earliest: int, ranges: list[TimeRange], minutes: int) -> list[int]:
    """The starts the re-plan uses from ``earliest`` in the ranges (`options._grid_starts`): the quarter hours, and
    ``earliest`` itself (the end of what is before, with its changeover) when the quarter hour after it leaves no
    room."""
    out: list[int] = []
    for r in ranges:
        lo = max(earliest, minute_of(r.start))
        if lo < minute_of(r.end):
            out += _grid_starts([TimeRange(start=clock(lo), end=r.end)], minutes)
    return out


def _fits(
    settings: Settings,
    schedule: Schedule,
    thing: Movable,
    day: int,
    w: Window,
    earliest: int,
    away: dict | None = None,
    prefer: bool = True,
) -> tuple[int, str] | None:
    """The start from ``earliest`` where the thing goes in the window (and a pool, gym or track's hours, or what there
    is on a day ``away``), and why it isn't in daylight there ("" when it is, or indoors anyway).

    With ``prefer`` it is the start the re-plan takes for a session pinned there: the cheapest way of doing it (indoors
    or outdoors, outdoors in daylight, a long session in the morning), then the earliest. The forecast isn't counted.
    Without, the earliest start any way."""
    minutes = thing.minutes
    if thing.placement is None:
        starts = _after(earliest, [w.span], minutes)
        return (starts[0], "") if starts else None
    s = thing.placement.session
    month = (schedule.week_start + timedelta(days=day)).month
    light = day_light(settings, schedule.week_start, day)
    p = settings.penalties
    best: tuple[int, int, bool] | None = None  # (cost, start, indoor)
    for indoor, extra in ways(settings, away, s, day, w.span, month):
        for r in session_ranges(settings, away, s, day, w.span, indoor):
            for st in _after(earliest, [r], minutes):
                cost = 0
                if prefer:
                    cost = extra + (p.long_late if s.long and st >= LATE else 0)
                    if not indoor:
                        cost += dark_cost(settings, s, light, st, minutes, True)
                if best is None or (cost, st, indoor) < best:
                    best = (cost, st, indoor)
                if not prefer:
                    break
    if best is None:
        return None
    _, st, indoor = best
    note = ""
    outdoors = any(not i for i, _ in ways(settings, away, s, day, w.span, month))
    # Easy running in the dark with `Settings.easy_runs_after_dark` needs no word: the athlete chose it.
    counted = dark_cost(settings, s, light, st, minutes, True)
    if light is not None and outdoors and counted and (words := dark_words(light, st, st + minutes)):
        note = f"indoors: outdoors it would be {words}" if indoor else f"outdoors {words}"
        if not indoor and (home := home_hours_words(settings, s, day, st, st + minutes, away)):
            note += f": {home}"
    return st, note


def slots(
    settings: Settings,
    schedule: Schedule,
    thing: Movable,
    day: int,
    w: Window,
    gap: int,
    earliest: int = 0,
    away: dict | None = None,
) -> list[Slot]:
    """Each place in the window the thing can go, before or after what is there, with what shifts to make room.
    Nothing starts before ``earliest`` (now, on today), and nothing goes before what has already started."""
    items: list[Item] = [
        i
        for i in schedule.on(day)
        if _in_window(i, w)
        and i is not thing.placement
        and i is not thing.event
        and not (isinstance(i, Placement) and thing.placement and i.session.id == thing.placement.session.id)
    ]
    items.sort(key=lambda i: minute_of(i.start))
    out: list[Slot] = []
    seen: set[int] = set()

    def place(k: int, prefer: bool) -> tuple[int, str, list[str]] | None:
        """The thing after the first ``k`` items: its start, its daylight note and what shifts, or None. Between two
        sessions at places in different buildings the trips (via home) come on top of the changeover, and a session
        at a place leaves the trip there after the window opens and home before it closes (`travel_between`)."""
        lo, hi = minute_of(w.start), minute_of(w.end)
        # The end of the thing before (None: the window's start) and where it was.
        last: int | None = None
        last_at: Facility | None = None

        def after(at: Facility | None) -> int:
            """The earliest start for something at ``at`` after what came before."""
            first = lo + settings.travel_to(at)
            return first if last is None else max(first, last + gap + travel_between(settings, last_at, at))

        new_start: int | None = None
        note = ""
        shifted: list[str] = []
        for j, item in enumerate([*items[:k], None, *items[k:]]):
            if item is None:
                at = _thing_place(settings, thing, day, None, away)
                found = _fits(settings, schedule, thing, day, w, max(after(at), earliest), away, prefer)
                if found is not None and (moved := _thing_place(settings, thing, day, found[0], away)) != at:
                    # Indoors it may be at home or at a place, by its start: weigh the trip to where it is.
                    at = moved
                    found = _fits(settings, schedule, thing, day, w, max(after(at), earliest), away, prefer)
                if found is None or found[0] + thing.minutes + settings.travel_to(at) > hi:
                    return None
                new_start, note = found
                last, last_at = new_start + thing.minutes, at
            elif j > k and minute_of(item.start) < earliest:
                return None  # it has already started: nothing goes before it now
            elif isinstance(item, FixedEvent):
                if j > k and after(None) > minute_of(item.start):
                    return None
                end = minute_of(item.start) + item.minutes
                last, last_at = (end, None) if last is None else (max(last, end), None)
            else:
                at = placement_place(settings, item) if not item.legs else None
                st = max(after(at), minute_of(item.start)) if j > k else minute_of(item.start)
                if st != minute_of(item.start):
                    # Pushed on, it goes to the quarter hour after, as the re-plan puts it, where that fits.
                    quarter = -(-st // GRID) * GRID
                    if quarter + item.minutes + settings.travel_to(at) <= hi:
                        st = quarter
                if st + item.minutes + (settings.travel_to(at) if j > k else 0) > hi:
                    return None
                if st != minute_of(item.start):
                    shifted.append(f"{noun(item)} moves to {format_clock(_clock(st))}")
                end = st + item.minutes
                last, last_at = (end, at) if last is None or end >= last else (last, last_at)
        return (new_start, note, shifted) if new_start is not None else None

    for k in range(len(items) + 1):
        # The start the re-plan prefers (in daylight); where that leaves no room for what follows, the earliest.
        found = place(k, True) or place(k, False)
        if found is None or found[0] in seen:
            continue
        new_start, note, shifted = found
        seen.add(new_start)
        if not items:
            label = w.name
        elif k == 0:
            label = f"Before {noun(items[0])}"
        else:
            label = f"After {noun(items[k - 1])}"
        if shifted:
            shifts = ", ".join(shifted)
        elif items:
            near = items[k - 1] if k > 0 else items[0]
            shifts = f"{noun(near)} stays at {format_clock(near.start)}"
        else:
            shifts = ""
        out.append(Slot(k, _clock(new_start), _clock(new_start + thing.minutes), label, shifts, note))
    return out


def _where_words(settings: Settings, s: Session, ranges: list[TimeRange]) -> str:
    """ "the pool is open 6:00–8:30": the hours a session can be done in a window, where they are a place's."""
    hours = format_ranges(ranges) if ranges else ""
    if s.sport is Sport.SWIM:
        return f"the pool is open {hours}" if hours else "the pool is closed then"
    if s.sport is Sport.STRENGTH and settings.has_gym:
        return f"the gym is open {hours}" if hours else "the gym is closed then"
    return f"it can be done {hours} here" if hours else "it can't be done in this window"


def order_refusal(session: Session, day: int, start: int, placements: list[Placement], stay: set[str]) -> str | None:
    """The hard rule on the order of a day ``session`` breaks starting at minute ``start`` on ``day``, next to the
    sessions there that stay where they are (``stay``: done, kept or placed by the athlete): a test goes before leg
    strength or a long session the same day (`week_rules.test_first`). The re-plan reorders the others itself. None
    when it holds."""
    for p in placements:
        if p.day != day or p.session.id == session.id or p.session.id not in stay or not p.minutes:
            continue
        at = minute_of(p.start)
        if test_first(session, p.session) and start >= at:
            return f"{p.session.name} is earlier on {DAY_FULL[day]} and stays there, and {_first(session, p.session)}"
        if test_first(p.session, session) and start <= at:
            return f"{p.session.name} is later on {DAY_FULL[day]} and stays there, and {_first(p.session, session)}"
    return None


def _first(test: Session, other: Session) -> str:
    """The order rule for this pair, in words: "a test goes before a long session the same day"."""
    return (
        "a test goes before a long session the same day"
        if other.long
        else f"a {_test_noun(test)} goes before leg strength the same day"
    )


def _test_noun(test: Session) -> str:
    return {Sport.SWIM: "swim test", Sport.BIKE: "bike test", Sport.RUN: "run test"}.get(test.sport, "test")


def times(
    settings: Settings,
    schedule: Schedule,
    thing: Movable,
    day: int,
    w: Window,
    gap: int,
    earliest: int = 0,
    away: dict | None = None,
    held: set[str] | frozenset[str] = frozenset(),
) -> list[TimeChoice]:
    """Each start on the quarter hour (`options.GRID`) in the window, from ``earliest``, with whether the thing can
    start there: the place's hours (a pool, a gym, the home training hours), the other activities and blocked time
    with the changeover, the trips to the place, and the sessions that stay where they are (``held``: done, kept or
    placed by the athlete). The note says what it means there: indoors or outdoors in the dark (`dark_cost`, a soft
    rule the athlete may choose to break), and a session the re-plan moves to make room."""
    minutes = thing.minutes
    lo, hi = minute_of(w.start), minute_of(w.end)
    s = thing.placement.session if thing.placement is not None else None
    month = (schedule.week_start + timedelta(days=day)).month
    light = None if s is None else day_light(settings, schedule.week_start, day)
    items = [
        i
        for i in schedule.on(day)
        if i is not thing.placement
        and i is not thing.event
        and not (isinstance(i, Placement) and s is not None and i.session.id == s.id)
    ]
    # Each way it can be done (outdoors, indoors) and the hours it can in the window.
    hours = (
        {
            indoor: session_ranges(settings, away, s, day, w.span, indoor)
            for indoor, _ in ways(settings, away, s, day, w.span, month)
        }
        if s is not None
        else {}
    )
    out: list[TimeChoice] = []
    first = -(-max(lo, earliest) // GRID) * GRID
    for st in range(first, hi - minutes + 1, GRID):
        end = st + minutes
        choice = TimeChoice(_clock(st), _clock(end), True)
        out.append(choice)
        place = None
        if s is not None:
            usable = [
                indoor
                for indoor, ranges in hours.items()
                if any(minute_of(r.start) <= st and end <= minute_of(r.end) for r in ranges)
            ]
            if not usable:
                choice.ok = False
                choice.reason = _where_words(settings, s, next(iter(hours.values())))
                continue
            dark = False in usable and bool(dark_cost(settings, s, light, st, minutes, True))
            words = dark_words(light, st, end) if dark and light is not None else None
            # Outdoors where it can be, indoors when outdoors is in the dark and indoors is open.
            indoor = True in usable and (False not in usable or dark)
            if words:
                choice.note = f"indoors: outdoors it would be {words}" if indoor else f"outdoors {words}"
            legs = thing.placement is not None and thing.placement.legs
            place = (
                session_place(settings, away, s, day, st, minutes, indoor) if settings.travels and not legs else None
            )
        trip = settings.travel_to(place)
        if trip and (st - trip < lo or end + trip > hi):
            choice.ok = False
            choice.reason = f"no room for the {trip} min trip each way to the {FACILITY_LABELS[place].lower()}"
            continue
        if s is not None and (order := order_refusal(s, day, st, [i for i in items if isinstance(i, Placement)], held)):
            choice.ok = False
            choice.reason = order
            continue
        moves: list[str] = []
        for i in items:
            a, b = minute_of(i.start), minute_of(i.start) + max(i.minutes, 1)
            if isinstance(i, FixedEvent) or (isinstance(i, Placement) and (i.session.id in held or a < earliest)):
                if a < end + gap + trip and st - trip < b + gap:
                    span = f"{format_clock(i.start)}–{format_clock(_clock(b))}"
                    blocked = isinstance(i, FixedEvent) and i.kind is FixedKind.BLOCKED
                    if a < end and st < b:
                        choice.reason = f"busy {span}" if blocked else f"{noun(i)} is {span}"
                    else:
                        trip_words = f" and the {trip} min trip" if trip else ""
                        what = "the busy time" if blocked else noun(i)
                        choice.reason = f"too close to {what} ({span}): the {gap} min changeover{trip_words}"
                    choice.ok = False
                    break
            elif a < end + gap and st < b + gap:
                moves.append(f"{noun(i)} moves")
        if choice.ok and moves:
            choice.note = ", ".join(filter(None, [choice.note, *moves]))
    return out


def _thing_place(settings: Settings, thing: Movable, day: int, start: int | None, away: dict | None) -> Facility | None:
    """Where the thing would be at ``start`` (its own start when None), for the trips to it: `session_place`."""
    p = thing.placement
    if p is None or p.legs or not settings.travels:
        return None
    at = minute_of(p.start) if start is None else start
    return session_place(settings, away, p.session, day, at, thing.minutes, p.indoor)


def _trip_refusal(
    settings: Settings,
    schedule: Schedule,
    thing: Movable,
    day: int,
    w: Window,
    gap: int,
    earliest: int,
    away: dict | None,
) -> str | None:
    """Why a window that would hold the thing without travel doesn't with it: "no room for the trip: 60 min and
    15 min each way to the gym"; None when travel isn't why."""
    if not settings.travels:
        return None
    near = settings.model_copy(update={"travel_minutes": {}})
    if not slots(near, schedule, thing, day, w, gap, earliest, away):
        return None
    at = _thing_place(settings, thing, day, None, away)
    if trip := settings.travel_to(at):
        return f"no room for the trip: {thing.minutes} min and {trip} min each way to the {FACILITY_LABELS[at].lower()}"
    return "no room for the trips to and from the sessions around it"


def _occupied(schedule: Schedule, thing: Movable, day: int, w: Window) -> str:
    """ "busy until 19:00, then Cadence and recovery until 20:15": what fills a window."""
    parts = []
    for i in schedule.on(day):
        if not _in_window(i, w) or i is thing.placement or i is thing.event:
            continue
        if isinstance(i, FixedEvent) and i.kind is FixedKind.BLOCKED:
            parts.append(f"busy until {format_clock(i.end)}")
        else:
            name = i.session.name if isinstance(i, Placement) else i.label
            parts.append(f"{name} until {format_clock(i.end)}")
    return ", then ".join(parts)


ALREADY_OVER = "Already over"


def _tiring(session: Session) -> bool:
    """A session the race rehearsal brick can't follow: a long one, or a hard endurance one."""
    return session.long or (session.endurance and session.hard)


def rule_across_days(
    session: Session, day: int, others: list[Placement], fixed: list[FixedEvent], before
) -> str | None:
    """`across_days`, and the race rehearsal brick on fresh legs (the scheduler's rule): nothing hard or long the
    day before it."""
    if why := across_days(session, day, others, fixed, before):
        return why
    if _tiring(session) and day < 6:
        if any(p.day == day + 1 and p.session.rehearsal for p in others):
            return "the race rehearsal brick is the next day, and nothing hard or long goes the day before it"
    if session.rehearsal:
        if day > 0 and (q := next((p for p in others if p.day == day - 1 and _tiring(p.session)), None)):
            return f"{q.session.name} is the day before, and the race rehearsal brick goes on fresh legs"
        if day == 0 and before is not None and (before.hard or before.long):
            return "last Sunday was hard or long, and the race rehearsal brick goes on fresh legs"
    return None


@dataclass
class Holds:
    """What the re-plan of a draft can't move: sessions done, kept by a week edit or put somewhere by the athlete,
    and the days made easy for low readiness. A rule across days next to one of them is sure to refuse a target."""

    sessions: set[str] = field(default_factory=set)
    easy_days: set[int] = field(default_factory=set)
    # Of those, the ones no swap moves either: done, or made easier on their day.
    done: set[str] = field(default_factory=set)
    # Days off ill or injured and the easy days after them (`breaks.py`), by weekday.
    off: dict[int, frozenset[str]] = field(default_factory=dict)
    gentle: dict[int, frozenset[str]] = field(default_factory=dict)
    # The lighter days around a B race, and its own day (`tune_ups.light_days`).
    light: dict[int, tune_ups.LightDay] = field(default_factory=dict)

    def conflict(self, schedule: Schedule, session: Session, day: int, first_open: int) -> str | None:
        """The hard rule across days ``session`` breaks on ``day``, next to what stays where it is."""
        if day in self.easy_days and session.endurance and session.hard:
            return f"{DAY_FULL[day]} takes no hard session: readiness is low"
        if why := break_refusal(self.off, self.gentle, session, day, self.light):
            return why
        stay = [
            p
            for p in schedule.placements
            if p.session.id != session.id and (p.session.id in self.sessions or p.day < first_open)
        ]
        return rule_across_days(session, day, stay, schedule.fixed, schedule.before)


def holds(store: Store, week: Week, today: date, schedule: Schedule, draft: Draft | None) -> Holds:
    """What stays where it is in ``schedule`` (the draft's, or the week's) when the draft is re-planned."""
    edits = store.edits(week.start)
    first_open = first_open_day(week, today)
    done = done_sessions(store, schedule, today)
    sessions = done | {k.session for k in edits.keep}
    sessions |= {m.session for m in draft.moves if m.session} if draft else set()
    easier = [c for c in edits.active(ChangeKind.EASIER) if c.weekday is not None]
    sessions |= {c.session for c in easier}
    # A test postponed for low readiness moves freely, but its day takes no hard session, as an eased one's doesn't.
    postponed = [c for c in edits.active(ChangeKind.POSTPONE) if c.weekday is not None]
    easy = {c.weekday for c in [*easier, *postponed] if c.weekday >= first_open}
    settings = store.settings()
    return Holds(
        sessions,
        easy,
        done | {c.session for c in easier},
        breaks.sports_off(settings, week.start),
        breaks.sports_easy(settings, week.start),
        tune_ups.light_days(settings, week.start),
    )


def _same_kind(a: Session, b: Session) -> bool:
    """Two sessions a day holds only one of: the same sport (a brick is a ride and a run), both long, or both hard."""
    return bool(_uses(a) & _uses(b)) or (a.long and b.long) or (a.endurance and a.hard and b.endurance and b.hard)


def swap_for(
    settings: Settings,
    schedule: Schedule,
    windows: list[list[Window]],
    thing: Movable,
    day: int,
    first_open: int,
    gap: int,
    opens: int = 0,
    away: dict | None = None,
    held: Holds | None = None,
    why: list[str] | None = None,
) -> Swap | None:
    """The session on ``day`` the thing can trade places with: one of the same kind (the long one first) that fits
    where the thing is now (its window first, then the day's others), with every rule within and across the two days
    holding once both have moved, next to what the re-plan can't move (``held``; without it, nothing moves). Another
    session of the same kind that the re-plan can move makes room by itself. None when there is none; then ``why``
    gets the swap the order of the thing's day refused, in words ("a swap with the swim test would put it after
    Strength: legs on Sunday, ...")."""
    p = thing.placement
    if p is None or day == p.day or p.legs or not p.minutes:
        return None
    s = p.session
    done = held.done if held is not None else set()

    def stays(x: Placement) -> bool:
        return held is None or x.session.id in held.sessions or x.day < first_open

    fixed_on = {d: [f for f in schedule.fixed if f.day == d] for d in (day, p.day)}
    candidates = [
        o
        for o in schedule.placements
        if o.day == day
        and o.session.id != s.id
        and o.session.id not in done
        and not o.legs
        and o.minutes
        and _same_kind(s, o.session)
        and (o.session.name, o.minutes) != (s.name, p.minutes)  # the same session: swapping changes nothing
    ]
    candidates.sort(key=lambda o: (o.session.long != s.long, not (_uses(o.session) & _uses(s))))
    for o in candidates:
        there = [x for x in schedule.placements if x.day == day and x is not o and x.session.id != s.id and stays(x)]
        if day_conflict(settings, s, day, there, fixed_on[day]) is not None:
            continue
        back = [x for x in schedule.placements if x.day == p.day and x.session.id != s.id and stays(x)]
        if day_conflict(settings, o.session, p.day, back, fixed_on[p.day]) is not None:
            continue
        # The week once both have moved: the rules across days, next to what stays where it is.
        moved = [replace(x, day=day) if x is p else replace(x, day=p.day) if x is o else x for x in schedule.placements]
        swapped = replace(schedule, placements=moved)
        if held is not None:
            both = replace(held, sessions=held.sessions | {s.id, o.session.id})
            if both.conflict(swapped, s, day, first_open) or both.conflict(swapped, o.session, p.day, first_open):
                continue
        # What the re-plan has to move off the two days anyway (a second ride on a brick's day), and where the other
        # one goes: the dragged one's window, at the start the re-plan takes, else another window.
        displaced = [
            x
            for x in schedule.placements
            if not stays(x)
            and x is not p
            and x is not o
            and ((x.day == day and _same_kind(s, x.session)) or (x.day == p.day and _same_kind(o.session, x.session)))
        ]
        gone = [p, o, *displaced]
        rest = replace(schedule, placements=[x for x in schedule.placements if all(x is not g for g in gone)])
        other = Movable(session_key(o), o.session.name, o.day, o.start, o.minutes, placement=o)
        earliest = opens if p.day == first_open else 0
        for w in sorted(windows[p.day], key=lambda w: w.name != p.window):
            if closed(settings, o.session, p.day, w, away):
                continue
            found = slots(settings, rest, other, p.day, w, gap, earliest, away)
            if held is not None and found:
                # Its place there keeps the order of the day with what stays (a test before leg strength).
                stay = held.sessions
                orders = [order_refusal(o.session, p.day, minute_of(sl.start), rest.placements, stay) for sl in found]
                if all(orders) and why is not None:
                    why.append(f"a swap with the {lower_first(o.session.name)} would not work: {orders[0]}")
                found = [sl for sl, why_not in zip(found, orders, strict=True) if why_not is None]
            if found:
                at = next((sl for sl in found if sl.start == p.start), found[0])
                return Swap(o, p.day, w.name, at.start, displaced)
    return None


def _rule(text: str) -> str:
    """The rule in a reason from `across_days`: "leg strength doesn't go the day before a long session"."""
    return text.split(", and ", 1)[1] if ", and " in text else text


def knock_on(schedule: Schedule, p: Placement, day: int, first_open: int, held: Holds | None = None) -> list[str]:
    """The sessions next to ``day`` the re-plan would move if ``p`` went there, each with the rule across days it
    would break: "Sunday's brick would move: leg strength doesn't go the day before a long session". Sessions it
    can't move (``held``) refuse the target instead (`Holds.conflict`)."""
    moved = replace(p, day=day)
    out = []
    for x in schedule.placements:
        if x.session.id == p.session.id or abs(x.day - day) != 1 or x.day < first_open:
            continue
        if held is not None and x.session.id in held.sessions:
            continue
        why = rule_across_days(p.session, day, [x], [], None) or rule_across_days(x.session, x.day, [moved], [], None)
        if why:
            out.append(f"{DAY_FULL[x.day]}'s {lower_first(x.session.name)} would move: {_rule(why)}")
    return out


def why_not_on(
    settings: Settings, schedule: Schedule, p: Placement, day: int, stays: set[str], first_open: int
) -> str | None:
    """Why the re-plan took ``p`` off ``day`` (moved it, or dropped it): the rule it would break there next to what
    stays where it is (``stays``: what the athlete placed, done or kept; and days that are over), as "strength: full
    body is the day before, and a long session doesn't follow leg strength". None when no rule says (it made room
    in a window, or the solve traded days)."""
    stay = [
        x for x in schedule.placements if x.session.id != p.session.id and (x.session.id in stays or x.day < first_open)
    ]
    back = replace(p, day=day)
    why = rule_across_days(p.session, day, stay, schedule.fixed, schedule.before)
    for x in stay:
        if why is None and abs(x.day - day) == 1:
            if found := rule_across_days(x.session, x.day, [back], [], None):
                why = f"{x.session.name} is on {DAY_FULL[x.day]} now, and {_rule(found)}"
    if why is None:
        there = [x for x in stay if x.day == day]
        why = day_conflict(settings, p.session, day, there, [f for f in schedule.fixed if f.day == day])
    return lower_first(why) if why else None


def targets(
    settings: Settings,
    schedule: Schedule,
    windows: list[list[Window]],
    thing: Movable,
    first_open: int,
    gap: int,
    opens: int = 0,
    away: dict | None = None,
    held: Holds | None = None,
) -> list[Target]:
    """Every window of the week as a drop target for ``thing``. On the first open day (today, in the week under
    way) nothing starts before minute ``opens`` (`opens_at`): a window over by then is "Already over". The rules
    across days are checked against what the re-plan can't move (``held``, `holds`)."""
    out: list[Target] = []
    for day in range(7):
        others = [
            p
            for p in schedule.placements
            if p.day == day and not (thing.placement and p.session.id == thing.placement.session.id)
        ]
        fixed = [f for f in schedule.fixed if f.day == day and f is not thing.event]
        conflict = None
        swap: Swap | None = None
        on_day = schedule
        if thing.placement is not None and day >= first_open:
            s = thing.placement.session
            # A second long session on the day: the other one stays where it is if the re-plan can't move it.
            other_long = next((o for o in others if o.session.long), None)
            long = s.long and other_long is not None and held is not None and other_long.session.id in held.sessions
            conflict = day_conflict(settings, s, day, others, fixed, long=long)
            if conflict is not None or (s.long and other_long is not None):
                # Without a swap, a long session the re-plan can move makes room by itself.
                no_swap: list[str] = []
                swap = swap_for(settings, schedule, windows, thing, day, first_open, gap, opens, away, held, no_swap)
                if swap is None and conflict and no_swap:
                    conflict += ", and " + no_swap[0]
                if swap is not None:
                    conflict = None
                    gone = [swap.placement, *swap.displaced]
                    on_day = replace(
                        schedule, placements=[x for x in schedule.placements if all(x is not g for g in gone)]
                    )
                elif conflict and _tiring(s) and day + 1 == thing.placement.day:
                    # Why no swap with the race rehearsal brick: it would come the day after this session.
                    if any(o.day == day and o.session.rehearsal for o in others):
                        conflict += (
                            ", and a swap with the race rehearsal brick would put this the day before it: "
                            "nothing hard or long goes the day before the rehearsal"
                        )
            if conflict is None and swap is None and held is not None:
                conflict = held.conflict(schedule, s, day, first_open)
        for w in windows[day]:
            if day < first_open:
                out.append(Target(day, w, False, "Past", f"{DAY_FULL[day]} has passed"))
                continue
            earliest = opens if day == first_open else 0
            if minute_of(w.end) <= earliest:
                out.append(Target(day, w, False, ALREADY_OVER, lower_first(ALREADY_OVER)))
                continue
            if (closes := race_closes(schedule.fixed, day)) and (thing.placement or closes == "race day"):
                out.append(Target(day, w, False, closes[:1].upper() + closes[1:], f"{DAY_FULL[day]} is {closes}"))
                continue
            if conflict:
                out.append(Target(day, w, False, conflict[:1].upper() + conflict[1:], conflict))
                continue
            shut = closed(settings, thing.placement.session, day, w, away) if thing.placement is not None else None
            if shut:
                out.append(Target(day, w, False, shut[:1].upper() + shut[1:], shut))
                continue
            found = slots(settings, on_day, thing, day, w, gap, earliest, away)
            if not found and earliest and slots(settings, on_day, thing, day, w, gap, away=away):
                long = f"too late: the {w} window ends at {format_clock(w.end)}"
                out.append(Target(day, w, False, f"Too late for {thing.minutes} min", long))
                continue
            if not found and (trip := _trip_refusal(settings, on_day, thing, day, w, gap, earliest, away)):
                out.append(Target(day, w, False, "No room for the trip", trip))
                continue
            if not found:
                busy = _occupied(on_day, thing, day, w)
                long = f"no room: {busy}" if busy else f"the {w} window has no room for {thing.minutes} minutes"
                out.append(Target(day, w, False, f"No room for {thing.minutes} min", long))
                continue
            if thing.placement is not None and held is not None:
                # A test before leg strength or a long session that stays where it is that day, or after one.
                s = thing.placement.session
                orders = [order_refusal(s, day, minute_of(sl.start), on_day.placements, held.sessions) for sl in found]
                if all(orders):
                    out.append(Target(day, w, False, orders[0][:1].upper() + orders[0][1:], orders[0]))
                    continue
                found = [sl for sl, o in zip(found, orders, strict=True) if o is None]
            cost = knock_on(on_day, thing.placement, day, first_open, held) if thing.placement and not swap else []
            stay = held.sessions if held is not None else set()
            quarters = times(settings, on_day, thing, day, w, gap, earliest, away, stay)
            out.append(Target(day, w, True, slots=found, swap=swap, cost=cost, times=quarters))
    return out


# The draft: stored, solved, moved, applied


def basis(store: Store, week: Week, today: date) -> str:
    """What a draft's solve started from: the week as stored, its edits and the day. A draft whose basis changed
    (a sync re-planned the week, a day went by) is solved again. A field added to the settings or the edits since
    drafts kept a basis is left out while it says nothing (`settings.basis_json`, `_edits_json`), so an upgrade alone
    changes no draft's basis."""
    schedule = store.schedule(week.start)
    text = "|".join(
        [
            _schedule_to_json(schedule) if schedule else "",
            _edits_json(store.edits(week.start)),
            *(i.model_dump_json() for i in store.edits(week.start).calendar),
            basis_json(store.settings()),
            today.isoformat(),
        ]
    )
    return hashlib.sha256(text.encode()).hexdigest()


# The week's edits added since drafts kept a basis: left out of it while empty (`basis`). A new one goes here.
EDITS_ADDED = ("hours", "hours_before", "added")


def _edits_json(edits: WeekEdits) -> str:
    return edits.model_dump_json(exclude={name for name in EDITS_ADDED if not getattr(edits, name)})


def draft_edits(settings: Settings, edits: WeekEdits, draft: Draft) -> WeekEdits:
    """The week's edits with the draft's moved other activities."""
    moved = [m for m in draft.moves if m.activity is not None]
    if not moved:
        return edits
    out = edits.model_copy(deep=True)
    current = occurrences_for(settings, edits)
    for m in moved:
        assert m.activity is not None
        current = [o for o in current if not o.same_time(m.activity)]
        current.append(m.activity.model_copy(update={"weekday": m.weekday, "start": m.start}))
    out.activities = current
    return out


def solve(store: Store, week: Week, draft: Draft, today: date, now: datetime | None = None) -> Schedule:
    settings = store.settings()
    edits = draft_edits(settings, store.edits(week.start), draft)
    pinned = {m.session: m.pin for m in draft.moves if m.session}
    return plan(store, week, today, edits=edits, pinned=pinned, now=now)


def current(store: Store, week: Week, today: date, now: datetime | None = None) -> tuple[Draft, Schedule] | None:
    """The week's draft, solved again if the week changed under it. None without a draft, and once the week is over:
    a draft ends with its week (it is deleted then, unapplied)."""
    row = store.draft(week.start)
    if row is None:
        return None
    if first_open_day(week, today) >= 7:
        store.delete_draft(week.start)
        return None
    draft, schedule, was = row
    is_now = basis(store, week, today)
    if schedule is None or was != is_now:
        schedule = solve(store, week, draft, today, now)
        store.save_draft(week.start, draft, schedule, is_now)
    return draft, schedule


def _save(store: Store, week: Week, draft: Draft, today: date, now: datetime | None = None) -> Schedule:
    schedule = solve(store, week, draft, today, now)
    store.save_draft(week.start, draft, schedule, basis(store, week, today))
    return schedule


class Stale(ValueError):
    """A draft form from a page that is out of date: its draft was applied or discarded, or the move or change it
    undoes was already undone, in another tab or window. ``notice`` says which (the Week page's line for it)."""

    def __init__(self, notice: str):
        super().__init__(notice)
        self.notice = notice


def _shown(store: Store, week: Week, today: date, draft_id: str | None, now: datetime | None = None):
    """The draft a form was posted from (``draft_id``: its `Draft.id`; None from a form that doesn't say), with its
    schedule. `Stale` when it is gone: "applied" if the week applied it, else "discarded"."""
    found = current(store, week, today, now)
    if found is not None and (draft_id is None or found[0].id == draft_id):
        return found
    applied = draft_id is not None and any(a.draft == draft_id for a in store.edits(week.start).applied)
    raise Stale("applied" if applied else "discarded" if draft_id is not None else "gone")


def first_open_day(week: Week, today: date) -> int:
    """The week's first day a session can move to: not one that is over, nor one before the plan starts."""
    return max(week.first_day, min(7, (today - week.start).days))


def done_sessions(store: Store, schedule: Schedule, today: date) -> set[str]:
    actuals = actuals_for(store, schedule, today)
    return {p.session.id for p in schedule.placements if actuals.session(p).done}


def movable_now(
    store: Store, week: Week, today: date, now: datetime | None = None
) -> tuple[Schedule, dict[str, Movable]]:
    """The schedule moves start from (the draft's, or the week's) and what can be moved in it."""
    settings = week_settings(store.settings(), store.edits(week.start))
    found = current(store, week, today, now)
    draft, schedule = found if found else (None, store.schedule(week.start))
    if schedule is None:
        raise ValueError("this week isn't planned")
    edits = draft_edits(settings, store.edits(week.start), draft) if draft else store.edits(week.start)
    done = done_sessions(store, schedule, today)
    return schedule, movables(settings, schedule, edits, draft, first_open_day(week, today), done)


def target_list(
    store: Store, week: Week, today: date, key: str, opens: int = 0, now: datetime | None = None
) -> tuple[Movable, list[Target]]:
    # Where a session can go is checked against this week's own opening hours (`WeekEdits.hours`).
    settings = week_settings(store.settings(), store.edits(week.start))
    schedule, things = movable_now(store, week, today, now)
    thing = things.get(key)
    if thing is None:
        raise ValueError("that can't be moved")
    edits = store.edits(week.start)
    windows = week_windows(settings, edits)
    first_open = first_open_day(week, today)
    row = store.draft(week.start)
    held = holds(store, week, today, schedule, row[0] if row else None)
    found = targets(
        settings, schedule, windows, thing, first_open, settings.changeover_minutes, opens, edits.away_map(), held
    )
    return thing, found


def move(
    store: Store,
    week: Week,
    today: date,
    key: str,
    day: int,
    window: str,
    position: int,
    opens: int = 0,
    now: datetime | None = None,
    start: time | None = None,
) -> Schedule:
    """Put a session or an other activity in a window of the draft, before or after what is there (``position``) or
    at a time the athlete chose (``start``, a quarter hour from `times`), and re-plan the draft around it. Opens the
    draft on the first move. Nothing goes in the part of today that is over (``opens``,
    from `opens_at`; ``now`` keeps the re-plan out of it too). A drop where it already is changes nothing; a drop
    on a day whose session of the same kind it swaps with (`Swap`) moves that one to where it was."""
    thing, found = target_list(store, week, today, key, opens, now)
    target = next((t for t in found if t.day == day and t.window.name == window), None)
    if target is None or not target.ok:
        raise ValueError(target.long_reason if target else "no such window")
    slot = next((s for s in target.slots if s.position == position), None)
    if start is not None:
        # At the time chosen: the draft pins it there (`ScheduleRequest.pinned`), and the re-plan moves the rest.
        choice = next((c for c in target.times if c.start == start), None)
        if choice is None:
            raise ValueError(f"{format_clock(start)} isn't a time in the {target.window} window")
        if not choice.ok:
            raise ValueError(f"not at {format_clock(start)}: {choice.reason}")
        slot = Slot(-1, start, choice.end, "", "")
    elif slot is None:
        # A place before something that has started since the page was drawn is refused, not silently swapped.
        if opens:
            _, before_now = target_list(store, week, today, key, now=now)
            was = next(t for t in before_now if t.day == day and t.window.name == window)
            if any(s.position == position for s in was.slots):
                raise ValueError("that time is already over")
        slot = target.slots[0]
    row = store.draft(week.start)
    draft = row[0] if row else Draft()
    active, _ = movable_now(store, week, today, now)
    if _where_it_is(active, thing, target, slot) or (start is not None and (thing.day, thing.start) == (day, start)):
        return active  # dropped where it already is: nothing changes, and no draft opens for it
    week_schedule = store.schedule(week.start)
    was = {p.session.id: p for p in week_schedule.placements} if week_schedule else {}

    def session_move(
        p: Placement, to_day: int, to_window: str, start: time, swap: str | None = None, at_time: bool = False
    ) -> DraftMove:
        origin = was.get(p.session.id, p)
        earlier = draft.move(session_key(p))
        from_day, from_start = (earlier.from_weekday, earlier.from_start) if earlier else (origin.day, origin.start)
        return DraftMove(
            session=p.session.id,
            weekday=to_day,
            window=to_window,
            start=start,
            from_weekday=from_day,
            from_start=from_start,
            swap=swap,
            at_time=at_time,
        )

    def unlink(moves: list[DraftMove], sid: str) -> list[DraftMove]:
        """A swap partner moved on its own again is no longer half of a swap."""
        return [m.model_copy(update={"swap": None}) if m.swap == sid else m for m in moves]

    def back_home(m: DraftMove) -> bool:
        """A session back where it was in the week (its day and window, in the same order there) is no move."""
        if m.session is None:
            return (m.weekday, m.start) == (m.from_weekday, m.from_start)
        w = was.get(m.session)
        if w is None:
            return False
        if thing.placement is not None and m.session == thing.placement.session.id and week_schedule is not None:
            home = Movable(key, w.session.name, w.day, w.start, w.minutes, placement=w)
            if start is not None:
                return (w.day, w.window, w.start) == (day, window, start)
            return _where_it_is(week_schedule, home, target, slot)
        return (w.day, w.window, w.start) == (m.weekday, m.window, m.start)

    if thing.placement is not None:
        swap = target.swap
        p = thing.placement
        sid = p.session.id
        moves = unlink([m for m in draft.moves if m.key != key], sid)
        new = [session_move(p, day, window, slot.start, swap.placement.session.id if swap else None, start is not None)]
        if swap is not None:
            o = swap.placement
            moves = unlink([m for m in moves if m.session != o.session.id], o.session.id)
            new.append(session_move(o, swap.day, swap.window, swap.start, sid))
    else:
        earlier = draft.move(key)
        occurrence = earlier.activity if earlier else thing.occurrence
        assert occurrence is not None
        moves = [m for m in draft.moves if m.key != key]
        new = [
            DraftMove(
                activity=occurrence,
                weekday=day,
                window=window,
                start=slot.start,
                from_weekday=earlier.from_weekday if earlier else occurrence.weekday,
                from_start=earlier.from_start if earlier else occurrence.start,
            )
        ]
    draft.moves = moves + [m for m in new if not back_home(m)]
    if row is None and not draft.moves:
        return week_schedule
    return _save(store, week, draft, today, now)


def _where_it_is(schedule: Schedule, thing: Movable, target: Target, slot: Slot) -> bool:
    """Whether ``slot`` is the place the thing already has: its day and window, with as many of the window's other
    items before it as now (the start a drop shows can differ by a few minutes: the re-plan's preferred one)."""
    item = thing.placement or thing.event
    if item is None or target.day != thing.day or not _in_window(item, target.window):
        return False
    before = [
        i
        for i in schedule.on(thing.day)
        if _in_window(i, target.window)
        and i is not thing.placement
        and i is not thing.event
        and minute_of(i.start) < minute_of(thing.start)
    ]
    return slot.position == len(before)


def undo_move(
    store: Store,
    week: Week,
    today: date,
    index: int,
    now: datetime | None = None,
    draft_id: str | None = None,
    key: str | None = None,
) -> None:
    """Undo one of the athlete's moves (both halves of a swap); what the app moved for it goes back with the re-plan.
    The move is the one at ``index``, or the one moving ``key`` (`DraftMove.key`) when the form says."""
    draft, _ = _shown(store, week, today, draft_id, now)
    if key:
        index = next((i for i, m in enumerate(draft.moves) if m.key == key), -1)
    if not 0 <= index < len(draft.moves):
        raise Stale("undone")
    undone = draft.moves.pop(index)
    if undone.swap is not None:  # a swap is undone as a whole
        draft.moves = [m for m in draft.moves if not (m.session == undone.swap and m.swap == undone.session)]
    _save(store, week, draft, today, now)


def reset(store: Store, week: Week, today: date, now: datetime | None = None, draft_id: str | None = None) -> None:
    """Undo every move; the draft stays open."""
    draft, _ = _shown(store, week, today, draft_id, now)
    _save(store, week, Draft(id=draft.id), today, now)


def discard(store: Store, week: Week, draft_id: str | None = None) -> None:
    """Throw the draft away. A form for a draft that is gone (`Stale`) leaves a newer one alone."""
    row = store.draft(week.start)
    if row is None or (draft_id is not None and row[0].id != draft_id):
        applied = draft_id is not None and any(a.draft == draft_id for a in store.edits(week.start).applied)
        raise Stale("applied" if applied else "discarded")
    store.delete_draft(week.start)


def apply(store: Store, week: Week, today: date, now: datetime | None = None, draft_id: str | None = None) -> Schedule:
    """Replace the rest of the week with the draft. Past days and done sessions are as they were (the draft never
    moves them). The athlete's placements become week edits (`Keep`), so later re-solves respect them; the week
    keeps what Undo needs. ``draft_id`` is the draft the confirmation showed (`Stale` if it is gone)."""
    draft, schedule = _shown(store, week, today, draft_id, now)
    settings = store.settings()
    edits = store.edits(week.start)
    before = store.schedule(week.start)
    was = {p.session.id: p for p in before.placements} if before else {}
    placed = {p.session.id: p for p in schedule.placements}
    moves = []
    for m in draft.moves:
        if m.session is None:
            moves.append(m)
            continue
        # Only what the draft really changed: a move it couldn't keep, or one that left the session where it was in
        # the week, isn't listed. Each at the time the re-plan placed it (an outdoor run after sunrise, not the pin).
        p, w = placed.get(m.session), was.get(m.session)
        if p is None or m.session in schedule.not_kept:
            continue
        if w is not None and (w.day, w.window, w.start) == (p.day, p.window, p.start):
            continue
        moves.append(m.model_copy(update={"weekday": p.day, "window": p.window, "start": p.start}))
    record = AppliedDraft(
        moves=moves,
        keep_before=list(edits.keep),
        activities_before=edits.activities,
        draft=draft.id,
    )
    first_open = first_open_day(week, today)
    for m in draft.moves:
        if m.session is None or m.session in schedule.not_kept:
            continue
        p = next((p for p in schedule.placements if p.session.id == m.session), None)
        if p is not None:
            edits.keep_session(Keep.of(p))
            record.kept.append(Keep.of(p))
    if any(m.activity is not None for m in draft.moves):
        edits.activities = draft_edits(settings, edits, draft).activities
    moved_by_you = {m.session for m in draft.moves if m.session}
    stays = moved_by_you | done_sessions(store, schedule, today) | {k.session for k in edits.keep}
    for p in schedule.placements:
        w = was.get(p.session.id)
        if w is None or w.day < first_open or (w.day, w.window, w.start, w.legs) == (p.day, p.window, p.start, p.legs):
            continue
        record.back.append(Keep.of(w))
        if p.session.id not in moved_by_you:
            name = lower_first(p.session.name)
            record.made_room.append(name)
            if w.day != p.day and (why := why_not_on(settings, schedule, p, w.day, stays, first_open)):
                record.why[name] = f"off {DAY_FULL[w.day]}: {why}"
    # Sessions the re-plan dropped, each with the rule that kept it off its day where one says.
    placed_before = {s.id for s in before.dropped} if before else set()
    for sid, w in was.items():
        if sid in placed or sid in placed_before or w.day < first_open:
            continue
        name = lower_first(w.session.name)
        record.dropped.append(name)
        record.back.append(Keep.of(w))
        if why := why_not_on(settings, schedule, w, w.day, stays, first_open):
            record.why[name] = f"on {DAY_FULL[w.day]}, {why}"
    now_open = open_from(settings, week, edits, today, now)
    record.over = {
        k.session: placement_to_dict(w)
        for k in record.back
        if ((w := was[k.session]).day, first_minute(w)) < now_open and w.day == first_open
    }
    edits.applied.append(record)
    store.save_edits(week.start, edits)
    store.save_schedule(schedule)
    following = week_at(store, week.start + timedelta(days=7))
    if following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today, now=now)
    store.delete_draft(week.start)
    return schedule


def undo_apply(
    store: Store, week: Week, today: date, index: int, now: datetime | None = None, draft_id: str | None = None
) -> Schedule:
    """Undo an applied draft: only its own moves come off. The sessions it placed lose its keeps (back to the keep
    they had before it, if any). The sessions it changed go back to the day and time they had when that is still free
    and allowed, and the rest of the week stays where it is: held for this solve only, never as keeps (after it, only
    what the athlete moved is held). The other activities it moved go back. What a draft applied after it placed or
    moved stays, and its row stays true: if that can't hold without this draft (the later one moved something into
    the room this one made), Undo is refused with the reason, naming the later draft by its moves. Undo never drops a
    session either (`_dropped_by`): when the re-plan would, it is refused the same way. Nothing goes back onto a day,
    or a part of today, that is over, with one exception: a session whose time today was already over when the draft
    was applied (`AppliedDraft.over`) goes back there the same day, exactly as it stood, so a drag undone a moment
    later changes nothing. Not when something else has that time now, nor when it was done today where the draft put
    it: it stays there. The draft is the one at ``index``, or the one applied from ``draft_id`` when the
    form says (`Stale` when it was already undone)."""
    settings = store.settings()
    edits = store.edits(week.start)
    if draft_id:
        index = next((i for i, a in enumerate(edits.applied) if a.draft == draft_id), -1)
    if not 0 <= index < len(edits.applied):
        raise Stale("undone")
    record = edits.applied.pop(index)
    later = edits.applied[index:]
    later_sessions = {k.session for a in later for k in a.own_keeps()}
    later_activities = [m for a in later for m in a.own_activities()]
    before = {k.session: k for k in record.keep_before}
    first_open = first_open_day(week, today)
    opens = opens_at(week, today, now.astimezone(settings.zone()) if now is not None and now.tzinfo else now)

    def still_open(k: Keep) -> bool:
        return k.weekday > first_open or (k.weekday == first_open and minute_of(k.start) >= opens)

    for own in record.own_keeps():
        sid = own.session
        # A later draft's Undo goes back to what this draft found, as if it had never been applied.
        for a in later:
            if any(k.session == sid and _same_place(k, own) for k in a.keep_before):
                a.keep_before = _replace_keep(a.keep_before, sid, before.get(sid))
            was = next((k for k in record.back if k.session == sid), None)
            if was is not None and any(_same_place(k, own) for k in a.back):
                a.back = _replace_keep(a.back, sid, was)
                a.over.pop(sid, None)
                if sid in record.over:
                    a.over[sid] = record.over[sid]
        if sid in later_sessions:
            continue  # a later draft placed it again: its keep stays
        edits.keep = [k for k in edits.keep if k.session != sid]
        if (earlier := before.get(sid)) is not None and still_open(earlier):
            edits.keep_session(earlier)
    shown = store.schedule(week.start)
    now_at = {p.session.id: p for p in shown.placements} if shown else {}
    taken = [now_at[sid] for sid in later_sessions if sid in now_at]

    def free(k: Keep) -> bool:
        """Whether the place it had is still free of what later drafts placed."""
        p = now_at.get(k.session)
        span = (minute_of(k.start), minute_of(k.start) + (p.minutes if p else 0))
        return not any(
            t.day == k.weekday and span[0] < minute_of(t.start) + t.minutes and minute_of(t.start) < span[1]
            for t in taken
        )

    own = {k.session for k in record.own_keeps()}
    released: set[str] = set()  # sessions the draft moved to make room, free again: back where they were would drop
    had = {k.session: k for k in edits.keep}  # their keeps before going back (an earlier draft's), if any
    # The sessions the draft moved to make room go back where they were, as the place the re-plan keeps the week
    # stable around, not as keeps: only what the athlete moved is held in place (a keep would freeze it for the week).
    back = {
        k.session: k.pin
        for k in record.back
        if k.session not in later_sessions and still_open(k) and free(k) and edits.kept(k.session) is None
    }
    if record.own_activities():
        edits.activities = _activities_back(settings, edits, record, later_activities)
    names = {p.session.id: p.session.name for p in shown.placements} if shown else {}
    # First with every session held where it was, or where it is now when the draft didn't move it; then, if that
    # doesn't work out, with no more than a preference for those places.
    changed = {k.session for k in [*record.back, *record.own_keeps()]}
    hold = {sid: p.pin for sid, p in now_at.items() if sid not in changed} | back
    done = done_sessions(store, shown, today) if shown else set()
    over = {
        sid: p
        for sid, d in record.over.items()
        if (p := placement_from_dict(d)).day == first_open
        and sid in now_at
        and sid not in later_sessions
        and not (sid in done and now_at[sid].day == first_open)
    }
    # The solve leaves a session that has started where the last one had it. One the draft put at a time today that has
    # passed since, and that wasn't done there, isn't held to that when it goes back: it starts from where it was.
    from_old = {
        k.session: replace(
            now_at[k.session], day=k.weekday, window=k.window, start=k.start, indoor=k.indoor, legs=tuple(k.legs)
        )
        for k in record.back
        if k.session in back and k.session in now_at and k.session not in done
    }

    def starting(places: dict[str, Placement]) -> Schedule | None:
        return replace(shown, placements=[places.get(p.session.id, p) for p in shown.placements]) if shown else None

    works = False
    while not works:
        # Back where they stood at a time today already over, as sessions that started and weren't moved: the solve
        # leaves those where the last one had them. Without them once something else has their time.
        stood = edits.model_copy(deep=True)
        for sid, p in over.items():
            if (earlier := before.get(sid)) is not None and _same_place(earlier, Keep.of(p)):
                stood.keep_session(earlier)
        try:
            trial = plan(
                store,
                week,
                today,
                edits=stood,
                now=now,
                last_solve=starting(from_old | over),
                previous=places_of(back),
                hold=hold,
            )
            works = not _later_moves_broken(later, shown, trial) and _dropped_by(shown, trial) is None
            taken_now = {sid for sid, p in over.items() if _time_taken(trial, p)}
        except RuntimeError:
            works, taken_now = False, set()
        if works and not taken_now:
            edits = stood
            break
        works = False
        if not over:
            break
        over = {sid: p for sid, p in over.items() if taken_now and sid not in taken_now}
    while not works:
        try:
            last = starting(from_old)
            trial = plan(store, week, today, edits=edits, now=now, last_solve=last, previous=places_of(back))
        except RuntimeError as e:
            raise ValueError("The week can't be planned without this draft and with the ones applied after it.") from e
        if broken := _later_moves_broken(later, shown, trial):
            draft, name = broken
            raise ValueError(
                f"The draft you applied after this one ({_moves_text(settings, draft, names)}) put {name} where it "
                "is now, and that needs this one's moves. Undo the later draft first."
            )
        lost = _dropped_by(shown, trial)
        if lost is None:
            break
        sid = lost.session.id
        if sid not in own and sid not in released and edits.kept(sid) is not None:
            # A session the draft moved to make room: where it was before (when the draft was applied) may not fit
            # any more, after other Undos. It goes wherever it fits instead of being dropped.
            edits.keep = [k for k in edits.keep if k.session != sid]
            if (earlier := had.get(sid)) is not None:
                edits.keep_session(earlier)
            released.add(sid)
            continue
        name = lower_first(lost.session.name)
        if not later:
            raise ValueError(f"Undo would drop {name}: it can't go back where it was this week.")
        draft = _later_on(later, sid, edits)
        raise ValueError(
            f"Undo would drop {name}: the draft you applied after this one ({_moves_text(settings, draft, names)}) "
            "uses the room it needs. Undo the later draft first."
        )
    store.save_edits(week.start, edits)
    store.save_schedule(trial)
    following = week_at(store, week.start + timedelta(days=7))
    if following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today, now=now)
    return trial


def _time_taken(schedule: Schedule, p: Placement) -> bool:
    """Whether anything else in the week is on at the time of ``p``."""

    def spans(day: int, parts) -> list[tuple[int, int]]:
        return [(minute_of(x.start), minute_of(x.start) + x.minutes) for x in parts] if day == p.day else []

    mine = spans(p.day, p.parts)
    others = [s for q in schedule.placements if q.session.id != p.session.id for s in spans(q.day, q.parts)]
    others += [s for f in schedule.fixed for s in spans(f.day, [f])]
    return any(a < d and c < b for a, b in mine for c, d in others)


def _same_place(a: Keep, b: Keep) -> bool:
    return (a.session, a.weekday, a.window, a.start) == (b.session, b.weekday, b.window, b.start)


def _replace_keep(keeps: list[Keep], session: str, keep: Keep | None) -> list[Keep]:
    out = [k for k in keeps if k.session != session]
    return out + [keep] if keep is not None else out


def _activities_back(settings: Settings, edits: WeekEdits, record: AppliedDraft, later: list[DraftMove]) -> list:
    """The week's other activities with the draft's moves taken back, except where a later draft moved the same
    one again (from where this draft put it). None when that leaves the usual week."""
    current = occurrences_for(settings, edits)
    for m in record.own_activities():
        assert m.activity is not None
        moved = m.activity.model_copy(update={"weekday": m.weekday, "start": m.start})
        if any(n.activity is not None and n.activity.same_time(moved) for n in later):
            continue
        current = [o for o in current if not o.same_time(moved)] + [m.activity]
    current = sorted(current, key=lambda o: (o.weekday, o.start))
    usual = occurrences_for(settings, None)
    same = sorted(o.model_dump_json() for o in current) == sorted(o.model_dump_json() for o in usual)
    return None if same and record.activities_before is None else current


def _dropped_by(shown: Schedule | None, schedule: Schedule) -> Placement | None:
    """The first session placed in ``shown`` that ``schedule`` drops, unless ``schedule`` places a session of the same
    sport that ``shown`` dropped instead (the same training, one session for another): Undo never loses a session
    silently."""
    if shown is None:
        return None
    placed = {p.session.id for p in schedule.placements}
    was = {p.session.id for p in shown.placements}
    back = [p.session.sport for p in schedule.placements if p.session.id not in was]
    for p in shown.placements:
        if p.session.id in placed:
            continue
        if p.session.sport in back:
            back.remove(p.session.sport)
            continue
        return p
    return None


def _later_on(later: list[AppliedDraft], session: str, edits: WeekEdits) -> AppliedDraft:
    """The later draft that took the room ``session`` needs: the last one to place a session on the day Undo puts it
    back on, else the last one applied."""
    keep = edits.kept(session)
    on_day = [a for a in later if keep is not None and any(k.weekday == keep.weekday for k in a.own_keeps())]
    return (on_day or later)[-1]


def _later_moves_broken(
    later: list[AppliedDraft], shown: Schedule | None, schedule: Schedule
) -> tuple[AppliedDraft, str] | None:
    """The first session a later draft placed that is where that draft put it now (``shown``) but wouldn't be in
    ``schedule``: that draft and the session's name. None when every one holds."""
    if shown is None:
        return None
    was = {p.session.id: p for p in shown.placements}
    placed = {p.session.id: p for p in schedule.placements}

    def at(p: Placement | None, k: Keep) -> bool:
        return p is not None and (p.day, p.window, p.start) == (k.weekday, k.window, k.start)

    for a in later:
        for k in a.own_keeps():
            if at(was.get(k.session), k) and not at(placed.get(k.session), k):
                return a, lower_first(was[k.session].session.name)
    return None


def move_name(settings: Settings, m: DraftMove, names: dict[str, str]) -> str:
    if m.activity is not None:
        a = settings.activity(m.activity.activity)
        return a.name if a else m.activity.activity
    return names.get(m.session or "", m.session or "")


def _moves_text(settings: Settings, a: AppliedDraft, names: dict[str, str]) -> str:
    """An applied draft's moves, as its row in "Changes the app made" says them: "easy run to Wed 12:00"."""
    return ", ".join(f"{lower_first(move_name(settings, m, names))} to {where(m.weekday, m.start)}" for m in a.moves)


def applied_rows(settings: Settings, edits: WeekEdits, schedule: Schedule) -> list[dict]:
    """Changes the app made: one row per applied draft, with Undo."""
    names = {p.session.id: p.session.name for p in schedule.placements}
    rows = []
    for i, a in enumerate(edits.applied):
        moves = _moves_text(settings, a, names)
        what = f"You applied a draft: {moves}" if moves else "You applied a draft"
        plain = [n for n in a.made_room if n not in a.why]
        whys = [f"The app moved {n} {a.why[n]}." for n in a.made_room if n in a.why]
        if plain:
            whys.append(f"The app moved {_join(plain)} to make room.")
        whys += [f"The app dropped {n}" + (f": {a.why[n]}." if n in a.why else ".") for n in a.dropped]
        why = " ".join(whys) if whys else "Nothing else moved."
        rows.append({"icon": "move", "what": what, "why": why, "index": i, "draft": a.draft})
    return rows


# What the page shows


def hours(minutes: int) -> str:
    return f"{minutes / 60:.1f} h"


SPORT_LABELS = [("swim", "Swim"), ("bike", "Bike"), ("run", "Run"), ("strength", "Strength")]


def sport_totals(schedule: Schedule) -> dict[str, int]:
    out = {k: 0 for k, _ in SPORT_LABELS}
    for p in schedule.placements:
        if p.session.sport is Sport.BRICK:
            out["bike"] += p.minutes // 2
            out["run"] += p.minutes - p.minutes // 2
        else:
            out[p.session.sport.value] += p.total_minutes
    return out


def hard_days(schedule: Schedule) -> list[int]:
    days = {p.day for p in schedule.placements if hard_effort(p.session)}
    days |= {f.day for f in schedule.fixed if f.hard}
    return sorted(days)


def _join(words: list[str]) -> str:
    if len(words) < 2:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def view(
    settings: Settings,
    week: Week,
    schedule: Schedule,
    draft: Draft,
    draft_schedule: Schedule,
    stays: frozenset[str] | set[str] = frozenset(),
    first_open: int = 0,
) -> dict:
    """Everything the draft section of the Week page shows. ``stays`` are the sessions the re-plan doesn't move
    (done, kept by a week edit) besides the athlete's moves, for why the app moved or dropped the others
    (`why_not_on`)."""
    was = {p.session.id: p for p in schedule.placements}
    now = {p.session.id: p for p in draft_schedule.placements}
    yours = {m.session: m for m in draft.moves if m.session}
    marks: dict[str, dict] = {}
    rows: list[dict] = []
    for i, m in enumerate(draft.moves):
        route = f"{where(m.from_weekday, m.from_start)} → {where(m.weekday, m.start)}"
        if m.activity is not None:
            a = settings.activity(m.activity.activity)
            name = a.name if a else m.activity.activity
            rows.append(
                {
                    "kind": "by-you",
                    "name": name,
                    "route": route,
                    "note": "You moved it, for this week only.",
                    "undo": i,
                    "key": m.key,
                }
            )
            continue
        p = now.get(m.session or "")
        name = p.session.name if p else (was[m.session].session.name if m.session in was else m.session)
        reason = draft_schedule.not_kept.get(m.session or "")
        if reason is not None:
            if p is None:
                outcome = "it is dropped"
            elif (p.day, p.start) == (m.from_weekday, m.from_start):
                outcome = f"it stays on {DAY_FULL[p.day]} at {format_clock(p.start)}"
            else:  # the re-plan put it somewhere new: say where it was too
                outcome = (
                    f"it goes to {DAY_FULL[p.day]} at {format_clock(p.start)} "
                    f"(it was on {DAY_FULL[m.from_weekday]} at {format_clock(m.from_start)})"
                )
            stays_there = p is None or (p.day, p.start) == (m.from_weekday, m.from_start)
            before = format_clock(m.from_start) if stays_there or p.day == m.from_weekday else None
            marks[m.session] = {
                "kind": "not-kept",
                "label": "Not kept",
                "from": "stays here" if stays_there else f"was {before or where(m.from_weekday, m.from_start)}",
            }
            rows.append(
                {
                    "kind": "not-kept",
                    "name": name,
                    "route": route,
                    "note": f"Not kept: {outcome}. {reason[:1].upper() + reason[1:]}.",
                    "undo": i,
                    "key": m.key,
                    "reason": reason,
                    "outcome": outcome,
                    "move": m,
                    "at": p,
                }
            )
        else:
            marks[m.session] = {
                "kind": "placed",
                "label": "You placed",
                "from": f"was {where(m.from_weekday, m.from_start)}",
            }
            if p is not None:  # where the re-plan placed it: an outdoor run after sunrise, not at the pin
                route = f"{where(m.from_weekday, m.from_start)} → {where(p.day, p.start)}"
            note = "You moved it."
            partner = now.get(m.swap or "") or was.get(m.swap or "")
            if partner is not None:
                note = f"You swapped it with {named(partner.session)}."
                marks[m.session]["label"] = "Swapped"
            rows.append({"kind": "by-you", "name": name, "route": route, "note": note, "undo": i, "key": m.key})
    for sid, p in now.items():
        w = was.get(sid)
        if sid in yours or w is None:
            continue
        if (w.day, w.window, w.start, w.minutes) == (p.day, p.window, p.start, p.minutes):
            continue
        if p.minutes < w.minutes:
            marks[sid] = {"kind": "moved", "label": "Shorter", "from": f"was {w.minutes} min"}
            note = f"Shortened to {p.minutes} min to make room."
        else:
            marks[sid] = {
                "kind": "moved",
                "label": "Moved",
                "from": f"was {where(w.day, w.start) if w.day != p.day else format_clock(w.start)}",
            }
            note = "Moved to make room."
        why = None
        if w.day != p.day and (why := why_not_on(settings, draft_schedule, p, w.day, set(yours) | stays, first_open)):
            why = f"off {DAY_FULL[w.day]}: {why}"
            note = f"Moved {why}." + (f" Shortened to {p.minutes} min." if p.minutes < w.minutes else "")
        rows.append(
            {
                "kind": "by-app",
                "name": p.session.name,
                "route": f"{where(w.day, w.start)} → {where(p.day, p.start)}",
                "note": note,
                "why": why,
            }
        )
    # Sessions the re-plan dropped, with the rule that kept each off its day where one says.
    gone_before = {s.id for s in schedule.dropped}
    for sid, w in was.items():
        if sid in now or sid in yours or sid in gone_before or w.day < first_open:
            continue
        why = why_not_on(settings, draft_schedule, w, w.day, set(yours) | stays, first_open)
        rows.append(
            {
                "kind": "by-app",
                "name": w.session.name,
                "route": f"{where(w.day, w.start)} → dropped",
                "note": f"Dropped: on {DAY_FULL[w.day]}, {why}." if why else "Dropped: no window fit it.",
                "why": f"dropped: on {DAY_FULL[w.day]}, {why}" if why else "dropped",
                "dropped": True,
            }
        )
    # Where a move that wasn't kept was put: a struck-through placeholder there.
    ghosts = []
    for r in rows:
        if r["kind"] == "not-kept":
            m, p = r["move"], r["at"]
            w = was.get(m.session)
            ghosts.append(
                {
                    "day": m.weekday,
                    "window": m.window,
                    "start": m.start,
                    "minutes": p.minutes if p is not None else w.minutes if w is not None else 30,
                    "went": f"It went to {where(p.day, p.start)}" if p is not None else "It has no place in the draft",
                    "name": r["name"],
                    "text": f"You dropped it here at {format_clock(m.start)}: {r['reason']}",
                }
            )
    dropped_now = {s.id for s in draft_schedule.dropped}
    dropped_was = {s.id for s in schedule.dropped}
    newly_dropped = [s.name for s in draft_schedule.dropped if s.id not in dropped_was]
    shortened = [
        p.session.name
        for p in draft_schedule.placements
        if p.session.id in was and p.minutes < was[p.session.id].minutes
    ]
    lost = newly_dropped + shortened
    planned, before = draft_schedule.planned_minutes, schedule.planned_minutes
    diff = planned - before
    if abs(diff) < 3:
        vs = "the same as this week"
    else:
        vs = f"{hours(abs(diff))} {'more' if diff > 0 else 'less'} than this week"
    by_you = sum(1 for r in rows if r["kind"] != "by-app")
    by_app = sum(1 for r in rows if r["kind"] == "by-app" and not r.get("dropped"))
    changed = len({sid for sid in marks})
    change_line = (
        f"{changed} session{'s' if changed != 1 else ''} change: "
        f"{by_you} you moved, {by_app} the app moved to make room"
        if changed
        else "No session changes yet"
    )
    before_totals, after_totals = sport_totals(schedule), sport_totals(draft_schedule)
    compare = [
        {"sport": k, "label": label, "week": before_totals[k], "draft": after_totals[k]} for k, label in SPORT_LABELS
    ]
    hd = hard_days(draft_schedule)
    stay = "stay" if hd == hard_days(schedule) else "are"
    hard_line = f"Hard days {stay} at {len(hd)}: {_join([DAY_FULL[d] for d in hd])}." if hd else "No hard days."
    old_t, new_t = set(schedule.tradeoffs), set(draft_schedule.tradeoffs)
    tradeoffs = (
        [("New", t) for t in draft_schedule.tradeoffs if t not in old_t]
        + [("Gone", t) for t in schedule.tradeoffs if t not in new_t]
        + [("Same", t) for t in draft_schedule.tradeoffs if t in old_t]
    )
    banners = []
    for r in rows:
        if r["kind"] != "not-kept":
            continue
        m = r["move"]
        other = next(
            (
                i
                for i, mm in enumerate(draft.moves)
                if mm.session and mm is not m and mm.session in now and now[mm.session].session.name in r["reason"]
            ),
            None,
        )
        banners.append(
            {
                "title": f"{r['name']} couldn't stay on {DAY_FULL[m.weekday]}",
                "text": f"{r['reason'][:1].upper() + r['reason'][1:]}, so {r['outcome']}.",
                "day": m.weekday,
                "went_day": r["at"].day if r["at"] is not None else None,
                "undo": r["undo"],
                "key": r["key"],
                "other": other,
                "other_key": draft.moves[other].key if other is not None else None,
                "other_name": lower_first(now[draft.moves[other].session].session.name) if other is not None else None,
            }
        )
    return {
        "draft": draft,
        "schedule": draft_schedule,
        "marks": marks,
        "rows": rows,
        "ghosts": ghosts,
        "banners": banners,
        "moves": len(draft.moves),
        "planned": planned,
        "vs": vs,
        "lost": "Nothing dropped or shortened" if not lost else f"Dropped or shortened: {_join(lost)}",
        "lost_short": "nothing" if not lost else _join(lost),
        "change_line": change_line,
        "compare": compare,
        "compare_planned": (before, planned),
        "hard_days": hard_line,
        "tradeoffs": tradeoffs,
        "dropped_ids": dropped_now,
        "confirm_rows": rows,
    }


def skip_session(store: Store, week: Week, session: str, today: date, now: datetime | None = None) -> Schedule:
    """Skip a session this week: the athlete takes it out of the week, whatever the planner thought of its place
    (Week, its "…" → Skip this week). The same answer as Your call's skip (`Choice` skip): its row under "Changes the
    app made" has Undo. Only a session that can still move (not done or under way, on a day not over, no draft open:
    `draft.movables`)."""
    if current(store, week, today, now) is not None:
        raise ValueError("Apply or discard the draft first.")
    schedule, things = movable_now(store, week, today, now)
    thing = things.get(f"s:{session}")
    if thing is None or thing.placement is None:
        raise ValueError("That session can't be skipped: it's done, under way or over.")
    edits = store.edits(week.start)
    before = edits.kept(session)
    edits.keep = [k for k in edits.keep if k.session != session]
    p = thing.placement
    edits.choices.append(
        Choice(session=session, action="skip", name=p.session.name, keep_before=before, cost=skip_words(p.session))
    )
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)
