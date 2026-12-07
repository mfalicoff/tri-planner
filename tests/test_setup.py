"""First-run setup, opening hours and slot times. Synthetic data only."""

from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from signin import PASSWORD, sign_in

from tri_planner.app import create_app
from tri_planner.geocoding import Place
from tri_planner.settings import (
    Facility,
    Settings,
    SlotName,
    SlotSettings,
    default_slots,
    format_ranges,
    parse_ranges,
)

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
        **{f"rt_wd_{s}": m for s, m in (("am", "90"), ("mid", "45"), ("pm", "90"))},
        **{f"rt_we_{s}": m for s, m in (("am", "240"), ("mid", "120"), ("pm", "60"))},
        **{"rt_new_day": "4", "rt_new_am": "60", "rt_new_mid": "0", "rt_new_pm": "0"},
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
    7: {"place": "Springfield", "distance_unit": "km", "temperature_unit": "c", "week_start": "monday"},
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


def test_completing_the_setup_saves_sets_the_password_and_lands_on_today(client):
    walk(client)
    store = client.app.state.store
    assert not store.has_settings(), "nothing is saved before Create my plan"
    summary = client.get("/setup/summary").text
    for line in (
        "70.3, Lakeshore 70.3, Sunday June 13, 2027 · goal 5:45",
        "Monday November 30 · 10–15 h a week · 28 weeks",
        "Weaker: swim and bike · 3 full-body strength sessions",
        "Weekdays 90 / 45 / 90 min · weekends 240 / 120 / 60 · Friday short",
        "Pool, gym · trainer at home",
        "Hockey game (hard, Tue)",
        "Springfield · km, °C · weeks start Monday",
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
    assert [c.minutes for c in s.slots[0].values()] == [90, 45, 90]
    assert [c.minutes for c in s.slots[4].values()] == [60, 0, 0]
    assert [c.minutes for c in s.slots[6].values()] == [240, 120, 60]
    assert not s.facilities[Facility.TRACK].used and s.home_trainer and not s.home_treadmill
    (hockey,) = s.activities
    assert hockey.times[0].weekday == 1 and hockey.times[0].start == time(19, 30)
    assert hockey.times[0].slot is SlotName.PM and hockey.hard and hockey.legs
    assert s.location.name == "Springfield" and s.timezone == "America/Toronto"
    # The season is solved and the browser is signed in: / is Today, and Week the current week.
    assert store.schedule(date(2026, 11, 30)) is not None
    assert client.get("/", follow_redirects=False).headers["location"] == "/today"
    assert client.get("/today").status_code == 200
    assert client.get("/week", follow_redirects=False).headers["location"] == "/week/2026-11-30"
    assert client.get("/week/2026-11-30").status_code == 200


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
    unchanged = ("race_name", "race_date", "plan_start", "min_hours", "slots", "activities", "facilities")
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
    r = client.post("/setup/6", data={**STEPS[6], "go": "stay"}, follow_redirects=False)
    assert r.headers["location"] == "/setup/6"
    page = client.get("/setup/6").text
    assert "Hockey game" in page and "Tue 19:30" in page
    r = client.post("/setup/6", data={"act_0_intensity": "hard", "remove": "0"}, follow_redirects=False)
    assert r.headers["location"] == "/setup/6"
    assert "Hockey game" not in client.get("/setup/6").text


def test_changing_distance_moves_hours_left_at_the_suggestion(client):
    client.post("/setup/1", data={**STEPS[1], "race_type": "ironman"})
    assert 'name="min_hours" value="14"' in client.get("/setup/2").text


# Opening hours and slot times


def test_hours_parse_and_print():
    assert format_ranges(parse_ranges("6-8:30, 11:30 to 13:30")) == "6:00–8:30, 11:30–13:30"
    assert format_ranges(parse_ranges("11:30–13:30, 6:00–8:30, 8:00-9")) == "6:00–9:00, 11:30–13:30"
    assert parse_ranges("") == [] and parse_ranges("Closed") == [] and format_ranges([]) == "Closed"
    with pytest.raises(ValueError):
        parse_ranges("6:00")


def test_opening_hours_set_what_each_slot_has_open():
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
    am, mid = s.slots[0][SlotName.AM], s.slots[0][SlotName.MID]
    assert am.pool and not mid.pool
    # 15 minutes inside the morning and 20 inside midday: under half an hour, so neither.
    assert not am.gym and not mid.gym
    assert not s.slots[5][SlotName.AM].pool


def test_the_default_hours_keep_the_default_week():
    s = Settings()
    assert s.slots == default_slots()


def test_settings_saved_before_opening_hours_get_hours_from_their_slots():
    old = [{slot.value: SlotSettings(minutes=60, pool=slot is SlotName.AM).model_dump() for slot in SlotName}] * 7
    s = Settings.model_validate({"slots": old})
    assert format_ranges(s.facilities[Facility.POOL].weekdays) == "6:00–9:00"
    assert s.slots[2][SlotName.AM].pool and not s.slots[2][SlotName.PM].pool
    assert not s.facilities[Facility.GYM].used


def test_a_clock_time_falls_in_its_slot_or_the_nearest():
    s = Settings()
    assert s.slot_at(time(19, 30)) is SlotName.PM
    assert s.slot_at(time(10, 15)) is SlotName.MID
    assert s.slot_at(time(5)) is SlotName.AM


def test_settings_facilities_table_edits_hours(client):
    sign_in(client)
    page = client.get("/settings").text
    section = page.split('id="facilities"')[1].split("</section>")[0]
    assert "6:00–8:30, 11:30–13:30" in section and "5:30–22:00" in section
    assert 'href="/settings?edit=pool#facilities"' in section
    section = client.get("/settings?edit=track").text.split('id="facilities"')[1].split("</section>")[0]
    assert 'name="fac_track_weekdays" value="17:00–21:00"' in section


def test_settings_saves_the_routine_by_group_with_single_days_and_slot_times(client):
    from test_app import _settings_form

    sign_in(client)
    form = _settings_form(client)
    for key in [k for k in form if k.startswith("rt_day_")]:
        del form[key]
    form.update({"rt_wd_am": "80", "rt_new_day": "2", "rt_new_am": "30", "st_pm_start": "16:30", "st_pm_end": "21:00"})
    r = client.post("/settings", data=form)
    assert "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.slots[0][SlotName.AM].minutes == 80 and s.slots[2][SlotName.AM].minutes == 30
    # An empty field next to the new day keeps its group's minutes.
    assert s.slots[2][SlotName.PM].minutes == s.slots[0][SlotName.PM].minutes
    assert str(s.slot_times[SlotName.PM]) == "16:30–21:00"
    page = client.get("/settings").text.split('id="routine"')[1].split("</section>")[0]
    assert "Wednesday" in page and "adjusted" in page and "16:30–21:00" in page
