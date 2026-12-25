"""An instance that upgrades sees no change: a database written by release 0.7.0 (`release_0_7_0.sql`, made by
`make_release_db.py` with that release's code) is opened by this code. Its race becomes the primary plan, and every
row it had, every week, edit, draft and finished season, is as it was. Synthetic data only."""

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning import plans, several_plans
from tri_planner.planning.plan import is_past, season
from tri_planner.planning.sessions import FIRST_PLAN
from tri_planner.replanning import draft as drafts
from tri_planner.replanning import service
from tri_planner.storage.store import Store, _schedule_to_json
from tri_planner.web.app import create_app

DUMP = Path(__file__).parent / "release_0_7_0.sql"
TODAY = date(2027, 2, 10)


def _rows(path: Path) -> dict[str, list[tuple]]:
    with sqlite3.connect(path) as db:
        tables = [r[0] for r in db.execute("select name from sqlite_master where type = 'table'")]
        return {t: sorted(db.execute(f"select * from {t}").fetchall(), key=repr) for t in tables}


@pytest.fixture
def released(tmp_path) -> Path:
    """The release's database, as a file nothing newer has opened."""
    path = tmp_path / "released.db"
    with sqlite3.connect(path) as db:
        db.executescript(DUMP.read_text())
    return path


def test_every_row_of_the_release_is_as_it_was(released):
    before = _rows(released)
    assert before["schedules"] and before["drafts"] and before["week_edits"] and before["past_seasons"]
    store = Store(released)
    store.close()
    after = _rows(released)
    assert {t: after[t] for t in before} == before
    assert set(after) - set(before) == {"plans"}


def test_the_race_is_the_primary_plan(released):
    stored = Settings.model_validate_json(_rows(released)["settings"][0][1])
    store = Store(released)
    (plan,) = store.plans()
    assert (plan.id, plan.kind, plan.priority, plan.status) == (
        FIRST_PLAN,
        plans.PlanKind.TRIATHLON,
        plans.Priority.PRIMARY,
        plans.Status.ACTIVE,
    )
    assert plan.label == "Lakeside 70.3" and plan.end == date(2027, 6, 20) and plan.start == date(2027, 1, 18)
    assert plan.curve.value == "standard"
    # The settings read the same, and the plan gives the same settings its solve reads.
    assert store.settings() == stored
    assert plans.settings_of(plan, store.settings()) == stored
    assert (
        stored.finished_weeks and plan.own["finished_weeks"] == json.loads(stored.model_dump_json())["finished_weeks"]
    )
    # Opening it again changes nothing more.
    store.close()
    assert Store(released).plans() == [plan]


def test_the_weeks_and_the_finished_season_are_read_as_before(released):
    raw = {r[0]: r[1] for r in _rows(released)["schedules"]}
    store = Store(released)
    assert {m.isoformat(): _schedule_to_json(s) for m, s in store.schedules().items()} == raw
    assert all(s.plan == FIRST_PLAN for s in store.schedules().values())
    weeks = season(store.settings())
    assert [w.start for w in service.all_weeks(store)] == [w.start for w in weeks]
    # Showing a stored week solves nothing.
    for week in weeks[:5]:
        assert _schedule_to_json(service.week_schedule(store, week, TODAY)) == raw[week.start.isoformat()]
    # The finished season is still found by its weeks.
    (past,) = store.past_seasons()
    old = season(past)[-1]
    found = service.season_with(store, old.start)
    assert found is not None and found[0].race_name == "Harbour Olympic"
    assert store.schedule(old.start) is not None


def test_a_week_is_solved_as_one_plan_exactly_as_before(released, monkeypatch, one_worker):
    one_worker(0)
    store = Store(released)
    settings = store.settings()
    calls = []
    real = several_plans.plan_week

    def spy(given, week, edits, **solve):
        calls.append((given, week, solve.get("several")))
        return real(given, week, edits, **solve)

    monkeypatch.setattr(several_plans, "plan_week", spy)
    for week in [w for w in season(settings) if not is_past(w, TODAY) and store.schedule(w.start) is not None]:
        again = service.plan(store, week, TODAY)
        # The planner gets the stored settings and the season's week, and no other plan.
        assert calls[-1] == (settings, week, None)
        text = json.loads(_schedule_to_json(again))
        assert "plan" not in text and "plans_raced" not in text
        was = store.schedule(week.start)
        assert {p.session.id for p in again.placements} | {s.id for s in again.dropped} == {
            p.session.id for p in was.placements
        } | {s.id for s in was.dropped}
    assert calls


def test_the_open_draft_is_not_solved_again(released, monkeypatch):
    store = Store(released)
    week = next(w for w in season(store.settings()) if w.start <= TODAY < w.start + timedelta(7))
    draft, schedule, basis = store.draft(week.start)
    assert draft.moves and schedule is not None
    # The basis the release wrote is still the week's: its settings, its edits and its stored text hash the same.
    assert drafts.basis(store, week, TODAY) == basis

    def solved_again(*args, **kwargs):
        raise AssertionError("the draft was solved again")

    monkeypatch.setattr(drafts, "solve", solved_again)
    found = drafts.current(store, week, TODAY)
    assert found is not None and found[1].placements == schedule.placements
    # The week with an applied draft and a blocked morning keeps both.
    edits = store.edits(week.start + timedelta(7))
    assert edits.applied and edits.blocked and edits.keep


def test_the_pages_open_on_the_upgraded_instance(released, monkeypatch):
    client = sign_in(TestClient(create_app(released, today=lambda: TODAY)))
    with monkeypatch.context() as m:
        # Today, the stored weeks and Settings solve nothing: they show what the release stored.
        m.setattr(service, "solve_week", lambda *a, **k: pytest.fail("a page solved a week"))
        for page in ("/", "/week", "/week?start=2027-02-15", "/week?start=2027-01-18", "/settings"):
            assert client.get(page).status_code == 200, page
    # Season plans the weeks never opened yet, as it did before the upgrade.
    assert "Lakeside 70.3" in client.get("/season").text
    assert "Harbour Olympic" in client.get("/season?race=2026-09-13").text
    assert len(client.app.state.store.plans()) == 1


def test_a_settings_save_after_the_upgrade_keeps_the_plan_and_the_settings_the_same(released):
    store = Store(released)
    settings = store.settings().model_copy(update={"race_name": "Lakeside Half", "goal_seconds": 6 * 3600})
    store.save_settings(settings)
    (plan,) = store.plans()
    assert plan.label == "Lakeside Half" and plan.own["goal_seconds"] == 6 * 3600
    assert store.settings() == settings and plans.settings_of(plan, settings) == settings
