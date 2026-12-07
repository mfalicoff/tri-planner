"""The weekly routine and the facilities, as Settings and the first-run setup show and read them.

The routine is shown as a weekdays row and a weekends row of free minutes per slot, plus a row for each day
that differs from its group. Facilities are shown with their opening hours on weekdays and at weekends.
"""

from __future__ import annotations

from collections import Counter

from .settings import (
    DAY_NAMES,
    FACILITY_LABELS,
    Facility,
    FacilityHours,
    Settings,
    SlotName,
    SlotSettings,
    TimeRange,
    format_ranges,
    parse_clock,
    parse_ranges,
)

DAY_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
GROUPS = (("wd", "Weekdays", range(5)), ("we", "Weekends", range(5, 7)))
FACILITY_ICONS = {Facility.POOL: "i-pool", Facility.GYM: "i-indoor", Facility.TRACK: "i-run"}


def _minutes(settings: Settings, day: int) -> tuple[int, ...]:
    return tuple(settings.slots[day][slot].minutes for slot in SlotName)


def routine_rows(settings: Settings) -> dict:
    """The routine table: the usual minutes per slot for weekdays and weekends, and the days that differ."""
    groups = []
    adjusted = []
    for key, label, days in GROUPS:
        counts = Counter(_minutes(settings, d) for d in days)
        # The most common day of the group; on a tie, the earliest.
        usual = max(counts, key=lambda m: (counts[m], -min(d for d in days if _minutes(settings, d) == m)))
        groups.append({"key": key, "label": label, "minutes": usual})
        adjusted += [
            {"day": d, "label": DAY_FULL[d], "minutes": _minutes(settings, d)}
            for d in days
            if _minutes(settings, d) != usual
        ]
    adjusted.sort(key=lambda r: r["day"])
    taken = {r["day"] for r in adjusted}
    return {"groups": groups, "adjusted": adjusted, "free_days": [(d, DAY_FULL[d]) for d in range(7) if d not in taken]}


def _read_minutes(form, name: str, label: str) -> int:
    value = (form.get(name) or "").strip()
    if not value:
        return 0
    try:
        minutes = int(value)
    except ValueError as e:
        raise ValueError(f"Write {label} as whole minutes.") from e
    if not 0 <= minutes <= 600:
        raise ValueError(f"{label[0].upper()}{label[1:]} must be between 0 and 600 minutes.")
    return minutes


def routine_from_form(current: Settings, form) -> list[dict[SlotName, SlotSettings]] | None:
    """The routine table as submitted, or None when the form has no routine.

    Each day takes its group's row unless it has its own row. A new day picked under "Adjust a single
    day" takes the minutes written next to it (an empty one takes its group's).
    """
    if "rt_wd_am" not in form:
        return None
    usual = {}
    for key, label, days in GROUPS:
        values = tuple(
            _read_minutes(form, f"rt_{key}_{slot.value}", f"{label.lower()} {slot.value}") for slot in SlotName
        )
        for d in days:
            usual[d] = values
    per_day = dict(usual)
    for d in range(7):
        if f"rt_day_{d}_am" in form:
            per_day[d] = tuple(
                _read_minutes(form, f"rt_day_{d}_{slot.value}", f"{DAY_FULL[d]} {slot.value}") for slot in SlotName
            )
    new_day = (form.get("rt_new_day") or "").strip()
    if new_day:
        d = int(new_day)
        per_day[d] = tuple(
            _read_minutes(form, f"rt_new_{slot.value}", f"{DAY_FULL[d]} {slot.value}")
            if (form.get(f"rt_new_{slot.value}") or "").strip()
            else usual[d][i]
            for i, slot in enumerate(SlotName)
        )
    return [{slot: SlotSettings(minutes=per_day[d][i]) for i, slot in enumerate(SlotName)} for d in range(7)]


def slot_times_from_form(current: Settings, form) -> dict[SlotName, TimeRange]:
    """Edit slot times: each slot's start and end. Missing fields keep the current times."""
    times = dict(current.slot_times)
    for slot in SlotName:
        start, end = form.get(f"st_{slot.value}_start"), form.get(f"st_{slot.value}_end")
        if start and end:
            times[slot] = TimeRange(start=parse_clock(start), end=parse_clock(end))
    return times


def facility_rows(settings: Settings) -> list[dict]:
    """The Facilities table: each place with its opening hours on weekdays and at weekends."""
    rows = []
    for place in Facility:
        hours = settings.facilities.get(place, FacilityHours())
        rows.append(
            {
                "key": place.value,
                "name": FACILITY_LABELS[place],
                "icon": FACILITY_ICONS[place],
                "weekdays": format_ranges(hours.weekdays),
                "weekends": format_ranges(hours.weekends),
                "used": hours.used,
                "same": hours.weekdays == hours.weekends,
            }
        )
    return rows


def facilities_from_form(current: Settings, form) -> dict[Facility, FacilityHours]:
    """Opening hours as submitted. A place whose fields are missing keeps its hours.

    The setup sends a switch per place (``fac_switches`` marks that it did): a place switched off has no
    hours. Hours are written per group (``fac_pool_weekdays``, ``fac_pool_weekends``) or once for both
    (``fac_pool_all``).
    """
    facilities = dict(current.facilities)
    for place in Facility:
        name = FACILITY_LABELS[place]
        p = f"fac_{place.value}"
        if "fac_switches" in form and f"{p}_on" not in form:
            facilities[place] = FacilityHours()
            continue
        try:
            if f"{p}_all" in form:
                both = parse_ranges(form[f"{p}_all"])
                hours = FacilityHours(weekdays=both, weekends=both)
            elif f"{p}_weekdays" in form or f"{p}_weekends" in form:
                hours = FacilityHours(
                    weekdays=parse_ranges(form.get(f"{p}_weekdays", "")),
                    weekends=parse_ranges(form.get(f"{p}_weekends", "")),
                )
            else:
                continue
        except ValueError as e:
            raise ValueError(f"{name}: {_first_line(e)}") from e
        if "fac_switches" in form and not hours.used:
            raise ValueError(f"Give the {name.lower()}'s hours, or switch it off.")
        facilities[place] = hours
    return facilities


def _first_line(e: Exception) -> str:
    errors = getattr(e, "errors", None)
    if callable(errors) and e.errors():  # a Pydantic ValidationError
        return e.errors()[0]["msg"].removeprefix("Value error, ")
    return str(e).splitlines()[0]


def routine_summary(settings: Settings) -> str:
    """ "Weekdays 90 / 45 / 90 min · weekends 240 / 120 / 60 · Friday short"."""
    rows = routine_rows(settings)
    wd, we = (" / ".join(str(m) for m in g["minutes"]) for g in rows["groups"])
    parts = [f"Weekdays {wd} min", f"weekends {we}"]
    for r in rows["adjusted"]:
        group = rows["groups"][0 if r["day"] < 5 else 1]["minutes"]
        word = "short" if sum(r["minutes"]) < sum(group) else "long" if sum(r["minutes"]) > sum(group) else "different"
        parts.append(f"{r['label']} {word}")
    return " · ".join(parts)


def day_short(day: int) -> str:
    return DAY_NAMES[day]
