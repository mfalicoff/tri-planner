"""Planner details (`planner_details.py`): the explanation of a solved week agrees with the solver itself."""

from dataclasses import replace
from datetime import date, time, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_app import _settings_form

from tri_planner.core.settings import DAY_FULL, Commute, Facility, Penalties, Settings, TrainingBreak, Window
from tri_planner.core.wording import format_clock
from tri_planner.planning import options as option_rules
from tri_planner.planning import planner
from tri_planner.planning.options import _options
from tri_planner.planning.plan import season
from tri_planner.planning.planner import plan_week
from tri_planner.planning.planner_details import Explainer, _no_option, rule_words, text, weights
from tri_planner.planning.sessions import Intensity, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import ScheduleRequest
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app


def _with_request(settings: Settings, week, previous=None):
    """The week planned, with the request and the options its solve had."""
    seen: list[ScheduleRequest] = []
    real = planner.solve

    def spy(s, req, *a, **k):
        seen.append(req)
        return real(s, req, *a, **k)

    planner.solve = spy
    try:
        schedule = plan_week(settings, week, previous_week=previous)
    finally:
        planner.solve = real
    return schedule, seen[-1]


def _commuter() -> Settings:
    """An athlete who runs to work and has hockey in the week (the defaults' practice and game)."""
    return Settings(
        show_planner_details=True,
        commute=Commute(run_minutes=25, days=[0, 1, 2, 3, 4], max_days=2, leave_home=time(8), leave_work=time(17, 30)),
    )


def _chosen(settings: Settings, req: ScheduleRequest, schedule) -> tuple[list, dict[int, int]]:
    ex = Explainer.for_schedule(settings, req, schedule)
    return ex.options, ex.chosen


def test_the_explanation_recounts_the_solvers_cost_every_week_of_the_season():
    settings = Settings(show_planner_details=True)
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        d = schedule.details
        assert d is not None
        assert d["solver"]["evaluated"] == schedule.cost, week.number
        assert sum(t["cost"] for t in d["totals"]) == schedule.cost
        # Every part of every option's cost has a name.
        assert not [t for t in d["totals"] if t["rule"] == "unnamed"]
        previous = schedule


def test_every_option_cost_is_named(settings):
    week = season(settings)[10]
    schedule, req = _with_request(_commuter(), week)
    for o in _options(_commuter(), req):
        assert sum(c for _, c in o.parts) == o.cost, o


def test_off_by_default_no_solve_explains(settings):
    week = season(settings)[10]
    assert plan_week(settings, week).details is None


@pytest.mark.parametrize("number", [3, 11, 16])
def test_an_alternative_costs_what_the_solver_says_when_forced(number):
    """Each priced alternative, forced in a solve with everything else where it is, gives the same verdict (allowed or
    not) and the same total cost: the evaluator is the solver's model."""
    settings = _commuter()
    weeks = season(settings)
    previous = plan_week(settings, weeks[number - 2])
    schedule, req = _with_request(settings, weeks[number - 1], previous)
    ex = Explainer(settings, req, *_chosen(settings, req, schedule)[0:2])
    assert ex.cost == schedule.cost
    checked = 0
    for s in req.sessions:
        idx = ex.by_session[s.id]
        for j in idx[:: max(1, len(idx) // 6)]:
            if j == ex.at.get(s.id):
                continue
            before, after, st = ex.price(s.id, j)
            week = {k: v for k, v in ex.chosen.items() if k != ex.at.get(s.id)}
            week[j] = st
            full = ex.evaluator.evaluate(week)
            assert (after.cost - before.cost) == full.cost - ex.cost
            try:
                forced = solve(settings, req, force=week)
            except RuntimeError:
                assert full.breaches, (s.name, j, ex.options[j])
            else:
                assert not full.breaches, (s.name, [b.words for b in full.breaches])
                assert forced.cost == full.cost, (s.name, ex.options[j], forced.cost, full.cost)
            checked += 1
    assert checked > 20


def test_days_off_and_easy_days_are_named_as_the_solver_applies_them():
    """Ill until Wednesday and easing back in: each place the solver ruled out for it says so, and the cost adds up."""
    settings = _commuter()
    week = season(settings)[12]
    b = TrainingBreak(
        kind="ill", start=week.start - timedelta(days=8), end=week.start + timedelta(days=2), through=week.start
    )
    settings = settings.model_copy(update={"breaks": [b]})
    week = season(settings)[12]
    schedule, req = _with_request(settings, week)
    d = schedule.details
    assert req.off and req.gentle and schedule.placements and all(p.day >= 2 for p in schedule.placements)
    assert sum(t["cost"] for t in d["totals"]) == schedule.cost
    reasons = [str(a["rules"]) for e in d["sessions"] for a in e["alternatives"]]
    assert any("is a day off" in r for r in reasons), reasons[:5]


def test_it_lists_every_session_and_every_commute_leg():
    settings = _commuter()
    week = season(settings)[10]
    schedule, req = _with_request(settings, week)
    d = schedule.details
    ids = {e["id"] for e in d["sessions"]}
    assert ids == {s.id for s in req.sessions}
    assert {e["id"] for e in d["sessions"] if e["status"] == "placed"} == {p.session.id for p in schedule.placements}
    assert {e["id"] for e in d["sessions"] if e["status"] == "dropped"} == {s.id for s in schedule.dropped}
    legs = {(day["day"], leg["leg"]) for day in d["commute"]["days"] for leg in day["legs"]}
    assert legs == {(day, leg) for day in range(5) for leg in ("To work", "Home")}
    for day in d["commute"]["days"]:
        for leg in day["legs"]:
            assert leg["used_by"] or leg["reasons"], (day["day"], leg)
    # Every placed session's alternatives cover every day of the week.
    for e in d["sessions"]:
        if e["status"] == "placed":
            assert {r["day"] for r in e["alternatives"]} | {e["day"]} == set(range(7)), e["name"]


def test_the_commute_and_the_hockey_day_are_explained():
    """The week the owner reported: a run commute and hockey. Each commute leg says why it was used or not, and the
    hard sessions' alternatives on the hockey game's day show what they cost."""
    settings = _commuter()
    week = season(settings)[10]
    schedule, req = _with_request(settings, week)
    d = schedule.details
    used = [leg for day in d["commute"]["days"] for leg in day["legs"] if leg["used_by"]]
    unused = [leg for day in d["commute"]["days"] for leg in day["legs"] if not leg["used_by"]]
    assert used or unused
    for leg in unused:
        assert all(r["words"] and r["rule"] for r in leg["reasons"])
    game = next(f for f in req.fixed if f.hard_activity)
    hard = [e for e in d["sessions"] if e["intensity"] == Intensity.HARD.value and e["status"] == "placed"]
    assert hard
    for e in hard:
        rows = [r for r in e["alternatives"] if r["day"] == game.day] + ([e] if e["day"] == game.day else [])
        assert rows, e["name"]
        for r in rows:
            if r is e:
                continue
            assert r["allowed"] and r["delta"] is not None or r["rules"]
    out = text(d)
    assert "## Commute" in out and game.label in out


def test_a_dropped_session_says_what_blocked_each_place():
    settings = Settings(show_planner_details=True, max_sessions_per_day=1)
    week = season(settings)[10]
    schedule = plan_week(settings, week)
    assert schedule.dropped
    d = schedule.details
    for e in d["sessions"]:
        if e["status"] != "dropped":
            continue
        assert e["summary"].startswith(e["name"])
        for r in e["alternatives"]:
            assert r["allowed"] or r["rules"]
            if r["allowed"]:
                # Allowed but dearer than dropping it, holding the rest still.
                assert r["delta"] >= 0


def test_the_weights_come_from_the_settings_and_the_scheduler():
    settings = Settings(penalties=Penalties(indoor=7))
    rows = {w["name"]: w for w in weights(settings)}
    assert set(Penalties.model_fields) <= set(rows)
    assert rows["indoor"]["value"] == 7
    assert rows["drag_pin"]["value"] == option_rules.DRAG_PIN
    assert rule_words("a_new_rule") == "a new rule"  # a weight the explanation doesn't know yet still reads
    assert rows["test_not_fresh"]["note"]  # its comment in settings.py


def test_explaining_a_week_takes_well_under_a_second():
    settings = _commuter()
    for week in season(settings)[::6]:
        d = plan_week(settings, week).details
        assert d["solver"]["explain_seconds"] < 1, week.number


def test_the_explainer_rebuilds_from_a_stored_schedule():
    """A caller that kept the schedule but not the solve (a decision offered to the athlete) gets the same answers."""
    settings = _commuter()
    week = season(settings)[10]
    schedule, req = _with_request(settings, week)
    ex = Explainer.for_schedule(settings, req, schedule)
    assert len(ex.chosen) == len(schedule.placements)
    assert ex.cost == schedule.cost
    for p in schedule.placements:
        alts = ex.alternatives(p.session.id)
        assert alts and all(a.session_id == p.session.id for a in alts)
        assert all((a.delta is not None) == a.allowed for a in alts)
        assert all(a.rules for a in alts if not a.allowed)
        # The week is optimal: dropping a session, which the hard rules allow, never makes it cheaper.
        assert ex.drop_delta(p.session.id) >= 0


def test_the_details_are_stored_with_the_week_and_go_with_a_solve_without_them(tmp_path):
    store = Store(tmp_path / "db")
    settings = Settings(show_planner_details=True)
    week = season(settings)[10]
    schedule = plan_week(settings, week)
    store.save_schedule(schedule)
    assert store.planner_details(week.start)["week_start"] == week.start.isoformat()
    assert "details" not in store.db.execute("select json from schedules").fetchone()[0]
    store.save_schedule(plan_week(Settings(), week))
    assert store.planner_details(week.start) is None
    store.save_schedule(schedule)
    store.delete_schedule(week.start)
    assert store.planner_details(week.start) is None


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6))
    with TestClient(app) as c:
        yield sign_in(c)


def test_the_switch_the_week_menu_and_the_exports(client):
    monday = "2027-01-04"
    assert f"/week/{monday}/details" not in client.get(f"/week/{monday}").text
    r = client.get(f"/week/{monday}/details", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/week/{monday}")
    assert client.get(f"/week/{monday}/details.json").status_code == 404
    assert "Show planner details" in client.get("/settings/app").text

    form = _settings_form(client)
    form.update({"show_planner_details_shown": "1", "show_planner_details": "on", "section": "rules"})
    client.post("/settings", data=form)
    assert client.app.state.store.settings().show_planner_details
    page = client.get(f"/week/{monday}").text
    assert f'href="/week/{monday}/details"' in page
    r = client.get(f"/week/{monday}/details")
    assert r.status_code == 200 and "Planner details" in r.text and "Alternatives" in r.text
    assert "Copy as text" in r.text
    r = client.get(f"/week/{monday}/details.txt")
    assert r.status_code == 200 and r.text.startswith("# Planner details: Week 5")
    assert "attachment" in r.headers["content-disposition"]
    data = client.get(f"/week/{monday}/details.json").json()
    assert data["week"]["number"] == 5 and data["sessions"]

    # A week planned before the switch was on: no details yet, and Re-plan this week.
    client.app.state.store.db.execute("delete from planner_details")
    r = client.get(f"/week/{monday}/details")
    assert "No details for this week yet" in r.text and "Re-plan this week" in r.text

    form["show_planner_details_shown"] = "1"
    del form["show_planner_details"]
    client.post("/settings", data=form)
    assert not client.app.state.store.settings().show_planner_details


def test_a_kept_session_names_its_keep_and_prices_every_other_place_without_it(one_worker):
    """A session the athlete kept at one place: every other place says so, priced as if the keep were lifted, never
    "no start fits" for a window that has room; and its summary says where it was kept."""
    one_worker()  # one of the equally good weeks, the same each run
    settings = Settings(show_planner_details=True)
    week = season(settings)[10]
    schedule, req = _with_request(settings, week)
    # A session with another place free in the week as solved (the week holds every session it can, so not every
    # one has): an easy one, not long and not on the commute.
    for p in schedule.placements:
        if p.session.long or p.session.hard or p.legs or not p.minutes:
            continue
        kept = solve(settings, replace(req, kept={p.session.id: p.pin}))
        e = next(e for e in kept.details["sessions"] if e["id"] == p.session.id)
        priced = [r for r in e["alternatives"] if r["kept"]]
        if any(r["delta"] is not None for r in priced):
            break
    else:
        pytest.fail("no easy session has another place free")
    assert e["kept"] and "Where you kept it" in e["summary"]
    rows = e["alternatives"]
    day = DAY_FULL[p.day]
    assert all(
        r["rules"][0] == {"rule": "kept", "words": f"you kept it on {day} {format_clock(p.start)}"} for r in priced
    )
    assert not any(x["rule"] == "no_room" for r in rows for x in r["rules"])
    out = text(kept.details)
    assert f"you kept it on {day} {format_clock(p.start)} [kept]; without your keep: " in out
    assert "The only place the hard rules allow" not in e["summary"]


def test_no_room_names_only_the_trips_to_the_sessions_own_place():
    settings = Settings(travel_minutes={Facility.POOL: 15, Facility.GYM: 30})
    week = season(settings)[10]
    _, req = _with_request(settings, week)
    tiny = Window(name="Early", start=time(6, 0), end=time(6, 20))
    by_sport = {s.sport: s for s in req.sessions}
    swim = _no_option(settings, req, by_sport[Sport.SWIM], 0, tiny)
    assert swim[0] == "no_room" and "(15 min each way)" in swim[1]
    run = _no_option(settings, req, by_sport[Sport.RUN], 0, tiny)
    assert run[0] == "no_room" and "trips" not in run[1]
    lift = _no_option(settings, req, by_sport[Sport.STRENGTH], 0, Window(name="Early", start=time(6), end=time(6, 20)))
    assert "(30 min each way)" in lift[1]


def test_a_trip_names_the_sessions_own_place_in_a_shared_building():
    """The pool and the gym in one building: the trip for a gym session is to the gym, not the building's pool."""
    settings = Settings(
        travel_minutes={Facility.POOL: 30, Facility.GYM: 30}, same_building=[(Facility.POOL, Facility.GYM)]
    )
    week = season(settings)[10]
    schedule, req = _with_request(settings, week)
    ex = Explainer.for_schedule(settings, req, schedule)
    trips = [
        (b.words, a.session_id)
        for p in schedule.placements
        for a in ex.alternatives(p.session.id)
        for b in a.rules
        if b.rule == "travel"
    ]
    names = {s.id: s for s in req.sessions}
    lifts = [w for w, _ in trips if "Strength" in w.split(" for ")[1].split(" runs into ")[0]]
    assert lifts and all(" the gym for " in w for w in lifts)
    swims = [w for w, _ in trips if any(n.name in w.split(" for ")[1] for n in names.values() if n.sport is Sport.SWIM)]
    assert all(" the pool for " in w for w in swims)


DETAILS_JSON = """
import json
from datetime import time
from tri_planner.core.settings import Commute, Settings
from tri_planner.planning import solver
from tri_planner.planning.plan import season
from tri_planner.planning.planner import plan_week

# One worker and a fixed seed: of the equally good weeks, the same one in both processes (`one_worker`).
class OneWorker(solver.cp_model.CpSolver):
    def solve(self, model, *args, **kwargs):
        self.parameters.num_workers = 1
        self.parameters.random_seed = 0
        self.parameters.max_time_in_seconds = 120
        return super().solve(model, *args, **kwargs)

solver.cp_model.CpSolver = OneWorker
s = Settings(show_planner_details=True, commute=Commute(run_minutes=25, leave_home=time(8), leave_work=time(17, 30)))
d = plan_week(s, season(s)[10]).details
d.pop("solver")
print(json.dumps(d))
"""


def test_the_explanation_reads_the_same_in_every_process():
    """No set's order reaches the explanation: two processes with other hash seeds write the same details for the same
    week (the Design parity check captures it in another process than the one that drew it)."""
    import os
    import subprocess
    import sys

    runs = [
        subprocess.run(
            [sys.executable, "-c", DETAILS_JSON],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    ]
    assert runs[0] and runs[0] == runs[1]
