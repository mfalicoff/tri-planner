"""Saved places (Settings → Facilities and equipment): where a session happens by name, for the pages and the calendar's
location. The athlete's pick for the session this week, else the place that is usual for what it is. Only a label: the
scheduler plans with the facilities' hours and travel. Pure.

The places are `Settings.saved_places` (a name, an address and what each is usual for); the pick for a session this
week is in `WeekEdits.places` and `Session.place`. Days away from home have none.
"""

from __future__ import annotations

from datetime import date

from ..core.settings import FACILITY_LABELS, PlaceUse, SavedPlace, Settings
from .options import day_light
from .sessions import Sport
from .venues import indoor_place, placement_place
from .week_types import Placement, minute_of
from .workouts import brick_run


def use_of(settings: Settings, p: Placement) -> PlaceUse:
    """What a placement is, to find its usual place: at the pool, gym or track, at home, or outdoors."""
    if p.in_open_water:
        return PlaceUse.OPEN_WATER
    there = placement_place(settings, p)
    if there is not None:
        return PlaceUse(there.value)
    if p.session.sport is Sport.STRENGTH or p.indoor:
        return PlaceUse.HOME
    return PlaceUse.RUN if p.session.sport is Sport.RUN else PlaceUse.RIDE


def usual_place(settings: Settings, p: Placement) -> SavedPlace | None:
    """The saved place that is usual for a session like this one; None on a day away and wholly on the commute."""
    if p.away or not p.minutes:
        return None
    use = use_of(settings, p)
    return next((x for x in settings.saved_places if use in x.usual_for), None)


def picked_place(settings: Settings, p: Placement) -> SavedPlace | None:
    """The place the athlete picked for this session. Not on a day away, nor once the weather took it indoors."""
    if p.away or not p.minutes or not p.session.place:
        return None
    if p.indoor and p.weather_change and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return None
    return next((x for x in settings.saved_places if x.id == p.session.place), None)


def saved_place(settings: Settings, p: Placement) -> SavedPlace | None:
    return picked_place(settings, p) or usual_place(settings, p)


def named(settings: Settings, p: Placement, label: str) -> str:
    """``label`` ("Gym", "Outdoors, after sunset: wear lights") with the saved place's name. The usual place at home
    keeps the label, which says more: "Indoor trainer"."""
    found = saved_place(settings, p)
    if found is None or (use_of(settings, p) is PlaceUse.HOME and picked_place(settings, p) is None):
        return label
    if label.startswith("Outdoors"):
        return label.replace("Outdoors", f"Outdoors, {found.name}", 1)
    _, then, rest = label.partition(", then ")  # a brick: "Indoor trainer, then run outdoors"
    return f"{found.name}{then}{rest}"


def place(settings: Settings, p: Placement, monday: date | None = None) -> tuple[str, str]:
    """Where a session happens, and its icon. With the week's ``monday``, a run outdoors in the dark says so:
    "Outdoors, after sunset: wear lights"."""
    sport = p.session.sport
    if sport is Sport.SWIM:
        return ("Open water", "swim") if p.in_open_water else ("Pool", "pool")
    if sport is Sport.STRENGTH:
        return ("Your room" if p.session.swapped_from else "Gym"), "indoor"
    if not p.indoor:
        dark = run_in_the_dark(settings, p, monday) if monday is not None else None
        return (f"Outdoors, {dark}: wear lights" if dark else "Outdoors"), "outdoor"
    if p.away:  # what is there on a day away from home
        return ("Treadmill" if sport is Sport.RUN else "Indoor bike"), "indoor"
    if (there := indoor_place(settings, p)) is not None:  # outside the home training hours, or no home equipment
        return FACILITY_LABELS[there], "indoor"
    if sport is Sport.RUN:
        return ("Treadmill" if settings.home_treadmill else "Indoors"), "indoor"
    ride = "Indoor trainer" if settings.home_trainer else "Indoors"  # a gym's bikes only when ticked: `indoor_place`
    if p.run_outdoors:  # a brick: the ride indoors, the run off the bike outdoors
        return f"{ride}, then run outdoors", "indoor"
    return ride, "indoor"


def run_in_the_dark(settings: Settings, p: Placement, monday: date) -> str | None:
    """ "after sunset", "before sunrise" or "in the dark" when a run, or a brick's run off the bike, is outdoors in
    the dark at home (`options.day_light`); None otherwise, and on a day away, whose daylight isn't home's."""
    if p.away or not p.minutes or p.session.sport not in (Sport.RUN, Sport.BRICK):
        return None
    if p.indoor and not p.run_outdoors:
        return None
    light = day_light(settings, monday, p.day)
    if light is None:
        return None
    end = minute_of(p.start) + p.minutes
    start = end - brick_run(p.minutes) if p.session.sport is Sport.BRICK else minute_of(p.start)
    rise, set_ = light
    if rise == set_:
        return "in the dark"
    if start < rise:
        return "before sunrise"
    if end > set_:
        return "after sunset"
    return None
