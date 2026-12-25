"""The races on the way to the main one (`Settings.tune_ups`) as Settings and Season show them, and reading them from
the Settings form. In miles a distance is shown to 2 decimals: one left as shown keeps the km it is stored at
(`_read`), so a save that changes nothing changes no race."""

from __future__ import annotations

from datetime import date, timedelta

from ..core.settings import SPORTS, TUNE_UP_TYPES, FieldError, RacePriority, Settings, TuneUpRace, parse_clock
from ..planning import tune_ups
from ..planning.plan import season
from ..planning.races import KM_PER_MILE, format_goal, parse_goal
from ..planning.sessions import Week, monday_of
from .words import tick

# What each priority does, as the form's choices.
PRIORITIES = {
    "B": "B: lighter days before and after",
    "C": "C: train through it",
}


def _day(day: date) -> str:
    return f"{day:%a, %b} {day.day}"


def plan_words(settings: Settings, race: TuneUpRace) -> str:
    """What the plan does for a race it counts."""
    if race.priority is RacePriority.C:
        return "Trained through: it takes the place of that week's hard or long session."
    before, after = tune_ups.around(settings, race)
    first, last = race.day - timedelta(days=before), race.day + timedelta(days=after)
    return f"Lighter days from {_day(first)} to {_day(last)}, {before} before it and {after} after."


def tune_up_rows(settings: Settings, weeks: list[Week] | None = None) -> list[dict]:
    """Each race on the way: its date, distances, expected time and priority, what the plan does for it, what is wrong
    with its date, and where it sits on Season's timeline (None when the plan doesn't count it)."""
    if not settings.tune_ups:
        return []
    weeks = weeks or season(settings)
    rows = []
    for race in settings.tune_ups:
        out = tune_ups.left_out(settings, race)
        index = (monday_of(race.day) - weeks[0].start).days // 7
        took = format_goal(tune_ups.minutes(settings, race) * 60, short=True)
        about = "" if race.minutes else "about "
        rows.append(
            {
                "race": race,
                "id": race.id,
                "name": race.name,
                "priority": race.priority.value,
                "date": _day(race.day),
                "what": f"{tune_ups.distances(race, settings.miles)} · {about}{took}",
                "plan": plan_words(settings, race) if out is None else "",
                "warnings": [out] if out else tune_ups.warnings(settings, race, weeks),
                "at": tick(index, len(weeks)) if out is None else None,
                "km": {s: _shown(settings, race, s) for s in SPORTS},
                "time": format_goal(race.minutes * 60, short=True) if race.minutes else "",
            }
        )
    return rows


def _shown(settings: Settings, race: TuneUpRace, sport: str) -> str:
    km = race.legs_km.get(sport)
    return "" if km is None else f"{round(km / KM_PER_MILE, 2) if settings.miles else km:g}"


def tune_ups_from_form(current: Settings, dated: Settings, form, today: date) -> list[TuneUpRace]:
    """The races on the way (``tune_0_name``...), then a new one if named (``tune_new_name``). A form without them keeps
    the current ones. One added or changed has to be on a day the plan can hold, by ``dated``, the settings with the
    main race's date as it is being saved."""
    if "tunes_shown" not in form:
        return current.tune_ups
    before = {r.id: r for r in current.tune_ups}
    rows = []
    while f"tune_{len(rows)}_id" in form:
        rows.append(f"tune_{len(rows)}")
    found: list[TuneUpRace] = []
    for p in [*rows, "tune_new"]:
        name = str(form.get(f"{p}_name") or "").strip()
        day = str(form.get(f"{p}_date") or "").strip()
        if f"{p}_delete" in form or (p == "tune_new" and not name and not day):
            continue
        race = _read(current, form, p, name, day)
        old = before.get(race.id)
        if race != old and (why := tune_ups.check_new(dated, race, today)):
            raise FieldError(why, f"{p}_date")
        if (same := next((r for r in found if r.day == race.day), None)) is not None:
            raise FieldError(f"{same.name} is on that day already.", f"{p}_date")
        found.append(race)
    return sorted(found, key=lambda r: r.day)


def _read(current: Settings, form, p: str, name: str, day: str) -> TuneUpRace:
    if not name:
        raise FieldError("Give the race a name.", f"{p}_name")
    if len(name) > 60:
        raise FieldError("Keep the name to 60 characters.", f"{p}_name")
    try:
        on = date.fromisoformat(day)
    except ValueError:
        raise FieldError("Give the race's date.", f"{p}_date") from None
    try:
        start = parse_clock(str(form.get(f"{p}_start") or "8:00"))
    except ValueError:
        raise FieldError("Write the start as a time, for example 8:00.", f"{p}_start") from None
    kind = str(form.get(f"{p}_type") or "")
    if kind not in TUNE_UP_TYPES:
        raise FieldError("Pick the kind of race.", f"{p}_type")
    km: dict[str, float] = {}
    was = next((r for r in current.tune_ups if p != "tune_new" and r.id == str(form.get(f"{p}_id"))), None)
    for sport in SPORTS if kind == "custom" else (kind,) if kind in SPORTS else ():
        text = str(form.get(f"{p}_{sport}_km") or "").strip().replace(",", ".")
        if not text:
            continue
        if was is not None and text == _shown(current, was, sport):
            # Left as it was shown: the stored distance, not the shown one turned back into km (in miles it is
            # shown to 2 decimals, so an unchanged save would move it).
            km[sport] = was.legs_km[sport]
            continue
        try:
            far = float(text) * (KM_PER_MILE if current.miles else 1)
        except ValueError:
            far = 0.0
        if not 0 < far <= 1000:
            raise FieldError("Write the distance as a number above 0.", f"{p}_{sport}_km")
        km[sport] = round(far, 3)
    if not km and (kind == "custom" or kind in SPORTS):
        field = "swim" if kind == "custom" else kind
        raise FieldError("Write how far it is.", f"{p}_{field}_km")
    try:
        seconds = parse_goal(str(form.get(f"{p}_time") or ""))
    except ValueError:
        raise FieldError("Write the expected time as h:mm, for example 1:20.", f"{p}_time") from None
    minutes = round(seconds / 60) if seconds is not None else None
    if minutes is not None and not 10 <= minutes <= 24 * 60:
        raise FieldError("The expected time is from 0:10 to 24:00.", f"{p}_time")
    kept = {"id": str(form[f"{p}_id"])} if p != "tune_new" else {}
    return TuneUpRace(
        name=name,
        day=on,
        start=start,
        type=kind,
        legs_km=km,
        priority=RacePriority(str(form.get(f"{p}_priority") or "C")),
        minutes=minutes,
        **kept,
    )
