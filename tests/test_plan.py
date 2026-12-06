from datetime import date, timedelta

import pytest
from rules import assert_hard_rules

from tri_planner.plan import Phase, Sport, keep_finished_weeks, next_monday, season, sessions_for
from tri_planner.planner import day_before, plan_week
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


def _weeks_before_race(weeks: int, **kw) -> Settings:
    race = date(2027, 6, 20)  # a Sunday; its Monday is June 14
    return Settings(race_date=race, plan_start=date(2027, 6, 14) - timedelta(weeks=weeks - 1), **kw)


def _counts(weeks) -> dict[Phase, int]:
    return {p: n for p in Phase if (n := sum(w.phase is p for w in weeks))}


@pytest.mark.parametrize(
    ("total", "counts"),
    [
        (6, {Phase.BUILD: 3, Phase.PEAK: 1, Phase.TAPER: 2}),
        (12, {Phase.BUILD: 8, Phase.PEAK: 2, Phase.TAPER: 2}),
        (20, {Phase.BASE: 8, Phase.BUILD: 8, Phase.PEAK: 2, Phase.TAPER: 2}),
        (28, {Phase.PREP: 4, Phase.BASE: 12, Phase.BUILD: 8, Phase.PEAK: 2, Phase.TAPER: 2}),
        (40, {Phase.PREP: 4, Phase.BASE: 24, Phase.BUILD: 8, Phase.PEAK: 2, Phase.TAPER: 2}),
        (52, {Phase.PREP: 4, Phase.BASE: 36, Phase.BUILD: 8, Phase.PEAK: 2, Phase.TAPER: 2}),
    ],
)
def test_phases_follow_the_lead_time(total, counts):
    weeks = season(_weeks_before_race(total))
    assert len(weeks) == total and weeks[-1].race_week and weeks[-1].start == date(2027, 6, 14)
    assert _counts(weeks) == counts
    order = list(Phase)
    assert [order.index(w.phase) for w in weeks] == sorted(order.index(w.phase) for w in weeks)


@pytest.mark.parametrize("total", [6, 12, 20, 40, 52])
def test_every_week_of_any_lead_time_keeps_the_hard_rules(total):
    settings = _weeks_before_race(total)
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        assert not schedule.dropped, (total, week.number, [s.name for s in schedule.dropped])
        previous = schedule


@pytest.mark.parametrize("total", [8, 20, 33, 52])
def test_recovery_every_fourth_week_within_a_phase(total):
    weeks = season(_weeks_before_race(total))
    for phase in (Phase.PREP, Phase.BASE, Phase.BUILD):
        mine = [w for w in weeks if w.phase is phase]
        assert [i for i, w in enumerate(mine) if w.recovery] == list(range(3, len(mine), 4))


def test_a_long_lead_time_adds_prep_then_repeats_base_blocks():
    prep = [_counts(season(_weeks_before_race(n))).get(Phase.PREP, 0) for n in range(24, 53)]
    assert max(prep) == 6 and all(p <= 6 for p in prep)
    base = [_counts(season(_weeks_before_race(n)))[Phase.BASE] for n in range(31, 53)]
    assert all(b % 4 == 0 for b in base) and base[-1] == 36


@pytest.mark.parametrize("total", [5, 53])
def test_lead_times_outside_6_to_52_weeks_are_refused(total):
    with pytest.raises(ValueError, match="6 to 52 weeks"):
        season(_weeks_before_race(total))


def test_the_default_start_is_the_next_monday():
    assert next_monday(date(2026, 12, 6)) == date(2026, 12, 7)  # Sunday
    assert next_monday(date(2026, 12, 7)) == date(2026, 12, 7)  # Monday
    assert next_monday(date(2026, 12, 9)) == date(2026, 12, 14)


def test_changing_the_race_date_keeps_finished_weeks_and_re_plans_the_rest(settings):
    today = date(2027, 3, 3)  # week 13, in Base
    before = season(settings)
    planned = {w.start for w in before}
    later = settings.model_copy(update={"race_date": date(2027, 8, 29)})  # ten weeks later
    kept = keep_finished_weeks(settings, later, today, planned)
    after = season(kept)
    finished = [w for w in before if w.start + timedelta(days=7) <= today]
    assert len(finished) == 12
    assert [(w.start, w.phase, w.hours, w.recovery) for w in after[:12]] == [
        (w.start, w.phase, w.hours, w.recovery) for w in finished
    ]
    assert len(after) == 38 and after[-1].race_week
    order = list(Phase)
    assert [order.index(w.phase) for w in after] == sorted(order.index(w.phase) for w in after)
    assert Phase.PREP not in {w.phase for w in after[12:]}
    # Base continues its blocks: the recovery cadence carries on from the finished weeks.
    base = [w for w in after if w.phase is Phase.BASE]
    assert [i for i, w in enumerate(base) if w.recovery] == list(range(3, len(base), 4))


def test_an_earlier_race_keeps_finished_weeks_and_shortens_what_is_left(settings):
    today = date(2027, 3, 3)
    planned = {w.start for w in season(settings)}
    sooner = settings.model_copy(update={"race_date": date(2027, 5, 9)})  # race week May 3: 22 weeks
    after = season(keep_finished_weeks(settings, sooner, today, planned))
    assert len(after) == 22
    assert _counts(after[12:]) == {Phase.BUILD: 6, Phase.PEAK: 2, Phase.TAPER: 2}


def test_past_weeks_that_were_never_planned_follow_the_new_settings(settings):
    today = date(2027, 3, 3)
    later = settings.model_copy(update={"race_date": date(2027, 8, 29)})
    assert keep_finished_weeks(settings, later, today, planned=set()).finished_weeks == []
