"""Notifications: what is told, once and only while it matters, and what is never in a message. Synthetic weeks, and a
channel that keeps the messages instead of sending them."""

import html
import json
import logging
import re
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from forecasts import HEAVY_SNOW, forecast_json
from icsfile import event, ics
from signin import sign_in
from week_times import day_windows, save, windows

from tri_planner.core.secret_box import SecretBox
from tri_planner.core.settings import Location, Settings
from tri_planner.planning.calendars import CalendarSource
from tri_planner.planning.plan import week_for
from tri_planner.planning.planner import Away
from tri_planner.replanning import calendar_sync, forecast_replan, notices
from tri_planner.replanning.notices import Prefs, watching
from tri_planner.replanning.service import adapt_after_sync, solve_week, undo
from tri_planner.sending import notifications
from tri_planner.sending.notifications import Message, NotSent
from tri_planner.sources import garmin, weather
from tri_planner.storage.jobs import Job
from tri_planner.storage.store import JobRun, Store
from tri_planner.training.readiness import Level, Readiness, Signal, SignalName
from tri_planner.web.app import create_app

MONDAY = date(2027, 4, 26)
TUESDAY = MONDAY + timedelta(days=1)
NOON = datetime.combine(TUESDAY, time(12), tzinfo=UTC)
PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)
BOX = SecretBox("a-made-up-server-secret-for-tests-only-0123456789")
TOPIC, TOKEN = "madeuptopicfortests00Wxyz", "tk_madeuptokenfortests9876"
PAGE = "/settings/connections/notifications"


class Phone:
    """Keeps what is sent; ``fails`` are raised first, one a send."""

    def __init__(self):
        self.got: list[Message] = []
        self.opened: list[tuple] = []
        self.fails: list[Exception] = []

    def __call__(self, server, topic, token):
        self.opened.append((server, topic, token))
        return self

    def send(self, message):
        if self.fails:
            raise self.fails.pop(0)
        self.got.append(message)


@pytest.fixture
def phone():
    return Phone()


@pytest.fixture(scope="module")
def solved(tmp_path_factory):
    path = tmp_path_factory.mktemp("week") / "db"
    store = Store(path)
    store.save_settings(Settings(location=PLACE))
    store.mark_set_up()
    solve_week(store, week_for(store.settings(), MONDAY), MONDAY)
    store.db.execute("pragma wal_checkpoint(truncate)")
    store.close()
    return path.read_bytes()


@pytest.fixture
def store(tmp_path, solved):
    (tmp_path / "db").write_bytes(solved)
    store = Store(tmp_path / "db")
    notices.ensure_tables(store)
    return store


def turn_on(store, **chosen):
    notifications.save(store, BOX, Prefs(**{"server": "https://ntfy.example", **chosen}), TOPIC, TOKEN)


def flush(store, phone, now=NOON):
    notifications.flush(store, lambda: BOX, phone, now)


def later(store, today=TUESDAY, count=1):
    """The first sessions after ``today``."""
    ahead = [p for p in store.schedule(MONDAY).placements if p.day > (today - MONDAY).days]
    return sorted(ahead, key=lambda p: (p.day, p.start))[:count]


def change(store, sid, now=NOON, cause="sync", drop=False, **changes):
    """A re-plan the app makes on its own that changes one session."""
    with watching(store, now.date(), now, cause):
        s = store.schedule(MONDAY)
        s.placements = [
            replace(p, **changes) if p.session.id == sid else p
            for p in s.placements
            if not (drop and p.session.id == sid)
        ]
        store.save_schedule(s)


def red(store, day):
    off = (Signal(SignalName.HRV, 41.0, 60.0, 52.0, 68.0, judged=True, off=True),)
    store.save_readiness(day, "red", json.dumps(Readiness(day, Level.RED, off).as_dict()))


# The plan


def test_nothing_is_noted_or_sent_while_off(store, phone):
    p = later(store)[0]
    change(store, p.session.id, start=time(3, 0))
    flush(store, phone)
    assert notices.notices(store) == [] and phone.got == [] and phone.opened == []
    # Turning on afterwards tells nothing old.
    turn_on(store)
    flush(store, phone)
    assert phone.got == []


def test_a_re_plan_is_one_message_told_once_also_after_a_restart(store, phone, tmp_path):
    turn_on(store)
    a, b = later(store, count=2)
    with watching(store, TUESDAY, NOON, "weather"):
        s = store.schedule(MONDAY)
        s.placements = [
            replace(p, start=time(3, 15), weather_change="moved", weather_reason="Heavy snow forecast 8:00–9:00.")
            if p.session.id in (a.session.id, b.session.id)
            else p
            for p in s.placements
        ]
        store.save_schedule(s)
    flush(store, phone)
    [m] = phone.got
    assert m.title == "2 changes to your plan" and m.link is None
    assert m.text.count("Heavy snow forecast") == 1  # the same reason once
    assert f"{a.session.name} moved from tomorrow {a.start:%-H:%M} to tomorrow 3:15." in m.text
    assert m.text.endswith("Undo is on the Week page, under Changes the app made.")
    again = Store(tmp_path / "db")
    flush(again, phone, NOON + timedelta(hours=1))
    assert len(phone.got) == 1
    assert phone.opened == [("https://ntfy.example", TOPIC, TOKEN)]


def test_the_link_opens_the_week_when_the_server_knows_its_address(store, phone, monkeypatch):
    monkeypatch.setenv("TRI_PLANNER_PUBLIC_URL", "https://tri.example.com/")
    turn_on(store)
    change(store, later(store)[0].session.id, drop=True)
    flush(store, phone)
    assert phone.got[0].link == f"https://tri.example.com/week/{MONDAY}"
    assert phone.got[0].title.endswith(" dropped")
    for bad in ("tri.example.com", "https://me:pass@tri.example.com", "https://tri.example.com/app", "ftp://x"):
        assert notifications.site_address({"TRI_PLANNER_PUBLIC_URL": bad}) is None


@pytest.mark.parametrize("then", ["back", "elsewhere", "over"])
def test_what_no_longer_matters_isnt_sent(store, phone, then):
    turn_on(store)
    p = later(store)[0]
    change(store, p.session.id, start=time(3, 0))
    now = NOON
    if then == "over":
        now += timedelta(days=5)
    else:
        # The athlete's own change, outside a watched re-plan.
        s = store.schedule(MONDAY)
        start = p.start if then == "back" else time(4, 0)
        s.placements = [replace(q, start=start) if q.session.id == p.session.id else q for q in s.placements]
        store.save_schedule(s)
    flush(store, phone, now)
    assert phone.got == [] and notices.notices(store, "waiting") == []


def test_changes_at_night_wait_for_the_morning_as_one_message(store, phone):
    turn_on(store)
    p = later(store, TUESDAY + timedelta(days=1))[0]  # after the night, and not first thing in the morning
    night = datetime.combine(TUESDAY, time(23, 30), tzinfo=UTC)
    change(store, p.session.id, night, start=time(12, 5))
    flush(store, phone, night)
    change(store, p.session.id, night + timedelta(hours=3), start=time(13, 5))
    flush(store, phone, night + timedelta(hours=3))
    assert phone.got == []
    flush(store, phone, night + timedelta(hours=8))
    [m] = phone.got
    # From where it first was to where it is.
    assert f"{p.start:%-H:%M} to " in m.text and "13:05" in m.text and "12:05" not in m.text


def test_quiet_hours_are_on_the_clock_where_the_athlete_is(store, phone):
    turn_on(store)
    p = later(store, TUESDAY + timedelta(days=1))[0]
    edits = store.edits(MONDAY)
    edits.away = [Away(days=[1, 2], there=[], timezone="Asia/Tokyo")]
    store.save_edits(MONDAY, edits)
    change(store, p.session.id, start=time(12, 5))
    flush(store, phone, datetime.combine(TUESDAY, time(14), tzinfo=UTC))  # 23:00 in Tokyo
    assert phone.got == []
    flush(store, phone, datetime.combine(TUESDAY, time(22, 30), tzinfo=UTC))  # 7:30 there, quiet at home
    assert len(phone.got) == 1


def test_the_quiet_hours():
    p = Prefs(server="x")
    assert p.is_quiet(time(22)) and p.is_quiet(time(3)) and not p.is_quiet(time(7)) and not p.is_quiet(time(21, 59))
    day = Prefs(server="x", quiet_from=time(9), quiet_to=time(17))
    assert day.is_quiet(time(9)) and not day.is_quiet(time(17)) and not day.is_quiet(time(3))
    assert not Prefs(server="x", quiet=False).is_quiet(time(3))
    assert not Prefs(server="x", quiet_from=time(7)).is_quiet(time(7))


def test_low_readiness_on_a_hard_day_says_what_the_plan_did_once(store, phone):
    turn_on(store)
    hard = next(p for p in store.schedule(MONDAY).placements if p.session.endurance and p.session.hard and p.day > 0)
    today = MONDAY + timedelta(days=hard.day)
    early = datetime.combine(today, time(0, 5), tzinfo=UTC)
    turn_on(store, quiet=False)
    red(store, today)
    for _ in range(2):  # every hour's sync
        with watching(store, today, early, "sync"):
            adapt_after_sync(store, today, early)
        flush(store, phone, early)
    [m] = phone.got
    assert m.title == "Low readiness today"
    first = m.text.splitlines()[0]
    assert first.startswith("Readiness is red. ")
    assert re.search(r" became an easy |is postponed", first)
    # One message for the re-plan: the eased session isn't told again as a change.
    assert m.text.count(f"{hard.session.name} became") <= 1
    assert not re.search(r"41|HRV|heart|bpm|sleep", m.text)


def test_low_readiness_waits_out_the_session_and_respects_undo(store, phone):
    turn_on(store, quiet=False)
    hard = next(p for p in store.schedule(MONDAY).placements if p.session.endurance and p.session.hard and p.day > 0)
    today = MONDAY + timedelta(days=hard.day)
    early = datetime.combine(today, time(0, 5), tzinfo=UTC)
    red(store, today)
    with watching(store, today, early, "sync"):
        adapt_after_sync(store, today, early)
    assert [n.kind for n in notices.notices(store)] == ["moved", "readiness"]
    for c in store.edits(MONDAY).active():
        undo(store, week_for(store.settings(), MONDAY), c.key, today, early)
    flush(store, phone, early)
    assert all("became" not in m.text and "Readiness" not in m.text for m in phone.got)
    # A day without low readiness, or with its hard session over, tells nothing.
    assert notices._readiness(store, today, early + timedelta(hours=23)) is None


def test_only_the_kinds_picked(store, phone):
    turn_on(store, moved=False)
    change(store, later(store)[0].session.id, start=time(3, 0))
    assert notices.notices(store) == []
    turn_on(store)
    change(store, later(store)[0].session.id, start=time(4, 0))
    turn_on(store, moved=False)  # picked off while it waited
    flush(store, phone)
    assert phone.got == [] and notices.notices(store, "waiting") == []


def test_the_evening_re_plan_tells_what_the_forecast_moved(store, phone):
    turn_on(store)
    thursday = MONDAY + timedelta(days=3)
    evening = datetime.combine(thursday, time(18, 10), tzinfo=UTC)
    bad = {MONDAY + timedelta(days=d): HEAVY_SNOW for d in (5, 6)}
    weather.refresh(store, lambda lat, lon: forecast_json(MONDAY, bad=bad), now=evening)
    before = {p.session.id: notices._place(MONDAY, p) for p in store.schedule(MONDAY).placements}
    forecast_replan.replan_job(store, lambda: thursday, lambda: evening).run()
    after = {p.session.id: notices._place(MONDAY, p) for p in store.schedule(MONDAY).placements}
    moved = {k for k in {*before, *after} if before.get(k) != after.get(k)}
    if not moved:
        pytest.skip("the solver put nothing outdoors at the weekend")
    flush(store, phone, evening)
    [m] = phone.got
    assert "now" in m.text and "Testville" not in m.text and "10.0" not in m.text
    assert len(notices.notices(store)) == 1


def test_a_calendar_change_never_names_the_event(store, phone):
    turn_on(store)
    p = later(store)[0]
    day = datetime.combine(MONDAY + timedelta(days=p.day), time(0))
    files = [ics(), ics(event("x", day, day + timedelta(hours=23), "Secret dinner"))]
    source = CalendarSource(name="Private life", all_day=True)
    empty = ics(event("y", day - timedelta(days=60), day - timedelta(days=60, hours=-1), "Old"))
    calendar_sync.add(store, BOX, source, "https://calendar.example/abc", TUESDAY, NOON, lambda link: empty)
    calendar_sync.refresh(store, BOX, TUESDAY, NOON, lambda link: files[1])
    flush(store, phone)
    [m] = phone.got
    assert "Your calendar changed." in m.text
    assert "Secret" not in m.text and "Private" not in m.text


def test_days_off_running_on_arent_news(store, phone, monkeypatch):
    turn_on(store)
    p = later(store)[0]

    def off(store, today, now):
        s = store.schedule(MONDAY)
        s.placements = [q for q in s.placements if q.session.id != p.session.id]
        store.save_schedule(s)

    monkeypatch.setattr(notices, "extend_break", off)
    with watching(store, TUESDAY, NOON, "sync"):
        pass
    assert notices.notices(store) == []


# Sources


def runs(store, name, ok, first, count, every=timedelta(hours=1)):
    for i in range(count):
        at = first + i * every
        store.save_job_run(JobRun(name, at, at, ok=ok, error=None if ok else "GarminSyncError: secret words"))


def check(store, phone, now, jobs=None):
    jobs = jobs if jobs is not None else [Job("garmin", lambda: None, every=timedelta(hours=1))]
    notifications.job(store, lambda: BOX, phone, lambda: now, lambda: jobs).run()


def test_a_source_that_keeps_failing_is_told_once_and_once_when_it_works(store, phone):
    turn_on(store, quiet=False)
    runs(store, "garmin", False, NOON, 6)
    check(store, phone, NOON + timedelta(hours=5))
    assert phone.got == []  # five hours aren't "keeps failing"
    runs(store, "garmin", False, NOON + timedelta(hours=6), 3)
    for h in (6, 7, 8):
        check(store, phone, NOON + timedelta(hours=h))
    assert [m.title for m in phone.got] == ["Garmin sync: keeps failing"]
    assert "has failed since 12:00" in phone.got[0].text and "secret words" not in phone.got[0].text
    runs(store, "garmin", True, NOON + timedelta(hours=9), 2)
    for h in (9, 10):
        check(store, phone, NOON + timedelta(hours=h))
    assert [m.title for m in phone.got][1:] == ["Garmin sync: works again"]


def test_one_failure_a_failure_never_told_and_a_disconnected_source_say_nothing(store, phone):
    turn_on(store)
    runs(store, "garmin", False, NOON - timedelta(days=1), 1)
    check(store, phone, NOON)
    # Failing and working again, both in the quiet hours: neither is told.
    night = datetime.combine(TUESDAY, time(23), tzinfo=UTC)
    runs(store, "garmin", False, night - timedelta(hours=1), 1)
    check(store, phone, night)
    assert len(notices.notices(store, "waiting")) == 1
    runs(store, "garmin", True, night + timedelta(hours=1), 1)
    check(store, phone, night + timedelta(hours=1))
    check(store, phone, night + timedelta(hours=10))
    assert phone.got == []
    runs(store, "garmin", False, night, 9)
    off = Job("garmin", lambda: None, every=timedelta(hours=1), active=lambda: False)
    unlisted = Job("inside", lambda: None, every=timedelta(hours=1), listed=False)
    runs(store, "inside", False, night, 9)
    check(store, phone, night + timedelta(hours=10), [off, unlisted])
    assert phone.got == []


def test_a_garmin_key_about_to_expire_is_told_once(store, phone):
    turn_on(store)
    store.save_secret(garmin.KEY_NAME, "x", "abcd", TUESDAY + timedelta(days=15))
    check(store, phone, NOON, [])
    assert phone.got == []
    for days in (1, 2, 5):
        check(store, phone, NOON + timedelta(days=days), [])
    [m] = phone.got
    assert m.title == "The Garmin key expires in 14 days" and "May 12" in m.text and "abcd" not in m.text


# Sending


def test_a_failed_send_waits_longer_each_time_and_is_given_up(store, phone):
    turn_on(store, quiet=False)
    phone.fails = [NotSent("The server can't be reached.", again=True) for _ in range(20)]
    change(store, later(store, count=9)[-1].session.id, start=time(3, 0))
    tried = []
    for minute in range(0, 24 * 60, 5):
        left = len(phone.fails)
        flush(store, phone, NOON + timedelta(minutes=minute))
        if len(phone.fails) < left:
            tried.append(minute)
    assert tried == [0, 5, 35, 155]
    assert notices.notices(store, "waiting") == []
    assert notifications.last_send(store)[1] == "The server can't be reached."
    # The next one goes, and the page's error with it.
    phone.fails = []
    day = NOON + timedelta(days=1)
    change(store, later(store, day.date())[0].session.id, day, start=time(4, 0))
    flush(store, phone, day)
    assert len(phone.got) == 1 and notifications.last_send(store)[1] is None


@pytest.mark.parametrize(
    "fail",
    [NotSent("refused", again=False), NotSent("no answer", again=False, unsure=True), RuntimeError(TOPIC)],
)
def test_a_send_that_may_have_arrived_or_never_will_isnt_repeated(store, phone, fail, caplog):
    turn_on(store, quiet=False)
    phone.fails = [fail]
    change(store, later(store)[0].session.id, start=time(3, 0))
    with caplog.at_level(logging.DEBUG):
        for h in range(4):
            flush(store, phone, NOON + timedelta(hours=h))
    assert phone.got == [] and TOPIC not in caplog.text and TOPIC not in notifications.last_send(store)[1]


def test_the_app_stopping_mid_send_doesnt_send_again(store, phone):
    turn_on(store)
    change(store, later(store)[0].session.id, start=time(3, 0))
    notices._mark(store, notices.notices(store), "sending")
    flush(store, phone)
    assert phone.got == [] and [n.state for n in notices.notices(store)] == ["sent"]


def test_a_failure_in_notifications_never_reaches_the_re_plan(store, phone, monkeypatch, caplog):
    turn_on(store)
    monkeypatch.setattr(notices, "_record", lambda *a: 1 / 0)
    p = later(store)[0]
    change(store, p.session.id, start=time(3, 0))
    assert next(q for q in store.schedule(MONDAY).placements if q.session.id == p.session.id).start == time(3, 0)
    monkeypatch.setattr(notices, "_weeks", lambda *a: 1 / 0)
    change(store, p.session.id, start=time(4, 0))
    # And a re-plan's own failure comes through as it was.
    with pytest.raises(RuntimeError, match="solver"), watching(store, TUESDAY, NOON, "sync"):
        raise RuntimeError("solver")
    # A server that can't be reached doesn't fail the job either.
    phone.fails = [NotSent("no", again=True)]
    check(store, phone, NOON)


# The page


@pytest.fixture
def client(tmp_path, monkeypatch, phone):
    monkeypatch.setenv("TRI_PLANNER_SECRET_KEY", "a-made-up-server-secret-for-tests-only-0123456789")
    app = create_app(
        tmp_path / "t.db", today=lambda: TUESDAY, now=lambda: NOON, run_jobs=False, open_channel=phone
    )  # fmt: skip
    app.state.store.save_settings(Settings(timezone="UTC"))
    with TestClient(app) as c:
        yield sign_in(c)


FORM = {
    "server": "https://ntfy.example/", "topic": TOPIC, "token": TOKEN, "moved": "on", "sync": "on",
    "quiet": "on", "quiet_from": "21:30", "quiet_to": "06:00",
}  # fmt: skip


def test_turning_on_testing_and_off(client, phone):
    store = client.app.state.store
    page = client.get(PAGE)
    assert page.headers["cache-control"] == "no-store"
    offered = re.search(r'name="topic" value="([0-9a-f]{30})"', page.text).group(1)
    assert offered not in client.get(PAGE).text  # a new one each time, never stored
    assert "Off" in page.text and "anyone who knows the topic can read" in page.text
    r = client.post("/settings/notifications", data=FORM)
    assert "Notifications are on." in r.text and "Messages have no link yet" in r.text
    chosen = notices.prefs(store)
    assert chosen.server == "https://ntfy.example" and chosen.quiet_from == time(21, 30)
    assert (chosen.moved, chosen.readiness, chosen.sync) == (True, False, True)
    r = client.post("/settings/notifications/test")
    assert "Test sent." in r.text and [m.title for m in phone.got] == ["Test from Tri Planner"]
    assert "Through ntfy · moved sessions and failing syncs" in client.get("/settings/connections").text
    # Neither secret is ever shown whole, exported or in the database as it is.
    export = client.get("/settings/data/export").text
    for text in (r.text, client.get(PAGE).text, export, "\n".join(store.db.iterdump())):
        assert TOPIC not in text and TOKEN not in text
    assert "Wxyz" in r.text and "9876" in r.text and '"notices"' in export and "Wxyz" not in export
    # An empty topic and token keep the saved ones; another server doesn't get the token.
    client.post("/settings/notifications", data={**FORM, "topic": "", "token": ""})
    client.post("/settings/notifications/test")
    assert phone.opened[-1] == ("https://ntfy.example", TOPIC, TOKEN)
    r = client.post("/settings/notifications", data={**FORM, "topic": "", "token": "", "server": "http://10.0.0.9"})
    assert "it is forgotten" in html.unescape(r.text)
    client.post("/settings/notifications/test")
    assert phone.opened[-1] == ("http://10.0.0.9", TOPIC, None)
    r = client.post("/settings/notifications/off")
    assert "Notifications are off." in r.text
    assert store.saved_secret(notices.TOPIC_NAME) is None and store.saved_secret(notifications.TOKEN_NAME) is None
    assert store.state(notices.PREFS_STATE) is None and notices.notices(store) == []
    sent = len(phone.opened)
    client.post("/settings/notifications/test")
    assert len(phone.opened) == sent


@pytest.mark.parametrize(
    ("bad", "said"),
    [
        ({"server": "https://ntfy.example/my-topic"}, "The topic has a field of its own"),
        ({"server": "ntfy"}, "Give the server's address"),
        ({"server": "webcal://ntfy.example"}, "starts with https"),
        ({"topic": "with a space"}, "only letters, digits"),
        ({"topic": ""}, "Give a topic."),
        ({"token": "a b"}, "access token"),
        ({"quiet_from": "late"}, "quiet hours as times"),
    ],
)
def test_a_refused_form_comes_back_as_typed_without_the_token(client, bad, said):
    r = client.post("/settings/notifications", data={**FORM, **bad})
    text = html.unescape(r.text)
    assert r.status_code == 400 and said in text and TOKEN not in text
    assert r.headers["cache-control"] == "no-store"
    assert not notices.is_on(client.app.state.store)
    if "topic" not in bad:
        assert f'value="{TOPIC}"' in text
    assert not re.search(r'name="readiness" checked', text)


def test_a_failed_test_says_why(client, phone):
    client.post("/settings/notifications", data=FORM)
    phone.fails = [NotSent("The server refused it.", again=False)]
    r = client.post("/settings/notifications/test")
    assert "The server refused it." in r.text and "Failing" in r.text
    assert "Failing" in client.get("/settings/connections").text


def test_without_the_server_secret_it_cant_be_turned_on(client, monkeypatch):
    monkeypatch.delenv("TRI_PLANNER_SECRET_KEY")
    assert "Set TRI_PLANNER_SECRET_KEY" in client.get(PAGE).text
    r = client.post("/settings/notifications", data=FORM)
    assert r.status_code == 400 and not notices.is_on(client.app.state.store)


def test_the_athletes_own_edits_are_never_told(client, phone):
    client.post("/settings/notifications", data={**FORM, "readiness": "on"})
    client.get(f"/week/{MONDAY}")
    gone = [(*w, True) for w in day_windows(client, MONDAY, 3)]  # no time to train on Thursday
    r = save(client, MONDAY, windows(3, gone))
    assert r.status_code == 200 and client.app.state.store.edits(MONDAY).windows[3] == []
    client.post("/api/jobs/notifications/run")
    assert phone.got == [] and notices.notices(client.app.state.store) == []
