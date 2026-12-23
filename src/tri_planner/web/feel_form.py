"""The How it felt form (`templates/_feel.html`): reading it, and saving it with the activities it is about."""

from __future__ import annotations

from collections.abc import Iterable

from ..core.settings import FieldError
from ..planning.activity import Activity
from ..replanning.service import adapt_after_log
from ..storage.store import Feel
from ..training.feel import feel_of, read_effort, read_note, save, typed
from .site import Site


def read_feel(form) -> Feel:
    """The effort and note posted: nothing when Remove was pressed, no effort when it goes back to the watch's. Refuses
    either with the field's name."""
    if form.get("remove"):
        return Feel()
    try:  # "Use your watch's 6" leaves the effort to the watch, and keeps the note
        effort = None if form.get("watch") else read_effort(str(form.get("effort") or ""))
    except ValueError as e:
        raise FieldError(str(e), "effort") from e
    try:
        return Feel(effort, read_note(str(form.get("note") or "")))
    except ValueError as e:
        raise FieldError(str(e), "note") from e


def save_feel(site: Site, activities: Iterable[Activity], feel: Feel, shown: Feel) -> None:
    """Save it with each activity; ``shown`` is how they felt until now: an effort that was the watch's or the plan's,
    left as it was, isn't stored as typed.

    A changed effort can change the load of an activity nothing measured, so the rules that change the plan run again
    then, as after a log."""
    activities = list(activities)
    tz = site.store.settings().zone()
    before = [feel_of(site.store, a, tz).effort for a in activities]
    save(site.store, activities, typed(feel, shown), site.now())
    if before != [feel_of(site.store, a, tz).effort for a in activities]:
        adapt_after_log(site.store, site.today(), site.now())
