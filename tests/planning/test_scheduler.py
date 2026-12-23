import time as clock
from datetime import date, time

from rules import assert_hard_rules

from tri_planner.core.settings import FacilityHours, Routine, Window, parse_clock, parse_ranges
from tri_planner.planning.options import _options
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import (
    BlockedTime,
    Occurrence,
    WeekEdits,
    day_before,
    fixed_events,
    plan_week,
    usual_occurrences,
    week_windows,
)
from tri_planner.planning.sessions import Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import DayBefore, FixedKind, Pin, ScheduleRequest, minute_of


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def test_every_week_of_the_season_keeps_the_hard_rules(settings):
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        assert not schedule.dropped, (week.number, [s.name for s in schedule.dropped])
        assert any(p.session.long for p in schedule.placements) or week.phase.value == "Taper"
        previous = schedule


def test_each_week_solves_in_a_few_seconds(settings):
    previous = None
    for week in season(settings)[::4]:
        started = clock.perf_counter()
        previous = plan_week(settings, week, previous_week=previous)
        assert clock.perf_counter() - started < 5, week.number


def test_long_sessions_land_on_the_weekend(settings):
    for week in season(settings)[:20]:
        schedule = plan_week(settings, week)
        for p in schedule.placements:
            if p.session.long:
                assert p.day >= 5, (week.number, p.session.name, p.day)


def _design_routine(settings):
    """Two windows a day, a short Friday: several sessions share a window."""
    settings.routine = Routine(
        weekdays=[w("Morning", "5:45", "8:30"), w("Evening", "17:30", "21:00")],
        weekends=[w("Morning", "7:00", "12:00"), w("Evening", "16:00", "20:00")],
        days={4: [w("Morning", "5:45", "7:00")]},
    )
    return settings


def test_two_windows_a_day_keep_the_hard_rules_all_season(settings):
    _design_routine(settings)
    previous = None
    shared = 0
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        assert not [p for p in schedule.placements if p.day == 4 and p.window == "Evening"]
        for day in range(7):
            for window in settings.windows(day):
                shared += len([p for p in schedule.placements if p.day == day and p.window == window.name]) > 1
        previous = schedule
    assert shared, "no window ever held two sessions"


def test_sessions_in_one_window_follow_each_other_with_the_changeover(settings):
    _design_routine(settings)
    settings.changeover_minutes = 15
    week = season(settings)[10]
    schedule = plan_week(settings, week)
    assert_hard_rules(settings, schedule)
    for day in range(7):
        for window in settings.windows(day):
            inside = [p for p in schedule.placements if p.day == day and p.window == window.name]
            for a, b in zip(inside, inside[1:], strict=False):
                assert minute_of(b.start) >= minute_of(a.start) + a.minutes + 15


def test_start_times_pack_from_the_start_of_the_window(settings):
    week = season(settings)[6]
    schedule = plan_week(settings, week, WeekEdits(activities=[]))
    for p in schedule.placements:
        window = next(x for x in settings.windows(p.day) if x.name == p.window)
        first = min(q.start for q in schedule.placements if q.day == p.day and q.window == p.window)
        # The first session of a window starts when the window opens, or when the place it needs opens.
        if p.start == first and p.session.sport not in (Sport.SWIM, Sport.STRENGTH) and not p.indoor:
            assert p.start == window.start


def test_a_swim_fits_the_pool_hours_inside_its_window(settings):
    settings.routine = Routine(weekdays=[w("Morning", "5:00", "9:00")], weekends=[w("Morning", "7:00", "12:00")])
    settings.facilities[next(iter(settings.facilities))] = FacilityHours(
        weekdays=parse_ranges("7:00–8:00"), weekends=parse_ranges("8:00–11:00")
    )
    week = season(settings)[6]
    schedule = plan_week(settings, week, WeekEdits(activities=[]))
    swims = [p for p in schedule.placements if p.session.sport is Sport.SWIM]
    assert swims
    for p in swims:
        opens = time(7) if p.day < 5 else time(8)
        assert p.start >= opens and minute_of(p.start) + p.minutes <= minute_of(opens) + (60 if p.day < 5 else 180)
    assert_hard_rules(settings, schedule)


def test_the_daily_limit_holds_from_one_to_four_sessions(settings):
    _design_routine(settings)
    week = season(settings)[10]
    for limit in (1, 2, 3, 4):
        settings.max_sessions_per_day = limit
        schedule = plan_week(settings, week)
        assert_hard_rules(settings, schedule)
        for day in range(7):
            count = len([p for p in schedule.placements if p.day == day])
            count += len([f for f in schedule.fixed if f.day == day and f.counts_as_session])
            assert count <= limit


def test_a_day_without_windows_gets_no_sessions(settings):
    settings.routine = Routine(weekdays=settings.routine.weekdays, weekends=settings.routine.weekends, days={2: []})
    week = season(settings)[6]
    schedule = plan_week(settings, week)
    assert not [p for p in schedule.placements if p.day == 2]


def test_a_week_can_change_a_days_windows(settings):
    week = season(settings)[6]
    edits = WeekEdits(activities=[], windows={5: [w("Late", "15:00", "16:30")]})
    schedule = plan_week(settings, week, edits)
    assert_hard_rules(settings, schedule, windows=week_windows(settings, edits))
    saturday = [p for p in schedule.placements if p.day == 5]
    assert saturday and all(p.window == "Late" for p in saturday)
    assert settings.windows(5)[0].name == "Morning"  # the usual routine stays as it is


def test_an_extra_activity_is_scheduled_around(settings):
    week = season(settings)[6]
    extra = Occurrence(activity="hockey-game", weekday=5, start=time(17), minutes=90)
    schedule = plan_week(settings, week, WeekEdits(activities=[*usual_occurrences(settings), extra]))
    assert_hard_rules(settings, schedule)
    game = next(f for f in schedule.fixed if f.day == 5)
    assert game.kind is FixedKind.ACTIVITY and game.hard and game.minutes == 90 and game.start == time(17)
    assert game.label == "Hockey game"
    assert len([f for f in schedule.fixed if f.hard_activity]) == 2


def test_blocked_time_inside_a_window_leaves_the_rest_of_it(settings):
    week = season(settings)[6]
    morning = settings.windows(5)[0]  # 7:00–12:00
    edits = WeekEdits(activities=[], blocked=[BlockedTime(weekday=5, start=morning.start, end=time(9))])
    schedule = plan_week(settings, week, edits)
    assert_hard_rules(settings, schedule)
    for p in schedule.placements:
        if p.day == 5 and p.window == morning.name:
            assert minute_of(p.start) >= 9 * 60 + settings.changeover_minutes


def test_removing_activities_frees_the_window(settings):
    week = season(settings)[6]
    schedule = plan_week(settings, week, WeekEdits(activities=[]))
    assert not schedule.fixed
    assert_hard_rules(settings, schedule)


def test_past_days_keep_their_sessions_when_the_week_changes(settings):
    week = season(settings)[6]
    first = plan_week(settings, week)
    today = date(2027, 1, 21)  # Thursday: Monday to Wednesday are done
    edits = WeekEdits(activities=[Occurrence(activity="hockey-game", weekday=4, start=time(17, 30))])
    second = plan_week(settings, week, edits, last_solve=first, today=today)
    before = {(p.session.id, p.day, p.window, p.start) for p in first.placements if p.day < 3}
    after = {(p.session.id, p.day, p.window, p.start) for p in second.placements if p.day < 3}
    assert before == after
    assert next(f for f in second.fixed if f.day == 4).label == "Hockey game"


def test_bad_weather_moves_runs_indoors_or_away(settings):
    week = next(w for w in season(settings) if w.start.month == 5 and not w.recovery)
    # Freezing rain all day Saturday and Sunday.
    weather = {(d, h): 8 for d in (5, 6) for h in range(24)}
    schedule = plan_week(settings, week, weather=weather)
    for p in schedule.placements:
        if p.day in (5, 6) and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            assert p.indoor or p.weather_penalty == 0
    assert_hard_rules(settings, schedule)


def test_weather_counts_only_the_sessions_own_hours(settings):
    settings.home_treadmill = False
    settings.routine = Routine(weekdays=[w("Morning", "6:00", "11:00")], weekends=[w("Morning", "6:00", "11:00")])
    week = next(w for w in season(settings) if w.start.month == 5 and not w.recovery)
    runs = [s for s in sessions_for(settings, week) if s.sport is Sport.RUN and not s.long][:1]
    # Rain 6:00–8:00 every day: the run starts after it, outdoors.
    weather = {(d, h): 3 for d in range(7) for h in (6, 7)}
    schedule = solve(settings, ScheduleRequest(week_start=week.start, sessions=runs, weather=weather))
    (p,) = schedule.placements
    assert not p.indoor and p.weather_penalty == 0 and p.start >= time(8)


def test_a_week_that_cannot_fit_drops_the_least_important_sessions(settings):
    settings.routine = Routine(weekdays=[w("Morning", "6:00", "7:00")], weekends=[w("Morning", "7:00", "8:00")])
    settings.max_sessions_per_day = 1
    week = season(settings)[5]
    schedule = plan_week(settings, week, WeekEdits(activities=[]))
    assert schedule.dropped
    assert all(any(s.name in t for t in schedule.tradeoffs) for s in schedule.dropped)
    assert schedule.placements  # something still fits
    assert_hard_rules(settings, schedule)


def test_race_day_holds_only_the_race(settings):
    week = season(settings)[-1]
    schedule = plan_week(settings, week)
    race_day = settings.race_date.weekday()
    assert not [p for p in schedule.placements if p.day == race_day]
    assert any(f.kind is FixedKind.RACE for f in fixed_events(settings, week, None))


def test_previous_sunday_strength_blocks_monday_strength(settings):
    week = season(settings)[5]
    req = ScheduleRequest(week.start, sessions_for(settings, week), fixed=fixed_events(settings, week, None))
    req.before = DayBefore(strength=True, hard=True)
    schedule = solve(settings, req)
    assert not [p for p in schedule.placements if p.day == 0 and p.session.sport is Sport.STRENGTH]


def test_a_past_monday_keeps_its_strength_after_sunday_changes(settings):
    week = season(settings)[5]
    sessions = sessions_for(settings, week)
    strength = next(s for s in sessions if s.sport is Sport.STRENGTH)
    request = ScheduleRequest(
        week_start=week.start,
        sessions=sessions,
        locked={strength.id: Pin(0, "Midday", time(12), strength.minutes, True)},
        first_open_day=2,
        before=DayBefore(strength=True),
    )
    schedule = solve(settings, request)
    p = next(p for p in schedule.placements if p.session.id == strength.id)
    assert (p.day, p.window, p.start) == (0, "Midday", time(12))


def _winter_week(settings):
    return next(w for w in season(settings) if w.start.month == 1 and not w.recovery)


def _ride_places(settings, week, day, window):
    req = ScheduleRequest(week_start=week.start, sessions=sessions_for(settings, week))
    return {
        o.indoor
        for o in _options(settings, req)
        if o.session.sport is Sport.BIKE and (o.day, o.window) == (day, window)
    }


def test_without_a_home_trainer_indoor_rides_need_the_gym(settings):
    settings.home_trainer = False
    settings.gym_bikes = True
    settings.routine = Routine(
        weekdays=[w("Morning", "6:00", "9:00"), w("Evening", "17:00", "21:00")], weekends=settings.routine.weekends
    )
    settings.facilities[list(settings.facilities)[1]] = FacilityHours(
        weekdays=parse_ranges("17:00–21:00"), weekends=parse_ranges("17:00–21:00")
    )
    week = _winter_week(settings)
    # No trainer and no gym: in winter the ride falls back to outdoors.
    assert _ride_places(settings, week, 2, "Morning") == {False}
    assert _ride_places(settings, week, 2, "Evening") == {True}
    settings.home_trainer = True
    assert _ride_places(settings, week, 2, "Morning") == {True}


def test_winter_rides_with_no_trainer_and_no_gym_go_outdoors_under_the_weather_rules(settings):
    settings.home_trainer = False
    settings.facilities[list(settings.facilities)[1]] = FacilityHours()
    week = _winter_week(settings)
    weather = {(5, h): 6 for h in range(24)}
    schedule = plan_week(settings, week, weather=weather)
    rides = [p for p in schedule.placements if p.session.sport in (Sport.BIKE, Sport.BRICK)]
    assert rides and not any(p.indoor for p in rides)
    assert all(p.weather_penalty == (6 if p.day == 5 else 0) for p in rides)
    assert_hard_rules(settings, schedule)


def test_a_home_treadmill_allows_an_indoor_run_in_any_window(settings):
    for place in list(settings.facilities)[1:]:  # no gym, no track
        settings.facilities[place] = FacilityHours()
    week = season(settings)[6]
    sessions = [s for s in sessions_for(settings, week) if s.sport is Sport.RUN]
    req = ScheduleRequest(week_start=week.start, sessions=sessions)
    assert not any(o.indoor for o in _options(settings, req))
    settings.home_treadmill = True
    assert any(o.indoor for o in _options(settings, req))
    # Freezing rain all week: every run goes on the home treadmill.
    weather = {(d, h): 8 for d in range(7) for h in range(24)}
    schedule = solve(settings, ScheduleRequest(week_start=week.start, sessions=sessions, weather=weather))
    assert schedule.placements and all(p.indoor for p in schedule.placements)
    assert_hard_rules(settings, schedule)


def test_every_week_keeps_the_hard_rules_with_no_trainer_and_a_treadmill(settings):
    settings.home_trainer = False
    settings.home_treadmill = True
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        previous = schedule


def test_blocked_time_over_an_activity_still_solves(settings):
    week = season(settings)[6]
    usual = usual_occurrences(settings)
    tuesday = next(o for o in usual if o.weekday == 1)
    edits = WeekEdits(blocked=[BlockedTime(weekday=1, start=tuesday.start, end=time(19))])
    schedule = plan_week(settings, week, edits)
    assert_hard_rules(settings, schedule)
