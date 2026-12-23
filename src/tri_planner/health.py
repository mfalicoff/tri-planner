"""The Health page (docs/design/screens/health.html): Garmin's health metrics over time, each against the athlete's
own range, with readiness history.

Three pages: the overview (``/health``: today's readiness with the last 14 days, then one card per metric), one
metric over time (``/health/<metric>``: 7 days, 4 weeks, 3 months or the season, with the day's training load and
hard days under it) and readiness history (``/health/readiness``). Without Garmin data the overview explains how to
connect it. The overview also says whether easy training is working (`aerobic_page.py`) and how key sessions went after
short nights, low HRV, low readiness and too little carbohydrate (`patterns_page.py`).

Ranges and baselines are readiness's own (`readiness.normal_range`, `seven_day_baseline`, `usual_sleep`, over the
same window), so the page and readiness always agree. Missing days are never filled in. The wording describes the
data; it isn't medical advice.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import StrEnum

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import aerobic_page, garmin, health_chart, load, patterns_page, readiness
from .planner import Rule
from .readiness import Level, Readiness, SignalName
from .sessions import Intensity
from .settings import ActivityIntensity, ReadinessThresholds, Settings
from .store import HealthDay, Store

SPARK_DAYS = 28
READY_DAYS = 14  # the overview's row of readiness dots
LIST_DAYS = 14  # readiness history's day-by-day list, before "Show earlier days"


class Period(StrEnum):
    WEEK = "7d"
    FOUR_WEEKS = "4w"
    THREE_MONTHS = "3m"
    SEASON = "season"


PERIOD_LABELS = {
    Period.WEEK: "7 days",
    Period.FOUR_WEEKS: "4 weeks",
    Period.THREE_MONTHS: "3 months",
    Period.SEASON: "Season",
}
PERIOD_DAYS = {Period.WEEK: 7, Period.FOUR_WEEKS: 28, Period.THREE_MONTHS: 91}
PERIOD_AGO = {Period.WEEK: "a week ago", Period.FOUR_WEEKS: "4 weeks ago", Period.THREE_MONTHS: "3 months ago"}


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


# Wording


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


def short_date(day: date) -> str:
    return f"{day:%b} {day.day}"


def day_name(day: date) -> str:
    return f"{day:%a}, {day:%b} {day.day}"


def span_text(first: date, last: date) -> str:
    """January 20 – February 16, or February 3 – 16 within one month."""
    if (first.year, first.month) == (last.year, last.month):
        return f"{first:%B} {first.day} – {last.day}"
    return f"{first:%B} {first.day} – {last:%B} {last.day}"


def gap_text(missing: list[date], today: date) -> str:
    """Jan 22–27, Jan 29 – Feb 3 and last night."""
    runs: list[list[date]] = []
    for d in sorted(missing):
        if runs and (d - runs[-1][-1]).days == 1:
            runs[-1].append(d)
        else:
            runs.append([d])
    parts = []
    for run in runs:
        if run == [today]:
            parts.append("last night")
        elif len(run) == 1:
            parts.append(short_date(run[0]))
        elif run[0].month == run[-1].month:
            parts.append(f"{short_date(run[0])}–{run[-1].day}")
        else:
            parts.append(f"{short_date(run[0])} – {short_date(run[-1])}")
    return _and(parts)


def _and(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


# The overview


@dataclass(frozen=True)
class Card:
    metric: Metric
    href: str
    value: str = "—"
    unit: str = ""  # after the value, small: "ms", "this morning"
    badge: str = ""
    badge_warn: bool = False
    lines: tuple[str, ...] = ()  # small muted lines; may hold markup from `_nowrap`
    missing: bool = False  # the watch doesn't record it: a dashed card
    spark: str = ""
    stages: tuple[tuple[str, float, str], ...] = ()  # (class, width %, key text)
    sports: tuple[tuple[str, str, str], ...] = ()  # VO2 max: (class, sport, value)


@dataclass(frozen=True)
class ReadyDot:
    day: date
    level: str  # green, yellow, red or none

    @property
    def title(self) -> str:
        return f"{day_name(self.day)}: {self.level if self.level != 'none' else 'no data'}"


@dataclass
class Overview:
    connected: bool
    today: date
    synced: str = ""
    last_night: bool = True
    readiness: Readiness | None = None
    yesterday: Readiness | None = None
    dots: list[ReadyDot] = field(default_factory=list)
    cards: list[Card] = field(default_factory=list)
    window_days: int = 60


def _nowrap(text: str) -> str:
    return f'<span class="nowrap">{text}</span>'


def overview(store: Store, today: date) -> Overview:
    settings = store.settings()
    t = settings.readiness
    days = merge(store.health())
    connected = bool(days) or store.saved_secret(garmin.KEY_NAME) is not None
    if not days:
        return Overview(connected=False, today=today)
    stored = readiness.stored(store, today - timedelta(days=READY_DAYS - 1), today)
    dots = [
        ReadyDot(d, stored[d].level.value if d in stored else "none")
        for i in range(READY_DAYS)
        if (d := today - timedelta(days=READY_DAYS - 1 - i))
    ]
    tonight = days.get(today)
    last_night = tonight is not None and any(
        v is not None for v in (tonight.hrv, tonight.sleep, tonight.resting_hr, tonight.battery_high)
    )
    cards = [_card(m, days, today, t) for m in METRICS.values()]
    return Overview(
        connected=connected,
        today=today,
        synced=_synced(store, settings),
        last_night=last_night,
        readiness=stored.get(today),
        yesterday=stored.get(today - timedelta(days=1)),
        dots=dots,
        cards=cards,
        window_days=t.baseline_days,
    )


def _synced(store: Store, settings: Settings) -> str:
    run = store.job_run(garmin.JOB)
    when = run.finished_at if run else None
    if when is None:
        return "From Garmin"
    local = when.astimezone(settings.zone())
    return f"From Garmin · synced {local.hour}:{local.minute:02d}"


def _card(metric: Metric, days: dict[date, Day], today: date, t: ReadinessThresholds) -> Card:
    href = f"/health/{metric.key}"
    values = series(days, metric)
    if metric.key == "vo2max":
        return _vo2_card(metric, days, today, href)
    if not values:
        name = {"stress": "stress", "spo2": "SpO2"}.get(metric.key, metric.name.lower())
        return Card(metric, href, missing=True, lines=(f"Your watch doesn’t record {name}.",))
    day = today if metric.overnight else today - timedelta(days=1)
    first = today - timedelta(days=SPARK_DAYS - 1)
    spark_days = [first + timedelta(days=i) for i in range(SPARK_DAYS)]
    if not metric.overnight:
        spark_days = spark_days[:-1]
    u = usual(metric, values, today, t)
    spark = health_chart.spark(metric, spark_days, values, u, days)
    value = values.get(day)
    if metric.key == "steps":
        week = [v for i in range(7) if (v := values.get(day - timedelta(days=i))) is not None]
        average = f" · 7-day average {fmt(round(statistics.fmean(week), -2))}" if week else ""
        return Card(metric, href, fmt(value), lines=(f"Yesterday{average}",), spark=spark)
    if metric.key == "stress":
        line = f"{_nowrap('Garmin’s 0–100')} scale"
        if u.known:
            line += f" · your {_nowrap('range ' + range_text(metric, u))}"
        badge, warn = _badge(metric, value, u)
        return Card(metric, href, fmt(value), "yesterday", badge, warn, (line,), spark=spark)
    if metric.key == "body-battery":
        return _battery_card(metric, days, today, values, u, href, spark)
    latest = max((d for d in values if d <= today), default=None)
    rng = f"Your {_nowrap('range ' + range_text(metric, u))}" if u.known else "Building your range"
    if metric.key == "sleep":
        lines: list[str] = []
        if value is None:
            lines.append("No sleep recorded last night")
        usual_line = f"Usual {sleep_text(u.baseline)}" if u.baseline is not None else "Building your usual"
        score = days[today].sleep_score if value is not None else None
        lines.append(usual_line + (f" · sleep score {score}" if score is not None else ""))
        stages = _stages(days[today]) if value is not None else ()
        shown = value if value is not None else values.get(latest)
        badge, warn = _badge(metric, value, u) if value is not None else (short_date(latest), False)
        return Card(metric, href, sleep_text(shown), "", badge, warn, tuple(lines), spark=spark, stages=stages)
    if value is None:
        shown = values.get(latest) if latest else None
        base = f" · baseline {round(u.baseline)}" if u.baseline is not None else ""
        lines = ("No data last night", rng + base)
        return Card(metric, href, fmt(shown, metric.decimals), metric.unit, short_date(latest) if latest else "",
                    False, lines, spark=spark)  # fmt: skip
    if metric.key == "hrv":
        tail = f" · 7-day baseline {round(u.baseline)}" if u.baseline is not None else ""
    elif metric.key == "spo2":
        rng, tail = (
            "Overnight average" + (f" · your {_nowrap('range ' + range_text(metric, u))}" if u.known else ""),
            "",
        )
    else:
        tail = f" · baseline {round(u.baseline)}" if u.baseline is not None else ""
    badge, warn = _badge(metric, value, u)
    return Card(metric, href, fmt(value, metric.decimals), metric.unit, badge, warn, (rng + tail,), spark=spark)


def _badge(metric: Metric, value: float | None, u: Usual) -> tuple[str, bool]:
    side = outside(metric, value, u)
    if not u.known or value is None:
        return "", False
    if side == 0:
        return "In your range", False
    if metric.key == "sleep":
        return "Shorter than usual", True
    return ("Below usual" if side < 0 else "Above usual"), True


def _stages(day: Day) -> tuple[tuple[str, float, str], ...]:
    if any(s is None for s in day.stages):
        return ()
    total = sum(day.stages)
    if not total:
        return ()
    names = (("st-deep", "Deep"), ("st-light", "Light"), ("st-rem", "REM"), ("st-awake", "Awake"))
    return tuple(
        (cls, round(seconds / total * 100, 1), f"{name} {minutes_text(seconds)}")
        for (cls, name), seconds in zip(names, day.stages, strict=True)
    )


def _battery_card(metric, days, today, values, u: Usual, href, spark) -> Card:
    value = values.get(today)
    yesterday = days.get(today - timedelta(days=1))
    usual_line = f"usual {_nowrap('morning ' + range_text(metric, u))}" if u.known else ""
    if value is None:
        lines = ["No morning value yet"]
        if yesterday and yesterday.battery_low is not None and yesterday.battery_high is not None:
            y = _nowrap(f"Yesterday {round(yesterday.battery_low)}–{round(yesterday.battery_high)}")
            lines.append(y + (f" · {usual_line}" if usual_line else ""))
        elif usual_line:
            lines.append(usual_line[0].upper() + usual_line[1:])
        return Card(metric, href, "— ", "", lines=tuple(lines), spark=spark)
    line = usual_line[0].upper() + usual_line[1:] if usual_line else "Building your usual"
    if yesterday and yesterday.battery_low is not None:
        line += f" · lowest yesterday {round(yesterday.battery_low)}"
    badge, warn = _badge(metric, value, u)
    return Card(metric, href, fmt(value), "this morning", badge, warn, (line,), spark=spark)


def _vo2_card(metric: Metric, days: dict[date, Day], today: date, href: str) -> Card:
    sports, changes = [], []
    notes = []
    for cls, name, attr in (("s-bike", "Bike", "vo2_bike"), ("s-run", "Run", "vo2_run")):
        values = {d: v for d, day in days.items() if (v := getattr(day, attr)) is not None and d <= today}
        if not values:
            if name == "Bike":
                notes.append("Bike: no estimate. It needs a power meter.")
            continue
        latest = max(values)
        sports.append((cls, name, fmt(values[latest])))
        before = [v for d, v in values.items() if d <= today - timedelta(days=SPARK_DAYS)]
        earlier = values[max(d for d in values if d <= today - timedelta(days=SPARK_DAYS))] if before else None
        if earlier is not None:
            diff = round(values[latest] - earlier)
            changes.append(f"{name.lower()} {diff:+d}" if diff else f"{name.lower()} steady")

    if not sports:
        return Card(metric, href, missing=True, lines=("Your watch doesn’t estimate VO2 max.",))
    lines = notes or ["Garmin’s estimate, per sport"]
    if changes:
        text = ", ".join(changes) + " in 4 weeks"
        lines.append(text[0].upper() + text[1:])
    return Card(metric, href, lines=tuple(lines), sports=tuple(sports))


# One metric over time


@dataclass
class MetricPage:
    metric: Metric
    period: Period
    periods: list[tuple[Period, str]]
    first: date
    last: date
    stats: list[tuple[str, str, str, str]]  # (label, value, unit, note)
    chart_title: str
    desktop: str
    phone: str
    key: list[tuple[str, str]]  # (swatch markup, label)
    gap_note: str = ""
    below: list[tuple[str, str, str]] = field(default_factory=list)  # (day, what came before, value)
    explain: bool = False


def period_start(period: Period, today: date, settings: Settings) -> date:
    if period is Period.SEASON:
        return min(settings.plan_start, today)
    return today - timedelta(days=PERIOD_DAYS[period] - 1)


def metric_page(store: Store, key: str, period: Period, today: date) -> MetricPage | None:
    metric = METRICS.get(key)
    if metric is None:
        return None
    settings = store.settings()
    t = settings.readiness
    days = merge(store.health())
    values = series(days, metric)
    first = period_start(period, today, settings)
    shown = [first + timedelta(days=i) for i in range((today - first).days + 1)]
    u = usual(metric, values, today, t)
    load_days, hard = training(store, settings, first, today)
    usuals = {d: usual(metric, values, d, t) for d in shown if d in values}
    off = [d for d in shown if d in values and outside(metric, values[d], usuals[d])]
    missing = [d for d in shown if d not in values and (metric.overnight or d < today)]
    latest = max((d for d in values if d <= today), default=None)
    night = "night" if metric.nightly else "day"  # what one value covers
    last = "night" if metric.overnight else "day"  # when the latest value was due
    stats = []
    if latest == today or (not metric.overnight and latest == today - timedelta(days=1)):
        label = "Last night" if metric.overnight else "Yesterday"
        side = outside(metric, values[latest], usuals.get(latest, u))
        note = "In your range" if side == 0 else ("Below your range" if side < 0 else "Above your range")
        stats.append((label, value_text(metric, values[latest]), metric.unit, note if u.known else ""))
    elif latest is not None:
        stats.append((f"Latest · {short_date(latest)}", value_text(metric, values[latest]), metric.unit,
                      f"No data last {last}"))  # fmt: skip
    else:
        stats.append(("Latest", "—", "", "No data yet"))
    baseline_label = "7-day baseline" if metric.key == "hrv" else "Baseline"
    ago = first - timedelta(days=1) if period is not Period.SEASON else None
    then = usual(metric, values, ago, t).baseline if ago else None
    ago_text = f"{PERIOD_AGO[period]} {value_text(metric, then)}" if then is not None else ""
    stats.append((baseline_label, value_text(metric, u.baseline), metric.unit, ago_text))
    stats.append(("Your range", range_text(metric, u) or "—", metric.unit if u.known else "",
                  f"From the last {t.baseline_days} {night}s"))  # fmt: skip
    total = len([d for d in shown if metric.overnight or d < today])
    if missing:
        stats.append((f"{night.capitalize()}s without data", str(len(missing)), f"of {total}",
                      gap_text(missing, today)))  # fmt: skip
    else:
        word = "Below your range" if metric.low_only else "Outside your range"
        stats.append((word, str(len(off)), f"of {total} {night}s", _and([short_date(d) for d in off])))
    chart = dict(metric=metric, days=shown, values=values, usual=u, usuals=usuals, load=load_days, hard=hard,
                 today=today)  # fmt: skip
    key = [
        ('<span class="dt" style="background: var(--ink)"></span>', f"{night.capitalize()}’s "
         f"{_in_sentence(metric.name) if metric.key != 'hrv' else 'HRV'}"),
        ('<span class="dt off"></span>', "Outside your range"),
        ('<span class="ln" style="border-color: var(--accent)"></span>', "7-day baseline"),
        ('<span class="sw" style="background: color-mix(in srgb, var(--good) 22%, transparent)"></span>', "Your range"),
        ('<span class="sw" style="background: var(--line-strong)"></span>', "Training load"),
        ('<span class="sw" style="background: var(--ink)"></span>', "Hard day"),
    ]  # fmt: skip
    if missing:
        key.append(('<span class="sw gapsw"></span>', "No data"))
    gap_note = ""
    if missing:
        gap_note = (
            f"Garmin sent nothing for {_long_gaps(missing, today)}. The gaps stay empty: the baseline and readiness "
            "skip those days rather than guessing."
        )
    below = []
    if metric.key == "hrv" and not missing:
        for d in sorted(off, reverse=True):
            below.append((f"{d:%A}, {short_date(d)}", _before(store, settings, d), f"{fmt(values[d])} ms"))
    return MetricPage(
        metric=metric,
        period=period,
        periods=[(p, PERIOD_LABELS[p]) for p in Period],
        first=first,
        last=today,
        stats=stats,
        chart_title=f"Each {night}, with the day’s training",
        desktop=health_chart.metric_chart(**chart, frame=health_chart.DESKTOP),
        phone=health_chart.metric_chart(**chart, frame=health_chart.PHONE),
        key=key,
        gap_note=gap_note,
        below=below,
        explain=metric.key == "hrv" and not missing,
    )


def _in_sentence(name: str) -> str:
    """Resting heart rate after "Day’s"; VO2 max keeps its capitals."""
    return name if name[1:2].isupper() else name[:1].lower() + name[1:]


def _long_gaps(missing: list[date], today: date) -> str:
    """January 22–27, January 29 – February 3 or last night."""
    text = gap_text(missing, today)
    for d in sorted(missing):
        text = text.replace(f"{d:%b} ", f"{d:%B} ")
    return text.replace(" and ", " or ")


def training(store: Store, settings: Settings, first: date, last: date) -> tuple[dict[date, float], set[date]]:
    """Each day's training load from the synced activities, and the hard days: a hard session or a hard other
    activity (a game) in the plan that day."""
    days, _ = load.actual_by_day(store, settings, last, settings.zone(), first, last)
    hard = set()
    for monday, schedule in store.schedules().items():
        if monday > last or monday + timedelta(days=6) < first:
            continue
        for p in schedule.placements:
            if p.session.intensity is Intensity.HARD:
                hard.add(monday + timedelta(days=p.day))
        for f in schedule.fixed:
            if f.intensity is ActivityIntensity.HARD:
                hard.add(monday + timedelta(days=f.day))
    return days, {d for d in hard if d in days and first <= d <= last}


def _before(store: Store, settings: Settings, night: date) -> str:
    """What came the day before a night: its biggest activity and the day's load."""
    day = night - timedelta(days=1)
    tz = settings.zone()
    acts = store.activities_done(day, day, tz)
    if not acts:
        return f"After a rest day on {day:%A}"
    total, _ = load.actual_by_day(store, settings, day, tz, day, day)
    biggest = max(acts, key=lambda a: a.duration_s)
    name = (biggest.name or "training").lower()
    h, m = divmod(round(biggest.duration_s / 60), 60)
    length = f"{h} h {m:02d}" if h else f"{m} min"
    return f"After {day:%A}’s {name}, {length} (load {round(total.get(day, 0))})"


# Readiness history


@dataclass
class HistoryRow:
    day: date
    readiness: Readiness

    @property
    def name(self) -> str:
        return day_name(self.day)

    @property
    def signals(self) -> list[tuple[str, bool, str]]:
        """(text, off, arrow) for HRV, sleep, resting heart rate and body battery."""
        out = []
        for s in self.readiness.signals:
            if s.value is None:
                continue
            if s.name is SignalName.HRV:
                text, arrow = f"HRV {round(s.value)} ms", "↓"
            elif s.name is SignalName.SLEEP:
                text, arrow = f"Sleep {sleep_text(s.value)}", "↓"
            elif s.name is SignalName.RESTING_HR:
                text, arrow = f"Resting {round(s.value)} bpm", "↑"
            else:
                text, arrow = f"Body battery {round(s.value)}", "↓"
            out.append((text, s.off, arrow))
        return out


@dataclass
class HistoryPage:
    period: Period
    periods: list[tuple[Period, str]]
    first: date
    last: date
    counts: dict[str, int]
    changed: int
    undone: int
    desktop: str
    phone: str
    rows: list[HistoryRow]
    more: int | None  # how many days "Show earlier days" shows, or None when there are no more


def history(store: Store, period: Period, today: date, shown_days: int = LIST_DAYS) -> HistoryPage:
    settings = store.settings()
    if period is Period.WEEK:
        period = Period.FOUR_WEEKS
    first = period_start(period, today, settings)
    stored = readiness.stored(store, first, today)
    counts = {level.value: sum(1 for r in stored.values() if r.level is level) for level in Level}
    changed = undone = 0
    monday = first - timedelta(days=first.weekday())
    while monday <= today:
        for c in store.edits(monday).changes:
            day = monday + timedelta(days=c.weekday or 0)
            if c.rule is Rule.READINESS and first <= day <= today:
                changed += 1
                undone += c.undone
        monday += timedelta(weeks=1)
    days = merge(store.health())
    t = settings.readiness
    shown = [first + timedelta(days=i) for i in range((today - first).days + 1)]
    lanes = []
    for key in ("hrv", "sleep", "resting-hr", "body-battery"):
        m = METRICS[key]
        values = series(days, m)
        lanes.append((m, values, usual(m, values, today, t)))
    chart = dict(days=shown, stored=stored, lanes=lanes)
    listed = sorted((d for d in stored if d <= today), reverse=True)
    rows = [HistoryRow(d, stored[d]) for d in listed[:shown_days]]
    more = shown_days + LIST_DAYS if len(listed) > shown_days else None
    return HistoryPage(
        period=period,
        periods=[(p, PERIOD_LABELS[p]) for p in Period if p is not Period.WEEK],
        first=first,
        last=today,
        counts=counts,
        changed=changed,
        undone=undone,
        desktop=health_chart.lanes_chart(**chart, frame=health_chart.LANES_DESKTOP),
        phone=health_chart.lanes_chart(**chart, frame=health_chart.LANES_PHONE),
        rows=rows,
        more=more,
    )


# Routes


def install(app: FastAPI, store: Store, templates: Jinja2Templates, today: Callable[[], date]) -> None:
    """Add ``GET /health``, ``GET /health/readiness`` and ``GET /health/<metric>``."""
    templates.env.globals["span"] = span_text

    def period_of(request: Request, default: Period) -> Period:
        try:
            return Period(request.query_params.get("range", default.value))
        except ValueError:
            return default

    @app.get("/health", response_class=HTMLResponse)
    def health_page(request: Request):
        if not store.is_set_up():
            return RedirectResponse("/setup", status_code=303)
        return templates.TemplateResponse(
            request,
            "health.html",
            {
                "o": overview(store, today()),
                "a": aerobic_page.panel(store, today()),
                "patterns": patterns_page.panel(store, today()),
            },
        )

    @app.get("/health/readiness", response_class=HTMLResponse)
    def readiness_page(request: Request):
        if not store.is_set_up():
            return RedirectResponse("/setup", status_code=303)
        try:
            shown = max(LIST_DAYS, min(int(request.query_params.get("days", LIST_DAYS)), 400))
        except ValueError:
            shown = LIST_DAYS
        h = history(store, period_of(request, Period.FOUR_WEEKS), today(), shown)
        return templates.TemplateResponse(request, "health_readiness.html", {"h": h})

    @app.get("/health/{key}", response_class=HTMLResponse)
    def metric(request: Request, key: str):
        if not store.is_set_up():
            return RedirectResponse("/setup", status_code=303)
        page = metric_page(store, key, period_of(request, Period.FOUR_WEEKS), today())
        if page is None:
            raise HTTPException(404, "There is no such metric.")
        return templates.TemplateResponse(request, "health_metric.html", {"m": page})
