"""Planned against done: matches synced activities to a week's sessions and other activities.

A pure function of the solved week, the activities and the athlete's time zone. An activity belongs to the day it
started on, on the clock where it was done (`Activity.local_start`: a run at 19:30 in a hotel in New York is that
evening's, whatever the time at home), so a ride that crosses midnight counts on the day it began. Its start is
compared with the planned times on that clock too. ``tz`` (Settings' zone) only reads an activity that has no clock of
its own.

- A swim, ride, run or strength session matches activities of its sport on the same day. Two sessions of a
  sport on one day each take the activity nearest their start time; any further activities of that sport add to
  the nearest session (a run saved in two parts).
- A brick matches a ride followed within 30 minutes by a run, or a multisport activity.
- Other activities (hockey, climbing) match their fixed event on the same day: by name at any time of day,
  then any activity near the event's time that is not swim, bike, run or strength. One that counts as a sport (a
  club ride, a swim squad) first takes an activity of that sport near its time, or named like it, before the day's
  planned sessions of that sport do. Everything left on race day
  counts as the race.
- Anything else is unplanned, shown in the window it started in.

A session whose day is over with nothing matched is missed; one matched with under 70% of its planned time
is partly done. Each sport is tracked from the first day a data source covers it (``tracked_by_sport``): before
it, a session of that sport has no done or missed state. A source that synced anything but strength (a watch)
covers every sport from its first activity; one that only synced strength (a workout log) covers strength only.

The same training is counted once (`distinct`): two activities of one sport that overlap in time (the watch's and the
phone's recording of one run, a head unit's and a virtual-ride app's of one ride) count as the one with power, then
heart rate, then the longer; a multisport activity whose legs were synced too counts as its legs only.

An activity the athlete linked to a session by hand (`store.Store.link`, any sport, any day of the week) is that
session's and nobody else's: it is never unplanned nor taken by another session or other activity, and a linked
session takes no activity by itself (a brick may be linked to its ride and its run). Unlinked, both go back to
automatic matching. A link to a session no longer in the week counts for nothing.

A session the athlete logged by hand (`store.SessionLog`) counts like a synced one: done with its minutes (partly
done under 70%), or missed when skipped, whether or not its sport is tracked. A synced activity of the session's
sport on the same day replaces the log (`kept_logs`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from itertools import permutations
from typing import TYPE_CHECKING

from .scheduler import FixedEvent, FixedKind, Placement, Schedule
from .sessions import Sport
from .workouts import Step

if TYPE_CHECKING:
    from .store import Activity, SessionLog

BRICK_GAP = timedelta(minutes=30)
PARTLY_DONE = 0.7
TRI_SPORTS = ("swim", "bike", "run")
MULTISPORT = ("multi_sport", "triathlon", "duathlon")
# Without a name match, an other activity is taken for an event only if it starts this close to the event's time.
EVENT_REACH_MINUTES = 90
FAR = 10**6
OTHER = "other"


class Status(StrEnum):
    DONE = "done"
    PARTIAL = "partial"
    MISSED = "missed"


@dataclass(frozen=True)
class Result:
    """What happened to one planned session or other activity. ``status`` is None while it is still ahead."""

    status: Status | None
    minutes: int = 0
    activities: tuple[Activity, ...] = ()
    # The athlete's own log, when this result comes from one.
    log: SessionLog | None = None
    # The activities are the ones the athlete linked to the session by hand.
    linked: bool = False

    @property
    def done(self) -> bool:
        return self.status in (Status.DONE, Status.PARTIAL)


@dataclass(frozen=True)
class Unplanned:
    activity: Activity
    day: int
    start: time  # local start time

    @property
    def minutes(self) -> int:
        return _minutes(self.activity.duration_s)


@dataclass
class WeekActuals:
    sessions: dict[str, Result] = field(default_factory=dict)
    fixed: dict[tuple[int, time, str], Result] = field(default_factory=dict)
    unplanned: list[Unplanned] = field(default_factory=list)
    # Swim, bike, run and multisport minutes this week, planned or not.
    done_minutes: int = 0

    def session(self, placement: Placement) -> Result:
        return self.sessions.get(placement.session.id, Result(None))

    def event(self, event: FixedEvent) -> Result:
        return self.fixed.get(_key(event), Result(None))


def local_day(activity: Activity, tz: tzinfo) -> date:
    """The day it was done, where it was done."""
    return activity.local_start(tz).date()


def activity_time(activity: Activity, tz: tzinfo) -> time:
    """When it started, on the clock where it was done."""
    local = activity.local_start(tz)
    return time(local.hour, local.minute)


def log_day(log: SessionLog, tz: tzinfo) -> date:
    """A log's day: its session's planned day, on the clock it was logged in (``tz`` for a start without one)."""
    return log.start.date() if log.start.tzinfo is not None else log.start.replace(tzinfo=tz).date()


def _key(event: FixedEvent) -> tuple[int, time, str]:
    return (event.day, event.start, event.label)


def is_open_water(activity: Activity) -> bool:
    """A swim recorded in open water: its pace isn't a pool's (docs/training-science.md, "Open-water swims")."""
    return activity.sport == "swim" and "open_water" in activity.type_key.lower()


def is_multisport(activity: Activity) -> bool:
    return any(w in activity.type_key.lower() for w in MULTISPORT)


# Two activities of one sport are one recording of the same training when they overlap by at least this share of the
# shorter one; a run saved in two parts, one after the other, doesn't.
SAME_TRAINING = 0.5
# A multisport activity's legs start within it; the watch's clock may round a minute either side.
LEG_SLACK = timedelta(minutes=1)


def _end(activity: Activity) -> datetime:
    return activity.start + timedelta(seconds=activity.duration_s)


def _kind(activity: Activity) -> str:
    """What two activities must share to be one recording: the sport, and for other activities the source's type."""
    if is_multisport(activity):
        return "multisport"
    return f"other:{activity.type_key.lower()}" if activity.sport == OTHER else activity.sport


def _overlap(a: Activity, b: Activity) -> float:
    return (min(_end(a), _end(b)) - max(a.start, b.start)).total_seconds()


def same_training(a: Activity, b: Activity) -> bool:
    if _kind(a) != _kind(b):
        return False
    shorter = min(a.duration_s, b.duration_s)
    return shorter > 0 and _overlap(a, b) >= shorter * SAME_TRAINING


def _richer(a: Activity) -> tuple[bool, bool, float]:
    """Which of two recordings of one session to keep: the one with power, then heart rate, then the longer."""
    return (a.avg_power is not None, a.avg_hr is not None, a.duration_s)


def _near(by_day: dict[date, list[Activity]], a: Activity) -> list[Activity]:
    """The activities that started the day before ``a`` (UTC) to the day after: all that can overlap it, as none
    lasts a day."""
    day = a.start.astimezone(UTC).date()
    return [b for d in (-1, 0, 1) for b in by_day.get(day + timedelta(days=d), [])]


def _by_day(activities: Sequence[Activity]) -> dict[date, list[Activity]]:
    out: dict[date, list[Activity]] = defaultdict(list)
    for a in activities:
        out[a.start.astimezone(UTC).date()].append(a)
    return out


def _has_legs(parent: Activity, near: list[Activity]) -> bool:
    start, end = parent.start - LEG_SLACK, _end(parent) + LEG_SLACK
    return any(a.sport in TRI_SPORTS and not is_multisport(a) and start <= a.start <= end for a in near)


def distinct(activities: Sequence[Activity]) -> list[Activity]:
    """The activities with each piece of training once, in start order: a multisport activity whose swim, ride or run
    legs are there too is left out (its legs count), and of two activities of one sport that overlap (`SAME_TRAINING`)
    only the one with power, then heart rate, then the longer stays.

    A strength workout imported from a workout log (MacroFactor) has no real start time (noon), so it rarely overlaps
    the watch's; `macrofactor.without_duplicates` drops it on any day the watch recorded strength. When it does
    overlap, this keeps the watch's too, as it has heart rate."""
    every = _by_day(activities)
    legs = [a for a in activities if not (is_multisport(a) and _has_legs(a, _near(every, a)))]
    kept: dict[date, list[Activity]] = defaultdict(list)
    for a in sorted(legs, key=_richer, reverse=True):
        if not any(same_training(a, k) for k in _near(kept, a)):
            kept[a.start.astimezone(UTC).date()].append(a)
    return sorted((a for day in kept.values() for a in day), key=lambda a: a.start)


def counts_as_training(activity: Activity) -> bool:
    """Swim, bike, run and multisport: the hours the plan counts. Strength and other activities don't."""
    return activity.sport in TRI_SPORTS or is_multisport(activity)


def tri_minutes_by_week(
    activities: list[Activity], tz: tzinfo, linked: set[tuple[str, str]] | None = None
) -> dict[date, int]:
    """Swim, bike and run minutes done in each week, by its Monday. ``linked`` activities (another sport the athlete
    linked to a swim, ride or run) count too."""
    weeks: dict[date, float] = defaultdict(float)
    for a in activities:
        if counts_as_training(a) or (linked and (a.source, a.source_id) in linked):
            day = local_day(a, tz)
            weeks[day - timedelta(days=day.weekday())] += a.duration_s
    return {monday: _minutes(seconds) for monday, seconds in weeks.items()}


# What each kind of planned item needs tracked before it can be missed. Other activities need a watch.
ALL_SPORTS = (*TRI_SPORTS, "strength", OTHER)


def tracked_by_sport(first_days: dict[tuple[str, str], date]) -> dict[str, date]:
    """The first day each sport is tracked, from each source's first day per sport (`Store.first_days`).

    A source that synced anything but strength (a watch) covers every sport from its first activity; a source
    with only strength (a workout log) covers strength only.
    """
    tracked: dict[str, date] = {}
    sources = {source for source, _ in first_days}
    for source in sources:
        mine = {sport: day for (s, sport), day in first_days.items() if s == source}
        if any(sport != "strength" for sport in mine):
            covered = dict.fromkeys(ALL_SPORTS, min(mine.values()))
        else:
            covered = mine
        for sport, day in covered.items():
            if sport not in tracked or day < tracked[sport]:
                tracked[sport] = day
    return tracked


def _tracked(tracked_from: date | dict[str, date] | None, sport: str) -> date | None:
    if not isinstance(tracked_from, dict):
        return tracked_from
    if sport == Sport.BRICK.value:
        days = [tracked_from[s] for s in ("bike", "run") if s in tracked_from]
        return min(days) if days else None
    return tracked_from.get(sport)


def match_week(
    schedule: Schedule,
    activities: list[Activity],
    tz: tzinfo,
    today: date,
    tracked_from: date | dict[str, date] | None = None,
    links: dict[tuple[str, str], str] | None = None,
) -> WeekActuals:
    """Match the week's activities to its sessions and other activities. Activities outside the week are ignored.

    ``tracked_from`` is one first tracked day for everything, or one per sport (`tracked_by_sport`). ``links`` are
    the athlete's own links, from an activity's ``(source, source_id)`` to a session id of this week: they come
    first, and automatic matching leaves those sessions and activities alone.
    """
    by_day: dict[int, list[Activity]] = defaultdict(list)
    for a in sorted(activities, key=lambda a: a.start):
        offset = (local_day(a, tz) - schedule.week_start).days
        if 0 <= offset < 7:
            by_day[offset].append(a)

    done_minutes = sum(_minutes(a.duration_s) for acts in by_day.values() for a in acts if counts_as_training(a))
    matched: dict[str, list[Activity]] = defaultdict(list)
    ids = {p.session.id for p in schedule.placements}
    endurance = {p.session.id for p in schedule.placements if p.session.sport.value in (*TRI_SPORTS, "brick")}
    for acts in by_day.values():
        for a in list(acts):
            session_id = (links or {}).get((a.source, a.source_id))
            if session_id in ids:
                matched[session_id].append(a)
                acts.remove(a)
                # Another sport done for a swim, ride or run counts as its training.
                if session_id in endurance and not counts_as_training(a):
                    done_minutes += _minutes(a.duration_s)
    linked = set(matched)
    fixed: dict[tuple[int, time, str], list[Activity]] = defaultdict(list)
    unplanned: list[Unplanned] = []
    for day in range(7):
        left = list(by_day.get(day, []))
        placements = [p for p in schedule.placements if p.day == day and p.session.id not in linked]
        events = [f for f in schedule.fixed if f.day == day]
        _match_races([f for f in events if f.race], left, fixed, tz)
        # A club ride or a swim squad (an activity that counts as a sport) takes the ride or swim at its time first.
        _match_counted([f for f in events if f.kind is FixedKind.ACTIVITY and f.sport and not f.race], left, fixed, tz)
        _match_bricks([p for p in placements if p.session.sport is Sport.BRICK], left, matched)
        for sport in (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH):
            _match_sport([p for p in placements if p.session.sport is sport], sport.value, left, matched, tz)
        _match_events([f for f in events if f.kind is FixedKind.ACTIVITY and not f.race], left, fixed, tz)
        race = next((f for f in events if f.kind is FixedKind.RACE), None)
        if race is not None and left:
            fixed[_key(race)].extend(left)
            left = []
        unplanned.extend(Unplanned(a, day, activity_time(a, tz)) for a in left)

    actuals = WeekActuals(
        unplanned=unplanned,
        done_minutes=done_minutes,
    )
    for p in schedule.placements:
        actuals.sessions[p.session.id] = _result(
            p.total_minutes,
            matched.get(p.session.id, []),
            schedule.week_start + timedelta(days=p.day),
            today,
            _tracked(tracked_from, p.session.sport.value),
        )
        if p.session.id in linked:
            actuals.sessions[p.session.id] = replace(actuals.sessions[p.session.id], linked=True)
    for key, acts in fixed.items():
        event = next(f for f in schedule.fixed if _key(f) == key)
        # A race is done however fast it went.
        actuals.fixed[key] = _result(
            0 if event.race else event.minutes, acts, None, today, _tracked(tracked_from, OTHER)
        )
    return actuals


def _result(planned: int, acts: list[Activity], day: date | None, today: date, tracked_from: date | None) -> Result:
    if acts:
        minutes = _minutes(sum(a.duration_s for a in acts))
        status = Status.PARTIAL if planned and minutes < planned * PARTLY_DONE else Status.DONE
        return Result(status, minutes, tuple(acts))
    if day is not None and day < today and tracked_from is not None and day >= tracked_from:
        return Result(Status.MISSED)
    return Result(None)


# Sessions logged by hand

LOG_SOURCE = "log"
BRICK_SPORTS = ("bike", "run")


def log_activity(log: SessionLog) -> Activity:
    """A done log as an activity, for what reads activities (hours, load): at the session's planned start, as long as
    logged. A brick counts as multisport."""
    from .store import Activity

    brick = log.sport == Sport.BRICK.value
    return Activity(
        LOG_SOURCE,
        f"{log.monday.isoformat()}/{log.session_id}",
        "bike" if brick else log.sport,
        "multi_sport" if brick else "logged",
        log.name,
        log.start,
        log.minutes * 60.0,
        utc_offset_min=_offset(log.start),
    )


def _offset(moment: datetime) -> int | None:
    offset = moment.utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else None


def kept_logs(
    logs: list[SessionLog],
    activities: list[Activity],
    tz: tzinfo,
    planned: dict[date, Schedule] | None = None,
    linked: set[tuple[date, str]] | None = None,
) -> list[SessionLog]:
    """The logs no synced activity replaced: one stands unless an activity of its sport (for a brick, a ride, a run or
    a multisport activity) started the same local day, or the athlete linked an activity to its session (``linked``:
    ``(monday, session_id)``). With ``planned`` (the stored weeks by Monday), a log whose session is no longer in its
    week (re-planned away) is left out too."""
    if linked:
        logs = [log for log in logs if (log.monday, log.session_id) not in linked]
    if planned is not None:
        ids = {(monday, p.session.id) for monday, s in planned.items() for p in s.placements}
        logs = [log for log in logs if (log.monday, log.session_id) in ids]
    synced = {(local_day(a, tz), a.sport) for a in activities}
    synced |= {(local_day(a, tz), Sport.BRICK.value) for a in activities if a.sport in BRICK_SPORTS or is_multisport(a)}
    return [log for log in logs if (log_day(log, tz), log.sport) not in synced]


def apply_logs(actuals: WeekActuals, schedule: Schedule, logs: list[SessionLog]) -> None:
    """The week's results with the athlete's logs (`kept_logs`) in place of nothing synced: done with the logged
    minutes, or missed when skipped. Logged minutes of swim, bike, run and bricks add to the week's done minutes."""
    by_id = {log.session_id: log for log in logs if log.monday == schedule.week_start}
    for p in schedule.placements:
        log = by_id.get(p.session.id)
        if log is None or actuals.session(p).done:
            continue
        if not log.done:
            actuals.sessions[p.session.id] = Result(Status.MISSED, log=log)
            continue
        planned = p.total_minutes
        status = Status.PARTIAL if planned and log.minutes < planned * PARTLY_DONE else Status.DONE
        activity = log_activity(log)
        actuals.sessions[p.session.id] = Result(status, log.minutes, (activity,), log)
        if counts_as_training(activity):
            actuals.done_minutes += log.minutes


def _match_bricks(bricks: list[Placement], left: list[Activity], matched: dict[str, list[Activity]]) -> None:
    for brick in bricks:
        pair = _multisport(left) or _ride_then_run(left)
        if pair:
            matched[brick.session.id].extend(pair)
            for a in pair:
                left.remove(a)


def _multisport(left: list[Activity]) -> list[Activity] | None:
    found = next((a for a in left if is_multisport(a)), None)
    return [found] if found else None


def _ride_then_run(left: list[Activity]) -> list[Activity] | None:
    for ride in (a for a in left if a.sport == "bike"):
        end = ride.start + timedelta(seconds=ride.duration_s)
        for run in (a for a in left if a.sport == "run"):
            if end - timedelta(minutes=1) <= run.start <= end + BRICK_GAP:
                return [ride, run]
    return None


def _distance(start: time, activity: Activity, tz: tzinfo) -> int:
    """Minutes between a planned start time and when an activity started, on the clock where it was done."""
    at = activity_time(activity, tz)
    return abs((at.hour * 60 + at.minute) - (start.hour * 60 + start.minute))


def _match_sport(
    placements: list[Placement], sport: str, left: list[Activity], matched: dict[str, list[Activity]], tz: tzinfo
) -> None:
    acts = [a for a in left if a.sport == sport]
    if not placements or not acts:
        return
    # Each part of a session is a target: a session on the commute has its legs and the rest in a window, so a run
    # or ride recorded at a leg's time matches that leg.
    targets = [(p, part.start) for p in placements for part in p.parts] or [(p, p.start) for p in placements]
    # Pair parts and activities one to one, nearest start time first; the rest join their nearest session.
    pairs = _best_pairs(targets, acts, lambda t, a: _distance(t[1], a, tz))
    for (p, _), a in pairs:
        matched[p.session.id].append(a)
    paired = {id(a) for _, a in pairs}
    for a in acts:
        if id(a) not in paired:
            nearest, _ = min(targets, key=lambda t: _distance(t[1], a, tz))
            matched[nearest.session.id].append(a)
        left.remove(a)


def _name_matches(event: FixedEvent, activity: Activity) -> bool:
    words = [w for w in event.label.lower().replace("-", " ").split() if len(w) >= 3]
    text = f"{activity.name or ''} {activity.type_key}".lower().replace("_", " ")
    return any(w in text for w in words)


def _match_events(
    events: list[FixedEvent], left: list[Activity], fixed: dict[tuple[int, time, str], list[Activity]], tz: tzinfo
) -> None:
    for by_name in (True, False):
        open_events = [e for e in events if _key(e) not in fixed]
        if by_name:
            candidates = [a for a in left if any(_name_matches(e, a) for e in open_events)]
        else:
            candidates = [a for a in left if a.sport not in (*TRI_SPORTS, "strength") and not is_multisport(a)]
        if not open_events or not candidates:
            continue

        def cost(e: FixedEvent, a: Activity, by_name: bool = by_name) -> int:
            distance = _distance(e.start, a, tz)
            # Without a name match, only an activity near the event's own time is taken for it.
            if (by_name and not _name_matches(e, a)) or (not by_name and distance > EVENT_REACH_MINUTES):
                return FAR
            return distance

        for e, a in _best_pairs(open_events, candidates, cost):
            if cost(e, a) < FAR:
                fixed[_key(e)].append(a)
                left.remove(a)


def _match_races(
    races: list[FixedEvent], left: list[Activity], fixed: dict[tuple[int, time, str], list[Activity]], tz: tzinfo
) -> None:
    """A race on the way takes what was recorded of its sports (each leg on its own, or one multisport activity) from
    `EVENT_REACH_MINUTES` before its start until as long after its planned end, or named like it at any time of day; a
    B race, with nothing else on its day, all of its sports' recordings when none is near its time."""
    for race in races:
        mine = [a for a in left if a.sport in race.by_sport or (is_multisport(a) and len(race.by_sport) > 1)]
        start = race.start.hour * 60 + race.start.minute

        def near(a: Activity, race: FixedEvent = race, start: int = start) -> bool:
            at = activity_time(a, tz)
            since = at.hour * 60 + at.minute - start
            return -EVENT_REACH_MINUTES <= since <= race.minutes + EVENT_REACH_MINUTES or _name_matches(race, a)

        for a in [a for a in mine if near(a)] or (mine if race.race == "B" else []):
            fixed[_key(race)].append(a)
            left.remove(a)


def _match_counted(
    events: list[FixedEvent], left: list[Activity], fixed: dict[tuple[int, time, str], list[Activity]], tz: tzinfo
) -> None:
    """Other activities that count as a sport (a club ride, a swim squad) take an activity of that sport that starts
    within `EVENT_REACH_MINUTES` of their time, or one named like them at any time of day, so it isn't taken for a
    planned session of the same sport that day."""

    def cost(e: FixedEvent, a: Activity) -> int:
        if a.sport != e.sport:
            return FAR
        distance = _distance(e.start, a, tz)
        if distance <= EVENT_REACH_MINUTES:
            return distance
        return EVENT_REACH_MINUTES + 1 if _name_matches(e, a) else FAR

    candidates = [a for a in left if any(a.sport == e.sport for e in events)]
    if not events or not candidates:
        return
    for e, a in _best_pairs(events, candidates, cost):
        if cost(e, a) < FAR:
            fixed[_key(e)].append(a)
            left.remove(a)


def _best_pairs(targets: list, acts: list[Activity], cost) -> list[tuple]:
    """The one-to-one pairing of targets and activities with the lowest total cost (a day holds only a few)."""
    n = min(len(targets), len(acts))
    best: list[tuple] = []
    best_cost = None
    for chosen in permutations(acts, n):
        for order in permutations(targets, n):
            pairs = list(zip(order, chosen, strict=True))
            total = sum(cost(t, a) for t, a in pairs)
            if best_cost is None or total < best_cost:
                best, best_cost = pairs, total
    return best


def _minutes(seconds: float) -> int:
    return int(round(seconds / 60))


# Per-step completion: a done session's laps against its workout's steps

# A work lap within this share of its step's planned time (or metres) counts as that step; the last lap may be short.
LAP_FIT = (0.75, 1.25)
# A rest lap is looser: the wall and the walk run long.
REST_FIT = (0.4, 2.5)
# A step counts as done at 90% of its planned time (or metres).
STEP_DONE = 0.9


@dataclass(frozen=True)
class StepDone:
    """One workout step against its laps: what was planned and what was done, in metres for a swim step with a
    distance, else seconds. ``reached`` is False for steps after the activity stopped."""

    planned: float
    done: float
    metres: bool
    reached: bool

    @property
    def complete(self) -> bool:
        return self.done >= self.planned * STEP_DONE


@dataclass(frozen=True)
class StepLap:
    """One lap a watch following the workout records: a repeat of a step (``work``) or the rest after it, ``planned``
    long in metres or seconds, and the lap that was it, by index (None: the activity stopped before it)."""

    step: int
    work: bool
    planned: float
    metres: bool
    lap: int | None


def match_laps(
    steps: tuple[Step, ...], laps: tuple[tuple[float, float], ...], rests: tuple[bool, ...] = ()
) -> list[StepLap] | None:
    """The laps (seconds, metres) of the activity that followed a workout, matched to its steps, or None when they
    can't be (no laps, auto-laps every kilometre, a lap too many or too few, a workout not followed).

    A watch following the workout records one lap per step, in order, a rest lap after every repeat (the last
    too, as the watch sends it), and may add one lap after the workout ends. Laps are matched by order; each must
    be close to its step's planned time or distance, except the last, which may stop short, and a lap known to be a
    rest (marked so in ``rests``, or a swim's lap at the wall), which may take any time.
    """
    expected: list[tuple[int, bool, float, bool]] = []  # (step, work, planned, in metres)
    carry = 0  # the last rest of a repeat, which the watch takes off the steps after it (`watch_workouts`)
    for i, s in enumerate(steps):
        if s.repeats == 1 and not s.distance_m and carry:
            if s.seconds <= carry:
                carry -= s.seconds
                continue
            expected.append((i, True, s.seconds - carry, False))
            carry = 0
            continue
        carry = 0
        for _ in range(s.repeats):
            expected.append((i, True, s.distance_m or s.seconds, bool(s.distance_m)))
            if s.repeats > 1 and s.rest_seconds:
                expected.append((i, False, s.rest_seconds, False))
        if s.repeats > 1 and s.rest_seconds:
            carry = s.rest_seconds
    if not laps or len(laps) > len(expected) + 1:
        return None
    for n, ((i, work, planned, metres), (lap_s, lap_m)) in enumerate(zip(expected, laps, strict=False)):
        if not work and ((rests and rests[n]) or (steps[i].sport is Sport.SWIM and not lap_m)):
            continue
        ratio = (lap_m if metres else lap_s) / planned
        low, high = LAP_FIT if work else REST_FIT
        last = n == len(laps) - 1 and len(laps) < len(expected)
        if ratio > high or (ratio < low and not last):
            return None
    return [StepLap(*e, lap=n if n < len(laps) else None) for n, e in enumerate(expected)]


def step_completion(steps: tuple[Step, ...], laps: tuple[tuple[float, float], ...]) -> list[StepDone] | None:
    """Each step of a workout against the laps of the activity that followed it, or None when the laps can't be
    matched (`match_laps`)."""
    matched = match_laps(steps, laps)
    if matched is None:
        return None
    planned = [0.0] * len(steps)
    done = [0.0] * len(steps)
    reached = [False] * len(steps)
    for m in matched:
        if m.work:
            planned[m.step] += m.planned
        if m.lap is not None:
            reached[m.step] = True
            if m.work:
                done[m.step] += laps[m.lap][1 if m.metres else 0]
    # A step the watch folded away entirely (shorter than the rest before it) is reached with the step before it.
    for i in range(1, len(steps)):
        if not planned[i] and reached[i - 1]:
            reached[i] = True
    return [
        StepDone(planned=planned[i], done=done[i], metres=bool(s.distance_m), reached=reached[i])
        for i, s in enumerate(steps)
    ]
