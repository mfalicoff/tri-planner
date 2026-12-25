"""Changes to the athlete's plans, each stored and re-planned as one step (`service.change_plans`): the plans, the
weeks and the drafts change together, or nothing does (`service.NotApplied`), and a change the rules don't take is
refused with the reason (`plans.Refused`). The rules themselves are `planning/plans.py`'s.

- **Start a plan** (`start_plan`): from the settings that describe it (a triathlon's, or a running plan's from
  `running.settings_for`). Refused when its sport is planned already (`plans.refusal`), when the athlete's weekly
  hours leave it under half of what it needs beside the plans before it (`plans.check_room`), and when it asks for
  the Fast training curve without `FAST_HISTORY_WEEKS` of synced history in its sport or on a plan that doesn't
  offer it (`fast_refusal`). It starts from the athlete's recent training, measured then.
- **Pause** (`pause_plan`): its sessions come off the days from today; what was done, and the days before, stay.
- **Resume** (`resume_plan`): its weeks start over from today, counted back from its day again, from the athlete's
  recent training; the weeks it planned before stay readable. When too few weeks are left for a plan of its type it
  goes on as it was planned.
- **End** (`end_plan`): final. The plan keeps what it planned and gives its sport back.
- **Which comes first** (`make_primary`, `make_secondary`): a week already solved keeps its own plan, so no session
  changes its id; only which plan gives way does.
- **The training curve** (`set_curve`) and **the name** (`rename_plan`).

No page calls these yet: the plans list and Add a plan wait for their designs.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from ..core.settings import Settings, TrainingCurve
from ..planning import plans, running
from ..planning.plan import keep_finished_weeks, season
from ..planning.plans import Plan, PlanKind, Refused
from ..storage.store import Store
from .service import (
    change_plans,
    restart_settings,
    save_and_replan,
    with_starting_volume,
)

# Fast isn't offered without this many weeks of synced history in the plan's sport (docs/training-science.md,
# "Training curve").
FAST_HISTORY_WEEKS = 12


def fast_refusal(store: Store, kind: PlanKind, settings: Settings, today: date) -> str | None:
    """Why the plan can't build on the Fast curve, or None: its type doesn't offer it (a beginner's plan, a return),
    or a sport of it has fewer than `FAST_HISTORY_WEEKS` weeks of synced history."""
    if settings.training_curve is not TrainingCurve.FAST:
        return None
    template = running.template_of(settings)
    if template is not None and not template.fast:
        return f"A {template.label} plan doesn't offer the Fast curve: it is for building up, not back to a volume."
    first = {}
    for (_, sport), day in store.first_days().items():
        first[sport] = min(day, first.get(sport, day))
    since = today - timedelta(weeks=FAST_HISTORY_WEEKS)
    short = [s for s in plans.KIND_SPORTS[kind] if first.get(s, today) > since]
    if short:
        words = plans.SPORT_WORDS[short[0]]
        return (
            f"The Fast curve is for a volume you have held before, and fewer than {FAST_HISTORY_WEEKS} weeks of your "
            f"{words} are synced. Pick Standard, or Gentle."
        )
    return None


def start_plan(
    store: Store,
    settings: Settings,
    today: date,
    now: datetime | None = None,
    later=None,
    *,
    name: str = "",
    primary: bool = False,
    open_ended: bool = False,
    kind: PlanKind | None = None,
) -> Plan:
    """Start a plan described by ``settings`` beside the plans there are, and plan the weeks. Returns it as stored.
    ``kind``: its type, when the settings alone don't say it (`plans.kind_of`)."""
    found = store.plans()
    kind = kind or plans.kind_of(settings)
    if (why := fast_refusal(store, kind, settings, today)) is not None:
        raise Refused(why)
    try:
        season(settings)
    except ValueError as e:
        raise Refused(str(e)) from e
    settings = with_starting_volume(store, None, settings, today)
    new = plans.from_settings(plans.next_id(found), settings, name=name, open_ended=open_ended, kind=kind)
    if not found:
        # The instance's first plan: its settings are the athlete's too.
        store.save_settings(settings.model_copy(update={"hours_left": None}))
        change_plans(store, plans.add([], new), today, now, later)
        return plans.find(store.plans(), new.id)
    changed = plans.add(found, new, primary=primary)
    plans.check_room(changed, _athlete(store, changed))
    change_plans(store, changed, today, now, later)
    return plans.find(store.plans(), new.id)


def _athlete(store: Store, changed: list[Plan]) -> Settings:
    """The settings as they will be stored with ``changed``: the athlete's, with the primary plan's own fields."""
    first = plans.primary_of(changed)
    return plans.settings_of(first, store.settings()) if first is not None else store.settings()


def pause_plan(store: Store, plan_id: str, today: date, now: datetime | None = None, later=None) -> None:
    change_plans(store, plans.pause(store.plans(), plan_id, today), today, now, later)


def end_plan(store: Store, plan_id: str, today: date, now: datetime | None = None, later=None) -> None:
    change_plans(store, plans.end(store.plans(), plan_id, today), today, now, later)


def resume_plan(store: Store, plan_id: str, today: date, now: datetime | None = None, later=None) -> None:
    found = store.plans()
    plan = plans.find(found, plan_id)
    changed = plans.resume(found, plan_id)
    if not plan.open_ended and plan.last_day < today:
        raise Refused(f"{plan.label}'s last day is over. End it, and start a new plan.")
    new = restart_settings(store, plan, today, today)
    mine = store.settings_plan(found)
    if new is not None:
        changed = [plans.restarted(p, new) if p.id == plan_id else p for p in changed]
    plans.check_room(changed, _athlete(store, changed))
    change_plans(store, changed, today, now, later, settings=new if mine is not None and mine.id == plan_id else None)


def make_primary(store: Store, plan_id: str, today: date, now: datetime | None = None, later=None) -> None:
    changed = plans.make_primary(store.plans(), plan_id)
    plans.check_room(changed, _athlete(store, changed))
    change_plans(store, changed, today, now, later)


def make_secondary(store: Store, plan_id: str, today: date, now: datetime | None = None, later=None) -> None:
    changed = plans.make_secondary(store.plans(), plan_id)
    plans.check_room(changed, _athlete(store, changed))
    change_plans(store, changed, today, now, later)


def rename_plan(store: Store, plan_id: str, name: str) -> None:
    """A plan's own name: the one change an ended plan takes. Nothing is re-planned."""
    store.save_plans(plans.rename(store.plans(), plan_id, name))


def set_curve(
    store: Store, plan_id: str, curve: TrainingCurve, today: date, now: datetime | None = None, later=None
) -> None:
    """Change how fast a plan builds, for the weeks it still has to plan: its finished weeks stay as they were."""
    found = store.plans()
    plan = plans.find(found, plan_id)
    if not plan.active:
        raise Refused(f"{plan.label} is {plan.status.value}.")
    athlete = store.settings()
    sized = plans.all_settings(found, athlete)[plan_id]
    wanted = sized.model_copy(update={"training_curve": curve})
    if (why := fast_refusal(store, plan.kind, wanted, today)) is not None:
        raise Refused(why)
    kept = keep_finished_weeks(sized, wanted, today, store.schedules().keys())
    mine = store.settings_plan(found)
    if mine is not None and mine.id == plan_id:
        save_and_replan(store, athlete, kept.model_copy(update={"hours_left": None}), today, now, later)
        return
    changed = [p.model_copy(update={"own": plans.own_of(kept)}) if p.id == plan_id else p for p in found]
    change_plans(store, changed, today, now, later)
