"""While running builds up from the athlete's own (`Week.run_hours`), a test week's run test and the long run's floor
fit the week's running instead of outgrowing it, and Trade-offs says why (synthetic data only)."""

from datetime import date

from rules import assert_hard_rules
from test_race_change import swimmer

from tri_planner.core.settings import Settings
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.races import RUN_TEST, TEST_MINUTES
from tri_planner.planning.sessions import Phase, Sport, Week


def runs(settings: Settings, week: Week):
    return [s for s in sessions_for(settings, week) if s.sport is Sport.RUN]


def test_a_test_week_with_little_running_has_no_run_test_and_says_why():
    settings = swimmer()
    week = season(settings)[0]
    assert week.test and week.run_hours == 0.75
    mine = runs(settings, week)
    assert not any(s.name == RUN_TEST for s in mine)
    # The run sessions hold about the week's 45 minutes, not a 50-minute test on top of the long run.
    assert sum(s.minutes for s in mine) <= 45
    long = next(s for s in mine if s.long)
    assert "No run test this test week" in long.trade_off
    assert f"the {TEST_MINUTES[Sport.RUN]}-minute test and the long run" in long.trade_off


def test_the_long_run_floor_follows_the_week_while_running_builds_up():
    settings = Settings()
    week = Week(6, date(2027, 1, 18), Phase.BASE, 8, recovery=False, race_week=False, run_hours=0.75)
    mine = runs(settings, week)
    long = next(s for s in mine if s.long)
    assert long.minutes < 60 and sum(s.minutes for s in mine) <= 45
    assert "Long run shorter than the race's usual 60 min" in long.trade_off
    # Without a ramp the race's floor holds, and nothing is said.
    plain = next(s for s in runs(settings, Week(6, date(2027, 1, 18), Phase.BASE, 8, False, False)) if s.long)
    assert plain.minutes >= 60 and not plain.trade_off


def test_a_test_week_whose_running_holds_the_test_keeps_it():
    settings = Settings()
    week = Week(4, date(2027, 1, 4), Phase.BASE, 8, recovery=True, race_week=False, test=True, run_hours=2.0)
    mine = runs(settings, week)
    assert any(s.name == RUN_TEST for s in mine)
    assert not any("No run test" in s.trade_off for s in mine)


def test_the_swimmers_season_keeps_the_rules():
    settings = swimmer()
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        previous = schedule
