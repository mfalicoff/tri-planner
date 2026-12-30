"""Times and lengths of time in words, for every page and message. Pure."""

from __future__ import annotations

from datetime import time


def format_clock(t: time) -> str:
    """6:00, 13:30."""
    return f"{t.hour}:{t.minute:02d}"


def duration(minutes: int) -> str:
    """As the cards show it: 40 min, 3 h, 2 h 15."""
    if minutes < 120:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d}" if m else f"{h} h"


def hours_minutes(minutes: int) -> str:
    """As in the design: 2 h 45, 3 h, 40 min."""
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} min"
    return f"{h} h {m:02d}" if m else f"{h} h"
