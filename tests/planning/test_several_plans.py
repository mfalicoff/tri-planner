"""Several plans in one weekly solve (`several_plans`, docs/training-science.md, "Several plans"): one solve over
every plan's week, the primary plan's sessions first, a shared load budget, phases lined up, legs shared between plans
and conflicts said by plan. Every hard rule keeps passing, and a week of one plan solves as it did. Synthetic data
only."""

from dataclasses import replace
from datetime import date, timedelta

import pytest
from rules import assert_asks_the_athlete, assert_hard_rules, assert_plan_rules

from tri_planner.core.settings import RacePriority, Settings, TuneUpRace, Window, parse_clock
from tri_planner.planning.actuals import Result, Status, WeekActuals
from tri_planner.planning.options import drop_cost
from tri_planner.planning.plan import season
from tri_planner.planning.planned_load import placement_tss
from tri_planner.planning.planner import ChangeKind, WeekEdits, fixed_events, plan_week, week_sessions
from tri_planner.planning.planner_details import Explainer
from tri_planner.planning.sessions import Intensity, Phase, Session, Sport, Week
from tri_planner.planning.several_plans import (
    HOLD_SHARE,
    Budget,
    Combined,
    PlanPart,
    Shared,
    budget,
    combine,
    fit_budget,
    hold,
    own_edits,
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
    assert schedule.optimal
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
        assert schedule.optimal
        assert_hard_rules(PRIMARY, schedule)
        assert_plan_rules(PRIMARY, schedule, {"plan-2"})
        # The secondary plan gives way first: of the primary's, only an easy session goes, in a week that still
        # can't hold both (the secondary's race week beside a loading week).
        assert all(s.plan or not s.key for s in schedule.dropped), (start, [s.id for s in schedule.dropped])


def test_a_week_of_one_plan_solves_exactly_as_it_does_alone():
    week = week_of(PRIMARY, BASE)
    alone = plan_week(PRIMARY, week)
    one = plan_weeks([PlanPart("plan-1", "Half Ironman", PRIMARY, week)], recent={BASE - timedelta(1): 500.0})
    assert one.optimal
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


def test_key_sessions_go_last_and_the_primary_plans_before_a_secondary_plans():
    primary = [
        Session("run-1", Sport.RUN, "Long run", 90, key=True, long=True, priority=100),
        Session("run-2", Sport.RUN, "Easy run", 30, priority=15),
        Session("run-3", Sport.RUN, "Recovery run", 20, priority=15),
    ]
    secondary = [
        Session("b/bike-1", Sport.BIKE, "Intervals", 60, Intensity.HARD, key=True, priority=50),
        Session("b/bike-2", Sport.BIKE, "Long ride", 180, key=True, long=True, priority=100),
        Session("b/bike-3", Sport.BIKE, "Recovery ride", 60, priority=15),
        Session("b/bike-4", Sport.BIKE, "Endurance ride", 90, priority=25),
    ]
    both = ScheduleRequest(week_start=WEEK, sessions=primary + secondary, windows=WINDOWS, fixed=[])
    cost = {s.id: drop_cost(both, s) for s in both.sessions}
    # A primary key session, a secondary key session, a primary easy session, a secondary easy session: each costs
    # more to leave out than all those after it together.
    easy_b = cost["b/bike-3"] + cost["b/bike-4"]
    easy_a = cost["run-2"] + cost["run-3"]
    key_b = cost["b/bike-1"] + cost["b/bike-2"]
    assert min(cost["run-2"], cost["run-3"]) > easy_b
    assert min(cost["b/bike-1"], cost["b/bike-2"]) > easy_a + easy_b
    assert cost["run-1"] > key_b + easy_a + easy_b
    # Within a rank, priority decides, as in a week of one plan.
    assert cost["b/bike-2"] > cost["b/bike-1"] and cost["b/bike-4"] > cost["b/bike-3"]
    # One the athlete put somewhere is as safe as the week's most important key session, whichever plan it is of.
    pinned = replace(both, pinned={"b/bike-3": _pin(2, "Evening", "17:00")})
    assert drop_cost(pinned, secondary[2]) > drop_cost(pinned, primary[0])
    # A week of one plan costs what it did.
    alone = replace(both, sessions=primary)
    assert [drop_cost(alone, s) for s in primary] == [21000 + 2 * 4000, 4000, 4000]


def test_the_solver_drops_a_primary_plans_easy_session_before_a_secondary_plans_key_one():
    easy = Session("bike-9", Sport.BIKE, "Recovery spin", 30, priority=15)
    long_ride = Session("b/bike-2", Sport.BIKE, "Long ride", 150, key=True, long=True, priority=100)
    one_day = [[_w("Morning", "6:00", "12:00")]] + [[] for _ in range(6)]
    req = ScheduleRequest(week_start=WEEK, sessions=[easy, long_ride], windows=one_day, fixed=[], changeover=0)
    schedule = solve(NO_STRENGTH, req)
    assert schedule.optimal
    assert [p.session.id for p in schedule.placements] == [long_ride.id]  # one ride a day: the key one stays
    assert [s.id for s in schedule.dropped] == [easy.id]
    assert_plan_rules(NO_STRENGTH, schedule, {"b"})


def test_edits_name_a_secondary_plans_session_by_its_id():
    found = parts(BASE)
    all_ids = [s.id for s in secondary_sessions(found[1], None)[0]]
    assert all_ids and all(i.startswith("plan-2/") for i in all_ids)
    hard = next(s for s in secondary_sessions(found[1], None)[0] if s.hard and not s.test)
    skipped = WeekEdits.model_validate({"choices": [{"session": all_ids[0], "action": "skip"}]})
    assert skipped.skipped() == {all_ids[0]}
    assert [s.id for s in secondary_sessions(found[1], skipped)[0]] == all_ids[1:]
    assert own_edits(skipped, "plan-2").skipped() == {all_ids[0].split("/", 1)[1]}
    assert not own_edits(skipped, "plan-3").skipped()

    def eased(session: str) -> WeekEdits:
        change = {"kind": ChangeKind.EASIER, "rule": "readiness", "session": session, "reason": "Low readiness"}
        return WeekEdits.model_validate({"changes": [change]})

    assert not next(s for s in secondary_sessions(found[1], eased(hard.id))[0] if s.id == hard.id).hard
    # The primary plan's session with that id in its own plan is another session: its edit leaves this one alone.
    own = hard.id.split("/", 1)[1]
    assert next(s for s in secondary_sessions(found[1], eased(own))[0] if s.id == hard.id).hard
    # The week's own edits (an hours cap) reach every plan.
    capped = WeekEdits.model_validate(
        {"changes": [{"kind": ChangeKind.HOURS, "rule": "fatigue", "reason": "x", "hours": 2.0}]}
    )
    assert sum(s.minutes for s in secondary_sessions(found[1], capped)[0]) < sum(
        s.minutes for s in secondary_sessions(found[1], None)[0]
    )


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
    # History runs to the eve of the week: days left out count as rest, so a week solved three weeks ahead with only
    # what was done would read as fitness lost. It sets no budget.
    stale = {week.start - timedelta(d): 50.0 for d in range(22, 64)}
    assert budget(stale, week) is None
    assert budget({**stale, **{week.start - timedelta(d): 45.0 for d in range(1, 22)}}, week) is not None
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

    def load(c: Combined) -> float:
        return sum(placement_tss(s.minutes, s.intensity) for s in c.sessions)

    whole = load(combined())
    # Short by a little: the lowest-priority easy ride is shortened by what is over, nothing is left out.
    c = combined()
    fit_budget(c, Budget(40.0, whole - 10), fixed=0.0)
    after = {s.id: s for s in c.sessions}
    assert after["b/bike-3"].minutes == 45 and after["b/bike-2"].minutes == 90 and not c.given_up
    assert c.notes and "The bike plan shortened recovery ride" in c.notes[0]
    assert load(c) <= whole - 10
    # Short by more than shortening both rides could make up: the lowest-priority ride is left out, and the other is
    # shortened only by what is still over, not to its shortest.
    c = combined()
    fit_budget(c, Budget(40.0, whole - 70), fixed=0.0)
    after = {s.id: s for s in c.sessions}
    assert [s.id for s in c.given_up] == ["b/bike-3"]
    assert 30 < after["b/bike-2"].minutes < 90
    assert whole - 70 - placement_tss(5, Intensity.EASY) < load(c) <= whole - 70
    assert "The bike plan gave this up: the week's load budget was short" in c.reasons["b/bike-3"]
    # Short by a lot: the easy rides are left out; the key session and the primary plan stay.
    c = combined()
    fit_budget(c, Budget(20.0, 150.0), fixed=0.0)
    assert [s.id for s in c.sessions] == ["run-1", "run-2", "b/bike-1"]
    assert all(s.plan == "b" and not s.key for s in c.given_up)
    # A session done, over or where the athlete put it stays as it is, and counts at its planned load.
    c = combined()
    fit_budget(c, Budget(20.0, 150.0), fixed=0.0, held={"b/bike-3"})
    assert [s.id for s in c.given_up] == ["b/bike-2"] and secondary[2] in c.sessions
    # The week's races and other activities count in it.
    c = combined()
    fit_budget(c, Budget(40.0, whole + 100), fixed=200.0)
    assert c.given_up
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
    assert schedule.optimal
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
    assert schedule.optimal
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
    assert schedule.optimal
    assert any(f.kind is FixedKind.RACE and f.label == "Harbour Sprint" for f in schedule.fixed)
    assert not [p for p in schedule.placements if p.day == 6]  # race day holds the race
    assert_plan_rules(PRIMARY, schedule, {"plan-2"})


def test_report_names_the_plan_that_gave_something_up():
    found = parts(BASE)
    shared = Shared(found)
    schedule = plan_week(PRIMARY, found[0].week, several=shared)
    before = list(schedule.tradeoffs)
    report(schedule, shared.combined)
    dropped = [s for s in schedule.dropped if s.plan]
    assert dropped and schedule.tradeoffs[len(schedule.tradeoffs) - len(before) :] == before
    assert sum(t.startswith("Harbour Sprint gave up") for t in schedule.tradeoffs) == 1


def test_the_plans_weeks_are_the_same_week():
    found = parts(BASE)
    other = replace(found[1], week=week_of(SECONDARY, SHARED[2]))
    with pytest.raises(ValueError, match="different days"):
        combine([found[0], other], None)


# --- A secondary plan's races -------------------------------------------------------------------------------------


def _with_race(priority: RacePriority, day: int = 5) -> Settings:
    race = TuneUpRace(id="t1", name="Park Sprint", day=BASE + timedelta(day), type="sprint", priority=priority)
    return SECONDARY.model_copy(update={"tune_ups": [race]})


def _racing(own: Settings) -> Settings:
    """The primary plan's settings with the secondary plan's races on the way, for the checks of a week's races
    (`rules.assert_tune_up_rules` reads them from the settings it is given)."""
    return PRIMARY.model_copy(update={"tune_ups": own.tune_ups})


def test_a_secondary_plans_race_on_the_way_is_in_the_week():
    own = _with_race(RacePriority.C)
    found = [parts(BASE)[0], PlanPart("plan-2", "Harbour Sprint", own, week_of(own, BASE))]
    alone = {s.id for s in week_sessions(own, found[1].week, None) if s.sport is not Sport.STRENGTH}
    usual = {s.id for s in week_sessions(SECONDARY, week_of(SECONDARY, BASE), None)}
    assert alone < usual  # the race takes the place of sessions
    combined = combine(found, None)
    assert {s.id.split("/", 1)[1] for s in combined.sessions if s.plan} == alone
    assert [(e.label, e.day, e.race) for e in combined.fixed] == [("Park Sprint", 5, "C")]
    schedule = plan_weeks(found)
    assert schedule.optimal
    race = next(f for f in schedule.fixed if f.label == "Park Sprint")
    assert race.race == "C" and race.counts_as  # it says which sessions it stands for
    assert_hard_rules(_racing(own), schedule)
    assert_plan_rules(PRIMARY, schedule, {"plan-2"})
    # Nothing hard beside the race that day: it is a hard effort like any other.
    assert not [p for p in schedule.placements if p.day == 5 and p.session.endurance and p.session.hard]


def test_a_secondary_plans_b_race_makes_its_days_lighter_for_every_plan():
    own = _with_race(RacePriority.B)
    found = [parts(BASE)[0], PlanPart("plan-2", "Harbour Sprint", own, week_of(own, BASE))]
    schedule = plan_weeks(found)
    assert schedule.optimal
    light = schedule.solved[0].light
    assert light[5].when == "race" and light[4].when == "before"
    assert not [p for p in schedule.placements if p.day == 5]  # the race's day holds nothing else
    for p in schedule.placements:
        if p.day == 4 and p.session.endurance:
            assert p.session.intensity is Intensity.EASY and not p.session.long, p.session.id
    assert_hard_rules(_racing(own), schedule)
    assert_plan_rules(PRIMARY, schedule, {"plan-2"})


def test_two_plans_racing_the_same_day_and_a_race_weeks_own_windows():
    start = SECONDARY.race_date - timedelta(SECONDARY.race_date.weekday())
    found = parts(start)
    # The race starts when the week's own windows say, a changed window included.
    late = WeekEdits(windows={6: [_w("Late", "10:30", "14:00")]})
    assert [e.start for e in combine(found, late).fixed] == [parse_clock("10:30")]
    assert [e.start for e in combine(found, None).fixed] != [parse_clock("10:30")]
    # The primary plan races that day too: the week holds its race, and says the other plan's isn't planned for.
    racing = PRIMARY.model_copy(update={"race_date": SECONDARY.race_date})
    both = [PlanPart("plan-1", "Half Ironman", racing, week_of(racing, start)), found[1]]
    combined = combine(both, None)
    assert not combined.fixed
    assert any(n.startswith("Harbour Sprint is on Sunday, the day of Half Ironman's race") for n in combined.notes)
    assert [f.label for f in fixed_events(racing, both[0].week, None) if f.kind is FixedKind.RACE] == ["Half Ironman"]


# --- A week under way ---------------------------------------------------------------------------------------------


def _done(schedule, before: int) -> WeekActuals:
    """Every session placed before day ``before`` done as planned (invented)."""
    return WeekActuals(
        sessions={p.session.id: Result(Status.DONE, p.total_minutes) for p in schedule.placements if p.day < before}
    )


def _past(schedule, before: int) -> dict[str, tuple]:
    return {p.session.id: (p.day, p.window, p.start, p.minutes) for p in schedule.placements if p.day < before}


def test_a_week_under_way_keeps_what_is_done_whichever_plan_it_is_of():
    found = parts(BASE)
    first = plan_weeks(found)
    assert first.optimal
    today = BASE + timedelta(3)
    again = plan_weeks(found, last_solve=first, today=today, actuals=_done(first, 3))
    assert again.optimal
    past = _past(first, 3)
    assert {p.session.plan for p in first.placements if p.day < 3} == {"", "plan-2"}
    assert _past(again, 3) == past
    assert len({s.id for s in again.solved[0].sessions}) == len(again.solved[0].sessions)
    locked = set(again.solved[0].locked)
    assert locked == set(past)
    assert_hard_rules(PRIMARY, again, locked=locked)
    assert_plan_rules(PRIMARY, again, {"plan-2"}, locked=locked)


def test_the_primary_plans_race_change_mid_week_holds_only_its_own_sessions():
    found = parts(BASE)
    first = plan_weeks(found)
    assert first.optimal
    assert first.raced is None and not first.plans_raced
    # A C race enters the primary plan on Saturday, on Thursday: what is done stands, each plan's as its own.
    race = TuneUpRace(id="t1", name="Park Sprint", day=BASE + timedelta(5), type="sprint")
    racing = PRIMARY.model_copy(update={"tune_ups": [race]})
    changed = [PlanPart("plan-1", "Half Ironman", racing, week_of(racing, BASE)), found[1]]
    again = plan_weeks(changed, last_solve=first, today=BASE + timedelta(3), actuals=_done(first, 3))
    assert again.optimal
    ids = [s.id for s in again.solved[0].sessions]
    assert len(set(ids)) == len(ids)
    stood = {s["id"] for s in again.raced["sessions"]}
    assert stood == {sid for sid in _past(first, 3) if "/" not in sid}  # no other plan's session among them
    assert _past(again, 3) == _past(first, 3)
    assert {s.id for s in again.solved[0].sessions if s.plan} == {s.id for s in first.solved[0].sessions if s.plan}
    locked = set(again.solved[0].locked)
    assert_hard_rules(racing, again, locked=locked)
    assert_plan_rules(racing, again, {"plan-2"}, locked=locked)


def test_a_secondary_plans_race_change_mid_week_holds_its_own_done_sessions():
    found = parts(BASE)
    first = plan_weeks(found)
    assert first.optimal
    own = _with_race(RacePriority.C)
    changed = [found[0], PlanPart("plan-2", "Harbour Sprint", own, week_of(own, BASE))]
    again = plan_weeks(changed, last_solve=first, today=BASE + timedelta(3), actuals=_done(first, 3))
    assert again.optimal
    # What stood for the secondary plan is kept with the week, in the plan's own ids, and the primary has none.
    assert again.raced is None
    stood = {s["id"] for s in again.plans_raced["plan-2"]["sessions"]}
    assert stood == {sid.split("/", 1)[1] for sid in _past(first, 3) if sid.startswith("plan-2/")}
    assert _past(again, 3) == _past(first, 3)
    assert any(f.label == "Park Sprint" for f in again.fixed)
    ids = [s.id for s in again.solved[0].sessions]
    assert len(set(ids)) == len(ids)
    # One more session done changes nothing: the next solve chooses from the same.
    later = plan_weeks(changed, last_solve=again, today=BASE + timedelta(4), actuals=_done(again, 4))
    assert later.optimal
    assert later.plans_raced == again.plans_raced
    assert _past(later, 3) == _past(first, 3)
    locked = set(later.solved[0].locked)
    assert_hard_rules(_racing(own), later, locked=locked)
    assert_plan_rules(PRIMARY, later, {"plan-2"}, locked=locked)


def test_a_session_done_keeps_its_version_when_the_primary_plan_holds_the_others():
    found = parts(BASE)
    first = plan_weeks(found)
    assert first.optimal
    done = {p.session.id: p for p in first.placements if p.day < 3 and p.session.plan}
    assert any(p.session.hard for p in done.values())
    actuals, today = _done(first, 3), BASE + timedelta(3)
    usual = {s.id: s for s in first.solved[0].sessions if s.plan}
    for week in (replace(found[0].week, recovery=True), replace(found[0].week, phase=Phase.TAPER)):
        held = [replace(found[0], week=week), found[1]]
        again = plan_weeks(held, last_solve=first, today=today, actuals=actuals)
        assert again.optimal
        now = {s.id: s for s in again.solved[0].sessions if s.plan}
        # What is done stays the version it was done as: as hard and as long, where it was.
        assert {sid: now[sid] for sid in done} == {sid: p.session for sid, p in done.items()}
        was = {sid: at for sid, at in _past(first, 3).items() if sid in done}
        assert {sid: at for sid, at in _past(again, 3).items() if sid in done} == was
        # The sessions still open are held: none longer, the easy ones shorter, and in a taper none hard.
        open_ids = set(now) - set(done)
        assert all(now[sid].minutes <= usual[sid].minutes for sid in open_ids)
        assert any(now[sid].minutes < usual[sid].minutes for sid in open_ids)
        if week.phase is Phase.TAPER:
            assert not any(now[sid].hard or now[sid].test for sid in open_ids)
        assert any("holds its volume" in t for t in again.tradeoffs)
        locked = set(again.solved[0].locked)
        assert_plan_rules(PRIMARY, again, {"plan-2"}, locked=locked)


def test_the_budget_never_takes_a_session_done_or_over():
    found = parts(BASE)
    thin = {BASE - timedelta(d): 60.0 for d in range(1, 20)}  # too little history: no budget yet
    full = {BASE - timedelta(d): 60.0 for d in range(1, 43)}  # older days arrive in a later import
    first = plan_weeks(found, recent=thin)
    assert first.optimal
    cut = {s.id for s in combine(found, None, full).given_up}
    # The budget would now leave out a session that is already over.
    over = min((p for p in first.placements if p.session.id in cut), key=lambda p: p.day)
    days = over.day + 1
    past = _past(first, days)
    assert days < 7 and cut - set(past)
    again = plan_weeks(found, recent=full, last_solve=first, today=BASE + timedelta(days), actuals=_done(first, days))
    assert again.optimal
    assert _past(again, days) == past
    gone = {s.id for s in again.dropped}
    assert not gone & set(past) and cut - set(past) <= gone  # it takes only from what is still open
    locked = set(again.solved[0].locked)
    assert_hard_rules(PRIMARY, again, locked=locked)
    assert_plan_rules(PRIMARY, again, {"plan-2"}, locked=locked)


def test_the_budget_never_takes_a_session_the_athlete_put_somewhere():
    found = parts(BASE)
    full = {BASE - timedelta(d): 60.0 for d in range(1, 43)}
    first = plan_weeks(found, recent=full)
    assert first.optimal
    gone = combine(found, None, full).given_up[0]
    assert gone.id in {s.id for s in first.dropped}
    at = next(p for p in first.placements if p.day == 5)
    pin = Pin(5, at.window, at.start, None, False, ())
    again = plan_weeks(found, recent=full, last_solve=first, pinned={gone.id: pin})
    assert again.optimal
    # It is in the week (there, or with why not there): never lost without a word.
    assert gone.id in {s.id for s in again.solved[0].sessions}
    assert gone.id in {p.session.id for p in again.placements} or gone.id in again.not_kept
    assert gone.id not in again.drop_reasons or "load budget" not in again.drop_reasons[gone.id]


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
    assert schedule.optimal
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
    assert schedule.optimal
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
    assert schedule.optimal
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
    assert schedule.optimal
    assert [p.session.id for p in schedule.placements] == [KEY_RUN.id]
    assert [s.id for s in schedule.dropped] == [RIDE.id]
    req = ScheduleRequest(week_start=WEEK, sessions=[long_ride, long_run], windows=one_day, fixed=[], changeover=0)
    schedule = solve(settings, req)
    assert schedule.optimal
    assert [p.session.id for p in schedule.placements] == [long_run.id]
    assert [s.id for s in schedule.dropped] == [long_ride.id]
    assert_plan_rules(settings, schedule, {"b"})
