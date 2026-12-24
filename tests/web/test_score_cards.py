"""What the Season page says fitness, fatigue and form mean, and what they say now. Every figure is invented."""

from datetime import date, timedelta

import pytest

from tri_planner.training.load import LoadDay, SeasonLoad
from tri_planner.web.score_cards import score_cards

TODAY = date(2027, 2, 23)


def cards(fitness: float, fatigue: float, before: float = 60, floor: float = -30, settled: bool = True, race: int = 40):
    last = TODAY + timedelta(days=race)
    days = [LoadDay(TODAY - timedelta(days=7), 0, before, before, False), LoadDay(TODAY, 0, fitness, fatigue, False)]
    days += [LoadDay(last, 0, 80, 60, True)] if race else []
    load = SeasonLoad(days, days[1], LoadDay(last, 0, 90, 70, True), True, {}, settled=settled)
    return {c.key: c for c in score_cards(load, TODAY, floor)}


@pytest.mark.parametrize(
    ("before", "says"),
    [(60.4, "about the same as a week ago."), (55, "up 5 from a week ago."), (66, "down 6 from a week ago.")],
)
def test_fitness_is_compared_with_the_athletes_own_last_week(before, says):
    assert cards(60, 60, before)["fitness"].now == says


@pytest.mark.parametrize(
    ("fatigue", "over", "form"),
    [
        (62, "about level with your fitness.", "about level."),
        (80, "20 over your fitness.", "tired from training."),
        (90, "30 over your fitness.", "tired from training."),  # at the floor, not under it
        (95, "35 over your fitness.", "very tired."),
        (45, "15 under your fitness.", "fresher than usual."),
    ],
)
def test_fatigue_and_form_say_the_same_thing_in_two_ways(fatigue, over, form):
    c = cards(60, fatigue)
    assert c["fatigue"].now == over and c["form"].now == f"{form} Race day is projected at +20."


def test_the_scale_follows_the_athletes_own_floor():
    ranges = [r for r, _ in cards(60, 82, floor=-20)["form"].scale]
    assert ranges == ["Above 0", "0 to −20", "Below −20"]
    assert cards(60, 82, floor=-20)["form"].now.startswith("very tired.")
    assert [r for r, _ in cards(60, 60, floor=0)["form"].scale] == ["Above 0", "Below 0"]


def test_early_on_it_says_the_figure_is_still_settling():
    assert "still settling" in cards(12, 30, settled=False)["fitness"].now


def test_race_day_and_days_outside_the_plan():
    assert "projected" not in cards(60, 60, race=0)["form"].now
    assert score_cards(SeasonLoad([], None, LoadDay(TODAY, 0, 0, 0, True), False, {}), TODAY, -30) == []
