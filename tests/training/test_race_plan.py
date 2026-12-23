"""The race-day plan: targets with and without a goal, a sprint and a long race, a hot day, nothing set, the start
time, the lists the athlete edits, and the links from Season and Today."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import DistanceUnit, Location, RaceCourse, Settings, SweatTest, TemperatureUnit
from tri_planner.planning.plan import season
from tri_planner.planning.races import (
    HALF,
    REGISTRY,
    Leg,
    RaceType,
    estimate,
    format_goal,
    race_type,
    triathlon_sessions,
)
from tri_planner.planning.sessions import Sport
from tri_planner.sources import race_forecast
from tri_planner.storage import race_plan_saved
from tri_planner.storage.store import Store
from tri_planner.training import nutrition, race_plan
from tri_planner.web.app import create_app
from tri_planner.web.personal_data import delete_synced, reset
from tri_planner.web.race_view import leg_targets, page

# The design's invented athlete.
ATHLETE = {"ftp_w": 245, "run_threshold_s_per_km": 285, "swim_css_s_per_100m": 112, "body_weight_kg": 74}
RACE = Settings().race_date  # a Sunday
TUESDAY = RACE - timedelta(days=5)
NOW = datetime(2027, 6, 15, 6, tzinfo=UTC)
PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)


def settings(**update) -> Settings:
    return Settings(**{**ATHLETE, **update})


def answer(temperature=20.0, feels: float | None = None, until: int = 24) -> dict:
    """A day at one temperature; ``feels`` in the hours up to ``until``."""
    hourly = {name: [value] * 24 for name, value in zip(race_forecast.HOURLY, (temperature, 50, 10.0), strict=True)}
    if feels is not None:
        hourly[race_forecast.FEELS] = [feels if h < until else temperature for h in range(24)]
    return {"hourly": hourly}


def view(s: Settings, forecast: dict | None = None, start: time | None = None, today: date = TUESDAY) -> dict:
    """The page's content, without solving the season."""
    store = Store(":memory:")
    store.save_settings(s)
    from tri_planner.sources import health_import

    health_import.ensure_tables(store)
    if start:
        race_plan_saved.save(store, race_plan_saved.Saved(race=s.race_date, start=start))
    if forecast:
        race_forecast.refresh(store, lambda *_: forecast, today, NOW)
    return page(store, race_type(s), season(s), today, NOW)


def step(v: dict, title: str):
    return next(s for s in v["steps"] if s.title == title)


@pytest.fixture
def client(tmp_path):
    clock = {"today": TUESDAY}
    app = create_app(tmp_path / "t.db", today=lambda: clock["today"], now=lambda: NOW)
    with TestClient(app) as c:
        sign_in(c)
        c.clock = clock
        c.store = app.state.store
        c.store.save_settings(settings())
        yield c


def text_of(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


# Targets


def test_without_a_goal_the_targets_are_the_race_estimate():
    s = settings()
    v = view(s)
    legs = estimate(HALF, s).legs
    assert [r["time"] for r in v["targets"]["rows"]] == [format_goal(x.seconds) for x in legs]
    assert v["targets"]["rows"][2]["pace"].startswith("190 W · ")
    assert v["targets"]["badge"] is None and "race estimate" in v["targets"]["note"]
    assert all(r["goal"] == "" for r in v["targets"]["rows"])


def test_a_goal_in_reach_shows_its_split_and_the_time_in_hand():
    v = view(settings(goal_seconds=5 * 3600 + 45 * 60))
    assert v["targets"]["badge"][0] == "good" and "under goal" in v["targets"]["badge"][1]
    assert v["targets"]["goal"] == "5:45" and all(r["goal"] for r in v["targets"]["rows"])


def test_a_goal_out_of_reach_never_sets_a_target_the_thresholds_cannot_hold():
    s = settings(goal_seconds=4 * 3600 + 30 * 60)
    now = estimate(HALF, s).legs
    targets = leg_targets(HALF, s, season(s), TUESDAY)
    assert all(t.seconds >= n.seconds for t, n in zip(targets, now, strict=True) if n.from_threshold)
    v = view(s)
    assert "slower than your goal of 4:30" in v["targets"]["note"] and v["targets"]["badge"][0] == "warn"


def test_a_goal_without_thresholds_gives_each_leg_its_share():
    s = Settings(goal_seconds=6 * 3600)
    v = view(s)
    rows = {r["name"]: r for r in v["targets"]["rows"]}
    assert v["targets"]["total"] == "6:00:00"
    assert "/100 m" in rows["Swim"]["pace"] and "km/h" in rows["Bike"]["pace"] and "W" not in rows["Bike"]["pace"]
    assert "/km" in rows["Run"]["pace"]
    assert "goal's share" in v["missing"][0].text


@pytest.mark.parametrize("goal", [None, 6 * 3600])
def test_one_threshold_missing_leaves_the_other_targets(goal):
    v = view(settings(ftp_w=None, goal_seconds=goal))
    assert v["targets"]["missing_thresholds"] == ["FTP"]
    assert "Your FTP isn't set, so that leg is" in v["missing"][0].text


# Food and drink


def test_a_long_race_loads_for_two_days_and_fuels_each_leg():
    v = view(settings(race_type="ironman"))
    assert [s.title for s in v["steps"]] == ["2 days before", "The day before", "Race morning", "Swim", "Bike", "Run"]
    loading = nutrition.grams((10, 12), 74)
    for title in ("2 days before", "The day before"):
        assert step(v, title).headline == f"{nutrition.span(loading)} g carbohydrate"
        assert "Carbohydrate loading" in step(v, title).detail
    assert step(v, "Race morning").headline == f"{nutrition.span(nutrition.pre_race_g(74))} g carbohydrate"
    bike = next(x for x in v["targets"]["legs"] if x.leg.sport is Sport.BIKE)
    low = round(60 * bike.seconds / 3600 / 5) * 5
    assert step(v, "Bike").headline.startswith(f"{low}–")
    assert "60–90 g an hour, from the first 20 minutes" in step(v, "Bike").detail
    assert "Sodium 300–600 mg an hour" in step(v, "Run").detail
    assert step(v, "Swim").headline == "Nothing to take" and v["mix"]


def test_a_sprint_needs_no_loading_and_less_food():
    v = view(settings(race_type="sprint"))
    assert [s.title for s in v["steps"]] == ["The day before", "Race morning", "Swim", "Bike", "Run"]
    assert "No loading needed" in v["steps"][0].detail
    assert "30–60 g an hour" in step(v, "Bike").detail and "Sodium" not in step(v, "Bike").detail
    assert not v["mix"]


def test_a_race_under_an_hour_needs_only_water():
    s = settings(race_type="custom", custom_legs_km={"swim": 0.3, "bike": 10, "run": 2.5})
    assert step(view(s), "Bike").headline == "Water is enough"


def test_a_hot_day_raises_fluids_and_sodium_and_slows_the_targets():
    s = settings(course=RaceCourse(place=PLACE))
    cool, hot = view(s, answer(18, 18)), view(s, answer(31, 35))
    assert not cool["weather"]["hot"] and "the usual 400–800 ml" in cool["weather"]["drink"]
    assert hot["weather"]["hot"]
    assert "drink 600–1000 ml an hour instead of 400–800 ml an hour, with 300–700 mg" in hot["weather"]["drink"]
    assert "Drink 600–1000 ml an hour" in step(hot, "Bike").detail
    assert "feels like up to 35 °C" in hot["weather"]["line"]
    assert hot["targets"]["total"] > cool["targets"]["total"]


def test_heat_counts_only_in_the_races_hours():
    s = settings(course=RaceCourse(place=PLACE))
    assert not view(s, answer(20, 36, until=7))["weather"]["hot"]  # hot only before the start


def test_a_sweat_test_keeps_its_range_in_heat():
    test = SweatTest(before_kg=74, after_kg=73, drunk_ml=500, minutes=60)
    v = view(settings(course=RaceCourse(temperature_c=35), sweat_test=test))
    assert v["weather"]["hot"] and "sweat test still sets the range" in v["weather"]["drink"] and v["sweat_test"]


def test_nothing_set_says_so_and_invents_nothing():
    v = view(Settings())
    assert [r["pace"] for r in v["targets"]["rows"] if r["sport"]] == ["Typical"] * 3
    assert [m.href for m in v["missing"]] == ["/settings/thresholds", "/settings/location"]
    assert step(v, "The day before").headline == "10–12 g per kg of carbohydrate"
    assert step(v, "Race morning").headline == "1–4 g per kg of carbohydrate"
    assert v["weather"]["source"] == "No forecast yet" and v["weather"]["set_place"] and not v["weather"]["line"]
    assert "Without a temperature" in v["weather"]["drink"]
    assert v["start"] == "" and step(v, "Race morning").when == "1–4 h before the start"


def test_the_athletes_units():
    s = settings(
        distance_unit=DistanceUnit.MILES,
        temperature_unit=TemperatureUnit.FAHRENHEIT,
        course=RaceCourse(place=PLACE),
        body_weight_kg=None,
    )
    v = view(s, answer(31, 35))
    assert "95 °F" in v["weather"]["line"] and "mph" in v["weather"]["line"] and v["weather"]["limit"] == "90 °F"
    assert "mph" in v["targets"]["rows"][2]["pace"] and "/mi" in v["targets"]["rows"][4]["pace"]
    assert "165 lb" in v["missing"][-1].text


# The start time


def test_the_start_time_gives_clock_times():
    v = view(settings(), start=time(7, 30))
    rows = v["targets"]["rows"]
    assert rows[0]["clock"].startswith("7:30–") and rows[1]["clock"].startswith(rows[0]["clock"].split("–")[1])
    assert v["targets"]["finish"] == rows[-1]["clock"].split("–")[1]
    assert step(v, "Race morning").when == "3:30 to 6:30" and step(v, "Swim").when == rows[0]["clock"]


def test_clock_times_cross_midnight():
    assert race_plan.clock(time(1, 0), -4 * 3600) == "21:00 the day before"
    assert race_plan.clock(time(20, 0), 5 * 3600) == "1:00 the next day"


def test_the_forecast_follows_the_start_time():
    s = settings(course=RaceCourse(place=PLACE))
    v = view(s, answer(20, 36, until=12), start=time(13, 0))
    assert "13:00–19:00" in v["weather"]["source"] and not v["weather"]["hot"]


def test_a_forecast_kept_from_before_still_reads():
    old = race_forecast.RaceForecast("2027-06-20", 1, 2, NOW.isoformat(), 33.0, 50, 10.0, 13)
    assert old.hours == "7:00–13:00" and old.hot(Settings())


def test_start_time_saved_cleared_and_refused(client):
    assert client.post("/race/start", data={"start": "07:30"}, follow_redirects=False).status_code == 303
    page_text = text_of(client.get("/race").text)
    assert "3:30 to 6:30" in page_text and "finish" in page_text
    refused = client.post("/race/start", data={"start": "soon"})
    assert refused.status_code == 400 and "soon is not a time of day" in text_of(refused.text)
    assert race_plan_saved.load(client.store, RACE).start == time(7, 30)
    client.post("/race/start", data={"start": ""})
    assert race_plan_saved.load(client.store, RACE).start is None


# Transitions and the checklist


def test_transitions_follow_the_races_legs():
    saved = race_plan_saved.Saved()
    assert [s.title for s in race_plan.transitions(HALF, saved)] == ["T1: swim to bike", "T2: bike to run"]
    swim = RaceType("swim", "Swim", (Leg("Swim", Sport.SWIM, 3),), (3, 5), triathlon_sessions)
    assert race_plan.transitions(swim, saved) == []
    assert [s.key for s in race_plan.checklist(swim, saved)] == ["swim", "day"]


def test_every_race_type_has_a_page():
    for key in [*REGISTRY, "custom"]:
        v = view(settings(race_type=key), start=time(7))
        assert len(v["transitions"]) == 2 and v["targets"]["total"]


def test_the_checklist_is_edited_ticked_and_put_back(client):
    def ticked() -> int:
        return client.get("/race").text.count(" checked>")

    client.post("/race/ticks", data={"tick": ["swim:Swim cap", "bike:Helmet", "bike:Not listed"]})
    assert ticked() == 2
    form = client.get("/race?edit=checklist").text
    assert 'name="swim"' in form and "Swim cap" in form
    client.post("/race/lists/checklist", data={"swim": " Goggles \n\nGoggles\nEar plugs <b>", "bike": "Helmet"})
    html = client.get("/race").text
    assert "Ear plugs &lt;b&gt;" in html and "Swim cap" not in html
    assert ticked() == 1  # the helmet's; the cap's went with it
    assert "Running shoes and socks" in html  # a section not sent stays
    client.post("/race/lists/checklist", data={"suggested": "1", "swim": "Goggles"})
    assert race_plan_saved.load(client.store, RACE).lists == {} and "Swim cap" in client.get("/race").text


def test_the_transition_steps_are_edited(client):
    client.post("/race/lists/transitions", data={"t1": "Breathe\nHelmet", "t2": ""})
    text = text_of(client.get("/race").text)
    assert "Breathe Helmet" in text and "Nothing listed" in text


def test_a_list_too_long_is_refused_and_kept_as_typed(client):
    typed = "\n".join(f"thing {i}" for i in range(race_plan.MOST_ITEMS + 1))
    refused = client.post("/race/lists/checklist", data={"swim": typed})
    assert refused.status_code == 400 and "Keep each list to 40 lines." in refused.text and "thing 40" in refused.text
    assert race_plan_saved.load(client.store, RACE).lists == {}
    assert client.post("/race/lists/checklist", data={"swim": "x" * 121}).status_code == 400
    assert client.post("/race/lists/other", data={}).status_code == 404


def test_a_tick_saved_by_the_script_answers_without_a_page(client):
    answer = client.post("/race/ticks", data={"tick": "bike:Helmet", "quiet": "1"}, follow_redirects=False)
    assert answer.status_code == 204 and race_plan_saved.load(client.store, RACE).ticked == ["bike:Helmet"]


def test_the_next_race_keeps_the_lists_but_not_the_start_or_ticks(tmp_path):
    store = Store(tmp_path / "t.db")
    mine = race_plan_saved.Saved(race=RACE, start=time(7), lists={"swim": ["Goggles"]}, ticked=["swim:Goggles"])
    race_plan_saved.save(store, mine)
    later = race_plan_saved.load(store, RACE + timedelta(days=200))
    assert (later.start, later.ticked, later.lists) == (None, [], {"swim": ["Goggles"]})
    store.set_state(race_plan_saved.STATE_KEY, "not json")
    assert race_plan_saved.load(store, RACE).lists == {}


def test_the_plan_is_exported_kept_with_synced_data_deleted_and_reset(client):
    client.post("/race/lists/checklist", data={"swim": "My own goggles"})
    state = {r["name"]: r["value"] for r in client.get("/settings/data/export").json()["tables"]["state"]}
    assert "My own goggles" in state[race_plan_saved.STATE_KEY]
    delete_synced(client.store)
    assert client.store.state(race_plan_saved.STATE_KEY)
    reset(client.store)
    assert client.store.state(race_plan_saved.STATE_KEY) is None


# When it opens, and the links


def test_opens_on_race_weeks_monday_or_before_the_loading():
    sunday, monday = date(2027, 6, 20), date(2027, 6, 21)
    assert race_plan.opens_on(sunday) == date(2027, 6, 14)
    assert race_plan.opens_on(monday) == date(2027, 6, 18)


def test_season_and_today_link_to_it_from_race_week_to_race_day(client):
    opens = race_plan.opens_on(RACE)
    for day, linked in [(opens - timedelta(days=1), False), (opens, True), (RACE, True), (RACE + timedelta(1), False)]:
        client.clock["today"] = day
        for path in ("/season", "/today"):
            assert ('href="/race"' in client.get(path).text) is linked, (day, path)
    client.clock["today"] = opens - timedelta(days=1)
    closed = client.get("/race")
    assert closed.status_code == 200 and "Opens on Monday, June 14" in closed.text and "Checklist" not in closed.text


def test_todays_race_card_starts_at_the_start_time(client):
    client.clock["today"] = RACE
    client.post("/race/start", data={"start": "09:15"})
    assert "9:15–" in client.get("/today").text


def test_a_new_instance_goes_to_setup(tmp_path):
    with TestClient(create_app(tmp_path / "t.db", today=lambda: TUESDAY)) as c:
        assert "/setup" in str(c.get("/race").url)
