"""Leg sets done (imported) as tired legs: planned or not, they count like leg strength before a long session or a bike
or run test; strength done with few leg sets doesn't; no import changes nothing. Synthetic data only."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_asks_the_athlete, assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import Settings, Window, parse_clock
from tri_planner.planning import decisions
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Result, Status, WeekActuals
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Keep, day_before, plan_week
from tri_planner.planning.planner_details import Explainer
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_rules import not_fresh
from tri_planner.planning.week_types import DayBefore, Pin, Placement, Schedule, ScheduleRequest
from tri_planner.sources import macrofactor as mf
from tri_planner.storage.store import Store
from tri_planner.training.load import actual_by_day
from tri_planner.web.app import create_app

WEEK = date(2027, 7, 5)  # a Monday in summer
SETTINGS = Settings(strength_sessions=0)
TIRED = SETTINGS.penalties.tired_legs


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    one_worker(0)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


WINDOWS = [[w("Morning", "6:00", "10:00"), w("Evening", "17:00", "21:00")] for _ in range(7)]
LEGS = Session("legs", Sport.STRENGTH, "Strength: lower body", 45, legs=True)
LONG_RUN = Session("long-run", Sport.RUN, "Long run", 90, long=True, key=True)
RUN_TEST = Session("run-test", Sport.RUN, "Run test", 50, Intensity.HARD, test=True)


def pin(day: int, window: str = "Morning", at: str = "6:00", indoor: bool = False) -> Pin:
    return Pin(day, window, parse_clock(at), None, indoor, ())


def request(sessions, **kw) -> ScheduleRequest:
    return ScheduleRequest(week_start=WEEK, sessions=list(sessions), windows=WINDOWS, changeover=0, **kw)


def tired(req, schedule):
    ex = Explainer.for_schedule(SETTINGS, req, schedule)
    assert ex.cost == schedule.cost  # Planner details' total is CP-SAT's objective
    return [t for t in ex.base.terms if t.rule == "tired_legs"]


# The scheduler


@pytest.mark.parametrize("session", [LONG_RUN, RUN_TEST])
@pytest.mark.parametrize(
    ("day", "words"), [(5, "12 leg sets done on Saturday, the day before"), (6, "12 leg sets done earlier on Sunday")]
)
def test_an_unplanned_leg_day_is_a_trade_off_the_athlete_is_asked_about(session, day, words):
    req = request([session], kept={session.id: pin(6)}, first_open_day=6, leg_sets={day: 12})
    schedule = solve(SETTINGS, req)
    [t] = tired(req, schedule)
    assert t.cost == TIRED and words in t.words and t.sessions == (session.id,)
    found = decisions.find(SETTINGS, req, schedule)
    schedule.decisions = [d.as_dict() for d in found]
    [d] = [d for d in found if "tired_legs" in d.rules]
    assert d.session == session.id and "12 leg sets" in d.cost
    assert {"keep", "skip"} <= {o.kind for o in d.options}
    assert_asks_the_athlete(SETTINGS, req, schedule)
    assert_hard_rules(SETTINGS, schedule, windows=WINDOWS)


def test_the_long_session_goes_elsewhere_when_another_day_is_free():
    schedule = solve(SETTINGS, req := request([LONG_RUN], first_open_day=5, leg_sets={4: 9}))
    assert schedule.placements[0].day == 6 and not tired(req, schedule)


def test_a_planned_leg_session_and_its_import_cost_once():
    req = request([LEGS, LONG_RUN], locked={"legs": pin(5, indoor=True)}, kept={"long-run": pin(6)}, first_open_day=6)
    plain = solve(SETTINGS, req)
    counted = solve(SETTINGS, both := replace(req, leg_sets={5: 12}))
    assert counted.cost == plain.cost
    [t] = tired(both, counted)
    assert t.cost == TIRED and "12 leg sets" in t.words


def test_a_long_session_already_done_pays_nothing():
    req = request([LONG_RUN], locked={"long-run": pin(5)}, first_open_day=6, leg_sets={5: 12, 4: 12})
    assert not tired(req, solve(SETTINGS, req))


def test_the_evaluator_prices_every_place_as_the_solver_does():
    req = request([LONG_RUN, RUN_TEST, LEGS], first_open_day=3, leg_sets={2: 8, 3: 4.5})
    schedule = solve(SETTINGS, req)
    ex = Explainer.for_schedule(SETTINGS, req, schedule)
    checked = 0
    for sid in ("long-run", "run-test"):
        for j in ex.by_session[sid]:
            _, _, st = ex.price(sid, j)
            week = {k: v for k, v in ex.chosen.items() if k != ex.at.get(sid)} | {j: st}
            full = ex.evaluator.evaluate(week)
            if full.breaches:
                continue
            assert solve(SETTINGS, req, force=week).cost == full.cost, ex.options[j]
            checked += 1
    assert checked > 4


def test_last_sundays_leg_sets_reach_monday():
    before = day_before(None, leg_sets=10)
    assert before == DayBefore(legs=True, leg_sets=10)
    req = request([LONG_RUN], kept={"long-run": pin(0)}, before=before)
    [t] = tired(req, solve(SETTINGS, req))
    assert "10 leg sets done last Sunday" in t.words
    test = solve(SETTINGS, request([RUN_TEST], kept={"run-test": pin(0)}, before=before))
    assert not_fresh(test, test.placements[0]) == "10 leg sets last Sunday tired the legs"


def test_sundays_strength_with_few_leg_sets_doesnt_tire_monday():
    sunday = Schedule(WEEK, [Placement(LEGS, 6, "Morning", time(6), 45, True, False)], [], [], [], 0, True)
    assert day_before(sunday).legs
    assert not day_before(sunday, leg_sets=2).legs
    assert day_before(sunday, leg_sets=2, over=False).legs  # Sunday's session is still to come
    assert day_before(None, leg_sets=2) is None


# From the week's plan


def _plan(leg_sets, activities=(), day=5):
    """The default season's week with leg strength done on ``day`` and the next day open."""
    settings = Settings()
    week = season(settings)[3]
    first = plan_week(settings, week)
    legs = next(p for p in first.placements if p.session.sport is Sport.STRENGTH and p.session.legs)
    first.placements = [replace(p, day=day) if p is legs else p for p in first.placements if p is legs or p.day != day]
    actuals = WeekActuals({legs.session.id: Result(Status.DONE, 45, tuple(activities))})
    today = week.start + timedelta(days=day + 1)
    sets = None if leg_sets is None else {week.start + timedelta(days=d): n for d, n in leg_sets.items()}
    schedule = plan_week(settings, week, last_solve=first, today=today, actuals=actuals, leg_sets=sets)
    return next(p.session for p in schedule.placements if p.session.id == legs.session.id), schedule


def test_strength_done_with_few_leg_sets_isnt_leg_strength():
    assert _plan(None)[0].legs
    assert _plan({5: 12})[0].legs
    assert not _plan({5: 2})[0].legs
    assert not _plan({5: 0})[0].legs
    assert _plan({4: 0})[0].legs  # nothing imported for its day


def test_strength_done_on_another_day_counts_on_that_day_only():
    settings = Settings()
    monday = season(settings)[3].start
    start = datetime.combine(monday + timedelta(days=3), time(12), settings.zone())
    lifted = Activity("macrofactor", "x#1", "strength", "strength_training", "Legs", start, 2700)
    assert not _plan({3: 12}, [lifted])[0].legs


def test_no_import_changes_nothing():
    assert _plan(None)[1] == _plan({})[1]


# The import


def csv(day: date, rows: str) -> bytes:
    return ("date,exercise,sets,reps,weight (kg)\n" + "".join(f"{day},{r}\n" for r in rows.split(";"))).encode()


def test_leg_sets_done_knows_an_upper_body_day_from_a_day_without_an_import(tmp_path):
    store = Store(tmp_path / "t.db")
    assert mf.leg_sets_done(store, WEEK, WEEK) == {}  # no import ever, no tables
    mf.ensure_tables(store)
    tz = SETTINGS.zone()
    mf.save(store, mf.read_file(csv(WEEK, "Back squat,5,5,80;Calf raise,3,12,40")), tz)
    mf.save(store, mf.read_file(csv(WEEK + timedelta(days=1), "Bench press,5,5,60")), tz)
    days = mf.leg_sets_done(store, WEEK, WEEK + timedelta(days=6))
    assert days == {WEEK: 8, WEEK + timedelta(days=1): 0}
    assert mf.leg_sets_done(store, WEEK + timedelta(days=2), WEEK + timedelta(days=6)) == {}
    # Training load stays the workout's minutes and effort, whatever the sets: 8 sets, 24 minutes.
    load, _ = actual_by_day(store, SETTINGS, WEEK + timedelta(days=6), tz)
    assert load[WEEK] == pytest.approx(24 / 60 * 64, abs=0.5)


def test_an_imported_leg_day_before_the_long_run_asks(tmp_path):
    settings = Settings(strength_sessions=0, show_planner_details=True)
    week = season(settings)[3]
    today = week.start + timedelta(days=5)
    app = create_app(tmp_path / "t.db", today=lambda: today, run_jobs=False)
    client = sign_in(TestClient(app))
    store = app.state.store
    store.save_settings(settings)
    schedule = plan_week(settings, week)
    long = next(p for p in schedule.placements if p.session.long)
    window = settings.windows(6)[0]
    edits = store.edits(week.start)
    edits.keep_session(
        Keep(session=long.session.id, weekday=6, window=window.name, start=window.start, indoor=long.indoor)
    )
    store.save_edits(week.start, edits)
    store.save_schedule(plan_week(settings, week, edits, today=today))

    def asked() -> list[dict]:
        found = store.schedule(week.start).decisions
        return [d for d in found if "tired_legs" in d["rules"] and "leg sets" in d["cost"]]

    def upload(rows: str) -> None:
        file = {"file": ("lifts.csv", csv(today, rows), "text/csv")}
        r = client.post(mf.PATH, files=file, follow_redirects=False)
        assert r.headers["location"].endswith("macrofactor=imported")

    assert next(p for p in store.schedule(week.start).placements if p.session.id == long.session.id).day == 6
    assert not asked()
    upload("Bench press,5,5,60")
    assert not asked()
    upload("Back squat,5,5,80;Leg press,4,10,120")
    [d] = [d for d in asked() if d["session"] == long.session.id]
    assert "9 leg sets done on Saturday" in d["cost"]
    assert "9 leg sets done" in str(store.planner_details(week.start))
    # The export corrected: the reason goes.
    upload("Bench press,5,5,60")
    assert not asked()
