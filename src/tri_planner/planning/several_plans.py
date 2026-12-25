"""Several plans in one weekly solve (docs/training-science.md, "Several plans").

Plans that run at the same time (a running plan beside a cycling one) share one week: every plan's week feeds one
solve, not one solve per plan. `plan_weeks` solves it: `planner.plan_week` puts the week together around the primary
plan and asks `Shared` (a `planner.Several`) for the other plans' part, and `report` says what each plan gave up.
`combine` is the same sessions for a week nothing has happened in yet.

- **Ids.** The sessions of the week's own plan (``parts[0]``, `Schedule.plan`) keep their ids; another plan's carry
  its id before `PLAN_SEP` ("plan-2/run-1", `Session.plan`), so the plans' sessions never collide and the week's
  edits name either. Another plan's sessions are made as a week of that plan alone makes them
  (`planner.week_sessions`), from the edits that name them and what stood when its own races last changed
  (`own_edits`, `Schedule.plans_raced`).
- **The week's own plan and the primary plan.** The week's own plan is the one the week was first solved around, and
  it stays that through every re-solve, so no session's id changes when the athlete changes which plan comes first.
  The primary plan is the one that comes first now (``primary``: "" for the week's own, else that plan's id): until
  the priorities change they are the same plan.
- **A plan that stopped** (paused or ended, `PlanPart.until`): what it had before that day, and what was done, stays
  as it was; the rest of its week is gone, with its race and lighter days from then on. A plan resumed in that week
  is in it twice: as it was, up to the day it stopped, and as it is from the day it started over, under an id of
  its own (`plans.in_week`, `plans.RESTART_SEP`).
- **Strength** is the athlete's routine, not a plan's: it comes with the week's own plan and is left out of the
  others, so it is in the week once, and it stands with the primary plan's sessions when the week is short.
- **Races.** A secondary plan's race, and its races on the way with the lighter days around a B race, are in the week
  like the primary's (`Shared.fixed`, `Shared.light`). Two plans racing the same day: the week holds the primary's,
  and says so.
- **Phases line up.** While the primary plan is in a recovery week, its taper or its race week, a secondary plan holds
  its volume: its easy sessions are cut to `HOLD_SHARE`. In the taper and race week its hard sessions turn easy and its
  long ones are cut too, so it never peaks against the primary's race (`hold`).
- **Load budget.** From the load of the days before the week (``recent``, each day's training stress up to the eve of
  the week, passed in: nothing here reads what was done): fitness, and the most the week can add up to with
  acute:chronic at most `ACUTE_CHRONIC_MOST` and fitness rising at most `RAMP_MOST` a week (`budget`). The primary
  plan's sessions go first; a secondary plan fills what is left, its easy sessions left out, lowest priority first,
  and the rest shortened by what is still over, the last plan's first (`fit_budget`). Its key sessions are never
  cut by the budget, nor is a session done, over, or where the athlete put it. Too little history, or history that
  stops before the eve of the week, sets no budget (`MIN_HISTORY_DAYS`, `MIN_FITNESS`).
- **Conflicts.** When the week can't hold every plan's sessions, key sessions stay before easy ones and the primary
  plan's before a secondary's: primary key, secondary key, primary easy, secondary easy (`options.drop_cost`).
  `report` names the plan that gave something up, in the drop's reason and under Trade-offs; those lines are kept
  on the week on their own too (`Schedule.plan_notes`).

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

from ..core.settings import DAY_FULL, Settings
from . import tune_ups
from .actuals import WeekActuals
from .easier import easy_version
from .planned_load import FITNESS_DAYS, fitness_after, fixed_tss, placement_tss
from .planner import Raced, WeekEdits, _races_changed, fixed_events, plan_week, week_sessions, week_settings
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
    """One plan's week, with the settings its goal gives. ``plan_id`` has no `PLAN_SEP` in it: the plan's id, or in
    the week a plan's weeks started over in, the id with `plans.RESTART_SEP` for its sessions from then on.
    ``until``: the plan stopped (it was paused or ended, or its weeks started over) on that day of the week, 0 for
    Monday or before, 7 for after the week: only what was placed before it, or done, is still in the week, as it
    stood."""

    plan_id: str
    name: str
    settings: Settings
    week: Week
    until: int | None = None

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
    parts: dict[str, PlanPart]  # by `Session.plan`: "" is the week's own plan
    sessions: list[Session]
    fixed: list[FixedEvent] = field(default_factory=list)  # the secondary plans' races
    # Left out before the solve (the load budget), with why.
    given_up: list[Session] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    first: str = ""  # the primary plan's key in ``parts``

    def part(self, s: Session) -> PlanPart:
        return self.parts.get(s.plan, self.primary)


def _five(minutes: float) -> int:
    return max(5, int(5 * round(minutes / 5)))


def budget(recent: dict[date, float], week: Week) -> Budget | None:
    """The week's load budget from each day's load before it, or None without enough of it.

    Fitness is the 42-day load (`planned_load.fitness_after`), seeded with the days' mean (as if the weeks before had
    been like them). Daily load may reach `ACUTE_CHRONIC_MOST` times fitness, and fitness may rise `RAMP_MOST` a week:
    each day moves it 1/42 of the way to the day's load, so a week at fitness + 6 × `RAMP_MOST` a day raises it about
    that. The lower of the two, over the week's days in the plan.

    ``recent`` runs to the eve of the week, a figure for every day: 0 for a rest day, and for a day still ahead (a
    week solved before it starts) what is planned on it. A day left out counts as rest, so history that stops before
    the eve of the week would read as fitness lost and sets no budget; nor does one with fewer than
    `MIN_HISTORY_DAYS` from its first day to the week, or a fitness under `MIN_FITNESS`.
    """
    days = {d: v for d, v in recent.items() if d < week.start}
    if not days:
        return None
    first, last = min(days), max(days)
    if (week.start - first).days < MIN_HISTORY_DAYS or last != week.start - timedelta(1):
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
    return not (s.key or s.test or s.long or s.rehearsal or s.eve or s.sport is Sport.STRENGTH)


def own_edits(edits: WeekEdits | None, plan_id: str, raced: Raced | None = None) -> WeekEdits | None:
    """The week's edits as a secondary plan reads them, in its own ids: what names its sessions (changes, answers,
    versions, lengths, places) without the plan's id, what names another plan's left out, and what is the week's (the
    windows, days away, other activities, an hours cap) as it is. ``raced`` is what stood when the plan's own races
    last changed; the primary plan's is never the plan's."""
    if edits is None:
        return WeekEdits(raced=raced) if raced is not None else None
    prefix = f"{plan_id}{PLAN_SEP}"

    def mine(sid: str) -> bool:
        return sid.startswith(prefix)

    def keyed(by_id: dict[str, Any]) -> dict[str, Any]:
        return {sid.removeprefix(prefix): v for sid, v in by_id.items() if mine(sid)}

    return edits.model_copy(
        update={
            "changes": [
                c if c.session is None else c.model_copy(update={"session": c.session.removeprefix(prefix)})
                for c in edits.changes
                if c.session is None or mine(c.session)
            ],
            "choices": [
                c.model_copy(update={"session": c.session.removeprefix(prefix)})
                for c in edits.choices
                if mine(c.session)
            ],
            "variants": keyed(edits.variants),
            "lengths": keyed(edits.lengths),
            "places": keyed(edits.places),
            "raced": raced,
        }
    )


def _own_last(last: Schedule | None, plan_id: str) -> Schedule | None:
    """The last solve as a secondary plan's own: its placements, in its own ids, and what stood for it."""
    if last is None:
        return None
    prefix = f"{plan_id}{PLAN_SEP}"
    placements = [
        replace(p, session=replace(p.session, id=p.session.id.removeprefix(prefix)))
        for p in last.placements
        if p.session.plan == plan_id
    ]
    return replace(last, placements=placements, raced=last.plans_raced.get(plan_id))


def _own_actuals(actuals: WeekActuals | None, plan_id: str) -> WeekActuals | None:
    if actuals is None:
        return None
    prefix = f"{plan_id}{PLAN_SEP}"
    sessions = {sid.removeprefix(prefix): r for sid, r in actuals.sessions.items() if sid.startswith(prefix)}
    return replace(actuals, sessions=sessions)


def secondary_sessions(
    part: PlanPart,
    edits: WeekEdits | None,
    *,
    last: Schedule | None = None,
    actuals: WeekActuals | None = None,
    first_open: int = 0,
    opens: int = 0,
) -> tuple[list[Session], WeekEdits | None]:
    """A secondary plan's week of sessions, each id under the plan's, and the edits they were made from
    (`own_edits`, with what stood when the plan's races or counted activities last changed, `planner.Raced`). They are
    what a week of that plan alone has (`planner.week_sessions`), without strength, which is the athlete's routine
    and comes with the primary plan."""
    # With the week's own opening hours (`WeekEdits.hours`), as the primary plan's sessions are.
    settings, week = week_settings(part.settings, edits), part.week
    own = own_edits(edits, part.plan_id)
    raced = _races_changed(
        settings, week, own, _own_last(last, part.plan_id), _own_actuals(actuals, part.plan_id), first_open, opens
    )
    own = own_edits(edits, part.plan_id, raced)
    sessions = week_sessions(settings, week, own)
    under = [replace(s, id=f"{part.plan_id}{PLAN_SEP}{s.id}") for s in sessions if s.sport is not Sport.STRENGTH]
    return under, own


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


def _names(sessions: list[Session]) -> str:
    """ "endurance ride (2) and easy run": each name once, in the order first given, with how many."""
    count = Counter(s.name[:1].lower() + s.name[1:] for s in sessions)
    names = [f"{n} ({k})" if k > 1 else n for n, k in count.items()]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def fit_budget(combined: Combined, found: Budget, fixed: float, held: set[str] | frozenset[str] = frozenset()) -> None:
    """The secondary plans' easy sessions cut until the week fits its load budget, the last plan's first. Within a
    plan the lowest-priority sessions are left out while shortening the others to their shortest couldn't make up
    what is over; the rest are then shortened by only what is still over, lowest priority first, so no session is at
    its shortest for nothing. The primary plan's sessions and every key session stay, and so does every session in
    ``held``: done, over, or where the athlete put or kept it. Those count at their planned load. ``fixed`` is the
    load of the week's races and other activities.
    """
    over = _tss(combined.sessions) + fixed - found.tss
    if over <= 0:
        return
    order = [(k, p) for k, p in combined.parts.items() if k != combined.first][::-1]
    by_id = {s.id: s for s in combined.sessions}

    def room(s: Session) -> float:
        """The load shortening a session to its shortest takes off."""
        floor = _shortest(s)
        return 0.0 if floor is None or s.minutes <= floor else placement_tss(s.minutes - floor, s.intensity)

    for key, part in order:
        if over <= 0:
            break
        rest = sorted(
            (s for s in combined.sessions if s.plan == key and _cuttable(s) and s.id not in held),
            key=lambda s: s.priority,
        )
        left_out: list[Session] = []
        while rest and over > sum(room(s) for s in rest):
            s = rest.pop(0)
            over -= placement_tss(s.minutes, s.intensity)
            left_out.append(by_id.pop(s.id))
        shortened: list[Session] = []
        for s in rest:
            if over <= 0 or not room(s):
                continue
            per_minute = placement_tss(1, s.intensity)
            cut = min(s.minutes - _shortest(s), 5 * math.ceil(over / per_minute / 5))
            by_id[s.id] = replace(s, minutes=s.minutes - cut, work=0)
            over -= cut * per_minute
            shortened.append(s)
        for s in left_out:
            combined.reasons[s.id] = (
                f"{_cap(part.name)} gave this up: the week's load budget was short, and {combined.primary.name}'s "
                "sessions go first"
            )
        combined.given_up += left_out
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


class Shared:
    """The other plans of one week's solve (`planner.Several`): what `planner.plan_week` asks for while it puts the
    week together around its own plan, ``parts[0]``. ``primary`` says which plan comes first: "" for the week's own,
    else the id of one of the others. ``combined`` is what came of it, for `report`."""

    def __init__(self, parts: list[PlanPart], recent: dict[date, float] | None = None, primary: str = "") -> None:
        if len({p.plan_id for p in parts}) != len(parts):
            raise ValueError("two plans have the same id")
        if len({p.week.start for p in parts}) != 1:
            raise ValueError("the plans' weeks start on different days")
        self.own, self.others = parts[0], parts[1:]
        keyed = {"": self.own, **{p.plan_id: p for p in self.others}}
        if primary not in keyed:
            raise ValueError(f"the primary plan is not in the week: {primary!r}")
        if primary == self.own.plan_id:
            primary = ""
        self.first, self.primary = primary, keyed[primary]
        self.recent = recent or {}
        self.combined = Combined(self.primary, keyed, [], first=primary)
        self._edits: dict[str, WeekEdits | None] = {}

    def sessions(
        self,
        own: list[Session],
        edits: WeekEdits | None,
        last: Schedule | None = None,
        actuals: WeekActuals | None = None,
        first_open: int = 0,
        opens: int = 0,
    ) -> list[Session]:
        combined = self.combined = replace(self.combined, sessions=[], fixed=[], given_up=[], reasons={}, notes=[])
        why = held_by(self.primary.week) if self.primary.until is None else None
        peak = self.primary.week.race_week or self.primary.week.phase is Phase.TAPER
        was = {p.session.id: p for p in last.placements} if last is not None else {}
        done = {sid for sid, p in was.items() if actuals is not None and actuals.session(p).done}
        live = any(p.until is None for p in combined.parts.values())
        for key, part in combined.parts.items():
            if key:
                sessions, self._edits[key] = secondary_sessions(
                    part, edits, last=last, actuals=actuals, first_open=first_open, opens=opens
                )
            else:
                sessions = list(own)
            if part.until is not None:
                # What it had before it stopped, and what was done, as it stood; strength, the athlete's routine,
                # stays while another plan trains this week.
                stood = [
                    p.session
                    for p in was.values()
                    if p.session.plan == key and (p.session.id in done or p.day < part.until)
                ]
                kept = {s.id for s in stood}
                routine = [s for s in sessions if s.sport is Sport.STRENGTH and s.id not in kept] if live else []
                sessions = stood + routine
            elif why is not None and key != self.first:
                # What is done or over stays as it was done.
                over = {sid for sid, p in was.items() if sid in done or p.day < first_open}
                held = hold([s for s in sessions if s.id not in over and s.sport is not Sport.STRENGTH], peak)
                sessions = [
                    was[s.id].session if s.id in over else s if s.sport is Sport.STRENGTH else held.pop(0)
                    for s in sessions
                ]
                note = f"{_cap(part.name)} holds its volume: {self.primary.name} is in {why}"
                combined.notes.append(note + (", and its hard sessions are easy." if peak else "."))
            combined.sessions += sessions
        return combined.sessions

    def fixed(self, own: list[FixedEvent], edits: WeekEdits | None) -> list[FixedEvent]:
        """The week's events with every other plan's race and races on the way. A race day holds the race and
        nothing else, as the week's own plan's does; of two plans racing the same day the week holds the primary's,
        else the one that came first, and says so. An other activity that stands for another plan's session says
        which. A plan that stopped keeps only the races before it did."""

        def is_race(e: FixedEvent) -> bool:
            return e.kind is FixedKind.RACE or e.race

        def left(part: PlanPart, found: list[FixedEvent]) -> list[FixedEvent]:
            return [e for e in found if not is_race(e) or part.until is None or e.day < part.until]

        events = left(self.own, list(own))
        theirs = {
            part.plan_id: left(
                part,
                fixed_events(
                    week_settings(part.settings, edits),
                    part.week,
                    self._edits.get(part.plan_id, own_edits(edits, part.plan_id)),
                ),
            )
            for part in self.others
        }
        taken: dict[int, str] = {}  # each race day's plan, as `Combined.parts` names it
        name = {key: part.name for key, part in self.combined.parts.items()}
        if self.first:
            # The primary plan's race days are its own, the week's own plan's race there or not.
            taken = {e.day: self.first for e in theirs[self.first] if e.kind is FixedKind.RACE}
            for e in [e for e in events if is_race(e) and e.day in taken]:
                self.combined.notes.append(_same_day(e, name[self.first]))
            events = [e for e in events if not (is_race(e) and e.day in taken)]
        for e in events:
            if e.kind is FixedKind.RACE:
                taken.setdefault(e.day, "")
        races: list[FixedEvent] = []
        for part in sorted(self.others, key=lambda p: p.plan_id != self.first):
            for e in theirs[part.plan_id]:
                if is_race(e):
                    if taken.get(e.day, part.plan_id) != part.plan_id:
                        self.combined.notes.append(_same_day(e, name[taken[e.day]]))
                        continue
                    if e.kind is FixedKind.RACE:
                        taken[e.day] = part.plan_id
                        events = [x for x in events if x.day != e.day or x.race]
                    races.append(e)
                elif e.counts_as and part.until is None:
                    events = [e if _same(x, e) and not x.counts_as else x for x in events]
        self.combined.fixed = races
        unique = {(e.day, e.start, e.kind, e.label): e for e in [*events, *races]}
        return sorted(unique.values(), key=lambda e: (e.day, e.start))

    def light(self, own: dict[int, tune_ups.LightDay]) -> dict[int, tune_ups.LightDay]:
        """The lighter days of the week's own plan and those around every other plan's B races; a race's own day
        wins. A plan that stopped keeps only those before it did."""
        out = {day: d for day, d in own.items() if self.own.until is None or day < self.own.until}
        for part in self.others:
            for day, d in tune_ups.light_days(part.settings, part.week.start).items():
                if part.until is not None and day >= part.until:
                    continue
                if day not in out or (d.when == "race" and out[day].when != "race"):
                    out[day] = d
        return out

    def fit(self, sessions: list[Session], held: set[str], fixed: list[FixedEvent]) -> list[Session]:
        self.combined.sessions = list(sessions)
        found = budget(self.recent, self.primary.week)
        if found is not None:
            fit_budget(self.combined, found, sum(fixed_tss(e) for e in fixed), held)
        return self.combined.sessions

    def raced(self) -> dict[str, dict]:
        return {
            plan_id: own.raced.stored()
            for plan_id, own in self._edits.items()
            if own is not None and own.raced is not None
        }


def _same_day(e: FixedEvent, plan: str) -> str:
    return f"{_cap(e.label)} is on {DAY_FULL[e.day]}, the day of {plan}'s race: the week is planned for {plan}'s."


def _same(a: FixedEvent, b: FixedEvent) -> bool:
    return (a.day, a.start, a.kind, a.label) == (b.day, b.start, b.kind, b.label)


def combine(
    parts: list[PlanPart], edits: WeekEdits | None, recent: dict[date, float] | None = None, primary: str = ""
) -> Combined:
    """The sessions of every plan's week for one solve, for a week nothing has happened in yet: ``parts[0]`` is the
    week's own plan and ``primary`` the one that comes first (`Shared`). ``recent`` is each day's training stress up
    to the eve of the week, for the load budget; without it there is none. `plan_weeks` is the same in a week under
    way."""
    shared = Shared(parts, recent, primary)
    own = parts[0]
    settings = week_settings(own.settings, edits)
    sessions = shared.sessions(week_sessions(settings, own.week, edits), edits)
    shared.fit(sessions, set(), shared.fixed(fixed_events(settings, own.week, edits), edits))
    return shared.combined


def report(schedule: Schedule, combined: Combined) -> None:
    """Which plan gave something up, and why: the sessions the budget left out join the week's dropped ones, a
    secondary plan's dropped session says the plan gave it up, and a line under Trade-offs names each plan's dropped
    sessions."""
    for s in schedule.dropped:
        if s.plan != combined.first and s.sport is not Sport.STRENGTH:
            name = _cap(combined.part(s).name)
            why = schedule.drop_reasons.get(s.id)
            schedule.drop_reasons[s.id] = f"{name} gave this up. {_cap(why)}" if why else f"{name} gave this up"
    lines = []
    for key, part in combined.parts.items():
        gave = [s for s in schedule.dropped if s.plan == key]
        if gave:
            lines.append(f"{_cap(part.name)} gave up {_names(gave)}: the week couldn't hold every plan's sessions.")
    schedule.dropped += combined.given_up
    schedule.drop_reasons.update(combined.reasons)
    schedule.plan_notes = [*combined.notes, *lines]
    schedule.tradeoffs = [*schedule.plan_notes, *schedule.tradeoffs]


def plan_weeks(
    parts: list[PlanPart],
    edits: WeekEdits | None = None,
    *,
    recent: dict[date, float] | None = None,
    primary: str = "",
    **solve: Any,
) -> Schedule:
    """Solve one week over every plan in ``parts``, the week's own plan first and ``primary`` the one that comes
    first (`Shared`): one solve of every plan's sessions, with what each plan gave up (`report`). ``solve`` is what
    `planner.plan_week` takes for the week (the last solve, today, the forecast, …), read with the settings of the
    week's own plan. One plan that hasn't stopped is solved exactly as `planner.plan_week` solves it. The week is the
    own plan's (`Schedule.plan`)."""
    own = parts[0]
    if len(parts) == 1 and own.until is None:
        schedule = plan_week(own.settings, own.week, edits, **solve)
    else:
        shared = Shared(parts, recent, primary)
        schedule = plan_week(own.settings, own.week, edits, several=shared, **solve)
        report(schedule, shared.combined)
    schedule.plan = own.plan_id
    return schedule


def plan_name(index: int, name: str | None, race_name: str | None) -> str:
    """How the week's words name a plan: its name, its race's, else by its priority."""
    return name or race_name or ("the primary plan" if index == 0 else "the secondary plan")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]
