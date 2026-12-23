"""The same training synced twice counts once: overlapping recordings of one sport, and a multisport activity with its
legs (synthetic activities only)."""

from datetime import UTC, date, datetime, time, timedelta

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import Activity, SessionLog, distinct
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.replanning import service
from tri_planner.storage.store import Store
from tri_planner.training import load
from tri_planner.training.matching import match_week

MONDAY = date(2027, 1, 11)
AFTER_WEEK = MONDAY + timedelta(days=7)


def at(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(MONDAY.year, MONDAY.month, MONDAY.day, hour, minute, second, tzinfo=UTC) + timedelta(days=day)


def act(id: str, sport: str, start: datetime, minutes: float, type_key: str | None = None, **extra) -> Activity:
    return Activity("garmin", id, sport, type_key or sport, None, start, minutes * 60, **extra)


def ids(activities: list[Activity]) -> list[str]:
    return [a.source_id for a in activities]


# The rule


def test_two_recordings_of_one_run_count_once_the_longer_kept():
    watch = act("watch", "run", at(0, 6), 60, avg_hr=150)
    phone = act("phone", "run", at(0, 6, 0, 40), 59, avg_hr=148)
    assert ids(distinct([watch, phone])) == ["watch"]
    assert ids(distinct([phone, watch])) == ["watch"]


def test_the_recording_with_power_then_heart_rate_is_kept_over_a_longer_one():
    head_unit = act("head", "bike", at(2, 17), 80, avg_power=210, avg_hr=140)
    app = act("app", "bike", at(2, 17, 5), 90, avg_hr=138)
    assert ids(distinct([head_unit, app])) == ["head"]
    phone = act("phone", "run", at(0, 6), 65)
    watch = act("watch", "run", at(0, 6, 1), 60, avg_hr=150)
    assert ids(distinct([phone, watch])) == ["watch"]


def test_a_run_saved_in_two_parts_and_different_sports_both_count():
    first = act("a", "run", at(0, 6), 30)
    second = act("b", "run", at(0, 6, 30, 30), 30)  # straight after, a few seconds of clock overlap at most
    ride = act("c", "bike", at(0, 6, 10), 40)  # overlapping, but another sport
    assert ids(distinct([first, second, ride])) == ["a", "c", "b"]
    touching = act("d", "run", at(0, 6, 29), 30)  # a minute's overlap of a half hour: still two runs
    assert ids(distinct([first, touching])) == ["a", "d"]


def test_other_activities_count_once_per_type():
    game = act("g1", "other", at(1, 19, 30), 90, "ice_hockey")
    again = act("g2", "other", at(1, 19, 32), 88, "ice_hockey")
    walk = act("w", "other", at(1, 19, 30), 90, "walking")
    assert ids(distinct([game, again, walk])) == ["g1", "w"]


def test_an_imported_strength_workout_and_the_watchs_keep_the_watchs(tmp_path):
    from tri_planner.sources.macrofactor import SOURCE, without_duplicates

    watch = act("watch", "strength", at(1, 11, 45), 50, avg_hr=110)
    imported = Activity(SOURCE, "mf", "strength", "strength", "Upper #1", at(1, 12), 45 * 60)
    assert ids(distinct([imported, watch])) == ["watch"]
    # Away from the watch's time, the importer's own rule drops it for the day; both rules keep the watch's.
    later = Activity(SOURCE, "mf2", "strength", "strength", "Upper #1", at(1, 18), 45 * 60)
    assert ids(without_duplicates(distinct([later, watch]), UTC)) == ["watch"]


def race_day() -> list[Activity]:
    """A triathlon as Garmin records it: the multisport activity and each of its legs."""
    return [
        act("tri", "other", at(5, 7), 283, "multi_sport"),
        act("swim", "swim", at(5, 7), 38, "open_water_swimming"),
        act("t1", "other", at(5, 7, 38), 4, "transition"),
        act("ride", "bike", at(5, 7, 42), 150, "road_biking"),
        act("run", "run", at(5, 10, 15), 88, "running"),
    ]


def test_a_multisport_activity_with_its_legs_counts_as_its_legs():
    assert ids(distinct(race_day())) == ["swim", "t1", "ride", "run"]
    # Without its legs it counts as itself.
    assert ids(distinct(race_day()[:1])) == ["tri"]
    # Legs of another day leave it alone.
    assert ids(distinct([race_day()[0], act("x", "run", at(4, 10), 30)])) == ["x", "tri"]


# Everything that reads activities reads them once


def week_with_race() -> Schedule:
    tempo = Session("tempo", Sport.RUN, "Tempo or hills", 60, Intensity.HARD)
    ride = Session("ss", Sport.BIKE, "Sweet-spot intervals", 80, Intensity.HARD)
    race = FixedEvent(5, time(7), 300, FixedKind.RACE, "Race")
    placements = [
        Placement(tempo, 0, "Morning", time(6), 60, indoor=False, shortened=False),
        Placement(ride, 2, "Evening", time(17), 80, indoor=True, shortened=False),
    ]
    return Schedule(MONDAY, placements, [race], [], [], 0, True)


def duplicated_week() -> list[Activity]:
    return [
        act("watch", "run", at(0, 6), 60, avg_hr=150),
        act("phone", "run", at(0, 6, 0, 40), 59),
        act("head", "bike", at(2, 17), 80, avg_power=210),
        act("app", "bike", at(2, 17, 5), 90, avg_hr=138),
        *race_day(),
    ]


def test_the_week_counts_each_session_once():
    schedule = week_with_race()
    actuals = match_week(schedule, distinct(duplicated_week()), UTC, AFTER_WEEK, MONDAY)
    assert actuals.session(schedule.placements[0]).minutes == 60
    assert actuals.session(schedule.placements[1]).minutes == 80
    race = actuals.event(schedule.fixed[0])
    assert race.minutes == 38 + 4 + 150 + 88
    assert actuals.done_minutes == 60 + 80 + 38 + 150 + 88


def stored(tmp_path, activities: list[Activity]) -> Store:
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(plan_start=MONDAY - timedelta(weeks=8), race_date=MONDAY + timedelta(weeks=12)))
    for a in activities:
        store.save_activity(a)
    return store


def test_the_store_reads_each_piece_of_training_once(tmp_path):
    store = stored(tmp_path, duplicated_week())
    once = ["watch", "head", "swim", "t1", "ride", "run"]
    assert ids(store.activities()) == once
    assert ids(store.activities_between(MONDAY, MONDAY + timedelta(days=6))) == once
    assert len(store.activities(every=True)) == len(duplicated_week())
    # Done hours for the week, as the Season page and the week header count them.
    assert service.done_minutes_by_week(store) == {MONDAY: 60 + 80 + 38 + 150 + 88}


def test_load_counts_each_piece_of_training_once(tmp_path):
    settings = Settings()
    one = stored(tmp_path / "one", [act("watch", "run", at(0, 6), 60, avg_hr=150)])
    two = stored(tmp_path / "two", [act("watch", "run", at(0, 6), 60, avg_hr=150), act("phone", "run", at(0, 6), 59)])
    days_one, _ = load.actual_by_day(one, settings, AFTER_WEEK, UTC)
    days_two, _ = load.actual_by_day(two, settings, AFTER_WEEK, UTC)
    assert days_one == days_two and days_one[MONDAY] > 0


def test_starting_fitness_is_measured_once(tmp_path):
    weeks = [MONDAY - timedelta(weeks=w) for w in range(1, 7)]
    single = [act(f"r{i}", "run", datetime.combine(m, time(6), UTC), 300) for i, m in enumerate(weeks)]
    copies = [act(f"c{i}", "run", datetime.combine(m, time(6, 1), UTC), 290) for i, m in enumerate(weeks)]
    alone = service.recent_volume(stored(tmp_path / "a", single), MONDAY)
    twice = service.recent_volume(stored(tmp_path / "b", single + copies), MONDAY)
    assert alone is not None and twice is not None
    assert twice.hours == alone.hours and twice.run_hours == alone.run_hours == 5.0


def test_a_session_logged_by_hand_and_synced_counts_once(tmp_path):
    synced = act("watch", "run", at(0, 6, 5), 55, avg_hr=150)
    store = stored(tmp_path, [synced])
    store.save_log(
        SessionLog(MONDAY, "tempo", "run", "Tempo or hills", at(0, 6), "done", 60, 7, at(0, 8)),
    )
    assert service.done_minutes_by_week(store) == {MONDAY: 55}
    days, methods = load.actual_by_day(store, Settings(), AFTER_WEEK, UTC)
    assert sum(methods.values()) == 1 and list(days) == [MONDAY]
