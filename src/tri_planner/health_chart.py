"""The Health page's charts as SVG (docs/design/screens/health.html): the overview cards' 4-week sparklines, one
metric over time with the day's training load under it, and readiness history lined up with its four signals.

Days without data stay empty: a line breaks there, and the metric chart hatches the gap and labels it "No data".
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from markupsafe import Markup, escape

from .readiness import Readiness

if TYPE_CHECKING:
    from .health import Day, Metric, Usual

# The overview's sparklines: 244 x 56, values between 6 and 50.
SPARK_W, SPARK_H, SPARK_TOP, SPARK_BOTTOM, SPARK_EDGE = 244, 56, 6, 50, 4
# The metrics readiness judges: their days outside the range are marked.
MARKED = ("hrv", "resting-hr")


def _r(x: float) -> str:
    return f"{round(x, 1):g}"


def _segments(points: list[tuple[float, float] | None]) -> list[list[tuple[float, float]]]:
    """The points as runs between days without data."""
    runs: list[list[tuple[float, float]]] = [[]]
    for p in points:
        if p is None:
            if runs[-1]:
                runs.append([])
        else:
            runs[-1].append(p)
    return [r for r in runs if r]


def _polylines(cls: str, points: list[tuple[float, float] | None]) -> str:
    return "".join(
        f'<polyline class="{cls}" points="{" ".join(f"{_r(x)},{_r(y)}" for x, y in run)}"/>'
        for run in _segments(points)
    )


def _gaps(xs: list[float], missing: list[bool], step: float, y: float, h: float) -> list[tuple[float, float]]:
    """Hatched rectangles over runs of days without data: (x, width)."""
    out = []
    i = 0
    while i < len(xs):
        if missing[i]:
            j = i
            while j + 1 < len(xs) and missing[j + 1]:
                j += 1
            out.append((xs[i] - step / 2, (j - i + 1) * step))
            i = j + 1
        else:
            i += 1
    return out


def _line_domain(values: list[float], u: Usual, room: int = 2) -> tuple[float, float]:
    """A line's scale: its values, the athlete's range and the days that range comes from, with room above and
    below, so a day sits on the same scale as the days it is compared with."""
    known = [*values, *([u.low, u.high, *u.window] if u.known else [])]
    lo, hi = min(known), max(known)
    if room == 2:
        return round(lo) - room, round(hi) + room
    return math.floor(lo) - room, math.ceil(hi) + room


def scale(metric: Metric, present: list[float], u: Usual, lines: bool = False) -> tuple[float, float]:
    """The values a sparkline or a readiness lane spans: sleep from the hour under its shortest night to the top of
    its range, body battery 0 to 100 as bars (as a line, like the others), steps and stress from 0, the rest
    `_line_domain`."""
    if metric.key == "sleep":
        # Down to the hour under the shortest night, or under an hour shorter than the range, whichever is lower.
        low = min([*present, *([u.low - (u.high - u.low) / 2] if u.known else [])])
        return math.floor(low / 3600) * 3600, max([*present, *([u.high] if u.known else [])])
    if metric.key == "body-battery" and not lines:
        return 0.0, 100.0
    if metric.key == "steps":
        return 0.0, max(1000.0, math.ceil(max(present) / 1000) * 1000)
    if metric.key == "stress":
        return 0.0, max(20.0, math.ceil(max(present) * 1.5 / 20) * 20)
    return _line_domain(present, u)


def spark(metric: Metric, days: list[date], values: dict[date, float], u: Usual, health: dict[date, Day]) -> Markup:
    """One overview card's last 4 weeks: a line against the range band (HRV, resting heart rate, stress, SpO2),
    bars against it (sleep), the morning high and the day's low (body battery) or bars (steps)."""
    n = len(days)
    step = (SPARK_W - 2 * SPARK_EDGE) / max(n - 1, 1)
    xs = [SPARK_EDGE + i * step for i in range(n)]
    shown = [values.get(d) for d in days]
    if metric.key == "body-battery":
        shown = [values.get(d) if d in values else None for d in days]
    missing = [v is None for v in shown]
    if all(missing):
        return Markup("")
    parts = []
    gaps = "".join(
        f'<rect class="gap" x="{_r(x)}" y="0" width="{_r(w)}" height="{SPARK_H}"/>'
        for x, w in _gaps(xs, missing, step, 0, SPARK_H)
    )
    area = SPARK_BOTTOM - SPARK_TOP
    lo, hi = scale(metric, [v for v in shown if v is not None], u)
    if metric.key in ("sleep", "body-battery", "steps"):
        width, rx = (0.48, 1.5) if metric.key == "body-battery" else (0.595, 1)

        def y(v: float) -> float:
            return SPARK_BOTTOM - (v - lo) / (hi - lo) * area

        if metric.key == "sleep" and u.known:
            top, bottom = y(min(u.high, hi)), y(max(u.low, lo))
            parts.append(
                f'<rect class="band" x="0" y="{_r(top)}" width="{SPARK_W}" height="{_r(bottom - top)}" rx="3"/>'
            )
        parts.append(gaps)
        w = step * width
        for x, d, v in zip(xs, days, shown, strict=True):
            if v is None:
                continue
            if metric.key == "body-battery":
                low_v = health[d].battery_low if health[d].battery_low is not None else v
                top, bottom = y(v), y(min(low_v, v))
                if d == days[-1] and d in health and health[d].battery_low is not None and health[d].battery_low >= v:
                    bottom = top
            else:
                top, bottom = y(v), SPARK_BOTTOM
            parts.append(
                f'<rect class="sbar" x="{_r(x - w / 2)}" y="{_r(top)}" width="{_r(w)}" '
                f'height="{_r(max(bottom - top, 0))}" rx="{rx}"/>'
            )
    else:

        def y(v: float) -> float:
            return SPARK_BOTTOM - (v - lo) / (hi - lo) * area

        if u.known:
            top, bottom = y(u.high), y(u.low)
            parts.append(
                f'<rect class="band" x="0" y="{_r(top)}" width="{SPARK_W}" height="{_r(bottom - top)}" rx="3"/>'
            )
        parts.append(gaps)
        points = [(x, y(v)) if v is not None else None for x, v in zip(xs, shown, strict=True)]
        parts.append(_polylines("sline", points))
        if metric.key in MARKED and u.known:
            for p, v in zip(points, shown, strict=True):
                if p and v is not None and (v < u.low or (v > u.high and metric.key != "hrv")):
                    parts.append(f'<circle class="soff" cx="{_r(p[0])}" cy="{_r(p[1])}" r="3"/>')
        last = next((p for p in reversed(points) if p), None)
        if last:
            parts.append(f'<circle class="slast" cx="{_r(last[0])}" cy="{_r(last[1])}" r="3.5"/>')
    label = {
        "hrv": "HRV",
        "body-battery": "Body battery, high and low",
        "stress": "Average stress",
        "spo2": "Overnight SpO2",
    }.get(metric.key, metric.name)
    return Markup(
        f'<svg class="spark" viewBox="0 0 {SPARK_W} {SPARK_H}" role="img" aria-label="{escape(label)}, last 28 days">'
        + "".join(parts)
        + "</svg>"
    )


# One metric over time


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    left: float
    right: float
    top: float  # the value area
    bottom: float
    label_x: float  # right edge of the value labels
    load_label_y: float
    load_base: float  # training load bars stand on this
    load_height: float  # the tallest bar
    dates_y: float
    radius: float  # a day's dot, up to a month
    radius_long: float
    phone: bool = False


DESKTOP = Frame(1100, 330, 44, 1092, 10, 234, 38, 249, 308, 52, 324, 4, 2.2)
PHONE = Frame(358, 260, 34, 350, 10, 176.1, 28, 191, 238, 40, 254, 3.2, 1.4, phone=True)


def _nice_step(span: float) -> float:
    raw = span / 4
    magnitude = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for m in (1, 2, 4, 5, 10):
        if m * magnitude >= raw:
            return m * magnitude
    return 10 * magnitude


def _date_labels(days: list[date], frame: Frame) -> list[tuple[int, str]]:
    """Mondays for up to a month; every other Monday (ending on the last) on desktop, or the first of each month
    on phone, for 3 months; the first of each month for longer."""
    n = len(days)
    if n <= 31:
        return [(i, f"{d:%b} {d.day}") for i, d in enumerate(days) if d.weekday() == 0]
    if n <= 100 and not frame.phone:
        mondays = [i for i, d in enumerate(days) if d.weekday() == 0]
        keep = mondays[len(mondays) % 2 :: 2] if len(mondays) % 2 == 0 else mondays[::2]
        return [(i, f"{days[i]:%b} {days[i].day}") for i in keep]
    return [(i, f"{d:%b} {d.day}") for i, d in enumerate(days) if d.day == 1]


def metric_chart(
    metric: Metric,
    days: list[date],
    values: dict[date, float],
    usual: Usual,
    usuals: dict[date, Usual],
    load: dict[date, float],
    hard: set[date],
    today: date,
    frame: Frame,
) -> Markup:
    """Each day's value with the 7-day baseline and the athlete's range, the day's training load below, hard days
    dark, and days without data hatched."""
    from . import readiness
    from .health import outside, value_text

    n = len(days)
    f = frame
    step = (f.right - f.left) / max(n, 1)
    xs = [f.left + (i + 0.5) * step for i in range(n)]
    shown = [values.get(d) for d in days]
    present = [v for v in shown if v is not None]
    parts = []
    if present:
        lo, hi = _line_domain(present, usual, room=3)
    else:
        lo, hi = 0.0, 1.0
    if metric.key == "sleep":
        lo, hi = lo / 3600, hi / 3600

    def y(v: float) -> float:
        v = v / 3600 if metric.key == "sleep" else v
        return f.bottom - (v - lo) / (hi - lo) * (f.bottom - f.top)

    if present:
        mid = statistics.median(present) / (3600 if metric.key == "sleep" else 1)
        tick = _nice_step(hi - lo)
        center = round(mid, -1) if tick >= 5 else round(mid)
        for k in (-1, 0, 1):
            v = center + k * tick
            if lo <= v <= hi:
                gy = f.bottom - (v - lo) / (hi - lo) * (f.bottom - f.top)
                label = f"{v:g}" if metric.key != "sleep" else f"{v:g} h"
                parts.append(
                    f'<line class="grid" x1="{f.left}" x2="{f.right}" y1="{_r(gy)}" y2="{_r(gy)}"/>'
                    f'<text class="axis" x="{f.label_x}" y="{_r(gy + 4)}" text-anchor="end">{label}</text>'
                )
    if usual.known and present:
        top, bottom = y(min(usual.high, hi * (3600 if metric.key == "sleep" else 1))), y(usual.low)
        parts.append(
            f'<rect class="band" x="{f.left}" y="{_r(top)}" width="{_r(f.right - f.left)}" '
            f'height="{_r(bottom - top)}"/>'
        )
    missing = [v is None and (metric.overnight or d < today) for d, v in zip(days, shown, strict=True)]
    gap_bottom = f.load_base
    for x, w in _gaps(xs, missing, step, f.top, gap_bottom - f.top):
        parts.append(f'<rect class="gap" x="{_r(x)}" y="{f.top}" width="{_r(w)}" height="{_r(gap_bottom - f.top)}"/>')
        if w >= 40 and not f.phone:
            parts.append(f'<text class="axis gap-label" x="{_r(x + w / 2)}" y="24" text-anchor="middle">No data</text>')
    base = [readiness.seven_day_baseline(values, d, minimum=1) for d in days]
    parts.append(_polylines("base", [(x, y(b)) if b is not None and v is not None else None
                                     for x, b, v in zip(xs, base, shown, strict=True)]))  # fmt: skip
    points = [(x, y(v)) if v is not None else None for x, v in zip(xs, shown, strict=True)]
    parts.append(_polylines("vline", points))
    r = f.radius if n <= 31 else f.radius_long
    for d, p, v in zip(days, points, shown, strict=True):
        if p is None:
            continue
        off = outside(metric, v, usuals.get(d, usual)) != 0
        title = f"{d:%a}, {d:%b} {d.day}: {value_text(metric, v)}"
        parts.append(
            f'<circle class="v{" off" if off else ""}" cx="{_r(p[0])}" cy="{_r(p[1])}" r="{r}">'
            f"<title>{escape(title)}</title></circle>"
        )
    parts.append(f'<text class="axis" x="{f.left}" y="{f.load_label_y}">Training load</text>')
    top_load = max(50.0, math.ceil(max(load.values(), default=0) / 50) * 50)
    bar = step * 0.62
    for x, d in zip(xs, days, strict=True):
        tss = load.get(d, 0)
        if tss <= 0:
            continue
        h = tss / top_load * f.load_height
        cls = "load hard" if d in hard else "load"
        parts.append(
            f'<rect class="{cls}" x="{_r(x - bar / 2)}" y="{_r(f.load_base - h)}" width="{_r(bar)}" '
            f'height="{_r(h)}" rx="1"/>'
        )
    parts.append(f'<line class="grid" x1="{f.left}" x2="{f.right}" y1="{f.load_base}" y2="{f.load_base}"/>')
    for i, label in _date_labels(days, f):
        parts.append(f'<text class="axis" x="{_r(xs[i])}" y="{f.dates_y}" text-anchor="middle">{label}</text>')
    period = {7: "last 7 days", 28: "last 4 weeks", 91: "last 3 months"}.get(n, "this season")
    name = "Overnight HRV" if metric.key == "hrv" else metric.name
    return Markup(
        f'<svg class="chart" viewBox="0 0 {f.width} {f.height}" role="img" '
        f'aria-label="{escape(name)}, {period}, with training load">' + "".join(parts) + "</svg>"
    )


# Readiness history


@dataclass(frozen=True)
class LanesFrame:
    width: int
    height: int
    left: float
    right: float
    dot_y: float
    dot_r: float
    lane_y: tuple[float, ...]  # each lane's label
    lane_height: float
    weeks_bottom: float
    dates_y: float
    radius: float


LANES_DESKTOP = LanesFrame(1100, 324, 6, 1094, 33, 7, (75, 135, 195, 255), 34, 306, 318, 3.2)
LANES_PHONE = LanesFrame(358, 304, 6, 352, 31, 4.4, (71, 127, 183, 239), 30, 286, 298, 2.6)
LANE_NAMES = {"hrv": "HRV", "sleep": "Sleep", "resting-hr": "Resting heart rate", "body-battery": "Body battery"}
MARKS = {"yellow": "!", "red": "×"}


def lanes_chart(
    days: list[date],
    stored: dict[date, Readiness],
    lanes: list[tuple[Metric, dict[date, float], Usual]],
    frame: LanesFrame,
) -> Markup:
    """One column per day: readiness on top, then HRV, sleep, resting heart rate and body battery, each against
    the athlete's range, with the signals readiness found clearly off marked."""
    from .readiness import SignalName

    f = frame
    n = len(days)
    step = (f.right - f.left) / max(n, 1)
    xs = [f.left + (i + 0.5) * step for i in range(n)]
    parts = [f'<text class="axis strong" x="{f.left}" y="15">Readiness</text>']
    r = f.dot_r if n <= 31 else max(1.6, f.dot_r * 28 / n)
    for x, d in zip(xs, days, strict=True):
        ready = stored.get(d)
        if ready is None or ready.level is None:
            continue
        level = ready.level.value
        parts.append(
            f'<circle class="rd {level}" cx="{_r(x)}" cy="{f.dot_y}" r="{_r(r)}">'
            f"<title>{d:%a}, {d:%b} {d.day}: {level}</title></circle>"
        )
        if level in MARKS and n <= 31:
            parts.append(
                f'<text class="axis mark" x="{_r(x)}" y="{_r(f.dot_y + 3.5)}" '
                f'text-anchor="middle">{MARKS[level]}</text>'
            )
    signal_of = {"hrv": SignalName.HRV, "sleep": SignalName.SLEEP, "resting-hr": SignalName.RESTING_HR,
                 "body-battery": SignalName.BODY_BATTERY}  # fmt: skip
    for label_y, (metric, values, u) in zip(f.lane_y, lanes, strict=True):
        parts.append(f'<text class="axis strong" x="{f.left}" y="{label_y}">{LANE_NAMES[metric.key]}</text>')
        shown = [values.get(d) for d in days]
        present = [v for v in shown if v is not None]
        if not present:
            continue
        top, bottom = label_y + 5, label_y + 5 + f.lane_height
        lo, hi = scale(metric, present, u, lines=True)

        def y(v: float, lo=lo, hi=hi, top=top, bottom=bottom) -> float:
            return bottom - (v - lo) / (hi - lo) * (bottom - top)

        if u.known:
            bt, bb = y(min(u.high, hi)), y(max(u.low, lo))
            parts.append(
                f'<rect class="band" x="{f.left}" y="{_r(bt)}" width="{_r(f.right - f.left)}" height="{_r(bb - bt)}"/>'
            )
        points = [(x, y(v)) if v is not None else None for x, v in zip(xs, shown, strict=True)]
        parts.append(_polylines("vline", points))
        for d, p in zip(days, points, strict=True):
            if p is None:
                continue
            ready = stored.get(d)
            off = bool(ready and ready.signal(signal_of[metric.key]).off)
            parts.append(
                f'<circle class="v{" off" if off else ""}" cx="{_r(p[0])}" cy="{_r(p[1])}" '
                f'r="{f.radius if n <= 31 else 1.4}"/>'
            )
    for i, d in enumerate(days):
        if d.weekday() != 0 or (n > 31 and d.day > 7):
            continue
        x = xs[i] - step / 2
        parts.append(f'<line class="week" x1="{_r(x)}" x2="{_r(x)}" y1="20" y2="{f.weeks_bottom}"/>')
        if x + 40 <= f.width:
            parts.append(f'<text class="axis" x="{_r(x + 3)}" y="{f.dates_y}">{d:%b} {d.day}</text>')
    period = "last 28 days" if n == 28 else f"last {n} days"
    return Markup(
        f'<svg class="chart" viewBox="0 0 {f.width} {f.height}" role="img" aria-label="Readiness for each of the '
        f'{period}, lined up with HRV, sleep, resting heart rate and body battery">' + "".join(parts) + "</svg>"
    )
