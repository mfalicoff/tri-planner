"""Draft weeks: rearranging a week without changing it.

The athlete drags a session (or an other activity) into a window on the Week page, or picks a day and a time with
Move…. Each move goes into one draft per week, stored with the week solved around every move so far. A session the
athlete put somewhere is a strong soft pin (`ScheduleRequest.pinned`): only a hard rule keeps it from there, and the
draft then says which. The week itself changes only on Apply, which keeps the athlete's placements as week edits
(`Keep`, the same edit Undo of the app's changes uses), so later re-solves respect them; Discard deletes the draft.

While dragging, each window says straight away whether the session can go there, from that day and window alone
(`targets`): past days and the part of today that is over (`opens_at`), race day, facility hours, room in the window,
and the rules within a day. Rules across days
are found by the re-plan, so a move can be accepted and then not kept.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .plan import Sport, Week, week_for
from .planner import (
    AppliedDraft,
    Draft,
    DraftMove,
    Keep,
    Occurrence,
    WeekEdits,
    activity_key,
    occurrences_for,
    week_windows,
)
from .planner import (
    opens_at as opens_at,  # the draft targets and the solve share it
)
from .scheduler import (
    GRID,
    FixedEvent,
    FixedKind,
    Placement,
    Schedule,
    closed,
    day_conflict,
    minute_of,
    session_ranges,
    the,
)
from .service import actuals_for, after_week_edit, plan, solve_week
from .settings import DAY_FULL, DAY_NAMES, Settings, Window, format_clock
from .store import Store, _schedule_to_json

Item = Placement | FixedEvent


def _clock(minutes: int) -> time:
    return time(minutes // 60, minutes % 60)


def where(day: int, start: time) -> str:
    """ "Wed 6:00"."""
    return f"{DAY_NAMES[day]} {format_clock(start)}"


def lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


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
    """The week's other activity a fixed event comes from (None for blocked time and the race)."""
    if event.kind is not FixedKind.ACTIVITY:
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

    @property
    def times(self) -> str:
        return f"{format_clock(self.start)}–{format_clock(self.end)}"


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


def _in_window(item: Item, w: Window) -> bool:
    if isinstance(item, Placement):
        return item.window == w.name
    return item.start < w.end and item.end > w.start


def _fits(
    settings: Settings, thing: Movable, day: int, w: Window, earliest: int, away: dict | None = None
) -> int | None:
    """The earliest start from ``earliest`` where the thing fits the window (and a pool, gym or track's hours, or
    what there is on a day ``away``)."""
    minutes = thing.minutes
    if thing.placement is not None:
        s = thing.placement.session
        ranges = [r for indoor in (True, False) for r in session_ranges(settings, away, s, day, w.span, indoor)]
    else:
        ranges = [w.span]
    best = None
    for r in ranges:
        lo = max(earliest, minute_of(r.start))
        lo = -(-lo // GRID) * GRID
        if lo + minutes <= minute_of(r.end) and (best is None or lo < best):
            best = lo
    return best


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
    for k in range(len(items) + 1):
        cur = minute_of(w.start)
        new_start: int | None = None
        shifted: list[str] = []
        ok = True
        for j, item in enumerate([*items[:k], None, *items[k:]]):
            if item is None:
                new_start = _fits(settings, thing, day, w, max(cur, earliest), away)
                if new_start is None:
                    ok = False
                    break
                cur = new_start + thing.minutes + gap
            elif j > k and minute_of(item.start) < earliest:
                ok = False  # it has already started: nothing goes before it now
                break
            elif isinstance(item, FixedEvent):
                if cur > minute_of(item.start) and j > k:
                    ok = False
                    break
                cur = max(cur, minute_of(item.start) + item.minutes + gap)
            else:
                st = max(cur, minute_of(item.start)) if j > k else minute_of(item.start)
                if st + item.minutes > minute_of(w.end):
                    ok = False
                    break
                if st != minute_of(item.start):
                    shifted.append(f"{noun(item)} moves to {format_clock(_clock(st))}")
                cur = max(cur, st + item.minutes + gap)
        if not ok or new_start is None or new_start in seen:
            continue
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
        out.append(Slot(k, _clock(new_start), _clock(new_start + thing.minutes), label, shifts))
    return out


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


def targets(
    settings: Settings,
    schedule: Schedule,
    windows: list[list[Window]],
    thing: Movable,
    first_open: int,
    gap: int,
    opens: int = 0,
    away: dict | None = None,
) -> list[Target]:
    """Every window of the week as a drop target for ``thing``. On the first open day (today, in the week under
    way) nothing starts before minute ``opens`` (`opens_at`): a window over by then is "Already over"."""
    out: list[Target] = []
    race_days = {f.day for f in schedule.fixed if f.kind is FixedKind.RACE}
    for day in range(7):
        others = [
            p
            for p in schedule.placements
            if p.day == day and not (thing.placement and p.session.id == thing.placement.session.id)
        ]
        fixed = [f for f in schedule.fixed if f.day == day and f is not thing.event]
        conflict = None
        if thing.placement is not None:
            conflict = day_conflict(settings, thing.placement.session, day, others, fixed, long=False)
        for w in windows[day]:
            if day < first_open:
                out.append(Target(day, w, False, "Past", f"{DAY_FULL[day]} has passed"))
                continue
            earliest = opens if day == first_open else 0
            if minute_of(w.end) <= earliest:
                out.append(Target(day, w, False, ALREADY_OVER, lower_first(ALREADY_OVER)))
                continue
            if day in race_days:
                out.append(Target(day, w, False, "Race day", f"{DAY_FULL[day]} is race day"))
                continue
            if conflict:
                out.append(Target(day, w, False, conflict[:1].upper() + conflict[1:], conflict))
                continue
            shut = closed(settings, thing.placement.session, day, w, away) if thing.placement is not None else None
            if shut:
                out.append(Target(day, w, False, shut[:1].upper() + shut[1:], shut))
                continue
            found = slots(settings, schedule, thing, day, w, gap, earliest, away)
            if not found and earliest and slots(settings, schedule, thing, day, w, gap, away=away):
                long = f"too late: the {w} window ends at {format_clock(w.end)}"
                out.append(Target(day, w, False, f"Too late for {thing.minutes} min", long))
                continue
            if not found:
                busy = _occupied(schedule, thing, day, w)
                long = f"no room: {busy}" if busy else f"the {w} window has no room for {thing.minutes} minutes"
                out.append(Target(day, w, False, f"No room for {thing.minutes} min", long))
                continue
            out.append(Target(day, w, True, slots=found))
    return out


# The draft: stored, solved, moved, applied


def basis(store: Store, week: Week, today: date) -> str:
    """What a draft's solve started from: the week as stored, its edits and the day. A draft whose basis changed
    (a sync re-planned the week, a day went by) is solved again."""
    schedule = store.schedule(week.start)
    text = "|".join(
        [
            _schedule_to_json(schedule) if schedule else "",
            store.edits(week.start).model_dump_json(),
            store.settings().model_dump_json(),
            today.isoformat(),
        ]
    )
    return hashlib.sha256(text.encode()).hexdigest()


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
    """The week's draft, solved again if the week changed under it. None without a draft."""
    row = store.draft(week.start)
    if row is None:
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


def first_open_day(week: Week, today: date) -> int:
    return max(0, min(7, (today - week.start).days))


def done_sessions(store: Store, schedule: Schedule, today: date) -> set[str]:
    actuals = actuals_for(store, schedule, today)
    return {p.session.id for p in schedule.placements if actuals.session(p).done}


def movable_now(
    store: Store, week: Week, today: date, now: datetime | None = None
) -> tuple[Schedule, dict[str, Movable]]:
    """The schedule moves start from (the draft's, or the week's) and what can be moved in it."""
    settings = store.settings()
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
    settings = store.settings()
    schedule, things = movable_now(store, week, today, now)
    thing = things.get(key)
    if thing is None:
        raise ValueError("that can't be moved")
    edits = store.edits(week.start)
    windows = week_windows(settings, edits)
    first_open = first_open_day(week, today)
    found = targets(
        settings, schedule, windows, thing, first_open, settings.changeover_minutes, opens, edits.away_map()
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
) -> Schedule:
    """Put a session or an other activity in a window of the draft, before or after what is there, and re-plan the
    draft around it. Opens the draft on the first move. Nothing goes in the part of today that is over (``opens``,
    from `opens_at`; ``now`` keeps the re-plan out of it too)."""
    thing, found = target_list(store, week, today, key, opens, now)
    target = next((t for t in found if t.day == day and t.window.name == window), None)
    if target is None or not target.ok:
        raise ValueError(target.long_reason if target else "no such window")
    slot = next((s for s in target.slots if s.position == position), None)
    if slot is None:
        # A place before something that has started since the page was drawn is refused, not silently swapped.
        if opens:
            _, before_now = target_list(store, week, today, key, now=now)
            was = next(t for t in before_now if t.day == day and t.window.name == window)
            if any(s.position == position for s in was.slots):
                raise ValueError("that time is already over")
        slot = target.slots[0]
    row = store.draft(week.start)
    draft = row[0] if row else Draft()
    earlier = draft.move(key)
    if thing.placement is not None:
        week_schedule = store.schedule(week.start)
        was = next((p for p in week_schedule.placements if p.session.id == thing.placement.session.id), None)
        origin = (was.day, was.start) if was else (thing.day, thing.start)
        new = DraftMove(
            session=thing.placement.session.id,
            weekday=day,
            window=window,
            start=slot.start,
            from_weekday=origin[0],
            from_start=origin[1],
        )
    else:
        occurrence = earlier.activity if earlier else thing.occurrence
        assert occurrence is not None
        new = DraftMove(
            activity=occurrence,
            weekday=day,
            window=window,
            start=slot.start,
            from_weekday=occurrence.weekday,
            from_start=occurrence.start,
        )
    if earlier is not None:
        new = new.model_copy(update={"from_weekday": earlier.from_weekday, "from_start": earlier.from_start})
    draft.moves = [m for m in draft.moves if m.key != key] + [new]
    if new.session is None and (new.weekday, new.start) == (new.from_weekday, new.from_start):
        draft.moves = [m for m in draft.moves if m.key != key]  # an activity back where it was is no move
    return _save(store, week, draft, today, now)


def undo_move(store: Store, week: Week, today: date, index: int, now: datetime | None = None) -> None:
    """Undo one of the athlete's moves; what the app moved for it goes back with the re-plan."""
    row = store.draft(week.start)
    if row is None or not 0 <= index < len(row[0].moves):
        raise ValueError("no such move")
    draft = row[0]
    del draft.moves[index]
    _save(store, week, draft, today, now)


def reset(store: Store, week: Week, today: date, now: datetime | None = None) -> None:
    """Undo every move; the draft stays open."""
    if store.draft(week.start) is None:
        raise ValueError("no draft")
    _save(store, week, Draft(), today, now)


def discard(store: Store, week: Week) -> None:
    store.delete_draft(week.start)


def apply(store: Store, week: Week, today: date, now: datetime | None = None) -> Schedule:
    """Replace the rest of the week with the draft. Past days and done sessions are as they were (the draft never
    moves them). The athlete's placements become week edits (`Keep`), so later re-solves respect them; the week
    keeps what Undo needs."""
    found = current(store, week, today, now)
    if found is None:
        raise ValueError("no draft")
    draft, schedule = found
    settings = store.settings()
    edits = store.edits(week.start)
    before = store.schedule(week.start)
    was = {p.session.id: p for p in before.placements} if before else {}
    record = AppliedDraft(
        moves=draft.moves,
        keep_before=list(edits.keep),
        activities_before=edits.activities,
    )
    first_open = first_open_day(week, today)
    for m in draft.moves:
        if m.session is None or m.session in schedule.not_kept:
            continue
        p = next((p for p in schedule.placements if p.session.id == m.session), None)
        if p is not None:
            edits.keep_session(Keep.of(p))
    if any(m.activity is not None for m in draft.moves):
        edits.activities = draft_edits(settings, edits, draft).activities
    moved_by_you = {m.session for m in draft.moves if m.session}
    for p in schedule.placements:
        w = was.get(p.session.id)
        if w is None or w.day < first_open or (w.day, w.window, w.start, w.legs) == (p.day, p.window, p.start, p.legs):
            continue
        record.back.append(Keep.of(w))
        if p.session.id not in moved_by_you:
            record.made_room.append(lower_first(p.session.name))
    edits.applied.append(record)
    store.save_edits(week.start, edits)
    store.save_schedule(schedule)
    following = week_for(settings, week.start + timedelta(days=7))
    if following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today, now=now)
    store.delete_draft(week.start)
    return schedule


def undo_apply(store: Store, week: Week, today: date, index: int, now: datetime | None = None) -> Schedule:
    """Undo an applied draft: the week's keeps and other activities as they were, and every session the draft
    changed back where it was."""
    edits = store.edits(week.start)
    if not 0 <= index < len(edits.applied):
        raise ValueError("no such change")
    record = edits.applied.pop(index)
    edits.keep = list(record.keep_before)
    for k in record.back:
        edits.keep_session(k)
    edits.activities = record.activities_before
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)


def move_name(settings: Settings, m: DraftMove, names: dict[str, str]) -> str:
    if m.activity is not None:
        a = settings.activity(m.activity.activity)
        return a.name if a else m.activity.activity
    return names.get(m.session or "", m.session or "")


def applied_rows(settings: Settings, edits: WeekEdits, schedule: Schedule) -> list[dict]:
    """Changes the app made: one row per applied draft, with Undo."""
    names = {p.session.id: p.session.name for p in schedule.placements}
    rows = []
    for i, a in enumerate(edits.applied):
        moves = ", ".join(
            f"{lower_first(move_name(settings, m, names))} to {where(m.weekday, m.start)}" for m in a.moves
        )
        what = f"You applied a draft: {moves}" if moves else "You applied a draft"
        why = f"The app moved {_join(a.made_room)} to make room." if a.made_room else "Nothing else moved."
        rows.append({"icon": "move", "what": what, "why": why, "index": i})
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
    days = {p.day for p in schedule.placements if p.session.endurance and p.session.hard}
    days |= {f.day for f in schedule.fixed if f.hard}
    return sorted(days)


def _join(words: list[str]) -> str:
    if len(words) < 2:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def view(settings: Settings, week: Week, schedule: Schedule, draft: Draft, draft_schedule: Schedule) -> dict:
    """Everything the draft section of the Week page shows."""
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
                {"kind": "by-you", "name": name, "route": route, "note": "You moved it, for this week only.", "undo": i}
            )
            continue
        p = now.get(m.session or "")
        name = p.session.name if p else (was[m.session].session.name if m.session in was else m.session)
        reason = draft_schedule.not_kept.get(m.session or "")
        if reason is not None:
            stays = f"it stays on {DAY_FULL[p.day]} at {format_clock(p.start)}" if p else "it is dropped"
            marks[m.session] = {"kind": "not-kept", "label": "Not kept", "from": "stays here"}
            rows.append(
                {
                    "kind": "not-kept",
                    "name": name,
                    "route": route,
                    "note": f"Not kept: {stays}. {reason[:1].upper() + reason[1:]}.",
                    "undo": i,
                    "reason": reason,
                    "stays": stays,
                    "move": m,
                }
            )
        else:
            marks[m.session] = {
                "kind": "placed",
                "label": "You placed",
                "from": f"was {where(m.from_weekday, m.from_start)}",
            }
            rows.append({"kind": "by-you", "name": name, "route": route, "note": "You moved it.", "undo": i})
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
        rows.append(
            {
                "kind": "by-app",
                "name": p.session.name,
                "route": f"{where(w.day, w.start)} → {where(p.day, p.start)}",
                "note": note,
            }
        )
    # Where a move that wasn't kept was put: a struck-through placeholder there.
    ghosts = []
    for r in rows:
        if r["kind"] == "not-kept":
            m = r["move"]
            ghosts.append(
                {
                    "day": m.weekday,
                    "window": m.window,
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
    by_app = sum(1 for r in rows if r["kind"] == "by-app")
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
                "text": f"{r['reason'][:1].upper() + r['reason'][1:]}, so {r['stays']}.",
                "undo": r["undo"],
                "other": other,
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
