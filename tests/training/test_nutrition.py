"""Nutrition targets, fuelling, energy balance, weight trend and the Nutrition page. All data here is synthetic."""

import html
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_app import _settings_form

from tri_planner.core.settings import AdaptationThresholds, DistanceUnit, Settings, SweatTest
from tri_planner.core.wording import duration
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Change, ChangeKind, Rule, WeekEdits, plan_week
from tri_planner.planning.sessions import Intensity
from tri_planner.replanning import adaptation
from tri_planner.replanning.service import ensure_solved
from tri_planner.sources import health_import as hi
from tri_planner.storage.store import Store
from tri_planner.training import nutrition as n
from tri_planner.web.app import create_app

TODAY = date(2027, 2, 16)  # a Tuesday


def words(page: str) -> str:
    """A page's text as read, without its markup."""
    text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<title>.*?</title>", "", page, flags=re.S)))
    return " ".join(text.split())


def easy(minutes: int, name: str = "Easy run") -> n.Training:
    return n.Training(name, "run", minutes, Intensity.EASY)


def hard(minutes: int, name: str = "Intervals") -> n.Training:
    return n.Training(name, "bike", minutes, Intensity.HARD)


def long(minutes: int, name: str = "Long ride") -> n.Training:
    return n.Training(name, "bike", minutes, Intensity.EASY, long=True)


def add_days(store: Store, source: str, rows: dict[date, dict]) -> None:
    hi.ensure_tables(store)
    with store.db:
        for day, values in rows.items():
            store.db.execute(
                f"insert into nutrition_days (source, day, {', '.join(hi.ALL_FIELDS)}, updated_at) "
                f"values (?, ?, {', '.join('?' for _ in hi.ALL_FIELDS)}, ?)",
                (source, day.isoformat(), *(values.get(f) for f in hi.ALL_FIELDS), "2027-02-16T07:10:00+00:00"),
            )


# Daily carbohydrate and protein


@pytest.mark.parametrize(
    ("today", "band"),
    [
        # The IOC and ACSM bands by the day's minutes of training, whatever its intensity, at each edge.
        ([], n.REST),
        ([easy(45)], n.REST),
        ([hard(45)], n.REST),
        ([hard(59)], n.REST),
        ([easy(60)], n.MODERATE),
        ([hard(60), easy(30)], n.MODERATE),
        ([easy(90)], n.MODERATE),
        ([easy(91)], n.HIGH),
        ([hard(75), easy(45)], n.HIGH),
        ([long(180)], n.HIGH),
        ([easy(150), easy(90)], n.HIGH),
        ([easy(150), easy(91)], n.VERY_HIGH),
        ([long(300)], n.VERY_HIGH),
    ],
)
def test_carbohydrate_follows_the_days_training(today, band):
    assert n.carb_band(today) is band


@pytest.mark.parametrize(
    ("minutes", "per_kg", "grams"),
    [
        (59, "3–5 g per kg", (220, 370)),
        (60, "5–7 g per kg", (370, 520)),
        (90, "5–7 g per kg", (370, 520)),
        (91, "6–10 g per kg", (440, 740)),
        (240, "6–10 g per kg", (440, 740)),
        (241, "8–12 g per kg", (590, 890)),
    ],
)
def test_each_bands_edges_in_grams(minutes, per_kg, grams):
    day = TODAY
    t = n.day_targets({day: [hard(minutes)]}, day, 74)
    assert (t.carbs_per_kg, t.carbs_g) == (per_kg, grams)


def test_targets_in_grams_at_the_athletes_weight():
    day = TODAY
    training = {day: [hard(60)], day + timedelta(days=4): [long(180)]}
    t = n.day_targets(training, day, 74)
    assert t.carbs_g == (370, 520) and t.carbs_per_kg == "5–7 g per kg"
    assert t.protein_g == (120, 150) and t.protein_per_kg == "1.6–2.0 g per kg"
    assert not t.long_day and t.reason == "" and t.during_g == (30, 60)
    assert n.next_long_note(training, day) == "Saturday's long ride raises carbohydrate to 6–10 g per kg."


def test_a_long_session_counts_on_its_own_day_only():
    """No raise the day before: loading up ahead is for races over 90 minutes, not training sessions."""
    saturday = date(2027, 2, 20)
    training = {saturday: [long(180)]}
    before = n.day_targets(training, saturday - timedelta(days=1), 74)
    assert not before.long_day and before.band is n.REST and before.reason == ""
    assert n.next_long_note(training, saturday - timedelta(days=1)) == (
        "Tomorrow's long ride raises carbohydrate to 6–10 g per kg."
    )
    on = n.day_targets(training, saturday, 74)
    assert on.long_day and on.band is n.HIGH and on.carbs_g == (440, 740) and on.during_g == (180, 270)
    assert on.reason == "Today's long ride raises carbohydrate to 6–10 g per kg."
    after = n.day_targets(training, saturday + timedelta(days=1), 74)
    assert not after.long_day and after.band is n.REST


def test_no_note_when_the_long_days_band_is_todays():
    monday = date(2027, 2, 15)
    training = {monday: [hard(120)], monday + timedelta(days=5): [long(180)]}
    assert n.next_long_note(training, monday) == ""


def test_a_short_long_session_isnt_a_long_day():
    """The persona QA case: 74 kg, early in the season, a 60-minute long run on Saturday and a 90-minute zone-2
    ride on a red day (its hard sessions made easy). Neither is a long-session day; each counts by its minutes."""
    monday = date(2027, 2, 15)
    saturday, ride_day = monday + timedelta(days=5), monday + timedelta(days=12)
    training = {
        saturday: [long(60, "Long run")],
        ride_day: [long(90), easy(30, "Easy swim")],  # the red day: the ride, and a swim made easy
    }
    assert n.next_long_note(training, monday) == ""
    friday = n.day_targets(training, saturday - timedelta(days=1), 74)
    assert friday.band is n.REST and not friday.long_day and friday.reason == ""
    run = n.day_targets(training, saturday, 74)
    assert run.band is n.MODERATE and run.carbs_g == (370, 520) and not run.long_day and run.reason == ""
    ride = n.day_targets(training, ride_day, 74)
    assert ride.band is n.HIGH and ride.carbs_g == (440, 740) and not ride.long_day
    assert ride.during_g == (40, 90)
    alone = n.day_targets({ride_day: [long(90)]}, ride_day, 74)
    assert alone.band is n.MODERATE and alone.carbs_g == (370, 520)


def test_a_red_day_fuels_for_the_eased_sessions():
    """Readiness red: the day's hard sessions are made easy and re-planned; its targets follow what's planned now."""
    settings = Settings()
    week = season(settings)[0]
    before = plan_week(settings, week)
    day = next(
        d for d in range(7) if any(p.day == d and p.session.endurance and p.session.hard for p in before.placements)
    )
    edits = WeekEdits()
    edits.changes += [
        adaptation._session_change(Rule.READINESS, ChangeKind.EASIER, p, "Readiness is red.")
        for p in before.placements
        if p.day == day and p.session.endurance and p.session.hard
    ]
    after = plan_week(settings, week, edits)
    on = week.start + timedelta(days=day)
    training = n.training_by_day([after])
    assert not any(t.intensity is Intensity.HARD and t.sport != "strength" for t in training[on])
    targets = n.day_targets(training, on, 74)
    assert targets.band is n.carb_band(training[on])
    assert targets.long_day == any(n.raises_carbs(t) for t in training[on])


def test_the_long_session_threshold():
    saturday = date(2027, 2, 20)
    for minutes, raises in ((n.LONG_DAY_MIN_MINUTES - 1, False), (n.LONG_DAY_MIN_MINUTES, True)):
        training = {saturday: [long(minutes)]}
        assert not n.day_targets(training, saturday - timedelta(days=1), 74).long_day
        assert n.day_targets(training, saturday, 74).long_day is raises
    brick = n.Training("Brick", "brick", 75, Intensity.MODERATE, long=True)
    assert not n.day_targets({saturday: [brick]}, saturday, 74).long_day


def test_the_seasons_long_day_targets_follow_the_sessions_length(client):
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74.0}))
    ensure_solved(store, TODAY)
    training = n.training_by_day(store.schedules().values())
    for day in training:
        t = n.day_targets(training, day, 74)
        # The race over 90 minutes makes a long day of itself and of its 2 loading days before it.
        race = training[day] + [x for ahead in (1, 2) for x in training.get(day + timedelta(days=ahead), [])]
        loading = any(n.loads_for(x) for x in race)
        assert t.long_day == (loading or any(n.raises_carbs(x) for x in training[day])), day
        if not loading:
            assert t.band is n.carb_band(training[day]), day


# During sessions


def test_fuelling_by_session_length():
    short = n.session_fuelling(45)
    assert short.carbs_per_hour_g is None and short.summary == "Under 1 h: water is enough" and not short.card
    mid = n.session_fuelling(100)
    assert mid.carbs_per_hour_g == (30, 60) and mid.carbs_total_g == (50, 100) and mid.card
    assert mid.fluid_ml_per_hour == (400, 800) and not mid.personal_fluid
    assert mid.detail == (
        "30–60 g carbohydrate an hour, 50–100 g in all. Start in the first 20 minutes and drink about 400–800 ml "
        "an hour."
    )
    ride = n.session_fuelling(180)
    assert ride.carbs_per_hour_g == (60, 90) and ride.carbs_total_g == (180, 270)
    assert "glucose and fructose" in ride.detail


def test_a_sweat_test_sets_a_personal_fluid_range():
    settings = Settings(sweat_test=SweatTest(before_kg=74.0, after_kg=73.0, drunk_ml=500, minutes=60))
    assert settings.sweat_test.litres_per_hour == pytest.approx(1.5)
    f = n.session_fuelling(120, 74, settings)
    # Up to the sweat rate; at least enough to keep the 2 h loss under 2% of 74 kg (1.48 L).
    assert f.fluid_ml_per_hour == (750, 1500) and f.personal_fluid
    assert "from your sweat test" in f.detail
    # A light sweater in a short session needs no minimum.
    light = Settings(sweat_test=SweatTest(before_kg=74.0, after_kg=73.8, minutes=60))
    assert n.session_fuelling(60, 74, light).fluid_ml_per_hour == (0, 200)


def test_the_workout_note_sent_with_the_workout():
    assert n.workout_note(45) == "Fuel: water is enough. Drink about 400-800 ml an hour."
    assert n.workout_note(180) == (
        "Fuel: 60-90 g carbs an hour (180-270 g in all), from 20 min in. Drink about 400-800 ml an hour."
        " Sodium about 300-600 mg an hour."
    )


def test_sessions_over_2_hours_add_sodium():
    assert n.session_fuelling(100).sodium_mg_per_hour is None
    assert n.session_fuelling(120).sodium == ""
    brick = n.session_fuelling(340)
    assert brick.sodium_mg_per_hour == (300, 600)
    salt = "Take about 300–600 mg of sodium an hour, from drinks or salt tabs; more if you're a salty sweater."
    assert brick.detail.endswith(f"glucose and fructose mix. {salt}")
    # Today's fuel box keeps its designed two lines; the session page's card has the sodium.
    assert "sodium" not in brick.advice


# Weight


def test_the_weight_trend_is_a_7_day_average_unless_macrofactor_sends_one():
    d0 = date(2027, 2, 1)
    rows = [
        hi.NutritionDay("health-auto-export", d0, weight_kg=74.0),
        hi.NutritionDay("health-auto-export", d0 + timedelta(days=2), weight_kg=75.0),
        hi.NutritionDay("macrofactor", d0 + timedelta(days=3), trend_weight_kg=74.2),
    ]
    trend = n.weight_trend(rows)
    assert trend[d0] == 74.0 and trend[d0 + timedelta(days=1)] == 74.0
    assert trend[d0 + timedelta(days=2)] == 74.5
    assert trend[d0 + timedelta(days=3)] == 74.2
    assert d0 + timedelta(days=4) not in trend  # nothing after the last reading


def test_the_weight_for_targets_falls_back_to_settings():
    settings = Settings(body_weight_kg=70)
    assert n.current_weight({}, settings, TODAY) == 70
    assert n.current_weight({TODAY - timedelta(days=20): 72.0}, settings, TODAY) == 70
    assert n.current_weight({TODAY - timedelta(days=3): 72.04}, settings, TODAY) == 72.0
    assert n.current_weight({}, Settings(), TODAY) is None


def test_fast_weight_loss_needs_two_weeks_over_1_percent():
    end = TODAY
    steady = {end - timedelta(days=14): 75.0, end - timedelta(days=7): 74.5, end: 74.2}
    assert n.fast_loss(steady, end) is None
    fast = {end - timedelta(days=14): 76.0, end - timedelta(days=7): 75.0, end: 74.0}
    assert n.fast_loss(fast, end) == (76.0, 74.0)
    one_week = {end - timedelta(days=14): 76.0, end - timedelta(days=7): 75.9, end: 74.0}
    assert n.fast_loss(one_week, end) is None


# Energy


def test_resting_estimate():
    assert n.resting_estimate(74, None) == pytest.approx(24 * 74 * 1.3)
    assert n.resting_estimate(74, 15) == pytest.approx((500 + 22 * 74 * 0.85) * 1.3)


def test_energy_balance_prefers_macrofactors_expenditure():
    settings = Settings(body_weight_kg=74)
    day = TODAY - timedelta(days=1)
    rows = [
        hi.NutritionDay("macrofactor", day, calories_kcal=2500, expenditure_kcal=3000),
        hi.NutritionDay("health-auto-export", day - timedelta(days=1), calories_kcal=2300),
        hi.NutritionDay("health-auto-export", day - timedelta(days=2), carbohydrate_g=300),  # no calories
    ]
    energy = n.energy_days(rows, {day - timedelta(days=1): 600}, {}, settings)
    assert energy[day].expenditure == 3000 and energy[day].from_source and energy[day].low is False
    estimated = energy[day - timedelta(days=1)]
    assert not estimated.from_source and estimated.expenditure == pytest.approx(24 * 74 * 1.3 + 600)
    assert estimated.balance < -500 and estimated.low
    assert day - timedelta(days=2) not in energy


def test_energy_availability_needs_body_fat():
    day = TODAY - timedelta(days=1)
    energy = {day: n.EnergyDay(day, 2400, 3200, False, 900)}
    assert n.energy_availability(energy, 74, Settings(), day) is None
    ea = n.energy_availability(energy, 74, Settings(body_fat_percent=15), day)
    assert ea == pytest.approx(1500 / (74 * 0.85))


def test_training_calories_count_on_the_athletes_local_day():
    settings = Settings(timezone="America/Toronto")
    late = Activity("garmin", "1", "run", "running", None, datetime(2027, 2, 16, 2, 0, tzinfo=UTC), 3600, calories=700)
    assert n.training_kcal_by_day([late], settings) == {date(2027, 2, 15): 700}


# The page


@pytest.fixture
def client(tmp_path) -> TestClient:
    return sign_in(TestClient(create_app(tmp_path / "t.db", today=lambda: TODAY)))


def four_weeks(low_days: set[int]) -> dict[date, dict]:
    """28 synthetic days before TODAY; ``low_days`` are days ago that are well under."""
    rows = {}
    for ago in range(1, 29):
        day = TODAY - timedelta(days=ago)
        rows[day] = {
            "calories_kcal": 2200 if ago in low_days else 3000,
            "expenditure_kcal": 3000,
            "carbohydrate_g": 300 + 10 * (ago % 5),
            "protein_g": 135,
            "fat_g": 90,
            "weight_kg": 74.6 - 0.02 * (28 - ago) if ago % 2 else None,
        }
    return rows


def test_the_page_without_data_shows_how_to_connect_and_todays_targets(client):
    r = client.get("/nutrition")
    assert r.status_code == 200
    assert "No nutrition data yet" in r.text and "Add your body weight" in r.text
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74.0}))
    r = client.get("/nutrition")
    assert "With your weight from Settings (74 kg)" in r.text
    assert "Targets still work" in r.text and "120–150" in r.text


def test_the_page_with_four_weeks_of_data(client):
    store = client.app.state.store
    ensure_solved(store, TODAY)
    add_days(store, "macrofactor", four_weeks(low_days={2, 4, 6}))
    r = client.get("/nutrition")
    assert r.status_code == 200, r.text
    text = r.text
    assert "Last 4 weeks, Jan 19 – Feb 15" in text
    assert "From MacroFactor" in text
    assert "You ate well under what you burned on 3 of the last 7 days" in text
    assert "More than 500 kcal under on Feb 10, 12 and 14." in words(text)
    # Each of the warning's days opens that day.
    for day in (10, 12, 14):
        assert f'<a href="/nutrition?day=2027-02-{day}" aria-label="Feb {day}">' in text
    assert "a sports dietitian can help" in text
    assert "Eaten minus burned (MacroFactor's figure)" in words(text)
    assert 'class="bal low"' in text and 'class="carb' in text and 'class="wtrend"' in text
    assert "Daily average" not in text and "Balance, daily" not in text
    assert text.index('id="day-h"') < text.index('id="week-h"') < text.index("Trends")
    assert "not medical advice" in text
    # No body fat: no energy availability.
    assert "Energy availability" not in text


def test_weeks_of_low_intake_suggest_a_professional(client):
    store = client.app.state.store
    ensure_solved(store, TODAY)
    low = {ago for ago in range(1, 29) if ago % 2 == 0}
    add_days(store, "macrofactor", four_weeks(low_days=low))
    text = client.get("/nutrition").text
    assert "It has been like this for 4 weeks: a sports dietitian or your doctor can help" in text


def test_low_energy_availability_is_a_note_not_a_limit(client):
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"body_fat_percent": 15.0}))
    rows = four_weeks(low_days=set())
    for values in rows.values():
        values["calories_kcal"] = 1900
        values["expenditure_kcal"] = None  # Apple Health sends no expenditure
    add_days(store, "health-auto-export", rows)
    garmin = [
        Activity(
            "garmin", str(i), "bike", "cycling", None, datetime(2027, 2, 9 + i, 12, tzinfo=UTC), 5400, calories=900
        )
        for i in range(7)
    ]
    for a in garmin:
        store.save_activity(a)
    text = client.get("/nutrition").text
    assert "Energy availability" in text
    assert "rough guide" in text and "not a diagnosis" in text
    assert "Eaten minus burned (estimated from rest and synced training)" in text


def test_the_page_is_in_the_navigation(client):
    assert 'href="/nutrition"' in client.get("/season").text


def test_body_fat_and_the_sweat_test_are_saved_in_settings(client):
    form = _settings_form(client)
    form.update(body_fat="14.5", sweat_before="74.2", sweat_after="73.4", sweat_drunk="400", sweat_minutes="75")
    form["section"] = "location"  # Save on Location and units
    r = client.post("/settings", data=form)
    assert r.status_code == 200 and "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.body_fat_percent == 14.5
    assert s.sweat_test == SweatTest(before_kg=74.2, after_kg=73.4, drunk_ml=400, minutes=75)
    assert "about 1.0 L an hour now" in client.get("/settings/location").text
    form.update(body_fat="", sweat_before="", sweat_after="", sweat_drunk="", sweat_minutes="")
    client.post("/settings", data=form)
    s = client.app.state.store.settings()
    assert s.body_fat_percent is None and s.sweat_test is None


def test_a_half_entered_sweat_test_is_refused(client):
    form = _settings_form(client)
    form.update(sweat_before="74.2", sweat_after="", sweat_minutes="60")
    r = client.post("/settings", data=form)
    assert "For the sweat test" in r.text
    assert client.app.state.store.settings().sweat_test is None


def test_todays_fuelling_comes_from_the_solved_week(client):
    store = client.app.state.store
    assert n.fuelling_today(store, TODAY) is None  # no weight anywhere
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74.0}))
    ensure_solved(store, TODAY)
    training = n.training_by_day(store.schedules().values())
    assert training, "the default season plans sessions"
    sunday = TODAY + timedelta(days=5)
    assert any(t.long for t in training[sunday - timedelta(days=1)] + training.get(sunday, []))
    t = n.fuelling_today(store, TODAY)
    assert t is not None and t.weight_kg == 74.0 and t.protein_g == (120, 150)


# Under-fuelling on the days logged, and stale intake


def test_only_the_days_logged_count_and_the_reason_names_them(client):
    store = client.app.state.store
    ensure_solved(store, TODAY)
    rows = four_weeks(low_days={2, 4, 6})
    for ago in (1, 3, 5, 7):  # nothing logged on four of the last 7 days
        del rows[TODAY - timedelta(days=ago)]
    add_days(store, "macrofactor", rows)
    low = n.under_fuelled(store, TODAY)
    assert low is not None and low.low == low.logged == (date(2027, 2, 10), date(2027, 2, 12), date(2027, 2, 14))
    assert low.share() == "3 of the 3 days logged in the last 7"
    assert low.dated() == "3 of the 3 days logged in the 7 to Feb 15 (Feb 10, 12 and 14)"
    text = client.get("/nutrition").text
    assert "You ate well under what you burned on 3 of the 3 days logged in the last 7" in text
    assert "No intake logged since" not in text


def test_too_few_low_days_among_those_logged_do_nothing(client):
    store = client.app.state.store
    rows = four_weeks(low_days={2, 4})
    del rows[TODAY - timedelta(days=6)]
    add_days(store, "macrofactor", rows)
    assert n.under_fuelled(store, TODAY) is None


def _export_ending(last: date, under_days: int) -> dict[date, dict]:
    """A MacroFactor export of 8 weeks ending ``last``, its last ``under_days`` days about 1,000 kcal under."""
    rows = {}
    for ago in range(56):
        day = last - timedelta(days=ago)
        rows[day] = {
            "calories_kcal": 2000 if ago < under_days else 3000,
            "expenditure_kcal": 3000,
            "carbohydrate_g": 270,
            "protein_g": 130,
            "fat_g": 80,
            "weight_kg": 74.0,
        }
    return rows


def test_stale_intake_doesnt_act_and_the_page_asks_for_an_import(client):
    """The persona QA case: one export, uploaded the day after its last day, then nothing for a week."""
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"timezone": "UTC"}))
    ensure_solved(store, TODAY, through=TODAY + timedelta(days=7))
    last = TODAY - timedelta(days=8)  # Feb 8
    add_days(store, "macrofactor", _export_ending(last, under_days=10))

    # The day after the export, its last 7 days count, and the reason names them.
    fresh = n.under_fuelled(store, last + timedelta(days=1))
    assert fresh is not None and fresh.dated() == "7 of the 7 days to Feb 8 (Feb 2 – Feb 8)"
    # Three days on, still recent enough; four days on, too old to act on.
    assert n.under_fuelled(store, last + timedelta(days=n.STALE_INTAKE_DAYS)) is not None
    assert n.under_fuelled(store, last + timedelta(days=n.STALE_INTAKE_DAYS + 1)) is None

    # A week later nothing in the last 7 days is logged: the rule doesn't act on the week-old days.
    assert n.under_fuelled(store, TODAY) is None
    assert adaptation.signals(store, TODAY).fuelling is None
    text = client.get("/nutrition").text
    assert "You ate well under" not in text
    assert "No intake logged since Feb 8" in text
    assert "Upload a new MacroFactor export to bring it up to date." in text
    assert 'href="/settings/connections/macrofactor"' in text


def test_stale_apple_health_points_to_its_sources(client):
    store = client.app.state.store
    add_days(store, "health-auto-export", _export_ending(TODAY - timedelta(days=5), under_days=0))
    text = client.get("/nutrition").text
    assert "No intake logged since Feb 11" in text and "Check that Health Auto Export is still sending" in text
    assert 'href="/settings/connections"' in text


def test_days_outside_the_plan_have_no_target(client):
    store = client.app.state.store
    # Intake logged on days with no planned week (before the plan): neither the day nor the chart has a target.
    add_days(store, "macrofactor", four_weeks(low_days=set()))
    yesterday = TODAY - timedelta(days=1)
    page = n.page(store, TODAY, day=yesterday)
    assert page.day.carbs.target is None and page.day.carbs.mark is None and page.day.carbs.value == 310
    assert page.carbs_note == "" and page.charts["carbs_phone"]["bands"] == []
    text = words(client.get(f"/nutrition?day={yesterday}").text)
    assert "Not in your plan" in text and "None: this day isn't in your plan." in text

    # With the days planned, both have one.
    ensure_solved(store, TODAY)
    page = n.page(store, TODAY, day=yesterday)
    assert page.day.carbs.target is not None and page.day.carbs.mark is not None
    assert page.carbs_note.startswith("In range on ")


def test_a_range_with_both_ends_the_same_prints_one_number():
    assert n.span((700, 740)) == "700–740"
    assert n.span((740, 740)) == "740"
    assert n.span((5.0, 5.0), "%g") == "5"
    assert n.span((400, 400), sep="-") == "400"
    flat = n.SessionFuelling(120, (60, 60), (120, 120), (500, 500), True)
    assert flat.headline == "60 g carbohydrate an hour, 120 g in all."
    assert "drink about 500 ml an hour" in flat.detail and "–" not in flat.detail
    assert flat.advice.endswith("about 500 ml an hour, from your sweat test.")


def test_the_pages_print_a_collapsed_range_once(client, monkeypatch):
    """Today, session details and Nutrition print "740 g", never "740–740 g"."""
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74.0}))
    ensure_solved(store, TODAY)
    flat = n.CarbBand("flat", 10, 10, "A one-number band")
    monkeypatch.setattr(n, "carb_band", lambda today: flat)
    monkeypatch.setattr(n, "CARBS_PER_HOUR", (60, 60))
    monkeypatch.setattr(n, "LONG_CARBS_PER_HOUR", (60, 60))

    today = client.get("/today").text
    assert "740 <small>g</small>" in today and "740–740" not in today

    week = n.monday_of(TODAY)
    long = max(store.schedule(week).placements, key=lambda p: p.total_minutes)
    assert long.total_minutes > n.FUELLING_CARD_MINUTES
    session = client.get(f"/session/{week.isoformat()}/{long.session.id}").text
    total = n.session_fuelling(long.total_minutes).carbs_total_g
    assert total[0] == total[1]
    assert f"{total[0]} <small>g carbs</small>" in session and f"{total[0]}–{total[0]}" not in session
    assert "740 <small>g carbs</small>" in session and "740–740" not in session
    assert "10 g per kg" in session and "10–10" not in session

    nutrition = client.get("/nutrition").text
    assert "740–740" not in nutrition


def test_a_weigh_in_far_from_the_others_is_left_out_of_the_average():
    d0 = date(2027, 2, 1)
    # Pounds entered as kilograms on one day, among real readings.
    weights = [70.0, 70.4, 154.0, 70.2]
    rows = [hi.NutritionDay("health-auto-export", d0 + timedelta(days=i), weight_kg=w) for i, w in enumerate(weights)]
    trend = n.weight_trend(rows)
    assert trend[d0 + timedelta(days=3)] == pytest.approx(70.2)
    # Two readings alone have no median to judge by: both count.
    assert trend[d0 + timedelta(days=1)] == pytest.approx(70.2)


def test_the_weight_for_targets_is_never_outside_settings_range():
    settings = Settings(body_weight_kg=70)
    assert n.current_weight({TODAY - timedelta(days=1): 4999.5}, settings, TODAY) == 70
    assert n.current_weight({TODAY - timedelta(days=2): 61.0, TODAY - timedelta(days=1): 0.0}, settings, TODAY) == 61


def test_a_future_day_doesnt_hide_stale_intake():
    rows = [
        hi.NutritionDay("health-auto-export", TODAY - timedelta(days=20), calories_kcal=2400),
        hi.NutritionDay("health-auto-export", TODAY + timedelta(days=365), calories_kcal=2400),
    ]
    assert n.stale_since(rows, TODAY) == TODAY - timedelta(days=20)


def test_the_page_shows_body_weight_in_pounds_with_miles(client):
    store = client.app.state.store
    miles = {"body_weight_kg": 74.0, "distance_unit": DistanceUnit.MILES}
    store.save_settings(store.settings().model_copy(update=miles))
    r = client.get("/nutrition")
    assert "With your weight from Settings (163.1 lb)" in r.text and " kg)" not in r.text
    ensure_solved(store, TODAY)
    add_days(store, "macrofactor", four_weeks(low_days=set()))
    text = client.get("/nutrition").text
    assert " lb · " in text and " lb</text>" in text  # the weight's note, the chart's axis
    assert "of body weight (16" in text and " kg)" not in text and " kg</" not in text
    today = client.get("/").text
    assert "at 163 lb</span>" in today  # Today's fuelling card


# Today's one-line warning


def test_no_fuelling_warning_without_data_or_with_enough_food(client):
    store = client.app.state.store
    assert n.fuelling_warning(store, TODAY) is None
    add_days(store, "macrofactor", four_weeks(low_days=set()))
    assert n.fuelling_warning(store, TODAY) is None
    assert "under-fuelling" not in client.get("/today").text


def test_today_warns_when_intake_is_well_under(client):
    store = client.app.state.store
    add_days(store, "macrofactor", four_weeks(low_days={1, 3, 5}))
    assert n.fuelling_warning(store, TODAY) == "You ate well under what you burned on 3 of the last 7 days."
    text = client.get("/today").text
    assert "You may be under-fuelling" in text and '<a href="/nutrition">See Nutrition</a>' in text
    # Old intake says nothing about this week.
    assert n.fuelling_warning(store, TODAY + timedelta(days=n.STALE_INTAKE_DAYS + 1)) is None


def test_today_warns_when_weight_falls_fast(client):
    store = client.app.state.store
    # Down 1.5% a week; weight only, no food log.
    add_days(store, "macrofactor", {TODAY - timedelta(days=i): {"weight_kg": 70 + 0.15 * i} for i in range(1, 29)})
    assert n.fuelling_warning(store, TODAY) == "Your weight dropped more than 1% a week for two weeks."
    assert n.fuelling_warning(store, TODAY + timedelta(days=8)) is None


def test_today_warns_on_low_energy_availability(client):
    store = client.app.state.store
    rows = {TODAY - timedelta(days=i): {"calories_kcal": 1700, "weight_kg": 75} for i in range(1, 8)}
    for values in rows.values():
        values["expenditure_kcal"] = 1800
    add_days(store, "macrofactor", rows)
    assert n.fuelling_warning(store, TODAY) is None  # needs a body-fat percentage
    store.save_settings(store.settings().model_copy(update={"body_fat_percent": 15.0}))
    assert n.fuelling_warning(store, TODAY) == (
        "Energy availability is low, at about 27 kcal per kg of fat-free mass a day."
    )


# One day, and its week


def planned(store: Store, **settings) -> None:
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74.0, "timezone": "UTC", **settings}))
    ensure_solved(store, TODAY)


def test_a_day_says_what_was_eaten_against_its_target_and_why(client):
    store = client.app.state.store
    planned(store)
    ensure_solved(store, TODAY - timedelta(days=7))
    day = date(2027, 2, 13)
    target = n.fuelling_today(store, day)
    low, high = target.carbs_g
    add_days(
        store,
        "macrofactor",
        {
            day: {
                "calories_kcal": 2100,
                "expenditure_kcal": 2900,
                "carbohydrate_g": low - 40,
                "protein_g": 160,
                "fat_g": 70,
            }
        },
    )
    text = words(client.get(f"/nutrition?day={day}").text)
    assert "Saturday February 13" in text
    assert "800 kcal under 2,100 kcal eaten, 2,900 burned" in text
    assert f"40 g under {low - 40} g of {low}–{high} g" in text
    assert "10 g over 160 g of 120–150 g" in text
    assert "70 g, no target" in text
    minutes = sum(t.minutes for t in n.training_by_day(store.schedules().values())[day])
    assert minutes, "the default season trains on Saturdays"
    assert f"{target.carbs_per_kg} of body weight (74 kg), for {duration(minutes)} of planned training." in text
    # Its row in the week has the same marks.
    view = n.page(store, TODAY, day=day)
    assert view.week.rows[5] == view.day
    assert [f.short for f in (view.day.calories, view.day.carbs, view.day.protein)] == ["Under", "Under", "Over"]


def test_every_day_has_the_target_today_showed(client):
    """The day's card, its row, the chart and the Today screen's card agree, a raised week included."""
    store = client.app.state.store
    planned(store)
    monday = n.monday_of(TODAY)
    edits = store.edits(monday)
    edits.changes.append(Change(rule=Rule.FUELLING, kind=ChangeKind.HOURS, reason="low", hours=8.0, carbs=True))
    store.save_edits(monday, edits)
    add_days(store, "macrofactor", {d: {**v, "weight_kg": 73.9} for d, v in four_weeks(low_days=set()).items()})
    for ago in range(TODAY.weekday() + 1):
        day = TODAY - timedelta(days=ago)
        shown = n.page(store, TODAY, day=day).day
        target = n.fuelling_today(store, day)
        assert target.raised
        assert (shown.carbs.target, shown.protein.target) == (target.carbs_g, target.protein_g), day
        assert "Raised a little this week" in shown.why
        assert n.page(store, day, day=day).day.carbs.target == target.carbs_g
    today = n.fuelling_today(store, TODAY)
    grams = n.span(today.carbs_g)
    assert f"{grams} <small>g</small>" in client.get("/today").text
    assert f"{grams} g" in client.get("/nutrition").text


def test_today_is_never_marked_under(client):
    store = client.app.state.store
    planned(store)
    low, high = n.fuelling_today(store, TODAY).carbs_g
    rows = four_weeks(low_days=set())
    rows[TODAY] = {"calories_kcal": 300, "expenditure_kcal": 2900, "carbohydrate_g": 40, "protein_g": 10, "fat_g": 5}
    add_days(store, "macrofactor", rows)
    page = n.page(store, TODAY)
    assert page.day.today and page.day.calories.mark is None and page.day.calories.burned is None
    assert page.day.carbs.mark is page.day.protein.mark is n.Mark.OPEN
    assert page.day.carbs.words == f"{low - 40} g to go"
    # The warning, the charts and Today's line keep the days up to yesterday.
    assert page.warning is None and n.fuelling_warning(store, TODAY) is None
    assert f"day={TODAY}" not in client.get("/nutrition").text
    card = client.get("/nutrition").text.split('id="week-h"')[0]
    assert "300 kcal so far" in words(card) and "mark-under" not in card and "burned" not in words(card)
    # Once it has reached the target, or gone past it, it says so.
    assert n._figure("Carbohydrate", low, (low, high), True).mark is n.Mark.IN
    assert n._figure("Carbohydrate", high + 1, (low, high), True).mark is n.Mark.OVER


def test_calories_are_under_on_the_days_the_warning_counts():
    def day(balance: int) -> n.Figure:
        return n._calories(3000 + balance, n.EnergyDay(TODAY, 3000 + balance, 3000, True, 0, -400))

    assert [day(b).mark for b in (-401, -400, 0, 400, 401)] == [
        n.Mark.UNDER,
        n.Mark.IN,
        n.Mark.IN,
        n.Mark.IN,
        n.Mark.OVER,
    ]
    assert day(-401).words == "401 kcal under" and day(500).words == "500 kcal over"


def test_a_day_with_nothing_logged_says_so_and_isnt_zero(client):
    store = client.app.state.store
    planned(store)
    rows = four_weeks(low_days=set())
    empty = TODAY - timedelta(days=1)
    rows[empty] = {"weight_kg": 74.0}  # weighed, nothing eaten logged
    add_days(store, "macrofactor", rows)
    text = words(client.get(f"/nutrition?day={empty}").text)
    assert "Nothing was logged on this day." in text and "g target" in text
    card = text.split("Planned training")[0]
    assert "kcal" not in card and " 0 " not in card
    assert re.search(r"Mon Feb 15 .*? Nothing logged Today Feb 16", text)
    assert "Nothing logged yet today." in words(client.get("/nutrition").text)


def test_a_day_with_only_some_values(client):
    store = client.app.state.store
    planned(store)
    day = TODAY - timedelta(days=1)
    add_days(store, "health-auto-export", {day: {"protein_g": 130}})
    page = n.page(store, TODAY, day=day)
    assert page.day.logged and page.day.calories.value is None and page.day.carbs.value is None
    assert page.day.protein.short == "In range"
    text = words(client.get(f"/nutrition?day={day}").text)
    assert "Calories Not logged" in text and "g target, none logged" in text and "Fat" not in text


def test_without_a_body_weight_there_is_no_target_and_no_estimate(client):
    store = client.app.state.store
    ensure_solved(store, TODAY)
    day = TODAY - timedelta(days=1)
    add_days(store, "health-auto-export", {day: {"calories_kcal": 2500, "carbohydrate_g": 300, "protein_g": 100}})
    page = n.page(store, TODAY, day=day)
    assert page.day.carbs.target is None and page.day.calories.burned is None
    text = words(client.get(f"/nutrition?day={day}").text)
    assert "2,500 kcal" in text and "Add your body weight in Settings to see each day's targets." in text
    # A source with its own figure for what was burned needs no weight.
    add_days(store, "macrofactor", {day: {"expenditure_kcal": 2600}})
    assert n.page(store, TODAY, day=day).day.calories.short == "In range"


def test_an_estimate_of_what_was_burned_says_about(client):
    store = client.app.state.store
    planned(store)
    day = TODAY - timedelta(days=1)
    # Trained at 23:30 in Toronto, the next day in UTC: it counts on the athlete's day.
    store.save_settings(store.settings().model_copy(update={"timezone": "America/Toronto"}))
    store.save_activity(
        Activity("garmin", "late", "run", "running", None, datetime(2027, 2, 16, 4, 30, tzinfo=UTC), 3600, calories=700)
    )
    add_days(store, "health-auto-export", {day: {"calories_kcal": 3000, "weight_kg": 74.0}})
    burned = round(n.resting_estimate(74.0, None) + 700)
    assert f"3,000 kcal eaten, about {burned:,} burned" in words(client.get(f"/nutrition?day={day}").text)


@pytest.mark.parametrize("asked", ["2027-02-17", "2028-01-01", "0001-01-01", "20270215", "2027-02-30", "soon", ""])
def test_a_date_the_page_has_nothing_for_leads_to_today(client, asked):
    store = client.app.state.store
    planned(store)
    add_days(store, "macrofactor", four_weeks(low_days=set()))
    r = client.get("/nutrition", params={"day": asked}, follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/nutrition")


def test_without_a_source_a_date_leads_to_the_empty_page(client):
    r = client.get("/nutrition?day=2027-02-10")
    assert r.url.path == "/nutrition" and not r.url.query and "No nutrition data yet" in r.text


def test_days_and_weeks_lead_to_each_other(client):
    store = client.app.state.store
    planned(store)
    add_days(store, "macrofactor", four_weeks(low_days=set()))
    today = n.page(store, TODAY)
    assert (today.previous, today.next) == ("/nutrition?day=2027-02-15", "")
    assert (today.week.earlier, today.week.later, today.week.title) == ("/nutrition?day=2027-02-09", "", "This week")
    # The rest of this week: its training and targets, not a day to open.
    assert [r.ahead for r in today.week.rows] == [False, False, True, True, True, True, True]
    ahead = today.week.rows[4]
    assert ahead.carbs.target and not ahead.logged and f"day={ahead.day}" not in client.get("/nutrition").text

    assert n.page(store, TODAY, day=TODAY - timedelta(days=1)).next == "/nutrition"
    friday = n.page(store, TODAY, day=date(2027, 2, 12))
    assert (friday.previous, friday.next) == ("/nutrition?day=2027-02-11", "/nutrition?day=2027-02-13")
    assert friday.week.later == f"/nutrition?day={TODAY}"  # never past today
    assert client.get(friday.week.later).status_code == 200
    # The first day there is anything for has nothing before it.
    first = n.page(store, TODAY).week and min([min(four_weeks(set())), *(m for m in store.schedules())])
    oldest = n.page(store, TODAY, day=first)
    assert oldest.day.day == first and oldest.previous == "" and oldest.week.earlier == ""


def test_an_older_week_than_the_charts_has_its_calories(client):
    store = client.app.state.store
    planned(store)
    old = TODAY - timedelta(days=60)
    add_days(store, "health-auto-export", {old: {"calories_kcal": 2000, "carbohydrate_g": 300, "weight_kg": 74.0}})
    start = datetime(old.year, old.month, old.day, 12, tzinfo=UTC)
    store.save_activity(Activity("garmin", "old", "run", "running", None, start, 3600, calories=650))
    page = n.page(store, TODAY, day=old)
    assert page.day.calories.burned == round(n.resting_estimate(74.0, None) + 650)
    assert page.day.calories.short == "Under" and page.charts == {}
    assert client.get(f"/nutrition?day={old}").status_code == 200


def test_why_covers_rest_loading_and_race_days():
    race = n.Training("Lakeshore 70.3", "race", 310, Intensity.HARD, long=True, race=True)
    sunday = date(2027, 6, 13)
    training = {sunday: [race], date(2027, 6, 8): [easy(100)]}

    def why(day: date, now: bool = True, raised: bool = False) -> str:
        t = n.day_targets(training, day, 74.0, Settings(), raised)
        return n._why(t, sum(x.minutes for x in training.get(day, [])), now)

    assert why(sunday) == "8–12 g per kg of body weight (74 kg), for race day, 5 h 10 in all."
    for day in (date(2027, 6, 11), date(2027, 6, 12)):
        assert (
            why(day) == "10–12 g per kg of body weight (74 kg), for carbohydrate loading in the 2 days before the race."
        )
    assert why(date(2027, 6, 8)) == "6–10 g per kg of body weight (74 kg), for 100 min of planned training."
    assert why(date(2027, 6, 7)) == "3–5 g per kg of body weight (74 kg), for a day with no training planned."
    assert why(date(2027, 6, 8), now=False, raised=True) == (
        "7–10 g per kg of body weight (74 kg), for 100 min of planned training. Raised a little that week, since you "
        "had eaten well under what you burned."
    )


def test_a_day_in_a_chart_opens_that_day(client):
    store = client.app.state.store
    planned(store, adaptation=AdaptationThresholds(low_balance_kcal=400))
    add_days(store, "macrofactor", four_weeks(low_days={2}))
    page = n.page(store, TODAY, day=TODAY - timedelta(days=2))
    for chart in page.charts.values():
        f = chart["f"]
        for hit in chart["hits"]:
            assert f.left <= float(hit["x"]) and float(hit["x"]) + float(hit["width"]) <= f.right + 0.1
        assert [h["href"] for h in chart["hits"] if h["chosen"]] == ["/nutrition?day=2027-02-14"]
    titles = [h["title"] for h in page.charts["balance_desktop"]["hits"]]
    assert "Feb 14: 800 kcal under what you burned" in titles and "Feb 15: as much as you burned" in titles
    # The athlete's own limit has its line, and the words name it.
    assert [g["label"] for g in page.charts["balance_desktop"]["grid"] if g["limit"]] == [""]
    assert "More than 400 kcal under" in client.get("/nutrition").text
