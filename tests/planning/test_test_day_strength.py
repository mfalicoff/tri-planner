"""Strength on a threshold test's day: switched to muscles the test doesn't use, or dropped
(`planner.strength_versions`, `solver._test_day_strength`)."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in
from test_app import _settings_form

from tri_planner.core.settings import Routine, Settings, Window, parse_clock
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import WeekEdits, plan_week, strength_versions
from tri_planner.planning.scheduler import ScheduleRequest
from tri_planner.planning.sessions import LEG_PARTS, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.replanning import adaptation
from tri_planner.replanning.service import ensure_solved
from tri_planner.web.app import create_app

THURSDAY = 3


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def strength(part: str = "full body") -> Session:
    return Session("strength-1", Sport.STRENGTH, f"Strength: {part}", 45, legs=part in LEG_PARTS, priority=35)


def one_day(settings: Settings, sport: Sport, part: str = "full body", edits: WeekEdits | None = None):
    """A test week holding only ``sport``'s test and one strength session, with windows on Thursday alone: they
    share the day, or the strength session is dropped."""
    week = next(wk for wk in season(settings) if wk.test)
    test = next(s for s in sessions_for(settings, week) if s.test and s.sport is sport)
    sessions = [test, strength(part)]
    windows = [[] for _ in range(7)]
    windows[THURSDAY] = [w("Morning", "6:00", "9:00"), w("Evening", "17:00", "21:00")]
    req = ScheduleRequest(
        week_start=week.start,
        sessions=sessions,
        windows=windows,
        switches=strength_versions(settings, sessions, edits),
        as_planned=set(edits.as_planned) if edits else set(),
    )
    schedule = solve(settings, req)
    assert_hard_rules(settings, schedule, windows=windows, as_planned=req.as_planned)
    assert any(p.session.test for p in schedule.placements)
    return week, schedule


@pytest.mark.parametrize(
    ("sport", "part", "now", "muscles"),
    [
        (Sport.BIKE, "upper body and core", "Strength: upper body and core", "the legs"),
        (Sport.RUN, "upper body and core", "Strength: upper body and core", "the legs"),
        (Sport.SWIM, "lower body and core", "Strength: lower body and core", "the arms and shoulders"),
    ],
)
def test_full_body_strength_on_a_test_day_switches_to_muscles_the_test_doesnt_use(settings, sport, part, now, muscles):
    week, schedule = one_day(settings, sport)
    lift = next(p for p in schedule.placements if p.session.sport is Sport.STRENGTH)
    assert lift.day == THURSDAY and lift.session.name == now and lift.session.switched_from == "full body"
    assert (lift.session.legs, lift.session.upper) == ((False, True) if sport is not Sport.SWIM else (True, False))
    assert lift.mark is None  # the planner marks it (`plan_week`), not the solver
    assert not schedule.dropped
    rows = adaptation.muscle_rows(week.start, schedule)
    test = next(p for p in schedule.placements if p.session.test)
    when = "morning" if test.start.hour < 12 else "afternoon" if test.start.hour < 17 else "evening"
    assert [(r.what, r.why, r.undo) for r in rows] == [
        (
            f"Thursday: strength switched to {part}",
            f"The {sport.value} test is that {when}, and full-body strength would tire {muscles} it needs fresh.",
            "muscles-strength-1",
        )
    ]


def test_strength_that_spares_the_test_stays_as_planned(settings):
    # Upper-body strength on a bike test's day loads nothing the test needs: no switch.
    _, schedule = one_day(settings, Sport.BIKE, "upper")
    lift = next(p for p in schedule.placements if p.session.sport is Sport.STRENGTH)
    assert lift.session.name == "Strength: upper" and not lift.session.switched_from
    assert strength_versions(settings, [*sessions_for_test_week(settings), strength("upper")], None) == {}


def sessions_for_test_week(settings: Settings) -> list[Session]:
    week = next(wk for wk in season(settings) if wk.test)
    return [s for s in sessions_for(settings, week) if s.test and s.sport is Sport.BIKE]


def test_leg_strength_the_day_before_a_run_test_switches(settings):
    # Wednesday and Thursday have windows; Thursday's holds the run test alone. Lower-body strength on Wednesday
    # would tire the legs: it becomes upper body and core.
    week = next(wk for wk in season(settings) if wk.test)
    test = next(s for s in sessions_for(settings, week) if s.test and s.sport is Sport.RUN)
    sessions = [test, strength("lower")]
    windows = [[] for _ in range(7)]
    windows[THURSDAY - 1] = [w("Evening", "17:00", "17:45")]
    windows[THURSDAY] = [w("Morning", "6:00", f"{6 + test.minutes // 60}:{test.minutes % 60:02d}")]
    req = ScheduleRequest(
        week_start=week.start, sessions=sessions, windows=windows, switches=strength_versions(settings, sessions, None)
    )
    schedule = solve(settings, req)
    assert_hard_rules(settings, schedule, windows=windows)
    lift = next(p for p in schedule.placements if p.session.sport is Sport.STRENGTH)
    assert lift.day == THURSDAY - 1 and lift.session.name == "Strength: upper body and core"
    assert not [t for t in schedule.tradeoffs if "fresh legs" in t]
    [row] = adaptation.muscle_rows(week.start, schedule)
    assert row.what == "Wednesday: strength switched to upper body and core"
    assert row.why == "The run test is the next morning, and lower-body strength would tire the legs it needs fresh."


def test_a_fixed_program_drops_strength_instead_and_says_why(settings):
    settings.strength_fixed = True
    week, schedule = one_day(settings, Sport.RUN)
    assert [s.id for s in schedule.dropped] == ["strength-1"]
    assert schedule.test_drops == {"strength-1": THURSDAY}
    assert (
        "Dropped: Strength: full body (45 min): it would tire the legs the run test on Thu needs fresh, and no other "
        "day this week fit it; your strength program is fixed, so it doesn't switch to other muscles."
    ) in schedule.tradeoffs
    [row] = adaptation.muscle_rows(week.start, schedule, strength_fixed=True)
    assert (row.icon, row.what, row.undo) == ("x", "Thursday: strength dropped", "muscles-strength-1")
    assert row.why == (
        "The run test is that day, and full-body strength would tire the legs it needs fresh. No other day this week "
        "fits it, and your strength program is fixed (Settings)."
    )


def test_kept_as_planned_it_stays_full_body_after_the_test(settings):
    # Undo: the athlete keeps the session as it was. It goes on the test's day after the test, as before.
    week, schedule = one_day(settings, Sport.BIKE, edits=WeekEdits(as_planned=["strength-1"]))
    lift = next(p for p in schedule.placements if p.session.sport is Sport.STRENGTH)
    test = next(p for p in schedule.placements if p.session.test)
    assert lift.session.name == "Strength: full body" and lift.day == test.day and lift.start > test.start
    assert adaptation.muscle_rows(week.start, schedule) == []


def test_every_week_of_the_default_season_keeps_test_days_free_of_the_tests_muscles():
    settings = Settings(race_date=date(2027, 6, 6), plan_start=date(2026, 12, 7))
    settings.routine = Routine(
        weekdays=[w("Morning", "6:00", "8:00"), w("Evening", "17:30", "20:30")],
        weekends=[w("Morning", "7:00", "12:00")],
    )
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule)
        previous = schedule


@pytest.fixture
def client(tmp_path):
    state = {"today": date(2026, 12, 7)}
    app = create_app(tmp_path / "t.db", today=lambda: state["today"])
    with TestClient(app) as c:
        sign_in(c)
        c.state = state
        yield c


def test_the_week_page_shows_the_switch_and_undo_restores_the_session(client):
    # A routine with three training days: the test week's strength has to share a day with a test.
    store = client.app.state.store
    settings = store.settings()
    settings.routine = Routine(
        weekdays=[],
        weekends=[w("Morning", "6:00", "12:00"), w("Evening", "15:00", "21:00")],
        days={2: [w("Morning", "6:00", "12:00"), w("Evening", "15:00", "21:00")]},
    )
    store.save_settings(settings)
    week = next(wk for wk in season(settings) if wk.test and wk.start >= date(2026, 12, 7))
    client.state["today"] = week.start
    ensure_solved(store, week.start, through=week.start)
    schedule = store.schedule(week.start)
    switched = [p for p in schedule.placements if p.session.switched_from]
    assert switched, [(p.day, p.session.name) for p in schedule.placements]
    lift = switched[0]
    assert lift.mark == "Switched" and lift.mark_from == f"was {lift.session.switched_from}"
    page = client.get(f"/week/{week.start.isoformat()}").text
    day = (week.start + timedelta(days=lift.day)).strftime("%A")
    assert f"{day}: strength switched to {lift.session.part}" in page
    undo = f"/week/{week.start.isoformat()}/changes/muscles-{lift.session.id}/undo"
    assert undo in page

    r = client.post(undo, follow_redirects=False)
    assert r.status_code == 303
    assert store.edits(week.start).as_planned == [lift.session.id]
    after = next(p for p in store.schedule(week.start).placements if p.session.id == lift.session.id)
    assert not after.session.switched_from and after.session.name == f"Strength: {lift.session.switched_from}"
    assert undo not in client.get(f"/week/{week.start.isoformat()}").text
    assert client.post(undo, follow_redirects=False).headers["location"].endswith("?notice=undone")  # once


def test_settings_saves_a_fixed_program(client):
    store = client.app.state.store
    page = client.get("/settings/strength").text
    assert 'name="strength_fixed"' in page and "My program is fixed" in page
    assert not store.settings().strength_fixed
    form = {**_settings_form(client), "strength_fixed_shown": "1", "strength_fixed": "on"}
    assert client.post("/settings", data=form).status_code in (200, 303)
    assert store.settings().strength_fixed
    # A form without the switch (setup) keeps it; the Settings page without it ticked turns it off.
    client.post("/settings", data=_settings_form(client))
    assert store.settings().strength_fixed
    client.post("/settings", data={**_settings_form(client), "strength_fixed_shown": "1"})
    assert not store.settings().strength_fixed


def test_switched_workouts_spare_the_tests_muscles():
    from tri_planner.planning.workouts import EXERCISES

    upper = EXERCISES["upper body and core"].lower()
    lower = EXERCISES["lower body and core"].lower()
    assert not any(word in upper for word in ("squat", "deadlift", "lunge", "jump"))
    assert not any(word in lower for word in ("press", "pull", "row", "push"))


def test_packing_keeps_the_solvers_order_within_a_day(settings):
    # The solver put the swim test at 19:30 (the pool opens then) and strength after it at 20:30. Packing starts
    # each session as early as it can, but never moves strength in front of the test into the free 17:45.
    from tri_planner.core.settings import Facility, FacilityHours, parse_ranges
    from tri_planner.planning.scheduler import _options
    from tri_planner.planning.solver import _pack

    settings.facilities[Facility.POOL] = FacilityHours(
        weekdays=parse_ranges("19:30-21:00"), weekends=parse_ranges("19:30-21:00")
    )
    week = next(wk for wk in season(settings) if wk.test)
    test = next(s for s in sessions_for(settings, week) if s.test and s.sport is Sport.SWIM)
    lift = strength("lower")
    windows = [[] for _ in range(7)]
    windows[THURSDAY] = [w("Evening", "17:45", "21:30")]
    req = ScheduleRequest(week_start=week.start, sessions=[test, lift], windows=windows)
    options = _options(settings, req)
    swim = next(i for i, o in enumerate(options) if o.session.test and 19 * 60 + 30 in o.starts)
    gym = next(i for i, o in enumerate(options) if o.session is lift and 20 * 60 + 30 in o.starts)
    starts = _pack(settings, req, options, [(swim, 19 * 60 + 30), (gym, 20 * 60 + 30)])
    assert starts[swim] == 19 * 60 + 30 and starts[gym] > starts[swim]
