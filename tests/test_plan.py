from datetime import date

import pytest

from tri_planner.plan import Phase, Sport, season, sessions_for
from tri_planner.settings import Settings, StrengthStyle


def test_season_counts_back_from_race_day(settings):
    weeks = season(settings)
    assert len(weeks) == 28
    assert weeks[0].start == date(2026, 12, 7)
    assert weeks[-1].start == date(2027, 6, 14) and weeks[-1].race_week
    counts = {p: sum(w.phase is p for w in weeks) for p in Phase}
    assert counts == {Phase.PREP: 4, Phase.BASE: 12, Phase.BUILD: 8, Phase.PEAK: 2, Phase.TAPER: 2}


def test_weekly_hours_match_the_design(settings):
    hours = [w.hours for w in season(settings)]
    assert hours == [
        10, 11, 11, 9,
        12, 12.5, 13, 9, 12.5, 13, 13.5, 9.5, 13, 13.5, 14, 10,
        14, 14.5, 15, 10.5, 14.5, 15, 15, 10.5,
        15, 13,
        10, 6,
    ]  # fmt: skip
    assert [w.number for w in season(settings) if w.recovery] == [4, 8, 12, 16, 20, 24]


def test_session_minutes_add_up_to_the_week(settings):
    for week in season(settings):
        if week.race_week:
            continue
        minutes = sum(s.minutes for s in sessions_for(settings, week) if s.endurance)
        assert abs(minutes - week.hours * 60) <= 20, (week.number, minutes)


def test_build_turns_the_long_ride_into_a_brick(settings):
    weeks = season(settings)
    build = next(w for w in weeks if w.phase is Phase.BUILD)
    sessions = sessions_for(settings, build)
    brick = [s for s in sessions if s.sport is Sport.BRICK]
    assert len(brick) == 1 and brick[0].long and brick[0].minutes <= 255


def test_recovery_weeks_have_no_hard_sessions(settings):
    for week in season(settings):
        if week.recovery:
            assert not any(s.hard for s in sessions_for(settings, week))


def test_strength_by_phase_and_style(settings):
    weeks = season(settings)
    base = next(w for w in weeks if w.phase is Phase.BASE and not w.recovery)
    strength = [s for s in sessions_for(settings, base) if s.sport is Sport.STRENGTH]
    assert len(strength) == 3 and all(s.legs and s.minutes == 60 for s in strength)

    upper = settings.model_copy(update={"strength_style": StrengthStyle.ONE_UPPER})
    strength = [s for s in sessions_for(upper, base) if s.sport is Sport.STRENGTH]
    assert [s.legs for s in strength] == [True, True, False]

    race = weeks[-1]
    assert not [s for s in sessions_for(settings, race) if s.sport is Sport.STRENGTH]


def test_too_short_a_plan_is_refused():
    with pytest.raises(ValueError):
        season(Settings(plan_start=date(2027, 6, 1)))
