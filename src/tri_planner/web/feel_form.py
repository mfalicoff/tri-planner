"""The How it felt form (`templates/_feel.html`): reading it, and saving it with the activities it is about."""

from __future__ import annotations

from collections.abc import Iterable

from ..feel import feel_of, read_effort, read_note, save
from ..service import adapt_after_log
from ..settings import FieldError
from ..store import Activity, Feel
from .site import Site


def read_feel(form) -> Feel:
    """The effort and note posted; nothing when Remove was pressed. Refuses either with the field's name."""
    if form.get("remove"):
        return Feel()
    try:
        effort = read_effort(str(form.get("effort") or ""))
    except ValueError as e:
        raise FieldError(str(e), "effort") from e
    try:
        return Feel(effort, read_note(str(form.get("note") or "")))
    except ValueError as e:
        raise FieldError(str(e), "note") from e


def save_feel(site: Site, activities: Iterable[Activity], feel: Feel) -> None:
    """Save it with each activity. A changed effort can change the load of one nothing measured, so the rules that
    change the plan run again then, as after a log."""
    activities = list(activities)
    tz = site.store.settings().zone()
    changed = any(feel_of(site.store, a, tz).effort != feel.effort for a in activities)
    save(site.store, activities, feel, site.now())
    if changed:
        adapt_after_log(site.store, site.today(), site.now())
