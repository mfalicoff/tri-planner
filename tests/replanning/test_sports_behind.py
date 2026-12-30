"""The finished weeks a sport is judged on (`service.sport_weeks`, `service.sports_behind`). Synthetic data only."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest

from tri_planner.core.settings import BreakKind, PostRace, Settings, TrainingBreak
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.planner import WeekEdits
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.planning.workouts import brick_run
from tri_planner.replanning.service import sport_weeks, sports_behind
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
    do(store, MONDAYS[-1] + timedelta(weeks=1), "swim")  # and still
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


def test_a_week_tracked_only_in_part_says_nothing_of_the_sports_not_seen(store):
    do(store, MONDAYS[0], "ride")  # the first activity ever, on a Tuesday
    do(store, MONDAYS[-1] + timedelta(weeks=1), "swim")
    assert ["run" in w.planned for w in sport_weeks(store, TODAY)] == [False, True, True]


def test_weeks_with_days_off_or_the_return_after_them_are_left_out(store):
    everything(store)
    first = MONDAYS[1] + timedelta(days=1)
    off = TrainingBreak(id="b", kind=BreakKind.ILL, start=first, end=first + timedelta(days=3), through=first)
    store.save_settings(settings(breaks=[off]))
    assert [w.monday for w in sport_weeks(store, TODAY)] == [MONDAYS[0], MONDAYS[2]]


def test_a_brick_counts_as_its_ride_and_its_run(store):
    plan = [("brick", Sport.BRICK, 120, 5)]
    do(store, START, "swim")
    do(store, MONDAYS[-1] + timedelta(weeks=1), "swim")
    for monday in MONDAYS:
        store.save_schedule(week(monday, plan))
        do(store, monday, "brick", plan=plan)
    assert sports_behind(store, TODAY) == []
    assert sport_weeks(store, TODAY)[0].planned == {"swim": 0, "bike": 120 - brick_run(120), "run": brick_run(120)}


def everything(store: Store, *left_out: str) -> None:
    """Tracked from the week before to this one, and all of the plan done but ``left_out``."""
    do(store, START, "swim")
    do(store, MONDAYS[-1] + timedelta(weeks=1), "swim")
    for monday in MONDAYS:
        do(store, monday, *({p[0] for p in PLAN} - set(left_out)))


def test_a_source_that_stopped_syncing_says_nothing(store):
    do(store, START, "swim")
    do(store, MONDAYS[0], "swim")
    assert sports_behind(store, TODAY) == []
    assert not any("run" in w.planned for w in sport_weeks(store, TODAY))


def test_by_hand_a_sport_with_a_session_nobody_logged_says_nothing(store):
    for monday in MONDAYS:
        log(store, monday, "run1", "skipped")
    assert sports_behind(store, TODAY) == []


def test_a_source_connected_later_keeps_the_weeks_logged_by_hand(store):
    for monday in MONDAYS:
        log(store, monday, "run1", "skipped")
        log(store, monday, "run2", "skipped")
    do(store, MONDAYS[-1] + timedelta(weeks=1), "swim")
    assert [b.sport for b in sports_behind(store, TODAY)] == [Sport.RUN]


def test_a_club_run_missed_was_planned(store):
    club = FixedEvent(5, time(9), 60, FixedKind.ACTIVITY, "Club run", sport="run")
    for monday in MONDAYS:
        store.save_schedule(replace(week(monday), fixed=[club]))
    everything(store, "run2")
    (found,) = sports_behind(store, TODAY)
    assert (found.sport, found.planned, found.done) == (Sport.RUN, 480, 120)


def test_a_week_with_a_race_in_it_is_left_out(store):
    everything(store)
    race = FixedEvent(6, time(9), 150, FixedKind.RACE, "Sprint")
    store.save_schedule(replace(week(MONDAYS[1]), fixed=[race]))
    assert [w.monday for w in sport_weeks(store, TODAY)] == [MONDAYS[0], MONDAYS[2]]


def test_race_week_and_the_recovery_after_a_race_are_left_out(store):
    everything(store)
    after = PostRace(race_name="Last", race_date=START - timedelta(days=1), weeks=2)
    store.save_settings(settings(post_race=after))
    assert [w.monday for w in sport_weeks(store, TODAY)] == MONDAYS[1:]
    store.save_settings(
        settings().model_copy(
            update={"plan_start": START - timedelta(weeks=8), "race_date": MONDAYS[2] + timedelta(days=6)}
        )
    )
    assert MONDAYS[2] not in [w.monday for w in sport_weeks(store, TODAY)]


def test_skipping_a_session_the_planner_had_no_place_for_is_not_falling_behind(store):
    everything(store)
    for monday in MONDAYS:
        edits = WeekEdits()
        edits.skip("run3", None, "Easy run", "")
        store.save_edits(monday, edits)
    assert sport_weeks(store, TODAY)[0].planned["run"] == 100


def test_a_session_the_athlete_skipped_was_still_planned(store):
    everything(store, "run2")
    for monday in MONDAYS:
        whole = week(monday)
        run = next(p for p in whole.placements if p.session.id == "run2")
        edits = WeekEdits()
        edits.skip("run2", run, "Run", "")
        store.save_edits(monday, edits)
        store.save_schedule(replace(whole, placements=[p for p in whole.placements if p is not run]))
    (found,) = sports_behind(store, TODAY)
    assert (found.sport, found.planned, found.done) == (Sport.RUN, 300, 120)
