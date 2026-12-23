"""The Today page and session details. All data here is synthetic."""

from datetime import UTC, date, datetime, time, timedelta

from fastapi.testclient import TestClient
from forecasts import FREEZING_RAIN, forecast_json
from signin import sign_in

from tri_planner.core.settings import Facility, Location, Routine, Settings, TimeRange, Window, parse_clock
from tri_planner.core.wording import duration, format_clock
from tri_planner.planning import conditions
from tri_planner.planning.activity import Activity
from tri_planner.planning.places import place
from tri_planner.planning.plan import week_for
from tri_planner.planning.sessions import Sport, monday_of
from tri_planner.planning.trade_offs import times_of
from tri_planner.planning.workouts import describe, for_session
from tri_planner.replanning.service import adapt, after_settings_change, week_schedule
from tri_planner.sources import garmin, weather
from tri_planner.storage.store import HealthDay
from tri_planner.training import readiness
from tri_planner.web.app import create_app
from tri_planner.web.today import today_view

PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)


def client_on(tmp_path, today: date, **kw):
    app = create_app(tmp_path / "t.db", today=lambda: today, **kw)
    return sign_in(TestClient(app))


def todays(store, today: date):
    week = week_for(store.settings(), monday_of(today))
    schedule = week_schedule(store, week, today)
    return week, [p for p in schedule.placements if p.day == today.weekday()]


def a_training_day(store, start: date) -> date:
    """The first day from ``start`` with at least one session."""
    day = start
    while not todays(store, day)[1]:
        day += timedelta(days=1)
    return day


def test_today_lists_the_days_sessions_with_their_targets(tmp_path):
    with client_on(tmp_path, date(2027, 1, 6)) as c:
        store = c.app.state.store
        day = a_training_day(store, date(2027, 1, 6))
    with client_on(tmp_path, day) as c:
        store = c.app.state.store
        week, sessions = todays(store, day)
        html = c.get("/today").text
        settings = store.settings()
        assert "<h1>Today</h1>" in html
        assert f"Week {week.number} of " in html and week.phase.value in html
        assert 'aria-current="page"><i class="i i-today"' in html
        for p in sessions:
            assert p.session.name in html
            assert f'href="/session/{week.start.isoformat()}/{p.session.id}?from=today"' in html
            sport = Sport.BIKE if p.session.sport is Sport.BRICK else p.session.sport
            summary = describe(for_session(p.session, p.minutes), sport, settings).summary
            if p.session.sport is not Sport.STRENGTH:
                assert summary.split(",")[0] in html
            # Each session shows its own start and end, under its window and the window's hours.
            assert times_of(p) in html
            window = next(w for w in settings.windows(p.day) if w.name == p.window)
            assert f"{window.name} window" in html and str(window) in html
        assert 'class="status status-next">Next' in html


def test_a_day_with_nothing_planned_is_a_rest_day(tmp_path):
    today = date(2027, 1, 6)  # a Wednesday
    with client_on(tmp_path, today) as c:
        for w in c.app.state.store.settings().windows(2):
            data = {"weekday": "2", "start": format_clock(w.start), "end": format_clock(w.end)}
            assert c.post("/week/2027-01-04/blocked/add", data=data).status_code == 200
        assert not todays(c.app.state.store, today)[1]
        html = c.get("/today").text
    assert "Rest day" in html and "Nothing planned. Rest is where" in html
    assert "Tomorrow" in html


def test_before_the_plan_starts(tmp_path):
    with client_on(tmp_path, date(2026, 11, 2)) as c:
        start = c.app.state.store.settings().plan_start
        html = c.get("/today").text
        if start > date(2026, 11, 2):
            assert "Training starts on" in html


def test_readiness_on_today(tmp_path):
    today = date(2027, 1, 6)
    app = create_app(tmp_path / "r.db", today=lambda: today)
    store = app.state.store
    for i in range(1, 29):
        store.save_health(HealthDay("garmin", today - timedelta(days=i), (58.0, 66.0)[i % 2], 27000, 80, 50, 80, 20))
    # Last night: short sleep, everything else normal.
    store.save_health(HealthDay("garmin", today, 62.0, 4 * 3600, 80, 50, 80, 20))
    readiness.refresh(store, today - timedelta(days=7), today)
    with sign_in(TestClient(app)) as c:
        html = c.get("/today").text
    assert "Yellow: take it a little easier" in html
    assert "Sleep was short. Your other signals are normal." in html
    assert 'class="strong signal-off-yellow">4 h 00 min · usual 7 h 30' in html


def test_no_readiness_without_health_data(tmp_path):
    # A Monday before its first session: with a session over, This week takes the hint's place (today.html, log).
    monday = date(2027, 1, 4)
    with client_on(tmp_path, monday, now=lambda: datetime.combine(monday, time(0, 30), UTC)) as c:
        # No Garmin key: readiness says what it needs (docs/design/screens/states.html, no-sources).
        assert "Needs Garmin: HRV, sleep and resting heart rate." in c.get("/today").text
        c.app.state.store.save_secret(garmin.KEY_NAME, "not-a-key", "1234", None)
        assert "Readiness" not in c.get("/today").text


def test_your_plan_is_ready_until_a_source_is_connected_or_not_now(tmp_path):
    with client_on(tmp_path, date(2027, 1, 6)) as c:
        assert "Your plan is ready" in c.get("/today").text
        r = c.post("/today/sources-hint/dismiss", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/today"
        assert "Your plan is ready" not in c.get("/today").text
    with client_on(tmp_path / "other", date(2027, 1, 6)) as c:
        c.app.state.store.save_secret(garmin.KEY_NAME, "not-a-key", "1234", None)
        assert "Your plan is ready" not in c.get("/today").text


def test_an_other_activity_shows_its_clock_time():
    from tri_planner.core.settings import ActivityIntensity, ActivityTime, OtherActivity
    from tri_planner.planning.week_types import FixedEvent, FixedKind
    from tri_planner.web.today import Result, event

    game = OtherActivity(
        id="game",
        name="Game",
        intensity=ActivityIntensity.HARD,
        minutes=90,
        times=[ActivityTime(weekday=1, start=time(19, 30)), ActivityTime(weekday=3, start=time(17))],
    )
    settings = Settings(activities=[game])
    tuesday = FixedEvent(1, time(19, 30), 90, FixedKind.ACTIVITY, "Game", ActivityIntensity.HARD)
    thursday = FixedEvent(3, time(17), 90, FixedKind.ACTIVITY, "Game", ActivityIntensity.HARD)
    assert event(tuesday, Result(None), settings).times == "19:30–21:00"
    assert event(thursday, Result(None), settings).times == "17:00–18:30"
    assert event(thursday, Result(None)).start == "17:00"
    # Blocked time without a length shows no clock time.
    blocked = FixedEvent(2, time(7), 0, FixedKind.BLOCKED, "Blocked")
    assert event(blocked, Result(None)).times is None


def test_session_details_show_the_workout_and_when_and_where(tmp_path):
    today = date(2027, 1, 6)
    with client_on(tmp_path, today) as c:
        store = c.app.state.store
        settings = store.settings()
        week = week_for(settings, monday_of(today))
        schedule = week_schedule(store, week, today)
        p = next(p for p in schedule.placements if p.session.sport is Sport.BIKE and p.day >= today.weekday())
        html = c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text
        assert f"<h1>{p.session.name}</h1>" in html
        assert f"Week {week.number}</a>" in html
        assert 'aria-current="page"><i class="i i-week"' in html
        d = describe(for_session(p.session, p.minutes), Sport.BIKE, settings)
        for step in d.steps:
            assert step.what in html
        assert 'class="profile s-bike"' in html
        assert times_of(p) in html
        assert f'<dt>Starts</dt><dd class="num">{format_clock(p.start)}, ends {format_clock(p.end)}</dd>' in html
        window = next(w for w in settings.windows(p.day) if w.name == p.window)
        assert f'<dt>Window</dt><dd class="num">{window.name}, {window}' in html
        assert place(settings, p)[0] in html
        assert "TSS" in html
        # The words a beginner may not know, said plainly: the ones this page uses.
        assert "What the words mean" in html and "Training stress score" in html
        assert ("FTP" in html) == ("Functional threshold power" in html)
        # From Today, the back link goes to Today.
        assert (
            '/today"><i class="i i-chevron-left"'
            in c.get(f"/session/{week.start.isoformat()}/{p.session.id}?from=today").text
        )


def test_an_unknown_session_is_404(tmp_path):
    with client_on(tmp_path, date(2027, 1, 6)) as c:
        assert c.get("/session/2027-01-04/bike-99").status_code == 404
        assert c.get("/session/2030-01-07/bike-1").status_code == 404


def test_every_session_on_the_week_links_to_its_details(tmp_path):
    with client_on(tmp_path, date(2027, 1, 6)) as c:
        store = c.app.state.store
        week = week_for(store.settings(), date(2027, 1, 4))
        schedule = week_schedule(store, week, date(2027, 1, 6))
        html = c.get("/week/2027-01-04").text
        for p in schedule.placements:
            assert f'href="/session/2027-01-04/{p.session.id}"' in html
            assert c.get(f"/session/2027-01-04/{p.session.id}").status_code == 200


def test_a_done_session_compares_planned_and_done(tmp_path):
    today = date(2027, 1, 6)
    app = create_app(tmp_path / "d.db", today=lambda: today)
    store = app.state.store
    yesterday = today - timedelta(days=1)
    week = week_for(store.settings(), monday_of(today))
    # Planned ahead, from its Monday, as weeks are: a first solve on its Wednesday leaves Monday and Tuesday empty.
    schedule = week_schedule(store, week, week.start)
    p = next(p for p in schedule.placements if p.day == yesterday.weekday() and p.session.sport is not Sport.BRICK)
    start = datetime(yesterday.year, yesterday.month, yesterday.day, 7, 0, tzinfo=store.settings().zone())
    sport = p.session.sport.value
    store.save_activity(
        Activity("garmin", "1", sport, sport, None, start.astimezone(UTC), p.minutes * 60 - 120, 5000.0, 135.0)
    )
    with sign_in(TestClient(app)) as c:
        html = c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text
    assert "Planned and done" in html
    assert (
        f'<td>Time</td><td class="num">{duration(p.minutes)}</td><td class="num">{duration(p.minutes - 2)}</td>' in html
    )
    assert "135 bpm avg" in html and "From Garmin" in html
    assert "Done at 7:00" in html
    assert "How it went" in html and "Close to plan: 2 minutes short" in html
    # Done: planned load against the synced one, no profile, and no When and where card.
    assert "<td>Load</td>" in html and 'class="profile' not in html and "When and where" not in html


def _window(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def test_a_swim_shows_the_pools_hours_in_its_window(tmp_path):
    today = date(2027, 1, 6)
    app = create_app(tmp_path / "s.db", today=lambda: today)
    store = app.state.store
    # Windows wider than the pool's hours: the pool opens and closes inside them.
    routine = Routine(
        weekdays=[_window("Morning", "5:30", "9:00"), _window("Midday", "11:00", "14:00")],
        weekends=[_window("Morning", "6:00", "12:00")],
    )
    store.save_settings(store.settings().model_copy(update={"routine": routine}))
    after_settings_change(store, today)
    settings = store.settings()
    week = week_for(settings, monday_of(today))
    swims = [p for p in week_schedule(store, week, today).placements if p.session.sport is Sport.SWIM]
    assert swims
    with sign_in(TestClient(app)) as c:
        for p in swims:
            html = c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text
            window = next(w for w in settings.windows(p.day) if w.name == p.window)
            pool = next(r for r in settings.facilities[Facility.POOL].on(p.day) if r.start <= p.start < r.end)
            assert f"{window.name}, {window}, pool open {pool}." in html
    # In the default routine the morning window sits inside the pool's hours: no opening hours to add.
    with client_on(tmp_path / "default", today) as c:
        store = c.app.state.store
        week = week_for(store.settings(), monday_of(today))
        p = next(p for p in week_schedule(store, week, today).placements if p.session.sport is Sport.SWIM)
        assert "pool open" not in c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text


def test_outdoor_sessions_show_the_forecast_for_their_own_hours(tmp_path):
    may = date(2027, 5, 10)
    app = create_app(tmp_path / "w.db", today=lambda: may, forecast_fetch=lambda lat, lon: forecast_json(may))
    store = app.state.store
    settings = store.settings().model_copy(update={"location": PLACE})
    store.save_settings(settings)
    weather.refresh(store, lambda lat, lon: forecast_json(may))
    week = week_for(settings, may)
    schedule = week_schedule(store, week, may)
    outdoor = [p for p in schedule.placements if not p.indoor and p.session.sport in (Sport.BIKE, Sport.RUN)]
    assert outdoor, "May has outdoor sessions"
    p = outdoor[0]
    with sign_in(TestClient(app)) as c:
        html = c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text
        assert "Forecast" in html and "12 °C, feels like 11 °C" in html and "wind 10 km/h" not in html
        assert "Fine to" in html
        indoor = next((q for q in schedule.placements if q.session.sport is Sport.SWIM), None)
        if indoor:
            assert "Forecast" not in c.get(f"/session/{week.start.isoformat()}/{indoor.session.id}").text


def test_session_forecast_names_a_bad_condition():
    may = date(2027, 5, 10)
    settings = Settings(location=PLACE)
    data = forecast_json(may, bad={(may, 6): FREEZING_RAIN})
    f = weather.parse_open_meteo(data, datetime.now(UTC), 10.0, 20.0)
    span = TimeRange(start=time(6, 15), end=time(7, 30))
    s = conditions.session_forecast(settings, f, may, span, may)
    assert s.condition == "Freezing rain" and s.hours == "6:15–7:30" and s.days_out == 0
    # Named with its hours, as the week's day header does.
    assert s.warning == "Freezing rain forecast 6:00–7:00, 0 °C"
    assert s.line.startswith("Freezing rain forecast 6:00–7:00 · 0 °C, feels −4")
    assert ("Wind", "10 km/h") in s.rows
    assert s.icy and s.replan_note is None  # today: the evening re-plan has looked at it
    assert s.at(time(6, 15)) == "0 °C at 6:15, freezing rain forecast 6:00–7:00"
    # Only the session's own hours count: from 7:00 the freezing rain is over.
    later = conditions.session_forecast(settings, f, may, TimeRange(start=time(7), end=time(8)), may)
    assert later.condition is None and later.warning is None and later.line.startswith("12 °C")
    assert not later.icy and later.at(time(7)) == "12 °C at 7:00, dry"
    assert conditions.session_forecast(settings, None, may, span, may) is None


def test_a_bad_forecast_the_evening_replan_has_not_reached_says_when_it_will():
    monday = date(2027, 5, 10)
    friday = monday + timedelta(days=4)
    settings = Settings(location=PLACE)
    data = forecast_json(monday, bad={(friday, 7): FREEZING_RAIN, (friday, 8): FREEZING_RAIN})
    f = weather.parse_open_meteo(data, datetime.now(UTC), 10.0, 20.0)
    span = TimeRange(start=time(8, 10), end=time(8, 50))
    s = conditions.session_forecast(settings, f, friday, span, monday)
    assert s.warning == "Freezing rain forecast 8:00–9:00, 0 °C"
    # Friday is 4 days out: the evening re-plan first looks at it 3 days before, on Tuesday.
    assert s.replan_note == "Re-planned Tuesday evening if it holds."
    # Once the re-plan reaches the day, no note.
    assert conditions.session_forecast(settings, f, friday, span, friday - timedelta(days=3)).replan_note is None
    # A fine day far out has nothing to re-plan.
    calm = conditions.session_forecast(settings, f, friday, TimeRange(start=time(17), end=time(18)), monday)
    assert calm.replan_note is None and calm.warning is None


def test_snow_and_cold_rain_are_icy_but_cold_dry_air_and_rain_are_not():
    from forecasts import HEAVY_SNOW, RAIN

    may = date(2027, 5, 10)
    settings = Settings(location=PLACE)
    data = forecast_json(
        may,
        bad={
            (may, 6): HEAVY_SNOW,
            (may, 7): {"temperature_2m": -1.0, "precipitation": 0.5, "weather_code": 61},
            (may, 8): {"temperature_2m": -5.0, "apparent_temperature": -9.0},
            (may, 9): RAIN,
        },
    )
    f = weather.parse_open_meteo(data, datetime.now(UTC), 10.0, 20.0)

    def at(hour: int):
        return conditions.session_forecast(settings, f, may, TimeRange(start=time(hour), end=time(hour, 30)), may)

    assert at(6).icy and at(7).icy
    assert not at(8).icy and not at(9).icy
    assert at(9).at(time(9)) == "12 °C at 9:00, rain forecast 9:00–10:00"


def test_today_view_without_a_week(tmp_path):
    from tri_planner.storage.store import Store

    store = Store(tmp_path / "v.db")
    view = today_view(store, date(2040, 1, 2))
    assert view["week"] is None and view["slots"] == []


def test_fuelling_on_today_and_on_a_long_sessions_details(tmp_path):
    from tri_planner.training import nutrition

    today = date(2027, 1, 6)
    app = create_app(tmp_path / "f.db", today=lambda: today)
    store = app.state.store
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74}))
    week = week_for(store.settings(), monday_of(today))
    schedule = week_schedule(store, week, today)
    targets = nutrition.fuelling_today(store, today)
    long = next(p for p in schedule.placements if p.session.long and p.minutes > 90)
    short = next(p for p in schedule.placements if p.session.endurance and p.minutes < 60)
    with sign_in(TestClient(app)) as c:
        html = c.get("/today").text
        assert "Fuelling today" in html
        assert f"{targets.carbs_g[0]}–{targets.carbs_g[1]} <small>g</small>" in html
        assert "Protein" in html
        # Nothing weighed: the weight in Settings, said so (docs/design/screens/states.html, no-sources).
        assert targets.long_day or "From the weight in Settings." in html
        details = c.get(f"/session/{week.start.isoformat()}/{long.session.id}").text
        f = nutrition.session_fuelling(long.minutes, 74, store.settings())
        assert (
            "Over 90 min" in details and f"{f.carbs_total_g[0]}–{f.carbs_total_g[1]} <small>g carbs</small>" in details
        )
        assert "not medical advice" in details
        brief = c.get(f"/session/{week.start.isoformat()}/{short.session.id}").text
        assert "<dt>Fuelling</dt><dd>Under 1 h: water is enough</dd>" in brief


def test_no_fuelling_card_without_a_weight(tmp_path):
    with client_on(tmp_path, date(2027, 1, 6)) as c:
        assert "Fuelling today" not in c.get("/today").text


def test_stored_readiness_does_not_ask_for_garmin(tmp_path):
    # Readiness from synced data, with no key saved (an import, or a key removed): the page reads it, and the
    # Readiness card doesn't say it needs Garmin.
    today = date(2027, 1, 6)
    app = create_app(tmp_path / "r.db", today=lambda: today)
    store = app.state.store
    for i in range(1, 29):
        store.save_health(HealthDay("garmin", today - timedelta(days=i), (58.0, 66.0)[i % 2], 27000, 80, 50, 80, 20))
    store.save_health(HealthDay("garmin", today, 40.0, 3 * 3600, 95, 10, 80, 20))
    readiness.refresh(store, today - timedelta(days=7), today)
    view = today_view(store, today)
    assert view["readiness"].level is not None and not view["needs_garmin"]
    with sign_in(TestClient(app)) as c:
        assert "Needs Garmin" not in c.get("/today").text


def test_next_is_the_first_session_that_has_not_ended(tmp_path):
    """A session that is over with nothing synced isn't Next, on Today or the Week page; once every session has
    ended, nothing is."""
    with client_on(tmp_path, date(2027, 1, 6)) as c:
        store = c.app.state.store
        day = date(2027, 1, 6)
        while len(todays(store, day)[1]) < 2:
            day += timedelta(days=1)
    week, sessions = todays(c.app.state.store, day)
    first, second = sorted(sessions, key=lambda p: p.start)[:2]
    zone = c.app.state.store.settings().zone()

    def at(t: time) -> datetime:
        return datetime.combine(day, t, tzinfo=zone).astimezone(UTC)

    after_first = at(first.end)
    with client_on(tmp_path, day, now=lambda: after_first) as c:
        today = c.get("/today").text
        next_card = today.split('class="status status-next">Next')[0].rsplit("session-title", 1)[1]
        assert second.session.name in next_card and first.session.name not in next_card
        week_html = c.get(f"/week/{week.start.isoformat()}").text
        assert week_html.count('class="status status-next">Next') >= 1
        view = today_view(c.app.state.store, day, after_first)
        cards = [card for slot in view["slots"] for card in slot.cards]
        assert [card.placement.session.id for card in cards if card.is_next] == [second.session.id]

    last_end = max(p.end for p in sessions)
    late = at(last_end)
    with client_on(tmp_path, day, now=lambda: late) as c:
        assert 'class="status status-next">Next' not in c.get("/today").text
        assert 'class="status status-next">Next' not in c.get(f"/week/{week.start.isoformat()}").text


def test_todays_fuel_box_says_sodium_only_for_a_session_over_2_hours(tmp_path):
    # docs/design/screens/today.html, long-day: a session over 2 h adds the sodium sentence to its fuel box.
    from tri_planner.training import nutrition

    monday = date(2027, 3, 1)
    db = tmp_path / "s.db"
    store = create_app(db, today=lambda: monday).state.store
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74}))
    week = week_for(store.settings(), monday)
    placements = week_schedule(store, week, monday).placements
    long = next(p for p in placements if p.minutes > nutrition.SODIUM_FROM_MINUTES)
    sodium = nutrition.session_fuelling(long.minutes, 74, store.settings()).sodium.strip()
    assert sodium.startswith("Take about 300–600 mg of sodium an hour")

    def page(day: int) -> str:
        on = monday + timedelta(days=day)
        with sign_in(TestClient(create_app(db, today=lambda: on))) as c:
            return c.get("/today").text

    html = page(long.day)
    assert "Fuel during:" in html and sodium.replace("'", "&#39;") in html
    over = {p.day for p in placements if p.minutes > nutrition.SODIUM_FROM_MINUTES}
    fuelled = {p.day for p in placements if p.minutes > nutrition.FUELLING_CARD_MINUTES} - over
    assert fuelled  # a day whose longest session is fuelled but under 2 h
    for day in fuelled:
        html = page(day)
        assert "Fuel during:" in html and "mg of sodium" not in html


def test_a_bad_night_warns_and_says_the_plan_is_unchanged(tmp_path):
    with client_on(tmp_path, date(2027, 1, 6)) as c:
        store = c.app.state.store
        day = date(2027, 1, 6)
        while not any(p.session.endurance and p.session.hard for p in todays(store, day)[1]):
            day += timedelta(days=1)
    with client_on(tmp_path, day) as c:
        store = c.app.state.store
        for i in range(1, 29):
            hrv = (58.0, 66.0)[i % 2]
            store.save_health(HealthDay("garmin", day - timedelta(days=i), hrv, 27000, 80, 50, 80, 20))
        store.save_health(HealthDay("garmin", day, 62.0, 27000, 80, 50, 80, 20))
        readiness.refresh(store, day - timedelta(days=7), day)
        before = [(p.session.name, p.start) for p in todays(store, day)[1]]
        html = c.get("/today").text
        assert "ready-warning" not in html and "ready-plan" not in html  # a normal night

        store.save_health(HealthDay("garmin", day, sleep_seconds=3 * 3600, sleep_score=30))
        readiness.refresh(store, day, day)
        html = c.get("/today").text
        assert "<strong>Very short night.</strong> You slept 3 h 00 min, 4 h 30 min under your usual 7 h 30." in html
        assert "Your plan has not been changed." in html and "is sensible. It&#39;s your call." in html
        assert [(p.session.name, p.start) for p in todays(store, day)[1]] == before

        # Red, and the rule made the session easy: the card doesn't say the plan is unchanged.
        store.save_health(HealthDay("garmin", day, resting_hr=65))
        readiness.refresh(store, day, day)
        adapt(store, day)
        html = c.get("/today").text
        assert "Low readiness already changed today&#39;s plan." in html and "has not been changed" not in html
