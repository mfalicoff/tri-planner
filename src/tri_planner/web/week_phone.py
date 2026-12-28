"""The Week page on a phone (docs/design/screens/week-phone.html): the day strip, the hours by sport, a finished
day's one line, a session's actions, the days a draft changes, and Move…'s days, each with what is on it and whether
the session can go there. Pure: it reads the solved week, its actuals and draft.py's targets (`draft.targets`), and
says nothing draft.py doesn't.

`fold` is a finished day's line, `changed_days` the days a draft changes and `move_days` Move…'s days. The sheets are
pages of their own (``?act=``, ``?move=``, ``?review=1``) that `static/week-phone.js` opens in place, keeping focus
inside, closing with Escape and giving focus back to the "…" button.
"""

from __future__ import annotations

from datetime import date

from ..core.settings import DAY_FULL, DAY_NAMES
from ..core.wording import format_clock
from ..planning.actuals import WeekActuals
from ..planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from ..replanning.draft import Movable, Target

# Each day's anchor on the page: "#tue", and "#draft-tue" for the draft's days.
DAY_IDS = [d.lower() for d in DAY_NAMES]
# Move…'s blocks: a day's sessions as bars, 0.4 px a minute (an hour is 24 px).
PX_PER_MINUTE = 0.4


def _status(actuals: WeekActuals, p: Placement) -> str | None:
    r = actuals.session(p)
    return r.status.value if r.status else None


def _items(schedule: Schedule, day: int) -> list[Placement | FixedEvent]:
    """A day's sessions and other activities (the race too), in time order; blocked time isn't one."""
    items: list[Placement | FixedEvent] = [p for p in schedule.placements if p.day == day]
    items += [f for f in schedule.fixed if f.day == day and f.kind is not FixedKind.BLOCKED]
    return sorted(items, key=lambda i: (i.start.hour, i.start.minute))


def _sport(item: Placement | FixedEvent) -> str:
    if isinstance(item, Placement):
        return item.session.sport.value
    if item.added:  # a session the athlete added: its own sport's colour
        return item.added_sport
    return "race" if item.kind is FixedKind.RACE or item.race else "other"


def _name(item: Placement | FixedEvent) -> str:
    return item.session.name if isinstance(item, Placement) else item.label


def strip(
    schedule: Schedule,
    actuals: WeekActuals | None,
    dates: list[date],
    today: date,
    first_open: int,
    shown: list[int] | None = None,
    prefix: str = "",
) -> list[dict]:
    """The seven days under the header: each day's name and date, a dot per session in its sport's colour (hollow
    when missed), whether it is over or today, and the anchor of its day on the page. ``shown`` are the days the page
    lists (a draft's); the others have no anchor. The day in view starts as today, else the first day listed."""
    days = []
    for d in range(7):
        items = _items(schedule, d)
        dots = [
            {
                "sport": _sport(i),
                "missed": isinstance(i, Placement) and actuals is not None and _status(actuals, i) == "missed",
            }
            for i in items
        ]
        names = ", ".join(_name(i) for i in items) or "nothing planned"
        listed = shown is None or d in shown
        days.append(
            {
                "day": d,
                "dn": DAY_NAMES[d],
                "dd": dates[d].day,
                "href": f"#{prefix}{DAY_IDS[d]}" if listed else None,
                "past": d < first_open,
                "today": dates[d] == today,
                "dots": dots,
                "label": f"{DAY_FULL[d]} {dates[d].day}: {names}",
                "current": False,
            }
        )
    listed = [x for x in days if x["href"]]
    current = next((x for x in listed if x["today"]), listed[0] if listed else None)
    if current is not None:
        current["current"] = True
    return days


def hours_bar(schedule: Schedule, actuals: WeekActuals | None, sport_minutes: list[tuple[str, str, int]]) -> dict:
    """The hours as one bar stacked by sport: per sport the minutes done (solid) and still to do (light), and the
    key under it (strength isn't counted in the week's hours, so it is in the key only)."""
    done: dict[str, int] = {}
    if actuals is not None:
        for p in schedule.placements:
            r = actuals.session(p)
            if r.status and r.status.value in ("done", "partial"):
                done[p.session.sport.value] = done.get(p.session.sport.value, 0) + (r.minutes or 0)
    parts = []
    for sport, _label, minutes in sport_minutes:
        if sport == "strength":
            continue
        did = min(done.get(sport, 0), minutes)
        if did:
            parts.append({"sport": sport, "done": True, "flex": round(did / 60, 2)})
        if minutes - did:
            parts.append({"sport": sport, "done": False, "flex": round((minutes - did) / 60, 2)})
    return {"parts": parts, "key": sport_minutes}


def fold(schedule: Schedule, actuals: WeekActuals | None, day: int) -> list[dict]:
    """A finished day in one line: how many sessions were missed, partly done and done ("1 missed", "1 partly
    done"), or how many there were when nothing tells."""
    counts = {"missed": 0, "partial": 0, "done": 0}
    planned = [p for p in schedule.placements if p.day == day]
    for p in planned:
        status = _status(actuals, p) if actuals is not None else None
        if status in counts:
            counts[status] += 1
    words = {"missed": "missed", "partial": "partly done", "done": "done"}
    out = [{"status": k, "text": f"{n} {words[k]}"} for k, n in counts.items() if n]
    if not out and planned:
        out.append({"status": None, "text": f"{len(planned)} session{'s' if len(planned) != 1 else ''}"})
    return out


def changed_days(
    before: Schedule,
    after: Schedule,
    ghosts: list[dict],
    first_open: int,
    moves: list | None = None,
    marked: set[str] | frozenset[str] = frozenset(),
) -> list[int]:
    """The days a draft changes: a session gone from it, come to it, or at another time or length there, and the
    days a move that wasn't kept was put on. The athlete's own ``moves`` always show: the day each went to and came
    from, and the day each ``marked`` session is on in the draft, even when the re-plan put it back where it was.
    Days that are over don't change."""
    was = {p.session.id: (p.day, p.window, p.start, p.minutes) for p in before.placements}
    now = {p.session.id: (p.day, p.window, p.start, p.minutes) for p in after.placements}
    days = {g["day"] for g in ghosts}
    for m in moves or []:
        days |= {m.weekday, m.from_weekday}
    days |= {p.day for p in after.placements if p.session.id in marked}
    for sid in was.keys() | now.keys():
        a, b = was.get(sid), now.get(sid)
        if a != b:
            days |= {x[0] for x in (a, b) if x is not None}
    for f in after.fixed:
        if f.kind is FixedKind.ACTIVITY and not any(
            (g.day, g.start, g.label) == (f.day, f.start, f.label) for g in before.fixed
        ):
            days.add(f.day)
    for f in before.fixed:
        if f.kind is FixedKind.ACTIVITY and not any(
            (g.day, g.start, g.label) == (f.day, f.start, f.label) for g in after.fixed
        ):
            days.add(f.day)
    return sorted(d for d in days if d >= first_open)


def _hours(minutes: int) -> str:
    """ "3.2 h", "2 h"."""
    tenths = (minutes * 10 + 30) // 60  # to the nearest tenth, halves up: 135 min is 2.3 h
    return f"{tenths // 10}.{tenths % 10}".removesuffix(".0") + " h"


def _upper_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def move_days(schedule: Schedule, thing: Movable, targets: list[Target], first_open: int) -> list[dict]:
    """Move…'s first step: each day still to come, with what is on it (bars in the sports' colours and its hours)
    and, in its row, whether the thing can go there ("Can go here: the evening is free"), a swap ("Swap with the long
    ride, which goes to Wednesday 18:00"), where it is now, or why not, from draft.py's targets."""
    rows = []
    for d in range(first_open, 7):
        mine = [t for t in targets if t.day == d]
        if not mine:
            continue
        items = _items(schedule, d)
        blocks = [{"sport": _sport(i), "px": max(4, round(i.minutes * PX_PER_MINUTE))} for i in items if i.minutes]
        total = sum(i.minutes for i in items)
        ok = [t for t in mine if t.ok]
        here = d == thing.day
        if here:
            kind, text = "here", "Where it is now"
        elif not ok:
            reasons = list(dict.fromkeys(t.long_reason or t.reason or "" for t in mine if t.long_reason or t.reason))
            kind, text = "no", _upper_first("; ".join(reasons))
        elif swap := next((t.swap for t in ok if t.swap), None):
            kind, text = "swap", f"{swap.short}, which goes to {DAY_FULL[swap.day]} {format_clock(swap.start)}"
        else:
            t = ok[0]
            slot = t.slots[0]
            where = (
                f"the {t.window.name.lower()} is free"
                if slot.label == t.window.name
                else f"{t.window.name.lower()}, {slot.label[:1].lower()}{slot.label[1:]}"
            )
            kind, text = "ok", f"Can go here: {where}"
            if t.cost:
                text += ". " + "; ".join(_upper_first(c) for c in t.cost)
        rows.append(
            {
                "day": d,
                "dn": DAY_NAMES[d],
                "name": DAY_FULL[d],
                "blocks": blocks,
                "hours": _hours(total) if total else "",
                "kind": kind,
                "text": text,
                "go": bool(ok),
            }
        )
    return rows


def passed_line(first_open: int) -> str:
    """ "Monday is over." for the days Move… leaves out, then what the re-plan checks."""
    rules = "Rules across days, like strength next to strength on the same muscles, are checked by the re-plan."
    if first_open <= 0:
        return rules
    days = [DAY_FULL[d] for d in range(min(first_open, 7))]
    names = days[0] if len(days) == 1 else ", ".join(days[:-1]) + " and " + days[-1]
    return f"{names} {'is' if len(days) == 1 else 'are'} over. {rules}"


def actions_line(thing: Movable, card: dict | None) -> str:
    """Under the session's name in its actions: "Wednesday 18:00–19:15 · 75 min · Trainer · Hard, key"."""
    day = DAY_FULL[thing.day]
    if thing.placement is not None and card is not None:
        p = thing.placement
        tags = [t for t, on in (("Hard", card["hard"]), ("Moderate", card["moderate"]), ("key", p.session.key)) if on]
        tag = ", ".join(tags)
        parts = [f"{day} {format_clock(p.start)}–{format_clock(p.end)}", card["duration"], card["place"]]
        return " · ".join(parts + ([_upper_first(tag)] if tag else []))
    f = thing.event
    if f is None:
        return day
    line = f"{day} {format_clock(f.start)}" + (f"–{format_clock(f.real_end)}" if f.minutes else "")
    return line + (" · Hard" if f.hard else "")
