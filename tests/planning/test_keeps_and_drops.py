"""What a week gives up when not everything fits, and where a kept session can stay: days away, a test's day, a race
that moves onto it, and a week whose caps what is done already goes over (synthetic data only)."""

from datetime import date, time, timedelta

import pytest
from rules import assert_hard_rules
from test_away import design_settings

from tri_planner.core.settings import Routine, Settings, Window
from tri_planner.planning.options import drop_cost
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Away, AwayThing, Keep, WeekEdits, plan_week
from tri_planner.planning.planner_details import Explainer
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import FixedEvent, FixedKind, Pin, ScheduleRequest
from tri_planner.replanning.service import choose, solve_week
from tri_planner.storage.store import Store

MONDAY = date(2027, 6, 7)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=time.fromisoformat(start), end=time.fromisoformat(end))


def only(day: int, *windows: Window) -> list[list[Window]]:
    return [list(windows) if d == day else [] for d in range(7)]


def tight() -> Settings:
    """75 minutes on weekdays and 3.5 hours on weekend mornings: the long weeks don't fit."""
    return Settings(routine=Routine(weekdays=[w("M", "06:00", "07:15")], weekends=[w("M", "07:00", "10:30")]))


# Key sessions are protected.


def test_a_long_ride_is_not_dropped_for_two_easy_sessions():
    ride = Session("bike-1", Sport.BIKE, "Long ride", 180, key=True, long=True, priority=100)
    run = Session("run-1", Sport.RUN, "Easy run", 40, priority=10)
    swim = Session("swim-1", Sport.SWIM, "Easy swim", 30, priority=5)
    s = Settings()
    schedule = solve(s, ScheduleRequest(MONDAY, [ride, run, swim], windows=only(5, w("M", "08:00", "10:30"))))
    assert [p.session.id for p in schedule.placements] == ["bike-1"]


def test_a_key_session_costs_more_than_every_other_session_together():
    key = Session("bike-1", Sport.BIKE, "Intervals", 60, Intensity.HARD, key=True, priority=20)
    others = [Session(f"x-{i}", Sport.RUN, "Easy run", 40, priority=35) for i in range(9)]
    req = ScheduleRequest(MONDAY, [key, *others])
    assert drop_cost(req, key) > sum(drop_cost(req, s) for s in others)
    # Without a key session at stake, priority decides before how many go.
    strength, *easy = [Session(str(i), Sport.RUN, "", 40, priority=p) for i, p in enumerate((100, 15, 15))]
    req = ScheduleRequest(MONDAY, [strength, *easy])
    assert drop_cost(req, strength) > sum(drop_cost(req, s) for s in easy)


def test_a_session_put_somewhere_in_a_draft_is_not_dropped_for_a_key_one():
    key = Session("bike-1", Sport.BIKE, "Long ride", 60, key=True, long=True, priority=100)
    easy = Session("run-1", Sport.RUN, "Easy run", 60, priority=10)
    req = ScheduleRequest(MONDAY, [key, easy], pinned={"run-1": Pin(5, "M", time(8))})
    assert drop_cost(req, easy) > drop_cost(req, key)


@pytest.mark.parametrize("number", [11, 21])
def test_a_tight_week_drops_easy_sessions_and_keeps_the_key_ones(number):
    s = tight()
    week = next(x for x in season(s) if x.number == number)
    schedule = plan_week(s, week)
    assert schedule.dropped and not [x.name for x in schedule.dropped if x.key]
    assert_hard_rules(s, schedule)


# Keeps on days away.


def _gym_day(schedule, days=range(7)):
    return next(p for p in schedule.placements if p.session.sport is Sport.STRENGTH and p.day in days)


def test_kept_gym_strength_leaves_a_day_away_without_a_gym():
    s = Settings()
    week = season(s)[3]
    first = plan_week(s, week)
    lift = _gym_day(first)
    away = Away(days=[lift.day], there=[AwayThing.RUN_OUTDOORS])
    edits = WeekEdits(away=[away], keep=[Keep.of(lift)])
    after = plan_week(s, week, edits, last_solve=first)
    now = next((p for p in after.placements if p.session.id == lift.session.id), None)
    assert now is None or now.day != lift.day or now.session.swapped_from
    assert_hard_rules(s, after, away=edits.away_map())


def test_a_kept_body_weight_session_stays_body_weight_while_away_and_is_gym_strength_at_home():
    s = Settings()
    week = season(s)[3]
    edits = WeekEdits(away=[Away(days=list(range(7)), there=[AwayThing.RUN_OUTDOORS])])
    first = plan_week(s, week, edits)
    swapped = _gym_day(first)
    assert swapped.session.swapped_from
    edits.keep = [Keep.of(swapped)]
    after = plan_week(s, week, edits, last_solve=first)
    now = next(p for p in after.placements if p.session.id == swapped.session.id)
    assert (now.day, now.start, now.session.name) == (swapped.day, swapped.start, swapped.session.name)
    assert_hard_rules(s, after, away=edits.away_map())
    # Home again: there is no body-weight version any more.
    home = plan_week(s, week, WeekEdits(keep=edits.keep), last_solve=after)
    assert not next(p for p in home.placements if p.session.id == swapped.session.id).session.swapped_from


# Keeps by a test.


def test_keep_it_here_on_switched_strength_keeps_the_switch_and_the_tests(tmp_path):
    store = Store(tmp_path / "t.db")
    s = store.settings()
    week = next(x for x in season(s) if x.test)
    today = week.start - timedelta(days=2)
    first = solve_week(store, week, today)
    switched = [p for p in first.placements if p.session.switched_from]
    assert switched
    tests = {p.session.id: (p.day, p.start) for p in first.placements if p.session.test}
    p = switched[0]
    if any(d["session"] == p.session.id for d in first.decisions):
        choose(store, week, p.session.id, "keep", today)
        after = store.schedule(week.start)
    else:
        after = plan_week(s, week, WeekEdits(keep=[Keep.of(p)]), last_solve=first)
    now = next(q for q in after.placements if q.session.id == p.session.id)
    assert (now.day, now.start, now.session.name) == (p.day, p.start, p.session.name)
    assert {q.session.id: (q.day, q.start) for q in after.placements if q.session.test} == tests
    assert_hard_rules(s, after)


def test_a_keep_saved_before_versions_still_reads():
    k = Keep.model_validate({"session": "x", "weekday": 1, "window": "M", "start": "06:00", "indoor": True})
    assert k.version == "" and k.pin.version == ""


# A race that moves onto a keep.


def test_a_keep_gives_way_to_the_race_on_its_day():
    run = Session("run-1", Sport.RUN, "Short shakeout run", 20, priority=5, eve=True)
    race = FixedEvent(5, time(8), 300, FixedKind.RACE, "Race")
    s = Settings()
    req = ScheduleRequest(MONDAY, [run], fixed=[race], kept={"run-1": Pin(5, "Evening", time(17), None, False)})
    windows = [[w("Evening", "16:00", "20:00")] for _ in range(7)]
    schedule = solve(s, ScheduleRequest(**{**vars(req), "windows": windows}))
    assert [p.day for p in schedule.placements if p.day < 5]  # placed, on a day before the race
    assert_hard_rules(s, schedule, windows=windows)


# What is done goes over a cap.


def _strength(i: int) -> Session:
    return Session(f"strength-{i}", Sport.STRENGTH, "Strength: full body", 45, legs=True, priority=35)


def test_done_sessions_over_a_lower_cap_still_bind_the_days_after():
    s = design_settings(run_minutes=30)
    s.max_sessions_per_day = 1
    s.commute = None
    run, swim, bike = (
        Session("run-1", Sport.RUN, "Easy run", 30),
        Session("swim-1", Sport.SWIM, "Easy swim", 30),
        Session("bike-1", Sport.BIKE, "Easy ride", 30),
    )
    windows = [[w("Day", "06:00", "20:00")] for _ in range(7)]
    locked = {
        "strength-1": Pin(0, "Day", time(6), 45, True),
        "run-1": Pin(0, "Day", time(9), 30, False),
        "swim-1": Pin(0, "Day", time(12), 30, True),
    }
    sessions = [_strength(1), run, swim, bike, _strength(2)]
    # Only today and tomorrow are open: full body again tomorrow would work the same muscles two days running.
    req = ScheduleRequest(
        MONDAY, sessions, windows=[*windows[:2], [], [], [], [], []], locked=locked, opens=13 * 60, first_open_day=0
    )
    schedule = solve(s, req)
    at = {p.session.id: p.day for p in schedule.placements}
    assert {sid: at[sid] for sid in locked} == dict.fromkeys(locked, 0)
    assert "strength-2" not in at  # dropped, and asked about, rather than two days running
    assert at["bike-1"] == 1  # Monday holds more than the most already
    assert not Explainer.for_schedule(s, req, schedule).base.breaches


@pytest.mark.parametrize("done_day", [2, 4])
def test_a_week_with_fewer_sessions_a_day_from_midweek_keeps_every_rule(done_day):
    s = Settings()
    week = season(s)[5]
    first = plan_week(s, week)
    today = week.start + timedelta(days=done_day)
    s.max_sessions_per_day = 1
    after = plan_week(s, week, last_solve=first, today=today)
    done = {p.session.id: (p.day, p.start) for p in first.placements if p.day < done_day}
    assert {p.session.id: (p.day, p.start) for p in after.placements if p.session.id in done} == done
    for day in range(done_day, 7):
        assert len(after.on(day)) <= max(1, len([f for f in after.fixed if f.day == day]))
    muscles = [set().union(*(p.session.muscles for p in after.placements if p.day == d)) for d in range(7)]
    assert not any(muscles[d] & muscles[d + 1] for d in range(6))
