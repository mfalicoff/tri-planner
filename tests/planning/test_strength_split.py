"""Strength on two days running when the sessions work different muscles (MAZ-471): an upper/lower or push, pull
and legs split fits 5 sessions a week, full body never goes on days running, leg strength keeps off the day before a
long session or a bike or run test, and a session that still fits no day says why. Synthetic data only."""

import time as clock
from datetime import date

import pytest
from rules import assert_hard_rules
from test_hard_activity_day import TODAY, athlete

from tri_planner.core.settings import Facility, FacilityHours, Routine, Settings, Window, parse_clock
from tri_planner.planning.plan import StrengthSplit, season, sessions_for, strength_parts, week_split
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.sessions import ALL_MUSCLES, Intensity, Session, Sport, strength_muscles
from tri_planner.planning.solver import solve
from tri_planner.planning.week_rules import across_days
from tri_planner.planning.week_types import DayBefore, ScheduleRequest

BUILD = date(2027, 1, 18)  # a Build week of the 70.3 in the owner's week shape


def strength(sid: str, part: str, minutes: int = 45) -> Session:
    return Session(
        sid,
        Sport.STRENGTH,
        f"Strength: {part}",
        minutes,
        Intensity.EASY,
        legs=part in ("legs", "lower", "full body"),
        priority=35,
    )


def lifts(schedule):
    return sorted((p.day, p.session.part) for p in schedule.placements if p.session.sport is Sport.STRENGTH)


def test_muscle_groups():
    assert strength_muscles("full body") == ALL_MUSCLES
    assert strength_muscles("upper") == strength_muscles("upper body and core") == {"push", "pull"}
    assert strength_muscles("lower") == strength_muscles("legs") == {"legs"}
    assert not strength_muscles("push") & strength_muscles("pull")
    assert strength_muscles("something new") == ALL_MUSCLES  # unknown: works everything


def test_more_full_body_sessions_than_fit_apart_become_an_upper_lower_split():
    assert week_split(StrengthSplit.FULL_BODY, 3) is StrengthSplit.FULL_BODY
    assert week_split(StrengthSplit.FULL_BODY, 5) is StrengthSplit.UPPER_LOWER
    assert week_split(StrengthSplit.PUSH_PULL_LEGS, 5) is StrengthSplit.PUSH_PULL_LEGS
    assert strength_parts(StrengthSplit.FULL_BODY, 5) == ["lower", "upper", "lower", "upper", "lower"]
    settings = Settings(strength_sessions=5)
    week = next(w for w in season(settings) if w.phase.value == "Base" and not w.recovery)
    sessions = [s for s in sessions_for(settings, week) if s.sport is Sport.STRENGTH]
    assert len(sessions) == 5 and {s.part for s in sessions} == {"lower", "upper"}
    assert "upper/lower split, not full body" in sessions[0].trade_off


@pytest.mark.parametrize("split", [StrengthSplit.PUSH_PULL_LEGS, StrengthSplit.FULL_BODY, StrengthSplit.UPPER_LOWER])
def test_the_owner_week_holds_five_strength_sessions_at_the_gym_in_the_mornings(split):
    settings = athlete()
    settings.strength_split = split
    week = next(w for w in season(settings) if w.start == BUILD)
    assert week.phase.value == "Build" and week.hours < settings.max_hours
    started = clock.perf_counter()
    schedule = plan_week(settings, week, today=TODAY)
    assert clock.perf_counter() - started < 5
    assert_hard_rules(settings, schedule)
    placed = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH]
    assert len(placed) == 5 and not [s for s in schedule.dropped if s.sport is Sport.STRENGTH]
    # The gym is open in the day only: every session is in a morning window.
    assert all(p.window == "Morning" for p in placed)
    days = [p.day for p in placed]
    assert any(b - a == 1 for a, b in zip(sorted(days), sorted(days)[1:], strict=False))  # days running


def test_full_body_never_goes_on_days_running():
    settings = Settings(activities=[])
    sessions = [strength(f"strength-{i}", "full body", 30) for i in range(1, 5)]
    schedule = solve(settings, ScheduleRequest(BUILD, sessions, windows=settings.routine.week()))
    days = sorted(p.day for p in schedule.placements)
    assert all(b - a > 1 for a, b in zip(days, days[1:], strict=False))
    assert len(days) == 4 and len(schedule.dropped) == 0
    # After full body on Sunday, Monday takes none.
    after = solve(
        settings,
        ScheduleRequest(BUILD, sessions, windows=settings.routine.week(), before=DayBefore(strength=True)),
    )
    assert 0 not in {p.day for p in after.placements}
    assert len(after.placements) == 3


def test_monday_takes_what_sunday_didnt_work():
    settings = Settings(activities=[])
    upper = strength("strength-1", "upper", 30)
    before = DayBefore(strength=True, strength_muscles=("legs",))
    one_day = Routine(
        weekdays=[], weekends=[], days={0: [Window(name="Morning", start=parse_clock("6:00"), end=parse_clock("8:00"))]}
    )
    settings.routine = one_day
    schedule = solve(settings, ScheduleRequest(BUILD, [upper], windows=one_day.week(), before=before))
    assert [p.day for p in schedule.placements] == [0]
    lower = strength("strength-1", "lower", 30)
    schedule = solve(settings, ScheduleRequest(BUILD, [lower], windows=one_day.week(), before=before))
    assert not schedule.placements


def test_day_before_keeps_sundays_muscles():
    settings = athlete()
    weeks = [w for w in season(settings) if w.start >= BUILD][:2]
    first = plan_week(settings, weeks[0], today=TODAY)
    sunday = {m for p in first.placements if p.day == 6 for m in p.session.muscles}
    assert set(day_before(first).strength_muscles) == sunday
    second = plan_week(settings, weeks[1], previous_week=first, today=TODAY)
    assert_hard_rules(settings, second, day_before(first))


def test_leg_strength_the_day_before_a_bike_or_run_test_is_no_hard_rule():
    """Tired legs (MAZ-474) is a soft cost the athlete decides, not a rule across days that refuses a day."""
    test = Session(
        "run-1",
        Sport.RUN,
        "Run test: 30-minute time trial (threshold pace)",
        50,
        Intensity.HARD,
        key=True,
        test=True,
        priority=60,
    )
    legs = strength("strength-1", "legs")
    assert across_days(legs, 2, [_at(test, 3)], [], None) is None
    assert across_days(test, 3, [_at(legs, 2)], [], None) is None
    assert across_days(strength("strength-2", "push"), 2, [_at(test, 3)], [], None) is None


def _at(session, day):
    from datetime import time

    from tri_planner.planning.week_types import Placement

    return Placement(session, day, "Morning", time(6), session.minutes, True, False)


def test_a_dropped_strength_session_names_the_rule_for_each_day():
    # Six sessions, the gym closed at weekends: not all fit, and Trade-offs says why day by day.
    settings = athlete()
    settings.strength_sessions = 6
    settings.facilities[Facility.GYM] = FacilityHours.from_text("6:30–14:00", "")
    week = next(w for w in season(settings) if w.start == BUILD)
    schedule = plan_week(settings, week, today=TODAY)
    assert_hard_rules(settings, schedule)
    dropped = [s for s in schedule.dropped if s.sport is Sport.STRENGTH]
    assert dropped
    for s in dropped:
        line = next(t for t in schedule.tradeoffs if t.startswith(f"Dropped: {s.name}"))
        assert "No window fit it" not in line
        assert "strength is already on that day" in line
        assert "the gym is closed then" in line or "the gym is open" in line
