"""How the Week page and Today show Your call (docs/design/screens/decisions.html): the week's open decisions, the
sessions waiting on one, the athlete's answers as rows under "Changes the app made", and today's or tomorrow's
decision on Today. Pure."""

from __future__ import annotations

from .decisions import Decision, from_dict
from .planner import WeekEdits
from .scheduler import Schedule
from .settings import DAY_FULL, format_clock


def open_decisions(schedule: Schedule | None, first_open: int) -> list[Decision]:
    """The decisions still to make: about a session on a day that isn't over, or one with no place this week, each
    without the moves to days now over."""
    out = []
    for raw in schedule.decisions if schedule is not None else []:
        d = from_dict(raw)
        if d.dropped or (d.weekday is not None and d.weekday >= first_open):
            # A move to a day that is over since the week was planned isn't offered.
            d.options = [o for o in d.options if o.kind != "move" or (o.weekday or 0) >= first_open]
            out.append(d)
    return out


def chosen(edits: WeekEdits) -> dict[str, str]:
    """The sessions the athlete placed by answering a decision, with the mark their card carries."""
    out = {}
    for c in edits.choices:
        if c.action == "keep":
            out[c.session] = "You kept it here"
        elif c.action == "move":
            out[c.session] = "You moved it here"
    return out


def choice_rows(edits: WeekEdits) -> list[dict]:
    """The athlete's answers, each a row under "Changes the app made" with Undo."""
    rows = []
    for i, c in enumerate(edits.choices):
        name = c.name or c.session
        day = f"{DAY_FULL[c.weekday]}: " if c.weekday is not None else ""
        at = f" at {format_clock(c.start)}" if c.start is not None else ""
        if c.action == "keep":
            what, why = f"{day}you kept {name}{at}", c.cost
        elif c.action == "move":
            what, why = f"{day}you moved {name} here{at}", c.cost
        elif c.action == "rearrange":
            n = len(c.freed)
            what = "You let the planner rearrange the week"
            why = f"{n} session{'s' if n != 1 else ''} you had kept in place may move."
        elif c.action == "free":
            what = f"You freed what you had kept, to make room for {name}"
            why = c.cost
        elif c.action == "skip_activity":
            what, why = f"{day}you skipped {name} this week", "It stays in Settings for the weeks after."
        else:
            what, why = f"You skipped {name} this week", c.cost
        rows.append({"index": i, "what": what, "why": why, "icon": "user"})
    return rows


def for_days(decisions: list[Decision], days: set[int]) -> list[Decision]:
    """The decisions about sessions on these days (Today: today and tomorrow)."""
    return [d for d in decisions if d.weekday is not None and d.weekday in days]
