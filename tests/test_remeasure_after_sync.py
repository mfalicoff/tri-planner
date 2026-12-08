"""A sync that brings history while the plan is new measures the starting fitness again and re-plans
(service.remeasure_after_sync, run by every sync through service.adapt_after_sync). Synthetic data only."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from test_garmin import KEY, FakeGarmin, activity, box
from test_setup import NEW_PASSWORD, STEPS, walk

from tri_planner import garmin
from tri_planner.app import create_app
from tri_planner.geocoding import Place
from tri_planner.plan import season
from tri_planner.service import remeasure_after_sync
from tri_planner.store import Store

SETUP_DAY = date(2026, 11, 25)  # a Wednesday: the plan starts next Monday
MONDAY = date(2026, 11, 30)  # the plan's first Monday
# A late start: 12 weeks before the race, with a range well above the athlete's recent training.
STEPS_LATE = {
    **STEPS,
    1: {**STEPS[1], "race_date": "2027-02-21"},
    2: {"plan_start": MONDAY.isoformat(), "min_hours": "10", "max_hours": "14"},
}


def history(first_sync: date) -> list[dict]:
    """Eight weeks before ``first_sync`` of about 4 h a week: a swim, two rides and a run."""
    out = []
    for w in range(1, 9):
        monday = first_sync - timedelta(weeks=w)
        for i, (key, day, minutes) in enumerate(
            (("lap_swimming", 1, 45), ("road_biking", 3, 75), ("running", 5, 60), ("road_biking", 6, 60))
        ):
            out.append(activity(w * 10 + i, key, monday + timedelta(days=day), duration=minutes * 60.0))
    return out


@pytest.fixture
def clock():
    return [SETUP_DAY]


@pytest.fixture
def client(tmp_path, clock):
    app = create_app(
        tmp_path / "t.db",
        today=lambda: clock[0],
        geocode=lambda name: Place(latitude=44.6, longitude=-79.4, timezone="America/Toronto"),
        forecast_fetch=lambda *a, **k: None,
    )
    with TestClient(app) as c:
        c.app.state.auth.failure_delay = 0
        yield c


def set_up(client: TestClient) -> Store:
    """The setup with no data source: the plan is made without any measured training."""
    walk(client, STEPS_LATE)
    r = client.post(
        "/setup/summary", data={"password": NEW_PASSWORD, "password_again": NEW_PASSWORD}, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    store = client.app.state.store
    assert store.settings().starting_volume is None
    return store


def first_sync(store: Store, clock, fake: FakeGarmin) -> None:
    garmin.save_key(store, box(), KEY)
    garmin.sync_job(store, box, lambda key: fake, lambda: clock[0]).run()


def tri_minutes(store: Store, monday: date) -> int:
    schedule = store.schedule(monday)
    assert schedule is not None
    return sum(p.minutes for p in schedule.placements if p.session.sport.value in ("swim", "bike", "run"))


@pytest.mark.parametrize("day", [SETUP_DAY, MONDAY, MONDAY + timedelta(days=4)], ids=["before", "monday", "friday"])
def test_a_first_sync_with_history_measures_the_start_and_re_plans(client, clock, day):
    store = set_up(client)
    unmeasured = season(store.settings())
    assert unmeasured[0].hours == 10  # the low end of the range: nothing measured
    client.get(f"/week/{MONDAY.isoformat()}")  # the first week is solved
    before = tri_minutes(store, MONDAY)

    clock[0] = day
    first_sync(store, clock, FakeGarmin(history(day)))

    settings = store.settings()
    volume = settings.starting_volume
    assert volume is not None and volume.before == MONDAY
    # About 4 h of swim, bike and run, plus the hockey game from the setup at its weight.
    assert 4 <= volume.hours <= 6 and volume.other_hours > 0 and volume.run_hours
    weeks = season(settings)
    assert weeks[0].hours < unmeasured[0].hours
    # The stored first week was solved again from the measured start.
    assert tri_minutes(store, MONDAY) < before
    assert "Measured from your synced training" in client.get("/settings").text
    assert "The plan starts from your recent training" in client.get("/season").text


def test_mid_season_the_plan_keeps_the_figure_it_was_made_from(client, clock):
    store = set_up(client)
    clock[0] = MONDAY + timedelta(days=7)  # the second week
    first_sync(store, clock, FakeGarmin(history(clock[0])))
    assert store.settings().starting_volume is None


def test_the_override_wins_the_figure_is_stored_but_the_weeks_dont_change(client, clock):
    store = set_up(client)
    store.save_settings(store.settings().model_copy(update={"starting_hours_override": 9}))
    clock[0] = MONDAY
    client.get(f"/week/{MONDAY.isoformat()}")
    weeks, solved = season(store.settings()), store.schedule(MONDAY)

    first_sync(store, clock, FakeGarmin(history(MONDAY)))

    settings = store.settings()
    assert settings.starting_volume is not None and settings.starting_hours_override == 9
    assert season(settings) == weeks
    assert store.schedule(MONDAY) == solved


def test_a_sync_that_changes_nothing_doesnt_re_plan(client, clock, monkeypatch):
    store = set_up(client)
    clock[0] = MONDAY
    first_sync(store, clock, FakeGarmin(history(MONDAY)))
    measured = store.settings().starting_volume
    assert measured is not None

    import tri_planner.service as service

    replans = []
    monkeypatch.setattr(service, "after_settings_change", lambda *a: replans.append(a))
    assert not remeasure_after_sync(store, MONDAY + timedelta(days=1))
    assert replans == [] and store.settings().starting_volume == measured


def test_too_little_history_measures_nothing(client, clock):
    store = set_up(client)
    clock[0] = MONDAY
    first_sync(store, clock, FakeGarmin(history(MONDAY)[:8]))  # two weeks
    assert store.settings().starting_volume is None


def test_nothing_happens_before_the_setup(tmp_path):
    store = Store(tmp_path / "t.db")
    assert not remeasure_after_sync(store, MONDAY)
    assert not store.has_settings()
