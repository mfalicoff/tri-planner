"""The optional Send to Garmin Connect button, against a fake Garmin Connect. Never a real account: the email,
password, code and tokens here are made up. All data is synthetic."""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from signin import sign_in

from tri_planner.core.secret_box import SecretBox
from tri_planner.core.settings import Settings
from tri_planner.planning.plan import week_for
from tri_planner.planning.sessions import Intensity, Session, Sport, monday_of
from tri_planner.replanning.service import week_schedule
from tri_planner.sending import garmin_connect as gc
from tri_planner.sending.watch_workouts import Repeat, for_session
from tri_planner.web.app import create_app

SERVER_SECRET = "a-made-up-server-secret-for-tests-only-0123456789"
EMAIL, PASSWORD, CODE = "athlete@example.com", "made-up-garmin-password", "123456"
TODAY = date(2027, 1, 6)
NOW = datetime(2027, 1, 6, 6, 0, tzinfo=UTC)
ALL = Settings(ftp_w=250, threshold_hr=170, run_threshold_s_per_km=300, swim_css_s_per_100m=100)


class FakeGarmin:
    """Garmin Connect in memory: the connector, its pending sign-in and the account in one."""

    def __init__(self, code: bool = False) -> None:
        self.needs_code = code
        self.renewals = 0
        self.workouts: dict[str, dict] = {}
        self.calendar: dict[str, date] = {}
        self.fail: dict[str, Exception] = {}
        self.resumed: list[str] = []

    def _maybe_fail(self, what: str) -> None:
        if what in self.fail:
            raise self.fail[what]

    def sign_in(self, email, password):
        if (email, password) != (EMAIL, PASSWORD):
            raise gc.SignInRefused("Garmin didn't accept that sign-in.")
        return SimpleNamespace(finish=self._finish) if self.needs_code else self

    def _finish(self, code):
        if code != CODE:
            raise gc.SignInRefused("Garmin didn't accept that sign-in.")
        return self

    def resume(self, token):
        self.resumed.append(token)
        self._maybe_fail("resume")
        return self

    def token(self):
        return json.dumps({"di_token": "made-up", "di_refresh_token": f"made-up-refresh-{self.renewals}"})

    def create(self, workout):
        self._maybe_fail("create")
        self.renewals += 1
        workout_id = str(1000 + self.renewals)
        self.workouts[workout_id] = workout
        return workout_id

    def update(self, workout_id, workout):
        self._maybe_fail("update")
        if workout_id not in self.workouts:
            raise gc.NotFound
        self.workouts[workout_id] = workout

    def delete(self, workout_id):
        if self.workouts.pop(workout_id, None) is None:
            raise gc.NotFound
        self.calendar.pop(workout_id, None)

    def schedule(self, workout_id, day):
        self._maybe_fail("schedule")
        self.calendar[workout_id] = day


def box() -> SecretBox:
    return SecretBox(SERVER_SECRET)


def client(tmp_path, fake) -> TestClient:
    app = create_app(tmp_path / "t.db", today=lambda: TODAY, now=lambda: NOW, secret_box=box, connect_account=fake)
    return sign_in(TestClient(app))


def connect(c):
    return c.post("/settings/garmin-connect", data={"email": EMAIL, "password": PASSWORD}, follow_redirects=False)


def a_session(store, sport=Sport.SWIM):
    for monday in (monday_of(TODAY) + timedelta(days=7 * i) for i in range(20)):
        week = week_for(store.settings(), monday)
        for p in week_schedule(store, week, TODAY).placements:
            if p.session.sport is sport and monday + timedelta(days=p.day) >= TODAY:
                return monday + timedelta(days=p.day), f"/session/{monday.isoformat()}/{p.session.id}"
    raise AssertionError(f"no {sport} ahead")


# Garmin's format


def a_swim() -> dict:
    session = Session("s", Sport.SWIM, "Threshold swim (CSS)", 60, Intensity.HARD)
    (w,) = for_session(session, 60, ALL)
    return gc.payload(w, ALL)


def test_a_swims_rests_are_rests_and_its_pace_is_the_secondary_target():
    data = a_swim()
    assert data["sportType"]["sportTypeKey"] == "swimming"
    steps = data["workoutSegments"][0]["workoutSteps"]
    main = next(s for s in steps if s["type"] == "RepeatGroupDTO" and "CSS" in s["workoutSteps"][0]["description"])
    work, rest = main["workoutSteps"]
    assert main["numberOfIterations"] == main["endConditionValue"] > 1
    assert work["endCondition"]["conditionTypeKey"] == "distance" and work["endConditionValue"] >= 50
    assert work["targetType"]["workoutTargetTypeKey"] == "no.target" and "targetValueOne" not in work
    assert work["secondaryTargetType"]["workoutTargetTypeKey"] == "pace.zone"
    slow, fast = work["secondaryTargetValueOne"], work["secondaryTargetValueTwo"]
    assert 0.9 < slow <= 1.0 < fast < 1.1  # metres per second around a CSS of 1:40 per 100 m
    assert "/100m" in work["description"]
    assert rest["stepType"]["stepTypeKey"] == "rest" and rest["endCondition"]["conditionTypeKey"] == "fixed.rest"
    assert rest["endConditionValue"] > 0 and "secondaryTargetType" not in rest


@pytest.mark.parametrize(
    ("sport", "settings", "key", "bounds"),
    [
        (Sport.BIKE, ALL, "power.zone", (90, 400)),
        (Sport.RUN, ALL, "pace.zone", (2, 5)),
        (Sport.RUN, Settings(threshold_hr=170), "heart.rate.zone", (80, 200)),
    ],
)
def test_ride_and_run_targets_go_from_easier_to_harder(sport, settings, key, bounds):
    (w,) = for_session(Session("s", sport, "Easy", 60, Intensity.EASY), 60, settings)
    data = gc.payload(w, settings)
    steps = data["workoutSegments"][0]["workoutSteps"]
    flat = [x for s in steps for x in s.get("workoutSteps", [s])]
    aimed = [s for s in flat if s["targetType"]["workoutTargetTypeKey"] == key]
    assert aimed and all(bounds[0] <= s["targetValueOne"] < s["targetValueTwo"] <= bounds[1] for s in aimed)
    assert data["estimatedDurationInSecs"] == w.seconds
    # Every step and repeat has its own place in the order.
    orders = [n for s in steps for n in (s["stepOrder"], *(x["stepOrder"] for x in s.get("workoutSteps", [])))]
    assert orders == list(range(1, len(orders) + 1))
    assert len(steps) == len(w.steps) and sum(isinstance(s, Repeat) for s in w.steps) == len(orders) - len(flat)


# The sign-in


def test_without_a_sign_in_nothing_shows_and_nothing_is_sent(tmp_path):
    fake = FakeGarmin()
    with client(tmp_path, fake) as c:
        _, url = a_session(c.app.state.store)
        assert "Send to Garmin Connect" not in c.get(url).text
        c.post(f"{url}/garmin-connect")
        assert not fake.workouts and not fake.resumed
        assert 'name="password"' in c.get(gc.PAGE).text


def test_signing_in_keeps_an_encrypted_token_and_never_the_password(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeGarmin()
    with client(tmp_path, fake) as c:
        r = c.post("/settings/garmin-connect", data={"email": EMAIL, "password": "wrong"})
        assert "accept that sign-in" in r.text and not gc.signed_in(c.app.state.store)
        r = connect(c)
        assert "connect_saved=true" in r.headers["location"]
        html = c.get(gc.PAGE).text
        assert "Signed in" in html and "made-up-refresh" not in html
        store = c.app.state.store
        ciphertext = store.secret_ciphertext(gc.TOKEN_NAME)
        assert "made-up" not in ciphertext and box().decrypt(ciphertext) == fake.token()
        dump = "\n".join(store.db.iterdump()) if hasattr(store.db, "iterdump") else (tmp_path / "t.db").read_bytes()
        assert (PASSWORD if isinstance(dump, str) else PASSWORD.encode()) not in dump
        assert PASSWORD not in caplog.text and "made-up-refresh" not in caplog.text
        c.post("/settings/garmin-connect/disconnect")
        assert not gc.signed_in(store) and 'name="password"' in c.get(gc.PAGE).text


def test_a_sign_in_with_a_verification_code(tmp_path):
    with client(tmp_path, FakeGarmin(code=True)) as c:
        connect(c)
        assert 'name="code"' in c.get(gc.PAGE).text and not gc.signed_in(c.app.state.store)
        c.post("/settings/garmin-connect/code", data={"code": "000000"})
        assert 'name="code"' in c.get(gc.PAGE).text  # a mistyped code can be entered again
        c.post("/settings/garmin-connect/code", data={"code": CODE})
        assert gc.signed_in(c.app.state.store)
        r = c.post("/settings/garmin-connect/code", data={"code": CODE})
        assert "ran out of time" in r.text


def test_a_sign_in_stops_waiting_for_its_code():
    waiting = gc._Waiting()
    pending = SimpleNamespace(finish=None)
    waiting.hold(pending, NOW)
    assert waiting.get(NOW + timedelta(minutes=9)) is pending
    assert waiting.get(NOW + timedelta(minutes=11)) is None


# Sending


def test_a_session_is_sent_once_and_updated_after(tmp_path):
    fake = FakeGarmin()
    with client(tmp_path, fake) as c:
        store = c.app.state.store
        connect(c)
        day, url = a_session(store)
        assert "Send to Garmin Connect" in c.get(url).text
        r = c.post(f"{url}/garmin-connect?from=today", follow_redirects=False)
        assert r.headers["location"] == f"{url}?from=today"
        assert len(fake.workouts) == 1 and list(fake.calendar.values()) == [day]
        assert "Sent to Garmin Connect today" in c.get(url).text
        # Garmin renewed the token on the way: the new one is saved.
        assert box().decrypt(store.secret_ciphertext(gc.TOKEN_NAME)) == fake.token()
        c.post(f"{url}/garmin-connect")
        assert len(fake.workouts) == 1 and len(fake.calendar) == 1
        # Deleted by hand on Garmin Connect: it is sent anew.
        fake.workouts.clear()
        fake.calendar.clear()
        c.post(f"{url}/garmin-connect")
        assert len(fake.workouts) == 1 and list(fake.calendar.values()) == [day]


def test_a_brick_is_a_ride_and_a_run(tmp_path):
    fake = FakeGarmin()
    with client(tmp_path, fake) as c:
        connect(c)
        day, url = a_session(c.app.state.store, Sport.BRICK)
        c.post(f"{url}/garmin-connect")
        sports = [w["sportType"]["sportTypeKey"] for w in fake.workouts.values()]
        assert sports == ["cycling", "running"] and set(fake.calendar.values()) == {day}


def swim_workouts():
    return [("2027-01-04/s", for_session(Session("s", Sport.SWIM, "Easy", 45, Intensity.EASY), 45, ALL)[0])]


def connected_store(tmp_path, fake):
    c = client(tmp_path, fake)
    connect(c)
    return c.app.state.store


def test_a_session_moved_to_another_day_leaves_no_copy_on_the_old_one(tmp_path):
    fake = FakeGarmin()
    store = connected_store(tmp_path, fake)
    gc.send(store, box(), fake, swim_workouts(), TODAY, NOW)
    moved = TODAY + timedelta(days=1)
    assert "before it moved" in gc.session_button(store, "2027-01-04/s", moved, NOW).text
    gc.send(store, box(), fake, swim_workouts(), moved, NOW)
    assert len(fake.workouts) == 1 and list(fake.calendar.values()) == [moved]


def test_a_workout_that_couldnt_be_scheduled_isnt_created_twice(tmp_path):
    fake = FakeGarmin()
    store = connected_store(tmp_path, fake)
    fake.fail["schedule"] = gc.GarminConnectError("Couldn't get through to Garmin Connect.")
    with pytest.raises(gc.GarminConnectError):
        gc.send(store, box(), fake, swim_workouts(), TODAY, NOW)
    button = gc.session_button(store, "2027-01-04/s", TODAY, NOW)
    assert button.failed and button.text.startswith("Not sent to Garmin Connect: Couldn't get through")
    fake.fail.clear()
    gc.send(store, box(), fake, swim_workouts(), TODAY, NOW)
    assert len(fake.workouts) == 1 and list(fake.calendar.values()) == [TODAY]
    assert not gc.session_button(store, "2027-01-04/s", TODAY, NOW).failed


def test_a_refused_sign_in_is_said_on_the_session(tmp_path):
    fake = FakeGarmin()
    with client(tmp_path, fake) as c:
        connect(c)
        fake.fail["resume"] = gc.SignInRefused("Garmin no longer accepts the saved sign-in. Sign in again in Settings.")
        _, url = a_session(c.app.state.store)
        c.post(f"{url}/garmin-connect")
        assert "Not sent to Garmin Connect: Garmin no longer accepts the saved sign-in." in c.get(url).text


def with_status(status: int) -> GarminConnectConnectionError:
    e = GarminConnectConnectionError("secret detail")
    e.response = SimpleNamespace(status_code=status)
    return e


@pytest.mark.parametrize(
    ("raised", "kind", "words"),
    [
        (GarminConnectAuthenticationError("secret detail"), gc.SignInRefused, "no longer accepts"),
        (with_status(401), gc.SignInRefused, "no longer accepts"),
        (GarminConnectTooManyRequestsError("secret detail"), gc.GarminConnectError, "Try again later"),
        (with_status(400), gc.GarminConnectError, r"turned the workout down \(400\)"),
        (with_status(503), gc.GarminConnectError, "Couldn't get through"),
        (KeyError("workoutId"), gc.GarminConnectError, "doesn't understand"),
    ],
)
def test_the_librarys_failures_are_worded_for_the_athlete(raised, kind, words):
    def fail():
        raise raised

    with pytest.raises(kind, match=words) as e:
        gc._call(fail)
    assert "secret detail" not in str(e.value)
    with pytest.raises(gc.NotFound):
        gc._call(lambda: (_ for _ in ()).throw(with_status(404)))


def test_the_library_calls_the_app_makes_reach_garmins_endpoints(monkeypatch):
    """The real library with its HTTP call replaced: the calls keep working when the library is upgraded."""
    from garminconnect.client import Client

    calls = []

    def request(self, method, path, **kwargs):
        calls.append((method, path.rsplit("/", 2)[-2:], kwargs.get("json")))
        return SimpleNamespace(json=lambda: {"workoutId": 77})

    monkeypatch.setattr(Client, "_run_request", request)
    token = json.dumps({"di_token": "a.b.c", "di_refresh_token": "made-up", "di_client_id": "x"})
    account = gc.GarminConnect().resume(token)
    assert json.loads(account.token())["di_refresh_token"] == "made-up"
    workout = a_swim()
    assert account.create(workout) == "77"
    account.update("77", workout)
    account.schedule("77", TODAY)
    account.delete("77")
    assert [(m, p[-1]) for m, p, _ in calls] == [
        ("POST", "workout"), ("PUT", "77"), ("POST", "77"), ("DELETE", "77")
    ]  # fmt: skip
    assert calls[0][2] == workout and calls[2][2] == {"date": TODAY.isoformat()}
