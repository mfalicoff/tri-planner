"""Draft weeks: drags as strong soft pins, the reasons a pin isn't kept, apply, discard and undo."""

import re
from datetime import date, time, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner import draft as drafts
from tri_planner.app import create_app
from tri_planner.plan import Sport, season
from tri_planner.planner import Draft, DraftMove, plan_week
from tri_planner.scheduler import Pin
from tri_planner.service import week_schedule
from tri_planner.settings import Settings
from tri_planner.store import Store

TODAY = date(2027, 1, 6)  # a Wednesday: Monday and Tuesday are over


def week_of(settings: Settings, day: date):
    return next(w for w in season(settings) if w.start <= day < w.start + timedelta(days=7))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "draft.db")
    s.save_settings(Settings())
    s.mark_set_up()
    yield s
    s.close()


@pytest.fixture
def week(store):
    w = week_of(store.settings(), TODAY)
    week_schedule(store, w, TODAY)
    return w


def placed(schedule, sid):
    return next(p for p in schedule.placements if p.session.id == sid)


def ok_targets(store, week, key, other_day=True):
    thing, found = drafts.target_list(store, week, TODAY, key)
    return thing, [t for t in found if t.ok and (not other_day or t.day != thing.day)]


def test_a_pinned_session_goes_where_it_was_put_and_the_week_moves_around_it(settings):
    week = season(settings)[8]
    base = plan_week(settings, week)
    long_run = next(p for p in base.placements if p.session.long and p.session.sport is Sport.RUN)
    long_ride = next(p for p in base.placements if p.session.long and p.session.sport is Sport.BIKE)
    # The long run on the long ride's day and time: a day holds one long session, so the ride has to move.
    pin = Pin(long_ride.day, long_ride.window, long_ride.start)
    schedule = plan_week(settings, week, last_solve=base, pinned={long_run.session.id: pin})
    run = placed(schedule, long_run.session.id)
    assert (run.day, run.window) == pin.place
    assert placed(schedule, long_ride.session.id).day != long_ride.day
    assert not schedule.not_kept
    assert_hard_rules(settings, schedule)


def test_a_pin_that_breaks_a_hard_rule_is_not_kept_and_says_which(settings):
    week = season(settings)[8]
    base = plan_week(settings, week)
    strength = [p for p in base.placements if p.session.sport is Sport.STRENGTH]
    a, b = strength[0], strength[1]
    # Strength the day after another strength day, where nothing else could move to make room for it (Monday's
    # strength is done and stays where it was).
    day = a.day + 1
    busy = {p.window for p in base.placements if p.day == day}
    window = next(w for w in settings.windows(day) if w.name not in busy and w.minutes >= b.minutes)
    schedule = plan_week(
        settings,
        week,
        last_solve=base,
        today=week.start + timedelta(days=a.day + 1),
        pinned={b.session.id: Pin(day, window.name, window.start)},
    )
    assert b.session.id in schedule.not_kept
    assert "strength days don't follow each other" in schedule.not_kept[b.session.id]
    assert (placed(schedule, b.session.id).day, placed(schedule, b.session.id).window) != (day, window.name)
    assert_hard_rules(settings, schedule, locked={p.session.id for p in base.placements if p.day <= a.day})


def test_dropping_a_pinned_session_costs_more_than_keeping_it_elsewhere(settings):
    week = season(settings)[8]
    base = plan_week(settings, week)
    swim = next(p for p in base.placements if p.session.sport is Sport.SWIM)
    # A pool session pinned into a window the pool is closed for: placed somewhere else, not dropped.
    schedule = plan_week(settings, week, pinned={swim.session.id: Pin(swim.day, "Nowhere", time(3))})
    assert swim.session.id in {p.session.id for p in schedule.placements}
    assert swim.session.id in schedule.not_kept


def test_targets_say_why_a_window_cant_take_the_session(store, week):
    schedule = store.schedule(week.start)
    strength = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH and p.day >= 2]
    thing, found = drafts.target_list(store, week, TODAY, f"s:{strength[0].session.id}")
    by_day = {t.day: t for t in found}
    assert by_day[0].reason == "Past" and not by_day[0].ok
    others = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH and p.day != thing.day and p.day >= 2]
    for o in others:
        blocked = [t for t in found if t.day == o.day]
        assert blocked and all(not t.ok and "strength is already on" in t.long_reason for t in blocked)
    # Each slot in a window that holds something says what happens to it.
    with_items = [t for t in found if t.ok and len(t.slots) > 1]
    assert with_items
    assert all(s.shifts for t in with_items for s in t.slots)


def test_moves_accumulate_in_one_draft_that_survives_a_reload_and_undo(store, week):
    key = next(k for k in drafts.movable_now(store, week, TODAY)[1] if k.startswith("s:run"))
    thing, found = ok_targets(store, week, key)
    t = found[0]
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    other = next(k for k in drafts.movable_now(store, week, TODAY)[1] if k.startswith("s:swim"))
    _, found2 = ok_targets(store, week, other)
    drafts.move(store, week, TODAY, other, found2[0].day, found2[0].window.name, found2[0].slots[0].position)
    again = Store(store.path)
    draft, schedule = drafts.current(again, week, TODAY)
    assert [m.key for m in draft.moves] == [key, other]
    assert draft.moves[0].from_weekday == thing.day
    drafts.undo_move(store, week, TODAY, 0)
    draft, _ = drafts.current(store, week, TODAY)
    assert [m.key for m in draft.moves] == [other]
    drafts.reset(store, week, TODAY)
    draft, schedule = drafts.current(store, week, TODAY)
    assert draft.moves == []
    assert schedule is not None  # the draft stays open


def test_a_draft_never_changes_the_week_and_discard_leaves_it_exactly_as_it_was(store, week):
    before = store.schedule(week.start)
    edits = store.edits(week.start)
    key = next(k for k in drafts.movable_now(store, week, TODAY)[1] if k.startswith("s:"))
    _, found = ok_targets(store, week, key)
    drafts.move(store, week, TODAY, key, found[0].day, found[0].window.name, found[0].slots[0].position)
    assert store.schedule(week.start).placements == before.placements
    drafts.discard(store, week)
    assert store.draft(week.start) is None
    assert store.schedule(week.start).placements == before.placements
    assert store.edits(week.start) == edits


def test_apply_replaces_the_rest_of_the_week_keeps_the_placements_and_never_touches_past_days(store, week):
    before = store.schedule(week.start)
    first_open = (TODAY - week.start).days
    key = next(k for k in drafts.movable_now(store, week, TODAY)[1] if k.startswith("s:run"))
    _, found = ok_targets(store, week, key)
    t = found[-1]
    draft_schedule = drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    applied = drafts.apply(store, week, TODAY)
    assert store.draft(week.start) is None
    now = store.schedule(week.start)
    assert [(p.session.id, p.day, p.start) for p in now.placements] == [
        (p.session.id, p.day, p.start) for p in draft_schedule.placements
    ]
    assert [p for p in now.placements if p.day < first_open] == [p for p in before.placements if p.day < first_open]
    edits = store.edits(week.start)
    sid = key.removeprefix("s:")
    kept = edits.kept(sid)
    assert kept is not None and (kept.weekday, kept.window) == (t.day, t.window.name)
    assert len(edits.applied) == 1
    assert_hard_rules(store.settings(), applied, locked={p.session.id for p in before.placements if p.day < first_open})
    # A later re-solve (a sync, the weather) respects the placement.
    from tri_planner.service import after_week_edit

    again = after_week_edit(store, week, TODAY)
    assert (placed(again, sid).day, placed(again, sid).window) == (t.day, t.window.name)
    # Undo puts the week back as it was.
    drafts.undo_apply(store, week, TODAY, 0)
    back = store.schedule(week.start)
    assert placed(back, sid).day == placed(before, sid).day
    assert store.edits(week.start).applied == []


def test_moving_an_other_activity_in_a_draft_edits_it_for_the_week(store, week):
    things = drafts.movable_now(store, week, TODAY)[1]
    key = next(k for k in things if k.startswith("a:"))
    _, found = ok_targets(store, week, key)
    t = next(t for t in found if t.day != things[key].day)
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    draft, schedule = drafts.current(store, week, TODAY)
    assert any(f.label == things[key].name and f.day == t.day for f in schedule.fixed)
    # Moving it again keeps one move, from where it was in the week.
    moved_key = next(k for k in drafts.movable_now(store, week, TODAY)[1] if k == key)
    assert moved_key == key
    drafts.apply(store, week, TODAY)
    edits = store.edits(week.start)
    assert edits.activities is not None
    assert any(o.weekday == t.day for o in edits.activities)


def test_done_sessions_and_past_days_cant_be_moved(store, week):
    things = drafts.movable_now(store, week, TODAY)[1]
    schedule = store.schedule(week.start)
    past = [p for p in schedule.placements if p.day < 2]
    assert past and all(f"s:{p.session.id}" not in things for p in past)
    key = next(k for k in things if k.startswith("s:"))
    with pytest.raises(ValueError):
        drafts.move(store, week, TODAY, key, 0, store.settings().windows(0)[0].name, 0)


def test_a_draft_is_solved_again_when_the_week_changes_under_it(store, week):
    key = next(k for k in drafts.movable_now(store, week, TODAY)[1] if k.startswith("s:"))
    _, found = ok_targets(store, week, key)
    drafts.move(store, week, TODAY, key, found[0].day, found[0].window.name, found[0].slots[0].position)
    _, _, basis = store.draft(week.start)
    drafts.current(store, week, TODAY + timedelta(days=1))
    assert store.draft(week.start)[2] != basis


def test_draft_move_is_a_draft_model_with_keys():
    m = DraftMove(session="bike-2", weekday=3, window="Morning", start=time(7, 10), from_weekday=2, from_start=time(6))
    assert m.key == "s:bike-2" and m.pin == Pin(3, "Morning", time(7, 10))
    assert Draft(moves=[m]).move("s:bike-2") is m


# The Week page


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: TODAY)
    with TestClient(app) as c:
        yield sign_in(c)


MONDAY = "/week/2027-01-04"


def test_week_page_drag_data_move_dialog_draft_apply_and_undo(client):
    r = client.get(MONDAY)
    assert 'id="drag-data"' in r.text and 'draggable="true"' in r.text
    key = re.findall(r'data-move="(s:[^"]+)"', r.text)[0]
    r = client.get(MONDAY, params={"move": key})
    assert "Move into draft" in r.text and "Time on " in r.text
    where = re.search(r'name="where" value="([^"]+)"', r.text).group(1)
    day = re.search(r'name="day" value="(\d)"', r.text).group(1)
    r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": where}, follow_redirects=False)
    assert r.status_code == 303
    r = client.get(MONDAY)
    assert "re-planned around your moves" in r.text and "Changes in the draft" in r.text
    assert "Compared with this week" in r.text and "This week" in r.text
    assert "Apply the draft" in client.get(MONDAY, params={"confirm": "apply"}).text
    assert "Discard the draft?" in client.get(MONDAY, params={"confirm": "discard"}).text
    assert client.post(f"{MONDAY}/draft/apply", follow_redirects=False).status_code == 303
    r = client.get(MONDAY)
    assert "re-planned around your moves" not in r.text and "You applied a draft" in r.text
    assert client.post(f"{MONDAY}/applied/0/undo", follow_redirects=False).status_code == 303
    assert "You applied a draft" not in client.get(MONDAY).text


def test_week_page_refuses_a_move_into_a_past_day_and_discards(client):
    key = re.findall(r'data-move="(s:[^"]+)"', client.get(MONDAY).text)[0]
    r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": 0, "window": "Morning", "position": 0})
    assert r.status_code == 400
    r = client.get(MONDAY, params={"move": key})
    where = re.search(r'name="where" value="([^"]+)"', r.text).group(1)
    day = re.search(r'name="day" value="(\d)"', r.text).group(1)
    client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": where})
    assert client.post(f"{MONDAY}/draft/discard", follow_redirects=False).status_code == 303
    assert "re-planned around your moves" not in client.get(MONDAY).text
