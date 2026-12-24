"""Several plans in one weekly solve (docs/training-science.md, "Several plans").

Plans that run at the same time (a running plan beside a cycling one) share one week: every plan's week feeds one
solve, not one solve per plan. `combine` builds that solve's sessions from each plan's week, the primary plan first,
and `plan_weeks` solves them and says what each plan gave up (`report`):

- **Ids.** The primary plan's sessions keep their ids; a secondary plan's carry its id before `PLAN_SEP`
  ("plan-2/run-1", `Session.plan`), so the plans' sessions never collide and the week's edits name either.
- **Strength** is the athlete's routine, not a plan's: it comes with the primary plan and is left out of the others,
  so it is in the week once.
- **Phases line up.** While the primary plan is in a recovery week, its taper or its race week, a secondary plan holds
  its volume: its easy sessions are cut to `HOLD_SHARE`. In the taper and race week its hard sessions turn easy and its
  long ones are cut too, so it never peaks against the primary's race (`hold`).
- **Load budget.** From the load of the days before the week (``recent``, each day's training stress, passed in:
  nothing here reads what was done): fitness, and the most the week can add up to with acute:chronic at most
  `ACUTE_CHRONIC_MOST` and fitness rising at most `RAMP_MOST` a week (`budget`). The primary plan's sessions go
  first; a secondary plan fills what is left, its easy sessions shortened, then left out, the last plan's first
  (`fit_budget`). Its key sessions are never cut by the budget. Too little history sets no budget
  (`MIN_HISTORY_DAYS`, `MIN_FITNESS`).
- **Conflicts.** When the week can't hold every plan's sessions the solver drops a secondary plan's first: a primary
  plan's session costs more to drop than every secondary one together (`options.drop_cost`). `report` names the plan
  that gave something up, in the drop's reason and under Trade-offs.

The rules between plans inside the solve read `Session.plan`: hard days and long sessions count every plan (one hard
and one long session a day, `week_rules.day_conflict`), and a hard ride, run or brick of one plan the same day or the
day before a key one of another is tired legs (`week_rules.across_plans`, `solver._tired_legs`). Plans of the same
sport never reach here: they are refused before. A week of one plan is `planner.plan_week`, exactly as without this.

Pure.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from ..core.settings import Settings
from .easier import easy_version
from .planned_load import FITNESS_DAYS, fitness_after, fixed_tss, placement_tss
from .planner import (
    WeekEdits,
    _base_sessions,
    _counted,
    count_activities,
    edited,
    fixed_events,
    plan_week,
    week_sessions,
)
from .races import SHORTEST_EASY, SHORTEST_SWIM
from .sessions import PLAN_SEP, Phase, Session, Sport, Week
from .week_types import FixedEvent, FixedKind, Schedule

# A held secondary plan's easy sessions, as a share of their minutes.
HOLD_SHARE = 0.7
# The load budget (docs/training-science.md, "Several plans"): acute:chronic at most this, and fitness (42-day load)
# rising at most this many points a week.
ACUTE_CHRONIC_MOST = 1.3
RAMP_MOST = 7.0
# Below this fitness, or with load known for fewer days than this before the week, the last weeks say too little to set
# a budget: none is set.
MIN_FITNESS = 10.0
MIN_HISTORY_DAYS = 28


@dataclass(frozen=True)
class PlanPart:
    """One plan's week, with the settings its goal gives. ``plan_id`` has no `PLAN_SEP` in it."""

    plan_id: str
    name: str
    settings: Settings
    week: Week

    def __post_init__(self) -> None:
        if not self.plan_id or PLAN_SEP in self.plan_id:
            raise ValueError(f"a plan's id is not empty and has no {PLAN_SEP!r} in it: {self.plan_id!r}")


@dataclass(frozen=True)
class Budget:
    """The week's load budget: fitness going into it and the most its training may add up to, in TSS."""

    fitness: float
    tss: float


@dataclass
class Combined:
    """The sessions of every plan for one solve, and what was decided before it."""

    primary: PlanPart
    parts: dict[str, PlanPart]  # by `Session.plan`: "" is the primary plan
    sessions: list[Session]
    fixed: list[FixedEvent] = field(default_factory=list)  # the secondary plans' race days
    # Left out before the solve (the load budget), with why.
    given_up: list[Session] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def part(self, s: Session) -> PlanPart:
        return self.parts.get(s.plan, self.primary)


def _five(minutes: float) -> int:
    return max(5, int(5 * round(minutes / 5)))


def budget(recent: dict[date, float], week: Week) -> Budget | None:
    """The week's load budget from each day's load before it, or None without enough of it.

    Fitness is the 42-day load (`planned_load.fitness_after`), seeded with the days' mean (as if the weeks before had
    been like them). Daily load may reach `ACUTE_CHRONIC_MOST` times fitness, and fitness may rise `RAMP_MOST` a week:
    each day moves it 1/42 of the way to the day's load, so a week at fitness + 6 × `RAMP_MOST` a day raises it about
    that. The lower of the two, over the week's days in the plan. ``recent`` has a figure for each day it knows,
    rest days as 0: with fewer than `MIN_HISTORY_DAYS` from its first day to the week, or a fitness under
    `MIN_FITNESS`, it says too little.
    """
    days = {d: v for d, v in recent.items() if d < week.start}
    if not days:
        return None
    first, last = min(days), max(days)
    if (week.start - first).days < MIN_HISTORY_DAYS:
        return None
    seed = sum(days.values()) / ((last - first).days + 1)
    fitness = fitness_after(days, first, week.start - timedelta(1), seed)
    if fitness < MIN_FITNESS:
        return None
    daily = min(ACUTE_CHRONIC_MOST * fitness, fitness + RAMP_MOST * FITNESS_DAYS / 7)
    return Budget(fitness, daily * week.days)


def _tss(sessions: list[Session]) -> float:
    return sum(placement_tss(s.minutes, s.intensity) for s in sessions)


def _shortest(s: Session) -> int | None:
    """The shortest an easy session may be cut to, or None for one that isn't cut (strength, a brick)."""
    if s.sport is Sport.SWIM:
        return SHORTEST_SWIM
    return SHORTEST_EASY.get(s.sport)


def _cuttable(s: Session) -> bool:
    return not (s.key or s.test or s.long or s.rehearsal or s.eve)


def secondary_sessions(part: PlanPart, edits: WeekEdits | None) -> list[Session]:
    """A secondary plan's week of sessions, each id under the plan's, with what the week's edits say of them by those
    ids (`planner.edited`). Without strength, which is the athlete's routine and comes with the primary plan. What
    was done or over when the primary plan's races last changed (`WeekEdits.raced`) is the primary's alone."""
    settings, week = part.settings, part.week
    shared = edits.model_copy(update={"raced": None}) if edits is not None else None
    sessions = _base_sessions(settings, week, shared)
    if counted := _counted(settings, shared, week):
        sessions = count_activities(sessions, counted)[0]
    sessions = [replace(s, id=f"{part.plan_id}{PLAN_SEP}{s.id}") for s in sessions if s.sport is not Sport.STRENGTH]
    return edited(settings, week, sessions, shared)


def held_by(week: Week) -> str | None:
    """Why the primary plan's week holds the others' volume ("its taper"), or None."""
    if week.race_week:
        return "its race week"
    if week.phase is Phase.TAPER:
        return "its taper"
    if week.recovery or week.after_race:
        return "a recovery week"
    return None


def hold(sessions: list[Session], peak: bool) -> list[Session]:
    """A secondary plan's sessions held while the primary recovers or tapers: its easy sessions cut to `HOLD_SHARE`,
    not below their shortest. With ``peak`` (the primary's taper or race week) every hard session turns easy, tests
    and the race rehearsal included, and long sessions are cut too."""
    out = []
    for s in sessions:
        if peak and (s.hard or s.test or s.rehearsal):
            s = replace(easy_version(s), rehearsal=False)
        if _cuttable(s) or (peak and s.long):
            floor = _shortest(s)
            if floor is not None and s.minutes > floor:
                s = replace(s, minutes=max(floor, _five(s.minutes * HOLD_SHARE)), work=0)
        out.append(s)
    return out


def _race_days(part: PlanPart, taken: set[int]) -> list[FixedEvent]:
    """A secondary plan's race day, in its race week, unless another plan races that day."""
    if not part.week.race_week:
        return []
    events = [e for e in fixed_events(part.settings, part.week, None) if e.kind is FixedKind.RACE]
    return [e for e in events if e.day not in taken]


def _names(sessions: list[Session]) -> str:
    """ "endurance ride (2) and easy run": each name once, in the order first given, with how many."""
    count = Counter(s.name[:1].lower() + s.name[1:] for s in sessions)
    names = [f"{n} ({k})" if k > 1 else n for n, k in count.items()]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def fit_budget(combined: Combined, found: Budget, fixed: float) -> None:
    """The secondary plans' easy sessions shortened, then left out, until the week fits its load budget: the last
    plan's first, and within a plan the lowest priority first. The primary plan's sessions and every key session stay.
    ``fixed`` is the load of the week's races and other activities.
    """
    over = _tss(combined.sessions) + fixed - found.tss
    if over <= 0:
        return
    order = [p for k, p in combined.parts.items() if k][::-1]
    by_id = {s.id: s for s in combined.sessions}
    for part in order:
        shortened: list[Session] = []
        left_out: list[Session] = []
        mine = sorted(
            (s for s in combined.sessions if s.plan == part.plan_id and _cuttable(s)), key=lambda s: s.priority
        )
        for s in mine:
            floor = _shortest(s)
            if over <= 0 or floor is None or s.minutes <= floor:
                continue
            per_minute = placement_tss(1, s.intensity)
            cut = min(s.minutes - floor, 5 * math.ceil(over / per_minute / 5))
            by_id[s.id] = replace(s, minutes=s.minutes - cut, work=0)
            over -= cut * per_minute
            shortened.append(s)
        for s in mine:
            if over <= 0:
                break
            over -= placement_tss(by_id[s.id].minutes, s.intensity)
            left_out.append(by_id.pop(s.id))
        for s in left_out:
            combined.reasons[s.id] = (
                f"{_cap(part.name)} gave this up: the week's load budget was short, and {combined.primary.name}'s "
                "sessions go first"
            )
        combined.given_up += left_out
        shortened = [s for s in shortened if s.id in by_id]
        if shortened or left_out:
            what = []
            if shortened:
                what.append(f"shortened {_names(shortened)}")
            if left_out:
                what.append(f"left out {_names(left_out)}")
            combined.notes.append(
                f"Load budget: about {round(found.tss)} TSS this week across your plans (fitness {round(found.fitness)}"
                f"). {_cap(part.name)} {' and '.join(what)}, so {combined.primary.name}'s sessions fit."
            )
    combined.sessions = [by_id[s.id] for s in combined.sessions if s.id in by_id]


def combine(parts: list[PlanPart], edits: WeekEdits | None, recent: dict[date, float] | None = None) -> Combined:
    """The sessions of every plan's week for one solve: ``parts[0]`` is the primary plan. ``recent`` is each day's
    training stress before the week, for the load budget; without it there is none."""
    primary, others = parts[0], parts[1:]
    if len({p.plan_id for p in parts}) != len(parts):
        raise ValueError("two plans have the same id")
    combined = Combined(
        primary=primary,
        parts={"": primary, **{p.plan_id: p for p in others}},
        sessions=week_sessions(primary.settings, primary.week, edits),
    )
    why = held_by(primary.week)
    peak = primary.week.race_week or primary.week.phase is Phase.TAPER
    primary_fixed = fixed_events(primary.settings, primary.week, edits)
    taken = {e.day for e in primary_fixed if e.kind is FixedKind.RACE}
    for part in others:
        sessions = secondary_sessions(part, edits)
        if why is not None:
            sessions = hold(sessions, peak)
            note = f"{_cap(part.name)} holds its volume: {primary.name} is in {why}"
            combined.notes.append(note + (", and its hard sessions are easy." if peak else "."))
        combined.sessions += sessions
        races = _race_days(part, taken)
        taken |= {e.day for e in races}
        combined.fixed += races
    found = budget(recent or {}, primary.week)
    if found is not None:
        fit_budget(combined, found, sum(fixed_tss(e) for e in [*primary_fixed, *combined.fixed]))
    return combined


def report(schedule: Schedule, combined: Combined) -> None:
    """Which plan gave something up, and why: the sessions the budget left out join the week's dropped ones, a
    secondary plan's dropped session says the plan gave it up, and a line under Trade-offs names each plan's dropped
    sessions."""
    for s in schedule.dropped:
        if s.plan:
            name = _cap(combined.part(s).name)
            why = schedule.drop_reasons.get(s.id)
            schedule.drop_reasons[s.id] = f"{name} gave this up. {_cap(why)}" if why else f"{name} gave this up"
    lines = []
    for key, part in combined.parts.items():
        gave = [s for s in schedule.dropped if s.plan == key]
        if not gave:
            continue
        if key:
            lines.append(
                f"{_cap(part.name)} gave up {_names(gave)}: the week couldn't hold every plan's sessions, and "
                f"{combined.primary.name}'s go first."
            )
        else:
            lines.append(f"{_cap(part.name)} gave up {_names(gave)}: no day had room for every session.")
    schedule.dropped += combined.given_up
    schedule.drop_reasons.update(combined.reasons)
    schedule.tradeoffs = [*combined.notes, *lines, *schedule.tradeoffs]


def plan_weeks(
    parts: list[PlanPart],
    edits: WeekEdits | None = None,
    *,
    recent: dict[date, float] | None = None,
    **solve: Any,
) -> Schedule:
    """Solve one week over every plan in ``parts``, the primary plan first: one solve of every plan's sessions
    (`combine`), with what each plan gave up (`report`). ``solve`` is what `planner.plan_week` takes for the week
    (the last solve, today, the forecast, …), read with the primary plan's settings. One plan is solved exactly as
    `planner.plan_week` solves it."""
    primary = parts[0]
    if len(parts) == 1:
        return plan_week(primary.settings, primary.week, edits, **solve)
    found: list[Combined] = []

    def several(final: WeekEdits | None) -> tuple[list[Session], list[FixedEvent]]:
        found.append(combine(parts, final, recent))
        return found[-1].sessions, found[-1].fixed

    schedule = plan_week(primary.settings, primary.week, edits, several=several, **solve)
    report(schedule, found[-1])
    return schedule


def plan_name(index: int, name: str | None, race_name: str | None) -> str:
    """How the week's words name a plan: its name, its race's, else by its priority."""
    return name or race_name or ("the primary plan" if index == 0 else "the secondary plan")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]
