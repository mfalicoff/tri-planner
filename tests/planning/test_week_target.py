"""A week's swim, bike and run sessions add up to its target hours after each is rounded to 5 minutes
(`races.to_target`), so the Week header's planned hours don't run over the target unless a stated rule adds time."""

from datetime import date

import pytest

from tri_planner.core.settings import Settings
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.races import OVER_LEEWAY, REGISTRY, shortest, to_target
from tri_planner.planning.sessions import Intensity, Session, Sport


def endurance_minutes(sessions: list[Session]) -> int:
    return sum(s.minutes for s in sessions if s.endurance)


@pytest.mark.parametrize("race", list(REGISTRY))
@pytest.mark.parametrize("hours", [(3, 5), (5, 8), (8, 12), (10, 16)])
def test_every_week_adds_up_to_its_target_or_says_why(race, hours):
    lo, hi = hours
    s = Settings(race_type=race, min_hours=lo, max_hours=hi, race_date=date(2027, 6, 20), plan_start=date(2026, 11, 2))
    for week in season(s):
        if week.race_week:
            continue
        sessions = sessions_for(s, week)
        target = round(week.hours * 60 / 5) * 5
        total = endurance_minutes(sessions)
        assert total >= target or week.recovery or week.test, (race, hours, week.number)
        if week.test or week.recovery:
            # A test or recovery week stays light: close to its hours, whole sessions dropped when needed. Only its
            # tests, its long run and each sport's last session keep it further over.
            if total > target + OVER_LEEWAY:
                kept = [x for x in sessions if x.endurance and not x.test and not (x.long and x.sport is Sport.RUN)]
                assert all(sum(y.sport is x.sport for y in sessions if y.endurance) == 1 for x in kept), (
                    race,
                    hours,
                    week.number,
                )
            if total < target and not week.recovery:
                assert any("No " in x.trade_off and "stays within" in x.trade_off for x in sessions)
        if total > target:
            # Only a small week's tests and long sessions keep it over, and Trade-offs says by how much.
            note = f"This week's sessions come to {total - target} min over its {target / 60:g} h"
            assert any(note in x.trade_off for x in sessions), (race, hours, week.number)
        assert all(x.minutes >= shortest(x) for x in sessions if x.endurance), (race, hours, week.number)


def test_the_default_season_is_on_target_every_week():
    s = Settings()
    for week in season(s):
        if not week.race_week:
            assert endurance_minutes(sessions_for(s, week)) == week.hours * 60, week.number


def run(id: str, minutes: int, **kw) -> Session:
    return Session(id, Sport.RUN, id, minutes, Intensity.EASY, **kw)


def test_over_comes_off_the_longest_easy_session():
    sessions = [
        run("long", 90, long=True, key=True),
        run("easy-1", 45),
        run("easy-2", 30),
        Session("ride", Sport.BIKE, "Endurance ride", 40, Intensity.EASY),
    ]
    out = to_target(sessions, 195)
    assert [x.minutes for x in out] == [90, 35, 30, 40]


def test_under_goes_onto_an_easy_swim_or_ride_never_a_run():
    sessions = [run("easy", 45), Session("ride", Sport.BIKE, "Endurance ride", 60, Intensity.EASY)]
    out = to_target(sessions, 115)
    assert [x.minutes for x in out] == [45, 70]
    # With no swim or ride to take it, the week stays under rather than add running.
    assert [x.minutes for x in to_target([run("easy", 45)], 60)] == [45]


def test_a_test_and_a_long_session_dont_shrink_and_the_note_says_so():
    sessions = [run("long", 60, long=True, key=True), run("test", 50, key=True, test=True)]
    out = to_target(sessions, 90)
    assert [x.minutes for x in out] == [60, 50]
    assert "This week's sessions come to 20 min over its 1.5 h" in out[0].trade_off and not out[1].trade_off
