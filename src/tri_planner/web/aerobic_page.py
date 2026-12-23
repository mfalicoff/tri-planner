"""The Health page's "Is your easy training working?" (docs/design/screens/health.html, `aerobic`): the season's easy
runs and rides from their kept readings (`aerobic.py`), their trend and chart, and the drift of long steady sessions.

A page never reads a FIT file for it: `read_job` reads them in the background, the latest first.
"""

from __future__ import annotations

import logging
import math
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta

from markupsafe import Markup, escape

from ..core.settings import Settings
from ..core.zones import format_pace
from ..planning.activity import Activity
from ..sources import hr_zones
from ..storage.jobs import Job
from ..storage.store import Store
from ..training import (
    aerobic,
    load,
    session_weather,
    workout_stats,
)
from ..training.aerobic import MARKED, Reading, Session, Trend, Why

log = logging.getLogger(__name__)

READ_JOB = "aerobic-readings"
# A session beginning this soon after another one starts with a raised heart rate (a brick's run).
AFTER = timedelta(hours=1)
# A file much longer than its activity holds more than it (a multisport file's other legs).
LONGER = 1.2
DRIFTS_SHOWN = 4


# Reading the files


def read_activity(store: Store, activity: Activity) -> None:
    data = store.activity_fit(activity.source, activity.source_id)
    # Past the few recordings kept in memory for the pages that show one.
    r = workout_stats.read.__wrapped__(data) if data else None
    reading = {}
    if r is not None and r.seconds <= activity.duration_s * LONGER:
        try:
            reading = asdict(aerobic.read(r, activity.sport))
        except (ArithmeticError, ValueError):  # one odd file doesn't keep the rest waiting
            log.warning("An activity's recording could not be read for aerobic efficiency.")
    store.save_aerobic_reading(activity.source, activity.source_id, aerobic.VERSION, reading)


def read_job(store: Store) -> Job:
    """Reads the swims', rides' and runs' files not read yet, resting as long as it works so the pages stay quick.
    Nothing to read, it doesn't run."""

    def waiting() -> list[Activity]:
        return store.aerobic_unread(aerobic.VERSION)

    def run() -> None:
        while found := waiting():
            began = time.monotonic()
            for activity in found:
                read_activity(store, activity)
            time.sleep(min(time.monotonic() - began, 5.0))

    return Job(
        READ_JOB,
        run,
        every=timedelta(hours=1),
        due=lambda: bool(waiting()),
        active=lambda: bool(waiting()),
        listed=False,
    )


# The season's sessions


def sessions(store: Store, settings: Settings, today: date) -> list[Session]:
    """Every run and ride read since the season's start, or since the weeks the trend compares when they are
    earlier, each with why it doesn't count."""
    readings = store.aerobic_readings(aerobic.VERSION)
    if not readings:
        return []
    tz = settings.zone()
    first = min(settings.plan_start, aerobic.windows(today)[1][0])
    zones = hr_zones.heart_rate_zones(store)
    resting = load.recent_resting_hr(store, today)
    threshold = {s: load.thresholds_for(s, zones, resting, settings).threshold_hr for s in aerobic.SPORTS}
    found: list[Session] = []
    ended = None  # the latest end so far
    for a in store.activities_done(first - timedelta(days=1), today, tz):
        end = a.start + timedelta(seconds=a.duration_s)
        after = ended is not None and a.start - ended < AFTER
        ended = max(ended, end) if ended else end
        reading = readings.get((a.source, a.source_id))
        day = a.local_start(tz).date()
        if a.sport not in aerobic.SPORTS or not reading or day < first:
            continue
        hours = session_weather.hours_of(store, a)
        s = Session(
            day=day,
            sport=a.sport,
            reading=Reading(**reading),
            minutes=round(a.duration_s / 60),
            name=a.name or a.sport.capitalize(),
            href=workout_stats.activity_href(a),
            indoors=session_weather.type_says(a) is False,
            after=after,
            hot=session_weather.felt_hot(settings, hours),
            weather_known=bool(hours),
        )
        found.append(replace(s, why=aerobic.judge(s, settings, threshold[a.sport])))
    rides = aerobic.one_place([s for s in found if s.sport == "bike"], today)
    return [s for s in found if s.sport != "bike"] + rides


# What the page shows


@dataclass(frozen=True)
class SportView:
    sport: str
    name: str
    trend: Trend
    chart_title: str = ""
    desktop: str = ""
    phone: str = ""
    averaged: bool = False  # the chart has its line
    marked: str = ""  # what the hollow dots are
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DriftRow:
    sport: str
    title: str
    when: str
    value: str
    href: str


@dataclass(frozen=True)
class Panel:
    since: str
    sports: list[SportView]
    drifts: list[DriftRow]
    reading: bool  # some files are still to be read


def panel(store: Store, today: date) -> Panel | None:
    """The section, or None before any run or ride has been read."""
    settings = store.settings()
    found = sessions(store, settings, today)
    if not found:
        return None
    first = min(settings.plan_start, aerobic.windows(today)[1][0])
    views = [
        _sport(sport, those, first, today, settings)
        for sport in aerobic.SPORTS
        if (those := [s for s in found if s.sport == sport])
    ]
    rows = [
        DriftRow(s.sport, s.name, f"{_day(s.day)} · {_length(s.minutes)}", _percent(s.reading.drift), s.href)
        for s in aerobic.drifts(found)[:DRIFTS_SHOWN]
    ]
    return Panel(_day(first), views, rows, bool(store.aerobic_unread(aerobic.VERSION)))


def _day(d: date) -> str:
    return f"{d:%b} {d.day}"


def _length(minutes: int) -> str:
    return f"{minutes // 60} h {minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"


def _percent(share: float) -> str:
    return f"{share * 100:.1f}%".replace("-", "−")


def _sport(sport: str, those: list[Session], first: date, today: date, settings: Settings) -> SportView:
    name = "Rides" if sport == "bike" else "Runs"
    said = aerobic.trend(sport, those, today, settings)
    hr = aerobic.usual_hr(those)
    counted = [s for s in those if s.counts]
    notes = []
    left = Counter(s.why for s in those if s.why and s.why not in MARKED)
    if left and Why.NO_POWER not in left:
        place = "indoors" if any(s.why is Why.PLACE and s.indoors for s in those) else "outdoors"
        words = [f"{n} {place if why is Why.PLACE else why.value}" for why, n in left.most_common()]
        notes.append(f"Left out: {', '.join(words)}.")
    unknown = sum(not s.weather_known and not s.indoors for s in counted)
    if unknown:
        which = "these" if unknown == len(counted) else f"{unknown} of these {len(counted)}"
        notes.append(f"No weather on record for {which}, so heat isn’t ruled out.")
    if hr is None or len(counted) < aerobic.MIN_SESSIONS:
        return SportView(sport, name, said, notes=notes)
    drawn = [s for s in those if s.counts or s.why in MARKED]
    marks = [why.value for why in MARKED if any(s.why is why for s in those)]
    where = ""
    if sport == "bike":
        where = ", indoors" if counted[0].indoors else ", outdoors"
    return SportView(
        sport,
        name,
        said,
        chart_title=f"{'Power' if sport == 'bike' else 'Pace'} at {hr} bpm{where}",
        desktop=_chart(sport, drawn, hr, first, today, settings, DESKTOP),
        phone=_chart(sport, drawn, hr, first, today, settings, PHONE),
        averaged=len(aerobic.average_line(drawn)) > 1,
        marked=f"{' or '.join(marks).capitalize()}, not counted" if marks else "",
        notes=notes,
    )


# The chart


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    left: int
    right: int
    top: int
    bottom: int


DESKTOP = Frame(520, 200, 40, 512, 10, 172)
PHONE = Frame(326, 190, 38, 320, 10, 162)
PACE_STEPS = (5, 10, 15, 20, 30, 60, 120)
WATT_STEPS = (5, 10, 20, 25, 50, 100)


def _chart(
    sport: str, drawn: Sequence[Session], hr: int, first: date, today: date, settings: Settings, f: Frame
) -> Markup:
    """A dot per session and the average of three weeks as a line; up is faster or stronger."""
    line = aerobic.average_line(drawn)
    values = [s.reading.per_beat for s in drawn]
    lo, hi = min(values), max(values)
    room = max((hi - lo) * 0.12, hi * 0.01)
    lo, hi = lo - room, hi + room
    span = max((today - first).days, 1)

    def x(day: date) -> float:
        return f.left + 6 + (day - first).days / span * (f.right - f.left - 12)

    def y(per_beat: float) -> float:
        return f.bottom - (per_beat - lo) / (hi - lo) * (f.bottom - f.top)

    parts = []
    for value, per_beat in _ticks(sport, lo, hi, hr, settings):
        at = y(per_beat)
        label = f"{value:g} W" if sport == "bike" else format_pace(value)
        parts.append(
            f'<line class="grid" x1="{f.left}" x2="{f.right}" y1="{at:.1f}" y2="{at:.1f}"/>'
            f'<text class="axis" x="{f.left - 6}" y="{at + 4:.1f}" text-anchor="end">{label}</text>'
        )
    for day in _date_labels(first, today, f):
        parts.append(f'<text class="axis" x="{x(day):.1f}" y="{f.height - 8}" text-anchor="middle">{_day(day)}</text>')
    if len(line) > 1:
        points = " ".join(f"{x(d):.1f},{y(v):.1f}" for d, v in line)
        parts.append(f'<polyline class="avg s-{sport}" points="{points}"/>')
    for s in drawn:
        value = aerobic.shown_text(sport, aerobic.shown(sport, s.reading.per_beat, hr, settings), settings)
        mark = "" if s.counts else f", {s.why.value}: not counted"
        parts.append(
            f'<circle class="one s-{sport}{"" if s.counts else " marked"}" cx="{x(s.day):.1f}" '
            f'cy="{y(s.reading.per_beat):.1f}" r="3.5">'
            f"<title>{escape(f'{_day(s.day)}: {value}{mark}')}</title></circle>"
        )
    what = "Power" if sport == "bike" else "Pace"
    noun = "ride" if sport == "bike" else "run"
    averaged = ", with the average of three weeks" if len(line) > 1 else ""
    label = f"{what} at {hr} bpm on each easy {noun} since {_day(first)}{averaged}"
    return Markup(
        f'<svg class="chart" viewBox="0 0 {f.width} {f.height}" role="img" aria-label="{label}">'
        + "".join(parts)
        + "</svg>"
    )


def _ticks(sport: str, lo: float, hi: float, hr: int, settings: Settings) -> list[tuple[float, float]]:
    """Round paces or watts within the chart, at most four: (as shown, per heartbeat)."""
    ends = sorted(aerobic.shown(sport, v, hr, settings) for v in (lo, hi))
    steps = WATT_STEPS if sport == "bike" else PACE_STEPS
    step = next((s for s in steps if (ends[1] - ends[0]) / s <= 4), steps[-1])
    out = []
    value = math.ceil(ends[0] / step) * step
    while value <= ends[1]:
        # The way back from what is shown: watts are in proportion, and pace is the other way round.
        one = aerobic.shown(sport, 1.0, hr, settings)
        out.append((value, value / one if sport == "bike" else one / value))
        value += step
    return out


def _date_labels(first: date, today: date, f: Frame) -> list[date]:
    days = [first + timedelta(days=i) for i in range((today - first).days + 1)]
    firsts = [d for d in days if d.day == 1]
    every = max(1, math.ceil(len(firsts) / (8 if f is DESKTOP else 5)))
    return firsts[::every]
