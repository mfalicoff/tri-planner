from datetime import date

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6))
    with TestClient(app) as c:
        yield sign_in(c)


def test_home_opens_the_current_week(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/week/2027-01-04"
    r = client.get("/week/2027-01-04")
    assert r.status_code == 200 and "Week 5: Base" in r.text


def test_pages_load(client):
    for path in ("/season", "/settings", "/week/2026-12-07", "/week/2027-06-14"):
        assert client.get(path).status_code == 200, path


def test_unknown_week_is_404(client):
    assert client.get("/week/2030-01-07").status_code == 404


def test_adding_removing_and_restoring_other_activities(client):
    r = client.get("/week/2027-01-11")
    assert "Other activities this week" in r.text and "Tue evening · 75 min · moderate" in r.text
    assert "Go back to your usual week" not in r.text
    data = {"activity": "hockey-game", "weekday": "5", "slot": "pm", "minutes": "60"}
    r = client.post("/week/2027-01-11/activities/add", data=data)
    assert r.status_code == 200 and "Sat evening · 60 min · hard · added this week" in r.text
    assert "Go back to your usual week" in r.text
    # Occurrences are listed by day: Tuesday's practice is first.
    r = client.post("/week/2027-01-11/activities/0/remove")
    assert "Tue evening · removed this week" in r.text and "Restore" in r.text
    schedule = client.app.state.store.schedule(date(2027, 1, 11))
    assert not [f for f in schedule.fixed if (f.day, f.slot) == (1, "pm")]
    r = client.post(
        "/week/2027-01-11/activities/restore", data={"activity": "hockey-practice", "weekday": "1", "slot": "pm"}
    )
    assert "removed this week" not in r.text
    assert client.app.state.store.schedule(date(2027, 1, 11)).at(1, "pm").label == "Hockey practice"
    r = client.post("/week/2027-01-11/activities/reset")
    assert "added this week" not in r.text and "Go back to your usual week" not in r.text


def test_an_unknown_activity_is_refused(client):
    r = client.post("/week/2027-01-11/activities/add", data={"activity": "nope", "weekday": "5", "slot": "pm"})
    assert r.status_code == 400


def test_blocking_a_slot(client):
    r = client.post("/week/2027-01-11/blocked/add", data={"weekday": "6", "slot": "am"})
    assert r.status_code == 200 and "Sun morning" in r.text
    store = client.app.state.store
    schedule = store.schedule(date(2027, 1, 11))
    assert schedule.at(6, "am").label == "Blocked"


def _settings_form(client) -> dict:
    s = client.app.state.store.settings()
    form = {
        "race_name": "Test 70.3",
        "race_date": "2027-06-20",
        "plan_start": "2026-12-07",
        "min_hours": "11",
        "max_hours": "14",
        "max_sessions_per_day": "3",
        "strength_style": "one_upper",
        "outdoor_from": "5",
        "outdoor_to": "10",
    }
    for group, values in (("base", s.split_base), ("build", s.split_build), ("peak", s.split_peak)):
        for sport, v in zip(("swim", "bike", "run"), values, strict=True):
            form[f"split_{group}_{sport}"] = str(round(v * 100))
    for d in range(7):
        for slot, cfg in s.slots[d].items():
            p = f"slot_{d}_{slot.value}"
            form[f"{p}_minutes"] = str(cfg.minutes)
            for flag in ("pool", "gym", "track"):
                if getattr(cfg, flag):
                    form[f"{p}_{flag}"] = "on"
    for i, a in enumerate(s.activities):
        form.update({
            f"act_{i}_id": a.id, f"act_{i}_name": a.name, f"act_{i}_intensity": a.intensity.value,
            f"act_{i}_minutes": str(a.minutes),
        })  # fmt: skip
        if a.legs:
            form[f"act_{i}_legs"] = "on"
        for j, t in enumerate(a.times):
            form.update({f"act_{i}_time_{j}_weekday": str(t.weekday), f"act_{i}_time_{j}_slot": t.slot.value})
    form.update({f"pen_{k}": str(v) for k, v in s.penalties.model_dump().items()})
    form.update({f"wx_{k}": str(v) for k, v in s.weather.model_dump().items()})
    return form


def test_saving_settings_re_solves_the_season(client):
    form = _settings_form(client)
    form["act_0_time_0_remove"] = "on"  # the game's Thursday
    form.update({"act_0_newtime_weekday": "2", "act_0_newtime_slot": "pm"})
    r = client.post("/settings", data=form)
    assert r.status_code == 200 and "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.race_name == "Test 70.3" and s.max_hours == 14
    assert [(t.weekday, t.slot.value) for t in s.activities[0].times] == [(2, "pm")]
    schedule = client.app.state.store.schedule(date(2027, 1, 11))
    assert schedule.at(2, "pm").label == "Hockey game"


def test_adding_editing_and_deleting_activities_in_settings(client):
    r = client.get("/settings")
    assert "Other activities" in r.text and "Hockey game" in r.text and "Loads legs" in r.text
    form = _settings_form(client)
    form.update({"act_1_name": "Soccer", "act_1_intensity": "hard"})
    form.update({
        "act_new_name": "Climbing", "act_new_intensity": "easy", "act_new_minutes": "90",
        "act_new_newtime_weekday": "", "act_new_newtime_slot": "pm",
    })  # fmt: skip
    form["act_0_delete"] = "on"
    r = client.post("/settings", data=form)
    assert "Saved." in r.text and "No usual time: add it on the weeks you go" in r.text
    s = client.app.state.store.settings()
    assert [(a.name, a.intensity.value, a.legs, a.minutes) for a in s.activities] == [
        ("Soccer", "hard", True, 75),
        ("Climbing", "easy", False, 90),
    ]
    assert s.activities[0].id == "hockey-practice"  # renaming keeps week edits pointing at it
    climbing = s.activities[1].id
    r = client.post("/week/2027-01-11/activities/add", data={"activity": climbing, "weekday": "2", "slot": "pm"})
    assert "Climbing" in r.text and "Wed evening · 90 min · easy · added this week" in r.text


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
    form.update({"race_type": "olympic", "goal_time": "2:30", "min_hours": "12", "max_hours": "15"})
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
