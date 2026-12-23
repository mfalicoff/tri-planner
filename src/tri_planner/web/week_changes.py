"""The Week page's rows for what the athlete changed: windows, trips and other activities."""

from __future__ import annotations

from datetime import date

from ..core import breaks
from ..core.settings import DAY_NAMES, Settings
from ..core.wording import format_clock
from ..planning.planner import (
    Away,
    WeekEdits,
    describe_windows,
    entered_by_hand,
    held_occurrences,
    occurrences_for,
    usual_occurrences,
)
from ..planning.sessions import Sport
from ..planning.venues import AWAY_NEEDS
from ..planning.week_types import Placement
from .away_form import _away_undo_words, _windows_text, away_days_name, away_there, no_window_days
from .windows_form import describe_same
from .words import DAY_FULL_NAMES, days_name, duration, lower_first


def window_changes(settings: Settings, monday: date, edits: WeekEdits, schedule) -> list[dict]:
    """Changes the app made: one row per day whose windows changed this week, with what it moved or shortened."""
    rows = []
    away_days = edits.away_days()
    for away in edits.away:
        ws = edits.windows.get(away.days[0], settings.windows(away.days[0]))
        why = f"{away_there(away)} there; {_windows_text(ws)}. {_away_undo_words(edits, away)}"
        what = f"You're away {away_days_name(away.days)}"
        rows.append({"icon": "away", "what": what, "why": why, "day": away.days[0], "away": True})
        for p in schedule.placements:
            if p.mark == "Swapped" and p.day in away.days:
                strength = p.session.sport is Sport.STRENGTH
                was = "gym strength" if strength else p.session.swapped_from.split(",")[0]
                now = "body-weight strength" if strength else f"an {lower_first(p.session.name)}"
                what = f"{DAY_FULL_NAMES[p.day]}: {was} became {now}, {p.minutes} min"
                need = "gym" if strength else "bike"
                why = f"No {need} where you are."
                rows.append({"icon": "refresh", "what": what, "why": why, "swap": p.session.id})
            elif p.mark in ("Moved", "Shorter") and _moved_by(p, away.days) and p.day not in away.days:
                words = _moved_words(p, away.days)
                why = _away_move_why(settings, edits, away, p)
                rows.append({"icon": "move", "what": words[:1].upper() + words[1:], "why": why})
    off_commute = edits.windows_off_commute(settings)
    shown: set[int] = set()
    for day, windows in sorted(edits.windows.items()):
        if day in away_days:
            continue
        if day not in shown:
            # One row for the days changed together (Same windows on), with one Undo.
            group = edits.window_group(day)
            shown |= set(group)
            name = days_name(group)
            moved = []
            for p in schedule.placements:
                if p.mark in (None, "Switched"):
                    continue
                if not any(p.day == d or (p.mark_from or "").startswith(f"was {DAY_NAMES[d]} ") for d in group):
                    continue
                what = p.session.name[:1].lower() + p.session.name[1:]
                if p.mark == "Shorter":
                    moved.append(f"{what} shortened to {p.minutes} min")
                else:
                    on = "" if group == [p.day] else DAY_NAMES[p.day] + " "
                    moved.append(f"{what} moved to {on}{format_clock(p.start)}")
            what = f"{name}: {', '.join(moved)}" if moved else f"{name}'s windows changed"
            how = describe_windows(settings, day, windows) if len(group) == 1 else describe_same(settings, day, windows)
            why = f"You changed {name}'s windows for this week: {how}."
            rows.append({"icon": "edit", "what": what, "why": why, "day": day})
        name = DAY_FULL_NAMES[day]
        if day in off_commute:
            why = f"None of your usual {name} windows is left, so you're not commuting. Undo keeps the commute."
            rows.append({"icon": "commute", "what": f"{name}: no commute", "why": why, "keep_commute": day})
    return rows


def _away_move_why(settings: Settings, edits: WeekEdits, away: Away, p: Placement) -> str:
    """Why a trip moved a session home: no time on the day it was on (the trip left it no window), or nothing
    there for it."""
    empty = no_window_days(settings, edits, away)
    was = next((d for d in away.days if (p.mark_from or "").startswith(f"was {DAY_NAMES[d]} ")), None)
    if empty and (was in empty or (was is None and empty == away.days)):
        if empty == away.days:
            return f"No time to train {away_days_name(away.days)}: the trip has no windows."
        return f"No time to train {DAY_FULL_NAMES[was]}: the trip has no window that day."
    return f"No {AWAY_NEEDS.get(p.session.sport, 'bike')} where you are."


def _moved_by(p: Placement, days: list[int]) -> bool:
    return p.mark is not None and (
        p.day in days or any((p.mark_from or "").startswith(f"was {DAY_NAMES[d]} ") for d in days)
    )


def _moved_words(p: Placement, days: list[int]) -> str:
    what = p.session.name[:1].lower() + p.session.name[1:]
    if p.mark == "Shorter":
        return f"{what} shortened to {p.minutes} min"
    return f"{what} moved to {DAY_NAMES[p.day]} {format_clock(p.start)}"


def activity_rows(settings: Settings, edits: WeekEdits, monday: date) -> list[dict]:
    """The week's other activities and blocked time, as the week page lists them."""
    usual = usual_occurrences(settings)
    current = occurrences_for(settings, edits)
    counted = entered_by_hand(settings, edits)
    held = held_occurrences(settings, edits, monday)
    rows: list[dict] = []
    for index, o in enumerate(current):
        a = settings.activity(o.activity)
        assert a is not None
        added = not any(o.same_time(u) for u in usual)
        meta = [f"{DAY_NAMES[o.weekday]} {format_clock(o.start)}", duration(o.minutes or a.minutes)]
        meta.append(a.intensity.value)
        if added:
            meta.append("added this week")
        if o not in counted:
            meta = [meta[0], "your calendar has it, so this one doesn't count"]
        elif o not in held:
            meta.append(breaks.OFF)
        rows.append({"kind": "activity", "name": a.name, "meta": " · ".join(meta), "index": index, "o": o})
    for u in usual:
        if not any(u.same_time(o) for o in current):
            a = settings.activity(u.activity)
            assert a is not None
            off = any(u.same_time(d) for trip in edits.away for d in trip.dropped)
            why = "off: you are away" if off else "removed this week"
            meta = f"{DAY_NAMES[u.weekday]} {format_clock(u.start)} · {why}"
            rows.append({"kind": "removed", "name": a.name, "meta": meta, "o": u})
    rows.sort(key=lambda r: (r["o"].weekday, r["o"].start))
    away_days = edits.away_days()
    for away in edits.away:
        ws = edits.windows.get(away.days[0], settings.windows(away.days[0]))
        rows.append(
            {
                "kind": "away",
                "name": f"Away {away_days_name(away.days)}",
                "meta": f"{away_there(away)} · {_windows_text(ws)}",
                "day": away.days[0],
            }
        )
    shown: set[int] = set()
    for day, windows in sorted(edits.windows.items()):
        if day in away_days or day in shown:
            continue
        group = edits.window_group(day)
        shown |= set(group)
        if len(group) > 1:
            # Days changed together: one row, whose Change opens the editor on the first with the same days picked.
            name = f"{days_name(group, DAY_NAMES)} windows"
            meta = describe_same(settings, day, windows, " · ")
        else:
            name = f"{DAY_FULL_NAMES[day]}'s windows"
            meta = describe_windows(settings, day, windows)
        rows.append({"kind": "windows", "name": name, "meta": meta[:1].upper() + meta[1:], "day": day})
    for index, b in enumerate(edits.blocked):
        meta = f"{DAY_NAMES[b.weekday]} {format_clock(b.start)}–{format_clock(b.end)} · blocked time"
        rows.append({"kind": "blocked", "name": "Busy", "meta": meta, "index": index})
    return rows
