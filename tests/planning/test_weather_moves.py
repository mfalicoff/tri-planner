"""What the weather does to a brick whose run has nowhere indoors to go, to a session the athlete placed, and what the
evening re-plan's rows say. All data here is synthetic; no test reads the machine's clock."""

from datetime import UTC, date, datetime, time, timedelta

from fastapi.testclient import TestClient
from forecasts import FREEZING_RAIN, RAIN, forecast_json
from rules import assert_hard_rules, assert_weather_replan_rules
from signin import sign_in

from tri_planner.core.settings import Facility, FacilityHours, Location, Settings, TimeRange
from tri_planner.planning import conditions
from tri_planner.planning.actuals import Result
from tri_planner.planning.conditions import describe_move
from tri_planner.planning.plan import season, sessions_for, week_for
from tri_planner.planning.planner import Keep, plan_week
from tri_planner.planning.sessions import Sport
from tri_planner.planning.venues import brick_run_outdoors
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.planning.workouts import brick_run
from tri_planner.replanning import forecast_replan
from tri_planner.replanning.service import _said, forced_by_weather, recover_days, solve_week, undo
from tri_planner.sources import weather
from tri_planner.storage.store import Store
from tri_planner.training import nutrition
from tri_planner.web.app import create_app
from tri_planner.web.today import card

PLACE = Location(name="Testville", latitude=40.0, longitude=20.0)
HOT = {"temperature_2m": 38.0, "apparent_temperature": 42.0, "weather_code": 0}
MONDAY = date(2027, 4, 26)  # a Build week: the weekend holds the long sessions
THURSDAY = MONDAY + timedelta(days=3)
EVENING = datetime.combine(THURSDAY, time(18, 10), tzinfo=UTC)


def trainer_only(**update) -> Settings:
    """A trainer at home, no treadmill, a gym with treadmills closed at weekends and no track: a weekend brick's run
    is outdoors."""
    settings = Settings(location=PLACE, **{"gym_treadmills": True, **update})
    settings.facilities[Facility.GYM] = FacilityHours(
        weekdays=[TimeRange(start=time(5, 30), end=time(22))], weekends=[]
    )
    settings.facilities.pop(Facility.TRACK, None)
    return settings


def rehearsal_week(settings: Settings):
    return next(w for w in season(settings) if any(s.rehearsal for s in sessions_for(settings, w)))


def forecast(start: date, bad: dict, fetched: datetime | None = None) -> conditions.Forecast:
    fetched = fetched or datetime.combine(start, time(0), tzinfo=UTC)
    return weather.parse_open_meteo(forecast_json(start, bad=bad), fetched, 40.0, 20.0)


def hot(start: date, first: int, last: int, days: range = range(7)) -> dict:
    return {(start + timedelta(days=d), h): HOT for d in days for h in range(first, last)}


def brick_of(schedule: Schedule) -> Placement:
    return next(p for p in schedule.placements if p.session.sport is Sport.BRICK)


# A brick is indoors only when both its parts are


def test_a_brick_run_is_outdoors_without_a_treadmill_gym_or_track_for_it():
    settings = trainer_only()
    week = rehearsal_week(settings)
    s = next(s for s in sessions_for(settings, week) if s.rehearsal)
    start = 8 * 60
    assert brick_run_outdoors(settings, None, s, 5, start, s.minutes, True)  # Saturday: the gym is closed
    assert not brick_run_outdoors(settings, None, s, 2, start, s.minutes, True)  # Wednesday: the gym is open
    assert not brick_run_outdoors(settings, None, s, 5, start, s.minutes, False)  # outdoors anyway
    # A treadmill at home, in the home training hours: the run is indoors too, until the hours end before it does.
    settings.home_treadmill = True
    assert not brick_run_outdoors(settings, None, s, 5, start, s.minutes, True)
    end = start + s.minutes
    settings.home_hours = FacilityHours(
        days={5: [TimeRange(start=time(7), end=time((end - 10) // 60, (end - 10) % 60))]}
    )
    assert brick_run_outdoors(settings, None, s, 5, start, s.minutes, True)
    # Away from home: a treadmill there, or the run is outdoors.
    away = {5: frozenset({"indoor_bike", "run_outdoors"})}
    assert brick_run_outdoors(settings, away, s, 5, start, s.minutes, True)
    assert not brick_run_outdoors(settings, {5: frozenset({"indoor_bike", "treadmill"})}, s, 5, start, s.minutes, True)


def test_heat_on_the_ride_takes_it_indoors_and_the_row_says_the_run_stays_out():
    settings = trainer_only()
    week = rehearsal_week(settings)
    first = plan_week(settings, week)
    was = brick_of(first)
    assert not was.indoor
    start = was.start.hour * 60 + was.start.minute
    run_from = start + was.minutes - brick_run(was.minutes)
    # Hot over the ride, cool again by the run off the bike.
    bad = hot(week.start, start // 60, run_from // 60, days=range(was.day, was.day + 1))
    w = conditions.hour_weather(settings, forecast(week.start, bad), week.start, week.start)
    second = plan_week(
        settings, week, last_solve=first, weather=conditions.penalties(w), weather_reasons=conditions.reasons(w)
    )
    assert_hard_rules(settings, second)
    now = brick_of(second)
    if now.indoor:  # the ride on the trainer: the run off the bike has nowhere indoors to go
        assert now.run_outdoors
        assert "ride moved indoors, run off the bike still outdoors" in now.weather_change
        assert f"{now.session.name} on Sat: the ride is indoors, the run off the bike outdoors." in second.tradeoffs
    else:  # or to the cooler hours, still outdoors
        assert now.weather_penalty == 0


def test_heat_all_day_names_the_brick_run_outdoors_in_tradeoffs():
    settings = trainer_only()
    week = rehearsal_week(settings)
    first = plan_week(settings, week)
    w = conditions.hour_weather(settings, forecast(week.start, hot(week.start, 0, 24)), week.start, week.start)
    second = plan_week(
        settings, week, last_solve=first, weather=conditions.penalties(w), weather_reasons=conditions.reasons(w)
    )
    assert_hard_rules(settings, second)
    p = brick_of(second)
    # Wherever it goes, its run off the bike is outdoors in the heat, and Trade-offs says so.
    assert p.weather_penalty > 0
    day = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[p.day]
    said = [t for t in second.tradeoffs if t.startswith(f"{p.session.name} on {day}") and "poor forecast" in t]
    assert said, second.tradeoffs
    if p.indoor:
        assert "the run off the bike is outdoors" in said[0]


def test_a_brick_with_its_run_outdoors_shows_the_runs_forecast_and_the_heat_fuelling():
    settings = trainer_only()
    week = rehearsal_week(settings)
    s = next(s for s in sessions_for(settings, week) if s.rehearsal)
    p = Placement(s, 5, "Afternoon", time(15), s.minutes, True, False, run_outdoors=True)
    saturday = week.start + timedelta(days=5)
    f = forecast(week.start, hot(week.start, 17, 20, days=range(5, 6)))  # hot only at the end, when it runs
    c = card(settings, week.start, p, Result(None), None, f, week.start, 70.0)
    assert c.place == "Indoor trainer, then run outdoors" and c.place_short == "Trainer, then run outdoors"
    run = (15 * 60 + s.minutes - brick_run(s.minutes), 15 * 60 + s.minutes)
    assert c.forecast is not None and c.forecast.hot
    assert c.forecast.hours == f"{run[0] // 60}:{run[0] % 60:02d}–{run[1] // 60}:{run[1] % 60:02d}"
    assert c.fuel.fluid_ml_per_hour == nutrition.HOT_FLUID_ML_PER_HOUR
    # The whole brick indoors (the gym open): no outdoor forecast, and the run's heat doesn't reach it.
    inside = Placement(s, 5, "Afternoon", time(15), s.minutes, True, False)
    gym = card(settings, week.start, inside, Result(None), None, f, saturday, 70.0)
    assert gym.forecast is None and gym.place == "Indoor trainer"


def test_a_ride_on_the_trainer_at_home_in_the_heat_takes_the_heat_fuelling():
    # A home is rarely kept cooler than the heat outside, and a trainer has no airflow: the heat figures. The gym is
    # taken to be cooled.
    settings = trainer_only()
    week = week_for(settings, MONDAY)
    s = next(s for s in sessions_for(settings, week) if s.sport is Sport.BIKE and s.minutes > 60)
    f = forecast(MONDAY, hot(MONDAY, 12, 18))
    home = Placement(s, 2, "Afternoon", time(13), s.minutes, True, False)
    c = card(settings, MONDAY, home, Result(None), None, f, MONDAY, 70.0)
    assert c.forecast is None and c.fuel.hot and c.fuel.fluid_ml_per_hour == nutrition.HOT_FLUID_ML_PER_HOUR
    cool = Placement(s, 2, "Morning", time(6), s.minutes, True, False)
    assert not card(settings, MONDAY, cool, Result(None), None, f, MONDAY, 70.0).fuel.hot
    settings.home_trainer = False  # at the gym
    assert not card(settings, MONDAY, home, Result(None), None, f, MONDAY, 70.0).fuel.hot


# What the rows say


def test_a_row_says_indoors_only_when_the_session_is():
    sunday = (6, "Morning", time(8, 15))
    assert describe_move(MONDAY, "Long run", sunday, (6, "Morning", time(7)), False) == "Sunday: Long run moved to 7:00"
    assert (
        describe_move(MONDAY, "Long run", sunday, sunday[:2] + (time(8, 15),), True) == "Sunday: Long run moved indoors"
    )
    assert describe_move(MONDAY, "Ride", sunday, (6, "Morning", time(9)), True) == "Sunday: Ride moved indoors at 9:00"
    assert (
        describe_move(MONDAY, "Ride", sunday, (5, "Evening", time(18)), True)
        == "Sunday: Ride moved to Saturday evening, indoors"
    )
    assert describe_move(MONDAY, "Brick", sunday, sunday, True, run_outdoors=True) == (
        "Sunday: Brick: ride moved indoors, run off the bike still outdoors"
    )


def test_a_session_that_only_moved_earlier_in_the_rain_says_so_and_why():
    settings = Settings(location=PLACE, home_treadmill=False)
    week = week_for(settings, MONDAY)
    s = next(s for s in sessions_for(settings, week) if s.sport is Sport.RUN and s.long)
    was = Placement(s, 6, "Morning", time(8, 15), s.minutes, False, False)
    now = Placement(s, 6, "Morning", time(7), s.minutes, False, False, weather_penalty=3)
    rain = {MONDAY + timedelta(days=6): RAIN}
    w = conditions.hour_weather(settings, forecast(MONDAY, rain), MONDAY, THURSDAY)
    last = Schedule(MONDAY, [was], [], [], [], 0, True)
    said = _said(week, now, last, w)
    assert said.weather_change == f"Sunday: {s.name} moved to 7:00"
    assert "Still outdoors: rain forecast 7:00–" in said.weather_reason
    assert (said.was_day, said.was_start, said.was_indoor) == (6, time(8, 15), False)


# A session the athlete placed still meets the forecast


def placed_setup(tmp_path, sport: Sport, **update):
    store = Store(tmp_path / "db")
    settings = Settings(location=PLACE, **update)
    store.save_settings(settings)
    week = week_for(settings, MONDAY)
    first = solve_week(store, week, MONDAY)
    p = next(
        p for p in first.placements if p.day in (5, 6) and not p.indoor and not p.legs and p.session.sport is sport
    )
    # Where the athlete put it, as an applied draft keeps it.
    edits = store.edits(MONDAY)
    edits.keep_session(Keep.of(p))
    store.save_edits(MONDAY, edits)
    first = solve_week(store, week, MONDAY)
    p = next(q for q in first.placements if q.session.id == p.session.id)
    bad = {(MONDAY + timedelta(days=p.day), h): FREEZING_RAIN for h in range(p.start.hour, p.end.hour + 1)}
    weather.refresh(store, lambda lat, lon: forecast_json(MONDAY, bad=bad), now=EVENING)
    return store, settings, week, first, p


def test_a_ride_the_athlete_placed_goes_indoors_at_its_time_and_undo_keeps_it_out(tmp_path, one_worker):
    # One week of the equally good ones: in some, every weekend ride is indoors and there is none to place outdoors.
    one_worker(0)
    store, settings, week, first, was = placed_setup(tmp_path, Sport.BIKE)
    hours = conditions.hour_weather(settings, weather.current_forecast(store, settings, EVENING), MONDAY, THURSDAY)
    forced = forced_by_weather(first, hours, 3, 6, set())
    assert was.session.id in forced

    assert forecast_replan.evening_replan(store, THURSDAY, EVENING) == [MONDAY]
    after = store.schedule(MONDAY)
    assert_hard_rules(settings, after)
    assert_weather_replan_rules(after, first, forced, recover_days(store, week, THURSDAY))
    now = next(p for p in after.placements if p.session.id == was.session.id)
    day = ("Saturday", "Sunday")[was.day - 5]
    # The athlete's day and time, on the trainer, with a row and Undo.
    assert (now.day, now.window, now.start, now.indoor) == (was.day, was.window, was.start, True)
    assert now.weather_change == f"{day}: {was.session.name} moved indoors"
    assert now.weather_reason.startswith("Freezing rain forecast")
    keep = store.edits(MONDAY).kept(was.session.id)
    assert keep.indoor and not keep.weather_ok  # later re-solves keep it there
    assert next(
        p for p in solve_week(store, week, THURSDAY, now=EVENING).placements if p.session.id == was.session.id
    ).indoor

    back = undo(store, week, f"weather-{was.session.id}", THURSDAY, EVENING)
    p = next(p for p in back.placements if p.session.id == was.session.id)
    assert (p.day, p.start, p.indoor) == (was.day, was.start, False)
    assert store.edits(MONDAY).kept(was.session.id).weather_ok
    # Put back: the next evening leaves it, and Trade-offs says it's outdoors where the athlete put it.
    forecast_replan.evening_replan(store, THURSDAY, EVENING)
    p = next(p for p in store.schedule(MONDAY).placements if p.session.id == was.session.id)
    assert (p.start, p.indoor) == (was.start, False)
    short = ("Sat", "Sun")[was.day - 5]
    assert f"{was.session.name} on {short} is outdoors despite a poor forecast, where you put it." in (
        store.schedule(MONDAY).tradeoffs
    )


def test_a_run_the_athlete_placed_with_nowhere_indoors_stays_and_says_so(tmp_path):
    store, settings, week, first, was = placed_setup(tmp_path, Sport.RUN, home_treadmill=False, facilities={})
    forecast_replan.evening_replan(store, THURSDAY, EVENING)
    after = store.schedule(MONDAY)
    assert_hard_rules(settings, after)
    p = next(p for p in after.placements if p.session.id == was.session.id)
    assert (p.day, p.start, p.indoor) == (was.day, was.start, False)
    short = ("Sat", "Sun")[was.day - 5]
    assert f"{was.session.name} on {short} is outdoors despite a poor forecast, where you put it." in after.tradeoffs
    # The session page promises what happens.
    app = create_app(tmp_path / "db", today=lambda: THURSDAY, run_jobs=False, now=lambda: EVENING)
    with sign_in(TestClient(app)) as c:
        page = c.get(f"/session/{MONDAY.isoformat()}/{was.session.id}").text
    assert "nowhere indoors to run then, so it stays where you put it" in page
    assert "The app moves it" not in page
