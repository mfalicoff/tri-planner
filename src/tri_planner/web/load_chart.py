"""The fitness, fatigue and form chart on the Season page, drawn as SVG (docs/design/screens/season.html).

Fitness and fatigue are lines in the upper panel; form is a bar per day below its own zero line, with the form floor
as a dashed red line. Days after today are projected: dashed lines and lighter bars.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

from ..training.load import FORM_FLOOR, LoadDay


@dataclass(frozen=True)
class Frame:
    """Where things sit in one of the chart's two sizes (desktop and phone), in SVG units."""

    width: int
    height: int
    left: float
    right: float
    top: float
    zero: float  # fitness and fatigue 0
    form_zero: float
    form_scale: float  # px per point of form
    bottom: float  # the end of the Today line, and the lowest a form bar reaches
    labels_y: float
    label_x: float  # right edge of the axis labels
    bar_width: float
    bar_every: int  # one form bar every this many days


DESKTOP = Frame(1100, 300, 48, 1092, 10, 176.2, 234.1, 32.9 / 30, 278, 294, 42, 1.4, 1)
PHONE = Frame(358, 260, 40, 350, 10, 151.3, 201.7, 27.2 / 30, 238, 254, 34, 1.8, 3)


def _r(x: float) -> str:
    return f"{round(x, 1):g}"


def _path(points: list[tuple[float, float]]) -> str:
    return " ".join(f"{'M' if i == 0 else 'L'}{_r(x)} {_r(y)}" for i, (x, y) in enumerate(points))


def _scale_top(days: list[LoadDay]) -> int:
    """The top of the upper panel: a multiple of 30 at or above the highest fitness or fatigue."""
    high = max((max(d.fitness, d.fatigue) for d in days), default=0)
    return max(30, math.ceil(high / 30) * 30)


def chart(days: list[LoadDay], today: date | None, frame: Frame) -> dict:
    """Everything the template draws: grid lines, the four paths, the form bars, Today and the month labels."""
    count = len(days)
    step = (frame.right - frame.left) / max(count - 1, 1)
    top_value = _scale_top(days)
    unit = (frame.zero - frame.top) / top_value

    def x(i: int) -> float:
        return frame.left + i * step

    def y(value: float) -> float:
        return frame.zero - value * unit

    grid = [(y(v), str(v)) for v in (top_value // 3, top_value * 2 // 3, top_value)]
    today_i = next((i for i, d in enumerate(days) if d.day == today), None)
    split = today_i if today_i is not None else (count - 1 if days and not days[-1].projected else -1)

    def lines(attr: str) -> tuple[str, str]:
        points = [(x(i), y(getattr(d, attr))) for i, d in enumerate(days)]
        actual = points[: split + 1] if split >= 0 else []
        future = points[max(split, 0) :] if split < count - 1 else []
        return _path(actual) if len(actual) > 1 else "", _path(future) if len(future) > 1 else ""

    fitness, fitness_future = lines("fitness")
    fatigue, fatigue_future = lines("fatigue")

    form_floor_y = frame.form_zero - FORM_FLOOR * frame.form_scale
    highest = frame.form_zero - (frame.zero + 4)  # a positive bar never reaches into the fitness panel
    bars = []
    for i, d in enumerate(days):
        if i % frame.bar_every:
            continue
        h = d.form * frame.form_scale
        if h >= 0:
            h = min(h, highest)
            top = frame.form_zero - h
        else:
            h = min(-h, frame.bottom - frame.form_zero)
            top = frame.form_zero
        if h < 0.05:
            continue
        classes = ["form"] + (["future"] if d.projected else []) + (["low"] if d.form < FORM_FLOOR else [])
        bars.append({"cls": " ".join(classes), "x": _r(x(i) - frame.bar_width / 2), "y": _r(top), "h": _r(h)})

    months = [(_r(x(i)), f"{d.day:%b}") for i, d in enumerate(days) if d.day.day == 1]
    return {
        "frame": frame,
        "grid": [(_r(gy), label) for gy, label in grid],
        "form_zero": _r(frame.form_zero),
        "form_floor": _r(form_floor_y),
        "floor_label": f"−{abs(FORM_FLOOR)}",
        "fitness": fitness,
        "fitness_future": fitness_future,
        "fatigue": fatigue,
        "fatigue_future": fatigue_future,
        "bars": bars,
        "today_x": _r(x(today_i)) if today_i is not None else None,
        "months": months,
    }


def signed(value: float) -> str:
    """Form as the design writes it: +22, −6, 0."""
    n = round(value)
    return f"+{n}" if n > 0 else f"−{-n}" if n < 0 else "0"
