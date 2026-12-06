"""Keeps stored weeks solved: after an edit, after a settings change, or on first view."""

from __future__ import annotations

from datetime import date, timedelta

from .plan import Week, season, week_for
from .planner import plan_week
from .scheduler import Schedule
from .store import Store


def solve_week(store: Store, week: Week, today: date) -> Schedule:
    settings = store.settings()
    schedule = plan_week(
        settings,
        week,
        store.edits(week.start),
        last_solve=store.schedule(week.start),
        previous_week=store.schedule(week.start - timedelta(days=7)),
        today=today,
    )
    store.save_schedule(schedule)
    return schedule


def week_schedule(store: Store, week: Week, today: date) -> Schedule:
    """The stored week, solving it (and any unsolved weeks before it, in order) if needed."""
    ensure_solved(store, today, through=week.start)
    schedule = store.schedule(week.start)
    assert schedule is not None
    return schedule


def ensure_solved(store: Store, today: date, through: date | None = None) -> None:
    for week in season(store.settings()):
        if through is not None and week.start > through:
            break
        if store.schedule(week.start) is None:
            solve_week(store, week, today)


def after_week_edit(store: Store, week: Week, today: date) -> Schedule:
    """Re-solve the edited week, then the next one, whose Monday depends on this Sunday."""
    schedule = solve_week(store, week, today)
    following = week_for(store.settings(), week.start + timedelta(days=7))
    if following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today)
    return schedule


def after_settings_change(store: Store, today: date) -> None:
    """Re-solve every week that is not over yet, in order."""
    for week in season(store.settings()):
        if week.start + timedelta(days=6) >= today:
            solve_week(store, week, today)
