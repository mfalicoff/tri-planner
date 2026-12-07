"""Keeps stored weeks solved: after an edit, after a settings change, or on first view.

Weeks that are over and were never planned (a start date in the past, to join a plan midway)
stay unsolved: they show as past. Stored weeks for Mondays no longer in the plan, after the
start or race date moved, are left alone and ignored.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, timedelta

from . import adaptation
from .macrofactor import without_duplicates
from .matching import WeekActuals, counts_as_training, local_day, match_week, tracked_by_sport, tri_minutes_by_week
from .plan import Week, is_past, monday_of, season, week_for
from .planner import ChangeKind, Keep, WeekEdits, plan_week
from .scheduler import Pin, Schedule
from .settings import Settings, StartingVolume
from .store import Store
from .weather import current_forecast, hour_weather, penalties, reasons

log = logging.getLogger(__name__)


def actuals_for(store: Store, schedule: Schedule, today: date) -> WeekActuals:
    """The week's sessions against the activities synced for it."""
    start = schedule.week_start
    # A day either side, so every activity that started in the week in local time is read.
    activities = store.activities_between(start - timedelta(days=1), start + timedelta(days=8))
    tz = store.settings().zone()
    return match_week(schedule, without_duplicates(activities, tz), tz, today, tracked_by_sport(store.first_days()))


def done_minutes_by_week(store: Store) -> dict[date, int]:
    """Swim, bike and run minutes done in each week of synced activities, by Monday."""
    return tri_minutes_by_week(store.activities(), store.settings().zone())


# Recent training is the average of up to this many weeks before the plan's first open week, and needs at least
# MIN_RECENT_WEEKS of synced swim, bike or run history (docs/training-science.md, "Starting volume").
RECENT_WEEKS = 6
MIN_RECENT_WEEKS = 4


def recent_volume(store: Store, before: date) -> StartingVolume | None:
    """Average weekly swim, bike and run hours in the full weeks before the Monday ``before``, counted from the first
    week with a synced endurance activity. None with less than MIN_RECENT_WEEKS of history."""
    tz = store.settings().zone()
    first = before - timedelta(weeks=RECENT_WEEKS)
    activities = [a for a in store.activities_between(first - timedelta(days=1), before) if counts_as_training(a)]
    ever = [a for a in store.activities() if counts_as_training(a)]
    if not ever:
        return None
    since = monday_of(min(local_day(a, tz) for a in ever))
    weeks = [first + timedelta(weeks=i) for i in range(RECENT_WEEKS) if first + timedelta(weeks=i) >= since]
    if len(weeks) < MIN_RECENT_WEEKS:
        return None
    minutes = tri_minutes_by_week(activities, tz)
    hours = sum(minutes.get(m, 0) for m in weeks) / 60 / len(weeks)
    return StartingVolume(hours=round(hours, 1), weeks=len(weeks), before=before)


def with_starting_volume(store: Store, old: Settings | None, new: Settings, today: date) -> Settings:
    """``new`` with the athlete's recent training measured again when the plan is new, its start or race date
    changed, or it has none yet and hasn't started. Otherwise the plan keeps the figure it was made from."""
    dates = old is None or (old.plan_start, old.race_date) != (new.plan_start, new.race_date)
    first = monday_of(new.plan_start)
    unstarted = new.starting_volume is None and today < first + timedelta(days=7)
    if not dates and not unstarted:
        return new
    before = max(first, monday_of(today))
    return new.model_copy(update={"starting_volume": recent_volume(store, before)})


def solve_week(store: Store, week: Week, today: date, open_through: int | None = None) -> Schedule:
    """Solve the week with the latest forecast and store it. With ``open_through``, only sessions up to that day
    may move."""
    schedule = plan(store, week, today, open_through=open_through)
    store.save_schedule(schedule)
    return schedule


def plan(
    store: Store,
    week: Week,
    today: date,
    *,
    open_through: int | None = None,
    edits: WeekEdits | None = None,
    pinned: dict[str, Pin] | None = None,
) -> Schedule:
    """The week solved from its stored state, without storing it. A draft week passes its own ``edits`` and the
    sessions the athlete put somewhere (``pinned``)."""
    settings = store.settings()
    last_solve = store.schedule(week.start)
    weather = hour_weather(settings, current_forecast(store, settings), week.start, today)
    return plan_week(
        settings,
        week,
        edits if edits is not None else store.edits(week.start),
        last_solve=last_solve,
        previous_week=store.schedule(week.start - timedelta(days=7)),
        today=today,
        actuals=actuals_for(store, last_solve, today) if last_solve is not None else None,
        weather=penalties(weather),
        weather_reasons=reasons(weather),
        open_through=open_through,
        pinned=pinned,
    )


def unplanned(week: Week) -> Schedule:
    """What a past week that was never planned shows: nothing."""
    return Schedule(week_start=week.start, placements=[], fixed=[], dropped=[], tradeoffs=[], cost=0, optimal=True)


def week_schedule(store: Store, week: Week, today: date) -> Schedule:
    """The stored week, solving it (and any unsolved weeks before it, in order) if needed.

    A past week that was never planned is not solved: it comes back empty.
    """
    ensure_solved(store, today, through=week.start)
    return store.schedule(week.start) or unplanned(week)


def ensure_solved(store: Store, today: date, through: date | None = None) -> None:
    for week in season(store.settings()):
        if through is not None and week.start > through:
            break
        if not is_past(week, today) and store.schedule(week.start) is None:
            solve_week(store, week, today)


def after_week_edit(store: Store, week: Week, today: date) -> Schedule:
    """Re-solve the edited week, then the next one, whose Monday depends on this Sunday.

    A past week that was never planned keeps its edits but is not solved.
    """
    if is_past(week, today) and store.schedule(week.start) is None:
        return unplanned(week)
    schedule = solve_week(store, week, today)
    following = week_for(store.settings(), week.start + timedelta(days=7))
    if following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today)
    return schedule


def after_settings_change(store: Store, today: date) -> None:
    """Re-plan from the current week: re-solve every week that is not over yet, in order."""
    for week in season(store.settings()):
        if not is_past(week, today):
            solve_week(store, week, today)


# Rules that change the plan (`adaptation.py`)


def adapt(store: Store, today: date) -> list[date]:
    """Run the rules on this week and the next, and re-plan the weeks they change. Returns those Mondays.

    Runs after every sync and import. Each rule acts at most once per week and session.
    """
    settings = store.settings()
    week = week_for(settings, monday_of(today))
    schedule = store.schedule(week.start) if week is not None else None
    if week is None or schedule is None:
        return []
    edits = store.edits(week.start)
    following = week_for(settings, week.start + timedelta(days=7))
    next_edits = store.edits(following.start) if following is not None else None
    actions = adaptation.evaluate(
        settings,
        week,
        schedule,
        actuals_for(store, schedule, today),
        edits,
        following,
        next_edits,
        adaptation.signals(store, today),
    )
    if not actions:
        return []
    by_week = defaultdict(list)
    for a in actions:
        by_week[a.week_start].append(a.change)
    for monday, changes in by_week.items():
        changed = edits if monday == week.start else next_edits
        assert changed is not None
        changed.changes.extend(changes)
        store.save_edits(monday, changed)
        log.info("Plan adapted for the week of %s: %s", monday, ", ".join(c.key for c in changes))
    if week.start in by_week:
        after_week_edit(store, week, today)
    elif following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today)
    return sorted(by_week)


def adapt_after_sync(store: Store, today: date) -> None:
    """`adapt`, logging instead of failing the sync or import that ran it."""
    try:
        adapt(store, today)
    except Exception:
        log.exception("The rules that adapt the plan failed")


def undo(store: Store, week: Week, key: str, today: date) -> Schedule:
    """Undo one change the app made to the week (a row of "Changes the app made"), then re-plan.

    A weather move or a missed session moved elsewhere goes back where it was, and stays there through later
    re-solves. A rule's change is marked undone, so the rule doesn't act again on that week.
    """
    edits = store.edits(week.start)
    schedule = store.schedule(week.start)
    if key.startswith("commute-"):
        day = key.removeprefix("commute-")
        if not day.isdigit() or int(day) not in edits.commute_off:
            raise ValueError("no such change")
        edits.commute_off = [d for d in edits.commute_off if d != int(day)]
    elif key.startswith("weather-") and schedule is not None:
        session = key.removeprefix("weather-")
        p = next((p for p in schedule.placements if p.session.id == session and p.weather_change), None)
        if p is None or p.was_day is None or p.was_window is None or p.was_start is None or p.was_indoor is None:
            raise ValueError("no such change")
        edits.keep_session(
            Keep(
                session=session,
                weekday=p.was_day,
                window=p.was_window,
                start=p.was_start,
                indoor=p.was_indoor,
                legs=list(p.was_legs),
            )
        )
    else:
        change = edits.change(key)
        if change is None or change.undone:
            raise ValueError("no such change")
        change.undone = True
        if change.kind is ChangeKind.RETRY and change.session and change.pin is not None:
            edits.keep_session(
                Keep(
                    session=change.session,
                    weekday=change.weekday,
                    window=change.window,
                    start=change.start,
                    indoor=bool(change.indoor),
                )
            )
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today)
