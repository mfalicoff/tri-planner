"""Test and recovery weeks stay light, folded minutes stay easy, the long run stays the longest run, and a bike or
run test goes first on its day (third persona QA pass)."""

from datetime import date, time, timedelta

import pytest
from rules import assert_hard_rules

from tri_planner.core.settings import (
    Facility,
    FacilityHours,
    Location,
    Routine,
    Settings,
    Window,
    parse_clock,
    parse_ranges,
)
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import WeekEdits, _window_marks, plan_week, week_windows
from tri_planner.planning.races import OVER_LEEWAY, to_target
from tri_planner.planning.sessions import Intensity, Phase, Session, Sport, Week
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import Pin, Placement, Schedule, ScheduleRequest
from tri_planner.planning.workouts import Part, for_session, workout

MONDAY = date(2027, 1, 4)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def athlete(race: str, lo: float, hi: float, weeks: int, **kw) -> Settings:
    race_date = MONDAY + timedelta(weeks=weeks - 1, days=6)
    return Settings(
        race_type=race, min_hours=lo, max_hours=hi, plan_start=MONDAY, race_date=race_date, strength_sessions=2, **kw
    )


def sprint_beginner() -> Settings:
    """Persona B (synthetic): a sprint in 10 weeks on 4–6 h, weekday mornings 6:00–7:15, weekend mornings 7:00–9:00,
    the pool closed at weekends."""
    s = athlete("sprint", 4, 6, 10, weaker_sports=["swim"], timezone="America/Toronto")
    s.routine = Routine(weekdays=[w("Morning", "6:00", "7:15")], weekends=[w("Morning", "7:00", "9:00")])
    s.facilities[Facility.POOL] = FacilityHours(weekdays=parse_ranges("6:00-8:30"), weekends=[])
    return s


def endurance(sessions: list[Session]) -> int:
    return sum(s.minutes for s in sessions if s.endurance)


@pytest.mark.parametrize(
    "settings",
    [athlete("sprint", 4, 6, 10), athlete("sprint", 3, 5, 12), athlete("ironman", 14, 18, 30)],
    ids=["sprint 4-6 h", "sprint 3-5 h", "ironman 14-18 h"],
)
def test_test_and_recovery_weeks_stay_within_their_hours_and_lighter_than_the_weeks_around_them(settings):
    weeks = season(settings)
    totals = {w.index: endurance(sessions_for(settings, w)) for w in weeks}
    for week in weeks:
        if not (week.test or week.recovery) or week.race_week:
            continue
        sessions = sessions_for(settings, week)
        if totals[week.index] > week.hours * 60 + OVER_LEEWAY:
            # Only the tests and the long run alone run over (a 3-hour test week): Trade-offs says by how much.
            firm = [x for x in sessions if x.endurance and (x.test or (x.long and x.sport is Sport.RUN))]
            assert endurance(firm) > week.hours * 60 - 30, week.number
            assert any("min over its" in x.trade_off for x in sessions), week.number
        if week.recovery:
            around = [totals[i] for i in (week.index - 1, week.index + 1) if i in totals and not weeks[i].race_week]
            assert all(totals[week.index] < t for t in around), week.number


def test_a_small_test_week_drops_the_brick_rather_than_run_over_and_says_so():
    # QA case: week 4 (recovery, tests) came to 4.8 h of 3.5 h, longer than the build week before it.
    s = athlete("sprint", 4, 6, 10)
    week = next(w for w in season(s) if w.test and w.recovery)
    sessions = sessions_for(s, week)
    assert endurance(sessions) <= week.hours * 60 + OVER_LEEWAY
    assert [x for x in sessions if x.test and x.sport is Sport.BIKE]  # the tests stay
    assert not [x for x in sessions if x.sport is Sport.BRICK]
    assert any("No brick" in x.trade_off and "stays within its 3.5 h" in x.trade_off for x in sessions)


def test_to_target_drops_the_session_nearest_whats_over_never_a_test_or_a_sports_last_session():
    def run(id: str, minutes: int, **kw) -> Session:
        return Session(id, Sport.RUN, id, minutes, **kw)

    test = run("test", 50, intensity=Intensity.HARD, key=True, test=True)
    long = run("long", 50, key=True, long=True, priority=100)
    swim = Session("swim", Sport.SWIM, "Endurance swim", 30, priority=25)
    brick = Session("brick", Sport.BRICK, "Brick", 55, key=True, long=True, priority=100)
    ride = Session("ride", Sport.BIKE, "Bike test", 60, Intensity.HARD, key=True, test=True)
    # 245 min for 190: the brick (55 min) is nearest what is over.
    assert {s.id for s in to_target([test, long, swim, brick, ride], 190, drop=True)} == {
        "test",
        "long",
        "ride",
        "swim",
    }
    # The long run never goes, even when its minutes are nearest what is over (every week keeps one).
    assert "long" in {s.id for s in to_target([test, long, swim, ride], 130, drop=True)}
    # Without `drop` (a loading week), nothing goes.
    assert len(to_target([test, long, swim, brick, ride], 190)) == 5
    # The swim is the only swim: it stays, whatever is over.
    assert "swim" in {s.id for s in to_target([test, long, swim, ride], 60, drop=True)}


def _main(w) -> list[tuple[str, int, int]]:
    return [(s.label, s.repeats, s.seconds) for s in w.steps if s.part is Part.MAIN]


def test_minutes_folded_into_a_key_session_go_to_its_warm_up_and_cool_down():
    # QA case: a 70-minute race-pace ride in week 3 became 30 minutes continuous at race pace.
    s = sprint_beginner()
    grown = [x for w in season(s) for x in sessions_for(s, w) if x.key and not x.long and not x.test and x.work]
    assert grown
    for x in grown:
        full = for_session(x)
        sized = workout(x.name, x.sport, x.intensity, x.work, variant=x.variant)
        assert full.total_seconds == x.minutes * 60
        assert _main(full) == _main(sized), x.name
        easy = sum(st.total_seconds for st in full.steps if st.part is not Part.MAIN)
        assert (
            easy - sum(st.total_seconds for st in sized.steps if st.part is not Part.MAIN) == (x.minutes - x.work) * 60
        )
        assert "warm-up and cool-down" in x.trade_off


def test_a_race_pace_ride_holds_the_same_work_at_any_length_its_fold_gives_it():
    base = workout("Race-pace intervals", Sport.BIKE, Intensity.HARD, 45)
    for minutes in (55, 65, 70, 90):
        grown = workout("Race-pace intervals", Sport.BIKE, Intensity.HARD, minutes, work=45)
        assert _main(grown) == _main(base) and grown.total_seconds == minutes * 60
    swim = workout("Threshold intervals (CSS)", Sport.SWIM, Intensity.HARD, 60, css=140, work=30)
    assert _main(swim) == _main(workout("Threshold intervals (CSS)", Sport.SWIM, Intensity.HARD, 30, css=140))
    assert swim.total_seconds == 60 * 60
    assert all(st.distance_m for st in swim.steps)


def test_a_busy_week_keeps_the_long_run_the_longest_run_and_on_the_weekend():
    # QA case: with Tue, Wed and Thu removed, the long run went to Friday 6:00 shortened to 30 min, shorter than the
    # 40-min race-pace run left on Sunday.
    s = sprint_beginner()
    weeks = season(s)
    week = weeks[4]
    usual = plan_week(s, week)
    edits = WeekEdits(windows={1: [], 2: [], 3: []})
    schedule = plan_week(s, week, edits, last_solve=usual)
    assert_hard_rules(s, schedule, windows=week_windows(s, edits))
    runs = [p for p in schedule.placements if p.session.sport is Sport.RUN]
    long = next(p for p in runs if p.session.long)
    assert long.day >= 5 and not long.shortened
    assert all(p.total_minutes <= long.total_minutes for p in runs)


def test_was_names_the_place_before_the_athletes_first_change():
    s = Session("run-2", Sport.RUN, "Race-pace run", 40, Intensity.HARD, key=True)
    first = Placement(s, 5, "Morning", time(7, 50), 40, False, False)
    usual = Schedule(MONDAY, [first], [], [], [], 0, True)
    windows = [[w("Morning", "6:00", "7:15")]] * 5 + [[w("Morning", "7:00", "9:00")]] * 2
    windows[1] = []
    # Tuesday removed: the run moves to Thursday as a side effect, unmarked.
    (thu,) = _window_marks([Placement(s, 3, "Morning", time(6), 40, True, False)], usual, {1}, windows)
    assert thu.mark is None and (thu.first_day, thu.first_start) == (5, time(7, 50))
    # Thursday removed too: it moves to Friday, and "was" names Saturday, where it was before the first change.
    after = Schedule(MONDAY, [thu], [], [], [], 0, True)
    windows = [[] if d in (1, 3) else day for d, day in enumerate(windows)]
    (fri,) = _window_marks([Placement(s, 4, "Morning", time(6), 40, True, False)], after, {1, 3}, windows)
    assert (fri.mark, fri.mark_from) == ("Moved", "was Sat 7:50")
    # Every change undone: no mark and no origin.
    (back,) = _window_marks([first], Schedule(MONDAY, [fri], [], [], [], 0, True), set(), windows)
    assert back.mark is None and back.first_day is None


def _test_day(done_run: bool = False) -> Schedule:
    """An Ironman test week with only Friday 14:45–20:00 open, a treadmill at home. With ``done_run``, the easy run
    was already done at 14:45."""
    s = athlete("ironman", 14, 18, 30, home_treadmill=True, timezone="America/Toronto")
    s.location = Location(name="Town", latitude=45.5, longitude=-73.6)
    week = Week(1, date(2026, 12, 7), Phase.BASE, 13, recovery=False, race_week=False, test=True)
    test = Session("bike-2", Sport.BIKE, "Bike test: 20-minute time trial (FTP)", 60, Intensity.HARD, key=True,
                   priority=60, test=True)  # fmt: skip
    run = Session("run-3", Sport.RUN, "Easy run with strides", 40, priority=15)
    windows = [[] for _ in range(7)]
    windows[4] = [w("Late", "14:45", "20:00")]
    locked = {run.id: Pin(4, "Late", time(14, 45), 40, False)} if done_run else {}
    return solve(s, ScheduleRequest(week.start, [test, run], windows=windows, locked=locked))


def test_a_bike_test_goes_before_the_run_that_day():
    # QA case: an easy run with strides at 14:45 straight before the FTP test, and "Every rule holds".
    schedule = _test_day()
    test = next(p for p in schedule.placements if p.session.test)
    run = next(p for p in schedule.placements if p.session.sport is Sport.RUN)
    assert test.day == run.day == 4 and test.start < run.start
    assert not [t for t in schedule.tradeoffs if "comes after" in t]


def test_when_the_test_has_to_come_second_trade_offs_says_so():
    schedule = _test_day(done_run=True)
    test = next(p for p in schedule.placements if p.session.test)
    assert test.start > time(14, 45)
    assert any(
        t.startswith("Bike test: 20-minute time trial (FTP) on Fri comes after the easy run with strides")
        for t in schedule.tradeoffs
    )
