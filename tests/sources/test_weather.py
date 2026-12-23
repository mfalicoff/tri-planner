import io
import json
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from forecasts import EXTREME_COLD, FREEZING_RAIN, HEAVY_SNOW, RAIN, STORM, WIND, forecast_json
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import Facility, FacilityHours, Location, Settings, TimeRange, parse_ranges
from tri_planner.planning import conditions
from tri_planner.planning.conditions import Condition, Forecast, format_span, hour_weather, span_weather
from tri_planner.planning.options import _options
from tri_planner.planning.plan import season, sessions_for, week_for
from tri_planner.planning.planner import plan_week
from tri_planner.planning.sessions import Sport
from tri_planner.planning.week_types import ScheduleRequest
from tri_planner.replanning import forecast_replan
from tri_planner.replanning.service import solve_week
from tri_planner.sources import weather
from tri_planner.sources.weather import parse_open_meteo
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app

MAY = date(2027, 5, 10)  # a Monday, in the months rides go outdoors
PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)


def located(**update) -> Settings:
    return Settings(location=PLACE, **update)


def forecast(start: date = MAY, tz: str = "UTC", bad: dict | None = None, fetched: datetime | None = None) -> Forecast:
    return parse_open_meteo(forecast_json(start, tz=tz, bad=bad), fetched or datetime.now(UTC), 10.0, 20.0)


def may_week(settings: Settings):
    return week_for(settings, MAY)


# Opening hours


def test_a_place_is_open_for_its_longest_stretch_inside_the_window():
    s = Settings()
    morning, midday, evening = s.windows(0)
    assert s.open_minutes(0, morning.span, Facility.POOL) == 75  # 6:00–8:30 in 6:00–7:15
    assert s.open_minutes(0, midday.span, Facility.POOL) == 60  # 11:30–13:30 in 12:00–13:00
    assert s.open_minutes(0, evening.span, Facility.POOL) == 0
    assert s.open_minutes(5, s.windows(5)[0].span, Facility.POOL) == 180  # 7:00–10:00 in 7:00–12:00
    # Two stretches inside one span: the ranges are both, the minutes the longer.
    day = TimeRange(start=time(6), end=time(14))
    assert [str(r) for r in s.open_ranges(0, day, Facility.POOL)] == ["6:00–8:30", "11:30–13:30"]
    assert s.open_minutes(0, day, Facility.POOL) == 150


def short_pool_hours(**update) -> Settings:
    facilities = Settings().facilities | {
        Facility.POOL: FacilityHours(weekdays=parse_ranges("6:00–6:45"), weekends=parse_ranges("7:00–8:00")),
        Facility.GYM: FacilityHours(weekdays=parse_ranges("17:30–18:15"), weekends=parse_ranges("17:30–18:15")),
    }
    return Settings(facilities=facilities, **update)


def test_sessions_fit_inside_the_opening_hours_not_just_the_window():
    settings = short_pool_hours()
    # The pool is open in the weekday morning window, but only for 45 minutes.
    assert settings.open_minutes(0, settings.windows(0)[0].span, Facility.POOL) == 45
    week = season(settings)[8]
    sessions = sessions_for(settings, week)
    long_swims = [s for s in sessions if s.sport is Sport.SWIM and s.minutes > 45]
    assert long_swims, "the week needs a swim longer than the pool is open"
    options = _options(settings, ScheduleRequest(week_start=week.start, sessions=sessions))
    for o in options:
        if o.session.sport is Sport.SWIM and o.day < 5:
            assert o.minutes <= 45, (o.session.name, o.day, o.window, o.minutes)
        if o.session.sport is Sport.STRENGTH:
            assert o.minutes <= 45


def test_the_opening_hours_rule_holds_on_a_run_of_weeks():
    settings = short_pool_hours(home_trainer=False)
    previous = None
    for week in season(settings)[4:10]:
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule)
        for p in schedule.placements:
            if p.session.sport in (Sport.BIKE, Sport.BRICK) and p.indoor:
                assert p.minutes <= 45, "indoor rides fit the gym hours without a home trainer"
        previous = schedule


# From the forecast to penalties


@pytest.mark.parametrize(
    ("bad", "condition", "penalty"),
    [
        (RAIN, Condition.RAIN, 3),
        (STORM, Condition.STORM, 5),
        (WIND, Condition.WIND, 5),
        (HEAVY_SNOW, Condition.SNOW, 6),
        (EXTREME_COLD, Condition.COLD, 6),
        (FREEZING_RAIN, Condition.FREEZING_RAIN, 8),
    ],
)
def test_each_threshold_sets_its_penalty(bad, condition, penalty):
    settings = located()
    w = hour_weather(settings, forecast(bad={(MAY, 7): bad}), MAY, MAY)
    assert set(w) == {(0, 7)}
    assert (w[(0, 7)].condition, w[(0, 7)].penalty) == (condition, penalty)


def test_the_worst_hour_in_the_sessions_own_hours_wins_and_the_reason_gives_the_hours():
    settings = located()
    bad = {(MAY, 6): RAIN, (MAY, 7): FREEZING_RAIN, (MAY, 8): RAIN, (MAY, 5): STORM}
    hours = hour_weather(settings, forecast(bad=bad), MAY, MAY)
    w = span_weather(hours, 0, 6 * 60, 9 * 60)
    assert w is not None and w.penalty == 8
    # The storm at 5:00 is before the session; the bad hours inside it are 6:00 to 9:00.
    assert w.reason == "Freezing rain forecast 6:00–9:00."
    # A session from 6:00 to 7:30 has the freezing rain until it ends; one from 9:00 has none.
    assert span_weather(hours, 0, 6 * 60, 7 * 60 + 30).reason == "Freezing rain forecast 6:00–7:30."
    assert span_weather(hours, 0, 9 * 60, 10 * 60) is None
    assert span_weather(hours, 0, 8 * 60 + 30, 10 * 60).penalty == 3  # only the rain at 8:00


def test_thresholds_come_from_settings():
    settings = located()
    settings.weather.rain_probability = 90
    settings.weather.rain_mm_per_hour = 5.0
    assert hour_weather(settings, forecast(bad={(MAY, 7): RAIN}), MAY, MAY) == {}
    settings.weather.rain_penalty = 7
    settings.weather.rain_probability = 50
    assert hour_weather(settings, forecast(bad={(MAY, 7): RAIN}), MAY, MAY)[(0, 7)].penalty == 7


def test_days_more_than_3_days_ahead_count_half_and_past_days_none():
    settings = located()
    bad = {MAY + timedelta(days=d): FREEZING_RAIN for d in range(7)}
    w = hour_weather(settings, forecast(bad=bad), MAY, MAY + timedelta(days=1))
    assert not [k for k in w if k[0] == 0]  # Monday is over
    assert [w[(d, 17)].penalty for d in range(1, 7)] == [8, 8, 8, 8, 4, 4]


def test_hours_are_read_in_the_athletes_time_zone():
    settings = located(timezone="America/Toronto")
    w = hour_weather(settings, forecast(tz="America/Toronto", bad={(MAY, 18): STORM}), MAY, MAY)
    assert set(w) == {(0, 18)}
    assert span_weather(w, 0, 17 * 60, 19 * 60).reason == "Thunderstorms forecast 18:00–19:00."
    # The same storm in UTC is 14:00 in Toronto (UTC-4 in May): outside the evening.
    w = hour_weather(settings, forecast(tz="UTC", bad={(MAY, 18): STORM}), MAY, MAY)
    assert set(w) == {(0, 14)} and span_weather(w, 0, 17 * 60, 19 * 60) is None


def test_the_forecast_is_used_only_for_the_athletes_place_and_while_fresh():
    now = datetime(2027, 5, 10, 12, tzinfo=UTC)
    f = forecast(fetched=now - timedelta(hours=3))
    assert f.for_settings(located(), now) is f
    assert f.for_settings(Settings(), now) is None
    moved = Location(name="Elsewhere", latitude=11.0, longitude=20.0)
    assert f.for_settings(Settings(location=moved), now) is None
    assert f.for_settings(located(), now + timedelta(hours=22)) is None


def test_a_saved_forecast_reads_back_the_same(tmp_path):
    f = forecast(bad={(MAY, 7): FREEZING_RAIN})
    assert Forecast.from_json(f.to_json()) == f


# Fetching


def test_the_forecast_request_sends_only_the_coordinates(monkeypatch):
    seen = []

    def fake_urlopen(request, timeout):
        seen.append(request.full_url)
        return io.BytesIO(json.dumps(forecast_json(MAY)).encode())

    monkeypatch.setattr(weather, "urlopen", fake_urlopen)
    data = weather.open_meteo_fetch(10.0, 20.0)
    assert len(data["hourly"]["time"]) == 16 * 24
    url = urlparse(seen[0])
    assert url.netloc == "api.open-meteo.com"
    query = parse_qs(url.query)
    assert set(query) == {"latitude", "longitude", "hourly", "forecast_days", "timeformat"}
    assert query["latitude"] == ["10.0000"] and query["forecast_days"] == ["16"]
    assert set(query["hourly"][0].split(",")) >= {"precipitation_probability", "snowfall", "weather_code"}


def test_a_failed_fetch_does_not_repeat_the_coordinates(monkeypatch):
    from urllib.error import URLError

    def broken(request, timeout):
        raise URLError(f"cannot reach {request.full_url}")

    monkeypatch.setattr(weather, "urlopen", broken)
    with pytest.raises(weather.ForecastError) as e:
        weather.open_meteo_fetch(10.123, 20.456)
    assert "10.123" not in str(e.value) and e.value.__cause__ is None


def test_no_place_means_no_fetch(tmp_path):
    store = Store(tmp_path / "db")
    calls = []
    assert weather.refresh(store, lambda lat, lon: calls.append(1) or {}) is None
    assert calls == [] and store.state(weather.STATE_KEY) is None


# Moving sessions


def outdoor_early(schedule, last_day: int = 3):
    return [p for p in schedule.placements if not p.indoor and p.session.endurance and p.day <= last_day]


def test_bad_weather_moves_a_session_and_says_why(tmp_path):
    settings = located()
    week = may_week(settings)
    first = plan_week(settings, week)
    target = next(p for p in first.placements if not p.indoor and p.session.sport is Sport.RUN)
    w = hour_weather(settings, forecast(bad={MAY + timedelta(days=target.day): FREEZING_RAIN}), MAY, MAY)
    second = plan_week(
        settings,
        week,
        last_solve=first,
        weather=conditions.penalties(w),
        weather_reasons=conditions.reasons(w),
    )
    assert_hard_rules(settings, second)
    moved = next(p for p in second.placements if p.session.id == target.session.id)
    assert moved.indoor or moved.day != target.day
    day = (MAY + timedelta(days=target.day)).strftime("%A")
    assert moved.weather_change.startswith(f"{day}: {target.session.name} moved")
    assert moved.weather_reason.startswith("Freezing rain forecast")
    # Sessions the weather didn't touch say nothing.
    days_before = {p.session.id: p.day for p in first.placements}
    assert all(p.weather_change is None for p in second.placements if days_before.get(p.session.id) != target.day)

    # A re-solve that leaves it there keeps saying why it moved.
    third = plan_week(settings, week, last_solve=second, weather=conditions.penalties(w))
    again = next(p for p in third.placements if p.session.id == target.session.id)
    assert (again.day, again.window, again.start, again.indoor) == (moved.day, moved.window, moved.start, moved.indoor)
    assert again.weather_change == moved.weather_change


def test_the_evening_replan_moves_outdoor_sessions_in_the_next_3_days_only_when_the_forecast_crossed(tmp_path):
    store = Store(tmp_path / "db")
    settings = located()
    store.save_settings(settings)
    week = may_week(settings)
    first = solve_week(store, week, MAY)
    assert outdoor_early(first), "the week needs outdoor sessions early on"
    later = {(p.session.id, p.day, p.window, p.start, p.indoor) for p in first.placements if p.day > 3}

    # A calm forecast changes nothing.
    weather.refresh(store, lambda lat, lon: forecast_json(MAY))
    assert forecast_replan.evening_replan(store, MAY) == []

    bad = {MAY + timedelta(days=d): FREEZING_RAIN for d in range(4)}
    weather.refresh(store, lambda lat, lon: forecast_json(MAY, bad=bad))
    assert forecast_replan.evening_replan(store, MAY) == [MAY]
    after = store.schedule(MAY)
    assert_hard_rules(settings, after)
    assert all(p.weather_penalty > 0 for p in outdoor_early(after)), "outdoors in freezing rain only as a trade-off"
    assert any(p.weather_change for p in after.placements)
    # Days after the next 3 keep their sessions.
    assert later <= {(p.session.id, p.day, p.window, p.start, p.indoor) for p in after.placements}
    # Nothing crossed since that solve: no second re-plan.
    assert forecast_replan.evening_replan(store, MAY) == []


def test_the_evening_replan_does_nothing_without_a_forecast(tmp_path):
    store = Store(tmp_path / "db")
    store.save_settings(located())
    solve_week(store, may_week(store.settings()), MAY)
    assert forecast_replan.evening_replan(store, MAY) == []


# In the app


@pytest.fixture
def weather_client(tmp_path):
    state = {"bad": {}}
    app = create_app(
        tmp_path / "test.db",
        today=lambda: MAY,
        forecast_fetch=lambda lat, lon: forecast_json(MAY, bad=state["bad"]),
    )
    with TestClient(app) as c:
        sign_in(c)
        c.app.state.store.save_settings(located())
        c.state = state
        yield c


def test_the_app_fetches_the_forecast_every_3_hours_and_replans_at_6_pm(weather_client):
    jobs = {j["name"]: j for j in weather_client.get("/api/jobs").json()["jobs"]}
    assert jobs["forecast"]["every_seconds"] == 3 * 3600
    assert jobs["replan"]["at"] == "18:00"


def test_the_week_shows_the_forecast_per_day_and_weather_changes(weather_client):
    c = weather_client
    r = c.get("/week/2027-05-10")
    assert 'class="wx"' not in r.text and "None this week." in r.text
    assert c.post("/api/jobs/forecast/run").json()["result"] == "ok"
    r = c.get("/week/2027-05-10")
    assert r.text.count('class="wx"') == 7 and "i-sun" in r.text and "12°" in r.text

    c.state["bad"] = {MAY + timedelta(days=d): FREEZING_RAIN for d in range(4)}
    c.post("/api/jobs/forecast/run")
    assert c.post("/api/jobs/replan/run").json()["result"] == "ok"
    r = c.get("/week/2027-05-10")
    assert "0° freezing rain" in r.text and "i-rain bad" in r.text
    assert "Changes the app made" in r.text and "Freezing rain forecast" in r.text and "is-changed" in r.text


def test_settings_show_the_weather_source(weather_client):
    c = weather_client
    section = c.get("/settings/connections/weather").text.split('id="weather"')[1].split("</section>")[0]
    assert "Open-Meteo forecast for Testville, every 3 hours." in section and "Working" not in section
    c.post("/api/jobs/forecast/run")
    section = c.get("/settings/connections/weather").text.split('id="weather"')[1].split("</section>")[0]
    assert "Working" in section


def test_a_span_that_is_one_moment_says_at_that_time():
    # A commute leg's forecast within one hour: "at 8:15", never "8:15–8:15".
    settings = located()
    hours = hour_weather(settings, forecast(bad={(MAY, 8): RAIN}), MAY, MAY)
    assert span_weather(hours, 0, 8 * 60 + 15, 8 * 60 + 15).reason == "Rain forecast at 8:15."
    assert span_weather(hours, 0, 8 * 60 + 15, 8 * 60 + 55).reason == "Rain forecast 8:15–8:55."
    assert format_span(time(8, 15), time(8, 15)) == "at 8:15"
    assert format_span(time(8), time(9)) == "8:00–9:00"
