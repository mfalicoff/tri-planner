"""The race-day plan's own data: the start time, the transition steps and the equipment checklist the athlete edits,
and what is ticked off (the page itself is `web/race_view.py`).

It is one value of the store's ``state`` table, so the export and a reset cover it. The start time and the ticks are
one race's; the athlete's lists stay for the next one. The lists suggested here are common practice, not a race's
rules: the page says to check those.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError

from .nutrition import LOADING_DAYS
from .races import Leg, RaceType
from .sessions import Sport, monday_of

if TYPE_CHECKING:
    from .store import Store

STATE_KEY = "race_plan"
MOST_ITEMS = 40
LONGEST_ITEM = 120

# The two lists of the page the athlete edits.
TRANSITIONS, CHECKLIST = "transitions", "checklist"
PARTS = (TRANSITIONS, CHECKLIST)


class Saved(BaseModel):
    race: date | None = None  # the race the start time and the ticks are for
    start: time | None = None
    lists: dict[str, list[str]] = Field(default_factory=dict)  # only the sections the athlete changed
    ticked: list[str] = Field(default_factory=list)  # `tick_key` of each item


def load(store: Store, race: date) -> Saved:
    """What is saved for the race on ``race``: another race's start time and ticks don't count."""
    try:
        saved = Saved.model_validate_json(store.state(STATE_KEY) or "{}")
    except ValidationError:
        saved = Saved()
    if saved.race != race:
        saved = Saved(race=race, lists=saved.lists)
    return saved


def save(store: Store, saved: Saved) -> None:
    store.set_state(STATE_KEY, saved.model_dump_json())


def opens_on(race: date) -> date:
    """The page opens on race week's Monday, or the day before carbohydrate loading starts when that is earlier (a
    race on a Monday or Tuesday)."""
    return min(monday_of(race), race - timedelta(days=LOADING_DAYS + 1))


def is_open(race: date, today: date) -> bool:
    """Whether Season and Today link to the page: from the day it opens to race day."""
    return opens_on(race) <= today <= race


# The lists


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    suggested: tuple[str, ...]
    items: tuple[str, ...]  # the athlete's own, or the suggested ones


_LEAVE = {
    Sport.SWIM: ("Goggles and cap off, wetsuit down to the waist on the way to your place",),
    Sport.BIKE: (
        "Get off before the dismount line and walk or run the bike in",
        "Rack the bike, then take the helmet off",
    ),
    Sport.RUN: ("Running shoes off",),
}
_ENTER = {
    Sport.SWIM: ("Goggles and cap on",),
    Sport.BIKE: (
        "Helmet on and fastened before you touch the bike",
        "Glasses and bike shoes on, race number if it is needed on the bike",
        "Walk or run the bike to the mount line and get on after it",
    ),
    Sport.RUN: (
        "Running shoes on, race number to the front",
        "Take your gels and cap, and put them on as you go",
    ),
}
_GEAR = {
    Sport.SWIM: (
        "Swim",
        ("Tri suit or swimsuit", "Goggles, and a spare pair", "Swim cap", "Wetsuit, if the race allows it"),
    ),
    Sport.BIKE: (
        "Bike",
        (
            "Bike, with brakes, gears and tyres checked",
            "Helmet",
            "Bike shoes",
            "Sunglasses",
            "Bottles and food for the ride",
            "Spare tube, tyre levers, and a pump or CO2",
        ),
    ),
    Sport.RUN: ("Run", ("Running shoes and socks", "Race belt and number", "Cap or visor", "Gels for the run")),
}
_EVERY_RACE = (
    "Photo ID and race entry",
    "Timing chip",
    "Watch and bike computer, charged",
    "Race-morning meal and drink",
    "Sunscreen",
    "Dry clothes for after",
)


def _section(saved: Saved, key: str, title: str, suggested: Sequence[str]) -> Section:
    return Section(key, title, tuple(suggested), tuple(saved.lists.get(key, suggested)))


def transitions(race: RaceType, saved: Saved) -> list[Section]:
    """A section for each transition of the race, from the sport before it to the one after; none without any."""
    found = []
    for before, leg, after in zip(race.legs, race.legs[1:], race.legs[2:], strict=False):
        if leg.sport is None and before.sport is not None and after.sport is not None:
            title = f"{leg.name}: {before.name.lower()} to {after.name.lower()}"
            suggested = (*_LEAVE.get(before.sport, ()), *_ENTER.get(after.sport, ()))
            found.append(_section(saved, leg.name.lower(), title, suggested))
    return found


def checklist(race: RaceType, saved: Saved) -> list[Section]:
    """The equipment for each sport of the race, and for the day."""
    gear = [_section(saved, s.value, *_GEAR[s]) for s in race.sports if s in _GEAR]
    return [*gear, _section(saved, "day", "The day", _EVERY_RACE)]


def sections(part: str, race: RaceType, saved: Saved) -> list[Section]:
    return transitions(race, saved) if part == TRANSITIONS else checklist(race, saved)


def tick_key(section: str, item: str) -> str:
    return f"{section}:{item}"


class ListError(ValueError):
    """A list that is too long to keep."""


def items_of(text: str) -> list[str]:
    """A list as typed, one item a line: empty lines and repeats left out."""
    items = list(dict.fromkeys(" ".join(line.split()) for line in text.splitlines() if line.strip()))
    if len(items) > MOST_ITEMS:
        raise ListError(f"Keep each list to {MOST_ITEMS} lines.")
    if any(len(item) > LONGEST_ITEM for item in items):
        raise ListError(f"Keep each line to {LONGEST_ITEM} characters.")
    return items


def with_lists(saved: Saved, shown: Sequence[Section], typed: dict[str, list[str]]) -> Saved:
    """``saved`` with the sections typed; one left as suggested isn't kept, and a tick goes with its item."""
    lists = dict(saved.lists)
    for section in shown:
        items = typed.get(section.key, list(section.items))
        if items == list(section.suggested):
            lists.pop(section.key, None)
        else:
            lists[section.key] = items
    gone = {tick_key(s.key, i) for s in shown for i in s.items if i not in typed.get(s.key, s.items)}
    return saved.model_copy(update={"lists": lists, "ticked": [t for t in saved.ticked if t not in gone]})


# The clock


def clock(start: time, seconds: float) -> str:
    """The clock time ``seconds`` after the start, to the minute: "9:41", "23:30 the day before"."""
    minutes = start.hour * 60 + start.minute + round(seconds / 60)
    days, minutes = divmod(minutes, 24 * 60)
    text = f"{minutes // 60}:{minutes % 60:02d}"
    return text + {0: "", -1: " the day before"}.get(days, " the next day")


def leg_clocks(legs: Sequence[tuple[Leg, int]], start: time | None) -> list[tuple[str, str]]:
    """When each leg starts and ends, from the start time; empty strings without one."""
    out, passed = [], 0
    for _, seconds in legs:
        out.append((clock(start, passed), clock(start, passed + seconds)) if start else ("", ""))
        passed += seconds
    return out
