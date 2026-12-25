"""The plans' rules where the pages there are today meet them: a session's race pace is its own plan's on its page, in
its workout for the watch, in the calendar feed and in its planned load; a Settings save that would leave a plan
without room is refused with the reason; the next plan after an ended one is started from Settings, Race, and by
nothing else; and Planner details says when a week was planned at the solver's limit. The plans' own screens aren't
built yet; the second plan here is synthetic (a running plan's settings under a cycling plan's name). Synthetic data
only."""

import shutil
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_settings_rejected import Page, _multi, changed, page_form
from two_plans import ATHLETE, MONDAY, RUN_ENDS, START, TODAY, build, ride
from two_plans import half as half_marathon

from tri_planner.core import breaks
from tri_planner.core.settings import RunPlan, Settings, TrainingBreak, TuneUpRace
from tri_planner.planning import plans, running, solver
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import race_pace, season, sessions_for
from tri_planner.planning.plans import PlanKind, Status
from tri_planner.planning.sessions import PLAN_SEP, Sport
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.replanning import plan_changes, service
from tri_planner.sending import calendar_feed, send_workouts
from tri_planner.sending.watch_workouts import intervals_text
from tri_planner.storage.store import Store
from tri_planner.training import intensity, intervals, load, pace_check, step_up
from tri_planner.training.matching import actuals_for
from tri_planner.web import intensity_page, pace_check_view, patterns_page, review_view, settings_routes
from tri_planner.web import today as today_page
from tri_planner.web.app import create_app

LATER = date(2027, 3, 22)  # a week the second plan runs at its race pace in
DAY = [TODAY]


@pytest.fixture(autouse=True)
def _cycling_too(monkeypatch, one_worker):
    one_worker(0)
    monkeypatch.setattr(plans, "BUILT", (*plans.BUILT, PlanKind.CYCLING))


@pytest.fixture(scope="module")
def _built(tmp_path_factory, worker_id):
    return build(tmp_path_factory, worker_id)


def _client(path):
    DAY[0] = TODAY
    return TestClient(create_app(path, today=lambda: DAY[0], now=lambda: datetime(2027, 2, 10, 12, tzinfo=UTC)))


@pytest.fixture
def two(_built, tmp_path):
    shutil.copy(_built / "two.db", tmp_path / "two.db")
    with _client(tmp_path / "two.db") as c:
        yield sign_in(c)


@pytest.fixture
def alone(_built, tmp_path):
    shutil.copy(_built / "alone.db", tmp_path / "alone.db")
    with _client(tmp_path / "alone.db") as c:
        yield sign_in(c)


@pytest.fixture
def goals(tmp_path):
    """A half marathon in 2:00 as the primary plan, and beside it a 10 km in 42:00 (under a cycling plan's name)."""
    with _client(tmp_path / "goals.db") as c:
        store = c.app.state.store
        base = ATHLETE.model_copy(update={"run_threshold_s_per_km": 280})
        half = RunPlan(template="half-marathon", long_run_day=6)
        first = running.settings_for(base, half, START, RUN_ENDS, name="Invented Half", goal_seconds=2 * 3600)
        plan_changes.start_plan(store, first, START, later=lambda *call: None)
        store.mark_set_up()
        last = MONDAY + timedelta(weeks=8, days=-1)
        second = running.settings_for(
            store.settings(), RunPlan(template="5k-10k"), MONDAY, last, name="Invented 10K", goal_seconds=42 * 60
        )
        plan_changes.start_plan(store, second, TODAY, later=lambda *call: None, kind=PlanKind.CYCLING)
        service.solve_week(store, service.week_at(store, LATER), TODAY)
        yield sign_in(c)


def at_race_pace(store: Store):
    schedule = store.schedule(LATER)
    return next(p for p in schedule.placements if p.session.plan == "plan-2" and p.session.name == "Race-pace repeats")


def test_a_second_plans_session_is_at_its_own_goals_pace_wherever_it_is_read(goals):
    store = goals.app.state.store
    p = at_race_pace(store)
    day = LATER + timedelta(days=p.day)
    primary, own = store.settings(), plans.all_settings(store.plans(), store.settings())["plan-2"]
    # The two goals ask for different paces: 21.1 km in 2:00, and 10 km in 42:00.
    assert race_pace(primary, day) != race_pace(own, day)
    theirs, ours = THEIRS, OURS
    # Its page.
    DAY[0] = LATER
    page = goals.get(f"/session/{LATER.isoformat()}/{p.session.id}")
    assert page.status_code == 200 and theirs in page.text and ours not in page.text
    # Its workout for the watch: the file, and what is sent.
    week = service.week_at(store, LATER)
    texts = [intervals_text(w, own) for w in send_workouts.session_workouts(store, week, p, LATER, datetime.now(UTC))]
    assert any("4:21/km-4:31/km" in text for text in texts) and not any("4:49/km" in text for text in texts)
    sent = send_workouts._plan(store, LATER, {LATER})
    described = [x.event["description"] for key, x in sent.items() if x.session_id == p.session.id]
    assert described and all("4:21/km-4:31/km" in text for text in described)
    assert goals.get(f"/session/{LATER.isoformat()}/{p.session.id}/workout.fit").status_code == 200
    # Its line in the calendar feed.
    uid = f"{LATER.isoformat()}-{p.session.id}"
    (event,) = [e for e in calendar_feed.events(store, LATER) if e.uid.startswith(uid)]
    assert theirs in event.description and ours not in event.description
    # Its planned load, in the load chart's days and before a week's budget.
    schedule = store.schedule(LATER)
    synced = frozenset({"run"})
    scored = load.planned_by_day([schedule], primary, synced, store.session_settings())
    as_primary = load.planned_by_day([schedule], primary, synced)
    one_own, one_primary = load.planned_tss(p, day, own, synced), load.planned_tss(p, day, primary, synced)
    assert one_own != one_primary
    assert scored[day] - as_primary[day] == pytest.approx(one_own - one_primary)
    # The primary plan's own sessions read the primary's goal, as ever.
    mine = next(q for q in schedule.placements if not q.session.plan and q.session.key)
    assert store.session_settings().of(mine.session, schedule.plan) == primary


def test_a_settings_save_that_leaves_the_second_plan_no_room_says_why(two):
    store = two.app.state.store
    before = (store.plans(), store.settings())
    form = changed(page_form(two, "/settings/hours"), max_hours="6", min_hours="4")
    r = two.post("/settings", data=_multi(form))
    assert r.status_code == 400 and "Not saved" in r.text
    said = r.text
    assert "Your weeks hold up to 6 h, and beside Invented Half that leaves" in said
    assert "for Invented Ride, less than half of the" in said and "raise your weekly hours" in said
    assert (store.plans(), store.settings()) == before
    # Hours that leave it room are saved.
    more = changed(page_form(two, "/settings/hours"), max_hours="16")
    r = two.post("/settings", data=_multi(more), follow_redirects=False)
    assert r.status_code == 303 and store.settings().max_hours == 16


def test_after_a_plan_ended_only_settings_race_starts_the_next_one(alone):
    store = alone.app.state.store
    plan_changes.end_plan(store, "plan-1", TODAY)
    (ended,) = store.plans()
    # Another page of Settings saves the athlete's own settings: the ended plan is as it ended, and none starts.
    hours = changed(page_form(alone, "/settings/hours"), max_hours="14")
    assert alone.post("/settings", data=_multi(hours), follow_redirects=False).status_code == 303
    assert store.plans() == [ended] and store.settings().max_hours == 14
    assert alone.get("/today").status_code == 200 and alone.get("/week").status_code == 200
    # Settings, Race with another day and name: the athlete sets up what comes next, as after a race.
    race = changed(page_form(alone, "/settings/race"), race_name="Another Half", race_date="2027-05-09")
    r = alone.post("/settings", data=_multi(race), follow_redirects=False)
    assert r.status_code == 303, Page(r.text).error
    was, now = store.plans()
    assert was == ended
    assert (now.id, now.status, now.primary, now.label) == ("plan-2", Status.ACTIVE, True, "Another Half")
    assert (now.start, now.last_day, now.own["finished_weeks"]) == (TODAY, date(2027, 5, 9), [])
    assert store.settings().race_name == "Another Half" and store.settings().max_hours == 14
    assert alone.get("/today").status_code == 200 and alone.get("/season").status_code == 200
    # From then on Settings changes that plan, as it always did.
    again = changed(page_form(alone, "/settings/race"), race_name="Another Half Again")
    assert alone.post("/settings", data=_multi(again), follow_redirects=False).status_code == 303
    assert [p.label for p in store.plans()] == [ended.label, "Another Half Again"]


class _AtTheLimit(solver.cp_model.CpSolver):
    def solve(self, model, *args, **kwargs):
        self.parameters.num_workers = 1
        status = super().solve(model, *args, **kwargs)
        return solver.cp_model.FEASIBLE if status == solver.cp_model.OPTIMAL else status

    def status_name(self, status=None):
        return "FEASIBLE"


def test_planner_details_says_a_week_was_planned_at_the_solvers_limit(alone, monkeypatch):
    store = alone.app.state.store
    store.save_settings(store.settings().model_copy(update={"show_planner_details": True}))
    monkeypatch.setattr(solver.cp_model, "CpSolver", _AtTheLimit)
    service.solve_week(store, service.week_at(store, MONDAY), TODAY)
    page = alone.get(f"/week/{MONDAY.isoformat()}/details")
    assert page.status_code == 200
    assert "stopped at its 10 s limit: a valid week, not proven the best one" in page.text
    # Nothing else says it: the week is the week.
    assert "limit" not in alone.get(f"/week/{MONDAY.isoformat()}").text.lower()


THEIRS, OURS = "4:21–4:31 /km", "4:49–5:01 /km"  # the 10 km in 42:00's race pace, and the half in 2:00's


def as_the_primary(monkeypatch):
    """Every session read at the primary plan's settings: what each reader did before plans had their own."""
    monkeypatch.setattr(Store, "session_settings", lambda self: plans.SessionSettings([], self.settings()))


def test_todays_and_tomorrows_cards_show_a_second_plans_session_at_its_own_goals_pace(goals):
    store = goals.app.state.store
    p = at_race_pace(store)
    day = LATER + timedelta(days=p.day)
    DAY[0] = day
    page = goals.get("/today")
    assert page.status_code == 200 and THEIRS in page.text and OURS not in page.text
    # Tomorrow's card is short on the page; what it is built from holds the session's workout.
    (card,) = [
        c
        for c in today_page.today_view(store, day - timedelta(days=1))["tomorrow"]
        if c.placement.session.id == p.session.id
    ]
    assert THEIRS in str(card.workout) and OURS not in str(card.workout)


def test_the_planned_load_scores_a_second_plans_session_at_its_own_goal(goals, monkeypatch):
    store = goals.app.state.store
    p = at_race_pace(store)
    day = LATER + timedelta(days=p.day)
    primary, own = store.settings(), plans.all_settings(store.plans(), store.settings())["plan-2"]
    # One synced run, long before: the planned load of the days ahead is read from the stored weeks.
    early = datetime.combine(START - timedelta(days=30), datetime.min.time(), UTC)
    store.save_activity(Activity("garmin", "synthetic-1", "run", "running", "Synthetic", early, 1800.0, 5000.0))
    synced = load.synced_sports(store)
    more = load.planned_tss(p, day, own, synced) - load.planned_tss(p, day, primary, synced)
    assert abs(more) > 1
    weeks = season(primary)

    def read():
        chart = {d.day: d.tss for d in load.season_load(store, primary, weeks, TODAY).days}
        budget = load.recent_load(store, primary, LATER + timedelta(days=7), TODAY)
        return chart[day], budget[day]

    chart, budget = read()
    as_the_primary(monkeypatch)
    chart_was, budget_was = read()
    # The load chart's day, and the day in the load before a week's shared budget.
    assert chart - chart_was == pytest.approx(more, abs=0.1)
    assert budget - budget_was == pytest.approx(more, abs=0.1)


def test_a_done_session_of_a_second_plan_is_held_against_its_own_goal(goals, monkeypatch):
    store = goals.app.state.store
    p = at_race_pace(store)
    day = LATER + timedelta(days=p.day)
    own = plans.all_settings(store.plans(), store.settings())["plan-2"]
    began = datetime.combine(day, p.start, UTC)
    store.save_activity(Activity("garmin", "synthetic-2", "run", "running", "Synthetic", began, 1800.0, 6000.0))
    after = day + timedelta(days=1)
    DAY[0] = after
    asked: dict[str, list] = {"sets": [], "evidence": [], "compare": []}
    sets, evidence, compare = today_page.main_sets, pace_check._evidence, intervals.compare

    def main_sets(settings, placed, *rest):
        if placed.session.id == p.session.id:
            asked["sets"].append(settings.goal_seconds)
        return sets(settings, placed, *rest)

    def _evidence(store, settings, on, placed, *rest):
        if placed.session.id == p.session.id:
            asked["evidence"].append(settings.goal_seconds)
        return evidence(store, settings, on, placed, *rest)

    def compared(sport, steps, laps, settings, effort):
        asked["compare"].append((settings.goal_seconds, effort))
        return compare(sport, steps, laps, settings, effort)

    monkeypatch.setattr(today_page, "main_sets", main_sets)
    monkeypatch.setattr(pace_check, "_evidence", _evidence)
    monkeypatch.setattr(intervals, "compare", compared)
    # The week's review and the patterns hold its main set against its own targets.
    schedule = store.schedule(LATER)
    actuals = actuals_for(store, schedule, after)
    assert actuals.session(p).done
    review_view._on_target(store, store.settings(), schedule, actuals)
    assert asked["sets"] == [own.goal_seconds]
    patterns_page._verdict(store, store.settings(), p, day, actuals.session(p))
    assert asked["sets"] == [own.goal_seconds] * 2
    # The pace check and the step-up check read its race pace from its own goal.
    pace_check.gather(store, store.settings(), after)
    assert asked["evidence"] == [own.goal_seconds]
    asked["compare"].clear()
    step_up.gather(store, store.settings(), after)
    assert asked["compare"] == [(own.goal_seconds, race_pace(own, day))]
    assert race_pace(own, day) != race_pace(store.settings(), day)


def test_the_intensity_page_scores_a_second_plans_session_against_its_own_goal(goals, monkeypatch):
    store = goals.app.state.store
    p = at_race_pace(store)
    monkeypatch.setattr(Store, "aerobic_readings", lambda self, version: {("synthetic", "1"): {"effort": {"x": 1}}})
    settings = store.settings()
    own = plans.all_settings(store.plans(), settings)["plan-2"]
    today = LATER + timedelta(days=7)
    scored = {}
    real = intensity_page._planned

    def _planned(session, minutes, base, effort):
        scored[session.id] = effort
        return real(session, minutes, base, effort)

    monkeypatch.setattr(intensity_page, "_planned", _planned)
    assert intensity_page.panel(store, settings, season(settings), today) is not None
    mine = next(q for q in store.schedule(LATER).placements if not q.session.plan and q.session.sport.value == "run")
    assert race_pace(own, today) != race_pace(settings, today)
    assert scored[p.session.id] == race_pace(own, today) and scored[mine.session.id] == race_pace(settings, today)


def test_where_the_plans_already_dont_fit_only_a_save_that_leaves_less_is_refused(two):
    store = two.app.state.store
    tight = store.settings().model_copy(update={"max_hours": 6.0, "min_hours": 4.0})
    store.db.execute("update settings set json = ? where id = 1", (tight.model_dump_json(exclude={"hours_left"}),))
    store.db.commit()
    assert plans.room_refusal(store.plans(), store.settings()) is not None

    def post(path: str, **values):
        return two.post("/settings", data=_multi(changed(page_form(two, path), **values)), follow_redirects=False)

    # The name of the race, and hours that leave the second plan more but still under half: saved.
    assert post("/settings/race", race_name="Renamed Half").status_code == 303
    assert store.settings().race_name == "Renamed Half"
    assert post("/settings/hours", max_hours="7").status_code == 303
    assert store.settings().max_hours == 7 and plans.room_refusal(store.plans(), store.settings()) is not None
    # Hours that leave it less: refused, saying why.
    r = post("/settings/hours", max_hours="5", min_hours="4")
    assert r.status_code == 400 and "Your weeks hold up to 5 h, and beside Renamed Half that leaves" in r.text
    assert store.settings().max_hours == 7


def test_a_change_to_an_ended_plan_alone_is_refused_and_a_start_date_is_the_next_plans(alone):
    store = alone.app.state.store
    plan_changes.end_plan(store, "plan-1", TODAY)
    before = (store.plans(), store.settings())

    def post(path: str, **values):
        return alone.post("/settings", data=_multi(changed(page_form(alone, path), **values)), follow_redirects=False)

    # Saved as it is shown, nothing changes and nothing is refused.
    assert post("/settings/race").status_code == 303 and post("/settings/hours").status_code == 303
    assert (store.plans(), store.settings()) == before
    # The ended plan's course, or the sports it leans on: the athlete is told it can't be saved.
    for path, values in (("/settings/race", {"course_run_climb": "120"}), ("/settings/hours", {"weaker": "run"})):
        r = post(path, **values)
        assert r.status_code == 400 and "Not saved" in r.text, (path, r.status_code)
        assert "Invented Half has ended, so this change to it can" in r.text
        assert "that starts a new plan" in r.text
        assert (store.plans(), store.settings()) == before
    # A start date says when what comes next begins: it is read as the next plan's (here one too short to plan).
    r = post("/settings/hours", plan_start=(TODAY + timedelta(days=5)).isoformat())
    assert r.status_code == 400 and "has ended" not in r.text
    assert "A Half marathon plan runs 10 to 16 weeks, its last included. This plan would be 8 weeks." in r.text
    assert (store.plans(), store.settings()) == before


def test_a_race_on_the_way_keeps_its_distance_when_the_page_is_saved_as_shown_in_miles(alone):
    """A 10.05 km leg is shown as 6.24 mi, which is 10.042 km: saved as shown, it stays 10.05 km, for a plan that
    goes on and for one that has ended (where a changed distance is refused)."""
    store = alone.app.state.store
    race = TuneUpRace(name="Invented 10K", day=date(2027, 3, 14), type="custom", legs_km={"run": 10.05}, minutes=55)
    store.save_settings(store.settings().model_copy(update={"tune_ups": [race], "distance_unit": "mi"}))

    def post(**values):
        form = changed(page_form(alone, "/settings/race"), **values)
        assert dict(form)["tune_0_run_km"] == values.get("tune_0_run_km", "6.24")
        return alone.post("/settings", data=_multi(form), follow_redirects=False)

    before = (store.settings(), store.schedules())
    assert post().status_code == 303
    assert store.settings().tune_ups == [race] and (store.settings(), store.schedules()) == before
    plan_changes.end_plan(store, "plan-1", TODAY)
    before = (store.plans(), store.settings())
    assert post().status_code == 303 and (store.plans(), store.settings()) == before
    # A distance typed is read as typed: 6.5 mi is 10.461 km, a change the ended plan doesn't take.
    r = post(tune_0_run_km="6.5")
    assert r.status_code == 400 and "Invented Half has ended, so this change to it can" in r.text
    assert (store.plans(), store.settings()) == before


class Measured:
    """Every recording read as all easy by pace."""

    open_water = False
    readings = {("garmin", "swim-done"): {"effort": {"x": 1}}}

    def __init__(self, *args) -> None:
        pass

    def reading(self, a) -> dict:
        return {}

    def hilly(self, a) -> bool:
        return False

    def __call__(self, a):
        return intensity_page.Basis.PACE, intensity.Split(a.duration_s)


def test_an_easy_session_with_race_pace_efforts_is_read_at_its_own_plans_goal(tmp_path, monkeypatch):
    """A sprint triathlon in 1:20 beside a half marathon in 1:30: its "Easy swim with race-pace efforts" is 58% easy
    at its own goal, and would be 90% easy at the half marathon's, enough to be held to easy on the Intensity page."""
    store = Store(tmp_path / "easy.db")
    base = Settings(timezone="UTC", ftp_w=220, run_threshold_s_per_km=290, swim_css_s_per_100m=115)
    by_time = RunPlan(template="half-marathon")
    last = START + timedelta(weeks=14, days=-1)
    store.save_settings(running.settings_for(base, by_time, START, last, name="Invented Half", goal_seconds=5400))
    tri = Settings.model_validate(
        {**base.model_dump(), "race_type": "sprint", "race_name": "Invented Tri", "plan_start": START}
        | {"race_date": last, "goal_seconds": 4800}
    )
    store.save_plans(plans.add(store.plans(), plans.from_settings("plan-2", tri, kind=PlanKind.CYCLING)))
    settings = store.settings()
    own = plans.all_settings(store.plans(), settings)["plan-2"]
    monday = date(2027, 4, 19)
    week = next(w for w in season(own) if w.start == monday)
    swim = next(s for s in sessions_for(own, week) if s.name == "Easy swim with race-pace efforts")
    today = monday + timedelta(days=3)
    share = {
        who: intensity_page._planned(swim, swim.minutes, settings, race_pace(s, today))["swim"].easy_share
        for who, s in (("own", own), ("primary", settings))
    }
    assert share["own"] == pytest.approx(0.58, abs=0.01) and share["primary"] == pytest.approx(0.90, abs=0.01)
    assert share["own"] < intensity.EASY_SESSION <= share["primary"]
    placed = Placement(replace(swim, id=f"plan-2{PLAN_SEP}{swim.id}"), 1, "Morning", time(7), swim.minutes, True, False)
    store.save_schedule(Schedule(monday, [placed], [], [], [], 0, True))
    began = datetime.combine(monday + timedelta(days=1), time(7), UTC)
    store.save_activity(Activity("garmin", "swim-done", "swim", "lap_swimming", "Synthetic", began, 3300.0, 2500.0))
    assert actuals_for(store, store.schedule(monday), today).session(placed).done
    monkeypatch.setattr(intensity_page, "_Measure", Measured)
    held = []
    monkeypatch.setattr(intensity, "easy_too_hard", lambda easy: held.extend(easy) or [])
    assert intensity_page.panel(store, settings, season(settings), today) is not None
    assert held == []
    # At the primary plan's goal it would be one of the easy sessions.
    effort = race_pace(settings, today)
    assert [e.name for e in intensity_page.easy_sessions(store, settings, today, Measured(), effort)] == [swim.name]


@pytest.fixture
def marathon(tmp_path):
    """A marathon plan by weekly distance (60 km) beside a ride, in weeks of up to 10 h: at a threshold of 4:30 /km
    its biggest week leaves the ride 4.25 h of the 8 h it would hold alone."""
    with TestClient(create_app(tmp_path / "thr.db", today=lambda: TODAY, run_jobs=False)) as c:
        store = c.app.state.store
        base = Settings(timezone="UTC", max_hours=10.0, min_hours=4.0, run_threshold_s_per_km=270)
        by_km = RunPlan(template="marathon", weekly_km=60)
        last = START + timedelta(weeks=18, days=-1)
        store.save_settings(running.settings_for(base, by_km, START, last, name="Invented Marathon"))
        second = plans.from_settings("plan-2", ride(store.settings()), kind=PlanKind.CYCLING)
        store.save_plans(plans.add(store.plans(), second))
        store.mark_set_up()
        assert plans.room(store.plans(), store.settings()) == {"plan-2": (4.25, 8.0)}
        yield sign_in(c)


SLOWER = "Your weeks hold up to 10 h, and beside Invented Marathon that leaves 3.4 h a week for Invented Ride"


def test_test_results_that_leave_a_plan_no_room_are_refused_with_the_reason(marathon, monkeypatch):
    """At 5:30 /km the same 60 km a week take longer: the ride would be left 3.42 h, under half."""
    store = marathon.app.state.store

    class Offered:
        def new_for(self, current):
            return {"run_threshold_s_per_km": 330}

    once = iter([Offered()])
    monkeypatch.setattr(settings_routes.threshold_tests, "offered", lambda *args: next(once, None))
    before = (store.plans(), store.settings())
    r = marathon.post("/settings/thresholds/tests", follow_redirects=False)
    assert r.status_code == 200 and SLOWER in r.text and "less than half of the 8.0 h" in r.text
    assert (store.plans(), store.settings()) == before


def test_a_suggested_threshold_that_leaves_a_plan_no_room_is_refused_with_the_reason(marathon, monkeypatch):
    store = marathon.app.state.store
    found = pace_check.Suggestion(Sport.RUN, 270, 330, False, 0.1, False, ())
    monkeypatch.setattr(pace_check, "suggestion", lambda *args: found)
    before = (store.plans(), store.settings())
    r = marathon.post("/today/pace/run", data={"answer": "use", "value": "330"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/today?pace=refused-run"
    assert (store.plans(), store.settings()) == before
    said = pace_check_view.answered_view(
        store.settings(), "refused-run", TODAY, store.state(pace_check_view.REFUSED_STATE)
    )
    assert said["title"] == "Your run threshold is still 4:30 /km" and said["text"].startswith(SLOWER)
    assert not said["settings"]
    page = marathon.get("/today?pace=refused-run")
    assert page.status_code == 200 and SLOWER in page.text


def test_days_off_undone_that_would_leave_a_plan_no_room_say_why(tmp_path, monkeypatch, caplog):
    """A half marathon plan whose biggest week is 4.67 h, 4.42 h with a week off ill in it, and a 10 km plan beside
    it in weeks of up to 5.5 h: with the days off it is left 1.08 h, without them 0.83 h, under the hour a plan
    needs."""
    day = START + timedelta(weeks=8, days=2)
    with TestClient(create_app(tmp_path / "off.db", today=lambda: day, run_jobs=False)) as c:
        store = c.app.state.store
        base = Settings(timezone="UTC", max_hours=5.5, min_hours=3.5)
        off = TrainingBreak(kind="ill", start=day, through=breaks.horizon(day))
        store.save_settings(half_marathon(base).model_copy(update={"breaks": [off]}))
        ten = RunPlan(template="5k-10k")
        last = MONDAY + timedelta(weeks=12, days=-1)
        second = running.settings_for(store.settings(), ten, MONDAY + timedelta(weeks=2), last, name="Invented 10K")
        store.save_plans(plans.add(store.plans(), plans.from_settings("plan-2", second, kind=PlanKind.CYCLING)))
        store.mark_set_up()
        assert plans.room(store.plans(), store.settings()) == {"plan-2": (pytest.approx(1.08), 2.0)}
        before = (store.plans(), store.settings())
        r = sign_in(c).post("/break/undo", data={"back": "today"})
        assert r.status_code == 400
        assert (
            "Your weeks hold up to 5.5 h, and beside Invented Half that leaves 0.8 h a week for Invented 10K" in r.text
        )
        assert (store.plans(), store.settings()) == before
        # Taking the days off through another week is a change nobody asked for: refused, a page still opens.
        monkeypatch.setattr(service, "settings_refusal", lambda *args: "no room")
        later = day + timedelta(days=7)
        with caplog.at_level("WARNING"):
            assert not service.extend_break(store, later)
        assert "The days off aren't taken through next week yet: no room" in caplog.text
        assert store.settings().breaks == [off]
