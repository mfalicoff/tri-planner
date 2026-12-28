"""Your call (MAZ-470, `decisions.py`): the planner never drops a session while a place exists, every cost of a rule set
to ask is a decision for the athlete, and the athlete's answer (keep, move, skip, free, accept all) is a week edit a
re-plan keeps, with Undo. Synthetic data only."""

from dataclasses import replace
from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from rules import assert_asks_the_athlete, assert_hard_rules
from signin import sign_in
from test_hard_activity_day import TODAY, WEEK, athlete

from tri_planner.core.settings import AskRules, Settings, Window, parse_clock
from tri_planner.planning import decisions, planner
from tri_planner.planning.dropped import UNSAID
from tri_planner.planning.options import DROP, drop_cost
from tri_planner.planning.plan import season
from tri_planner.planning.planner import plan_week
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import Pin, ScheduleRequest
from tri_planner.web.app import create_app


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    """One worker and a fixed seed: of the equally good weeks, the same one every run (the tests read its decisions)."""
    one_worker(0)


def _with_request(settings: Settings, week, **kw):
    """The week planned, with the request its solve had."""
    seen: list[ScheduleRequest] = []
    real = planner.solve

    def spy(s, req, *a, **k):
        seen.append(req)
        return real(s, req, *a, **k)

    planner.solve = spy
    try:
        schedule = plan_week(settings, week, **kw)
    finally:
        planner.solve = real
    return schedule, seen[-1]


def test_dropping_costs_more_than_any_place():
    s = Session("x", Sport.RUN, "Easy run", 40, priority=5)  # the lowest a session has
    req = ScheduleRequest(week_start=date(2027, 1, 4), sessions=[s], windows=Settings().routine.week())
    assert drop_cost(req, s) > DROP >= 50 * 20  # above the most every soft rule Settings allows could add up to


def test_every_week_of_the_default_season_asks_instead_of_deciding():
    settings = Settings()
    previous = None
    asked = 0
    for week in season(settings):
        schedule, req = _with_request(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule)
        assert_asks_the_athlete(settings, req, schedule)
        asked += len(schedule.decisions)
        previous = schedule
    assert asked  # the default week has hockey: some trade-offs are the athlete's


def test_a_rule_set_to_automatic_doesnt_ask():
    settings = Settings(ask=AskRules(**{name: False for name in AskRules.model_fields}))
    week = season(settings)[10]
    schedule, req = _with_request(settings, week)
    assert not [d for d in schedule.decisions if not d["dropped"]]
    assert_asks_the_athlete(settings, req, schedule)


def test_the_owner_week_asks_about_the_hard_days_and_never_drops_strength_silently():
    # The owner's week shape (synthetic, from the hard-activity-day tests): five strength sessions, a commute and a hard
    # game on Wednesday night.
    settings = athlete()
    week = next(x for x in season(settings) if x.start == WEEK)
    schedule, req = _with_request(settings, week, today=TODAY)
    assert_hard_rules(settings, schedule)
    assert_asks_the_athlete(settings, req, schedule)
    asked = {d["session"]: d for d in schedule.decisions}
    # Every strength session is in the week, or a decision says there's no place for it.
    for s in req.sessions:
        if s.sport is Sport.STRENGTH and s.id not in {p.session.id for p in schedule.placements}:
            assert asked[s.id]["dropped"], s.name
    # A hard session the day after the game, or hard days running, is a decision, not a quiet trade-off.
    hard_rules = {"hard_back_to_back", "hard_activity"}
    costs = {t for d in schedule.decisions for t in d["rules"]}
    hard_days = sorted({p.day for p in schedule.placements if p.session.endurance and p.session.hard} | {2})
    if any(b - a == 1 for a, b in zip(hard_days, hard_days[1:], strict=False)):
        assert costs & hard_rules, costs


def test_a_decision_offers_keep_up_to_three_moves_and_skip_each_with_its_cost():
    settings = Settings()
    week = season(settings)[10]
    schedule, _ = _with_request(settings, week)
    d = next(decisions.from_dict(x) for x in schedule.decisions if not x["dropped"])
    kinds = [o.kind for o in d.options]
    assert kinds[0] == "keep" and kinds[-1] == "skip"
    moves = [o for o in d.options if o.kind == "move"]
    # Its own moves, and those of the session it has the cost with: no two to the same place.
    own, others = [o for o in moves if not o.session], [o for o in moves if o.session]
    assert len(own) <= decisions.MOVES and len(others) <= decisions.OTHER_MOVES
    assert len({(o.session, o.weekday, o.window) for o in moves}) == len(moves)
    assert all(o.cost for o in d.options)
    assert d.options[0].level == "ask" and d.cost == d.options[0].cost
    # A move that keeps a cost that asks says so: "No trade-off" only where the session carries no cost.
    for o in moves:
        assert (o.level == "none") == (o.cost == "No trade-off")


def test_a_session_with_no_place_offers_to_free_what_was_kept_in_its_way():
    """Kept sessions that leave a session no place: the decision offers to free them."""
    morning = Window(name="Morning", start=parse_clock("7:00"), end=parse_clock("8:00"))
    settings = Settings(strength_sessions=0)
    ride = Session("bike-1", Sport.BIKE, "Easy ride", 60, Intensity.EASY, priority=20)
    run = Session("run-1", Sport.RUN, "Easy run", 60, Intensity.EASY, priority=10)
    windows = [[] for _ in range(7)]
    windows[0] = [morning]
    pin = Pin(0, "Morning", time(7), None, True, ())
    req = ScheduleRequest(
        week_start=date(2027, 7, 5), sessions=[ride, run], windows=windows, kept={"bike-1": pin}, changeover=0
    )
    schedule = solve(settings, req)
    assert [s.id for s in schedule.dropped] == ["run-1"]
    found = decisions.find(settings, req, schedule)
    d = next(x for x in found if x.session == "run-1")
    assert d.dropped and [o.kind for o in d.options] == ["skip"]  # the ride can't move: nowhere else to go
    windows[1] = [morning]
    req = replace(req, windows=windows)
    schedule = solve(settings, replace(req, kept={"bike-1": pin, "run-1": Pin(1, "Morning", time(7), None, False, ())}))
    assert not schedule.dropped
    # With both kept on Monday's one hour, one has to go: freeing the other's keep makes room on Tuesday.
    req = replace(req, kept={"bike-1": pin, "run-1": Pin(0, "Morning", time(7), None, False, ())})
    schedule = solve(settings, req)
    dropped = schedule.dropped[0].id
    d = next(x for x in decisions.find(settings, req, schedule) if x.session == dropped)
    free = next(o for o in d.options if o.kind == "free")
    assert free.free


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6))
    with TestClient(app) as c:
        yield sign_in(c)


MONDAY = "2027-01-04"


def _waiting(client):
    store = client.app.state.store
    if store.schedule(date.fromisoformat(MONDAY)) is None:
        client.get(f"/week/{MONDAY}")  # solved when first shown
    return [decisions.from_dict(d) for d in store.schedule(date.fromisoformat(MONDAY)).decisions]


def _open(client):
    first = date(2027, 1, 6).weekday()
    return [d for d in _waiting(client) if d.dropped or d.weekday >= first]


def test_the_week_page_marks_the_sessions_and_groups_the_decisions(client):
    page = client.get(f"/week/{MONDAY}").text
    waiting = _open(client)
    assert waiting
    assert "Your call" in page and "Accept all as planned" in page
    assert page.count("Decide…") == len(waiting)
    d = waiting[0]
    sheet = client.get(f"/week/{MONDAY}?decide={d.session}").text
    assert 'id="decide"' in sheet and "Keep it here" in sheet and "Skip it this week" in sheet


def test_keep_it_here_holds_it_there_and_doesnt_ask_again(client):
    d = next(x for x in _open(client) if not x.dropped)
    r = client.post(f"/week/{MONDAY}/decide/{d.session}", data={"choice": "keep"}, follow_redirects=False)
    assert r.status_code == 303
    store = client.app.state.store
    edits = store.edits(date.fromisoformat(MONDAY))
    assert edits.choices[-1].action == "keep" and set(edits.choices[-1].rules) == set(d.rules)
    assert edits.kept(d.session) is not None
    assert d.session not in {x.session for x in _waiting(client)}
    page = client.get(f"/week/{MONDAY}").text
    assert "You kept it here" in page and f"you kept {d.name}" in page
    # Undo: asked again, the keep gone.
    client.post(f"/week/{MONDAY}/choices/0/undo")
    edits = store.edits(date.fromisoformat(MONDAY))
    assert not edits.choices and edits.kept(d.session) is None


def test_skip_it_takes_it_out_of_the_week(client):
    d = next(x for x in _open(client) if not x.dropped)
    client.post(f"/week/{MONDAY}/decide/{d.session}", data={"choice": "skip"})
    schedule = client.app.state.store.schedule(date.fromisoformat(MONDAY))
    assert d.session not in {p.session.id for p in schedule.placements}
    assert d.session not in {s.id for s in schedule.dropped} | {x["session"] for x in schedule.decisions}
    client.post(f"/week/{MONDAY}/choices/0/undo")
    schedule = client.app.state.store.schedule(date.fromisoformat(MONDAY))
    assert d.session in {p.session.id for p in schedule.placements}


def test_move_it_puts_it_where_the_athlete_picked(client):
    # Next week, every day still open.
    monday = "2027-01-11"
    client.get(f"/week/{monday}")
    store = client.app.state.store
    found = [decisions.from_dict(d) for d in store.schedule(date.fromisoformat(monday)).decisions]
    d, o = next((x, o) for x in found for o in x.options if o.kind == "move")
    i = [y for y in d.options if y.kind == "move"].index(o)
    client.post(f"/week/{monday}/decide/{d.session}", data={"choice": f"move:{i}"})
    schedule = store.schedule(date.fromisoformat(monday))
    p = next(p for p in schedule.placements if p.session.id == d.session)
    assert (p.day, p.window) == (o.weekday, o.window)
    assert store.edits(date.fromisoformat(monday)).choices[-1].action == "move"


def test_accept_all_as_planned_answers_every_decision(client):
    n = len(_open(client))
    r = client.post(f"/week/{MONDAY}/decide/accept-all", follow_redirects=False)
    assert r.status_code == 303
    edits = client.app.state.store.edits(date.fromisoformat(MONDAY))
    assert len(edits.choices) >= n
    assert not [d for d in _open(client) if not d.dropped]
    # A second Accept all (another tab) says the decisions were made.
    r = client.post(f"/week/{MONDAY}/decide/accept-all", follow_redirects=False)
    assert r.headers["location"].endswith("notice=decided")


def test_an_answer_for_a_decision_already_made_says_so(client):
    r = client.post(f"/week/{MONDAY}/decide/no-such-session", data={"choice": "keep"}, follow_redirects=False)
    assert r.headers["location"].endswith("notice=decided")


def test_today_shows_a_decision_about_today_or_tomorrow(client):
    days = {2, 3}  # Wednesday, January 6 and Thursday
    here = [d for d in _open(client) if d.weekday in days]
    page = client.get("/today").text
    if here:
        assert "Your call for" in page and here[0].question in page
    else:
        assert "Your call for" not in page


def test_settings_switch_a_rule_to_automatic(client):
    from test_app import _settings_form

    form = {**_settings_form(client), "ask_shown": "1", "section": "rules"}
    form.update({f"ask_{k}": "ask" for k in AskRules.model_fields})
    form["ask_hard_back_to_back"] = "auto"
    r = client.post("/settings", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    ask = client.app.state.store.settings().ask
    assert not ask.hard_back_to_back and ask.hard_with_long
    assert r.headers["location"].startswith("/settings/app?saved=true")
    page = client.get("/settings/app").text
    assert 'name="ask_hard_back_to_back" value="auto" checked' in page


@pytest.mark.parametrize("day", range(7))
def test_a_session_the_athlete_moved_is_kept_there_or_says_which_rule_stops_it(day):
    """#171: a draft move must be kept, or the week must say why, naming the rule; never dropped while a place exists.
    Each easy run pinned to each morning of a Base week."""
    settings = Settings()
    week = season(settings)[10]
    base = plan_week(settings, week)
    run = next(p for p in base.placements if p.session.sport is Sport.RUN and not p.session.hard)
    pin = Pin(day, "Morning", time(6), None, False, ())
    schedule = plan_week(settings, week, last_solve=base, pinned={run.session.id: pin})
    placed = {p.session.id: p for p in schedule.placements}
    assert run.session.id in placed, "the moved run was dropped"
    p = placed[run.session.id]
    if (p.day, p.window) != pin.place:
        why = schedule.not_kept.get(run.session.id)
        assert why and why != UNSAID, why
