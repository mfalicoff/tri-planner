"""Running plans: the catalogue's seven plan types, their weeks and their runs (docs/training-science.md, "Running
plans").

The templates (`TEMPLATES`): start running, a first 5 km or 10 km, a 5 km or 10 km personal best, the half marathon,
the marathon, base building and return to running. Each has its goal types, its length, what it asks the runner
(`settings.RunPlan`) and a session library by phase; what the catalogues share (a plan type, the training curve, the
phases counted back) is `catalogue.py`. A running plan is a race type with one run leg (`races.race_type`), so the
weekly solve, several plans at once, strength, the race day, race pace and the goal time's realism check treat it like
a triathlon; only its weeks (`season`, behind `plan.season`) and their sessions (`sessions`, its race type's library)
are its own. `settings_for` puts a running plan's settings together and `check` refuses what a template doesn't take.

- **Volume in minutes, from the runner's inputs.** A running plan doesn't read the triathlon hours range: the week's
  running grows from the runner's recent running (`StartingVolume.run_hours`, else a share of the plan's peak) to the
  peak its template, distance and runs a week set (`peak_minutes`), or the weekly distance the runner asked for at
  their easy pace. Beside a plan that comes before it, it peaks at what that plan leaves of the athlete's weekly
  hours at most (`Settings.hours_left`).
- **A week is the runs it holds.** `season` builds each week's runs (`_settle`, `_build`) and the week's hours are
  their minutes; `sessions` builds the same runs from the week. The next week grows from what was handed out, so no
  floor, shortest session or template peak takes the runner past the ramp: a week too small for a hard session, a
  run test, the distance's long run or the runs asked for holds what fits and says so (`_notes`), and `curve_note`
  says when the plan can't reach its peak week by its date. The one run the ramp doesn't hold is the plan's own goal
  run (a time trial, start running's 5 km): when it is well over the longest run before it, its session says so, and
  `goal_run_note` has the line for setup.
- **The training curve** (`CURVES`, `Settings.training_curve`): Standard and Fast grow the week and the long run by
  10% a week at most with every 4th week of Base and Build lighter (`RECOVERY_SHARE`); Gentle by 5% with every 3rd.
  No curve goes past `RAMP_MOST`.
- **The long run** is a share of the week, at most half of it, within the template's floor and cap, and never more
  than the curve's share over the last loading week's longest run: the floor gives way to the ramp. No run of a week
  is longer than its long run, which the solver would refuse to place (`solver._long_run_longest`): a hard session
  is at most as long, an easy run too, and a week whose run test is longer marks no long run. The taper never goes
  longer than the long runs before it (`Week.longest_run` holds each week's long run, or the most a run may be in a
  week that marks none), and the long run goes on the runner's long-run day when that day has room (`Session.day`).
- **About 80/20.** At most two hard sessions a week (one with three runs or fewer), each `HARD_SHARE` of the week
  and together at most `HARD_SESSIONS_MOST` of it, warm-ups and cool-downs included; the rest easy.
- **Phases.** A plan with a race or a time to run counts back from its date: Base, Build, Peak, then the taper and
  race week (or a time trial week when the goal has no race), each a share of the running the plan reached. Race
  week is for the days before the race (`_race_week`). Habit plans are Base, with run-walk weeks first (Prep) when
  the runner starts or comes back from a break. A plan without a race ends on its last day: its last week holds the
  days up to it, and nothing goes after (`last_weekday`, `Session.until`).
- **Paces** come from the threshold pace in Settings (Garmin, a run test), else from a recent race or time trial
  (`threshold_from`); a test in a lighter week, `TEST_EVERY` weeks after the last one at least, re-measures them for
  the plans that test.
- **Days off ill or injured** (`breaks.py`) leave a week the share of its running they leave, as in a triathlon
  season (`Week.paused`, `Week.sized`); `plan.season` adds the lighter days around a B race on the way.

Pure.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from ..core import breaks
from ..core.settings import FinishedWeek, GoalType, RunPlan, Settings, TrainingCurve
from . import catalogue
from .catalogue import OPEN_WEEKS, Curve, Template
from .catalogue import five as _five
from .sessions import (
    RUN_TEST,
    RUN_WALK_PREFIX,
    SHORTEST_EASY,
    TEST_MINUTES,
    Intensity,
    Phase,
    Session,
    Sport,
    Week,
    monday_of,
    rotated,
    turn_of,
)

HABIT, EVENT, PERFORMANCE = GoalType.HABIT, GoalType.EVENT, GoalType.PERFORMANCE
FIVE_K, TEN_K = 5.0, 10.0
HALF_KM, MARATHON_KM = 21.0975, 42.195


START = Template(
    "start-running",
    "Start running",
    "From run-walk to 5 km without stopping.",
    (HABIT,),
    (8, 10),
    (FIVE_K,),
    days=3,
    days_range=(3, 4),
    default_weeks=9,
    fast=False,
)
FIRST = Template(
    "5k-10k",
    "First 5 km or 10 km",
    "Finish your first 5 km or 10 km, on a race day or when the plan ends.",
    (HABIT, EVENT),
    (6, 10),
    (FIVE_K, TEN_K),
    days=3,
    default_weeks=8,
)
BEST = Template(
    "personal-best",
    "5 km or 10 km personal best",
    "A faster 5 km or 10 km: intervals, tempo runs and one long run a week.",
    (PERFORMANCE, EVENT),
    (8, 12),
    (FIVE_K, TEN_K),
    days=4,
    tests=True,
    default_weeks=10,
)
HALF = Template(
    "half-marathon",
    "Half marathon",
    "21.1 km on race day, counted back from the date.",
    (EVENT,),
    (10, 16),
    (HALF_KM,),
    days=4,
    taper=1,
    tests=True,
)
MARATHON = Template(
    "marathon",
    "Marathon",
    "42.2 km on race day, with a taper before it.",
    (EVENT,),
    (14, 20),
    (MARATHON_KM,),
    days=4,
    taper=2,
    tests=True,
)
BASE = Template(
    "base-building",
    "Base building",
    "Steady easy running, up to a weekly distance.",
    (HABIT,),
    (4, 52),
    (),
    days=4,
    tests=True,
)
RETURN = Template(
    "return-to-running",
    "Return to running",
    "Back after time off: run-walk first, no hard runs.",
    (HABIT,),
    (4, 8),
    (),
    days=3,
    default_weeks=6,
    fast=False,
)

TEMPLATES: dict[str, Template] = {t.key: t for t in (START, FIRST, BEST, HALF, MARATHON, BASE, RETURN)}

# On the Standard training curve the week's running and the long run grow by at most this share a week
# (docs/training-science.md, "Running plans"), and every 4th week of Base and Build is lighter.
RAMP = 0.10
LONG_RAMP = 0.10
# What no curve changes (docs/training-science.md, "Training curve"): running never grows by more than this a week,
# the long run neither, and a lighter week is never rarer than every this-many-th.
RAMP_MOST = 0.10
LIGHTER_RAREST = 4
# Each training curve's figures for running. Fast is Standard: running's rates are where the evidence of harm is.
CURVES: dict[TrainingCurve, Curve] = {
    TrainingCurve.GENTLE: Curve(ramp=0.05, long_ramp=0.05, lighter_every=3),
    TrainingCurve.STANDARD: Curve(ramp=RAMP, long_ramp=LONG_RAMP, lighter_every=4),
    TrainingCurve.FAST: Curve(ramp=RAMP, long_ramp=LONG_RAMP, lighter_every=4),
}
CURVE_LABELS = {TrainingCurve.GENTLE: "Gentle", TrainingCurve.STANDARD: "Standard", TrainingCurve.FAST: "Fast"}
# A run test goes in a lighter week, this many weeks after the last one at least, whatever the curve.
TEST_EVERY = 4
# A lighter week is this share of the week before (and of its long run).
RECOVERY_SHARE = 0.7
LONG_RECOVERY_SHARE = 0.75
# Without measured running, a plan starts at this share of its peak.
START_SHARE = 0.6
# The easy pace without a threshold pace, in seconds per km (6:30 per km), and easy pace's share of threshold speed.
EASY_PACE_S = 390
EASY_SHARE = 0.78
# The threshold pace a time trial is sized for without one (5:30 per km).
DEFAULT_THRESHOLD_S = 330
# The long run's share of the week, by runs a week.
LONG_SHARE = {2: 0.45, 3: 0.38, 4: 0.32, 5: 0.3, 6: 0.28, 7: 0.26}
# The longest easy run, and a hard session's share of the week.
EASY_MOST = 75
HARD_SHARE = 0.2
HARD_LEAST = 30
# The hard sessions of a week, warm-ups and cool-downs included, are at most this share of its running: about half
# of a hard session is hard, so the hard running stays near a fifth (docs/training-science.md, "Running plans").
HARD_SESSIONS_MOST = 0.4
# The shortest run a week is split into, a run test's minutes, and the shortest run there is (a shakeout, the one
# run of a week that holds less than a shortest easy run).
SHORTEST = SHORTEST_EASY[Sport.RUN]
TEST = TEST_MINUTES[Sport.RUN]
SHORTEST_RUN = 10
# The taper's weeks before race week, as shares of the peak (the last one last), and race week's, the race aside.
TAPER_SHARES = {1: (0.7,), 2: (0.8, 0.65)}
RACE_WEEK_SHARE = 0.45
TRIAL_WEEK_SHARE = 0.6
# Race week's running is for this many days before the race, less with fewer; its race-pace session and its run with
# strides are this long at most, and the shakeout is this long.
RACE_WEEK_DAYS = 5
SHARPEN_MOST = 45
SHAKEOUT = 20
# Run-walk becomes continuous running once a run part reaches this many minutes; start running aims for this many
# minutes without stopping before its last week.
CONTINUOUS = 15
START_TARGET = 30

# Peak weekly minutes for 4 runs a week, by template and distance: the long run's usual peak plus three runs. Fewer or
# more runs move it (`DAYS_SCALE`).
PEAK_MINUTES = {
    (FIRST.key, FIVE_K): 150,
    (FIRST.key, TEN_K): 200,
    (BEST.key, FIVE_K): 210,
    (BEST.key, TEN_K): 240,
    (HALF.key, HALF_KM): 280,
    (MARATHON.key, MARATHON_KM): 360,
}
DAYS_SCALE = {2: 0.6, 3: 0.8, 4: 1.0, 5: 1.15, 6: 1.3, 7: 1.4}
# The long run's floor and cap in minutes, by distance (0: a plan with no race distance).
LONG_RUN = {FIVE_K: (30, 75), TEN_K: (40, 90), HALF_KM: (60, 135), MARATHON_KM: (75, 180), 0.0: (30, 120)}
# Race effort as a share of threshold speed, by distance: faster than threshold over 5 km, slower over longer races
# (docs/training-science.md, "Running plans").
EFFORT = ((FIVE_K, 1.05), (TEN_K, 1.0), (HALF_KM, 0.95), (MARATHON_KM, 0.89))

# The hard sessions of each phase, by template and distance. A week takes them in turn (`hard_sessions`): each
# loading week of a phase starts one further along, so a week with one hard session doesn't hold the same one every
# week, and a week with two holds a different pair from the week before when the phase has three.
_FIRST = {Phase.BUILD: ("Tempo run", "Progression run"), Phase.PEAK: ("Race-pace repeats", "Tempo run")}
_BASE_HARD = ("Hill repeats", "Progression run")
HARD: dict[tuple[str, float], dict[Phase, tuple[str, ...]]] = {
    (FIRST.key, FIVE_K): _FIRST,
    (FIRST.key, TEN_K): _FIRST,
    (BEST.key, FIVE_K): {
        Phase.BASE: _BASE_HARD,
        Phase.BUILD: ("VO2max intervals", "Threshold intervals", "Tempo run"),
        Phase.PEAK: ("Race-pace repeats", "VO2max intervals"),
        Phase.TAPER: ("Race-pace repeats",),
    },
    (BEST.key, TEN_K): {
        Phase.BASE: _BASE_HARD,
        Phase.BUILD: ("Threshold intervals", "VO2max intervals", "Tempo run"),
        Phase.PEAK: ("Race-pace repeats", "Threshold intervals"),
        Phase.TAPER: ("Race-pace repeats",),
    },
    (HALF.key, HALF_KM): {
        Phase.BASE: _BASE_HARD,
        Phase.BUILD: ("Threshold intervals", "Tempo run", "VO2max intervals"),
        Phase.PEAK: ("Race-pace run", "Threshold intervals"),
        Phase.TAPER: ("Race-pace run",),
    },
    (MARATHON.key, MARATHON_KM): {
        Phase.BASE: _BASE_HARD,
        Phase.BUILD: ("Tempo run", "Threshold intervals", "Progression run"),
        Phase.PEAK: ("Race-pace run", "Threshold intervals"),
        Phase.TAPER: ("Race-pace run",),
    },
}
# The most minutes of each hard session.
HARD_MOST = {
    "Tempo run": 55,
    "Threshold intervals": 60,
    "VO2max intervals": 55,
    "Hill repeats": 50,
    "Race-pace repeats": 55,
    "Progression run": 60,
}
RACE_PACE_MOST = {HALF_KM: 70, MARATHON_KM: 90}
# The long run with a race-pace finish, every other week of Build and Peak in these plans.
RACE_FINISH = (HALF.key, MARATHON.key)
FIRST_RUN = "Continuous 5 km run"


# --- Inputs --------------------------------------------------------------------------------------------------------


def template_of(settings: Settings) -> Template | None:
    """The settings' running template, or None for a triathlon."""
    plan = settings.run_plan
    return TEMPLATES[plan.template] if plan is not None else None


def _plan(settings: Settings) -> tuple[Template, RunPlan]:
    plan = settings.run_plan
    assert plan is not None, "not a running plan"
    return TEMPLATES[plan.template], plan


def has_race(settings: Settings) -> bool:
    """Whether the running plan ends with a race on `Settings.race_date` (an event), not just on that day."""
    template, plan = _plan(settings)
    return template.goal(plan.goal) is EVENT


def curve_of(settings: Settings) -> Curve:
    """The plan's training curve's figures for running."""
    return CURVES[settings.training_curve]


def runs_a_week(plan: RunPlan) -> int:
    """The runs a week the runner asked for, else their template's usual."""
    return TEMPLATES[plan.template].sessions_a_week(plan.days)


def distance(template: Template, plan: RunPlan) -> float:
    """The race or time trial distance the plan trains for: the runner's, else the template's first; 0 for none."""
    if not template.distances:
        return 0.0
    if plan.distance_km is not None and len(template.distances) > 1:
        return min(template.distances, key=lambda d: abs(d - plan.distance_km))
    return template.distances[0]


def long_run_range(km: float) -> tuple[int, int]:
    """The long run's floor and cap in minutes for a plan's distance (`LONG_RUN`)."""
    return LONG_RUN[km if km in LONG_RUN else 0.0]


def effort_share(km: float) -> float:
    """Race effort as a share of threshold speed over ``km``, between the distances `EFFORT` names."""
    if km <= EFFORT[0][0]:
        return EFFORT[0][1]
    for (d0, e0), (d1, e1) in zip(EFFORT, EFFORT[1:], strict=False):
        if km <= d1:
            return e0 + (e1 - e0) * (km - d0) / (d1 - d0)
    return EFFORT[-1][1]


def threshold_from(settings: Settings) -> int | None:
    """Threshold pace in seconds per km: Settings', else from the recent race or time trial (its pace times its
    distance's effort share), else None."""
    if settings.run_threshold_s_per_km:
        return settings.run_threshold_s_per_km
    plan = settings.run_plan
    if plan is None or plan.recent_race is None:
        return None
    race = plan.recent_race
    return round(race.seconds / race.distance_km * effort_share(race.distance_km))


def easy_pace(settings: Settings) -> float:
    """Easy pace in seconds per km: from the threshold pace, else `EASY_PACE_S`."""
    threshold = threshold_from(settings)
    return threshold / EASY_SHARE if threshold else EASY_PACE_S


# --- Weeks ---------------------------------------------------------------------------------------------------------


def check(settings: Settings) -> None:
    """ValueError, naming the rule, for a running plan its template doesn't take: a goal type or a number of runs a
    week it isn't for, a goal time without a distance to run it over, or the Fast curve for a beginner's plan or a
    return (docs/training-science.md, "Training curve"). `plan_length` checks its dates."""
    template, plan = _plan(settings)
    template.goal(plan.goal)
    template.sessions_a_week(plan.days)
    if settings.goal_seconds is not None and not template.distances:
        raise ValueError(f"A {template.label} plan has no distance to set a goal time for.")
    if settings.training_curve is TrainingCurve.FAST and not template.fast:
        raise ValueError(f"A {template.label} plan isn't offered on the Fast curve: pick Standard or Gentle.")


def plan_length(settings: Settings) -> int:
    """The plan's weeks from `Settings.plan_start` to `Settings.race_date` (its race, or its last day), both weeks
    included, checked against the template (`check`, `catalogue.length`): ValueError naming the rule otherwise."""
    template, _ = _plan(settings)
    check(settings)
    return catalogue.length(template, settings.plan_start, settings.race_date)


def last_day(template: Template, plan: RunPlan, start: date) -> date:
    """The last day of a plan without a date: the Sunday that ends its usual length (`default_weeks`). ValueError for
    a plan that ends with a race, which needs the race's date."""
    if template.goal(plan.goal) is EVENT:
        raise ValueError(f"A {template.label} plan needs its race date.")
    return monday_of(start) + timedelta(weeks=default_weeks(template, plan), days=-1)


def settings_for(
    base: Settings,
    plan: RunPlan,
    start: date,
    last: date | None = None,
    *,
    name: str = "",
    goal_seconds: int | None = None,
    curve: TrainingCurve = TrainingCurve.STANDARD,
) -> Settings:
    """A running plan's settings, from the athlete's (``base``: their week, places, thresholds and recent training)
    and the plan's own: its inputs, its start, its last day (race day for an event; None: the template's usual
    length, `last_day`), its name, its goal time and its training curve. What belongs to another plan of ``base``
    (its races on the way, course, finished weeks, the race before it) is left out. Without a threshold pace the
    recent race or time trial sets one (`threshold_from`). ValueError, naming the rule, for a plan its template
    doesn't take (`check`, `plan_length`)."""
    template = TEMPLATES[plan.template]
    update = {
        "race_type": template.key,
        "run_plan": plan,
        "plan_start": start,
        "race_date": last or last_day(template, plan, start),
        "race_name": name or template.label,
        "goal_seconds": goal_seconds,
        "training_curve": curve,
        "tune_ups": [],
        "course": None,
        "finished_weeks": [],
        "post_race": None,
        "starting_hours_override": None,
    }
    settings = Settings.model_validate({**base.model_dump(), **update})
    if settings.run_threshold_s_per_km is None and (threshold := threshold_from(settings)) is not None:
        settings = settings.model_copy(update={"run_threshold_s_per_km": threshold})
    plan_length(settings)
    return settings


def default_weeks(template: Template, plan: RunPlan) -> int:
    """A plan's weeks without a date: by the runner's ability to start running, their weeks off to return, the
    distance for a first 5K or 10K, the template's otherwise; open-ended plans `OPEN_WEEKS`."""
    if template is START:
        now = plan.run_minutes or 0
        return 10 if now <= 1 else 9 if now <= 5 else 8
    if template is RETURN:
        off = plan.weeks_off or 0
        return 4 if off <= 2 else 6 if off <= 8 else 8
    if template is FIRST:
        return 10 if distance(template, plan) == TEN_K else 8
    return template.default_weeks or OPEN_WEEKS


def peak_minutes(settings: Settings, template: Template, plan: RunPlan) -> int:
    """The week's running at the plan's peak, in minutes: the runner's weekly distance at their easy pace for the
    marathon and base building when they give one, else the template's for the distance and runs a week. A plan that
    shares the athlete's weekly hours with the plans before it peaks at what they leave at most
    (`Settings.hours_left`, `plans.hours_left`)."""
    peak = _own_peak(settings, template, plan)
    if settings.hours_left is not None:
        peak = min(peak, _five(settings.hours_left * 60))
    return peak


def _own_peak(settings: Settings, template: Template, plan: RunPlan) -> int:
    km = distance(template, plan)
    scale = DAYS_SCALE[runs_a_week(plan)]
    if plan.weekly_km is not None and template in (MARATHON, BASE):
        return _five(plan.weekly_km * easy_pace(settings) / 60)
    if template is BASE:
        return _five(max(start_minutes(settings, template, plan, 0) * 1.4, 150 * scale))
    if template in (START, RETURN):
        return _five(runs_a_week(plan) * START_TARGET + 10)
    return _five(PEAK_MINUTES[(template.key, km)] * scale)


def start_minutes(settings: Settings, template: Template, plan: RunPlan, peak: int) -> int:
    """Where the week's running starts: the runner's measured running, at most the peak; else `START_SHARE` of it.
    Never less than the shortest run, and in a plan that starts with run-walk, one shortest session (walking
    included) for each of the week's runs."""
    volume = settings.starting_volume
    if volume is not None and volume.run_hours:
        measured = _five(volume.run_hours * 60)
        start = min(measured, peak) if peak else measured
    elif peak:
        start = _five(peak * START_SHARE)
    else:
        start = _five(DAYS_SCALE[runs_a_week(plan)] * 100)
    walking = _run_walk(template, plan, 1)[0] != (0, 0)
    return max(start, SHORTEST * (runs_a_week(plan) if walking else 1))


def _phases(template: Template, total: int, race: bool, trial: bool) -> list[Phase]:
    """Each week's phase: Base, Build, Peak, the taper and the last week for a goal with a date (`catalogue.phases`);
    Prep then Base for the run-walk plans; Base for base building."""
    if template in (START, RETURN, BASE):
        return [Phase.BASE] * total  # the run-walk weeks become Prep (`season`)
    return catalogue.phases(total, last=1 if race or trial else 0, taper=template.taper if race else 0)


def _run_walk(template: Template, plan: RunPlan, total: int) -> list[tuple[int, int]]:
    """The run-walk plans' run and walk minutes each week, (0, 0) for continuous easy running: start running grows
    from what the runner can run now to `START_TARGET` minutes without stopping before its last week; return to
    running from what the weeks off allow to continuous running about two thirds of the way."""
    if template is START:
        first = max(1, plan.run_minutes or 1)
        steps = max(total - 2, 1)
        target = START_TARGET
    elif template is RETURN:
        off = plan.weeks_off or 0
        if off <= 2:
            return [(0, 0)] * total
        first = 5 if off <= 8 else 2
        steps = max(round(total * 2 / 3) - 1, 1)
        target = CONTINUOUS
    else:
        return [(0, 0)] * total
    out: list[tuple[int, int]] = []
    run = first
    for k in range(total):
        if first < target:
            run = max(run, int(first * (target / first) ** (min(k, steps) / steps)))
        if run >= CONTINUOUS:
            out.append((0, 0))
        else:
            out.append((run, 2 if run < 3 else 1))
    return out


def season(settings: Settings) -> list[Week]:
    """A running plan's weeks: phase, the week's running in hours, the lighter, test and race weeks, and each week's
    long run (`Week.longest_run`). A week's hours are the minutes of the runs it holds (`sessions`), and the next
    week grows from them: what the runner is handed never passes the ramp. Finished weeks
    (`Settings.finished_weeks`) keep their phase, hours and lighter flag, and the weeks after them ramp on from
    there. A week with days off ill or injured from running, or easing back into it, holds the share of its running
    they leave (`Week.paused`, `Week.sized`)."""
    template, plan = _plan(settings)
    total = plan_length(settings)
    curve = curve_of(settings)
    race = has_race(settings)
    # A first 5 km or 10 km, or a personal best, without a race ends with a time trial.
    trial = not race and template in (FIRST, BEST)
    walks = _run_walk(template, plan, total)
    phases = _phases(template, total, race, trial)
    phases = [Phase.PREP if w != (0, 0) else p for p, w in zip(phases, walks, strict=True)]
    first = monday_of(settings.plan_start)
    mondays = [first + timedelta(weeks=i) for i in range(total)]
    kept: dict[date, FinishedWeek] = {f.start: f for f in settings.finished_weeks if first <= f.start}
    floor, cap = long_run_range(distance(template, plan))
    days_share = LONG_SHARE[runs_a_week(plan)]
    peak = peak_minutes(settings, template, plan)
    start = start_minutes(settings, template, plan, peak)
    # Without a threshold pace, the first week measures it (when it has room for a test on fresh legs).
    unknown = threshold_from(settings) is None
    weeks: list[Week] = []
    load: float | None = None  # the minutes of the last loading week's runs
    long_run: float | None = None  # its longest run, the test aside
    position = 0
    tested = -1  # the last week with a test
    for i, phase in enumerate(phases):
        days = 7 - settings.plan_start.weekday() if i == 0 else 7
        last = i == total - 1
        race_week = race and last
        trial_week = trial and last
        taper_before = phase is Phase.TAPER and not last
        if (f := kept.get(mondays[i])) is not None:
            # A finished week stands for its running as planned: the ramp and the long run go on from it.
            minutes = (f.sized or f.hours) * 60 * 7 / f.days
            if f.recovery:
                long_minutes = int((long_run or floor) * LONG_RECOVERY_SHARE)
            else:
                load = minutes
                long_run = long_minutes = catalogue.long_session(minutes * days_share, None, curve, floor, cap)
            weeks.append(
                Week(
                    i, mondays[i], Phase(f.phase), f.hours, f.recovery, race_week, longest_run=long_minutes,
                    days=f.days, sized=f.sized, turn=turn_of(weeks, Phase(f.phase)),
                )
            )  # fmt: skip
            position += 1
            continue
        # A lighter week of Base and Build by the curve; the run-walk plans' gentle steps need none.
        recovery = (
            phase in (Phase.BASE, Phase.BUILD)
            and catalogue.lighter(position, curve)
            and template not in (START, RETURN)
        )
        position += 1
        week = Week(i, mondays[i], phase, 0.0, recovery, race_week, days=days, turn=turn_of(weeks, phase))
        span = _span(settings, week, total)
        reached = start if load is None else load
        # The long run asked for, the most it may take of the minutes the other runs can't hold, and the most a
        # week's only run may be.
        want = most = alone = None
        loading = wants_test = False
        if race_week:
            before = min(settings.race_date.weekday(), RACE_WEEK_DAYS)
            minutes = min(peak, reached) * RACE_WEEK_SHARE * before / RACE_WEEK_DAYS
        elif trial_week:
            minutes = min(peak, reached) * TRIAL_WEEK_SHARE
        elif last and template is START:
            minutes = reached
        elif taper_before:
            k = sum(1 for p in phases[:i] if p is Phase.TAPER)
            shares = TAPER_SHARES.get(template.taper, (0.7,))
            share = shares[min(k, len(shares) - 1)]
            minutes = reached * share
            want = most = int(long_run * share) if long_run else None
            alone = int(long_run) if long_run else None
        elif recovery:
            minutes = reached * RECOVERY_SHARE
            want = most = int(long_run * LONG_RECOVERY_SHARE) if long_run else None
            alone = int(long_run) if long_run else None
            wants_test = template.tests and i - tested >= TEST_EVERY
        else:
            loading = True
            minutes = start if load is None else catalogue.grown(load, curve, peak)
            # The shortest run there is stands for a shorter long run: 5% of a few minutes is no step at all.
            last_long = max(long_run, SHORTEST) if long_run is not None else None
            want = min(catalogue.long_session(minutes * days_share, last_long, curve, floor, cap), int(minutes) // 2)
            # With no long run before it to grow from, the first one takes nothing more than it asked for.
            most = catalogue.long_session(cap, last_long, curve, floor, cap) if last_long is not None else want
            alone = catalogue.long_session(cap, last_long, curve, floor, cap)
            wants_test = template.tests and i == 0 and unknown and days >= 5 and not last
        week = replace(week, test=wants_test)
        if loading:
            # The ramp goes on from the whole week, whatever part of it is in the plan.
            week, runs, load, long = _settle(settings, week, minutes, want, most, alone, 7)
            long_run = _longest(runs, long)
        if span < 7 and not race_week:
            minutes = minutes * span / 7
            if want is not None:
                want = most = min(want, int(minutes) // 2)
        week, runs, got, long = _settle(settings, week, minutes, want, most, alone, span)
        # The week's long run, or the most a run of the week may be when it marks none (`_runs`).
        long_minutes = next((r.minutes for r in runs if r.long), long if _trains(runs) else None)
        if week.test:
            tested = i
        hours = round(got / 60, 2)
        off = [b for b in breaks.touching(settings, mondays[i]) if Sport.RUN.value in b.sports]
        sized = None
        if off:
            sized = hours
            hours = round(hours * breaks.share(settings, mondays[i], Sport.RUN.value), 2)
            if load is not None and (lost := _lost(settings, off, mondays[i])):
                # A long break: the weeks after the return build again from a little less.
                load = load * (1 - lost)
        weeks.append(replace(week, hours=hours, longest_run=long_minutes, paused=bool(off), sized=sized))
    return weeks


def _longest(runs: list[Session], long: int | None) -> int | None:
    """The run the next long run grows from: the week's long run, else its longest run (run-walk, a single run).
    A run test stands for a long run it left no room for, as far as the test's own minutes."""
    marked = next((r.minutes for r in runs if r.long), None)
    if marked is not None:
        return marked
    stood = min(long, TEST) if long and any(r.test for r in runs) else 0
    return max([r.minutes for r in runs if not r.test] + [stood]) or None


def _trains(runs: list[Session]) -> bool:
    """Whether a week's runs are a training week's (`_training_week`): not run-walk, a race week or a goal run."""
    return bool(runs) and not any(r.eve or r.name.startswith(RUN_WALK_PREFIX) or r.name == FIRST_RUN for r in runs)


def _span(settings: Settings, week: Week, total: int) -> int:
    """The week's days in the plan: from the plan's start in its first week (`Week.days`), and to its last day in the
    last week of a plan without a race, which ends there (`last_weekday`)."""
    until = last_weekday(settings, week, total)
    return week.days if until is None else max(until + 1 - week.first_day, 1)


def last_weekday(settings: Settings, week: Week, total: int | None = None) -> int | None:
    """The last day (0 Monday to 6 Sunday) of the last week of a plan without a race, when the plan ends before that
    week's Sunday: nothing of the plan goes after it (`Session.until`). None for every other week, and for a plan
    with a race, whose race day closes the week."""
    if has_race(settings) or settings.race_date.weekday() == 6:
        return None
    total = plan_length(settings) if total is None else total
    return settings.race_date.weekday() if week.index == total - 1 else None


def _settle(
    settings: Settings, week: Week, minutes: float, long: int | None, most: int | None, alone: int | None, span: int
) -> tuple[Week, list[Session], int, int | None]:
    """The runs of a week of ``minutes`` at most with ``span`` days in the plan: the week (without its run test when
    there is no room for it), its runs, the minutes they come to and the long run they were sized with (`_build`).
    What the other runs can't hold (each is at most the long run, and a whole five) goes on the long run, up to
    ``most``; what is left over is not handed out, so the week is its runs' minutes and nothing else. The plan's own
    goal run (a time trial, the first 5 km) is in its week whatever the week's minutes. A week with room for one run
    only has no long run: its run is ``alone`` minutes at most."""
    total = int(minutes)
    if _count(total, max(1, round(runs_a_week(_plan(settings)[1]) * span / 7))) == 1:
        long = most = alone
    while True:
        runs = _build(settings, week, total, long, span)
        if week.test and not any(r.test for r in runs):
            week = replace(week, test=False)
            continue
        got = sum(r.minutes for r in runs)
        if got >= total:
            return week, runs, got, long
        if long is not None and most is not None and any(r.long for r in runs):
            longer = min(long + total - got, most, total - SHORTEST)
            if longer > long:
                long = longer
                continue
        total = got


def _lost(settings: Settings, off: list, monday: date) -> float:
    """What a long break from running that ends in this week takes off the running the plan builds from."""
    ended = [b for b in off if monday <= breaks.back(b) < monday + timedelta(days=7)]
    return max((breaks.loss(n) for b in ended if (n := breaks.days_off(settings, b)) >= breaks.LONG_BREAK), default=0.0)


def curve_note(settings: Settings) -> str | None:
    """Setup's line for a plan whose training curve can't reach its peak week by its date, with the curve that would;
    None when it does. The plan never switches curve itself (docs/training-science.md, "Training curve")."""
    template, plan = _plan(settings)
    if template in (START, RETURN):
        return None
    peak = peak_minutes(settings, template, plan)

    def top(s: Settings) -> int:
        # The biggest week of training: a taper, a race week or a time trial week is not what the plan builds to.
        built = [w for w in season(s) if w.days == 7 and not (w.recovery or w.phase is Phase.TAPER or w.race_week)]
        return max((round((w.sized or w.hours) * 60) for w in built), default=0)

    reached = top(settings)
    if reached >= peak * (1 - RAMP_MOST):
        return None  # there, or a step from it
    label = CURVE_LABELS[settings.training_curve]
    line = f"On the {label} curve this plan builds to {reached} minutes of running a week, short of its {peak}."
    faster = settings.model_copy(update={"training_curve": TrainingCurve.STANDARD})
    if settings.training_curve is TrainingCurve.GENTLE and top(faster) >= peak:
        return f"{line} The Standard curve reaches it."
    return f"{line} More weeks, or starting from more running, would reach it."


def goal_run(settings: Settings) -> tuple[Session, int] | None:
    """The run a plan without a race ends with (a time trial over its distance, start running's 5 km without
    stopping) and the longest run of the four weeks before it, in minutes, when the goal run is more than
    `RAMP_MOST` longer: the one run the ramp doesn't hold, since it is what the plan is for
    (docs/training-science.md, "Running plans"). None for a plan with a race or without a goal run, and when the
    weeks before it reach it."""
    if has_race(settings):
        return None
    weeks = season(settings)
    total = len(weeks)

    def built(week: Week) -> list[Session]:
        return _build(settings, week, round(week.hours * 60), week.longest_run, _span(settings, week, total))

    goal = next((r for r in built(weeks[-1]) if r.test or r.name == FIRST_RUN), None)
    if goal is None:
        return None
    before = max([r.minutes for w in weeks[-5:-1] for r in built(w)] + [SHORTEST])
    return (goal, before) if goal.minutes > before * (1 + RAMP_MOST) + 1 else None


def goal_run_note(settings: Settings) -> str | None:
    """Setup's line for a plan whose goal run is well over the longest run before it (`goal_run`); None when the
    plan's weeks reach it."""
    found = goal_run(settings)
    if found is None:
        return None
    goal, before = found
    return (
        f"This plan ends with {_goal_words(goal)} of about {goal.minutes} minutes, and its longest run before that is "
        f"{before} minutes. More weeks, or starting from more running, would bring them closer."
    )


def _goal_words(goal: Session) -> str:
    return "5 km without stopping" if goal.name == FIRST_RUN else f"a {goal.name}"


def _goal_trade_off(goal: Session, before: int) -> str:
    """What the goal run's session says when it is well over the longest run before it."""
    return (
        f"This run is about {goal.minutes} minutes and your longest run in the four weeks before it is {before}: a "
        "single run that much longer is where running injuries rise. It stays because it is what the plan is for; "
        "start easier than you think you need to, and walk if you have to."
    )


# --- Sessions ------------------------------------------------------------------------------------------------------


def _session(n: int, name: str, minutes: float, **kw) -> Session:
    return Session(id=f"run-{n}", sport=Sport.RUN, name=name, minutes=int(minutes), **kw)


def hard_sessions(template: Template, km: float, week: Week, runs: int) -> list[str]:
    """The hard sessions a week asks for, in order: at most two, one with three runs or fewer; none in a lighter
    week. They are its phase's, starting one further along each loading week (`Week.turn`). The week holds those its
    minutes have room for (`_runs`)."""
    if week.recovery or runs < 2:
        return []
    if template is BASE:
        if week.index < 2:
            return []
        return [rotated(("Progression run", "Hill repeats"), week.turn)[0]]
    names = rotated(HARD.get((template.key, km), {}).get(week.phase, ()), week.turn)
    most = 1 if runs <= 3 or week.phase is Phase.TAPER else 2
    return list(names[:most])


def sessions(settings: Settings, week: Week) -> list[Session]:
    """The week's runs (the library of a running plan's race type, `races.race_type`): the week's minutes
    (`Week.hours`) and not a minute more, no run longer than the long run (`Week.longest_run`), and in the last week
    of a plan without a race, nothing after its last day (`Session.until`)."""
    total = plan_length(settings)
    runs = _build(settings, week, round(week.hours * 60), week.longest_run, _span(settings, week, total))
    if week.index == total - 1 and (found := goal_run(settings)) is not None:
        # The plan's goal run, well over the longest run before it: its session says so.
        goal, before = found
        note = _goal_trade_off(goal, before)
        runs = [replace(r, trade_off=f"{r.trade_off} {note}".strip()) if r.id == goal.id else r for r in runs]
    until = last_weekday(settings, week, total)
    return [replace(s, until=until) for s in runs] if until is not None else runs


def _build(settings: Settings, week: Week, total: int, long: int | None, span: int) -> list[Session]:
    """The runs of a week of ``total`` minutes with ``span`` days in the plan, its long run ``long`` minutes."""
    template, plan = _plan(settings)
    km = distance(template, plan)
    runs = max(1, round(runs_a_week(plan) * span / 7))
    if week.race_week:
        return _race_week(km, runs, total, settings.race_date.weekday())
    weeks = plan_length(settings)
    walk = _run_walk(template, plan, weeks)[week.index] if week.index < weeks else (0, 0)
    last = week.index == weeks - 1
    if walk != (0, 0):
        return _run_walk_week(walk, runs, total)
    if last and template is START:
        return _first_run_week(settings, runs, total)
    if last and week.phase is Phase.TAPER:
        return _trial_week(settings, km, runs, total)
    return _training_week(settings, template, km, week, runs, total, long)


def _count(total: int, runs: int) -> int:
    """The runs a week of ``total`` minutes holds: those asked for, as far as each can be the shortest run."""
    return max(1, min(runs, total // SHORTEST))


def _run_walk_week(walk: tuple[int, int], runs: int, total: int) -> list[Session]:
    """Run-walk sessions, alike to the minute: the walk breaks are what the week trains."""
    if total < SHORTEST_RUN:
        return []
    run, rest = walk
    name = f"{RUN_WALK_PREFIX}{run} min run, {rest} min walk"
    n = _count(total, runs)
    each, odd = divmod(total, n)
    return [_session(i + 1, name, each + (i < odd), priority=40) for i in range(n)]


def _easy_runs(out: list[Session], minutes: list[int]) -> list[Session]:
    return out + [_session(len(out) + i + 1, "Easy run", m, priority=15, commute=True) for i, m in enumerate(minutes)]


def _first_run_week(settings: Settings, runs: int, total: int) -> list[Session]:
    """Start running's last week: 5 km without stopping at the runner's easy pace, and easy runs no longer than it
    with the rest of the week's minutes."""
    five_k = max(_five(FIVE_K * easy_pace(settings) / 60), 30)
    out = [_session(1, FIRST_RUN, five_k, key=True, long=True, priority=100, day=_plan(settings)[1].long_run_day)]
    left = max(total - five_k, 0)
    return _easy_runs(out, catalogue.alike(left, min(runs - 1, left // SHORTEST), min(five_k, EASY_MOST)))


def _trial_week(settings: Settings, km: float, runs: int, total: int) -> list[Session]:
    """A goal without a race ends with a time trial over its distance on fresh legs, and easy runs with what the
    week's minutes leave."""
    threshold = threshold_from(settings) or DEFAULT_THRESHOLD_S
    trial_pace = threshold / effort_share(km)
    minutes = _five(25 + km * trial_pace / 60)
    name = f"{km:g} km time trial"
    out = [_session(1, name, minutes, intensity=Intensity.HARD, key=True, test=True, priority=60)]
    left = max(total - minutes, 0)
    return _easy_runs(out, catalogue.alike(left, min(runs - 1, left // SHORTEST), min(minutes, EASY_MOST)))


def _race_week(km: float, runs: int, total: int, days: int) -> list[Session]:
    """Race week, with ``days`` days before the race: a short race-pace session early (with three days or more), an
    easy run with strides (with two), and the shakeout the day before, each as far as the week's minutes go. Nothing
    for a race on Monday."""
    # The race is one of the week's runs; with few, the race-pace session comes first.
    names = [n for n, needs in (("pace", 3), ("strides", 2), ("shakeout", 1)) if days >= needs]
    names = names[: max(min(runs - 1, 3), 1)]
    out: list[Session] = []
    left = total
    shakeout = min(SHAKEOUT, left // 5 * 5) if "shakeout" in names else 0
    if shakeout < SHORTEST_RUN:
        shakeout = 0
    left -= shakeout
    if "pace" in names:
        minutes = min(max(_five(left / 2), HARD_LEAST) if "strides" in names else left // 5 * 5, SHARPEN_MOST)
        if HARD_LEAST <= minutes <= left:
            name = "Race-pace run" if km > TEN_K else "Race-pace repeats"
            out.append(_session(1, name, minutes, intensity=Intensity.MODERATE, key=True, priority=50))
            left -= minutes
    if "strides" in names and (minutes := min(left // 5 * 5, SHARPEN_MOST)) >= SHORTEST:
        out.append(_session(len(out) + 1, "Easy run with strides", minutes, priority=20))
    if shakeout:
        out.append(_session(len(out) + 1, "Short shakeout run", shakeout, priority=30, eve=True))
    return out


@dataclass(frozen=True)
class _Runs:
    """A training week's runs in minutes (`_runs`)."""

    # The long run, when the week marks one.
    long: int | None
    test: bool
    # The hard sessions the week holds, by name.
    hard: tuple[tuple[str, int], ...]
    easy: tuple[int, ...]


def _runs(total: int, runs: int, long: int | None, test: bool, hard: list[str], km: float, taper: bool) -> _Runs:
    """A training week's ``total`` minutes over ``runs`` runs at most, each the shortest run at least.

    - The long run is ``long`` minutes when the week has room for another run beside it.
    - A run test goes in when it leaves room for an easy run. A week whose long run would be shorter than the test,
      or would leave no easy run beside the two, marks no long run: no run is longer than the long run.
    - The hard sessions asked for (``hard``), each `HARD_SHARE` of the week between `HARD_LEAST` and its most, no
      longer than the long run: one goes in only while the hard sessions stay within `HARD_SESSIONS_MOST` of the week
      and it doesn't leave minutes no easy run can hold. None with a test, and none without a long run.
    - Easy runs with the rest, alike in whole fives, none longer than the long run or `EASY_MOST`."""
    n = _count(total, runs)
    left, used = total, 0
    tested = test and n >= 2 and total - TEST >= SHORTEST
    if tested:
        left -= TEST
        used += 1
    # With room for another run beside it and, beside a test, as long as the test at least.
    marked = long is not None and n >= 2 and long >= SHORTEST and left - long >= SHORTEST
    marked = marked and (long >= TEST or not tested)
    took: list[tuple[str, int]] = []
    if marked:
        left -= long
        used += 1
    if marked and not tested:
        for name in hard:
            most = RACE_PACE_MOST.get(km, 60) if name == "Race-pace run" else HARD_MOST.get(name, 60)
            minutes = min(max(_five(total * HARD_SHARE), HARD_LEAST), most)
            if taper:
                minutes = max(min(minutes, _five(total * 0.25)), HARD_LEAST)
            room = int(total * HARD_SESSIONS_MOST) - sum(m for _, m in took)
            minutes = min(minutes, long // 5 * 5, room // 5 * 5)
            fits = HARD_LEAST <= minutes <= left and used < n
            # Not when it would leave minutes that no easy run can hold.
            if fits and (used + 1 == n or left == minutes or left - minutes >= SHORTEST):
                took.append((name, minutes))
                left -= minutes
                used += 1
    # No run is longer than the long run, marked or not.
    most = min(max(long, SHORTEST), EASY_MOST) if long is not None else EASY_MOST
    count = min(n - used, left // SHORTEST)
    if not used and not count and total >= SHORTEST_RUN:
        count = 1  # a week too short for the shortest easy run: one short run
    easy = catalogue.alike(left, count, most, exact=not marked)
    return _Runs(long if marked else None, tested, tuple(took), tuple(easy))


def _training_week(
    settings: Settings, template: Template, km: float, week: Week, runs: int, total: int, long: int | None
) -> list[Session]:
    """A week of training: the long run, the hard sessions (or a run test), and easy runs for the rest, one with
    strides, the shortest a recovery run when the week has five runs or more (`_runs`). The first session says what
    the week's minutes had no room for (`_notes`)."""
    _, plan = _plan(settings)
    out: list[Session] = []
    asked = hard_sessions(template, km, week, runs)
    taper = week.phase is Phase.TAPER
    made = _runs(total, runs, long, week.test, asked, km, taper)

    def add(name: str, minutes: float, **kw) -> None:
        out.append(_session(len(out) + 1, name, minutes, **kw))

    if made.long is not None:
        finish = template.key in RACE_FINISH and week.phase in (Phase.BUILD, Phase.PEAK) and week.index % 2 == 1
        finish = finish and not week.recovery
        add(
            "Long run with race-pace finish" if finish else "Long run", made.long, key=True, long=True, priority=100,
            day=plan.long_run_day, intensity=Intensity.MODERATE if finish else Intensity.EASY,
        )  # fmt: skip
    if made.test:
        add(RUN_TEST, TEST, intensity=Intensity.HARD, key=True, test=True, priority=60)
    for name, minutes in made.hard:
        moderate = name in ("Progression run",)
        add(name, minutes, intensity=Intensity.MODERATE if moderate else Intensity.HARD, key=True, priority=50)
    easy = len(made.easy)
    for i, minutes in enumerate(made.easy):
        strides = i == 0 and not taper and (template is not RETURN or week.index >= 2)
        if easy >= 2 and runs >= 5 and i == easy - 1:
            add("Recovery run", minutes, priority=10, commute=True)
        elif strides:
            add("Easy run with strides", minutes, priority=20)
        else:
            add("Easy run", minutes, priority=15, commute=True)
    if out and (note := _notes(template, km, week, runs, made, asked, len(out))):
        out[0] = replace(out[0], trade_off=note)
    return out


def _notes(template: Template, km: float, week: Week, runs: int, made: _Runs, asked: list[str], held: int) -> str:
    """What a week's minutes had no room for, for the athlete to read: runs, the run test, hard sessions, a long run
    as long as the plan's distance asks for."""
    notes = []
    if held < runs:
        word = "run" if runs - held == 1 else "runs"
        notes.append(
            f"This week holds {runs - held} {word} fewer than your {runs}: the rest of its running fits in the others."
        )
    if week.test and not made.test:
        notes.append("The run test is left out: this week's running has no room for it.")
    missing = len(asked) - len(made.hard)
    if missing > 0 and not week.test:
        what = "a hard session" if missing == len(asked) else "a second hard session"
        notes.append(f"This week's running has no room for {what} yet: the easy running comes first.")
    floor, _ = long_run_range(km)
    loading = not week.recovery and week.phase is not Phase.TAPER
    if km and loading and made.long is not None and made.long < floor:
        notes.append(
            f"The long run is {made.long} minutes, short of the {floor} a {template.label} plan builds from: it grows "
            "with the week's running, a step at a time."
        )
    return " ".join(notes)
