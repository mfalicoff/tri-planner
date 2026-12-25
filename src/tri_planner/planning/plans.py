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
  plan after it gets what the range's top leaves beside the biggest week of the plans before it. A plan left under
  `LEAST_SHARE` of what it would hold alone is refused (`check_room`): when it is added, resumed, or made secondary.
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
  before it did (`several_plans.PlanPart.until`).

Pure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator

from ..core.settings import SPORTS, Settings, TrainingCurve
from .plan import season
from .sessions import FIRST_PLAN, PLAN_PREFIX, PLAN_SEP, Week, monday_of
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
    "post_race",
    "starting_volume",
    "starting_hours_override",
)
# A plan sharing the athlete's hours is refused when what is left for it is under this share of what it would hold
# alone, and is never sized under `LEAST_HOURS` a week (docs/training-science.md, "Several plans").
LEAST_SHARE = 0.5
LEAST_HOURS = 1.0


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
    # Its own fields as they were before each resume started its weeks over, oldest first: the weeks it planned
    # before stay readable (`service.season_with`).
    earlier: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _plain_id(cls, value: str) -> str:
        # "plan-" then a name without a slash: a session's id carries it before one, and a URL tells the two apart
        # by it (`sending/session_path.py`).
        if not value.startswith(PLAN_PREFIX) or value == PLAN_PREFIX or PLAN_SEP in value:
            raise ValueError(f"A plan's id starts with {PLAN_PREFIX!r} and has no {PLAN_SEP!r} in it.")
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
    data["hours_left"] = None
    if left is not None:
        left = max(left, LEAST_HOURS)
        data["hours_left"] = round(left, 2)
        # The hours range is at least 3 h; a plan with less than that left is held to it by the week's load budget.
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


def check_room(plans: list[Plan], athlete: Settings, only: str | None = None) -> None:
    """`Refused` when a plan of ``plans`` as they will be stored (after `add`, `resume`, a change of which comes
    first) is left under `LEAST_SHARE` of the hours its biggest week would hold alone; ``only`` checks that plan
    alone. ``athlete`` holds the primary plan's fields, as the stored settings will."""
    order = active(plans)
    sized = all_settings(plans, athlete)
    for at, plan in enumerate(order):
        if at == 0 or (only is not None and plan.id != only):
            continue
        left = hours_left(athlete, [sized[p.id] for p in order[:at]], plan)
        alone = biggest_week(settings_of(plan, athlete), plan.start, plan.last_day)
        if left < LEAST_SHARE * alone:
            raise Refused(
                f"Your weeks hold up to {athlete.max_hours:g} h, and beside {order[0].label} that leaves "
                f"{max(left, 0):.1f} h a week for {plan.label}, less than half of the {alone:.1f} h its biggest week "
                f"needs. Make {plan.label} the primary plan, raise your weekly hours (Hours and sports), or make "
                "one of the plans smaller."
            )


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
    """
    parts: list[PlanPart] = []
    trains = False
    for plan in sorted(plans, key=lambda p: (not p.active, not p.primary)):
        week = week_of(sized[plan.id], monday)
        if week is None:
            continue
        until = None
        if (stopped := plan.stopped_on) is not None and stopped < monday + timedelta(days=7):
            if stopped < monday and plan.id != own:
                continue  # it stopped before this week
            until = max(0, (stopped - monday).days)
        trains = trains or stopped is None or stopped >= monday
        parts.append(PlanPart(plan.id, plan.label, sized[plan.id], week, until))
    if not parts:
        return WeekPlans([])
    live = [p for p in parts if p.until is None]
    first = next((p for p in parts if p.plan_id == own), None) or (live or parts)[0]
    lead = live[0] if live else first
    return WeekPlans([first, *(p for p in parts if p is not first)], "" if lead is first else lead.plan_id, trains)


def week_of(settings: Settings, monday: date) -> Week | None:
    return next((w for w in season(settings) if w.start == monday), None)


def mondays(plans: list[Plan], sized: dict[str, Settings]) -> list[date]:
    """Every Monday an active plan has a week on, in order."""
    found = {w.start for p in plans if p.active for w in season(sized[p.id])}
    return sorted(found)


def restarted(plan: Plan, settings: Settings) -> Plan:
    """The plan with its weeks started over as ``settings`` has them (a resume, or an open-ended plan planned ahead
    again), what it was before kept in ``earlier``."""
    return plan.model_copy(update={"earlier": [*plan.earlier, plan.own], "own": own_of(settings)})
