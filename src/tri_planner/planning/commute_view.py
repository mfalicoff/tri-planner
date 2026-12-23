"""How the pages show commutes: a session's parts (its commute legs and the rest in a window), what happens between
them, the Week's commute rows ("To work", "Home") and why a commute day has no leg.

Pure: Week (`web.week_view.week_grid`), Today and Session details read it (docs/design/screens/week.html, today.html and
session.html, the `commute` states).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time

from ..core.settings import DAY_FULL, Commute, CommuteLegs, Direction, Settings
from ..core.wording import format_clock
from .scheduler import (
    Leg,
    Placement,
    Schedule,
    _uses,
    commute_eligible,
    commute_legs,
    commute_misfit,
    minute_of,
)
from .sessions import Session, Sport

LEG_ICONS = {Direction.TO_WORK: "commute", Direction.HOME: "home"}
# What a leg is on Today: "Commute to work", "Commute home".
LEG_TITLES = {Direction.TO_WORK: "Commute to work", Direction.HOME: "Commute home"}


@dataclass(frozen=True)
class PartView:
    """One part of a session in parts: "Part 1 of 2", a leg or the time in a window."""

    n: int
    of: int
    start: time
    minutes: int
    leg: Leg | None
    window: str

    @property
    def end(self) -> time:
        m = minute_of(self.start) + self.minutes
        return time(m // 60, m % 60)

    @property
    def times(self) -> str:
        return f"{format_clock(self.start)}–{format_clock(self.end)}"

    @property
    def label(self) -> str:
        """ "Part 1 of 2", or "On the commute" for a session wholly on one leg."""
        return f"Part {self.n} of {self.of}" if self.of > 1 else "On the commute"

    @property
    def icon(self) -> str | None:
        return LEG_ICONS[self.leg.direction] if self.leg else None

    @property
    def where(self) -> str:
        """ "To work", "Home", or the window's name."""
        return self.leg.label if self.leg else self.window


def parts(p: Placement) -> list[PartView]:
    """A session's parts in time order, numbered; empty for a session not on the commute."""
    if not p.legs:
        return []
    found = p.parts
    return [
        PartView(i + 1, len(found), part.start, part.minutes, part.leg, p.window if part.leg is None else "")
        for i, part in enumerate(found)
    ]


def part_at(p: Placement, leg: Leg | None) -> PartView | None:
    """The part of ``p`` that is ``leg`` (None: the part in a window)."""
    return next((v for v in parts(p) if v.leg == leg), None)


def whole_line(p: Placement) -> str:
    """ "40 min: 15 to work · 25 at 17:30", "30 min: 15 to work · 15 home"."""
    bits = []
    for v in parts(p):
        bits.append(f"{v.minutes} {v.leg.label.lower()}" if v.leg else f"{v.minutes} at {format_clock(v.start)}")
    return f"{p.total_minutes} min: {' · '.join(bits)}"


def whole_commute(p: Placement) -> bool:
    """The legs are the session's whole time: nothing in a window."""
    return bool(p.legs) and not p.minutes


def missing_leg(p: Placement) -> Direction | None:
    """The leg a commute day goes without (the other way is transit)."""
    if len(p.legs) != 1:
        return None
    return Direction.HOME if p.legs[0].direction is Direction.TO_WORK else Direction.TO_WORK


def transit_reason(commute: Commute | None, p: Placement) -> str | None:
    """Why a session on one leg has no leg the other way: "a leg home would make it 80 min, 35 more than planned"."""
    other = missing_leg(p)
    if commute is None or other is None:
        return None
    word = "home" if other is Direction.HOME else "to work"
    if not commute.shower and other is Direction.TO_WORK:
        return "no shower at work"
    if commute.legs is CommuteLegs.EITHER and (misfit := commute_misfit(commute, p.session, 2)):
        return f"a leg {word} {misfit}"
    return None


def between(commute: Commute | None, p: Placement, before: PartView, after: PartView) -> str | None:
    """What happens between two parts that follow each other: "At work", or "17:00 · Transit home: …"."""
    if before.leg and before.leg.direction is Direction.TO_WORK and after.leg and after.leg.direction is Direction.HOME:
        return "At work"
    if (
        before.leg
        and before.leg.direction is Direction.TO_WORK
        and after.leg is None
        and missing_leg(p) is Direction.HOME
        and commute is not None
    ):
        reason = transit_reason(commute, p)
        text = f"{format_clock(commute.leave_work)} · Transit home"
        return f"{text}: {reason}" if reason else text
    return None


def threads(commute: Commute | None, p: Placement) -> dict[int, str]:
    """Part number → the line after it, before the next part."""
    views = parts(p)
    out = {}
    for a, b in zip(views, views[1:], strict=False):
        text = between(commute, p, a, b)
        if text:
            out[a.n] = text
    return out


def legs_on(schedule: Schedule, day: int) -> dict[Direction, Placement]:
    """The sessions on each leg of a day."""
    out = {}
    for p in schedule.placements:
        if p.day == day:
            for leg in p.legs:
                out[leg.direction] = p
    return out


def off_by_weather(schedule: Schedule, day: int) -> Placement | None:
    """The session the weather took off the commute that day, if any."""
    return next(
        (p for p in schedule.placements if p.was_legs and p.was_day == day and p.weather_change and not p.legs), None
    )


def leg_minutes(settings: Settings) -> int:
    c = settings.commute
    if c is None:
        return 0
    return c.run_minutes if c.run else c.bike_minutes


def leg_times(settings: Settings, direction: Direction) -> str:
    """ "8:30–8:45": a leg's usual time (the run's, else the ride's)."""
    c = settings.commute
    assert c is not None
    start = c.leaves(direction)
    end = minute_of(start) + leg_minutes(settings)
    return f"{format_clock(start)}–{end // 60}:{end % 60:02d}"


def leg_cells(
    settings: Settings,
    schedule: Schedule,
    off: set[int],
    direction: Direction,
    past: int,
    away: set[int] = frozenset(),
    changed: set[int] = frozenset(),
) -> list[dict]:
    """A Week commute row's cells, Monday first: the session on the leg, or why there is none ("Transit", "Transit
    home", "Skipped by you", the weather), "No commute on Fridays" on a weekday it isn't possible, "Away" on a day
    away from home, or "No commute this week" on a day ``changed`` (none of its usual windows left this week)."""
    c = settings.commute
    assert c is not None
    cells = []
    for d in range(7):
        cell: dict = {"past": d < past}
        here = legs_on(schedule, d)
        if direction in here:
            p = here[direction]
            leg = next(leg for leg in p.legs if leg.direction is direction)
            cell["placement"] = p
            cell["part"] = part_at(p, leg)
            cell["leg"] = leg
        elif d in away:
            cell["off"] = "Away" if direction is Direction.TO_WORK else ""
            cell["away"] = True
        elif d in changed and d not in off:
            cell["off"] = "No commute this week" if direction is Direction.TO_WORK else ""
        elif d not in c.days:
            cell["off"] = f"No commute on {DAY_FULL[d]}s" if direction is Direction.TO_WORK and d < 5 else ""
        elif d in off and direction is Direction.TO_WORK:
            cell["transit"] = "Skipped by you"
            cell["skipped"] = True
        elif d in off:
            cell["transit"] = "Transit home"
        elif (moved := off_by_weather(schedule, d)) is not None:
            cell["transit"] = weather_word(moved.weather_reason)
            cell["weather"] = True
        elif direction is Direction.HOME and Direction.TO_WORK in here:
            cell["transit"] = "Transit home"
        else:
            cell["transit"] = "Transit"
            cell["why"] = unused_reason(settings, schedule, d, direction)
        cells.append(cell)
    return cells


def unused_reason(settings: Settings, schedule: Schedule, day: int, direction: Direction) -> str | None:
    """Why a commute day's leg carries nothing while an easy run or ride of the week is in a window or dropped:
    "Easy run would make it 80 min, more than double the 35 planned", "Hockey at 17:00", "3 commute days a week at
    most", "Already a run that day". None when no easy session was left for it, or for no reason the page can name
    (another rule placed it better)."""
    c = settings.commute
    if c is None:
        return None
    on_legs = {p.session.id for p in schedule.placements if p.legs}
    left = [
        s
        for s in [p.session for p in schedule.placements] + schedule.dropped
        if s.id not in on_legs and commute_eligible(s) and c.minutes(s.sport.value) is not None
    ]
    if not left:
        return None
    days = {p.day for p in schedule.placements if p.legs}
    if len(days) >= c.max_days:
        return f"{c.max_days} commute day{'s' if c.max_days > 1 else ''} a week at most"
    start = minute_of(c.leaves(direction))
    for s in left:
        sets = [legs for legs, _ in commute_legs(c, s) if any(leg.direction is direction for leg in legs)]
        if not sets:
            directions = [d for d in c.leg_sets() if direction in d]
            misfit = next((m for d in directions if (m := commute_misfit(c, s, len(d)))), None)
            if misfit:
                return f"{s.name} {misfit}"
            continue
        end = start + (c.minutes(s.sport.value) or 0)
        busy = next(
            (
                f
                for f in schedule.fixed
                if f.day == day and minute_of(f.start) < end and start < minute_of(f.start) + f.minutes
            ),
            None,
        )
        if busy is not None:
            return f"{busy.label} at {format_clock(busy.start)}"
        if any(p.day == day and s.sport in _uses(p.session) for p in schedule.placements):
            return f"Already a {sport_word(s)} that day"
    return None


def weather_word(reason: str | None) -> str:
    """ "Freezing rain" from "Freezing rain forecast for both legs, …"."""
    if not reason:
        return "Bad weather"
    return reason.split(" forecast")[0].split(":")[0].strip().rstrip(".") or "Bad weather"


def commute_rows(
    settings: Settings,
    schedule: Schedule,
    off: set[int],
    past: int,
    away: set[int] = frozenset(),
    changed: set[int] = frozenset(),
) -> list[dict]:
    """The Week grid's two commute rows, each with its start minute for ordering among the windows."""
    c = settings.commute
    if c is None:
        return []
    return [
        {
            "name": "To work" if direction is Direction.TO_WORK else "Home",
            "leg": direction.value,
            "icon": LEG_ICONS[direction],
            "times": leg_times(settings, direction),
            "at": minute_of(c.leaves(direction)),
            "days": c.days,
            "cells": leg_cells(settings, schedule, off, direction, past, away, changed),
        }
        for direction in (Direction.TO_WORK, Direction.HOME)
    ]


def no_commute(settings: Settings, day: int) -> bool:
    """A weekday a commute isn't possible (weekends just have none)."""
    c = settings.commute
    return c is not None and day < 5 and day not in c.days


def leg_target(p: Placement, leg: Leg, commute: Commute | None, icy: bool = False) -> str:
    """What to do on a leg: easy and conversational; no strides on the way to work (a bag), none when the leg's
    forecast is icy, and on the way home only in daylight on a dry, quiet stretch."""
    shower = " Shower at work." if commute is not None and commute.shower and leg.direction is Direction.TO_WORK else ""
    if p.session.sport is Sport.BIKE:
        return f"{leg.minutes} min easy, conversational. Ride it as transport: no efforts in traffic.{shower}"
    if leg.direction is Direction.TO_WORK:
        why = "the pavement may be icy" if icy else "you carry a bag"
        return (
            f"{leg.minutes} min easy, conversational: you can talk in full sentences. No strides on the way in: "
            f"{why}.{shower}"
        )
    if icy:
        return f"{leg.minutes} min easy. No strides: the pavement may be icy."
    return (
        f"{leg.minutes} min easy. In daylight on a dry, quiet stretch you may add 4 × 20 s strides; skip them if "
        "it's dark."
    )


def route(commute: Commute | None, direction: Direction | None = None, settings: Settings | None = None) -> str:
    """ "Home to office, 3.2 km", or "Office to home" on the way back."""
    if commute is None:
        return "Outdoors"
    name = commute.route
    if direction is Direction.HOME and " to " in name:
        a, b = name.split(" to ", 1)
        name = f"{b[:1].upper()}{b[1:]} to {a.lower()}"
        return name
    if commute.km:
        unit = settings.distance_unit.value if settings is not None else "km"
        km = commute.km / 1.609344 if unit == "mi" else commute.km
        return f"{name}, {km:.1f}".removesuffix(".0") + f" {unit}"
    return name


__all__ = ["commute_eligible"]


def sport_word(session: Session) -> str:
    """ "run", "ride"."""
    return "ride" if session.sport is Sport.BIKE else "run"


def lower_reason(reason: str | None) -> str:
    """ "freezing rain forecast for both legs." from the weather change's reason ("…, 8:00–17:15.")."""
    if not reason:
        return "bad weather forecast."
    short = reason.split(", ")[0].rstrip(".") + "."
    return short[:1].lower() + short[1:]


def strides(session: Session) -> bool:
    """A session with strides: they go in the part in a window, where the footing is safe."""
    return "strides" in session.name.lower()


def leg_step_target(p: Placement, leg: Leg, icy: bool = False) -> str:
    """A leg as a workout step's target: easy, and why there are no strides on it."""
    if p.session.sport is Sport.BIKE:
        return "Easy: you can talk in full sentences. Ride it as transport: no efforts in traffic."
    if leg.direction is Direction.TO_WORK:
        why = "the pavement may be icy, and you carry a bag" if icy else "you carry a bag"
        return f"Easy: you can talk in full sentences. No strides: {why}."
    if icy:
        return "Easy. No strides: the pavement may be icy."
    return "Easy. In daylight on a dry, quiet stretch you may add 4 × 20 s strides; skip them if it's dark."
