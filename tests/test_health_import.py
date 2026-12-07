"""Apple Health import through Health Auto Export. Every payload here is synthetic."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner import health_import as hi
from tri_planner.app import create_app
from tri_planner.store import Store

TODAY = date(2027, 2, 16)


def metric(name: str, units: str, *points: tuple[str, float]) -> dict:
    return {"name": name, "units": units, "data": [{"date": d, "qty": q, "source": "Synthetic"} for d, q in points]}


def payload(*metrics: dict) -> dict:
    return {"data": {"metrics": list(metrics), "workouts": []}}


DAY = "2027-02-15 00:00:00 -0500"
FULL_DAY = payload(
    metric("dietary_energy", "kcal", (DAY, 2400)),
    metric("carbohydrates", "g", (DAY, 300)),
    metric("protein", "g", (DAY, 140)),
    metric("total_fat", "g", (DAY, 70)),
    metric("weight_body_mass", "kg", ("2027-02-15 07:10:00 -0500", 74.2)),
    metric("step_count", "count", (DAY, 9000)),
)


@pytest.fixture
def store() -> Store:
    s = Store(":memory:")
    hi.ensure_tables(s)
    return s


@pytest.fixture
def client(tmp_path) -> TestClient:
    return TestClient(create_app(tmp_path / "t.db", today=lambda: TODAY))


def post(client: TestClient, body, token: str | None, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = body if isinstance(body, bytes) else json.dumps(body)
    return client.post("/api/health", content=data, headers={"Content-Type": "application/json", **headers}, **kw)


# Parsing


def test_parses_a_daily_summary_and_ignores_unknown_metrics():
    days, fields = hi.parse(FULL_DAY)
    assert days == [hi.NutritionDay(hi.SOURCE, date(2027, 2, 15), 2400, 300, 140, 70, 74.2)]
    assert fields[date(2027, 2, 15)] == set(hi.FIELDS)


def test_sums_food_samples_and_averages_weight_per_day():
    days, _ = hi.parse(
        payload(
            metric("dietary_energy", "kcal", ("2027-02-15 08:00:00 -0500", 500), ("2027-02-15 19:30:00 -0500", 900)),
            metric("weight_body_mass", "kg", ("2027-02-15 07:00:00 -0500", 74.0), ("2027-02-15 21:00:00 -0500", 75.0)),
            metric("protein", "g", ("2027-02-16 08:00:00 -0500", 30)),
        )
    )
    assert [(d.day, d.calories_kcal, d.weight_kg, d.protein_g) for d in days] == [
        (date(2027, 2, 15), 1400, 74.5, None),
        (date(2027, 2, 16), None, None, 30),
    ]


def test_uses_the_calendar_day_written_not_utc():
    # 23:30 in UTC-5 is the next day in UTC; the athlete ate it on the 15th.
    days, _ = hi.parse(payload(metric("dietary_energy", "kcal", ("2027-02-15 23:30:00 -0500", 300))))
    assert days[0].day == date(2027, 2, 15)


def test_converts_units():
    days, _ = hi.parse(
        payload(
            metric("dietary_energy", "kJ", (DAY, 4184)),
            metric("weight_body_mass", "lb", (DAY, 165)),
            metric("protein", "mg", (DAY, 120000)),
        )
    )
    d = days[0]
    assert d.calories_kcal == pytest.approx(1000)
    assert d.weight_kg == pytest.approx(74.84, abs=0.01)
    assert d.protein_g == pytest.approx(120)


def test_is_tolerant_of_other_shapes():
    days, _ = hi.parse(
        {
            "metrics": [
                {"name": "Dietary Energy", "units": "kcal", "data": [{"date": "2027-02-15T00:00:00Z", "qty": "2100"}]},
                {"name": "Total Fat", "data": [{"start": "2027-02-15", "value": 60}]},
                {"name": "protein", "units": "furlongs", "data": [{"date": DAY, "qty": 50}]},  # unknown unit
                {"name": "carbohydrates", "units": "g", "data": [{"date": "yesterday", "qty": 10}, {"qty": 5}]},
                {"name": "weight_body_mass", "units": "kg", "data": [{"date": DAY, "qty": None}, "junk"]},
                {"name": "body_mass", "units": "kg", "data": [{"date": DAY, "qty": -3}, {"date": DAY, "qty": True}]},
                "not a metric",
                {"name": "dietary_energy", "data": "not a list"},
            ]
        }
    )
    assert days == [hi.NutritionDay(hi.SOURCE, date(2027, 2, 15), calories_kcal=2100, fat_g=60)]
    for junk in (None, 3, "text", [], {"data": None}, {"data": {"metrics": "x"}}):
        assert hi.parse(junk) == ([], {})


# Storage


def test_posting_a_day_again_replaces_only_the_metrics_it_sends(store):
    hi.save_days(store, *hi.parse(FULL_DAY))
    hi.save_days(store, *hi.parse(payload(metric("dietary_energy", "kcal", (DAY, 2600)))))
    hi.save_days(store, *hi.parse(payload(metric("weight_body_mass", "kg", (DAY, 73.9)))))
    [day] = hi.nutrition_days(store)
    assert (day.calories_kcal, day.carbohydrate_g, day.protein_g, day.fat_g, day.weight_kg) == (
        2600,
        300,
        140,
        70,
        73.9,
    )
    assert hi.last_received(store) is not None


def test_only_the_token_hash_is_stored(store):
    assert not hi.check_token(store, "anything")
    token = hi.new_token(store)
    assert len(token) >= 40
    assert hi.check_token(store, token)
    assert not hi.check_token(store, token[:-1] + ("a" if token[-1] != "a" else "b"))
    assert not hi.check_token(store, "")
    assert not hi.check_token(store, None)
    stored = store.db.execute("select token_hash, last4 from import_tokens").fetchall()
    assert stored == [(hi._hash(token), token[-4:])]
    assert token not in json.dumps(stored).replace(token[-4:], "")
    # A new token stops the old one.
    second = hi.new_token(store)
    assert hi.check_token(store, second) and not hi.check_token(store, token)


def test_status_says_receiving_for_two_days(store):
    now = datetime(2027, 2, 16, 12, tzinfo=UTC)
    assert not hi.status(store, now).receiving
    hi.new_token(store)
    hi.save_days(store, *hi.parse(FULL_DAY))
    last = hi.last_received(store)
    assert hi.status(store, last + timedelta(hours=1)).receiving
    assert not hi.status(store, last + timedelta(days=3)).receiving


def test_last_data_text():
    now = datetime(2027, 2, 16, 12, tzinfo=UTC)
    assert hi.last_data_text(None, now, UTC) is None
    assert hi.last_data_text(datetime(2027, 2, 16, 7, 10, tzinfo=UTC), now, UTC) == "today 7:10"
    assert hi.last_data_text(datetime(2027, 2, 15, 21, 0, tzinfo=UTC), now, UTC) == "yesterday 21:00"


# The endpoint


def test_endpoint_refuses_requests_without_the_token(client):
    assert post(client, FULL_DAY, None).status_code == 401  # no token set yet, none sent
    sign_in(client)
    token = hi.new_token(client.app.state.store)
    client.cookies.clear()
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}):
        r = client.post("/api/health", json=FULL_DAY, headers=headers)
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"
    assert hi.nutrition_days(client.app.state.store) == []
    assert post(client, FULL_DAY, token).status_code == 200


def test_a_session_alone_does_not_open_the_endpoint(client):
    sign_in(client)
    assert client.post("/api/health", json=FULL_DAY).status_code == 401


def test_endpoint_stores_days_without_a_session(client):
    token = hi.new_token(client.app.state.store)
    r = post(client, FULL_DAY, token)
    assert r.status_code == 200 and r.json() == {"days": 1}
    [day] = hi.nutrition_days(client.app.state.store)
    assert day.calories_kcal == 2400 and day.weight_kg == 74.2
    # Batches with nothing we read are fine.
    assert post(client, payload(metric("step_count", "count", (DAY, 1))), token).json() == {"days": 0}


def test_endpoint_rejects_bad_json_and_huge_bodies(client, monkeypatch):
    token = hi.new_token(client.app.state.store)
    assert post(client, b"{not json", token).status_code == 400
    assert post(client, b"\xff\xfe", token).status_code == 400
    monkeypatch.setattr(hi, "MAX_BODY_BYTES", 100)
    assert post(client, FULL_DAY, token).status_code == 413


def test_other_api_paths_still_need_a_session(client):
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/healthz").status_code == 401


# Settings


def test_settings_shows_url_and_creates_a_token_shown_once(client):
    sign_in(client)
    page = client.get("/settings", headers={"x-forwarded-proto": "https", "x-forwarded-host": "tri.example.net"})
    assert "Apple Health, through Health Auto Export" in page.text
    assert "https://tri.example.net/api/health" in page.text
    assert "Create token" in page.text and "Receiving" not in page.text

    r = client.post("/settings/health/token")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    status = hi.token_status(client.app.state.store)
    token = r.text.split('id="health-token">')[1].split("<")[0]
    assert token.endswith(status.last4) and hi.check_token(client.app.state.store, token)

    again = client.get("/settings").text
    assert token not in again
    assert f"••••••••••••{status.last4}" in again and "New token" in again
    assert "No data yet" in again

    post(client, FULL_DAY, token)
    again = client.get("/settings").text
    assert "Receiving" in again and "Last data " in again


def test_token_form_is_protected_from_other_sites(client):
    sign_in(client)
    r = client.post("/settings/health/token", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert hi.token_status(client.app.state.store) is None
