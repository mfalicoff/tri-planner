"""A solved week as SQLite holds it (`store._schedule_to_json`): a week of several plans keeps what stood for each
secondary plan (`Schedule.plans_raced`), and a week of one plan is stored exactly as it was before there were several,
so nothing that compares a stored week (a draft's basis) sees a change on upgrade. Synthetic data only."""

import json
from dataclasses import asdict, replace
from datetime import date, timedelta

import pytest

from tri_planner.core.settings import Settings, TuneUpRace
from tri_planner.planning.actuals import Result, Status, WeekActuals
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Draft
from tri_planner.planning.several_plans import PlanPart, plan_weeks
from tri_planner.replanning import draft as drafts
from tri_planner.replanning.service import week_schedule
from tri_planner.storage import store as storage
from tri_planner.storage.store import Store, _schedule_from_json, _schedule_to_json

TODAY = date(2027, 1, 6)


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    one_worker(0)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "weeks.db")
    s.save_settings(Settings())
    s.mark_set_up()
    yield s
    s.close()


def _as_before(schedule) -> str:
    """The text the store wrote for a week before `Schedule.plans_raced`, `Schedule.plan_notes` and `Schedule.plan`
    existed."""
    data = asdict(replace(schedule, details=None, solved=None))
    del data["details"], data["plans_raced"]
    assert data.pop("plan_notes") == []  # a week of one plan has none
    assert data.pop("plan") == "plan-1"  # the first plan's week names no plan
    # Sessions had no day of their own then, nor a last day (`Session.day`, `Session.until`); none of a triathlon's
    # has either now.
    for session in [*(p["session"] for p in data["placements"]), *data["dropped"]]:
        assert session.pop("day") is None and session.pop("until") is None
        assert session.pop("built") is None  # nor a workout of the athlete's own (`Session.built`)
    data["week_start"] = schedule.week_start.isoformat()
    return json.dumps(data, default=storage._json_default)


def test_a_week_of_several_plans_keeps_what_stood_for_each_secondary_plan(store):
    primary = Settings()
    start = date(2027, 2, 8)
    race = TuneUpRace(id="t1", name="Park Sprint", day=start + timedelta(5), type="sprint")
    other = Settings(
        race_type="sprint", race_name="Harbour Sprint", race_date=date(2027, 5, 9), plan_start=date(2027, 2, 1)
    )
    racing = other.model_copy(update={"tune_ups": [race]})

    def parts(second: Settings) -> list[PlanPart]:
        return [
            PlanPart("plan-1", "Half Ironman", primary, next(w for w in season(primary) if w.start == start)),
            PlanPart("plan-2", "Harbour Sprint", second, next(w for w in season(second) if w.start == start)),
        ]

    first = plan_weeks(parts(other))
    done = WeekActuals(
        sessions={p.session.id: Result(Status.DONE, p.total_minutes) for p in first.placements if p.day < 3}
    )
    schedule = plan_weeks(parts(racing), last_solve=first, today=start + timedelta(3), actuals=done)
    assert schedule.plans_raced["plan-2"]["sessions"]
    store.save_schedule(schedule)
    loaded = store.schedule(start)
    assert loaded.plans_raced == json.loads(json.dumps(schedule.plans_raced))
    assert _schedule_to_json(loaded) == _schedule_to_json(schedule)
    # The next solve, from the stored week, holds the same sessions for the secondary plan.
    again = plan_weeks(parts(racing), last_solve=loaded, today=start + timedelta(3), actuals=done)
    assert again.plans_raced == loaded.plans_raced


def test_a_week_of_one_plan_is_stored_as_it_was(store):
    week = next(w for w in season(store.settings()) if w.start <= TODAY < w.start + timedelta(7))
    schedule = week_schedule(store, week, week.start)
    assert not schedule.plans_raced
    text = _schedule_to_json(schedule)
    assert "plans_raced" not in json.loads(text) and text == _as_before(schedule)
    # A row written before the change loads, and is written again as the same text.
    assert _schedule_from_json(_as_before(schedule)).plans_raced == {}
    assert _schedule_to_json(_schedule_from_json(_as_before(schedule))) == _as_before(store.schedule(week.start))


def test_a_draft_open_across_the_upgrade_is_not_solved_again(store, monkeypatch):
    week = next(w for w in season(store.settings()) if w.start <= TODAY < w.start + timedelta(7))
    schedule = week_schedule(store, week, week.start)
    # The draft as it was saved before the change: its basis is a hash of the stored week's text as written then.
    monkeypatch.setattr(drafts, "_schedule_to_json", _as_before)
    before = drafts.basis(store, week, TODAY)
    monkeypatch.undo()
    store.save_draft(week.start, Draft(), schedule, before)
    assert drafts.basis(store, week, TODAY) == before

    def solved_again(*args, **kwargs):
        raise AssertionError("the draft was solved again")

    monkeypatch.setattr(drafts, "solve", solved_again)
    draft, shown = drafts.current(store, week, TODAY)
    assert shown.placements == store.draft(week.start)[1].placements
