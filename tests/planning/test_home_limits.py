"""What the athlete has and can do at home: home training hours for the trainer and treadmill (an apartment's quiet
hours), places open on some days only, no gym (body-weight strength) and running limited after an injury (synthetic
data only)."""

import time as clock
from datetime import date, time, timedelta

import pytest
from rules import assert_hard_rules

from tri_planner.core.settings import (
    WEEKDAYS,
    WEEKENDS,
    Facility,
    FacilityHours,
    Routine,
    RunLimit,
    Settings,
    TimeRange,
    Window,
    parse_clock,
    parse_hours,
)
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Away, AwayThing, WeekEdits, day_before, plan_week, week_sessions
from tri_planner.planning.races import BODY_WEIGHT, RUN_WALK_PREFIX
from tri_planner.planning.sessions import Intensity, Sport
from tri_planner.planning.trade_offs import explain
from tri_planner.planning.venues import home_hours_words, place_ranges
from tri_planner.planning.week_types import minute_of
from tri_planner.planning.workouts import run_walk, workout
from tri_planner.sending.watch_workouts import Repeat
from tri_planner.sending.watch_workouts import for_session as watch_for_session

START = date(2026, 11, 30)  # a Monday


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def r(start: str, end: str) -> TimeRange:
    return TimeRange(start=parse_clock(start), end=parse_clock(end))


def apartment(**kw) -> Settings:
    """Windows from 5:30 to 22:00, a trainer and a treadmill at home usable 7:00–21:00 (8:00–21:00 at weekends), and
    rides indoors all winter."""
    base = dict(
        plan_start=START,
        race_date=START + timedelta(weeks=30, days=-1),
        min_hours=8,
        max_hours=11,
        strength_sessions=2,
        home_trainer=True,
        home_treadmill=True,
        routine=Routine(
            weekdays=[w("Morning", "5:30", "8:30"), w("Evening", "17:30", "22:00")],
            weekends=[w("Morning", "6:00", "12:00"), w("Evening", "16:00", "22:00")],
        ),
        home_hours=FacilityHours.from_text("7:00–21:00", "8:00–21:00"),
        activities=[],
    )
    base.update(kw)
    s = Settings(**base)
    if "facilities" not in kw:
        # A gym open in the day only: early and late, indoor sessions are at home.
        s.facilities[Facility.GYM] = FacilityHours.from_text("9:00–20:00", "9:00–18:00")
    return s


# Home training hours


def test_home_hours_clip_the_trainer_and_treadmill_and_nothing_else():
    s = apartment()
    morning = r("5:30", "8:30")
    assert place_ranges(s, 0, morning, Sport.BIKE, True) == [r("7:00", "8:30")]
    assert place_ranges(s, 5, r("6:00", "12:00"), Sport.RUN, True) == [r("8:00", "12:00")]
    # Outdoors, and a pool, aren't the home's equipment.
    assert place_ranges(s, 0, morning, Sport.RUN, False) == [morning]
    assert place_ranges(s, 0, morning, Sport.SWIM, True) == [r("6:00", "8:30")]
    # A gym open earlier takes an indoor ride there only with its bikes ticked: never assumed.
    early_gym = {"facilities": {**s.facilities, Facility.GYM: FacilityHours.from_text("5:30–22:00", "")}}
    assert place_ranges(s, 0, morning, Sport.BIKE, True) == place_ranges(
        s.model_copy(update=early_gym), 0, morning, Sport.BIKE, True
    )
    assert place_ranges(s, 0, morning, Sport.BIKE, True) != place_ranges(
        s.model_copy(update={**early_gym, "gym_bikes": True}), 0, morning, Sport.BIKE, True
    )
    # Days away don't use the home's equipment or its hours.
    assert place_ranges(s, 0, morning, Sport.BIKE, True, frozenset({"indoor_bike"})) == [morning]


def test_without_home_hours_home_equipment_is_any_time():
    s = apartment(home_hours=FacilityHours())
    assert s.home_on(0) is None
    assert place_ranges(s, 0, r("5:30", "8:30"), Sport.BIKE, True) == [r("5:30", "8:30")]
    # A group left empty is any time too; named days alone close the others.
    s = apartment(home_hours=FacilityHours.from_text("7:00–21:00", ""))
    assert s.home_on(6) is None and s.home_on(0) == [r("7:00", "21:00")]
    s = apartment(home_hours=FacilityHours.from_text("Mon, Wed 7:00–21:00", ""))
    assert s.home_on(1) == [] and s.home_ranges(1, r("17:30", "22:00")) == []
    # The gym, open till 20:00, takes an indoor ride with its bikes ticked.
    assert place_ranges(s, 1, r("17:30", "22:00"), Sport.BIKE, True) == []
    with_bikes = s.model_copy(update={"gym_bikes": True})
    assert place_ranges(with_bikes, 1, r("17:30", "22:00"), Sport.BIKE, True) == [r("17:30", "20:00")]


def test_no_home_hours_plans_exactly_as_before(one_worker):
    one_worker()  # of the equally good weeks, the same one both times
    plain = apartment(home_hours=FacilityHours())
    week = season(plain)[2]
    again = plan_week(plain.model_copy(update={"home_hours": FacilityHours()}), week)
    first = plan_week(plain, week)
    assert [(p.session.id, p.day, p.start, p.indoor) for p in first.placements] == [
        (p.session.id, p.day, p.start, p.indoor) for p in again.placements
    ]


def test_every_week_keeps_home_equipment_inside_the_home_hours_and_solves_fast():
    s = apartment()
    previous = None
    at_home = 0
    for week in season(s):
        started = clock.perf_counter()
        schedule = plan_week(s, week, previous_week=previous)
        assert clock.perf_counter() - started < 5, week.number
        assert_hard_rules(s, schedule, day_before(previous))
        for p in schedule.placements:
            if p.indoor and p.session.sport in (Sport.BIKE, Sport.RUN, Sport.BRICK):
                hours = s.home_on(p.day)
                assert minute_of(hours[0].start) <= minute_of(p.start) and minute_of(p.end) <= minute_of(hours[0].end)
                at_home += 1
        previous = schedule
    assert at_home > 30


def test_the_hours_end_is_included():
    s = apartment(routine=Routine(weekdays=[w("Evening", "19:00", "22:00")], weekends=[]), strength_sessions=0)
    week = season(s)[3]
    schedule = plan_week(s, week)
    assert_hard_rules(s, schedule)
    for p in schedule.placements:
        if p.indoor and p.session.sport in (Sport.BIKE, Sport.RUN):
            assert minute_of(p.end) <= 21 * 60


def test_trade_offs_say_when_the_home_hours_set_a_sessions_time():
    # Only a weekday morning window, 5:30–8:30, and a home trainer from 7:00: the ride starts at 7:00 and says why.
    s = apartment(
        routine=Routine(weekdays=[w("Morning", "5:30", "8:30")], weekends=[w("Morning", "6:00", "12:00")]),
        home_treadmill=False,
        strength_sessions=0,
    )
    week = season(s)[3]
    schedule = plan_week(s, week)
    assert_hard_rules(s, schedule)
    notes = " ".join(explain(s, schedule))
    assert "home training starts at 7:00" in notes or "home training starts at 8:00" in notes
    # An outdoor run before sunrise that the treadmill can't take for the hours says so too.
    p = next(p for p in schedule.placements if p.session.sport is Sport.BIKE and p.indoor)
    assert home_hours_words(s, p.session, p.day, 6 * 60, 7 * 60) == "home training hours are 7:00–21:00"
    assert home_hours_words(s, p.session, p.day, 7 * 60, 8 * 60) is None


# A place open some days only


def test_day_names_limit_a_places_hours_to_those_days():
    hours, days = parse_hours("Mon, Wed, Fri 6:00–7:30", WEEKDAYS)
    assert hours == [] and days == {
        0: [r("6:00", "7:30")],
        1: [],
        2: [r("6:00", "7:30")],
        3: [],
        4: [r("6:00", "7:30")],
    }
    hours, days = parse_hours("Mon–Wed 6-7; Thu 12:00 to 13:00", WEEKDAYS)
    assert days[1] == [r("6:00", "7:00")] and days[3] == [r("12:00", "13:00")] and days[4] == []
    assert parse_hours("6:00–8:30, 11:30–13:30", WEEKDAYS) == ([r("6:00", "8:30"), r("11:30", "13:30")], {})
    pool = FacilityHours.from_text("Mon, Wed, Fri 6:00–7:30", "Sat 8:00–10:00")
    assert pool.text(WEEKDAYS) == "Mon, Wed, Fri 6:00–7:30" and pool.text(WEEKENDS) == "Sat 8:00–10:00"
    assert [bool(pool.on(d)) for d in range(7)] == [True, False, True, False, True, True, False]
    assert FacilityHours.model_validate_json(pool.model_dump_json()) == pool


@pytest.mark.parametrize(
    ("text", "group", "message"),
    [
        ("Sat 8:00–10:00", WEEKDAYS, "Saturday isn't one of the weekdays"),
        ("Mon", WEEKDAYS, "Add the hours after Mon"),
        ("Mon 6-7; 12-13", WEEKDAYS, "Name the days of each part"),
        ("6-7; 12-13", WEEKDAYS, "Join hours with a comma"),
    ],
)
def test_hours_with_days_that_cant_be_read_say_why(text, group, message):
    with pytest.raises(ValueError, match=message):
        parse_hours(text, group)


def test_swims_go_only_on_the_days_the_pool_opens():
    pool = FacilityHours.from_text("Mon, Wed, Fri 6:00–7:30", "Sat 8:00–10:00")
    s = apartment(facilities={**apartment().facilities, Facility.POOL: pool})
    previous = None
    for week in season(s)[:12]:
        schedule = plan_week(s, week, previous_week=previous)
        assert_hard_rules(s, schedule, day_before(previous))
        assert {p.day for p in schedule.placements if p.session.sport is Sport.SWIM} <= {0, 2, 4, 5}
        previous = schedule


# No gym


def no_gym(**kw) -> Settings:
    s = apartment(**kw)
    return s.model_copy(update={"facilities": {**s.facilities, Facility.GYM: FacilityHours()}})


def test_without_a_gym_strength_is_body_weight_at_home_every_week():
    s = no_gym()
    assert not s.has_gym
    previous = None
    for week in season(s)[:20]:
        schedule = plan_week(s, week, previous_week=previous)
        assert_hard_rules(s, schedule, day_before(previous))
        strength = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH]
        assert strength, week.number
        assert all(p.session.name.startswith(BODY_WEIGHT) and not p.session.swapped_from for p in strength)
        assert not any(x.sport is Sport.STRENGTH for x in schedule.dropped), week.number
        assert not any("Dropped: Strength" in n for n in schedule.tradeoffs)
        previous = schedule


def test_body_weight_strength_has_body_weight_exercises():
    steps = workout(BODY_WEIGHT, Sport.STRENGTH, Intensity.EASY, 40).steps
    main = next(x for x in steps if x.label and "push-up" in x.label)
    assert "deadlift" not in main.label and "bench" not in main.label.lower()


def test_a_day_away_without_a_gym_doesnt_shrink_body_weight_strength_again():
    s = no_gym()
    week = season(s)[3]
    edits = WeekEdits(away=[Away(days=[1, 2, 3], there=[AwayThing.RUN_OUTDOORS])])
    sessions = week_sessions(s, week, edits)
    schedule = plan_week(s, week, edits)
    strength = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH]
    planned = {x.id: x.minutes for x in sessions}
    assert all(p.session.minutes == planned[p.session.id] and not p.session.swapped_from for p in strength)


# Running limited after an injury


def limited(longest: int = 20, **kw) -> Settings:
    return apartment(run_limit=RunLimit(longest_minutes=longest, run_minutes=4, walk_minutes=1, since=START), **kw)


def test_the_longest_run_grows_about_ten_percent_a_week():
    limit = RunLimit(longest_minutes=20, since=START)
    assert [limit.longest(START + timedelta(weeks=n)) for n in range(6)] == [20, 22, 24, 26, 29, 32]
    assert limit.longest(START - timedelta(days=3)) == 20


def test_limited_running_is_easy_run_walk_with_no_test_and_no_brick():
    s = limited()
    plain = apartment()
    weeks = season(s)
    test_week = next(wk for wk in weeks if wk.test)
    sessions = week_sessions(s, test_week, None)
    runs = [x for x in sessions if x.sport is Sport.RUN]
    cap = s.run_limit.longest(test_week.start)
    assert runs and all(x.name == f"{RUN_WALK_PREFIX}4 min run, 1 min walk" for x in runs)
    assert all(x.intensity is Intensity.EASY and not x.test and not x.key and x.minutes <= cap for x in runs)
    assert not any(x.sport is Sport.BRICK for x in sessions)
    note = next(x.trade_off for x in runs if x.trade_off)
    assert note.startswith("Running is limited: every run is easy run-walk")
    assert "no run test" in note and f"none longer than {cap} min" in note
    # The run minutes left out went to the bike.
    before = sum(x.minutes for x in week_sessions(plain, test_week, None) if x.sport in (Sport.BIKE, Sport.BRICK))
    after = sum(x.minutes for x in sessions if x.sport is Sport.BIKE)
    assert after > before


def test_every_week_of_a_limited_season_keeps_the_rules_and_a_rest_day_between_runs():
    s = limited()
    previous = None
    for week in season(s):
        started = clock.perf_counter()
        schedule = plan_week(s, week, previous_week=previous)
        assert clock.perf_counter() - started < 5, week.number
        assert_hard_rules(s, schedule, day_before(previous))
        days = sorted(p.day for p in schedule.placements if p.session.sport is Sport.RUN)
        assert all(b - a > 1 for a, b in zip(days, days[1:], strict=False)), (week.number, days)
        previous = schedule


def test_run_walk_is_repeats_of_running_and_walking_for_the_watch():
    w20 = run_walk(20, 4, 1)
    assert w20.total_seconds == 20 * 60
    main = next(x for x in w20.steps if x.label == "run")
    assert (main.repeats, main.seconds, main.rest_seconds, main.rest_label) == (4, 240, 60, "walk")
    assert run_walk(45, 4, 1).steps[0].label == "brisk walk"
    for minutes in (5, 12, 20, 33, 60):
        assert run_walk(minutes, 2, 2).total_seconds == minutes * 60
    s = limited()
    week = season(s)[0]
    run = next(x for x in week_sessions(s, week, None) if x.sport is Sport.RUN)
    (watch,) = watch_for_session(run, run.minutes, s)
    repeat = next(x for x in watch.steps if isinstance(x, Repeat))
    assert repeat.count >= 2 and [x.label for x in repeat.steps] == ["run", "walk"]
    assert watch.seconds == run.minutes * 60


def test_without_walk_breaks_limited_runs_are_easy_runs():
    s = apartment(run_limit=RunLimit(longest_minutes=30, walk_minutes=0, since=START))
    runs = [x for x in week_sessions(s, season(s)[0], None) if x.sport is Sport.RUN]
    assert runs and all(x.name == "Easy run" and x.minutes <= 30 for x in runs)


def test_a_run_limit_is_saved_and_read_back():
    s = limited()
    again = Settings.model_validate_json(s.model_dump_json())
    assert again.run_limit == s.run_limit and again.home_hours == s.home_hours
    assert Settings().run_limit is None and Settings().home_on(0) is None and Settings().has_gym


def test_the_morning_windows_open_before_the_home_hours_but_rides_wait():
    # A weekday ride in winter on the trainer never starts before 7:00, though the window opens at 5:30.
    s = apartment(strength_sessions=0)
    schedule = plan_week(s, season(s)[5])
    rides = [p for p in schedule.placements if p.session.sport is Sport.BIKE and p.indoor]
    assert rides and all(p.start >= time(7) or p.day >= 5 for p in rides)
