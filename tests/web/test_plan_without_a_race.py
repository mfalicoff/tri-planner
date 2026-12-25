"""A plan that ends without a race (a running plan for a habit or a time) keeps its last day where a race's date
is, so what reads that date asks first whether a race is there (`races.has_race`): the race-day plan and its
forecast, the countdown's link, Today after the plan, the intensity split, a race on the way and the next season.
Synthetic data only."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Location, RaceCourse, RunPlan, Settings, TuneUpRace
from tri_planner.planning import running, tune_ups
from tri_planner.planning.races import has_race
from tri_planner.replanning import plan_changes, service
from tri_planner.sources import race_forecast
from tri_planner.web.app import create_app

START = date(2027, 2, 1)
LAST = START + timedelta(weeks=8, days=-1)  # a Sunday
DAY = [START]


def habit(**more) -> Settings:
    """A first 10 km without a race: it ends with a time trial on its last day."""
    plan = RunPlan(template="5k-10k", distance_km=10.0)
    settings = running.settings_for(Settings(timezone="UTC"), plan, START, LAST, name="Invented 10K")
    return settings.model_copy(update=more)


@pytest.fixture
def client(tmp_path, one_worker):
    one_worker(0)
    DAY[0] = START
    app = create_app(tmp_path / "habit.db", today=lambda: DAY[0])
    with TestClient(app) as c:
        plan_changes.start_plan(c.app.state.store, habit(), START, later=lambda *call: None)
        yield sign_in(c)


def test_the_plan_has_no_race():
    assert not has_race(habit()) and has_race(Settings())


def test_there_is_no_race_day_plan_or_forecast(client):
    DAY[0] = LAST - timedelta(days=3)  # where a race's plan would be open
    assert client.get("/race").status_code == 404
    season, today = client.get("/season"), client.get("/today")
    assert season.status_code == today.status_code == 200
    assert "Race-day plan" not in season.text and "Race-day plan" not in today.text
    assert '%">End</span>' in season.text and '%">Race</span>' not in season.text
    # A triathlon's is linked from the same days.
    there = Location(name="Invented", latitude=1.0, longitude=1.0)
    with_place = habit(course=RaceCourse(place=there))
    assert not race_forecast._wanted(with_place, DAY[0])
    assert race_forecast._wanted(Settings(race_date=LAST, course=RaceCourse(place=there)), DAY[0])


def test_today_after_the_plan_says_it_ended_not_that_a_race_was(client):
    DAY[0] = LAST + timedelta(days=9)
    page = client.get("/today")
    assert page.status_code == 200
    assert f"The plan ended on {LAST.strftime('%B')} {LAST.day}." in page.text
    assert "the race" not in page.text and "next race" not in page.text


def test_a_later_last_day_starts_no_new_season(client):
    store = client.app.state.store
    old = store.settings()
    later = old.model_copy(update={"race_date": LAST + timedelta(weeks=2)})
    new, finished = service.next_season(store, old, later, LAST + timedelta(days=9))
    assert new == later and finished is None


def test_a_race_on_the_way_left_out_names_the_plans_last_day_not_a_race():
    after = TuneUpRace(name="Invented 5K", day=LAST + timedelta(days=6), type="sprint")
    in_last_week = TuneUpRace(name="Invented 5K", day=LAST - timedelta(days=2), type="sprint")
    settings = habit()
    assert tune_ups.left_out(settings, after) == "Not planned: it's after your plan's last day."
    assert tune_ups.left_out(settings, in_last_week) == "Not planned: it's in your plan's last week."
    # A plan with a race still names the race.
    tri = Settings()
    late = TuneUpRace(name="Later", day=tri.race_date + timedelta(days=7), type="sprint")
    assert tri.race_name in tune_ups.left_out(tri, late)
