"""How the pages show the athlete's own calendars (`calendars.py`): the Week page's events with Hide, its hidden
events and change rows, and Settings → Connections → Your calendars. Pure."""

from __future__ import annotations

from datetime import date

from ..core import breaks
from ..core.settings import OtherActivity, Settings
from ..core.wording import format_clock
from ..planning.calendars import Item, SourceStatus
from ..planning.planner import WeekEdits, held_calendar
from ..planning.week_types import FixedEvent, FixedKind, Schedule, minute_of
from ..storage.sync_status import when

DAY = 24 * 60


def times(f: FixedEvent) -> str:
    """ "9:00–17:00", "all day", or to midnight "18:00–0:00"."""
    if f.minutes >= DAY:
        return "all day"
    end = (minute_of(f.start) + f.minutes) % DAY
    return f"{format_clock(f.start)}–{end // 60}:{end % 60:02d}"


def hideable(edits: WeekEdits, first_open: int, opens: int) -> dict[str, dict]:
    """The week's calendar events that can be hidden, by key: those with some of them still to come."""
    out: dict[str, dict] = {}
    for i in edits.calendar:
        if (i.weekday, i.end) > (first_open, opens) and i.weekday >= first_open:
            out.setdefault(i.key, {"key": i.key, "name": i.title, "repeats": i.repeats, "source": i.source, "item": i})
    return out


def _groups(items: list[Item]) -> list[list[Item]]:
    """An event's days together, and a hidden series' occurrences."""
    out: dict[str, list[Item]] = {}
    for i in items:
        out.setdefault(i.series if i.series_hidden else i.key, []).append(i)
    return list(out.values())


def hidden_rows(edits: WeekEdits, first_open: int, opens: int) -> list[dict]:
    """The week's hidden events, a row each: what, when, and where it moved from since it was hidden."""
    rows = []
    for group in _groups(edits.calendar_hidden):
        i = group[0]
        text = ", ".join(x.when for x in group)
        if i.series_hidden:
            text += " · every one is hidden"
        if i.moved_from:
            text += f" · moved here from {i.moved_from} since you hid it, and still hidden"
        over = all(x.weekday < first_open or (x.weekday == first_open and x.end <= opens) for x in group)
        rows.append(
            {
                "key": i.key,
                "name": i.title,
                "text": f"{text} · {i.source}",
                # Showing one that is over would change nothing: finished days stay as they were.
                "show": i.series_hidden or not over,
            }
        )
    return rows


def change_rows(edits: WeekEdits, first_open: int, opens: int) -> list[dict]:
    """Rows under Changes the app made: what changed in the calendars, and what the athlete hid, with Undo."""
    rows = [{"icon": "week", "what": n.text, "why": n.detail, "show": None} for n in edits.calendar_notes]
    for r in hidden_rows(edits, first_open, opens):
        why = f"{r['text']}. The week is planned without it; the calendar itself is unchanged."
        rows.append({"icon": "x", "what": f"You hid {r['name']}", "why": why, "show": r["key"] if r["show"] else None})
    return rows


def event_rows(settings: Settings, edits: WeekEdits, monday: date, can_hide: dict[str, dict]) -> dict[str, list[dict]]:
    """The calendars' events for Other activities this week: activities, and busy times. One that days off ill or
    injured take off says so."""
    on = held_calendar(settings, edits, monday)
    out: dict[str, list[dict]] = {"activities": [], "busy": []}
    for i in edits.calendar:
        meta = [i.when, f"from {i.source}"]
        if i.activity and i.intensity is not None:
            meta.append(i.intensity.value)
        if i not in on:
            meta.append(breaks.OFF)
        row = {"name": i.title, "meta": " · ".join(meta), "hide": can_hide.get(i.key)}
        out["activities" if i.activity else "busy"].append(row)
    return out


def outside(schedule: Schedule, start: int, end: int) -> list[str]:
    """The calendar events in some hours, by name: what the hours folded on the week's grid hold."""
    names = [
        f.label
        for f in schedule.fixed
        if f.calendar
        and f.kind is FixedKind.BLOCKED
        and minute_of(f.start) < end
        and minute_of(f.start) + f.minutes > start
    ]
    return list(dict.fromkeys(names))


# Settings


def meaning_words(meaning, activities: list[OtherActivity]) -> str:
    """ "Busy", "Ignored", "Hockey game", or "An other activity, hard, loads the legs"."""
    if meaning.what == "busy":
        return "Busy"
    if meaning.what == "ignored":
        return "Ignored"
    same = next((a for a in activities if a.id == meaning.same), None)
    if same is not None:
        return same.name
    return f"An other activity, {meaning.intensity.value}{', loads the legs' if meaning.legs else ''}"


def meaning_value(meaning, activities: list[OtherActivity]) -> str:
    """The value of the meaning's choice in the form."""
    if meaning.what == "activity" and any(a.id == meaning.same for a in activities):
        return f"same:{meaning.same}"
    return meaning.what


def status_words(status: SourceStatus, now, tz) -> str:
    if status.read_at is None:
        return "Not read yet"
    return f"Read {when(status.read_at, now, tz)}"


def left_out(status: SourceStatus) -> str | None:
    """What of the calendar the app couldn't use, in words."""
    parts = []
    if status.own:
        parts.append(f"{status.own} from Tri Planner's own calendar")
    if status.unread:
        parts.append(f"{status.unread} the app can't read")
    return f"Left out: {' and '.join(parts)}." if parts else None
