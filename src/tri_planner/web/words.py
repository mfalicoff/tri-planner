"""Words and small views several pages share: dates, days, durations, sports, phases and error messages."""

from __future__ import annotations

from datetime import date

from .. import (
    form_refill,
)
from ..plan import (
    Week,
    phase_lengths,
)
from ..scheduler import (
    FixedKind,
)
from ..settings import (
    DAY_FULL,
)


def date_span(first: date, last: date) -> str:
    """Dec 21 – Mar 21, or May 17 – 30 within one month."""
    if (first.year, first.month) == (last.year, last.month):
        return f"{first:%b} {first.day} – {last.day}"
    return f"{first:%b} {first.day} – {last:%b} {last.day}"


def phase_rows(weeks: list[Week], today: date) -> list[dict]:
    """Each phase of the season, for the Season timeline and the Settings preview."""
    return [
        {
            "phase": phase,
            "count": count,
            "first": first,
            "last": last,
            "span": date_span(first, last),
            "current": first <= today <= last,
        }
        for phase, count, first, last in phase_lengths(weeks)
    ]


def tick(index: int, total: int) -> float:
    """The middle of week `index` along a `total`-week timeline, in %."""
    return round((index + 0.5) / total * 100, 1)


SPORT_LABELS = {
    "swim": "Swim",
    "bike": "Bike",
    "run": "Run",
    "brick": "Brick",
    "strength": "Strength",
    "other": "Activity",
}


def sport_minutes(schedule) -> list[tuple[str, str, int]]:
    """Planned minutes per sport for the week's summary. A brick is its own entry."""
    totals = {"swim": 0, "bike": 0, "run": 0, "brick": 0, "strength": 0}
    for p in schedule.placements:
        totals[p.session.sport.value] += p.total_minutes
    # An other activity that counts as a sport (a club ride) is part of that sport's week.
    for f in schedule.fixed:
        if f.kind is FixedKind.ACTIVITY and f.sport in totals:
            totals[f.sport] += f.minutes
    return [(sport, SPORT_LABELS[sport], m) for sport, m in totals.items() if m]


def hours_minutes(minutes: int) -> str:
    """As in the design: 2 h 45, 3 h, 40 min."""
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} min"
    return f"{h} h {m:02d}" if m else f"{h} h"


def activity_name(activity) -> str:
    return activity.name or SPORT_LABELS.get(activity.sport, "Activity")


def duration(minutes: int) -> str:
    """90 → "90 min", 180 → "3 h", 135 → "2 h 15"."""
    if minutes < 120:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h" if not rest else f"{hours} h {rest:02d}"


def lower_first(name: str) -> str:
    """ "Technique and drills" → "technique and drills"; "CSS swim" stays."""
    return name[0].lower() + name[1:] if name[:1].isupper() and not name[1:2].isupper() else name


def week_dates(first: date, last: date, this_year: int | None = None, month: str = "%B") -> str:
    """The Week heading's dates: "February 22–28", "March 29 – April 4", with the year when it isn't `this_year`
    ("December 14–20, 2026"), and each end's year when the week crosses New Year ("December 28, 2026 – January 3,
    2027"). ``month`` is how months are written ("%b" for "Feb 22–28")."""
    a, b = first.strftime(month), last.strftime(month)
    if first.year != last.year:
        return f"{a} {first.day}, {first.year} – {b} {last.day}, {last.year}"
    year = f", {first.year}" if this_year is not None and first.year != this_year else ""
    if first.month == last.month:
        return f"{a} {first.day}–{last.day}{year}"
    return f"{a} {first.day} – {b} {last.day}{year}"


def days_name(days: list[int], names: list[str] = DAY_FULL, *, ranges: bool = True) -> str:
    """ "Wednesday to Friday" for days in a row (three or more, unless not ``ranges``), else "Monday, Wednesday and
    Friday"."""
    if ranges and len(days) > 2 and days == list(range(days[0], days[-1] + 1)):
        return f"{names[days[0]]} to {names[days[-1]]}"
    words = [names[d] for d in days]
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


DAY_FULL_NAMES = DAY_FULL


def error_message(e: Exception) -> str:
    """One line for the athlete, in the app's words: the field and what it takes (`form_refill.in_words`)."""
    return form_refill.in_words(e)


def short_error(e: Exception) -> str:
    from urllib.parse import quote

    return quote(error_message(e)[:200])


def join_words(parts: list[str]) -> str:
    """a; a and b; a, b, and c."""
    if len(parts) <= 2:
        return " and ".join(parts)
    return ", ".join(parts[:-1]) + ", and " + parts[-1]
