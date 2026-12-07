"""Keeps stored weeks solved: after an edit, after a settings change, or on first view.

Weeks that are over and were never planned (a start date in the past, to join a plan midway)
stay unsolved: they show as past. Stored weeks for Mondays no longer in the plan, after the
start or race date moved, are left alone and ignored.
"""

from __future__ import annotations

from datetime import date, timedelta

from .macrofactor import without_duplicates
from .matching import WeekActuals, match_week, tri_minutes_by_week
from .plan import Week, is_past, season, week_for
from .planner import plan_week
from .scheduler import Schedule
from .store import Store
from .weather import current_forecast, penalties, reasons, slot_weather


def actuals_for(store: Store, schedule: Schedule, today: date) -> WeekActuals:
    """The week's sessions against the activities synced for it."""
    start = schedule.week_start
    # A day either side, so every activity that started in the week in local time is read.
    activities = store.activities_between(start - timedelta(days=1), start + timedelta(days=8))
    tz = store.settings().zone()
    return match_week(schedule, without_duplicates(activities, tz), tz, today, store.tracked_from())


def done_minutes_by_week(store: Store) -> dict[date, int]:
    """Swim, bike and run minutes done in each week of synced activities, by Monday."""
    return tri_minutes_by_week(store.activities(), store.settings().zone())


def solve_week(store: Store, week: Week, today: date, open_through: int | None = None) -> Schedule:
    """Solve the week with the latest forecast. With ``open_through``, only sessions up to that day may move."""
    settings = store.settings()
    last_solve = store.schedule(week.start)
    weather = slot_weather(settings, current_forecast(store, settings), week.start, today)
    schedule = plan_week(
        settings,
        week,
        store.edits(week.start),
        last_solve=last_solve,
        previous_week=store.schedule(week.start - timedelta(days=7)),
        today=today,
        actuals=actuals_for(store, last_solve, today) if last_solve is not None else None,
        weather=penalties(weather),
        weather_reasons=reasons(weather),
        open_through=open_through,
    )
    store.save_schedule(schedule)
    return schedule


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
