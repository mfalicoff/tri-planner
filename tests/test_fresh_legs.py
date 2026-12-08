"""Threshold tests and key interval sessions on fresh legs (`scheduler._fresh_legs`)."""

import time as clock
from datetime import date, time

from rules import assert_hard_rules

from tri_planner.plan import Sport, season, sessions_for
from tri_planner.planner import day_before, plan_week
from tri_planner.scheduler import Pin, Placement, Schedule, ScheduleRequest, tires_legs, why_not
from tri_planner.settings import (
    ActivityIntensity,
    ActivityTime,
    Facility,
    FacilityHours,
    OtherActivity,
    Routine,
    Settings,
    Window,
    parse_clock,
    parse_ranges,
)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def persona(start: date = date(2026, 11, 2)) -> Settings:
    """The persona QA athlete (synthetic): a 70.3 on 8–12 h, three full-body strength sessions, a 9-to-5 with
    windows before and after work, limited pool hours and a hard hockey game on Tuesday at 20:30."""
    s = Settings(race_date=date(2027, 5, 23), plan_start=start, min_hours=8, max_hours=12)
    s.routine = Routine(
        weekdays=[w("Morning", "5:30", "8:00"), w("Evening", "17:45", "21:30")],
        weekends=[w("Morning", "7:00", "12:00"), w("Evening", "16:00", "20:00")],
        days={6: [w("Morning", "7:00", "10:30"), w("Evening", "17:00", "19:30")]},
    )
    s.facilities[Facility.POOL] = FacilityHours(
        weekdays=parse_ranges("6:00-7:30, 19:30-21:00"), weekends=parse_ranges("8:00-9:30")
    )
    s.activities = [
        OtherActivity(
            name="Hockey game",
            intensity=ActivityIntensity.HARD,
            legs=True,
            minutes=75,
            times=[ActivityTime(weekday=1, start=time(20, 30))],
        )
    ]
    return s


def leg_strength(p: Placement) -> bool:
    return p.session.sport is Sport.STRENGTH and p.session.legs


def assert_fresh(schedule) -> None:
    """Every test on fresh legs: nothing that tires the legs earlier the same day, no hard activity that day, and for
    the bike and run tests no leg strength, long session or leg-loading activity the day before."""
    for p in schedule.placements:
        if not p.session.test:
            continue
        name = f"{p.session.name} on day {p.day}"
        same_day = [q for q in schedule.placements if q.day == p.day and q is not p]
        assert not [q for q in same_day if tires_legs(q.session) and q.start < p.start], name
        assert not [f for f in schedule.fixed if f.day == p.day and f.hard_activity], name
        if p.session.sport in (Sport.BIKE, Sport.RUN):
            assert not [q for q in schedule.placements if q.day == p.day - 1 and tires_legs(q.session)], name
            assert not [f for f in schedule.fixed if f.day in (p.day, p.day - 1) and f.legs], name


def test_the_qa_test_week_puts_every_test_on_fresh_legs():
    # Week 2 of a plan starting Nov 2 had the bike test before hockey, the run test after full-body strength and the
    # swim test after the long ride.
    s = persona()
    weeks = season(s)
    assert weeks[1].test
    schedule = plan_week(s, weeks[1], previous_week=plan_week(s, weeks[0]))
    assert {p.session.sport for p in schedule.placements if p.session.test} == {Sport.SWIM, Sport.BIKE, Sport.RUN}
    assert_fresh(schedule)
    assert not [t for t in schedule.tradeoffs if "fresh legs" in t]


def test_a_plan_starting_today_tests_on_fresh_legs():
    # Week 1 of a plan created on Dec 7 had Monday strength at 5:30 and the FTP test that evening.
    s = persona(date(2026, 12, 7))
    week = season(s)[0]
    assert week.test
    assert_fresh(plan_week(s, week))


def test_every_week_of_the_persona_season_keeps_the_rules_and_solves_fast():
    s = persona()
    previous = None
    for week in season(s):
        started = clock.perf_counter()
        schedule = plan_week(s, week, previous_week=previous)
        assert clock.perf_counter() - started < 5, week.number
        assert_hard_rules(s, schedule, day_before(previous))
        assert not schedule.dropped, (week.number, [x.name for x in schedule.dropped])
        if week.test:
            assert_fresh(schedule)
        # Key intervals come before leg strength on the same day, not after it.
        for p in schedule.placements:
            if p.session.fresh:
                earlier = [q for q in schedule.placements if q.day == p.day and leg_strength(q) and q.start < p.start]
                assert not earlier, (week.number, p.session.name, p.day)
        previous = schedule


def test_a_test_goes_first_on_a_day_with_strength_and_a_long_session(settings):
    # Only Saturday has windows: every session lands there or is dropped, and the test goes before the rest.
    settings.routine = Routine(weekdays=[], weekends=[w("Morning", "6:00", "13:00"), w("Evening", "15:00", "21:00")])
    settings.strength_sessions = 1
    week = next(wk for wk in season(settings) if wk.test)
    schedule = plan_week(settings, week)
    assert_hard_rules(settings, schedule)
    for p in schedule.placements:
        if p.session.test:
            later = [q for q in schedule.placements if q.day == p.day and tires_legs(q.session)]
            assert all(q.start > p.start for q in later)


def test_a_test_that_cant_be_on_fresh_legs_says_so(settings):
    # Hard hockey every evening: no day is fresh, so each test is placed anyway and a trade-off says why.
    settings.activities = [
        OtherActivity(
            name="Hockey game",
            intensity=ActivityIntensity.HARD,
            legs=True,
            minutes=60,
            times=[ActivityTime(weekday=d, start=time(21)) for d in range(7)],
        )
    ]
    week = next(wk for wk in season(settings) if wk.test)
    schedule = plan_week(settings, week)
    tests = [p for p in schedule.placements if p.session.test]
    assert len(tests) == 3
    for p in tests:
        assert any(
            p.session.name in t and "isn't on fresh legs: Hockey game is the same day" in t for t in schedule.tradeoffs
        )


def test_why_a_test_cant_go_after_strength_the_same_day(settings):
    week = next(wk for wk in season(settings) if wk.test)
    sessions = sessions_for(settings, week)
    strength = next(s for s in sessions if s.sport is Sport.STRENGTH and s.legs)
    bike_test = next(s for s in sessions if s.test and s.sport is Sport.BIKE)
    req = ScheduleRequest(week_start=week.start, sessions=sessions)
    placed = Placement(strength, 5, "Morning", time(7), strength.minutes, True, False)
    schedule = Schedule(week.start, [placed], [], [], [], 0, True)
    reason = why_not(settings, req, schedule, bike_test, Pin(5, "Morning", time(9)))
    assert reason == (f"{strength.name} is earlier on Saturday, and a test goes before leg strength or a long session")
    # Strength dragged in front of a test says the same, the other way round.
    test_placed = Placement(bike_test, 5, "Morning", time(9), bike_test.minutes, True, False)
    schedule = Schedule(week.start, [test_placed], [], [], [], 0, True)
    reason = why_not(settings, req, schedule, strength, Pin(5, "Morning", time(7)))
    assert reason.startswith(f"{bike_test.name} is later on Saturday")


def test_a_draft_cannot_put_a_test_after_strength(settings):
    # The athlete drags the bike test after strength the same day: the re-plan keeps the rule and says why.
    week = next(wk for wk in season(settings) if wk.test)
    first = plan_week(settings, week)
    strength = next(p for p in first.placements if leg_strength(p))
    bike_test = next(p for p in first.placements if p.session.test and p.session.sport is Sport.BIKE)
    windows = settings.routine.week()
    window = next(x for x in windows[strength.day] if x.name == strength.window)
    pinned = {
        strength.session.id: strength.pin,
        bike_test.session.id: Pin(strength.day, window.name, strength.end),
    }
    schedule = plan_week(settings, week, pinned=pinned)
    assert_hard_rules(settings, schedule)
    placed = next(p for p in schedule.placements if p.session.id == bike_test.session.id)
    if placed.day == strength.day:
        kept = next(p for p in schedule.placements if p.session.id == strength.session.id)
        assert kept.day != strength.day or placed.start < kept.start
    else:
        assert bike_test.session.id in schedule.not_kept
