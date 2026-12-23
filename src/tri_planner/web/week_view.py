"""What the Week page shows of a solved week: session cards, the grid, notes and the Move… panel."""

from __future__ import annotations

from datetime import time, timedelta

from ..core.settings import DAY_FULL, Settings, window_at
from ..core.wording import format_clock
from ..planning import places
from ..planning.dropped import blocking_event
from ..planning.planner import (
    WeekEdits,
    occurrences_for,
)
from ..planning.sessions import Intensity, Sport, Week
from ..planning.week_rules import race_eve_events
from ..planning.week_types import FixedEvent, FixedKind, Placement, minute_of
from ..training import nutrition
from . import calendar_view, week_phone
from . import today as today_page
from .words import DAY_FULL_NAMES, duration, join_words, lower_first


def week_card(settings: Settings, p: Placement) -> dict:
    """What a Week card shows of a session besides its name: its length, where it happens (with its icon), and the
    carbohydrate an hour for a long endurance session (the Fuel pill)."""
    s = p.session
    place, icon = places.place(settings, p)
    fuel = None
    if s.endurance:
        f = nutrition.session_fuelling(p.minutes, None, settings)
        if f.card and f.carbs_per_hour_g:
            fuel = f"{f.carbs_per_hour_g[0]}–{f.carbs_per_hour_g[1]} g/h"
    return {
        "duration": duration(p.minutes),
        "place": "Trainer" if place == "Indoor trainer" else place,
        "icon": icon,
        "sport_icon": today_page.SPORT_ICONS[s.sport],
        "hard": s.endurance and s.intensity is Intensity.HARD,
        "moderate": s.intensity is Intensity.MODERATE,
        "fuel": fuel,
        "needs": away_need(p),
    }


def away_need(p: Placement) -> str:
    """What a session needs on a day away (an `AwayThing` value), or "" when nothing: body-weight strength."""
    sport = p.session.sport
    if sport is Sport.SWIM:
        return "pool"
    if sport is Sport.STRENGTH:
        return "" if p.session.swapped_from else "gym"
    if sport is Sport.RUN:
        return "treadmill" if p.indoor else "run_outdoors"
    return "indoor_bike" if p.indoor else "bike"


def overfull(schedule, week: Week) -> dict | None:
    """The banner of a week that can't fit everything: what was dropped and what got shorter. None when it fits."""
    lines = [("Dropped", f"{lower_first(s.name)}, {duration(s.minutes)}") for s in schedule.dropped]
    for p in schedule.placements:
        # A session made shorter by a change the week shows elsewhere (its mark, a row under Changes) isn't news.
        if p.shortened and p.minutes < p.session.minutes and not p.mark:
            share = round(100 * p.minutes / p.session.minutes)
            what = f"{lower_first(p.session.name)}, {duration(p.session.minutes)} to {duration(p.minutes)} ({share}%)"
            lines.append(("Shortened", what))
    if not lines:
        return None
    planned = f"{schedule.planned_minutes / 60:.1f}"
    return {"lines": lines, "text": f"What else is on this week leaves {planned} h of the {week.hours:g} h planned."}


def activity_skips(settings: Settings, edits: WeekEdits | None, schedule) -> list[dict]:
    """Other activities the week offers to skip this week (MAZ-433): one that left no day for a long session
    (``blocks``, in the overfull banner) and a hard or leg-loading one the day before the race (``eve``, under
    Trade-offs). Each with its index among the week's activities, for the remove route."""
    current = occurrences_for(settings, edits)

    def index(f: FixedEvent) -> int | None:
        return next(
            (
                i
                for i, o in enumerate(current)
                if o.activity == f.activity and o.weekday == f.day and o.start == f.start
            ),
            None,
        )

    out: list[dict] = []
    seen: set[int] = set()
    blocking = [blocking_event(schedule, s.id) for s in schedule.dropped]
    for kind, events in (("blocks", blocking), ("eve", race_eve_events(settings, schedule))):
        for f in events:
            if f is None or f.calendar or (i := index(f)) is None or i in seen:
                continue
            seen.add(i)
            out.append({"kind": kind, "index": i, "label": f"Skip the {lower_first(f.label)} on {DAY_FULL[f.day]}"})
    return out


def next_session(schedule, actuals, day: int, now: int | None = None) -> str | None:
    """Today's next session (as Today marks it): the first of the day's sessions with nothing synced for it yet
    that hasn't ended by ``now`` (the minute of the day, when the clock is on today)."""
    if not 0 <= day < 7:
        return None
    todays = sorted((p for p in schedule.placements if p.day == day), key=lambda p: minute_of(p.start))
    return next(
        (
            p.session.id
            for p in todays
            if actuals.session(p).status is None and (now is None or today_page.last_minute(p) > now)
        ),
        None,
    )


def _busy(event: FixedEvent, window) -> str:
    """Blocked time inside a window, by its name: "Busy until 19:00", "Away from 9:45", "Busy 12:00–13:00", or the
    name alone when it covers the whole window."""
    start, end = minute_of(event.start), minute_of(event.start) + event.minutes
    name = "Busy" if event.label == "Blocked" else event.label
    if _covers(event, window):
        return name
    if start <= minute_of(window.start):
        return f"{name} until {format_clock(event.end)}"
    if end >= minute_of(window.end):
        return f"{name} from {format_clock(event.start)}"
    return f"{name} {format_clock(event.start)}–{format_clock(event.end)}"


def _covers(event: FixedEvent, window) -> bool:
    start = minute_of(event.start)
    return start <= minute_of(window.start) and start + event.minutes >= minute_of(window.end)


def week_grid(
    windows: list[list],
    schedule,
    unplanned: list,
    today_offset: timedelta,
    legs: list[dict] | None = None,
    away: set[int] = frozenset(),
    usual: set[str] | None = None,
) -> tuple[list[dict], list]:
    """The Week grid: one row per window name (in time order), a cell per day with the window's own times and what
    is in it, in time order. A day without that window says so. Unplanned activities go in the window they started
    in, else in the row whose window holds their time on other days, else the nearest window; those on a day without
    windows are listed under the grid. ``legs`` are the commute's rows
    (`commute_view.commute_rows`), placed among the windows at their times. A day ``away`` from home reads "Away" in
    the rows it has no window in; a row that is no ``usual`` window (one added for some days of this week) is empty
    on the other days."""
    names: list[str] = []
    first: dict[str, int] = {}
    for day in windows:
        for w in day:
            first[w.name] = min(first.get(w.name, 24 * 60), minute_of(w.start))
    # A session wholly on the commute has no part in a window: the commute rows show it.
    in_windows = [p for p in schedule.placements if p.minutes]
    for p in in_windows:
        first.setdefault(p.window, minute_of(p.start))
    names = sorted(first, key=lambda n: first[n])
    cells: dict[tuple[str, int], list] = {(n, d): [] for n in names for d in range(7)}
    left = []

    def window_for(day: int, t) -> str | None:
        w = window_at(windows[day], t)
        return w.name if w is not None else None

    def row_for(day: int, t) -> str | None:
        """An activity's row: the window it is in that day, else the row whose window holds its time on another
        day (a run at 8:00 on a day without a morning goes in the Morning row; an evening game kept on a day away
        with only a hotel morning goes in the Evening row), else the row of the nearest window any day (a game at
        23:30 goes in the last row, not a morning one that day)."""
        if not windows[day]:
            return None
        m = minute_of(t)
        inside = [w for w in windows[day] if minute_of(w.start) <= m < minute_of(w.end)]
        if inside:
            return inside[0].name
        elsewhere = [w.name for ws in windows for w in ws if minute_of(w.start) <= m < minute_of(w.end)]
        if elsewhere:
            return elsewhere[0]
        nearest = window_at([w for ws in windows for w in ws], t)
        return nearest.name if nearest is not None else None

    for p in in_windows:
        cells[(p.window, p.day)].append(p)
    for f in schedule.fixed:
        # Blocked time belongs to the window it blocks; an other activity to the row its time is in.
        name = window_for(f.day, f.start) if f.kind is FixedKind.BLOCKED else row_for(f.day, f.start)
        if name is not None:
            cells[(name, f.day)].append(f)

    for u in unplanned:
        name = row_for(u.day, u.start)
        if name is None:
            left.append(u)
        else:
            cells[(name, u.day)].append(u)
    past = today_offset.days
    rows = []
    for name in names:
        row = {"name": name, "cells": [], "this_week": usual is not None and name not in usual}
        for d in range(7):
            window = next((w for w in windows[d] if w.name == name), None)
            items = sorted(cells[(name, d)], key=lambda i: minute_of(i.start))
            cell = {"window": window, "items": [], "past": d < past}
            # A window holding part of a session on the commute is tinted in its sport, like its legs.
            parted = next((i for i in items if isinstance(i, Placement) and i.legs), None)
            if parted is not None:
                cell["linked"] = parted.session.sport.value
            for i in items:
                if isinstance(i, FixedEvent) and i.kind is FixedKind.BLOCKED:
                    cell["items"].append(
                        {
                            "kind": "blocked",
                            "text": _busy(i, window) if window else i.label,
                            "times": calendar_view.times(i),
                            "calendar": i.calendar,
                            "label": "Busy" if i.label == "Blocked" else i.label,
                            "whole": window is not None and _covers(i, window),
                            "at": minute_of(i.start),
                            "to": minute_of(i.start) + i.minutes,
                        }
                    )
                else:
                    cell["items"].append({"kind": "item", "item": i})
            if window is None and not items:
                if d in away:
                    cell["none"] = "Away"
                    cell["away"] = True
                elif usual is not None and name not in usual:
                    cell["blank"] = True
                else:
                    cell["none"] = f"No {name.lower()} window on {DAY_FULL_NAMES[d]}s"
            row["cells"].append(cell)
        rows.append(row)
    if legs:
        # Among the windows of the commute's days, where the legs happen.
        days = legs[0]["days"]
        at = {
            r["name"]: min(
                (minute_of(w.start) for d in days for w in windows[d] if w.name == r["name"]), default=first[r["name"]]
            )
            for r in rows
        }
        rows = sorted([*rows, *legs], key=lambda r: r["at"] if "leg" in r else at[r["name"]])
    return rows, left


def _sentence(text: str) -> str:
    """ "The pool is open 6:00–8:30.": a reason as a sentence."""
    text = text.strip()
    if not text:
        return ""
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


def clock_span(first: int, last: int) -> str:
    """ "8:00–9:15", or "8:00" for one start: the starts of a run of quarter hours, in minutes after midnight."""
    a, b = format_clock(time(first // 60, first % 60)), format_clock(time(last // 60, last % 60))
    return a if first == last else f"{a}–{b}"


def time_runs(choices: list) -> list[list]:
    """A window's quarter hours (`draft.times`) for the drag guide, as runs of starts that read the same:
    ``[first start, last start, ok, why not or what it means]``, in minutes after midnight."""
    runs: list[list] = []
    for c in choices:
        st, text = minute_of(c.start), c.note if c.ok else c.reason
        if runs and runs[-1][2] == c.ok and runs[-1][3] == text and runs[-1][1] == st - 15:
            runs[-1][1] = st
        else:
            runs.append([st, st, c.ok, text])
    return runs


def move_panel(
    settings: Settings, week: Week, thing, targets: list, chosen: str | None, first_open: int, schedule=None
) -> dict:
    """Move…: the days the thing can go to, why the others can't, and the times in the chosen day's windows."""
    days = []
    notes = []
    passed = [DAY_FULL_NAMES[d] for d in range(min(first_open, 7))]
    if passed:
        notes.append({"icon": "info", "text": f"{join_words(passed)} {'has' if len(passed) == 1 else 'have'} passed."})
    for d in range(first_open, 7):
        mine = [t for t in targets if t.day == d]
        if not mine:
            continue
        ok = any(t.ok for t in mine)
        swap = next((t.swap for t in mine if t.ok and t.swap), None)
        days.append({"day": d, "ok": ok, "now": d == thing.day, "swap": swap.short if swap else None})
        if not ok:
            reasons = list(dict.fromkeys(t.long_reason for t in mine if t.long_reason))
            notes.append({"icon": "blocked", "day": DAY_FULL_NAMES[d], "text": join_words(reasons) + "."})
        elif swap is not None:
            notes.append({"icon": "refresh", "day": DAY_FULL_NAMES[d], "text": swap.text + "."})
        elif cost := next((t.cost for t in mine if t.ok and t.cost), None):
            # What going there costs: a session the re-plan moves for a rule across days.
            notes.append({"icon": "info", "day": DAY_FULL_NAMES[d], "text": "; ".join(cost) + "."})
    open_days = [x["day"] for x in days if x["ok"]]
    day = int(chosen) if chosen and chosen.isdigit() and int(chosen) in open_days else None
    if day is None:
        day = thing.day if thing.day in open_days else (open_days[0] if open_days else None)
    windows = []
    for t in targets:
        if t.day != day:
            continue
        span = f"{format_clock(t.window.start)}–{format_clock(t.window.end)}"
        if not t.ok:
            text = t.long_reason or t.reason or ""
            windows.append({"name": t.window.name, "span": span, "ok": False, "reason": _sentence(text)})
            continue
        more = [x for x in (t.swap.text if t.swap else "", "; ".join(t.cost)) if x]
        times = [
            {
                "label": format_clock(c.start),
                "value": f"{t.window.name}@{format_clock(c.start)}",
                "ok": c.ok,
                "now": thing.day == t.day and thing.start == c.start,
                "why": c.reason,
                "title": f"{c.times}: {c.note}"
                if c.ok and c.note
                else c.times
                if c.ok
                else f"Not at {format_clock(c.start)}: {c.reason}",
            }
            for c in t.times
        ]
        notes = [
            {
                "icon": "info" if ok else "blocked",
                "span": clock_span(first, last),
                "text": _sentence(text),
            }
            for first, last, ok, text in time_runs(t.times)
            if text
        ]
        windows.append(
            {
                "name": t.window.name,
                "span": span,
                "ok": any(c["ok"] for c in times),
                "reason": "" if times else _sentence(f"the {t.window} window has no room for {thing.minutes} minutes"),
                "more": ". ".join(_sentence(m) for m in more),
                "times": times,
                "notes": notes,
            }
        )
    choices = [c for w in windows for c in w.get("times", []) if c["ok"]]
    # Where it is now, if that is still to come; otherwise the first time open.
    first = next((c for c in choices if c["now"]), choices[0] if choices else None)
    if first is not None:
        first["checked"] = True
    where = ""
    if thing.placement is not None:
        p = thing.placement
        place = (
            ("Open water" if p.in_open_water else "Outdoors")
            if not p.indoor
            else (
                "Pool" if p.session.sport is Sport.SWIM else "Gym" if p.session.sport is Sport.STRENGTH else "Indoors"
            )
        )
        where = f" · {place}"
    return {
        "key": thing.key,
        "name": thing.name,
        "from": f"{DAY_FULL_NAMES[thing.day]} {format_clock(thing.start)} · {duration(thing.minutes)}{where}",
        "days": days,
        "day": day,
        "day_name": DAY_FULL_NAMES[day] if day is not None else None,
        "notes": notes,
        "windows": windows,
        "can_move": bool(choices),
        # The phone's sheet: its sport, the time step only once a day was picked.
        "sport": thing.placement.session.sport.value if thing.placement is not None else "other",
        "icon": week_card(settings, thing.placement)["sport_icon"] if thing.placement is not None else "other",
        "hard": week_card(settings, thing.placement)["hard"] if thing.placement is not None else False,
        "to_line": f"To {today_page.day_label(week.start + timedelta(days=day))}" if day is not None else "",
        "picked": chosen is not None and day is not None and str(day) == chosen,
        "now_line": f"Now {DAY_FULL_NAMES[thing.day]} {format_clock(thing.start)} · {duration(thing.minutes)}"
        + (f" · {week_card(settings, thing.placement)['place']}" if thing.placement is not None else ""),
        "phone_days": week_phone.move_days(schedule, thing, targets, first_open) if schedule is not None else [],
        "passed": week_phone.passed_line(first_open),
    }


def moved_indoors(settings: Settings, schedule, placement: Placement) -> bool:
    """Indoors when it could have been outdoors: any indoor run, or an indoor ride in riding months."""
    if not placement.indoor or placement.session.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return False
    if placement.session.sport is Sport.RUN:
        return True
    return settings.ride_outdoors((schedule.week_start + timedelta(days=placement.day)).month)
