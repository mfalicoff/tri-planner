"""Two instances for the tests of several plans, built once for a test run and copied by each test: a running plan
alone on TODAY with its weeks so far solved (``alone.db``), and the same with a second plan started beside it
(``two.db``). Only triathlon and running plans can be made, so the second plan is synthetic: a sprint triathlon's
settings under a cycling plan's name (the tests patch `plans.BUILT` to take it). Synthetic data only."""

import shutil
from datetime import date
from time import sleep

import pytest

from tri_planner.core.settings import RunPlan, Settings
from tri_planner.planning import plans, running
from tri_planner.planning.plan import keep_finished_weeks, season
from tri_planner.planning.plans import PlanKind
from tri_planner.replanning import plan_changes, service
from tri_planner.storage.store import Store

START = date(2027, 1, 18)
TODAY = date(2027, 2, 10)  # a Wednesday, in the running plan's fourth week
MONDAY = date(2027, 2, 8)
RUN_ENDS = date(2027, 4, 11)  # 12 weeks
RIDE_ENDS = date(2027, 5, 2)  # three weeks after the running plan
ATHLETE = Settings(timezone="UTC")


def half(base: Settings = ATHLETE, start: date = START, last: date = RUN_ENDS) -> Settings:
    return running.settings_for(
        base, RunPlan(template="half-marathon", long_run_day=6), start, last, name="Invented Half"
    )


def ride(base: Settings) -> Settings:
    """A "cycling" plan: a sprint triathlon's settings, from this week."""
    own = {
        "run_plan": None,
        "race_type": "sprint",
        "race_name": "Invented Ride",
        "race_date": RIDE_ENDS,
        "plan_start": MONDAY,
        "finished_weeks": [],
        "tune_ups": [],
        "training_curve": "standard",
        "goal_seconds": None,
        "starting_volume": None,
    }
    return Settings.model_validate({**base.model_dump(), **own})


def alone_at(path) -> Store:
    store = Store(path)
    plan_changes.start_plan(store, half(), START)
    for week in season(store.settings()):
        if week.start <= MONDAY:
            service.solve_week(store, week, min(week.start, TODAY))
    store.save_settings(keep_finished_weeks(store.settings(), store.settings(), TODAY, store.schedules()))
    return store


def build(tmp_path_factory, worker_id: str):
    """The two instances every test starts from: a running plan alone, on TODAY, its weeks so far solved; and the
    same with the second plan started. Built once for the run: the first test process to get here builds them and
    the others wait for it."""
    base = tmp_path_factory.getbasetemp()
    folder = (base if worker_id == "master" else base.parent) / "plans-built"
    try:
        folder.mkdir()
    except FileExistsError:
        waited = 0.0
        while not (folder / "done").exists():
            assert not (folder / "failed").exists() and waited < 900, "the instances were not built"
            sleep(0.2)
            waited += 0.2
        return folder
    mp = pytest.MonkeyPatch()
    mp.setattr(plans, "BUILT", (*plans.BUILT, PlanKind.CYCLING))
    try:
        store = alone_at(folder / "alone.db")
        store.close()
        shutil.copy(folder / "alone.db", folder / "two.db")
        store = Store(folder / "two.db")
        plan_changes.start_plan(store, ride(store.settings()), TODAY, kind=PlanKind.CYCLING)
        store.close()
        (folder / "done").touch()
    except BaseException:
        (folder / "failed").touch()
        raise
    finally:
        mp.undo()
    return folder
