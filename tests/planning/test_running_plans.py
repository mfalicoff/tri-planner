"""Running plans (`running.py`, docs/training-science.md, "Running plans"): the seven templates, their weeks and
sessions, the progression rules (the week and the long run by the training curve, a lighter week every 3rd or 4th,
about 80/20) measured on the runs a week holds, the run-walk plans, the long-run day, paces from a recent race, the
goal time's realism check, days off and a race on the way, a plan from little running, race week by the race's weekday,
a plan that ends in the middle of a week, every hard rule on every solved week with no run dropped, and a running
plan's week in the shared solve. Synthetic data only."""

import time
from datetime import date, timedelta

import pytest
from rules import assert_hard_rules, assert_plan_rules, assert_running_plan_rules

from tri_planner.core.settings import (
    ASK_RULES,
    DAY_NAMES,
    RUN_TEMPLATES,
    BreakKind,
    Facility,
    FacilityHours,
    GoalType,
    RacePriority,
    RunPlan,
    Settings,
    StartingVolume,
    TrainingBreak,
    TrainingCurve,
    TuneUpRace,
    parse_ranges,
)
from tri_planner.planning import catalogue, tune_ups
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import HOME, BlockedTime, WeekEdits, plan_week
from tri_planner.planning.races import goal_check, has_race, race_type
from tri_planner.planning.running import (
    BASE,
    BEST,
    CURVES,
    FIRST,
    HALF,
    HALF_KM,
    LONG_RUN,
    MARATHON,
    MARATHON_KM,
    RAMP_MOST,
    RETURN,
    START,
    TEMPLATES,
    TEST_EVERY,
    _runs,
    curve_note,
    effort_share,
    goal_run,
    goal_run_note,
    last_day,
    settings_for,
    threshold_from,
)
from tri_planner.planning.sessions import Intensity, Phase, Sport, Week
from tri_planner.planning.several_plans import PlanPart, plan_weeks
from tri_planner.planning.trade_offs import explain
from tri_planner.planning.workouts import RUN_WALK, for_session
from tri_planner.storage.store import _schedule_from_json, _schedule_to_json

START_DAY = date(2027, 2, 1)
# The athlete's week without strength or other activities: the plan's runs alone.
RUNNER = Settings(strength_sessions=0, activities=[])


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    one_worker(0)


def race_day(weeks: int) -> date:
    """The Sunday of a plan's ``weeks``-th week."""
    return START_DAY + timedelta(weeks=weeks - 1, days=6)


def run_settings(
    template: str,
    *,
    race: date | None = None,
    last: date | None = None,
    curve: TrainingCurve = TrainingCurve.STANDARD,
    goal_seconds: int | None = None,
    base: Settings = RUNNER,
    **plan,
) -> Settings:
    """A running plan's settings: with ``race`` it is for an event that day, with ``last`` it ends that day, with
    neither it is its template's usual length."""
    if race is not None:
        plan["goal"] = GoalType.EVENT
    inputs = RunPlan(template=template, **plan)
    name = "Invented Run" if race else ""
    return settings_for(base, inputs, START_DAY, race or last, name=name, goal_seconds=goal_seconds, curve=curve)


# One plan of each template, and a few of their inputs.
PLANS = {
    "start": lambda **kw: run_settings(START.key, run_minutes=1, **kw),
    "first-5k-race": lambda **kw: run_settings(FIRST.key, race=race_day(8), distance_km=5, **kw),
    "first-10k-open": lambda **kw: run_settings(FIRST.key, distance_km=10, **kw),
    "pb-5k": lambda **kw: run_settings(BEST.key, distance_km=5, last=race_day(10), **kw),
    "pb-10k-race": lambda **kw: run_settings(BEST.key, distance_km=10, race=race_day(12), days=5, **kw),
    "half": lambda **kw: run_settings(HALF.key, race=race_day(14), **kw),
    "half-3-runs": lambda **kw: run_settings(HALF.key, race=race_day(12), days=3, **kw),
    "marathon": lambda **kw: run_settings(MARATHON.key, race=race_day(18), weekly_km=60, **kw),
    "marathon-6-runs": lambda **kw: run_settings(MARATHON.key, race=race_day(20), days=6, **kw),
    "base": lambda **kw: run_settings(BASE.key, weekly_km=40, last=race_day(16), **kw),
    "return-long-break": lambda **kw: run_settings(RETURN.key, weeks_off=12, **kw),
    "return-short-break": lambda **kw: run_settings(RETURN.key, weeks_off=1, **kw),
}
# A default season of each template: its usual length, or a race at the middle of its length when it needs one.
DEFAULTS = {
    t.key: (lambda t=t, **kw: run_settings(t.key, race=race_day(sum(t.weeks) // 2) if t.needs_race else None, **kw))
    for t in TEMPLATES.values()
}


def runs(settings: Settings, week: Week):
    return [s for s in sessions_for(settings, week) if s.sport is Sport.RUN]


def minutes(settings: Settings, week: Week) -> int:
    """The minutes of the runs a week holds."""
    return sum(s.minutes for s in runs(settings, week))


# The runner with two strength sessions a week.
LIFTS = RUNNER.model_copy(update={"strength_sessions": 2})


def measured(run_hours: float) -> Settings:
    """The runner with this much running a week measured before the plan."""
    volume = StartingVolume(hours=run_hours, weeks=6, run_hours=run_hours, before=START_DAY)
    return RUNNER.model_copy(update={"starting_volume": volume})


# --- The catalogue -------------------------------------------------------------------------------------------------


def test_the_catalogue_has_the_seven_templates():
    assert list(TEMPLATES) == [
        "start-running",
        "5k-10k",
        "personal-best",
        "half-marathon",
        "marathon",
        "base-building",
        "return-to-running",
    ]
    # Settings name the same plans as the catalogue.
    assert tuple(TEMPLATES) == RUN_TEMPLATES
    assert all(t.label and t.summary and t.goals for t in TEMPLATES.values())
    assert [t.key for t in TEMPLATES.values() if t.needs_race] == [HALF.key, MARATHON.key]
    assert set(CURVES) == set(TrainingCurve)


def test_a_running_plan_is_a_race_type_with_one_run_leg():
    settings = PLANS["half"]()
    race = race_type(settings)
    assert race.key == HALF.key and race.sports == (Sport.RUN,)
    assert race.km == pytest.approx(21.0975) and race.taper_weeks == 1
    assert has_race(settings) and has_race(Settings())
    # A plan for a time or a habit ends on its last day without a race.
    assert not has_race(PLANS["pb-5k"]()) and not has_race(PLANS["base"]())
    assert not any(w.race_week for w in season(PLANS["pb-5k"]()))


def test_a_running_template_needs_its_plan():
    with pytest.raises(ValueError):
        Settings(race_type=HALF.key)
    with pytest.raises(ValueError):
        Settings(race_type="70.3", run_plan={"template": HALF.key})
    with pytest.raises(ValueError):
        RunPlan(template="ultra")
    # The default settings are a triathlon's, on the Standard curve.
    assert Settings().run_plan is None and Settings().training_curve is TrainingCurve.STANDARD


@pytest.mark.parametrize(
    ("template", "last", "plan", "words"),
    [
        (MARATHON.key, race_day(9), {"goal": "event"}, "14 to 20 weeks"),  # too short
        (HALF.key, None, {}, "needs its race date"),
        (START.key, race_day(9), {"goal": "event"}, "isn't for a race"),
        (BASE.key, race_day(2), {}, "4 to 52 weeks"),
        (HALF.key, race_day(14), {"goal": "habit"}, "isn't for training without a race"),
        (START.key, None, {"days": 6}, "3 to 4 sessions a week"),
    ],
)
def test_plans_a_template_doesnt_take_are_refused(template, last, plan, words):
    with pytest.raises(ValueError, match=words) as refused:
        settings_for(RUNNER, RunPlan(template=template, **plan), START_DAY, last)
    assert "2027" not in str(refused.value)


def test_a_goal_time_needs_a_distance_and_fast_isnt_for_a_beginner_or_a_return():
    with pytest.raises(ValueError, match="no distance"):
        run_settings(BASE.key, goal_seconds=3600)
    for key in (START.key, RETURN.key):
        with pytest.raises(ValueError, match="Fast curve"):
            run_settings(key, curve=TrainingCurve.FAST)
    assert run_settings(HALF.key, race=race_day(14), curve=TrainingCurve.FAST).training_curve is TrainingCurve.FAST


def test_a_plan_without_a_date_runs_its_usual_length():
    assert last_day(START, RunPlan(template=START.key, run_minutes=1), START_DAY) == race_day(10)
    assert last_day(START, RunPlan(template=START.key, run_minutes=10), START_DAY) == race_day(8)
    assert len(season(run_settings(FIRST.key, distance_km=5))) == 8
    assert len(season(run_settings(BEST.key))) == 10
    # An open-ended plan is planned a year ahead.
    weeks = season(run_settings(BASE.key, weekly_km=35))
    assert len(weeks) == catalogue.OPEN_WEEKS and not any(w.race_week for w in weeks)


def test_what_belongs_to_another_plan_is_left_out():
    on_the_way = TuneUpRace(name="Invented 10 km", day=date(2027, 3, 14), type="run", legs_km={"run": 10})
    triathlon = Settings(tune_ups=[on_the_way])
    settings = settings_for(triathlon, RunPlan(template=FIRST.key), START_DAY)
    assert settings.tune_ups == [] and settings.finished_weeks == [] and settings.race_name == FIRST.label
    # The athlete's own week comes with it.
    assert settings.routine == triathlon.routine and settings.activities == triathlon.activities


# --- Weeks and sessions --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", PLANS)
@pytest.mark.parametrize("curve", TrainingCurve)
def test_the_plans_rules_hold_on_every_curve(name, curve):
    if curve is TrainingCurve.FAST and name in ("start", "return-long-break", "return-short-break"):
        pytest.skip("Fast isn't offered for a beginner's plan or a return")
    settings = PLANS[name](curve=curve)
    assert_running_plan_rules(settings, season(settings))


@pytest.mark.parametrize("name", PLANS)
def test_every_run_has_a_workout_that_fills_it(name):
    settings = PLANS[name]()
    for week in season(settings):
        for s in runs(settings, week):
            w = for_session(s)
            assert w.total_seconds == s.minutes * 60, (week.index, s.name)


@pytest.mark.parametrize("name", PLANS)
def test_the_runs_of_a_week_and_the_long_run_grow_10_percent_at_most(name):
    settings = PLANS[name]()
    weeks = season(settings)
    loading = [w for w in weeks if not (w.recovery or w.phase is Phase.TAPER or w.race_week)]
    for before, after in zip(loading, loading[1:], strict=False):
        # What the runner is handed, to the minute: not the week's hours alone.
        assert minutes(settings, after) <= minutes(settings, before) * 1.10, (before.index, after.index)
        assert minutes(settings, after) == round(after.hours * 60)
        was = max(s.minutes for s in runs(settings, before))
        assert max(s.minutes for s in runs(settings, after) if not s.test) <= max(was, 20) * 1.10 + 1


@pytest.mark.parametrize("name", ["first-5k-race", "pb-10k-race", "half", "marathon", "base"])
def test_every_4th_week_is_lighter(name):
    settings = PLANS[name]()
    weeks = [w for w in season(settings) if w.phase in (Phase.BASE, Phase.BUILD)]
    for w in weeks:
        if w.recovery:
            before = next(b for b in reversed(weeks[: weeks.index(w)]) if not b.recovery)
            assert w.hours < before.hours
    assert [w.index for w in weeks if w.recovery] == [i for i in range(3, len(weeks), 4)]


@pytest.mark.parametrize("name", PLANS)
def test_about_80_20_by_time(name):
    """Running at tempo or harder (zone 3 and up, race pace included) is at most a quarter of the plan's running."""
    settings = PLANS[name]()
    total = fast = 0
    for week in season(settings):
        for s in runs(settings, week):
            for step in for_session(s).steps:
                seconds = step.repeats * step.seconds
                total += step.total_seconds
                if step.target is not None and (step.target.low >= 3 or step.target.race):
                    fast += seconds
    assert fast / total <= 0.25, round(fast / total, 3)


def test_start_running_grows_from_run_walk_to_5_km_without_stopping():
    settings = PLANS["start"]()
    weeks = season(settings)
    assert len(weeks) == 10 and weeks[0].phase is Phase.PREP
    first = runs(settings, weeks[0])
    assert len(first) == 3 and {s.name for s in first} == {"Run-walk: 1 min run, 2 min walk"}
    ratios = [RUN_WALK.match(runs(settings, w)[0].name) for w in weeks]
    minutes = [int(m.group(1)) for m in ratios if m]
    assert minutes == sorted(minutes) and minutes[-1] < 15
    assert [s.name for s in runs(settings, weeks[-1])][0] == "Continuous 5 km run"
    assert not any(s.hard for w in weeks for s in runs(settings, w))


def test_return_to_running_by_the_weeks_off():
    long_break = PLANS["return-long-break"]()
    weeks = season(long_break)
    assert len(weeks) == 8
    assert runs(long_break, weeks[0])[0].name == "Run-walk: 2 min run, 2 min walk"
    assert runs(long_break, weeks[-1])[0].name == "Long run"
    short = PLANS["return-short-break"]()
    assert len(season(short)) == 4
    assert all(not RUN_WALK.match(s.name) for w in season(short) for s in runs(short, w))


def test_a_goal_without_a_race_ends_with_a_time_trial():
    settings = PLANS["pb-5k"]()
    last = season(settings)[-1]
    trial = [s for s in runs(settings, last) if s.test]
    assert not last.race_week and [s.name for s in trial] == ["5 km time trial"]
    first_10k = PLANS["first-10k-open"]()
    weeks = season(first_10k)
    assert len(weeks) == 10 and runs(first_10k, weeks[-1])[0].name == "10 km time trial"


def test_race_week_has_the_race_and_sharpening_before_it():
    settings = PLANS["half"]()
    weeks = season(settings)
    last = weeks[-1]
    assert last.race_week and last.phase is Phase.TAPER and weeks[-2].phase is Phase.TAPER
    names = [s.name for s in runs(settings, last)]
    assert names == ["Race-pace run", "Easy run with strides", "Short shakeout run"]
    # 45% of the peak the plan reached, the race aside: no session of it longer than 45 minutes.
    assert max(minutes(settings, w) for w in weeks) == 280 and last.hours * 60 <= 280 * 0.45
    assert [s.minutes for s in runs(settings, last)] == [45, 45, 20]
    marathon = season(PLANS["marathon"]())
    assert [w.phase for w in marathon[-3:]] == [Phase.TAPER] * 3


def test_test_weeks_measure_the_paces_every_4th_week():
    settings = PLANS["half"]()
    weeks = season(settings)
    tests = [w.index for w in weeks if w.test]
    assert tests[0] == 0  # no threshold pace yet
    assert all(weeks[i].recovery for i in tests[1:])
    assert all(any(s.test for s in runs(settings, weeks[i])) for i in tests)
    # With a threshold pace, the first week trains instead.
    known = PLANS["half"](base=RUNNER.model_copy(update={"run_threshold_s_per_km": 290}))
    assert not season(known)[0].test


@pytest.mark.parametrize("curve", [TrainingCurve.STANDARD, TrainingCurve.GENTLE])
def test_run_tests_are_four_weeks_apart_at_least(curve):
    """A first-week test (no threshold pace yet) counts: the lighter week three weeks later has none."""
    settings = run_settings(HALF.key, race=race_day(16), curve=curve)
    weeks = season(settings)
    tests = [w.index for w in weeks if w.test]
    assert tests[0] == 0 and len(tests) >= 3
    assert all(b - a >= TEST_EVERY for a, b in zip(tests, tests[1:], strict=False)), tests
    lighter = [w.index for w in weeks if w.recovery]
    assert lighter[0] - tests[0] < TEST_EVERY and not weeks[lighter[0]].test


def test_paces_from_a_recent_race():
    settings = run_settings(HALF.key, race=race_day(14), recent_race={"distance_km": 10, "seconds": 2880})
    assert threshold_from(settings) == 288
    # Until a threshold pace is set, the plan's settings hold the one the race gives, so its workouts have paces.
    assert settings.run_threshold_s_per_km == 288
    assert effort_share(5) > effort_share(10) > effort_share(21.0975) > effort_share(42.195)
    # A race shorter or longer than threshold effort lasts: its pace times its distance's share of threshold speed.
    five_k = run_settings(HALF.key, race=race_day(14), recent_race={"distance_km": 5, "seconds": 1500})
    assert threshold_from(five_k) == 315  # 5:00 per km over 5 km is faster than threshold
    half = run_settings(HALF.key, race=race_day(14), recent_race={"distance_km": HALF_KM, "seconds": 6330})
    assert threshold_from(half) == 285  # 5:00 per km over a half marathon is slower than threshold
    # A threshold pace in Settings wins.
    known = RUNNER.model_copy(update={"run_threshold_s_per_km": 300})
    settings = run_settings(HALF.key, race=race_day(14), recent_race={"distance_km": 10, "seconds": 2880}, base=known)
    assert threshold_from(settings) == 300


def test_the_goal_time_is_checked_against_the_paces():
    fast = {"distance_km": 10, "seconds": 2400}  # 40:00 for 10 km

    def check(goal_seconds: int):
        settings = run_settings(
            BEST.key, distance_km=10, last=race_day(10), goal_seconds=goal_seconds, recent_race=fast
        )
        return goal_check(race_type(settings), settings, season(settings), START_DAY)

    out_of_reach = check(2100)
    assert out_of_reach.out_of_reach and out_of_reach.realistic_seconds > 2100
    assert not check(2340).out_of_reach


def test_more_runs_a_week_hold_more_running():
    three = season(run_settings(HALF.key, race=race_day(14), days=3))
    five = season(run_settings(HALF.key, race=race_day(14), days=5))
    assert max(w.hours for w in five) > max(w.hours for w in three)


def test_the_marathon_builds_to_the_peak_weekly_distance():
    settings = PLANS["marathon"]()  # 60 km a week at the default easy pace, 6:30 per km
    assert max(w.hours for w in season(settings)) == pytest.approx(60 * 390 / 3600, abs=0.1)


def test_the_long_run_stops_at_its_cap():
    """More running a week than four runs hold: the long run takes what the others can't, up to the distance's cap."""
    settings = run_settings(MARATHON.key, race=race_day(20), weekly_km=100)
    weeks = season(settings)
    cap = LONG_RUN[MARATHON_KM][1]
    longest = [max(s.minutes for s in runs(settings, w)) for w in weeks if not w.race_week]
    assert cap == 180 and max(longest) == cap and longest.count(cap) >= 3
    assert_running_plan_rules(settings, weeks)


def test_the_plan_starts_from_the_runners_recent_running():
    volume = StartingVolume(hours=4, weeks=6, run_hours=2.0, before=START_DAY)
    settings = PLANS["half"](base=RUNNER.model_copy(update={"starting_volume": volume}))
    assert season(settings)[0].hours == 2.0


def test_an_easy_week_keeps_every_run_easy():
    settings = PLANS["half"]()
    for week in season(settings):
        if week.recovery:
            assert all(s.intensity is Intensity.EASY or s.test for s in runs(settings, week))


def test_finished_weeks_stay_and_the_weeks_after_ramp_on():
    settings = PLANS["half"]()
    first = season(settings)
    done = [
        {"start": w.start, "phase": w.phase.value, "hours": w.hours + 0.5, "recovery": w.recovery} for w in first[:3]
    ]
    again = season(settings.model_copy(update={"finished_weeks": Settings(finished_weeks=done).finished_weeks}))
    assert [w.hours for w in again[:3]] == [d["hours"] for d in done]
    loading = again[4]
    assert loading.hours * 60 <= done[2]["hours"] * 60 * 1.10
    assert all(w.longest_run for w in again[:-1])


# --- The training curve --------------------------------------------------------------------------------------------


def test_standard_and_fast_build_alike_and_gentle_more_slowly():
    standard, fast, gentle = (season(PLANS["marathon"](curve=c)) for c in ("standard", "fast", "gentle"))
    assert standard == fast
    # Gentle: 5% a week at most, the long run too, and every 3rd week of Base and Build lighter.
    loading = [w for w in gentle if not (w.recovery or w.phase is Phase.TAPER or w.race_week)]
    for before, after in zip(loading, loading[1:], strict=False):
        assert after.hours * 60 <= before.hours * 60 * 1.05 + 1
        assert after.longest_run <= before.longest_run * 1.05 + 1
    block = [w for w in gentle if w.phase in (Phase.BASE, Phase.BUILD)]
    assert [w.index for w in block if w.recovery] == list(range(2, len(block), 3))
    assert max(w.hours for w in gentle) < max(w.hours for w in standard)
    # No curve goes past the caps.
    assert all(c.ramp <= RAMP_MOST and c.long_ramp <= RAMP_MOST and c.lighter_every <= 4 for c in CURVES.values())


def test_the_curve_changes_the_rate_only():
    for name in ("half", "pb-10k-race", "pb-5k", "start"):
        standard, gentle = season(PLANS[name]()), season(PLANS[name](curve=TrainingCurve.GENTLE))
        # The same phases and the same start; a race week or a time trial week is sized from the running the plan
        # reached, so a slower curve's is no bigger.
        assert [w.phase for w in gentle] == [w.phase for w in standard]
        assert gentle[0].hours == standard[0].hours
        assert gentle[-1].hours <= standard[-1].hours
    # The run-walk steps are the plan's own, whatever the curve.
    walk = [
        [s.name for s in runs(PLANS["start"](curve=c), w)]
        for c in ("standard", "gentle")
        for w in season(PLANS["start"]())[:8]
    ]
    assert walk[:8] == walk[8:]
    # A run test still goes in a lighter week, four weeks apart at least.
    gentle = season(PLANS["marathon"](curve=TrainingCurve.GENTLE))
    tests = [w.index for w in gentle if w.test and w.recovery]
    assert tests and all(b - a >= 4 for a, b in zip(tests, tests[1:], strict=False))


def test_a_curve_that_cant_reach_the_peak_week_says_so():
    assert curve_note(PLANS["half"]()) is None
    note = curve_note(PLANS["half"](curve=TrainingCurve.GENTLE))
    assert note.startswith("On the Gentle curve this plan builds to 236 minutes of running a week, short of its 280.")
    assert note.endswith("The Standard curve reaches it.")
    # The plan keeps the curve it was given.
    assert PLANS["half"](curve=TrainingCurve.GENTLE).training_curve is TrainingCurve.GENTLE


def test_what_a_plan_builds_to_is_its_biggest_loading_week():
    """A first 10 km in six weeks with two runs from 15 minutes a week: the 80-minute time trial week isn't what
    the plan builds to."""
    settings = run_settings(FIRST.key, distance_km=10, last=race_day(6), days=2, base=measured(0.25))
    weeks = season(settings)
    assert [minutes(settings, w) for w in weeks] == [20, 22, 24, 16, 26, 80]
    assert curve_note(settings).startswith(
        "On the Standard curve this plan builds to 26 minutes of running a week, short of its 120."
    )


def test_a_goal_run_well_over_the_longest_run_before_it_says_so():
    """The time trial and start running's 5 km are the plan's goal, so the single-run rule doesn't hold them; the
    session and a line for setup say when one is more than 10% over the longest run of the four weeks before."""
    little = run_settings(FIRST.key, distance_km=10, last=race_day(6), days=2, base=measured(0.25))
    trial, before = goal_run(little)
    assert (trial.name, trial.minutes, before) == ("10 km time trial", 80, 26)
    said = runs(little, season(little)[-1])[0].trade_off
    assert "about 80 minutes and your longest run in the four weeks before it is 26" in said
    assert goal_run_note(little) == (
        "This plan ends with a 10 km time trial of about 80 minutes, and its longest run before that is 26 minutes. "
        "More weeks, or starting from more running, would bring them closer."
    )
    # The default first 10 km: 80 minutes after a longest run of 68.
    usual = PLANS["first-10k-open"]()
    assert goal_run(usual)[1] == 68 and "longest run before that is 68 minutes" in goal_run_note(usual)
    # Within 10% of the longest run before it, or a plan with a race: nothing to say.
    for name in ("pb-5k", "start", "half", "base"):
        settings = PLANS[name]()
        assert goal_run(settings) is None and goal_run_note(settings) is None, name
        assert not any("longest run in the four weeks" in s.trade_off for s in runs(settings, season(settings)[-1]))
    # Start running for a slow runner: 5 km is 50 minutes, the longest run before it 40.
    slow = run_settings(START.key, run_minutes=1, base=RUNNER.model_copy(update={"run_threshold_s_per_km": 480}))
    first, before = goal_run(slow)
    assert (first.name, first.minutes, before) == ("Continuous 5 km run", 50, 40)
    assert goal_run_note(slow).startswith("This plan ends with 5 km without stopping of about 50 minutes")
    assert "your longest run in the four weeks before it is 40" in runs(slow, season(slow)[-1])[0].trade_off
    # The earlier weeks say nothing of it.
    assert not any("four weeks before" in s.trade_off for w in season(little)[:-1] for s in runs(little, w))


def test_a_hard_session_is_never_longer_than_the_long_run():
    """A 100-minute week of five runs asks for a 30-minute tempo run: beside a 25-minute long run it would be the
    week's longest run, which the solver refuses, so the week holds easy running; beside 30 minutes it goes in."""
    short = _runs(100, 5, 25, False, ["Tempo run"], 5.0, False)
    assert short.long == 25 and short.hard == () and short.easy == (25, 25, 25)
    room = _runs(100, 5, 30, False, ["Tempo run"], 5.0, False)
    assert room.hard == (("Tempo run", 30),) and room.easy == (20, 20)
    # A bigger week's hard session is as long as the long run at most, in whole fives.
    capped = _runs(300, 4, 43, False, ["Threshold intervals"], 21.0975, False)
    assert capped.hard == (("Threshold intervals", 40),)


def test_what_the_catalogues_share():
    curve = catalogue.Curve(ramp=0.15, long_ramp=0.15, lighter_every=4, least=30, long_least=30)
    # A share of the week, or the least step when that is more; never past the peak.
    assert catalogue.grown(100, curve, 600) == 130 and catalogue.grown(400, curve, 600) == pytest.approx(460)
    assert catalogue.grown(590, curve, 600) == 600 and catalogue.grown(700, curve, 600) == 700
    assert (
        catalogue.long_session(200, 90, curve, 60, 240) == 120
        and catalogue.long_session(20, None, curve, 60, 240) == 60
    )
    # Never past the cap, with a long session before it or without.
    assert catalogue.long_session(500, None, curve, 60, 240) == 240
    assert catalogue.long_session(500, 230, curve, 60, 240) == 240
    # The floor gives way to the ramp: a long session below it grows up to it, a step at a time.
    assert catalogue.long_session(20, 30, catalogue.Curve(0.10, 0.10, 4), 60, 240) == 33
    # Minutes over sessions alike, in whole fives of the most at most; the odd minutes on the first when exact.
    assert catalogue.alike(68, 3, 75) == [25, 20, 20] and catalogue.alike(68, 3, 75, exact=True) == [28, 20, 20]
    assert catalogue.alike(200, 2, 75) == [75, 75] and catalogue.alike(40, 0, 75) == []
    assert [catalogue.lighter(i, curve) for i in range(8)] == [False, False, False, True] * 2
    # Counted back from the end: the last week, the taper, Peak, then Build and Base from what is left.
    counted = catalogue.phases(12, last=1, taper=1, build_most=8, build_least=3)
    assert [p.value for p in counted] == ["Base"] * 4 + ["Build"] * 4 + ["Peak"] * 2 + ["Taper"] * 2
    assert HALF.goal(None) is GoalType.EVENT and FIRST.goal(None) is GoalType.HABIT
    assert catalogue.length(HALF, START_DAY, race_day(12)) == 12


# --- Days off and races on the way ----------------------------------------------------------------------------------


def test_days_off_running_leave_a_week_less_and_no_test():
    first, back = START_DAY + timedelta(weeks=3), START_DAY + timedelta(weeks=3, days=4)
    off = TrainingBreak(kind=BreakKind.INJURED, sports=["run"], start=first, end=back, through=back)
    whole = season(PLANS["half"]())
    settings = PLANS["half"]().model_copy(update={"breaks": [off]})
    weeks = season(settings)
    assert weeks[3].paused and weeks[3].sized == whole[3].hours and weeks[3].hours < whole[3].hours
    assert not weeks[2].paused
    # A swim-only injury changes nothing in a running plan.
    swim = off.model_copy(update={"sports": ["swim"]})
    assert season(PLANS["half"]().model_copy(update={"breaks": [swim]})) == whole
    schedule = plan_week(settings, weeks[3])
    assert_hard_rules(settings, schedule)


def test_a_b_race_on_the_way_makes_its_days_lighter():
    day = START_DAY + timedelta(weeks=5, days=6)
    race = TuneUpRace(name="Invented 10 km", day=day, type="run", legs_km={"run": 10}, priority=RacePriority.B)
    settings = PLANS["marathon"]().model_copy(update={"tune_ups": [race]})
    weeks, whole = season(settings), season(PLANS["marathon"]())
    assert weeks[5].lighter is not None and weeks[5].sized == whole[5].hours
    assert [w.hours for w in weeks[:5]] == [w.hours for w in whole[:5]]
    schedule = plan_week(settings, weeks[5])
    assert schedule.optimal
    assert_hard_rules(settings, schedule)
    assert_running_plan_rules(settings, weeks)


def test_a_b_race_in_a_plan_without_a_race_has_no_taper_to_run_into():
    day = START_DAY + timedelta(weeks=5, days=6)
    race = TuneUpRace(name="Invented 10 km", day=day, type="run", legs_km={"run": 10}, priority=RacePriority.B)
    settings = PLANS["base"]().model_copy(update={"tune_ups": [race]})
    weeks = season(settings)
    assert weeks[5].lighter is not None and tune_ups.taper_start(weeks) is None
    assert tune_ups.warnings(settings, race, weeks) == []
    # A plan with a race still says when the B race runs into its taper.
    late = race.model_copy(update={"day": race_day(13)})
    half = PLANS["half"]().model_copy(update={"tune_ups": [late]})
    assert "taper" in tune_ups.warnings(half, late, season(half))[0]


# --- From little running -------------------------------------------------------------------------------------------


def test_a_plan_from_little_running_hands_out_the_weeks_minutes_and_no_more():
    """A half marathon in 12 weeks with 4 runs a week, from an hour of running a week: the long run's floor (60),
    a hard session's shortest (30) and the peak the template would like (280) all give way to the ramp."""
    settings = run_settings(HALF.key, race=race_day(12), days=4, base=measured(1.0))
    weeks = season(settings)
    assert_running_plan_rules(settings, weeks)
    handed = [minutes(settings, w) for w in weeks]
    assert handed == [round(w.hours * 60) for w in weeks] and handed[0] == 60
    first = runs(settings, weeks[0])
    assert [(s.name, s.minutes) for s in first] == [("Long run", 30), ("Easy run with strides", 30)]
    # What the week had no room for, in words.
    assert "2 runs fewer than your 4" in first[0].trade_off
    assert "The long run is 30 minutes, short of the 60 a Half marathon plan builds from" in first[0].trade_off
    assert "no room for a hard session yet" in first[0].trade_off
    # No hard session until the week holds one with easy running around it, and then at most 40% of it.
    for w in weeks[:-1]:
        hard = [s for s in runs(settings, w) if s.hard]
        assert sum(s.minutes for s in hard) <= minutes(settings, w) * 0.4
        assert any(not s.hard and not s.long for s in runs(settings, w))
    # The taper and race week come down from what was reached, not from the template's peak.
    assert max(handed) == handed[9] == 99 and handed[10] < handed[9] and handed[11] < handed[10]
    assert handed[11] == 40  # 45% of 99 minutes, in whole fives
    assert curve_note(settings) == (
        "On the Standard curve this plan builds to 99 minutes of running a week, short of its 280. More weeks, or "
        "starting from more running, would reach it."
    )


def test_race_week_is_sized_from_the_running_reached():
    """A marathon in 14 weeks with 7 runs a week, from an hour a week: race week is under the biggest week."""
    settings = run_settings(MARATHON.key, race=race_day(14), days=7, base=measured(1.0))
    weeks = season(settings)
    assert_running_plan_rules(settings, weeks)
    handed = [minutes(settings, w) for w in weeks]
    assert handed[-1] <= max(handed) * 0.45 and max(s.minutes for s in runs(settings, weeks[-1])) <= 30
    assert handed[-1] < handed[-2] < handed[-3] < max(handed)


@pytest.mark.parametrize("key", TEMPLATES)
@pytest.mark.parametrize("hours", [0.5, 1.0, 3.0, 8.0])
def test_the_rules_hold_from_any_recent_running(key, hours):
    template = TEMPLATES[key]
    for days in range(template.days_range[0], template.days_range[1] + 1):
        for curve in (TrainingCurve.GENTLE, TrainingCurve.STANDARD):
            race = race_day(template.weeks[0]) if template.needs_race else None
            settings = run_settings(key, race=race, days=days, curve=curve, base=measured(hours))
            assert_running_plan_rules(settings, season(settings))


def test_start_running_from_measured_running_holds_its_weeks_minutes():
    settings = run_settings(START.key, run_minutes=1, base=measured(0.5))
    weeks = season(settings)
    # A run-walk session is 20 minutes at least, walking included: three of them are the week.
    assert weeks[0].hours == 1.0 and [s.minutes for s in runs(settings, weeks[0])] == [20, 20, 20]
    assert all(minutes(settings, w) == round(w.hours * 60) for w in weeks)
    assert_running_plan_rules(settings, weeks)


# --- The race's weekday, and a plan that ends in the middle of a week ----------------------------------------------


@pytest.mark.parametrize(
    "weekday, names",
    [
        (0, []),
        (1, ["Short shakeout run"]),
        (2, ["Easy run with strides", "Short shakeout run"]),
        (3, ["Race-pace run", "Easy run with strides", "Short shakeout run"]),
        (6, ["Race-pace run", "Easy run with strides", "Short shakeout run"]),
    ],
)
def test_race_week_is_for_the_days_before_the_race(weekday, names):
    settings = run_settings(HALF.key, race=race_day(14) - timedelta(days=6 - weekday))
    week = season(settings)[-1]
    assert week.race_week and [s.name for s in runs(settings, week)] == names
    assert minutes(settings, week) == round(week.hours * 60)
    schedule = plan_week(settings, week)
    assert schedule.optimal and not schedule.dropped
    assert_hard_rules(settings, schedule)
    assert all(p.day < weekday for p in schedule.placements)
    # The race-pace session is early: not in the two days before the race.
    assert all(p.day < weekday - 2 for p in schedule.placements if p.session.key)


@pytest.mark.parametrize(
    "plan",
    [
        lambda last: run_settings(BEST.key, distance_km=5, last=last, base=LIFTS),
        lambda last: run_settings(BASE.key, last=last, long_run_day=5),
        lambda last: run_settings(START.key, last=last),
    ],
    ids=["a personal best by Wednesday", "base building to Wednesday", "start running to Wednesday"],
)
def test_a_plan_without_a_race_ends_on_its_last_day(plan):
    wednesday = race_day(10) - timedelta(days=4)
    settings = plan(wednesday)
    weeks = season(settings)
    last = weeks[-1]
    assert not last.race_week and has_race(settings) is False
    made = sessions_for(settings, last)
    assert made and all(s.until == 2 for s in made)
    # Three days of the week are in the plan: fewer runs, and less running, than the week ending on a Sunday.
    sunday = plan(race_day(10))
    assert len(runs(settings, last)) < len(runs(sunday, season(sunday)[-1]))
    schedule = plan_week(settings, last)
    assert schedule.optimal and not [s for s in schedule.dropped if s.sport is Sport.RUN]
    assert_hard_rules(settings, schedule)
    assert schedule.placements and all(p.day <= 2 for p in schedule.placements)
    # The weeks before it are whole.
    assert all(s.until is None for s in sessions_for(settings, weeks[-2]))
    assert_running_plan_rules(settings, weeks)


def test_a_session_dropped_for_the_plans_last_day_says_so():
    """Every window from Monday to Wednesday closed: the last week's runs have nowhere to go, and say why."""
    settings = run_settings(BASE.key, last=race_day(10) - timedelta(days=4))
    last = season(settings)[-1]
    edits = WeekEdits(blocked=[BlockedTime(weekday=day, start="00:00", end="23:59") for day in range(3)])
    schedule = plan_week(settings, last, edits=edits)
    assert schedule.dropped and not schedule.placements
    assert all("the plan ends on Wednesday" in schedule.drop_reasons[s.id] for s in schedule.dropped)


# --- Solved weeks --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", TEMPLATES)
def test_hard_rules_on_every_week_of_a_default_season(key):
    """Every week of a default season of each template, with the default week around it (strength, the other
    activities): every hard rule, each solve proven best on one worker, and every run of the week placed."""
    settings = DEFAULTS[key](base=Settings())
    weeks = season(settings)
    assert_running_plan_rules(settings, weeks)
    for week in weeks:
        schedule = plan_week(settings, week)
        assert schedule.optimal, week.index
        assert_hard_rules(settings, schedule)
        placed = {p.session.id for p in schedule.placements}
        assert {s.id for s in runs(settings, week)} <= placed, (week.index, [s.name for s in schedule.dropped])


@pytest.mark.parametrize("key", TEMPLATES)
@pytest.mark.parametrize("most", [False, True], ids=["usual runs a week", "most runs a week"])
def test_nothing_is_dropped_for_a_runner_with_nothing_else_in_the_week(key, most):
    """A runner with no strength and no other activity: every session of every week of each template's default
    season is placed. No run is longer than the week's long run, which the solver would refuse
    (`solver._long_run_longest`)."""
    template = TEMPLATES[key]
    settings = DEFAULTS[key](days=template.days_range[1] if most else None)
    for week in season(settings):
        schedule = plan_week(settings, week)
        assert schedule.optimal, week.index
        assert not schedule.dropped, (week.index, [(s.name, s.minutes) for s in schedule.dropped])
        assert {p.session.id for p in schedule.placements} == {s.id for s in sessions_for(settings, week)}
        assert_hard_rules(settings, schedule)


@pytest.mark.parametrize("name", ["start", "pb-10k-race", "half", "marathon-6-runs"])
@pytest.mark.parametrize("curve", [TrainingCurve.GENTLE, TrainingCurve.STANDARD])
def test_hard_rules_on_solved_weeks(name, curve):
    settings = PLANS[name](curve=curve, base=RUNNER.model_copy(update={"strength_sessions": 2}))
    weeks = season(settings)
    for week in weeks[:: max(len(weeks) // 4, 1)] + [weeks[-1]]:
        schedule = plan_week(settings, week)
        assert_hard_rules(settings, schedule)


def test_the_long_run_goes_on_its_day():
    for day in (2, 5, 6):
        settings = run_settings(HALF.key, race=race_day(14), long_run_day=day)
        week = season(settings)[5]
        schedule = plan_week(settings, week)
        long = [p for p in schedule.placements if p.session.long]
        assert [p.day for p in long] == [day], day
        # On its day it costs nothing, a weekday included, and nothing is said.
        assert not any("long-run day" in t or "on a weekday" in t for t in schedule.tradeoffs)


def test_a_long_run_off_its_day_says_so_and_asks():
    settings = run_settings(HALF.key, race=race_day(14), long_run_day=2)
    week = season(settings)[5]
    # Wednesday has no room: its windows are closed this week.
    schedule = plan_week(settings, week, WeekEdits(windows={2: []}))
    long = next(p for p in schedule.placements if p.session.long)
    assert long.day != 2
    said = f"{long.session.name} is on {DAY_NAMES[long.day]}, not your long-run day (Wed)."
    assert said in explain(settings, schedule)
    # It is the athlete's call, under the rule for a long session on a weekday.
    assert "long_off_day" in ASK_RULES["long_on_weekday"]
    assert any(d["session"] == long.session.id for d in schedule.decisions)


def test_a_stored_week_holds_a_day_and_a_last_day_only_for_a_session_that_has_one():
    triathlon = Settings()
    week = season(triathlon)[3]
    stored = _schedule_to_json(plan_week(triathlon, week))
    assert '"day": null' not in stored and '"until"' not in stored and '"switched_from"' in stored
    settings = run_settings(HALF.key, race=race_day(14), long_run_day=5)
    schedule = plan_week(settings, season(settings)[5])
    back = _schedule_from_json(_schedule_to_json(schedule))
    assert back.placements == schedule.placements
    assert [p.session.day for p in back.placements if p.session.long] == [5]
    assert '"until"' not in _schedule_to_json(schedule)
    # The last week of a plan that ends on a Wednesday holds each session's last day.
    ending = run_settings(BASE.key, last=race_day(10) - timedelta(days=4))
    schedule = plan_week(ending, season(ending)[-1])
    back = _schedule_from_json(_schedule_to_json(schedule))
    assert back.placements == schedule.placements and {p.session.until for p in back.placements} == {2}


OPEN = FacilityHours(weekdays=parse_ranges("6:00–22:00"), weekends=parse_ranges("6:00–22:00"))
INDOORS = {
    "track": RUNNER.model_copy(
        update={"home_treadmill": False, "gym_treadmills": False, "facilities": {Facility.TRACK: OPEN}}
    ),
    HOME: RUNNER.model_copy(update={"home_treadmill": True, "gym_treadmills": False}),
}


@pytest.mark.parametrize("place", INDOORS, ids=["the track", "the treadmill at home"])
def test_a_running_plans_week_reads_a_days_own_opening_hours(place):
    """A week of weather that sends every run indoors, to the one place the runner has: closed on two of its days
    this week only (`WeekEdits.hours`), the runs go indoors on the other days."""
    settings = run_settings(HALF.key, race=race_day(14), days=5, base=INDOORS[place])
    week = season(settings)[5]
    storm = {(day, hour): 500 for day in range(7) for hour in range(24)}
    usual = plan_week(settings, week, weather=storm)
    assert len(usual.placements) == 5 and all(p.indoor for p in usual.placements)
    shut = sorted({p.day for p in usual.placements})[:2]
    edits = WeekEdits(hours={place: dict.fromkeys(shut, [])})
    after = plan_week(settings, week, edits, weather=storm)
    assert not after.dropped and all(p.indoor and p.day not in shut for p in after.placements)
    assert_hard_rules(settings, after, hours=edits.hours)
    # Settings keep the usual hours, and the week without the change is as it was.
    assert plan_week(settings, week, weather=storm).placements == usual.placements


# --- Beside another plan -------------------------------------------------------------------------------------------

# The default triathlon season and a half marathon plan over the same weeks. In the app two plans of one sport are
# refused before the solve (a triathlon plans the running); here they are the two plan types there are, and the
# solve treats them as any two plans.
TRIATHLON = Settings()
BESIDE = settings_for(
    TRIATHLON, RunPlan(template=HALF.key, long_run_day=6), START_DAY, race_day(14), name="Invented Half"
)


def parts(start: date, running_first: bool) -> list[PlanPart]:
    found = [
        PlanPart("plan-run", "Invented Half", BESIDE, next(w for w in season(BESIDE) if w.start == start)),
        PlanPart("plan-tri", "Half Ironman", TRIATHLON, next(w for w in season(TRIATHLON) if w.start == start)),
    ]
    return found if running_first else found[::-1]


@pytest.mark.parametrize("running_first", [True, False])
def test_a_running_plans_week_beside_another_plan(running_first):
    primary, secondary = ("plan-run", "plan-tri") if running_first else ("plan-tri", "plan-run")
    for week in (1, 5, 13):  # a loading week of both, a Build week of the running plan, its race week
        found = parts(START_DAY + timedelta(weeks=week), running_first)
        schedule = plan_weeks(found)
        assert schedule.optimal, week
        assert_hard_rules(found[0].settings, schedule)
        assert_plan_rules(found[0].settings, schedule, {secondary})
        sessions = [p.session for p in schedule.placements] + schedule.dropped
        assert {s.plan for s in sessions} == {"", secondary}, primary
        # The running plan's long run keeps its day of its own in the shared week.
        ours = "" if running_first else "plan-run"
        assert all(s.day == 6 for s in sessions if s.plan == ours and s.long and s.sport is Sport.RUN and week != 13)


# --- Solve time ----------------------------------------------------------------------------------------------------


def test_solve_times_on_one_worker(record_property):
    """A running plan's weeks alone and beside a second plan, on one worker with a fixed seed: each solve is proven
    best. The times are recorded (``-rP`` or the junit report shows them), not asserted: the machine may be busy."""
    settings = DEFAULTS[MARATHON.key](base=Settings())
    alone = []
    for week in season(settings):
        began = time.perf_counter()
        assert plan_week(settings, week).optimal, week.index
        alone.append(time.perf_counter() - began)
    beside = []
    for week in (1, 5, 9):
        for running_first in (True, False):
            began = time.perf_counter()
            assert plan_weeks(parts(START_DAY + timedelta(weeks=week), running_first)).optimal, week
            beside.append(time.perf_counter() - began)
    record_property("alone_max_s", round(max(alone), 2))
    record_property("beside_max_s", round(max(beside), 2))
    print(f"alone: {len(alone)} weeks, longest {max(alone):.2f} s")
    print(f"beside: {len(beside)} weeks, longest {max(beside):.2f} s")
