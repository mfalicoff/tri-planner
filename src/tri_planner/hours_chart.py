"""The Season page's weekly hours chart, drawn as SVG (docs/design/screens/season.html).

One column per week of the season: an outlined bar for the hours planned and, inside it, a filled bar for the hours
done. Weeks after this one are only planned, drawn as dashed outlines. A triangle marks each test week, a dashed
line marks this week, and every column links to its week.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

from .plan import Week, is_past


@dataclass(frozen=True)
class Frame:
    """Where things sit in one of the chart's two sizes (desktop and phone), in SVG units."""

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


DESKTOP = Frame(1100, 240, 36, 1092, 10, 218, 234, 30, 4, 2)
PHONE = Frame(358, 190, 26, 350, 10, 168, 184, 20, 2, 1)

# Week numbers are this far apart at least: every week on desktop, every 4th on a phone.
LABEL_GAP = 30


@dataclass(frozen=True)
class WeekHours:
    """One week's column: the hours planned (None: not solved), done (None: not tracked) and sessions dropped."""

    week: Week
    planned: float | None
    done: float | None
    dropped: int = 0

    @property
    def bar(self) -> float:
        """The planned bar's hours: the solved week's, or its target until it is solved."""
        return self.week.hours if self.planned is None else self.planned


def _r(x: float) -> str:
    return f"{round(x, 1):g}"


def _hours(h: float) -> str:
    return f"{h:.1f}".removesuffix(".0")


def _scale_top(weeks: list[WeekHours]) -> int:
    """The top of the scale: a multiple of 4 hours at or above the highest bar."""
    high = max((max(w.bar, w.done or 0) for w in weeks), default=0)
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
        planned_y = y(wh.bar)
        done = None
        if wh.done and not future:
            done_y = y(wh.done)
            done = {
                "x": _r(x + frame.gap / 2 + frame.inset),
                "y": _r(done_y),
                "width": _r(step - frame.gap - 2 * frame.inset),
                "height": _r(frame.zero - done_y),
            }
        words = f"Week {w.number}, {w.start:%b} {w.start.day}: "
        if wh.planned is not None:
            words += f"{_hours(wh.planned)} h planned"
        elif is_past(w, today):
            words += "past, not planned"
        else:
            words += f"{_hours(w.hours)} h target, not planned yet"
        if wh.dropped:
            words += f", {wh.dropped} {'session' if wh.dropped == 1 else 'sessions'} dropped"
        if wh.done is not None and not future:
            words += f", {_hours(wh.done)} h done"
        if w.test:
            words += ", test week"
        columns.append(
            {
                "href": f"/week/{w.start.isoformat()}",
                "title": words,
                "hit_x": _r(x),
                "hit_width": _r(step),
                "planned": {
                    "cls": "planned future" if future else "planned",
                    "x": _r(x + frame.gap / 2),
                    "y": _r(planned_y),
                    "width": _r(step - frame.gap),
                    "height": _r(frame.zero - planned_y),
                },
                "done": done,
                "test": f"M{_r(centre)} {_r(planned_y - 4)} l-4 -7 h8 z" if w.test else None,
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
