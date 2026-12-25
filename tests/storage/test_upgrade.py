"""An instance that upgrades sees no change: a database written by release 0.7.0 (`release_0_7_0.sql`, made by
`make_release_db.py` with that release's code) is opened by this code. Its race becomes the primary plan, and every
row it had, every week, edit, draft and finished season, is as it was. The same for an instance that ran the first
commit with stored plans before this code (`master_2f014cc.sql`, what that commit adds to the release's database,
made by `make_master_db.py` with that commit's code): its plan and its settings stay as that commit stored them.
A release from before plans writes only the settings; what it changed reaches the plan when this code opens the
database again. Synthetic data only."""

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
# What the commit before plans held their own rules adds to it.
MASTER = Path(__file__).parent / "master_2f014cc.sql"
TODAY = date(2027, 2, 10)


def _rows(path: Path) -> dict[str, list[tuple]]:
    with sqlite3.connect(path) as db:
        tables = [r[0] for r in db.execute("select name from sqlite_master where type = 'table'")]
        return {t: sorted(db.execute(f"select * from {t}").fetchall(), key=repr) for t in tables}


@pytest.fixture(params=["release 0.7.0", "the commit before"])
def released(tmp_path, request) -> Path:
    """The database of an instance that upgrades, as a file nothing newer has opened: the release's, and the same
    after the first commit with stored plans ran on it."""
    path = tmp_path / "released.db"
    with sqlite3.connect(path) as db:
        db.executescript(DUMP.read_text())
        if request.param != "release 0.7.0":
            db.executescript(MASTER.read_text())
    return path


def test_every_row_of_the_release_is_as_it_was(released):
    before = _rows(released)
    assert before["schedules"] and before["drafts"] and before["week_edits"] and before["past_seasons"]
    store = Store(released)
    store.close()
    after = _rows(released)
    assert {t: after[t] for t in before} == before
    assert set(after) - set(before) == ({"plans"} - set(before))
    # Opened and closed again, and after its pages were shown: still nothing.
    client = sign_in(TestClient(create_app(released, today=lambda: TODAY)))
    for page in ("/", "/week", "/settings", "/settings/race"):
        assert client.get(page).status_code == 200
    client.app.state.store.db.commit()
    again = _rows(released)
    planned = ("settings", "plans", "schedules", "drafts", "week_edits", "past_seasons")
    assert {t: again[t] for t in planned} == {t: after[t] for t in planned}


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


def _as_the_release_saves(path: Path, **update) -> None:
    """A save by a release from before plans were stored: it writes the settings row, and knows no plans."""
    with sqlite3.connect(path) as db:
        raw = json.loads(db.execute("select json from settings where id = 1").fetchone()[0])
        db.execute("update settings set json = ? where id = 1", (json.dumps({**raw, **update}),))


def test_a_change_made_on_the_release_after_a_downgrade_reaches_the_plan(released):
    Store(released).close()  # this code ran on it: the plan is stored
    _as_the_release_saves(released, race_name="Renamed On The Release", race_date="2027-07-18", ftp_w=222)
    store = Store(released)
    (plan,) = store.plans()
    # The plan's own fields are the settings' again as soon as the database opens, not at the next save.
    assert plan.label == "Renamed On The Release" and plan.last_day == date(2027, 7, 18)
    assert plans.settings_of(plan, store.settings()) == store.settings() and store.settings().ftp_w == 222
    assert plan.own == plans.own_of(store.settings())
    assert (plan.id, plan.priority, plan.status) == (FIRST_PLAN, plans.Priority.PRIMARY, plans.Status.ACTIVE)
    # And it is written once: opening again changes no row.
    store.close()
    before = _rows(released)
    Store(released).close()
    assert _rows(released) == before


def test_an_ended_plan_stays_as_it_ended_whatever_a_release_wrote_since(released):
    store = Store(released)
    store.save_plans(plans.end(store.plans(), FIRST_PLAN, TODAY))
    (ended,) = store.plans()
    store.close()
    _as_the_release_saves(released, race_name="Renamed On The Release", ftp_w=222)
    store = Store(released)
    # Ending is final: the plan is as it ended, the settings hold its fields again, and no plan was started.
    assert store.plans() == [ended]
    assert plans.own_of(store.settings()) == ended.own and store.settings().ftp_w == 222
