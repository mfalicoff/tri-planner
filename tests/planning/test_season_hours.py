"""Weekly hours across the season (synthetic settings only): the ramp carries on through finished weeks, any drop
below the week before has a reason, and the Week page's hours rows and header give one clear target."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from tri_planner.core.settings import FinishedWeek, Settings, StartingVolume
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Change, ChangeKind, Rule, WeekEdits, adjusted_week
from tri_planner.planning.sessions import Phase, Week
from tri_planner.replanning import adaptation

FIRST = date(2026, 11, 2)  # a Monday


def late_start(**kw) -> Settings:
    """A 70.3 with an 8–12 h range for an athlete measured at about 6 h a week before the plan."""
    volume = StartingVolume(hours=6.1, weeks=6, run_hours=1.5, before=FIRST)
    return Settings(
        plan_start=FIRST, race_date=date(2027, 5, 23), min_hours=8, max_hours=12, starting_volume=volume, **kw
    )


def finished(weeks: list[Week], count: int, **hours: float) -> list[FinishedWeek]:
    """The first ``count`` weeks as finished weeks, as `plan.keep_finished_weeks` keeps them; ``hours`` overrides a
    week's hours by its number (``w6=8``)."""
    out = []
    for w in weeks[:count]:
        h = hours.get(f"w{w.number}", w.hours)
        out.append(FinishedWeek(start=w.start, phase=w.phase.value, hours=h, recovery=w.recovery))
    return out


def unexplained_drops(weeks: list[Week]) -> list[int]:
    return [
        w.number
        for prev, w in zip(weeks, weeks[1:], strict=False)
        if w.hours < prev.hours and not (w.recovery or w.race_week or w.phase is Phase.TAPER) and not w.lower_why
    ]


@pytest.mark.parametrize("count", [1, 3, 4, 5, 6, 9])
def test_finished_weeks_dont_reset_the_ramp(count):
    settings = late_start()
    whole = season(settings)
    kept = season(settings.model_copy(update={"finished_weeks": finished(whole, count)}))
    # The weeks still to plan are those of the season as if nothing had been kept (running's cap included).
    assert [(w.hours, w.run_hours) for w in kept[count:]] == [(w.hours, w.run_hours) for w in whole[count:]]


def test_the_ramp_carries_on_from_a_finished_week_above_the_start():
    """The QA case: week 6 was kept at 8 h; week 7 was capped at the 6 h measured before the plan."""
    settings = late_start()
    whole = season(settings)
    weeks = season(settings.model_copy(update={"finished_weeks": finished(whole, 6, w6=8.0)}))
    assert weeks[5].hours == 8.0
    assert weeks[6].hours >= 8.0 and weeks[6].lower_from is None
    assert unexplained_drops(weeks) == []


def test_after_a_finished_recovery_week_the_ramp_goes_on_from_the_loading_week_before():
    settings = late_start()
    whole = season(settings)
    recovery = next(w.index for w in whole if w.recovery)
    weeks = season(settings.model_copy(update={"finished_weeks": finished(whole, recovery + 1)}))
    # Not stuck at the recovery week's hours.
    assert weeks[recovery + 1].hours == whole[recovery + 1].hours > weeks[recovery].hours


def test_without_a_figure_finished_weeks_carry_on_as_planned():
    settings = Settings(plan_start=FIRST, race_date=date(2027, 5, 23), min_hours=8, max_hours=12)
    whole = season(settings)
    kept = season(settings.model_copy(update={"finished_weeks": finished(whole, 5)}))
    assert [w.hours for w in kept] == [w.hours for w in whole]


def test_a_figure_measured_after_the_plan_started_drops_the_week_with_its_reason():
    settings = Settings(plan_start=FIRST, race_date=date(2027, 5, 23), min_hours=8, max_hours=12)
    whole = season(settings)
    measured = StartingVolume(hours=5.0, weeks=6, run_hours=1.0, before=FIRST + timedelta(weeks=2))
    weeks = season(settings.model_copy(update={"finished_weeks": finished(whole, 2), "starting_volume": measured}))
    third = weeks[2]
    assert third.hours == 5.0 < weeks[1].hours and third.lower_from == weeks[1].hours
    assert third.lower_why == (
        "Your synced training measured 5 h a week before Nov 16: the weeks still to plan start from it and build again."
    )
    # Once a week planned from it is finished, the ramp carries on from there.
    later = season(settings.model_copy(update={"finished_weeks": finished(weeks, 4), "starting_volume": measured}))
    assert [w.hours for w in later] == [w.hours for w in weeks]
    assert unexplained_drops(later) == []


@pytest.mark.parametrize(
    "settings",
    [
        Settings(),
        late_start(),
        Settings(plan_start=FIRST, race_date=date(2027, 2, 14), min_hours=6, max_hours=8),
        Settings(plan_start=FIRST, race_date=date(2027, 10, 3), min_hours=10, max_hours=16, starting_hours_override=5),
    ],
    ids=["default", "late-start", "short", "long-override"],
)
def test_every_drop_has_a_reason(settings):
    weeks = season(settings)
    assert unexplained_drops(weeks) == []
    peak = [w for w in weeks if w.phase is Phase.PEAK]
    for w in peak[1:]:
        if w.lower_from is not None:
            assert w.lower_why == "Peak's second week eases off ahead of the taper."


def test_a_lower_hours_range_says_so():
    settings = late_start()
    whole = season(settings)
    lower = settings.model_copy(update={"max_hours": 7.0, "min_hours": 6.0, "finished_weeks": finished(whole, 8)})
    weeks = season(lower)
    dropped = next(w for w in weeks[8:] if w.lower_from is not None)
    assert dropped.lower_why == "Your weekly hours in Settings go up to 7 h."


# The Week page's hours rows


def hours_change(rule: Rule, hours: float, reason: str, carbs: bool = False) -> Change:
    return Change(rule=rule, kind=ChangeKind.HOURS, reason=reason, hours=hours, carbs=carbs)


WEEK = Week(index=6, start=FIRST + timedelta(weeks=6), phase=Phase.BASE, hours=6.5, recovery=False, race_week=False)
FORM = "Form is −31, under −30: fatigue is deep."
RAMP = "Fitness rose 7.8 in 7 days, more than 7."


def test_two_hours_rules_on_one_week_make_one_row():
    edits = WeekEdits(changes=[hours_change(Rule.RAMP, 6.0, RAMP), hours_change(Rule.FATIGUE, 5.4, FORM)])
    (row,) = adaptation.hours_rows(WEEK, edits)
    assert row.what == "Hours cut to 5.4 from 6.5"
    assert row.why == f"{FORM} The fast-ramp hold no longer matters." and row.undo == "fatigue"
    assert adjusted_week(WEEK, edits).hours == 5.4


def test_a_rule_that_wouldnt_lower_the_week_isnt_a_cut():
    """The QA case: "Hours cut to 8.1" and "hours held at 8.1" on a 6.5 h week."""
    edits = WeekEdits(
        changes=[
            hours_change(Rule.FATIGUE, 8.1, FORM),
            hours_change(Rule.FUELLING, 8.1, "You ate well under what you burned.", carbs=True),
        ]
    )
    (row,) = adaptation.hours_rows(WEEK, edits)
    assert row.what == "Carbohydrate targets raised a little" and row.icon == "nutrition" and row.undo == "fuelling"
    assert adjusted_week(WEEK, edits).hours == WEEK.hours


def test_a_hold_that_sets_the_hours_names_the_cut_it_overrides():
    edits = WeekEdits(changes=[hours_change(Rule.FATIGUE, 6.3, FORM), hours_change(Rule.RAMP, 6.0, RAMP)])
    (row,) = adaptation.hours_rows(WEEK, edits)
    assert row.what == "Hours held at 6 instead of 6.5" and row.undo == "ramp"
    assert row.why == f"{RAMP} The fatigue cut no longer matters."


def test_a_drop_in_the_season_is_a_row_without_undo():
    week = replace(WEEK, lower_from=8.0, lower_why="Peak's second week eases off ahead of the taper.")
    (row,) = adaptation.hours_rows(week, WeekEdits())
    assert row.what == "Hours down to 6.5 from 8 last week" and row.undo is None
    assert row.why == "Peak's second week eases off ahead of the taper."
