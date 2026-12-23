"""Saved places (Settings → Facilities and equipment): where a session happens by name, for the pages and the calendar's
location. The athlete's pick for the session this week, else the place that is usual for what it is. Only a label: the
scheduler plans with the facilities' hours and travel. Pure."""

from __future__ import annotations

from .scheduler import Placement, placement_place
from .sessions import Sport
from .settings import PlaceUse, SavedPlace, Settings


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
