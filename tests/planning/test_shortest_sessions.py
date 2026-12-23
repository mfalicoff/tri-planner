"""Every session is long enough to be worth doing: a key run or ride with room for its main set, a pool session of
half an hour, and a sport whose minutes can't hold every session drops the least important one, saying so."""

from datetime import date

import pytest
from rules import assert_hard_rules

from tri_planner.core.settings import Settings
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.races import SHORTEST_KEY, SHORTEST_SWIM, fit_sport, shortest
from tri_planner.planning.sessions import Intensity, Phase, Session, Sport, Week
from tri_planner.planning.workouts import Part, for_session, tempo, workout


def _olympic() -> Settings:
    """The second QA persona: an Olympic distance on 6 to 8 hours a week."""
    return Settings(
        race_type="olympic", min_hours=6, max_hours=8, plan_start=date(2027, 2, 1), race_date=date(2027, 6, 20)
    )


def _work_minutes(w, label: str) -> float:
    return sum(s.repeats * s.seconds for s in w.steps if s.part is Part.MAIN and s.label == label) / 60


def _base_week(hours: float, run_hours: float | None = None) -> Week:
    return Week(6, date(2027, 1, 18), Phase.BASE, hours, recovery=False, race_week=False, run_hours=run_hours)


def test_a_small_run_week_keeps_a_tempo_worth_doing():
    # QA case: a Base week with about 1 h 40 of running gave a 25-minute "key" tempo of 2 × 1 min.
    settings = Settings()
    runs = [s for s in sessions_for(settings, _base_week(8, run_hours=100 / 60)) if s.sport is Sport.RUN]
    tempo_run = next(s for s in runs if s.name == "Tempo or hills")
    assert tempo_run.key and tempo_run.minutes >= SHORTEST_KEY[Sport.RUN]
    assert _work_minutes(for_session(tempo_run), "tempo") >= 20
    assert sum(s.minutes for s in runs) == pytest.approx(100, abs=5)


def test_a_short_tempo_shrinks_its_warm_up_before_its_work():
    w = tempo(25)
    warm = sum(s.total_seconds for s in w.steps if s.part is Part.WARM_UP) / 60
    assert warm == 10  # not the usual 15
    assert _work_minutes(w, "tempo") >= 8  # not 2 × 1 min
    assert w.total_seconds == 25 * 60
    # A full-length tempo keeps its 15-minute warm-up.
    assert sum(s.total_seconds for s in tempo(60).steps if s.part is Part.WARM_UP) == 15 * 60


@pytest.mark.parametrize("minutes", [40, 45, 50])
def test_key_sessions_at_their_shortest_hold_about_20_minutes_of_work(minutes):
    assert _work_minutes(workout("Tempo or hills", Sport.RUN, Intensity.HARD, minutes), "tempo") >= 16
    if minutes >= SHORTEST_KEY[Sport.BIKE]:
        ride = workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, minutes)
        assert _work_minutes(ride, "sweet spot") >= 20


def test_no_fifteen_minute_swim_in_a_six_to_eight_hour_olympic_season():
    # QA case: week 1 held a 15-minute technique swim and a 25-minute endurance swim.
    settings = _olympic()
    for week in season(settings):
        if week.race_week:
            continue
        swims = [s for s in sessions_for(settings, week) if s.sport is Sport.SWIM]
        assert all(s.minutes >= SHORTEST_SWIM for s in swims), (week.number, [(s.name, s.minutes) for s in swims])


def test_a_dropped_swim_goes_into_the_endurance_swim_and_says_so():
    settings = _olympic()
    week = season(settings)[0]
    swims = [s for s in sessions_for(settings, week) if s.sport is Sport.SWIM]
    assert "Technique and drills" not in {s.name for s in swims}
    endurance = next(s for s in swims if s.name == "Endurance swim")
    assert endurance.trade_off.startswith("No technique and drills (")
    assert "went to the endurance swim" in endurance.trade_off
    schedule = plan_week(settings, week)
    assert endurance.trade_off in schedule.tradeoffs


@pytest.mark.parametrize("make", [Settings, _olympic], ids=["default", "olympic-6-8h"])
def test_every_session_of_a_season_is_worth_doing_and_within_the_week(make):
    settings = make()
    for week in season(settings):
        if week.race_week:
            continue
        sessions = [s for s in sessions_for(settings, week) if s.endurance]
        short = [(s.name, s.minutes) for s in sessions if s.sport is not Sport.BRICK and s.minutes < shortest(s)]
        assert not short, (week.number, short)
        assert sum(s.minutes for s in sessions) <= week.hours * 60 + 20 + sum(s.minutes for s in sessions if s.test)


def test_the_olympic_season_keeps_the_hard_rules():
    settings = _olympic()
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        previous = schedule


def _s(sport: Sport, name: str, minutes: int, n: int, **kw) -> Session:
    return Session(id=f"{sport.value}-{n}", sport=sport, name=name, minutes=minutes, **kw)


def test_minutes_freed_go_to_the_easy_session_before_the_key_one():
    swims = [
        _s(Sport.SWIM, "Technique and drills", 20, 1, priority=15),
        _s(Sport.SWIM, "Endurance swim", 25, 2, priority=25),
        _s(Sport.SWIM, "Threshold intervals (CSS)", 40, 3, intensity=Intensity.HARD, key=True, priority=50),
    ]
    out = {s.name: s for s in fit_sport(swims, Sport.SWIM, 85)}
    assert set(out) == {"Endurance swim", "Threshold intervals (CSS)"}
    assert out["Endurance swim"].minutes == 45 and out["Threshold intervals (CSS)"].minutes == 40
    assert out["Endurance swim"].trade_off == (
        "No technique and drills (20 min) this week: 85 min of swimming can't hold every swim at a length worth "
        "doing, so its time went to the endurance swim."
    )


def test_a_key_session_under_its_shortest_takes_the_dropped_easy_one():
    runs = [
        _s(Sport.RUN, "Long run", 60, 1, key=True, long=True, priority=100),
        _s(Sport.RUN, "Tempo or hills", 25, 2, intensity=Intensity.HARD, key=True, priority=50),
        _s(Sport.RUN, "Easy run with strides", 15, 3, priority=15),
    ]
    out = {s.name: s for s in fit_sport(runs, Sport.RUN, 100)}
    assert set(out) == {"Long run", "Tempo or hills"}
    assert out["Tempo or hills"].minutes == 40 and out["Long run"].minutes == 60
    assert "went to the tempo or hills" in out["Tempo or hills"].trade_off


def test_a_sport_that_fits_is_left_as_it_is():
    rides = [_s(Sport.BIKE, "Long ride", 120, 1, long=True, key=True), _s(Sport.BIKE, "Endurance ride", 60, 2)]
    assert fit_sport(rides, Sport.BIKE, 180) == rides


def test_a_long_session_and_a_test_are_never_dropped():
    runs = [
        _s(Sport.RUN, "Long run", 60, 1, key=True, long=True, priority=100),
        _s(Sport.RUN, "Run test: 30-minute time trial (threshold pace)", 50, 2, key=True, test=True, priority=60),
        _s(Sport.RUN, "Easy run with strides", 15, 3, priority=15),
    ]
    out = fit_sport(runs, Sport.RUN, 110)
    assert [s.name for s in out] == [runs[0].name, runs[1].name]
    # Its time goes to the long run, not into the test.
    assert out[0].minutes == 75 and out[1].minutes == 50
    assert out[0].trade_off.endswith("so its time went to the long run.")
