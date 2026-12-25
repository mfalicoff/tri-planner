"""Why a session was left out of the week.

- An other activity left no day for a long session (`blocked_by`, `blocking_event`): it is named, with how to skip
  it this week.
- Any other session: why it fit no day, the rule or place that kept it off each (`drop_reasons`).

The sessions dropped for a test's day are `Schedule.test_drops`, and what dropping one costs is `options.drop_cost`.
Pure.
"""

from __future__ import annotations

from ..core.settings import DAY_FULL, DAY_NAMES, Settings, Window
from ..core.wording import format_clock
from .options import SHORT_FACTOR, _grid_starts
from .sessions import Session
from .venues import closed, session_ranges, trip_minutes
from .week_rules import _and, across_days, break_refusal, day_conflict, plan_over, race_closes
from .week_types import (
    FixedEvent,
    FixedKind,
    Pin,
    Placement,
    Schedule,
    ScheduleRequest,
    _overlaps,
    busy_spans,
    minute_of,
)


def _union(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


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


# Why a session has no place, when no rule or place explains it.
UNSAID = "the rest of the week couldn't be planned around it without breaking a rule"


def _day_reason(
    settings: Settings, req: ScheduleRequest, schedule: Schedule, s: Session, day: int, windows: list[Window]
) -> str:
    """The hard rule or place that keeps a dropped session off ``day`` in the solved week (`drop_reasons`)."""
    name = DAY_FULL[day]
    if closes := race_closes(req.fixed, day):
        return closes
    if over := plan_over(s, day):
        return over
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
