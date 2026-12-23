"""Heat as a weather limit, and fuelling for heat and for the race. All data here is synthetic; no test reads the
machine's clock."""

from datetime import UTC, date, datetime, time, timedelta

from fastapi.testclient import TestClient
from forecasts import forecast_json
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import Location, Settings, TemperatureUnit, TimeRange
from tri_planner.planning import conditions
from tri_planner.planning.conditions import Condition, Forecast, Hour, hour_condition, hour_weather
from tri_planner.planning.options import TEST_WEATHER, _options
from tri_planner.planning.plan import season, sessions_for, week_for
from tri_planner.planning.planner import plan_week
from tri_planner.planning.sessions import Intensity, Sport
from tri_planner.planning.week_types import FixedKind, ScheduleRequest
from tri_planner.replanning import forecast_replan
from tri_planner.replanning.service import solve_week
from tri_planner.sources import weather
from tri_planner.sources.weather import parse_open_meteo
from tri_planner.storage.store import Store
from tri_planner.training import nutrition as n
from tri_planner.web.app import create_app

MAY = date(2027, 5, 10)  # a Monday
FETCHED = datetime(2027, 5, 10, 4, tzinfo=UTC)
NOW = datetime(2027, 5, 10, 5, tzinfo=UTC)
PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)
HOT = {"temperature_2m": 41.0, "apparent_temperature": 44.0, "weather_code": 0}


def located(**update) -> Settings:
    return Settings(location=PLACE, **update)


def hot_afternoons(start: date = MAY, days: int = 16, first: int = 10, last: int = 20) -> dict:
    """Every day from ``start``, hot from ``first`` o'clock to ``last``; cool mornings."""
    return {(start + timedelta(days=d), h): HOT for d in range(days) for h in range(first, last)}


def forecast(bad: dict, start: date = MAY) -> Forecast:
    return parse_open_meteo(forecast_json(start, bad=bad), FETCHED, 10.0, 20.0)


def hour(apparent: float | None, temperature: float | None = 20.0) -> Hour:
    return Hour(FETCHED, temperature, apparent, 0, 0, 0, 5, 0)


# The heat limit


def test_heat_is_a_limit_by_the_feels_like_temperature():
    settings = located()
    assert hour_condition(settings, hour(32.0)) is Condition.HEAT
    assert hour_condition(settings, hour(31.9, 33.0)) is None  # the air is hot, but it feels under the limit
    assert hour_condition(settings, hour(None, 33.0)) is Condition.HEAT  # no "feels like": the air's
    assert conditions.condition_penalty(settings, Condition.HEAT) == 5
    settings.weather.heat_feels_c = 40.0
    settings.weather.heat_penalty = 7
    assert hour_condition(settings, hour(39.0)) is None
    w = hour_weather(settings, forecast({(MAY, 14): HOT}), MAY, MAY)
    assert (w[(0, 14)].condition, w[(0, 14)].penalty) == (Condition.HEAT, 7)


def test_a_hot_session_says_so_with_its_hottest_hour():
    settings = located(temperature_unit=TemperatureUnit.FAHRENHEIT)
    f = forecast({(MAY, 14): HOT, (MAY, 15): HOT | {"apparent_temperature": 46.0}})
    s = conditions.session_forecast(settings, f, MAY, TimeRange(start=time(13), end=time(16)), MAY)
    assert s.hot and s.condition == "Heat"
    assert s.warning == "Heat forecast 14:00–16:00, 106 °F"  # the hottest hour, not the coolest
    assert ("Temperature", "106 °F, feels like 115 °F") in s.rows
    assert s.icon == "sun"
    cool = conditions.session_forecast(settings, f, MAY, TimeRange(start=time(6), end=time(8)), MAY)
    assert not cool.hot and cool.condition is None
    day = conditions.day_forecast(settings, f, MAY)
    assert day.bad and day.text == "106° heat" and day.phone == "Heat"


def test_outdoor_sessions_go_to_the_cool_hours_or_indoors(one_worker):
    # Of the equally good first weeks, one with its outdoor sessions in the heat early in the week. In some others an
    # easy run is on Friday, and heat 4 days ahead counts half: less than moving it and what makes room for it.
    one_worker(1)
    settings = located()
    week = week_for(settings, MAY)
    first = plan_week(settings, week)
    w = hour_weather(settings, forecast(hot_afternoons()), MAY, MAY)
    hot_before = [p for p in first.placements if not p.indoor and conditions.span_weather(w, p.day, *_span(p))]
    assert hot_before, "the week needs outdoor sessions in the heat to start with"
    second = plan_week(
        settings, week, last_solve=first, weather=conditions.penalties(w), weather_reasons=conditions.reasons(w)
    )
    assert_hard_rules(settings, second)
    outdoors_hot = [p for p in second.placements if not p.indoor and p.weather_penalty > 0]
    assert not outdoors_hot, [(p.session.name, p.day, str(p.start)) for p in outdoors_hot]
    moved = [p for p in second.placements if p.weather_reason]
    assert moved and all(p.weather_reason.startswith("Heat forecast") for p in moved)


def _span(p) -> tuple[int, int]:
    start = p.start.hour * 60 + p.start.minute
    return start, start + p.minutes


def test_a_threshold_test_weighs_the_weather_double():
    settings = located()
    week = next(w for w in season(settings) if any(s.test and s.sport is Sport.RUN for s in sessions_for(settings, w)))
    w = hour_weather(settings, forecast(hot_afternoons(week.start), week.start), week.start, week.start)
    req = ScheduleRequest(week_start=week.start, sessions=sessions_for(settings, week), weather=conditions.penalties(w))
    options = _options(settings, req)
    test = [o for o in options if o.session.test and not o.indoor and o.weather and not o.legs]
    outdoors = [o for o in options if not o.indoor and o.weather and not o.legs]
    other = [o for o in outdoors if not (o.session.test or o.session.long or o.session.hard)]
    assert test and other
    # The heat's penalty (half on days more than 3 days ahead), double for the test (and for a long or hard session).
    long = [o for o in options if (o.session.long or o.session.hard) and not o.indoor and o.weather and not o.legs]
    assert {o.weather for o in long} <= {5 * TEST_WEATHER, 3 * TEST_WEATHER}
    assert {o.weather for o in other} == {5, 3}
    assert {o.weather for o in test} <= {5 * TEST_WEATHER, 3 * TEST_WEATHER}


def test_the_evening_replan_moves_sessions_out_of_the_heat(tmp_path):
    store = Store(tmp_path / "db")
    settings = located()
    store.save_settings(settings)
    first = solve_week(store, week_for(settings, MAY), MAY, now=NOW)
    # The heat comes in the hours of the outdoor sessions planned in the next 3 days; the rest of the day stays cool.
    early = [p for p in first.placements if p.day <= 3 and not p.indoor and not p.legs]
    assert early, "the next 3 days need an outdoor session"
    hot = {
        (MAY + timedelta(days=p.day), h): HOT
        for p in early
        for h in range(_span(p)[0] // 60, (_span(p)[1] - 1) // 60 + 1)
    }
    weather.refresh(store, lambda lat, lon: forecast_json(MAY, bad=hot), FETCHED)
    assert forecast_replan.evening_replan(store, MAY, NOW) == [MAY]
    after = store.schedule(MAY)
    assert_hard_rules(settings, after)
    moved = {p.session.id: p for p in after.placements}
    for p in early:
        q = moved[p.session.id]
        assert q.indoor or q.weather_penalty == 0, (q.session.name, q.day, str(q.start))
        assert q.weather_change


# Fuelling in heat


def test_heat_raises_fluids_and_brings_sodium_from_an_hour():
    cool, hot = n.session_fuelling(75), n.session_fuelling(75, hot=True)
    assert cool.fluid_ml_per_hour == n.FLUID_ML_PER_HOUR and cool.sodium_mg_per_hour is None and not cool.card
    assert hot.fluid_ml_per_hour == n.HOT_FLUID_ML_PER_HOUR == (600, 1000)
    assert hot.sodium_mg_per_hour == n.HOT_SODIUM_MG_PER_HOUR == (300, 700)
    assert hot.card  # Session details shows the Fuelling card in heat from an hour
    assert "drink about 600–1000 ml an hour" in hot.detail and "It's hot" in hot.detail
    assert "300–700 mg of sodium" in hot.detail
    assert n.session_fuelling(45, hot=True).sodium_mg_per_hour is None  # under an hour, water is enough
    # A sweat test stays the limit: the personal range doesn't rise.
    settings = Settings(sweat_test={"before_kg": 70, "after_kg": 69.4, "drunk_ml": 300, "minutes": 60})
    assert (
        n.session_fuelling(120, 70, settings, hot=True).fluid_ml_per_hour
        == n.session_fuelling(120, 70, settings).fluid_ml_per_hour
    )


def test_a_hot_session_shows_heat_and_its_fuelling_on_its_details(tmp_path):
    app = create_app(
        tmp_path / "h.db", today=lambda: MAY, forecast_fetch=lambda lat, lon: forecast_json(MAY), now=lambda: NOW
    )
    store = app.state.store
    settings = store.settings().model_copy(update={"location": PLACE, "body_weight_kg": 70})
    store.save_settings(settings)
    from tri_planner.replanning.service import week_schedule

    # Solved before the heat was forecast, so a session is still outdoors in it (the evening re-plan moves it later).
    schedule = week_schedule(store, week_for(settings, MAY), MAY, NOW)
    p = next(p for p in schedule.placements if not p.indoor and p.session.sport in (Sport.RUN, Sport.BIKE))
    weather.refresh(store, lambda lat, lon: forecast_json(MAY, bad=hot_afternoons(first=0, last=24)), FETCHED)
    with sign_in(TestClient(app)) as c:
        html = c.get(f"/session/{MAY.isoformat()}/{p.session.id}").text
    assert "Heat forecast" in html and "Fine to" not in html
    if p.minutes >= 60:
        assert "600–1000 ml an hour" in html and "It&#39;s hot" in html


# The race


def race_schedule(settings: Settings):
    week = season(settings)[-1]
    assert week.race_week
    return week, plan_week(settings, week)


def test_the_race_counts_as_the_days_session_by_its_expected_duration():
    settings = Settings(goal_seconds=4 * 3600 + 25 * 60)  # a 70.3 in 4:25
    week, schedule = race_schedule(settings)
    race_day = settings.race_date
    training = n.training_by_day([schedule])
    race = next(t for t in training[race_day] if t.race)
    assert (race.minutes, race.intensity, race.long) == (265, Intensity.HARD, True)

    on = n.day_targets(training, race_day, 68)
    assert on.band is n.VERY_HIGH and on.carbs_g == (540, 820) and on.race_day and on.long_day
    assert on.badge == "Race day"
    assert on.during_g is not None and on.during_g[1] >= 60 * 4  # 60–90 g an hour over 2.5 h
    # Carbohydrate loading the 2 days before (10–12 g/kg for 36–48 h).
    for ahead in (1, 2):
        before = n.day_targets(training, race_day - timedelta(days=ahead), 68)
        assert before.band is n.LOADING and before.carbs_g == (680, 820), ahead
        assert before.badge == "Carbohydrate loading" and before.long_day
    assert n.day_targets(training, race_day - timedelta(days=1), 68).reason.startswith(
        "Carbohydrate loading for tomorrow's race: 10–12 g per kg"
    )
    assert n.day_targets(training, race_day - timedelta(days=3), 68).band is not n.LOADING


def test_a_short_race_has_no_loading():
    sprint = n.Training("Sprint race", "race", 75, Intensity.HARD, long=True, race=True)
    day = date(2027, 6, 20)
    training = {day: [sprint]}
    assert n.day_targets(training, day - timedelta(days=1), 70).band is n.REST
    on = n.day_targets(training, day, 70)
    assert on.band is n.MODERATE and on.race_day and not on.long_day


def test_today_on_race_day_gives_in_race_fuelling(tmp_path):
    settings = Settings(goal_seconds=4 * 3600 + 25 * 60, body_weight_kg=68, location=PLACE)
    race_day = settings.race_date
    hot_race = {(race_day, h): HOT for h in range(9, 16)}
    fetched = datetime.combine(race_day, time(4), tzinfo=UTC)
    app = create_app(tmp_path / "r.db", today=lambda: race_day, now=lambda: fetched)
    store = app.state.store
    store.save_settings(settings)
    weather.refresh(store, lambda lat, lon: forecast_json(race_day - timedelta(days=1), bad=hot_race), fetched)
    week = season(settings)[-1]
    race = next(f for f in plan_week(settings, week).fixed if f.kind is FixedKind.RACE)
    with sign_in(TestClient(app)) as c:
        html = c.get("/today").text
    assert "Race day" in html  # the Fuelling card's badge
    assert "540–820 <small>g</small>" in html  # 8–12 g/kg at 68 kg
    assert "Fuel during: 60–90 g carbohydrate an hour" in html
    assert "Eat 70–270 g carbohydrate 1–4 h before the start." in html
    # The race runs into the hot hours (9:00–16:00): more to drink, sodium from the start, and the forecast says so.
    start = race.start.hour * 60 + race.start.minute
    assert start < 16 * 60 and start + race.minutes > 9 * 60
    assert "600–1000 ml an hour" in html and "300–700 mg of sodium" in html
    assert "Heat forecast" in html and "It&#39;s hot" in html


def test_a_hot_session_sends_its_heat_fuelling_to_the_watch():
    from tri_planner.planning.sessions import Session
    from tri_planner.planning.week_types import Placement
    from tri_planner.sending import send_workouts as sw

    settings = located()
    long_run = Session("run-long", Sport.RUN, "Long run", 100, Intensity.EASY)
    out = Placement(long_run, 0, "Morning", time(11), 100, indoor=False, shortened=False)
    inside = Placement(long_run, 0, "Morning", time(11), 100, indoor=True, shortened=False)
    hot = forecast(hot_afternoons())
    assert sw.is_hot(settings, hot, out, MAY, MAY)
    assert not sw.is_hot(settings, hot, inside, MAY, MAY)  # the treadmill
    assert not sw.is_hot(settings, forecast({}), out, MAY, MAY) and not sw.is_hot(settings, None, out, MAY, MAY)
    (cool_w,) = sw.workouts_for(settings, out, MAY, 70.0)
    (hot_w,) = sw.workouts_for(settings, out, MAY, 70.0, hot=True)
    hot_fuel = n.session_fuelling(100, 70.0, settings, hot=True)
    assert hot_w.notes != cool_w.notes and hot_fuel.detail in hot_w.notes
