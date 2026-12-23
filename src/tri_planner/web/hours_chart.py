"""The Season page's weekly hours chart, drawn as SVG (docs/design/screens/season.html).

One column per week of the season, stacked by sport: bike at the bottom, then swim and run (bike and run apart, as
orange and green are hard to tell apart for colour-blind readers), then strength, striped, on top. Swim, bike and run
are the weekly hours; strength is drawn but isn't counted in them.

A week that has started draws an outlined bar for everything planned and, inside it, the hours done stacked by sport;
the planned strength is striped at the top of the outline. A week ahead draws its plan stacked by sport in lighter
colours. A week not solved yet is a dashed outline at its target. A triangle marks each test week, a dashed line marks
this week, and every column links to its week, its title naming each sport's hours.

`hours_row` is a week in the chart's table view. The hours by sport are `service.planned_by_sport` and
`service.done_by_sport_by_week`: synced, logged by hand and linked, an other activity only when linked.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

from ..planning.plan import is_past
from ..planning.sessions import Week

# Bottom to top. The labels name them in race order (`WORDS`).
STACK = ("bike", "swim", "run", "strength")
COUNTED = ("swim", "bike", "run")


@dataclass(frozen=True)
class Frame:
    """Where things sit in one of the chart's two sizes (desktop and phone), in SVG units."""

    name: str  # tells the two sizes' stripe patterns apart on one page
    width: int
    height: int
    left: float
    right: float
    top: float
    zero: float  # 0 h
    labels_y: float  # week numbers
    label_x: float  # right edge of the hour labels
    gap: float  # between two planned bars
    inset: float  # between a planned bar and the done bar inside it
    spacer: float  # between two sports in a stack


DESKTOP = Frame("d", 1100, 240, 36, 1092, 10, 218, 234, 30, 4, 2, 2)
PHONE = Frame("p", 358, 190, 26, 350, 10, 168, 184, 20, 2, 1, 1)

# Week numbers are this far apart at least: every week on desktop, every 4th on a phone.
LABEL_GAP = 30


@dataclass(frozen=True)
class WeekHours:
    """One week's column: the minutes planned per sport (None: not solved), done per sport (None: not tracked) and the
    sessions dropped. Sports are swim, bike, run and strength (`service.CHART_SPORTS`)."""

    week: Week
    planned: dict[str, float] | None
    done: dict[str, float] | None
    dropped: int = 0

    @property
    def planned_hours(self) -> float:
        """The weekly hours planned (swim, bike and run): the solved week's, or its target until it is solved."""
        return self.week.hours if self.planned is None else counted(self.planned) / 60

    @property
    def bar(self) -> float:
        """The planned bar's hours, strength included."""
        return self.planned_hours + (self.planned or {}).get("strength", 0) / 60

    @property
    def done_bar(self) -> float:
        return sum((self.done or {}).values()) / 60


def counted(minutes: dict[str, float]) -> float:
    """The minutes that are weekly hours: swim, bike and run."""
    return sum(minutes.get(s, 0) for s in COUNTED)


def _r(x: float) -> str:
    return f"{round(x, 1):g}"


def hm(minutes: float) -> str:
    """As the Week page writes hours: 5 h 30, 2 h, 45 min."""
    h, m = divmod(round(minutes), 60)
    if not h:
        return f"{m} min"
    return f"{h} h {m:02d}" if m else f"{h} h"


def _sports_words(minutes: dict[str, float], total: float) -> str:
    """ "9 h 30: swim 2 h, bike 5 h 30, run 2 h; strength 1 h, not counted"."""
    parts = [f"{s} {hm(minutes[s])}" for s in COUNTED if round(minutes.get(s, 0))]
    words = hm(total) + (": " + ", ".join(parts) if parts else "")
    if round(minutes.get("strength", 0)):
        words += f"; strength {hm(minutes['strength'])}, not counted"
    return words


def _scale_top(weeks: list[WeekHours]) -> int:
    """The top of the scale: a multiple of 4 hours at or above the highest bar."""
    high = max((max(w.bar, w.done_bar) for w in weeks), default=0)
    return max(4, math.ceil(high / 4) * 4)


def chart(weeks: list[WeekHours], today: date, frame: Frame) -> dict:
    """Everything the template draws: the hour grid, each week's bars, link and label, and the Today line."""
    count = max(len(weeks), 1)
    step = (frame.right - frame.left) / count
    top_value = _scale_top(weeks)
    unit = (frame.zero - frame.top) / top_value
    every = next(n for n in (1, 2, 4, 8, 16) if step * n >= LABEL_GAP or n == 16)

    def y(hours: float) -> float:
        return frame.zero - min(hours, top_value) * unit

    def stack(minutes: dict[str, float], x: float, width: float, cls: str) -> list[dict]:
        """One rect per sport, bottom up, a spacer between two; a sport too short to show past its spacer is left
        out (its hours are in the title)."""
        shown = [s for s in STACK if minutes.get(s, 0) > 0]
        rects, base = [], 0.0
        for i, sport in enumerate(shown):
            top = base + minutes[sport] / 60
            bottom_y, top_y = y(base), y(top)
            if i < len(shown) - 1:
                top_y += frame.spacer
            if bottom_y - top_y >= 0.5:
                rects.append(
                    {
                        "cls": f"{cls} s-{sport}",
                        "sport": sport,
                        "x": _r(x),
                        "y": _r(top_y),
                        "width": _r(width),
                        "height": _r(bottom_y - top_y),
                    }
                )
            base = top
        return rects

    grid = []
    for k in range(5):
        value = top_value * k // 4
        grid.append({"y": _r(y(value)), "label_y": _r(y(value) + 4), "label": f"{value} h" if k == 4 else str(value)})

    columns = []
    today_x = None
    for i, wh in enumerate(weeks):
        w = wh.week
        x = frame.left + i * step
        centre = x + step / 2
        future = w.start > today
        if w.start <= today < w.start + timedelta(days=7):
            today_x = _r(centre)
        bar_x, bar_width = x + frame.gap / 2, step - frame.gap
        planned_y = y(wh.bar)
        has_done = wh.done is not None and not future
        outline = None
        planned_strength = None
        ahead: list[dict] = []
        if wh.planned is None or not future:
            outline = {
                "cls": "planned future" if wh.planned is None and future else "planned",
                "x": _r(bar_x),
                "y": _r(planned_y),
                "width": _r(bar_width),
                "height": _r(frame.zero - planned_y),
            }
            if wh.planned and wh.planned.get("strength"):
                strength_y = y(wh.planned_hours) - frame.spacer
                if strength_y - planned_y >= 0.5:
                    planned_strength = {
                        "x": _r(bar_x),
                        "y": _r(planned_y),
                        "width": _r(bar_width),
                        "height": _r(strength_y - planned_y),
                    }
        else:
            ahead = stack(wh.planned, bar_x, bar_width, "seg ahead")
        done = stack(wh.done or {}, bar_x + frame.inset, bar_width - 2 * frame.inset, "seg done") if has_done else []

        words = f"Week {w.number}, {w.start:%b} {w.start.day}: "
        if wh.planned is not None:
            words += "planned " + _sports_words(wh.planned, counted(wh.planned))
        elif is_past(w, today):
            words += "past, not planned"
        else:
            words += f"{hm(w.hours * 60)} target, not planned yet"
        if wh.dropped:
            words += f", {wh.dropped} {'session' if wh.dropped == 1 else 'sessions'} dropped"
        if has_done:
            words += ". Done " + _sports_words(wh.done or {}, counted(wh.done or {}))
        if w.test:
            words += ". Test week"
        columns.append(
            {
                "href": f"/week/{w.start.isoformat()}",
                "title": words,
                "hit_x": _r(x),
                "hit_width": _r(step),
                "planned": outline,
                "planned_strength": planned_strength,
                "ahead": ahead,
                "done": done,
                "test": f"M{_r(centre)} {_r(min(planned_y, y(wh.done_bar) if has_done else planned_y) - 4)} l-4 -7 h8 z"
                if w.test
                else None,
                "label": str(w.number) if i % every == 0 else None,
                "label_x": _r(centre),
            }
        )
    return {
        "frame": frame,
        "grid": grid,
        "columns": columns,
        "today_x": today_x,
        "count": len(weeks),
    }


def _h(minutes: float) -> str:
    return f"{minutes / 60:.1f}".removesuffix(".0")


def hours_row(wh: WeekHours, current: bool = False) -> dict:
    """The chart's week as a row of its table view: swim, bike, run, the weekly hours and strength, each "done of
    planned" in hours once the week has hours done, else planned (None: nothing to show)."""
    planned = wh.planned
    done = wh.done
    cells: list[tuple[str | None, str] | None] = []
    for key in (*COUNTED, "weekly", "strength"):
        if planned is None:
            p = wh.week.hours * 60 if key == "weekly" else None
        else:
            p = counted(planned) if key == "weekly" else planned.get(key, 0)
        d = None if done is None else (counted(done) if key == "weekly" else done.get(key, 0))
        if p is None and d is None:
            cells.append(None)
        else:
            cells.append((None if d is None else _h(d), "–" if p is None else _h(p)))
    return {"week": wh.week, "current": current, "cells": cells}
