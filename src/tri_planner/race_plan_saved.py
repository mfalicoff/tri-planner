"""What the athlete saved on the race-day plan (`race_plan.py`): the start time, the lists they changed and what is
ticked.

It is one value of the store's ``state`` table, so the export and a reset cover it. The start time and the ticks are
one race's; the athlete's lists stay for the next one.
"""

from __future__ import annotations

from datetime import date, time

from pydantic import BaseModel, Field, ValidationError

from .store import Store

STATE_KEY = "race_plan"


class Saved(BaseModel):
    race: date | None = None  # the race the start time and the ticks are for
    start: time | None = None
    lists: dict[str, list[str]] = Field(default_factory=dict)  # only the sections the athlete changed
    ticked: list[str] = Field(default_factory=list)  # `race_plan.tick_key` of each item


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
