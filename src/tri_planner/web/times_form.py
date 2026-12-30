"""Edit times on the Week page (docs/design/screens/hours-drag.html): every stretch of time a week can change, set
on the week by the hour instead of typed into three forms. One mode of the calendar (``?times=<kind>``) with four
kinds of time, one at a time:

- ``windows``: a day's training windows (`windows_form.set_day_windows`), with Same windows on for the day picked;
- ``blocked``: blocked time in a window, which changes the window's times when it reaches its start or end;
- ``activity``: an other activity this week (`WeekEdits.activities`), at any length and on any day still to come;
- ``hours``: a place's opening hours on single days (`hours_form.set_week_hours`), one place at a time.

**The bar is the form.** Above the grid, it holds every kind's stretches on every day still to come as fields
(`context`): a from, a to, Remove, and a name for a new window or activity. `static/week-times.js` draws them on the
grid and writes a drag back into them; without it the fields are typed, a day and a kind are shown with a button that
posts the form back as it is (`show`), and nothing differs in what is saved. Nothing is stored until Save and
re-plan the week: `save` reads the whole form, changes the week's edits for each day and kind that differs from what
is stored, and the week re-plans once. Each day and place changed stays its own change, with its own Undo.

**What can't be** is refused with the field it is about (`FieldError`), and the bar comes back as posted with the
reason at that field: a time that can't be read, two windows, blocks or open stretches of a day that overlap (they may
touch), a window or open stretch under 30 minutes, blocked time or an activity under 15 (`SHORTEST`), blocked time
outside every window. Hours or windows that leave a session without a place are allowed: the re-plan moves it, and
the bar names it before Save (`week-times.js`, from the sessions in `context`'s data).

Days that are over can't change, and a day away keeps the trip's windows (changed with the trip, `away_form.py`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..core.settings import DAY_FULL, DAY_NAMES, Facility, FieldError, Settings, TimeRange, parse_clock
from ..core.wording import hours_minutes
from ..planning.places import indoor_place
from ..planning.planner import HOME, Occurrence, WeekEdits, occurrences_for, week_windows
from ..planning.sessions import Sport
from ..planning.week_types import Placement, Schedule, clock, minute_of
from . import hours_form
from .windows_form import same_days, set_day_windows

# The form on the Week page, and the kinds of time it sets: what the switch says, and on a phone.
TIMES_FORM = "times-form"
KINDS = {"windows": "Windows", "blocked": "Blocked time", "activity": "Other activity", "hours": "Opening hours"}
SHORT = {"windows": "Windows", "blocked": "Blocked", "activity": "Activity", "hours": "Hours"}
# The shortest stretch of each kind, in minutes, and what a refusal calls it.
SHORTEST = {"windows": 30, "blocked": 15, "activity": 15, "hours": 30}
_WHAT = {"windows": "a window", "blocked": "blocked time", "activity": "an activity", "hours": "open hours"}
_ADD = {"windows": "Add a window", "blocked": "Block time", "activity": "Add an activity", "hours": "Add hours"}
TAP = {"windows": "a window", "blocked": "a block", "activity": "an activity", "hours": "a stretch"}
STEP = 15  # minutes: what a drag and the arrow keys step by
_ICONS = {
    Facility.POOL.value: "pool",
    Facility.OPEN_WATER.value: "swim",
    Facility.GYM.value: "strength",
    Facility.TRACK.value: "run",
    HOME: "indoor",
}
_SPORT = {
    Facility.POOL.value: "swim",
    Facility.OPEN_WATER.value: "swim",
    Facility.GYM.value: "strength",
    Facility.TRACK.value: "run",
    HOME: "bike",
}


def _minute(text: str) -> int | None:
    """The minute of the day a field holds; None when it can't be read."""
    try:
        return minute_of(parse_clock(text))
    except ValueError:
        return None


def clock_text(minute: int) -> str:
    return f"{minute // 60}:{minute % 60:02d}"


def _span(a: int, b: int) -> str:
    return f"{clock_text(a)}–{clock_text(b)}"


@dataclass
class Row:
    """One stretch as the bar holds it: its times as typed, its name (a window's, or an activity's id), whether it
    is removed, and the minutes it has in the stored week (``was``, "1050-1260"; empty for a new one)."""

    start: str
    end: str
    name: str = ""
    removed: bool = False
    was: str = ""
    new: bool = False
    index: int = 0

    @property
    def minutes(self) -> tuple[int, int] | None:
        a, b = _minute(self.start), _minute(self.end)
        return None if a is None or b is None else (a, b)


@dataclass
class Group:
    """The stretches of one kind on one day (of one place, for opening hours). ``locked`` says why they can't
    change: the day is "over", or "away" (its windows are the trip's)."""

    kind: str
    day: int
    rows: list[Row] = field(default_factory=list)
    place: str = ""
    locked: str = ""

    @property
    def prefix(self) -> str:
        """What its fields' names start with: ``w3`` (Thursday's windows), ``h4_pool``."""
        return f"{self.kind[0]}{self.day}" + (f"_{self.place}" if self.place else "")

    def name(self, row: Row, part: str) -> str:
        return f"{self.prefix}_{row.index}_{part}"

    @property
    def live(self) -> list[Row]:
        return [r for r in self.rows if not r.removed]

    @property
    def signature(self) -> list[tuple]:
        """What the stretches come to, to tell a day that changed from one that didn't."""
        named = self.kind in ("windows", "activity")
        return sorted((r.name if named else "", *(r.minutes or (-1, -1))) for r in self.live)


def _row(a, b, name: str = "", **more) -> Row:
    a, b = minute_of(a), minute_of(b)
    return Row(clock_text(a), clock_text(b), name, was=f"{a}-{b}", **more)


def stored(settings: Settings, edits: WeekEdits, first_open: int) -> list[Group]:
    """Every group of the week as it is stored: the windows in force (and the usual ones a day removed, to
    restore), its blocked time, its other activities, and each place's hours in force."""
    windows = week_windows(settings, edits)
    away = edits.away_days()
    activities = occurrences_for(settings, edits)
    out: list[Group] = []
    for d in range(7):
        over = "over" if d < first_open else ""
        trip = over or ("away" if d in away else "")
        rows = [_row(w.start, w.end, w.name) for w in windows[d]]
        if not trip:
            names = {w.name for w in windows[d]}
            rows += [
                Row(clock_text(minute_of(u.start)), clock_text(minute_of(u.end)), u.name, removed=True)
                for u in settings.windows(d)
                if u.name not in names
            ]
        out.append(Group("windows", d, rows, locked=trip))
        out.append(Group("blocked", d, [_row(b.start, b.end) for b in edits.blocked if b.weekday == d], locked=trip))
        rows = []
        for o in activities:
            a = settings.activity(o.activity)
            if o.weekday == d and a is not None:
                at = minute_of(o.start)
                end = min(at + (o.minutes or a.minutes), 24 * 60 - 1)
                rows.append(Row(clock_text(at), clock_text(end), a.id, was=f"{at}-{end}"))
        out.append(Group("activity", d, rows, locked=over))
        for place in hours_form.places(settings):
            ranges = hours_form.in_force(settings, edits, place, d)
            out.append(Group("hours", d, [_row(r.start, r.end) for r in ranges], place, over))
    for g in out:
        g.rows.sort(key=lambda r: r.minutes or (0, 0))
        for i, r in enumerate(g.rows):
            r.index = i
    return out


def posted(groups: list[Group], form: dict) -> list[Group]:
    """The groups as the form holds them. A group the form doesn't have (``<prefix>_rows``), or that can't change,
    is as stored."""
    out = []
    for g in groups:
        p = g.prefix
        if g.locked or f"{p}_rows" not in form:
            out.append(g)
            continue
        found = sorted({int(m.group(1)) for k in form if (m := re.fullmatch(rf"{re.escape(p)}_(\d+)_start", k))})
        rows = [
            Row(
                str(form.get(f"{p}_{i}_start") or "").strip(),
                str(form.get(f"{p}_{i}_end") or "").strip(),
                str(form.get(f"{p}_{i}_name") or "").strip(),
                f"{p}_{i}_removed" in form,
                str(form.get(f"{p}_{i}_was") or ""),
                f"{p}_{i}_new" in form,
                i,
            )
            for i in found
        ]
        out.append(Group(g.kind, g.day, rows, g.place))
    return out


def _next_index(g: Group) -> int:
    return max((r.index for r in g.rows), default=-1) + 1


def add_row(settings: Settings, groups: list[Group], kind: str, day: int, place: str = "") -> None:
    """Add for the page without JavaScript: a new stretch of an hour at the first free time of the day (in its
    first window with room, for blocked time), to adjust in its fields."""
    g = next((g for g in groups if (g.kind, g.day, g.place) == (kind, day, place) and not g.locked), None)
    if g is None:
        return
    taken = sorted(r.minutes for r in g.live if r.minutes)
    spans = [(6 * 60, 22 * 60)]
    if kind == "blocked":
        windows = next(w for w in groups if w.kind == "windows" and w.day == day)
        spans = sorted(r.minutes for r in windows.live if r.minutes)
    name, length = "", 60
    if kind == "activity":
        if not settings.activities:
            return
        name, length = settings.activities[0].id, settings.activities[0].minutes
    for lo, hi in spans:
        at = lo
        for a, b in [*taken, (hi, hi)]:
            if a - at >= min(length, hi - lo) and at + min(length, hi - lo) <= hi:
                end = min(at + length, hi, a) if kind != "activity" else at + length
                g.rows.append(
                    Row(clock_text(at), clock_text(min(end, 24 * 60 - 1)), name, new=True, index=_next_index(g))
                )
                return
            at = max(at, b)


def back_to_usual(settings: Settings, groups: list[Group], day: int, place: str) -> None:
    """A place's usual hours on a day, in the bar (Back to the usual hours): stored when the form is saved."""
    for g in groups:
        if (g.kind, g.day, g.place) == ("hours", day, place) and not g.locked:
            g.rows = [_row(r.start, r.end) for r in hours_form.usual_hours(settings, place, day)]
            for i, r in enumerate(g.rows):
                r.index = i


# Saving


def _read(g: Group, r: Row, where: str) -> tuple[int, int]:
    """A stretch's minutes, or the refusal at its field: a time that can't be read, an end not after the start, or a
    stretch shorter than its kind can be."""
    out = []
    for part, text in (("start", r.start), ("end", r.end)):
        try:
            out.append(minute_of(parse_clock(text)))
        except ValueError as e:
            raise FieldError(f"{where}: {e}", g.name(r, part)) from e
    what = _WHAT[g.kind]
    if out[1] <= out[0]:
        verb = "have" if g.kind == "hours" else "has"
        raise FieldError(
            f"{where}: {what} {verb} to end after {'they start' if verb == 'have' else 'it starts'}.", g.name(r, "end")
        )
    if out[1] - out[0] < SHORTEST[g.kind]:
        verb = "are" if g.kind == "hours" else "is"
        raise FieldError(f"{where}: {what} {verb} at least {SHORTEST[g.kind]} minutes.", g.name(r, "end"))
    return out[0], out[1]


def _apart(g: Group, spans: list[tuple[int, int, Row]], where: str, what: str) -> None:
    """Two stretches of a day may touch, not overlap: the refusal is at the later one's start."""
    ordered = sorted(spans, key=lambda s: s[:2])
    for (_, end, _), (start, _, later) in zip(ordered, ordered[1:], strict=False):
        if start < end:
            raise FieldError(f"{where}: {what} overlap.", g.name(later, "start"))


def _save_windows(settings: Settings, edits: WeekEdits, g: Group, also: list[int]) -> None:
    """A day's windows, through `windows_form.set_day_windows`, its refusals at this form's
    fields."""
    where = DAY_FULL[g.day]
    sub: dict[str, str] = {}
    for k, r in enumerate(g.rows):
        sub |= {f"w_{k}_name": r.name, f"w_{k}_start": r.start, f"w_{k}_end": r.end}
        if r.removed:
            sub[f"w_{k}_removed"] = "on"
        elif r.minutes and 0 < r.minutes[1] - r.minutes[0] < SHORTEST["windows"]:
            raise FieldError(f"{where}: a window is at least {SHORTEST['windows']} minutes.", g.name(r, "end"))
    try:
        set_day_windows(settings, edits, g.day, sub, also)
    except FieldError as e:
        m = re.fullmatch(r"w_(\d+)_(\w+)", e.field or "")
        named = next((r for r in g.live if r.new), None)
        to = g.name(g.rows[int(m.group(1))], m.group(2)) if m else g.name(named, "name") if named else ""
        raise FieldError(str(e), to) from e


def _save_blocked(settings: Settings, edits: WeekEdits, g: Group) -> None:
    """A day's blocked time. What it had and keeps stays as it is; a new or changed stretch is blocked under the day
    editor's rule (`set_day_windows`): inside a window it is blocked time, at a window's start or end it changes the
    window's times."""
    where = DAY_FULL[g.day]
    spans = [(*_read(g, r, where), r) for r in g.live]
    _apart(g, spans, where, "two blocked times")
    old = [b for b in edits.blocked if b.weekday == g.day]
    times = {(a, b) for a, b, _ in spans}
    untouched = [b for b in old if (minute_of(b.start), minute_of(b.end)) in times]
    kept = {(minute_of(b.start), minute_of(b.end)) for b in untouched}
    windows = week_windows(settings, edits)[g.day]
    fresh = []
    for a, b, r in spans:
        if (a, b) in kept:
            continue
        if not any(a < minute_of(w.end) and b > minute_of(w.start) for w in windows):
            raise FieldError(f"{where}: blocked time has to be in a training window.", g.name(r, "start"))
        fresh.append((a, b))
    sub = {f"b_{j}_remove": "on" for j in range(len(old))}
    for k, w in enumerate(windows):
        sub |= {
            f"w_{k}_name": w.name,
            f"w_{k}_start": clock_text(minute_of(w.start)),
            f"w_{k}_end": clock_text(minute_of(w.end)),
        }
    set_day_windows(settings, edits, g.day, sub, more_blocks=fresh, untouched=untouched)


def _save_activities(settings: Settings, edits: WeekEdits, groups: list[Group], first_open: int) -> None:
    """The week's other activities: those of the days that are over as they were, then the form's."""
    week = [o for o in occurrences_for(settings, edits) if o.weekday < first_open]
    for g in groups:
        where = DAY_FULL[g.day]
        for r in g.live if not g.locked else []:
            a = settings.activity(r.name)
            if a is None:
                raise FieldError(f"{where}: pick which activity it is.", g.name(r, "name"))
            start, end = _read(g, r, where)
            if end - start > 600:
                raise FieldError(f"{where}: an activity is at most 10 hours.", g.name(r, "end"))
            o = Occurrence(
                activity=a.id,
                weekday=g.day,
                start=clock(start),
                minutes=None if end - start == a.minutes else end - start,
            )
            if not any(o.same_time(x) for x in week):
                week.append(o)
    usual = occurrences_for(settings, WeekEdits(activities=week)) == occurrences_for(settings, None)
    edits.activities = None if usual else week


def _save_hours(
    settings: Settings, edits: WeekEdits, groups: list[Group], first_open: int, schedule: Schedule | None
) -> None:
    """Each changed day of each place, as the text Opening hours this week reads (`hours_form.set_week_hours`)."""
    sub: dict[str, str] = {}
    for g in groups:
        where = f"{hours_form.place_name(settings, g.place)} on {DAY_FULL[g.day]}"
        spans = [(*_read(g, r, where), r) for r in g.live]
        _apart(g, spans, where, "two of its open hours")
        ranges = [TimeRange(start=clock(a), end=clock(b)) for a, b, _ in sorted(spans, key=lambda s: s[:2])]
        sub[hours_form.field(g.place, g.day)] = hours_form.hours_text(g.place, ranges)
    hours_form.set_week_hours(settings, edits, sub, first_open, schedule)


def picked_day(value, first_open: int) -> int:
    """The day the bar shows: the one asked for when it is still to come, else the first that is."""
    text = str(value if value is not None else "")
    return int(text) if text.isdigit() and first_open <= int(text) <= 6 else min(first_open, 6)


def save(settings: Settings, edits: WeekEdits, form: dict, first_open: int, schedule: Schedule | None = None) -> int:
    """Edit times, saved: every day and kind of the form that differs from the stored week goes into its edits, in
    the order they depend on one another (windows, the blocked time in them, activities, hours). Raises `FieldError`
    for what can't be, having changed nothing that is stored (the caller saves the edits only when all of it holds).
    Returns how many days and places changed."""
    before = stored(settings, edits, first_open)
    now = posted(before, form)
    changed = [b for a, b in zip(before, now, strict=True) if not b.locked and a.signature != b.signature]
    day = picked_day(form.get("day"), first_open)
    also = same_days(edits, day, form, first_open)
    windows = [g for g in changed if g.kind == "windows" and not (also and g.day in also)]
    if also and not any(g.day == day for g in windows):
        windows += [g for g in now if g.kind == "windows" and g.day == day and not g.locked]
    for g in sorted(windows, key=lambda g: g.day == day):  # the day whose windows go to others last: it decides
        _save_windows(settings, edits, g, also if g.day == day else [])
    for g in changed:
        if g.kind == "blocked":
            _save_blocked(settings, edits, g)
    if any(g.kind == "activity" for g in changed):
        _save_activities(settings, edits, [g for g in now if g.kind == "activity"], first_open)
    if hours := [g for g in changed if g.kind == "hours"]:
        _save_hours(settings, edits, hours, first_open, schedule)
    return len({(g.kind, g.day, g.place) for g in changed}) + (len(also) if also and not changed else 0)


# The page


def place_of(settings: Settings, p: Placement) -> str:
    """The place whose opening hours a session depends on (`hours_form.places`), or "" outdoors and away."""
    sport = p.session.sport
    if sport is Sport.SWIM:
        return (Facility.OPEN_WATER if p.in_open_water else Facility.POOL).value
    if sport is Sport.STRENGTH:
        return "" if p.session.swapped_from else Facility.GYM.value
    if not p.indoor or p.away:
        return ""
    there = indoor_place(settings, p)
    return there.value if there is not None else HOME


def _head(g: Group, was: Group, place_name: str, activities: dict[str, str]) -> dict:
    """What a day says under its date while its times are edited: what it has, or that it changed."""
    if g.locked:
        return {"text": "Over" if g.locked == "over" else "Away", "icon": "blocked" if g.locked == "over" else "away"}
    n = len(g.live)
    if g.signature != was.signature:
        if g.kind == "hours" and not n:
            return {"text": f"{place_name} closed", "icon": "edit", "cls": "shut"}
        return {"text": "Changed", "icon": "edit", "cls": "chg"}
    if g.kind == "windows":
        return {"text": f"{n} window{'s' if n != 1 else ''}" if n else "No windows"}
    if g.kind == "blocked":
        return {"text": f"{n} blocked" if n else "Nothing blocked"}
    if g.kind == "activity":
        return {"text": ", ".join(activities.get(r.name, "Activity") for r in g.live) or "Nothing else"}
    if n == 1 and g.live[0].minutes == (0, 24 * 60 - 1):
        return {"text": "Open any time"}
    return {"text": "Open " + ", ".join(r.start for r in g.live) if n else "Closed"}


def _row_view(
    g: Group, r: Row, usual: tuple[int, int] | None, title: str, label: str, problem: FieldError | None
) -> dict:
    """A stretch's fields, with what it says under them: why it is refused, that it is new, or its usual times."""
    now = r.minutes
    bad = None
    if problem is not None and (m := re.fullmatch(rf"{re.escape(g.prefix)}_{r.index}_(\w+)", problem.field or "")):
        bad = m.group(1)
    moved = bool(r.was) and now is not None and r.was != f"{now[0]}-{now[1]}"
    note = ""
    if bad:
        note = str(problem)
    elif r.new or not r.was and not r.removed:
        note = "New · this week only"
    elif usual is not None and now is not None and now != usual:
        note = f"Usually {_span(*usual)}"
    return {
        "p": f"{g.prefix}_{r.index}",
        "name": r.name,
        "title": title,
        "label": label,
        "start": r.start,
        "end": r.end,
        "removed": r.removed,
        "was": r.was,
        "new": r.new,
        "usual": _span(*usual) if usual else "",
        "bad": bad,
        "cls": "bad" if bad else "changed" if (r.new or moved) and not r.removed else "",
        "note": note,
        "gone": f"{r.start}–{r.end} · removed this week",
    }


HINTS = {
    "windows": (
        "Drag a window's edge to change when it starts or ends, or drag in the grey to add one. Everything snaps to "
        "15 minutes. The fields above hold the same times: type in them instead, or press <kbd>↑</kbd> <kbd>↓</kbd> "
        "in one."
    ),
    "blocked": (
        "Drag inside a window to block part of it. Drag a block to move it, an edge to resize it. Blocking a "
        "window's start or end changes the window's times instead."
    ),
    "activity": (
        "Press on a day where the activity starts. Drag one to another time or day, or its lower edge to make it "
        "longer or shorter. Your usual activities stay in Settings."
    ),
    "hours": (
        "Drag an edge to change when {the} opens or closes on a day, drag in the grey to add hours, or drag a "
        "stretch shut to close it.{folded} Your usual hours stay in Settings."
    ),
    "keys": (
        "With the keyboard: the day, then each time field, then {add}. In the grid, Tab goes through the edges of the "
        "day's {things} in order; each is a slider that says “<span data-example>{example}</span>”. <kbd>Enter</kbd> "
        "on {add} adds an hour at the first free time, to adjust."
    ),
    "typed": (
        "A dragged edge stops before it can overlap; a typed time is kept as typed and marked, so it can be corrected."
    ),
}


def context(
    settings: Settings,
    edits: WeekEdits,
    schedule: Schedule,
    monday: date,
    first_open: int,
    params,
    form: dict | None = None,
    problem: FieldError | None = None,
    folded: list[str] = (),
) -> dict:
    """What the bar and the grid show while times are edited: ``params`` is the page's query (the kind, the day,
    the place), ``form`` what was posted when the bar comes back (to show another day or kind without JavaScript, or
    refused with ``problem``), ``folded`` the hours the calendar folds away and this mode opens ("12:00–16:00")."""
    before = stored(settings, edits, first_open)
    groups = before
    source = params
    if form is not None:
        groups = posted(before, form)
        source = form
        if (op := str(form.get("add") or "")).count(":") == 2:
            kind, d, place = op.split(":")
            add_row(settings, groups, kind, picked_day(d, first_open), place)
        if (op := str(form.get("usual") or "")).count(":") == 1:
            d, place = op.split(":")
            back_to_usual(settings, groups, picked_day(d, first_open), place)
    places = hours_form.places(settings)
    kind = str(form.get("show_kind") or form.get("kind") or "") if form is not None else str(params.get("times") or "")
    kind = kind if kind in KINDS else "windows"
    if kind == "hours" and not places:
        kind = "windows"
    day = picked_day(source.get("day"), first_open)
    place = str((form.get("show_place") or form.get("place") or "") if form is not None else params.get("place") or "")
    place = place if place in places else (places[0] if places else "")
    if problem is not None and problem.field:
        # The bar opens on the day, kind and place of the field that is refused.
        about = next((g for g in groups if re.match(rf"{re.escape(g.prefix)}_\d+_", problem.field)), None)
        if about is not None:
            kind, day, place = about.kind, about.day, about.place or place
    was = {(g.kind, g.day, g.place): g for g in before}
    activities = {a.id: a.name for a in settings.activities}
    dates = [monday + timedelta(days=d) for d in range(7)]
    views = []
    for g in groups:
        if g.locked:
            continue
        usual_ranges: list[tuple[int, int]] = []
        if g.kind == "hours":
            usual_ranges = [
                (minute_of(r.start), minute_of(r.end)) for r in hours_form.usual_hours(settings, g.place, g.day)
            ]
        usual_windows = {w.name: (minute_of(w.start), minute_of(w.end)) for w in settings.windows(g.day)}
        rows = []
        place_label = hours_form.place_name(settings, g.place) if g.place else ""
        for n, r in enumerate(g.rows):
            usual = None
            title, label = "", place_label or "blocked time"
            if g.kind == "windows":
                usual, title, label = usual_windows.get(r.name), r.name, r.name or "New window"
            elif g.kind == "hours" and not r.new and len(usual_ranges) == len(g.rows):
                usual = usual_ranges[n]
            elif g.kind == "blocked":
                title = "Busy"
            elif g.kind == "activity":
                title = label = activities.get(r.name, "Activity")
            rows.append(_row_view(g, r, usual, title, label, problem))
        blank = Row("", "", settings.activities[0].id if g.kind == "activity" and settings.activities else "", new=True)
        blank.index = "N"
        views.append(
            {
                "blank": _row_view(g, blank, None, "", place_label or "New", None),
                "closed": g.kind == "hours" and not g.live,
                "usually_closed": g.kind == "hours" and not usual_ranges,
                "kind": g.kind,
                "day": g.day,
                "place": g.place,
                "prefix": g.prefix,
                "rows": rows,
                "shown": (g.kind, g.day, g.place) == (kind, day, place if g.kind == "hours" else ""),
                "add": _ADD[g.kind],
                "usual": hours_form.hours_text(g.place, hours_form.usual_hours(settings, g.place, g.day))
                if g.kind == "hours"
                else "",
            }
        )
    changed = {(g.kind, g.day, g.place) for g in groups if g.signature != was[(g.kind, g.day, g.place)].signature}
    away = edits.away_days()
    shown = {g.day: g for g in groups if g.kind == kind and g.place == (place if kind == "hours" else "")}
    name = hours_form.place_name(settings, place) if place else ""
    heads = [_head(shown[d], was[(kind, d, shown[d].place)], name, activities) for d in range(7)]
    n = len({d for _, d, _ in changed})
    the = hours_form.the_place(settings, place) if place else "the place"
    things = {"windows": "windows", "blocked": "blocked times", "activity": "activities", "hours": "open hours"}
    words = {
        "the": the,
        "add": _ADD[kind],
        "things": things[kind],
        "example": "Evening starts, 18:30",
        "folded": f" The hours that were folded away ({', '.join(folded)}) are open while you edit." if folded else "",
    }
    of_what = {
        "windows": "windows",
        "blocked": "blocked time",
        "activity": "other activities",
        "hours": f"{name.lower()} hours",
    }
    return {
        "kind": kind,
        "day": day,
        "place": place,
        "the": the,
        "tap": TAP[kind],
        "kinds": [{"key": k, "label": label, "short": SHORT[k], "on": k == kind} for k, label in KINDS.items()],
        "places": [
            {"key": p, "name": hours_form.place_name(settings, p), "icon": _ICONS.get(p, "outdoor"), "on": p == place}
            for p in places
        ],
        "days": [(d, dates[d].strftime("%A, %b %-d")) for d in range(first_open, 7)],
        "groups": views,
        "label": f"{DAY_FULL[day]}'s {of_what[kind]}",
        "same": [
            {
                "day": d,
                "short": DAY_NAMES[d],
                "full": DAY_FULL[d],
                "off": "over" if d < first_open else "away" if d in away else "",
                # As posted, or the days that got this day's windows with it the last time (one change, `window_group`).
                "picked": f"same_{d}" in form if form is not None else d != day and d in edits.window_group(day),
            }
            for d in range(7)
        ],
        "same_shown": kind == "windows" and ("windows", day, "") in changed,
        "changed": n,
        "count": (
            "Fix 1 time to save"
            if problem is not None
            else f"{n} day{'s' if n != 1 else ''} changed"
            if n
            else "No changes yet"
        ),
        "problem": str(problem) if problem is not None and not problem.field else "",
        "refused": problem is not None,
        "heads": heads,
        "hint": "typed" if problem is not None else kind,
        "hints": {k: v.format(**words) for k, v in HINTS.items()},
        "side": " · ".join(_span(*r.minutes) for r in shown[day].live if r.minutes) or "Nothing here",
        "data": {
            "first": first_open,
            "step": STEP,
            "shortest": SHORTEST,
            "days": DAY_FULL,
            "short": DAY_NAMES,
            "away": sorted(away),
            "add": _ADD,
            "hints": {
                k: v.format(**{**words, "the": "{the}", "add": "{add}", "things": "{things}"}) for k, v in HINTS.items()
            },
            "things": things,
            "tap": TAP,
            "sessions": [
                {
                    "day": p.day,
                    "from": minute_of(p.start),
                    "to": minute_of(p.start) + p.minutes,
                    "name": p.session.name,
                    "place": place_of(settings, p),
                }
                for p in schedule.placements
                if p.minutes and p.day >= first_open
            ],
            "windows": [
                [{"name": w.name, "from": minute_of(w.start), "to": minute_of(w.end)} for w in settings.windows(d)]
                for d in range(7)
            ],
            "activities": [
                {"id": a.id, "name": a.name, "minutes": a.minutes, "words": hours_minutes(a.minutes)}
                for a in settings.activities
            ],
            "places": {
                p: {
                    "name": hours_form.place_name(settings, p),
                    "the": hours_form.the_place(settings, p),
                    "sport": _SPORT.get(p, "other"),
                    "usual": [
                        [[minute_of(r.start), minute_of(r.end)] for r in hours_form.usual_hours(settings, p, d)]
                        for d in range(7)
                    ],
                    "past": [
                        [[minute_of(r.start), minute_of(r.end)] for r in hours_form.in_force(settings, edits, p, d)]
                        for d in range(first_open)
                    ],
                }
                for p in places
            },
        },
    }
