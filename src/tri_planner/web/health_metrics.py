"""The Health page's metrics: each one's days from Garmin, the athlete's own range for it (readiness's baselines) and
its values in words. `health.py` puts the page together and `health_chart.py` draws them. Pure.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date

from ..core.settings import ReadinessThresholds
from ..storage.store import HealthDay
from ..training import readiness

# One day of health data, every source merged


@dataclass(frozen=True)
class Day:
    day: date
    hrv: float | None = None
    sleep: float | None = None  # seconds
    sleep_score: int | None = None
    stages: tuple[int | None, int | None, int | None, int | None] = (None, None, None, None)  # deep, light, REM, awake
    resting_hr: float | None = None
    battery_high: float | None = None  # the morning value: body battery peaks on waking
    battery_low: float | None = None
    stress: float | None = None
    steps: float | None = None
    spo2: float | None = None
    vo2_run: float | None = None
    vo2_bike: float | None = None


FIELDS = {
    "hrv": "hrv_ms",
    "sleep": "sleep_seconds",
    "sleep_score": "sleep_score",
    "resting_hr": "resting_hr",
    "battery_high": "body_battery_high",
    "battery_low": "body_battery_low",
    "stress": "stress_avg",
    "steps": "steps",
    "spo2": "spo2_avg",
    "vo2_run": "vo2max_run",
    "vo2_bike": "vo2max_bike",
}
STAGES = ("sleep_deep_seconds", "sleep_light_seconds", "sleep_rem_seconds", "sleep_awake_seconds")


def merge(history: list[HealthDay]) -> dict[date, Day]:
    """One row per day; with several sources, the first that sent a field wins (as readiness reads them)."""
    days: dict[date, Day] = {}
    for h in history:
        d = days.get(h.day, Day(h.day))
        update = {k: getattr(h, f) for k, f in FIELDS.items() if getattr(d, k) is None and getattr(h, f) is not None}
        if all(s is None for s in d.stages) and any(getattr(h, s) is not None for s in STAGES):
            update["stages"] = tuple(getattr(h, s) for s in STAGES)
        days[h.day] = replace(d, **update) if update else d
    return days


# The metrics


@dataclass(frozen=True)
class Metric:
    """One metric: where its value comes from, how it reads and what counts as its usual."""

    key: str  # in the link: /health/<key>
    name: str  # the card's name
    title: str  # the metric page's title
    about: str  # under the title
    icon: str
    unit: str
    value: Callable[[Day], float | None]
    overnight: bool = True  # a value for last night (or this morning); otherwise for yesterday
    # What one value covers, in the metric page's wording: a night (HRV, sleep) or a day (resting heart rate, steps).
    nightly: bool = True
    # Below the range is what readiness counts as off (HRV); otherwise both sides are outside.
    low_only: bool = False
    decimals: int = 0


METRICS = {
    m.key: m
    for m in (
        Metric("hrv", "Overnight HRV", "Overnight HRV", "Heart rate variability while you sleep", "heart", "ms",
               lambda d: d.hrv, low_only=True),
        Metric("resting-hr", "Resting heart rate", "Resting heart rate", "Lowest heart rate of the day, from Garmin",
               "heart", "bpm", lambda d: d.resting_hr, nightly=False),
        Metric("sleep", "Sleep", "Sleep", "Time asleep each night, from Garmin", "rest", "", lambda d: d.sleep),
        Metric("body-battery", "Body battery", "Body battery", "Garmin’s energy estimate, each morning", "hard", "",
               lambda d: d.battery_high),
        Metric("stress", "Stress", "Stress", "Garmin’s average stress for the day, 0–100", "today", "",
               lambda d: d.stress, overnight=False, nightly=False),
        Metric("vo2max", "VO2 max", "VO2 max", "Garmin’s estimate, per sport", "season", "", lambda d: d.vo2_run,
               overnight=False, nightly=False),
        Metric("spo2", "Pulse ox (SpO2)", "Pulse ox (SpO2)", "Overnight average blood oxygen, from Garmin", "heart",
               "%", lambda d: d.spo2),
        Metric("steps", "Steps", "Steps", "Steps each day, from Garmin", "run", "", lambda d: d.steps,
               overnight=False, nightly=False),
    )
}  # fmt: skip


def series(days: dict[date, Day], metric: Metric) -> dict[date, float]:
    return {d: v for d, day in days.items() if (v := metric.value(day)) is not None}


@dataclass(frozen=True)
class Usual:
    """A metric's usual on a day: the athlete's range (from the window before it) and its baseline."""

    low: float | None = None
    high: float | None = None
    baseline: float | None = None
    window: tuple[float, ...] = ()  # the values the range comes from

    @property
    def known(self) -> bool:
        return self.low is not None and self.high is not None


def usual(metric: Metric, values: dict[date, float], day: date, t: ReadinessThresholds) -> Usual:
    """Readiness's own baselines for ``day``: sleep's usual night give or take what readiness calls short; HRV's
    normal range and 7-night baseline; for the rest, the same normal range and the mean of the window."""
    first, last = readiness.window(day, t)
    past = [v for d, v in values.items() if first <= d <= last]
    if metric.key == "sleep":
        mid = readiness.usual_sleep(past, t)
        if mid is None:
            return Usual()
        short = t.sleep_short_minutes * 60
        return Usual(mid - short, mid + short, mid, tuple(past))
    span = readiness.normal_range(past, t)
    if metric.key == "hrv":
        baseline = readiness.seven_day_baseline(values, day)
    else:
        baseline = statistics.fmean(past) if len(past) >= t.min_nights else None
    return Usual(*(span or (None, None)), baseline, tuple(past))


def outside(metric: Metric, value: float | None, u: Usual) -> int:
    """-1 below the range, 1 above it (when that counts for this metric), 0 inside or unknown."""
    if value is None or not u.known:
        return 0
    if value < u.low:
        return -1
    if value > u.high and not metric.low_only and metric.key != "sleep":
        return 1
    return 0


def fmt(value: float | None, decimals: int = 0) -> str:
    if value is None:
        return "—"
    return f"{value:,.{decimals}f}" if decimals else f"{round(value):,}"


def sleep_text(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    h, m = divmod(round(seconds / 60), 60)
    return f"{h} h {m:02d}"


def minutes_text(seconds: float) -> str:
    """Sleep stages: "58 min" under an hour, else "3 h 24"."""
    total = round(seconds / 60)
    return f"{total} min" if total < 60 else sleep_text(seconds)


def value_text(metric: Metric, value: float | None) -> str:
    return sleep_text(value) if metric.key == "sleep" else fmt(value, metric.decimals)


def range_text(metric: Metric, u: Usual) -> str:
    if not u.known:
        return ""
    if metric.key == "sleep":
        return f"{sleep_text(u.low)}–{sleep_text(u.high)}"
    return f"{round(u.low)}–{round(u.high)}"
