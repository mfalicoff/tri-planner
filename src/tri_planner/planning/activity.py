"""An activity the athlete did, synced or logged by hand, and what counts as one piece of training.

An activity belongs to the day it started on, on the clock where it was done (`Activity.local_start`: a run at 19:30
in a hotel in New York is that evening's, whatever the time at home).

The same training is counted once (`distinct`): two activities of one sport that overlap in time (the watch's and the
phone's recording of one run, a head unit's and a virtual-ride app's of one ride) count as the one with power, then
heart rate, then the longer; a multisport activity whose legs were synced too counts as its legs only. Pure.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from .sessions import Sport


@dataclass(frozen=True)
class SessionLog:
    """A planned session the athlete logged by hand: done (its minutes, an effort out of 10 and an optional short note)
    or skipped. ``start`` is the session's planned start, with its time zone; ``sport`` is the session's (swim, bike,
    run, brick, strength)."""

    monday: date
    session_id: str
    sport: str
    name: str
    start: datetime
    status: str  # done or skipped
    minutes: int
    effort: int | None
    logged_at: datetime
    note: str | None = None  # the athlete's private words: never logged, nor sent to an outside service
    # Whether the athlete picked the effort, or it is the plan's own ("Done as planned", a form's effort left as it
    # was filled in), which gives way to the watch's once an activity replaces the log (`feel.feels`).
    picked: bool = True

    @property
    def done(self) -> bool:
        return self.status == "done"


@dataclass(frozen=True)
class Activity:
    """One synced activity. ``sport`` is swim, bike, run, strength or other; ``type_key`` is the source's own type."""

    source: str
    source_id: str
    sport: str
    type_key: str
    name: str | None
    start: datetime
    duration_s: float
    distance_m: float | None = None
    avg_hr: float | None = None
    max_hr: float | None = None
    avg_power: float | None = None
    max_power: float | None = None
    calories: float | None = None
    # The clock where it was done: minutes ahead of UTC at its start (a watch in New York in winter: -300). Stored
    # with every activity, so a trip or a change of Settings' time zone never moves a finished activity to another
    # day. None only before it is saved (`Store.save_activity` fills it in with Settings' zone).
    utc_offset_min: int | None = None

    def local_start(self, tz: tzinfo) -> datetime:
        """When it started on the clock where it was done (naive): its own offset, else ``tz``'s."""
        if self.utc_offset_min is None:
            return self.start.astimezone(tz).replace(tzinfo=None)
        return (self.start.astimezone(UTC) + timedelta(minutes=self.utc_offset_min)).replace(tzinfo=None)


def offset_minutes(moment: datetime, tz: tzinfo) -> int:
    """``tz``'s offset from UTC at ``moment``, in minutes."""
    offset = moment.astimezone(tz).utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else 0


TRI_SPORTS = ("swim", "bike", "run")
MULTISPORT = ("multi_sport", "triathlon", "duathlon")
OTHER = "other"
BRICK_SPORTS = ("bike", "run")
# The source of a session logged by hand, as an activity.
LOG_SOURCE = "log"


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


def log_activity(log: SessionLog) -> Activity:
    """A done log as an activity, for what reads activities (hours, load): at the session's planned start, as long as
    logged. A brick counts as multisport."""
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


def _minutes(seconds: float) -> int:
    return int(round(seconds / 60))


# A session logged by hand: its effort out of 10 (session RPE) as an intensity factor, 0.5 + 0.05 × effort, so 3, 6
# and 8 give the easy, moderate and hard ones (`planned_load.INTENSITY_FACTOR`). "Done as planned" logs the plan's
# effort for the session.
PLANNED_EFFORT = {"easy": 3, "moderate": 6, "hard": 8}
