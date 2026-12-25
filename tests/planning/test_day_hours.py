"""A place's opening hours on single days of one week (`WeekEdits.hours`): the pool closed on a day, shorter hours,
extra hours, home training off, and the weeks around it untouched (synthetic data only)."""

from datetime import date, time

import pytest
from rules import assert_hard_rules

from tri_planner.core.settings import Facility, FacilityHours, Settings, TimeRange, parse_ranges
from tri_planner.planning.plan import season
from tri_planner.planning.planner import HOME, WeekEdits, plan_week, week_settings
from tri_planner.planning.sessions import Sport
from tri_planner.planning.several_plans import PlanPart, plan_weeks, secondary_sessions
from tri_planner.planning.venues import closed
from tri_planner.planning.week_types import minute_of


def hours(text: str) -> list[TimeRange]:
    return parse_ranges(text)


@pytest.fixture
def week(settings):
    return season(settings)[5]


def on_day(schedule, sport: Sport) -> dict[int, list]:
    out: dict[int, list] = {}
    for p in schedule.placements:
        if p.session.sport is sport:
            out.setdefault(p.day, []).append(p)
    return out


def test_a_days_own_hours_win_over_the_pattern_and_settings_stay_as_they_are(settings):
    edits = WeekEdits(hours={"pool": {3: []}, "gym": {5: hours("9:00–12:00")}, HOME: {2: []}})
    mine = week_settings(settings, edits)
    assert mine.facilities[Facility.POOL].on(3) == [] and mine.facilities[Facility.POOL].on(2) != []
    assert mine.facilities[Facility.GYM].on(5) == hours("9:00–12:00")
    assert mine.home_on(2) == [] and mine.home_on(3) is None
    # The pattern in Settings is untouched, and a week without changes gets the very same settings.
    assert settings.facilities[Facility.POOL].on(3) == hours("6:00–8:30, 11:30–13:30")
    assert settings.facilities[Facility.POOL].days == {} and settings.home_hours.days == {}
    assert week_settings(settings, WeekEdits()) is settings and week_settings(settings, None) is settings


def test_hours_of_a_place_that_isnt_one_and_days_that_arent_days_are_left_out():
    edits = WeekEdits.model_validate({"hours": {"sauna": {"1": []}, "pool": {"9": [], "2": []}}})
    assert edits.hours == {"pool": {2: []}}
    assert WeekEdits.model_validate_json(edits.model_dump_json()).hours == {"pool": {2: []}}


def test_a_closed_day_moves_its_swim_and_says_where_it_was(settings, week):
    base = plan_week(settings, week)
    day = min(on_day(base, Sport.SWIM))
    was = on_day(base, Sport.SWIM)[day][0]
    edits = WeekEdits(hours={"pool": {day: []}})
    # The facility-hours check reads the day's own hours: the week as it was no longer passes it.
    with pytest.raises(AssertionError, match="can't happen|opening hours"):
        assert_hard_rules(settings, base, hours=edits.hours)
    after = plan_week(settings, week, edits, last_solve=base, today=week.start)
    assert day not in on_day(after, Sport.SWIM)
    assert not after.dropped
    moved = next(p for p in after.placements if p.session.id == was.session.id)
    assert moved.mark == "Moved" and moved.mark_from.startswith("was ")
    assert_hard_rules(settings, after, hours=edits.hours)
    # Nothing else is marked: only what the closed pool moved says so.
    assert [p.session.id for p in after.placements if p.mark] == [was.session.id]


def test_shorter_hours_keep_the_session_inside_them(settings, week):
    base = plan_week(settings, week)
    day = min(on_day(base, Sport.STRENGTH))
    window = settings.windows(day)[-1]
    late = [TimeRange(start=time(window.end.hour - 2), end=window.end)]
    edits = WeekEdits(hours={"gym": {day: late}})
    after = plan_week(settings, week, edits, last_solve=base, today=week.start)
    for p in on_day(after, Sport.STRENGTH).get(day, []):
        assert late[0].start <= p.start and p.end <= late[0].end
    assert_hard_rules(settings, after, hours=edits.hours)


def test_extra_hours_open_a_day_the_pattern_has_closed(settings, week):
    # A pool closed at weekends, as a rule; this Saturday it has a lane session in the morning.
    pool = FacilityHours(weekdays=hours("6:00–8:30"), weekends=[])
    settings = settings.model_copy(update={"facilities": {**settings.facilities, Facility.POOL: pool}})
    saturday = settings.windows(5)[0]
    assert closed(settings, _a_swim(settings, week), 5, saturday) == "the pool is closed then"
    # Closed from Monday to Friday this week, and open on Saturday morning: the swims that fit go there.
    edits = WeekEdits(hours={"pool": {**dict.fromkeys(range(5), []), 5: hours("7:00–12:00")}})
    assert closed(week_settings(settings, edits), _a_swim(settings, week), 5, saturday) is None
    after = plan_week(settings, week, edits)
    swims = on_day(after, Sport.SWIM)
    assert set(swims) == {5}
    assert all(minute_of(p.start) >= 7 * 60 and minute_of(p.end) <= 12 * 60 for p in swims[5])
    assert_hard_rules(settings, after, hours=edits.hours)
    with pytest.raises(AssertionError):
        assert_hard_rules(settings, after)  # by the pattern alone, a swim on Saturday is in a closed pool


def _a_swim(settings: Settings, week):
    return next(p.session for p in plan_week(settings, week).placements if p.session.sport is Sport.SWIM)


def test_no_home_training_on_a_day_sends_the_ride_elsewhere(settings, week):
    base = plan_week(settings, week)
    day = min(p.day for p in base.placements if p.session.sport is Sport.BIKE and p.indoor)
    edits = WeekEdits(hours={HOME: {day: []}})
    after = plan_week(settings, week, edits, last_solve=base, today=week.start)
    assert not [p for p in after.placements if p.day == day and p.session.sport is Sport.BIKE and p.indoor]
    assert_hard_rules(settings, after, hours=edits.hours)


def test_the_next_week_is_planned_with_the_usual_hours(settings, one_worker):
    # Two solves of the same week are compared: pinned, the solver returns the same one of the equally good weeks.
    one_worker(0)
    weeks = season(settings)
    this, following = weeks[5], weeks[6]
    edits = WeekEdits(hours={"pool": dict.fromkeys(range(7), [])})
    changed = plan_week(settings, this, edits)
    assert not on_day(changed, Sport.SWIM)
    usual = plan_week(settings, following, previous_week=plan_week(settings, this))
    after = plan_week(settings, following, WeekEdits(), previous_week=plan_week(settings, this))
    assert on_day(after, Sport.SWIM) and sorted(on_day(after, Sport.SWIM)) == sorted(on_day(usual, Sport.SWIM))
    assert_hard_rules(settings, after)


def test_reset_this_week_takes_the_hours_still_ahead_off(settings):
    edits = WeekEdits(hours={"pool": {1: [], 4: []}, "gym": {5: hours("9:00–12:00")}})
    after = edits.reset(settings, 3, 0, set(), set())
    assert after.hours == {"pool": {1: []}}


@pytest.mark.parametrize("number", [2, 9, 14, 20, 27])
def test_the_hard_rules_hold_across_the_season_with_hours_changed(settings, number):
    """Weeks of the default season with a closed pool day, a gym on holiday hours and a morning without home
    training: every hard rule holds, read with the days' own hours."""
    weeks = season(settings)
    week = weeks[min(number, len(weeks) - 2)]
    edits = WeekEdits(hours={"pool": {1: [], 4: hours("11:30–13:30")}, "gym": {3: hours("12:00–16:00")}, HOME: {6: []}})
    schedule = plan_week(settings, week, edits)
    assert_hard_rules(settings, schedule, hours=edits.hours)


def test_a_days_own_hours_hold_for_every_plan_of_a_week_solved_over_several(one_worker):
    """Two invented plans in one solve: the pool closed on two days this week moves the swims of both off them."""
    one_worker(0)
    primary = Settings()
    other = Settings(
        race_type="sprint", race_name="Harbour Sprint", race_date=date(2027, 5, 9), plan_start=date(2027, 2, 1)
    )
    start = season(other)[1].start
    parts = [
        PlanPart("plan-1", "Half Ironman", primary, next(w for w in season(primary) if w.start == start)),
        PlanPart("plan-2", "Harbour Sprint", other, next(w for w in season(other) if w.start == start)),
    ]
    usual = plan_weeks(parts)
    swims = on_day(usual, Sport.SWIM)
    assert {p.session.plan for ps in swims.values() for p in ps} == {"", "plan-2"}
    shut = sorted(swims)[:2]
    edits = WeekEdits(hours={"pool": dict.fromkeys(shut, [])})
    with pytest.raises(AssertionError):
        assert_hard_rules(primary, usual, hours=edits.hours)
    after = plan_weeks(parts, edits)
    assert not set(on_day(after, Sport.SWIM)) & set(shut)
    assert_hard_rules(primary, after, hours=edits.hours)
    # A closed day changes where a plan's sessions go, not which sessions it has.
    assert secondary_sessions(parts[1], edits)[0] == secondary_sessions(parts[1], None)[0]
