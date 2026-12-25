"""The Health page's "Patterns in your key sessions" (docs/design/screens/health.html, `patterns`): gathers a year of
hard key sessions with the night, readiness and carbohydrate before each, and words what `patterns.compare` finds.

Worked out each time it is shown and never stored. No recording is read for it: `workout_stats.read_laps_job` reads the
laps in the background.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, time, timedelta

from ..core import breaks
from ..core.settings import Settings, threshold_records
from ..planning.activity import Activity, activity_time, is_open_water, local_day
from ..planning.actuals import Result, Status
from ..planning.planner import ChangeKind, Rule
from ..planning.sessions import Session, Sport, monday_of
from ..planning.week_types import Placement, Schedule
from ..sources import health_import
from ..storage.store import HealthDay, Store
from ..training import (
    nutrition,
    readiness,
    session_weather,
    workout_stats,
)
from ..training.matching import actuals_for
from ..training.patterns import MIN_SIDE, PLENTY, WINDOW_DAYS, Comparison, Factor, KeySession, Said, compare, reached
from ..training.readiness import Level, Readiness, SignalName
from . import today as today_page

THRESHOLDS = {Sport.SWIM: "swim_css_s_per_100m", Sport.BIKE: "ftp_w", Sport.RUN: "run_threshold_s_per_km"}
# A session begun before this belongs to the evening before: the night that ended the morning after came later.
NIGHT_OVER = time(4)


@dataclass
class Gathered:
    sessions: list[KeySession]
    eased: int = 0  # hard sessions the low readiness rule made easy
    hot: int = 0
    old_targets: int = 0  # done before the thresholds the app has on record
    reading: bool = False  # some laps are still to be read


def gather(store: Store, settings: Settings, today: date) -> Gathered:
    """The first hard key swim, ride or run of each day of the last year. Tests (no target), bricks, days off ill or
    injured with the return after them, and sessions in heat are left out."""
    first = today - timedelta(days=WINDOW_DAYS)
    tz = settings.zone()
    out = Gathered([])
    schedules = store.schedules()
    low = _Low(store, settings, schedules, first, today)
    past = [s for s in store.past_seasons() if s.race_date >= first]
    found: list[tuple[date, time, str, bool | None, date]] = []
    for monday in sorted(m for m in schedules if monday_of(first) <= m <= today):
        schedule = schedules[monday]
        season = next((s for s in past if monday <= s.race_date), settings)
        for day, start, session in _changed(store, schedule, out, first, today):
            if not _off(settings, session.sport, day):
                found.append((day, start, session.sport.value, None, day))
        if not any(_counts(p.session) for p in schedule.placements):
            continue
        actuals = actuals_for(store, schedule, today)
        for p in schedule.placements:
            result = actuals.session(p)
            if not _counts(p.session) or result.status is None:
                continue
            sport = p.session.sport
            planned = monday + timedelta(days=p.day)
            act = min((a for a in result.activities if a.sport == sport.value), key=lambda a: a.start, default=None)
            day = local_day(act, tz) if act else planned
            start = activity_time(act, tz) if act else p.start
            if not first <= day <= today or _off(settings, sport, day):
                continue
            if act and session_weather.felt_hot(settings, session_weather.hours_of(store, act)):
                out.hot += 1
                continue
            verdict = None
            if result.done:
                then = _thresholds_on(settings, season, sport, day)
                if then is None:
                    out.old_targets += 1
                    continue
                if getattr(then, THRESHOLDS[sport]) is None:
                    continue
                if act and store.has_fit(act.source, act.source_id) and _laps(store, act) is None:
                    out.reading = True
                    continue
                verdict = _verdict(store, then, p, day, result)
            night = day - timedelta(days=1) if act and start < NIGHT_OVER else day
            found.append((day, start, sport.value, verdict, night))
    days = set()
    # One a day: a second one shares its night with the first, and comes on tired legs.
    for day, _, sport, verdict, night in sorted(found, key=lambda f: f[:2]):
        if day not in days:
            days.add(day)
            out.sessions.append(KeySession(day, sport, verdict, low.on(day, night)))
    return out


def _counts(s: Session) -> bool:
    return s.key and s.hard and not s.test and s.sport in THRESHOLDS


def _off(settings: Settings, sport: Sport, day: date) -> bool:
    """Ill, injured, or not yet back to the full plan."""
    return any(b.start <= day < breaks.full_from(settings, b) and sport.value in b.sports for b in settings.breaks)


def _changed(
    store: Store, schedule: Schedule, out: Gathered, first: date, today: date
) -> Iterator[tuple[date, time, Session]]:
    """The hard key sessions missed on a day they are no longer planned on, because the app moved them. Counts those
    it made easy on the way."""
    sessions = {s.id: s for s in [*(p.session for p in schedule.placements), *schedule.dropped]}
    for c in store.edits(schedule.week_start).active():
        day = schedule.week_start + timedelta(days=c.weekday or 0)
        if c.weekday is None or not first <= day <= today:
            continue
        if c.kind is ChangeKind.EASIER and c.rule is Rule.READINESS:
            out.eased += 1
        elif c.kind is ChangeKind.RETRY and (s := sessions.get(c.session or "")) and _counts(s):
            yield day, c.start or time(12), s


def _thresholds_on(settings: Settings, season: Settings, sport: Sport, day: date) -> Settings | None:
    """The season's settings with the sport's threshold as it was on ``day``, so an old session is held to its own
    targets. None when that isn't on record. A change counts from the day after it."""
    name = THRESHOLDS[sport]
    records = threshold_records(settings)
    if not records:
        return season
    record = next((r for r in reversed(records) if r.day < day), None)
    if record is None:
        return None
    return season.model_copy(update={name: getattr(record, name)})


def _laps(store: Store, activity: Activity) -> list[workout_stats.Lap] | None:
    return workout_stats.kept_laps(store, activity, read=False)


def _verdict(store: Store, settings: Settings, p: Placement, day: date, result: Result) -> bool | None:
    # A pool set is swum against the wall; open water has currents, waves and a wetsuit.
    if result.status not in (Status.DONE, Status.PARTIAL) or any(is_open_water(a) for a in result.activities):
        return None
    settings = store.session_settings().on(monday_of(day), p.session, settings)  # its own plan's goal pace
    sets = today_page.main_sets(settings, p, day, result, lambda a: _laps(store, a))
    return reached(sets[0]) if len(sets) == 1 else None


class _Low:
    """Whether a day was a low one for each factor, by the limits the app already has. Only what is known: a night
    without data is never taken from another day, nor for a good one."""

    def __init__(
        self, store: Store, settings: Settings, schedules: dict[date, Schedule], first: date, today: date
    ) -> None:
        self.settings = settings
        self.schedules = schedules
        self.ready = readiness.stored(store, first - timedelta(days=1), today)
        self.scores: dict[date, int] = {}
        for h in store.health():
            _keep_score(self.scores, h)
        health_import.ensure_tables(store)
        rows = health_import.daily(store)
        self.carbs = {r.day: r.carbohydrate_g for r in rows if r.carbohydrate_g is not None and r.day >= first}
        if self.carbs:
            self.training = nutrition.training_by_day(schedules.values())
            self.trend = nutrition.weight_trend(rows)
            self.raised = nutrition.raised_weeks(store)

    def on(self, day: date, night: date) -> dict[Factor, bool]:
        out = {}
        if (r := self.ready.get(night)) is not None:
            out |= self._night(r, night)
        if (carbs := self._carbs(day - timedelta(days=1))) is not None:
            out[Factor.CARBS] = carbs
        return out

    def _night(self, r: Readiness, night: date) -> dict[Factor, bool]:
        out = {Factor.READINESS: r.level is not Level.GREEN}
        if (bad := readiness.bad_night(r, self.scores.get(night), self.settings.readiness)) is not None:
            out[Factor.SLEEP] = bad
        hrv = next((s for s in r.signals if s.name is SignalName.HRV and s.judged), None)
        if hrv is not None:
            out[Factor.HRV] = hrv.off
        return out

    def _carbs(self, day: date) -> bool | None:
        """Under the bottom of that day's own target range. None without a figure, a weight or a plan for the day."""
        monday = monday_of(day)
        if day not in self.carbs or monday not in self.schedules:
            return None
        weight = nutrition.current_weight(self.trend, self.settings, day)
        if weight is None:
            return None
        target = nutrition.day_targets(self.training, day, weight, self.settings, monday in self.raised)
        return self.carbs[day] < target.carbs_g[0]


def _keep_score(scores: dict[date, int], h: HealthDay) -> None:
    if h.sleep_score is not None:
        scores.setdefault(h.day, h.sleep_score)


# What the page shows


@dataclass(frozen=True)
class Words:
    name: str
    after: str  # the low side, as a sentence starts
    other: str  # the other side
    source: str  # what it takes


WORDS = {
    Factor.SLEEP: Words("Sleep", "After short or poor nights", "after other nights", "nights synced from Garmin"),
    Factor.HRV: Words(
        "HRV", "On days with HRV below your range", "on other days", "HRV synced from Garmin, and a range to compare"
    ),
    Factor.READINESS: Words("Readiness", "On yellow and red days", "on green days", "readiness, from Garmin’s data"),
    Factor.CARBS: Words(
        "Carbohydrate",
        "After days under your carbohydrate target",
        "after other days",
        "carbohydrate logged the day before, and your weight",
    ),
}


@dataclass(frozen=True)
class Row:
    name: str
    title: str
    detail: str
    # Both sides' counts as bars, for a pattern and for no clear difference: (label, reached, judged, percent).
    bars: tuple[tuple[str, int, int, int], ...] = ()


@dataclass(frozen=True)
class Panel:
    rows: list[Row]  # what can be said
    waiting: list[Row]  # what can't yet, and why
    notes: list[str]
    reading: bool
    pattern: bool


def panel(store: Store, today: date) -> Panel | None:
    """The section, or None before any key session has a result."""
    found = gather(store, store.settings(), today)
    judged = [s for s in found.sessions if s.reached is not None]
    if not judged:
        return None
    every = [compare(f, found.sessions) for f in Factor]
    said = [c for c in every if c.said in (Said.PATTERN, Said.NO_DIFFERENCE)]
    said.sort(key=lambda c: c.said is not Said.PATTERN)
    patterns = {c.factor for c in said if c.said is Said.PATTERN}
    notes = []
    if Factor.READINESS in patterns and patterns & {Factor.SLEEP, Factor.HRV}:
        notes.append("Readiness is scored from sleep and HRV among others, so these may be one pattern, not several.")
    if found.eased:
        notes.append(f"Left out: {_count(found.eased, 'hard session')} the plan made easy for low readiness.")
    if found.hot:
        notes.append(f"Left out: {_count(found.hot, 'session')} in heat.")
    if found.old_targets:
        notes.append(f"Left out: {_count(found.old_targets, 'session')} from before your targets were on record.")
    return Panel(
        rows=[_row(c) for c in said],
        waiting=[_row(c) for c in every if c not in said],
        notes=notes,
        reading=found.reading,
        pattern=bool(patterns),
    )


def _count(n: int, one: str) -> str:
    return f"{n} {one}{'' if n == 1 else 's'}"


def _row(c: Comparison) -> Row:
    w = WORDS[c.factor]
    low, other = c.low, c.other
    after = w.after[0].lower() + w.after[1:]
    if c.said is Said.PATTERN:
        title = (
            f"{w.after} you reached your targets in {low.reached} of {low.judged} key sessions, "
            f"against {other.reached} of {other.judged} {w.other}."
        )
        return Row(w.name, title, "", _bars(c))
    if c.said is Said.NO_DIFFERENCE:
        detail = "Chance alone could explain the gap. A small real difference could still be there."
        return Row(w.name, "No clear difference", detail, _bars(c))
    if c.said is Said.NO_DATA:
        return Row(w.name, "No data yet", f"It takes {w.source}.")
    if c.said is Said.UNEVEN:
        detail = (
            f"{low.no_result} of {low.every} key sessions {after} were missed or have no result, against "
            f"{other.no_result} of {other.every} {w.other}. Comparing the rest could mislead."
        )
        return Row(w.name, "Can’t be compared fairly", detail)
    so_far = f"{_count(low.judged, 'key session')} {after} so far, and {other.judged} {w.other}."
    if c.said is Said.UNCLEAR:
        detail = f"{so_far} It takes {PLENTY} of each to say there is no clear difference."
        return Row(w.name, "Nothing clear yet", detail)
    return Row(w.name, "Too little yet", f"{so_far} It takes at least {MIN_SIDE} of each.")


def _bars(c: Comparison) -> tuple[tuple[str, int, int, int], ...]:
    w = WORDS[c.factor]
    sides = ((w.after, c.low), (w.other[0].upper() + w.other[1:], c.other))
    return tuple((label, s.reached, s.judged, round(100 * s.share)) for label, s in sides)
