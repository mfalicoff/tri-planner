"""Garmin sync, the encrypted key and the Settings data sources and sync status. All data here is synthetic."""

import base64
import io
import json
import logging
import zipfile
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from garmin_personal_api import HttpError
from signin import sign_in

from tri_planner.core.secret_box import SecretBox, SecretError, secret_box_from_env
from tri_planner.sources import garmin, hr_zones
from tri_planner.storage.store import Store
from tri_planner.training import readiness
from tri_planner.web.app import create_app

SERVER_SECRET = "synthetic-server-secret-for-tests-0123456789"
OTHER_SECRET = "another-synthetic-server-secret-9876543210"
KEY = "synthetic-garmin-key-abcdefghij-7c2e"
TODAY = date(2027, 2, 16)
NOON = datetime(2027, 2, 16, 12, tzinfo=UTC)


def box() -> SecretBox:
    return SecretBox(SERVER_SECRET)


def fit_zip(activity_id: int) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(f"{activity_id}_ACTIVITY.fit", f"FIT {activity_id}".encode())
    return out.getvalue()


def activity(activity_id: int, type_key: str, day: date, **extra) -> dict:
    return {
        "activityId": activity_id,
        "activityName": f"Synthetic {type_key}",
        "activityType": {"typeKey": type_key},
        "startTimeGMT": f"{day.isoformat()} 11:00:00",
        "duration": 3600.0,
        "distance": 10000.0,
        "averageHR": 140.0,
        "maxHR": 170.0,
        "calories": 600.0,
        **extra,
    }


class FakeGarmin:
    """Answers like the Personal API, from synthetic data, and records what was asked."""

    def __init__(
        self, activities: list[dict] | None = None, fail_with: int | None = None, missing: tuple[str, ...] = ()
    ) -> None:
        self.activities = activities or []
        self.fail_with = fail_with
        self.missing = missing  # metrics this watch doesn't record: Garmin answers 404
        self.calls: list[tuple] = []
        self.downloads: list[str] = []
        self.closed = False

    def _check(self) -> None:
        if self.fail_with:
            raise HttpError(status_code=self.fail_with, method="GET", url="https://garmin.invalid/x", response_text="")

    def search_activities(self, *, start, limit, start_date, end_date):
        self._check()
        self.calls.append(("search", start, limit, start_date, end_date))
        found = [
            a
            for a in self.activities
            if start_date.isoformat() <= a.get("startTimeGMT", end_date.isoformat())[:10] <= end_date.isoformat()
        ]
        return found[start : start + limit]

    def download_activity(self, activity_id):
        self.downloads.append(str(activity_id))
        if str(activity_id) == "404":
            raise HttpError(status_code=404, method="GET", url="https://garmin.invalid/f", response_text="")
        return fit_zip(int(activity_id))

    def _days(self, a: date, b: date):
        d = a
        while d <= b:
            yield d
            d += timedelta(days=1)

    def get_daily_hrv_summaries(self, start_date, end_date):
        self.calls.append(("hrv", start_date, end_date))
        return {
            "hrvSummaries": [
                {"calendarDate": d.isoformat(), "lastNightAvg": 60} for d in self._days(start_date, end_date)
            ]
        }

    def get_daily_sleep_summaries(self, start_date, end_date):
        self.calls.append(("sleep", start_date, end_date))
        return [
            {"calendarDate": d.isoformat(), "sleepTimeSeconds": 27000, "sleepScores": {"overall": {"value": 80}}}
            for d in self._days(start_date, end_date)
        ]

    def get_daily_body_battery(self, start_date, end_date):
        self.calls.append(("body_battery", start_date, end_date))
        return [
            {"date": d.isoformat(), "bodyBatteryValuesArray": [[0, 30], [1, 85]]}
            for d in self._days(start_date, end_date)
        ]

    def get_daily_summaries(self, start_date, end_date):
        self.calls.append(("summaries", start_date, end_date))
        return {
            "data": [
                {"calendarDate": d.isoformat(), "heartRate": {"minValue": 44, "maxValue": 150, "restingValue": 48}}
                for d in self._days(start_date, end_date)
            ]
        }

    def _absent(self, metric: str) -> None:
        if metric in self.missing:
            raise HttpError(status_code=404, method="GET", url="https://garmin.invalid/m", response_text="")

    def get_daily_stress(self, start_date, end_date):
        self.calls.append(("stress", start_date, end_date))
        self._absent("stress")
        return [
            {"calendarDate": d.isoformat(), "values": {"overallStressLevel": 30 if d.day % 2 else -1}}
            for d in self._days(start_date, end_date)
        ]

    def get_daily_steps(self, start_date, end_date):
        self.calls.append(("steps", start_date, end_date))
        return [{"calendarDate": d.isoformat(), "totalSteps": 9000 + d.day} for d in self._days(start_date, end_date)]

    def get_daily_vo2_max(self, start_date, end_date, *, sport=None):
        self.calls.append(("vo2max", start_date, end_date))
        return [
            {
                "generic": {"calendarDate": d.isoformat(), "vo2MaxPreciseValue": 52.4},
                **(
                    {}
                    if "vo2max_bike" in self.missing
                    else {"cycling": {"calendarDate": d.isoformat(), "vo2MaxValue": 54}}
                ),
            }
            for d in self._days(start_date, end_date)
        ]

    def get_daily_spo2(self, calendar_date):
        self.calls.append(("spo2", calendar_date))
        self._absent("spo2")
        return {"calendarDate": calendar_date.isoformat(), "averageSpO2": 96.0}

    def get_daily_heart_rate(self, calendar_date):
        self.calls.append(("heart_rate", calendar_date))
        return {"calendarDate": calendar_date.isoformat(), "minHeartRate": 44, "restingHeartRate": 48}

    def get_heart_rate_zones(self):
        self._check()
        self.calls.append(("zones",))
        return [
            {"sport": "DEFAULT", "lactateThresholdHeartRateUsed": 165, "maxHeartRateUsed": 188, "zone5Floor": 170},
            {"sport": "CYCLING", "lactateThresholdHeartRateUsed": 158, "restingHeartRateUsed": 50},
        ]

    def close(self):
        self.closed = True


def store_with_key(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    garmin.save_key(store, box(), KEY, date(2027, 11, 30))
    return store


# The secret box


def test_secrets_round_trip_and_need_the_same_server_secret():
    token = box().encrypt(KEY)
    assert KEY not in token
    assert box().decrypt(token) == KEY
    with pytest.raises(SecretError):
        SecretBox(OTHER_SECRET).decrypt(token)


def test_a_short_server_secret_is_refused():
    with pytest.raises(SecretError):
        SecretBox("too short")


def test_the_server_secret_comes_from_the_environment_or_a_file(tmp_path):
    assert secret_box_from_env({}) is None
    assert secret_box_from_env({"TRI_PLANNER_SECRET_KEY": SERVER_SECRET}).decrypt(box().encrypt("x")) == "x"
    path = tmp_path / "secret"
    path.write_text(SERVER_SECRET + "\n")
    assert secret_box_from_env({"TRI_PLANNER_SECRET_KEY_FILE": str(path)}).decrypt(box().encrypt("y")) == "y"
    with pytest.raises(SecretError):
        secret_box_from_env({"TRI_PLANNER_SECRET_KEY_FILE": str(tmp_path / "missing")})


# The key


def test_the_key_is_stored_encrypted_with_only_its_last_4_characters_in_the_clear(tmp_path):
    store = store_with_key(tmp_path)
    store.close()
    raw = (tmp_path / "t.db").read_bytes()
    assert KEY.encode() not in raw
    store = Store(tmp_path / "t.db")
    assert garmin.load_key(store, box()) == KEY
    status = garmin.key_status(store, TODAY)
    assert (status.last4, status.expires_on, status.days_left) == ("7c2e", date(2027, 11, 30), 287)


def test_without_a_server_secret_the_key_cant_be_saved_or_read(tmp_path):
    store = Store(tmp_path / "t.db")
    with pytest.raises(garmin.KeyRejected):
        garmin.save_key(store, None, KEY)
    garmin.save_key(store, box(), KEY)
    with pytest.raises(SecretError):
        garmin.load_key(store, None)


def test_a_key_that_is_a_jwt_carries_its_own_expiry(tmp_path):
    exp = datetime(2027, 3, 1, tzinfo=UTC).timestamp()
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    store = Store(tmp_path / "t.db")
    garmin.save_key(store, box(), f"header.{payload}.signature", date(2030, 1, 1))
    assert garmin.key_status(store, TODAY).expires_on == date(2027, 3, 1)


@pytest.mark.parametrize("key", ["", "   ", "short", "has a space in the middle of it"])
def test_a_key_that_doesnt_look_like_one_is_refused(tmp_path, key):
    with pytest.raises(garmin.KeyRejected):
        garmin.save_key(Store(tmp_path / "t.db"), box(), key)


def test_the_bearer_token_stays_in_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    exp = (datetime.now(UTC) + timedelta(hours=24)).timestamp()
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")

    class Response:
        ok, status_code, text = True, 200, f"h.{payload}.s"

    class Session:
        posts = 0

        def post(self, *args, **kwargs):
            Session.posts += 1
            return Response()

        def close(self):
            pass

    connector = garmin.GarminConnector(session=Session())
    connector(KEY)
    connector(KEY)
    assert Session.posts == 1
    assert not any(tmp_path.rglob("*")), "no token cache file is written"


# Activity types


@pytest.mark.parametrize(
    ("type_key", "sport"),
    [
        ("lap_swimming", "swim"),
        ("open_water_swimming", "swim"),
        ("cycling", "bike"),
        ("road_biking", "bike"),
        ("indoor_cycling", "bike"),
        ("virtual_ride", "bike"),
        ("running", "run"),
        ("treadmill_running", "run"),
        ("trail_running", "run"),
        ("strength_training", "strength"),
        ("hockey", "other"),
        ("multi_sport", "other"),
        ("yoga", "other"),
    ],
)
def test_garmin_types_map_to_sports(type_key, sport):
    assert garmin.sport_for(type_key) == sport


# The sync


def test_no_key_means_no_sync(tmp_path):
    fake = FakeGarmin()
    result = garmin.sync(Store(tmp_path / "t.db"), box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    assert not result.connected and fake.calls == []


def test_the_first_sync_goes_back_8_weeks_and_stores_everything(tmp_path):
    store = store_with_key(tmp_path)
    fake = FakeGarmin(
        [
            activity(1, "running", TODAY - timedelta(days=1)),
            activity(2, "road_biking", TODAY - timedelta(days=30), avgPower=200.0, maxPower=450.0),
            activity(3, "hockey", TODAY - timedelta(days=60)),  # before the 8 weeks
        ]
    )
    keys = []
    result = garmin.sync(store, box(), lambda key: keys.append(key) or fake, TODAY, UTC, readiness.refresh)
    assert keys == [KEY] and fake.closed
    assert result.start == TODAY - timedelta(days=56) and result.new_activities == 2
    stored = {a.source_id: a for a in store.activities()}
    assert set(stored) == {"1", "2"}
    assert stored["1"].sport == "run" and stored["1"].duration_s == 3600 and stored["1"].avg_hr == 140
    assert stored["2"].sport == "bike" and stored["2"].avg_power == 200 and stored["2"].max_power == 450
    assert stored["1"].start == datetime(2027, 2, 15, 11, tzinfo=UTC)
    assert store.activity_fit("garmin", "1") == b"FIT 1"
    health = store.health("garmin")
    assert health[0].day == TODAY - timedelta(days=56) and health[-1].day == TODAY
    day = health[-1]
    assert (day.hrv_ms, day.sleep_seconds, day.sleep_score, day.resting_hr) == (60, 27000, 80, 48)
    assert (day.body_battery_high, day.body_battery_low) == (85, 30)
    # Daily data is asked for two weeks at a time.
    assert all((c[2] - c[1]).days < 14 for c in fake.calls if c[0] == "hrv")
    assert garmin.history_weeks(store, TODAY) == 8


def test_the_sync_stores_stress_steps_spo2_vo2_max_and_sleep_stages(tmp_path):
    store = store_with_key(tmp_path)
    fake = FakeGarmin()
    sleep = fake.get_daily_sleep_summaries
    fake.get_daily_sleep_summaries = lambda a, b: [
        {
            **row,
            "deepSleepSeconds": 3480,
            "lightSleepSeconds": 12240,
            "remSleepSeconds": 4740,
            "awakeSleepSeconds": 1440,
        }
        for row in sleep(a, b)
    ]
    garmin.sync(store, box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    health = {h.day: h for h in store.health("garmin")}
    assert health[TODAY - timedelta(days=56)].day == TODAY - timedelta(days=56)  # as far back as the rest
    odd, even = health[date(2027, 2, 15)], health[date(2027, 2, 16)]
    assert odd.stress_avg == 30 and even.stress_avg is None  # Garmin's -1: not enough data
    assert (odd.steps, odd.spo2_avg, odd.vo2max_run, odd.vo2max_bike) == (9015, 96.0, 52.4, 54)
    stages = (odd.sleep_deep_seconds, odd.sleep_light_seconds, odd.sleep_rem_seconds, odd.sleep_awake_seconds)
    assert stages == (3480, 12240, 4740, 1440)
    # SpO2 comes a day at a time; days already known aren't asked again.
    asked = [c for c in fake.calls if c[0] == "spo2"]
    garmin.sync(store, box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    assert [c for c in fake.calls if c[0] == "spo2"] == asked


def test_a_watch_without_stress_or_spo2_syncs_the_rest(tmp_path):
    store = store_with_key(tmp_path)
    fake = FakeGarmin(missing=("stress", "spo2", "vo2max_bike"))
    garmin.sync(store, box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    day = store.health("garmin")[-1]
    assert (day.stress_avg, day.spo2_avg, day.vo2max_bike) == (None, None, None)
    assert day.hrv_ms == 60 and day.steps == 9016 and day.vo2max_run == 52.4


def test_each_activity_is_stored_once_and_later_syncs_start_where_the_last_ended(tmp_path):
    store = store_with_key(tmp_path)
    fake = FakeGarmin([activity(1, "running", TODAY - timedelta(days=1))])
    garmin.sync(store, box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    fake.activities.append(activity(4, "lap_swimming", TODAY + timedelta(days=1)))
    result = garmin.sync(store, box(), lambda key: fake, TODAY + timedelta(days=1), UTC, readiness.refresh)
    assert result.start == TODAY - timedelta(days=2) and result.new_activities == 1
    assert [a.source_id for a in store.activities()] == ["1", "4"]
    assert fake.downloads == ["1", "4"], "a stored FIT file isn't downloaded again"


def test_activities_are_paged(tmp_path, monkeypatch):
    monkeypatch.setattr(garmin, "PAGE_SIZE", 2)
    store = store_with_key(tmp_path)
    fake = FakeGarmin([activity(i, "running", TODAY - timedelta(days=i)) for i in range(1, 6)])
    garmin.sync(store, box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    assert [c[1] for c in fake.calls if c[0] == "search"] == [0, 2, 4]
    assert len(store.activities()) == 5


def test_an_activity_without_a_file_is_still_stored(tmp_path):
    store = store_with_key(tmp_path)
    fake = FakeGarmin([activity(404, "strength_training", TODAY)])
    garmin.sync(store, box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    assert [a.sport for a in store.activities()] == ["strength"]
    assert store.activity_fit("garmin", "404") is None


def test_unexpected_or_missing_fields_are_skipped(tmp_path):
    store = store_with_key(tmp_path)
    fake = FakeGarmin([{"activityId": 9}, {"activityName": "no id"}, activity(5, "running", TODAY, averageHR=None)])
    fake.get_daily_hrv_summaries = lambda a, b: {"unexpected": True}
    garmin.sync(store, box(), lambda key: fake, TODAY, UTC, readiness.refresh)
    assert [(a.source_id, a.avg_hr) for a in store.activities()] == [("5", None)]
    assert all(d.hrv_ms is None for d in store.health())


def test_a_refused_key_fails_with_a_clear_message_and_never_shows_the_key(tmp_path, caplog):
    store = store_with_key(tmp_path)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(garmin.GarminSyncError) as e:
        garmin.sync(store, box(), lambda key: FakeGarmin(fail_with=401), TODAY, UTC, readiness.refresh)
    assert str(e.value) == (
        "Garmin refused the key (401). Check that it's registered and active in Garmin's developer portal, "
        "or create a new one."
    )
    assert KEY not in caplog.text and store.state(garmin.SYNCED_THROUGH) is None


# Settings and the job


def app_with(tmp_path, fake: FakeGarmin | None = None, secret: str | None = SERVER_SECRET, today: date = TODAY):
    app = create_app(
        tmp_path / "t.db",
        today=lambda: today,
        secret_box=lambda: SecretBox(secret) if secret else None,
        garmin_connect=lambda key: fake or FakeGarmin(),
    )
    app.state.jobs.now = lambda: NOON
    return app


def test_settings_refuses_to_save_a_key_without_the_server_secret(tmp_path):
    with TestClient(app_with(tmp_path, secret=None)) as client:
        sign_in(client)
        page = client.get("/settings/connections/garmin").text
        assert "Set TRI_PLANNER_SECRET_KEY on the server" in page
        assert 'name="key" type="password" value="" autocomplete="off" spellcheck="false"' in page
        r = client.post("/settings/garmin/key", data={"key": KEY}, follow_redirects=False)
        assert "garmin_error=" in r.headers["location"]
        assert client.app.state.store.saved_secret(garmin.KEY_NAME) is None


def test_settings_saves_the_key_and_shows_only_its_last_4_characters(tmp_path):
    with TestClient(app_with(tmp_path)) as client:
        sign_in(client)
        page = client.get("/settings/connections/garmin").text
        assert "Personal API key" in page and "Paste your key" in page and "Connected" not in page
        r = client.post("/settings/garmin/key", data={"key": KEY, "expires_on": "2027-11-30"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/settings/connections/garmin?garmin_saved=true"
        page = client.get(r.headers["location"]).text
        assert KEY not in page
        assert 'Saved key ends in <span class="code">7c2e</span>' in page
        assert "<strong>November 30, 2027</strong>" in page and "Connected" in page
        assert KEY not in client.get("/api/jobs").text


JOB_ORDER = ["Garmin sync", "Send workouts", "Forecast", "Evening re-plan"]


def test_sync_status_shows_each_job_with_run_now(tmp_path):
    fake = FakeGarmin([activity(1, "running", TODAY)])
    with TestClient(app_with(tmp_path, fake)) as client:
        sign_in(client)
        client.post("/settings/garmin/key", data={"key": KEY})
        page = client.get("/settings/connections").text
        assert "Sync status" in page and "Garmin sync" in page and "Not run yet" in page
        r = client.post("/settings/jobs/garmin/run", follow_redirects=False)
        assert r.headers["location"] == "/settings/connections#sync"
        page = client.get("/settings/connections").text
        assert '<i class="i i-check" aria-hidden="true"></i>12:00</span>' in page
        assert "last sync 12:00 · 8 weeks of history loaded" in client.get("/settings/connections/garmin").text
        assert client.post("/settings/jobs/nope/run").status_code == 404
        # In the design's order: Garmin sync, Send workouts, Forecast, Evening re-plan
        sync = page[page.index('id="sync"') :]
        rows = [sync.index(f'<span class="strong">{label}</span>') for label in JOB_ORDER]
        assert rows == sorted(rows)


def test_a_failing_sync_shows_as_the_design_draws_it(tmp_path):
    with TestClient(app_with(tmp_path, FakeGarmin(fail_with=401))) as client:
        sign_in(client)
        client.post("/settings/garmin/key", data={"key": KEY})
        client.post("/settings/jobs/garmin/run")
        index = client.get("/settings").text
        page = client.get("/settings/connections").text
        source = client.get("/settings/connections/garmin").text
    for p in (index, page, source):
        assert "Garmin sync has failed since 12:00" in p
        assert "No sync has worked yet." in p
        assert "Failing</span>" in p
    # The banner opens Settings, above its title, as states.html draws it
    assert index.index("Garmin sync has failed since") < index.index("<h1>Settings</h1>")
    reason = "Garmin refused the key (401). Check that it&#39;s registered and active in Garmin&#39;s developer portal"
    # On the Garmin source and in its Sync status row
    assert source.count(reason) == 1 and page.count(reason) == 1
    assert page.index(reason, page.index('id="c-sync"')) < page.index("Last good: none yet")
    assert "GarminSyncError" not in page + source
    assert "1 failed try since 12:00" in source and "Try now" in source
    assert "12:00 failed" in page and "Last good: none yet" in page


def test_the_key_expiring_banner_shows_two_weeks_before_and_can_wait_3_days(tmp_path):
    with TestClient(app_with(tmp_path, today=date(2027, 11, 16))) as client:
        sign_in(client)
        client.post("/settings/garmin/key", data={"key": KEY, "expires_on": "2027-11-30"})
        week = client.get("/").text
        assert "Your Garmin key expires in 14 days, on November 30" in week
        assert "Remind me in 3 days" in week and 'href="/settings/connections/garmin"' in week
        client.post("/garmin/remind-later")
        assert "Your Garmin key expires" not in client.get("/").text


def test_no_banner_while_the_key_has_longer_to_go(tmp_path):
    with TestClient(app_with(tmp_path, today=date(2027, 11, 15))) as client:
        sign_in(client)
        client.post("/settings/garmin/key", data={"key": KEY, "expires_on": "2027-11-30"})
        assert "Your Garmin key expires" not in client.get("/").text


def test_an_expired_key_says_so(tmp_path):
    with TestClient(app_with(tmp_path, today=date(2027, 12, 1))) as client:
        sign_in(client)
        client.post("/settings/garmin/key", data={"key": KEY, "expires_on": "2027-11-30"})
        client.post("/garmin/remind-later")
        page = client.get("/settings").text
    assert "Your Garmin key expired on November 30" in page and "Key expired" in page


def test_sync_saves_heart_rate_zones_for_training_load(tmp_path):

    store = store_with_key(tmp_path)
    garmin.sync(store, box(), lambda key: FakeGarmin(), TODAY, UTC, readiness.refresh)
    zones = hr_zones.heart_rate_zones(store)
    assert zones["default"].threshold() == 165
    assert zones["bike"] == hr_zones.HeartRateZones(threshold_hr=158, resting_hr=50)

    class NoZones(FakeGarmin):
        def get_heart_rate_zones(self):
            raise HttpError(status_code=404, method="GET", url="https://garmin.invalid/z", response_text="")

    garmin.sync(store, box(), lambda key: NoZones(), TODAY, UTC, readiness.refresh)  # a failure keeps the saved zones
    assert hr_zones.heart_rate_zones(store) == zones


def test_disconnect_forgets_the_key_and_stops_the_sync_but_keeps_what_was_synced(tmp_path, caplog):
    fake = FakeGarmin([activity(1, "running", TODAY)])
    with TestClient(app_with(tmp_path, fake)) as client:
        sign_in(client)
        store = client.app.state.store
        assert 'action="/settings/garmin/disconnect"' not in client.get("/settings/connections/garmin").text
        client.post("/settings/garmin/key", data={"key": KEY})
        client.post("/settings/jobs/garmin/run")
        synced = store.activities()
        assert synced and 'action="/settings/garmin/disconnect"' in client.get("/settings/connections/garmin").text
        job = client.app.state.jobs.jobs[garmin.JOB]
        assert job.on()
        r = client.post("/settings/garmin/disconnect", follow_redirects=False)
        assert r.headers["location"] == "/settings/connections/garmin?garmin_disconnected=true"
        page = client.get(r.headers["location"]).text
        assert store.saved_secret(garmin.KEY_NAME) is None and store.secret_ciphertext(garmin.KEY_NAME) is None
        assert "Garmin disconnected. The key is forgotten and the hourly sync stopped; what it synced stays." in page
        assert "Saved key ends in" not in page and "Connected" not in page
        assert "stopped: not connected" in client.get("/settings/connections").text and not job.on()
        # The synced activities and the sync history stay.
        assert store.activities() == synced and store.job_run(garmin.JOB) is not None
        assert client.app.state.jobs.status()[0]["next_run"] is None
    assert KEY not in caplog.text
