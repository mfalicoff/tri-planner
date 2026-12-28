"""Reset this week (Week ⋯): everything the athlete changed this week that is still ahead comes off, an open draft too,
and the week is planned as if they had changed nothing. What the rules changed stays, with the days that are over and
the sessions done. Undo brings it all back. Synthetic data on the default season."""

from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import Settings, Window
from tri_planner.planning.added import Added
from tri_planner.planning.planner import (
    Away,
    BlockedTime,
    Change,
    ChangeKind,
    Choice,
    Keep,
    Occurrence,
    Paused,
    Rule,
    WeekEdits,
    usual_occurrences,
)
from tri_planner.planning.sessions import Sport
from tri_planner.replanning import draft as drafts
from tri_planner.replanning import service
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 6)  # a Wednesday
MONDAY = date(2027, 1, 4)
WEEK = f"/week/{MONDAY.isoformat()}"


@pytest.fixture
def client(tmp_path, one_worker):
    one_worker(0)
    day = [MONDAY]
    app = create_app(tmp_path / "reset.db", today=lambda: day[0])
    with TestClient(app) as c:
        c = sign_in(c)
        c.get(WEEK)  # solved on its Monday: Monday and Tuesday hold sessions, over by Wednesday
        day[0] = TODAY
        yield c


def _store(client):
    return client.app.state.store


def _places(client):
    return {p.session.id: (p.day, p.window, p.start) for p in _store(client).schedule(MONDAY).placements}


def _week(client):
    return service.week_at(_store(client), MONDAY)


def _move(client) -> str:
    """One session dropped on another day in the draft: its key."""
    store = _store(client)
    for key in drafts.movable_now(store, _week(client), TODAY)[1]:
        thing, found = drafts.target_list(store, _week(client), TODAY, key)
        for t in found:
            at = next((c for c in t.times if c.ok), None) if t.ok and t.swap is None and t.day != thing.day else None
            if key.startswith("s:") and at:
                data = {"key": key, "day": t.day, "window": t.window.name, "position": 0, "start": f"{at.start:%H:%M}"}
                assert client.post(f"{WEEK}/draft/move", data=data, follow_redirects=False).status_code == 303
                return key
    pytest.fail("no session has a place on another day")


def test_a_week_the_athlete_never_changed_has_nothing_to_reset(client):
    assert "Reset this week" not in client.get(WEEK).text
    assert 'id="reset"' not in client.get(f"{WEEK}?confirm=reset").text
    r = client.post(f"{WEEK}/reset", follow_redirects=False)
    assert r.headers["location"].endswith("notice=reset")
    assert _store(client).edits(MONDAY) == WeekEdits()


def test_reset_asks_first_then_clears_an_applied_move_and_undo_brings_it_back(client):
    store = _store(client)
    sid = _move(client).removeprefix("s:")
    client.post(f"{WEEK}/draft/apply")
    moved = _places(client)
    page = client.get(f"{WEEK}?confirm=reset").text
    assert "1 session you moved or kept in place" in page and f'action="{WEEK}/reset"' in page
    assert _places(client) == moved, "asking changes nothing"

    over = {s: at for s, at in moved.items() if at[0] < TODAY.weekday()}
    assert client.post(f"{WEEK}/reset", follow_redirects=False).status_code == 303
    edits = store.edits(MONDAY)
    assert not edits.keep and not edits.applied and [c.action for c in edits.choices] == ["reset"]
    after = _places(client)
    assert {s: after[s] for s in over} == over, "the days that are over stay"
    assert_hard_rules(store.settings(), store.schedule(MONDAY))
    page = client.get(WEEK).text
    assert "You reset the week" in page and "Reset this week" not in page

    client.post(f"{WEEK}/choices/0/undo")
    edits = store.edits(MONDAY)
    assert edits.kept(sid) is not None and len(edits.applied) == 1 and not edits.choices
    assert _places(client)[sid] == moved[sid]


def test_reset_plans_the_week_as_if_nothing_had_been_changed(client):
    """Not kept stable around where the athlete had put things: the week costs what a week planned from scratch does."""
    store, week = _store(client), _week(client)
    scratch = service.plan(store, week, TODAY, afresh=True)
    _move(client)
    client.post(f"{WEEK}/draft/apply")
    client.post(f"{WEEK}/reset")
    schedule = store.schedule(MONDAY)
    assert schedule.cost == scratch.cost
    assert not any(p.weather_change or p.mark for p in schedule.placements if p.day >= TODAY.weekday())


def test_reset_discards_an_open_draft_and_undo_opens_it_again(client):
    store = _store(client)
    key = _move(client)
    assert "The open draft, with 1 move" in client.get(f"{WEEK}?confirm=reset").text
    client.post(f"{WEEK}/reset")
    assert store.draft(MONDAY) is None
    client.post(f"{WEEK}/choices/0/undo")
    assert [m.key for m in store.draft(MONDAY)[0].moves] == [key]
    assert 'id="draft"' in client.get(WEEK).text


def test_undo_is_gone_once_the_week_changed_again(client):
    store = _store(client)
    store.save_edits(MONDAY, WeekEdits(blocked=[BlockedTime(weekday=4, start=time(17), end=time(18))]))
    client.post(f"{WEEK}/reset")
    client.post(f"{WEEK}/blocked/add", data={"weekday": "5", "start": "9:00", "end": "10:00"})
    page = client.get(WEEK).text
    assert "The week has changed since, so this has no Undo." in page and f"{WEEK}/choices/0/undo" not in page
    assert client.post(f"{WEEK}/choices/0/undo").status_code == 400
    assert [b.weekday for b in store.edits(MONDAY).blocked] == [5]


def test_what_the_rules_changed_since_the_reset_survives_its_undo(client):
    store = _store(client)
    store.save_edits(MONDAY, WeekEdits(blocked=[BlockedTime(weekday=4, start=time(17), end=time(18))]))
    client.post(f"{WEEK}/reset")
    edits = store.edits(MONDAY)
    edits.changes.append(Change(rule=Rule.RAMP, kind=ChangeKind.HOURS, reason="", hours=8))
    store.save_edits(MONDAY, edits)
    client.post(f"{WEEK}/choices/0/undo")
    edits = store.edits(MONDAY)
    assert [c.rule for c in edits.changes] == [Rule.RAMP] and len(edits.blocked) == 1


def test_a_finished_week_cannot_be_reset(client):
    monday = date(2026, 12, 28)
    r = client.post(f"/week/{monday.isoformat()}/reset", follow_redirects=False)
    assert r.status_code == 303 and "/reset" not in r.headers["location"]


def _keep(session: str, day: int) -> Keep:
    return Keep(session=session, weekday=day, window="Evening", start=time(18), indoor=False)


def test_every_kind_of_edit_ahead_comes_off_and_what_is_over_stays():
    """Thursday (3) at 12:00: each kind of edit on a day over and one ahead. A new field of `WeekEdits` fails here until
    the reset says what it does with it."""
    settings = Settings()
    window = [Window(name="Evening", start=time(18), end=time(20))]
    usual = usual_occurrences(settings)
    extra = [Occurrence(activity=usual[0].activity, weekday=d, start=time(9)) for d in (1, 3, 5)]
    busy = [BlockedTime(weekday=d, start=time(18), end=time(19)) for d in (1, 5)]
    mine = [
        Added(id="1", weekday=1, start=time(18), minutes=30, sport=Sport.RUN, name="Easy run"),
        Added(id="2", weekday=4, start=time(18), minutes=30, sport=Sport.RUN, name="Easy run"),
    ]
    edits = WeekEdits(
        activities=extra,
        blocked=busy,
        added=mine,
        windows={1: window, 5: window},
        replaced_blocked={5: busy},
        window_groups=[[1, 5]],
        changes=[
            Change(rule=Rule.RAMP, kind=ChangeKind.HOURS, reason="", hours=8, undone=True),
            Change(rule=Rule.READINESS, kind=ChangeKind.EASIER, reason="", session="over", weekday=1, undone=True),
            Change(rule=Rule.READINESS, kind=ChangeKind.EASIER, reason="", session="ahead", weekday=5),
        ],
        keep=[_keep("over", 1), _keep("ahead", 5)],
        variants={"over": 1, "ahead": 1},
        lengths={"over": 75, "ahead": 75},
        places={"over": "gym", "ahead": "gym"},
        commute_off=[1, 5],
        commute_skipped={1: ["over"], 5: ["ahead"]},
        commute_kept=[1, 5],
        away=[Away(days=[2, 3, 4])],
        hours={"pool": {1: [], 5: []}},
        hours_before=[_keep("over", 1)],
        unswapped=["over", "ahead"],
        as_planned=["over", "ahead"],
        paused=[Paused(break_id="b", week={})],
        choices=[
            Choice(session="over", action="keep"),
            Choice(session="ahead", action="keep"),
            Choice(session="gone", action="skip"),
        ],
    )
    after = edits.reset(settings, 3, 12 * 60, {"over"}, {"over"})
    # Thursday's 9:00 has started; the usual ones still ahead are back.
    assert [(o.weekday, o.start) for o in after.activities[:2]] == [(1, time(9)), (3, time(9))]
    assert after.activities[2:] == [o for o in usual if (o.weekday, o.start) >= (3, time(12))]
    assert [b.weekday for b in after.blocked] == [1] and list(after.windows) == [1]
    # A session the athlete added: the one already over stays, the one ahead comes off.
    assert [a.id for a in after.added] == ["1"]
    assert not after.replaced_blocked and not after.window_groups
    assert [c.undone for c in after.changes] == [False, True, False]
    assert [k.session for k in after.keep] == ["over"] and after.variants == {"over": 1}
    assert after.lengths == {"over": 75} and after.places == {"over": "gym"}
    assert after.commute_off == [1] and after.commute_skipped == {1: ["over"]} and after.commute_kept == [1]
    assert [a.days for a in after.away] == [[2]] and not after.before_away
    assert after.unswapped == after.as_planned == ["over"]
    assert after.hours == {"pool": {1: []}} and [k.session for k in after.hours_before] == ["over"]
    assert [c.session for c in after.choices] == ["over"] and not after.applied
    # What days off ill or injured took off stays with the break, for its own Undo.
    assert [p.break_id for p in after.paused] == ["b"]
    known = {"activities", "blocked", "added", "windows", "replaced_blocked", "window_groups", "changes", "keep",
             "variants", "applied", "commute_off", "commute_skipped", "commute_kept", "away", "before_away",
             "unswapped", "as_planned", "choices", "lengths", "places", "paused", "hours", "hours_before",
             # What the athlete's calendars have, theirs and not the week's: a reset leaves it.
             "calendar", "calendar_hidden", "calendar_from", "calendar_stood", "calendar_notes",
             # What stood when the week's races on the way last changed, from the solved week: it still stood.
             "raced"}  # fmt: skip
    assert set(WeekEdits.model_fields) == known
    assert after.reset(settings, 3, 12 * 60, {"over"}, {"over"}) == after


def test_the_undo_of_a_missed_sessions_move_comes_off_too():
    """A missed session the athlete put back on its day over: the rule's move counts again, unless it is done."""
    settings = Settings()
    retry = Change(
        rule=Rule.MISSED, kind=ChangeKind.RETRY, reason="", session="run-1", weekday=1, window="Evening",
        start=time(18), undone=True,
    )  # fmt: skip
    edits = WeekEdits(changes=[retry], keep=[_keep("run-1", 1)])
    after = edits.reset(settings, 3, 0, {"run-1"}, set())
    assert not after.changes[0].undone and not after.keep
    after = edits.reset(settings, 3, 0, {"run-1"}, {"run-1"})
    assert after.changes[0].undone and len(after.keep) == 1
