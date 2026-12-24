"""What the Season page's fitness, fatigue and form mean and what they say now (docs/design/screens/season.html:
explain-fitness, explain-fatigue, explain-form). Each figure is a button; `static/score-cards.js` opens its card.

The words follow docs/training-science.md ("Training load"): keep the two in step.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from ..training.load import FITNESS_DAYS, SeasonLoad
from .load_chart import signed

# Form within this many points of 0 is "about level": a day's training moves it by as much.
LEVEL = 5
SETTLING = f"still settling. It counts up from zero over the first {FITNESS_DAYS // 7} weeks of recorded training."


@dataclass(frozen=True)
class ScoreCard:
    key: str  # "fitness"
    name: str
    value: str
    meaning: tuple[str, ...]
    now: str
    scale: tuple[tuple[str, str], ...] = ()
    load: bool = True  # whether it says what load is


def score_cards(load: SeasonLoad, today: date, form_floor: float) -> list[ScoreCard]:
    """The three cards, or none on a day outside the plan."""
    if load.today is None:
        return []
    fitness, fatigue, form = round(load.today.fitness), round(load.today.fatigue), round(load.today.form)
    before = next((d for d in load.days if d.day == today - timedelta(days=7)), None)
    return [
        ScoreCard(
            "fitness",
            "Fitness",
            str(fitness),
            (
                "The training your body is used to: your average load a day over about the last 6 weeks, with recent "
                "days counting most.",
                "It climbs slowly with steady training and drops slowly without it. Compare it with your own past "
                "weeks, not with other people.",
            ),
            _since(fitness - round(before.fitness)) if load.settled and before else "" if load.settled else SETTLING,
        ),
        ScoreCard(
            "fatigue",
            "Fatigue",
            str(fatigue),
            (
                "How much you have trained lately: your average load a day over about the last 7 days.",
                "It jumps after hard days and falls after a few easy ones. Above your fitness, you are training more "
                "than you are used to.",
            ),
            "about level with your fitness."
            if abs(form) <= LEVEL
            else f"{abs(form)} {'under' if form > 0 else 'over'} your fitness.",
        ),
        ScoreCard(
            "form",
            "Form",
            signed(load.today.form),
            ("How fresh you are: fitness minus fatigue.",),
            _form_now(form, form_floor)
            + (f" Race day is projected at {signed(load.race.form)}." if today < load.days[-1].day else ""),
            _scale(form_floor),
            load=False,
        ),
    ]


def _since(change: int) -> str:
    if abs(change) <= 1:
        return "about the same as a week ago."
    return f"{'up' if change > 0 else 'down'} {abs(change)} from a week ago."


def _form_now(form: int, floor: float) -> str:
    if form < floor:
        return "very tired."
    if abs(form) <= LEVEL:
        return "about level."
    return "fresher than usual." if form > 0 else "tired from training."


def _scale(floor: float) -> tuple[tuple[str, str], ...]:
    """Form's ranges, the lowest from the athlete's own floor (`AdaptationThresholds.form_floor`)."""
    low = signed(floor)
    between = ((f"0 to {low}", "Tired from training, normal while you build"),) if round(floor) < 0 else ()
    return (
        ("Above 0", "Fresher than usual, as before a race"),
        *between,
        (f"Below {low}", "Very tired: the app cuts next week's hours"),
    )
