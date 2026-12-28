"""Edit times' Save for tests: the fields of a kind and a day as the bar above the week posts them
(`POST /week/{monday}/times`). A kind and day the form leaves out stay as stored, so a test posts only what it changes.

    save(client, monday, windows(3, [("Evening", "18:30", "21:00")]), hours("pool", 4))
    block(client, monday, 3, "18:00", "19:00")
"""

from datetime import date, datetime, timedelta

from tri_planner.core.wording import format_clock
from tri_planner.planning.planner import occurrences_for, week_windows


def windows(day: int, rows, same=()) -> dict:
    """A day's windows: each row a (name, start, end), with a fourth True for one that is removed. ``same`` are the
    other days that get them too (Same windows on)."""
    form = {f"w{day}_rows": "1", "day": str(day)}
    for i, (name, start, end, *removed) in enumerate(rows):
        form |= {f"w{day}_{i}_name": name, f"w{day}_{i}_start": _clock(start), f"w{day}_{i}_end": _clock(end)}
        if removed and removed[0]:
            form[f"w{day}_{i}_removed"] = "on"
    return form | {f"same_{d}": str(d) for d in same}


def from_rows(day: int, form: dict) -> dict:
    """A day's windows from rows named as the Away editor names them (``w_{i}_name``, ``_start``, ``_end``,
    ``_removed``, and ``new_name``, ``new_start``, ``new_end``), with any ``same_{d}``."""
    rows = []
    i = 0
    while f"w_{i}_start" in form:
        rows.append((form.get(f"w_{i}_name", ""), form[f"w_{i}_start"], form[f"w_{i}_end"], f"w_{i}_removed" in form))
        i += 1
    if form.get("new_start") or form.get("new_end"):
        rows.append((form.get("new_name", ""), form.get("new_start", ""), form.get("new_end", "")))
    return windows(day, rows, [int(k[5:]) for k in form if k.startswith("same_")])


def blocked(day: int, *spans) -> dict:
    """A day's blocked time, all of it: each span a (start, end)."""
    form = {f"b{day}_rows": "1"}
    for i, (start, end) in enumerate(spans):
        form |= {f"b{day}_{i}_start": _clock(start), f"b{day}_{i}_end": _clock(end), f"b{day}_{i}_new": "1"}
    return form


def activities(day: int, *rows) -> dict:
    """A day's other activities, all of them: each row an (activity id, start, end)."""
    form = {f"a{day}_rows": "1"}
    for i, (activity, start, end) in enumerate(rows):
        form |= {f"a{day}_{i}_name": activity, f"a{day}_{i}_start": _clock(start), f"a{day}_{i}_end": _clock(end)}
    return form


def hours(place: str, day: int, *spans) -> dict:
    """A place's open hours on a day, each span a (start, end); none is Closed."""
    form = {f"h{day}_{place}_rows": "1"}
    for i, (start, end) in enumerate(spans):
        form |= {f"h{day}_{place}_{i}_start": _clock(start), f"h{day}_{place}_{i}_end": _clock(end)}
    return form


def save(client, monday, *forms: dict, **kwargs):
    """Save and re-plan the week, with the forms given; the answer is the Week page, or the bar again (400) when it
    is refused."""
    data = {"times_form": "1", "save": "1"}
    for form in forms:
        data |= form
    return client.post(f"/week/{_iso(monday)}/times", data=data, **kwargs)


def day_windows(client, monday, day: int) -> list[tuple[str, str, str]]:
    """A day's windows this week as rows for `windows`."""
    store = client.app.state.store
    stored = week_windows(store.settings(), store.edits(_date(monday)))[day]
    return [(w.name, format_clock(w.start), format_clock(w.end)) for w in stored]


def block(client, monday, day: int, start, end, **kwargs):
    """Blocked time added to what the day has (it has to lie in a window, as Edit times asks)."""
    had = [(b.start, b.end) for b in client.app.state.store.edits(_date(monday)).blocked if b.weekday == day]
    return save(client, monday, blocked(day, *had, (start, end)), **kwargs)


def add_activity(client, monday, activity: str, day: int, start, minutes: int | None = None, **kwargs):
    """An other activity added to what the day has, at its usual length unless ``minutes`` says another."""
    store = client.app.state.store
    settings = store.settings()
    rows = [
        (o.activity, o.start, _end(o.start, o.minutes or settings.activity(o.activity).minutes))
        for o in occurrences_for(settings, store.edits(_date(monday)))
        if o.weekday == day
    ]
    usual = settings.activity(activity)
    length = minutes or (usual.minutes if usual else 60)
    return save(client, monday, activities(day, *rows, (activity, start, _end(start, length))), **kwargs)


def _end(start, minutes: int) -> str:
    at = datetime.combine(date(2000, 1, 3), datetime.strptime(_clock(start), "%H:%M").time())
    return format_clock((at + timedelta(minutes=minutes)).time())


def _clock(value) -> str:
    if not isinstance(value, str):
        return format_clock(value)
    return value[:-3] if value.count(":") == 2 else value  # "06:00:00", a time as str() gives it


def _iso(monday) -> str:
    """The week's Monday, from a date, its ISO text or the week's address ("/week/2027-01-04")."""
    return monday.rsplit("/", 1)[-1] if isinstance(monday, str) else monday.isoformat()


def _date(monday) -> date:
    return date.fromisoformat(_iso(monday))
