"""Away from home on the Week page: the editor, setting and removing a trip, its clocks and its words."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, available_timezones

from ..core.settings import DAY_NAMES, FieldError, Settings, Window
from ..core.wording import format_clock
from ..planning.planner import (
    AWAY_LABELS,
    Away,
    AwayThing,
    Keep,
    Occurrence,
    PreTripDay,
    WeekEdits,
    occurrences_for,
)
from ..planning.scheduler import (
    Schedule,
)
from .windows_form import _undo_day_windows, set_day_windows
from .words import DAY_FULL_NAMES


def _pre_trip_day(edits: WeekEdits, day: int) -> PreTripDay:
    """The day as it is now this week, to put back when a trip that takes it over ends."""
    windows = edits.windows.get(day)
    return PreTripDay(
        windows=list(windows) if windows is not None else None,
        blocked=[b for b in edits.blocked if b.weekday == day],
        replaced_blocked=edits.replaced_blocked.get(day),
        commute_kept=day in edits.commute_kept,
    )


def _restore_day(edits: WeekEdits, day: int) -> None:
    """The day as it was just before the trip (`WeekEdits.before_away`): its windows for the week, blocked time and
    kept commute. A trip saved before days were kept gives the usual day back."""
    before = edits.before_away.pop(day, None)
    if before is None:
        _undo_day_windows(edits, day)
        return
    edits.blocked = [b for b in edits.blocked if b.weekday != day] + before.blocked
    if before.windows is None:
        edits.windows.pop(day, None)
    else:
        edits.windows[day] = before.windows
    if before.replaced_blocked is None:
        edits.replaced_blocked.pop(day, None)
    else:
        edits.replaced_blocked[day] = before.replaced_blocked
    edits.commute_kept = sorted({d for d in edits.commute_kept if d != day} | ({day} if before.commute_kept else set()))


def remove_away(edits: WeekEdits, day: int) -> Away | None:
    """No longer away on the days of the away that holds ``day``: each comes back as it was just before the trip,
    with a change to its windows made for this week. The away removed, or None."""
    away = edits.away_on(day)
    if away is None:
        return None
    edits.away = [a for a in edits.away if a is not away]
    for d in away.days:
        _restore_day(edits, d)
    if away.dropped and edits.activities is not None:
        # The other activities the trip took off come back (unless the athlete put them back already).
        back = [o for o in away.dropped if not any(o.same_time(c) for c in edits.activities)]
        edits.activities = [*edits.activities, *back]
    if not edits.away:
        edits.unswapped = []
    return away


def set_away(
    settings: Settings, edits: WeekEdits, day: int, form: dict, first_open: int, schedule: Schedule | None = None
) -> None:
    """Days away from home this week, from the day editor's Away section.

    ``away`` on: the days ``from`` to ``to`` (a range that holds ``day``), what's there (``there_<thing>``) and the
    editor's windows (as `set_day_windows` reads them), which every away day gets; blocked time is kept per day,
    except the editor's own day's. Off: the away holding ``day`` ends. Either way, an away that overlaps the new
    days ends first, and its days go back to their usual windows.

    The trip keeps where each session of ``schedule`` (the week as stored) was before it, for Undo; a trip that
    replaces one keeps the earlier trip's record, from before either.
    """
    if not first_open <= day <= 6:
        raise ValueError("no such day")
    replaced = [remove_away(edits, day)]
    if not form.get("away"):
        return
    start, end = int(str(form.get("from", day))), int(str(form.get("to", day)))
    if not first_open <= start <= day <= end <= 6:
        raise ValueError("the days away hold the day and are not over yet")
    for d in range(start, end + 1):
        replaced.append(remove_away(edits, d))
    there = [t for t in AwayThing if form.get(f"there_{t.value}")]
    earlier = next((a.placed_before for a in replaced if a is not None and a.placed_before), None)
    if earlier is None and schedule is not None:
        earlier = [Keep.of(p) for p in schedule.placements]
    zone = str(form.get("timezone") or "").strip() or None
    if zone is not None and zone not in available_timezones():
        raise FieldError("Pick a time zone from the list, or Same as home.", "timezone")
    away = Away(days=list(range(start, end + 1)), there=there, placed_before=earlier or [], timezone=zone)
    # Other activities happen at home: those on the days away are off this week unless the athlete keeps them.
    current = occurrences_for(settings, edits)
    away.dropped = [o for o in current if o.weekday in away.days and not form.get(keep_name(o))]
    if away.dropped:
        edits.activities = [o for o in current if not any(o.same_time(d) for d in away.dropped)]
    own = {k: v for k, v in form.items() if not k.startswith("b_")}
    for d in away.days:
        edits.before_away[d] = _pre_trip_day(edits, d)
        set_day_windows(settings, edits, d, form if d == day else own)
    edits.away.append(away)
    edits.away.sort(key=lambda a: a.days[0])


def keep_name(o: Occurrence) -> str:
    """The Away section's field that keeps an other activity on the trip: "keep_climbing_1_1830"."""
    return f"keep_{o.activity}_{o.weekday}_{o.start.strftime('%H%M')}"


def away_editor(
    settings: Settings, edits: WeekEdits, day: int, first_open: int, asked: bool, week_start: date | None = None
) -> dict | None:
    """The day editor's Away section: shown on a day away, or when the day's menu asked for it (Away from home…).
    Its other activities are the week's from ``first_open`` on, each kept on the trip or not (a new trip keeps
    none); only those on the days chosen show."""
    away = edits.away_on(day)
    if away is None and not asked:
        return None
    days = away.days if away is not None else [day]
    dropped = away.dropped if away is not None else []
    current = occurrences_for(settings, edits)
    activities = []
    for o in sorted([*current, *dropped], key=lambda o: (o.weekday, o.start)):
        a = settings.activity(o.activity)
        if a is None or o.weekday < first_open:
            continue
        kept = away is not None and o.weekday in away.days and not any(o.same_time(d) for d in dropped)
        activities.append(
            {
                "name": a.name,
                "when": f"{DAY_NAMES[o.weekday]} {format_clock(o.start)}",
                "day": o.weekday,
                "field": keep_name(o),
                "kept": kept,
                "shown": days[0] <= o.weekday <= days[-1],
            }
        )
    return {
        "activities": activities,
        "from": days[0],
        "to": days[-1],
        "starts": list(range(first_open, day + 1)),
        "ends": list(range(day, 7)),
        "there": set(away.there) if away is not None else set(),
        "things": list(AWAY_LABELS.items()),
        "group": away_days_name(days, short=True),
        "days_name": away_days_name(days),
        "timezone": away.timezone if away is not None and away.timezone else "",
        "zones": trip_zones(settings.zone(), monday_noon(week_start, days[0])),
    }


def monday_noon(week_start: date | None, day: int) -> datetime | None:
    return datetime.combine(week_start + timedelta(days=day), time(12)) if week_start is not None else None


def zone_words(name: str, at: datetime | None) -> str:
    """A time zone for the trip editor and the Week page: "New York (UTC−5)", from its IANA name and its offset at
    ``at`` (noon on the trip's first day, naive: read in each zone)."""
    city = name.rsplit("/", 1)[-1].replace("_", " ")
    zone = ZoneInfo(name)
    offset = (at or datetime.now()).replace(tzinfo=zone).utcoffset() or timedelta(0)
    return f"{city} ({_utc_words(offset)})"


def _utc_words(offset: timedelta) -> str:
    minutes = int(offset.total_seconds() // 60)
    if not minutes:
        return "UTC"
    sign = "+" if minutes > 0 else "−"
    h, m = divmod(abs(minutes), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def _apart_words(minutes: int) -> str:
    """ "1 h ahead of home", "5 h 30 behind home", "home's time"."""
    if not minutes:
        return "home's time"
    h, m = divmod(abs(minutes), 60)
    size = f"{h} h" + (f" {m:02d}" if m else "") if h else f"{m} min"
    return f"{size} {'ahead of' if minutes > 0 else 'behind'} home"


def trip_zones(home: tzinfo, at: datetime | None) -> list[tuple[str, str]]:
    """The trip editor's time zones, (value, words), by city: "New York (UTC−5), 1 h ahead of home". Home's clock
    first, as ""."""
    when = at or datetime.now()
    home_offset = when.replace(tzinfo=home).utcoffset() or timedelta(0)
    out = []
    for name in sorted(available_timezones(), key=lambda n: n.rsplit("/", 1)[-1]):
        if "/" not in name or name.startswith(("Etc/", "SystemV/", "US/", "Canada/", "Brazil/", "Chile/", "Mexico/")):
            continue
        offset = when.replace(tzinfo=ZoneInfo(name)).utcoffset() or timedelta(0)
        apart = int((offset - home_offset).total_seconds() // 60)
        out.append((name, f"{zone_words(name, when)}, {_apart_words(apart)}"))
    return [("", "Same as home"), *out]


AWAY_ICONS = {
    "run_outdoors": "outdoor",
    "treadmill": "indoor",
    "gym": "indoor",
    "pool": "pool",
    "indoor_bike": "indoor",
    "bike": "bike",
}


def away_days_name(days: list[int], *, short: bool = False) -> str:
    """ "Wednesday to Friday", "Wednesday", or with ``short`` "Wed to Fri"."""
    names = DAY_NAMES if short else DAY_FULL_NAMES
    first, last = names[days[0]], names[days[-1]]
    return first if first == last else f"{first} to {last}"


def away_there(away: Away) -> str:
    """ "Running outdoors, treadmill", or "Nothing" when nothing is there."""
    words = [AWAY_LABELS[t] for t in away.there]
    if not words:
        return "Nothing to train with"
    return ", ".join(words[:1] + [w.lower() for w in words[1:]])


def _windows_text(windows: list[Window]) -> str:
    return ", ".join(f"{w.name} {w}" for w in windows) or "no windows"


def away_line(edits: WeekEdits, windows: list[list[Window]], day: int) -> str:
    """The phone day's line on a day away: "Away: running outdoors, treadmill. Hotel is 6:00–7:00 this week.", with
    the trip's clock when it has one ("Hotel is 6:00–7:00 New York time this week.")."""
    away = edits.away_on(day)
    if away is None:
        return ""
    there = away_there(away)
    there = there[:1].lower() + there[1:]
    ws = windows[day]
    if not ws:
        return f"Away: {there}. No window this week."
    clock = f" {zone_city(away.timezone)} time" if away.timezone else ""
    times = ", ".join(f"{w.name} is {w}{clock}" for w in ws)
    return f"Away: {there}. {times} this week."


def zone_city(name: str) -> str:
    """ "New York" for "America/New_York"."""
    return name.rsplit("/", 1)[-1].replace("_", " ")


def trip_clocks(settings: Settings, edits: WeekEdits, week_start: date) -> str:
    """The Week page's line for days away in another time zone: "Wed to Fri in New York time (UTC−5)", "" without
    one."""
    parts = []
    home = settings.zone()
    for a in edits.away:
        if a.timezone and set(a.days) & edits.elsewhere(home, week_start):
            noon = monday_noon(week_start, a.days[0])
            words = zone_words(a.timezone, noon)
            city, utc = words.split(" (", 1)
            parts.append(f"{away_days_name(a.days, short=True)} in {city} time ({utc}")
    return "; ".join(parts)


def _away_undo_words(edits: WeekEdits, away: Away) -> str:
    """What Undo of a trip brings back: the usual days, or the days as they were before it when the athlete had
    changed a day's windows for this week ("with the windows you changed for Thursday")."""
    changed = [DAY_FULL_NAMES[d] for d in away.days if (b := edits.before_away.get(d)) and b.windows is not None]
    if not changed:
        return "Undo brings back your usual days and what they changed."
    names = changed[0] if len(changed) == 1 else f"{', '.join(changed[:-1])} and {changed[-1]}"
    return f"Undo brings back the days as they were before, with the windows you changed for {names}."


def no_window_days(settings: Settings, edits: WeekEdits, away: Away) -> list[int]:
    """The trip's days left with no window: no time to train on them, whatever is there."""
    return [d for d in away.days if not edits.windows.get(d, settings.windows(d))]
