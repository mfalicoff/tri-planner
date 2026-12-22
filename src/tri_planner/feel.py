"""How a done session felt: the athlete's effort out of 10 and a short note, on a synced activity or a log by hand.

A log keeps its own (`store.SessionLog`). A synced activity's is stored by activity (`Store.save_feel`), not by
session, so a later sync or a re-plan can't lose it and it moves with the activity when that is linked to another
session. `feels` reads them for the activities that count, and carries over what was said about the same training
under another record: a second recording of it, or the log by hand the activity replaced.

An effort given on the watch at the end of the workout is in the activity's FIT file (`load.watch_effort`) and stands
until the athlete types another in the app; taking theirs back leaves the watch's.

The effort scores an activity only when nothing measured does (`load.activity_stress`). The note is private: shown
on the session's and the activity's page and in the data export, never logged nor sent anywhere.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta, tzinfo

from .macrofactor import IMPORTED, without_duplicates
from .matching import BRICK_SPORTS, Result, is_multisport, kept_logs, local_day, log_day, same_training
from .plan import Sport
from .store import Activity, Feel, SessionLog, Store

NOTE_LENGTH = 280
NO_FEEL = Feel()

Key = tuple[str, str]


def _key(activity: Activity) -> Key:
    return activity.source, activity.source_id


def read_note(text: str) -> str | None:
    """The note as typed, without control characters or space around it; None when empty. Refuses one too long."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n")
    note = "".join(c for c in lines if c == "\n" or unicodedata.category(c) not in ("Cc", "Cs")).strip()
    if len(note) > NOTE_LENGTH:
        raise ValueError(f"A note has at most {NOTE_LENGTH} characters.")
    return note or None


def read_effort(text: str) -> int | None:
    """The effort picked, 1 to 10; None when none was."""
    text = text.strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= 10):
        raise ValueError("An effort is 1 to 10.")
    return int(text)


def feels(
    store: Store,
    activities: Sequence[Activity],
    tz: tzinfo,
    logs: list[SessionLog] | None = None,
    links: dict[Key, tuple[date, str]] | None = None,
) -> dict[Key, Feel]:
    """How each of ``activities`` (each piece of training once, whole days) felt, for those the athlete said: what
    they typed first, else the effort they gave on the watch. ``logs`` and ``links`` are the store's, for a caller that
    has read them."""
    if not activities:
        return {}
    logs = store.logs() if logs is None else logs
    links = store.links() if links is None else links
    kept = {_key(a) for a in activities}
    found: dict[Key, Feel] = {}
    watch: dict[Key, int] = {}
    others = []
    days = [a.start.astimezone(UTC).date() for a in activities]
    for activity, feel, rated in store.feels(min(days) - timedelta(days=1), max(days) + timedelta(days=1)):
        if _key(activity) not in kept:
            others.append((activity, feel, rated))
            continue
        if feel is not None:
            found[_key(activity)] = feel
        if rated is not None:
            watch[_key(activity)] = rated
    for activity, feel, rated in others:
        twin = next((a for a in activities if _twins(a, activity, tz)), None)
        if twin is None:
            continue
        if feel:
            found.setdefault(_key(twin), feel)
        if rated is not None:
            watch.setdefault(_key(twin), rated)
    for key, feel in _from_logs(logs, links, activities, tz):
        found.setdefault(key, feel)
    for key, rated in watch.items():
        typed = found.get(key, NO_FEEL)
        found[key] = Feel(rated if typed.effort is None else typed.effort, typed.note, rated)
    return {key: feel for key, feel in found.items() if feel}


def feel_of(store: Store, activity: Activity, tz: tzinfo) -> Feel:
    """How one activity felt (`feels`)."""
    day = local_day(activity, tz)
    that_day = without_duplicates(store.activities_done(day, day, tz), tz)
    if _key(activity) not in {_key(a) for a in that_day}:  # a second recording, opened by its own address
        that_day = [activity]
    return feels(store, that_day, tz).get(_key(activity), NO_FEEL)


def _twins(a: Activity, b: Activity, tz: tzinfo) -> bool:
    """Two records of the same training: recordings that overlap, or a strength workout and its import (which has no
    real start time)."""
    if same_training(a, b):
        return True
    imported = (a.source in IMPORTED) != (b.source in IMPORTED)
    return imported and a.sport == b.sport == "strength" and local_day(a, tz) == local_day(b, tz)


def _from_logs(
    logs: list[SessionLog], links: dict[Key, tuple[date, str]], activities: Sequence[Activity], tz: tzinfo
) -> Iterable[tuple[Key, Feel]]:
    """What the athlete said in a log by hand that synced activities replaced, for the activities that did: those
    linked to its session, else the one of its sport that day nearest its start (a brick's ride and its run)."""
    logs = [log for log in logs if log.done and Feel(log.effort, log.note)]
    if not logs:
        return
    standing = {
        (log.monday, log.session_id) for log in kept_logs(logs, list(activities), tz, linked=set(links.values()))
    }
    for log in logs:
        session = (log.monday, log.session_id)
        if session in standing:
            continue
        mine = [a for a in activities if links.get(_key(a)) == session]
        if session not in links.values():
            free = [a for a in activities if _key(a) not in links and local_day(a, tz) == log_day(log, tz)]
            mine = _replaced_by(log, free)
        for a in mine:
            yield _key(a), Feel(log.effort, log.note)


def _replaced_by(log: SessionLog, activities: list[Activity]) -> list[Activity]:
    def nearest(found: list[Activity]) -> list[Activity]:
        return [min(found, key=lambda a: abs((a.start - log.start).total_seconds()))] if found else []

    if log.sport != Sport.BRICK.value:
        return nearest([a for a in activities if a.sport == log.sport])
    whole = nearest([a for a in activities if is_multisport(a)])
    return whole or [a for sport in BRICK_SPORTS for a in nearest([x for x in activities if x.sport == sport])]


def session_feel(result: Result, felt: dict[Key, Feel]) -> Feel:
    """How a done session felt: its log's, or its activities'. Several (a brick's ride and run) are saved together;
    where they differ, the effort is their average by time and the notes follow each other."""
    if result.log is not None:
        return Feel(result.log.effort, result.log.note)
    said = [(a, felt[_key(a)]) for a in result.activities if _key(a) in felt]
    notes = list(dict.fromkeys(f.note for _, f in said if f.note))
    return Feel(
        _average([(a.duration_s, f.effort) for a, f in said if f.effort is not None]),
        "\n".join(notes) or None,
        _average([(a.duration_s, f.watch) for a, f in said if f.watch is not None]),
    )


def _average(rated: list[tuple[float, int]]) -> int | None:
    seconds = sum(s for s, _ in rated)
    if not seconds:
        return max((e for _, e in rated), default=None)
    return round(sum(s * e for s, e in rated) / seconds)


def typed(feel: Feel, watch: int | None) -> Feel:
    """What to store of ``feel``: the watch's own effort isn't the athlete's typing, so it stays the watch's."""
    return Feel(None if feel.effort == watch else feel.effort, feel.note)


def save(store: Store, activities: Iterable[Activity], feel: Feel, now: datetime) -> None:
    for a in activities:
        store.save_feel(a.source, a.source_id, feel, now=now)
