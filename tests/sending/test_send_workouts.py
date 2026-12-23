"""Sending workouts to the watch through intervals.icu, against a fake intervals.icu HTTP server. Never a real
account or key: the key here is made up. All data is synthetic."""

import base64
import io
import json
import logging
import threading
import zipfile
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fitdecode
import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.secret_box import SecretBox
from tri_planner.core.settings import Direction, Settings
from tri_planner.planning.plan import week_for
from tri_planner.planning.planner import Keep
from tri_planner.planning.sessions import Sport, monday_of
from tri_planner.planning.week_types import Leg
from tri_planner.replanning.service import after_week_edit, week_schedule
from tri_planner.sending import send_workouts as sw
from tri_planner.sources import health_import
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app

SERVER_SECRET = "a-made-up-server-secret-for-tests-only-0123456789"
KEY = "madeUpIntervalsKey1234"
TODAY = date(2027, 1, 6)  # a Wednesday in the default plan
NOW = datetime(2027, 1, 6, 6, 0, tzinfo=UTC)


class FakeIntervals:
    """intervals.icu's events endpoints, in memory, behind basic auth with the user API_KEY."""

    def __init__(self, key: str = KEY) -> None:
        self.key = key
        self.events: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.status: int | None = None  # answer every call with this status instead
        # Answer some calls with an error status: (method, body) -> status, or None to handle the call.
        self.refuse: Callable[[str, dict | None], int | None] | None = None
        self._next = 1000
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # keep test output quiet
                pass

            def _reply(self, status: int, body: object = None) -> None:
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self) -> None:
                fake.calls.append((self.command, self.path))
                expected = "Basic " + base64.b64encode(f"API_KEY:{fake.key}".encode()).decode()
                if self.headers.get("Authorization") != expected:
                    return self._reply(403, {"error": "Access denied"})
                if fake.status:
                    return self._reply(fake.status, {"error": "nope"})
                base = "/api/v1/athlete/0/events"
                path = self.path.split("?")[0]
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                if fake.refuse and (status := fake.refuse(self.command, body)):
                    return self._reply(status, {"error": "nope"})
                if self.command == "POST" and path == base:
                    fake._next += 1
                    event_id = str(fake._next)
                    fake.events[event_id] = body
                    return self._reply(200, {**body, "id": int(event_id)})
                event_id = path.removeprefix(base + "/")
                if event_id not in fake.events:
                    return self._reply(404, {"error": "Not found"})
                if self.command == "PUT":
                    fake.events[event_id] = body
                    return self._reply(200, {**body, "id": int(event_id)})
                if self.command == "DELETE":
                    del fake.events[event_id]
                    return self._reply(200, {})
                return self._reply(405)

            do_POST = do_PUT = do_DELETE = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def writes(self) -> list[tuple[str, str]]:
        return list(self.calls)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake():
    server = FakeIntervals()
    yield server
    server.close()


def box() -> SecretBox:
    return SecretBox(SERVER_SECRET)


def new_store(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    health_import.ensure_tables(store)  # body weight for fuelling
    sw.ensure_tables(store)
    return store


def connected_store(tmp_path, key: str = KEY) -> Store:
    store = new_store(tmp_path)
    sw.save(store, box(), sw.INTERVALS, key)
    return store


def send(store, fake, today=TODAY, now=NOW, only=None):
    return sw.send(store, box(), sw.connector(fake.url), today, now, only)


def window(store, today=TODAY) -> list[tuple[date, object]]:
    """Swim, bike and run placements in the next 7 days, with their day."""
    out = []
    settings = store.settings()
    for monday in {monday_of(today), monday_of(today + timedelta(days=6))}:
        week = week_for(settings, monday)
        for p in week_schedule(store, week, today).placements:
            day = week.start + timedelta(days=p.day)
            if today <= day <= today + timedelta(days=6) and p.session.sport is not Sport.STRENGTH:
                out.append((day, p))
    return out


def expected_events(store, today=TODAY) -> int:
    return sum(2 if p.session.sport is Sport.BRICK else 1 for _, p in window(store, today))


def test_without_a_key_nothing_is_sent(tmp_path, fake):
    store = new_store(tmp_path)
    assert send(store, fake) == sw.SendResult(connected=False)
    assert fake.calls == [] and sw.method(store) == sw.FIT_ONLY
    # FIT files only, with a key saved earlier, sends nothing either.
    sw.save(store, box(), sw.INTERVALS, KEY)
    sw.save(store, box(), sw.FIT_ONLY, "")
    assert send(store, fake) == sw.SendResult(connected=False) and fake.calls == []


def test_the_next_7_days_are_sent_once_and_left_alone_when_nothing_changed(tmp_path, fake):
    store = connected_store(tmp_path)
    result = send(store, fake)
    n = expected_events(store)
    assert n > 0 and result.created == n and len(fake.events) == n
    for e in fake.events.values():
        assert e["category"] == "WORKOUT" and e["type"] in ("Ride", "Run", "Swim")
        assert e["description"].strip() and e["moving_time"] > 0
        day = date.fromisoformat(e["start_date_local"][:10])
        assert TODAY <= day <= TODAY + timedelta(days=6)
    # Strength is never sent.
    assert not any("Strength" in e["name"] for e in fake.events.values())
    # Each event starts at its session's start time.
    for day, p in window(store):
        assert any(e["start_date_local"] == f"{day.isoformat()}T{p.start.isoformat()}" for e in fake.events.values())
    calls = len(fake.calls)
    again = send(store, fake, now=NOW + timedelta(hours=1))
    assert again.created == again.updated == again.removed == 0 and again.unchanged == n
    assert len(fake.calls) == calls
    last = json.loads(store.state(sw.LAST_SEND_STATE))
    assert last["workouts"] == last["sent"] == n and last["first"] == TODAY.isoformat() and last["error"] is None
    assert last_send_text(store) == f"Last send today 7:00: {n} workouts for Jan 6–12"
    mark = sw.markers(store, TODAY)
    assert all(mark(day, p).long == "On watch" for day, p in window(store))


def test_a_moved_session_is_updated_and_a_dropped_one_removed(tmp_path, fake, one_worker):
    one_worker()
    store = connected_store(tmp_path)
    send(store, fake)
    settings = store.settings()
    week = week_for(settings, monday_of(TODAY))
    schedule = week_schedule(store, week, TODAY)
    ahead = [p for p in schedule.placements if p.day > TODAY.weekday() and p.session.sport in (Sport.BIKE, Sport.RUN)]
    # Keep a session in another free window later in the week: the first the re-plan keeps it in, indoors or out as
    # it is (a window on a day that already has a run or a ride, for one, can't take it, whichever equally good week
    # the solver picked).
    usual = store.edits(week.start).model_copy(deep=True)
    moved = other = None
    for p in ahead:
        free = [
            (d, w)
            for d in range(6, TODAY.weekday(), -1)
            for w in settings.windows(d)
            if (d, w.name) != (p.day, p.window) and w.minutes >= p.minutes and not schedule.in_window(d, w)
        ]
        for d, w in free:
            edits = usual.model_copy(deep=True)
            edits.keep_session(Keep(session=p.session.id, weekday=d, window=w.name, start=w.start, indoor=p.indoor))
            store.save_edits(week.start, edits)
            after_week_edit(store, week, TODAY)
            if next(q for q in store.schedule(week.start).placements if q.session.id == p.session.id).day == d:
                moved, other = p, (d, w)
                break
        if other is not None:
            break
    assert other is not None, "some free window later in the week keeps one of them"
    event_id = sw.sent(store)[sw.key_of(week.start, moved.session.id)].event_id
    result = send(store, fake, now=NOW + timedelta(hours=2))
    assert result.updated >= 1
    assert fake.events[event_id]["start_date_local"].startswith((week.start + timedelta(days=other[0])).isoformat())
    row = sw.sent(store)[sw.key_of(week.start, moved.session.id)]
    assert row.event_id == event_id and row.updated_at == NOW + timedelta(hours=2) and row.sent_at == NOW

    # A session that leaves the plan (here: its row says it was sent, but the plan has no such session) is removed.
    ghost = sw.Sent(
        f"{week.start.isoformat()}/run-99", week.start, "run-99", "", TODAY, event_id, "x", NOW, None, None, None
    )
    sw.save_sent(store, ghost)
    result = send(store, fake, now=NOW + timedelta(hours=3))
    assert result.removed == 1 and event_id not in fake.events
    assert ghost.key not in sw.sent(store)


def test_a_workout_deleted_on_intervals_is_sent_again(tmp_path, fake):
    store = connected_store(tmp_path)
    send(store, fake)
    key, row = next(iter(sw.sent(store).items()))
    del fake.events[row.event_id]
    # Make it look changed, so it is sent again.
    sw.save_sent(store, sw._replace(row, fingerprint="old"))
    send(store, fake, now=NOW + timedelta(hours=1))
    assert sw.sent(store)[key].event_id != row.event_id and sw.sent(store)[key].event_id in fake.events


def test_a_refused_key_fails_the_send_and_marks_the_sessions(tmp_path, fake):
    store = connected_store(tmp_path, key="aWrongMadeUpKey9999")
    with pytest.raises(sw.StopSending, match="refused the API key"):
        send(store, fake)
    rows = sw.sent(store)
    assert rows and all(r.error and r.event_id is None for r in rows.values())
    assert len(fake.calls) == 1  # stops at the first refusal
    week = week_for(store.settings(), monday_of(TODAY))
    day, p = window(store)[0]
    card = sw.session_card(store, monday_of(day), p, TODAY, NOW + timedelta(hours=1), False)
    assert card.state == "failed" and card.title == "Couldn't send to your watch"
    assert card.text.startswith("intervals.icu refused the API key (today 6:00). Check the key in Settings")
    marker = sw.markers(store, TODAY)(day, p)
    assert (marker.css, marker.short, marker.long) == ("failed", "Failed", "Not sent: failed")
    assert week is not None


def last_send_text(store, now=NOW + timedelta(hours=1)) -> str | None:
    return sw.settings_view(store, now).last_send


def test_a_refused_key_says_the_send_failed_and_nothing_shows_as_sent(tmp_path, fake):
    store = connected_store(tmp_path, key="aWrongMadeUpKey9999")
    with pytest.raises(sw.StopSending):
        send(store, fake)
    last = json.loads(store.state(sw.LAST_SEND_STATE))
    assert last["sent"] == 0 and last["workouts"] == expected_events(store)
    assert last_send_text(store) == "Send failed today 6:00: intervals.icu refused the API key"
    # Today, the week and the session details read the same rows: no session shows as on the watch.
    mark = sw.markers(store, TODAY)
    for day, p in window(store):
        assert mark(day, p).long == "Not sent: failed"
        assert sw.session_card(store, monday_of(day), p, TODAY, NOW, False).state == "failed"


def test_a_partial_failure_counts_only_what_intervals_accepted(tmp_path, fake):
    store = connected_store(tmp_path)
    day, ride = a_ride(store)
    fake.refuse = lambda verb, body: (
        400
        if verb == "POST" and body["type"] == "Ride" and body["start_date_local"].startswith(day.isoformat())
        else None
    )
    with pytest.raises(sw.SendError, match=r"turned the workout down \(400\)"):
        send(store, fake)
    n = expected_events(store)
    assert len(fake.events) == n - 1
    assert last_send_text(store) == (
        f"Last send today 6:00: {n - 1} of {n} workouts for Jan 6–12 sent; intervals.icu turned the workout down (400)"
    )
    mark = sw.markers(store, TODAY)
    for d, p in window(store):
        refused = (d, p.session.id) == (day, ride.session.id)
        assert mark(d, p).long == ("Not sent: failed" if refused else "On watch")
        state = sw.session_card(store, monday_of(d), p, TODAY, NOW, False).state
        assert state == ("failed" if refused else "sent")
    # The next send sends the refused one and the count is whole again.
    fake.refuse = None
    send(store, fake, now=NOW + timedelta(hours=1))
    assert len(fake.events) == n
    assert last_send_text(store, NOW + timedelta(hours=2)) == f"Last send today 7:00: {n} workouts for Jan 6–12"
    assert sw.markers(store, TODAY)(day, ride).long == "On watch"


def test_a_key_refused_during_a_send_keeps_what_was_sent_before(tmp_path, fake):
    store = connected_store(tmp_path)
    posts: list[str] = []

    def refuse(verb, body):
        posts.append(verb)
        return 401 if len(posts) > 3 else None

    fake.refuse = refuse
    with pytest.raises(sw.StopSending):
        send(store, fake)
    n = expected_events(store)
    assert len(fake.events) == 3 and len(fake.calls) == 4  # nothing more is tried after the refusal
    assert last_send_text(store) == (
        f"Last send today 6:00: 3 of {n} workouts for Jan 6–12 sent; intervals.icu refused the API key"
    )
    mark = sw.markers(store, TODAY)
    states = [mark(d, p).long for d, p in window(store)]
    assert states.count("On watch") == 3 and states.count("Not sent: failed") == len(states) - 3


def test_a_brick_is_on_the_watch_only_once_both_parts_are(tmp_path, fake):
    store = connected_store(tmp_path)
    day, ride = a_ride(store)
    brick = replace(ride, session=replace(ride.session, sport=Sport.BRICK))
    monday, sid = monday_of(day), ride.session.id
    bike = sw.Sent(sw.key_of(monday, sid, "bike"), monday, sid, "bike", day, "1", "x", NOW, None, None, None)
    sw.save_sent(store, bike)
    assert sw.markers(store, TODAY)(day, brick).long == "Not sent yet"
    assert sw.session_card(store, monday, brick, TODAY, NOW, False).state == "pending"
    sw.save_sent(store, replace(bike, key=sw.key_of(monday, sid, "run"), part="run", event_id="2"))
    assert sw.markers(store, TODAY)(day, brick).long == "On watch"
    assert sw.session_card(store, monday, brick, TODAY, NOW, False).state == "sent"


@pytest.mark.parametrize(
    ("status", "words"),
    [(429, "asked to slow down"), (503, r"not answering properly \(503\)"), (400, r"turned the workout down \(400\)")],
)
def test_other_failures_are_worded_for_the_athlete(tmp_path, fake, status, words):
    store = connected_store(tmp_path)
    fake.status = status
    with pytest.raises(sw.SendError, match=words):
        send(store, fake)


def test_an_unreachable_server_is_worded_too(tmp_path, fake):
    store = connected_store(tmp_path)
    fake.close()
    with pytest.raises(sw.StopSending, match="Couldn't reach intervals.icu"):
        send(store, fake)


def test_send_now_sends_one_session_beyond_the_7_days(tmp_path, fake):
    store = connected_store(tmp_path)
    settings = store.settings()
    later = week_for(settings, monday_of(TODAY) + timedelta(days=14))
    p = next(p for p in week_schedule(store, later, TODAY).placements if p.session.sport is Sport.RUN)
    card = sw.session_card(store, later.start, p, TODAY, NOW, False)
    assert card.state == "pending" and card.title == "Not sent yet"
    goes = later.start + timedelta(days=p.day) - timedelta(days=6)
    assert f"This one goes on {sw.LONG_DAYS[goes.weekday()]}, {goes:%b} {goes.day}." in card.text
    result = send(store, fake, only={sw.key_of(later.start, p.session.id)})
    assert result.created == 1 and len(fake.events) == 1
    card = sw.session_card(store, later.start, p, TODAY, NOW + timedelta(hours=1), False)
    assert (card.state, card.title) == ("sent", "Sent to your watch")
    assert card.text == "Sent today 6:00. Syncs the next time the watch connects."
    # Sent sessions beyond the window stay up to date with the daily send; Send now sends again even unchanged.
    assert send(store, fake, only={sw.key_of(later.start, p.session.id)}).updated == 1


def test_the_key_is_stored_encrypted_and_never_logged_or_sent_elsewhere(tmp_path, fake, caplog):
    caplog.set_level(logging.DEBUG)
    store = connected_store(tmp_path)
    send(store, fake)
    dump = "\n".join(store.db.iterdump())
    assert KEY not in dump and store.saved_secret(sw.KEY_NAME).last4 == KEY[-4:]
    assert KEY not in caplog.text
    assert KEY not in repr(sw.IntervalsIcu(KEY))


def test_keys_that_cant_be_saved(tmp_path):
    store = Store(tmp_path / "t.db")
    with pytest.raises(sw.KeyRejected, match="Paste your intervals.icu API key first"):
        sw.save(store, box(), sw.INTERVALS, "")
    with pytest.raises(sw.KeyRejected, match="TRI_PLANNER_SECRET_KEY"):
        sw.save(store, None, sw.INTERVALS, KEY)
    with pytest.raises(sw.KeyRejected, match="doesn't look like"):
        sw.save(store, box(), sw.INTERVALS, "has spaces in it")
    with pytest.raises(sw.KeyRejected, match="Choose"):
        sw.save(store, box(), "carrier-pigeon", "")


def test_the_job_runs_after_a_replan(tmp_path, fake):
    store = connected_store(tmp_path)
    job = sw.send_job(store, box, sw.connector(fake.url), lambda: TODAY, lambda: NOW)
    assert job.at is not None and job.due is not None
    week = week_for(store.settings(), monday_of(TODAY))
    week_schedule(store, week, TODAY)
    assert job.due()
    from tri_planner.storage.jobs import JobRunner

    runner = JobRunner(store, [job], tz=lambda: store.settings().zone())
    import asyncio

    asyncio.run(runner.run(sw.JOB))
    assert fake.events and not job.due()
    after_week_edit(store, week, TODAY)
    assert job.due()
    # Not connected: never due.
    sw.save(store, box(), sw.FIT_ONLY, "")
    assert not job.due()


# The pages


def app_client(tmp_path, fake, today=TODAY):
    app = create_app(tmp_path / "t.db", today=lambda: today, secret_box=box, watch_connect=sw.connector(fake.url))
    return sign_in(TestClient(app))


def a_ride(store, today=TODAY):
    return next((d, p) for d, p in window(store, today) if p.session.sport is Sport.BIKE)


def test_settings_connects_intervals_and_shows_the_last_send(tmp_path, fake):
    with app_client(tmp_path, fake) as c:
        html = c.get("/settings/connections/watch").text
        assert "Send workouts to Garmin" in html and 'value="fit" checked' in html
        r = c.post("/settings/watch", data={"how": "intervals", "key": ""}, follow_redirects=False)
        assert "watch_error" in r.headers["location"]
        assert "Paste your intervals.icu API key first" in c.get(r.headers["location"]).text
        r = c.post("/settings/watch", data={"how": "intervals", "key": KEY}, follow_redirects=False)
        assert r.headers["location"] == "/settings/connections/watch?watch_saved=true"
        c.post("/settings/jobs/send-workouts/run")
        html = c.get("/settings/connections/watch").text
        assert KEY not in html and f'<span class="code">{KEY[-4:]}</span>' in html
        assert 'value="intervals" checked' in html and "Working" in html
        fake.key = "anotherMadeUpKey0000"  # the key was revoked on intervals.icu
        store = c.app.state.store
        row = next(iter(sw.sent(store).values()))
        sw.save_sent(store, sw._replace(row, fingerprint="changed"))
        c.post("/settings/jobs/send-workouts/run")
        html = c.get("/settings/connections/watch").text
        assert "Failing" in html and '<div class="error-detail">intervals.icu refused the API key.' in html
        assert "StopSending" not in html
        # The changed workout wasn't sent, so the last send doesn't claim it.
        assert "sent; intervals.icu refused the API key · " in html
        fake.key = KEY
        c.post("/settings/jobs/send-workouts/run")
        html = c.get("/settings/connections/watch").text
        n = len(fake.events)
        assert n and f": {n} workout" in html and "Last send" in html
        # Back to FIT files only: the key stays saved, nothing more is sent.
        c.post("/settings/watch", data={"how": "fit", "key": ""})
        assert sw.method(c.app.state.store) == sw.FIT_ONLY


def test_session_page_states_and_send_now(tmp_path, fake):
    with app_client(tmp_path, fake) as c:
        store = c.app.state.store
        day, p = a_ride(store)
        url = f"/session/{monday_of(day).isoformat()}/{p.session.id}"
        html = c.get(url).text
        # FIT files only: the card offers the download.
        assert "Garmin watch" in html and "Copy it to your watch" in html and f'href="{url}/workout.fit"' in html
        assert "Send now" not in html
        c.post("/settings/watch", data={"how": "intervals", "key": KEY})
        html = c.get(url).text
        assert "Not sent yet" in html and "Send now" in html
        r = c.post(f"{url}/send?from=today", follow_redirects=False)
        assert r.headers["location"] == f"{url}?from=today"
        html = c.get(url).text
        assert "Sent to your watch" in html and len(fake.events) == 1
        fake.status = 401
        c.post(f"{url}/send")
        html = c.get(url).text
        assert "Couldn&#39;t send to your watch" in html and "Try again" in html and "is-failed" in html
        assert 'class="card watch-card is-failed phone-only"' in html


def test_today_and_week_show_the_on_watch_marker(tmp_path, fake):
    with app_client(tmp_path, fake) as c:
        store = c.app.state.store
        assert 'class="watch' not in c.get("/today").text  # FIT files only: no markers
        c.post("/settings/watch", data={"how": "intervals", "key": KEY})
        c.post("/settings/jobs/send-workouts/run")
        today = c.get("/today").text
        if any(d == TODAY for d, _ in window(store)):
            assert 'class="watch sent"><i class="i i-watch" aria-hidden="true"></i>On watch' in today
        week = c.get(f"/week/{monday_of(TODAY).isoformat()}").text
        assert 'class="watch sent"' in week


def test_the_fit_download(tmp_path, fake):
    with app_client(tmp_path, fake) as c:
        store = c.app.state.store
        day, p = a_ride(store)
        r = c.get(f"/session/{monday_of(day).isoformat()}/{p.session.id}/workout.fit")
        assert r.status_code == 200 and r.headers["content-type"] == "application/vnd.ant.fit"
        assert f'filename="{day.isoformat()}-' in r.headers["content-disposition"]
        with fitdecode.FitReader(io.BytesIO(r.content)) as reader:
            names = [f.name for f in reader if isinstance(f, fitdecode.FitDataMessage)]
        assert names[:2] == ["file_id", "workout"]
        # A strength session has no workout file.
        settings = store.settings()
        for monday in (monday_of(TODAY), monday_of(TODAY) + timedelta(days=7)):
            strength = [
                x
                for x in week_schedule(store, week_for(settings, monday), TODAY).placements
                if x.session.sport is Sport.STRENGTH
            ]
            if strength:
                assert c.get(f"/session/{monday.isoformat()}/{strength[0].session.id}/workout.fit").status_code == 404
                break
        # A brick is a zip of a ride and a run.
        for monday in (monday_of(TODAY) + timedelta(days=7 * i) for i in range(10)):
            week = week_for(settings, monday)
            bricks = [x for x in week_schedule(store, week, TODAY).placements if x.session.sport is Sport.BRICK]
            if bricks:
                r = c.get(f"/session/{monday.isoformat()}/{bricks[0].session.id}/workout.fit")
                assert r.headers["content-type"] == "application/zip"
                names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
                assert len(names) == 2 and names[0].endswith("-ride.fit") and names[1].endswith("-run.fit")
                break


# Switching to FIT files only, and disconnecting


def test_switching_to_fit_files_only_removes_the_workouts_sent_and_says_so(tmp_path, fake):
    with app_client(tmp_path, fake) as c:
        store = c.app.state.store
        c.post("/settings/watch", data={"how": "intervals", "key": KEY})
        c.post("/settings/jobs/send-workouts/run")
        n = len(fake.events)
        assert n > 1
        r = c.post("/settings/watch", data={"how": "fit", "key": ""}, follow_redirects=False)
        html = c.get(r.headers["location"]).text
        assert fake.events == {} and sw.sent(store) == {}
        assert f"Saved. The {n} workouts sent to intervals.icu were removed from its calendar and your watch." in html
        # The key stays saved until it is disconnected, and nothing more is sent.
        assert sw.method(store) == sw.FIT_ONLY and store.saved_secret(sw.KEY_NAME) is not None
        assert not c.app.state.jobs.jobs[sw.JOB].on()
        # Saving FIT files only again has nothing to remove.
        html = c.post("/settings/watch", data={"how": "fit", "key": ""}).text
        assert "Saved. Download a session's FIT file from its page." in html


def test_past_workouts_stay_and_a_refused_removal_is_said(tmp_path, fake):
    store = connected_store(tmp_path)
    send(store, fake)
    rows = sw.sent(store)
    past = sorted(rows.values(), key=lambda s: s.day)[0]
    # Seen from a day later, the first day's workout is in the past.
    later = past.day + timedelta(days=1)
    fake.key = "anotherMadeUpKey0000"  # the key was revoked on intervals.icu
    done = sw.withdraw(store, box(), sw.connector(fake.url), later)
    future = [s for s in rows.values() if s.day >= later]
    assert done.removed == 0 and done.left == len(future) and "refused the API key" in (done.error or "")
    text = sw.withdrawn_text(done)
    assert text and "couldn't be removed: intervals.icu refused the API key" in text
    assert len(sw.sent(store)) == len(rows)  # kept, so a later send can update them
    fake.key = KEY
    done = sw.withdraw(store, box(), sw.connector(fake.url), later)
    assert done == sw.Withdrawn(len(future), 0, None)
    assert set(sw.sent(store)) == {s.key for s in rows.values() if s.day < later}
    # The first day's workouts, already deleted on intervals.icu, count as removed.
    first_day = sum(1 for s in rows.values() if s.day == past.day)
    for event_id in list(fake.events):
        del fake.events[event_id]
    assert sw.withdraw(store, box(), sw.connector(fake.url), past.day) == sw.Withdrawn(first_day, 0, None)
    assert sw.sent(store) == {}


def test_disconnect_intervals_forgets_the_key_and_removes_what_was_sent(tmp_path, fake, caplog):
    caplog.set_level(logging.DEBUG)
    with app_client(tmp_path, fake) as c:
        store = c.app.state.store
        c.post("/settings/watch", data={"how": "intervals", "key": KEY})
        c.post("/settings/jobs/send-workouts/run")
        n = len(fake.events)
        assert 'action="/settings/watch/disconnect"' in c.get("/settings/connections/watch").text
        r = c.post("/settings/watch/disconnect", follow_redirects=False)
        html = c.get(r.headers["location"]).text
        assert fake.events == {} and sw.sent(store) == {}
        assert store.saved_secret(sw.KEY_NAME) is None and store.secret_ciphertext(sw.KEY_NAME) is None
        assert sw.method(store) == sw.FIT_ONLY
        assert "intervals.icu disconnected: the key is forgotten and nothing more is sent." in html
        assert f"The {n} workouts sent to intervals.icu were removed" in html
        assert 'action="/settings/watch/disconnect"' not in html and "Saved key ends in" not in html
        assert "stopped: not connected" in c.get("/settings/connections").text
        assert store.job_run(sw.JOB) is not None  # the sync history stays
    assert KEY not in caplog.text and KEY not in html


def test_a_session_on_the_commute_is_on_the_watch_once_each_part_is(tmp_path):
    store = Store(tmp_path / "commute.db")
    store.save_settings(Settings())
    week = week_for(store.settings(), monday_of(TODAY))
    ride = next(p for p in week_schedule(store, week, TODAY).placements if p.session.sport is Sport.BIKE)
    p = replace(
        ride,
        minutes=25,
        start=time(6, 45),
        legs=(Leg(Direction.TO_WORK, time(7, 45), 25), Leg(Direction.HOME, time(17, 15), 25)),
    )

    def row(part: str) -> sw.Sent:
        return sw.Sent(f"x/{part}", week.start, p.session.id, part, TODAY, "1", "f", NOW, None, None, None)

    parts = [row("window"), row("to_work"), row("home")]
    assert sw._all_sent(parts, p)
    assert not sw._all_sent(parts[:2], p)
    store.close()
