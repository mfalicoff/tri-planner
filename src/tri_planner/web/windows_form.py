"""The Week page's day editor: what it shows of a day's training windows, and reading its form into the week's edits."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass

from pydantic import ValidationError

from ..core.settings import (
    DAY_NAMES,
    FieldError,
    Settings,
    Window,
    check_windows,
    parse_clock,
)
from ..planning.planner import (
    BlockedTime,
    WeekEdits,
)
from ..planning.week_types import Schedule, clock, minute_of
from .words import DAY_FULL_NAMES, error_message

# The day editor's form, on desktop and in the phone's sheet.
EDITOR_FORMS = ("editor", "sheet-editor")


@dataclass(frozen=True)
class WeekRejected:
    """A Week page edit that was refused: the message, the field it is about (when known) and the forms on the page
    that show what was posted."""

    message: str
    field: str | None = None
    forms: tuple[str, ...] = ()

    @classmethod
    def of(cls, e: Exception, forms: tuple[str, ...] = ()) -> WeekRejected:
        if isinstance(e, KeyError):
            return cls(f"Fill in {e.args[0] if e.args else 'every field'}.", None, forms)
        return cls(error_message(e), e.field if isinstance(e, FieldError) else None, forms)


@contextmanager
def field_named(name: str):
    """Errors inside are about the form field `name`."""
    try:
        yield
    except FieldError:
        raise
    except (ValueError, ValidationError) as e:
        raise FieldError(error_message(e), name) from e


def same_days(edits: WeekEdits, day: int, form: dict, first_open: int) -> list[int]:
    """The other days picked under Same windows on (``same_{d}``): days of this week still to come, not away."""
    picked = sorted(d for d in range(7) if f"same_{d}" in form and d != day)
    if any(d < first_open for d in picked):
        raise ValueError("Days that are over can't change.")
    away = edits.away_days()
    if any(d in away for d in picked):
        raise ValueError("A day away has the trip's windows: change it with the trip.")
    return picked


def set_day_windows(
    settings: Settings,
    edits: WeekEdits,
    day: int,
    form: dict,
    also: list[int] = (),
    *,
    more_blocks: list[tuple[int, int]] = (),
    untouched: list[BlockedTime] = (),
) -> None:
    """A day's windows for one week, from the Week page's editor.

    Each row ``w_{i}_name|start|end`` is a window unless ``w_{i}_removed``; ``w_{i}_block_start|end`` blocks part of
    it. Blocking a window's start or end changes its times; a block in the middle stays blocked time. The day's
    blocked time ``b_{j}`` stays unless ``b_{j}_remove``, or it now falls outside every window. ``new_*`` adds a
    window. The same windows as usual drop the change; the blocked time the day had is kept for Undo.

    ``also`` are other days of the week that get the same windows (Same windows on), replacing their own change this
    week: one change with the edited day, with one Undo (`WeekEdits.window_groups`).

    Edit times (`times_form.py`) blocks any number of stretches of a day with ``more_blocks`` (minutes of the day,
    under the same rule as ``w_{i}_block_*``), and keeps the day's blocked time it didn't change as it is
    (``untouched``), wherever it lies.
    """
    where = DAY_FULL_NAMES[day]
    windows: list[Window] = []
    blocks: list[tuple[int, int]] = []
    old = [b for b in edits.blocked if b.weekday == day]
    for j, b in enumerate(old):
        if f"b_{j}_remove" not in form:
            blocks.append((minute_of(b.start), minute_of(b.end)))
    i = 0
    rows: list[tuple[Window, str]] = []  # each window and its row in the editor
    while f"w_{i}_start" in form:
        if f"w_{i}_removed" not in form:
            rows.append((_editor_window(form, f"w_{i}", where), f"w_{i}"))
            bs, be = str(form.get(f"w_{i}_block_start") or "").strip(), str(form.get(f"w_{i}_block_end") or "").strip()
            if bs and be:
                start = _editor_clock(form, f"w_{i}_block_start", where)
                end = _editor_clock(form, f"w_{i}_block_end", where)
                if end <= start:
                    raise FieldError(f"{where}: blocked time has to end after it starts.", f"w_{i}_block_end")
                blocks.append((start, end))
        i += 1
    if str(form.get("new_start") or "").strip() or str(form.get("new_end") or "").strip():
        rows.append((_editor_window(form, "new", where), "new"))
    blocks += more_blocks
    _check_editor_windows(rows, where)
    kept_blocks: list[tuple[int, int]] = []
    for w, _ in rows:
        a, b = minute_of(w.start), minute_of(w.end)
        for bs, be in blocks:
            if bs <= a < be:
                a = max(a, be)
            elif bs < b <= be:
                b = min(b, bs)
        for bs, be in blocks:
            if a < bs and be < b:
                kept_blocks.append((bs, be))
        if b > a:
            windows.append(w.model_copy(update={"start": clock(a), "end": clock(b)}))
    windows = check_windows(windows, where)
    blocked = [BlockedTime(weekday=day, start=clock(a), end=clock(b)) for a, b in sorted(set(kept_blocks))]
    blocked = sorted([*untouched, *(b for b in blocked if b not in untouched)], key=lambda b: b.start)
    if day not in edits.replaced_blocked and day not in edits.windows:
        edits.replaced_blocked[day] = old
    edits.commute_kept = [d for d in edits.commute_kept if d != day]  # new windows, the rule decides again
    edits.blocked = [b for b in edits.blocked if b.weekday != day] + blocked
    if windows == settings.windows(day):  # the usual windows: any block in the middle stays as blocked time
        edits.windows.pop(day, None)
        edits.replaced_blocked.pop(day, None)
    else:
        edits.windows[day] = windows
    edits.ungroup({day, *also})
    for d in also:
        _same_windows(settings, edits, d, windows)
    changed = [d for d in sorted({day, *also}) if d in edits.windows]
    if len(changed) > 1:
        edits.window_groups.append(changed)


def _same_windows(settings: Settings, edits: WeekEdits, day: int, windows: list[Window]) -> None:
    """Another day of the week with these windows: its blocked time inside them stays, the rest goes (kept for Undo,
    as the day had it before its windows changed)."""
    old = [b for b in edits.blocked if b.weekday == day]
    if day not in edits.replaced_blocked and day not in edits.windows:
        edits.replaced_blocked[day] = old
    edits.commute_kept = [d for d in edits.commute_kept if d != day]
    inside = [b for b in old if any(w.start <= b.start and b.end <= w.end for w in windows)]
    edits.blocked = [b for b in edits.blocked if b.weekday != day] + inside
    if windows == settings.windows(day):
        edits.windows.pop(day, None)
        edits.replaced_blocked.pop(day, None)
    else:
        edits.windows[day] = list(windows)


def describe_same(settings: Settings, day: int, windows: list[Window], sep: str = ", ") -> str:
    """The windows a change gives, against ``day``'s usual ones: "no morning or evening, after shift 14:45–20:00"."""
    usual = settings.windows(day)
    now = {w.name: w for w in windows}
    gone = [w.name.lower() for w in usual if w.name not in now]
    parts = ["no " + (f"{', '.join(gone[:-1])} or {gone[-1]}" if len(gone) > 1 else gone[0])] if gone else []
    for w in usual:
        if w.name in now and (now[w.name].start, now[w.name].end) != (w.start, w.end):
            parts.append(f"{w.name.lower()} {now[w.name]}")
    names = {w.name for w in usual}
    parts += [f"{w.name.lower()} {w}" for w in windows if w.name not in names]
    return sep.join(parts) or "the usual windows"


def _editor_clock(form: dict, name: str, where: str) -> int:
    """The minute of the day in the editor's field `name`; a time that can't be read is an error about that field."""
    try:
        return minute_of(parse_clock(str(form.get(name) or "")))
    except ValueError as e:
        raise FieldError(f"{where}: {e}", name) from e


def _check_editor_windows(rows: list[tuple[Window, str]], where: str) -> None:
    """Two of the editor's windows that overlap or share a name: the error is about the one added (or the later)."""
    ordered = sorted(rows, key=lambda r: r[0].start)
    for (earlier, a), (later, b) in zip(ordered, ordered[1:], strict=False):
        if later.start < earlier.end:
            row = "new" if "new" in (a, b) else b
            raise FieldError(f"{where}: {earlier.name} and {later.name} overlap.", f"{row}_start")
    names: dict[str, str] = {}
    for w, row in rows:
        if w.name.lower() in names:
            raise FieldError(f"{where}: two windows are called {w.name}.", "new_name")
        names[w.name.lower()] = row


def _editor_window(form: dict, row: str, where: str) -> Window:
    start = clock(_editor_clock(form, f"{row}_start", where))
    end = clock(_editor_clock(form, f"{row}_end", where))
    if end <= start:
        raise FieldError(f"{where}: a window has to end after it starts.", f"{row}_end")
    name = str(form.get(f"{row}_name") or "").strip() or (
        "Morning" if start.hour < 11 else "Midday" if start.hour < 15 else "Evening"
    )
    return Window(name=name[:30], start=start, end=end)


def _undo_day_windows(edits: WeekEdits, day: int) -> None:
    """A day's usual windows back, with the blocked time it had before they changed."""
    edits.windows.pop(day, None)
    edits.commute_kept = [d for d in edits.commute_kept if d != day]
    if day in edits.replaced_blocked:
        edits.blocked = [b for b in edits.blocked if b.weekday != day] + edits.replaced_blocked.pop(day)


def usual_window_names(settings: Settings) -> set[str]:
    """The names of the usual windows of any day: a row of the Week grid that isn't one is this week's only."""
    return {w.name for d in range(7) for w in settings.windows(d)}


def window_editor(
    settings: Settings,
    edits: WeekEdits,
    windows: list[list[Window]],
    day: int,
    first_open: int = 0,
    schedule: Schedule | None = None,
) -> dict:
    """What the day's window editor shows: the day's windows this week, the usual ones it removed (to restore), and
    the blocked time in each."""
    current = windows[day]
    usual = settings.windows(day)
    rows = [{"window": w, "removed": False} for w in current]
    rows += [{"window": w, "removed": True} for w in usual if w.name not in {c.name for c in current}]
    rows.sort(key=lambda r: r["window"].start)
    blocked = [b for b in edits.blocked if b.weekday == day]
    for r in rows:
        w = r["window"]
        r["usual"] = next((u for u in usual if u.name == w.name), None)
        r["blocked"] = [(j, b) for j, b in enumerate(blocked) if w.start <= b.start < w.end]
    inside = {j for r in rows for j, _ in r["blocked"]}
    group = edits.window_group(day)
    away = edits.away_days()
    same = [
        {
            "day": d,
            "short": DAY_NAMES[d],
            "full": DAY_FULL_NAMES[d],
            "fixed": d == day,
            "off": "over" if d < first_open else "away" if d in away and d != day else "",
            "picked": d in group,
        }
        for d in range(7)
    ]
    return {
        "day": day,
        "name": DAY_FULL_NAMES[day],
        "rows": rows,
        "outside": [(j, b) for j, b in enumerate(blocked) if j not in inside],
        # Same windows on: each day of the week, the edited day fixed, those over or away off.
        "same": same,
        "also": [d for d in group if d != day],
        "describe": describe_same(settings, day, current) if day in edits.windows else "",
        # The sessions in a window on each day still to come: the note names those the windows being saved leave
        # without a place ("Thursday's threshold swim … need new times").
        "sessions": [
            {
                "day": p.day,
                "window": p.window,
                "from": minute_of(p.start),
                "to": minute_of(p.start) + p.minutes,
                "name": short_name(p.session.name),
            }
            for p in (schedule.placements if schedule else [])
            if p.day >= first_open and p.minutes and p.day not in away
        ],
    }


def short_name(name: str) -> str:
    """A session as a note names it: "Strength: full body" is "strength", "Sweet-spot intervals" "sweet-spot
    intervals", "Threshold swim (CSS)" "threshold swim"."""
    name = name.split(":")[0].split(" (")[0]
    return name[:1].lower() + name[1:]
