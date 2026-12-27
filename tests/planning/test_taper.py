"""The taper, Peak's race rehearsal and race week, for every distance (docs/training-science.md, "Taper")."""

from datetime import date, time

import pytest
from rules import assert_hard_rules

from tri_planner.core.settings import (
    ActivityIntensity,
    ActivityTime,
    OtherActivity,
    Routine,
    Settings,
    Window,
    parse_clock,
)
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.races import race_type
from tri_planner.planning.sessions import Phase, Sport
from tri_planner.planning.trade_offs import hard_with_long_note
from tri_planner.planning.week_types import FixedKind

# Each distance with the hours of an athlete training for it.
RACES = {
    "sprint": (4, 7),
    "olympic": (6, 10),
    "70.3": (8, 12),
    "ironman": (14, 18),
}


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def _settings(race: str, **kw) -> Settings:
    lo, hi = RACES[race]
    return Settings(
        race_type=race,
        race_date=date(2027, 7, 11),
        plan_start=date(2026, 12, 14),
        min_hours=lo,
        max_hours=hi,
        **kw,
    )


def _ironman() -> Settings:
    """An Ironman in 30 weeks at 14–18 h, bike the weaker sport, mornings on weekdays and two windows at weekends."""
    return _settings(
        "ironman",
        weaker_sports=["bike"],
        routine=Routine(
            weekdays=[w("Morning", "6:00", "12:30")],
            weekends=[w("Morning", "6:30", "13:00"), w("Evening", "16:00", "19:00")],
        ),
    )


def _solve(settings: Settings, first: int):
    """The weeks from week `first` (1-based) to race week, solved in order."""
    weeks = season(settings)
    previous = plan_week(settings, weeks[first - 2])
    out = []
    for week in weeks[first - 1 :]:
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        out.append((week, schedule))
        previous = schedule
    return out


def _longest_before(settings: Settings) -> tuple[int, int]:
    """The longest ride (a brick's ride part at least) and run of the weeks before the taper."""
    race = race_type(settings)
    ride = run = 0
    for week in season(settings):
        if week.phase is Phase.TAPER:
            break
        for s in sessions_for(settings, week):
            if s.sport is Sport.BIKE:
                ride = max(ride, s.minutes)
            elif s.sport is Sport.BRICK:
                ride = max(ride, s.minutes - race.caps.brick_run)
            elif s.sport is Sport.RUN and s.long:
                run = max(run, s.minutes)
    return ride, run


@pytest.mark.parametrize("race", list(RACES))
def test_no_taper_session_is_longer_than_the_long_sessions_before_it(race):
    settings = _settings(race)
    ride, run = _longest_before(settings)
    for week in season(settings):
        if week.phase is not Phase.TAPER or week.race_week:
            continue
        for s in sessions_for(settings, week):
            if s.sport is Sport.BIKE:
                assert s.minutes <= ride, (week.number, s.name, s.minutes, ride)
            if s.sport is Sport.RUN:
                assert s.minutes <= run, (week.number, s.name, s.minutes, run)


def test_the_ironman_taper_keeps_its_long_sessions_on_weekend_mornings_one_a_day():
    settings = _ironman()
    ride, run = _longest_before(settings)
    taper = [(wk, sch) for wk, sch in _solve(settings, 27) if wk.phase is Phase.TAPER and not wk.race_week]
    assert len(taper) == 2
    for week, schedule in taper:
        longs = [p for p in schedule.placements if p.session.long]
        assert {p.session.name for p in longs} == {"Race-pace ride", "Race-pace run"}, week.number
        assert len({p.day for p in longs}) == 2, f"week {week.number}: the ride and the run on one day"
        for p in longs:
            assert p.day >= 5, (week.number, p.session.name, p.day)
            assert p.start < time(12), (week.number, p.session.name, p.start)
            assert p.session.minutes <= (ride if p.session.sport is Sport.BIKE else run)
    # The taper keeps cutting: the second week's long sessions are shorter than the first's.
    first, second = ({p.session.name: p.session.minutes for p in s.placements if p.session.long} for _, s in taper)
    assert all(second[name] < first[name] for name in first)


@pytest.mark.parametrize("race", list(RACES))
def test_race_week_scales_with_the_race_and_plans_its_target(race):
    settings = _settings(race)
    week = season(settings)[-1]
    assert week.race_week
    sessions = sessions_for(settings, week)
    planned = sum(s.minutes for s in sessions)
    # The Week page's target is what the week plans.
    assert abs(planned - week.hours * 60) <= 5, (planned, week.hours)
    names = [s.name for s in sessions]
    run = "Race-pace repeats" if race in ("sprint", "olympic") else "Race-pace run"  # a short run leg: in repeats
    assert "Race-pace ride" in names and run in names and "Ride with race-pace openers" in names
    assert any(s.sport is Sport.SWIM for s in sessions)


def test_an_ironman_race_week_is_more_than_a_sprint_s():
    sprint, ironman = (sessions_for(_settings(r), season(_settings(r))[-1]) for r in ("sprint", "ironman"))

    def minutes(sessions, name):
        return next(s.minutes for s in sessions if s.name == name)

    assert minutes(ironman, "Race-pace ride") >= 60 > minutes(sprint, "Race-pace ride")
    assert minutes(ironman, "Race-pace run") > minutes(sprint, "Race-pace repeats")
    assert sum(s.sport is Sport.SWIM for s in ironman) >= 2
    assert sum(s.minutes for s in ironman) > 2 * sum(s.minutes for s in sprint)


@pytest.mark.parametrize("race", list(RACES))
def test_race_week_rides_early_and_keeps_the_day_before_for_openers(race):
    settings = _settings(race)
    week = season(settings)[-1]
    schedule = plan_week(settings, week)
    assert_hard_rules(settings, schedule)
    race_day = next(f.day for f in schedule.fixed if f.kind is FixedKind.RACE)
    for p in schedule.placements:
        if p.session.key:
            assert p.day < race_day - 2, (p.session.name, p.day)
        if p.session.eve:
            assert p.day == race_day - 1, (p.session.name, p.day)
    assert any(p.session.sport is Sport.BIKE and p.day < race_day - 2 for p in schedule.placements)


def _half_peak() -> Settings:
    """A 70.3 at 8–12 h with a hard hockey game on Tuesday evenings: a week with little room for hard sessions."""
    hockey = OtherActivity(
        name="Hockey",
        intensity=ActivityIntensity.HARD,
        minutes=75,
        times=[ActivityTime(weekday=1, start=time(20, 30))],
    )
    return _settings(
        "70.3",
        weaker_sports=["swim"],
        activities=[hockey],
        routine=Routine(
            weekdays=[w("Morning", "5:30", "8:00"), w("Evening", "17:45", "21:30")],
            weekends=[w("Morning", "7:00", "12:00")],
        ),
    )


@pytest.mark.parametrize("race", list(RACES))
def test_nothing_hard_or_long_the_day_before_the_race_rehearsal(race):
    settings = _half_peak() if race == "70.3" else _settings(race)
    peak = [wk for wk in season(settings) if wk.phase is Phase.PEAK]
    assert peak
    for week, schedule in _solve(settings, peak[0].number):
        if week.phase is not Phase.PEAK:
            continue
        rehearsal = next(p for p in schedule.placements if p.session.rehearsal)
        for p in schedule.placements:
            if p.day == rehearsal.day - 1:
                assert not p.session.long, (week.number, p.session.name)
                assert not (p.session.endurance and p.session.hard), (week.number, p.session.name)


def test_trade_offs_say_why_a_hard_session_shares_the_long_day(settings):
    for week in season(settings):
        schedule = plan_week(settings, week)
        for day in range(7):
            todays = [p for p in schedule.placements if p.day == day]
            long = next((p for p in todays if p.session.long), None)
            hard = next((p for p in todays if p.session.hard and p.session.endurance and not p.session.long), None)
            if long is None or hard is None:
                continue
            note = hard_with_long_note(schedule, hard, long)
            assert note in schedule.tradeoffs
            assert note.startswith(f"{['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][day]} has ")
            # Every other day is accounted for.
            for other in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"):
                assert other in note
            return
    pytest.skip("no week puts a hard session on a long day")
