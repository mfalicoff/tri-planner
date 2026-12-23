"""The weekly routine and the facilities, as Settings and the first-run setup show and read them.

The routine is the athlete's training windows: a strip of the whole week, the windows for weekdays and weekends
(or every day, or each day), and the days that differ from their group. The setup starts from one of four patterns.
Facilities are shown with their opening hours on weekdays and at weekends.
"""

from __future__ import annotations

from datetime import time

from .settings import (
    _DAYS_LEAD,
    DAY_NAMES,
    FACILITY_LABELS,
    MOST_TRAVEL,
    WEEKDAYS,
    WEEKENDS,
    Commute,
    CommuteLegs,
    DistanceUnit,
    Facility,
    FacilityHours,
    FieldError,
    Routine,
    Settings,
    Window,
    WindowMode,
    _day_list,
    check_windows,
    format_ranges,
    parse_clock,
    parse_hours,
)
from .wording import format_clock

DAY_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
GROUPS = (("wd", "Weekdays", "Monday to Friday", range(5)), ("we", "Weekends", "Saturday and Sunday", range(5, 7)))
FACILITY_ICONS = {Facility.POOL: "i-pool", Facility.GYM: "i-indoor", Facility.TRACK: "i-run"}
# The places of the Places table and the setup. Open water is optional and has a card of its own in Settings.
PLACES = tuple(FACILITY_ICONS)
MODE_LABELS = {
    WindowMode.EVERY_DAY: "Every day",
    WindowMode.GROUPS: "Weekdays and weekends",
    WindowMode.EACH_DAY: "Each day",
}
# The week strip's hours: 5:00 to 22:00.
STRIP_FROM, STRIP_HOURS = 5, 17


def _w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


# The setup's starting points (docs/design/screens/setup.html, step 4): weekdays and weekends.
PATTERNS: dict[str, tuple[str, str, list[Window], list[Window]]] = {
    "work": (
        "Before and after work",
        "A morning and an evening window on weekdays",
        [_w("Morning", "5:45", "8:30"), _w("Evening", "17:30", "21:00")],
        [_w("Morning", "7:00", "12:00"), _w("Evening", "16:00", "20:00")],
    ),
    "mornings": (
        "Mornings only",
        "One early window every day",
        [_w("Morning", "5:45", "8:30")],
        [_w("Morning", "7:00", "12:00")],
    ),
    "lunch": (
        "Lunch and evening",
        "A midday break and an evening window",
        [_w("Midday", "11:30", "13:30"), _w("Evening", "17:30", "21:00")],
        [_w("Morning", "7:00", "12:00"), _w("Evening", "16:00", "20:00")],
    ),
    "own": ("My own times", "Start from an empty week", [], []),
}


def pattern_routine(key: str) -> Routine:
    _, _, weekdays, weekends = PATTERNS[key]
    return Routine(weekdays=list(weekdays), weekends=list(weekends))


def pattern_of(routine: Routine) -> str:
    """The setup pattern a routine's weekdays and weekends follow, or "own"."""
    for key, (_, _, weekdays, weekends) in PATTERNS.items():
        if key != "own" and routine.weekdays == weekdays and routine.weekends == weekends:
            return key
    return "own"


def length(minutes: int) -> str:
    """ "2 h 45", "5 h", "45 min"."""
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    return f"{hours} h {rest:02d}" if rest else f"{hours} h"


def _rows(windows: list[Window], prefix: str) -> list[dict]:
    return [
        {
            "prefix": f"{prefix}_{i}",
            "name": w.name,
            "start": format_clock(w.start),
            "end": format_clock(w.end),
            "length": length(w.minutes),
        }
        for i, w in enumerate(windows)
    ]


def _hour(t: time) -> float:
    return round(t.hour + t.minute / 60, 4)


def week_strip(routine: Routine, commute: Commute | None = None) -> list[dict]:
    """Each day's windows as fractions of the strip's 5:00–22:00, and the commute's legs at their times."""
    return [
        {
            "day": DAY_NAMES[d],
            "windows": [{"from": _hour(w.start), "to": _hour(w.end)} for w in routine.on(d)],
            "legs": [_leg_mark(commute.leave_home), _leg_mark(commute.leave_work)]
            if commute is not None and d in commute.days
            else [],
        }
        for d in range(7)
    ]


def _leg_mark(t: time) -> float:
    """Where a leg's mark goes on the strip: just after it leaves, so it sits clear of a window ending then."""
    return round(_hour(t) + 0.1, 4)


def _missing(windows: list[Window], usual: list[Window]) -> str:
    """ "No evening window." for a day without its group's evening window."""
    names = {w.name for w in windows}
    gone = [w.name.lower() for w in usual if w.name not in names]
    if not windows:
        return "No windows."
    if gone:
        return f"No {' or '.join(gone)} window."
    return ""


def routine_rows(settings: Settings) -> dict:
    """What the Weekly routine card and setup step 4 show."""
    r = settings.routine
    groups = []
    if r.mode is WindowMode.EVERY_DAY:
        groups.append(
            {"key": "wd", "label": "Every day", "sub": "Monday to Sunday", "windows": _rows(r.weekdays, "rt_wd")}
        )
    elif r.mode is WindowMode.GROUPS:
        for key, label, sub, _days in GROUPS:
            windows = r.weekdays if key == "wd" else r.weekends
            groups.append({"key": key, "label": label, "sub": sub, "windows": _rows(windows, f"rt_{key}")})
    days = range(7) if r.mode is WindowMode.EACH_DAY else sorted(r.days)
    adjusted = [
        {
            "day": d,
            "label": DAY_FULL[d],
            "windows": _rows(r.on(d), f"rt_day_{d}"),
            "note": "" if r.mode is WindowMode.EACH_DAY else _missing(r.on(d), r.group(d)),
        }
        for d in days
    ]
    taken = {a["day"] for a in adjusted}
    return {
        "mode": r.mode.value,
        "modes": [(m.value, label) for m, label in MODE_LABELS.items()],
        "groups": groups,
        "adjusted": adjusted,
        "free_days": [(d, DAY_FULL[d]) for d in range(7) if d not in taken],
        "strip": week_strip(r, settings.commute),
        "commute": commute_rows(settings),
        "new_commute": None if settings.commute else new_commute_rows(settings),
        "strip_from": STRIP_FROM,
        "strip_hours": STRIP_HOURS,
        "scale": [(h, f"{h}:00") for h in range(6, 22, 3)],
        "pattern": pattern_of(r),
        "patterns": [
            {"key": k, "label": label, "hint": hint, "weekdays": _rows(wd, "rt_wd"), "weekends": _rows(we, "rt_we")}
            for k, (label, hint, wd, we) in PATTERNS.items()
        ],
        "changeover": settings.changeover_minutes,
        "max_sessions": settings.max_sessions_per_day,
    }


def _default_name(start: time) -> str:
    return "Morning" if start.hour < 11 else "Midday" if start.hour < 15 else "Evening"


def _read_windows(form, prefix: str, where: str, removed: str) -> list[Window]:
    """The rows ``{prefix}_{i}_name|start|end`` and a new row ``{prefix}_new_…``; ``removed`` names a row to drop."""
    windows = []
    i = 0
    while f"{prefix}_{i}_start" in form:
        row = f"{prefix}_{i}"
        i += 1
        if removed == row:
            continue
        windows.append(_window(form, row, where))
    if (form.get(f"{prefix}_new_start") or "").strip() and (form.get(f"{prefix}_new_end") or "").strip():
        windows.append(_window(form, f"{prefix}_new", where))
    return check_windows(windows, where)


def _window(form, row: str, where: str) -> Window:
    times = []
    for part in ("start", "end"):
        try:
            times.append(parse_clock(str(form.get(f"{row}_{part}") or "")))
        except ValueError as e:
            raise FieldError(f"{where}: {e}", f"{row}_{part}") from e
    start, end = times
    if end <= start:
        raise FieldError(
            f"{where}: a window has to end after it starts ({format_clock(start)} to {format_clock(end)}).",
            f"{row}_end",
        )
    name = str(form.get(f"{row}_name") or "").strip() or _default_name(start)
    return Window(name=name[:30], start=start, end=end)


def pattern_switched(form) -> bool:
    """Whether the setup's form picked another pattern than the page was drawn with, so its times are stale."""
    pattern = str(form.get("rt_pattern") or "")
    return pattern in PATTERNS and pattern != form.get("rt_pattern_was")


def routine_from_form(current: Routine, form) -> Routine | None:
    """The routine as submitted, or None when the form has no routine.

    ``rt_mode`` picks how windows are set; switching to each day starts every day from its current windows.
    ``rt_remove`` (a row's prefix) drops a window, ``rt_use_group`` (a weekday) drops a day's own windows, and
    ``rt_new_day`` adjusts a single day, starting from its group's windows. ``rt_wd_shown`` and ``rt_we_shown`` mark
    a group whose rows were on the page, so a group left with none (My own times) saves none.

    In the setup, ``rt_pattern`` starts from a pattern when it changed since the page was drawn (``rt_pattern_was``):
    the posted times are the old pattern's. The setup's script fills in a pattern's times on the page and moves
    ``rt_pattern_was`` with it, so the times on screen, typed over or not, are the ones read.
    """
    if "rt" not in form:
        return None
    if pattern_switched(form):
        return pattern_routine(str(form["rt_pattern"])).model_copy(update={"days": current.days})
    group = str(form.get("rt_new_group") or "")
    if group in ("wd", "we"):  # the setup's one Add a window row, for weekdays or weekends
        form = {**dict(form), **{f"rt_{group}_new_{k}": form.get(f"rt_new_{k}", "") for k in ("name", "start", "end")}}
    mode = WindowMode(form.get("rt_mode") or current.mode)
    removed = str(form.get("rt_remove") or "")
    weekdays = (
        _read_windows(form, "rt_wd", "Weekdays", removed)
        if "rt_wd_0_start" in form or "rt_wd_new_start" in form or "rt_wd_shown" in form
        else current.weekdays
    )
    weekends = (
        _read_windows(form, "rt_we", "Weekends", removed)
        if "rt_we_0_start" in form or "rt_we_new_start" in form or "rt_we_shown" in form
        else current.weekends
    )
    if current.mode is WindowMode.EVERY_DAY and "rt_we_0_start" not in form:
        weekends = weekdays
    days: dict[int, list[Window]] = {}
    for d in range(7):
        prefix = f"rt_day_{d}"
        if f"{prefix}_0_start" in form or f"{prefix}_new_start" in form or f"{prefix}_shown" in form:
            days[d] = _read_windows(form, prefix, DAY_FULL[d], removed)
        elif d in current.days and current.mode is not WindowMode.EACH_DAY:
            days[d] = current.days[d]
    use_group = str(form.get("rt_use_group") or "")
    if use_group.isdigit():
        days.pop(int(use_group), None)
    group_of = (lambda d: weekdays) if mode is WindowMode.EVERY_DAY else (lambda d: weekdays if d < 5 else weekends)
    new_day = str(form.get("rt_new_day") or "").strip()
    if new_day.isdigit() and int(new_day) not in days:
        days[int(new_day)] = list(group_of(int(new_day)))
    if mode is WindowMode.EACH_DAY:
        days = {d: days.get(d, current.on(d)) for d in range(7)}
    elif current.mode is WindowMode.EACH_DAY:
        # Back to groups: each group takes its first day, and the days that differ from it stay.
        weekdays, weekends = days.get(0, []), days.get(5, [])
        days = {d: w for d, w in days.items() if w != (weekdays if mode is WindowMode.EVERY_DAY or d < 5 else weekends)}
    else:
        days = {d: w for d, w in days.items() if w != group_of(d) or str(d) == new_day}
    return Routine(mode=mode, weekdays=weekdays, weekends=weekends, days=days)


def facility_rows(settings: Settings) -> list[dict]:
    """The Facilities table: each place with its opening hours on weekdays and at weekends, as typed ("6:00–8:30",
    "Mon, Wed, Fri 6:00–7:30" or "Closed")."""
    rows = []
    for place in PLACES:
        hours = settings.facilities.get(place, FacilityHours())
        rows.append(
            {
                "key": place.value,
                "name": FACILITY_LABELS[place],
                "icon": FACILITY_ICONS[place],
                "weekdays": hours.text(WEEKDAYS),
                "weekends": hours.text(WEEKENDS),
                "used": hours.used,
                # Open some days only: the days are named.
                "named": bool(hours.days),
                "same": hours.weekdays == hours.weekends and not hours.days,
                # One-way minutes from home (`Settings.travel_minutes`): "15 min", or a dash for none.
                "travel": settings.travel_minutes.get(place, 0),
                "travel_text": f"{settings.travel_minutes[place]} min" if settings.travel_minutes.get(place) else "—",
            }
        )
    return rows


# The pairs of places that can share a building, in the order the chips show them.
BUILDING_PAIRS = [(Facility.POOL, Facility.GYM), (Facility.POOL, Facility.TRACK), (Facility.GYM, Facility.TRACK)]


def building_choices(settings: Settings) -> list[dict]:
    """The "In the same building" chips: each pair of places the athlete uses, and whether they share one."""
    shared = {frozenset(pair) for pair in settings.same_building}
    used = {place for place, hours in settings.facilities.items() if hours.used}
    return [
        {
            "value": f"{a.value}-{b.value}",
            "label": f"{FACILITY_LABELS[a]} and {FACILITY_LABELS[b].lower()}",
            "checked": frozenset((a, b)) in shared,
        }
        for a, b in BUILDING_PAIRS
        if a in used and b in used
    ]


def travel_from_form(current: Settings, form) -> dict:
    """The travel to each place (``travel_pool``: one-way minutes, empty for none) and the places in one building
    (``same`` chips, ``same_shown`` marking that they were offered). Fields missing keep the current values."""
    travel = dict(current.travel_minutes)
    for place in Facility:
        name = f"travel_{place.value}"
        if name not in form:
            continue
        text = str(form.get(name) or "").strip().removesuffix("min").strip()
        if not text:
            travel.pop(place, None)
            continue
        if not text.isdigit() or int(text) > MOST_TRAVEL:
            raise FieldError(
                f"{FACILITY_LABELS[place]}: write the trip from home in whole minutes, 0 to {MOST_TRAVEL}.", name
            )
        travel[place] = int(text)
    same = list(current.same_building)
    if "same_shown" in form:
        picked = form.getlist("same") if hasattr(form, "getlist") else form.get("same", [])
        if isinstance(picked, str):
            picked = [picked]
        same = []
        for value in picked:
            a, _, b = str(value).partition("-")
            if a in Facility._value2member_map_ and b in Facility._value2member_map_ and a != b:
                same.append((Facility(a), Facility(b)))
    return {"travel_minutes": {p: m for p, m in travel.items() if m}, "same_building": same}


def home_hours_text(settings: Settings) -> tuple[str, str]:
    """The home training hours as typed, weekdays and weekends; empty for a group with none (any time)."""
    hours = settings.home_hours
    texts = []
    for group in (WEEKDAYS, WEEKENDS):
        named = any(d in hours.days for d in group)
        text = hours.text(group)
        texts.append(text if named or text != "Closed" else "")
    return texts[0], texts[1]


def facilities_from_form(current: Settings, form) -> dict[Facility, FacilityHours]:
    """Opening hours as submitted. A place whose fields are missing keeps its hours.

    The setup sends a switch per place (``fac_switches`` marks that it did): a place switched off has no
    hours. Hours are written per group (``fac_pool_weekdays``, ``fac_pool_weekends``) or once for both
    (``fac_pool_all``), with day names in front for a place open some days only (`parse_hours`).
    """
    facilities = dict(current.facilities)
    for place in Facility:
        name = FACILITY_LABELS[place]
        p = f"fac_{place.value}"
        if "fac_switches" in form and place in PLACES and f"{p}_on" not in form:
            facilities[place] = FacilityHours()
            continue
        if f"{p}_all" in form:
            hours, first = _hours(form, f"{p}_all", None, name), f"{p}_all"
        elif f"{p}_weekdays" in form or f"{p}_weekends" in form:
            hours, first = _hours(form, f"{p}_weekdays", f"{p}_weekends", name), f"{p}_weekdays"
        else:
            continue
        if "fac_switches" in form and not hours.used:
            raise FieldError(f"Give the {name.lower()}'s hours, or switch it off.", first)
        facilities[place] = hours
    return facilities


def open_water_view(settings: Settings, why_none: str | None = None) -> dict:
    """The Open water card: its hours as typed (empty for none), the trip, the season, and why no swim goes there
    (`open_water.why_none`)."""
    hours = settings.facilities.get(Facility.OPEN_WATER, FacilityHours())
    texts = [hours.text(group) for group in (WEEKDAYS, WEEKENDS)]
    return {
        "used": hours.used,
        "weekdays": "" if texts[0] == "Closed" else texts[0],
        "weekends": "" if texts[1] == "Closed" else texts[1],
        "travel": settings.travel_minutes.get(Facility.OPEN_WATER, 0),
        "months": settings.open_water_months,
        "why_none": why_none,
    }


def home_hours_from_form(current: Settings, form) -> FacilityHours:
    """The home training hours (``home_weekdays``, ``home_weekends``); a group left empty: any time. A form without
    them keeps the current hours."""
    if "home_weekdays" not in form and "home_weekends" not in form:
        return current.home_hours
    return _hours(form, "home_weekdays", "home_weekends", "Home training hours")


def _hours(form, weekdays: str, weekends: str | None, name: str) -> FacilityHours:
    """A place's hours from its weekday and weekend fields (`parse_hours`), or from one field for the whole week
    (``weekends`` None: "5:30–22:00", or "Mon, Wed, Sat 6:00–8:00" with the days not named closed)."""
    if weekends is None:
        text = str(form.get(weekdays) or "")
        wd, wd_days = _group(_part_of(text, WEEKDAYS), weekdays, name, WEEKDAYS)
        we, we_days = _group(_part_of(text, WEEKENDS), weekdays, name, WEEKENDS)
    else:
        wd, wd_days = _group(str(form.get(weekdays) or ""), weekdays, name, WEEKDAYS)
        we, we_days = _group(str(form.get(weekends) or ""), weekends, name, WEEKENDS)
    return FacilityHours(weekdays=wd, weekends=we, days={**wd_days, **we_days})


def _group(text: str, field: str, name: str, group: range):
    """`parse_hours` for one day group, its error about ``field`` in the app's words ("Pool: …")."""
    try:
        return parse_hours(text, group)
    except ValueError as e:
        raise FieldError(f"{name}: {_first_line(e)}", field) from e


def _part_of(text: str, group: range) -> str:
    """A whole week's hours for one day group: plain hours as they are; with day names, the parts naming days of
    ``group`` with only those days ("Mon, Sat 6:00–8:00" is "Mon 6:00–8:00" on weekdays), or "Closed" if none."""
    parts = [part.strip() for part in text.split(";") if part.strip()]
    found = [(part, _DAYS_LEAD.match(part)) for part in parts]
    if not any(match for _, match in found):
        return text
    mine = []
    for part, match in found:
        if match is None:
            mine.append(part)  # parse_hours says each part needs its days
            continue
        try:
            days = _day_list(match.group(1), range(7))
        except ValueError:
            mine.append(part)
            continue
        if named := [DAY_NAMES[d] for d in days if d in group]:
            mine.append(f"{', '.join(named)} {match.group(2)}")
    return "; ".join(mine) or "Closed"


KM_PER_MILE = 1.609344
LEG_LABELS = {CommuteLegs.BOTH: "Always both", CommuteLegs.EITHER: "One is fine"}


def _distance(settings: Settings, km: float | None) -> str:
    if km is None:
        return ""
    value = km / KM_PER_MILE if settings.distance_unit is DistanceUnit.MILES else km
    return f"{value:.1f}".removesuffix(".0")


def commute_rows(settings: Settings) -> dict | None:
    """What the Weekly routine card's Commute subsection shows, or None without a commute."""
    c = settings.commute
    if c is None:
        return None
    unit = settings.distance_unit.value
    distance = _distance(settings, c.km)
    return {
        "title": f"{c.route} · {distance} {unit}" if distance else c.route,
        "route": c.route,
        "distance": distance,
        "unit": unit,
        "sports": [
            ("run", "Run", c.run, c.run_minutes),
            ("bike", "Bike", c.bike, c.bike_minutes),
        ],
        "leave_home": format_clock(c.leave_home),
        "leave_work": format_clock(c.leave_work),
        "days": [(d, DAY_NAMES[d], d in c.days) for d in range(7)],
        "max_days": c.max_days,
        "legs": c.legs.value,
        "leg_options": [(k.value, label) for k, label in LEG_LABELS.items()],
        "shower": c.shower,
        "bad_weather": c.bad_weather,
        "min_remainder": c.min_remainder,
        "key": f"Commute: to work {format_clock(c.leave_home)}, home {format_clock(c.leave_work)}",
    }


def new_commute_rows(settings: Settings) -> dict:
    """The Commute subsection's fields before there is a commute (behind Add a commute): empty, with the usual
    values as examples. Nothing is added until the athlete fills them in and saves."""
    usual = Commute()
    rows = commute_rows(settings.model_copy(update={"commute": usual}))
    return rows | {
        "title": "New commute",
        "route": "",
        "distance": "",
        "sports": [(key, label, False, "") for key, label, _on, _minutes in rows["sports"]],
        "leave_home": "",
        "leave_work": "",
        "days": [(d, name, False) for d, name, _on in rows["days"]],
        "examples": {
            "route": usual.route,
            "run": usual.run_minutes,
            "bike": usual.bike_minutes,
            "leave_home": format_clock(usual.leave_home),
            "leave_work": format_clock(usual.leave_work),
        },
    }


# The new commute's fields that count as filling it in; the stepper, Both legs and the switches start with values.
NEW_COMMUTE_FIELDS = ("cm_route", "cm_km", "cm_run_minutes", "cm_bike_minutes", "cm_leave_home", "cm_leave_work")


def _given(form, name: str) -> bool:
    return bool(str(form.get(name) or "").strip())


def _missing_from_new(form, days: list) -> list[tuple[str, str]]:
    """What a half-filled new commute still needs, in the order of its fields: the words and the field."""
    missing = []
    if not _given(form, "cm_route"):
        missing.append(("the route", "cm_route"))
    if "cm_run" not in form and "cm_bike" not in form:
        missing.append(("running or biking (tick one)", "cm_run"))
    for key, words in (("run", "running"), ("bike", "biking")):
        if f"cm_{key}" in form and not _given(form, f"cm_{key}_minutes"):
            missing.append((f"the minutes {words} each way", f"cm_{key}_minutes"))
    if not _given(form, "cm_leave_home"):
        missing.append(("when you leave home", "cm_leave_home"))
    if not _given(form, "cm_leave_work"):
        missing.append(("when you leave work", "cm_leave_work"))
    if not days:
        missing.append(("the days it's possible", "cm_days"))
    return missing


# The field a commute's own check is about, by a word in its message (`Commute`'s validator).
COMMUTE_FIELDS = (
    ("shower", "cm_legs"),
    ("leave work", "cm_leave_work"),
    ("leg home", "cm_leave_work"),
    ("run or a ride", "cm_run"),
    ("route", "cm_route"),
    ("day", "cm_days"),
)


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def commute_from_form(current: Settings, form) -> Commute | None:
    """The commute as submitted. ``cm_remove`` removes it; a form without the Commute subsection (``cm_shown``)
    keeps the current one. Without a commute, the subsection's new commute is added once it's filled in (left
    empty, there is still none); a half-filled one names what it still needs."""
    if "cm_remove" in form or "cm_shown" not in form:
        return None if "cm_remove" in form else current.commute
    days = form.getlist("cm_days") if hasattr(form, "getlist") else form.get("cm_days", [])
    if isinstance(days, str):
        days = [days]
    if current.commute is None:
        filled = any(_given(form, f) for f in NEW_COMMUTE_FIELDS) or days or "cm_run" in form or "cm_bike" in form
        if not filled:
            return None
        missing = _missing_from_new(form, days)
        if missing:
            raise FieldError(f"Commute: to add it, give {_join([words for words, _ in missing])}.", missing[0][1])
    base = current.commute or Commute()

    def number(name: str, default: int) -> int:
        text = str(form.get(name) or "").strip()
        if not text:
            return default
        if not text.isdigit():
            raise FieldError("Write a commute leg's minutes and the commute days as whole numbers.", name)
        return int(text)

    km_text = str(form.get("cm_km") or "").strip().replace(",", ".")
    try:
        km = float(km_text) if km_text else None
    except ValueError as e:
        raise FieldError(f"{km_text} is not a distance.", "cm_km") from e
    if km is not None and current.distance_unit is DistanceUnit.MILES:
        km = km * KM_PER_MILE
    if km_text and km_text == _distance(current, base.km):
        km = base.km
    try:
        return Commute(
            route=str(form.get("cm_route") or base.route),
            km=km,
            run="cm_run" in form,
            run_minutes=number("cm_run_minutes", base.run_minutes),
            bike="cm_bike" in form,
            bike_minutes=number("cm_bike_minutes", base.bike_minutes),
            leave_home=_clock(form, "cm_leave_home", base.leave_home),
            leave_work=_clock(form, "cm_leave_work", base.leave_work),
            days=[int(d) for d in days if str(d).isdigit()],
            max_days=number("cm_max_days", base.max_days),
            legs=CommuteLegs(form.get("cm_legs") or base.legs),
            shower="cm_shower" in form,
            bad_weather="cm_bad_weather" in form,
            min_remainder=base.min_remainder,
        )
    except FieldError:
        raise
    except ValueError as e:
        message = _first_line(e)
        errors = e.errors() if callable(getattr(e, "errors", None)) else []
        if errors and errors[0]["loc"]:  # a field's own limit: its name is the form field's
            field = f"cm_{errors[0]['loc'][0]}"
        else:
            field = next((f for word, f in COMMUTE_FIELDS if word in message), "cm_route")
        raise FieldError(f"Commute: {message}", field) from e


def _clock(form, name: str, default: time) -> time:
    try:
        return parse_clock(str(form.get(name) or format_clock(default)))
    except ValueError as e:
        raise FieldError(f"Commute: {e}", name) from e


def _first_line(e: Exception) -> str:
    errors = getattr(e, "errors", None)
    if callable(errors) and e.errors():  # a Pydantic ValidationError
        return e.errors()[0]["msg"].removeprefix("Value error, ")
    return str(e).splitlines()[0]


def routine_summary(settings: Settings) -> str:
    """ "Weekdays 5:45–8:30, 17:30–21:00 · weekends 7:00–12:00, 16:00–20:00 · Friday differs"."""
    r = settings.routine

    def times(windows: list[Window]) -> str:
        return format_ranges([w.span for w in windows]) if windows else "no windows"

    if r.mode is WindowMode.EACH_DAY:
        return " · ".join(f"{DAY_NAMES[d]} {times(r.on(d))}" for d in range(7))
    if r.mode is WindowMode.EVERY_DAY:
        parts = [f"Every day {times(r.weekdays)}"]
    else:
        parts = [f"Weekdays {times(r.weekdays)}", f"weekends {times(r.weekends)}"]
    parts += [f"{DAY_FULL[d]} differs" for d in sorted(r.days)]
    return " · ".join(parts)


def day_short(day: int) -> str:
    return DAY_NAMES[day]
