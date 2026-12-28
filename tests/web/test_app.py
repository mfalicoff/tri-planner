import html
import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import DistanceUnit, Settings, TemperatureUnit
from tri_planner.planning.races import SplitGroup, race_type
from tri_planner.sources.geocoding import GeocodingError, Place
from tri_planner.web.app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6))
    with TestClient(app) as c:
        yield sign_in(c)


def test_home_opens_today_and_week_the_current_week(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/today"
    r = client.get("/week", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/week/2027-01-04"
    r = client.get("/week/2027-01-04")
    assert r.status_code == 200 and "Week 5 · Base" in r.text


def test_pages_load(client):
    for path in ("/today", "/season", "/settings", "/week/2026-12-07", "/week/2027-06-14"):
        assert client.get(path).status_code == 200, path


def test_a_week_outside_the_plan_goes_to_the_nearest_week(client):
    # An old link, or a season that changed: the Week page, not an error page.
    r = client.get("/week/2030-01-07", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/week"
    r = client.post("/week/2030-01-07/blocked/add", data={"weekday": "1", "start": "17:00", "end": "19:00"})
    assert r.status_code == 200 and r.url.path.startswith("/week/")


def test_adding_removing_and_restoring_other_activities(client):
    r = client.get("/week/2027-01-11")
    assert "Other activities this week" in r.text and "Tue 17:00 · 75 min · moderate" in r.text
    assert "Go back to your usual week" not in r.text
    data = {"activity": "hockey-game", "weekday": "5", "start": "17:00", "minutes": "60"}
    r = client.post("/week/2027-01-11/activities/add", data=data)
    assert r.status_code == 200 and "Sat 17:00 · 60 min · hard · added this week" in r.text
    assert "Go back to your usual week" in r.text
    # Occurrences are listed by day: Tuesday's practice is first.
    r = client.post("/week/2027-01-11/activities/0/remove")
    assert "Tue 17:00 · removed this week" in r.text and "Restore" in r.text
    schedule = client.app.state.store.schedule(date(2027, 1, 11))
    assert not [f for f in schedule.fixed if f.day == 1]
    r = client.post(
        "/week/2027-01-11/activities/restore", data={"activity": "hockey-practice", "weekday": "1", "start": "17:00"}
    )
    assert "removed this week" not in r.text
    fixed = client.app.state.store.schedule(date(2027, 1, 11)).fixed
    assert next(f for f in fixed if f.day == 1).label == "Hockey practice"
    r = client.post("/week/2027-01-11/activities/reset")
    assert "added this week" not in r.text and "Go back to your usual week" not in r.text


def test_an_unknown_activity_is_refused(client):
    r = client.post("/week/2027-01-11/activities/add", data={"activity": "nope", "weekday": "5", "start": "17:00"})
    assert r.status_code == 400


def test_blocking_time(client):
    r = client.post("/week/2027-01-11/blocked/add", data={"weekday": "6", "start": "7:00", "end": "9:30"})
    assert r.status_code == 200 and "Sun 7:00–9:30 · blocked time" in r.text
    assert 'Busy<br><span class="num">7:00–9:30</span>' in r.text
    store = client.app.state.store
    schedule = store.schedule(date(2027, 1, 11))
    blocked = next(f for f in schedule.fixed if f.day == 6)
    assert blocked.label == "Blocked" and blocked.minutes == 150
    assert all(p.start >= time(9, 40) for p in schedule.placements if p.day == 6)


def _settings_form(client) -> dict:
    s = client.app.state.store.settings()
    form = {
        "race_name": "Test 70.3",
        "race_date": "2027-06-20",
        "plan_start": "2026-12-07",
        "min_hours": "11",
        "max_hours": "14",
        "max_sessions_per_day": "3",
        "strength_sessions": "3",
        "strength_split": "upper_lower",
        "outdoor_from": "5",
        "outdoor_to": "10",
    }
    form["weaker_shown"] = "1"
    form["weaker"] = s.weaker_sports or ["none"]
    for group, values in race_type(s).sport_split(s).items():
        for sport, v in zip(("swim", "bike", "run"), values, strict=True):
            form[f"split_{group.value}_{sport}"] = str(v)
    form["rt"] = "1"
    form["rt_mode"] = s.routine.mode.value
    for key, windows in (("wd", s.routine.weekdays), ("we", s.routine.weekends)):
        for i, w in enumerate(windows):
            form.update(
                {f"rt_{key}_{i}_name": w.name, f"rt_{key}_{i}_start": str(w.start), f"rt_{key}_{i}_end": str(w.end)}
            )
    form["changeover_minutes"] = str(s.changeover_minutes)
    for i, a in enumerate(s.activities):
        form.update({
            f"act_{i}_id": a.id, f"act_{i}_name": a.name, f"act_{i}_intensity": a.intensity.value,
            f"act_{i}_minutes": str(a.minutes),
        })  # fmt: skip
        form[f"act_{i}_sport"] = a.sport.value if a.sport else ""
        if a.legs:
            form[f"act_{i}_legs"] = "on"
        for j, t in enumerate(a.times):
            form.update({f"act_{i}_time_{j}_weekday": str(t.weekday), f"act_{i}_time_{j}_start": str(t.start)})
    form.update({f"pen_{k}": str(v) for k, v in s.penalties.model_dump().items()})
    form.update({f"wx_{k}": str(v) for k, v in s.weather.model_dump().items()})
    return form


def test_saving_settings_re_solves_the_season(client):
    form = _settings_form(client)
    form["act_0_time_0_remove"] = "on"  # the game's Thursday
    form.update({"act_0_newtime_weekday": "2", "act_0_newtime_start": "17:00"})
    r = client.post("/settings", data=form)
    assert r.status_code == 200 and "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.race_name == "Test 70.3" and s.max_hours == 14
    assert [(t.weekday, t.start) for t in s.activities[0].times] == [(2, time(17))]
    schedule = client.app.state.store.schedule(date(2027, 1, 11))
    assert next(f for f in schedule.fixed if f.day == 2).label == "Hockey game"


def test_rules_reset_to_defaults(client):
    form = _settings_form(client)
    form.update({"pen_hard_back_to_back": "40", "wx_wind_kmh": "99", "max_sessions_per_day": "2"})
    client.post("/settings", data=form)
    s = client.app.state.store.settings()
    assert s.penalties.hard_back_to_back == 40 and s.weather.wind_kmh == 99
    r = client.post("/settings", data={**form, "rules_reset": "1", "section": "rules"})
    assert r.status_code == 200 and "Reset all rules to defaults" in r.text
    s = client.app.state.store.settings()
    assert s.penalties == Settings().penalties and s.weather == Settings().weather
    assert s.adaptation == Settings().adaptation
    assert s.max_sessions_per_day == 2  # not a penalty: kept


def test_adding_editing_and_deleting_activities_in_settings(client):
    r = client.get("/settings/activities")
    assert "Other activities" in r.text and "Hockey game" in r.text and "Loads legs" in r.text
    form = _settings_form(client)
    form.update({"act_1_name": "Soccer", "act_1_intensity": "hard"})
    form.update({
        "act_new_name": "Climbing", "act_new_intensity": "easy", "act_new_minutes": "90",
        "act_new_newtime_weekday": "", "act_new_newtime_start": "18:00",
    })  # fmt: skip
    form["act_0_delete"] = "on"
    form["section"] = "other"  # Save on Other activities
    r = client.post("/settings", data=form)
    assert "Saved." in r.text and "No usual time: add it on the weeks you go" in r.text
    s = client.app.state.store.settings()
    assert [(a.name, a.intensity.value, a.legs, a.minutes) for a in s.activities] == [
        ("Soccer", "hard", True, 75),
        ("Climbing", "easy", False, 90),
    ]
    assert s.activities[0].id == "hockey-practice"  # renaming keeps week edits pointing at it
    climbing = s.activities[1].id
    r = client.post("/week/2027-01-11/activities/add", data={"activity": climbing, "weekday": "2", "start": "18:30"})
    assert "Climbing" in r.text and "Wed 18:30 · 90 min · easy · added this week" in r.text


def test_an_activity_needs_a_name(client):
    form = _settings_form(client)
    form["act_0_name"] = "  "
    r = client.post("/settings", data=form)
    assert "Not saved" in r.text


def test_a_bad_split_is_refused(client):
    form = _settings_form(client)
    form["split_base_swim"] = "50"
    r = client.post("/settings", data=form)
    assert "Not saved" in r.text and "100%" in r.text
    assert client.app.state.store.settings().race_name == "Half Ironman"


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_race_distance_and_goal_time(client):
    form = _settings_form(client)
    form.update({"race_type": "olympic", "goal_time": "2:30", "min_hours": "12", "max_hours": "15", "section": "race"})
    r = client.post("/settings", data=form)
    assert "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.race_type == "olympic" and s.goal_seconds == 9000
    # Hours left at the 70.3 suggestion follow the new distance.
    assert (s.min_hours, s.max_hours) == (6, 10)
    assert 'value="olympic" checked' in r.text and 'value="2:30:00"' in r.text

    page = client.get("/season").text
    assert "Sunday, June 20, 2027 · 51.5 km · goal 2:30" in page

    form.update({"race_type": "custom", "custom_swim_km": "1", "custom_bike_km": "60", "custom_run_km": "15"})
    form.update({"min_hours": "8", "max_hours": "11", "goal_time": ""})
    client.post("/settings", data=form)
    s = client.app.state.store.settings()
    assert s.custom_legs_km == {"swim": 1, "bike": 60, "run": 15} and s.goal_seconds is None
    assert (s.min_hours, s.max_hours) == (8, 11)
    assert "76 km" in client.get("/season").text


def test_a_bad_goal_time_is_refused(client):
    form = _settings_form(client)
    form["goal_time"] = "5h45"
    r = client.post("/settings", data=form)
    assert "Not saved" in r.text and "h:mm:ss" in r.text


# Location, units and time zone. Places and coordinates here are made up.
FAKE_PLACES = {"Springfield": Place(latitude=44.6, longitude=-79.4, timezone="America/Toronto")}


def fake_geocode(name: str) -> Place:
    if name not in FAKE_PLACES:
        raise GeocodingError("No place found with that name. Try adding the region or country.")
    return FAKE_PLACES[name]


@pytest.fixture
def geo_client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6), geocode=fake_geocode)
    with TestClient(app) as c:
        yield sign_in(c)


def test_location_and_units_section_shows_the_defaults(geo_client):
    r = geo_client.get("/settings/location")
    assert "Location and units" in r.text and "Place, for the forecast" in r.text
    assert 'name="distance_unit" value="km" checked' in r.text
    assert 'name="week_start"' not in r.text  # not offered until weeks can start on Sunday
    assert "<option selected>UTC</option>" in r.text
    assert "Without a town, outdoor runs and rides aren" in r.text and "kept in daylight." in r.text


def test_a_place_is_looked_up_once_and_sets_the_time_zone(geo_client):
    calls = []
    FAKE_PLACES["Elsewhere"] = Place(latitude=-33.9, longitude=151.2, timezone="Australia/Sydney")
    form = _settings_form(geo_client)
    form.update({"place": "Springfield", "timezone": "UTC", "distance_unit": "mi", "temperature_unit": "f"})
    form.update({"week_start": "sunday", "body_weight": "70.5", "section": "location"})
    r = geo_client.post("/settings", data=form)
    assert "Saved." in r.text and "Found: 44.6°N, 79.4°W." in r.text
    s = geo_client.app.state.store.settings()
    assert (s.location.latitude, s.location.longitude, s.location.name) == (44.6, -79.4, "Springfield")
    assert s.timezone == "America/Toronto"
    assert (s.distance_unit.value, s.temperature_unit.value, s.week_start.value, s.body_weight_kg) == (
        "mi",
        "f",
        "sunday",
        70.5,
    )

    # Saving the same place again doesn't look it up, and a time zone the athlete picks wins.
    def counting(name: str) -> Place:
        calls.append(name)
        return fake_geocode(name)

    from tri_planner.web.settings_form import settings_from_form

    s2 = settings_from_form(
        s, {**_settings_form(geo_client), "place": "Springfield", "timezone": "Europe/Paris"}, counting
    )
    assert calls == [] and s2.timezone == "Europe/Paris"
    s3 = settings_from_form(
        s, {**_settings_form(geo_client), "place": "Elsewhere", "timezone": "Europe/Paris"}, counting
    )
    assert calls == ["Elsewhere"] and s3.timezone == "Europe/Paris" and s3.location.latitude == -33.9
    s4 = settings_from_form(s, {**_settings_form(geo_client), "place": "", "body_weight": ""}, counting)
    assert s4.location is None and s4.body_weight_kg is None


def test_an_unknown_place_is_not_saved(geo_client):
    form = _settings_form(geo_client)
    form["place"] = "Nowhere at all"
    r = geo_client.post("/settings", data=form)
    assert "Not saved" in r.text and "No place found" in r.text
    assert geo_client.app.state.store.settings().location is None


def test_weather_thresholds_show_in_the_athletes_units_and_stay_metric(geo_client):
    store = geo_client.app.state.store
    store.save_settings(
        store.settings().model_copy(
            update={"distance_unit": DistanceUnit.MILES, "temperature_unit": TemperatureUnit.FAHRENHEIT}
        )
    )
    r = geo_client.get("/settings/app")
    assert "Wind over (mph)" in r.text and 'value="24.85"' in r.text  # 40 km/h
    assert "Wind chill below (°F)" in r.text and 'value="-13"' in r.text  # -25 °C
    assert "Heat: feels like over (°F)" in r.text and 'value="89.6"' in r.text  # 32 °C
    form = _settings_form(geo_client)
    form.update(
        {
            "wx_wind_kmh": "24.85",
            "wx_wind_chill_c": "14",
            "wx_rain_mm_per_hour": "0.1",
            "wx_heat_feels_c": "95",
            "section": "rules",
        }
    )
    r = geo_client.post("/settings", data=form)
    assert "Saved." in r.text
    w = store.settings().weather
    assert w.wind_kmh == 40.0  # unchanged field keeps its exact value
    assert w.wind_chill_c == pytest.approx(-10.0)
    assert w.rain_mm_per_hour == pytest.approx(2.54)
    assert w.heat_feels_c == pytest.approx(35.0)


def test_today_follows_the_athletes_time_zone(tmp_path):
    app = create_app(tmp_path / "test.db")
    store = app.state.store
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):  # UTC+14 and UTC-11: never the same date
        store.save_settings(store.settings().model_copy(update={"timezone": zone}))
        assert store.settings().today() == datetime.now(ZoneInfo(zone)).date()
    assert Settings(timezone="Pacific/Kiritimati").today() != Settings(timezone="Pacific/Pago_Pago").today()


def test_settings_show_the_start_limits_and_the_resulting_phases(client):
    page = client.get("/settings/hours").text
    assert "Training starts" in page and "6 to 52 weeks before the race. This plan: 28 weeks." in page
    assert '<span style="flex: 4"><strong>Prep</strong>4 wk</span>' in page
    assert '<span style="flex: 2"><strong>Taper</strong>2</span>' in page


def test_the_phase_preview_follows_the_dates_before_saving(client):
    r = client.get("/api/phases", params={"plan_start": "2027-03-29", "race_date": "2027-06-20"})
    assert r.status_code == 200
    assert r.json() == {
        "weeks": 12,
        "phases": [{"phase": "Build", "weeks": 8}, {"phase": "Peak", "weeks": 2}, {"phase": "Taper", "weeks": 2}],
    }
    r = client.get("/api/phases", params={"plan_start": "2027-03-29", "race_date": "2027-06-20", "race_type": "sprint"})
    assert r.json()["phases"][-1] == {"phase": "Taper", "weeks": 1}
    r = client.get("/api/phases", params={"plan_start": "2027-05-24", "race_date": "2027-06-20"})
    assert r.status_code == 422 and "6 to 52 weeks" in r.json()["error"]
    r = client.get("/api/phases", params={"plan_start": "2026-06-01", "race_date": "2027-06-20"})
    assert r.status_code == 422 and "This plan would be 55 weeks" in r.json()["error"]


def test_a_start_date_outside_the_limits_is_refused(client):
    form = _settings_form(client)
    form["plan_start"] = "2027-05-24"
    r = client.post("/settings", data=form)
    assert "Not saved" in r.text and "6 to 52 weeks" in r.text
    assert client.app.state.store.settings().plan_start == date(2026, 12, 7)


def test_an_empty_start_date_starts_next_monday(client):
    form = _settings_form(client)
    form["plan_start"] = ""
    assert "Saved." in client.post("/settings", data=form).text
    assert client.app.state.store.settings().plan_start == date(2027, 1, 11)


def test_weeks_before_a_past_start_show_as_past_and_are_not_solved(client):
    # The default plan started on December 7; this instance starts on January 6, in week 5.
    season_page = client.get("/season").text
    store = client.app.state.store
    assert store.schedule(date(2026, 12, 7)) is None and store.schedule(date(2027, 1, 4)) is not None
    assert season_page.count(": past, not planned") == 8  # weeks 1 to 4, in the desktop and phone charts
    assert '<a href="/week/2026-12-07"><title>Week 1, Dec 7: past, not planned</title>' in season_page
    week = client.get("/week/2026-12-07").text
    assert "not planned" in week and "h planned of" not in week
    client.post("/week/2026-12-07/resolve")
    assert store.schedule(date(2026, 12, 7)) is None


def test_season_phases_match_the_design(client):
    page = client.get("/season").text
    assert "Recovery every 4th week" in page
    assert '<div class="ph" style="flex: 4"><strong>Prep</strong><span>4 wk · from Dec 7</span></div>' in page
    assert '<div class="ph current" style="flex: 12"><strong>Base</strong><span>12 wk · Jan 4 – Mar 28</span>' in page
    assert '<div class="ph" style="flex: 2"><strong>Taper</strong><span>2 wk</span></div>' in page
    assert "· 12 weeks · now" in page and "Jun 7 – 20" in page
    assert 'class="tick today" style="left: 16.1%"' in page and 'style="left: 98.2%">Race' in page


def test_changing_the_race_date_keeps_finished_weeks(tmp_path):
    now = [date(2026, 12, 7)]
    app = create_app(tmp_path / "t.db", today=lambda: now[0])
    with TestClient(app) as c:
        client = sign_in(c)
        client.get("/season")  # plans every week
        store = client.app.state.store
        before = store.schedules()
        week_1 = client.get("/week/2026-12-07").text.split("<h1>")[1].split("</h1>")[0]

        now[0] = date(2027, 3, 3)  # week 13
        form = _settings_form(client)
        form["race_date"] = "2027-08-29"
        assert "Saved." in client.post("/settings", data=form).text

        s = store.settings()
        assert len(s.finished_weeks) == 12
        after = store.schedules()
        for monday in sorted(before)[:12]:
            assert after[monday] == before[monday]
        assert client.get("/week/2026-12-07").text.split("<h1>")[1].split("</h1>")[0] == week_1
        assert client.get("/week/2027-08-23").status_code == 200
        page = client.get("/season").text
        assert 'aria-label="Weekly hours by sport: planned and done, 38 weeks.' in page and "Week 13 of 38" in page


def test_facilities_section_shows_places_and_home_equipment(client):
    r = client.get("/settings/facilities")
    assert r.status_code == 200
    section = r.text.split('id="facilities"')[1].split('class="save-bar"')[0]
    assert "Facilities and equipment" in section and "At home" in section
    # The default hours: the pool mornings and middays on weekdays, the track weekday evenings.
    assert "6:00–8:30, 11:30–13:30</td>" in section and "17:00–21:00</td>" in section
    assert 'name="home_trainer" checked' in section and 'name="home_treadmill">' in section
    assert 'name="outdoor_from"' in section and "Outside these months, rides default to the trainer." in section


def test_saving_home_equipment(client):
    form = _settings_form(client)
    form.update({"equipment": "1", "home_treadmill": "on"})  # trainer off, treadmill on
    r = client.post("/settings", data=form)
    assert r.status_code == 200 and "Saved." in r.text
    s = client.app.state.store.settings()
    assert not s.home_trainer and s.home_treadmill
    # A form without the section keeps the equipment as it was.
    form = _settings_form(client)
    assert client.post("/settings", data=form).status_code == 200
    s = client.app.state.store.settings()
    assert not s.home_trainer and s.home_treadmill


def test_settings_show_weaker_sports_split_and_strength(client):
    r = client.get("/settings/hours")
    assert "Weaker sports" in r.text and 'Sport split by phase <span class="badge">Advanced</span>' in r.text
    assert 'name="weaker" value="none" checked' in r.text and "Swim 20%" in r.text
    r = client.get("/settings/strength")
    assert "Sessions a week" in r.text and "Push / pull / legs" in r.text
    assert 'name="strength_sessions" value="3"' in r.text


def test_weaker_sports_move_the_suggested_split(client):
    form = _settings_form(client)
    form.update(weaker=["swim", "bike"], section="training")
    r = client.post("/settings", data=form)
    assert "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.weaker_sports == ["swim", "bike"] and s.split_base is None
    assert race_type(s).sport_split(s)[SplitGroup.BASE] == (24, 50, 26)
    assert "Swim 24%" in r.text

    # The page updates the table to the new suggestion before saving: that still follows it.
    form = _settings_form(client)
    form["weaker"] = ["run"]
    for group, values in race_type(s).suggested_split(["run"]).items():
        for sport, v in zip(("swim", "bike", "run"), values, strict=True):
            form[f"split_{group.value}_{sport}"] = str(v)
    client.post("/settings", data=form)
    s = client.app.state.store.settings()
    assert s.weaker_sports == ["run"] and race_type(s).own_split(s) is None


def test_an_edited_split_row_is_the_athletes_own_until_reset(client):
    form = _settings_form(client)
    form.update(split_build_swim="10", split_build_bike="60", split_build_run="30", section="training")
    r = client.post("/settings", data=form)
    assert "Your own split" in r.text
    s = client.app.state.store.settings()
    assert s.split_build == (0.1, 0.6, 0.3) and s.split_base is None

    form = _settings_form(client)
    form["weaker"] = ["swim"]
    client.post("/settings", data=form)
    s = client.app.state.store.settings()
    assert s.split_build == (0.1, 0.6, 0.3) and s.weaker_sports == ["swim"]

    form = _settings_form(client)
    form["split_reset"] = "1"
    client.post("/settings", data=form)
    s = client.app.state.store.settings()
    assert race_type(s).own_split(s) is None


def test_saving_strength_sessions_and_split(client):
    form = _settings_form(client)
    form.update(strength_sessions="5", strength_split="push_pull_legs")
    assert "Saved." in client.post("/settings", data=form).text
    s = client.app.state.store.settings()
    assert s.strength_sessions == 5 and s.strength_split.value == "push_pull_legs"
    schedule = client.app.state.store.schedule(date(2027, 1, 11))
    names = {p.session.name for p in schedule.placements} | {d.name for d in schedule.dropped}
    assert {"Strength: legs", "Strength: push", "Strength: pull"} <= names

    form["strength_sessions"] = "7"
    assert "Not saved" in client.post("/settings", data=form).text


def test_split_preview(client):
    r = client.get("/api/split", params=[("race_type", "ironman"), ("weaker", "swim")])
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"base", "build", "peak"} and all(sum(v) == 100 for v in body.values())
    assert body["base"] == list(race_type(Settings(race_type="ironman")).suggested_split(["swim"])[SplitGroup.BASE])


def test_thresholds_in_settings_set_the_zones_and_the_race_estimate(client):
    r = client.get("/settings/thresholds")
    assert "Thresholds and zones" in r.text and "Enter your test results to see your zones" in r.text
    page = client.get("/season").text
    assert "Race estimate" in page and "No thresholds yet" in page and page.count('class="tick test"') == 6
    form = _settings_form(client)
    form.update(
        {
            "thresholds_shown": "1",
            "ftp": "245",
            "run_pace": "4:45",
            "css": "1:52",
            "threshold_hr": "",
            "section": "thresholds",
        }
    )
    form["goal_time"] = "5:45:00"
    r = client.post("/settings", data=form)
    assert "Saved." in r.text and "From week 5" not in r.text
    s = client.app.state.store.settings()
    assert (s.ftp_w, s.run_threshold_s_per_km, s.swim_css_s_per_100m) == (245, 285, 112)
    assert set(s.threshold_dates.values()) == {date(2027, 1, 6)} and "Set Jan 6" in r.text
    assert "220–257 W" in r.text and "1:50–1:55" in r.text and "4:42–5:02" in r.text
    page = client.get("/season").text
    assert "From your thresholds" in page and "2:01 /100 m" in page and "5:17 /km" in page
    assert "min under goal" in page or "min over goal" in page
    assert "Next: week 8." in page and "Next test week: week 8" in page


def test_a_bad_threshold_is_not_saved(client):
    form = _settings_form(client)
    form.update({"thresholds_shown": "1", "ftp": "", "run_pace": "445", "css": "", "threshold_hr": ""})
    r = client.post("/settings", data=form)
    assert "Not saved" in r.text and "Write paces as m:ss" in r.text
    assert client.app.state.store.settings().run_threshold_s_per_km is None


def test_the_swim_tests_times_give_the_css(client):
    """An athlete without a watch types the swim test's 400 m and 200 m times; CSS is (400 m − 200 m) ÷ 2."""
    assert "CSS is (400 m − 200 m) ÷ 2" in client.get("/settings/thresholds").text
    form = _settings_form(client)
    form.update(
        {"thresholds_shown": "1", "ftp": "", "run_pace": "", "css": "", "threshold_hr": "", "section": "thresholds"}
    )
    r = client.post("/settings", data=form | {"swim_400": "7:00", "swim_200": "3:24"})
    assert "Saved." in r.text
    assert client.app.state.store.settings().swim_css_s_per_100m == 108
    assert 'value="1:48"' in r.text
    r = client.post("/settings", data=form | {"swim_400": "7:00", "swim_200": ""})
    assert "Not saved" in r.text and "Type both swim test times" in r.text
    r = client.post("/settings", data=form | {"swim_400": "3:20", "swim_200": "3:24"})
    assert "Not saved" in r.text and "The 400 m time should be slower" in r.text
    r = client.post("/settings", data=form | {"swim_400": "7", "swim_200": "3:24"})
    assert "Not saved" in r.text and "Write the swim test times as m:ss" in r.text
    assert client.app.state.store.settings().swim_css_s_per_100m == 108


def _day_form(windows, **extra) -> dict:
    form = {}
    for i, (name, start, end) in enumerate(windows):
        form.update({f"w_{i}_name": name, f"w_{i}_start": start, f"w_{i}_end": end})
    form.update(extra)
    return form


def test_a_days_windows_change_for_one_week_with_undo(client):
    monday = "2027-01-11"
    r = client.get(f"/week/{monday}")
    assert "Change this day's windows" in r.text and f"/week/{monday}?times=windows&amp;day=3" in r.text
    r = client.get(f"/week/{monday}?edit=3")
    assert "Thursday's windows" in r.text and "Save for this week" in r.text and "This week only." in r.text
    store = client.app.state.store
    usual = store.settings().windows(3)
    # Thursday: no morning, a shorter midday, the evening as usual.
    form = _day_form(
        [(w.name, str(w.start), str(w.end)) for w in usual], w_0_removed="on", w_1_start="12:30", w_1_end="13:00"
    )
    r = client.post(f"/week/{monday}/windows/3", data=form)
    assert r.status_code == 200
    assert "You changed Thursday&#39;s windows for this week: no morning window, midday 12:30–13:00." in r.text
    assert "Thursday&#39;s windows" in r.text and "No morning window, midday 12:30–13:00" in r.text
    assert re.search(r'class="col[^"]*" data-day="3">\s*<div class="win" style="--at: 750; --len: 30"></div>', r.text)
    assert "No morning window this Thursday" in r.text
    edits = store.edits(date(2027, 1, 11))
    assert [w.name for w in edits.windows[3]] == ["Midday", "Evening"]
    assert store.settings().windows(3) == usual  # the usual routine stays as it is
    schedule = store.schedule(date(2027, 1, 11))
    thursday = [p for p in schedule.placements if p.day == 3]
    assert not [p for p in thursday if p.window == "Morning"]
    assert all(p.start >= time(12, 30) and p.end <= time(13) for p in thursday if p.window == "Midday")
    # Undo puts the usual windows back.
    r = client.post(f"/week/{monday}/windows/3/undo")
    assert r.status_code == 200 and "You changed Thursday" not in r.text
    assert 3 not in store.edits(date(2027, 1, 11)).windows


def test_blocking_a_windows_start_changes_its_times_and_the_middle_stays_blocked(client):
    monday = "2027-01-11"
    store = client.app.state.store
    morning = store.settings().windows(5)[0]  # Saturday 7:00–12:00
    windows = [(w.name, str(w.start), str(w.end)) for w in store.settings().windows(5)]
    form = _day_form(windows, w_0_block_start=str(morning.start), w_0_block_end="8:00")
    client.post(f"/week/{monday}/windows/5", data=form)
    edits = store.edits(date(2027, 1, 11))
    assert (edits.windows[5][0].start, edits.windows[5][0].end) == (time(8), morning.end)
    assert not [b for b in edits.blocked if b.weekday == 5]
    form = _day_form(windows, w_0_block_start="9:00", w_0_block_end="10:00")
    client.post(f"/week/{monday}/windows/5", data=form)
    edits = store.edits(date(2027, 1, 11))
    assert 5 not in edits.windows  # the usual windows again
    assert [(b.start, b.end) for b in edits.blocked if b.weekday == 5] == [(time(9), time(10))]
    schedule = store.schedule(date(2027, 1, 11))
    for p in schedule.placements:
        if p.day == 5:
            assert p.end <= time(9) or p.start >= time(10)


def test_changing_a_days_windows_replaces_its_blocked_time_until_undo(client):
    monday = "2027-01-11"
    store = client.app.state.store
    client.post(f"/week/{monday}/blocked/add", data={"weekday": "2", "start": "17:00", "end": "18:00"})
    evening = [w for w in store.settings().windows(2) if w.name == "Evening"]
    assert evening
    # Only the morning this Wednesday: the evening's blocked time is now outside every window and goes.
    form = _day_form([(w.name, str(w.start), str(w.end)) for w in store.settings().windows(2)])
    names = [w.name for w in store.settings().windows(2)]
    for i, name in enumerate(names):
        if name != "Morning":
            form[f"w_{i}_removed"] = "on"
    r = client.get(f"/week/{monday}?edit=2")
    assert "Busy 17:00–18:00" in r.text
    form["b_0_remove"] = "1"
    client.post(f"/week/{monday}/windows/2", data=form)
    edits = store.edits(date(2027, 1, 11))
    assert [w.name for w in edits.windows[2]] == ["Morning"] and not [b for b in edits.blocked if b.weekday == 2]
    client.post(f"/week/{monday}/windows/2/undo")
    edits = store.edits(date(2027, 1, 11))
    assert 2 not in edits.windows and [(b.start, b.end) for b in edits.blocked if b.weekday == 2] == [
        (time(17), time(18))
    ]


def test_a_session_a_window_change_moves_is_marked(client):
    monday = "2027-01-11"
    store = client.app.state.store
    client.get(f"/week/{monday}")
    before = store.schedule(date(2027, 1, 11))
    saturday = [p for p in before.placements if p.day == 5]
    assert saturday
    windows = store.settings().windows(5)
    form = _day_form([(w.name, str(w.start), str(w.end)) for w in windows])
    for i, w in enumerate(windows):
        if any(p.window == w.name for p in saturday):
            form[f"w_{i}_removed"] = "on"
    r = client.post(f"/week/{monday}/windows/5", data=form)
    after = store.schedule(date(2027, 1, 11))
    marked = [p for p in after.placements if p.mark]
    assert marked and all(p.mark in ("Moved", "Shorter") for p in marked)
    assert "· was " in r.text


def test_adding_editing_and_removing_a_commute(client):
    form = {**_settings_form(client), "cm_shown": "1", "section": "routine"}
    r = client.get("/settings/routine")
    assert "Add a commute" in r.text and "None set." in r.text
    # Add a commute opens empty fields with the usual values as examples; saving them empty adds nothing.
    assert 'class="add-commute"' in r.text and "New commute" in r.text and 'placeholder="8:30"' in r.text
    store = client.app.state.store
    r = client.post("/settings", data={**form, "cm_max_days": "2", "cm_legs": "either", "cm_shower": "on"})
    assert r.status_code == 200 and "Saved." in r.text
    assert store.settings().commute is None and "None set." in r.text
    # Half filled: nothing is saved, and the message names what's still needed.
    r = client.post("/settings", data={**form, "cm_route": "Home to office", "cm_run": "on", "cm_days": ["0"]})
    assert "Commute: to add it, give the minutes running each way, when you leave home and when you leave work." in (
        r.text
    )
    assert store.settings().commute is None
    r = client.post("/settings", data={**form, "cm_leave_home": "8:00"})
    assert (
        "Commute: to add it, give the route, running or biking (tick one), when you leave work and the days "
        "it's possible." in html.unescape(r.text)
    )
    edited = {
        **form,
        "cm_route": "Home to office",
        "cm_km": "3.2",
        "cm_run": "on",
        "cm_run_minutes": "15",
        "cm_bike": "on",
        "cm_bike_minutes": "10",
        "cm_leave_home": "8:30",
        "cm_leave_work": "17:00",
        "cm_days": ["0", "1", "2", "3"],
        "cm_max_days": "2",
        "cm_legs": "either",
        "cm_shower": "on",
    }
    r = client.post("/settings", data=edited)
    assert r.status_code == 200 and "Saved." in r.text
    c = store.settings().commute
    assert (c.route, c.km, c.days, c.bike_minutes, c.bad_weather) == ("Home to office", 3.2, [0, 1, 2, 3], 10, False)
    page = client.get("/settings/routine").text
    assert "Home to office · 3.2 km" in page and "Commute: to work 8:30, home 17:00" in page
    no_shower = {k: v for k, v in edited.items() if k != "cm_shower"}
    r = client.post("/settings", data={**no_shower, "cm_legs": "both"})
    assert "Without a shower at work" in r.text
    client.post("/settings", data={**form, "cm_remove": "1"})
    assert store.settings().commute is None


def test_the_week_grid_and_its_panels_are_one_body_that_wide_screens_lay_side_by_side(client):
    """week.css puts .week-body's panels beside .week-main from 2400 px; reading pages keep their width."""
    page = client.get("/week/2027-01-11").text
    body = page.index('class="this-week week-body')
    assert body < page.index('class="week-main"') < page.index('class="panels"')
    assert "week-body" not in client.get("/week/2027-01-11?edit=2").text
    css = client.get("/static/week.css").text
    assert "@media (min-width: 1600px)" in css and "@media (min-width: 2400px)" in css
    assert "min-width: 1600px" not in client.get("/static/app.css").text


def test_menu_buttons_are_named_for_what_they_open(client):
    # Screen readers read the label aloud: "Menu for Thursday", not "Thursday's menu".
    week = client.get("/week/2027-01-04").text
    assert 'aria-label="Menu for Thursday"' in week
    assert re.search(r'class="more" aria-label="Menu for [A-Z][^"]+"', week)
    assert "'s menu\"" not in week


def test_saving_settings_keeps_what_an_activity_counts_as(client):
    store = client.app.state.store
    s = store.settings()
    store.save_settings(s.model_copy(update={"activities": [s.activities[0].model_copy(update={"sport": "bike"})]}))
    form = _settings_form(client)
    assert form["act_0_sport"] == "bike"
    form["section"] = "other"
    r = client.post("/settings", data=form)
    assert "Saved." in r.text and "Counts as a ride" in r.text
    assert store.settings().activities[0].sport == "bike"
    # A form from before Counts as (no such field) keeps what it counted as.
    del form["act_0_sport"]
    client.post("/settings", data=form)
    assert store.settings().activities[0].sport == "bike"


def test_an_activity_counts_as_a_sport_from_settings(client):
    form = _settings_form(client)
    form.update({"act_new_name": "Swim squad", "act_new_intensity": "moderate", "act_new_minutes": "75"})
    form.update(
        {"act_new_sport": "swim", "act_new_newtime_weekday": "1", "act_new_newtime_start": "05:30", "section": "other"}
    )
    r = client.post("/settings", data=form)
    assert "Saved." in r.text and "Counts as a swim" in r.text
    s = client.app.state.store.settings()
    assert [(a.name, a.sport) for a in s.activities][-1] == ("Swim squad", "swim")
    assert all(a.sport is None for a in s.activities[:-1])
    # Counts as is offered with each sport's hint, the long-session line for a ride or a run.
    assert 'name="act_new_sport" value="" checked' in r.text
    assert "long ride counts as the long ride." in r.text
    # The Week page says what it counts as.
    assert "Counts as a swim" in client.get("/week/2027-01-11").text
