"""The stored plans (`Store.plans`): the settings always hold the primary plan's own fields, a plan made primary
brings its fields in and the one before keeps its own, and a week keeps the plan it belongs to. Synthetic data only."""

import json
import sqlite3
from datetime import date

import pytest

from tri_planner.core.settings import Equipment, RunPlan, Settings
from tri_planner.planning import plans
from tri_planner.planning.plan import season
from tri_planner.planning.planner import plan_week
from tri_planner.planning.plans import PlanKind, Status
from tri_planner.planning.running import settings_for
from tri_planner.storage.store import SETTINGS_PLAN, Store, _schedule_from_json, _schedule_to_json

TODAY = date(2027, 2, 10)


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "plans.db")


def half(base: Settings) -> Settings:
    return settings_for(
        base, RunPlan(template="half-marathon"), date(2027, 2, 1), date(2027, 5, 9), name="Invented Half"
    )


def two(store: Store) -> list[plans.Plan]:
    """The default triathlon as a "cycling" plan, and a running plan after it."""
    store.save_settings(Settings())
    first = store.plans()[0].model_copy(update={"kind": PlanKind.CYCLING})
    second = plans.from_settings("plan-2", half(store.settings()))
    store.save_plans(plans.settle([first, second]))
    return store.plans()


def test_a_new_instance_has_no_plan_until_its_settings_are_saved(store):
    assert store.plans() == [] and store.settings_plan() is None
    store.save_settings(Settings())
    (plan,) = store.plans()
    assert (plan.id, plan.kind, plan.primary, plan.active) == ("plan-1", PlanKind.TRIATHLON, True, True)
    assert plan.own == plans.own_of(Settings())
    # The settings are stored without what is worked out from the plans.
    raw = json.loads(store.db.execute("select json from settings").fetchone()[0])
    assert "hours_left" not in raw


def test_saving_the_settings_keeps_the_primary_plan_the_same(store):
    store.save_settings(Settings())
    changed = store.settings().model_copy(update={"race_name": "Lakeside", "strength_sessions": 1})
    store.save_settings(changed)
    (plan,) = store.plans()
    assert plan.label == "Lakeside" and plans.settings_of(plan, store.settings()) == changed
    # A running plan set in the settings is a running plan.
    store.save_settings(half(store.settings()))
    assert store.plans()[0].kind is PlanKind.RUNNING and store.plans()[0].id == "plan-1"


def test_what_is_left_of_the_hours_is_never_stored(store):
    store.save_settings(Settings().model_copy(update={"hours_left": 4.0}))
    assert store.settings().hours_left is None


def test_the_settings_hold_the_primary_plans_fields_whichever_plan_that_is(store):
    first, second = two(store)
    assert store.settings().race_name == "Half Ironman" and store.state(SETTINGS_PLAN) == "plan-1"
    athlete = store.settings()
    store.save_plans(plans.make_primary(store.plans(), "plan-2"))
    now = store.settings()
    assert (now.race_name, now.race_date, now.run_plan is not None) == ("Invented Half", date(2027, 5, 9), True)
    assert store.state(SETTINGS_PLAN) == "plan-2" and store.settings_plan().id == "plan-2"
    # The athlete's part is untouched, and the plan that was first keeps its own fields.
    assert now.model_dump(exclude=set(plans.PLAN_FIELDS)) == athlete.model_dump(exclude=set(plans.PLAN_FIELDS))
    assert plans.settings_of(store.plans()[0], now) == athlete
    # A settings save now changes the running plan, not the other.
    store.save_settings(now.model_copy(update={"race_name": "Harbour Half"}))
    assert [p.label for p in store.plans()] == ["Half Ironman", "Harbour Half"]
    # And back: each plan has what it had.
    store.save_plans(plans.make_primary(store.plans(), "plan-1"))
    assert store.settings() == athlete
    assert store.plans()[1].label == "Harbour Half"


def test_the_own_fields_of_the_plan_the_settings_hold_change_with_the_settings_only(store):
    first, second = two(store)
    stale = first.model_copy(update={"own": {**first.own, "race_name": "Not this"}})
    store.save_plans([stale, second])
    assert store.plans()[0].label == "Half Ironman" and store.settings().race_name == "Half Ironman"
    # Another plan's own fields are stored as given.
    renamed = second.model_copy(update={"own": {**second.own, "race_name": "Harbour Half"}})
    store.save_plans([first, renamed])
    assert store.plans()[1].label == "Harbour Half"


def test_with_no_plan_active_the_settings_stay_the_last_primary_plans(store):
    two(store)
    found = plans.pause(store.plans(), "plan-1", TODAY)
    store.save_plans(found)
    assert store.settings().race_name == "Invented Half"
    store.save_plans(plans.pause(store.plans(), "plan-2", TODAY))
    assert plans.primary_of(store.plans()) is None
    assert store.settings().race_name == "Invented Half" and store.settings_plan().id == "plan-2"
    # Resumed alone, the first plan is the primary and the settings are its own again.
    store.save_plans(plans.resume(store.plans(), "plan-1"))
    assert store.settings().race_name == "Half Ironman" and store.settings_plan().id == "plan-1"


def test_an_ended_plan_never_changes_and_a_goal_set_after_it_is_a_new_plan(store):
    store.save_settings(Settings())
    store.save_plans(plans.end(store.plans(), "plan-1", TODAY))
    ended = store.plans()[0]
    # The athlete's own settings change no plan.
    store.save_settings(store.settings().model_copy(update={"strength_sessions": 1}))
    assert store.plans() == [ended]
    store.save_settings(store.settings().model_copy(update={"race_name": "Next race", "race_date": date(2028, 6, 18)}))
    old, new = store.plans()
    assert old == ended
    assert (new.id, new.status, new.primary, new.label) == ("plan-2", Status.ACTIVE, True, "Next race")
    assert store.settings_plan().id == "plan-2"


def test_a_change_undone_puts_the_plans_and_the_settings_back(store):
    two(store)
    was = (store.plans(), store.settings(), store.state(SETTINGS_PLAN))
    store.save_plans(plans.make_primary(store.plans(), "plan-2"))
    store.save_settings(store.settings().model_copy(update={"race_name": "Changed"}))
    store.restore_plans(*was)
    assert (store.plans(), store.settings(), store.state(SETTINGS_PLAN)) == was


def test_a_week_keeps_the_plan_it_belongs_to(store):
    store.save_settings(Settings())
    settings = store.settings()
    schedule = plan_week(settings, season(settings)[3])
    assert schedule.plan == "plan-1" and "plan" not in json.loads(_schedule_to_json(schedule))
    schedule.plan = "plan-2"
    text = _schedule_to_json(schedule)
    assert json.loads(text)["plan"] == "plan-2" and _schedule_from_json(text).plan == "plan-2"
    store.save_schedule(schedule)
    assert store.schedule(schedule.week_start).plan == "plan-2"


def test_the_plans_are_one_row_each_in_the_order_they_were_made(store, tmp_path):
    two(store)
    store.close()
    with sqlite3.connect(tmp_path / "plans.db") as db:
        rows = db.execute("select id, position, json_extract(json, '$.kind') from plans order by position").fetchall()
    assert rows == [("plan-1", 0, "cycling"), ("plan-2", 1, "running")]
    assert [p.id for p in Store(tmp_path / "plans.db").plans()] == ["plan-1", "plan-2"]


def test_equipment_is_a_setting_with_defaults():
    kit = Settings().equipment
    assert kit == Equipment()
    # What the athlete trains with, by sport: nothing is assumed owned.
    assert (kit.power_meter, kit.trainer_power, kit.fins, kit.snorkel, kit.pull_buoy, kit.paddles) == (False,) * 6
    # Settings stored before equipment existed read the defaults.
    stored = json.loads(Settings().model_dump_json())
    del stored["equipment"]
    assert Settings.model_validate(stored).equipment == kit
    with pytest.raises(ValueError):
        Equipment(paddle_sets=True)
    with pytest.raises(ValueError):
        Equipment(ftp_test="ramp")
