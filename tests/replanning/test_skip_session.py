"""Skip this week: any session that can still move taken out of its week from its "…", with Undo under "Changes the
app made" (`draft.skip_session`). Synthetic data on the default season."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.planning.plan import season
from tri_planner.replanning import draft as drafts
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 6)  # a Wednesday
MONDAY = date(2027, 1, 4)
WEEK = f"/week/{MONDAY.isoformat()}"


@pytest.fixture
def client(tmp_path, one_worker):
    one_worker(0)
    day = [MONDAY]
    app = create_app(tmp_path / "skip.db", today=lambda: day[0])
    with TestClient(app) as c:
        c = sign_in(c)
        c.get(WEEK)  # solved when first shown, on its Monday: Monday and Tuesday hold sessions, over by Wednesday
        day[0] = TODAY
        yield c


def _schedule(client):
    return client.app.state.store.schedule(MONDAY)


def _ahead(client):
    """A session on a day still ahead."""
    return next(p for p in _schedule(client).placements if p.day > TODAY.weekday())


def test_skip_takes_it_out_of_the_week_and_undo_puts_it_back(client):
    p = _ahead(client)
    r = client.post(f"{WEEK}/sessions/{p.session.id}/skip", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == WEEK
    schedule = _schedule(client)
    assert p.session.id not in {x.session.id for x in schedule.placements}
    assert p.session.id not in {s.id for s in schedule.dropped}
    edits = client.app.state.store.edits(MONDAY)
    assert [(c.action, c.session) for c in edits.choices] == [("skip", p.session.id)]
    page = client.get(WEEK).text
    assert f"You skipped {p.session.name} this week" in page
    client.post(f"{WEEK}/choices/0/undo")
    assert p.session.id in {x.session.id for x in _schedule(client).placements}
    assert not client.app.state.store.edits(MONDAY).choices


def test_skip_lifts_the_sessions_keep_and_undo_brings_it_back(client):
    from tri_planner.planning.planner import Keep

    store = client.app.state.store
    p = _ahead(client)
    edits = store.edits(MONDAY)
    edits.keep_session(Keep.of(p))
    store.save_edits(MONDAY, edits)
    client.post(f"{WEEK}/sessions/{p.session.id}/skip")
    assert store.edits(MONDAY).kept(p.session.id) is None
    client.post(f"{WEEK}/choices/0/undo")
    assert store.edits(MONDAY).kept(p.session.id) == Keep.of(p)


def test_a_session_on_a_day_that_is_over_cant_be_skipped(client):
    p = next(p for p in _schedule(client).placements if p.day < TODAY.weekday())
    r = client.post(f"{WEEK}/sessions/{p.session.id}/skip", follow_redirects=False)
    assert "can&#39;t be skipped" in r.text or "can't be skipped" in r.text
    assert not client.app.state.store.edits(MONDAY).choices


def test_the_menu_and_the_phone_sheet_offer_it_only_where_it_can_go(client):
    page = client.get(WEEK).text
    ahead = _ahead(client)
    over = next(p for p in _schedule(client).placements if p.day < TODAY.weekday())
    assert f'action="{WEEK}/sessions/{ahead.session.id}/skip"' in page
    assert f'action="{WEEK}/sessions/{over.session.id}/skip"' not in page
    sheet = client.get(f"{WEEK}?act=s:{ahead.session.id}").text
    assert "Skip it this week" in sheet and "The week loses" in sheet


def test_not_while_a_draft_is_open(client):
    store = client.app.state.store
    week = next(w for w in season(store.settings()) if w.start == MONDAY)
    p, t = _plain_move(store, week)
    drafts.move(store, week, TODAY, f"s:{p.session.id}", t.day, t.window.name, t.slots[0].position)
    other = next(x for x in _schedule(client).placements if x.day > TODAY.weekday() and x.session.id != p.session.id)
    client.post(f"{WEEK}/sessions/{other.session.id}/skip")
    assert not store.edits(MONDAY).choices
    assert "Skip it this week" not in client.get(f"{WEEK}?act=s:{other.session.id}").text


def _plain_move(store, week):
    schedule = store.schedule(week.start)
    for p in schedule.placements:
        if p.day <= TODAY.weekday() or p.legs:
            continue
        _, found = drafts.target_list(store, week, TODAY, f"s:{p.session.id}")
        t = next((t for t in found if t.ok and t.day != p.day), None)
        if t is not None:
            return p, t
    raise AssertionError("no session with a move")
