"""An event of a calendar the athlete reads into the plan, as plain values: what `ics.py` reads from a file, the store
keeps and `calendars.py` makes an activity, blocked time or a day off. Pure.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Occurrence:
    """One event, or one occurrence of a repeating one. ``occurrence`` is its original start (RECURRENCE-ID: UTC with
    a time zone, else as written; empty for an event that doesn't repeat), which stays the same when it is moved.
    ``start`` and ``end`` are ISO: UTC, a wall-clock time without a zone (the same clock wherever the athlete is), or
    for an all-day event dates, the end not included."""

    uid: str
    occurrence: str
    start: str
    end: str
    title: str
    all_day: bool = False
    free: bool = False
    repeats: bool = False
