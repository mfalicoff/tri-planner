"""Thresholds read from the test week's synced test activities, for the athlete to confirm in Settings.

Each test in a test week (`races.TESTS`) is matched to a synced activity (`matching.py`); its FIT file gives the result
the athlete would otherwise type in:

- bike: 95% of the best 20-minute average power (FTP);
- run: the average pace over the best 30 minutes (threshold pace);
- swim: (400 m time − 200 m time) / 2 per 100 m (CSS), from the fastest lap of about 400 m and of about 200 m, or of
  400 and 200 yd in a yard pool (`pool.Pool.test_distances`). The athlete presses lap after each time trial; without
  such laps there is no CSS.

A race on the way to the main one can give one too (`latest_race`): a running race that took about an hour, or a bike
race with power, and only a better threshold than the athlete's, since a race also reads low for its course, its heat
and tired legs.

Nothing here changes the thresholds: Settings shows the results and the athlete uses, corrects or declines them
(`decline`). Each is offered until its own threshold changes on or after its test's day, whatever the others do.

The dates each threshold last changed are `Settings.threshold_dates`.
"""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

import fitdecode

from ..core.pool import Pool
from ..core.settings import Settings
from ..planning.activity import Activity, is_open_water
from ..planning.races import is_test_name
from ..planning.sessions import Sport, Week
from ..planning.tune_ups import planned
from ..storage.store import Store
from .matching import actuals_for

FTP_SHARE = 0.95
BIKE_TEST_S = 20 * 60
RUN_TEST_S = 30 * 60
# The time trials in a pool whose whole lengths make them.
STANDARD_M = (400, 200)
# How far a lap may be from a time trial's distance and still count as that time trial.
LAP_TOLERANCE_M = 10
# A running race gives a threshold when it took this long (minutes). Its pace is taken to the pace the athlete could
# hold for an hour by Riegel's formula (docs/training-science.md, "Races on the way").
RACE_RUN_MINUTES = (30, 90)
RIEGEL = 1.06
# How long after a race its result is offered.
RACE_OFFERED_DAYS = 28
# The day of the last test the athlete declined, by threshold.
DECLINED_STATE = "declined_tests"


@dataclass(frozen=True)
class FitTest:
    """What a test needs from a FIT file: time-stamped power and distance, and the laps (metres, seconds)."""

    power: list[tuple[float, float]]
    distance: list[tuple[float, float]]
    laps: list[tuple[float, float]]


def read_test(data: bytes) -> FitTest | None:
    power: list[tuple[float, float]] = []
    distance: list[tuple[float, float]] = []
    laps: list[tuple[float, float]] = []
    start = None
    try:
        with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.DISABLED) as fit:
            for frame in fit:
                if frame.frame_type != fitdecode.FIT_FRAME_DATA:
                    continue
                if frame.name == "lap":
                    metres = _number(frame.get_value("total_distance", fallback=None))
                    seconds = _number(frame.get_value("total_timer_time", fallback=None))
                    if metres and seconds:
                        laps.append((metres, seconds))
                    continue
                if frame.name != "record":
                    continue
                stamp = frame.get_value("timestamp", fallback=None)
                if stamp is None:
                    continue
                start = start or stamp
                t = (stamp - start).total_seconds()
                if (watts := _number(frame.get_value("power", fallback=None))) is not None:
                    power.append((t, watts))
                if (d := _number(frame.get_value("distance", fallback=None))) is not None:
                    distance.append((t, d))
    except (fitdecode.FitError, ValueError, TypeError, OverflowError):
        return None
    return FitTest(power, distance, laps)


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def best_average(samples: Sequence[tuple[float, float]], window_s: float) -> float | None:
    """The highest time-weighted average of a value over any `window_s` seconds; None if the samples are shorter.

    Each sample holds until the next one (gaps over 10 seconds count as zero, a pause)."""
    if len(samples) < 2 or samples[-1][0] - samples[0][0] < window_s:
        return None
    # Cumulative area under the samples, at each sample time.
    times = [t for t, _ in samples]
    area = [0.0]
    for (t0, v0), (t1, _) in zip(samples, samples[1:], strict=False):
        area.append(area[-1] + (v0 if t1 - t0 <= 10 else 0.0) * (t1 - t0))
    best = None
    j = 0
    for i, t in enumerate(times):
        while j < len(times) and times[j] - t < window_s:
            j += 1
        if j == len(times):
            break
        # Area from t to t + window: up to times[j - 1], plus the part of the step that starts there.
        end = t + window_s
        partial = samples[j - 1][1] * (end - times[j - 1]) if times[j] - times[j - 1] <= 10 else 0.0
        value = (area[j - 1] - area[i] + partial) / window_s
        best = value if best is None else max(best, value)
    return best


def best_distance(samples: Sequence[tuple[float, float]], window_s: float) -> float | None:
    """The most metres covered in any `window_s` seconds, from (time, cumulative distance) records."""
    if len(samples) < 2 or samples[-1][0] - samples[0][0] < window_s:
        return None
    best = None
    j = 0
    for t, d in samples:
        while j < len(samples) and samples[j][0] - t < window_s:
            j += 1
        if j == len(samples):
            break
        # Distance at exactly t + window_s, between samples j - 1 and j.
        (t0, d0), (t1, d1) = samples[j - 1], samples[j]
        at = d0 + (d1 - d0) * (t + window_s - t0) / (t1 - t0) if t1 > t0 else d0
        best = at - d if best is None else max(best, at - d)
    return best


def ftp_from(test: FitTest, pool: Pool | None = None) -> int | None:
    watts = best_average(test.power, BIKE_TEST_S)
    return round(watts * FTP_SHARE) if watts else None


def run_threshold_from(test: FitTest, pool: Pool | None = None) -> int | None:
    metres = best_distance(test.distance, RUN_TEST_S)
    return round(RUN_TEST_S / (metres / 1000)) if metres else None


def css_from(test: FitTest, pool: Pool | None = None) -> int | None:
    """From the laps of the pool's time trials, or of 400 and 200 m (a test in another pool) when those are nearer."""

    def fastest(metres: float) -> tuple[float, float] | None:
        """The fastest lap of about ``metres``: its time, and how far off it is."""
        return min(((s, abs(m - metres)) for m, s in test.laps if abs(m - metres) <= LAP_TOLERANCE_M), default=None)

    found = []
    for distances in ((pool or Pool()).test_distances, STANDARD_M):
        far, near = (fastest(d) for d in distances)
        if far is not None and near is not None:
            found.append((far[1] + near[1], css_from_times(far[0], near[0], distances)))
    return min(found, key=lambda f: f[0])[1] if found else None


def css_from_times(far_s: float, near_s: float, distances: tuple[float, float] = STANDARD_M) -> int | None:
    """CSS in seconds per 100 m from two time trials over ``distances`` (metres): the extra time over the extra
    distance, (400 m time − 200 m time) ÷ 2. None when the longer isn't slower."""
    if far_s <= near_s:
        return None
    far, near = distances
    return round((far_s - near_s) * 100 / (far - near))


@dataclass(frozen=True)
class ThresholdResults:
    """The thresholds a test week's synced tests give, None where a test wasn't done or can't be read."""

    week: Week
    race: str = ""  # the race that gave them, instead of the week's tests
    ftp_w: int | None = None
    run_threshold_s_per_km: int | None = None
    swim_css_s_per_100m: int | None = None
    days: dict[str, date] = field(default_factory=dict)  # the day of each one's test
    declined: frozenset[str] = frozenset()  # those the athlete kept their own threshold over

    def values(self) -> dict[str, int]:
        fields = ("ftp_w", "run_threshold_s_per_km", "swim_css_s_per_100m")
        return {k: v for k in fields if (v := getattr(self, k)) is not None}

    def new_for(self, settings: Settings) -> dict[str, int]:
        """The results still to offer: those that differ from the settings, not declined, whose own threshold hasn't
        changed since the test."""

        def waiting(name: str) -> bool:
            changed = settings.threshold_dates.get(name)
            return name not in self.declined and (changed is None or changed < self.days[name])

        return {k: v for k, v in self.values().items() if getattr(settings, k) != v and waiting(k)}


READERS = {Sport.BIKE: ("ftp_w", ftp_from), Sport.RUN: ("run_threshold_s_per_km", run_threshold_from)}
READERS[Sport.SWIM] = ("swim_css_s_per_100m", css_from)


def latest(store: Store, weeks: list[Week], today: date) -> ThresholdResults | None:
    """The results of the latest test week that has started and has a test read from a synced activity."""
    pool = store.settings().pool
    for week in sorted((w for w in weeks if w.test and w.start <= today), key=lambda w: w.start, reverse=True):
        schedule = store.schedule(week.start)
        if schedule is None:
            continue
        actuals = actuals_for(store, schedule, today)
        values: dict[str, int] = {}
        days: dict[str, date] = {}
        for p in schedule.placements:
            sport = p.session.sport
            if not is_test_name(sport, p.session.name):
                continue
            name, reader = READERS[sport]
            for activity in actuals.session(p).activities:
                if is_open_water(activity):
                    continue  # no CSS from open water
                if (value := _read(store, activity, reader, pool)) is not None:
                    values[name] = value
                    days[name] = week.start + timedelta(days=p.day)
                    break
        if values:
            before = _declined(store)
            declined = frozenset(k for k, day in days.items() if k in before and before[k] >= day.isoformat())
            return ThresholdResults(week, days=days, declined=declined, **values)
    return None


def race_threshold(seconds: float, metres: float) -> int | None:
    """The run threshold (seconds per km) a running race gives: the pace over an hour that its time over its distance
    predicts (Riegel). None when it was too short or too long to say."""
    if metres <= 0 or not RACE_RUN_MINUTES[0] * 60 <= seconds <= RACE_RUN_MINUTES[1] * 60:
        return None
    hour_m = metres * (3600 / seconds) ** (1 / RIEGEL)
    return round(3600 / (hour_m / 1000))


def latest_race(store: Store, weeks: list[Week], today: date) -> ThresholdResults | None:
    """What the last race on the way of the last `RACE_OFFERED_DAYS` days gives, when it is better than the athlete's
    own: a race of one sport, a run by its pace or a ride by its best 20 minutes of power, as in the bike test. Never a
    triathlon's legs (each is held back for the next, and a sprint's ride is too short), nor a swim in open water."""
    settings = store.settings()
    recent = [r for r in planned(settings) if 0 <= (today - r.day).days <= RACE_OFFERED_DAYS]
    for race in reversed(recent):
        week = next((w for w in weeks if w.start <= race.day < w.start + timedelta(days=7)), None)
        schedule = store.schedule(week.start) if week is not None else None
        event = next((f for f in schedule.fixed if f.race and f.activity == race.id), None) if schedule else None
        if event is None or event.sport not in (Sport.BIKE.value, Sport.RUN.value):
            continue
        done = actuals_for(store, schedule, today).event(event).activities
        activity = max((a for a in done if a.sport == event.sport), key=lambda a: a.duration_s, default=None)
        if activity is None:
            continue
        if event.sport == Sport.RUN.value:
            name, value = "run_threshold_s_per_km", race_threshold(activity.duration_s, activity.distance_m or 0)
        else:
            name, value = "ftp_w", _read(store, activity, ftp_from, settings.pool)
        now = getattr(settings, name)
        if value is None or (now is not None and (value >= now if name.startswith("run") else value <= now)):
            continue
        before = _declined(store)
        declined = frozenset({name} if before.get(name, "") >= race.day.isoformat() else ())
        return ThresholdResults(week, race=race.name, days={name: race.day}, declined=declined, **{name: value})
    return None


def offered(store: Store, weeks: list[Week], today: date) -> ThresholdResults | None:
    """The results Settings offers now: the newest test week's or the last race's, whichever is later and still has
    something new."""
    settings = store.settings()
    found = [r for r in (latest(store, weeks, today), latest_race(store, weeks, today)) if r and r.new_for(settings)]
    return max(found, key=lambda r: max(r.days.values()), default=None)


def _declined(store: Store) -> dict[str, str]:
    try:
        return json.loads(store.state(DECLINED_STATE) or "{}")
    except ValueError:
        return {}


def decline(store: Store, results: ThresholdResults) -> None:
    """Keep the athlete's own thresholds over the results offered: they aren't offered again. The thresholds and
    their dates stay as they are."""
    days = {k: results.days[k].isoformat() for k in results.new_for(store.settings())}
    store.set_state(DECLINED_STATE, json.dumps(_declined(store) | days))


def _read(store: Store, activity: Activity, reader, pool: Pool) -> int | None:
    data = store.activity_fit(activity.source, activity.source_id)
    test = read_test(data) if data else None
    return reader(test, pool) if test is not None else None
