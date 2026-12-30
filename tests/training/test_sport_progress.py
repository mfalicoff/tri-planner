"""Which sports are behind their plan (`training/sport_progress.py`). Synthetic data only."""

from datetime import date, timedelta

import pytest

from tri_planner.planning.sessions import Sport
from tri_planner.training.sport_progress import SportWeek, behind

FIRST = date(2027, 1, 4)
PLAN = {"swim": 90, "bike": 240, "run": 150}


def weeks(*done: dict[str, float], planned: dict[str, float] = PLAN) -> list[SportWeek]:
    return [SportWeek(FIRST + timedelta(weeks=i), planned, d) for i, d in enumerate(done)]


def test_a_sport_done_at_half_its_plan_is_behind_and_the_others_are_not():
    found = behind(weeks(*[PLAN | {"run": 75}] * 3))
    assert [b.sport for b in found] == [Sport.RUN]
    assert (found[0].planned, found[0].done, found[0].share) == (450, 225, 0.5)
    assert found[0].short == found[0].weeks == tuple(FIRST + timedelta(weeks=i) for i in range(3))


def test_every_sport_behind_comes_back_the_furthest_behind_first():
    found = behind(weeks(*[{"swim": 45, "bike": 60, "run": 100}] * 2))
    assert [b.sport for b in found] == [Sport.BIKE, Sport.SWIM, Sport.RUN]


def test_one_bad_week_is_not_behind_however_bad():
    assert behind(weeks(PLAN, PLAN | {"run": 0}, PLAN)) == []


def test_two_short_weeks_made_up_for_in_the_third_are_not_behind():
    assert behind(weeks(PLAN | {"run": 100}, PLAN | {"run": 100}, PLAN | {"run": 250})) == []


def test_one_week_to_judge_says_nothing():
    assert behind([]) == behind(weeks({})) == []


@pytest.mark.parametrize(("run", "is_behind"), [(112, True), (113, False)])
def test_behind_starts_under_three_quarters_of_the_plan(run, is_behind):
    assert bool(behind(weeks(*[PLAN | {"run": run}] * 3))) is is_behind


def test_a_sport_with_little_planned_is_not_behind_over_a_few_minutes():
    assert behind(weeks(*[{"run": 10}] * 3, planned={"run": 25})) == []


def test_a_sport_that_is_not_planned_is_never_behind():
    assert behind(weeks({}, {}, planned={"strength": 100})) == []


def test_training_made_up_in_a_week_that_planned_none_counts():
    made_up = [*weeks({"run": 40}, {"run": 40}, planned={"run": 100})]
    made_up.append(SportWeek(FIRST + timedelta(weeks=2), {"run": 0}, {"run": 200}))
    assert behind(made_up) == []
