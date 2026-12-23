"""Open-water swims: when one is planned, what the weather does to it, its workout, and a synced one's figures.
Synthetic athlete, place and forecasts only."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from forecasts import STORM, forecast_json
from rules import assert_hard_rules, assert_open_water_rules, assert_travel_rules
from signin import sign_in
from test_settings_rejected import page_form

from tri_planner.core.settings import (
    DistanceUnit,
    Facility,
    FacilityHours,
    Location,
    OpenWater,
    Settings,
    TemperatureUnit,
)
from tri_planner.planning import conditions, open_water
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Result, Status
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import BlockedTime, Keep, WeekEdits, plan_week
from tri_planner.planning.races import race_type
from tri_planner.planning.sessions import OPEN_WATER_SWIM, Intensity, Phase, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.venues import placement_place
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.planning.workouts import describe, variant_count, workout
from tri_planner.replanning import adaptation, forecast_replan, notices
from tri_planner.replanning import draft as drafts
from tri_planner.replanning.draft import movables, targets
from tri_planner.replanning.service import plan, reset_week, solve_week, undo, undo_choice
from tri_planner.sending import notifications
from tri_planner.sending.watch_workouts import for_session as watch_workouts
from tri_planner.sources import weather
from tri_planner.storage.store import Store
from tri_planner.training import load
from tri_planner.training.matching import match_week
from tri_planner.web.app import create_app
from tri_planner.web.today import card, main_sets

NORTH = Location(name="Testville", latitude=45.0, longitude=0.0)
SOUTH = Location(name="Southtown", latitude=-38.0, longitude=0.0)
RACE = date(2027, 9, 5)  # Build and Peak in June to August
DOWN = date(2027, 3, 7)  # and in December to February


def athlete(hours: tuple[str, str] = ("6:00–20:00", "8:00–18:00"), **update) -> Settings:
    base = Settings(race_date=RACE, plan_start=date(2026, 12, 7), location=NORTH, swim_css_s_per_100m=110)
    facilities = {**base.facilities, Facility.OPEN_WATER: FacilityHours.from_text(*hours)}
    return base.model_copy(update={"facilities": facilities, **update})


def main_weeks(settings: Settings):
    return [w for w in season(settings) if w.phase in (Phase.BUILD, Phase.PEAK)]


def wet(schedule) -> list[Placement]:
    return [p for p in schedule.placements if p.session.open_water]


def swims(schedule) -> list[Placement]:
    return [p for p in schedule.placements if p.session.sport is Sport.SWIM]


# When


def test_in_season_one_easy_swim_a_week_goes_to_open_water():
    settings = athlete()
    found = 0
    for week in main_weeks(settings):
        schedule = plan_week(settings, week)
        assert_hard_rules(settings, schedule)
        assert_open_water_rules(settings, week, schedule)
        found += len(wet(schedule))
        # It takes the place of a pool swim: the week holds as many.
        assert len(swims(schedule)) == len(swims(plan_week(athlete(("", "")), week)))
    assert found == len(main_weeks(settings))


def test_the_other_phases_swim_in_the_pool():
    settings = athlete(open_water=OpenWater(months=(1, 12)))
    for week in season(settings):
        if week.phase in (Phase.BASE, Phase.TAPER):
            assert not wet(plan_week(settings, week))


def test_out_of_season_every_swim_is_in_the_pool():
    settings = athlete(open_water=OpenWater(months=(10, 4)))
    for week in main_weeks(settings):
        assert not wet(plan_week(settings, week))


def test_the_season_follows_the_hemisphere_until_the_athlete_sets_it():
    assert athlete().open_water_months == (6, 9)
    assert athlete(location=SOUTH).open_water_months == (12, 3)
    assert athlete(location=SOUTH, open_water=OpenWater(months=(1, 2))).open_water_months == (1, 2)
    settings = athlete(location=SOUTH, race_date=DOWN, plan_start=date(2026, 7, 6))
    week = main_weeks(settings)[-1]
    schedule = plan_week(settings, week)
    assert week.start.month in (1, 2) and wet(schedule)
    assert_open_water_rules(settings, week, schedule)


def test_the_season_can_end_inside_a_week():
    settings = athlete(open_water=OpenWater(months=(8, 8)))
    # Monday, July 26 to Sunday, August 1: only Sunday is in the season.
    assert {d for d, _, _ in open_water.open_spans(settings, date(2027, 7, 26), {})} == {6}


def test_without_open_water_the_solver_is_asked_the_same_as_before():
    settings = athlete(("", ""))
    for week in main_weeks(settings)[:3]:
        schedule = plan_week(settings, week)
        request, options = schedule.solved[:2]
        assert request.water == {}
        assert not any(o.session.open_water or o.place is Facility.OPEN_WATER for o in options)
    assert Settings().has_open_water is False


def test_without_a_town_there_is_none_since_daylight_is_not_known():
    settings = athlete(location=None)
    for week in main_weeks(settings)[:3]:
        assert not wet(plan_week(settings, week))


def test_a_race_without_a_swim_gets_none(monkeypatch):
    settings = athlete()
    race = race_type(settings)
    dry = replace(race, legs=tuple(leg for leg in race.legs if leg.sport is not Sport.SWIM))
    monkeypatch.setattr(open_water, "race_type", lambda s: dry)
    assert not wet(plan_week(settings, main_weeks(settings)[1]))


def test_only_in_daylight():
    settings = athlete(("0:00–23:45", "0:00–23:45"))
    week = main_weeks(settings)[0]
    for day, start, end in open_water.open_spans(settings, week.start, {}):
        assert 3 * 60 < start and end < 21 * 60, day


def test_the_trip_there_is_left_around_it():
    settings = athlete(travel_minutes={Facility.OPEN_WATER: 30, Facility.POOL: 10})
    week = main_weeks(settings)[1]
    schedule = plan_week(settings, week)
    (p,) = wet(schedule)
    assert placement_place(settings, p) is Facility.OPEN_WATER
    assert_travel_rules(settings, schedule)


def test_none_on_a_day_away():
    from tri_planner.planning.planner import Away

    settings = athlete()
    week = main_weeks(settings)[1]
    away = WeekEdits(away=[Away(days=[2, 3, 4, 5, 6], there=["pool", "run_outdoors"])])
    schedule = plan_week(settings, week, away)
    assert_open_water_rules(settings, week, schedule, away={2, 3, 4, 5, 6})


def test_the_forced_solver_agrees_with_the_planner_details():
    from tri_planner.planning.planner_details import Explainer

    settings = athlete()
    schedule = plan_week(settings, main_weeks(settings)[1])
    ex = Explainer.for_schedule(settings, schedule.solved[0], schedule)
    assert ex.cost == schedule.cost
    sid = wet(schedule)[0].session.id
    checked = set()
    for j in ex.by_session[sid]:
        option = ex.options[j]
        if j == ex.at.get(sid) or option.indoor in checked:
            continue
        before, after, st = ex.price(sid, j)
        week = {k: v for k, v in ex.chosen.items() if k != ex.at.get(sid)} | {j: st}
        full = ex.evaluator.evaluate(week)
        if full.breaches:
            continue
        assert solve(settings, schedule.solved[0], force=week).cost == full.cost
        checked.add(option.indoor)
    assert checked == {True, False}


# The weather


def forecasts(settings: Settings, monday: date, bad: dict):
    data = forecast_json(monday, bad={k: v for k, v in bad.items()})
    data = {**data, "hourly": {**data["hourly"], "apparent_temperature": data["hourly"]["temperature_2m"]}}
    return weather.parse_open_meteo(data, datetime.combine(monday, time(5), UTC), 45.0, 0.0)


@pytest.mark.parametrize(
    "bad", [STORM, {"wind_speed_10m": 25.0}, {"temperature_2m": 9.0}], ids=["storm", "wind", "cold"]
)
def test_a_forecast_over_a_limit_shuts_the_water(bad):
    settings = athlete()
    week = main_weeks(settings)[1]
    days = {week.start + timedelta(days=d): bad for d in range(7)}
    shut = open_water.shut_hours(settings, forecasts(settings, week.start, days), week.start, week.start)
    schedule = plan_week(settings, week, water_shut=shut)
    assert not wet(schedule)
    assert len(swims(schedule)) == len(swims(plan_week(settings, week)))  # all in the pool


def test_a_thunderstorm_shuts_the_hour_after_it_too_and_the_rest_of_the_day_stays_open():
    settings = athlete()
    monday = main_weeks(settings)[1].start
    shut = open_water.shut_hours(settings, forecasts(settings, monday, {(monday, 10): STORM}), monday, monday)
    assert set(shut) == {(0, 10), (0, 11)}
    spans = [(a, b) for d, a, b in open_water.open_spans(settings, monday, shut) if d == 0]
    assert spans == [(6 * 60, 10 * 60), (12 * 60, spans[-1][1])]


def test_rain_alone_does_not_send_it_to_the_pool():
    settings = athlete()
    monday = main_weeks(settings)[1].start
    rain = {monday: {"precipitation_probability": 90, "precipitation": 3.0, "weather_code": 63}}
    assert open_water.shut_hours(settings, forecasts(settings, monday, rain), monday, monday) == {}


def stored(tmp_path, settings: Settings):
    store = Store(tmp_path / "db")
    store.save_settings(settings)
    week = main_weeks(settings)[1]
    return store, week, solve_week(store, week, week.start)


def storm_on(store: Store, settings: Settings, week, day: int, now: datetime) -> None:
    bad = {week.start + timedelta(days=day): STORM}
    weather.refresh(store, lambda lat, lon: forecast_json(week.start, bad=bad), now=now)


def evening_before(week, day: int) -> tuple[date, datetime]:
    today = week.start + timedelta(days=max(0, day - 1))
    return today, datetime.combine(today, time(5), UTC)


def test_the_evening_replan_takes_it_to_the_pool_and_says_so(tmp_path):
    # The pool is open all day, so the day itself takes the swim.
    settings = athlete()
    pool = FacilityHours.from_text("6:00–21:00", "6:00–21:00")
    settings = settings.model_copy(update={"facilities": {**settings.facilities, Facility.POOL: pool}})
    store, week, first = stored(tmp_path, settings)
    (was,) = wet(first)
    today, now = evening_before(week, was.day)
    storm_on(store, settings, week, was.day, now)
    assert forecast_replan.evening_replan(store, today, now) == [week.start]
    after = store.schedule(week.start)
    p = next(p for p in after.placements if p.session.id == was.session.id)
    assert p.indoor and p.session.name == "Endurance swim" and p.day == was.day
    assert p.weather_change.startswith(f"{was_day(was)}: Open-water swim moved to the pool")
    assert p.weather_reason.startswith("Thunderstorms forecast ")
    assert_hard_rules(settings, after)
    # The other days stay as they were (the storm moves that day's outdoor sessions too).
    rest = {q.session.id: (q.day, q.start) for q in first.placements if q.day != was.day}
    assert {q.session.id: (q.day, q.start) for q in after.placements if q.session.id in rest} == rest
    # The row has no Undo: the water stays shut.
    (row,) = [
        r for r in adaptation.rows(week, after, store.edits(week.start), conditions.reason_icon) if "pool" in r.what
    ]
    assert row.undo is None
    with pytest.raises(ValueError, match="no such change"):
        undo(store, week, f"weather-{p.session.id}", today, now)


def test_the_notification_says_it_went_to_the_pool_and_offers_no_undo(tmp_path):
    settings = athlete()
    pool = FacilityHours.from_text("6:00–21:00", "6:00–21:00")
    settings = settings.model_copy(update={"facilities": {**settings.facilities, Facility.POOL: pool}})
    store, week, first = stored(tmp_path, settings)
    (was,) = wet(first)
    today, now = evening_before(week, was.day)
    before = notices._weeks(store, today)[week.start]
    storm_on(store, settings, week, was.day, now)
    forecast_replan.evening_replan(store, today, now)
    after = notices._weeks(store, today)[week.start]
    changes = {sid: rest for sid, *rest in notices._changes(before, after, "weather")}
    old, new, why, undo_offered = changes[was.session.id]
    title, text = notifications._said(old, new, today)
    assert title == "Open-water swim moved to the pool"
    assert text.startswith("Open-water swim moved to the pool, to") and why.startswith("Thunderstorms forecast")
    assert not undo_offered


def was_day(p: Placement) -> str:
    return ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")[p.day]


def test_with_the_pool_closed_it_follows_the_rules_of_a_rained_off_session(tmp_path):
    settings = athlete()
    settings = settings.model_copy(update={"facilities": {**settings.facilities, Facility.POOL: FacilityHours()}})
    store, week, first = stored(tmp_path, settings)
    (was,) = wet(first)
    today, now = evening_before(week, was.day)
    storm_on(store, settings, week, was.day, now)
    forecast_replan.evening_replan(store, today, now)
    after = store.schedule(week.start)
    shut = open_water.shut_hours(settings, weather.current_forecast(store, settings, now), week.start, today)
    assert_open_water_rules(settings, week, after, shut)
    # On another open day, saying so, or dropped when there is none: never in the storm.
    moved = wet(after)
    assert (moved and moved[0].weather_change and moved[0].day != was.day) or was.session.id in {
        s.id for s in after.dropped
    }


def test_one_the_athlete_kept_leaves_the_water_too(tmp_path):
    settings = athlete()
    store, week, first = stored(tmp_path, settings)
    (was,) = wet(first)
    edits = store.edits(week.start)
    edits.keep_session(Keep.of(was))
    store.save_edits(week.start, edits)
    calm = plan(store, week, week.start)
    (still,) = wet(calm)
    assert (still.day, still.start) == (was.day, was.start)
    today, now = evening_before(week, was.day)
    storm_on(store, settings, week, was.day, now)
    forecast_replan.evening_replan(store, today, now)
    after = store.schedule(week.start)
    p = next(p for p in after.placements if p.session.id == was.session.id)
    assert not (p.in_open_water and p.day == was.day)
    assert p.weather_change and p.weather_reason.startswith("Thunderstorms")


def test_a_day_that_is_over_keeps_the_swim_that_was_there(tmp_path):
    settings = athlete()
    store, week, first = stored(tmp_path, settings)
    (was,) = wet(first)
    later = week.start + timedelta(days=min(6, was.day + 1))
    # Even with open water taken out of Settings since.
    store.save_settings(athlete(("", "")))
    again = solve_week(store, week, later)
    if later > week.start + timedelta(days=was.day):
        (p,) = wet(again)
        assert (p.day, p.start, p.indoor) == (was.day, was.start, False)


def test_a_draft_offers_the_water_and_the_pool():
    settings = athlete()
    week = main_weeks(settings)[1]
    schedule = plan_week(settings, week)
    (p,) = wet(schedule)
    windows = [settings.windows(d) for d in range(7)]
    things = movables(settings, schedule, WeekEdits(), None, 0, set())
    thing = next(t for t in things.values() if t.placement is p)

    def times(day: int, on: Settings) -> set[time]:
        found = targets(on, schedule, windows, thing, 0, on.changeover_minutes)
        return {c.start for t in found if t.day == day for c in t.times if c.ok}

    dry = settings.model_copy(update={"facilities": {**settings.facilities, Facility.POOL: FacilityHours()}})
    water = times(p.day, dry)
    assert p.start in water and times(p.day, settings) >= water


def test_other_weather_rows_keep_their_undo():
    ride = Placement(Session("bike-1", Sport.BIKE, "Endurance ride", 60), 1, "Morning", time(7), 60, True, False)
    ride = replace(ride, weather_change="Tuesday: Endurance ride moved indoors", weather_reason="Snow forecast 7:00")
    schedule = Schedule(date(2027, 7, 5), [ride], [], [], [], 0, True)
    week = week_for(athlete(), schedule.week_start)
    (row,) = adaptation.rows(week, schedule, WeekEdits(), conditions.reason_icon)
    assert row.undo == "weather-bike-1"


# Undo puts a swim back as it was, in the pool or in open water


def _in_the_pool_while_open(store: Store, settings: Settings, week) -> Placement:
    """The week stored as solved while a storm shut the water: its swim is in the pool, and the water is open again."""
    storms = {week.start + timedelta(days=d): STORM for d in range(7)}
    shut = open_water.shut_hours(settings, forecasts(settings, week.start, storms), week.start, week.start)
    schedule = plan_week(settings, week, water_shut=shut)
    store.save_schedule(schedule)
    return next(p for p in schedule.placements if p.session.name == "Endurance swim")


def _where(p: Placement) -> tuple:
    return p.day, p.window, p.start, p.indoor, p.session.name


def _swim(store: Store, week, sid: str) -> Placement:
    return next(p for p in store.schedule(week.start).placements if p.session.id == sid)


def _move_away(store: Store, week, sid: str) -> None:
    thing, found = drafts.target_list(store, week, week.start, f"s:{sid}")
    for t in found:
        at = next((c for c in t.times if c.ok), None) if t.ok and t.swap is None and t.day != thing.day else None
        if at is not None:
            drafts.move(store, week, week.start, f"s:{sid}", t.day, t.window.name, 0, start=at.start)
            drafts.apply(store, week, week.start)
            return
    pytest.fail("the swim has no other day")


@pytest.fixture(params=["pool", "open water"])
def swim_week(request, tmp_path):
    pool = FacilityHours.from_text("5:00–22:00", "5:00–22:00")
    settings = athlete()
    settings = settings.model_copy(update={"facilities": {**settings.facilities, Facility.POOL: pool}})
    store, week, first = stored(tmp_path, settings)
    if request.param == "pool":
        was = _in_the_pool_while_open(store, settings, week)
        # Only a real case when the water is open then: the swim could come back there.
        spans = open_water.open_spans(settings, week.start, {})
        start = was.start.hour * 60 + was.start.minute
        assert was.indoor and any(d == was.day and a <= start and start + was.minutes <= b for d, a, b in spans)
    else:
        (was,) = wet(first)
    return store, week, was


def test_undo_of_an_applied_draft_brings_back_the_same_kind_of_swim(swim_week):
    store, week, was = swim_week
    _move_away(store, week, was.session.id)
    assert _swim(store, week, was.session.id).day != was.day
    drafts.undo_apply(store, week, week.start, 0)
    assert _where(_swim(store, week, was.session.id)) == _where(was)


@pytest.mark.parametrize("kind", ["pool", "open water"])
def test_undo_puts_a_swim_whose_time_today_was_over_back_as_it_stood(tmp_path, kind):
    settings = athlete()
    pool = FacilityHours.from_text("5:00–22:00", "5:00–22:00")
    settings = settings.model_copy(update={"facilities": {**settings.facilities, Facility.POOL: pool}})
    store = Store(tmp_path / "db")
    store.save_settings(settings)
    for week in main_weeks(settings):  # until one whose swim has a later day to go to
        schedule = solve_week(store, week, week.start)
        was = _in_the_pool_while_open(store, settings, week) if kind == "pool" else wet(schedule)[0]
        sid, today = was.session.id, week.start + timedelta(days=was.day)
        now = datetime.combine(today, was.start, UTC) + timedelta(hours=2)
        found = drafts.target_list(store, week, today, f"s:{sid}", now=now)[1]
        ahead = [(t, c) for t in found for c in t.times if t.ok and t.swap is None and c.ok and t.day > was.day]
        if ahead:
            break
    else:
        pytest.fail("no swim has a later day to go to")
    target, at = ahead[0]
    drafts.move(store, week, today, f"s:{sid}", target.day, target.window.name, 0, now=now, start=at.start)
    drafts.apply(store, week, today, now)
    assert _swim(store, week, sid).day == target.day
    drafts.undo_apply(store, week, today, 0, now)
    assert _where(_swim(store, week, sid)) == _where(was)


def test_undo_of_reset_this_week_brings_back_the_same_kind_of_swim(swim_week):
    store, week, was = swim_week
    edits = store.edits(week.start)
    edits.as_planned = [was.session.id]  # something of the athlete's to clear
    store.save_edits(week.start, edits)
    reset_week(store, week, week.start)
    undo_choice(store, week, 0, week.start)
    assert _where(_swim(store, week, was.session.id)) == _where(was)


# An event in the athlete's calendar


def test_a_calendar_event_over_the_swim_moves_it_within_the_rules(tmp_path):
    settings = athlete()
    store, week, first = stored(tmp_path, settings)
    (was,) = wet(first)
    before = {p.session.id: _where(p) for p in first.placements}
    for steady in (True, False) * 5:
        again = solve_week(store, week, week.start, steady=steady)
        # Starts too: many weeks cost the same, and the one that stands wins (`solver._nothing_moves`).
        assert {p.session.id: _where(p) for p in again.placements} == before, "nothing changed: nothing moves"
        assert again.cost == first.cost
    edits = store.edits(week.start)
    end = (datetime.combine(week.start, was.start) + timedelta(minutes=was.minutes)).time()
    edits.blocked = [BlockedTime(weekday=was.day, start=was.start, end=end)]
    store.save_edits(week.start, edits)
    after = solve_week(store, week, week.start, steady=True)
    assert_hard_rules(settings, after)
    assert_open_water_rules(settings, week, after)
    assert _where(_swim(store, week, was.session.id))[:3] != _where(was)[:3]


# The workout


@pytest.mark.parametrize("minutes", [25, 30, 40, 45, 50, 60, 75, 90])
def test_the_workout_is_by_time_and_effort(minutes):
    settings = athlete()
    for variant in range(variant_count(OPEN_WATER_SWIM, Sport.SWIM)):
        w = workout(OPEN_WATER_SWIM, Sport.SWIM, Intensity.EASY, minutes, 110, variant)
        assert w.total_seconds == minutes * 60 and w.by_feel
        assert all(s.distance_m is None for s in w.steps)
        d = describe(w, Sport.SWIM, settings)
        words = " ".join([d.summary, *(f"{s.what} {s.target}" for s in d.steps)])
        assert "/100" not in words and "CSS" not in words and " m " not in words
        assert "RPE" in d.summary and "Never swim alone" in d.summary and d.basis == "By feel (RPE 1–10)"
        assert "temperature, currents or quality" in d.note


def test_it_is_not_sent_to_the_watch():
    s = Session("swim-1", Sport.SWIM, OPEN_WATER_SWIM, 45)
    assert watch_workouts(s, 45, athlete()) == []


# Planned against done


def swim(monday: date, day: int, type_key: str, minutes: int = 45, hr: int | None = None) -> Activity:
    start = datetime.combine(monday + timedelta(days=day), time(7), UTC)
    return Activity("test", f"swim-{day}", "swim", type_key, "Lake", start, minutes * 60, 1500.0, hr)


def test_a_synced_open_water_swim_is_the_planned_swim():
    settings = athlete()
    week = main_weeks(settings)[1]
    schedule = plan_week(settings, week)
    (p,) = wet(schedule)
    done = swim(week.start, p.day, "open_water_swimming", p.minutes)
    result = match_week(schedule, [done], UTC, week.start + timedelta(days=7), week.start).session(p)
    assert result.status is Status.DONE and result.activities == (done,)


def test_its_pace_is_not_judged_against_pool_targets():
    settings = athlete()
    monday = main_weeks(settings)[1].start
    session = Session("s", Sport.SWIM, "Threshold intervals (CSS)", 45, Intensity.HARD, key=True)
    p = Placement(session, 0, "Morning", time(7), 45, indoor=True, shortened=False)

    def result(type_key: str) -> Result:
        return Result(Status.DONE, 45, (swim(monday, 0, type_key),))

    laps = lambda a: []  # noqa: E731
    assert main_sets(settings, p, monday, result("lap_swimming"), laps)
    assert main_sets(settings, p, monday, result("open_water_swimming"), laps) == []


def test_its_load_comes_from_heart_rate_or_effort_not_pace():
    th = load.Thresholds(swim_css_s_per_100m=110, threshold_hr=170, resting_hr=50)
    monday = date(2027, 7, 5)
    assert load.activity_stress(swim(monday, 0, "lap_swimming"), th).method == "pace"
    assert load.activity_stress(swim(monday, 0, "open_water_swimming", hr=140), th).method == "heart rate"
    assert load.activity_stress(swim(monday, 0, "open_water_swimming"), th).method == "effort"


# The pages


@pytest.fixture
def client(tmp_path):
    c = TestClient(create_app(tmp_path / "db", today=lambda: date(2027, 7, 5)))
    sign_in(c)
    store = c.app.state.store
    store.save_settings(athlete(("", "")))
    return c, store


def test_settings_turn_it_on_in_the_athletes_units(client):
    c, store = client
    store.save_settings(
        store.settings().model_copy(
            update={"distance_unit": DistanceUnit.MILES, "temperature_unit": TemperatureUnit.FAHRENHEIT}
        )
    )
    page = c.get("/settings/facilities").text
    assert "Open water" in page and "never swim alone" in page
    form = dict(page_form(c, "/settings/facilities"))
    assert (form["ow_wind_kmh"], form["ow_feels_c"]) == ("16", "50")
    # Saved as it was: nothing changes, not even by rounding.
    c.post("/settings", data=form)
    assert store.settings().open_water == OpenWater() and not store.settings().has_open_water
    form |= {"fac_open_water_weekends": "8:00–12:00", "travel_open_water": "25", "ow_wind_kmh": "10", "ow_from": "5"}
    c.post("/settings", data=form)
    s = store.settings()
    assert s.has_open_water and s.travel_minutes[Facility.OPEN_WATER] == 25
    assert s.open_water.wind_kmh == pytest.approx(16.09, abs=0.01) and s.open_water.months == (5, 9)
    # Emptied again: off, and the limit back to its default.
    form |= {"fac_open_water_weekends": "", "ow_wind_kmh": ""}
    c.post("/settings", data=form)
    assert not store.settings().has_open_water and store.settings().open_water.wind_kmh == 25


def test_a_wrong_limit_is_said_at_its_field(client):
    c, store = client
    form = dict(page_form(c, "/settings/facilities")) | {"ow_wind_kmh": "900"}
    r = c.post("/settings", data=form)
    assert "Give a figure from 5 to 60 km/h." in r.text and 'name="ow_wind_kmh"' in r.text


def test_the_setup_leaves_it_alone(client):
    from tri_planner.core.routine import facilities_from_form

    settings = athlete()
    kept = facilities_from_form(settings, {"fac_switches": "1", "fac_pool_on": "on", "fac_pool_all": "6:00–9:00"})
    assert kept[Facility.OPEN_WATER] == settings.facilities[Facility.OPEN_WATER]


def test_the_session_page_and_card_say_what_to_know(client):
    c, store = client
    settings = athlete()
    store.save_settings(settings)
    week = week_for(settings, date(2027, 7, 5))
    schedule = solve_week(store, week, week.start)
    (p,) = wet(schedule)
    url = f"/session/{week.start}/{p.session.id}"
    page = c.get(url).text
    assert "Open-water swim" in page and "Open water" in page and "Never swim alone" in page
    assert "Garmin watch" not in page
    weather.refresh(store, lambda lat, lon: forecast_json(week.start), now=datetime.now(UTC))
    f = forecasts(settings, week.start, {week.start + timedelta(days=p.day): {"wind_speed_10m": 40.0}})
    shown = card(settings, week.start, p, Result(None), forecast=f, today=week.start)
    assert shown.place == "Open water" and shown.distance is None
    assert shown.forecast.warning.startswith("Strong wind forecast")
    assert replace(p.session, water=()) == p.session


def _card(c) -> str:
    page = c.get("/settings/facilities").text
    return page[page.index('id="open-water"') : page.index('id="saved-places"')]


def test_the_card_says_why_no_swim_goes_there(client):
    c, store = client
    # Build and Peak from late April to June 2028, before the default season's months are of any use.
    spring = {"race_date": date(2028, 6, 4), "plan_start": date(2027, 11, 1)}
    store.save_settings(athlete(**spring))
    weeks = main_weeks(store.settings())
    assert not any(w.start.month in (6, 7, 8, 9) for w in weeks)
    months = f"{weeks[0].start:%B} to {weeks[-1].start + timedelta(days=6):%B}"
    said = f"No swims go there: your Build and Peak weeks are in {months}, with no day in this season and these hours."
    assert said in _card(c)
    # With a season that reaches them, or without hours, there is nothing to say.
    store.save_settings(athlete(**spring, open_water=OpenWater(months=(4, 9))))
    assert "No swims go there" not in _card(c)
    store.save_settings(athlete(("", ""), **spring))
    assert "No swims go there" not in _card(c)


def test_the_card_says_when_the_race_has_no_swim(client):
    c, store = client
    store.save_settings(athlete())
    assert "No swims go there" not in _card(c)
    dry = {"swim": 0.0, "bike": 40.0, "run": 10.0}
    s = athlete(race_type="custom", custom_legs_km=dry)
    assert open_water.why_none(s, [], date(2027, 7, 5)) == "No swims go there: your race has no swim."


def test_the_card_says_when_build_and_peak_are_over():
    s = athlete()
    said = open_water.why_none(s, season(s), RACE - timedelta(days=3))
    assert said.startswith("No swims go there: only Build and Peak weeks have them")
