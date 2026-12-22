"""Ill or injured on Today, the Week page and the Season page, the calendar and the watch (synthetic data only)."""

import html
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_send_workouts import FakeIntervals, connected_store

from tri_planner import calendar_feed, service
from tri_planner import send_workouts as sw
from tri_planner.app import create_app
from tri_planner.plan import week_for
from tri_planner.store import Activity

TUESDAY = date(2027, 1, 5)
MONDAY = "2027-01-04"


@pytest.fixture
def clock():
    return {"today": TUESDAY}


@pytest.fixture
def client(tmp_path, clock):
    app = create_app(tmp_path / "test.db", today=lambda: clock["today"])
    with TestClient(app) as c:
        yield sign_in(c)


def store_of(client):
    return client.app.state.store


def ill(client, day: date = TUESDAY, back: str = "today", **more):
    return client.post("/break/start", data={"kind": "ill", "day": day.isoformat(), "back": back, **more})


def test_ill_from_today_until_back_again(client, clock):
    assert "Ill or injured?" in client.get("/today").text
    form = client.get("/today?break=start").text
    assert "I'm ill" in form and 'value="2027-01-05"' in form and "What you can't do" in form
    r = ill(client)
    assert r.status_code == 200 and r.url.path == "/today"
    assert "Off ill since January 5" in r.text and "Day 1" in r.text
    assert "Nothing is made up later, and these days don't count as missed." in html.unescape(r.text)
    assert "The plan takes you as back on Monday, January 18" in r.text
    assert "See a doctor about a fever" in r.text and "Nothing planned until you're back." in r.text
    assert "Ill or injured?" not in r.text

    clock["today"] = date(2027, 1, 8)
    page = client.get("/today").text
    assert "Day 4" in page and "was missed" not in page
    assert 'value="2027-01-08"' in client.get("/today?break=end").text
    r = client.post("/break/end", data={"day": "2027-01-08", "back": "today"})
    assert "Easing back in until January 10" in r.text and "Day 1 back" in r.text
    assert "about 70% of your usual training" in r.text
    assert "The full plan is on again from Monday, January 11" in r.text
    # Undo: still off, then undo again: it never happened.
    r = client.post("/break/undo", data={"back": "today"})
    assert "Off ill since" in r.text
    r = client.post("/break/undo", data={"back": "today"})
    assert "Off ill since" not in r.text and "Ill or injured?" in r.text


def test_from_the_week_page_with_what_came_off(client):
    page = client.get(f"/week/{MONDAY}").text
    assert f'href="/week/{MONDAY}?break=start#break"' in page
    # Only on the current week's menu.
    assert "?break=start" not in client.get("/week/2027-01-11").text
    names = {p.session.name for p in store_of(client).schedule(date(2027, 1, 4)).placements if p.day >= 1}
    r = client.post("/break/start", data={"kind": "ill", "day": "2027-01-05", "back": MONDAY})
    assert r.url.path == f"/week/{MONDAY}" and "What came off this week" in r.text
    assert "off while you&#39;re out" in r.text  # hockey on Tuesday evening
    assert all(name in r.text for name in names)
    assert "What came off this week" in client.get("/week/2027-01-11").text
    assert "Off ill since" not in client.get("/week/2027-02-22").text


def test_an_injury_names_its_sports(client):
    data = {"kind": "injured", "day": "2027-01-05", "back": "today"}
    r = client.post("/break/start", data=data)
    assert r.status_code == 400 and "Pick at least one sport the injury keeps you from." in r.text
    assert 'value="injured" checked' in r.text
    r = client.post("/break/start", data={**data, "sport_run": "1"})
    assert "Off injured since" in r.text and "Running is off. The rest of your training goes on." in r.text
    assert store_of(client).settings().breaks[0].sports == ["run"]


@pytest.mark.parametrize("back", ["today", MONDAY])
def test_a_refused_day_shows_the_form_again(client, back):
    r = ill(client, date(2027, 1, 20), back)
    assert r.status_code == 400 and "Pick today or a day in the last four weeks." in r.text
    assert 'value="2027-01-20"' in r.text and not store_of(client).settings().breaks
    assert client.post("/break/start", data={"kind": "ill", "day": "x", "back": back}).status_code == 400
    assert client.post("/break/end", data={"day": "2027-01-05", "back": back}).status_code == 400
    assert client.post("/break/undo", data={"back": back}).status_code == 400


def test_back_since_a_day_already_past_plans_nothing_on_it(client, clock):
    ill(client)
    clock["today"] = date(2027, 1, 9)
    client.post("/break/end", data={"day": "2027-01-07", "back": "today"})
    store = store_of(client)
    before = {p["session"]["id"]: p["day"] for p in store.edits(date(2027, 1, 4)).paused[0].week["placements"]}
    left = store.schedule(date(2027, 1, 4)).placements
    # Thursday's and Friday's sessions aren't pushed into the weekend.
    assert all(before[p.session.id] in (0, 5, 6) for p in left)


def test_training_while_off_suggests_saying_so(client, clock):
    ill(client)
    clock["today"] = date(2027, 1, 7)
    start = datetime(2027, 1, 6, 12, tzinfo=UTC)
    store_of(client).save_activity(Activity("garmin", "1", "run", "running", None, start, 1800))
    assert "You trained on a day off." in client.get("/today").text


def test_a_new_week_moves_the_assumed_return_on(client, clock):
    ill(client)
    clock["today"] = date(2027, 1, 11)
    assert "as back on Monday, January 25" in client.get("/today").text
    assert not store_of(client).schedule(date(2027, 1, 18)).placements


def test_settings_keep_the_break_and_the_export_has_it(client):
    ill(client)
    export = client.get("/settings/data/export").text
    assert '"breaks"' in export and "paused" in export
    store = store_of(client)
    service.save_and_replan(
        store, store.settings(), store.settings().model_copy(update={"max_hours": 13}), TUESDAY, None
    )
    assert store.settings().breaks and not [p for p in store.schedule(date(2027, 1, 4)).placements if p.day >= 1]


def test_the_season_page_says_what_the_time_off_costs(client, clock):
    store = store_of(client)
    store.save_settings(store.settings().model_copy(update={"ftp_w": 250, "run_threshold_s_per_km": 280}))
    assert "lost to your time off" not in client.get("/season").text
    ill(client)
    clock["today"] = date(2027, 1, 19)
    client.get("/today")
    client.post("/break/end", data={"day": "2027-01-19", "back": "today"})
    page = client.get("/season").text
    assert "Counts about 5% of fitness lost to your time off" in page
    assert "Off ill Jan 5 to Jan 18: training eases back in" in page


def test_the_watch_and_the_calendar_lose_what_came_off(tmp_path):
    today = date(2027, 1, 5)
    now = datetime(2027, 1, 5, 5, tzinfo=UTC)
    fake = FakeIntervals()
    try:
        store = connected_store(tmp_path)
        store.mark_set_up()
        from test_send_workouts import box

        for i in range(2):
            week = week_for(store.settings(), date(2027, 1, 4) + timedelta(weeks=i))
            service.solve_week(store, week, today, now=now)
        sw.send(store, box(), sw.connector(fake.url), today, now)
        assert sw.sent(store) and [e for e in calendar_feed.events(store, today) if e.start.date() > today]
        service.start_break(store, "ill", today, [], today, now, later=lambda *a: None)
        sw.send(store, box(), sw.connector(fake.url), today, now)
        assert not [r for r in sw.sent(store).values() if sw._on_calendar(r)]
        ahead = [e for e in calendar_feed.events(store, today) if today <= e.start.date() < date(2027, 1, 18)]
        assert not ahead
    finally:
        fake.close()
