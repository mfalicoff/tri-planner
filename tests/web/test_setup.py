"""First-run setup, opening hours and training windows. Synthetic data only."""

import json
import re
from datetime import date, datetime, time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from signin import PASSWORD, sign_in

from tri_planner.core.settings import (
    Facility,
    Settings,
    Window,
    WindowMode,
    default_routine,
    format_ranges,
    parse_clock,
    parse_ranges,
    window_at,
)
from tri_planner.planning.plan import season
from tri_planner.planning.planner import plan_week
from tri_planner.planning.races import SplitGroup
from tri_planner.sources.geocoding import Place
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app
from tri_planner.web.setup import first_split

TODAY = date(2026, 11, 25)  # a Wednesday; next Monday is November 30
NEW_PASSWORD = "a synthetic new password"


def make_client(tmp_path) -> TestClient:
    app = create_app(
        tmp_path / "t.db",
        today=lambda: TODAY,
        geocode=lambda name: Place(latitude=44.6, longitude=-79.4, timezone="America/Toronto"),
    )
    return TestClient(app)


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path) as c:
        c.app.state.auth.failure_delay = 0
        yield c


STEPS = {
    1: {"race_type": "70.3", "race_name": "Lakeshore 70.3", "race_date": "2027-06-13", "goal_time": "5:45:00"},
    2: {"plan_start": "2026-11-30", "min_hours": "10", "max_hours": "15"},
    3: {"weaker": ["swim", "bike"], "strength_sessions": "3", "strength_split": "full_body"},
    4: {
        "rt": "1",
        "rt_pattern_was": "work",
        "rt_pattern": "work",
        **{"rt_wd_0_name": "Morning", "rt_wd_0_start": "6:00", "rt_wd_0_end": "7:30"},
        **{"rt_wd_1_name": "Evening", "rt_wd_1_start": "17:30", "rt_wd_1_end": "21:00"},
        **{"rt_we_0_name": "Morning", "rt_we_0_start": "7:00", "rt_we_0_end": "11:00"},
        **{"rt_we_1_name": "Evening", "rt_we_1_start": "16:00", "rt_we_1_end": "20:00"},
        **{"rt_new_group": "we", "rt_new_name": "Midday", "rt_new_start": "12:00", "rt_new_end": "13:30"},
        "max_sessions_per_day": "2",
    },
    5: {
        "fac_switches": "1",
        "fac_pool_on": "on",
        "fac_pool_weekdays": "6:00-8:30, 11:30-13:30",
        "fac_pool_weekends": "8-12",
        "fac_gym_on": "on",
        "fac_gym_all": "5:30–22:00",
        "equipment": "1",
        "home_trainer": "on",
    },
    6: {
        "act_new_name": "Hockey game",
        "act_new_intensity": "hard",
        "act_new_day": "1",
        "act_new_start": "19:30",
        "act_new_minutes": "90",
        "act_new_legs": "on",
    },
    7: {"place": "Springfield", "distance_unit": "km", "temperature_unit": "c"},
}


def walk(client: TestClient, steps=STEPS) -> None:
    for n, data in steps.items():
        r = client.post(f"/setup/{n}", data=data, follow_redirects=False)
        assert r.status_code == 303, r.text
        assert r.headers["location"] == (f"/setup/{n + 1}" if n < 7 else "/setup/summary")


def test_a_new_instance_opens_on_the_setup(client):
    for path in ("/", "/season", "/week/2026-11-30"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/setup", path
    r = client.get("/setup", follow_redirects=False)
    assert r.headers["location"] == "/setup/1"
    page = client.get("/setup/1").text
    assert "Step 1 of 7" in page and "What are you training for?" in page
    # Nobody else's race: no name yet, and no other activities.
    assert 'name="race_name" maxlength="80" value=""' in page
    assert "Hockey" not in client.get("/setup/6").text
    # Training starts next Monday by default.
    assert 'value="2026-11-30"' in client.get("/setup/2").text and "Next Monday." in client.get("/setup/2").text
    assert client.get("/setup/preview", params={"plan_start": "2026-11-30"}).json()["start_word"] == "Next Monday"
    assert client.get("/setup/preview", params={"plan_start": "2026-12-07"}).json()["start_word"] is None


def test_the_start_hint_says_today_on_a_monday():
    from tri_planner.web.setup import start_word

    monday = date(2026, 11, 30)
    assert start_word(monday, monday) == "Today"
    assert start_word(monday, date(2026, 11, 26)) == "Next Monday"
    assert start_word(date(2026, 12, 7), monday) is None


def test_completing_the_setup_saves_sets_the_password_and_lands_on_today(client):
    walk(client)
    store = client.app.state.store
    assert not store.has_settings(), "nothing is saved before Create my plan"
    summary = client.get("/setup/summary").text
    for line in (
        "70.3, Lakeshore 70.3, Sunday June 13, 2027 · goal 5:45",
        "Monday November 30 · 10–15 h a week · 28 weeks",
        "Weaker: swim and bike · 3 full-body strength sessions",
        "Weekdays 6:00–7:30, 17:30–21:00 · weekends 7:00–11:00, 12:00–13:30, 16:00–20:00",
        "Pool, gym · trainer at home",
        "Hockey game (hard, Tue 19:30)",
        "Springfield · km, °C",
        "Choose a password",
    ):
        assert line in summary, line

    r = client.post("/setup/summary", data={"password": "too short", "password_again": "too short"})
    assert "at least 12 characters" in r.text and not client.app.state.auth.has_password()
    r = client.post("/setup/summary", data={"password": NEW_PASSWORD, "password_again": "something else"})
    assert "not the same" in r.text and not store.has_settings()

    r = client.post(
        "/setup/summary", data={"password": NEW_PASSWORD, "password_again": NEW_PASSWORD}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.app.state.auth.check_password(NEW_PASSWORD)
    assert store.is_set_up() and store.state("setup_draft") is None
    s = store.settings()
    assert (s.race_name, s.race_type, s.race_date, s.goal_seconds) == (
        "Lakeshore 70.3",
        "70.3",
        date(2027, 6, 13),
        20700,
    )
    assert (s.plan_start, s.min_hours, s.max_hours) == (date(2026, 11, 30), 10, 15)
    assert s.weaker_sports == ["swim", "bike"]
    assert s.routine.mode is WindowMode.GROUPS and s.routine.days == {}
    assert [str(w) for w in s.windows(0)] == ["6:00–7:30", "17:30–21:00"]
    assert [(w.name, str(w)) for w in s.windows(6)] == [
        ("Morning", "7:00–11:00"),
        ("Midday", "12:00–13:30"),
        ("Evening", "16:00–20:00"),
    ]
    assert s.max_sessions_per_day == 2
    assert not s.facilities[Facility.TRACK].used and s.home_trainer and not s.home_treadmill
    (hockey,) = s.activities
    assert hockey.times[0].weekday == 1 and hockey.times[0].start == time(19, 30)
    assert hockey.hard and hockey.legs
    assert s.location.name == "Springfield" and s.timezone == "America/Toronto"
    # The season is solved and the browser is signed in: / is Today, and Week the current week.
    assert store.schedule(date(2026, 11, 30)) is not None
    assert client.get("/", follow_redirects=False).headers["location"] == "/today"
    assert client.get("/today").status_code == 200
    assert client.get("/week", follow_redirects=False).headers["location"] == "/week/2026-11-30"
    assert client.get("/week/2026-11-30").status_code == 200


def test_without_a_town_setup_asks_for_the_time_zone_and_shows_it(client, monkeypatch):
    from tri_planner.web import setup

    walk(client, {n: d for n, d in STEPS.items() if n < 7})
    # No town yet: the field is shown, marked for the browser's zone, and starts at the server's own.
    monkeypatch.setattr(setup, "server_timezone", lambda: "Europe/Lisbon")
    page = client.get("/setup/7").text
    assert 'id="l-tz-field">' in page and "data-guess" in page
    assert "<option selected>Europe/Lisbon</option>" in page
    # .. and says the town also keeps outdoor sessions in daylight.
    assert "It also sets your time zone and keeps outdoor runs and rides in daylight." in page
    # The server knows no zone: UTC is shown, never left unseen.
    monkeypatch.setattr(setup, "server_timezone", lambda: None)
    assert "<option selected>UTC</option>" in client.get("/setup/7").text

    no_town = {**STEPS[7], "place": "", "timezone": "America/Chicago"}
    r = client.post("/setup/7", data=no_town, follow_redirects=False)
    assert r.headers["location"] == "/setup/summary"
    assert "No place set · America/Chicago time · km, °C" in client.get("/setup/summary").text
    # Once answered, the choice is kept and not guessed again.
    page = client.get("/setup/7").text
    assert "<option selected>America/Chicago</option>" in page and "data-guess" not in page
    r = client.post("/setup/7", data={**no_town, "timezone": "Not/AZone"})
    assert r.status_code == 400

    client.post("/setup/summary", data={"password": NEW_PASSWORD, "password_again": NEW_PASSWORD})
    s = client.app.state.store.settings()
    assert s.location is None and s.timezone == "America/Chicago"


def test_a_town_sets_its_own_time_zone_and_hides_the_field(client):
    walk(client, {n: d for n, d in STEPS.items() if n < 7})
    # The browser's zone was submitted with the town: the town's zone wins.
    client.post("/setup/7", data={**STEPS[7], "timezone": "Europe/Lisbon"})
    summary = client.get("/setup/summary").text
    assert "Springfield · km, °C" in summary and " time ·" not in summary
    page = client.get("/setup/7").text
    assert 'id="l-tz-field" hidden>' in page and "data-guess" not in page
    assert "· America/Toronto" in page
    # The town kept, its hidden field submitted as it was: nothing changes.
    client.post("/setup/7", data={**STEPS[7], "timezone": "America/Toronto"})
    client.post("/setup/summary", data={"password": NEW_PASSWORD, "password_again": NEW_PASSWORD})
    assert client.app.state.store.settings().timezone == "America/Toronto"


def test_the_server_time_zone_comes_from_tz_when_it_names_a_zone(monkeypatch):
    from tri_planner.web.setup import server_timezone

    monkeypatch.setenv("TZ", ":Asia/Tokyo")
    assert server_timezone() == "Asia/Tokyo"
    # Not a zone name: what /etc/localtime links to, or nothing.
    monkeypatch.setenv("TZ", "Nowhere/Here")
    monkeypatch.setattr("tri_planner.web.setup.Path", lambda _: Path("/no-such-dir/zoneinfo/America/Halifax"))
    assert server_timezone() == "America/Halifax"
    monkeypatch.setattr("tri_planner.web.setup.Path", lambda _: Path("/etc/localtime-not-a-link"))
    assert server_timezone() is None


def test_the_setup_is_open_only_until_a_password_exists(client):
    assert client.get("/setup/3").status_code == 200
    client.app.state.auth.set_password(PASSWORD)
    r = client.get("/setup/3", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/sign-in")
    r = client.post("/setup/1", data=STEPS[1], follow_redirects=False)
    assert r.headers["location"].startswith("/sign-in")
    assert client.app.state.store.state("setup_draft") is None or "Lakeshore" not in client.app.state.store.state(
        "setup_draft"
    )


def test_running_the_setup_again_changes_only_what_was_submitted(client):
    sign_in(client)
    store = client.app.state.store
    before = store.settings()
    assert client.post("/setup/restart", follow_redirects=False).headers["location"] == "/setup/1"
    page = client.get("/setup/1").text
    assert "Cancel" in page and "Choose a password" not in client.get("/setup/summary").text
    r = client.post("/setup/3", data={"weaker": ["run"], "strength_sessions": "2", "strength_split": "upper_lower"})
    assert r.status_code == 200
    # Meanwhile a setting the setup doesn't touch changes in Settings.
    store.save_settings(before.model_copy(update={"max_sessions_per_day": 2}))
    r = client.post("/setup/summary", data={}, follow_redirects=False)
    assert r.status_code == 303
    after = store.settings()
    assert after.weaker_sports == ["run"] and after.strength_sessions == 2
    assert after.max_sessions_per_day == 2
    unchanged = ("race_name", "race_date", "plan_start", "min_hours", "routine", "activities", "facilities")
    for name in unchanged:
        assert getattr(after, name) == getattr(before, name), name
    assert client.app.state.auth.check_password(PASSWORD)


def test_steps_check_their_answers(client):
    r = client.post("/setup/2", data={"plan_start": "2026-11-30", "min_hours": "15", "max_hours": "10"})
    assert r.status_code == 400 and "fewest hours" in r.text
    r = client.post("/setup/2", data={"plan_start": "2027-05-03", "min_hours": "8", "max_hours": "10"})
    assert r.status_code == 400 and "6 to 52 weeks" in r.text
    r = client.post(
        "/setup/5", data={"fac_switches": "1", "fac_pool_on": "on", "fac_pool_weekdays": "", "equipment": "1"}
    )
    assert r.status_code == 400 and "hours, or switch it off" in r.text
    r = client.post(
        "/setup/5", data={"fac_switches": "1", "fac_pool_on": "on", "fac_pool_all": "9-7", "equipment": "1"}
    )
    assert r.status_code == 400 and "Pool: 7:00 is not after 9:00." in r.text
    # Back keeps nothing invalid and goes back anyway.
    r = client.post("/setup/2", data={"min_hours": "x", "max_hours": "1", "go": "back"}, follow_redirects=False)
    assert r.headers["location"] == "/setup/1"


def test_activities_are_added_and_removed_in_step_6(client):
    # Add and Remove come back to the list, not the top of the page: focus starts at the activity added, or at
    # Add an activity when none is left.
    r = client.post("/setup/6", data={**STEPS[6], "go": "stay"}, follow_redirects=False)
    assert r.headers["location"] == "/setup/6#act-0"
    page = client.get("/setup/6").text
    assert "Hockey game" in page and "Tue 19:30" in page
    assert 'id="act-0"' in page and 'aria-label="Remove Hockey game"' in page
    r = client.post("/setup/6", data={"act_0_intensity": "hard", "remove": "0"}, follow_redirects=False)
    assert r.headers["location"] == "/setup/6#act-new"
    assert "Hockey game" not in client.get("/setup/6").text


def test_changing_distance_moves_hours_left_at_the_suggestion(client):
    client.post("/setup/1", data={**STEPS[1], "race_type": "ironman"})
    assert 'name="min_hours" value="14"' in client.get("/setup/2").text


@pytest.mark.parametrize(
    ("utc", "zone", "start", "word"),
    [
        # Sunday 20:06 in Toronto is Monday in UTC: the plan starts tomorrow, "Next Monday", not "Today".
        ("2026-12-07T01:06:00+00:00", "America/Toronto", "2026-12-07", "Next Monday."),
        # Tuesday 1:30 in Sydney is still Monday in UTC: the plan starts next Monday, not yesterday.
        ("2026-12-07T14:30:00+00:00", "Australia/Sydney", "2026-12-14", "Next Monday."),
    ],
)
def test_setup_counts_today_in_the_browsers_time_zone_from_step_1(tmp_path, utc, zone, start, word):
    import time_machine

    with time_machine.travel(datetime.fromisoformat(utc), tick=False):
        app = create_app(tmp_path / "t.db", run_jobs=False, geocode=lambda name: None)
        with TestClient(app) as c:
            page = c.get("/setup/1").text
            assert 'name="browser_timezone"' in page
            r = c.post("/setup/1", data={**STEPS[1], "browser_timezone": zone}, follow_redirects=False)
            assert r.headers["location"] == "/setup/2"
            page = c.get("/setup/2").text
            assert f'name="plan_start" value="{start}"' in page
            assert word in page and "Today." not in page
            # Step 7 offers the zone already in use, and no step sends it again.
            assert re.search(rf"<option selected>{zone}</option>", c.get("/setup/7").text)
            assert 'name="browser_timezone"' not in page
            # Not saved until the plan is created; then it is the athlete's time zone.
            assert app.state.store.settings().timezone == "UTC"


def test_a_browser_time_zone_never_replaces_one_already_chosen(client):
    client.post("/setup/7", data={"timezone": "Europe/Paris", "distance_unit": "km"}, follow_redirects=False)
    assert 'name="browser_timezone"' not in client.get("/setup/1").text
    client.post("/setup/1", data={**STEPS[1], "browser_timezone": "America/Toronto"}, follow_redirects=False)
    assert "Europe/Paris" in client.get("/setup/summary").text
    client.post("/setup/1", data={**STEPS[1], "browser_timezone": "Not/AZone"}, follow_redirects=False)
    assert "Not/AZone" not in client.get("/setup/summary").text


# Step 4: the patterns


def test_the_fresh_draft_starts_from_before_and_after_work(client):
    page = client.get("/setup/4").text
    assert 'name="rt_pattern" value="work" checked' in page
    assert "Before and after work" in page and "Mornings only" in page
    group = page.split('id="rt-wd"')[1].split('id="rt-we"')[0]
    assert 'name="rt_wd_0_start" value="5:45"' in group and 'name="rt_wd_1_end" value="21:00"' in group
    assert 'name="max_sessions_per_day" value="3"' in page


def test_picking_a_pattern_replaces_the_windows(client):
    data = {**STEPS[4], "rt_pattern": "mornings", "go": "stay"}
    r = client.post("/setup/4", data=data, follow_redirects=False)
    assert r.headers["location"] == "/setup/4"
    page = client.get("/setup/4").text
    assert 'name="rt_pattern" value="mornings" checked' in page
    # The times typed for the old pattern are dropped: the pattern's own windows take their place.
    group = page.split('id="rt-wd"')[1].split('id="rt-we"')[0]
    assert 'name="rt_wd_0_start" value="5:45"' in group and "rt_wd_1_start" not in group
    assert "Weekdays 5:45–8:30 · weekends 7:00–12:00" in client.get("/setup/summary").text
    # Times changed under the same pattern are kept, and the page shows My own times.
    data = {
        "rt": "1",
        "rt_pattern_was": "mornings",
        "rt_pattern": "mornings",
        **{"rt_wd_0_name": "Morning", "rt_wd_0_start": "6:00", "rt_wd_0_end": "8:00"},
        **{"rt_we_0_name": "Morning", "rt_we_0_start": "7:00", "rt_we_0_end": "12:00"},
        "go": "stay",
    }
    client.post("/setup/4", data=data, follow_redirects=False)
    assert 'name="rt_pattern" value="own" checked' in client.get("/setup/4").text
    assert "Weekdays 6:00–8:00 · weekends 7:00–12:00" in client.get("/setup/summary").text


def test_a_window_that_ends_before_it_starts_is_refused_in_step_4(client):
    r = client.post("/setup/4", data={**STEPS[4], "rt_wd_0_end": "5:00"})
    assert r.status_code == 400 and "Weekdays: a window has to end after it starts" in r.text


def test_a_rejected_step_4_keeps_every_time_typed_with_the_error_at_its_field(client):
    data = {
        **STEPS[4],
        **{"rt_wd_0_start": "6:00", "rt_wd_0_end": "12:30", "rt_wd_1_start": "25:00"},
        **{"rt_we_0_start": "6:30", "rt_we_0_end": "13:00", "rt_we_1_start": "16:00", "rt_we_1_end": "19:00"},
        "rt_new_group": "",
    }
    r = client.post("/setup/4", data=data)
    assert r.status_code == 400
    group = r.text.split('id="rt-wd"')[1].split('id="rt-we"')[0]
    assert 'value="6:00"' in group and 'value="12:30"' in group and 'value="25:00"' in group
    weekends = r.text.split('id="rt-we"')[1].split("</div>\n    </div>")[0]
    for typed in ("6:30", "13:00", "16:00", "19:00"):
        assert f'value="{typed}"' in weekends
    # The error is under the row of the field it is about, which is marked, not at the top.
    field = re.search(r'<input[^>]*name="rt_wd_1_start"[^>]*>', r.text).group(0)
    assert 'aria-invalid="true"' in field and "invalid" in field
    assert 'class="banner banner-bad"' not in r.text
    assert r.text.index('id="form-error"') > r.text.index('name="rt_wd_1_end"')
    # Nothing was saved.
    assert 'name="rt_wd_0_start" value="5:45"' in client.get("/setup/4").text


def test_a_rejected_step_4_after_a_pattern_change_shows_the_rows_on_screen(client):
    """The script swapped in Mornings only (one window a day) and the athlete typed a bad time."""
    data = {
        "rt": "1",
        "rt_pattern_was": "mornings",
        "rt_pattern": "mornings",
        **{"rt_wd_0_name": "Morning", "rt_wd_0_start": "6:00", "rt_wd_0_end": "5:00"},
        **{"rt_we_0_name": "Morning", "rt_we_0_start": "7:00", "rt_we_0_end": "12:00"},
    }
    r = client.post("/setup/4", data=data)
    assert r.status_code == 400 and 'name="rt_pattern" value="mornings" checked' in r.text
    group = r.text.split('id="rt-wd"')[1].split('id="rt-we"')[0]
    assert 'value="5:00"' in group and "rt_wd_1_start" not in group


def test_a_window_in_step_4_can_be_removed(client):
    assert 'name="rt_remove" value="rt_wd_1"' in client.get("/setup/4").text
    r = client.post("/setup/4", data={**STEPS[4], "rt_remove": "rt_wd_1", "rt_new_group": ""}, follow_redirects=False)
    assert r.headers["location"] == "/setup/4"
    page = client.get("/setup/4").text
    group = page.split('id="rt-wd"')[1].split('id="rt-we"')[0]
    assert 'name="rt_wd_0_start" value="6:00"' in group and "rt_wd_1_start" not in group
    assert "Weekdays 6:00–7:30 · weekends 7:00–11:00, 16:00–20:00" in client.get("/setup/summary").text


def test_a_window_emptied_in_step_4_counts_as_removed(client):
    data = {
        **STEPS[4],
        "rt_wd_shown": "1",
        "rt_wd_0_start": "",
        "rt_wd_0_end": "",
        "rt_wd_1_start": "",
        "rt_new_group": "",
    }
    r = client.post("/setup/4", data=data)
    # One time left in the evening row is still an error, at that row.
    assert r.status_code == 400
    assert re.search(r'name="rt_wd_1_start"[^>]*aria-invalid="true"', r.text)
    data["rt_wd_1_end"] = ""
    r = client.post("/setup/4", data=data, follow_redirects=False)
    assert r.headers["location"] == "/setup/5"
    assert "Weekdays no windows · weekends 7:00–11:00, 16:00–20:00" in client.get("/setup/summary").text


# Opening hours and training windows


def test_hours_parse_and_print():
    assert format_ranges(parse_ranges("6-8:30, 11:30 to 13:30")) == "6:00–8:30, 11:30–13:30"
    assert format_ranges(parse_ranges("11:30–13:30, 6:00–8:30, 8:00-9")) == "6:00–9:00, 11:30–13:30"
    assert parse_ranges("") == [] and parse_ranges("Closed") == [] and format_ranges([]) == "Closed"
    with pytest.raises(ValueError):
        parse_ranges("6:00")


def test_opening_hours_set_what_each_window_has_open():
    s = Settings.model_validate(
        {
            **Settings().model_dump(mode="json"),
            "facilities": {
                "pool": {"weekdays": [{"start": "06:00", "end": "08:30"}], "weekends": []},
                "gym": {"weekdays": [{"start": "08:45", "end": "11:20"}], "weekends": []},
                "track": {"weekdays": [], "weekends": []},
            },
        }
    )
    morning, midday, _ = s.windows(0)
    assert s.open_minutes(0, morning.span, Facility.POOL) == 75  # the whole 6:00–7:15 window
    assert s.open_minutes(0, midday.span, Facility.POOL) == 0
    # The gym is open between the windows only.
    assert not s.open_ranges(0, morning.span, Facility.GYM) and not s.open_ranges(0, midday.span, Facility.GYM)
    assert s.open_minutes(5, s.windows(5)[0].span, Facility.POOL) == 0


def test_the_default_routine_is_morning_midday_and_evening():
    s = Settings()
    assert s.routine == default_routine()
    assert [(w.name, str(w)) for w in s.windows(0)] == [
        ("Morning", "6:00–7:15"),
        ("Midday", "12:00–13:00"),
        ("Evening", "17:00–19:00"),
    ]
    assert [str(w) for w in s.windows(6)] == ["7:00–12:00", "12:30–14:00", "17:00–19:00"]
    assert s.changeover_minutes == 10 and s.max_sessions_per_day == 3


def _slots(**minutes) -> dict:
    """A day of the old three slots, each with its free minutes."""
    return {slot: {"minutes": m, "pool": False, "gym": False, "track": False} for slot, m in minutes.items()}


def test_settings_saved_before_opening_hours_get_hours_from_their_slots():
    old = [{slot: {"minutes": 60, "pool": slot == "am"} for slot in ("am", "mid", "pm")}] * 7
    s = Settings.model_validate({"slots": old})
    assert format_ranges(s.facilities[Facility.POOL].weekdays) == "6:00–9:00"
    assert not s.facilities[Facility.GYM].used
    # And each slot became a window as long as its free time, starting at the slot's start.
    assert [(w.name, str(w)) for w in s.windows(2)] == [
        ("Morning", "6:00–7:00"),
        ("Midday", "11:00–12:00"),
        ("Evening", "17:00–18:00"),
    ]


def test_settings_saved_with_slots_and_slot_times_migrate_to_a_routine():
    weekday = _slots(am=90, mid=0, pm=120)
    old = {
        "race_name": "Test race",
        "slots": [weekday, weekday, weekday, weekday, _slots(am=45, mid=0, pm=0), _slots(am=360, mid=60, pm=0), {}],
        "slot_times": {"am": {"start": "05:30", "end": "09:00"}, "pm": {"start": "18:00", "end": "21:00"}},
        "activities": [
            {"id": "climb", "name": "Climbing", "times": [{"weekday": 2, "slot": "pm"}, {"weekday": 5, "slot": "mid"}]}
        ],
    }
    s = Settings.model_validate(old)
    assert "slots" not in s.model_dump() and "slot_times" not in s.model_dump()
    r = s.routine
    # The usual weekday, with the slot times the athlete had (midday kept its default 11:00).
    assert [(w.name, str(w)) for w in r.weekdays] == [("Morning", "5:30–7:00"), ("Evening", "18:00–20:00")]
    # Saturday is the weekend's first day; its long morning runs past 11:00, so midday starts where it ends.
    assert [(w.name, str(w)) for w in r.weekends] == [("Morning", "5:30–11:30"), ("Midday", "11:30–12:30")]
    # Friday was short and Sunday had nothing: they differ from their group.
    assert [str(w) for w in s.windows(4)] == ["5:30–6:15"]
    assert s.windows(6) == [] and set(r.days) == {4, 6}
    # Activity times saved in a slot start at that slot's start.
    assert [(t.weekday, t.start) for t in s.activity("climb").times] == [(2, time(18)), (5, time(11))]
    # Saved again, the routine stays.
    assert Settings.model_validate_json(s.model_dump_json()) == s


def test_a_clock_time_falls_in_its_window_or_the_nearest():
    windows = Settings().windows(0)
    assert window_at(windows, time(19, 30)).name == "Evening"
    assert window_at(windows, time(10, 15)).name == "Midday"
    assert window_at(windows, time(5)).name == "Morning"
    assert window_at(windows, time(6, 30)).name == "Morning"
    assert window_at([], time(6)) is None


def test_settings_facilities_table_edits_hours(client):
    sign_in(client)
    page = client.get("/settings/facilities").text
    section = page.split('id="facilities"')[1].split('class="save-bar"')[0]
    assert "6:00–8:30, 11:30–13:30" in section and "5:30–22:00" in section
    assert 'href="/settings/facilities?edit=pool"' in section
    section = (
        client.get("/settings/facilities?edit=track").text.split('id="facilities"')[1].split('class="save-bar"')[0]
    )
    assert 'name="fac_track_weekdays" value="17:00–21:00"' in section


def _w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def _rows(form: dict, prefix: str, windows: list[Window]) -> dict:
    for i, w in enumerate(windows):
        form.update(
            {f"{prefix}_{i}_name": w.name, f"{prefix}_{i}_start": str(w.start), f"{prefix}_{i}_end": str(w.end)}
        )
    return form


def _routine_card(client) -> str:
    return client.get("/settings/routine").text.split('id="routine"')[1].split('class="save-bar"')[0]


def test_settings_saves_the_windows_by_group_with_days_that_differ(client):
    from test_app import _settings_form

    sign_in(client)
    store = client.app.state.store
    # Weekdays: a longer morning. Weekends: midday removed. Friday adjusted. Changeover and most sessions.
    form = _settings_form(client)
    form.update({"rt_wd_0_start": "5:45", "rt_wd_0_end": "8:30", "rt_remove": "rt_we_1", "rt_new_day": "4"})
    form.update({"changeover_minutes": "15", "max_sessions_per_day": "2"})
    r = client.post("/settings", data=form)
    assert "Saved." in r.text
    s = store.settings()
    assert s.windows(0)[0] == _w("Morning", "5:45", "8:30") and len(s.windows(0)) == 3
    assert [w.name for w in s.windows(5)] == ["Morning", "Evening"]
    assert s.routine.days == {4: s.routine.weekdays}  # Friday starts from its group
    assert (s.changeover_minutes, s.max_sessions_per_day) == (15, 2)
    card = _routine_card(client)
    assert "Friday" in card and "adjusted" in card and "Use weekdays" in card
    assert 'name="changeover_minutes" value="15"' in card

    # Friday: only a short morning.
    form = _rows(_settings_form(client), "rt_day_4", [_w("Morning", "5:45", "7:00"), _w("Evening", "17:00", "19:00")])
    form.update({"rt_day_4_shown": "1", "rt_remove": "rt_day_4_1"})
    client.post("/settings", data=form)
    s = store.settings()
    assert s.windows(4) == [_w("Morning", "5:45", "7:00")] and s.windows(3) == s.routine.weekdays
    assert "No midday or evening window." in _routine_card(client)
    schedule = store.schedule(date(2027, 1, 11))
    assert all(p.window == "Morning" and p.end <= time(7) for p in schedule.placements if p.day == 4)

    # Use weekdays: Friday follows its group again.
    form = _rows(_settings_form(client), "rt_day_4", s.windows(4))
    form.update({"rt_day_4_shown": "1", "rt_use_group": "4"})
    client.post("/settings", data=form)
    s = store.settings()
    assert s.routine.days == {} and s.windows(4) == s.routine.weekdays
    assert "adjusted" not in _routine_card(client)


def test_settings_saves_windows_for_each_day(client):
    from test_app import _settings_form

    sign_in(client)
    store = client.app.state.store
    usual = store.settings().routine
    form = _settings_form(client)
    form["rt_mode"] = "each_day"
    client.post("/settings", data=form)
    s = store.settings()
    # Each day starts from the windows it had.
    assert s.routine.mode is WindowMode.EACH_DAY and [s.windows(d) for d in range(7)] == usual.week()
    card = _routine_card(client)
    assert "Each day" in card and "Wednesday" in card and "adjusted" not in card

    # Wednesday off, and a long Sunday morning.
    form = _settings_form(client)
    for d in range(7):
        windows = {2: [], 6: [_w("Long", "6:30", "11:30")]}.get(d, s.windows(d))
        _rows(form, f"rt_day_{d}", windows)
        form[f"rt_day_{d}_shown"] = "1"
    client.post("/settings", data=form)
    s = store.settings()
    assert s.windows(2) == [] and s.windows(6) == [_w("Long", "6:30", "11:30")]
    assert s.windows(0) == usual.weekdays and s.windows(5) == usual.weekends
    schedule = store.schedule(date(2027, 1, 11))
    assert not [p for p in schedule.placements if p.day == 2]
    assert all(p.window == "Long" for p in schedule.placements if p.day == 6)

    # Back to weekdays and weekends: each group takes its first day, and the days that differ stay.
    form = _settings_form(client)
    form["rt_mode"] = "groups"
    for d in range(7):
        _rows(form, f"rt_day_{d}", s.windows(d))
        form[f"rt_day_{d}_shown"] = "1"
    client.post("/settings", data=form)
    s = store.settings()
    assert s.routine.mode is WindowMode.GROUPS
    assert s.routine.weekdays == usual.weekdays and s.routine.weekends == usual.weekends
    assert set(s.routine.days) == {2, 6}


def test_overlapping_windows_are_refused_in_settings(client):
    from test_app import _settings_form

    sign_in(client)
    form = _settings_form(client)
    form.update({"rt_wd_1_start": "7:00"})  # midday from 7:00 runs into the morning
    r = client.post("/settings", data=form)
    assert "Weekdays: Morning and Midday overlap." in r.text and "Saved." not in r.text
    assert client.app.state.store.settings().routine == default_routine()


# The store: rows saved with three slots move to training windows once


SLOT_WINDOWS = {"Morning": "am", "Midday": "mid", "Evening": "pm"}
OLD_TIMES = {"am": ("05:30", "08:00"), "mid": ("11:30", "13:00"), "pm": ("18:00", "21:00")}


def _old_store(path):
    """A database as the slot version left it: settings with slots and slot times, a week's edits and its solve."""
    store = Store(path)
    week = season(Settings())[6]
    schedule = plan_week(Settings(), week)
    store.save_schedule(schedule)
    row = json.loads(store.db.execute("select json from schedules").fetchone()[0])
    for p in row["placements"]:
        p["slot"] = SLOT_WINDOWS[p.pop("window")]
        for key in ("start", "was_window", "was_start"):
            p.pop(key, None)
    row["placements"][0]["was_slot"] = "pm"
    row["placements"][0]["was_day"] = 4
    row["fixed"] = [
        {"day": 3, "slot": "pm", "kind": "activity", "label": "Hockey game", "minutes": 75, "intensity": "hard"},
        {"day": 6, "slot": "am", "kind": "blocked", "label": "Blocked", "minutes": 0},
    ]
    day = {s: {"minutes": 60, "pool": s == "am", "gym": True, "track": False} for s in ("am", "mid", "pm")}
    settings = {
        "race_name": "Old race",
        "slots": [day] * 7,
        "slot_times": {s: {"start": a, "end": b} for s, (a, b) in OLD_TIMES.items()},
        "activities": [
            {"id": "hockey-game", "name": "Hockey game", "intensity": "hard", "legs": True, "minutes": 75,
             "times": [{"weekday": 3, "slot": "pm"}]},
        ],
    }  # fmt: skip
    edits = {
        "activities": [{"activity": "hockey-game", "weekday": 5, "slot": "pm", "minutes": 60}],
        "blocked": [{"weekday": 6, "slot": "am"}],
        "changes": [
            {"rule": "missed", "kind": "retry", "reason": "It was missed.", "session": "run-1", "weekday": 4,
             "slot": "mid", "indoor": False},
            {"rule": "fatigue", "kind": "hours", "reason": "Deep fatigue.", "hours": 9.5},
        ],
        "keep": [{"session": "bike-1", "weekday": 2, "slot": "am", "indoor": True}],
    }  # fmt: skip
    with store.db:
        store.db.execute("update schedules set json = ?", (json.dumps(row),))
        store.db.execute("insert into settings (id, json) values (1, ?)", (json.dumps(settings),))
        store.db.execute(
            "insert into week_edits (week_start, json) values (?, ?)", (week.start.isoformat(), json.dumps(edits))
        )
    store.close()
    return week, schedule


def _stored_rows(path) -> list:
    store = Store(path)
    try:
        return [
            store.db.execute(f"select week_start, json from {table}").fetchall() if table != "settings"
            else store.db.execute("select json from settings").fetchall()
            for table in ("settings", "week_edits", "schedules")
        ]  # fmt: skip
    finally:
        store.close()


def test_a_store_saved_with_slots_moves_to_windows_once_with_its_slot_times(tmp_path):
    path = tmp_path / "old.db"
    week, solved = _old_store(path)
    store = Store(path)
    raw = json.loads(store.db.execute("select json from settings").fetchone()[0])
    assert "slots" not in raw and "slot_times" not in raw and "routine" in raw
    s = store.settings()
    # Each slot became a window named after it, at the slot time the athlete had, as long as its free time.
    assert [(w.name, str(w)) for w in s.windows(0)] == [
        ("Morning", "5:30–6:30"),
        ("Midday", "11:30–12:30"),
        ("Evening", "18:00–19:00"),
    ]
    assert format_ranges(s.facilities[Facility.POOL].weekdays) == "5:30–8:00"
    assert s.activity("hockey-game").times[0].start == time(18)

    edits = store.edits(week.start)
    (game,) = edits.activities
    assert (game.weekday, game.start, game.minutes) == (5, time(18), 60)
    (blocked,) = edits.blocked
    assert (blocked.weekday, blocked.start, blocked.end) == (6, time(5, 30), time(8))
    retry, hours = edits.changes
    assert (retry.weekday, retry.window, retry.start, retry.indoor) == (4, "Midday", time(11, 30), False)
    assert hours.window is None and hours.start is None and hours.hours == 9.5
    (keep,) = edits.keep
    assert (keep.weekday, keep.window, keep.start, keep.indoor) == (2, "Morning", time(5, 30), True)

    schedule = store.schedule(week.start)
    starts = {"Morning": time(5, 30), "Midday": time(11, 30), "Evening": time(18)}
    assert [(p.session.id, p.day, p.window) for p in schedule.placements] == [
        (p.session.id, p.day, p.window) for p in solved.placements
    ]
    assert all(p.start == starts[p.window] for p in schedule.placements)
    first = schedule.placements[0]
    assert (first.was_day, first.was_window, first.was_start) == (4, "Evening", time(18))
    hockey, blocked_event = schedule.fixed
    assert (hockey.day, hockey.start, hockey.minutes, hockey.hard) == (3, time(18), 75, True)
    # Blocked time held the whole slot.
    assert (blocked_event.start, blocked_event.minutes) == (time(5, 30), 150)
    store.close()

    # Opened again, nothing changes: the rows were converted once.
    before = _stored_rows(path)
    assert _stored_rows(path) == before


# The pattern a page shows, and the windows each pattern fills in (setup step 4).
PATTERN_TIMES = {
    "work": "Weekdays 5:45–8:30, 17:30–21:00 · weekends 7:00–12:00, 16:00–20:00",
    "mornings": "Weekdays 5:45–8:30 · weekends 7:00–12:00",
    "lunch": "Weekdays 11:30–13:30, 17:30–21:00 · weekends 7:00–12:00, 16:00–20:00",
    "own": "Weekdays no windows · weekends no windows",
}


def shown_pattern(client: TestClient) -> str:
    """The pattern step 4 shows picked."""
    return re.search(r'name="rt_pattern" value="(\w+)" checked', client.get("/setup/4").text).group(1)


def pattern_form(key: str, was: str, **times: str) -> dict:
    """Step 4 as posted: ``times`` like ``wd_0="6:00-7:30"`` replace the pattern's own times in its rows."""
    from tri_planner.core.routine import PATTERNS

    _, _, weekdays, weekends = PATTERNS[key]
    data = {"rt": "1", "rt_pattern_was": was, "rt_pattern": key, "rt_wd_shown": "1", "rt_we_shown": "1"}
    for group, windows in (("wd", weekdays), ("we", weekends)):
        for i, w in enumerate(windows):
            start, end = times.get(f"{group}_{i}", f"{w.start:%-H:%M}-{w.end:%-H:%M}").split("-")
            data |= {f"rt_{group}_{i}_name": w.name, f"rt_{group}_{i}_start": start, f"rt_{group}_{i}_end": end}
    return data | {"max_sessions_per_day": "2"}


@pytest.mark.parametrize("start", ["work", "mornings", "lunch", "own"])
@pytest.mark.parametrize("key", ["work", "mornings", "lunch", "own"])
def test_with_the_script_the_times_on_screen_after_a_pattern_switch_are_saved(client, start, key):
    # The page is drawn with `start`; the script fills in `key`'s times and moves rt_pattern_was with it.
    if start != "work":
        client.post("/setup/4", data=pattern_form(start, "work"))
        client.post("/setup/4", data=pattern_form(start, start))
    assert shown_pattern(client) == start
    r = client.post("/setup/4", data=pattern_form(key, key), follow_redirects=False)
    assert r.headers["location"] == "/setup/5"
    assert PATTERN_TIMES[key] in client.get("/setup/summary").text
    assert shown_pattern(client) == key


@pytest.mark.parametrize("key", ["mornings", "lunch"])
def test_with_the_script_times_typed_over_a_new_pattern_are_saved(client, key):
    typed = pattern_form(key, key, wd_0="6:00-7:30", we_0="7:00-10:00")
    r = client.post("/setup/4", data=typed, follow_redirects=False)
    assert r.headers["location"] == "/setup/5"
    summary = client.get("/setup/summary").text
    assert "Weekdays 6:00–7:30" in summary and "weekends 7:00–10:00" in summary
    page = client.get("/setup/4").text
    assert 'name="rt_pattern" value="own" checked' in page and 'name="rt_wd_0_start" value="6:00"' in page


def test_with_the_script_my_own_times_with_one_new_window_saves_just_that_window(client):
    data = pattern_form("own", "own") | {
        **{"rt_new_group": "wd", "rt_new_name": "", "rt_new_start": "6:00", "rt_new_end": "7:00"},
    }
    r = client.post("/setup/4", data=data, follow_redirects=False)
    assert r.headers["location"] == "/setup/5"
    assert "Weekdays 6:00–7:00 · weekends no windows" in client.get("/setup/summary").text


@pytest.mark.parametrize("key", ["mornings", "lunch", "own"])
def test_without_the_script_a_new_pattern_stays_on_step_4_with_its_times(client, key):
    # The page was drawn with Before and after work, so the posted times are that pattern's.
    r = client.post("/setup/4", data={**pattern_form("work", "work"), "rt_pattern": key}, follow_redirects=False)
    assert r.headers["location"] == "/setup/4"
    assert shown_pattern(client) == key
    assert PATTERN_TIMES[key] in client.get("/setup/summary").text
    # Times typed over the pattern now shown are the ones kept, and Next moves on.
    if key != "own":
        typed = pattern_form(key, key, wd_0="6:00-7:30")
        r = client.post("/setup/4", data=typed, follow_redirects=False)
        assert r.headers["location"] == "/setup/5"
        assert "Weekdays 6:00–7:30" in client.get("/setup/summary").text
    # Back with a new pattern goes back, keeping the pattern's times.
    r = client.post("/setup/4", data={**pattern_form("mornings", "own"), "go": "back"}, follow_redirects=False)
    assert r.headers["location"] == "/setup/3"
    assert PATTERN_TIMES["mornings"] in client.get("/setup/summary").text


def _chromium(playwright):
    import os

    try:
        return playwright.chromium.launch(executable_path=os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None)
    except Exception as e:  # noqa: BLE001 - no browser on this machine
        pytest.skip(f"no Chromium: {str(e).splitlines()[0]}")


@pytest.mark.parametrize("key", ["mornings", "lunch", "own", "work"])
def test_in_the_browser_a_pattern_switch_then_typed_times_are_saved(tmp_path, key):
    """The setup's script: pick a pattern, type over its times, press Next; the typed times are saved."""
    import socket
    import threading

    import uvicorn
    from playwright.sync_api import sync_playwright

    app = create_app(tmp_path / "t.db", today=lambda: TODAY, run_jobs=False, geocode=lambda name: None)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = _chromium(p)
            page = browser.new_page()
            base = f"http://127.0.0.1:{port}"
            page.goto(f"{base}/setup/4")
            if key == "work":  # away and back again
                page.locator('label.pattern:has(input[value="mornings"])').click()
            page.locator(f'label.pattern:has(input[value="{key}"])').click()
            if key == "own":
                page.locator("details.add-window summary").click()
                page.fill('input[name="rt_new_start"]', "6:15")
                page.fill('input[name="rt_new_end"]', "7:15")
                expected = "Weekdays 6:15–7:15 · weekends no windows"
            else:
                page.fill('input[name="rt_wd_0_start"]', "6:00")
                page.fill('input[name="rt_wd_0_end"]', "7:30")
                page.fill('input[name="rt_we_0_end"]', "10:00")
                expected = "Weekdays 6:00–7:30"
            page.locator('footer button[value="next"]').click()
            page.wait_for_url(f"{base}/setup/5")
            page.goto(f"{base}/setup/summary")
            assert expected in page.content()
            if key != "own":
                assert "weekends 7:00–10:00" in page.content()
            browser.close()
    finally:
        server.should_exit = True
        thread.join()


def test_the_summary_keeps_each_activitys_name_and_gives_its_usual_times():
    from tri_planner.core.settings import ActivityIntensity, ActivityTime, OtherActivity
    from tri_planner.web.setup import summary_lines

    s = Settings(
        activities=[
            OtherActivity(
                name="Hockey", intensity=ActivityIntensity.HARD, times=[ActivityTime(weekday=1, start=time(20, 30))]
            ),
            OtherActivity(name="Hockey (second game)", intensity=ActivityIntensity.HARD),
        ]
    )
    (line,) = [text for _, title, text in summary_lines(s, TODAY) if title == "Other activities"]
    assert line == "Hockey (hard, Tue 20:30) · Hockey (second game) (hard)"


def test_the_split_shown_is_the_one_the_plan_starts_with():
    """A plan long enough for a Base shows Base's split; a 10-week sprint plan starts in Build and shows Build's."""

    assert first_split(Settings()) == (SplitGroup.BASE, "Base")
    short = Settings(race_type="sprint", plan_start=date(2027, 3, 1), race_date=date(2027, 5, 9))
    assert season(short)[0].phase.value == "Build"
    assert first_split(short) == (SplitGroup.BUILD, "Build")


@pytest.mark.parametrize(
    ("step", "change", "field", "message"),
    [
        (3, {"strength_sessions": "1.5"}, "strength_sessions", "Strength sessions: a whole number from 0 to 6."),
        (3, {"strength_sessions": "99"}, "strength_sessions", "Strength sessions: a whole number from 0 to 6."),
        (3, {"strength_sessions": "-1"}, "strength_sessions", "Strength sessions: a whole number from 0 to 6."),
        (2, {"min_hours": "0", "max_hours": "0"}, "min_hours", "Hours a week: 3 to 30 h."),
        (2, {"min_hours": "-1", "max_hours": "0"}, "min_hours", "Hours a week: 3 to 30 h."),
        (2, {"min_hours": "x"}, "min_hours", "Hours a week: 3 to 30 h."),
        (2, {"plan_start": "soon"}, "plan_start", "Training start: write a date, for example 2027-06-13."),
        (1, {"race_date": "June"}, "race_date", "Race date: write a date, for example 2027-06-13."),
        (1, {"race_type": "custom", "custom_swim_km": "far"}, "custom_swim_km", "Swim distance: a number of km."),
        (7, {"body_weight": "0"}, "body_weight", "Body weight: 20 to 300 kg."),
        (7, {"body_weight": "500"}, "body_weight", "Body weight: 20 to 300 kg."),
        (6, {"act_new_minutes": "5"}, "act_new_minutes", "Usual length: a whole number from 15 to 600 min."),
    ],
)
def test_a_refused_answer_is_in_the_apps_words_next_to_its_field(client, step, change, field, message):
    # Never Python's or Pydantic's words ("invalid literal for int()", "Input should be ..."): the field, and the
    # range it takes.
    r = client.post(f"/setup/{step}", data={**STEPS[step], **change})
    assert r.status_code == 400
    assert "Input should" not in r.text and "invalid literal" not in r.text and "isoformat" not in r.text
    error = re.search(r'<span class="error" id="form-error">.*?</i>(.*?)</span>', r.text)
    assert error and error.group(1).replace("&#39;", "'") == message
    assert re.search(rf'name="{field}"[^>]*aria-invalid="true"|aria-invalid="true"[^>]*name="{field}"', r.text)


def test_an_activity_can_count_as_a_sport_in_step_6(client):
    data = {
        **STEPS[6],
        "act_new_name": "Club ride",
        "act_new_sport": "bike",
        "act_new_day": "5",
        "act_new_start": "6:00",
    }
    client.post("/setup/6", data={**data, "go": "stay"})
    page = client.get("/setup/6").text
    assert 'name="act_0_sport" value="bike" checked' in page and "Counts as" in page
    assert "badge-sport s-bike" in page
    # Setup's hint says what counting means, without Settings' long-session line.
    assert "other rides fit around it." in page and "counts as the long ride" not in page
    # Nothing, as before, when the athlete leaves it.
    client.post(
        "/setup/6", data={"act_0_intensity": "hard", "act_0_day": "5", "act_0_start": "6:00", "act_0_sport": ""}
    )
    assert 'name="act_0_sport" value="" checked' in client.get("/setup/6").text
