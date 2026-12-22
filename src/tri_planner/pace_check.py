"""A new swim, bike or run threshold suggested when key sessions keep missing, or beating, their targets.

Every target comes from the thresholds, so a threshold that no longer fits shows as the same miss again and again.
`gather` reads the hard key sessions of the last weeks, each interval against its target (`intervals.compare`), and says
for each whether it was too slow, too fast or held, and what else would explain it: heat, a bad night, low readiness,
under-fuelling, hills. `review` turns that into a `Suggestion` (a new threshold), an `Explained` (misses the conditions
explain, so nothing changes) or nothing, per sport. Nothing changes until the athlete says so (`use`, `keep`,
`ask_for_test`), and an answered suggestion comes back only after `QUIET_DAYS`, on new sessions alone.

The rule, its figures and their evidence are in docs/training-science.md ("When key sessions keep missing or beating
their targets").
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from statistics import mean, median

from . import breaks, health_import, intervals, load, nutrition, readiness, workout_stats
from .intervals import SetResult, Verdict
from .matching import is_multisport
from .plan import Sport, Week, monday_of, season
from .planner import Change, ChangeKind, Rule, carried_test, week_sessions
from .races import RaceEffort, race_pace, race_type
from .scheduler import Placement
from .service import actuals_for, save_and_replan, solve_week
from .session_weather import felt_hot, hours_of
from .settings import Settings, current_record, threshold_records
from .store import Activity, Store
from .workouts import Step, for_session, zones_of
from .zones import HEART_RATE_BOUNDS

# How far back the sessions count, and how many of the latest are read.
WINDOW_DAYS = 21
MOST_SESSIONS = 4
# At least this many sessions off target the same way, and this share of those that count. One never does.
LEAST_SESSIONS = 2
LEAST_SHARE = 2 / 3
# The most a threshold moves at once, as a share of it; slower or fewer watts, then faster or more.
MOST_SLOWER = 0.03
MOST_FASTER = 0.02
# A change under this share of the threshold isn't worth asking about.
LEAST_CHANGE = 0.01
# After an answer, or a threshold change, the sport isn't asked about again for this long.
QUIET_DAYS = 14
# A test this close settles it, so nothing is suggested before it.
TEST_SOON_DAYS = 7
# A run this much harder than its distance, for its climbs, is slower than its pace on the flat.
HILLY = 1.02
# The weeks a test can go into (`adaptation.CARRY_PHASES`): not Peak or the taper, which keep fresh for the race.
TEST_PHASES = ("Prep", "Base", "Build")

FIELDS = {Sport.SWIM: "swim_css_s_per_100m", Sport.BIKE: "ftp_w", Sport.RUN: "run_threshold_s_per_km"}
ANSWERS_STATE = "pace_answers"
LAPS_STATE = "pace_laps"


class Outcome(StrEnum):
    SLOW = "slow"  # slower than asked, or fewer watts
    FAST = "fast"  # faster than asked at a normal effort
    HELD = "held"


class Why(StrEnum):
    """What explains a session off its target, so it doesn't count."""

    HEAT = "in heat"
    NIGHT = "after a bad night"
    READINESS = "on a low-readiness day"
    FUELLING = "while under-fuelled"
    HILLS = "on hills"


@dataclass(frozen=True)
class Evidence:
    """One hard key session done, against its targets."""

    day: date
    outcome: Outcome
    # How far past the target's edge its intervals were on average: in the unit the page shows, and as a share of it.
    off: float = 0
    share: float = 0
    why: Why | None = None
    # What the app doesn't know about the day: "the weather", "readiness", "fuelling".
    unknown: tuple[str, ...] = ()
    # FAST: whether heart rate says the effort was normal. False when nothing tells.
    effort_known: bool = False


@dataclass(frozen=True)
class Suggestion:
    sport: Sport
    current: int
    value: int
    faster: bool
    off: float  # as `Evidence.off`, the median of the sessions off target
    capped: bool
    sessions: tuple[Evidence, ...]  # those that count, oldest first
    left_out: tuple[Evidence, ...] = ()

    @property
    def off_target(self) -> list[Evidence]:
        return [e for e in self.sessions if e.outcome is (Outcome.FAST if self.faster else Outcome.SLOW)]

    @property
    def effort_known(self) -> bool:
        return all(e.effort_known for e in self.off_target)

    @property
    def unknown(self) -> list[str]:
        return list(dict.fromkeys(x for e in self.off_target for x in e.unknown))


@dataclass(frozen=True)
class Explained:
    """Misses that would suggest a slower threshold, if what happened on those days didn't explain them."""

    sport: Sport
    current: int
    sessions: tuple[Evidence, ...]

    @property
    def missed(self) -> list[Evidence]:
        return [e for e in self.sessions if e.outcome is Outcome.SLOW]

    @property
    def left_out(self) -> list[Evidence]:
        return [e for e in self.missed if e.why is not None]


# One session


def outcome_of(
    result: SetResult, steps: Sequence[Step], effort: RaceEffort, threshold_hr: float | None = None
) -> tuple[Outcome, float, float, bool] | None:
    """A session's outcome, how far off it was (`Evidence.off` and ``share``) and whether its effort is known. None
    when its intervals don't tell: no verdict, stopped early, or some too fast and some too slow."""
    if not result.intervals:
        return None
    full = [i for i in result.intervals if i.verdict not in (Verdict.CUT_SHORT, Verdict.NOT_DONE)]
    enough = len(result.intervals) * (1 - intervals.ON_TARGET_SHARE)
    slow = [i for i in full if i.verdict is Verdict.TOO_EASY]
    fast = [i for i in full if i.verdict is Verdict.TOO_HARD]
    if result.met:
        return Outcome.HELD, 0, 0, False
    if len(full) < len(result.intervals) / 2:
        return None
    if (len(slow) > enough) == (len(fast) > enough):
        return None
    if slow and len(slow) > enough:
        off = [abs(i.done - i.easier) if i in slow else 0 for i in full]
        return Outcome.SLOW, mean(off), mean(o / i.easier for o, i in zip(off, full, strict=True)), False
    known = _normal_effort(fast, steps, effort, threshold_hr)
    if known is False:
        return Outcome.HELD, 0, 0, False
    off = [abs(i.done - i.harder) if i in fast else 0 for i in full]
    shares = [o / i.harder if o else 0 for o, i in zip(off, full, strict=True)]
    return Outcome.FAST, mean(off), mean(shares), known is True


def _normal_effort(
    fast: Sequence[intervals.Interval], steps: Sequence[Step], effort: RaceEffort, threshold_hr: float | None
) -> bool | None:
    """Whether intervals done faster than asked were done at the effort asked for: their heart rate no higher than the
    top of the target's zone, and never over the threshold heart rate. None when nothing tells. Without a heart rate
    only a target at threshold can say anything: a tempo run done faster than tempo may just have been a harder run."""
    zones = [zones_of(steps[i.step].sport, steps[i.step].target, effort) for i in fast]
    if threshold_hr and all(i.hr for i in fast):
        tops = [min(1.0, HEART_RATE_BOUNDS[min(high, 4) - 1]) * threshold_hr for _, high in zones]
        return mean(i.hr for i in fast) <= mean(tops)
    at_threshold = all(
        low >= 4 and not steps[i.step].target.ftp and not steps[i.step].target.race
        for i, (low, _) in zip(fast, zones, strict=True)
    )
    return None if at_threshold else False


# The rule


def trend(sessions: Sequence[Evidence]) -> Outcome | None:
    """The way the latest sessions are off target, when enough of them are, the last one included and none the other
    way."""
    latest = sessions[-MOST_SESSIONS:]
    if not latest or latest[-1].outcome is Outcome.HELD:
        return None
    way = latest[-1].outcome
    same = sum(e.outcome is way for e in latest)
    if any(e.outcome not in (way, Outcome.HELD) for e in latest):
        return None
    return way if same >= LEAST_SESSIONS and same / len(latest) >= LEAST_SHARE else None


def assess(settings: Settings, sport: Sport, sessions: Sequence[Evidence]) -> Suggestion | Explained | None:
    """What a sport's sessions, oldest first, say about its threshold."""
    current = getattr(settings, FIELDS[sport])
    if not current:
        return None
    counted = [e for e in sessions if e.why is None]
    way = trend(counted)
    if way is None:
        latest = tuple(sessions[-MOST_SESSIONS:])
        explained = trend(latest) is Outcome.SLOW and any(e.why for e in latest if e.outcome is Outcome.SLOW)
        return Explained(sport, current, latest) if explained else None
    faster = way is Outcome.FAST
    latest = tuple(counted[-MOST_SESSIONS:])
    off = [e for e in latest if e.outcome is way]
    # A pace target sits a few seconds from CSS; run and bike targets are a share of the threshold.
    shown = median(e.off for e in off)
    exact = settings.pool.pace_stored(shown) if sport is Sport.SWIM else median(e.share for e in off) * current
    most = max(1, int(current * (MOST_FASTER if faster else MOST_SLOWER)))
    change = min(round(exact), most)
    if change < max(1, round(current * LEAST_CHANGE)):
        return None
    up = faster if sport is Sport.BIKE else not faster  # watts rise with fitness, paces fall
    value = current + change if up else current - change
    if not _allowed(FIELDS[sport], value):
        return None
    left_out = tuple(e for e in sessions if e.why is not None and e.day >= latest[0].day)
    return Suggestion(sport, current, value, faster, shown, round(exact) > most, latest, left_out)


def _allowed(name: str, value: int) -> bool:
    limits = Settings.model_fields[name].metadata
    return all(value >= getattr(m, "ge", value) and value <= getattr(m, "le", value) for m in limits)


# Reading the sessions


def changed_on(settings: Settings, sport: Sport) -> date | None:
    """The day the sport's threshold last changed; None when that isn't known."""
    name, found, before = FIELDS[sport], None, None
    for r in threshold_records(settings):
        if (value := getattr(r, name)) != before:
            found, before = r.day, value
    return found


def _weeks(store: Store, first: date, last: date, today: date) -> Iterator[tuple]:
    monday = monday_of(first)
    while monday <= last:
        if (schedule := store.schedule(monday)) is not None:
            actuals = actuals_for(store, schedule, today)
            for p in sorted(schedule.placements, key=lambda p: (p.day, p.start)):
                yield monday + timedelta(days=p.day), p, actuals.session(p)
        monday += timedelta(days=7)


def gather(store: Store, settings: Settings, today: date) -> dict[Sport, list[Evidence]]:
    """The hard key sessions of the last `WINDOW_DAYS` by sport, oldest first: those done since the sport's threshold
    last changed and since its last test, so a miss against an old threshold never counts again."""
    first = today - timedelta(days=WINDOW_DAYS)
    since = {s: changed_on(settings, s) for s in FIELDS}
    done = []
    for day, p, result in _weeks(store, first, today, today):
        sport = p.session.sport
        if day > today or not result.done or result.log is not None or sport not in FIELDS:
            continue
        if p.session.test:
            since[sport] = max(filter(None, (since[sport], day)))
        elif p.session.key and p.session.hard and day >= first and getattr(settings, FIELDS[sport]):
            done.append((day, p, result))
    laps = _Laps(store)
    zones = load.heart_rate_zones(store)
    out: dict[Sport, list[Evidence]] = {s: [] for s in FIELDS}
    for day, p, result in done:
        sport = p.session.sport
        if since[sport] is not None and day <= since[sport]:
            continue
        acts = [a for a in result.activities if a.sport == sport.value and not is_multisport(a)]
        # A pool set is judged against the wall; open water has currents and a wetsuit.
        if len(acts) != 1 or "open_water" in acts[0].type_key:
            continue
        # A watch's heart rate in water isn't one to judge an effort by.
        hr = load.thresholds_for(sport.value, zones, None, settings).threshold_hr if sport is not Sport.SWIM else None
        if (e := _evidence(store, settings, day, p, acts[0], laps, hr)) is not None:
            out[sport].append(e)
    laps.keep()
    return out


def _evidence(
    store: Store, settings: Settings, day: date, p: Placement, activity: Activity, laps: _Laps, hr: float | None
) -> Evidence | None:
    sport = p.session.sport
    steps = for_session(p.session, p.minutes, settings.swim_css_s_per_100m, settings.pool).steps
    effort = usual = race_type(settings).effort
    if any(s.target is not None and s.target.race for s in steps):
        effort = race_pace(settings, day)
        # A goal asks for a race pace of its own: missing it says nothing about the threshold.
        harder = {
            Sport.SWIM: usual.swim_css_plus_s - effort.swim_css_plus_s > 0.5,
            Sport.BIKE: effort.bike_ftp - usual.bike_ftp > 0.005,
            Sport.RUN: effort.run_threshold - usual.run_threshold > 0.005,
        }
        if harder[sport]:
            return None
    found = outcome_of(intervals.compare(sport, steps, laps.of(activity), settings, effort), steps, effort, hr)
    if found is None:
        return None
    outcome, off, share, effort_known = found
    if outcome is Outcome.HELD:
        return Evidence(day, outcome)
    why, unknown = _conditions(store, settings, day, p, activity, outcome)
    return Evidence(day, outcome, off, share, why, unknown, effort_known)


def _conditions(
    store: Store, settings: Settings, day: date, p: Placement, activity: Activity, outcome: Outcome
) -> tuple[Why | None, tuple[str, ...]]:
    """What explains a session off target, and what isn't known about its day. No data never reads as a good day."""
    unknown = []
    hours = hours_of(store, activity)
    if felt_hot(settings, hours):
        return Why.HEAT, ()
    if not hours and not p.indoor and activity.sport != "swim":
        unknown.append("the weather")
    if (r := readiness.for_day(store, day)) is None:
        unknown.append("readiness")
    else:
        warned = readiness.sleep_warnings(r, readiness.sleep_score(store, day), settings.readiness)
        short = any(s.name is readiness.SignalName.SLEEP and s.off for s in r.signals)
        if short or any(w.last_night for w in warned):
            return Why.NIGHT, ()
        if r.level is not readiness.Level.GREEN:
            return Why.READINESS, ()
    if nutrition.under_fuelled(store, day) is not None:
        return Why.FUELLING, ()
    week = {day - timedelta(days=i) for i in range(1, 8)}
    logged = sum(n.day in week and n.calories_kcal is not None for n in health_import.daily(store))
    if logged < settings.adaptation.low_days:
        unknown.append("fuelling")
    if activity.sport == "run" and outcome is Outcome.SLOW:
        fit = load.fit_summary(store, activity)
        if fit and fit.distance_m and fit.graded_distance_m and fit.graded_distance_m >= fit.distance_m * HILLY:
            return Why.HILLS, ()
    return None, tuple(unknown)


class _Laps:
    """The laps of the recent key sessions, kept once read: a recording takes about a second to read, and Today asks on
    every visit."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.text = store.state(LAPS_STATE)
        try:
            self.saved: dict[str, list] = json.loads(self.text or "{}")
        except ValueError:
            self.saved = {}
        self.used: dict[str, list] = {}

    def of(self, activity: Activity) -> list[workout_stats.Lap]:
        data = self.store.activity_fit(activity.source, activity.source_id)
        # The size tells a recording that came, or was replaced, after the activity was first read.
        key = f"{activity.source}/{activity.source_id}/{len(data or b'')}"
        rows = self.saved.get(key)
        if rows is None:
            laps = workout_stats.recorded_laps(self.store, activity)
            rows = [[x.seconds, x.metres, x.rest, x.avg_hr, x.avg_power] for x in laps]
        self.used[key] = rows
        return [workout_stats.Lap(*row) for row in rows]

    def keep(self) -> None:
        text = json.dumps(self.used)
        if text != (self.text or "{}"):
            self.store.set_state(LAPS_STATE, text)


# The athlete's answers


def _answers(store: Store) -> dict[str, dict]:
    try:
        return json.loads(store.state(ANSWERS_STATE) or "{}")
    except ValueError:
        return {}


def _save_answer(store: Store, sport: Sport, **values: str) -> None:
    answers = _answers(store)
    answers[sport.value] = {**answers.get(sport.value, {}), **values}
    store.set_state(ANSWERS_STATE, json.dumps(answers))


def quiet_until(answered: date) -> date:
    return answered + timedelta(days=QUIET_DAYS)


def review(store: Store, settings: Settings, today: date) -> list[Suggestion | Explained]:
    """What to tell the athlete today, by sport. Nothing in race week, when a test of the sport is days away,
    or while the sport is off ill or injured or coming back."""
    weeks = season(settings)
    week = next((w for w in weeks if w.start == monday_of(today)), None)
    if week is None or week.race_week:
        return []
    answers = _answers(store)
    out = []
    off = breaks.current(settings, today)
    for sport, sessions in gather(store, settings, today).items():
        if off is not None and sport.value in off.sports:
            continue  # ill or injured, or easing back in: not the time for new paces
        given = answers.get(sport.value, {})
        if "answered" in given:
            answered = date.fromisoformat(given["answered"])
            if answered <= today < quiet_until(answered):
                continue
            sessions = [e for e in sessions if e.day > answered]
        found = assess(settings, sport, sessions)
        if isinstance(found, Explained) and "seen" in given:
            seen = date.fromisoformat(given["seen"])
            if all(e.day <= seen for e in found.left_out):
                continue
        if found is not None and not _test_soon(store, sport, today):
            out.append(found)
    return out


def _test_soon(store: Store, sport: Sport, today: date) -> bool:
    last = today + timedelta(days=TEST_SOON_DAYS)
    return any(
        p.session.test and p.session.sport is sport and today <= day <= last and result.status is None
        for day, p, result in _weeks(store, today, last, today)
    )


def suggestion(store: Store, sport: Sport, today: date) -> Suggestion | None:
    return next(
        (s for s in review(store, store.settings(), today) if s.sport is sport and isinstance(s, Suggestion)), None
    )


def with_value(settings: Settings, s: Suggestion, today: date) -> Settings:
    """The settings with the suggested threshold, dated today in its history."""
    new = settings.model_copy(update={FIELDS[s.sport]: s.value, "thresholds_updated": today})
    kept = [r for r in threshold_records(settings) if r.day != today]
    return new.model_copy(update={"threshold_history": [*kept, current_record(new, today)]})


def use(store: Store, s: Suggestion, today: date, now: datetime | None = None, later=None) -> None:
    """Use the suggested threshold from today on. Raises `service.NotApplied` when the plan can't be made with it."""
    settings = store.settings()
    save_and_replan(store, settings, with_value(settings, s, today), today, now, later=later)
    _save_answer(store, s.sport, answered=today.isoformat())


def keep(store: Store, sport: Sport, today: date) -> None:
    _save_answer(store, sport, answered=today.isoformat())


def seen(store: Store, sport: Sport, today: date) -> None:
    """The athlete has read an `Explained`: it is shown again only for another session left out."""
    _save_answer(store, sport, seen=today.isoformat())


def test_week(store: Store, settings: Settings, weeks: Sequence[Week], sport: Sport, today: date) -> Week | None:
    """Next week, when a test of the sport can take the place of its hard session there."""
    monday = monday_of(today) + timedelta(days=7)
    week = next((w for w in weeks if w.start == monday), None)
    if week is None or week.test or week.race_week or week.phase.value not in TEST_PHASES:
        return None
    sessions = carried_test(settings, week_sessions(settings, week, store.edits(monday)), sport)
    return week if any(s.test and s.sport is sport for s in sessions) else None


def ask_for_test(store: Store, sport: Sport, today: date, now: datetime | None = None) -> bool:
    """Put the sport's test into next week, as a change with Undo there. False when no test fits it."""
    settings = store.settings()
    week = test_week(store, settings, season(settings), sport, today)
    if week is None:
        return False
    before = store.edits(week.start)
    change = Change(
        rule=Rule.PACES,
        kind=ChangeKind.TEST,
        reason="Your key sessions kept missing or beating their targets.",
        sport=sport.value,
    )
    edits = before.model_copy(deep=True)
    edits.changes = [*(c for c in edits.changes if c.key != change.key), change]
    planned = store.schedule(week.start)
    store.save_edits(week.start, edits)
    if planned is not None:
        schedule = solve_week(store, week, today, now=now)
        if not any(p.session.test and p.session.sport is sport for p in schedule.placements):
            store.save_edits(week.start, before)
            store.save_schedule(planned)
            return False
    _save_answer(store, sport, answered=today.isoformat())
    return True
