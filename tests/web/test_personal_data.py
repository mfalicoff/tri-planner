"""Export and delete all data, and personal values kept out of logs. Every value here is synthetic."""

import base64
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from forecasts import forecast_json
from icsfile import event, ics
from signin import PASSWORD, sign_in
from test_garmin import KEY, SERVER_SECRET, FakeGarmin, activity
from test_health_import import metric, payload, post
from test_macrofactor import workbook
from week_times import block

from tri_planner.core.logs import NoExceptionMessages, PathOnly
from tri_planner.core.secret_box import SecretBox
from tri_planner.core.settings import Location, Settings
from tri_planner.replanning import forecast_replan, notices
from tri_planner.replanning.service import ensure_solved
from tri_planner.sending import garmin_connect, notifications, send_workouts
from tri_planner.sources import (
    garmin,
    health_import,
    macrofactor,
    weather,
)
from tri_planner.training import links, workout_stats
from tri_planner.training.matching import actuals_for
from tri_planner.web import aerobic_page, agent_access, personal_data
from tri_planner.web.app import create_app
from tri_planner.web.today import is_over

TODAY = date(2027, 5, 12)
NOON = datetime(2027, 5, 12, 12, tzinfo=UTC)
MONDAY = date(2027, 5, 10)

# Distinctive synthetic values: none of them may reach a log.
HR = 151.37
POWER = 263.71
WEIGHT = 71.93
CARBS = 287.61
KCAL = 2468.3
LAT, LON = 47.1234, -8.7654
PLACE = Location(name="Synthville", latitude=LAT, longitude=LON)
INTERVALS_KEY = "synthIntervalsKey7788"
NOTIFY_TOPIC, NOTIFY_TOKEN = "synthTopicForMessages6621", "tk_synthTokenForMessages8832"
CALENDAR_LINK = "https://calendar.example/synthPrivateLink4455/k3Vd"
NOTE = "synthetic heavy legs <b>uphill</b>"
VALUES = [
    NOTE,
    "synthetic heavy legs",
    "151.37",
    "263.71",
    "71.93",
    "287.61",
    "2468.3",
    "47.1234",
    "-8.7654",
    "Synthville",
    KEY,
    INTERVALS_KEY,
    NOTIFY_TOPIC,
    NOTIFY_TOKEN,
    "synthPrivateLink4455",
    "Synthmatinee",
]


class Calendar:
    """intervals.icu's calendar, in memory."""

    def __init__(self) -> None:
        self.events: dict[str, dict] = {}

    def create(self, event: dict) -> str:
        self.events[str(len(self.events) + 1)] = event
        return str(len(self.events))

    def update(self, event_id: str, event: dict) -> None:
        self.events[event_id] = event

    def delete(self, event_id: str) -> None:
        self.events.pop(event_id, None)


class Phone:
    """Where notifications arrive."""

    def __init__(self, *where) -> None: ...

    def send(self, message) -> None: ...


class SyntheticGarmin(FakeGarmin):
    """The Garmin fake, with the distinctive values above in activities and daily health."""

    def get_daily_summaries(self, start_date, end_date):
        days = super().get_daily_summaries(start_date, end_date)
        for d in days["data"]:
            d["heartRate"]["restingValue"] = 47
        return days


def garmin_activities() -> list[dict]:
    return [
        activity(9001, "running", TODAY - timedelta(days=2), averageHR=HR, maxHR=HR + 20),
        activity(9002, "cycling", TODAY - timedelta(days=1), averagePower=POWER, maxPower=POWER + 100),
    ]


# In the middle of the night, so the week it is in is planned the same with or without it.
OWN_CALENDAR = ics(event("made-up", datetime(2027, 5, 15, 1), datetime(2027, 5, 15, 2), "Synthmatinee"))


def make_app(tmp_path, fake=None, fetch=None):
    app = create_app(
        tmp_path / "t.db",
        today=lambda: TODAY,
        secret_box=lambda: SecretBox(SERVER_SECRET),
        garmin_connect=lambda key: fake or SyntheticGarmin(garmin_activities()),
        watch_connect=lambda key: Calendar(),
        forecast_fetch=fetch or (lambda lat, lon: forecast_json(MONDAY)),
        now=lambda: NOON,
        read_calendar=lambda link: OWN_CALENDAR,
        open_channel=Phone,
    )
    app.state.jobs.now = lambda: NOON
    return app


def fill(c: TestClient) -> dict:
    """Every kind of data the app keeps, through the same routes and jobs a real instance uses."""
    store = c.app.state.store
    store.save_settings(Settings(location=PLACE, body_weight_kg=WEIGHT, show_planner_details=True))
    # The week planned ahead, from its Monday, as an instance's weeks are: a week solved for the first time on its
    # Wednesday leaves Monday and Tuesday empty, and the log below needs a session earlier this week.
    ensure_solved(store, MONDAY, through=MONDAY)
    # A finished season, as a race entered after the last one keeps it (`service.next_season`).
    store.save_past_season(
        Settings(race_name="Synthetic Sprint", race_date=date(2026, 9, 13), plan_start=date(2026, 6, 1))
    )
    assert c.post("/settings/garmin/key", data={"key": KEY, "expires_on": "2027-11-30"}).status_code == 200
    token = health_import.new_token(store)
    agent_access.new_token(store, agent_access.Scope.READ, NOON)
    day = f"{(TODAY - timedelta(days=1)).isoformat()} 00:00:00 +0000"
    body = payload(
        metric("dietary_energy", "kcal", (day, KCAL)),
        metric("carbohydrates", "g", (day, CARBS)),
        metric("weight_body_mass", "kg", (day, WEIGHT)),
    )
    assert post(c, body, token).status_code == 200
    d1 = TODAY - timedelta(days=3)
    book = workbook(
        [(d1, 2900, WEIGHT, WEIGHT, KCAL, 150, 70, CARBS, 9000)],
        [(d1, 3600, "Program (Legs #1)", "Back Squat", "Standard Set", 185, 5)],
        {d1: {"Quads": 2}},
        {d1: {"Quads": 1850}},
    )
    r = c.post("/settings/macrofactor/import", files={"file": ("export.xlsx", book, "application/octet-stream")})
    assert r.status_code == 200 and "Imported" in r.text
    assert c.post("/settings/watch", data={"how": "intervals", "key": INTERVALS_KEY}).status_code == 200
    r = c.post("/settings/calendars/add", data={"link": CALENDAR_LINK, "cal_name": "Mine", "cal_what": "busy"})
    assert r.status_code == 200 and "Calendar added." in r.text
    event_key = store.edits(MONDAY).calendar[0].key
    assert "1 hidden event" in c.post(f"/week/{MONDAY.isoformat()}/calendar/{event_key}/hide").text
    for job in (
        garmin.JOB,
        weather.FORECAST_JOB,
        forecast_replan.REPLAN_JOB,
        send_workouts.JOB,
        workout_stats.READ_LAPS_JOB,
        aerobic_page.READ_JOB,
    ):
        assert c.post(f"/api/jobs/{job}/run").json()["result"] == "ok", job
    r = block(c, MONDAY, 3, "17:30", "18:30")
    assert r.status_code == 200
    # A draft week: one session moved through Move…, the first whose sheet offers a time other than where it is (a
    # drop where it already is opens no draft). Which sessions the solver puts where varies with the machine's load,
    # and a session may have nowhere left to go this late in the week.
    week = c.get(f"/week/{MONDAY.isoformat()}").text
    for key in dict.fromkeys(re.findall(r'data-move="(s:[^"]+)"', week)):
        move = c.get(f"/week/{MONDAY.isoformat()}", params={"move": key}).text
        if where := re.search(r'name="where" value="([^"]+)">', move):
            break
    else:
        pytest.fail("no session's Move… sheet offers a time")
    day = re.search(r'name="day" value="(\d)"', move).group(1)
    r = c.post(f"/week/{MONDAY.isoformat()}/draft/move", data={"key": key, "day": day, "where": where.group(1)})
    assert r.status_code == 200 and store.draft(MONDAY) is not None
    # A session logged by hand: the first this week that is over (one today once it has ended by noon, the app's
    # clock) and that nothing synced shows done, skipped. Which days hold sessions, and whether today's is over,
    # depends on the week the solver picks: its callers pin it (`one_worker`), as not every equally good week has one.
    schedule = store.schedule(MONDAY)
    actuals = actuals_for(store, schedule, TODAY)
    noon = NOON.hour * 60 + NOON.minute
    past = [
        p
        for p in schedule.placements
        if is_over(p, MONDAY + timedelta(days=p.day), TODAY, noon) and not actuals.session(p).done
    ]
    r = c.post(f"/session/{MONDAY.isoformat()}/{past[0].session.id}/log", data={"how": "skipped"})
    assert r.status_code == 200
    # A synced activity linked by hand to a session of the week (Link to a planned session…).
    done = next(a for a in store.activities() if links.in_week(a, MONDAY, store.settings().zone()))
    linked = {"activity": links.activity_key(done), "session": schedule.placements[-1].session.id}
    assert c.post(f"/week/{MONDAY.isoformat()}/link", data=linked).status_code == 200
    # How a synced activity felt, with the athlete's own words.
    felt = {"effort": "7", "note": NOTE}
    assert c.post(f"/activity/{done.source}/{done.source_id}/feel", data=felt).status_code == 200
    # Notifications, with a key about to expire told.
    notify = {"server": "https://ntfy.example", "topic": NOTIFY_TOPIC, "token": NOTIFY_TOKEN, "sync": "on"}
    assert "Notifications are on." in c.post("/settings/notifications", data=notify).text
    soon = (TODAY + timedelta(days=5)).isoformat()
    assert c.post("/settings/garmin/key", data={"key": KEY, "expires_on": soon}).status_code == 200
    assert c.post(f"/api/jobs/{notifications.JOB}/run").json()["result"] == "ok"
    assert c.get("/season").status_code == 200  # reads the FIT files for training load
    return {"token": token}


@pytest.fixture
def full(tmp_path, one_worker):
    one_worker(0)  # a week with a session over by the app's noon that nothing synced, for `fill` to log by hand
    with TestClient(make_app(tmp_path)) as c:
        sign_in(c)
        c.extra = fill(c)
        garmin_connect._save(c.app.state.store, garmin_connect.Sent("2027-05-10/swim-1", "1001", date(2027, 5, 10)))
    yield c


def table_counts(store) -> dict[str, int]:
    return {
        t: store.db.execute(f'select count(*) from "{t}"').fetchone()[0] for t in personal_data.table_names(store.db)
    }


# Every table is accounted for


def test_every_table_is_listed_for_export_and_delete(tmp_path):
    app = make_app(tmp_path)
    found = set(personal_data.table_names(app.state.store.db))
    assert found == set(personal_data.TABLES), "list each new table in personal_data.TABLES"


def test_the_filled_instance_has_rows_in_every_table(full):
    counts = table_counts(full.app.state.store)
    assert all(counts.values()), {t: n for t, n in counts.items() if not n}


# Export


def test_download_everything_as_one_json_file(full):
    r = full.get("/settings/data/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["content-disposition"] == f'attachment; filename="tri-planner-export-{TODAY.isoformat()}.json"'
    assert r.headers["cache-control"] == "no-store"
    data = r.json()
    assert data["format"] == "tri-planner-export" and data["version"] == 1
    tables = data["tables"]
    counts = table_counts(full.app.state.store)
    for name, spec in personal_data.TABLES.items():
        if not spec.secret:
            assert len(tables[name]) == counts[name], name
    # Settings and plans, readable rather than as strings
    [settings] = tables["settings"]
    assert settings["json"]["body_weight_kg"] == WEIGHT and settings["json"]["location"]["name"] == "Synthville"
    assert tables["schedules"][0]["json"]["placements"]
    assert any(e["json"] for e in tables["week_edits"])
    # Activities with their FIT files, health and nutrition
    runs = {a["source_id"]: a for a in tables["activities"]}
    assert runs["9001"]["avg_hr"] == HR
    assert base64.b64decode(runs["9001"]["fit_base64"]) == b"FIT 9001"
    assert "fit" not in runs["9001"]
    [felt] = tables["activity_feels"]
    assert (felt["effort"], felt["note"]) == (7, NOTE)
    assert any(h["resting_hr"] == 47 for h in tables["health_days"])
    assert any(n["carbohydrate_g"] == CARBS for n in tables["nutrition_days"])
    assert tables["strength_sets"] and tables["strength_days"] and tables["readiness_days"]


def test_the_export_says_which_secrets_are_set_and_never_holds_them(full):
    store = full.app.state.store
    text = full.get("/settings/data/export").text
    data = json.loads(text)
    assert data["secrets"] == {
        "agent_tokens": [{"name": "read", "set": True}],
        "auth": [{"set": True}],
        "import_tokens": [{"name": health_import.TOKEN_NAME, "set": True}],
        "secrets": [
            {"name": f"calendar:{store.calendars()[0].id}", "set": True},
            {"name": garmin.KEY_NAME, "set": True},
            {"name": send_workouts.KEY_NAME, "set": True},
            {"name": notifications.TOKEN_NAME, "set": True},
            {"name": notices.TOPIC_NAME, "set": True},
        ],
    }
    assert not {"auth", "secrets", "import_tokens", "agent_tokens"} & set(data["tables"])
    token_hash = store.db.execute("select token_hash from import_tokens").fetchone()[0]
    ciphertext = store.secret_ciphertext(garmin.KEY_NAME)
    secrets = (KEY, KEY[-4:], ciphertext, full.extra["token"], token_hash, store.password_hash(), PASSWORD)
    for secret in (
        *secrets,
        INTERVALS_KEY,
        NOTIFY_TOPIC,
        NOTIFY_TOKEN,
        "synthPrivateLink4455",
        *store.db.execute("select token_hash, last4 from agent_tokens").fetchone(),
        store.secret_ciphertext(send_workouts.KEY_NAME),
    ):
        assert secret not in text


def test_a_table_the_export_doesnt_know_is_left_out(full):
    store = full.app.state.store
    store.db.execute("create table future_secret (value text)")
    store.db.execute("insert into future_secret values ('synthetic-unlisted-value')")
    store.db.commit()
    text = full.get("/settings/data/export").text
    assert "future_secret" not in text and "synthetic-unlisted-value" not in text


def test_the_export_needs_a_session(tmp_path):
    with TestClient(make_app(tmp_path)) as c:
        sign_in(c)
        c.cookies.clear()
        r = c.get("/settings/data/export", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/sign-in")


# Delete synced data


def test_delete_asks_first_with_what_it_deletes(full):
    page = full.get("/settings/data/delete").text
    assert "Delete all synced data?" in page
    assert "This deletes 3 activities, " in page and "days of health data and " in page
    assert "Type <strong>delete</strong> to confirm" in page
    assert 'action="/settings/data/delete"' in page and 'href="/settings/app#data"' in page


def test_delete_needs_the_word(full):
    before = table_counts(full.app.state.store)
    r = full.post("/settings/data/delete", data={"confirm": "yes"})
    assert r.status_code == 400 and "Type delete to confirm." in r.text
    assert table_counts(full.app.state.store) == before


def test_delete_synced_data_keeps_the_plan_and_settings(full):
    store = full.app.state.store
    synced_through = store.state(garmin.SYNCED_THROUGH)
    r = full.post("/settings/data/delete", data={"confirm": " Delete "}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/settings/app?deleted=true"
    counts = table_counts(store)
    for name, spec in personal_data.TABLES.items():
        assert (counts[name] == 0) == spec.synced, name
    for key in personal_data.SYNCED_STATE:
        assert store.state(key) is None, key
    assert store.state(garmin.SYNCED_THROUGH) == synced_through  # the sync carries on from today
    assert store.settings().body_weight_kg == WEIGHT and store.saved_secret(garmin.KEY_NAME)
    assert macrofactor.last_import(store) is None
    page = full.get(r.headers["location"]).text
    assert "Synced data deleted. Your plan and settings stay." in page
    # FIT files went with their activities, and nothing is left in the file's free pages.
    raw = (store.path and open(store.path, "rb").read()) or b""
    assert b"FIT 9001" not in raw and b"Synthetic running" not in raw


# Reset


def test_reset_asks_first_and_needs_its_word(full):
    page = full.get("/settings/data/reset").text
    assert "Reset this instance?" in page and "Type <strong>reset</strong> to confirm" in page
    assert "deletes your plan, settings, password and keys" in page
    r = full.post("/settings/data/reset", data={"confirm": "delete"})
    assert r.status_code == 400 and full.app.state.store.password_hash()


def test_reset_deletes_everything_and_starts_the_setup(full):
    store = full.app.state.store
    r = full.post("/settings/data/reset", data={"confirm": "reset"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert not any(table_counts(store).values())
    assert not store.is_set_up() and store.password_hash() is None
    assert full.get("/settings", follow_redirects=False).headers["location"] == "/setup"
    raw = open(store.path, "rb").read()
    assert b"Synthville" not in raw and b"FIT 9001" not in raw


def test_delete_and_reset_are_refused_from_other_sites(full):
    for path in ("/settings/data/delete", "/settings/data/reset"):
        r = full.post(path, data={"confirm": path.rsplit("/", 1)[1]}, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403
    assert all(table_counts(full.app.state.store).values())


# The Settings section and Sign out


def test_settings_shows_export_and_delete_and_sign_out(full):
    page = full.get("/settings/app").text
    assert '<section aria-labelledby="a-data" id="data">' in page and "Your data" in page
    assert 'href="/settings/data/export"' in page
    assert 'href="/settings/data/delete"' in page and 'href="/settings/data/reset"' in page
    assert '<form method="post" action="/sign-out">' in page
    assert '<form method="post" action="/sign-out">' in full.get("/settings").text  # on the index too


def test_sign_out_from_settings(full):
    r = full.post("/sign-out", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/sign-in"
    assert full.get("/settings", follow_redirects=False).headers["location"].startswith("/sign-in")


# Logs: what ran and whether it worked, never the values


def test_syncs_and_imports_keep_values_out_of_the_logs(tmp_path, caplog, one_worker):
    one_worker(0)  # as `full`
    caplog.set_level(logging.DEBUG)
    with TestClient(make_app(tmp_path)) as c:
        sign_in(c)
        fill(c)
    assert "Garmin sync: " in caplog.text  # what ran is logged
    for value in VALUES:
        assert value not in caplog.text, value


def test_failing_syncs_log_what_failed_without_the_values(tmp_path, caplog):
    class Broken(SyntheticGarmin):
        def search_activities(self, **kw):
            raise ValueError(f"unexpected heart rate {HR} and weight {WEIGHT}")

    def broken_fetch(lat, lon):
        raise RuntimeError(f"cannot reach https://forecast.invalid/?latitude={lat}&longitude={lon}")

    caplog.set_level(logging.DEBUG)
    with TestClient(make_app(tmp_path, fake=Broken(), fetch=broken_fetch)) as c:
        sign_in(c)
        c.app.state.store.save_settings(Settings(location=PLACE))
        c.post("/settings/garmin/key", data={"key": KEY})
        for job in (garmin.JOB, weather.FORECAST_JOB):
            assert c.post(f"/api/jobs/{job}/run").json()["result"] == "failed"
    assert "Job garmin failed: ValueError" in caplog.text
    assert "Job forecast failed: RuntimeError" in caplog.text
    assert "Traceback" not in caplog.text  # where it failed, as frames, but not the exception's message
    for value in VALUES:
        assert value not in caplog.text, value


def test_access_logs_drop_query_strings():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5", "GET", "/x?w=71.93", "1.1", 200),
        None,
    )
    assert PathOnly().filter(record) and record.getMessage() == '127.0.0.1:5 - "GET /x HTTP/1.1" 200'


def test_server_errors_log_the_exception_type_not_its_message():
    try:
        raise ValueError(f"weight {WEIGHT}")
    except ValueError:
        import sys

        record = logging.LogRecord(
            "uvicorn.error", logging.ERROR, "", 0, "Exception in ASGI application", None, sys.exc_info()
        )
    assert NoExceptionMessages().filter(record)
    assert record.exc_info is None and "ValueError" in record.getMessage() and "71.93" not in record.getMessage()


def test_export_on_an_in_memory_store():
    app = create_app(":memory:", today=lambda: TODAY)
    with TestClient(app) as c:
        sign_in(c)
        data = c.get("/settings/data/export").json()
    assert data["tables"]["settings"] == [] and data["secrets"]["auth"] == [{"set": True}]


def test_the_export_reads_one_snapshot(tmp_path):
    app = make_app(tmp_path)
    store = app.state.store
    store.save_settings(Settings())
    response = personal_data.export_response(store, TODAY, NOON)
    store.save_settings(Settings(body_weight_kg=WEIGHT))  # written after the download started

    async def read() -> bytes:
        return b"".join([chunk async for chunk in response.body_iterator])

    import asyncio

    data = json.loads(asyncio.run(read()))
    assert data["tables"]["settings"][0]["json"]["body_weight_kg"] is None
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".export-")] == []


def test_the_data_card_has_the_danger_border():
    from pathlib import Path

    import tri_planner

    css = (Path(tri_planner.__file__).parent / "static" / "settings.css").read_text()
    assert ".danger-zone { border-color: color-mix(in srgb, var(--bad) 35%, var(--line)); }" in css
