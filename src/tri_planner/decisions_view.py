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


def choice_rows(edits: WeekEdits, changed_since_reset: bool = False) -> list[dict]:
    """The athlete's answers, each a row under "Changes the app made" with Undo. A reset of the week has it only until
    the week changes again (``changed_since_reset``)."""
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
        elif c.action == "reset":
            what, why = "You reset the week", "Your changes came off, and the app planned the rest of it again."
            if changed_since_reset:
                why += " The week has changed since, so this has no Undo."
        elif c.action == "free":
            what = f"You freed what you had kept, to make room for {name}"
            why = c.cost
        elif c.action == "skip_activity":
            what, why = f"{day}you skipped {name} this week", "It stays in Settings for the weeks after."
        else:
            what, why = f"You skipped {name} this week", c.cost
        undo = not (c.action == "reset" and changed_since_reset)
        rows.append({"index": i, "what": what, "why": why, "icon": "user", "undo": undo})
    return rows


def reset_lines(edits: WeekEdits, after: WeekEdits, moves: int) -> list[str]:
    """What Reset this week clears, for its confirmation: the difference between the week's edits and what the reset
    leaves (`WeekEdits.reset`), and the open draft's ``moves``."""

    def count(n: int, one: str, many: str) -> str:
        return f"{n} {one if n == 1 else many}"

    def days(gone: set[int]) -> str:
        return ", ".join(DAY_FULL[d] for d in sorted(gone))

    lines = []
    if moves:
        lines.append(f"The open draft, with {count(moves, 'move', 'moves')}")
    if n := len({k.session for k in edits.keep} - {k.session for k in after.keep}):
        lines.append(f"{count(n, 'session', 'sessions')} you moved or kept in place")
    if skipped := [c.name or c.session for c in edits.choices if c.action == "skip"]:
        lines.append(f"Skipped, so back in the week: {', '.join(skipped)}")
    if edits.activities != after.activities:
        lines.append("Changes to this week's other activities")
    if edits.blocked != after.blocked and len(edits.blocked) > len(after.blocked):
        gone = len(edits.blocked) - len(after.blocked)
        lines.append(f"{count(gone, 'blocked time', 'blocked times')}")
    away = edits.away_days() - after.away_days()
    if away:
        lines.append(f"Days away from home: {days(away)}")
    if windows := set(edits.windows) - set(after.windows) - away:
        lines.append(f"Changed training windows: {days(windows)}")
    if off := set(edits.commute_off) - set(after.commute_off):
        lines.append(f"Skipped commutes: {days(off)}")
    if n := len(set(edits.variants) - set(after.variants)):
        lines.append(f"{count(n, 'workout version', 'workout versions')} you picked")
    if n := len(set(edits.lengths) - set(after.lengths)):
        lines.append(f"{count(n, 'strength length', 'strength lengths')} you set")
    if n := len(set(edits.places) - set(after.places)):
        lines.append(f"{count(n, 'place', 'places')} you picked")
    if n := sum(a.undone and not b.undone for a, b in zip(edits.changes, after.changes, strict=True)):
        lines.append(f"{count(n, 'change', 'changes')} the app made that you had undone, back in place")
    return lines or ["Your answers and undone changes this week"]


def for_days(decisions: list[Decision], days: set[int]) -> list[Decision]:
    """The decisions about sessions on these days (Today: today and tomorrow)."""
    return [d for d in decisions if d.weekday is not None and d.weekday in days]
