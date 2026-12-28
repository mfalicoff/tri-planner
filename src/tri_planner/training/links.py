"""Linking by hand: a planned session and the synced activity the athlete actually did for it.

Automatic matching (`matching.match_week`) takes an activity of the session's sport on its day. When the athlete did
the session another way (another day, another sport, a different length), they link the two: from the session
("Link an activity…": the activities of a few days around it, any sport) or from an activity that wasn't planned
("Link to a planned session…": the week's sessions). A link wins over automatic matching and stays through syncs and
re-plans (`store.Store.link`); unlinked, automatic matching takes over again.

A session takes one activity, a brick two (its ride and its run). Links stay within the session's week: the pickers
list only activities done in it. Pure, apart from `link`, which writes to the store.

The links are in the ``activity_links`` table, until Unlink or the activity is deleted. A link replaces a log by hand
(`matching.kept_logs`' `linked`) and counts another sport as the session's training. `activity_choices` lists a
session's activities, its own sport first, and `session_choices` an activity's sessions, not done first.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from ..planning.activity import Activity, local_day
from ..planning.actuals import WeekActuals
from ..planning.sessions import Sport
from ..planning.week_types import Placement, Schedule
from ..storage.store import Store
from .feel import feel_of, typed

# The activities "Link an activity…" lists: done this many days either side of the session, in its week.
AROUND_DAYS = 3
# A brick can take its ride and its run.
BRICK_LINKS = 2

SPORT_WORDS = {"swim": "Swim", "bike": "Ride", "run": "Run", "strength": "Strength"}


def sport_word(activity: Activity) -> str:
    """The activity's sport in a word: Swim, Ride, Run, Strength, or the source's own type ("Indoor rowing")."""
    if activity.sport in SPORT_WORDS:
        return SPORT_WORDS[activity.sport]
    return activity.type_key.replace("_", " ").capitalize() or "Other"


@dataclass(frozen=True)
class ActivityChoice:
    """One activity "Link an activity…" offers: when it was done, and what it already counts for."""

    activity: Activity
    day: date
    start: time
    same_sport: bool
    # The session it is linked to by hand, or what automatic matching gave it to (a session or an other activity).
    linked_to: str | None
    counts_for: str | None

    @property
    def key(self) -> str:
        return activity_key(self.activity)


@dataclass(frozen=True)
class SessionChoice:
    """One session "Link to a planned session…" offers, with what it was done with, if anything."""

    placement: Placement
    day: date
    done: bool
    missed: bool
    # The activity it counts with, and whether the athlete linked it.
    done_with: str | None
    linked: bool


def activity_key(activity: Activity) -> str:
    """The form value that names an activity: its source and its id there."""
    return f"{activity.source}:{activity.source_id}"


def parse_key(value: str) -> tuple[str, str] | None:
    source, sep, source_id = value.partition(":")
    return (source, source_id) if sep and source and source_id else None


def activity_name(activity: Activity) -> str:
    return activity.name or sport_word(activity)


def _owners(schedule: Schedule, actuals: WeekActuals) -> dict[tuple[str, str], tuple[str, bool]]:
    """What each of the week's activities counts for: the session's or other activity's name, and whether linked."""
    owners: dict[tuple[str, str], tuple[str, bool]] = {}
    for p in (*schedule.placements, *schedule.added):
        result = actuals.session(p)
        if result.log is not None:
            continue
        for a in result.activities:
            owners[(a.source, a.source_id)] = (p.session.name, result.linked)
    for f in schedule.fixed:
        if f.added:  # a session the athlete added: among the sessions above
            continue
        for a in actuals.event(f).activities:
            owners[(a.source, a.source_id)] = (f.label, False)
    return owners


def _sports(placement: Placement) -> set[str]:
    sport = placement.session.sport
    return {"bike", "run"} if sport is Sport.BRICK else {sport.value}


def _minutes_apart(a: datetime, b: datetime) -> float:
    return abs((a - b).total_seconds()) / 60


def activity_choices(
    schedule: Schedule,
    placement: Placement,
    activities: list[Activity],
    actuals: WeekActuals,
    tz: tzinfo,
    today: date,
) -> list[ActivityChoice]:
    """The activities a session can be linked to: done from `AROUND_DAYS` before its day to as many after, in its
    week and not after today, any sport; the session's own sport first, then the nearest to its start. The ones
    already linked to this session are left out (the session shows them)."""
    monday = schedule.week_start
    day = monday + timedelta(days=placement.day)
    first = max(monday, day - timedelta(days=AROUND_DAYS))
    last = min(monday + timedelta(days=6), day + timedelta(days=AROUND_DAYS), today)
    planned = datetime.combine(day, placement.start)
    owners = _owners(schedule, actuals)
    mine = {(a.source, a.source_id) for a in actuals.session(placement).activities if actuals.session(placement).linked}
    sports = _sports(placement)
    out = []
    for a in activities:
        key = (a.source, a.source_id)
        if key in mine or not first <= local_day(a, tz) <= last:
            continue
        owner = owners.get(key)
        local = a.local_start(tz)
        out.append(
            (
                (a.sport not in sports, _minutes_apart(local, planned)),
                ActivityChoice(
                    a,
                    local.date(),
                    time(local.hour, local.minute),
                    a.sport in sports,
                    owner[0] if owner and owner[1] else None,
                    owner[0] if owner and not owner[1] else None,
                ),
            )
        )
    return [c for _, c in sorted(out, key=lambda pair: pair[0])]


def session_choices(schedule: Schedule, activity: Activity, actuals: WeekActuals, tz: tzinfo) -> list[SessionChoice]:
    """The week's sessions an activity can be linked to: the ones not done first, then the nearest to when it was
    done."""
    local = activity.local_start(tz)
    out = []
    for p in (*schedule.placements, *schedule.added):
        day = schedule.week_start + timedelta(days=p.day)
        result = actuals.session(p)
        done_with = None
        if result.done:
            done_with = "your log" if result.log is not None else ", ".join(activity_name(a) for a in result.activities)
        missed = result.status is not None and not result.done
        choice = SessionChoice(p, day, result.done, missed, done_with, result.linked)
        out.append(((result.done, _minutes_apart(local, datetime.combine(day, p.start))), choice))
    return [c for _, c in sorted(out, key=lambda pair: pair[0])]


def in_week(activity: Activity, monday: date, tz: tzinfo) -> bool:
    return 0 <= (local_day(activity, tz) - monday).days < 7


def link(store: Store, schedule: Schedule, session_id: str, activity: Activity, now: datetime) -> None:
    """Link ``activity`` to the session: it leaves any session it was linked to, and the session's other link goes
    (a brick keeps its latest, with this one its two). Refuses an activity done outside the session's week."""
    placement = next((p for p in (*schedule.placements, *schedule.added) if p.session.id == session_id), None)
    if placement is None:
        raise ValueError("That session is not in the week.")
    if not in_week(activity, schedule.week_start, store.settings().zone()):
        raise ValueError("That activity was done in another week.")
    # What the athlete said in a log by hand this activity replaced goes with it too; the plan's effort for that
    # session, which they didn't pick, doesn't.
    feel = feel_of(store, activity, store.settings().zone())
    if feel := typed(feel, feel):
        store.save_feel(activity.source, activity.source_id, feel, now=now)
    monday = schedule.week_start
    keep = BRICK_LINKS - 1 if placement.session.sport is Sport.BRICK else 0
    mine = (activity.source, activity.source_id)
    others = [key for key, (_, s) in store.links(monday).items() if s == session_id and key != mine]
    for source, source_id in others[: max(0, len(others) - keep)]:
        store.unlink(source, source_id)
    store.link(activity, monday, session_id, now=now)
