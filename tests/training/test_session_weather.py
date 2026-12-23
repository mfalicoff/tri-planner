"""The weather each outdoor activity was done in (`session_weather`): kept after a sync or a forecast, none indoors, on
a trip or without a forecast, and the session page's Weather row. Synthetic data only; every test has its own clock."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from forecasts import RAIN, forecast_json
from signin import sign_in
from test_garmin import FakeGarmin, box, store_with_key
from test_garmin import activity as garmin_row

from tri_planner.core.settings import DistanceUnit, Location, Settings, TemperatureUnit
from tri_planner.planning import conditions
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import week_for
from tri_planner.planning.planner import Away
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import Leg, Placement, Schedule
from tri_planner.replanning import after_sync
from tri_planner.replanning.service import week_schedule
from tri_planner.sources import weather
from tri_planner.storage.store import Store
from tri_planner.training import session_weather
from tri_planner.training.session_weather import felt_hot, hours_of, keep
from tri_planner.web import personal_data
from tri_planner.web.app import create_app

MONDAY = date(2027, 5, 10)
TUESDAY = MONDAY + timedelta(days=1)
HOT = {"temperature_2m": 33.0, "apparent_temperature": 36.0}
HOME = Location(name="Synthville", latitude=10.0, longitude=20.0)
ELSEWHERE = Location(name="Otherville", latitude=30.0, longitude=40.0)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=UTC)


def settings(**kw) -> Settings:
    return Settings(timezone="UTC", location=HOME, **kw)


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(settings())
    return store


def done(sport: str = "run", type_key: str = "running", start: datetime | None = None, minutes: int = 60, **kw):
    kw = {"utc_offset_min": 0, "source_id": "1", **kw}
    sid = kw.pop("source_id")
    return Activity("test", sid, sport, type_key, None, start or at(TUESDAY, 7, 30), minutes * 60, **kw)


def fetch(store: Store, now: datetime, bad: dict | None = None, start: date | None = None) -> None:
    weather.refresh(store, lambda lat, lon: forecast_json(start or now.date(), bad=bad), now)


def kept(store: Store, activity: Activity) -> list[conditions.Hour]:
    return hours_of(store, activity)


def after(store: Store, activity: Activity, now: datetime | None = None) -> list[conditions.Hour]:
    store.save_activity(activity)
    keep(store, now or at(TUESDAY, 12))
    return kept(store, activity)


# Outdoors


def test_an_outdoor_activity_keeps_the_hours_it_was_done_in(store):
    fetch(store, at(TUESDAY, 6), {(TUESDAY, 8): {**HOT, **RAIN, "wind_speed_10m": 21.0}, (TUESDAY, 9): HOT})
    hours = after(store, done())  # 7:30 to 8:30, not planned
    assert [h.at for h in hours] == [at(TUESDAY, 7), at(TUESDAY, 8)]
    assert (hours[0].temperature, hours[0].apparent, hours[0].wind, hours[0].precipitation) == (12, 11, 10, 0)
    assert (hours[1].temperature, hours[1].apparent, hours[1].wind, hours[1].precipitation) == (33, 36, 21, 2)


def test_an_hour_that_ends_as_it_starts_isnt_its_weather(store):
    fetch(store, at(TUESDAY, 6))
    assert [h.at for h in after(store, done(start=at(TUESDAY, 8)))] == [at(TUESDAY, 8)]


def test_it_stays_after_the_forecast_is_replaced(store):
    fetch(store, at(TUESDAY, 6), {TUESDAY: HOT})
    run = done()
    before = after(store, run)
    fetch(store, at(TUESDAY, 9))
    keep(store, at(TUESDAY, 12))
    fetch(store, at(TUESDAY + timedelta(days=20), 9))
    keep(store, at(TUESDAY + timedelta(days=20), 12))
    assert kept(store, run) == before and before[0].temperature == 33


def test_an_evening_run_synced_after_the_forecast_moved_on_still_gets_its_weather(store):
    wednesday = TUESDAY + timedelta(days=1)
    fetch(store, at(TUESDAY, 18), {TUESDAY: HOT})
    fetch(store, at(wednesday, 9))  # starts at Wednesday 0:00
    assert weather.saved_forecast(store).hours[0].at == at(wednesday, 0)
    hours = after(store, done(start=at(TUESDAY, 20)), at(wednesday, 10))
    assert [h.temperature for h in hours] == [33]


def test_a_new_forecast_fills_in_an_activity_synced_before_it(tmp_path):
    clock = at(TUESDAY, 12)
    app = create_app(
        tmp_path / "t.db",
        today=lambda: clock.date(),
        now=lambda: clock,
        forecast_fetch=lambda lat, lon: forecast_json(TUESDAY),
        run_jobs=False,
    )
    store = app.state.store
    store.save_settings(settings())
    run = done()
    assert after(store, run) == []
    with sign_in(TestClient(app)) as c:
        assert c.post(f"/api/jobs/{weather.FORECAST_JOB}/run").json()["result"] == "ok"
    assert len(kept(store, run)) == 2


def test_a_sync_keeps_it(tmp_path):
    store = store_with_key(tmp_path)
    store.save_settings(settings())
    fetch(store, at(TUESDAY, 6))
    fake = FakeGarmin([garmin_row(1, "running", TUESDAY), garmin_row(2, "treadmill_running", MONDAY)])
    after_sync.garmin_job(store, box, lambda key: fake, lambda: TUESDAY, lambda: at(TUESDAY, 20)).run()
    assert len(store.activities()) == 2
    weather_of = {a.source_id: bool(kept(store, a)) for a in store.activities()}
    assert weather_of == {"1": True, "2": False}


# Indoors


@pytest.mark.parametrize(
    ("sport", "type_key", "outdoors"),
    [
        ("run", "running", True),
        ("run", "trail_running", True),
        ("run", "treadmill_running", False),
        ("run", "indoor_running", False),
        ("bike", "cycling", True),
        ("bike", "road_biking", True),
        ("bike", "indoor_cycling", False),
        ("bike", "virtual_ride", False),
        ("swim", "open_water_swimming", True),
        ("swim", "lap_swimming", False),
        ("swim", "swimming", False),
        ("strength", "strength_training", False),
        ("other", "hockey", False),
    ],
)
def test_the_type_says_where_it_was_done(store, sport, type_key, outdoors):
    fetch(store, at(TUESDAY, 6))
    assert bool(after(store, done(sport, type_key))) is outdoors


def plan(store: Store, sport: Sport, **kw) -> None:
    session = Session("s", sport, "Session", 60, Intensity.EASY)
    p = Placement(session, 1, "Morning", time(7, 30), 60, indoor=True, shortened=False, **kw)
    store.save_schedule(Schedule(MONDAY, [p], [], [], [], 0, True))


def test_a_plain_run_done_for_an_indoor_session_was_indoors(store):
    fetch(store, at(TUESDAY, 6))
    plan(store, Sport.RUN)
    assert after(store, done()) == []
    # A type that says outdoors wins over the plan.
    assert after(store, done(type_key="trail_running")) != []


def test_a_commute_leg_is_outdoors_when_the_rest_is_indoors(store):
    fetch(store, at(TUESDAY, 6))
    plan(store, Sport.RUN, legs=(Leg("to_work", time(17), 30),))
    assert after(store, done()) == []
    assert after(store, done(start=at(TUESDAY, 17, 5), minutes=30, source_id="2"), at(TUESDAY, 18)) != []


def test_an_indoor_bricks_run_outdoors_keeps_its_weather_and_the_ride_none(store):
    fetch(store, at(TUESDAY, 6))
    plan(store, Sport.BRICK, run_outdoors=True)
    ride = done("bike", "cycling", minutes=40)
    run = done("run", "running", at(TUESDAY, 8, 12), 18, source_id="2")
    store.save_activity(ride)
    store.save_activity(run)
    keep(store, at(TUESDAY, 12))
    assert kept(store, ride) == [] and len(kept(store, run)) == 1


def test_a_second_recording_of_a_virtual_ride_was_indoors_too(store):
    fetch(store, at(TUESDAY, 6))
    store.save_activity(done("bike", "virtual_ride", source_id="2"))
    assert after(store, done("bike", "cycling")) == []


def test_a_type_corrected_to_indoors_forgets_the_weather(store):
    fetch(store, at(TUESDAY, 6))
    run = done()
    assert after(store, run)
    assert after(store, replace(run, type_key="treadmill_running")) == []


# Elsewhere


def test_a_day_away_from_home_keeps_none(store):
    fetch(store, at(TUESDAY, 6))
    edits = store.edits(MONDAY)
    edits.away = [Away(days=[1, 2])]  # the same clock as home
    store.save_edits(MONDAY, edits)
    assert after(store, done()) == []
    assert after(store, done(start=at(MONDAY, 23, 30), source_id="2")) == []  # into the trip's first day


def test_another_clock_than_homes_keeps_none(store):
    fetch(store, at(TUESDAY, 6))
    assert after(store, done(utc_offset_min=-300)) == []


def test_another_place_in_settings_never_gets_the_old_ones_weather_nor_gives_its_own_to_earlier_hours(store):
    fetch(store, at(TUESDAY, 6))
    store.save_settings(settings().model_copy(update={"location": ELSEWHERE}))
    run = done()
    assert after(store, run) == []
    fetch(store, at(TUESDAY, 12), {TUESDAY: HOT})
    fetch(store, at(TUESDAY, 15), {TUESDAY: HOT})  # its forecast starts at 0:00 again
    assert after(store, run, at(TUESDAY, 16)) == []
    later = done(start=at(TUESDAY, 13), source_id="2")
    assert [h.temperature for h in after(store, later, at(TUESDAY, 16))] == [33]


# No forecast


def test_no_forecast_keeps_none(store):
    assert after(store, done()) == []


def test_hours_the_forecast_lacks_or_is_too_old_for_keep_none(store):
    fetch(store, at(TUESDAY, 6))
    assert after(store, done(start=at(MONDAY, 23, 30))) == []  # half of it before the first forecast
    thursday = TUESDAY + timedelta(days=2)
    assert after(store, done(start=at(thursday, 7), source_id="2"), at(thursday, 12)) == []  # two days ahead then


def test_recent_hours_are_kept_a_week(store):
    for day in range(12):
        fetch(store, at(TUESDAY + timedelta(days=day), 6))
    hours = weather.recent(store).hours
    last = at(TUESDAY + timedelta(days=11), 6)
    assert hours[0].at == last - timedelta(days=7) and hours[-1].at == last + timedelta(hours=23)


# What reads it


def test_felt_hot_follows_the_heat_limit_in_settings(store):
    fetch(store, at(TUESDAY, 6), {(TUESDAY, 8): HOT})
    hours = after(store, done())
    assert felt_hot(settings(), hours) and not felt_hot(settings(), hours[:1]) and not felt_hot(settings(), [])
    higher = settings()
    higher.weather.heat_feels_c = 37
    assert not felt_hot(higher, hours)


def test_the_weather_goes_with_the_activity_and_with_the_synced_data(store):
    fetch(store, at(TUESDAY, 6))
    run, ride = done(), done("bike", "cycling", at(TUESDAY, 10), source_id="2")
    assert after(store, run) and after(store, ride)
    with store.db:
        store.db.execute("delete from activities where source_id = '1'")
    assert kept(store, run) == [] and kept(store, ride)
    personal_data.delete_synced(store)
    assert kept(store, ride) == []


def test_the_export_has_the_weather_without_the_place(store):
    fetch(store, at(TUESDAY, 6))
    after(store, done())
    chunks = "".join(personal_data.export_chunks(store.db.connection, at(TUESDAY, 12)))
    rows = json.loads(chunks)["tables"]["activity_weather"]
    assert [(r["source"], r["source_id"], len(r["json"])) for r in rows] == [("test", "1", 2)]
    assert rows[0]["json"][0] == {
        "at": "2027-05-11T07:00:00+00:00",
        "temperature_c": 12.0,
        "feels_like_c": 11.0,
        "rain_mm": 0.0,
        "snow_cm": 0.0,
        "wind_kmh": 10.0,
        "code": 1,
    }


def row(store: Store, s: Settings, *activities: Activity) -> list:
    rows = session_weather.compare_rows(store, s, activities)
    return [tuple(cell.replace(session_weather.NBSP, " ") for cell in r) for r in rows]


def test_the_row_in_the_athletes_units(store):
    fetch(store, at(TUESDAY, 6), {(TUESDAY, 8): {**RAIN, "temperature_2m": 9.0, "apparent_temperature": 5.0}})
    run = done()
    after(store, run)
    assert row(store, settings(), run) == [("Weather", "", "9 °C, feels 5 · wind 10 km/h · rain 2 mm", "")]
    miles = settings(distance_unit=DistanceUnit.MILES, temperature_unit=TemperatureUnit.FAHRENHEIT)
    assert row(store, miles, run) == [("Weather", "", "48 °F, feels 41 · wind 6 mph · rain 2 mm", "")]
    assert row(store, settings(), done(source_id="none")) == []


@pytest.mark.parametrize("bad", [None, {TUESDAY: HOT}])
def test_the_session_page_shows_it_next_to_the_result(tmp_path, bad):
    noon = at(TUESDAY, 23)
    app = create_app(tmp_path / "p.db", today=lambda: TUESDAY, now=lambda: noon, run_jobs=False)
    store = app.state.store
    store.save_settings(settings())
    week = week_for(store.settings(), MONDAY)
    schedule = week_schedule(store, week, MONDAY)
    # Tuesday's first run or ride, outdoors at 7:30, whatever the solver picked.
    p = next(p for p in schedule.placements if p.session.sport in (Sport.RUN, Sport.BIKE))
    p = replace(p, day=1, start=time(7, 30), indoor=False, legs=())
    store.save_schedule(replace(schedule, placements=[p]))
    fetch(store, at(TUESDAY, 6), bad)
    sport = p.session.sport.value
    activity = done(sport, "running" if sport == "run" else "cycling")
    page = f"/session/{MONDAY.isoformat()}/{p.session.id}"
    with sign_in(TestClient(app)) as c:
        store.save_activity(activity)
        assert "Planned and done" in (html := c.get(page).text) and "<td>Weather</td>" not in html
        keep(store, noon)
        html = c.get(page).text.replace(session_weather.NBSP, " ")
    if bad:
        assert '<td class="num under">Hot: 33 °C, feels 36 · wind 10 km/h</td>' in html
    else:
        assert '<td class="num">12 °C, feels 11 · wind 10 km/h</td>' in html
