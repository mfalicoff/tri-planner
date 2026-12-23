"""The race's course and weather in the race estimate: flat is today's figures, hills and heat slow it, race-pace
efforts stay what they were, a GPX file gives the slopes (and a bad one a clear error), and race day's forecast."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import DistanceUnit, LegCourse, Location, RaceCourse, Settings, TemperatureUnit
from tri_planner.planning import course
from tri_planner.planning.plan import season
from tri_planner.planning.races import (
    FULL,
    HALF,
    estimate,
    flat_speed_mps,
    goal_check,
    goal_legs,
    leg_targets,
    race_pace_effort,
)
from tri_planner.planning.sessions import Sport
from tri_planner.replanning.service import next_season, weeks_to_replan
from tri_planner.sources import gpx, race_forecast
from tri_planner.sources.geocoding import GeocodingError, Place
from tri_planner.sources.gpx import GpxRejected, leg_from_gpx
from tri_planner.sources.weather import ForecastError
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app
from tri_planner.web.goal_view import race_estimate
from tri_planner.web.personal_data import reset

# The design's invented athlete.
ATHLETE = {"ftp_w": 245, "run_threshold_s_per_km": 285, "swim_css_s_per_100m": 112, "body_weight_kg": 74}
TODAY = date(2027, 1, 6)
GOAL = 5 * 3600 + 45 * 60
HILLY = RaceCourse(bike=LegCourse(climb_m=1000), run=LegCourse(climb_m=250))
HOT = RaceCourse(temperature_c=32, humidity_percent=60)


def athlete(c: RaceCourse | None = None, **update) -> Settings:
    return Settings(**ATHLETE, course=c, **update)


def legs(settings: Settings) -> dict:
    return {leg.leg.sport: leg for leg in estimate(HALF, settings).legs if leg.leg.sport}


# The model


@pytest.mark.parametrize("race", [HALF, FULL], ids=lambda r: r.key)
def test_a_flat_course_is_exactly_the_estimate_without_one(race):
    plain = estimate(race, athlete())
    for flat in (RaceCourse(), RaceCourse(bike=LegCourse(climb_m=0), run=LegCourse(climb_m=0))):
        assert estimate(race, athlete(flat)) == plain
        assert race_pace_effort(race, athlete(flat, goal_seconds=GOAL), [], TODAY) == race_pace_effort(
            race, athlete(goal_seconds=GOAL), [], TODAY
        )
    # The figures from before courses.
    assert [leg.seconds for leg in estimate(HALF, athlete()).legs] == [2300, 240, 9850, 180, 6680]
    assert course.bike_speed_mps(190, 84) == flat_speed_mps(190, 84)


def test_hills_slow_the_bike_and_the_run_at_the_same_power():
    flat, hilly = legs(athlete()), legs(athlete(HILLY))
    assert hilly[Sport.SWIM] == flat[Sport.SWIM]
    assert hilly[Sport.BIKE].watts == flat[Sport.BIKE].watts
    assert hilly[Sport.BIKE].seconds > flat[Sport.BIKE].seconds * 1.05
    assert hilly[Sport.RUN].seconds > flat[Sport.RUN].seconds
    # More climbing is always slower.
    times = [legs(athlete(RaceCourse(bike=LegCourse(climb_m=m))))[Sport.BIKE].seconds for m in range(0, 4001, 250)]
    assert times == sorted(times) and len(set(times)) == len(times)


def test_heat_takes_power_and_pace_and_cool_air_does_not():
    flat, hot = legs(athlete()), legs(athlete(HOT))
    assert hot[Sport.BIKE].watts < flat[Sport.BIKE].watts and hot[Sport.BIKE].seconds > flat[Sport.BIKE].seconds
    assert 1.05 < hot[Sport.RUN].seconds / flat[Sport.RUN].seconds < 1.10
    cool = legs(athlete(RaceCourse(temperature_c=12)))
    assert cool[Sport.RUN] == flat[Sport.RUN] and cool[Sport.BIKE].watts == flat[Sport.BIKE].watts


def test_wind_slows_a_course_ridden_both_ways():
    calm, windy = legs(athlete()), legs(athlete(RaceCourse(wind_kmh=25)))
    assert windy[Sport.BIKE].seconds > calm[Sport.BIKE].seconds and windy[Sport.RUN] == calm[Sport.RUN]


def test_wbgt_matches_the_published_approximation():
    # 30 °C at 50%: 0.567 × 30 + 0.393 × 21.2 hPa + 3.94.
    assert course.wbgt(30, 50) == pytest.approx(29.3, abs=0.1)


def test_downhill_gives_back_less_than_the_energy_saved():
    down = course.run_factor(((-0.08, 1.0),))
    assert down == pytest.approx(1 / course.DOWNHILL_GAIN)
    assert course.run_factor(((0.08, 0.5), (-0.08, 0.5))) > 1.1


# The goal


def test_race_pace_is_an_effort_the_athlete_can_hold_on_any_course():
    for c in (HILLY, HOT, RaceCourse(wind_kmh=30)):
        # Ahead of every leg's goal: race pace is the race's own effort, whatever the course does to the speed.
        easy = race_pace_effort(HALF, athlete(c, goal_seconds=8 * 3600), [], TODAY)
        assert easy.bike_ftp == pytest.approx(HALF.effort.bike_ftp, abs=0.003)
        assert easy.run_threshold == pytest.approx(HALF.effort.run_threshold, abs=0.003)
        # A goal far out of reach: never more than the thresholds the weeks left can reach.
        s = athlete(c, goal_seconds=4 * 3600)
        weeks = season(s)
        hard, reached = race_pace_effort(HALF, s, weeks, TODAY), goal_check(HALF, s, weeks, TODAY).reached
        assert hard.bike_ftp * 245 <= reached.ftp_w * HALF.effort.bike_ftp * 1.01


def test_a_hilly_bike_leg_gets_more_of_the_goal_time():
    flat = dict(goal_legs(HALF, athlete(goal_seconds=GOAL)))
    hilly = dict(goal_legs(HALF, athlete(RaceCourse(bike=LegCourse(climb_m=1500)), goal_seconds=GOAL)))
    assert hilly[HALF.legs[2]] > flat[HALF.legs[2]] and hilly[HALF.legs[4]] < flat[HALF.legs[4]]
    assert sum(hilly.values()) == GOAL


def test_session_targets_are_the_flat_pace_of_the_effort():
    s = athlete(HILLY, goal_seconds=8 * 3600)
    check = goal_check(HALF, s, [], TODAY)
    targets = {t.leg.sport: t for t in leg_targets(HALF, s, check)}
    assert targets[Sport.BIKE].speed_kmh == pytest.approx(legs(athlete())[Sport.BIKE].speed_kmh, rel=0.005)
    assert targets[Sport.RUN].run_pace_s_per_km == pytest.approx(285 / 0.9, rel=0.005)


# What the Season page says


def test_without_a_course_the_page_says_what_it_said():
    shown = race_estimate(athlete(), HALF, season(Settings()), TODAY)
    assert shown["includes"] == "" and "77% of FTP on a flat course" in shown["assumes"]
    # A place alone changes nothing.
    place = RaceCourse(place=Location(name="Testville", latitude=10, longitude=20))
    assert race_estimate(athlete(place), HALF, season(Settings()), TODAY) == shown


def test_the_page_lists_what_is_included_and_left_out():
    c = RaceCourse(bike=LegCourse(climb_m=800), temperature_c=26, humidity_percent=60)
    shown = race_estimate(athlete(c), HALF, season(Settings()), TODAY)
    assert shown["includes"] == "800 m of climbing on the bike; 26 °C and 60% humidity (typical for the day)"
    assert "the run's hills" in shown["leaves_out"] and "wind" in shown["leaves_out"]
    assert "the bike's hills" not in shown["leaves_out"] and "heat" not in shown["leaves_out"]
    assert "min slower than on a flat" in shown["course_cost"] and "flat" not in shown["assumes"]
    units = {"distance_unit": DistanceUnit.MILES, "temperature_unit": TemperatureUnit.FAHRENHEIT}
    shown = race_estimate(athlete(c, **units), HALF, season(Settings()), TODAY)
    assert "2625 ft of climbing" in shown["includes"] and "79 °F" in shown["includes"]


# GPX files


def gpx_file(
    points, tag="trkpt", head='<?xml version="1.0"?>', ns=' xmlns="http://www.topografix.com/GPX/1/1"'
) -> bytes:
    inner = "".join(
        f'<{tag} lat="{lat:.7f}" lon="{lon:.7f}">' + ("" if ele is None else f"<ele>{ele:.2f}</ele>") + f"</{tag}>"
        for lat, lon, ele in points
    )
    body = f"<trk><trkseg>{inner}</trkseg></trk>" if tag == "trkpt" else f"<rte>{inner}</rte>"
    return f"{head}<gpx{ns}>{body}</gpx>".encode()


def hill(km: float, climb: float, step_m: float = 50):
    """Up for the first half and down for the second, on a synthetic line along the equator."""
    n = round(km * 1000 / step_m)
    degree = math.radians(1) * gpx.EARTH_M
    return [(0.0, 5 + i * step_m / degree, 100 + climb * (1 - abs(2 * i / n - 1))) for i in range(n + 1)]


def test_a_gpx_file_gives_the_slopes_and_not_the_route():
    leg = leg_from_gpx(gpx_file(hill(45, 900)), 90, "bike")
    assert leg.file_km == pytest.approx(45, rel=0.001)
    # One lap of 45 km counts twice for 90 km.
    assert course.climb_m(leg, 90) == pytest.approx(1800, rel=0.02)
    assert sum(share for _, share in leg.slopes) == pytest.approx(1, abs=1e-4)
    assert set(leg.model_dump()) == {"climb_m", "slopes", "file_km"}
    # The same slopes as typed climbing at that grade give nearly the same time.
    typed = legs(athlete(RaceCourse(bike=LegCourse(climb_m=1800))))[Sport.BIKE].seconds
    assert legs(athlete(RaceCourse(bike=leg)))[Sport.BIKE].seconds == pytest.approx(typed, rel=0.01)


def test_a_flat_gpx_file_is_the_flat_estimate():
    leg = leg_from_gpx(gpx_file(hill(21.1, 0)), 21.1, "run")
    assert legs(athlete(RaceCourse(run=leg)))[Sport.RUN] == legs(athlete())[Sport.RUN]


def test_gpx_reads_routes_segments_and_points_without_elevation():
    assert leg_from_gpx(gpx_file(hill(10, 100), tag="rtept"), 21.1, "run").file_km == pytest.approx(10, rel=0.01)
    assert leg_from_gpx(gpx_file(hill(10, 100), ns=""), 21.1, "run").slopes
    points = [(lat, lon, None if i % 3 == 0 else ele) for i, (lat, lon, ele) in enumerate(hill(10, 100))]
    assert course.climb_m(leg_from_gpx(gpx_file(points), 10, "run"), 10) == pytest.approx(100, rel=0.05)


BOMB = '<?xml version="1.0"?><!DOCTYPE gpx [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
EXTERNAL = '<?xml version="1.0"?><!DOCTYPE gpx [<!ENTITY x SYSTEM "file:///etc/hostname">]>'


@pytest.mark.parametrize(
    ("data", "says"),
    [
        (b"", "isn't a GPX file"),
        (b"not xml at all", "isn't a GPX file"),
        (b"\x00\xff\xfe\x01", "isn't a GPX file"),
        (b'<?xml version="1.0" encoding="no-such"?><gpx/>', "isn't a GPX file"),
        (b"<kml><Placemark/></kml>", "isn't a GPX file"),
        (gpx_file(hill(10, 100))[:-40], "isn't a GPX file"),
        (b'<gpx><trk><trkseg><trkpt lat="x" lon="1"/></trkseg></trk></gpx>', "isn't a GPX file"),
        (b'<gpx><trk><trkseg><trkpt lat="1"/></trkseg></trk></gpx>', "isn't a GPX file"),
        (b'<gpx><trk><trkseg><trkpt lat="nan" lon="1"/></trkseg></trk></gpx>', "isn't a GPX file"),
        (b'<gpx><trk><trkseg><trkpt lat="1" lon="1"><ele>inf</ele></trkpt></trkseg></trk></gpx>', "isn't a GPX file"),
        (b"<gpx/>", "no track or route"),
        (gpx_file([(a, b, None) for a, b, _ in hill(10, 0)]), "no elevation"),
        (gpx_file(hill(0.2, 5)), "too short"),
        (gpx_file(hill(113, 500)), "much longer than the bike leg"),
        (gpx_file(hill(10, 100), head=BOMB), "document type"),
        (gpx_file(hill(10, 100), head=EXTERNAL), "document type"),
    ],
)
def test_a_bad_gpx_file_says_what_is_wrong(data, says):
    with pytest.raises(GpxRejected, match=says):
        leg_from_gpx(data, 90, "bike")


def test_a_gpx_file_has_a_size_limit(monkeypatch):
    monkeypatch.setattr(gpx, "MAX_BYTES", 1000)
    with pytest.raises(GpxRejected, match="too large"):
        leg_from_gpx(gpx_file(hill(10, 100)), 90, "bike")


# Settings


def locate(name: str) -> Place:
    if name == "Nowhere":
        raise GeocodingError("No place found with that name. Try adding the region or country.")
    return Place(10.0, 20.0, "UTC")


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db", today=lambda: TODAY, geocode=locate)
    with TestClient(app) as c:
        sign_in(c)
        c.app.state.store.save_settings(athlete())
        yield c


def save(client, files=None, **fields):
    s = client.app.state.store.settings()
    form = {"page": "race", "section": "race", "course_shown": "1", "race_type": s.race_type} | fields
    # As the page posts it: multipart, with the file fields empty when no file was chosen.
    sent = {f"course_{x}_gpx": ("", b"") for x in ("bike", "run")} | (files or {})
    return client.post("/settings", data=form, files=sent, follow_redirects=False)


def test_settings_save_the_course_and_empty_it(client):
    store = client.app.state.store
    fields = dict(
        course_bike_climb="800",
        course_place="Testville",
        course_temperature="26",
        course_humidity="60",
        course_wind="15",
    )
    r = save(client, **fields)
    # The course moves no session by itself.
    assert r.status_code == 303 and "replanned=0" in r.headers["location"]
    c = store.settings().course
    assert (c.bike.climb_m, c.run, c.temperature_c, c.humidity_percent, c.wind_kmh) == (800, None, 26, 60, 15)
    assert c.place == Location(name="Testville", latitude=10, longitude=20)
    page = client.get("/settings/race").text
    assert 'name="course_bike_climb" inputmode="numeric" value="800"' in page and 'value="Testville"' in page
    assert "800 m of climbing on the bike" in client.get("/season").text
    assert save(client).status_code == 303 and store.settings().course is None


def test_a_page_without_the_course_keeps_it(client):
    store = client.app.state.store
    store.save_settings(athlete(HILLY))
    client.post("/settings", data={"page": "race", "section": "race", "race_name": "Other"})
    assert store.settings().course == HILLY and store.settings().race_name == "Other"


def test_imperial_figures_do_not_drift(client):
    store = client.app.state.store
    units = {"distance_unit": DistanceUnit.MILES, "temperature_unit": TemperatureUnit.FAHRENHEIT}
    was = RaceCourse(bike=LegCourse(climb_m=777), temperature_c=26.3, wind_kmh=14.2)
    store.save_settings(athlete(was, **units))
    save(client, course_bike_climb="2549", course_temperature="79", course_wind="9")
    assert store.settings().course == was
    save(client, course_bike_climb="1000", course_temperature="80", course_wind="9")
    c = store.settings().course
    assert c.bike.climb_m == pytest.approx(304.8) and c.temperature_c == pytest.approx(26.67, abs=0.01)


def test_a_gpx_upload_is_kept_until_another_figure_is_typed(client):
    store = client.app.state.store
    upload = {"course_bike_gpx": ("lap.gpx", gpx_file(hill(45, 400)))}
    assert save(client, files=upload, course_bike_climb="50").status_code == 303
    leg = store.settings().course.bike
    assert leg.slopes and leg.file_km == pytest.approx(45, rel=0.001)
    assert "From your GPX file (45 km)" in client.get("/settings/race").text
    shown = f"{course.climb_m(leg, 90):.0f}"
    save(client, course_bike_climb=shown)
    assert store.settings().course.bike == leg
    save(client, course_bike_climb="600")
    assert store.settings().course.bike == LegCourse(climb_m=600)


@pytest.mark.parametrize(
    ("fields", "files", "says"),
    [
        ({}, {"course_bike_gpx": ("x.gpx", b"nope")}, "This isn&#x27;t a GPX file the app can read"),
        ({"course_bike_climb": "lots"}, {}, "lots is not a number"),
        ({"course_bike_climb": "-5"}, {}, "Give a figure from 0 to 10000 m"),
        ({"course_temperature": "nan"}, {}, "Give a figure from -20 to 50 °C"),
        ({"course_humidity": "140"}, {}, "Give a figure from 0 to 100 %"),
        ({"course_place": "Nowhere"}, {}, "No place found"),
    ],
)
def test_a_rejected_course_says_why_beside_its_field(client, fields, files, says):
    r = save(client, files=files, race_name="Typed name", **fields)
    assert r.status_code == 400 and says in r.text and 'id="form-error"' in r.text
    assert 'value="Typed name"' in r.text and client.app.state.store.settings().course is None


def test_a_huge_upload_is_refused_before_it_is_read(client):
    r = client.post("/settings", content=b"x", headers={"content-length": str(10**9)})
    assert r.status_code == 413 and "too large" in r.text


def test_the_course_moves_no_session_and_ends_with_its_race(tmp_path):
    store = Store(tmp_path / "t.db")
    old = athlete()
    assert weeks_to_replan(store, old, athlete(HILLY), TODAY) == []
    over = athlete(HILLY)
    after = over.model_copy(update={"race_date": over.race_date + timedelta(days=200)})
    new, finished = next_season(store, over, after, over.race_date + timedelta(days=3))
    assert finished.course == HILLY and new.course is None


# Race day's forecast

PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)
RACE = Settings().race_date


def answer(temperature=28.0, humidity=50, wind=20.0) -> dict:
    # Cool before the start: only the race's hours count.
    hours = [0.0] * race_forecast.START_HOUR
    rest = 24 - len(hours)
    columns = {"temperature_2m": temperature, "relative_humidity_2m": humidity, "wind_speed_10m": wind}
    return {"hourly": {name: hours + [value] * rest for name, value in columns.items()}}


def test_the_forecast_replaces_typical_weather_close_to_the_race(tmp_path):
    store = Store(tmp_path / "t.db")
    s = athlete(RaceCourse(bike=LegCourse(climb_m=500), place=PLACE, temperature_c=18), goal_seconds=GOAL)
    store.save_settings(s)
    asked = []

    def fetch(latitude, longitude, day):
        asked.append((latitude, longitude, day))
        return answer()

    now = datetime(2027, 6, 15, 6, tzinfo=UTC)
    assert race_forecast.refresh(store, fetch, RACE - timedelta(days=8), now) is None and not asked
    race_forecast.refresh(store, fetch, RACE - timedelta(days=5), now)
    assert asked == [(10.0, 20.0, RACE)]
    found = race_forecast.current(store, s, RACE - timedelta(days=5), now)
    assert (found.temperature_c, found.humidity_percent, found.wind_kmh, found.hours) == (28, 50, 20, "7:00–13:00")

    weeks = season(s)
    typical, forecast = (race_estimate(s, HALF, weeks, RACE - timedelta(days=5), f) for f in (None, found))
    assert "race day's forecast for 7:00–13:00" in forecast["includes"] and "28 °C" in forecast["includes"]
    assert "500 m of climbing" in forecast["includes"] and forecast["total"] > typical["total"]
    # What race-pace sessions aim for follows the settings, as the sessions do.
    assert forecast["targets"] == typical["targets"]

    # Not for another place or day, an old one, or after the race.
    moved = s.model_copy(
        update={"course": s.course.model_copy(update={"place": PLACE.model_copy(update={"latitude": 1})})}
    )
    assert race_forecast.current(store, moved, RACE - timedelta(days=5), now) is None
    assert race_forecast.current(store, s, RACE - timedelta(days=4), now + timedelta(hours=25)) is None
    assert race_forecast.current(store, s, RACE + timedelta(days=1), now) is None


def test_the_course_and_race_forecast_are_exported_and_reset(client):
    store = client.app.state.store
    store.save_settings(athlete(RaceCourse(bike=LegCourse(climb_m=512), place=PLACE)))
    race_forecast.refresh(store, lambda *_: answer(), RACE - timedelta(days=1))
    export = client.get("/settings/data/export").json()["tables"]
    assert export["settings"][0]["json"]["course"]["bike"]["climb_m"] == 512
    assert race_forecast.STATE_KEY in [row["name"] for row in export["state"]]
    reset(store)
    assert store.settings().course is None and store.state(race_forecast.STATE_KEY) is None


def test_the_forecast_job_fetches_race_day_and_survives_a_bad_answer(tmp_path):
    asked = []

    def fetch(latitude, longitude, day):
        asked.append(day)
        return {"hourly": {}} if len(asked) > 1 else answer()

    app = create_app(tmp_path / "t.db", today=lambda: RACE - timedelta(days=2), race_forecast_fetch=fetch)
    with TestClient(app):
        store, runner = app.state.store, app.state.jobs
        job = next(j for j in runner.jobs.values() if j.name == "forecast")
        job.run()
        assert asked == []  # no place for the race, nothing asked
        store.save_settings(athlete(RaceCourse(place=PLACE)))
        job.run()
        kept = store.state(race_forecast.STATE_KEY)
        assert json.loads(kept)["temperature_c"] == 28
        with pytest.raises(ForecastError):
            job.run()
        assert store.state(race_forecast.STATE_KEY) == kept
