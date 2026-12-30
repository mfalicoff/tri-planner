"""Changes to the athlete's plans, each stored and re-planned as one step (`service.change_plans`): the plans, the
weeks and the drafts change together, or nothing does (`service.NotApplied`), and a change the rules don't take is
refused with the reason (`plans.Refused`). The rules themselves are `planning/plans.py`'s.

- **Start a plan** (`start_plan`): from the settings that describe it (a triathlon's, or a running plan's from
  `running.settings_for`). Refused when its sport is planned already (`plans.refusal`), when the athlete's weekly
  hours leave it under half of what it needs beside the plans before it (`plans.check_room`), and when it asks for
  the Fast training curve without `FAST_HISTORY_WEEKS` of synced history in its sport or on a plan that doesn't
  offer it (`fast_refusal`). It starts from the athlete's recent training, measured then. The first plan's settings
  are stored with it or not at all.
- **Pause** (`pause_plan`): its sessions come off the days from today; what was done, and the days before, stay.
- **Resume** (`resume_plan`): its weeks start over from today, counted back from its day again, from the athlete's
  recent training; the weeks it planned before stay readable, and what it had before the day it was paused stays
  in its weeks under the ids it had (`plans.in_week`). When too few weeks are left for a plan of its type it goes on
  as it was planned.
- **End** (`end_plan`): final. The plan keeps what it planned and gives its sport back. Nothing changes it after,
  and nothing starts a plan in its place as a side effect: no settings save, sync or edit.
- **The next plan after an ended one** (`starts_next`, `next_settings`, `start_next`): the athlete's own step.
  Until the plans have their screens it is Settings, Race saved with another race, day, distance, goal or start
  date while the plan it shows has ended: a new plan from today, as setting the next race after a race always was.
  A save that changes something else of the ended plan alone is refused, saying so (`not_kept`). (A race that is
  over but whose plan wasn't ended is as before: the same plan takes the next race, `service.next_season`.)
- **Which comes first** (`make_primary`, `make_secondary`): a week already solved keeps its own plan, so no session
  changes its id; only which plan gives way does.
- **The training curve** (`set_curve`) and **the name** (`rename_plan`).

Each of these that can change a plan's size checks that every plan still has room (`plans.check_room`). Only
`start_next` is called by a page (Settings); the plans list and Add a plan wait for their designs.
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
# What a plan is for, and when it starts: Settings saved with one of these changed, while the plan it shows has
# ended, starts the next plan (`starts_next`).
NEXT_FIELDS = ("race_name", "race_date", "race_type", "run_plan", "custom_legs_km", "goal_seconds", "plan_start")
# A plan's own fields the app keeps itself: no form sets them.
KEPT_BY_THE_APP = ("finished_weeks", "run_resumes", "priorities", "post_race", "starting_volume")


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
        # The instance's first plan: its settings are the athlete's too, stored with it or not at all.
        mine = settings.model_copy(update={"hours_left": None})
        change_plans(store, plans.add([], new), today, now, later, settings=mine)
        return plans.find(store.plans(), new.id)
    changed = plans.add(found, new, primary=primary)
    plans.check_room(changed, _athlete(store, changed))
    change_plans(store, changed, today, now, later)
    return plans.find(store.plans(), new.id)


def starts_next(store: Store, old: Settings, new: Settings) -> bool:
    """Whether saving Settings as ``new`` starts the athlete's next plan: the plan the settings show has ended, and
    the form says what the next one is for (another race, day, distance or goal). An ended plan never changes, and
    no other save starts a plan: this is the athlete setting up what comes next, as after a race
    (`start_next`)."""
    mine = store.settings_plan()
    if mine is None or mine.status is not plans.Status.ENDED:
        return False
    return any(getattr(old, name) != getattr(new, name) for name in NEXT_FIELDS)


def not_kept(store: Store, old: Settings, new: Settings) -> str | None:
    """Why Settings can't be saved as ``new``, or None: the plan they show has ended, and the save changes something
    of that plan alone (its races on the way, its course, how it builds) without saying what comes next
    (`starts_next`). An ended plan never changes, so the athlete is told instead of the change being dropped."""
    mine = store.settings_plan()
    if mine is None or mine.status is not plans.Status.ENDED or starts_next(store, old, new):
        return None
    own = [n for n in plans.PLAN_FIELDS if n not in NEXT_FIELDS and n not in KEPT_BY_THE_APP]
    if all(getattr(old, name) == getattr(new, name) for name in own):
        return None
    return (
        f"{mine.label} has ended, so this change to it can't be saved. To plan what comes next, change the race, "
        "its day, its distance, your goal or the start date: that starts a new plan, and what you set here goes "
        "with it."
    )


def next_settings(old: Settings, new: Settings, today: date) -> Settings:
    """The settings of the plan that follows an ended one, from Settings as the athlete saved them: it starts today
    (or on the start date the athlete set, if later), with no finished weeks, no recovery after a race and no
    starting figure of the plan before (`start_plan` measures again), and without the last race's course unless
    the athlete set one (as `service.next_season` does)."""
    start = new.plan_start if new.plan_start != old.plan_start and new.plan_start > today else today
    update: dict = {
        "plan_start": start,
        "finished_weeks": [],
        "run_resumes": [],
        "priorities": [],
        "post_race": None,
        "starting_volume": None,
    }
    if new.starting_hours_override == old.starting_hours_override:
        update["starting_hours_override"] = None
    if new.tune_ups:
        update["tune_ups"] = [r for r in new.tune_ups if r.day >= start]
    if new.course == old.course:
        update["course"] = None  # the last race's hills and weather
    return new.model_copy(update=update)


def start_next(store: Store, settings: Settings, today: date, now: datetime | None = None, later=None) -> Plan:
    """Start the plan that follows the ended one the settings show (`starts_next`), from ``settings``
    (`next_settings`): a new plan, the primary one, planned as any plan is started (`start_plan`). The athlete's
    part of ``settings`` is stored with it."""
    old = store.settings()
    mine = store.settings_plan()
    store.save_settings(settings)  # the athlete's part: an ended plan's own fields stay
    try:
        return start_plan(store, settings, today, now, later, open_ended=bool(mine and mine.open_ended))
    except Exception:
        store.save_settings(old)
        raise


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
        changed = [plans.restarted(p, new, plan.paused_on) if p.id == plan_id else p for p in changed]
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
    plans.check_room(changed, athlete)
    change_plans(store, changed, today, now, later)
