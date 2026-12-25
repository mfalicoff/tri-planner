"""The stored plans (`Store.plans`): the settings always hold the primary plan's own fields, a plan made primary
brings its fields in and the one before keeps its own, and a week keeps the plan it belongs to. Synthetic data only."""

import json
import sqlite3
from datetime import date

import pytest

from tri_planner.core.settings import Equipment, RunPlan, Settings, StartingVolume, TrainingCurve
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


def test_an_ended_plan_never_changes_and_no_save_starts_a_plan(store):
    store.save_settings(Settings())
    store.save_plans(plans.end(store.plans(), "plan-1", TODAY))
    ended, was = store.plans()[0], store.settings()
    # The athlete's own settings are saved, and change no plan.
    store.save_settings(was.model_copy(update={"strength_sessions": 1}))
    assert store.plans() == [ended] and store.settings().strength_sessions == 1
    # Nor does a save that holds another goal, or other bookkeeping of the plan (a sync measuring again, a failed
    # save put back, a week finished): the plan's own fields stay its own, in the plan and in the settings.
    volume = StartingVolume(before=date(2027, 2, 8), weeks=6, hours=5.0)
    for update in (
        {"race_name": "Next race", "race_date": date(2028, 6, 18)},
        {"goal_seconds": 7000},
        {"starting_volume": volume},
        {"finished_weeks": []},
        {"training_curve": TrainingCurve.GENTLE, "ftp_w": 250},
    ):
        store.save_settings(store.settings().model_copy(update=update))
        assert store.plans() == [ended], update
        assert plans.own_of(store.settings()) == ended.own, update
    assert store.settings().ftp_w == 250 and store.settings_plan() == ended
    # Nor does storing the plans, whatever the settings row holds (written by an older release, say).
    other = store.settings().model_copy(update={"race_name": "Written elsewhere"})
    store.db.execute("update settings set json = ? where id = 1", (other.model_dump_json(exclude={"hours_left"}),))
    store.db.commit()
    store.save_plans(plans.rename(store.plans(), "plan-1", "A name"))
    assert store.plans() == [ended.model_copy(update={"name": "A name"})]
    store.save_plans([ended])
    store.save_settings(plans.settings_of(ended, store.settings()))
    # Starting the next plan is its own step (`plan_changes.start_plan`): then the settings are the new plan's.
    after = store.settings().model_copy(update={"race_name": "Next race", "race_date": date(2028, 6, 18)})
    store.save_plans(plans.add(store.plans(), plans.from_settings("plan-2", after)))
    old, new = store.plans()
    assert old == ended and (new.id, new.status, new.primary) == ("plan-2", Status.ACTIVE, True)
    assert store.settings().race_name == "Next race" and store.settings_plan().id == "plan-2"


def _stored(path) -> tuple[list, list]:
    """The plans and the settings as the file holds them: what another start of the app would read."""
    with sqlite3.connect(path) as db:
        return db.execute("select json from plans order by position").fetchall(), db.execute(
            "select json from settings"
        ).fetchall()


@pytest.mark.parametrize("fails_in", ["_write_settings", "_write_plans", "set_state"])
def test_the_plans_and_the_settings_are_stored_together_or_not_at_all(store, monkeypatch, fails_in):
    two(store)
    before = _stored(store.path)
    were = (store.plans(), store.settings(), store.state(SETTINGS_PLAN))
    real, calls = getattr(store, fails_in), []

    def fail(*args, **kwargs):
        calls.append(args)
        if fails_in == "_write_plans":
            real(*args, **kwargs)  # written, and then the failure
        raise RuntimeError("the disk is full")

    changes = {
        # The other plan becomes the primary: the plans, then the settings that take its fields.
        "save_plans": lambda: store.save_plans(plans.make_primary(store.plans(), "plan-2")),
        # The settings with another goal: the settings, then the plan that holds their fields.
        "save_settings": lambda: store.save_settings(store.settings().model_copy(update={"race_name": "Changed"})),
        "restore_plans": lambda: store.restore_plans(plans.make_primary(were[0], "plan-2"), Settings(), "plan-2"),
    }
    for name, change in changes.items():
        monkeypatch.setattr(store, fails_in, fail)
        calls.clear()
        if (name, fails_in) in (("save_settings", "set_state"),):
            monkeypatch.setattr(store, fails_in, real)
            continue  # that operation doesn't make this write
        with pytest.raises(RuntimeError, match="the disk is full"):
            change()
        monkeypatch.setattr(store, fails_in, real)
        assert calls, name
        # Nothing of it is stored: not in this process, and not in the file.
        assert (store.plans(), store.settings(), store.state(SETTINGS_PLAN)) == were, name
        store.db.commit()
        assert _stored(store.path) == before, name


def test_a_change_undone_can_leave_no_settings_at_all(store):
    """A first plan that failed to start: the instance is as new."""
    store.save_plans(plans.add([], plans.from_settings("plan-1", Settings())))
    assert store.has_settings() and store.plans()
    store.restore_plans([], None, None)
    assert not store.has_settings() and store.plans() == [] and store.state(SETTINGS_PLAN) is None
    assert store.settings() == Settings()


def test_a_stored_week_says_whose_it_is_without_being_read_whole(store):
    store.save_settings(Settings())
    week = season(store.settings())[2]
    schedule = plan_week(store.settings(), week, None)
    store.save_schedule(schedule)
    assert store.schedule_plan(week.start) == "plan-1" == store.schedule_plan(date(2030, 1, 7))
    schedule.plan = "plan-2"
    store.save_schedule(schedule)
    assert store.schedule_plan(week.start) == "plan-2"


def test_the_lines_between_plans_are_stored_with_the_week_only_when_there_are_any(store):
    store.save_settings(Settings())
    week = season(store.settings())[2]
    schedule = plan_week(store.settings(), week, None)
    assert "plan_notes" not in json.loads(_schedule_to_json(schedule))
    schedule.plan_notes = ["Invented Ride gave up endurance ride: the week couldn't hold every plan's sessions."]
    again = _schedule_from_json(_schedule_to_json(schedule))
    assert again.plan_notes == schedule.plan_notes


def test_opening_a_store_whose_plan_and_settings_agree_writes_neither(tmp_path, monkeypatch):
    path = tmp_path / "agree.db"
    store = Store(path)
    store.save_settings(half(Settings()))
    before = _stored(path)
    store.close()

    def written(*args, **kwargs):
        raise AssertionError("opening the store wrote the plans or the settings")

    monkeypatch.setattr(Store, "_write_plans", written)
    monkeypatch.setattr(Store, "_write_settings", written)
    Store(path).close()
    assert _stored(path) == before
