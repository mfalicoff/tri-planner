from datetime import date

from rules import assert_hard_rules

from tri_planner.plan import Sport, season, sessions_for
from tri_planner.planner import Occurrence, WeekEdits, day_before, fixed_events, plan_week, usual_occurrences
from tri_planner.scheduler import DayBefore, FixedKind, ScheduleRequest, _options, solve
from tri_planner.settings import SlotName, SlotSettings


def test_every_week_of_the_season_keeps_the_hard_rules(settings):
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        assert not schedule.dropped, (week.number, [s.name for s in schedule.dropped])
        assert any(p.session.long for p in schedule.placements) or week.phase.value == "Taper"
        previous = schedule


def test_long_sessions_land_on_the_weekend(settings):
    for week in season(settings)[:20]:
        schedule = plan_week(settings, week)
        for p in schedule.placements:
            if p.session.long:
                assert p.day >= 5, (week.number, p.session.name, p.day)


def test_an_extra_activity_is_scheduled_around(settings):
    week = season(settings)[6]
    extra = Occurrence(activity="hockey-game", weekday=5, slot=SlotName.PM, minutes=90)
    schedule = plan_week(settings, week, WeekEdits(activities=[*usual_occurrences(settings), extra]))
    assert_hard_rules(settings, schedule)
    game = schedule.at(5, SlotName.PM)
    assert game is not None and game.kind is FixedKind.ACTIVITY and game.hard and game.minutes == 90
    assert game.label == "Hockey game"
    assert len([f for f in schedule.fixed if f.hard_activity]) == 2


def test_removing_activities_frees_the_slot(settings):
    week = season(settings)[6]
    schedule = plan_week(settings, week, WeekEdits(activities=[]))
    assert not schedule.fixed
    assert_hard_rules(settings, schedule)


def test_past_days_keep_their_sessions_when_the_week_changes(settings):
    week = season(settings)[6]
    first = plan_week(settings, week)
    today = date(2027, 1, 21)  # Thursday: Monday to Wednesday are done
    edits = WeekEdits(activities=[Occurrence(activity="hockey-game", weekday=4, slot=SlotName.PM)])
    second = plan_week(settings, week, edits, last_solve=first, today=today)
    before = {(p.session.id, p.day, p.slot) for p in first.placements if p.day < 3}
    after = {(p.session.id, p.day, p.slot) for p in second.placements if p.day < 3}
    assert before == after
    assert second.at(4, SlotName.PM).label == "Hockey game"


def test_bad_weather_moves_runs_indoors_or_away(settings):
    week = next(w for w in season(settings) if w.start.month == 5 and not w.recovery)
    # Freezing rain all day Saturday and Sunday.
    weather = {(d, s): 8 for d in (5, 6) for s in SlotName}
    schedule = plan_week(settings, week, weather=weather)
    for p in schedule.placements:
        if p.day in (5, 6) and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            assert p.indoor or p.weather_penalty == 0
    assert_hard_rules(settings, schedule)


def test_a_week_that_cannot_fit_drops_the_least_important_sessions(settings):
    tight = settings.model_copy(deep=True)
    for day in range(7):
        for slot in SlotName:
            tight.slots[day][slot] = SlotSettings(minutes=60 if slot is SlotName.AM else 0, pool=True, gym=True)
    week = season(tight)[5]
    schedule = plan_week(tight, week, WeekEdits(activities=[]))
    assert schedule.dropped
    assert all(any(s.name in t for t in schedule.tradeoffs) for s in schedule.dropped)
    kept = {p.session.priority for p in schedule.placements}
    assert max(s.priority for s in schedule.dropped) <= 100
    assert kept  # something still fits


def test_race_day_holds_only_the_race(settings):
    week = season(settings)[-1]
    schedule = plan_week(settings, week)
    race_day = settings.race_date.weekday()
    assert not [p for p in schedule.placements if p.day == race_day]
    assert any(f.kind is FixedKind.RACE for f in fixed_events(settings, week, None))


def test_previous_sunday_strength_blocks_monday_strength(settings):
    week = season(settings)[5]
    req = ScheduleRequest(week.start, sessions_for(settings, week), fixed_events(settings, week, None))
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
        locked={strength.id: (0, SlotName.MID)},
        first_open_day=2,
        before=DayBefore(strength=True),
    )
    schedule = solve(settings, request)
    assert schedule.at(0, SlotName.MID).session.id == strength.id


def _winter_week(settings):
    return next(w for w in season(settings) if w.start.month == 1 and not w.recovery)


def _ride_places(settings, week, day, slot):
    req = ScheduleRequest(week_start=week.start, sessions=sessions_for(settings, week))
    return {
        o.indoor for o in _options(settings, req) if o.session.sport is Sport.BIKE and (o.day, o.slot) == (day, slot)
    }


def test_without_a_home_trainer_indoor_rides_need_the_gym(settings):
    settings.home_trainer = False
    settings.slots[2][SlotName.AM] = SlotSettings(minutes=120, pool=True)
    settings.slots[2][SlotName.PM] = SlotSettings(minutes=120, gym=True)
    week = _winter_week(settings)
    # No trainer and no gym: in winter the ride falls back to outdoors.
    assert _ride_places(settings, week, 2, SlotName.AM) == {False}
    assert _ride_places(settings, week, 2, SlotName.PM) == {True}
    settings.home_trainer = True
    assert _ride_places(settings, week, 2, SlotName.AM) == {True}


def test_winter_rides_with_no_trainer_and_no_gym_go_outdoors_under_the_weather_rules(settings):
    settings.home_trainer = False
    for day in settings.slots:
        for cfg in day.values():
            cfg.gym = False
    week = _winter_week(settings)
    weather = {(5, s): 6 for s in SlotName}
    schedule = plan_week(settings, week, weather=weather)
    rides = [p for p in schedule.placements if p.session.sport in (Sport.BIKE, Sport.BRICK)]
    assert rides and not any(p.indoor for p in rides)
    assert all(p.weather_penalty == weather.get((p.day, p.slot), 0) for p in rides)
    assert_hard_rules(settings, schedule)


def test_a_home_treadmill_allows_an_indoor_run_in_any_slot(settings):
    for day in settings.slots:
        for cfg in day.values():
            cfg.track = cfg.gym = False
    week = season(settings)[6]
    sessions = [s for s in sessions_for(settings, week) if s.sport is Sport.RUN]
    req = ScheduleRequest(week_start=week.start, sessions=sessions)
    assert not any(o.indoor for o in _options(settings, req))
    settings.home_treadmill = True
    assert any(o.indoor for o in _options(settings, req))
    # Freezing rain all week: every run goes on the home treadmill.
    weather = {(d, s): 8 for d in range(7) for s in SlotName}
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
