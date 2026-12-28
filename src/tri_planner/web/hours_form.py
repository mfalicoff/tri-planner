"""The Week page's opening hours for this week: a place's hours on single days (`WeekEdits.hours`), the form that
changes them (docs/design/screens/week-hours.html), and what the week says of them afterwards.

- **The form** (`hours_form`, read by `set_week_hours`) has every place the athlete uses (`places`: the facilities
  with hours in Settings, and the home trainer or treadmill) and a field for each day, holding the hours in force in
  the text Settings reads ("6:00–8:30, 11:30–13:30", "Closed"). An emptied field goes back to the usual hours; days
  that are over can't change. One save takes any number of days and places.
- **Afterwards**: each changed day says so (`day_tags`), "Changes the app made" has a row for each place with the
  sessions its hours moved and Undo (`change_rows`, `undo_place`), and "Other activities this week" a row with Change
  (`other_rows`).
"""

from __future__ import annotations

from datetime import date, timedelta

from ..core.settings import (
    DAY_NAMES,
    FACILITY_LABELS,
    Facility,
    FieldError,
    Settings,
    TimeRange,
    format_ranges,
    parse_ranges,
)
from ..core.wording import format_clock
from ..planning.planner import ALL_DAY, HOME, Keep, WeekEdits
from ..planning.sessions import Sport
from ..planning.week_types import Placement, Schedule
from .words import DAY_FULL_NAMES, days_name, lower_first

# The form on the Week page.
HOURS_FORM = "hours-form"

# The sessions a place's hours can move, by sport: what "Changes the app made" lists under it.
_SPORTS = {
    Facility.POOL.value: {Sport.SWIM},
    Facility.OPEN_WATER.value: {Sport.SWIM},
    Facility.GYM.value: {Sport.STRENGTH, Sport.RUN, Sport.BIKE, Sport.BRICK},
    Facility.TRACK.value: {Sport.RUN},
    HOME: {Sport.BIKE, Sport.RUN, Sport.BRICK},
}
_ICONS = {Facility.POOL.value: "pool", Facility.GYM.value: "indoor", Facility.TRACK.value: "run", HOME: "home"}
_CLOSED_WORDS = ("closed", "off", "none")
_ANY_TIME_WORDS = ("any time", "anytime", "all day")


def places(settings: Settings) -> list[str]:
    """The places whose hours a week can change: each facility the athlete gave hours in Settings, then the home
    trainer and treadmill when there is one."""
    out = [f.value for f in Facility if (h := settings.facilities.get(f)) is not None and h.used]
    if settings.home_trainer or settings.home_treadmill:
        out.append(HOME)
    return out


def place_name(settings: Settings, place: str) -> str:
    """ "Pool", "Indoor track", "Home trainer"."""
    if place != HOME:
        return FACILITY_LABELS[Facility(place)]
    if settings.home_trainer and settings.home_treadmill:
        return "Home trainer and treadmill"
    return "Home treadmill" if settings.home_treadmill else "Home trainer"


def the_place(settings: Settings, place: str) -> str:
    """The place in a sentence: "the pool", "open water", "the home trainer"."""
    name = lower_first(place_name(settings, place))
    return name if place == Facility.OPEN_WATER.value else f"the {name}"


def usual_hours(settings: Settings, place: str, day: int) -> list[TimeRange]:
    """A place's hours on a weekday in Settings; at home, any time (`ALL_DAY`) without home training hours."""
    if place == HOME:
        hours = settings.home_on(day)
        return [ALL_DAY] if hours is None else hours
    hours = settings.facilities.get(Facility(place))
    return hours.on(day) if hours is not None else []


def hours_text(place: str, ranges: list[TimeRange]) -> str:
    """Hours as the form shows and reads them: "6:00–8:30, 11:30–13:30", "Closed" ("Off" at home), "Any time"."""
    if not ranges:
        return "Off" if place == HOME else "Closed"
    if ranges == [ALL_DAY]:
        return "Any time"
    return format_ranges(ranges)


def _words(place: str, ranges: list[TimeRange]) -> str:
    """Hours after a place's name: "closed", "off", "open any time", "6:00–8:30"."""
    text = hours_text(place, ranges)
    return text if text[0].isdigit() else lower_first(text)


def in_force(settings: Settings, edits: WeekEdits, place: str, day: int) -> list[TimeRange]:
    """A place's hours on a day of this week: the week's own for that day, else the usual ones."""
    changed = edits.hours.get(place, {})
    return changed[day] if day in changed else usual_hours(settings, place, day)


def field(place: str, day: int) -> str:
    return f"h_{place}_{day}"


def hours_form(settings: Settings, edits: WeekEdits, monday: date, first_open: int) -> dict:
    """What the form shows: the places, and for each day of the week each place's hours in force, its usual ones and
    whether the day has its own this week; days before ``first_open`` are over."""
    used = places(settings)
    days = []
    for d in range(7):
        on = monday + timedelta(days=d)
        cells = [
            {
                "place": place,
                "name": place_name(settings, place),
                "field": field(place, d),
                "label": f"{place_name(settings, place)}, {DAY_FULL_NAMES[d]}",
                "value": hours_text(place, in_force(settings, edits, place, d)),
                "usual": hours_text(place, usual_hours(settings, place, d)),
                "changed": d in edits.hours.get(place, {}),
            }
            for place in used
        ]
        days.append(
            {"day": d, "name": DAY_NAMES[d], "date": on.day, "full": on, "over": d < first_open, "cells": cells}
        )
    return {
        "places": [
            {"key": place, "name": place_name(settings, place), "icon": _ICONS.get(place, "outdoor")} for place in used
        ],
        "days": days,
        "changed": any(d >= first_open for place_days in edits.hours.values() for d in place_days),
        "home": HOME in used,
    }


def _read(place: str, text: str) -> list[TimeRange] | None:
    """A field's hours; None for an empty one (the usual hours)."""
    text = text.strip()
    if not text:
        return None
    if text.lower() in _CLOSED_WORDS:
        return []
    if text.lower() in _ANY_TIME_WORDS:
        return [ALL_DAY]
    return parse_ranges(text)


def set_week_hours(
    settings: Settings, edits: WeekEdits, form: dict, first_open: int, schedule: Schedule | None = None
) -> None:
    """The week's opening hours from the form: each field ``h_{place}_{day}`` that differs from the usual hours is
    that day's own this week, and one that is empty or says the usual hours goes back to them. Days that are over
    keep what they had. With ``usual`` posted (Back to the usual hours), every day still to come goes back.

    The first change of a week keeps where its sessions were (``schedule``), for Undo (`undo_place`)."""
    had = bool(edits.hours)
    hours = {place: dict(days) for place, days in edits.hours.items()}
    for place in places(settings):
        for d in range(first_open, 7):
            name = field(place, d)
            if "usual" in form:
                hours.get(place, {}).pop(d, None)
                continue
            if name not in form:
                continue
            try:
                ranges = _read(place, str(form[name]))
            except ValueError as e:
                raise FieldError(f"{place_name(settings, place)} on {DAY_FULL_NAMES[d]}: {e}", name) from e
            if ranges is None or ranges == usual_hours(settings, place, d):
                hours.get(place, {}).pop(d, None)
            else:
                hours.setdefault(place, {})[d] = ranges
    edits.hours = {place: days for place, days in hours.items() if days}
    if not edits.hours:
        edits.hours_before = []
    elif not had and schedule is not None:
        edits.hours_before = [Keep.of(p) for p in schedule.placements]


def undo_place(edits: WeekEdits, place: str, first_open: int) -> list[Keep] | None:
    """A place's usual hours back on the days still to come. Returns where the sessions were before the week's hours
    first changed when none is changed any more (the re-plan puts them back there), else None."""
    if place not in edits.hours:
        raise ValueError("no change to undo")
    left = {d: r for d, r in edits.hours[place].items() if d < first_open}
    hours = {**edits.hours, place: left}
    edits.hours = {p: days for p, days in hours.items() if days}
    if any(d >= first_open for days in edits.hours.values() for d in days):
        return None
    before, edits.hours_before = edits.hours_before, []
    return before


def day_tags(settings: Settings, edits: WeekEdits) -> dict[int, list[str]]:
    """What each day says of its hours this week: "Pool closed", "Gym 8:00–12:00"."""
    out: dict[int, list[str]] = {}
    for place in places(settings):
        for d, ranges in edits.hours.get(place, {}).items():
            out.setdefault(d, []).append(f"{place_name(settings, place)} {_words(place, ranges)}")
    return out


def _was_day(p: Placement) -> int:
    """The day a moved session was on ("was Thu 6:00"; its own day for "was 6:00")."""
    text = p.mark_from or ""
    return next((d for d in range(7) if text.startswith(f"was {DAY_NAMES[d]} ")), p.day)


def _day_words(settings: Settings, place: str, days: dict[int, list[TimeRange]], names: list[str]) -> str:
    return ", ".join(f"{names[d]} {_words(place, r)}" for d, r in days.items())


def change_rows(settings: Settings, edits: WeekEdits, schedule: Schedule) -> list[dict]:
    """Changes the app made: one row per place whose hours changed this week, with the sessions that moved or got
    shorter because of it, why ("Pool closed on Thursday"), and Undo."""
    rows = []
    listed: set[str] = set()
    for place in places(settings):
        days = edits.hours.get(place, {})
        if not days:
            continue
        name = place_name(settings, place)
        moved = []
        for p in schedule.placements:
            if p.mark not in ("Moved", "Shorter") or p.session.id in listed:
                continue
            if p.session.sport not in _SPORTS[place] or _was_day(p) not in days:
                continue
            listed.add(p.session.id)
            what = lower_first(p.session.name)
            if p.mark == "Shorter":
                moved.append(f"{what} shortened to {p.minutes} min")
            else:
                moved.append(f"{what} moved to {DAY_NAMES[p.day]} {format_clock(p.start)}")
        if len(days) == 1:
            (d, ranges), usual = next(iter(days.items())), usual_hours(settings, place, next(iter(days)))
            words = _words(place, ranges)
            head = f"{name} {'open ' if words[0].isdigit() else ''}{words} on {DAY_FULL_NAMES[d]}"
            why = f"You changed {the_place(settings, place)}'s hours for this week. Usually {_words(place, usual)}."
        else:
            head = f"{name} hours changed on {days_name(sorted(days))}"
            detail = _day_words(settings, place, days, DAY_FULL_NAMES)
            why = f"You changed {the_place(settings, place)}'s hours for this week: {detail}."
        what = f"{head}: {', '.join(moved)}" if moved else head
        rows.append({"icon": "clock", "what": what, "why": why, "hours": place})
    return rows


def other_rows(settings: Settings, edits: WeekEdits) -> list[dict]:
    """Other activities this week: one row per place with hours of its own this week, with Change."""
    return [
        {
            "kind": "hours",
            "place": place,
            "name": f"{place_name(settings, place)} hours",
            "meta": _day_words(settings, place, edits.hours[place], DAY_NAMES),
        }
        for place in places(settings)
        if edits.hours.get(place)
    ]
