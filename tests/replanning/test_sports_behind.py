"""The finished weeks a sport is judged on (`service.sport_weeks`, `service.sports_behind`). Synthetic data only."""

from datetime import UTC, date, datetime, time, timedelta

import pytest

from tri_planner.core.settings import BreakKind, Settings, TrainingBreak
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.planner import Choice, WeekEdits
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.planning.workouts import brick_run
from tri_planner.replanning.service import sport_weeks, sports_behind, week_at, week_sessions
from tri_planner.storage.store import Store

START = date(2027, 1, 4)  # a Monday, the plan's first day
MONDAYS = [START + timedelta(weeks=i) for i in range(1, 4)]
TODAY = START + timedelta(weeks=4, days=1)
PLAN = [
    ("swim", Sport.SWIM, 45, 0),
    ("ride", Sport.BIKE, 90, 1),
    ("run1", Sport.RUN, 40, 2),
    ("run2", Sport.RUN, 60, 4),
]


def settings(**changes) -> Settings:
    return Settings(plan_start=START, race_date=START + timedelta(weeks=20), timezone="UTC", **changes)


def week(monday: date, plan=PLAN) -> Schedule:
    placed = [
        Placement(Session(id, sport, id, minutes, Intensity.EASY), day, "Morning", time(6), minutes, False, False)
        for id, sport, minutes, day in plan
    ]
    return Schedule(monday, placed, [], [], [], 0, True)


@pytest.fixture
def store(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    store.save_settings(settings())
    for monday in MONDAYS:
        store.save_schedule(week(monday))
    return store


def do(store: Store, monday: date, *ids: str, source: str = "watch", plan=PLAN) -> None:
    for id, sport, minutes, day in plan:
        if id in ids:
            start = datetime.combine(monday + timedelta(days=day), time(6), tzinfo=UTC)
            kind = "multi_sport" if sport is Sport.BRICK else sport.value
            name = "bike" if sport is Sport.BRICK else sport.value
            store.save_activity(
                Activity(source, f"{monday}-{id}", name, kind, None, start, minutes * 60, utc_offset_min=0)
            )


def log(store: Store, monday: date, id: str, status: str) -> None:
    _, sport, minutes, day = next(p for p in PLAN if p[0] == id)
    start = datetime.combine(monday + timedelta(days=day), time(6), tzinfo=UTC)
    done = minutes if status == "done" else 0
    store.save_log(SessionLog(monday, id, sport.value, id, start, status, done, None, start))


def test_missed_runs_put_running_behind(store):
    do(store, START, "swim")  # tracked from the week before
    for monday in MONDAYS:
        do(store, monday, "swim", "ride", "run1")
    assert [w.monday for w in sport_weeks(store, TODAY)] == MONDAYS
    (found,) = sports_behind(store, TODAY)
    assert (found.sport, found.planned, found.done) == (Sport.RUN, 300, 120)


def test_without_any_data_it_says_nothing(store):
    assert sport_weeks(store, TODAY) == [] == sports_behind(store, TODAY)


def test_a_source_that_only_covers_strength_never_puts_a_sport_behind(store):
    for monday in [START, *MONDAYS]:
        start = datetime.combine(monday, time(18), tzinfo=UTC)
        store.save_activity(Activity("lifts", f"{monday}", "strength", "strength", None, start, 3000, utc_offset_min=0))
    assert sports_behind(store, TODAY) == []


def test_by_hand_only_what_was_logged_counts(store):
    for monday in MONDAYS:
        log(store, monday, "swim", "done")
    assert sports_behind(store, TODAY) == []  # nobody said the runs were missed
    for monday in MONDAYS:
        log(store, monday, "run1", "skipped")
        log(store, monday, "run2", "skipped")
    (found,) = sports_behind(store, TODAY)
    assert (found.sport, found.planned, found.done) == (Sport.RUN, 300, 0)


def test_a_week_tracked_only_in_part_is_left_out(store):
    do(store, MONDAYS[0], "ride")  # the first activity ever, on a Tuesday
    assert [w.monday for w in sport_weeks(store, TODAY)] == MONDAYS[1:]


def test_weeks_with_days_off_or_the_return_after_them_are_left_out(store):
    do(store, START, "swim")
    first = MONDAYS[1] + timedelta(days=1)
    off = TrainingBreak(id="b", kind=BreakKind.ILL, start=first, end=first + timedelta(days=3), through=first)
    store.save_settings(settings(breaks=[off]))
    assert [w.monday for w in sport_weeks(store, TODAY)] == [MONDAYS[0], MONDAYS[2]]


def test_a_brick_counts_as_its_ride_and_its_run(store):
    plan = [("brick", Sport.BRICK, 120, 5)]
    do(store, START, "swim")
    for monday in MONDAYS:
        store.save_schedule(week(monday, plan))
        do(store, monday, "brick", plan=plan)
    assert sports_behind(store, TODAY) == []
    assert sport_weeks(store, TODAY)[0].planned == {"bike": 120 - brick_run(120), "run": brick_run(120)}


def test_a_session_the_athlete_skipped_was_still_planned(store):
    do(store, START, "swim")
    monday = MONDAYS[0]
    run = next(s for s in week_sessions(store.settings(), week_at(store, monday), None) if s.sport is Sport.RUN)
    before = sport_weeks(store, TODAY)[0].planned["run"]
    store.save_edits(monday, WeekEdits(choices=[Choice(session=run.id, action="skip")]))
    assert sport_weeks(store, TODAY)[0].planned["run"] == before + run.minutes
