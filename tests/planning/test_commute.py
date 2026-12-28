"""Commutes as training: easy runs and rides split into commute legs and the rest in a window (synthetic data only)."""

import re
from datetime import UTC, date, datetime, time, timedelta

import pytest
from pydantic import ValidationError
from rules import assert_hard_rules
from week_times import from_rows, save

from tri_planner.core.settings import Commute, CommuteLegs, Direction, Routine, Settings, Window, parse_clock
from tri_planner.core.wording import format_clock
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Status
from tri_planner.planning.options import commute_eligible, commute_legs, commute_misfit, commute_slack
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import Keep, WeekEdits, day_before, plan_week, week_windows
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.trade_offs import describe_parts
from tri_planner.planning.week_types import COMMUTE, Leg, Placement, Schedule, ScheduleRequest, minute_of
from tri_planner.storage.store import Store
from tri_planner.training.matching import match_week

MONDAY = date(2027, 2, 15)  # February: rides stay indoors


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def design_settings(**commute) -> Settings:
    """The design's athlete: windows before and after a 9-to-5, a short Friday, a run commute Monday to Thursday."""
    s = Settings(activities=[])
    s.routine = Routine(
        weekdays=[w("Morning", "5:45", "8:30"), w("Evening", "17:30", "21:00")],
        weekends=[w("Morning", "7:00", "12:00"), w("Evening", "16:00", "20:00")],
        days={4: [w("Morning", "5:45", "7:00")]},
    )
    s.commute = Commute(**{"run_minutes": 15, "bike": True, "bike_minutes": 10, "days": [0, 1, 2, 3], **commute})
    return s


def easy_run(minutes: int, id: str = "run-1") -> Session:
    return Session(id, Sport.RUN, "Easy run with strides", minutes, Intensity.EASY, priority=15, commute=True)


def solve_one(settings: Settings, *sessions: Session, **kw) -> Schedule:
    return solve(settings, ScheduleRequest(MONDAY, list(sessions), windows=settings.routine.week(), **kw))


def test_only_easy_runs_and_rides_can_go_on_a_commute(settings):
    week = season(settings)[3]

    eligible = [s for s in sessions_for(settings, week) if commute_eligible(s)]
    assert eligible
    assert all(s.sport in (Sport.RUN, Sport.BIKE) and not (s.hard or s.long or s.key) for s in eligible)
    names = {s.name for s in sessions_for(settings, week) if not commute_eligible(s)}
    assert "Long run" in names and "Long ride" in names


def test_a_40_minute_run_uses_one_leg_and_25_minutes_in_a_window():
    # Both legs would leave 10 minutes, under the 20-minute rest: one leg, and the other way is transit.
    sets = commute_legs(design_settings().commute, easy_run(40))
    assert [(tuple(leg.direction for leg in legs), rest) for legs, rest in sets] == [
        ((Direction.TO_WORK,), 25),
        ((Direction.HOME,), 25),
    ]


def test_a_30_minute_run_is_both_legs_and_a_15_minute_one_is_one_leg():
    commute = design_settings().commute
    assert [rest for _, rest in commute_legs(commute, easy_run(30))] == [0]
    assert [len(legs) for legs, _ in commute_legs(commute, easy_run(15))] == [1, 1]


def test_always_both_legs_never_uses_one():
    commute = design_settings(legs=CommuteLegs.BOTH).commute
    for minutes in (15, 30, 40, 60):
        assert all(len(legs) == 2 for legs, _ in commute_legs(commute, easy_run(minutes)))


def test_without_a_shower_only_the_leg_home():
    commute = design_settings(shower=False).commute
    assert all(legs == (Leg(Direction.HOME, time(17), 15),) for legs, _ in commute_legs(commute, easy_run(45)))
    with pytest.raises(ValidationError, match="shower"):
        Commute(shower=False, legs=CommuteLegs.BOTH)


def test_bike_legs_ride_in_any_month():
    # A commute is the athlete's own transport: "Rides go outdoors" doesn't keep a bike commute off in winter.
    ride = Session("bike-1", Sport.BIKE, "Endurance ride", 60, Intensity.EASY, commute=True)
    settings = design_settings()
    assert not settings.ride_outdoors(MONDAY.month)
    assert commute_legs(settings.commute, ride)
    schedule = solve_one(settings, ride)
    (p,) = schedule.placements
    assert p.legs and p.session.sport is Sport.BIKE
    assert_hard_rules(settings, schedule)
    assert not any("No bike commutes" in t for t in schedule.tradeoffs)


def test_the_solver_puts_an_easy_run_on_the_commute_with_the_rest_in_a_window():
    settings = design_settings()
    schedule = solve_one(settings, easy_run(60))
    (p,) = schedule.placements
    assert p.legs and p.day in settings.commute.days
    assert p.total_minutes == 60
    assert sum(leg.minutes for leg in p.legs) + p.minutes == 60
    assert_hard_rules(settings, schedule)
    assert any("goes on the commute" in t for t in schedule.tradeoffs)


def test_a_session_the_legs_cover_has_no_window():
    settings = design_settings()
    schedule = solve_one(settings, easy_run(30))
    (p,) = schedule.placements
    assert (p.window, p.minutes, p.total_minutes) == (COMMUTE, 0, 30)
    assert p.start == time(8, 30)
    assert describe_parts(p) == "15 min to work, 15 min home"
    assert_hard_rules(settings, schedule)


def test_the_most_commute_days_a_week():
    settings = design_settings(max_days=2)
    runs = [easy_run(30, f"run-{i}") for i in range(1, 5)]
    schedule = solve_one(settings, *runs)
    assert sum(1 for p in schedule.placements if p.legs) == 2
    assert_hard_rules(settings, schedule)


def test_no_commute_on_a_skipped_day_or_without_a_commute():
    settings = design_settings(days=[1])
    schedule = solve_one(settings, easy_run(30), commute_off={1})
    assert not schedule.placements[0].legs
    settings.commute = None
    assert not solve_one(settings, easy_run(30)).placements[0].legs


def test_bad_weather_keeps_the_session_off_the_commute_unless_allowed():
    settings = design_settings(days=[1])
    drizzle = {(1, 8): 1, (1, 17): 1}
    schedule = solve_one(settings, easy_run(30), weather=drizzle)
    assert not schedule.placements[0].legs
    # Allowed, the commuting bonus outweighs a small penalty, but not a storm.
    settings = design_settings(days=[1], bad_weather=True)
    schedule = solve_one(settings, easy_run(30), weather=drizzle)
    assert schedule.placements[0].legs and schedule.placements[0].weather_penalty == 1
    storm = {(1, h): 5 for h in range(24)}
    assert not solve_one(settings, easy_run(30), weather=storm).placements[0].legs


def test_hard_and_long_sessions_never_go_on_the_commute():
    settings = design_settings()
    tempo = Session("run-1", Sport.RUN, "Tempo or hills", 30, Intensity.HARD, key=True, commute=True)
    longrun = Session("run-2", Sport.RUN, "Long run", 30, Intensity.EASY, long=True, commute=True)
    schedule = solve_one(settings, tempo, longrun)
    assert not any(p.legs for p in schedule.placements)


def test_legs_never_overlap_an_other_activity():
    from tri_planner.planning.week_types import FixedEvent, FixedKind

    settings = design_settings(days=[1])
    busy = FixedEvent(1, time(16, 30), 60, FixedKind.BLOCKED, "Blocked")
    schedule = solve_one(settings, easy_run(15), fixed=[busy])
    (p,) = schedule.placements
    assert all(leg.direction is Direction.TO_WORK for leg in p.legs)


def test_every_week_of_the_season_keeps_the_hard_rules_with_a_commute():
    settings = design_settings(days=[0, 1, 2, 3, 4], max_days=3, bad_weather=True)
    previous = None
    commutes = 0
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        assert not schedule.dropped, (week.number, [s.name for s in schedule.dropped])
        commutes += sum(1 for p in schedule.placements if p.legs)
        previous = schedule
    assert commutes > len(season(settings))


def test_always_both_legs_keeps_the_hard_rules_all_season():
    settings = design_settings(legs=CommuteLegs.BOTH, run_minutes=20, bike_minutes=25)
    previous = None
    for week in season(settings)[::3]:
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        for p in schedule.placements:
            assert len(p.legs) in (0, 2)
        previous = schedule


def test_a_commute_session_is_stored_and_read_back(tmp_path):
    settings = design_settings()
    store = Store(tmp_path / "t.db")
    store.save_settings(settings)
    week = season(settings)[0]
    schedule = plan_week(settings, week)
    store.save_schedule(schedule)
    back = store.schedule(week.start)
    assert [p.legs for p in back.placements] == [p.legs for p in schedule.placements]
    assert any(p.legs for p in back.placements)
    assert back.planned_minutes == schedule.planned_minutes


def test_a_kept_commute_stays_on_its_legs():
    settings = design_settings()
    week = season(settings)[0]
    first = plan_week(settings, week)
    p = next(p for p in first.placements if p.legs)
    edits = WeekEdits(keep=[Keep.of(p)])
    again = plan_week(settings, week, edits, last_solve=first)
    q = next(q for q in again.placements if q.session.id == p.session.id)
    assert (q.day, q.legs, q.window) == (p.day, p.legs, p.window)


def test_a_done_commute_stays_where_it_was():
    settings = design_settings()
    week = season(settings)[0]
    first = plan_week(settings, week)
    p = next(p for p in first.placements if p.legs)
    today = week.start + timedelta(days=p.day + 1)
    again = plan_week(settings, week, last_solve=first, today=today)
    q = next(q for q in again.placements if q.session.id == p.session.id)
    assert (q.day, q.legs, q.minutes) == (p.day, p.legs, p.minutes)


def test_bad_weather_takes_a_session_off_the_commute_with_undo():
    settings = design_settings()
    week = season(settings)[0]
    first = plan_week(settings, week)
    p = next(p for p in first.placements if p.legs)
    storm = {(d, h): 8 for d in range(7) for h in (8, 17)}
    again = plan_week(settings, week, last_solve=first, weather=storm, weather_reasons={(p.day, 8): "Freezing rain"})
    q = next(q for q in again.placements if q.session.id == p.session.id)
    assert not q.legs
    # The run or the ride, whichever of the equally good weeks put on the commute.
    word = "run" if p.session.sport is Sport.RUN else "ride"
    assert q.weather_change and f"commute {word} moved to" in q.weather_change
    assert q.was_legs == p.legs


def activity(sport: str, day: int, hour: int, minute: int, minutes: float) -> Activity:
    at = datetime(MONDAY.year, MONDAY.month, MONDAY.day, hour, minute, tzinfo=UTC) + timedelta(days=day)
    return Activity("test", f"{sport}-{day}-{hour}-{minute}", sport, sport, None, at, minutes * 60)


def test_runs_at_commute_time_match_the_legs():
    run = easy_run(60)
    legs = (Leg(Direction.TO_WORK, time(8, 30), 15), Leg(Direction.HOME, time(17), 15))
    p = Placement(run, 1, "Evening", time(17, 30), 30, False, False, legs=legs)
    schedule = Schedule(MONDAY, [p], [], [], [], 0, True)
    acts = [activity("run", 1, 8, 31, 15), activity("run", 1, 17, 1, 16), activity("run", 1, 17, 35, 30)]
    actuals = match_week(schedule, acts, UTC, MONDAY + timedelta(days=7), MONDAY)
    result = actuals.sessions[run.id]
    assert result.status is Status.DONE and result.minutes == 61
    assert not actuals.unplanned
    # Only the leg to work: partly done.
    actuals = match_week(schedule, acts[:1], UTC, MONDAY + timedelta(days=7), MONDAY)
    assert actuals.sessions[run.id].status is Status.PARTIAL


def test_parts_are_in_time_order():
    legs = (Leg(Direction.TO_WORK, time(8, 30), 15), Leg(Direction.HOME, time(17), 15))
    p = Placement(easy_run(60), 1, "Morning", time(6), 30, False, False, legs=legs)
    assert [part.where for part in p.parts] == ["Morning", "To work", "Home"]
    assert minute_of(p.parts[0].end) == 6 * 60 + 30


def test_commute_settings_are_checked():
    with pytest.raises(ValidationError, match="tick at least one"):
        Commute(run=False, bike=False)
    with pytest.raises(ValidationError, match="leave work"):
        Commute(leave_home=time(8), leave_work=time(8, 5))
    assert Settings.model_validate(Settings().model_dump()).commute is None
    saved = design_settings().model_dump(mode="json")
    assert Settings.model_validate(saved).commute == design_settings().commute


# The pages: Week, Today and Session details with a commute (docs/design/screens/*.html, the commute states)


@pytest.fixture
def commute_client(tmp_path):
    from fastapi.testclient import TestClient
    from signin import sign_in

    from tri_planner.web.app import create_app

    # Tuesday of a week in May: bike commutes are in season.
    app = create_app(tmp_path / "c.db", today=lambda: date(2027, 5, 4))
    with TestClient(app) as c:
        c = sign_in(c)
        store = c.app.state.store
        s = store.settings()
        s.routine = design_settings().routine
        s.activities = []
        s.commute = design_settings(days=[0, 1, 2, 3], max_days=3).commute
        s.gym_bikes = s.gym_treadmills = True  # the week these tests were written for
        store.save_settings(s)
        yield c


def _on_commute(client, monday: date):
    from tri_planner.replanning.service import week_schedule

    store = client.app.state.store
    week = next(w for w in season(store.settings()) if w.start == monday)
    return week, week_schedule(store, week, date(2027, 5, 4))


def test_the_week_has_commute_rows_and_a_session_in_parts(commute_client):
    monday = date(2027, 5, 3)
    week, schedule = _on_commute(commute_client, monday)
    assert any(p.legs for p in schedule.placements)
    r = commute_client.get(f"/week/{monday}")
    assert r.status_code == 200
    assert 'title="To work, ' in r.text and 'title="Home, ' in r.text and '<span class="time">8:30</span>' in r.text
    assert "Part 1 of" in r.text
    # The commute is off on Fridays: the column has no leg and no transit.
    grid = r.text[r.text.index('class="hg tg') :]
    columns = re.findall(
        r'<div class="col[^>]*data-day="(\d)">(.*?)(?=<div class="col|<summary|</details>|$)', grid, re.S
    )
    on_commute = {int(d) for d, html in columns if 'class="transit"' in html or " leg" in html}
    assert on_commute and 4 not in on_commute


def test_skipping_the_commute_and_undo(commute_client):
    monday = date(2027, 5, 3)
    week, schedule = _on_commute(commute_client, monday)
    day = next(p.day for p in schedule.placements if p.legs and p.day >= 1)
    r = commute_client.post(f"/week/{monday}/commute/{day}/skip")
    assert r.status_code == 200 and "you skipped the commute" in r.text and "Skipped" in r.text
    store = commute_client.app.state.store
    assert not any(p.legs and p.day == day for p in store.schedule(monday).placements)
    assert store.edits(monday).commute_off == [day]
    r = commute_client.post(f"/week/{monday}/changes/commute-{day}/undo")
    assert r.status_code == 200 and "you skipped the commute" not in r.text
    assert store.edits(monday).commute_off == []


def test_today_and_session_details_on_a_commute_day(commute_client):
    from dataclasses import replace

    monday = date(2027, 5, 3)
    week, schedule = _on_commute(commute_client, monday)
    store = commute_client.app.state.store
    # Today (Tuesday): an easy run of 40 minutes, 15 to work and 25 in the evening.
    run = easy_run(40, "run-9")
    legs = (Leg(Direction.TO_WORK, time(8, 30), 15),)
    p = Placement(run, 1, "Evening", time(17, 30), 25, False, False, legs=legs)
    schedule.placements = [q for q in schedule.placements if q.day != 1] + [p]
    store.save_schedule(schedule)
    r = commute_client.get("/today")
    assert r.status_code == 200
    assert "Commute to work" in r.text and "Part 1 of 2" in r.text and "Part 2 of 2" in r.text
    assert "40 min: 15 to work · 25 at 17:30" in r.text and "Skip commute today" in r.text
    assert "Transit home" in r.text and "A leg home would leave 10 min" in r.text
    r = commute_client.get(f"/session/{monday}/run-9")
    assert r.status_code == 200
    assert "40 min in 2 parts" in r.text and "The parts" in r.text and "Why it&#39;s in parts" in r.text
    # Wholly on the commute.
    whole = replace(p, window="Commute", minutes=0, start=time(8, 30), legs=(*legs, Leg(Direction.HOME, time(17), 15)))
    schedule.placements = [q for q in schedule.placements if q.session.id != "run-9"] + [
        replace(whole, session=easy_run(30, "run-9"))
    ]
    store.save_schedule(schedule)
    r = commute_client.get(f"/session/{monday}/run-9")
    assert "This commute is today&#39;s whole run" in r.text
    assert "Commute home" in commute_client.get("/today").text


def test_a_commute_shows_each_legs_forecast_and_icy_advice_only_when_forecast(commute_client):
    from dataclasses import replace

    from forecasts import FREEZING_RAIN, forecast_json

    from tri_planner.core.settings import Location
    from tri_planner.sources import weather

    store = commute_client.app.state.store
    s = store.settings()
    s.location = Location(name="Testville", latitude=10.0, longitude=20.0)
    store.save_settings(s)
    today = date(2027, 5, 4)
    monday = date(2027, 5, 10)  # next week: Monday is 6 days out, past the evening re-plan's 3 days
    week, schedule = _on_commute(commute_client, monday)
    run = easy_run(30, "run-9")
    legs = (Leg(Direction.TO_WORK, time(8, 30), 15), Leg(Direction.HOME, time(17), 15))
    p = Placement(run, 0, "Commute", time(8, 30), 0, False, False, legs=legs)
    schedule.placements = [q for q in schedule.placements if q.day != 0] + [p]
    store.save_schedule(schedule)

    weather.refresh(store, lambda lat, lon: forecast_json(today, bad={(monday, 8): FREEZING_RAIN}))
    html = commute_client.get(f"/session/{monday}/run-9").text
    # Each leg's own hours: freezing rain on the way in, dry on the way home.
    assert "0 °C at 8:30, freezing rain forecast 8:00–9:00; 12 °C at 17:00, dry." in html
    assert "Re-planned Friday evening if it holds." in html
    assert "No strides on the way in: the pavement may be icy." in html
    assert "skip them if it&#39;s dark" in html  # the way home is dry

    weather.refresh(store, lambda lat, lon: forecast_json(today))
    html = commute_client.get(f"/session/{monday}/run-9").text
    assert "12 °C at 8:30, dry; 12 °C at 17:00, dry" in html and "Re-planned" not in html
    assert "icy" not in html and "No strides on the way in: you carry a bag." in html

    # Today, on a commute day with freezing rain on the way in.
    tuesday = replace(p, day=1)
    week, schedule = _on_commute(commute_client, date(2027, 5, 3))
    schedule.placements = [q for q in schedule.placements if q.day != 1] + [tuesday]
    store.save_schedule(schedule)
    weather.refresh(store, lambda lat, lon: forecast_json(today, bad={(today, 8): FREEZING_RAIN}))
    html = commute_client.get("/today").text
    assert "Freezing rain forecast 8:00–9:00 · 0 °C, feels −4" in html
    assert "the pavement may be icy" in html


def test_the_watch_gets_one_workout_per_part():
    from tri_planner.sending.send_workouts import workouts_for

    settings = design_settings()
    legs = (Leg(Direction.TO_WORK, time(8, 30), 15),)
    p = Placement(easy_run(40), 1, "Evening", time(17, 30), 25, True, False, legs=legs)
    works = workouts_for(settings, p, MONDAY + timedelta(days=1))
    assert [w.name for w in works] == ["Easy run 1/2: to work", "Easy run 2/2: evening"]
    assert [w.part for w in works] == ["to_work", "window"]
    assert [round(w.seconds / 60) for w in works] == [15, 25]


def _trip_form(usual: list[Window]) -> dict:
    """A day's editor form with every usual window removed and a hotel window 6:00–7:00 added."""
    form = {"new_name": "Hotel", "new_start": "6:00", "new_end": "7:00"}
    for i, x in enumerate(usual):
        form |= {f"w_{i}_name": x.name, f"w_{i}_start": str(x.start), f"w_{i}_end": str(x.end), f"w_{i}_removed": "on"}
    return form


def test_a_trip_day_has_no_commute_and_a_skipped_commute_goes_into_a_window(commute_client, one_worker):
    """The persona QA case: a work trip changes two commute days' windows (no usual window left, only a hotel
    window), then the athlete skips another day's commute. The trip days have no commute, the skipped session goes
    whole into a window (not onto a trip day's commute home), and the change names it and where it went."""
    # Other equally good weeks drop the skipped session for another; this one keeps it.
    one_worker(1)
    monday = date(2027, 5, 3)
    store = commute_client.app.state.store
    settings = store.settings()
    for day in (2, 3):
        r = save(commute_client, monday, from_rows(day, _trip_form(settings.windows(day))))
        assert r.status_code == 200
    assert "Wednesday: no commute" in r.text and "Thursday: no commute" in r.text
    schedule = store.schedule(monday)
    assert not [p for p in schedule.placements if p.legs and p.day in (2, 3)]
    edits = store.edits(monday)
    assert edits.no_commute(settings) == {2, 3}
    assert_hard_rules(settings, schedule, windows=week_windows(settings, edits), no_commute={2, 3})

    # Skip Tuesday's commute: its session goes whole into a window, never on a trip day's commute.
    on_tuesday = [p for p in schedule.placements if p.day == 1 and p.legs]
    assert on_tuesday, "Tuesday's easy session should be on the commute"
    moved = on_tuesday[0].session
    r = commute_client.post(f"/week/{monday}/commute/1/skip")
    assert r.status_code == 200
    schedule = store.schedule(monday)
    p = next(p for p in schedule.placements if p.session.id == moved.id)
    assert not p.legs and p.minutes == moved.minutes
    assert p.window in {w.name for w in week_windows(settings, store.edits(monday))[p.day]}
    assert not [q for q in schedule.placements if q.legs and q.day in (1, 2, 3)]
    # The change names the sessions that were on the commute and where they went (not some other session).
    from tri_planner.replanning.adaptation import skip_row

    was_on = [q.session.id for q in on_tuesday]
    assert store.edits(monday).commute_skipped == {1: was_on}
    row = skip_row(monday, schedule, 1, was_on)
    assert row.what == "Tuesday: you skipped the commute"
    name = moved.name[0].lower() + moved.name[1:]
    when = format_clock(p.start) if p.day == 1 else f"{(monday + timedelta(days=p.day)):%A} at {format_clock(p.start)}"
    assert row.why.startswith(f"The {name} is whole {'at' if p.day == 1 else 'on'} {when}, ")
    assert row.why.count("is whole") == len(was_on)
    assert row.why in r.text
    assert_hard_rules(settings, schedule, windows=week_windows(settings, store.edits(monday)), no_commute={1, 2, 3})

    # Undo on "Wednesday: no commute" keeps the commute that day.
    r = commute_client.post(f"/week/{monday}/commute/2/keep")
    assert r.status_code == 200 and "Wednesday: no commute" not in r.text and "Thursday: no commute" in r.text
    assert store.edits(monday).commute_kept == [2]
    assert store.edits(monday).no_commute(settings) == {1, 3}
    # Changing Wednesday's windows again lets the rule decide again.
    commute_client.post(f"/week/{monday}/windows/2/undo")
    assert store.edits(monday).commute_kept == []


def test_only_a_day_with_none_of_its_usual_windows_loses_the_commute():
    """A day partly changed (a usual window still there, at any hours) keeps its commute; a day with every usual
    window gone, or none at all, has none unless the athlete keeps it; days without a commute aren't counted."""
    s = design_settings()
    edits = WeekEdits(
        windows={
            0: [w("Morning", "6:00", "7:00")],  # the evening removed, the morning shorter: still a work day
            1: [w("Hotel", "6:00", "7:00")],  # a trip
            2: [],  # nothing at all
            3: [w("Hotel", "6:00", "7:00")],  # a trip, but the athlete keeps the commute
            4: [w("Hotel", "6:00", "7:00")],  # Friday: no commute anyway
        },
        commute_kept=[3],
        commute_off=[0],
    )
    assert edits.windows_off_commute(s) == {1, 2}
    assert edits.no_commute(s) == {0, 1, 2}
    s.commute = None
    assert edits.windows_off_commute(s) == set()


def test_a_session_wholly_on_one_leg_is_not_counted_in_parts_and_says_it_grew(commute_client):
    from dataclasses import replace

    from tri_planner.planning.commute_view import parts

    monday = date(2027, 5, 3)
    week, schedule = _on_commute(commute_client, monday)
    store = commute_client.app.state.store
    # A 30-minute easy run wholly on a 40-minute leg to work: one part, and the session grows by 10 minutes.
    leg = Leg(Direction.TO_WORK, time(8, 0), 40)
    p = Placement(easy_run(30, "run-9"), 1, "Commute", time(8, 0), 0, False, False, legs=(leg,))
    schedule.placements = [q for q in schedule.placements if q.day != 1] + [p]
    store.save_schedule(schedule)
    assert [v.label for v in parts(p)] == ["On the commute"]
    week_page = commute_client.get(f"/week/{monday}").text
    assert "Part 1 of 1" not in week_page and "On the commute" in week_page
    r = commute_client.get(f"/session/{monday}/run-9")
    assert r.status_code == 200
    assert "in 1 parts" not in r.text and "40 min</span>" in r.text and "Part 1 ·" not in r.text
    assert "never stretches" not in r.text
    assert "40 minutes to work. A leg always takes its usual time, so it is 40 minutes, 10 more than planned" in r.text
    # Two parts still count them.
    two = replace(p, legs=(leg, Leg(Direction.HOME, time(17), 40)), session=easy_run(80, "run-9"))
    schedule.placements = [q for q in schedule.placements if q.session.id != "run-9"] + [two]
    store.save_schedule(schedule)
    r = commute_client.get(f"/session/{monday}/run-9")
    assert "80 min in 2 parts" in r.text and "Part 1 ·" in r.text and "40 minutes each way" in r.text
    assert "never stretches" in r.text


def qa_settings(**commute) -> Settings:
    """A long run commute: 40 minutes each way, one leg is fine, Monday, Wednesday and Friday."""
    return design_settings(**{"run_minutes": 40, "bike": False, "days": [0, 2, 4], "max_days": 3, **commute})


@pytest.mark.parametrize(
    ("minutes", "carried"),
    [
        (45, [((Direction.TO_WORK,), 0), ((Direction.HOME,), 0)]),  # one leg, 5 min short: close enough
        (25, [((Direction.TO_WORK,), 0), ((Direction.HOME,), 0)]),  # one leg, 15 min over: at most double
        (55, [((Direction.TO_WORK, Direction.HOME), 0)]),  # one leg leaves 15, too short on its own; both 25 over
        (60, [((Direction.TO_WORK,), 20), ((Direction.HOME,), 20)]),  # one leg and 20 in a window
        (20, [((Direction.TO_WORK,), 0), ((Direction.HOME,), 0)]),  # one leg doubles it: the most it may
        (15, []),  # one leg would be more than double
        (50, [((Direction.TO_WORK,), 0), ((Direction.HOME,), 0)]),  # 10 min short: the most it may be
    ],
)
def test_a_commute_carries_an_easy_run_under_it_or_up_to_double(minutes, carried):
    sets = commute_legs(qa_settings().commute, easy_run(minutes))
    assert [(tuple(leg.direction for leg in legs), rest) for legs, rest in sets] == carried


def test_both_legs_always_never_more_than_double_a_run():
    commute = qa_settings(legs=CommuteLegs.BOTH).commute
    assert commute_legs(commute, easy_run(35)) == []
    assert commute_misfit(commute, easy_run(35), 2) == "would make it 80 min, more than double the 35 planned"
    assert [rest for _, rest in commute_legs(commute, easy_run(40))] == [0]  # 80 min: double, the most
    assert [rest for _, rest in commute_legs(commute, easy_run(75))] == [0]


def test_the_slack_is_the_shorter_of_10_minutes_and_a_fifth():
    assert [commute_slack(easy_run(m)) for m in (20, 25, 35, 45, 50, 90)] == [4, 5, 7, 9, 10, 10]


def test_legs_over_a_run_take_the_extra_from_another_easy_run():
    settings = qa_settings(days=[0])
    # A 35-minute run on a 40-minute leg is 5 over: the other easy run gives 5 minutes, the week stays at 65.
    schedule = solve_one(settings, easy_run(35, "run-1"), easy_run(30, "run-2"))
    by_id = {p.session.id: p for p in schedule.placements}
    assert by_id["run-1"].legs and by_id["run-1"].total_minutes == 40
    assert (by_id["run-2"].legs, by_id["run-2"].minutes, by_id["run-2"].trimmed) == ((), 25, 5)
    assert sum(p.total_minutes for p in schedule.placements) == 65
    assert_hard_rules(settings, schedule)
    note = next(t for t in schedule.tradeoffs if "goes on the commute" in t)
    day = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][by_id["run-2"].day]
    assert note.endswith(
        f"That is 40 min (plan 35): a leg always takes its usual time, so Easy run with strides on {day} is 5 min "
        "shorter."
    )


def test_legs_over_a_run_with_nothing_to_give_grow_the_week():
    settings = qa_settings(days=[0])
    # The only other run is at its shortest useful length (20 min): nothing comes off it, so the commute run is 40
    # min for 35 and the week's running grows by 5 (the owner's choice: the commute is their own transport).
    schedule = solve_one(settings, easy_run(35, "run-1"), easy_run(20, "run-2"))
    by_id = {p.session.id: p for p in schedule.placements}
    assert by_id["run-1"].legs and by_id["run-1"].total_minutes == 40
    assert by_id["run-2"].minutes == 20 and not by_id["run-2"].trimmed
    assert_hard_rules(settings, schedule)
    assert any("That is 40 min (plan 35): a leg always takes its usual time." in t for t in schedule.tradeoffs)
    alone = solve_one(settings, easy_run(35, "run-1"))
    assert alone.placements[0].legs


def test_a_kept_trimmed_run_stays_trimmed(one_worker):
    # One of the equally good weeks, the same each run: not all of them trim a run for the legs.
    one_worker()
    settings = qa_settings(days=[0])
    runs = easy_run(35, "run-1"), easy_run(30, "run-2")
    first = solve_one(settings, *runs)
    trimmed = next(p for p in first.placements if p.trimmed)
    again = solve_one(settings, *runs, kept={trimmed.session.id: trimmed.pin})
    q = next(p for p in again.placements if p.session.id == trimmed.session.id)
    assert (q.day, q.minutes, q.trimmed) == (trimmed.day, 25, 5)
    assert_hard_rules(settings, again)


def test_a_long_commute_never_makes_a_run_longer_than_the_long_run_all_season():
    # The second persona QA pass: 40-minute legs used to turn a 45-minute run into 80 minutes, longer than the
    # week's long run. Legs may now run up to double an easy run, but never past the long run.
    settings = qa_settings(days=[0, 2, 4], max_days=3, bad_weather=True)
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        runs = [p for p in schedule.placements if p.session.sport is Sport.RUN]
        # A commute run is at most double the run it replaces (the week may grow by its legs over it).
        for p in runs:
            assert not p.legs or p.total_minutes <= 2 * p.session.minutes, (week.number, p.session.name)
        long_run = next((p for p in runs if p.session.long), None)
        for p in runs:
            if p.legs and long_run is not None:
                assert p.total_minutes < long_run.total_minutes, (week.number, p.session.name)
        previous = schedule


def test_today_says_when_one_leg_is_a_little_short_of_the_run(commute_client):
    monday = date(2027, 5, 3)
    week, schedule = _on_commute(commute_client, monday)
    store = commute_client.app.state.store
    leg = Leg(Direction.TO_WORK, time(8, 0), 40)
    p = Placement(easy_run(45, "run-9"), 1, "Commute", time(8, 0), 0, False, False, legs=(leg,))
    schedule.placements = [q for q in schedule.placements if q.day != 1] + [p]
    store.save_schedule(schedule)
    r = commute_client.get(f"/session/{monday}/run-9")
    assert r.status_code == 200
    assert "so it is 40 minutes, 5 less than planned" in r.text
