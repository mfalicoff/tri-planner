from datetime import date, timedelta

import pytest
from rules import assert_hard_rules

from tri_planner.core.settings import Settings, StrengthSplit
from tri_planner.planning.plan import (
    keep_finished_weeks,
    last_test_week,
    next_monday,
    next_test_week,
    season,
    sessions_for,
)
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.races import TEST_MINUTES, TESTS
from tri_planner.planning.sessions import Phase, Sport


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
        10, 4.5,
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


def test_recovery_weeks_have_no_hard_sessions_but_their_tests(settings):
    for week in season(settings):
        if week.recovery:
            hard = {s.name for s in sessions_for(settings, week) if s.hard}
            assert hard == (set(TESTS.values()) if week.test else set())


def test_test_weeks_in_prep_and_closing_each_base_and_build_block(settings):
    weeks = season(settings)
    tested = [w.number for w in weeks if w.test]
    # Prep is weeks 1-4, Base 5-16, Build 17-24; recovery every 4th week of each phase.
    assert tested == [2, 8, 12, 16, 20, 24]
    assert next_test_week(weeks, date(2027, 1, 20)).number == 8
    assert last_test_week(weeks, date(2027, 1, 20)).number == 2


def test_a_test_week_holds_the_three_tests_as_hard_key_sessions(settings):
    for week in season(settings):
        sessions = sessions_for(settings, week)
        tests = [s for s in sessions if s.name in TESTS.values()]
        if not week.test:
            assert not tests
            continue
        assert sorted(s.sport for s in tests) == sorted([Sport.SWIM, Sport.BIKE, Sport.RUN])
        for s in tests:
            assert s.hard and s.key and s.minutes >= TEST_MINUTES[s.sport]
        names = {s.name for s in sessions}
        assert not names & {"Threshold intervals (CSS)", "Sweet-spot intervals", "Tempo or hills", "Race-pace run"}


def test_a_plan_without_prep_tests_in_its_first_week():
    settings = Settings(race_date=date(2027, 6, 20), plan_start=date(2027, 4, 26))
    weeks = season(settings)
    assert Phase.PREP not in {w.phase for w in weeks}
    assert weeks[0].test


@pytest.mark.parametrize("week_number", [2, 8, 24])
def test_test_weeks_keep_the_hard_rules(settings, week_number):
    week = season(settings)[week_number - 1]
    schedule = plan_week(settings, week)
    assert_hard_rules(settings, schedule)
    placed = {p.session.name for p in schedule.placements}
    assert set(TESTS.values()) <= placed


def test_strength_by_phase_and_split(settings):
    weeks = season(settings)
    base = next(w for w in weeks if w.phase is Phase.BASE and not w.recovery)
    strength = [s for s in sessions_for(settings, base) if s.sport is Sport.STRENGTH]
    assert len(strength) == 3 and all(s.legs and s.minutes == 60 for s in strength)
    assert {s.name for s in strength} == {"Strength: full body"}

    upper = settings.model_copy(update={"strength_split": StrengthSplit.UPPER_LOWER})
    strength = [s for s in sessions_for(upper, base) if s.sport is Sport.STRENGTH]
    assert [(s.name, s.legs) for s in strength] == [
        ("Strength: lower", True),
        ("Strength: upper", False),
        ("Strength: lower", True),
    ]

    ppl = settings.model_copy(update={"strength_split": StrengthSplit.PUSH_PULL_LEGS, "strength_sessions": 6})
    strength = [s for s in sessions_for(ppl, base) if s.sport is Sport.STRENGTH]
    assert [s.name.removeprefix("Strength: ") for s in strength] == ["legs", "push", "pull"] * 2
    assert [s.legs for s in strength] == [True, False, False] * 2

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


def test_no_strength_sessions(settings):
    none = settings.model_copy(update={"strength_sessions": 0})
    for week in season(none):
        assert not [s for s in sessions_for(none, week) if s.sport is Sport.STRENGTH], week.number


@pytest.mark.parametrize(
    ("n", "counts"),
    [
        # (Base, Base recovery, Build at the most hours, Peak, Taper, race week)
        (1, (1, 1, 1, 1, 1, 0)),
        (2, (2, 1, 1, 1, 1, 0)),
        (3, (3, 2, 2, 2, 1, 0)),
        (5, (5, 4, 4, 2, 1, 0)),
        (6, (6, 5, 5, 2, 1, 0)),
    ],
)
def test_phases_lower_the_strength_count(settings, n, counts):
    weeks = season(settings)
    picks = (
        next(w for w in weeks if w.phase is Phase.BASE and not w.recovery),
        next(w for w in weeks if w.phase is Phase.BASE and w.recovery),
        next(w for w in weeks if w.phase is Phase.BUILD and w.hours >= settings.max_hours),
        next(w for w in weeks if w.phase is Phase.PEAK),
        next(w for w in weeks if w.phase is Phase.TAPER),
        weeks[-1],
    )
    mine = settings.model_copy(update={"strength_sessions": n})
    got = tuple(len([s for s in sessions_for(mine, w) if s.sport is Sport.STRENGTH]) for w in picks)
    assert got == counts


def test_push_pull_legs_never_puts_legs_before_a_long_session(settings):
    ppl = settings.model_copy(update={"strength_split": StrengthSplit.PUSH_PULL_LEGS, "strength_sessions": 4})
    previous = None
    for week in season(ppl)[:12]:
        schedule = plan_week(ppl, week, previous_week=previous)
        assert_hard_rules(ppl, schedule, day_before(previous))
        long_days = {p.day for p in schedule.placements if p.session.long}
        for p in schedule.placements:
            if p.session.name == "Strength: legs":
                assert p.day + 1 not in long_days, (week.number, p.day)
        previous = schedule


def test_a_five_session_week_solves_or_says_what_it_drops(settings):
    five = settings.model_copy(update={"strength_split": StrengthSplit.PUSH_PULL_LEGS, "strength_sessions": 5})
    week = next(w for w in season(five) if w.phase is Phase.BASE and not w.recovery)
    schedule = plan_week(five, week)
    assert_hard_rules(five, schedule)
    placed = [p.session for p in schedule.placements if p.session.sport is Sport.STRENGTH]
    dropped = [s for s in schedule.dropped if s.sport is Sport.STRENGTH]
    assert len(placed) + len(dropped) == 5 and placed
    for s in schedule.dropped:
        assert any(note.startswith(f"Dropped: {s.name}") for note in schedule.tradeoffs)
