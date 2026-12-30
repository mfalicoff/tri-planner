"""The athlete's plans: what each is, which comes first, and the settings each one's weeks are built from
(docs/training-science.md, "Several plans").

An instance holds a list of plans (`Store.plans`). The race an instance had before plans existed is its first plan
(`FIRST_PLAN`), the primary one. Nothing here reads a database: the functions take the list and give back the list
as it should be stored, or raise `Refused` with the reason in words for the athlete.

- **A plan** (`Plan`): a name, a type (`PlanKind`: a triathlon or a running plan can be made today; cycling and
  swimming are named so a stored plan of theirs needs no migration), a priority, a status, and its own settings
  (``own``): the fields of `Settings` that say what the plan is for and how far it has come (`PLAN_FIELDS`: its goal
  and inputs, its start, its last day, its training curve, its finished weeks). Everything else in `Settings` is the
  athlete's and the same for every plan: the week, the places, the thresholds, the hours, the days off.
- **The settings a plan's solve reads** (`settings_of`): the athlete's settings with the plan's own fields in place of
  the primary plan's. The stored settings always hold the primary plan's fields (`Store.save_settings` keeps the two
  the same), so everything that read the race from Settings reads the primary plan.
- **Plans share the athlete's weekly hours** (`hours_left`): the primary plan is sized as if it were alone, and each
  plan after it gets what the range's top leaves beside the biggest week of the plans before it, and has no week
  over that. A plan left under `LEAST_SHARE` of what it would hold alone, or under `LEAST_HOURS`, is refused
  (`check_room`, `room_refusal`) wherever a size can change: a plan added, resumed, made primary or secondary, its
  curve changed, or the settings saved. Where the plans already don't fit, a settings save is refused only when it
  leaves a plan fewer hours than it had (`room`, by what the check measures, never by its words).
- **Priorities** (`settle`): while any plan is active exactly one active plan is primary. A new plan is primary when
  it asks to be or no other is active. Pausing, ending or demoting the primary makes the active plan whose goal
  comes first the primary (open-ended last, `goal_order`); the only active plan can't be made secondary. A paused or
  ended plan is secondary.
- **One plan for each sport** (`refusal`): a plan whose sport an active or paused plan already has is refused, never
  merged. A triathlon has swimming, cycling and running, so any plan beside it is refused: its event goes into the
  triathlon as a race on the way.
- **Ending is final** (`end`): an ended plan keeps what it planned and can only be renamed. A paused plan can be
  resumed (`pause`, `resume`).
- **In a week** (`in_week`): the plans a week is solved over, the week's own plan first (`Schedule.plan`, the one
  whose sessions carry no plan's id), each with its week; a plan that stopped in the week stays for what it had
  before it did (`several_plans.PlanPart.until`). A stored week keeps its own plan for good, also when that plan's
  dates leave the week. A plan whose weeks started over (`restarted`, `Plan.earlier`) keeps what it had before
  under its ids, and in the week it started over in its sessions from then on carry `RESTART_SEP`
  ("plan-2~1/bike-1"; `plan_of` gives the plan).
- **Each session's targets** (`SessionSettings`): read from its own plan's settings, never the primary plan's.

Pure.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator

from ..core.settings import SPORTS, Settings, TrainingCurve
from .plan import season
from .sessions import FIRST_PLAN, PLAN_PREFIX, PLAN_SEP, Session, Week, monday_of
from .several_plans import PlanPart


class PlanKind(StrEnum):
    TRIATHLON = "triathlon"
    RUNNING = "running"
    CYCLING = "cycling"
    SWIMMING = "swimming"


# The sports each type of plan plans.
KIND_SPORTS: dict[PlanKind, tuple[str, ...]] = {
    PlanKind.TRIATHLON: SPORTS,
    PlanKind.RUNNING: ("run",),
    PlanKind.CYCLING: ("bike",),
    PlanKind.SWIMMING: ("swim",),
}
# The types a plan can be made of today: the others wait for their catalogue.
BUILT = (PlanKind.TRIATHLON, PlanKind.RUNNING)
SPORT_WORDS = {"swim": "swimming", "bike": "cycling", "run": "running"}


class Priority(StrEnum):
    PRIMARY = "primary"
    SECONDARY = "secondary"


class Status(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    ENDED = "ended"


# The fields of `Settings` that are a plan's own: what it is for, its dates, how fast it builds and how far it has
# come. The rest of `Settings` is the athlete's. A field a later plan type adds for itself goes here.
PLAN_FIELDS = (
    "race_name",
    "race_date",
    "race_type",
    "run_plan",
    "training_curve",
    "custom_legs_km",
    "tune_ups",
    "goal_seconds",
    "course",
    "plan_start",
    "weaker_sports",
    "split_base",
    "split_build",
    "split_peak",
    "finished_weeks",
    "run_resumes",
    "priorities",
    "post_race",
    "starting_volume",
    "starting_hours_override",
)
# A plan sharing the athlete's hours is refused when what is left for it is under this share of what it would hold
# alone, and is never sized under `LEAST_HOURS` a week (docs/training-science.md, "Several plans").
LEAST_SHARE = 0.5
LEAST_HOURS = 1.0
# In the week a plan's weeks started over in (a resume), the sessions it has from then on carry its id, this and
# how many times it has started over ("plan-2~1/bike-1"): they never collide with what it had before that day,
# which keeps its ids (`in_week`, `plan_of`).
RESTART_SEP = "~"
# In an entry of `Plan.earlier`: the day the plan was paused before that resume.
STOPPED_ON = "stopped_on"


class Refused(ValueError):
    """A change to the plans that the rules don't take, with why, in words for the athlete."""


class Plan(BaseModel):
    """One plan. ``own`` holds its `PLAN_FIELDS` as JSON holds them; `settings_of` reads them."""

    id: str
    kind: PlanKind
    # The athlete's own name for it; "" names it after its goal (`label`).
    name: str = ""
    priority: Priority = Priority.PRIMARY
    status: Status = Status.ACTIVE
    # No date it ends on by itself (base building): `Settings.race_date` in ``own`` is only as far as it is planned.
    open_ended: bool = False
    # The day it was paused, while it is; the day it ended.
    paused_on: date | None = None
    ended_on: date | None = None
    own: dict[str, Any] = Field(default_factory=dict)
    # Its own fields as they were before each time its weeks started over (a resume, an open-ended plan planned
    # ahead again), oldest first: the weeks it planned before stay readable (`service.season_with`) and what it had
    # in them stays (`in_week`). A resume's entry also holds the day the plan was paused (`STOPPED_ON`).
    earlier: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _plain_id(cls, value: str) -> str:
        # "plan-" then a name without a slash: a session's id carries it before one, and a URL tells the two apart
        # by it (`sending/session_path.py`).
        if not value.startswith(PLAN_PREFIX) or value == PLAN_PREFIX or PLAN_SEP in value or RESTART_SEP in value:
            raise ValueError(f"A plan's id starts with {PLAN_PREFIX!r} and has no {PLAN_SEP!r} or {RESTART_SEP!r}.")
        return value

    @property
    def active(self) -> bool:
        return self.status is Status.ACTIVE

    @property
    def primary(self) -> bool:
        return self.priority is Priority.PRIMARY

    @property
    def stopped_on(self) -> date | None:
        """The day its sessions stopped, for a plan that is paused or ended."""
        return (
            self.ended_on if self.status is Status.ENDED else self.paused_on if self.status is Status.PAUSED else None
        )

    @property
    def start(self) -> date:
        return date.fromisoformat(str(self.own["plan_start"]))

    @property
    def last_day(self) -> date:
        """Its race day, the day its goal is for, or as far as an open-ended plan is planned."""
        return date.fromisoformat(str(self.own["race_date"]))

    @property
    def end(self) -> date | None:
        """The day its goal is for, or None for an open-ended plan."""
        return None if self.open_ended else self.last_day

    @property
    def curve(self) -> TrainingCurve:
        return TrainingCurve(self.own.get("training_curve", TrainingCurve.STANDARD))

    @property
    def label(self) -> str:
        """What the pages call it: its own name, else its goal's."""
        return self.name or str(self.own.get("race_name") or "") or f"your {self.kind.value} plan"

    @property
    def sports(self) -> tuple[str, ...]:
        return KIND_SPORTS[self.kind]


def kind_of(settings: Settings) -> PlanKind:
    """The type of plan a set of settings describes."""
    return PlanKind.RUNNING if settings.run_plan is not None else PlanKind.TRIATHLON


def own_of(settings: Settings) -> dict[str, Any]:
    """A plan's own fields out of its settings, as JSON holds them (`PLAN_FIELDS`)."""
    return settings.model_dump(mode="json", include=set(PLAN_FIELDS))


def from_settings(
    plan_id: str, settings: Settings, *, name: str = "", open_ended: bool = False, kind: PlanKind | None = None
) -> Plan:
    """A new plan from the settings that describe it (a triathlon's from setup, a running plan's from
    `running.settings_for`), active and primary until `add` says otherwise. ``open_ended``: it has no last day of
    its own, and `Settings.race_date` is only as far as it is planned. ``kind``: its type, when the settings alone
    don't say it (`kind_of`)."""
    return Plan(id=plan_id, kind=kind or kind_of(settings), name=name, open_ended=open_ended, own=own_of(settings))


def with_settings(plan: Plan, settings: Settings) -> Plan:
    """The plan with its own fields as ``settings`` has them now, and the type they describe."""
    return plan.model_copy(update={"own": own_of(settings), "kind": _kind_now(plan, settings)})


def _kind_now(plan: Plan, settings: Settings) -> PlanKind:
    # A cycling or swimming plan's settings aren't told apart from a triathlon's here until their catalogues say how.
    return kind_of(settings) if plan.kind in (PlanKind.TRIATHLON, PlanKind.RUNNING) else plan.kind


def next_id(plans: list[Plan]) -> str:
    """The id of the next plan: "plan-1" for the first, then counting on, never one used before."""
    used = [int(n) for p in plans if (n := p.id.removeprefix(PLAN_PREFIX)).isdigit()]
    return f"{PLAN_PREFIX}{max(used, default=0) + 1}" if plans else FIRST_PLAN


def find(plans: list[Plan], plan_id: str) -> Plan:
    for p in plans:
        if p.id == plan_id:
            return p
    raise Refused("That plan isn't there any more.")


def primary_of(plans: list[Plan]) -> Plan | None:
    """The primary plan: the active one marked so, or None when no plan is active."""
    return next((p for p in plans if p.active and p.primary), None)


def active(plans: list[Plan]) -> list[Plan]:
    """The active plans, the primary first, the others in the order they were made."""
    return sorted((p for p in plans if p.active), key=lambda p: not p.primary)


def goal_order(plan: Plan) -> tuple[bool, date]:
    """Whose goal comes first: the earliest day, an open-ended plan last."""
    return plan.open_ended, plan.last_day


def settle(plans: list[Plan], prefer: str | None = None) -> list[Plan]:
    """The plans with their priorities as the rules have them: exactly one active plan primary (``prefer`` when it is
    active, else the one that is already, else the one whose goal comes first), and every other plan secondary."""
    live = [p for p in plans if p.active]
    first = next((p for p in live if p.id == prefer), None) or next((p for p in live if p.primary), None)
    if first is None and live:
        first = min(live, key=goal_order)
    return [
        p.model_copy(
            update={"priority": Priority.PRIMARY if first is not None and p.id == first.id else Priority.SECONDARY}
        )
        for p in plans
    ]


def _sports_words(sports: tuple[str, ...] | list[str]) -> str:
    words = [SPORT_WORDS[s] for s in SPORTS if s in sports]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def refusal(plans: list[Plan], new: Plan) -> str | None:
    """Why ``new`` can't be added beside the plans there are, or None: its sport is one an active or paused plan
    already has. Never merged."""
    for p in plans:
        if p.id == new.id or p.status is Status.ENDED:
            continue
        shared = [s for s in p.sports if s in new.sports]
        if not shared:
            continue
        has = f"{p.label} already plans your {_sports_words(p.sports)}"
        if p.status is Status.PAUSED:
            return (
                f"{p.label} still plans your {_sports_words(p.sports)} while it is paused: resume or end it before "
                f"adding another {new.kind.value} plan."
            )
        if p.kind is PlanKind.TRIATHLON:
            return (
                f"{has}. A second plan of a sport would ask for the same sessions on the same days, so there is one "
                "plan for each sport. Another race before it? Add it as a race on the way (Race, Other races). One "
                f"sport on its own instead? Pause or end {p.label} first."
            )
        if new.kind is PlanKind.TRIATHLON:
            return (
                f"{has}, and a triathlon plan covers swimming, cycling and running. Change that plan, or end it first."
            )
        return f"{has}. Change that plan, or end it first."
    return None


def add(plans: list[Plan], new: Plan, *, primary: bool = False) -> list[Plan]:
    """The plans with ``new`` started: primary when it asks to be or when no other plan is active, secondary
    otherwise. `Refused` for a type that isn't built yet, an id already there, or a sport already planned
    (`refusal`)."""
    if new.kind not in BUILT:
        raise Refused(f"{new.kind.value.capitalize()} plans aren't here yet.")
    if any(p.id == new.id for p in plans):
        raise Refused("That plan is already there.")
    if (why := refusal(plans, new)) is not None:
        raise Refused(why)
    new = new.model_copy(
        update={"status": Status.ACTIVE, "priority": Priority.SECONDARY, "paused_on": None, "ended_on": None}
    )
    return settle([*plans, new], prefer=new.id if primary else None)


def _changed(plans: list[Plan], plan: Plan, **update: Any) -> list[Plan]:
    return [p.model_copy(update=update) if p.id == plan.id else p for p in plans]


def pause(plans: list[Plan], plan_id: str, on: date) -> list[Plan]:
    """The plan paused from ``on``: its sessions come off the days from then, it still holds its sport, and if it was
    the primary the active plan whose goal comes first is."""
    plan = find(plans, plan_id)
    if not plan.active:
        raise Refused(f"{plan.label} is {'paused already' if plan.status is Status.PAUSED else 'ended'}.")
    return settle(_changed(plans, plan, status=Status.PAUSED, paused_on=on))


def resume(plans: list[Plan], plan_id: str) -> list[Plan]:
    """The paused plan active again: primary when no other plan is active, secondary otherwise."""
    plan = find(plans, plan_id)
    if plan.status is not Status.PAUSED:
        raise Refused(f"{plan.label} is ended: ending is final." if plan.status is Status.ENDED else "It isn't paused.")
    return settle(_changed(plans, plan, status=Status.ACTIVE, paused_on=None))


def end(plans: list[Plan], plan_id: str, on: date) -> list[Plan]:
    """The plan ended on ``on``, for good: it keeps the weeks it planned and gives its sport back. A plan paused
    before ends from the day it was paused."""
    plan = find(plans, plan_id)
    if plan.status is Status.ENDED:
        raise Refused(f"{plan.label} is ended already.")
    return settle(_changed(plans, plan, status=Status.ENDED, ended_on=plan.paused_on or on, paused_on=None))


def make_primary(plans: list[Plan], plan_id: str) -> list[Plan]:
    """The plan first, and every other plan secondary."""
    plan = find(plans, plan_id)
    if not plan.active:
        raise Refused(f"{plan.label} is {plan.status.value}: only an active plan can be the primary one.")
    return settle(plans, prefer=plan.id)


def make_secondary(plans: list[Plan], plan_id: str) -> list[Plan]:
    """The primary plan made secondary: the other active plan whose goal comes first is the primary. The only active
    plan can't be."""
    plan = find(plans, plan_id)
    others = [p for p in plans if p.active and p.id != plan.id]
    if not plan.active or not plan.primary:
        return plans
    if not others:
        raise Refused(f"{plan.label} is your only active plan, so it is the primary one.")
    return settle(plans, prefer=min(others, key=goal_order).id)


def rename(plans: list[Plan], plan_id: str, name: str) -> list[Plan]:
    """The one change an ended plan takes too."""
    return _changed(plans, find(plans, plan_id), name=name.strip())


def settings_of(plan: Plan, athlete: Settings, left: float | None = None) -> Settings:
    """The settings the plan's weeks are built and solved from: ``athlete``'s (any plan's settings: the athlete's
    part is the same in all) with the plan's own fields. ``left`` is the most its biggest week may hold beside the
    plans before it (`hours_left`): a plan sized by the hours range gets a range that ends there."""
    data = {**athlete.model_dump(mode="json"), **{k: v for k, v in plan.own.items() if k in PLAN_FIELDS}}
    for field in ("run_resumes", "priorities"):
        if field not in plan.own:  # none, which its JSON leaves out: never the other plan's
            data.pop(field, None)
    data["hours_left"] = None
    if left is not None:
        left = max(left, LEAST_HOURS)
        data["hours_left"] = round(left, 2)
        # The hours range is at least 3 h; a plan with less than that left has no week over what is left
        # (`plan.season` holds its weeks to `Settings.hours_left`).
        top = min(athlete.max_hours, max(left, 3.0))
        data["max_hours"], data["min_hours"] = top, min(athlete.min_hours, top)
    return Settings.model_validate(data)


def biggest_week(settings: Settings, first: date, last: date) -> float:
    """The most hours any of the plan's weeks holds from the week of ``first`` to the week of ``last``, 0 with none."""
    return max((w.hours for w in season(settings) if monday_of(first) <= w.start <= last), default=0.0)


def all_settings(plans: list[Plan], athlete: Settings) -> dict[str, Settings]:
    """Each plan's settings by its id (`settings_of`), the active plans sized inside the athlete's hours: the primary
    first, as if alone (``athlete`` is the stored settings, which hold its fields), then each other active plan in
    what the plans before it leave (`hours_left`). A plan that isn't active is as it was when it last was: sized
    alone."""
    out: dict[str, Settings] = {}
    before: list[Settings] = []
    for plan in active(plans):
        # The stored settings are the primary plan's already.
        out[plan.id] = settings_of(plan, athlete, hours_left(athlete, before, plan)) if before else athlete
        before.append(out[plan.id])
    for plan in plans:
        if plan.id not in out:
            out[plan.id] = settings_of(plan, athlete)
    return out


def hours_left(athlete: Settings, before: list[Settings], plan: Plan) -> float:
    """What the top of the athlete's weekly hours leaves for ``plan`` beside the plans that come ``before`` it: the
    top less each one's biggest week among the weeks ``plan`` runs. It doesn't follow the other plans week by week:
    one figure for the whole plan, so the plan still builds by its own curve to a lower top."""
    taken = sum(biggest_week(s, plan.start, plan.last_day) for s in before)
    return athlete.max_hours - taken


def room(plans: list[Plan], athlete: Settings) -> dict[str, tuple[float, float]]:
    """What the room check measures, for each active plan after the primary, by its id: the hours a week the plans
    before it leave it (`hours_left`), and the hours its biggest week would hold alone."""
    order = active(plans)
    sized = all_settings(plans, athlete)
    out = {}
    for at, plan in enumerate(order[1:], 1):
        left = hours_left(athlete, [sized[p.id] for p in order[:at]], plan)
        out[plan.id] = (left, biggest_week(settings_of(plan, athlete), plan.start, plan.last_day))
    return out


def _no_less(now: float, was: float) -> bool:
    """Whether ``now`` hours a week are no less than ``was``, to the 2 decimals the hours left are stored at."""
    return round(now, 2) >= round(was, 2)


def has_room(left: float, alone: float) -> bool:
    """Whether a plan left ``left`` hours a week has room: at least `LEAST_SHARE` of the hours its biggest week
    would hold ``alone``, and at least `LEAST_HOURS` (or all of what it needs, if that is less)."""
    return left >= LEAST_SHARE * alone and left >= min(alone, LEAST_HOURS)


def room_refusal(
    plans: list[Plan], athlete: Settings, only: str | None = None, was: dict[str, tuple[float, float]] | None = None
) -> str | None:
    """Why the plans don't fit the athlete's weekly hours together, or None: a plan after the primary is left under
    `LEAST_SHARE` of the hours its biggest week would hold alone, or under `LEAST_HOURS` (no plan is sized under
    that, so the plans would add up to more than the top of the range). ``only`` checks that plan alone.
    ``athlete`` holds the primary plan's fields, as the stored settings do.

    ``was``: what the check measured before the change (`room`), for a change to an instance whose plans may
    already not fit. A plan that had no room before is then refused only when it is left with fewer hours than it
    was: a change that leaves it the same or more (a rename, the hours raised but not far enough) is never refused.
    A plan that had room, or wasn't measured, is refused as ever."""
    order = active(plans)
    measured = room(plans, athlete)
    for plan in order[1:]:
        left, alone = measured[plan.id]
        if has_room(left, alone) or (only is not None and plan.id != only):
            continue
        # To the 2 decimals the hours left are stored at: sums of weeks' hours differ in their last bits.
        if was is not None and plan.id in was and not has_room(*was[plan.id]) and _no_less(left, was[plan.id][0]):
            continue
        short = (
            f"less than half of the {alone:.1f} h its biggest week needs"
            if left < LEAST_SHARE * alone
            else f"and no plan is planned under {LEAST_HOURS:g} h a week"
        )
        return (
            f"Your weeks hold up to {athlete.max_hours:g} h, and beside {order[0].label} that leaves "
            f"{max(left, 0):.1f} h a week for {plan.label}, {short}. Make {plan.label} the primary plan, raise your "
            "weekly hours (Hours and sports), or make one of the plans smaller."
        )
    return None


def check_room(plans: list[Plan], athlete: Settings, only: str | None = None) -> None:
    """`Refused` when the plans as they will be stored don't fit the athlete's hours together (`room_refusal`):
    checked wherever a plan's size can change. A plan is added, resumed, made primary or secondary, its training
    curve changes (`plan_changes.py`); the settings are saved, the hours range or the primary plan's dates among
    them (`service.save_and_replan`); recent training is measured again after a sync, or an open-ended plan is
    planned ahead again (`service.fits`: a change nobody asked for is left out instead)."""
    if (why := room_refusal(plans, athlete, only)) is not None:
        raise Refused(why)


def plan_of(key: str) -> str:
    """The id of the plan a session's or a week's plan key names ("plan-2~1": plan-2, `RESTART_SEP`)."""
    return key.split(RESTART_SEP, 1)[0]


class SessionSettings:
    """The settings each session's targets are read from: those of its own plan (`settings_of`), not the primary
    plan's. A session names its plan in its id; one that names none is the week's own plan's (`Schedule.plan`).
    Every reader of a session's targets (its race pace on its page, its workout for the watch, its line in the
    calendar feed, its planned load, what its main set is held against) asks here (`Store.session_settings`). With
    one plan they are the stored settings themselves."""

    def __init__(
        self,
        plans: list[Plan],
        athlete: Settings,
        mine: str | None = None,
        own_plan: Callable[[date], str] | None = None,
    ) -> None:
        # ``mine``: the plan whose fields ``athlete`` (the stored settings) holds. ``own_plan``: each stored week's
        # own plan, by its Monday.
        self.athlete = athlete
        self._plans = {p.id: p for p in plans} if len(plans) > 1 else {}
        self._mine = mine
        self._own_plan = own_plan
        self._own: dict[date, str] = {}
        self._made: dict[str, tuple[Settings, Settings]] = {}

    def of(self, session: Session, own: str = FIRST_PLAN, base: Settings | None = None) -> Settings:
        """The settings of ``session``'s plan, in a week whose own plan is ``own`` (`Schedule.plan`): ``base`` (the
        stored settings, or those with a week's own changes) with that plan's own fields."""
        base = self.athlete if base is None else base
        plan = self._plans.get(plan_of(session.plan or own))
        if plan is None or plan.id == self._mine:
            return base
        made = self._made.get(plan.id)
        if made is None or made[0] is not base:
            made = self._made[plan.id] = (base, settings_of(plan, base))
        return made[1]

    def on(self, monday: date, session: Session, base: Settings | None = None) -> Settings:
        """`of` for a session of the stored week starting ``monday``."""
        if not self._plans:
            return self.athlete if base is None else base
        if monday not in self._own:
            self._own[monday] = self._own_plan(monday) if self._own_plan is not None else FIRST_PLAN
        return self.of(session, self._own[monday], base)


@dataclass(frozen=True)
class WeekPlans:
    """The plans one week is solved over (`in_week`)."""

    # The week's own plan first (`several_plans.Shared`); none when no plan has a week then.
    parts: list[PlanPart]
    # The primary plan among them, as the week's sessions name it: "" for the week's own.
    primary: str = ""
    # Whether any plan's sessions are in the week at all: a plan that trains in it, or one that stopped during it.
    trains: bool = False


def in_week(plans: list[Plan], sized: dict[str, Settings], monday: date, own: str | None = None) -> WeekPlans:
    """The plans a week is solved over.

    ``own`` is the plan the stored week belongs to (`Schedule.plan`), or None for a week never solved: its own plan
    is then the first of those in it, the primary before the others. A plan is in the week when it is active and has
    a week then, or when it stopped during the week (what it had before stays, `PlanPart.until`). A week's own plan
    that stopped before the week stays in it with nothing but strength, the athlete's routine, while another plan
    trains then.

    A stored week keeps its own plan for good: when that plan has no week then any more (its dates moved), it stays
    the week's own with nothing in it but strength and what was done, so no other plan's session changes its id.

    A plan whose weeks started over (`Plan.earlier`) is in the weeks before that day as it was then, with what it
    had there as it stood. In the week it started over in, what it had before the day it stopped keeps its ids, and
    its sessions from then on carry the plan's id with `RESTART_SEP` ("plan-2~1/bike-1"): the two never collide.
    """
    parts: list[PlanPart] = []
    trains = False
    # The athlete's part of the settings is the same in every plan's; one sized alone has the whole hours range.
    athlete = next((s for s in sized.values() if s.hours_left is None), None)
    for plan in sorted(plans, key=lambda p: (not p.active, not p.primary)):
        for part, here in _plan_parts(plan, sized[plan.id], athlete or sized[plan.id], monday, own):
            parts.append(part)
            trains = trains or here
    if not parts:
        return WeekPlans([])
    live = [p for p in parts if p.until is None]
    first = next((p for p in parts if p.plan_id == own), None)
    if first is None and own is not None and (kept := next((p for p in plans if p.id == own), None)) is not None:
        # The week's own plan has no week here any more: it stays the week's own, with nothing from Monday on.
        first = PlanPart(kept.id, kept.label, sized[kept.id], (live or parts)[0].week, 0)
        parts = [first, *parts]
    if first is None:
        first = (live or parts)[0]
        # A week is a plan's own by the plan's id: what it had before it started over, when that is in the week.
        first = next((p for p in parts if p.plan_id == plan_of(first.plan_id)), first)
    lead = live[0] if live else first
    return WeekPlans([first, *(p for p in parts if p is not first)], "" if lead is first else lead.plan_id, trains)


def _plan_parts(
    plan: Plan, settings: Settings, athlete: Settings, monday: date, own: str | None
) -> list[tuple[PlanPart, bool]]:
    """One plan's parts of the week starting ``monday``, each with whether it had sessions in the week at all.

    First what it had there before its weeks started over (`Plan.earlier`), as it stood (`PlanPart.until`: up to the
    day it was paused, in the week of the pause): nothing in a week that began on or after the day they started over
    (that week is the later weeks' own), nor in one it had already stopped before. Then the plan as it is now. The
    first of them has the plan's id, and each one after it the id with `RESTART_SEP` and how many times the plan had
    started over by then."""
    out: list[tuple[PlanPart, bool]] = []

    def key(n: int) -> str:
        return f"{plan.id}{RESTART_SEP}{n}" if out else plan.id

    starts = [*(date.fromisoformat(str(o["plan_start"])) for o in plan.earlier), plan.start][1:]
    for n, (was_own, again) in enumerate(zip(plan.earlier, starts, strict=True)):
        if was_own.get(STOPPED_ON):
            stopped = date.fromisoformat(str(was_own[STOPPED_ON]))
        elif again < monday + timedelta(days=7):
            # Started over without the day it stopped being kept (an open-ended plan planned ahead again, or a
            # resume before that day was kept): the week it started over in is the later weeks' alone, as it was
            # stored, under the plan's plain id.
            continue
        else:
            stopped = again
        if again <= monday or stopped < monday:
            continue
        was = settings_of(plan.model_copy(update={"own": was_own}), athlete)
        if (week := week_of(was, monday)) is not None:
            out.append((PlanPart(key(n), plan.label, was, week, min((stopped - monday).days, 7)), True))
    if (week := week_of(settings, monday)) is None:
        return out
    until = None
    if (stopped := plan.stopped_on) is not None and stopped < monday + timedelta(days=7):
        if stopped < monday and plan.id != own:
            return out  # it stopped before this week
        until = max(0, (stopped - monday).days)
    out.append(
        (PlanPart(key(len(plan.earlier)), plan.label, settings, week, until), stopped is None or stopped >= monday)
    )
    return out


def week_of(settings: Settings, monday: date) -> Week | None:
    return next((w for w in season(settings) if w.start == monday), None)


def mondays(plans: list[Plan], sized: dict[str, Settings]) -> list[date]:
    """Every Monday an active plan has a week on, in order."""
    found = {w.start for p in plans if p.active for w in season(sized[p.id])}
    return sorted(found)


def restarted(plan: Plan, settings: Settings, stopped_on: date | None = None) -> Plan:
    """The plan with its weeks started over as ``settings`` has them (a resume, or an open-ended plan planned ahead
    again), what it was before kept in ``earlier``. ``stopped_on``: the day it was paused, for a resume, so what it
    had before that day stays in that week (`in_week`)."""
    was = {**plan.own, STOPPED_ON: stopped_on.isoformat()} if stopped_on is not None else plan.own
    return plan.model_copy(update={"earlier": [*plan.earlier, was], "own": own_of(settings)})
