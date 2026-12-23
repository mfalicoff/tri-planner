"""The evening re-plan changes only what the forecast forces, says so for each change, and puts no hard session on
the day after red readiness."""

import json
from datetime import UTC, date, datetime, time, timedelta

import pytest
from forecasts import HEAVY_SNOW, forecast_json
from rules import assert_hard_rules, assert_replan_rules, assert_weather_replan_rules

from tri_planner.core.settings import Location, Settings
from tri_planner.planning import conditions
from tri_planner.planning.plan import week_for
from tri_planner.planning.sessions import Sport
from tri_planner.replanning import adaptation, forecast_replan
from tri_planner.replanning.service import forced_by_weather, recover_days, solve_week, undo
from tri_planner.sources import weather
from tri_planner.storage.store import Store
from tri_planner.training.readiness import Level, Readiness, Signal, SignalName

MONDAY = date(2027, 4, 26)  # a Build week: the weekend holds the long run and race-pace intervals, usually outdoors
THURSDAY = MONDAY + timedelta(days=3)
EVENING = datetime.combine(THURSDAY, time(18, 10), tzinfo=UTC)  # the athlete's time zone is UTC
PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)
DAY_LONG = {5: "Saturday", 6: "Sunday"}


def red(store: Store, day: date) -> None:
    off = (Signal(SignalName.HRV, 40.0, 60.0, 52.0, 68.0, judged=True, off=True),)
    store.save_readiness(day, "red", json.dumps(Readiness(day, Level.RED, off).as_dict()))


def setup(tmp_path):
    store = Store(tmp_path / "db")
    settings = Settings(location=PLACE)
    store.save_settings(settings)
    week = week_for(settings, MONDAY)
    first = solve_week(store, week, MONDAY)
    return store, settings, week, first


def test_snow_all_weekend_after_a_red_thursday_moves_only_what_it_must(tmp_path):
    store, settings, week, first = setup(tmp_path)
    # Which weekend sessions are outdoors is a tie between equally good weeks (the solver's workers race), so the
    # checks below hold for whatever the first solve chose, not one placement.
    weekend = [p for p in first.placements if p.day in (5, 6) and not p.indoor and p.minutes]

    red(store, THURSDAY)
    bad = {MONDAY + timedelta(days=d): HEAVY_SNOW for d in (5, 6)}
    weather.refresh(store, lambda lat, lon: forecast_json(MONDAY, bad=bad), now=EVENING)
    hours = conditions.hour_weather(settings, weather.current_forecast(store, settings, EVENING), MONDAY, THURSDAY)
    forced = forced_by_weather(first, hours, 3, 6, set())
    assert forced, "the snow reaches outdoor sessions"

    assert forecast_replan.evening_replan(store, THURSDAY, EVENING) == [MONDAY]
    after = store.schedule(MONDAY)
    assert_hard_rules(settings, after)
    assert_replan_rules(after, first, first_open=3, opens=18 * 60 + 15, red_days={3})
    assert_weather_replan_rules(after, first, forced, recover_days(store, week, THURSDAY))
    # A hard ride the snow reached stays on its day, indoors: the trainer at home is free that day.
    for was in weekend:
        if not (was.session.hard and was.session.sport is Sport.BIKE and was.session.id in forced):
            continue
        now = next(p for p in after.placements if p.session.id == was.session.id)
        assert now.day == was.day and now.indoor
        # Indoors, and at another time when the trainer was free then ("moved indoors at 8:05").
        said = f"{DAY_LONG[was.day]}: {was.session.name} moved indoors"
        assert now.weather_change == said + ("" if now.start == was.start else f" at {now.start:%-H:%M}")

    # Each change is a row in "Changes the app made", and Undo puts the session back.
    rows = adaptation.rows(week, after, store.edits(MONDAY), conditions.reason_icon)
    moved = [p for p in after.placements if p.weather_change]
    assert {r.undo for r in rows} >= {f"weather-{p.session.id}" for p in moved}
    target = moved[0]
    back = undo(store, week, f"weather-{target.session.id}", THURSDAY, EVENING)
    was = next(p for p in first.placements if p.session.id == target.session.id)
    now = next(p for p in back.placements if p.session.id == target.session.id)
    assert (now.day, now.window, now.start, now.indoor) == (was.day, was.window, was.start, was.indoor)


def test_a_session_its_day_cannot_take_moves_but_not_hard_onto_the_day_after_red(tmp_path):
    # No trainer, gym or treadmill: outdoor sessions on a snowy day can only move to another day.
    store = Store(tmp_path / "db")
    settings = Settings(location=PLACE, facilities={}, home_trainer=False, home_treadmill=False)
    store.save_settings(settings)
    week = week_for(settings, MONDAY)
    first = solve_week(store, week, MONDAY)
    red(store, THURSDAY)
    bad = {MONDAY + timedelta(days=d): HEAVY_SNOW for d in (5, 6)}
    weather.refresh(store, lambda lat, lon: forecast_json(MONDAY, bad=bad), now=EVENING)
    hours = conditions.hour_weather(settings, weather.current_forecast(store, settings, EVENING), MONDAY, THURSDAY)
    forced = forced_by_weather(first, hours, 3, 6, set())
    assert forced

    forecast_replan.evening_replan(store, THURSDAY, EVENING)
    after = store.schedule(MONDAY)
    assert_hard_rules(settings, after)
    assert_replan_rules(after, first, first_open=3, opens=18 * 60 + 15, red_days={3})
    assert_weather_replan_rules(after, first, forced, recover_days(store, week, THURSDAY))


@pytest.mark.parametrize("monday", [date(2027, 3, 29), date(2027, 4, 12)])
def test_the_rest_of_the_week_stays_where_it_was(tmp_path, monday):
    # Weeks where a free re-solve of the next days used to move sessions the snow didn't touch.
    store = Store(tmp_path / "db")
    settings = Settings(location=PLACE)
    store.save_settings(settings)
    week = week_for(settings, monday)
    first = solve_week(store, week, monday)
    thursday = monday + timedelta(days=3)
    evening = datetime.combine(thursday, time(18, 10), tzinfo=UTC)
    red(store, thursday)
    bad = {monday + timedelta(days=d): HEAVY_SNOW for d in (5, 6)}
    weather.refresh(store, lambda lat, lon: forecast_json(monday, bad=bad), now=evening)
    hours = conditions.hour_weather(settings, weather.current_forecast(store, settings, evening), monday, thursday)
    forced = forced_by_weather(first, hours, 3, 6, set())

    forecast_replan.evening_replan(store, thursday, evening)
    after = store.schedule(monday)
    assert_hard_rules(settings, after)
    assert_weather_replan_rules(after, first, forced, recover_days(store, week, thursday))


def test_a_calm_forecast_or_one_that_only_clears_changes_nothing(tmp_path):
    store, settings, week, first = setup(tmp_path)
    weather.refresh(store, lambda lat, lon: forecast_json(MONDAY), now=EVENING)
    assert forecast_replan.evening_replan(store, THURSDAY, EVENING) == []
    assert store.schedule(MONDAY).placements == first.placements
