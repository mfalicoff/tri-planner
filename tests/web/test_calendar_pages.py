"""Your calendars in the app: the connection's page, Hide and Show again on the Week page, and what is never shown.
Synthetic calendars and links only; nothing is fetched."""

import html
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from icsfile import event, ics
from signin import sign_in

from tri_planner.core.settings import ActivityTime, OtherActivity, Settings
from tri_planner.replanning import calendar_sync
from tri_planner.sources.calendar_fetch import CalendarError
from tri_planner.web.app import create_app

MONDAY = date(2027, 4, 26)
NOW = datetime(2027, 4, 26, 4, 0, tzinfo=UTC)
WEEK = f"/week/{MONDAY}"
PAGE = "/settings/connections/calendars"
LINK = "https://calendar.example/private-abc123/k3Vd"
D = datetime


class Source:
    def __init__(self):
        self.now = NOW
        self.error = None
        self.events = [
            event("d", D(2027, 4, 28, 17), D(2027, 4, 28, 19), "Dinner <b>"),
            event("h", D(2027, 4, 30, 19), D(2027, 4, 30, 21), "Hockey", "RRULE:FREQ=WEEKLY;COUNT=4"),
        ]

    def __call__(self, link):
        if self.error:
            raise CalendarError(self.error)
        return ics(*self.events)


@pytest.fixture
def source():
    return Source()


@pytest.fixture
def client(tmp_path, monkeypatch, source):
    monkeypatch.setenv("TRI_PLANNER_SECRET_KEY", "a-made-up-server-secret-for-tests-only-0123456789")
    app = create_app(
        tmp_path / "t.db", today=lambda: source.now.date(), now=lambda: source.now, run_jobs=False,
        read_calendar=source,
    )  # fmt: skip
    game = OtherActivity(id="game", name="Match", minutes=90, legs=True, times=[ActivityTime(weekday=4, start="19:30")])
    app.state.store.save_settings(Settings(timezone="UTC", activities=[game]))
    with TestClient(app) as c:
        yield sign_in(c)


def add(client, link=LINK, **more):
    data = {"link": link, "cal_name": "Personal", "cal_what": "busy", **more}
    return client.post("/settings/calendars/add", data=data)


def test_adding_changing_and_removing_a_calendar(client):
    page = client.get(PAGE).text
    assert "Add a calendar" in page and "Where to find the link" in page
    r = add(client)
    assert r.status_code == 200 and "Calendar added." in r.text and "link ends in" in r.text and "k3Vd" in r.text
    assert "private-abc123" not in r.text
    assert "Personal · planned around" in client.get("/settings/connections").text
    assert "Your calendars" in client.get("/settings/connections").text
    source = client.app.state.store.calendars()[0]
    r = client.post(
        f"/settings/calendars/{source.id}",
        data={
            "cal_name": "Mine", "cal_what": "busy", "cal_all_day": "on", "rule_0_contains": "hockey",
            "rule_0_what": "same:game", "rule_1_contains": " ", "rule_1_what": "busy",
        },
    )  # fmt: skip
    assert "Saved." in r.text and "“hockey” in the name: Match" in r.text
    saved = client.app.state.store.calendars()[0]
    assert (
        saved.name == "Mine" and saved.all_day and [(r.contains, r.same) for r in saved.rules] == [("hockey", "game")]
    )
    week = client.get(WEEK).text
    assert "Hockey" in week and "your calendar has it, so this one doesn&#39;t count" in week
    r = client.post(f"/settings/calendars/{source.id}/remove")
    assert "Calendar removed." in r.text and client.app.state.store.calendars() == []
    assert "Hockey" not in client.get(WEEK).text


def test_a_refused_calendar_keeps_what_was_typed_but_the_link(client, source):
    source.error = "The link no longer works. Copy a new one from the calendar."
    r = add(client, cal_what="activity", cal_intensity="hard", cal_legs="on")
    assert r.status_code == 400 and "Not added: The link no longer works." in r.text
    assert 'value="Personal"' in r.text and '<option value="activity" selected>' in r.text
    assert "private-abc123" not in r.text and "calendar.example" not in r.text
    assert client.app.state.store.calendars() == []
    source.error = None
    assert "Give the calendar a name" in add(client, cal_name=" ").text
    add(client)
    one = client.app.state.store.calendars()[0]
    r = client.post(f"/settings/calendars/{one.id}", data={"cal_name": "", "cal_what": "busy"})
    assert r.status_code == 400 and "Not saved: Give the calendar a name" in r.text


def test_without_a_server_secret_it_says_so(client, monkeypatch):
    monkeypatch.delenv("TRI_PLANNER_SECRET_KEY")
    r = add(client)
    assert r.status_code == 400 and "TRI_PLANNER_SECRET_KEY" in r.text
    assert client.app.state.store.calendars() == []


def test_hiding_and_showing_on_the_week_page(client):
    add(client)
    page = client.get(WEEK).text
    assert "Dinner &lt;b&gt;" in page and "Dinner <b>" not in page
    assert "hidden event" not in page
    keys = re.findall(rf'action="{WEEK}/calendar/([^/"]+)/hide"', page)
    store = client.app.state.store
    dinner = next(i.key for i in store.edits(MONDAY).calendar if i.title == "Dinner <b>")
    hockey = next(i.key for i in store.edits(MONDAY).calendar if i.title == "Hockey")
    assert {dinner, hockey} <= set(keys)
    # The phone's sheet: hide this one, or every one only for a repeating event.
    assert "Hide every one" not in client.get(f"{WEEK}?act=c:{dinner}").text.split('id="sheet"')[-1].split("Cancel")[0]
    sheet = client.get(f"{WEEK}?act=c:{hockey}").text
    assert "Hide every one of these" in sheet and "Your calendar doesn't change" in html.unescape(sheet)
    r = client.post(f"{WEEK}/calendar/{dinner}/hide")
    assert "1 hidden event" in r.text and "You hid Dinner &lt;b&gt;" in r.text and "Show again" in r.text
    r = client.post(f"{WEEK}/calendar/{hockey}/hide", data={"series": "1"})
    assert "2 hidden events" in r.text
    assert "1 hidden event" in client.get(f"/week/{MONDAY + timedelta(days=7)}").text
    r = client.post(f"{WEEK}/calendar/{hockey}/show")
    assert "1 hidden event" in r.text and "2 hidden" not in r.text
    r = client.post(f"{WEEK}/calendar/{dinner}/show")
    assert "hidden event" not in r.text
    # An unknown one changes nothing.
    r = client.post(f"{WEEK}/calendar/nothing/hide")
    assert "in your calendar any more" in r.text and store.calendar_hides() == []


def test_an_event_that_is_over_has_no_hide(client, source):
    add(client)
    store = client.app.state.store
    dinner = next(i.key for i in store.edits(MONDAY).calendar if i.title == "Dinner <b>")
    source.now = NOW + timedelta(days=3)
    assert f"/calendar/{dinner}/hide" not in client.get(WEEK).text
    r = client.post(f"{WEEK}/calendar/{dinner}/hide")
    assert "is over" in r.text and store.calendar_hides() == []


def test_nothing_is_hidden_while_a_draft_is_open(client):
    add(client)
    week = client.get(WEEK).text
    store = client.app.state.store
    for key in dict.fromkeys(re.findall(r'data-move="(s:[^"]+)"', week)):
        move = client.get(WEEK, params={"move": key}).text
        if where := re.search(r'name="where" value="([^"]+)">', move):
            break
    day = re.search(r'name="day" value="(\d)"', move).group(1)
    client.post(f"{WEEK}/draft/move", data={"key": key, "day": day, "where": where.group(1)})
    assert store.draft(MONDAY) is not None
    page = client.get(WEEK).text
    assert "Hockey" in page and f'action="{WEEK}/calendar/' not in page


def test_the_job_says_what_failed_and_no_page_or_log_holds_the_link(client, source, caplog):
    caplog.set_level(logging.DEBUG)
    add(client)
    source.error = "The calendar's server didn't answer."
    client.post(f"/settings/jobs/{calendar_sync.JOB}/run")
    page = html.unescape(client.get(PAGE).text)
    assert "Failing" in page and "didn't answer. Its last events are kept." in page and "Try now" in page
    jobs = client.get("/api/jobs")
    assert "calendars" in jobs.text and "last events are kept" in jobs.text
    everything = "".join(
        client.get(u).text for u in (PAGE, "/settings/connections", "/settings", WEEK, "/today", "/settings/export")
    )
    everything += jobs.text + caplog.text
    assert "private-abc123" not in everything and "calendar.example" not in everything
    assert "Dinner" in client.get(WEEK).text


def test_no_title_in_the_apps_own_feed(client):
    add(client)
    client.post("/settings/calendar/on")
    page = client.get("/settings/connections/calendar").text
    path = re.search(r"/cal/[\w-]+\.ics", page)
    client.post("/settings/calendar/private", data={})
    feed = client.get(path.group(0))
    assert feed.status_code == 200 and "BEGIN:VEVENT" in feed.text
    assert "Dinner" not in feed.text and "Hockey" not in feed.text


def test_without_a_calendar_the_job_is_off(client):
    jobs = client.get("/api/jobs").json()
    assert "Dinner" not in json.dumps(jobs)
    assert "Your calendars" not in client.get(WEEK).text


@pytest.mark.parametrize("where", ["/today", WEEK])
def test_a_hard_event_while_easing_back_in_is_named_with_hide_and_undo(client, source, where):
    """Named like any other activity that isn't easy, with Hide in place of Skip; a hidden one never is."""
    source.events = [
        event("t", D(2027, 4, 28, 19), D(2027, 4, 28, 21), "HOCKEY v Rovers", "RRULE:FREQ=WEEKLY;COUNT=4"),
        event("b", D(2027, 4, 28, 12), D(2027, 4, 28, 13), "Dentist"),
        event("k", D(2027, 4, 29, 19), D(2027, 4, 29, 20), "Hockey skills"),
    ]
    add(client, cal_what="activity", cal_intensity="hard")
    store = client.app.state.store
    games = lambda: [f.label for f in store.schedule(MONDAY).fixed]  # noqa: E731
    back = "today" if where == "/today" else MONDAY.isoformat()
    client.post("/break/start", data={"kind": "ill", "day": "2027-04-26", "back": back})
    assert "HOCKEY v Rovers" not in games() and "off while you&#39;re out" in client.get(WEEK).text
    source.now = NOW + timedelta(days=2)
    client.post("/break/end", data={"day": "2027-04-28", "back": back})

    page = html.unescape(client.get(where).text)
    assert "HOCKEY v Rovers tonight is hard, and you're still easing back in. Hide it, or play it easy." in page
    assert "Hide HOCKEY v Rovers on Wednesday" in page and 'action="/break/skip-activity"' not in page
    forms = re.findall(r'action="/break/hide-event">(.*?)</form>', page, re.S)
    found = next(f for f in forms if "HOCKEY v Rovers" in f)
    data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', found))
    r = client.post("/break/hide-event", data=data)
    assert r.status_code == 200 and r.url.path == where
    assert "HOCKEY v Rovers tonight" not in r.text and "Hockey skills tomorrow is hard" in r.text
    assert "HOCKEY v Rovers" not in games() and "Hockey skills" in games()
    # That day's only, and once.
    assert [h.series for h in store.calendar_hides()] == [False]
    assert client.post("/break/hide-event", data=data).status_code == 400
    assert client.post("/break/hide-event", data={"back": back}).status_code == 400
    assert "You hid HOCKEY v Rovers" in client.get(WEEK).text
    client.post(f"{WEEK}/calendar/{data['event']}/show")
    assert "HOCKEY v Rovers" in games() and "HOCKEY v Rovers tonight" in client.get(where).text
