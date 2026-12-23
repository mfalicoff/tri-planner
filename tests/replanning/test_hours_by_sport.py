"""The Season chart's hours by sport (`service.planned_by_sport`, `service.done_by_sport_by_week`): planned from the
solved week (a brick as its ride and its run, an other activity that counts as a sport in it), done from synced
activities, logs by hand and links, strength apart from the weekly hours. Synthetic data only; no test reads the
machine's clock."""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.planning.workouts import brick_run
from tri_planner.replanning.service import done_by_sport_by_week, done_minutes_by_week, planned_by_sport
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app

START = date(2027, 1, 4)  # a Monday, the plan's first day
MONDAY = START + timedelta(weeks=1)


def session(id: str, sport: Sport, minutes: int) -> Session:
    return Session(id, sport, f"{sport.value} {id}", minutes, Intensity.EASY)


def placed(s: Session, day: int, hour: int) -> Placement:
    return Placement(s, day, "Morning", time(hour), s.minutes, indoor=False, shortened=False)


def schedule() -> Schedule:
    sessions = [
        placed(session("swim", Sport.SWIM, 45), 0, 6),
        placed(session("ride", Sport.BIKE, 60), 1, 6),
        placed(session("run", Sport.RUN, 40), 2, 6),
        placed(session("brick", Sport.BRICK, 100), 5, 7),
        placed(session("gym", Sport.STRENGTH, 50), 3, 18),
    ]
    club_ride = FixedEvent(6, time(8), 120, FixedKind.ACTIVITY, "Club ride", sport="bike")
    hockey = FixedEvent(4, time(20), 75, FixedKind.ACTIVITY, "Hockey")
    return Schedule(MONDAY, sessions, [club_ride, hockey], [], [], 0, True)


def activity(sport: str, day: int, minutes: float, *, type_key=None, sid=None) -> Activity:
    start = datetime.combine(MONDAY + timedelta(days=day), time(12), tzinfo=UTC)
    return Activity(
        "test", sid or f"{sport}-{day}", sport, type_key or sport, None, start, minutes * 60, utc_offset_min=0
    )


@pytest.fixture
def store(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(plan_start=START, race_date=START + timedelta(weeks=20), timezone="UTC"))
    store.save_schedule(schedule())
    return store


def test_planned_by_sport_splits_a_brick_and_counts_an_activity_marked_as_a_sport():
    planned = planned_by_sport(schedule())
    run_off_the_bike = brick_run(100)
    assert planned == {
        "swim": 45,
        "bike": 60 + 100 - run_off_the_bike + 120,  # the club ride counts as riding; hockey doesn't count
        "run": 40 + run_off_the_bike,
        "strength": 50,
    }
    # Swim, bike and run are the weekly hours the plan counts; strength isn't.
    assert planned["swim"] + planned["bike"] + planned["run"] == schedule().planned_minutes


def test_done_by_sport_counts_synced_logged_and_linked_training(store):
    store.save_activity(activity("swim", 0, 40))
    store.save_activity(activity("bike", 1, 55))
    store.save_activity(activity("strength", 3, 45))
    store.save_activity(activity("other", 4, 70, type_key="ice_hockey"))  # an other activity: not counted
    store.save_activity(activity("bike", 6, 115, sid="club"))  # the club ride, synced: a ride
    # The run was logged by hand.
    run_start = datetime.combine(MONDAY + timedelta(days=2), time(6), tzinfo=UTC)
    store.save_log(SessionLog(MONDAY, "run", "run", "run run", run_start, "done", 35, 5, run_start))
    # Rowing linked to the brick counts as the brick, its ride and its run.
    row = activity("other", 5, 100, type_key="indoor_rowing", sid="row")
    store.save_activity(row)
    store.link(row, MONDAY, "brick", now=datetime.combine(MONDAY + timedelta(days=6), time(20), tzinfo=UTC))
    done = done_by_sport_by_week(store)[MONDAY]
    run_off_the_bike = brick_run(100)
    assert done == pytest.approx(
        {"swim": 40, "bike": 55 + 115 + 100 - run_off_the_bike, "run": 35 + run_off_the_bike, "strength": 45}
    )
    # The weekly hours by sport add up to the week's done hours.
    weekly = done["swim"] + done["bike"] + done["run"]
    assert round(weekly) == done_minutes_by_week(store)[MONDAY]


def test_a_multisport_activity_is_a_ride_and_a_run_and_a_link_to_strength_counts_as_strength(store):
    store.save_activity(activity("bike", 5, 90, type_key="multi_sport", sid="multi"))
    yoga = activity("other", 3, 30, type_key="yoga", sid="yoga")
    store.save_activity(yoga)
    assert done_by_sport_by_week(store)[MONDAY].get("strength") is None  # yoga alone isn't training
    store.link(yoga, MONDAY, "gym", now=datetime.combine(MONDAY + timedelta(days=6), time(20), tzinfo=UTC))
    done = done_by_sport_by_week(store)[MONDAY]
    assert done == pytest.approx({"bike": 90 - brick_run(90), "run": brick_run(90), "strength": 30})


def test_the_season_page_draws_the_stacks_legend_and_table(tmp_path):
    db = tmp_path / "app.db"
    store = Store(db)
    store.save_settings(Settings(plan_start=START, race_date=START + timedelta(weeks=20), timezone="UTC"))
    store.save_activity(activity("swim", 0, 40))
    store.save_activity(activity("strength", 3, 45))
    today = MONDAY + timedelta(days=4)
    noon = datetime.combine(today, time(12), tzinfo=UTC)
    app = create_app(db, run_jobs=False, today=lambda: today, now=lambda: noon, geocode=lambda name: None)
    with TestClient(app) as c:
        sign_in(c)
        html = c.get("/season").text
    assert 'class="seg done s-swim"' in html and 'class="seg done s-strength"' in html
    assert 'class="seg ahead s-bike"' in html  # the weeks ahead, stacked in the lighter colours
    assert "Strength, not counted" in html and "isn't counted in them" in html
    assert "Hours by sport, week by week" in html
    assert "Done 40 min: swim 40 min; strength 45 min, not counted" in html
