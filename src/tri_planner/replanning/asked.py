"""What was asked for through an agent (`proposals.py`): the names of those changes, so their rows on the Week page say
so. A name is what its Undo goes by: ``priority-2027-02-22`` (`adaptation.priority_row`), an applied draft's id, an
added session's (`added_name`) or a break's.
"""

from __future__ import annotations

import json
from datetime import date

from ..planning.added import Added
from ..storage.store import Store

STATE = "asked_through_agent"
# The latest ones are kept: a row is only shown on its own weeks.
MOST = 200
WORDS = "Asked for through an agent."


def names(store: Store) -> list[str]:
    return json.loads(store.state(STATE) or "[]")


def mark(store: Store, name: str) -> None:
    store.set_state(STATE, json.dumps([*(n for n in names(store) if n != name), name][-MOST:]))


def forget(store: Store, name: str) -> None:
    """The change is gone: another made later under the same name isn't the agent's."""
    kept = names(store)
    if name in kept:
        store.set_state(STATE, json.dumps([n for n in kept if n != name]) if len(kept) > 1 else None)


def say(why: str | None, asked: bool) -> str:
    """A row's reason, with who asked at its end."""
    return " ".join(x for x in (why, WORDS if asked else "") if x)


def added_name(monday: date, a: Added) -> str:
    """An added session's name: its id is only the week's own, and given again once it is gone (`added.new_id`), so what
    it is goes with it."""
    return f"added-{monday.isoformat()}-{a.id}-{a.weekday}-{a.start:%H:%M}-{a.minutes}-{a.name}"
