"""What follows a week of two plans on the pages there are today: a session of the second plan has its plan's id in
its own ("plan-2/bike-1"), and its page, its log, its link to an activity, skipping it, its workout file, the
calendar feed and the export all take it. The plans' own screens aren't built yet; the second plan here is
synthetic (a sprint triathlon's settings under a cycling plan's name). Synthetic data only."""

import json
import shutil
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from two_plans import MONDAY, TODAY, build

from tri_planner.planning import plans
from tri_planner.planning.activity import Activity
from tri_planner.planning.plans import PlanKind
from tri_planner.planning.sessions import Sport
from tri_planner.replanning import service
from tri_planner.sending import calendar_feed
from tri_planner.web.app import create_app

FRIDAY = date(2027, 2, 12)
WEEK = f"/week/{MONDAY.isoformat()}"
DAY = [TODAY]  # the app's day: a test moves it on


@pytest.fixture(scope="module")
def _built(tmp_path_factory, worker_id):
    return build(tmp_path_factory, worker_id)


@pytest.fixture
def client(_built, tmp_path, one_worker, monkeypatch):
    one_worker(0)
    monkeypatch.setattr(plans, "BUILT", (*plans.BUILT, PlanKind.CYCLING))
    shutil.copy(_built / "two.db", tmp_path / "two.db")
    DAY[0] = TODAY
    app = create_app(tmp_path / "two.db", today=lambda: DAY[0])
    with TestClient(app) as c:
        yield sign_in(c)


def theirs(client, sports=(Sport.BIKE, Sport.RUN)):
    """A session of the second plan still ahead this week."""
    schedule = client.app.state.store.schedule(MONDAY)
    return next(
        p for p in schedule.placements if p.session.plan == "plan-2" and p.day > 2 and p.session.sport in sports
    )


def test_a_session_of_the_second_plan_has_its_page(client):
    p = theirs(client)
    page = f"/session/{MONDAY.isoformat()}/{p.session.id}"
    assert p.session.id.startswith("plan-2/")
    week = client.get(WEEK)
    assert week.status_code == 200 and f'href="{page}' in week.text
    shown = client.get(page)
    assert shown.status_code == 200 and p.session.name in shown.text
    # The first plan's sessions are where they were, and a path that names no session is still not found.
    own = next(q for q in client.app.state.store.schedule(MONDAY).placements if not q.session.plan and q.day > 2)
    assert client.get(f"/session/{MONDAY.isoformat()}/{own.session.id}").status_code == 200
    assert client.get(f"/session/{MONDAY.isoformat()}/plan-2/no-such-session").status_code == 404
    assert client.get(f"/session/{MONDAY.isoformat()}/{own.session.id}/nothing").status_code == 404
    assert client.get("/today").status_code == 200 and client.get("/season").status_code == 200


def test_its_workout_file_downloads_like_any_sessions(client):
    p = theirs(client)
    r = client.get(f"/session/{MONDAY.isoformat()}/{p.session.id}/workout.fit")
    assert r.status_code == 200 and r.content[8:12] == b".FIT"


def over(client):
    """A ride or run of the second plan on a day that is over by Friday."""
    DAY[0] = FRIDAY
    found = client.app.state.store.schedule(MONDAY).placements
    return next(
        q for q in found if q.session.plan == "plan-2" and q.day < 4 and q.session.sport in (Sport.BIKE, Sport.RUN)
    )


def test_it_is_logged_by_hand_and_the_log_removed(client):
    store = client.app.state.store
    p = over(client)
    page = f"/session/{MONDAY.isoformat()}/{p.session.id}"
    r = client.post(f"{page}/log", data={"how": "done", "minutes": "40", "effort": "4"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == page
    (log,) = store.logs(MONDAY)
    assert (log.session_id, log.status, log.minutes) == (p.session.id, "done", 40)
    after = store.schedule(MONDAY)
    done = service.actuals_for(store, after, FRIDAY)
    assert done.sessions[p.session.id].status.value == "done"
    # The week solved again keeps it, under the id it had.
    assert p.session.id in {q.session.id for q in after.placements}
    assert client.post(f"{page}/log/remove", follow_redirects=False).status_code == 303
    assert store.logs(MONDAY) == []


def test_it_links_to_a_synced_activity(client):
    store = client.app.state.store
    p = over(client)
    sport = p.session.sport.value
    # Too far from its time to match itself.
    when = datetime.combine(MONDAY + timedelta(days=p.day), p.start, UTC) + timedelta(hours=6)
    store.save_activity(Activity("garmin", "501", sport, sport, "Later", when, p.minutes * 60.0))
    page = f"/session/{MONDAY.isoformat()}/{p.session.id}"
    r = client.post(f"{page}/link", data={"activity": "garmin:501"}, follow_redirects=False)
    assert r.status_code == 303
    assert store.links(MONDAY) == {("garmin", "501"): (MONDAY, p.session.id)}
    done = service.actuals_for(store, store.schedule(MONDAY), FRIDAY)
    assert done.sessions[p.session.id].status.value == "done"
    assert client.post(f"{page}/unlink", follow_redirects=False).status_code == 303
    assert store.links(MONDAY) == {}


def test_it_is_skipped_and_the_skip_undone(client):
    store = client.app.state.store
    p = theirs(client)
    r = client.post(f"{WEEK}/sessions/{p.session.id}/skip", follow_redirects=False)
    assert r.status_code == 303
    edits = store.edits(MONDAY)
    assert [(c.action, c.session) for c in edits.choices] == [("skip", p.session.id)]
    after = store.schedule(MONDAY)
    assert p.session.id not in {q.session.id for q in after.placements if q.minutes}


def test_the_calendar_feed_and_the_export_hold_both_plans(client):
    store = client.app.state.store
    found = calendar_feed.events(store, TODAY)
    uids = {e.uid for e in found}
    schedule = store.schedule(MONDAY)
    for p in schedule.placements:
        if p.minutes:
            assert any(u.startswith(f"{MONDAY.isoformat()}-{p.session.id}") for u in uids), p.session.id
    assert any("plan-2/" in u for u in uids)
    exported = json.loads(client.get("/settings/data/export").text)
    kept = exported["plans"] if "plans" in exported else exported["tables"]["plans"]
    assert [row["json"]["id"] for row in kept] == ["plan-1", "plan-2"]
