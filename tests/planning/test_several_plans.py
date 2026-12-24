"""Several plans in one weekly solve (`several_plans`, docs/training-science.md, "Several plans"): one solve over
every plan's week, the primary plan's sessions first, a shared load budget, phases lined up, legs shared between plans
and conflicts said by plan. Every hard rule keeps passing, and a week of one plan solves as it did. Synthetic data
only."""

from dataclasses import replace
from datetime import date, timedelta

import pytest
from rules import assert_asks_the_athlete, assert_hard_rules, assert_plan_rules

from tri_planner.core.settings import Settings, Window, parse_clock
from tri_planner.planning.options import drop_cost
from tri_planner.planning.plan import season
from tri_planner.planning.planned_load import placement_tss
from tri_planner.planning.planner import ChangeKind, WeekEdits, plan_week, week_sessions
from tri_planner.planning.planner_details import Explainer
from tri_planner.planning.sessions import Intensity, Phase, Session, Sport, Week
from tri_planner.planning.several_plans import (
    HOLD_SHARE,
    Budget,
    Combined,
    PlanPart,
    budget,
    combine,
    fit_budget,
    hold,
    plan_name,
    plan_weeks,
    report,
    secondary_sessions,
)
from tri_planner.planning.solver import solve
from tri_planner.planning.week_rules import across_plans, several_plans
from tri_planner.planning.week_types import FixedKind, Pin, ScheduleRequest

# Two invented plans over the same weeks: the default season, and a shorter race in the spring before it.
PRIMARY = Settings()
SECONDARY = Settings(
    race_type="sprint", race_name="Harbour Sprint", race_date=date(2027, 5, 9), plan_start=date(2027, 2, 1)
)


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    one_worker(0)


def week_of(settings: Settings, start: date) -> Week:
    return next(w for w in season(settings) if w.start == start)


def parts(start: date) -> list[PlanPart]:
    """The primary plan's week that starts on ``start`` and the secondary plan's, the primary first."""
    return [
        PlanPart("plan-1", "Half Ironman", PRIMARY, week_of(PRIMARY, start)),
        PlanPart("plan-2", "Harbour Sprint", SECONDARY, week_of(SECONDARY, start)),
    ]


SHARED = [w.start for w in season(SECONDARY)]  # the weeks both plans have
BASE = SHARED[1]  # a loading week of both


def test_a_session_knows_its_plan():
    assert Session("run-1", Sport.RUN, "Easy run", 40).plan == ""
    assert Session("plan-2/run-1", Sport.RUN, "Easy run", 40).plan == "plan-2"
    assert not several_plans(week_sessions(PRIMARY, week_of(PRIMARY, BASE), None))
    with pytest.raises(ValueError):
        PlanPart("a/b", "A plan", PRIMARY, week_of(PRIMARY, BASE))
    with pytest.raises(ValueError):
        combine([parts(BASE)[0], parts(BASE)[0]], None)
    assert plan_name(0, None, None) == "the primary plan" and plan_name(1, None, "Harbour Sprint") == "Harbour Sprint"


def test_one_solve_over_both_plans_keeps_every_hard_rule():
    found = parts(BASE)
    schedule = plan_weeks(found)
    assert_hard_rules(PRIMARY, schedule)
    assert_plan_rules(PRIMARY, schedule, {"plan-2"})
    assert_asks_the_athlete(PRIMARY, schedule.solved[0], schedule)
    assert {p.session.plan for p in schedule.placements} == {"", "plan-2"}
    # The primary plan's sessions are the ones a week of that plan alone has, each with its own id and priority.
    alone = {s.id: s for s in week_sessions(PRIMARY, found[0].week, None)}
    assert {s.id: s for s in schedule.solved[0].sessions if not s.plan} == alone
    # The primary plan goes first: when the week can't hold everything, a secondary plan gives up, and says so.
    assert schedule.dropped and all(s.plan == "plan-2" for s in schedule.dropped)
    assert any(t.startswith("Harbour Sprint gave up") for t in schedule.tradeoffs)
    assert all(schedule.drop_reasons[s.id].startswith("Harbour Sprint gave this up") for s in schedule.dropped)
    # Strength is the athlete's routine: in the week once, with the primary plan.
    assert all(not p.session.plan for p in schedule.placements if p.session.sport is Sport.STRENGTH)


def test_shared_weeks_keep_the_hard_rules_and_the_rules_between_plans():
    # Loading weeks of both plans and the secondary plan's race week. Two triathlon plans ask for far more than a
    # week holds (plans of the same sport are refused before the solve), and on one thread the fullest of their
    # weeks take long to prove best, so not every week is solved here.
    for start in SHARED[1::4]:
        schedule = plan_weeks(parts(start))
        assert_hard_rules(PRIMARY, schedule)
        assert_plan_rules(PRIMARY, schedule, {"plan-2"})
        assert all(s.plan for s in schedule.dropped), (start, [s.id for s in schedule.dropped])


def test_a_week_of_one_plan_solves_exactly_as_it_does_alone():
    week = week_of(PRIMARY, BASE)
    alone = plan_week(PRIMARY, week)
    one = plan_weeks([PlanPart("plan-1", "Half Ironman", PRIMARY, week)], recent={BASE - timedelta(1): 500.0})
    assert (one.placements, one.dropped, one.tradeoffs, one.cost) == (
        alone.placements,
        alone.dropped,
        alone.tradeoffs,
        alone.cost,
    )
    # Its sessions cost what they did to leave out: nothing between plans applies.
    req = alone.solved[0]
    assert not several_plans(req.sessions)
    assert_hard_rules(PRIMARY, one)


def test_a_primary_plans_session_costs_more_to_drop_than_every_secondary_one_together():
    primary = [
        Session("run-1", Sport.RUN, "Long run", 90, key=True, long=True, priority=100),
        Session("run-2", Sport.RUN, "Easy run", 30, priority=15),
    ]
    secondary = [
        Session("b/bike-1", Sport.BIKE, "Intervals", 60, Intensity.HARD, key=True, priority=50),
        Session("b/bike-2", Sport.BIKE, "Long ride", 180, key=True, long=True, priority=100),
        Session("b/bike-3", Sport.BIKE, "Recovery ride", 60, priority=15),
    ]
    both = ScheduleRequest(week_start=WEEK, sessions=primary + secondary, windows=WINDOWS, fixed=[])
    alone = replace(both, sessions=primary)
    assert drop_cost(both, primary[1]) > sum(drop_cost(both, s) for s in secondary)
    # Among a plan's own sessions the order is the one a week of one plan has: a key session over the others.
    assert drop_cost(both, secondary[0]) > drop_cost(both, secondary[2])
    assert drop_cost(both, primary[0]) > drop_cost(both, primary[1])
    # A week of one plan costs what it did.
    others = sum(drop_cost(both, s) for s in secondary)
    assert [drop_cost(both, s) - others for s in primary] == [drop_cost(alone, s) for s in primary]


def test_edits_name_a_secondary_plans_session_by_its_id():
    found = parts(BASE)
    all_ids = [s.id for s in secondary_sessions(found[1], None)]
    assert all_ids and all(i.startswith("plan-2/") for i in all_ids)
    hard = next(s for s in secondary_sessions(found[1], None) if s.hard and not s.test)
    skipped = WeekEdits.model_validate({"choices": [{"session": all_ids[0], "action": "skip"}]})
    assert skipped.skipped() == {all_ids[0]}
    assert [s.id for s in secondary_sessions(found[1], skipped)] == all_ids[1:]

    def eased(session: str) -> WeekEdits:
        change = {"kind": ChangeKind.EASIER, "rule": "readiness", "session": session, "reason": "Low readiness"}
        return WeekEdits.model_validate({"changes": [change]})

    assert not next(s for s in secondary_sessions(found[1], eased(hard.id)) if s.id == hard.id).hard
    # The primary plan's session with that id in its own plan is another session: its edit leaves this one alone.
    own = hard.id.split("/", 1)[1]
    assert next(s for s in secondary_sessions(found[1], eased(own)) if s.id == hard.id).hard


def test_the_budget_from_the_weeks_before():
    week = Week(0, date(2027, 3, 1), Phase.BASE, 8.0, False, False)
    steady = {week.start - timedelta(d): 50.0 for d in range(1, 43)}
    found = budget(steady, week)
    assert found is not None and found.fitness == pytest.approx(50.0)
    # Acute:chronic at most 1.3 binds before the ramp (50 + 42 a day): 65 a day.
    assert found.tss == pytest.approx(7 * 65.0)
    # At a low fitness the ramp binds first: 20 + 42 a day would be over 1.3 × 20, so 26 a day; at 200, 242 a day.
    assert budget({d: 200.0 for d in steady}, week).tss == pytest.approx(7 * 242.0)
    # Too little load says nothing: no budget. Nor does a first week, nor days in the week itself.
    assert budget({d: 2.0 for d in steady}, week) is None
    assert budget({}, week) is None
    assert budget({week.start: 80.0}, week) is None
    # Nor do a few days: one big day isn't six weeks like it.
    assert budget({week.start - timedelta(d): 80.0 for d in range(1, 28)}, week) is None
    assert budget({week.start - timedelta(d): 80.0 for d in range(1, 29)}, week) is not None
    # A first week of three days in the plan has three days' budget.
    assert budget(steady, replace(week, days=3)).tss == pytest.approx(3 * 65.0)


def _part(plan_id: str, name: str) -> PlanPart:
    week = Week(0, date(2027, 3, 1), Phase.BASE, 8.0, False, False)
    return PlanPart(plan_id, name, Settings(), week)


def test_a_short_budget_cuts_a_secondary_plans_easy_sessions_first():
    primary = [
        Session("run-1", Sport.RUN, "Long run", 90, key=True, long=True, priority=100),
        Session("run-2", Sport.RUN, "Easy run", 45, priority=15),
    ]
    secondary = [
        Session("b/bike-1", Sport.BIKE, "Intervals", 60, Intensity.HARD, key=True, priority=50),
        Session("b/bike-2", Sport.BIKE, "Endurance ride", 90, priority=25),
        Session("b/bike-3", Sport.BIKE, "Recovery ride", 60, priority=15),
    ]

    def combined() -> Combined:
        return Combined(
            primary=_part("a", "The run plan"),
            parts={"": _part("a", "The run plan"), "b": _part("b", "The bike plan")},
            sessions=primary + secondary,
        )

    # Short by a little: the lowest-priority easy ride is shortened, nothing is left out.
    c = combined()
    fit_budget(c, Budget(40.0, 270.0), fixed=0.0)
    after = {s.id: s for s in c.sessions}
    assert after["b/bike-3"].minutes < 60 and after["b/bike-2"].minutes == 90 and not c.given_up
    assert c.notes and "The bike plan shortened recovery ride" in c.notes[0]
    assert sum(placement_tss(s.minutes, s.intensity) for s in c.sessions) <= 270.0
    # Short by a lot: easy rides shortened to their shortest, then left out; the key session and the primary plan stay.
    c = combined()
    fit_budget(c, Budget(20.0, 150.0), fixed=0.0)
    kept = {s.id for s in c.sessions}
    assert {"run-1", "run-2", "b/bike-1"} <= kept
    assert c.given_up and all(s.plan == "b" and not s.key for s in c.given_up)
    assert all("load budget" in c.reasons[s.id] and "The bike plan gave this up" in c.reasons[s.id] for s in c.given_up)
    # The week's races and other activities count in it.
    c = combined()
    fit_budget(c, Budget(40.0, 400.0), fixed=200.0)
    assert c.notes
    # Within budget: nothing changes.
    c = combined()
    fit_budget(c, Budget(80.0, 2000.0), fixed=0.0)
    assert c.sessions == primary + secondary and not c.notes


def test_a_secondary_plan_holds_while_the_primary_recovers_or_tapers():
    sessions = [
        Session("b/bike-1", Sport.BIKE, "Intervals", 60, Intensity.HARD, key=True, priority=50),
        Session("b/bike-2", Sport.BIKE, "Endurance ride", 100, priority=25),
        Session("b/bike-3", Sport.BIKE, "Long ride", 180, key=True, long=True, priority=100),
        Session("b/run-1", Sport.RUN, "Run test", 50, Intensity.HARD, key=True, test=True, priority=60),
    ]
    recovery = {s.id: s for s in hold(sessions, peak=False)}
    assert recovery["b/bike-2"].minutes == round(100 * HOLD_SHARE)
    assert recovery["b/bike-1"] == sessions[0] and recovery["b/bike-3"] == sessions[2]
    taper = {s.id: s for s in hold(sessions, peak=True)}
    # It never peaks against the primary's race: nothing hard, no test, long sessions cut too.
    assert not any(s.hard or s.test for s in taper.values())
    assert taper["b/bike-3"].minutes < 180


def test_the_primary_plans_recovery_week_and_taper_hold_the_secondary_plan_in_one_solve():
    found = parts(BASE)
    usual = {s.id: s for s in combine(found, None).sessions if s.plan}
    assert any(s.hard for s in usual.values())
    recovery = replace(found[0], week=replace(found[0].week, recovery=True))
    held = combine([recovery, found[1]], None)
    assert any("holds its volume: Half Ironman is in a recovery week." in n for n in held.notes)
    assert any(s.hard for s in held.sessions if s.plan)  # a recovery week holds the volume, not the intensity
    assert sum(s.minutes for s in held.sessions if s.plan) < sum(s.minutes for s in usual.values())
    taper = replace(found[0], week=replace(found[0].week, phase=Phase.TAPER))
    held = combine([taper, found[1]], None)
    assert not any(s.hard or s.test for s in held.sessions if s.plan)
    assert any("holds its volume" in n and "hard sessions are easy" in n for n in held.notes)
    schedule = plan_weeks([taper, found[1]])
    assert_hard_rules(PRIMARY, schedule)
    assert_plan_rules(PRIMARY, schedule, {"plan-2"})
    assert not any(p.session.hard for p in schedule.placements if p.session.plan)
    assert any("holds its volume" in t for t in schedule.tradeoffs)


def test_the_budget_applies_in_one_solve_from_recent_load():
    found = parts(BASE)
    recent = {BASE - timedelta(d): 40.0 for d in range(1, 43)}
    combined = combine(found, None, recent)
    unlimited = combine(found, None)
    assert combined.given_up and all(s.plan and not s.key for s in combined.given_up)
    assert {s.id for s in unlimited.sessions if not s.plan} <= {s.id for s in combined.sessions}
    assert {s.id for s in unlimited.sessions if s.key} <= {s.id for s in combined.sessions}
    schedule = plan_weeks(found, recent=recent)
    assert_hard_rules(PRIMARY, schedule)
    assert_plan_rules(PRIMARY, schedule, {"plan-2"})
    # What the budget left out is in the week's dropped sessions, with the plan that gave it up and why.
    for s in combined.given_up:
        assert s.id in {d.id for d in schedule.dropped}
        assert schedule.drop_reasons[s.id].startswith("Harbour Sprint gave this up: the week's load budget was short")
    assert schedule.tradeoffs[0].startswith("Load budget: about ")
    # Too little history sets no budget.
    assert not combine(found, None, {BASE - timedelta(1): 30.0}).given_up


def test_a_secondary_plans_race_day_is_in_the_week():
    start = week_of(SECONDARY, SECONDARY.race_date - timedelta(SECONDARY.race_date.weekday())).start
    found = parts(start)
    assert found[1].week.race_week and not found[0].week.race_week
    combined = combine(found, None)
    assert [(e.kind, e.label, e.day) for e in combined.fixed] == [(FixedKind.RACE, "Harbour Sprint", 6)]
    schedule = plan_weeks(found)
    assert any(f.kind is FixedKind.RACE and f.label == "Harbour Sprint" for f in schedule.fixed)
    assert not [p for p in schedule.placements if p.day == 6]  # race day holds the race
    assert_plan_rules(PRIMARY, schedule, {"plan-2"})


def test_report_names_the_plan_that_gave_something_up():
    found = parts(BASE)
    combined = combine(found, None)
    schedule = plan_week(PRIMARY, found[0].week, several=lambda edits: (combined.sessions, combined.fixed))
    before = list(schedule.tradeoffs)
    report(schedule, combined)
    dropped = [s for s in schedule.dropped if s.plan]
    assert dropped and schedule.tradeoffs[len(schedule.tradeoffs) - len(before) :] == before
    assert sum(t.startswith("Harbour Sprint gave up") for t in schedule.tradeoffs) == 1


# --- Legs shared between plans ----------------------------------------------------------------------------------

WEEK = date(2027, 7, 5)


def _w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


WINDOWS = [[_w("Morning", "6:00", "9:00"), _w("Evening", "17:00", "21:00")] for _ in range(7)]
RIDE = Session("b/bike-1", Sport.BIKE, "VO2max intervals", 60, Intensity.HARD, key=True, priority=50)
KEY_RUN = Session("run-1", Sport.RUN, "Threshold run", 50, Intensity.HARD, key=True, priority=50)
NO_STRENGTH = Settings(strength_sessions=0)


def _pin(day: int, window: str, at: str) -> Pin:
    return Pin(day, window, parse_clock(at), None, False, ())


def _req(sessions, kept) -> ScheduleRequest:
    return ScheduleRequest(week_start=WEEK, sessions=list(sessions), windows=WINDOWS, kept=kept, fixed=[], changeover=0)


def _tired(settings, req, schedule):
    ex = Explainer.for_schedule(settings, req, schedule)
    assert ex.cost == schedule.cost  # Planner details' total is CP-SAT's objective
    return [t for t in ex.base.terms if t.rule == "tired_legs"]


def test_a_hard_ride_of_one_plan_the_day_before_a_key_run_of_another_is_tired_legs():
    settings = NO_STRENGTH
    assert across_plans(RIDE, KEY_RUN) and not across_plans(KEY_RUN, KEY_RUN)
    swim = Session("b/swim-1", Sport.SWIM, "Threshold swim", 45, Intensity.HARD, key=True)
    assert not across_plans(swim, KEY_RUN) and not across_plans(RIDE, replace(swim, id="swim-1"))
    kept = {RIDE.id: _pin(2, "Evening", "17:00"), KEY_RUN.id: _pin(3, "Evening", "17:00")}
    req = _req([RIDE, KEY_RUN], kept)
    schedule = solve(settings, req)
    found = _tired(settings, req, schedule)
    assert [t.cost for t in found] == [settings.penalties.tired_legs]
    assert "VO2max intervals" in found[0].words and "Threshold run" in found[0].words
    assert_plan_rules(settings, schedule, {"b"})
    # The same two sessions of one plan: the triathlon's own balance, no tired legs.
    own = replace(RIDE, id="bike-1")
    req = _req([own, KEY_RUN], {own.id: kept[RIDE.id], KEY_RUN.id: kept[KEY_RUN.id]})
    assert not _tired(settings, req, solve(settings, req))
    # Free to place them, the planner keeps the hard ride off the day before the key run.
    req = _req([RIDE, KEY_RUN], {})
    schedule = solve(settings, req)
    assert not _tired(settings, req, schedule)
    days = {p.session.id: p.day for p in schedule.placements}
    assert abs(days[RIDE.id] - days[KEY_RUN.id]) > 1
    assert_plan_rules(settings, schedule, {"b"})


def test_a_hard_ride_of_one_plan_earlier_the_same_day_as_a_key_long_run_of_another_is_tired_legs():
    settings = NO_STRENGTH
    long_run = Session("run-9", Sport.RUN, "Long run", 90, key=True, long=True, priority=100)
    kept = {RIDE.id: _pin(5, "Morning", "6:00"), long_run.id: _pin(5, "Evening", "17:00")}
    req = _req([RIDE, long_run], kept)
    schedule = solve(settings, req)
    found = _tired(settings, req, schedule)
    assert [t.cost for t in found] == [settings.penalties.tired_legs]
    assert "earlier on Saturday" in found[0].words
    assert_plan_rules(settings, schedule, {"b"})
    # The long run first costs nothing.
    kept = {RIDE.id: _pin(5, "Evening", "17:00"), long_run.id: _pin(5, "Morning", "6:00")}
    req = _req([RIDE, long_run], kept)
    assert not _tired(settings, req, solve(settings, req))


def test_hard_days_and_long_sessions_count_every_plan():
    settings = NO_STRENGTH
    long_ride = Session("b/bike-2", Sport.BIKE, "Long ride", 150, key=True, long=True, priority=100)
    long_run = Session("run-9", Sport.RUN, "Long run", 90, key=True, long=True, priority=100)
    one_day = [[_w("Morning", "6:00", "12:00"), _w("Evening", "14:00", "21:00")]] + [[] for _ in range(6)]
    # One open day: it holds one hard session and one long one, and the primary plan's are the ones that stay.
    req = ScheduleRequest(week_start=WEEK, sessions=[RIDE, KEY_RUN], windows=one_day, fixed=[], changeover=0)
    schedule = solve(settings, req)
    assert [p.session.id for p in schedule.placements] == [KEY_RUN.id]
    assert [s.id for s in schedule.dropped] == [RIDE.id]
    req = ScheduleRequest(week_start=WEEK, sessions=[long_ride, long_run], windows=one_day, fixed=[], changeover=0)
    schedule = solve(settings, req)
    assert [p.session.id for p in schedule.placements] == [long_run.id]
    assert [s.id for s in schedule.dropped] == [long_ride.id]
    assert_plan_rules(settings, schedule, {"b"})
