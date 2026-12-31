"""An agent over MCP (docs/design/screens/agents.html): the two tokens and who may connect, what each can read and
change, a change shown before it is made, and that nothing private is in an answer. Synthetic data only."""

import json
import re
import threading
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import Activity
from tri_planner.planning.added import Added
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Change, ChangeKind, Rule
from tri_planner.planning.sessions import Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind
from tri_planner.replanning import asked, draft, proposals, service
from tri_planner.web import agent_access as access
from tri_planner.web import agent_tools
from tri_planner.web.app import create_app

START = date(2027, 1, 4)  # a Monday
MONDAY = START + timedelta(weeks=2)
TODAY = MONDAY + timedelta(days=1)
PAGE = "/settings/connections/agents"
READS = {"get_season", "get_week", "explain_week", "get_progress", "get_load_and_readiness"}
CHANGES = {"propose_move", "propose_session", "propose_priority", "propose_days_off", "apply_change"}


class Agent:
    """An app with a planned season, and an agent that talks to it."""

    def __init__(self, path):
        self.day, self.at = TODAY, datetime.combine(TODAY, time(12), UTC)
        self.app = create_app(path / "a.db", today=lambda: self.day, now=lambda: self.at, run_jobs=False)
        self.store = self.app.state.store
        self.store.save_settings(
            Settings(plan_start=START, race_date=START + timedelta(weeks=16, days=6), timezone="UTC")
        )
        for week in season(self.store.settings())[:7]:
            service.solve_week(self.store, week, week.start, now=self.at)
        self.store.mark_set_up()
        self.waiting: list = []
        self.app.state.agents.later = lambda run, *args: self.waiting.append((run, args))
        self.token = access.new_token(self.store, access.Scope.CHANGE, self.at)

    def post(self, method: str, params: dict | None = None, token: str | None = None, **headers):
        return self.http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers={
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
                "Authorization": f"Bearer {token or self.token}",
                **headers,
            },
        )

    def tools(self, token: str | None = None) -> set[str]:
        return {t["name"] for t in self.post("tools/list", token=token).json()["result"]["tools"]}

    def result(self, tool: str, **arguments) -> dict:
        r = self.post("tools/call", {"name": tool, "arguments": arguments})
        assert r.status_code == 200, r.text
        return r.json()["result"]

    def call(self, tool: str, **arguments) -> dict:
        found = self.result(tool, **arguments)
        assert not found.get("isError"), found
        return json.loads(found["content"][0]["text"])

    def refused(self, tool: str, **arguments) -> str:
        found = self.result(tool, **arguments)
        assert found.get("isError"), found
        return found["content"][0]["text"]

    def stored(self) -> list[str]:
        """The database but for when a token was last used."""
        return [line for line in self.store.db.iterdump() if '"agent_tokens"' not in line]

    def week(self, monday: date = MONDAY):
        return service.week_at(self.store, monday)

    def a_move(self) -> tuple[str, date]:
        """A session of this week and a day it can go to."""
        for p in self.store.schedule(MONDAY).placements:
            for d in range(2, 7):
                day = MONDAY + timedelta(days=d)
                if d != p.day and p.day > 1:
                    found = self.result("propose_move", session=p.session.id, day=day.isoformat())
                    if not found.get("isError"):
                        return p.session.id, day
        raise AssertionError("nothing can move")


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    """The planned season, solved once: each test gets a copy."""
    path = tmp_path_factory.mktemp("agents")
    agent = Agent(path)
    agent.store.db.execute("delete from agent_tokens")
    agent.store.db.commit()
    agent.store.db.close()
    return path / "a.db"


@pytest.fixture
def agent(planned, tmp_path, monkeypatch):
    (tmp_path / "a.db").write_bytes(planned.read_bytes())
    monkeypatch.setattr(service, "solve_week", _only_unsolved(service.solve_week))
    made = Agent(tmp_path)
    monkeypatch.undo()
    with TestClient(made.app, client=("192.168.1.20", 5000)) as http:
        made.http = http
        yield made


def _only_unsolved(solve):
    return lambda store, week, *a, **k: store.schedule(week.start) or solve(store, week, *a, **k)


# Who may connect


def test_the_address_answers_nothing_until_a_token_is_made(agent):
    access.revoke(agent.store, access.Scope.CHANGE)
    assert agent.post("tools/list").status_code == 404


def test_each_token_reaches_only_its_own_tools(agent):
    read = access.new_token(agent.store, access.Scope.READ, agent.at)
    assert agent.tools(read) == READS
    assert agent.tools() == READS | CHANGES
    r = agent.post("tools/call", {"name": "apply_change", "arguments": {"proposal": "x"}}, token=read)
    assert "error" in r.json() or r.json()["result"]["isError"]


def test_a_wrong_or_revoked_token_is_refused_and_too_many_wrong_ones_are_held_off(agent):
    read = access.new_token(agent.store, access.Scope.READ, agent.at)
    access.revoke(agent.store, access.Scope.READ)
    r = agent.post("tools/list", token=read)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert agent.http.post("/mcp", json={}).status_code == 401
    codes = [agent.post("tools/list", token="wrong").status_code for _ in range(25)]
    assert codes[0] == 401 and codes[-1] == 429
    assert agent.post("tools/list").status_code == 200  # the right one still works


def test_making_a_token_again_stops_the_old_one(agent):
    old = agent.token
    access.new_token(agent.store, access.Scope.CHANGE, agent.at)
    assert agent.post("tools/list", token=old).status_code == 401


def test_only_the_home_network_unless_the_athlete_says_otherwise(agent):
    far = TestClient(agent.app, client=("8.8.8.8", 5000))
    ask = {
        "json": {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        "headers": {"Authorization": f"Bearer {agent.token}", "Accept": "application/json, text/event-stream"},
    }
    assert far.post("/mcp", **ask).status_code == 404
    access.set_private_only(agent.store, False)
    assert far.post("/mcp", **ask).status_code == 200


def test_another_sites_page_cannot_reach_it(agent):
    assert agent.post("tools/list", Origin="https://elsewhere.example").status_code == 403


def test_only_post(agent):
    assert agent.http.get("/mcp", headers={"Authorization": f"Bearer {agent.token}"}).status_code == 405


def test_a_token_opens_nothing_else(agent):
    r = agent.http.get("/week", headers={"Authorization": f"Bearer {agent.token}"}, follow_redirects=False)
    assert r.status_code in (302, 303, 307) and "/week/" not in r.headers["location"]


# Settings


def test_the_page_makes_shows_once_and_revokes_a_token(agent):
    access.revoke(agent.store, access.Scope.CHANGE)
    c = sign_in(TestClient(agent.app))
    page = c.get(PAGE).text
    assert 'id="agent-url"' not in page and page.count("Create token</button>") == 2
    form = re.search(r'/settings/agents/read/token"><input type="hidden" name="request" value="([^"]+)"', page)[1]
    first = c.post("/settings/agents/read/token", data={"request": form})
    token = re.search(r'id="agent-token">([^<]+)<', first.text)[1]
    assert first.headers["cache-control"] == "no-store" and token not in str(first.url)
    # A double-click makes one token.
    again = c.post("/settings/agents/read/token", data={"request": form})
    assert token in again.text
    assert access.check(agent.store, token) is access.Scope.READ
    later = c.get(PAGE).text
    assert token not in later and f"••••{token[-4:]}" in later and "Not used yet" in later
    assert token not in "\n".join(agent.store.db.iterdump())
    c.post("/settings/agents/read/revoke")
    assert access.check(agent.store, token) is None and "Create token" in c.get(PAGE).text


def test_the_page_says_when_it_was_used_and_what_it_changed(agent):
    agent.call("get_season")
    p = agent.call("propose_priority", sport="swim", weeks=1)
    agent.call("apply_change", proposal=p["proposal"])
    page = sign_in(TestClient(agent.app)).get(PAGE).text
    assert "Last used today 12:00 · last change today 12:00: Swimming has priority until" in page


def test_the_switch_and_an_unknown_token_name(agent):
    c = sign_in(TestClient(agent.app))
    c.post("/settings/agents/private", data={})
    assert not access.private_only(agent.store)
    c.post("/settings/agents/private", data={"private_only": "on"})
    assert access.private_only(agent.store)
    assert c.post("/settings/agents/admin/token").status_code == 404


def test_a_token_needs_a_sign_in_to_make(agent):
    r = TestClient(agent.app).post("/settings/agents/change/token", data={}, follow_redirects=False)
    assert r.status_code != 200 and access.check(agent.store, agent.token) is access.Scope.CHANGE


# Reading


def test_reading_answers_from_the_plan(agent):
    seen = agent.call("get_season")
    assert seen["today"] == TODAY.isoformat() and len(seen["weeks"]) == len(season(agent.store.settings()))
    now = next(w for w in seen["weeks"] if w["when"] == "now")
    assert now["week_of"] == MONDAY.isoformat() and now["planned_minutes"]["run"] > 0
    week = agent.call("get_week")
    schedule = agent.store.schedule(MONDAY)
    assert {s["id"] for s in week["sessions"]} == {p.session.id for p in schedule.placements}
    assert agent.call("explain_week")["trade_offs"] == schedule.tradeoffs
    assert [w["week_of"] for w in agent.call("get_progress")["weeks"]] == sorted(
        w["week_of"] for w in agent.call("get_progress")["weeks"]
    )
    assert "into_the_race" in agent.call("get_load_and_readiness")
    assert "isn't in the plan" in agent.refused("get_week", day="2031-01-01")


def test_reading_stores_nothing(agent):
    was = agent.stored()
    for tool in READS:
        agent.call(tool)
    assert agent.stored() == was


def test_what_was_done_shows_without_its_name_or_numbers(agent):
    p = next(p for p in agent.store.schedule(MONDAY).placements if p.day == 0)
    at = datetime.combine(MONDAY, p.start, UTC)
    sport = "bike" if p.session.sport is Sport.BRICK else p.session.sport.value
    done = Activity("watch", "1", sport, sport, "Canal Road loop", at, p.minutes * 60, avg_hr=151, utc_offset_min=0)
    agent.store.save_activity(done)
    text = json.dumps(agent.call("get_week"))
    assert '"status": "done"' in text and "Canal Road" not in text and "151" not in text


def test_an_event_from_the_athletes_calendar_is_only_busy_time(agent):
    schedule = agent.store.schedule(MONDAY)
    event = FixedEvent(3, time(18), 60, FixedKind.BLOCKED, "Dinner with Alex", calendar="cal|1|x")
    schedule.fixed.append(event)
    schedule.tradeoffs.append("The run moved: Dinner with Alex is at 18:00.")
    agent.store.save_schedule(schedule)
    for tool in ("get_week", "explain_week"):
        text = json.dumps(agent.call(tool))
        assert "Alex" not in text and "Busy (calendar)" in text


# Changing


def test_a_proposal_stores_nothing_and_applying_it_stores_what_it_showed(agent):
    session, day = agent.a_move()
    was = agent.stored()
    p = agent.call("propose_move", session=session, day=day.isoformat())
    assert agent.stored() == was and p["stored"] is False
    shown = next(w for w in p["weeks"] if w["week_of"] == MONDAY.isoformat())
    assert next(s for s in shown["after"]["sessions"] if s["id"] == session)["day"] == day.isoformat()
    assert next(s for s in shown["before"]["sessions"] if s["id"] == session)["day"] != day.isoformat()
    agent.call("apply_change", proposal=p["proposal"])
    after = agent.call("get_week")
    places = [(s["id"], s["day"], s["start"], s["minutes"]) for s in after["sessions"]]
    assert places == [(s["id"], s["day"], s["start"], s["minutes"]) for s in shown["after"]["sessions"]]
    assert_hard_rules(agent.store.settings(), agent.store.schedule(MONDAY))
    # Applied once.
    assert "applied already" in agent.refused("apply_change", proposal=p["proposal"])


def test_a_move_has_its_row_with_undo(agent):
    session, day = agent.a_move()
    where = {p.session.id: (p.day, p.start) for p in agent.store.schedule(MONDAY).placements}
    p = agent.call("propose_move", session=session, day=day.isoformat())
    agent.call("apply_change", proposal=p["proposal"])
    c = sign_in(TestClient(agent.app))
    page = c.get(f"/week/{MONDAY.isoformat()}").text
    assert "You applied a draft" in page and asked.WORDS in page
    draft = re.search(r'/applied/0/undo"><input type="hidden" name="draft" value="([^"]+)"', page)[1]
    c.post(f"/week/{MONDAY.isoformat()}/applied/0/undo", data={"draft": draft})
    assert {p.session.id: (p.day, p.start) for p in agent.store.schedule(MONDAY).placements}[session] == where[session]
    assert asked.WORDS not in c.get(f"/week/{MONDAY.isoformat()}").text


def test_priority_for_a_sport_shows_its_weeks_and_undoes(agent):
    p = agent.call("propose_priority", sport="swim", weeks=2)
    assert not agent.store.settings().priorities
    first = MONDAY + timedelta(weeks=1)
    swims = {
        w["week_of"]: [w[k]["minutes_by_sport"].get("swim", 0) for k in ("before", "after")]
        for w in p["weeks"]
        if w["before"]
    }
    assert swims[first.isoformat()][1] > swims[first.isoformat()][0]
    agent.call("apply_change", proposal=p["proposal"])
    assert [x.sport for x in agent.store.settings().priorities] == ["swim"]
    c = sign_in(TestClient(agent.app))
    page = c.get(f"/week/{first.isoformat()}").text
    assert "Swimming has priority until" in page and asked.WORDS in page
    c.post(f"/week/{first.isoformat()}/changes/priority-{first.isoformat()}/undo")
    assert asked.names(agent.store) == []
    assert "Swimming has priority until" not in c.get(f"/week/{first.isoformat()}").text


def test_adding_a_session_and_taking_it_off(agent):
    said = agent.refused("propose_session", day=TODAY.isoformat(), time="18:00", sport="run", minutes=30, workout="?")
    workout = re.search(r"min: ([^,.]+)", said)[1]
    refused = set()
    for d in range(2, 7):
        for hour in range(6, 21):
            asking = {"day": (MONDAY + timedelta(days=d)).isoformat(), "time": f"{hour}:00", "workout": workout}
            r = agent.result("propose_session", sport="run", minutes=30, **asking)
            if not r.get("isError"):
                break
            refused.add(r["content"][0]["text"])
        else:
            continue
        break
    else:
        raise AssertionError(refused)
    agent.call("apply_change", proposal=json.loads(r["content"][0]["text"])["proposal"])
    c = sign_in(TestClient(agent.app))
    page = c.get(f"/week/{MONDAY.isoformat()}").text
    assert f"{workout} added on" in page and asked.WORDS in page
    assert any(s.get("added_on_top_of_the_plan") for s in agent.call("get_week")["sessions"])
    c.post(f"/week/{MONDAY.isoformat()}/added/1/remove")
    assert not agent.store.edits(MONDAY).added and asked.names(agent.store) == []


def test_days_off_come_off_and_the_rest_is_planned_after(agent):
    p = agent.call("propose_days_off", reason="ill", first_day=TODAY.isoformat())
    assert not agent.store.settings().breaks
    after = next(w for w in p["weeks"] if w["week_of"] == MONDAY.isoformat())["after"]
    assert all(s["day"] < TODAY.isoformat() for s in after["sessions"])
    agent.call("apply_change", proposal=p["proposal"])
    assert len(agent.store.settings().breaks) == 1
    assert p["also_replanned_once_applied"] and len(agent.waiting) == 1
    run, args = agent.waiting.pop()
    run(*args)
    assert not service._replans[agent.store].pending
    c = sign_in(TestClient(agent.app))
    assert asked.WORDS in c.get("/today").text
    c.post("/break/undo", data={"back": "today"})
    assert not agent.store.settings().breaks and asked.WORDS not in c.get("/today").text


def test_a_refusal_says_why_and_changes_nothing(agent):
    was = agent.stored()
    schedule = agent.store.schedule(MONDAY)
    ahead = next(p for p in schedule.placements if p.day > 1)
    move = {"session": ahead.session.id}
    assert "That day is over" in agent.refused("propose_move", day=MONDAY.isoformat(), **move)
    assert "no session 'nope'" in agent.refused("propose_move", session="nope", day=TODAY.isoformat())
    assert "That week is over" in agent.refused("propose_move", day=START.isoformat(), **move)
    assert "such as 17:30" in agent.refused("propose_move", day=TODAY.isoformat(), time="late", **move)
    assert "last four weeks" in agent.refused("propose_days_off", reason="ill", first_day="2027-06-01")
    assert "which sports" in agent.refused("propose_days_off", reason="injured", first_day=TODAY.isoformat())
    assert agent.stored() == was


def test_the_same_day_and_time_is_no_change(agent):
    ahead = [p for p in agent.store.schedule(MONDAY).placements if p.day > 1 and not p.legs]
    p = next(p for p in ahead if p.start.minute % 15 == 0)
    day = (MONDAY + timedelta(days=p.day)).isoformat()
    said = agent.refused("propose_move", session=p.session.id, day=day, time=f"{p.start:%H:%M}")
    assert "It is there already." in said


def test_an_open_draft_is_the_athletes(agent):
    session, day = agent.a_move()
    c = sign_in(TestClient(agent.app))
    _, targets = draft.target_list(agent.store, agent.week(), TODAY, f"s:{session}", 0, agent.at)
    t = next(t for t in targets if t.ok and t.day == day.weekday())
    c.post(
        f"/week/{MONDAY.isoformat()}/draft/move",
        data={"key": f"s:{session}", "day": t.day, "window": t.window.name, "position": t.slots[0].position},
    )
    was = agent.store.draft(MONDAY)
    assert was is not None and agent.call("get_week")["draft_open"]
    assert "draft open" in agent.refused("propose_move", session=session, day=day.isoformat())
    assert agent.store.draft(MONDAY)[0] == was[0]


def _propose(agent) -> str:
    session, day = agent.a_move()
    return agent.call("propose_move", session=session, day=day.isoformat())["proposal"]


@pytest.mark.parametrize("what", ["edit", "settings", "done", "schedule"])
def test_a_proposal_is_refused_once_the_plan_changed(agent, what):
    proposal = _propose(agent)
    if what == "edit":
        edits = agent.store.edits(MONDAY)
        edits.commute_off = [4]
        agent.store.save_edits(MONDAY, edits)
    elif what == "settings":
        agent.store.save_settings(agent.store.settings().model_copy(update={"race_name": "Another"}))
    elif what == "done":
        agent.store.save_activity(Activity("watch", "9", "run", "run", None, agent.at, 1800, utc_offset_min=0))
    else:
        schedule = agent.store.schedule(MONDAY)
        schedule.tradeoffs.append("Something else.")
        agent.store.save_schedule(schedule)
    was = agent.stored()
    assert "has changed since" in agent.refused("apply_change", proposal=proposal)
    assert agent.stored() == was


def test_a_proposal_is_refused_when_it_is_old(agent):
    proposal = _propose(agent)
    agent.at += proposals.LASTS + timedelta(minutes=1)
    assert "too old" in agent.refused("apply_change", proposal=proposal)


def test_a_proposal_is_refused_when_what_it_moves_would_have_started(agent):
    p = proposals.propose(
        agent.store,
        lambda s, wait: proposals.priority(s, Sport.SWIM, 1, None, TODAY, agent.at, wait),
        TODAY,
        agent.at,
        MONDAY + timedelta(weeks=2),
    )
    soon = replace(p, first=agent.at.replace(tzinfo=None) + timedelta(minutes=5))
    was = agent.stored()
    with pytest.raises(proposals.Stale, match="started already"):
        proposals.apply(agent.store, soon, TODAY, agent.at + timedelta(minutes=10), lambda *a: None)
    assert agent.stored() == was
    proposals.apply(agent.store, soon, TODAY, agent.at + timedelta(minutes=4), lambda *a: None)


def test_applying_is_all_or_nothing(agent, monkeypatch):
    p = proposals.propose(
        agent.store,
        lambda s, wait: proposals.priority(s, Sport.SWIM, 1, None, TODAY, agent.at, wait),
        TODAY,
        agent.at,
        MONDAY + timedelta(weeks=2),
    )
    was = agent.stored()

    def fail(*_):
        raise RuntimeError("a full disk")

    monkeypatch.setattr(asked, "mark", fail)
    with pytest.raises(RuntimeError):
        proposals.apply(agent.store, p, TODAY, agent.at, lambda *a: None)
    assert agent.stored() == was


def test_a_refusal_doesnt_name_an_event_either(agent):
    schedule = agent.store.schedule(MONDAY)
    p = next(p for p in schedule.placements if p.day > 1)
    schedule.fixed.append(FixedEvent(p.day, time(18), 60, FixedKind.ACTIVITY, "Tennis with Alex", calendar="cal|1|x"))
    agent.store.save_schedule(schedule)
    say = agent_tools._unnamed(schedule)
    assert say("too close to the tennis with Alex (18:00-19:00)") == "too close to the Busy (calendar) (18:00-19:00)"


@pytest.mark.parametrize("hours", [5, 50])
def test_why_a_week_changed_never_says_what_was_eaten_or_slept(agent, hours):
    edits = agent.store.edits(MONDAY)
    why = "You ate well under what you burned on 3 days, and slept 5 h."
    edits.changes += [
        Change(rule=Rule.FUELLING, kind=ChangeKind.HOURS, reason=why, hours=hours, carbs=True),
        Change(rule=Rule.RAMP, kind=ChangeKind.HOURS, reason="Fitness rose fast.", hours=6),
    ]
    agent.store.save_edits(MONDAY, edits)
    said = agent.call("explain_week")["changes"]
    text = json.dumps(said).lower()
    assert "ate" not in text.split() and "slept" not in text and "carbohydrate" not in text and "fuel" not in text
    assert [c["what"].split(" instead")[0] for c in said] == [f"Hours held at {min(hours, 6)}"]


def test_the_copy_has_no_recordings_or_secrets_and_one_is_made_at_a_time(agent, monkeypatch):
    run = Activity("watch", "7", "run", "run", None, agent.at - timedelta(days=1), 1800, utc_offset_min=0)
    agent.store.save_activity(run)
    agent.store.db.execute("update activities set fit = ?", (b"x" * 100,))
    copy = proposals._copy(agent.store)
    assert copy.db.execute("select count(*), max(length(fit)) from activities").fetchone() == (1, None)
    names = {r[0] for r in copy.db.execute("select name from sqlite_master where type = 'table'")}
    held = [t for t in proposals.NOT_COPIED & names if copy.db.execute(f"select count(*) from {t}").fetchone()[0]]
    assert held == [] and copy.settings() == agent.store.settings() and copy.schedules() == agent.store.schedules()
    open_, most, make, on = 0, [], proposals._copy, proposals._on_copy

    def copying(store):
        nonlocal open_
        open_ += 1
        most.append(open_)
        return make(store)

    def working(*args):
        nonlocal open_
        try:
            return on(*args)
        finally:
            open_ -= 1

    monkeypatch.setattr(proposals, "_copy", copying)
    monkeypatch.setattr(proposals, "_on_copy", working)
    asking = [
        threading.Thread(target=agent.result, args=("propose_priority",), kwargs={"sport": s, "weeks": 1})
        for s in ("swim", "bike", "swim")
    ]
    for t in asking:
        t.start()
    for t in asking:
        t.join()
    assert most == [1, 1, 1]


def test_an_applied_week_counts_as_solved_now(agent):
    """The watch is sent the weeks solved since it was last sent any (`send_workouts.send_job`)."""
    p = agent.call("propose_priority", sport="swim", weeks=1)
    before = datetime.now()
    agent.call("apply_change", proposal=p["proposal"])
    assert agent.store.last_solved_at().replace(tzinfo=None) >= before


def test_a_week_solved_again_to_the_same_doesnt_make_a_proposal_stale(agent):
    proposal = _propose(agent)
    agent.store.save_schedule(agent.store.schedule(MONDAY))
    agent.call("apply_change", proposal=proposal)


def test_another_forecast_or_readiness_makes_a_proposal_stale(agent):
    for change in (
        lambda: agent.store.set_state("forecast", '{"another": 1}'),
        lambda: agent.store.db.execute("insert or replace into readiness_days values ('2027-01-19', 'red', '{}')"),
    ):
        proposal = _propose(agent)
        change()
        assert "has changed since" in agent.refused("apply_change", proposal=proposal)
        agent.store.set_state("forecast", None)


def test_the_athletes_own_session_after_a_reset_isnt_the_agents():
    theirs = Added(id="1", weekday=3, start=time(18), minutes=30, sport=Sport.RUN, name="Easy run")
    mine = theirs.model_copy(update={"start": time(7)})
    assert asked.added_name(MONDAY, theirs) != asked.added_name(MONDAY, mine)


@pytest.mark.parametrize("title", ["Run", "Swim", "Long ride", "swim "])
def test_a_title_of_the_plans_own_words_leaves_its_sentences_alone(agent, title):
    schedule = agent.store.schedule(MONDAY)
    schedule.fixed.append(FixedEvent(3, time(18), 60, FixedKind.BLOCKED, title, calendar="cal|1|x"))
    said = "Saturday already has a long ride. Outdoor runs aren't kept there after the swim."
    assert agent_tools._unnamed(schedule)(said) == said
    shown = [e["name"] for e in agent_tools._shown(agent.week(), schedule, TODAY)["other_activities"]]
    assert agent_tools.CALENDAR_EVENT in shown and title not in shown


def test_a_title_without_words_is_hidden(agent):
    schedule = agent.store.schedule(MONDAY)
    schedule.fixed.append(FixedEvent(3, time(18), 60, FixedKind.BLOCKED, "\u2764", calendar="cal|1|x"))
    assert (
        agent_tools._unnamed(schedule)("Too close to the \u2764 (18:00).")
        == "Too close to the Busy (calendar) (18:00)."
    )


def test_part_of_a_word_is_no_title(agent):
    schedule = agent.store.schedule(MONDAY)
    schedule.fixed.append(FixedEvent(3, time(18), 60, FixedKind.BLOCKED, "Ann", calendar="cal|1|x"))
    assert agent_tools._unnamed(schedule)("The plan for Ann.") == "The plan for Busy (calendar)."


def test_only_a_few_proposals_wait_their_turn(agent):
    for _ in range(4):
        assert proposals._places.acquire(blocking=False)
    try:
        assert "Try again in a moment" in agent.refused("propose_priority", sport="swim", weeks=1)
    finally:
        for _ in range(4):
            proposals._places.release()
    agent.call("propose_priority", sport="swim", weeks=1)


def test_several_plans_have_the_recordings_read_before_the_copy(agent, monkeypatch):
    read = []
    monkeypatch.setattr(proposals, "recent_load", lambda store, *_: read.append(store))
    agent.call("propose_priority", sport="swim", weeks=1)
    assert read == []
    found = agent.store.plans()
    monkeypatch.setattr(agent.store, "plans", lambda *_: [*found, *found])
    monkeypatch.setattr(proposals, "_copy", lambda store: (_ for _ in ()).throw(ValueError("after")))
    assert "after" in agent.refused("propose_priority", sport="swim", weeks=1)
    assert read and all(s is agent.store for s in read)
