from datetime import date

import pytest
from fastapi.testclient import TestClient

from tri_planner.app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6))
    with TestClient(app) as c:
        yield c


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


def test_adding_and_removing_hockey(client):
    r = client.post("/week/2027-01-11/hockey/add", data={"weekday": "5", "slot": "pm", "kind": "game", "minutes": "60"})
    assert r.status_code == 200 and "Sat evening: game, 60 min" in r.text
    assert "Changed for this week only" in r.text
    r = client.post("/week/2027-01-11/hockey/2/remove")
    assert "Sat evening: game" not in r.text
    r = client.post("/week/2027-01-11/hockey/reset")
    assert "Using the default hockey week" in r.text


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
    for i, h in enumerate(s.hockey):
        form.update({
            f"hockey_{i}_weekday": str(h.weekday), f"hockey_{i}_slot": h.slot.value,
            f"hockey_{i}_kind": h.kind.value, f"hockey_{i}_minutes": str(h.minutes),
        })  # fmt: skip
    form.update({f"pen_{k}": str(v) for k, v in s.penalties.model_dump().items()})
    form.update({f"wx_{k}": str(v) for k, v in s.weather.model_dump().items()})
    return form


def test_saving_settings_re_solves_the_season(client):
    form = _settings_form(client)
    form["hockey_0_remove"] = "on"
    form.update(
        {"hockey_new_weekday": "2", "hockey_new_slot": "pm", "hockey_new_kind": "game", "hockey_new_minutes": "60"}
    )
    r = client.post("/settings", data=form)
    assert r.status_code == 200 and "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.race_name == "Test 70.3" and s.max_hours == 14
    assert [(h.weekday, h.kind.value) for h in s.hockey] == [(3, "game"), (2, "game")]
    schedule = client.app.state.store.schedule(date(2027, 1, 11))
    assert schedule.at(2, "pm").kind.value == "game"


def test_a_bad_split_is_refused(client):
    form = _settings_form(client)
    form["split_base_swim"] = "50"
    r = client.post("/settings", data=form)
    assert "Not saved" in r.text and "100%" in r.text
    assert client.app.state.store.settings().race_name == "Half Ironman"


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
