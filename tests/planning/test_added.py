"""A session the athlete adds on top of the plan (`planning/added.py`): where one fits, what a built workout is, and
what the week holds of it (synthetic data)."""

from datetime import date, time

import pytest

from tri_planner.core.settings import Settings, Window
from tri_planner.planning import added
from tri_planner.planning.added import Added, BuiltStep
from tri_planner.planning.plan import season
from tri_planner.planning.planner import WeekEdits, fixed_events
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.planning.workouts import for_session, summary

MONDAY = date(2027, 1, 4)
EVENING = [Window(name="Evening", start=time(17), end=time(20))]


def quick_run(**kw) -> Added:
    return Added(
        **{"id": "1", "weekday": 2, "start": time(18), "minutes": 45, "sport": Sport.RUN, "name": "Easy run"} | kw
    )


def week(placements=(), fixed=()) -> Schedule:
    return Schedule(MONDAY, list(placements), list(fixed), dropped=[], tradeoffs=[], cost=0, optimal=True)


def test_free_time_is_a_window_without_its_sessions_activities_and_blocked_time():
    ride = Placement(
        Session("bike-1", Sport.BIKE, "Easy ride", 60), 2, "Evening", time(17, 30), 60, indoor=True, shortened=False
    )
    blocked = FixedEvent(2, time(19), 30, FixedKind.BLOCKED, "Busy")
    spans = added.free_spans(EVENING, week([ride], [blocked]), 2)
    assert spans == [(17 * 60, 17 * 60 + 30), (18 * 60 + 30, 19 * 60), (19 * 60 + 30, 20 * 60)]
    # Another day's sessions don't take this day's time, and nothing is free before the day opens.
    assert added.free_spans(EVENING, week([ride], [blocked]), 3) == [(17 * 60, 20 * 60)]
    assert added.free_spans(EVENING, week(), 2, opens=19 * 60 + 50) == []


def test_a_time_outside_the_free_time_or_too_long_for_it_is_refused_in_plain_words():
    spans = [(17 * 60, 18 * 60)]
    assert added.refusal(spans, 17 * 60, 60) is None
    assert "isn't free" in added.refusal(spans, 16 * 60, 30)
    assert added.refusal(spans, 17 * 60 + 30, 45).startswith("Only 30 min are free")


def test_an_added_session_is_in_the_week_as_something_already_there_and_not_in_its_planned_hours():
    a = quick_run()
    event = added.event(a)
    assert (event.day, event.start, event.minutes, event.label) == (2, time(18), 45, "Easy run")
    assert event.added == "1" and event.added_sport == "run" and event.by_sport == {}
    schedule = week(fixed=[event])
    assert schedule.planned_minutes == 0 and schedule.added_minutes == 45
    (p,) = schedule.added
    assert (p.session.id, p.session.sport, p.day, p.start, p.minutes) == ("added-1", Sport.RUN, 2, time(18), 45)
    # The time it takes is no longer free for another.
    assert added.free_spans(EVENING, schedule, 2) == [(17 * 60, 18 * 60), (18 * 60 + 45, 20 * 60)]


def test_the_weeks_edits_hand_every_added_session_to_the_planner():
    edits = WeekEdits(added=[quick_run(), quick_run(id="2", weekday=4, sport=Sport.SWIM, name="Easy swim")])
    settings = Settings()
    first = season(settings)[0]
    edits = edits.model_copy(update={"added": edits.added})
    events = [f for f in fixed_events(settings, first, edits) if f.added]
    assert [(f.added, f.added_sport, f.day) for f in events] == [("1", "run", 2), ("2", "swim", 4)]
    assert added.new_id(edits.added) == "3"


def test_only_the_librarys_workouts_that_fit_the_length_are_offered():
    names = [name for name, _ in added.offered(Sport.RUN, 45)]
    assert names[0] == "Easy run" and "Threshold intervals" in names
    # Too short for a hard session with its warm-up and cool-down.
    assert all(i is not Intensity.HARD for _, i in added.offered(Sport.RUN, 15))
    for sport in added.SPORTS:
        for name, _ in added.offered(sport, 60):
            a = quick_run(sport=sport, name=name, minutes=60)
            assert for_session(a.session(), 105).steps, name


def test_a_built_workout_is_as_long_as_its_steps_and_as_hard_as_its_zones():
    steps = [BuiltStep(amount=10, zone=2), BuiltStep(amount=4, zone=4, repeats=4, rest=2), BuiltStep(amount=10, zone=2)]
    w = added.built(Sport.RUN, steps)
    assert added.built_minutes(Sport.RUN, steps) == 42
    assert added.zone_minutes(w)[4] == 16
    assert added.built_intensity(w) is Intensity.HARD
    easy = added.built(Sport.BIKE, [BuiltStep(amount=40, zone=2)])
    assert added.built_intensity(easy) is Intensity.EASY
    tempo = added.built(Sport.BIKE, [BuiltStep(amount=10, zone=2), BuiltStep(amount=15, zone=3)])
    assert added.built_intensity(tempo) is Intensity.MODERATE


def test_a_built_session_keeps_its_own_workout_for_its_page_and_the_watch():
    steps = [BuiltStep(amount=10, zone=2), BuiltStep(amount=3, zone=5, repeats=5, rest=2)]
    a = quick_run(name="5 × 3 min hard", minutes=33, intensity=Intensity.HARD, steps=steps)
    session = a.session()
    assert for_session(session, None) is session.built
    assert "5 × 3 min" in summary(session.built, Settings())


def test_a_swim_is_built_in_metres_with_rests_at_the_wall():
    steps = [BuiltStep(amount=300, zone=2), BuiltStep(amount=100, zone=4, repeats=6, rest=20)]
    minutes = added.built_minutes(Sport.SWIM, steps, 105)
    assert 15 <= minutes <= 25
    assert "6 × 100 m" in summary(added.built(Sport.SWIM, steps, 105), Settings())


def test_a_run_or_ride_in_the_dark_is_indoors_and_a_swim_always():
    light = (8 * 60, 17 * 60)
    assert added.indoors(Sport.RUN, 16 * 60, 45, light) is False
    assert added.indoors(Sport.RUN, 16 * 60 + 30, 45, light) is True
    assert added.indoors(Sport.RUN, 6 * 60, 45, None) is False
    assert added.indoors(Sport.SWIM, 12 * 60, 45, light) is True


def test_a_hard_session_beside_the_day_is_named():
    hard = Placement(
        Session("run-2", Sport.RUN, "Tempo run", 50, Intensity.HARD),
        3,
        "Evening",
        time(17),
        50,
        indoor=False,
        shortened=False,
    )
    assert added.hard_beside(week([hard]), 2) == (3, "Tempo run", "a hard run")
    assert added.hard_beside(week([hard]), 5) is None
    mine = added.event(quick_run(intensity=Intensity.HARD))
    assert added.hard_beside(week(fixed=[mine]), 2, own="1") is None
    assert added.hard_beside(week(fixed=[mine]), 2, own="2") == (2, "Easy run", "a hard session")


def test_too_many_repeats_are_not_a_step():
    with pytest.raises(ValueError):
        BuiltStep(amount=1, zone=3, repeats=added.MOST_REPEATS + 1)
