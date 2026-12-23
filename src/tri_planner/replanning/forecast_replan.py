"""The evening re-plan: at 6 pm the ``replan`` job re-solves the next 3 days if the forecast for a planned outdoor
session crossed a threshold since the last solve (`service.weather_replan` moves only what the forecast forces).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from ..core.settings import Settings
from ..planning.conditions import REPLAN_DAYS, hour_weather, span_weather
from ..planning.open_water import shut_hours
from ..planning.plan import is_past, week_for
from ..sources.weather import current_forecast
from ..storage.jobs import Job
from .notices import watching
from .service import extend_break, water_shut, weather_replan

log = logging.getLogger(__name__)

REPLAN_JOB = "replan"
REPLAN_AT = time(18)


def outdoor_crossed(settings: Settings, schedule, weather: dict, first_day: int, last_day: int) -> bool:
    """Whether the forecast for a planned outdoor session in the days crossed a threshold since the last solve."""
    for p in schedule.placements:
        if not first_day <= p.day <= last_day:
            continue
        # Commute legs are outdoors; the rest in a window only when it is, and an indoor brick's run off the bike
        # when that is (`Placement.outdoor_spans`).
        spans = p.outdoor_spans
        bad = False
        for start, end in spans:
            now = span_weather(weather, p.day, start, end)
            bad |= now is not None and now.penalty > 0
        if spans and bad != (p.weather_penalty > 0):
            return True
    return False


def evening_replan(store, today: date, now: datetime | None = None) -> list[date]:
    """Re-plan the next days of each week where an outdoor session's forecast crossed a threshold.

    Returns the Mondays of the weeks re-solved.
    """
    # A break ill or injured still on takes the week after this one off too, whether or not a page is opened.
    extend_break(store, today, now)
    settings = store.settings()
    forecast = current_forecast(store, settings, now)
    if forecast is None:
        return []
    last = today + timedelta(days=REPLAN_DAYS)
    mondays = sorted({today - timedelta(days=today.weekday()), last - timedelta(days=last.weekday())})
    solved = []
    for monday in mondays:
        week = week_for(settings, monday)
        schedule = store.schedule(monday)
        if week is None or schedule is None or is_past(week, today):
            continue
        weather = hour_weather(settings, forecast, monday, today)
        first_day = max(0, (today - monday).days)
        last_day = min(6, (last - monday).days)
        # Only what the forecast forces moves; nothing goes in the part of today that is over, onto a red readiness
        # day, or (a hard session) onto the day after one (`service.weather_replan`).
        shut = shut_hours(settings, forecast, monday, today)
        crossed = outdoor_crossed(settings, schedule, weather, first_day, last_day) or any(
            water_shut(p, shut) for p in schedule.placements if first_day <= p.day <= last_day
        )
        if crossed and weather_replan(store, week, today, first_day, last_day, now):
            solved.append(monday)
    if solved:
        log.info("Evening re-plan: re-solved %d week(s) for the forecast", len(solved))
    return solved


def replan_job(store, today: Callable[[], date], now: Callable[[], datetime] | None = None) -> Job:
    def run() -> None:
        moment = now() if now else datetime.now(UTC)
        with watching(store, today(), moment, "weather"):
            evening_replan(store, today(), moment)

    return Job(REPLAN_JOB, run, at=REPLAN_AT)
