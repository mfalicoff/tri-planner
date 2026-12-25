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
  their easy pace.
- **The training curve** (`CURVES`, `Settings.training_curve`): Standard and Fast grow the week and the long run by
  10% a week at most with every 4th week of Base and Build lighter (`RECOVERY_SHARE`); Gentle by 5% with every 3rd.
  No curve goes past `RAMP_MOST`. `curve_note` says when a curve can't reach the plan's peak week by its date.
- **The long run** grows by the curve's share at most over the last one, within the template's floor and cap; the
  taper never goes longer than the long runs before it (`Week.longest_run` holds each week's long run), and it goes
  on the runner's long-run day when that day has room (`Session.day`).
- **About 80/20.** At most two hard sessions a week (one with three runs or fewer), the rest easy: the hard work, its
  warm-up and cool-down aside, stays near a fifth of the running.
- **Phases.** A plan with a race or a time to run counts back from its date: Base, Build, Peak, then the taper and
  race week (or a time trial week when the goal has no race). Habit plans are Base, with run-walk weeks first (Prep)
  when the runner starts or comes back from a break.
- **Paces** come from the threshold pace in Settings (Garmin, a run test), else from a recent race or time trial
  (`threshold_from`); a test in a lighter week, every 4th week at most, re-measures them for the plans that test.
- **Days off ill or injured** (`breaks.py`) leave a week the share of its running they leave, as in a triathlon
  season (`Week.paused`, `Week.sized`); `plan.season` adds the lighter days around a B race on the way.

Pure.
"""

from __future__ import annotations

from dataclasses import replace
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
HARD_LEAST = 40
# The taper's weeks before race week, as shares of the peak (the last one last), and race week's, the race aside.
TAPER_SHARES = {1: (0.7,), 2: (0.8, 0.65)}
RACE_WEEK_SHARE = 0.45
TRIAL_WEEK_SHARE = 0.6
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

# The hard sessions of each phase, by template and distance, in the order a week takes them (`hard_sessions`).
HARD: dict[tuple[str, float], dict[Phase, tuple[str, ...]]] = {
    (FIRST.key, FIVE_K): {Phase.BUILD: ("Tempo run",), Phase.PEAK: ("Race-pace repeats",)},
    (FIRST.key, TEN_K): {Phase.BUILD: ("Tempo run",), Phase.PEAK: ("Race-pace repeats",)},
    (BEST.key, FIVE_K): {
        Phase.BASE: ("Hill repeats",),
        Phase.BUILD: ("VO2max intervals", "Threshold intervals"),
        Phase.PEAK: ("Race-pace repeats", "VO2max intervals"),
        Phase.TAPER: ("Race-pace repeats",),
    },
    (BEST.key, TEN_K): {
        Phase.BASE: ("Hill repeats",),
        Phase.BUILD: ("Threshold intervals", "VO2max intervals"),
        Phase.PEAK: ("Race-pace repeats", "Threshold intervals"),
        Phase.TAPER: ("Race-pace repeats",),
    },
    (HALF.key, HALF_KM): {
        Phase.BASE: ("Hill repeats",),
        Phase.BUILD: ("Threshold intervals", "Tempo run"),
        Phase.PEAK: ("Race-pace run", "Threshold intervals"),
        Phase.TAPER: ("Race-pace run",),
    },
    (MARATHON.key, MARATHON_KM): {
        Phase.BASE: ("Hill repeats",),
        Phase.BUILD: ("Tempo run", "Threshold intervals"),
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
    marathon and base building when they give one, else the template's for the distance and runs a week."""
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
    """Where the week's running starts: the runner's measured running, at most the peak; else `START_SHARE` of it."""
    volume = settings.starting_volume
    if volume is not None and volume.run_hours:
        measured = _five(volume.run_hours * 60)
        return min(measured, peak) if peak else measured
    if peak:
        return _five(peak * START_SHARE)
    return _five(DAYS_SCALE[runs_a_week(plan)] * 100)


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
    long run (`Week.longest_run`). Finished weeks (`Settings.finished_weeks`) keep their phase, hours and lighter
    flag, and the weeks after them ramp on from there. A week with days off ill or injured from running, or easing
    back into it, holds the share of its running they leave (`Week.paused`, `Week.sized`)."""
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
    load = None  # the last loading week's minutes
    long_run = None  # the last loading week's long run
    top_long = 0
    position = 0
    tested = -1  # the last lighter week with a test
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
                top_long = max(top_long, long_minutes)
            weeks.append(
                Week(
                    i, mondays[i], Phase(f.phase), f.hours, f.recovery, race_week, longest_run=long_minutes,
                    days=f.days, sized=f.sized,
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
        if race_week or trial_week:
            minutes = peak * (RACE_WEEK_SHARE if race_week else TRIAL_WEEK_SHARE)
            long_minutes = None
        elif last and template is START:
            # 5 km without stopping, at the runner's easy pace.
            minutes = load or start
            long_minutes = max(_five(FIVE_K * easy_pace(settings) / 60), 30)
        elif taper_before:
            k = sum(1 for p in phases[:i] if p is Phase.TAPER)
            shares = TAPER_SHARES.get(template.taper, (0.7,))
            share = shares[min(k, len(shares) - 1)]
            minutes = (load or peak) * share
            long_minutes = int(top_long * share) if top_long else None
        elif recovery:
            minutes = (load or start) * RECOVERY_SHARE
            long_minutes = int((long_run or floor) * LONG_RECOVERY_SHARE)
        else:
            minutes = start if load is None else catalogue.grown(load, curve, peak)
            long_minutes = catalogue.long_session(minutes * days_share, long_run, curve, floor, cap)
            load, long_run = minutes, long_minutes
            top_long = max(top_long, long_minutes)
        if days < 7:
            minutes = minutes * days / 7
        test = template.tests and (
            (recovery and i - tested >= TEST_EVERY) or (i == 0 and unknown and days >= 5 and not last)
        )
        if test and recovery:
            tested = i
        hours = round(_five(minutes) / 60, 2)
        off = [b for b in breaks.touching(settings, mondays[i]) if Sport.RUN.value in b.sports]
        sized = None
        if off:
            sized = hours
            hours = round(hours * breaks.share(settings, mondays[i], Sport.RUN.value), 2)
            if load is not None and (lost := _lost(settings, off, mondays[i])):
                # A long break: the weeks after the return build again from a little less.
                load = load * (1 - lost)
        weeks.append(
            Week(
                index=i,
                start=mondays[i],
                phase=phase,
                hours=hours,
                recovery=recovery,
                race_week=race_week,
                test=test,
                longest_run=long_minutes,
                days=days,
                paused=bool(off),
                sized=sized,
            )
        )
    return weeks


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
        return max((round((w.sized or w.hours) * 60) for w in season(s) if w.days == 7), default=0)

    reached = top(settings)
    if reached >= peak:
        return None
    label = CURVE_LABELS[settings.training_curve]
    line = f"On the {label} curve this plan builds to {reached} minutes of running a week, short of its {peak}."
    faster = settings.model_copy(update={"training_curve": TrainingCurve.STANDARD})
    if settings.training_curve is TrainingCurve.GENTLE and top(faster) >= peak:
        return f"{line} The Standard curve reaches it."
    return f"{line} More weeks, or starting from more running, would reach it."


# --- Sessions ------------------------------------------------------------------------------------------------------


def _session(n: int, name: str, minutes: float, **kw) -> Session:
    return Session(id=f"run-{n}", sport=Sport.RUN, name=name, minutes=max(int(minutes), 5), **kw)


def hard_sessions(template: Template, km: float, week: Week, runs: int) -> list[str]:
    """The week's hard sessions, in order: at most two, one with three runs or fewer; none in a lighter week."""
    if week.recovery or runs < 2:
        return []
    if template is BASE:
        if week.index < 2:
            return []
        return ["Progression run" if week.index % 2 == 0 else "Hill repeats"]
    names = HARD.get((template.key, km), {}).get(week.phase, ())
    most = 1 if runs <= 3 or week.phase is Phase.TAPER else 2
    return list(names[:most])


def sessions(settings: Settings, week: Week) -> list[Session]:
    """The week's runs (the library of a running plan's race type, `races.race_type`)."""
    template, plan = _plan(settings)
    km = distance(template, plan)
    runs = max(1, round(runs_a_week(plan) * week.days / 7))
    total = week.hours * 60
    if week.race_week:
        return _race_week(km, runs, total)
    weeks = plan_length(settings)
    walk = _run_walk(template, plan, weeks)[week.index] if week.index < weeks else (0, 0)
    last = week.index == weeks - 1
    if walk != (0, 0):
        return _run_walk_week(walk, runs, total)
    if last and template is START:
        return _first_run_week(runs, total, week.longest_run or 35)
    if last and week.phase is Phase.TAPER:
        return _trial_week(settings, km, runs, total)
    return _training_week(settings, template, km, week, runs, total, plan.long_run_day)


def _run_walk_week(walk: tuple[int, int], runs: int, total: float) -> list[Session]:
    """Run-walk sessions, all alike: the walk breaks are what the week trains."""
    run, rest = walk
    name = f"{RUN_WALK_PREFIX}{run} min run, {rest} min walk"
    each = max(_five(total / runs), 20)
    return [_session(i + 1, name, each, priority=40) for i in range(runs)]


def _first_run_week(runs: int, total: float, five_k: int) -> list[Session]:
    """Start running's last week: easy runs, then 5 km without stopping."""
    out = [_session(1, FIRST_RUN, five_k, key=True, long=True, priority=100)]
    easy = max(_five((total - out[0].minutes) / max(runs - 1, 1)), 20)
    out += [_session(i + 2, "Easy run", easy, priority=15) for i in range(runs - 1)]
    return out


def _trial_week(settings: Settings, km: float, runs: int, total: float) -> list[Session]:
    """A goal without a race ends with a time trial over its distance on fresh legs, and easy runs."""
    threshold = threshold_from(settings) or DEFAULT_THRESHOLD_S
    trial_pace = threshold / effort_share(km)
    minutes = _five(25 + km * trial_pace / 60)
    name = f"{km:g} km time trial"
    out = [_session(1, name, minutes, intensity=Intensity.HARD, key=True, test=True, priority=60)]
    left = max(runs - 1, 0)
    if left:
        easy = max(_five((total - minutes) / left), 20)
        out += [_session(i + 2, "Easy run", easy, priority=15, commute=True) for i in range(left)]
    return out


def _race_week(km: float, runs: int, total: float) -> list[Session]:
    """Race week: a short race-pace session early, an easy run with strides, and the shakeout the day before."""
    sharpen = "Race-pace run" if km > TEN_K else "Race-pace repeats"
    out = [
        _session(1, sharpen, max(_five(total * 0.35), 30), intensity=Intensity.MODERATE, key=True, priority=50),
        _session(2, "Easy run with strides", max(_five(total * 0.35), 25), priority=20),
        _session(3, "Short shakeout run", 20, priority=30, eve=True),
    ]
    return out[: max(min(runs - 1, 3), 1)]


def _training_week(
    settings: Settings,
    template: Template,
    km: float,
    week: Week,
    runs: int,
    total: float,
    long_day: int | None,
) -> list[Session]:
    """A week of training: the long run, the hard sessions (or a run test), and easy runs for the rest, one with
    strides, the shortest a recovery run when the week has five runs or more."""
    out: list[Session] = []
    n = 0

    def add(name: str, minutes: float, **kw) -> None:
        nonlocal n
        n += 1
        out.append(_session(n, name, minutes, **kw))

    long_minutes = week.longest_run or catalogue.long_session(
        total * LONG_SHARE[min(max(runs, 2), 7)], None, curve_of(settings), *LONG_RUN[0.0]
    )
    taper = week.phase is Phase.TAPER
    if runs >= 2:
        finish = template.key in RACE_FINISH and week.phase in (Phase.BUILD, Phase.PEAK) and week.index % 2 == 1
        name = "Long run with race-pace finish" if finish and not week.recovery else "Long run"
        add(name, long_minutes, key=True, long=True, priority=100, day=long_day,
            intensity=Intensity.MODERATE if finish and not week.recovery else Intensity.EASY)  # fmt: skip
    left = total - (long_minutes if out else 0)
    hard = hard_sessions(template, km, week, runs)
    if week.test:
        minutes = TEST_MINUTES[Sport.RUN]
        add(RUN_TEST, minutes, intensity=Intensity.HARD, key=True, test=True, priority=60)
        left -= minutes
        hard = []
    for name in hard:
        most = RACE_PACE_MOST.get(km, 60) if name == "Race-pace run" else HARD_MOST.get(name, 60)
        minutes = min(max(_five(total * HARD_SHARE), HARD_LEAST), most)
        if taper:
            minutes = max(min(minutes, _five(total * 0.25)), 30)
        moderate = name in ("Progression run",)
        add(name, minutes, intensity=Intensity.MODERATE if moderate else Intensity.HARD, key=True, priority=50)
        left -= minutes
    easy = runs - len(out)
    shortest = SHORTEST_EASY[Sport.RUN]
    while easy > 0 and left / easy < shortest:
        easy -= 1
    for i in range(easy):
        each = min(_five(left / easy), EASY_MOST)
        strides = i == 0 and not taper and (template is not RETURN or week.index >= 2)
        recovery = easy >= 2 and runs >= 5 and i == easy - 1
        if recovery:
            add("Recovery run", max(min(each, 40), shortest), priority=10, commute=True)
        elif strides:
            add("Easy run with strides", each, priority=20)
        else:
            add("Easy run", each, priority=15, commute=True)
    held = runs - len(out)
    if held > 0 and out:
        word = "run" if held == 1 else "runs"
        note = f"This week holds {held} {word} fewer than your {runs}: the rest of its running fits in the others."
        out[0] = replace(out[0], trade_off=note)
    return out
