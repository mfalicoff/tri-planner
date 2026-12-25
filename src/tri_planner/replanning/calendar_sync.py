"""Keeping the plan in step with the athlete's own calendars (`calendars.py`): the encrypted links, the hourly read,
hiding events, and the re-plan of only the weeks a change touches.

A week is touched when the events the plan would hold now differ from those its last solve had. One where nothing the
solver looks at changed (a new title, work outside every training window) only gets its events updated. The rest are
solved again, moving as little as possible, and say what changed under "Changes the app made". Finished days keep the
events they had (`WeekEdits.with_past`), so they never change.

A re-plan here (`replan`) holds every place harder (`service.STEADY`), and its reason is a `Note`. When a link fails,
the last events read are kept. `hide` and `show` go by the event's UID and original start, or the whole series.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

from ..core.secret_box import SecretBox, SecretError, last4
from ..core.settings import DAY_NAMES, Settings
from ..core.wording import format_clock
from ..planning import calendar_event
from ..planning.calendars import (
    MOST_CALENDARS,
    SERIES,
    CalendarSource,
    Hide,
    Item,
    Note,
    SourceStatus,
    event_key,
    moment,
    wall,
)
from ..planning.plan import is_past
from ..planning.planner import WeekEdits, day_before, fixed_events, open_from, week_settings, week_windows
from ..planning.sessions import Week
from ..planning.trade_offs import explain
from ..planning.week_types import FixedEvent, FixedKind, Placement, Schedule, minute_of
from ..sources import calendar_fetch, ics
from ..sources.calendar_fetch import CalendarError
from ..storage.jobs import Job
from ..storage.store import SavedSecret, Store
from .notices import watching
from .service import REPLAN_NOW_WEEKS, _solving, all_weeks, solve_week, week_at

log = logging.getLogger(__name__)

JOB = "calendars"
EVERY = timedelta(hours=1)
# Rows about the calendars kept in one week, the latest.
MOST_NOTES = 5
NAMED = 3

Fetch = Callable[[str], bytes]
Box = Callable[[], SecretBox | None]


def secret_name(calendar: str) -> str:
    return f"calendar:{calendar}"


def saved_link(store: Store, calendar: str) -> SavedSecret | None:
    return store.saved_secret(secret_name(calendar))


# Reading


def _span(store: Store, today: date) -> tuple[date, date]:
    """The days events are kept for: from this week to the season's end."""
    first = today - timedelta(days=today.weekday())
    weeks = all_weeks(store)
    last = weeks[-1].start + timedelta(days=6) if weeks else first
    return first, max(last, first + timedelta(days=6))


def _read(link: str, fetch: Fetch, first: date, last: date) -> ics.CalendarFile:
    data = fetch(link)
    try:
        return ics.read(data, first, last)
    except ics.CalendarFileError as e:
        raise CalendarError(str(e)) from None


def _own_feed(link: str) -> bool:
    path = calendar_fetch.target(link).path
    return path.startswith("/cal/") and path.partition("?")[0].endswith(".ics")


def add(
    store: Store,
    box: SecretBox | None,
    source: CalendarSource,
    link: str,
    today: date,
    now: datetime,
    fetch: Fetch = calendar_fetch.fetch,
) -> None:
    """Add a calendar: its link is read first, so one that doesn't work is refused with the reason. The weeks aren't
    re-planned here (`replan`)."""
    link = link.strip()
    if box is None:
        raise SecretError("The server has no secret to keep the link safe with. Set TRI_PLANNER_SECRET_KEY first.")
    if len(store.calendars()) >= MOST_CALENDARS:
        raise CalendarError(f"That's {MOST_CALENDARS} calendars, the most the app reads. Remove one first.")
    to = calendar_fetch.target(link)
    if _own_feed(link):
        raise CalendarError("That's Tri Planner's own calendar. The plan can't be planned around itself.")
    for c in store.calendars():
        if (kept := store.secret_ciphertext(secret_name(c.id))) and calendar_fetch.target(box.decrypt(kept)) == to:
            raise CalendarError(f"That calendar is already here, as {c.name}.")
    found = _read(link, fetch, *_span(store, today))
    if found.own and not found.events:
        raise CalendarError("That calendar only has Tri Planner's own training in it.")
    store.save_calendar(source)
    store.save_secret(secret_name(source.id), box.encrypt(link), last4(link), None)
    store.save_calendar_events(source.id, found.events)
    store.save_calendar_status(source.id, SourceStatus(read_at=now, own=found.own, unread=found.unread))


def remove(store: Store, calendar: str) -> None:
    """Forget a calendar: its link, its events, what was hidden of it and the rows about it."""
    store.delete_secret(secret_name(calendar))
    store.delete_calendar(calendar)
    for week in all_weeks(store):
        edits = store.edits(week.start)
        if any(calendar in n.calendars for n in edits.calendar_notes):
            edits.calendar_notes = [n for n in edits.calendar_notes if calendar not in n.calendars]
            store.save_edits(week.start, edits)


def _follow_hides(store: Store, source: CalendarSource, events: list[calendar_event.Occurrence]) -> None:
    """Keep hidden occurrences hidden when their whole series moved to another time: each occurrence is then known by
    a new original start, on the same date."""
    zone = store.settings().zone()
    now = {(e.uid, e.occurrence) for e in events}
    for h in store.calendar_hides():
        if h.calendar != source.id or h.series or not h.occurrence or (h.uid, h.occurrence) in now:
            continue
        day = wall(h.occurrence, zone).date()
        same = [e for e in events if e.uid == h.uid and e.occurrence and wall(e.occurrence, zone).date() == day]
        if len(same) == 1:
            store.delete_hide(h.calendar, h.uid, h.occurrence)
            store.save_hide(replace(h, occurrence=same[0].occurrence))


def refresh(store: Store, box: SecretBox | None, today: date, now: datetime, fetch: Fetch = calendar_fetch.fetch):
    """Read every calendar again and re-plan the weeks that changed. One that can't be read keeps its last events,
    and says why; raises `CalendarError` then, after the others were read, so Sync status shows it."""
    failed: list[str] = []
    first, last = _span(store, today)
    sources = store.calendars()
    for source in sources:
        was = store.calendar_status(source.id)
        try:
            kept = store.secret_ciphertext(secret_name(source.id))
            if box is None or kept is None:
                raise CalendarError("Its link can't be read: the server's secret is missing.")
            found = _read(box.decrypt(kept), fetch, first, last)
        except (CalendarError, SecretError) as e:
            failed.append(str(e))
            store.save_calendar_status(source.id, replace(was, error=str(e), failing_since=was.failing_since or now))
            continue
        _follow_hides(store, source, found.events)
        if store.save_calendar_events(source.id, found.events):
            store.save_calendar_status(source.id, SourceStatus(read_at=now, own=found.own, unread=found.unread))
    with watching(store, today, now, "calendar"):
        replan(store, today, now)
    if failed:
        which = "Your calendar" if len(sources) == 1 else f"{len(failed)} of your {len(sources)} calendars"
        raise CalendarError(f"{which} couldn't be read. {failed[0]} The last events are kept.")


def job(store: Store, box: Box, today: Callable[[], date], now: Callable[[], datetime], fetch: Fetch) -> Job:
    return Job(
        JOB, lambda: refresh(store, box(), today(), now(), fetch), every=EVERY, active=lambda: bool(store.calendars())
    )


# Re-planning


def _matters(settings: Settings, edits: WeekEdits, f: FixedEvent) -> bool:
    """Whether the solver looks at a calendar event: any activity, and busy time near a training window or a commute."""
    if f.kind is not FixedKind.BLOCKED:
        return True
    room = settings.changeover_minutes + max((settings.travel_to(p) for p in settings.facilities), default=0) + 60
    a, b = minute_of(f.start) - room, minute_of(f.start) + f.minutes + room
    if a <= 0 or b >= 24 * 60 or settings.commute is not None:
        return True
    return any(minute_of(w.start) < b and minute_of(w.end) > a for w in week_windows(settings, edits)[f.day])


def _plain(events: list[FixedEvent]) -> list[FixedEvent]:
    return sorted(
        (replace(f, label="" if f.calendar else f.label, calendar="") for f in events),
        key=lambda f: (f.day, f.start, f.minutes, f.kind, f.label),
    )


def touched(store: Store, week: Week, today: date, now: datetime | None) -> tuple[bool, bool, list[FixedEvent]]:
    """Whether the week's events differ from what its last solve had, whether that matters to the solver, and the
    events it would have now. Weeks that are over, or were never planned, are never touched."""
    last = store.schedule(week.start)
    if last is None or is_past(week, today):
        return False, False, []
    settings, edits = store.settings(), store.edits(week.start)
    if not (edits.calendar or edits.calendar_hidden or any(f.calendar for f in last.fixed)):
        return False, False, []
    ahead = edits.with_past(last, *open_from(settings, week, edits, today, now))
    fixed = fixed_events(settings, week, ahead)
    if fixed == last.fixed:
        return False, False, fixed

    def seen(events: list[FixedEvent]) -> list[FixedEvent]:
        return _plain([f for f in events if _matters(settings, ahead, f)])

    return True, seen(fixed) != seen(last.fixed), fixed


def replan(
    store: Store,
    today: date,
    now: datetime | None = None,
    later=None,
    quiet: bool = False,
    lead: str = "",
) -> int:
    """Bring every week whose calendar events changed up to date, in order, and return how many were solved again.
    With ``later`` (runs a callable after the response) only the first `REPLAN_NOW_WEEKS` now. ``quiet`` adds no row
    under Changes the app made (hiding has its own); ``lead`` starts the row ("Work was added.") instead of what
    changed in the calendar. A week that fails to solve keeps its plan, and is tried again at the next read."""
    solved = 0
    for week in all_weeks(store):
        if is_past(week, today):
            continue
        with _solving:
            differs, matters, fixed = touched(store, week, today, now)
            if not differs:
                continue
            last = store.schedule(week.start)
            assert last is not None
            if not matters:
                store.save_schedule(_relabelled(store.settings(), store.edits(week.start), last, fixed))
                continue
            if later is not None and solved >= REPLAN_NOW_WEEKS:
                later(replan, store, today, now, None, quiet, lead)
                break
            try:
                _solve(store, week, last, today, now, quiet, lead)
            except RuntimeError:
                log.exception("Re-planning a week after a calendar change failed: it keeps its plan")
                continue
            solved += 1
    return solved


def _relabelled(settings: Settings, edits: WeekEdits, last: Schedule, fixed: list[FixedEvent]) -> Schedule:
    """The week as it was solved, with its events as they are now: nothing the solver looks at changed."""
    names = {(f.day, f.start, f.calendar): f.label for f in last.fixed if f.calendar}
    schedule = replace(last, fixed=fixed)
    if any(names.get((f.day, f.start, f.calendar), f.label) != f.label for f in fixed):
        # An event's name is in the trade-offs too.
        home = settings.zone()
        kept = {k.session for k in edits.keep}
        hours = week_settings(settings, edits)
        again = explain(hours, schedule, elsewhere=edits.elsewhere(home, last.week_start), kept=kept)
        # The lines between the plans of a week solved over several aren't `explain`'s: they stay, first.
        schedule.tradeoffs = [*last.plan_notes, *again]
    return schedule


def _solve(store: Store, week: Week, last: Schedule, today: date, now: datetime | None, quiet: bool, lead: str) -> None:
    settings = store.settings()
    schedule = solve_week(store, week, today, now=now, steady=True)
    if not quiet:
        edits = store.edits(week.start)
        note = _note(edits, last, schedule, lead)
        edits.calendar_notes = [*edits.calendar_notes, note][-MOST_NOTES:]
        store.save_edits(week.start, edits)
    following = week_at(store, week.start + timedelta(days=7))
    if following is not None and store.schedule(following.start) is not None:
        gap = settings.changeover_minutes
        if day_before(last, gap) != day_before(schedule, gap):
            solve_week(store, following, today, now=now, steady=True)


# What the row says


def _named(f: FixedEvent, *, day: bool = True) -> str:
    end = (minute_of(f.start) + f.minutes) % (24 * 60)
    times = "all day" if f.minutes >= 24 * 60 else f"{format_clock(f.start)}–{format_clock(time(end // 60, end % 60))}"
    return f"{DAY_NAMES[f.day]} {times}" if day else times


def _changes(last: Schedule, schedule: Schedule) -> list[str]:
    """What changed in the calendars between two solves, an event a phrase: "new Dinner, Thu 19:00–21:00"."""

    def by_key(s: Schedule) -> dict[str, FixedEvent]:
        out: dict[str, FixedEvent] = {}
        for f in s.fixed:
            if f.calendar:
                out.setdefault(f.calendar, f)
        return out

    was, now = by_key(last), by_key(schedule)
    out = []
    for key, f in now.items():
        old = was.get(key)
        if old is None:
            out.append(f"new {f.label}, {_named(f)}")
        elif (old.day, old.start, old.minutes) != (f.day, f.start, f.minutes):
            out.append(f"{f.label} moved from {_named(old)} to {_named(f)}")
        elif replace(old, label="", counts_as="", long=False) != replace(f, label="", counts_as="", long=False):
            out.append(f"{f.label} counts differently now")
    out += [f"{f.label} on {_named(f)} is gone" for key, f in was.items() if key not in now]
    return out


def _at(p: Placement) -> str:
    return f"{DAY_NAMES[p.day]} {format_clock(p.start)}"


def moves(edits: WeekEdits, last: Schedule, schedule: Schedule) -> list[str]:
    """What a re-plan moved, a session a sentence. One the athlete had put somewhere says so, and what is there."""
    was = {p.session.id: p for p in last.placements}
    now = {p.session.id: p for p in schedule.placements}
    out = []
    for sid, p in was.items():
        q = now.get(sid)
        if q is not None and (q.day, q.window, q.start) == (p.day, p.window, p.start):
            continue
        dropped = any(s.id == sid for s in schedule.dropped)
        if q is None and not dropped:
            out.append(f"{p.session.name} gave its place to an event that counts as it.")
            continue
        to = f"moved from {_at(p)} to {_at(q)}" if q is not None else f"has no place left (it was {_at(p)})"
        keep = edits.kept(sid)
        if keep is not None and (keep.weekday, keep.window) == (p.day, p.window):
            a = minute_of(p.start)
            there = [
                f.label
                for f in schedule.fixed
                if f.calendar
                and f.day == p.day
                and minute_of(f.start) < a + p.total_minutes
                and a < minute_of(f.start) + f.minutes
            ]
            why = f"{there[0]} is there now" if there else "it can't stay there around the calendar"
            out.append(f"You had put {p.session.name} on {_at(p)}: {why}, so it {to}.")
        else:
            out.append(f"{p.session.name} {to}.")
    out += [f"{q.session.name} is back, {_at(q)}." for sid, q in now.items() if sid not in was]
    return out


def _note(edits: WeekEdits, last: Schedule, schedule: Schedule, lead: str) -> Note:
    changed = _changes(last, schedule)
    if not lead:
        shown = changed[:NAMED]
        more = len(changed) - len(shown)
        text = "; ".join(shown) + (f"; and {more} more" if more else "")
        lead = f"Your calendar changed: {text}." if text else "Your calendar changed."
    ids = {i.calendar for i in [*edits.calendar, *edits.calendar_hidden]}
    return Note(
        text=lead, detail=" ".join(moves(edits, last, schedule)) or "No session had to move.", calendars=sorted(ids)
    )


# Hiding


class CantHide(ValueError):
    """Why an event can't be hidden, in words."""


def _find(store: Store, week: Week, key: str) -> tuple[CalendarSource, calendar_event.Occurrence]:
    events = store.calendar_events(week.start - timedelta(days=2), week.start + timedelta(days=9))
    for source in store.calendars():
        for e in events.get(source.id, []):
            if event_key(source.id, e.uid, e.occurrence) == key:
                return source, e
    raise CantHide("That event isn't in your calendar any more.")


def hide(store: Store, week: Week, key: str, series: bool, today: date, now: datetime) -> calendar_event.Occurrence:
    """Hide an event (with ``series``, every occurrence of a repeating one still to come), and re-plan the weeks it
    was in. Nothing changes in the calendar itself. The same event in another of the athlete's calendars goes too."""
    source, e = _find(store, week, key)
    # Over by the clock of the day it is on (a trip's while there).
    home = store.settings().zone()
    day = max(0, min(6, (wall(e.start, home).date() - week.start).days))
    zone = store.edits(week.start).zone_on(day, home)
    if moment(e.end, zone) <= now.astimezone(UTC) and not series:
        raise CantHide(f"{e.title or 'That event'} is over, and finished days don't change.")
    every = store.calendar_events(week.start - timedelta(days=2), None)
    twins = [
        (c.id, x)
        for c in store.calendars()
        for x in every.get(c.id, [])
        if (c.id, x) == (source.id, e) or (c.id != source.id and (x.title, x.start, x.end) == (e.title, e.start, e.end))
    ]
    with store.db:
        for calendar, x in twins:
            occurrence = SERIES if series and x.repeats else x.occurrence
            store.save_hide(Hide(calendar, x.uid, occurrence, x.title, x.start, now))
    replan(store, today, now, quiet=True)
    return e


def show(store: Store, week: Week, key: str, today: date, now: datetime) -> calendar_event.Occurrence:
    """Show a hidden event again (Show again, and Undo), its whole series when that is what was hidden, with its
    twins in the other calendars, and re-plan."""
    source, e = _find(store, week, key)
    hides = [h for h in store.calendar_hides() if h.hides(source.id, e)]
    if not hides:
        raise CantHide("That event isn't hidden any more.")
    # What was hidden with it, in one press (the same event in another calendar), comes back with it.
    pressed = {(h.hidden_at, h.title, h.start) for h in hides}
    together = [h for h in store.calendar_hides() if (h.hidden_at, h.title, h.start) in pressed]
    for h in together:
        store.delete_hide(h.calendar, h.uid, h.occurrence)
    replan(store, today, now, quiet=True)
    return e


def is_over(item: Item, first_open: int, opens: int) -> bool:
    return item.weekday < first_open or (item.weekday == first_open and item.end <= opens)
