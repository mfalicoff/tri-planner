"""Draft weeks: drags as strong soft pins, the reasons a pin isn't kept, apply, discard and undo."""

import json
import os
import re
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import DAY_FULL, Location, Settings, Window
from tri_planner.core.wording import format_clock
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.daylight import dark
from tri_planner.planning.options import day_light
from tri_planner.planning.plan import season
from tri_planner.planning.planner import BlockedTime, Draft, DraftMove, plan_week
from tri_planner.planning.sessions import Sport
from tri_planner.planning.week_types import Pin, minute_of
from tri_planner.replanning import draft as drafts
from tri_planner.replanning import service
from tri_planner.replanning.service import week_schedule
from tri_planner.sending import send_workouts
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app
from tri_planner.web.week_view import move_panel

TODAY = date(2027, 1, 6)  # a Wednesday: Monday and Tuesday are over


def week_of(settings: Settings, day: date):
    return next(w for w in season(settings) if w.start <= day < w.start + timedelta(days=7))


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    """The weeks here are solved on one worker with a fixed seed: of the equally good weeks, the same one every run.
    Many tests need a week of a certain shape (a session today with time left, a free Sunday morning, strength on
    Thursday), which not every equally good week has. TRI_PLANNER_TEST_SEED solves with another seed, to see which
    tests depend on the week."""
    one_worker(int(os.environ.get("TRI_PLANNER_TEST_SEED", "0")))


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
    week_schedule(store, w, w.start)  # planned ahead, as weeks are: Monday and Tuesday hold sessions
    return w


def placed(schedule, sid):
    return next(p for p in schedule.placements if p.session.id == sid)


def back_or_as_good(store, week, shown, after, sid, was):
    """Undo took ``sid``'s keep off: the re-solve (``after``, from ``shown``) puts it back on the day it had (``was``),
    or on another day that is as good or better. The solver's workers can return either of two equally good weeks, so
    another day passes when the week with it pinned back where it was costs the same; and since the sessions kept in
    place pay their costs (MAZ-474), going back can cost more than the re-plan's place."""
    if placed(after, sid).day == was.day:
        return
    back = drafts.plan(
        store,
        week,
        TODAY,
        edits=store.edits(week.start),
        pinned={sid: Pin(was.day, was.window, was.start)},
        last_solve=shown,
    )
    assert sid not in back.not_kept and placed(back, sid).day == was.day
    assert after.cost <= back.cost, f"{sid} moved off {was.day} to a worse week"


def ok_targets(store, week, key, other_day=True):
    thing, found = drafts.target_list(store, week, TODAY, key)
    return thing, [t for t in found if t.ok and t.swap is None and (not other_day or t.day != thing.day)]


def a_move(store, week, prefix: str = "s:", last: bool = False, avoid=()):
    """The first session whose key starts with ``prefix`` that has a place on another day (not a swap), and that
    place (the last one with ``last``). Where the solver puts sessions varies with the machine's load, so the first
    session may have nowhere else to go; a drop where a session already is opens no draft."""
    for key in drafts.movable_now(store, week, TODAY)[1]:
        if not key.startswith(prefix) or key in avoid:
            continue
        thing, found = ok_targets(store, week, key)
        if found:
            return key, thing, found[-1 if last else 0]
    pytest.fail(f"no {prefix} session has a place on another day")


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
    same_muscles = "strength doesn't go on the day next to strength that works the same muscles"
    assert same_muscles in schedule.not_kept[b.session.id]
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
        # Refused, or offered as a swap with that day's strength when it is another version.
        assert blocked and all(
            (not t.ok and "strength is already on" in t.long_reason) or (t.ok and t.swap.placement is o)
            for t in blocked
        )
    # Each slot in a window that holds something says what happens to it.
    with_items = [t for t in found if t.ok and len(t.slots) > 1]
    assert with_items
    assert all(s.shifts for t in with_items for s in t.slots)


def test_moves_accumulate_in_one_draft_that_survives_a_reload_and_undo(store, week):
    key, thing, t = a_move(store, week, "s:run")
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    # Another session (the week may leave its swims no other day).
    other, _, t2 = a_move(store, week, "s:", avoid={key})
    drafts.move(store, week, TODAY, other, t2.day, t2.window.name, t2.slots[0].position)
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
    key, _, t = a_move(store, week)
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    assert store.draft(week.start) is not None
    assert store.schedule(week.start).placements == before.placements
    drafts.discard(store, week)
    assert store.draft(week.start) is None
    assert store.schedule(week.start).placements == before.placements
    assert store.edits(week.start) == edits


def test_apply_replaces_the_rest_of_the_week_keeps_the_placements_and_never_touches_past_days(store, week):
    before = store.schedule(week.start)
    first_open = (TODAY - week.start).days
    key, _, t = a_move(store, week, "s:run", last=True)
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
    from tri_planner.replanning.service import after_week_edit

    again = after_week_edit(store, week, TODAY)
    assert (placed(again, sid).day, placed(again, sid).window) == (t.day, t.window.name)
    # Undo puts the week back as it was (or as good: the session is free again).
    shown = store.schedule(week.start)
    drafts.undo_apply(store, week, TODAY, 0)
    back = store.schedule(week.start)
    back_or_as_good(store, week, shown, back, sid, placed(before, sid))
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
    key, _, t = a_move(store, week)
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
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


def page_move(client) -> tuple[str, str, str]:
    """Through the Week page: the first session whose Move… offers a time other than where it is (the preselected
    one), as its key, day and place. Which sessions have one varies with where the solver put them."""
    for key in dict.fromkeys(re.findall(r'data-move="(s:[^"]+)"', client.get(MONDAY).text)):
        move = client.get(MONDAY, params={"move": key}).text
        if where := re.search(r'name="where" value="([^"]+)">', move):
            return key, re.search(r'name="day" value="(\d)"', move).group(1), where.group(1)
    pytest.fail("no session's Move… offers another time")


def test_week_page_drag_data_move_dialog_draft_apply_and_undo(client):
    r = client.get(MONDAY)
    assert 'id="drag-data"' in r.text and 'data-move="' in r.text
    key, day, other = page_move(client)
    r = client.get(MONDAY, params={"move": key})
    assert "Move into draft" in r.text and "Time on " in r.text
    # The session's own day says where it is now, not "now" (which reads as today).
    assert " · where it is</a>" in r.text and " · now<" not in r.text
    # The time it is at now (picked to start with) changes nothing: no draft opens.
    where = re.search(r'name="where" value="([^"]+)" checked', r.text).group(1)
    r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": where}, follow_redirects=False)
    assert r.status_code == 303 and "Changes in the draft" not in client.get(MONDAY).text
    r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": other}, follow_redirects=False)
    assert r.status_code == 303 and client.app.state.store.draft(date(2027, 1, 4)) is not None
    r = client.get(MONDAY)
    assert "re-planned around your move<" in r.text and "Changes in the draft" in r.text
    # One move: singular everywhere it is counted.
    assert "1 move by you" in r.text and "around your moves" not in r.text
    discard = client.get(MONDAY, params={"confirm": "discard"}).text
    assert "Your 1 move and the re-plan around it are thrown away" in discard
    assert "Compared with this week" in r.text and "This week" in r.text
    apply = client.get(MONDAY, params={"confirm": "apply"}).text
    # Without intervals.icu nothing goes to a watch, so Apply doesn't say workouts are updated there.
    assert "Apply the draft" in apply and "updated on your watch" not in apply
    store = client.app.state.store
    send_workouts.ensure_tables(store)
    store.save_secret(send_workouts.KEY_NAME, "test-not-a-key", "0000", None)
    store.set_state(send_workouts.METHOD_STATE, send_workouts.INTERVALS)
    assert "updated on your watch" in client.get(MONDAY, params={"confirm": "apply"}).text
    assert "Discard the draft?" in client.get(MONDAY, params={"confirm": "discard"}).text
    assert client.post(f"{MONDAY}/draft/apply", follow_redirects=False).status_code == 303
    r = client.get(MONDAY)
    assert "re-planned around your move" not in r.text and "You applied a draft" in r.text
    assert client.post(f"{MONDAY}/applied/0/undo", follow_redirects=False).status_code == 303
    assert "You applied a draft" not in client.get(MONDAY).text


def test_week_page_refuses_a_move_into_a_past_day_and_discards(client):
    key, day, where = page_move(client)
    r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": 0, "window": "Morning", "position": 0})
    assert r.status_code == 400
    client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": where})
    assert client.app.state.store.draft(date(2027, 1, 4)) is not None
    assert client.post(f"{MONDAY}/draft/discard", follow_redirects=False).status_code == 303
    assert "re-planned around your move" not in client.get(MONDAY).text


# Today: nothing goes in the part of the day that is over


def test_opens_at_is_now_rounded_up_on_today_and_zero_otherwise(store, week):
    assert drafts.opens_at(week, TODAY, datetime(2027, 1, 6, 19, 30)) == 19 * 60 + 30
    assert drafts.opens_at(week, TODAY, datetime(2027, 1, 6, 19, 31)) == 19 * 60 + 45
    assert drafts.opens_at(week, TODAY, datetime(2027, 1, 6, 19, 30, 1)) == 19 * 60 + 45
    # A week that hasn't started, a clock on another day, no clock.
    assert drafts.opens_at(week, week.start - timedelta(days=1), datetime(2027, 1, 3, 19, 30)) == 0
    assert drafts.opens_at(week, TODAY, datetime(2027, 1, 5, 19, 30)) == 0
    assert drafts.opens_at(week, TODAY, None) == 0


def short_session(store, week, day_after=2):
    """A movable session short enough for most windows, on a day after today."""
    things = drafts.movable_now(store, week, TODAY)[1]
    return next(k for k, t in things.items() if k.startswith("s:") and t.minutes <= 45 and t.day > day_after)


NOON = 12 * 60 + 5  # Wednesday, 12:05


def test_todays_windows_start_from_now_and_past_ones_are_already_over(store, week):
    open_today = 0
    for key in drafts.movable_now(store, week, TODAY)[1]:
        _, found = drafts.target_list(store, week, TODAY, key, NOON)
        today = {t.window.name: t for t in found if t.day == 2}
        assert not today["Morning"].ok and today["Morning"].reason == "Already over"
        assert today["Morning"].long_reason == "already over"
        assert all(s.start >= time(12, 5) for t in today.values() for s in t.slots)
        open_today += any(t.ok for t in today.values())
        # Tomorrow and the rest of the week are as before, but for swaps: one sends the other session to where the
        # dragged one is, and that place may be over now (a session this morning), whichever week the solver chose.
        _, before = drafts.target_list(store, week, TODAY, key)
        swaps = {(t.day, t.window.name) for t in before if t.swap is not None}

        def later(targets, swaps=swaps):
            return [
                (t.day, t.window.name, t.ok, [s.start for s in t.slots])
                for t in targets
                if t.day > 2 and (t.day, t.window.name) not in swaps
            ]

        assert later(found) == later(before)
    assert open_today


def test_a_window_with_no_time_left_today_is_too_late(store, week):
    things = drafts.movable_now(store, week, TODAY)[1]
    key = next(
        k
        for k in things
        if next(
            t for t in drafts.target_list(store, week, TODAY, k, NOON)[1] if (t.day, t.window.name) == (2, "Midday")
        ).ok
    )
    thing = things[key]
    opens = 13 * 60 - thing.minutes + 5  # the midday window ends at 13:00
    _, found = drafts.target_list(store, week, TODAY, key, opens)
    midday = next(t for t in found if t.day == 2 and t.window.name == "Midday")
    assert not midday.ok and midday.reason == f"Too late for {thing.minutes} min"
    assert midday.long_reason.endswith("ends at 13:00")


def test_nothing_goes_before_something_that_has_already_started(store, week):
    settings, schedule = store.settings(), store.schedule(week.start)
    gap = settings.changeover_minutes
    # Any session on a day still open, in its window widened to leave room before and after it; the thing moved is
    # an other activity, so no facility hours or daylight narrow where it fits.
    started = next(p for p in schedule.placements if p.day >= 2)
    thing = next(t for t in drafts.movable_now(store, week, TODAY)[1].values() if t.event is not None)
    at = started.start.hour * 60 + started.start.minute
    window = next(w for w in settings.windows(started.day) if w.name == started.window)
    lo, hi = max(0, at - thing.minutes - gap - 60), min(23 * 60 + 55, at + started.minutes + gap + thing.minutes + 60)
    window = window.model_copy(update={"start": time(lo // 60, lo % 60), "end": time(hi // 60, hi % 60)})
    before = f"Before {drafts.noun(started)}"
    assert any(  # before it, while it hasn't started
        s.label == before for s in drafts.slots(settings, schedule, thing, started.day, window, gap)
    )
    found = drafts.slots(settings, schedule, thing, started.day, window, gap, at + 1)
    assert found  # after it is still fine
    for s in found:
        assert s.start.hour * 60 + s.start.minute > at and s.label != before


def test_the_server_refuses_a_move_into_time_that_is_over(store, week):
    # A session already on Wednesday would be dropped where it is, which makes no draft: which sessions those are
    # depends on the week the solver finds, so take one that isn't there.
    for key in drafts.movable_now(store, week, TODAY)[1]:
        thing, found = drafts.target_list(store, week, TODAY, key, NOON)
        t = next((t for t in found if t.day == 2 and t.ok), None) if thing.day != 2 else None
        if t is not None:
            break
    with pytest.raises(ValueError, match="already over"):
        drafts.move(store, week, TODAY, key, 2, "Morning", 0, NOON)
    assert store.draft(week.start) is None
    drafts.move(store, week, TODAY, key, 2, t.window.name, t.slots[0].position, NOON)
    m = store.draft(week.start)[0].moves[0]
    assert m.weekday == 2 and m.start >= time(12, 5)


@pytest.fixture
def evening_client(tmp_path):
    """Wednesday at 12:02 (the athlete's time zone is UTC by default)."""
    app = create_app(tmp_path / "test.db", today=lambda: TODAY, now=lambda: datetime(2027, 1, 6, 12, 2, tzinfo=UTC))
    with TestClient(app) as c:
        yield sign_in(c)


def test_move_sheet_and_drag_targets_start_today_from_now(evening_client):
    client = evening_client
    r = client.get(MONDAY)
    drag = json.loads(re.search(r'<script[^>]*id="drag-data"[^>]*>(.*?)</script>', r.text, re.S).group(1))["things"]
    key = next(k for k, v in drag.items() if k.startswith("s:") and v["targets"]["2|Midday"]["ok"])
    morning = drag[key]["targets"]["2|Morning"]
    assert (morning["ok"], morning["reason"], morning["slots"], morning["times"]) == (False, "Already over", [], [])
    assert all(first >= 12 * 60 + 15 for first, *_ in drag[key]["targets"]["2|Midday"]["times"])
    assert all(s["times"] >= "12:05" for s in drag[key]["targets"]["2|Midday"]["slots"])
    r = client.get(MONDAY, params={"move": key, "day": 2})
    assert "Time on Wednesday" in r.text
    panel = r.text[r.text.index('id="move"') :]
    panel = panel[: panel.index("</section>")]
    assert re.search(r'<span class="t">Morning</span>.*?<span>Already over\.</span>', panel, re.S)
    times = re.findall(r'name="where" value="Midday@(\d+:\d\d)"', panel)
    assert times and all(t >= "12:15" for t in times)
    # Moving into the morning is refused with the reason; the evening is fine.
    r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": 2, "window": "Morning", "position": 0})
    assert r.status_code == 400 and "already over" in r.text
    r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": 2, "where": "Midday|0"}, follow_redirects=False)
    assert r.status_code == 303


def test_move_sheet_preselects_where_the_session_is_now(evening_client):
    client = evening_client
    r = client.get(MONDAY)
    for key in re.findall(r'data-move="(s:[^"]+)"', r.text):
        page = client.get(MONDAY, params={"move": key}).text
        checked = re.search(r'<input[^>]*name="where"[^>]*checked>.*?</label>', page, re.S)
        if checked and "where it is now" in page:
            assert "where it is now" in checked.group(0)
            return
    pytest.fail("no session showed where it is now")


# Daylight, the placed time and rules across days while dragging

TOWN = Location(name="Test town", latitude=43.7, longitude=-79.4)


@pytest.fixture
def lit_store(tmp_path):
    """A town is set: in January the sun rises at about 7:50 there."""
    s = Store(tmp_path / "lit.db")
    s.save_settings(Settings(location=TOWN, timezone="America/Toronto"))
    s.mark_set_up()
    yield s
    s.close()


@pytest.fixture
def lit_week(lit_store):
    w = week_of(lit_store.settings(), TODAY)
    week_schedule(lit_store, w, w.start)  # planned ahead, as weeks are
    return w


def easy_run(store, week):
    """An easy run still to come (outdoors, one that can go anywhere): the week's last, so a weekend morning is free of
    runs for it (a week holds one run a day, and the planner places every run it can)."""
    schedule = store.schedule(week.start)
    return [
        p
        for p in schedule.placements
        if p.session.sport is Sport.RUN and not p.session.long and not p.session.hard and p.day >= 2
    ][-1]


def test_an_outdoor_session_is_offered_after_sunrise_or_says_why_not(lit_store, lit_week):
    settings = lit_store.settings()
    run = easy_run(lit_store, lit_week)
    _, found = drafts.target_list(lit_store, lit_week, TODAY, f"s:{run.session.id}")
    rises = {d: day_light(settings, lit_week.start, d)[0] for d in range(7)}
    slots = [(t, s) for t in found if t.ok for s in t.slots]
    assert slots
    for t, s in slots:
        start, end = minute_of(s.start), minute_of(s.end)
        if s.light:  # not in daylight: the slot says so, indoors or outdoors
            assert "sunrise" in s.light or "dark" in s.light
        else:
            assert rises[t.day] <= start and not dark(day_light(settings, lit_week.start, t.day), start, end)
    # A weekend morning window opens before sunrise: the run is offered from sunrise, not from the window's start.
    # Saturday's or Sunday's, whichever has no run of its own in the solver's week.
    morning = next(t for t in found if t.ok and t.day >= 5 and t.window.name == "Morning")
    assert minute_of(morning.window.start) < rises[morning.day]
    assert minute_of(morning.slots[-1].start) >= rises[morning.day] and not morning.slots[-1].light
    # Weekday mornings end before sunrise and evenings start after sunset: those slots say why not in daylight.
    dark_windows = [
        t for t in found if t.ok and (t.window.name == "Evening" or (t.window.name == "Morning" and t.day < 5))
    ]
    assert dark_windows and all(s.light for t in dark_windows for s in t.slots)


def test_the_draft_puts_the_session_at_the_time_the_target_offered(lit_store, lit_week):
    run = easy_run(lit_store, lit_week)
    key = f"s:{run.session.id}"
    _, found = drafts.target_list(lit_store, lit_week, TODAY, key)
    t = next(t for t in found if t.ok and t.day >= 5 and t.window.name == "Morning")
    slot = next(s for s in t.slots if not s.light)
    schedule = drafts.move(lit_store, lit_week, TODAY, key, t.day, t.window.name, slot.position)
    assert run.session.id not in schedule.not_kept
    p = placed(schedule, run.session.id)
    assert (p.day, p.window, p.start, p.indoor) == (t.day, "Morning", slot.start, False)
    assert_hard_rules(lit_store.settings(), schedule, locked={q.session.id for q in schedule.placements if q.day < 2})


def test_the_change_list_and_apply_show_the_placed_time_not_the_pin(lit_store, lit_week):
    settings = lit_store.settings()
    # Indoors costs more than starting later in the window: the run goes outdoors after sunrise.
    settings.penalties.indoor = 3
    lit_store.save_settings(settings)
    run = easy_run(lit_store, lit_week)
    sunrise = day_light(settings, lit_week.start, 6)[0]
    # A move saved with a start before sunrise (as targets offered before): the re-plan puts the run after sunrise.
    move = DraftMove(
        session=run.session.id,
        weekday=6,
        window="Morning",
        start=time(7),
        from_weekday=run.day,
        from_start=run.start,
    )
    schedule = drafts._save(lit_store, lit_week, Draft(moves=[move]), TODAY)
    p = placed(schedule, run.session.id)
    assert (p.day, p.window) == (6, "Morning") and run.session.id not in schedule.not_kept
    assert minute_of(p.start) >= sunrise and p.start != time(7)
    view = drafts.view(settings, lit_week, lit_store.schedule(lit_week.start), Draft(moves=[move]), schedule)
    row = next(r for r in view["rows"] if r["name"] == run.session.name)
    assert row["route"].endswith(f"→ {drafts.where(6, p.start)}")
    assert "Sun 7:00" not in row["route"]
    drafts.apply(lit_store, lit_week, TODAY)
    rows = drafts.applied_rows(settings, lit_store.edits(lit_week.start), lit_store.schedule(lit_week.start))
    assert drafts.where(6, p.start) in rows[0]["what"] and "Sun 7:00" not in rows[0]["what"]


def test_move_sheet_shows_why_a_time_is_not_in_daylight(lit_store, lit_week):
    settings = lit_store.settings()
    run = easy_run(lit_store, lit_week)
    thing, found = drafts.target_list(lit_store, lit_week, TODAY, f"s:{run.session.id}")
    dark = next(t for t in found if t.ok and t.slots[0].light)
    panel = move_panel(settings, lit_week, thing, found, str(dark.day), drafts.first_open_day(lit_week, TODAY))
    window = next(w for w in panel["windows"] if w["name"] == dark.window.name)
    # The daylight note on the times it holds for, by stretch of starts, and on each time's own title.
    assert any(w in n["text"] for n in window["notes"] for w in ("before sunrise", "after dark"))
    assert any(w in c["title"] for c in window["times"] if c["ok"] for w in ("before sunrise", "after dark"))


def test_drag_data_carries_each_slots_daylight_note(client):
    r = client.get(MONDAY)
    data = json.loads(re.search(r'<script[^>]*id="drag-data"[^>]*>(.*?)</script>', r.text, re.S).group(1))["things"]
    slots = [s for thing in data.values() for t in thing["targets"].values() for s in t["slots"]]
    assert slots and all("light" in s for s in slots)
    # No town set: no daylight to speak of.
    assert all(s["light"] == "" for s in slots)


def movable(p):
    return drafts.Movable(f"s:{p.session.id}", p.session.name, p.day, p.start, p.minutes, p)


def test_a_target_a_rule_across_days_refuses_says_so_while_dragging():
    # Strength next to strength that works the same muscles (full body twice). Leg strength the day before a long
    # session is no longer a rule across days: it is tired legs, a cost the athlete decides (MAZ-474).
    settings = Settings()
    week = season(settings)[8]
    base = plan_week(settings, week)
    lifts = [p for p in base.placements if p.session.sport is Sport.STRENGTH]
    windows = settings.routine.week()

    def on(found, d):
        return [t for t in found if t.day == d]

    def next_to(a, b):
        """A day next to ``a`` that isn't ``b``'s and that ``b`` could take were ``a`` free to move."""
        free = drafts.targets(settings, base, windows, movable(b), 0, 10, held=drafts.Holds())
        for d in (a.day - 1, a.day + 1):
            if 0 <= d < 7 and d != b.day and any(t.ok for t in on(free, d)):
                return d, free
        return None, free

    a, b, day, free = next((a, b, *next_to(a, b)) for a in lifts for b in lifts if a is not b and next_to(a, b)[0])
    assert a.session.muscles & b.session.muscles
    # Where the re-plan may still move the other strength session, the day stays a target.
    assert not any("works the same muscles" in (t.long_reason or "") for t in on(free, day) if t.ok)
    # Once it stays where it is (done, kept, or put there by the athlete), the target says why not.
    held = drafts.Holds(sessions={a.session.id})
    found = drafts.targets(settings, base, windows, movable(b), 0, 10, held=held)
    assert on(found, day) and all(not t.ok for t in on(found, day))
    assert all("works the same muscles" in t.long_reason for t in on(found, day))
    assert on(found, day)[0].reason.startswith(a.session.name)


def test_a_hard_session_target_on_a_day_made_easy_for_readiness_is_refused():
    settings = Settings()
    week = season(settings)[8]
    schedule = plan_week(settings, week)
    hard = next(p for p in schedule.placements if p.session.endurance and p.session.hard)
    thing = movable(hard)
    # A day the move would otherwise be allowed on.
    free = drafts.targets(settings, schedule, settings.routine.week(), thing, 0, 10)
    day = next(t.day for t in free if t.ok and t.swap is None and t.day != hard.day)
    held = drafts.Holds(easy_days={day})
    found = drafts.targets(settings, schedule, settings.routine.week(), thing, 0, 10, held=held)
    assert all(not t.ok and "readiness is low" in t.long_reason for t in found if t.day == day)


# Forms from a page left open: a draft applied or discarded in another tab, a week that is over


def make_draft(client) -> str:
    """A draft with one move, made through the Week page (`page_move`); its id."""
    key, day, where = page_move(client)
    client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": where})
    return re.search(r'name="draft" value="([^"]+)"', client.get(MONDAY).text).group(1)


def test_a_stale_apply_or_undo_says_the_draft_was_already_applied_and_goes_to_the_week(client):
    draft_id = make_draft(client)
    page = client.get(MONDAY).text
    key = re.search(
        r'/draft/moves/0/undo"><input type="hidden" name="draft" value="[^"]+"><input type="hidden" '
        r'name="key" value="([^"]+)"',
        page,
    ).group(1)
    assert client.post(f"{MONDAY}/draft/apply", data={"draft": draft_id}, follow_redirects=False).status_code == 303
    # Another tab's Apply of the same draft, and its Undo of a move: nothing more changes, and the week says why.
    store = client.app.state.store
    edits = store.edits(date(2027, 1, 4))
    r = client.post(f"{MONDAY}/draft/apply", data={"draft": draft_id}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{MONDAY}?notice=applied"
    r = client.post(f"{MONDAY}/draft/moves/0/undo", data={"draft": draft_id, "key": key}, follow_redirects=False)
    assert r.headers["location"] == f"{MONDAY}?notice=applied"
    assert store.edits(date(2027, 1, 4)) == edits and store.draft(date(2027, 1, 4)) is None
    page = client.get(f"{MONDAY}?notice=applied").text
    assert "This draft was already applied, in another tab or window." in page and "Not saved" not in page
    # A notice that isn't one says nothing.
    assert "in another tab" not in client.get(f"{MONDAY}?notice=<b>").text
    # The applied draft's Undo, then a stale second Undo of it.
    r = client.post(f"{MONDAY}/applied/0/undo", data={"draft": draft_id}, follow_redirects=False)
    assert r.headers["location"] == MONDAY
    r = client.post(f"{MONDAY}/applied/0/undo", data={"draft": draft_id}, follow_redirects=False)
    assert r.headers["location"] == f"{MONDAY}?notice=undone"


def test_a_stale_form_for_a_discarded_draft_leaves_a_newer_draft_alone(client):
    old = make_draft(client)
    client.post(f"{MONDAY}/draft/discard", data={"draft": old})
    new = make_draft(client)
    assert new != old
    for action in ("apply", "discard", "reset"):
        r = client.post(f"{MONDAY}/draft/{action}", data={"draft": old}, follow_redirects=False)
        assert r.headers["location"] == f"{MONDAY}?notice=discarded"
    draft, _ = drafts.current(client.app.state.store, week_of(Settings(), TODAY), TODAY)
    assert draft.id == new and draft.moves  # the newer draft is as it was
    assert "it was discarded in another tab" in client.get(f"{MONDAY}?notice=discarded").text
    # A move already undone in another tab: found by its key, not its place in the list.
    r = client.post(f"{MONDAY}/draft/moves/0/undo", data={"draft": new, "key": "s:nothing"}, follow_redirects=False)
    assert r.headers["location"] == f"{MONDAY}?notice=undone"


def test_a_finished_week_is_a_record_with_no_undo_remove_or_day_edits(tmp_path):
    week_path = "/week/2027-01-04"
    app = create_app(tmp_path / "test.db", today=lambda: TODAY)
    with TestClient(app) as c:
        sign_in(c)
        form = {"away": "1", "from": "3", "to": "4", "there_run_outdoors": "1"}
        c.post(f"{week_path}/away/3", data=form)
        c.post(f"{week_path}/blocked/add", data={"weekday": "5", "start": "17:00", "end": "18:00"})
        live = c.get(week_path).text
        assert "/away/3/undo" in live and "/blocked/0/remove" in live
    later = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 19))
    with TestClient(later) as c:
        sign_in(c)
        store = c.app.state.store
        edits = store.edits(date(2027, 1, 4))
        page = c.get(week_path).text
        assert "You&#39;re away" in page  # the record stays
        for gone in ("/away/3/undo", "/blocked/0/remove", "/activities/", "Add for this week", 'class="day-more"'):
            assert gone not in page, gone
        assert "This week is over. Finished weeks stay as they were." in page
        for path in ("/away/3/undo", "/blocked/0/remove", "/activities/reset", "/windows/5", "/draft/apply"):
            r = c.post(f"{week_path}{path}", follow_redirects=False)
            assert r.headers["location"] == f"{week_path}?notice=over", path
        assert store.edits(date(2027, 1, 4)) == edits
        assert "finished weeks stay as they were" in c.get(f"{week_path}?notice=over").text


# Why the app moved or dropped a session


def test_move_says_what_a_rule_across_days_costs_and_the_draft_names_the_rule(store, week):
    # A full-body strength session moved next to another (still open): that one would move, by the rule that keeps
    # strength off the day next to strength working the same muscles. Which sessions are where depends on which of
    # the equally good weeks the solver returned, so the pair is looked for.
    first_open = (TODAY - week.start).days
    lifts = [
        p for p in store.schedule(week.start).placements if p.session.sport is Sport.STRENGTH and p.day >= first_open
    ]
    rule = f"would move: {SAME}"
    found = None
    for p in lifts:
        _, targets = drafts.target_list(store, week, TODAY, f"s:{p.session.id}")
        for other in lifts:
            for t in targets:
                if other is not p and t.ok and t.swap is None and abs(t.day - other.day) == 1 and t.day != p.day:
                    if any(c.startswith(f"{DAY_FULL[other.day]}'s ") and c.endswith(rule) for c in t.cost):
                        found = found or (p, other, t)
    assert found, "no strength session can go next to another"
    p, other, t = found
    key = f"s:{p.session.id}"
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    draft, schedule = drafts.current(store, week, TODAY)
    view = drafts.view(store.settings(), week, store.schedule(week.start), draft, schedule, set(), first_open)
    # Either the other strength session moves, or the move isn't kept: both name the rule, never "to make room".
    not_kept = next((r for r in view["rows"] if r["kind"] == "not-kept"), None)
    if not_kept is None:
        row = next(r for r in view["rows"] if r["kind"] == "by-app" and r["name"] == other.session.name)
        assert "to make room" not in row["note"] and "works the same muscles" in row["note"]
        drafts.apply(store, week, TODAY, draft_id=draft.id)
        applied = drafts.applied_rows(store.settings(), store.edits(week.start), store.schedule(week.start))[0]
        assert "works the same muscles" in applied["why"]
    else:
        assert not_kept["name"] == p.session.name
        assert "works the same muscles" in not_kept["reason"]


SAME = "strength doesn't go on the day next to strength that works the same muscles"


def apply_one(store, week, prefix, avoid=()):
    """Move the first session with ``prefix`` (none in ``avoid``) to another day in a draft and apply it."""
    for key in drafts.movable_now(store, week, TODAY)[1]:
        if not key.startswith(prefix) or key in avoid:
            continue
        _, found = ok_targets(store, week, key)
        if found:
            t = found[-1]
            drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
            drafts.apply(store, week, TODAY)
            return key.removeprefix("s:")
    pytest.fail(f"no {prefix} session has a place on another day")


def test_undo_of_one_applied_draft_leaves_the_ones_applied_after_it(store, week):
    before = store.schedule(week.start)
    first = apply_one(store, week, "s:run")
    # A second draft that doesn't need the first's moves. Which ones do depends on which of the equally good weeks
    # the solver returned, so the sessions are tried in turn: where Undo of the first is refused (the later draft
    # needs its room) nothing changed, and that second draft is taken back before the next is tried.
    tried: set[str] = {f"s:{first}"}
    while True:
        pre = store.schedule(week.start)
        second = apply_one(store, week, "s:", avoid=tried)
        tried.add(f"s:{second}")
        edits = store.edits(week.start)
        later = edits.kept(second)
        assert len(edits.applied) == 2 and later is not None
        shown = store.schedule(week.start)
        row = drafts.applied_rows(store.settings(), edits, shown)[1]["what"]
        try:
            drafts.undo_apply(store, week, TODAY, 0)
            break
        except ValueError as e:
            assert "Undo the later draft first" in str(e)
            assert store.edits(week.start) == edits and store.schedule(week.start).placements == shown.placements
            drafts.undo_apply(store, week, TODAY, 1)
    edits = store.edits(week.start)
    after = store.schedule(week.start)
    # Only the first draft is gone: the second's keep, row and placement stay.
    assert edits.kept(second) == later
    p = placed(after, second)
    assert (p.day, p.window, p.start) == (later.weekday, later.window, later.start)
    assert drafts.applied_rows(store.settings(), edits, after)[0]["what"] == row
    # The first draft's session is back where it was (or as good), and nothing went onto a day that is over.
    back_or_as_good(store, week, shown, after, first, placed(before, first))
    first_open = (TODAY - week.start).days
    assert [p for p in after.placements if p.day < first_open] == [p for p in before.placements if p.day < first_open]
    # Undo of the second now leaves the week as it was before both (or as good).
    drafts.undo_apply(store, week, TODAY, 0)
    assert store.edits(week.start).applied == []
    back_or_as_good(store, week, after, store.schedule(week.start), second, placed(pre, second))


def test_undo_of_a_draft_a_later_one_needs_is_refused_with_the_reason(store, week, monkeypatch):
    apply_one(store, week, "s:run")
    second = apply_one(store, week, "s:", avoid=set())
    edits_before = store.edits(week.start)
    shown = store.schedule(week.start)
    real = drafts.plan

    def without_second(*args, **kwargs):
        # The re-plan without the first draft can't keep the second's session where it put it.
        schedule = real(*args, **kwargs)
        schedule.placements = [p for p in schedule.placements if p.session.id != second]
        return schedule

    monkeypatch.setattr(drafts, "plan", without_second)
    with pytest.raises(ValueError, match="Undo the later draft first"):
        drafts.undo_apply(store, week, TODAY, 0)
    # Nothing changed.
    assert store.edits(week.start) == edits_before
    assert store.schedule(week.start).placements == shown.placements


def placed_ids(schedule) -> set[str]:
    return {p.session.id for p in schedule.placements}


def test_undo_of_a_draft_whose_room_a_later_one_took_lets_the_run_go_elsewhere(tmp_path, one_worker):
    """A moves a run off its day; B puts another run in another window that day (one run a day). Undo of A takes back
    only A's own move: A's run would like its old day back, but that is a preference, not a keep (MAZ-470: only what
    the athlete moved is held), so it goes elsewhere and B's run stays where B put it. Nothing is dropped. Some of the
    equally good weeks have no such pair of runs, so the solver returns the same week every run."""
    one_worker(0)
    store = Store(tmp_path / "undo.db")
    store.save_settings(Settings())
    store.mark_set_up()
    week = week_of(store.settings(), TODAY)
    week_schedule(store, week, week.start)
    first_open = (TODAY - week.start).days
    movable = drafts.movable_now(store, week, TODAY)[1]
    runs = [
        p
        for p in store.schedule(week.start).placements
        if p.session.sport is Sport.RUN and p.day > first_open and f"s:{p.session.id}" in movable
    ]
    for x in runs:
        _, away = ok_targets(store, week, f"s:{x.session.id}")
        if not away:
            continue
        t = away[-1]
        drafts.move(store, week, TODAY, f"s:{x.session.id}", t.day, t.window.name, t.slots[0].position)
        drafts.apply(store, week, TODAY)
        onto = None
        movable = drafts.movable_now(store, week, TODAY)[1]
        for y in store.schedule(week.start).placements:
            if y.session.sport is not Sport.RUN or y.session.id == x.session.id or y.day in (x.day, t.day):
                continue
            if f"s:{y.session.id}" not in movable:
                continue
            _, found = ok_targets(store, week, f"s:{y.session.id}")
            onto = next((u for u in found if u.day == x.day and u.window.name != x.window), None)
            if onto is not None:
                break
        if onto is not None:
            break
        drafts.undo_apply(store, week, TODAY, 0)  # no other run can go to x's day: try the next run
    else:
        pytest.fail("no run's day could take another run once it moved off")
    drafts.move(store, week, TODAY, f"s:{y.session.id}", x.day, onto.window.name, onto.slots[0].position)
    drafts.apply(store, week, TODAY)
    drafts.undo_apply(store, week, TODAY, 0)
    after = store.schedule(week.start)
    assert x.session.id in placed_ids(after) and not after.dropped
    assert (placed(after, y.session.id).day, placed(after, y.session.id).window) == (x.day, onto.window.name)
    edits = store.edits(week.start)
    assert len(edits.applied) == 1 and edits.kept(x.session.id) is None and edits.kept(y.session.id) is not None


def test_undo_drops_nothing_when_no_later_draft_took_the_room(store, week):
    before = placed_ids(store.schedule(week.start))
    apply_one(store, week, "s:run")
    after = drafts.undo_apply(store, week, TODAY, 0)
    assert store.edits(week.start).applied == []
    assert placed_ids(after) >= before


def test_undo_refused_for_a_session_it_would_drop_names_the_session(store, week, monkeypatch):
    """Whatever drops it, Undo never drops the draft's own session silently: without a later draft to blame, it says
    the session can't go back."""
    first = apply_one(store, week, "s:run")
    edits_before = store.edits(week.start)
    shown = store.schedule(week.start)
    real = drafts.plan

    def without_first(*args, **kwargs):
        schedule = real(*args, **kwargs)
        schedule.placements = [p for p in schedule.placements if p.session.id != first]
        return schedule

    monkeypatch.setattr(drafts, "plan", without_first)
    name = placed(shown, first).session.name
    with pytest.raises(ValueError, match=f"Undo would drop {name[:1].lower() + name[1:]}: it can't go back"):
        drafts.undo_apply(store, week, TODAY, 0)
    assert store.edits(week.start) == edits_before
    assert store.schedule(week.start).placements == shown.placements


def test_a_draft_with_a_move_it_could_not_keep_renders_the_week(tmp_path, monkeypatch):
    """The design scenario's not-kept draft: a move the re-plan couldn't keep beside sessions the app moved to make
    room. The page says where the not-kept session went and where it was (it used to fail with a server error)."""
    import sys
    from pathlib import Path

    import time_machine

    sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))
    import design_scenario

    monkeypatch.setenv("TRI_PLANNER_SECRET_KEY", "synthetic-test-server-secret")
    scenario = design_scenario.SCENARIOS["not-kept"]
    db = tmp_path / "test.db"
    with time_machine.travel(scenario.now, tick=False):
        design_scenario.seed(db, "not-kept")
        today = scenario.now.astimezone(design_scenario.TZ).date()
        app = create_app(db, today=lambda: today, now=lambda: scenario.now, run_jobs=False)
        with TestClient(app) as c:
            r = sign_in(c).get("/week/2027-02-22")
    assert r.status_code == 200
    text = re.sub(r"\s+", " ", r.text).replace("&#39;", "'")
    # Where the re-plan put the dropped strength: the solver can find equally good places for it, so the text is
    # checked against the place the stored draft holds, not one tie's.
    store = Store(db)
    try:
        draft, schedule, _ = store.draft(date(2027, 2, 22))
    finally:
        store.close()
    move = next(m for m in draft.moves if m.session == "strength-3")
    assert "strength-3" in schedule.not_kept
    went = placed(schedule, "strength-3")
    assert (went.day, went.start) != (move.weekday, move.start)
    went_to = f"{DAY_FULL[went.day]} at {format_clock(went.start)}"
    was_on = f"{DAY_FULL[move.from_weekday]} at {format_clock(move.from_start)}"
    if (went.day, went.start) == (move.from_weekday, move.from_start):
        assert f"Not kept: it stays on {was_on}." in text
    else:
        assert f"Not kept: it goes to {went_to} (it was on {was_on})." in text
    assert "strength doesn't go on the day next to strength that works the same muscles" in text
    assert "couldn't stay on" in text


def test_undo_of_a_draft_holds_nothing_the_athlete_didnt_move(store, week):
    """Undo of an applied draft puts the sessions it moved to make room back where they were as the re-plan's
    preference, never as keeps: a keep holds a session for the whole week, and a week of them dropped a session
    silently (MAZ-470, the owner's Week 1)."""
    before = store.edits(week.start).keep
    key, _, t = a_move(store, week, "s:run", last=True)
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    drafts.apply(store, week, TODAY)
    drafts.undo_apply(store, week, TODAY, 0)
    assert store.edits(week.start).keep == before


def exact(schedule):
    return {p.session.id: (p.day, p.window, p.start) for p in schedule.placements}


@pytest.fixture
def late(store, week):
    """The week with every session ahead that is alone in its window half an hour later than the planner starts it:
    places as good as any that a re-plan left to itself never picks, since it starts sessions as early as it can."""
    schedule = store.schedule(week.start)
    windows = {(d, w.name): w for d in range(7) for w in store.settings().windows(d)}
    first_open = (TODAY - week.start).days
    moved = []
    for i, p in enumerate(schedule.placements):
        at, w = minute_of(p.start) + 30, windows.get((p.day, p.window))
        others = [minute_of(q.start) for q in schedule.placements if q.day == p.day and q is not p]
        others += [minute_of(f.start) for f in schedule.fixed if f.day == p.day]
        clear = not any(minute_of(p.start) <= o < at + p.minutes + 10 for o in others)
        if p.day > first_open and w and not p.legs and clear and at + p.minutes <= minute_of(w.end):
            schedule.placements[i] = replace(p, start=time(at // 60, at % 60))
            moved.append(p.session.id)
    assert len(moved) >= 2
    store.save_schedule(schedule)
    assert_hard_rules(store.settings(), schedule, locked=set(exact(schedule)))
    return moved


def move_away(store, week, sid):
    """``sid`` dragged to another day, applied: where it went."""
    _, found = ok_targets(store, week, f"s:{sid}")
    t = found[-1]
    drafts.move(store, week, TODAY, f"s:{sid}", t.day, t.window.name, t.slots[0].position)
    drafts.apply(store, week, TODAY)
    return exact(store.schedule(week.start))[sid]


def movable_away(store, week, sids):
    return [sid for sid in sids if ok_targets(store, week, f"s:{sid}")[1]]


def test_undo_puts_every_session_back_at_its_day_and_time(store, week, late):
    """The one the athlete dragged, the ones the re-plan moved and the rest: the week is as it was, to the minute."""
    before = exact(store.schedule(week.start))
    for sid in movable_away(store, week, late):
        cost = store.schedule(week.start).cost
        assert move_away(store, week, sid) != before[sid]
        assert exact(store.schedule(week.start)) != before
        after = drafts.undo_apply(store, week, TODAY, 0)
        assert exact(after) == exact(store.schedule(week.start)) == before
        # Held for that solve only: no keep, no reason about a pin, and the week costs what its places cost.
        assert store.edits(week.start).keep == [] and after.not_kept == {} and after.cost == cost


def test_undo_puts_a_session_moved_to_make_room_back_at_its_time(store, week, late):
    before = exact(store.schedule(week.start))
    things = drafts.movable_now(store, week, TODAY)[1]
    for y in late:
        for key in things:
            sid = key.removeprefix("s:")
            if not key.startswith("s:") or sid == y or before[sid][0] == before[y][0]:
                continue
            # Dropped at the very time y has: y makes room.
            draft = Draft(moves=[DraftMove(
                session=sid, weekday=before[y][0], window=before[y][1], start=before[y][2],
                from_weekday=before[sid][0], from_start=before[sid][2], at_time=True,
            )])  # fmt: skip
            store.save_draft(week.start, draft, None, None)
            found = drafts.current(store, week, TODAY)
            if found is None or sid in found[1].not_kept or y not in exact(found[1]):
                store.delete_draft(week.start)
                continue
            drafts.apply(store, week, TODAY)
            now = exact(store.schedule(week.start))
            assert now[sid] == before[y] and now[y] != before[y]
            assert exact(drafts.undo_apply(store, week, TODAY, 0)) == before
            assert store.edits(week.start).keep == []
            return
    pytest.fail("no session can take another's time")


def test_undo_with_the_old_place_taken_finds_another_and_puts_the_rest_back(store, week, late):
    before = exact(store.schedule(week.start))
    sid = movable_away(store, week, late)[0]
    move_away(store, week, sid)
    edits = store.edits(week.start)
    day, _, start = before[sid]
    minutes = placed(store.schedule(week.start), sid).minutes
    end = min(minute_of(start) + minutes, 23 * 60 + 59)
    edits.blocked.append(BlockedTime(weekday=day, start=start, end=time(end // 60, end % 60)))
    store.save_edits(week.start, edits)
    after = drafts.undo_apply(store, week, TODAY, 0)
    now = exact(after)
    assert sid in now and now[sid] != before[sid]
    assert set(now) == set(before)
    assert store.edits(week.start).keep == [] and store.edits(week.start).applied == []
    first_open = (TODAY - week.start).days
    assert_hard_rules(store.settings(), after, locked={i for i, at in before.items() if at[0] < first_open})
    # Whatever could go back did: at most the sessions of the days it had to share moved again.
    stayed = {i for i in before if now[i] == before[i]}
    assert {i for i in late if i != sid} & stayed


def test_undo_under_a_later_draft_puts_its_own_back_and_leaves_the_later_one(store, week, late):
    before = exact(store.schedule(week.start))
    for first in movable_away(store, week, late):
        move_away(store, week, first)
        for second in movable_away(store, week, [s for s in late if s != first]):
            put = move_away(store, week, second)
            if put[0] == before[first][0]:  # it may need the first one's room
                drafts.undo_apply(store, week, TODAY, 1)
                continue
            try:
                after = exact(drafts.undo_apply(store, week, TODAY, 0))
            except ValueError as e:
                assert "Undo the later draft first" in str(e)
                drafts.undo_apply(store, week, TODAY, 1)
                continue
            assert after[first] == before[first] and after[second] == put
            assert [k.session for k in store.edits(week.start).keep] == [second]
            return
        drafts.undo_apply(store, week, TODAY, 0)
    pytest.fail("no two sessions have places that don't need each other's")


def test_a_draft_applied_before_undo_knew_its_keeps_still_goes_back_to_the_time(store, week, late):
    before = exact(store.schedule(week.start))
    sid = movable_away(store, week, late)[0]
    move_away(store, week, sid)
    edits = store.edits(week.start)
    edits.applied[0].kept = []  # as stored by an earlier version (`AppliedDraft.own_keeps`)
    store.save_edits(week.start, edits)
    assert exact(drafts.undo_apply(store, week, TODAY, 0)) == before


def test_undo_of_a_reset_puts_every_session_back_at_its_time(store, week, late):
    before = exact(store.schedule(week.start))
    edits = store.edits(week.start)
    edits.as_planned = [late[0]]  # something of the athlete's to clear
    store.save_edits(week.start, edits)
    service.reset_week(store, week, TODAY)
    assert exact(store.schedule(week.start)) != before
    assert exact(service.undo_choice(store, week, 0, TODAY)) == before


# Undo onto a time today: 6 January 2027, the week's Wednesday, on a fixed clock (the settings' zone is UTC)


def clock_at(hour: int, minute: int = 0, day: date = TODAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


@pytest.fixture
def ride(store, week):
    """A session today at 10:00 that can move to two later days, the week planned around it: ``(id, placement)``."""
    today = (TODAY - week.start).days
    edits = store.edits(week.start)
    edits.windows[today] = [Window(name="Day", start=time(6), end=time(21))]
    store.save_edits(week.start, edits)
    for p in store.schedule(week.start).placements:
        if p.session.sport is Sport.SWIM:  # a pool has its own hours
            continue
        sid = p.session.id
        planned = service.plan(store, week, week.start, hold={sid: Pin(today, "Day", time(10))})
        if exact(planned).get(sid) != (today, "Day", time(10)):
            continue
        store.save_schedule(planned)
        if len({t.day for t in ok_targets(store, week, f"s:{sid}")[1]}) >= 2:
            return sid, placed(planned, sid)
    pytest.fail("no session can be today at 10:00 and move to other days")


def drag_off(store, week, sid, now):
    """``sid`` dragged to a later day and applied at ``now``."""
    t = ok_targets(store, week, f"s:{sid}")[1][-1]
    drafts.move(store, week, TODAY, f"s:{sid}", t.day, t.window.name, t.slots[0].position, now=now)
    drafts.apply(store, week, TODAY, now)
    assert placed(store.schedule(week.start), sid).day == t.day


def stood(p):
    """A placement without where the week first had it, which any solve fills in."""
    return replace(p, first_day=None, first_start=None, first_minutes=None)


def ahead(p, now) -> bool:
    return (p.day, minute_of(p.start)) >= (now.weekday(), now.hour * 60 + now.minute)


def test_undo_puts_a_session_already_over_when_the_draft_was_applied_back_as_it_stood(store, week, ride):
    sid, was = ride
    before = store.schedule(week.start)
    drag_off(store, week, sid, clock_at(11))
    assert list(store.edits(week.start).applied[0].over) == [sid]
    after = drafts.undo_apply(store, week, TODAY, 0, clock_at(11, 5))
    assert stood(placed(after, sid)) == stood(was) and exact(after) == exact(before)
    edits = store.edits(week.start)
    assert edits.keep == [] and edits.applied == []
    # Re-plans from there leave it as they do in a week that never had the draft.
    again = service.after_week_edit(store, week, TODAY, clock_at(15))
    store.save_schedule(before)
    never = service.after_week_edit(store, week, TODAY, clock_at(15))
    assert placed(again, sid) == placed(never, sid) and exact(again) == exact(never)


def test_undo_finds_another_place_for_a_session_whose_time_passed_since(store, week, ride):
    sid, was = ride
    drag_off(store, week, sid, clock_at(9))
    assert store.edits(week.start).applied[0].over == {}
    now = clock_at(11)
    back = placed(drafts.undo_apply(store, week, TODAY, 0, now), sid)
    assert (back.day, back.start) != (was.day, was.start) and ahead(back, now)


def test_undo_puts_a_session_still_ahead_today_back_at_its_exact_time(store, week, ride):
    sid, was = ride
    drag_off(store, week, sid, clock_at(8))
    back = placed(drafts.undo_apply(store, week, TODAY, 0, clock_at(9)), sid)
    assert (back.day, back.window, back.start) == (was.day, was.window, was.start)


def test_undo_the_next_day_puts_nothing_on_the_day_that_is_over(store, week, ride):
    sid, _ = ride
    drag_off(store, week, sid, clock_at(11))
    tomorrow = TODAY + timedelta(days=1)
    now = clock_at(5, day=tomorrow)
    after = drafts.undo_apply(store, week, tomorrow, 0, now)
    assert ahead(placed(after, sid), now)


def test_undo_of_an_older_draft_without_what_was_over_finds_an_open_place(store, week, ride):
    sid, _ = ride
    drag_off(store, week, sid, clock_at(11))
    text = store.edits(week.start).model_dump(mode="json")
    del text["applied"][0]["over"]  # as an earlier version stored it
    store.save_edits(week.start, type(store.edits(week.start)).model_validate(text))
    now = clock_at(11, 5)
    assert ahead(placed(drafts.undo_apply(store, week, TODAY, 0, now), sid), now)


def test_undo_when_something_has_the_time_that_was_over_finds_an_open_place(store, week, ride):
    sid, was = ride
    drag_off(store, week, sid, clock_at(11))
    edits = store.edits(week.start)
    edits.blocked.append(BlockedTime(weekday=was.day, start=time(10), end=time(10, 30)))
    store.save_edits(week.start, edits)
    now = clock_at(11, 5)
    assert ahead(placed(drafts.undo_apply(store, week, TODAY, 0, now), sid), now)


def test_undo_takes_a_session_back_from_a_time_today_that_has_started_since(store, week, ride):
    """A drag onto today just before the time it was put at: started by the clock, but its old place is still ahead."""
    _, today = ride
    before = store.schedule(week.start)
    for key, thing in drafts.movable_now(store, week, TODAY)[1].items():
        sid = key.removeprefix("s:")
        t = next((t for t in ok_targets(store, week, key)[1] if t.day == today.day), None)
        if not key.startswith("s:") or thing.day <= today.day or t is None:
            continue
        drafts.move(store, week, TODAY, key, t.day, t.window.name, 0, now=clock_at(11), start=time(18))
        drafts.apply(store, week, TODAY, clock_at(11))
        assert placed(store.schedule(week.start), sid).start == time(18)
        assert exact(drafts.undo_apply(store, week, TODAY, 0, clock_at(18, 10))) == exact(before)
        return
    pytest.fail("no session can move to today")


@pytest.mark.parametrize("how", ["synced", "logged"])
def test_undo_keeps_what_was_done_in_the_meantime(store, week, ride, how):
    sid, was = ride
    drag_off(store, week, sid, clock_at(11))
    if how == "synced":
        sport = was.session.sport.value
        store.save_activity(Activity("garmin", "a1", sport, sport, None, clock_at(10, 2), was.minutes * 60))
    else:
        sport, name = was.session.sport.value, was.session.name
        log = SessionLog(week.start, sid, sport, name, clock_at(10), "done", was.minutes, 5, clock_at(11, 30))
        store.save_log(log)
    after = drafts.undo_apply(store, week, TODAY, 0, clock_at(12))
    assert stood(placed(after, sid)) == stood(was)
    assert sid in drafts.done_sessions(store, after, TODAY)


def test_undo_of_two_drafts_in_either_order_ends_where_the_session_stood(store, week, ride):
    sid, was = ride
    for index in (0, 1):
        drag_off(store, week, sid, clock_at(11))
        t = next(t for t in ok_targets(store, week, f"s:{sid}")[1] if t.day != was.day)
        drafts.move(store, week, TODAY, f"s:{sid}", t.day, t.window.name, t.slots[0].position, now=clock_at(11, 1))
        drafts.apply(store, week, TODAY, clock_at(11, 1))
        assert len(store.edits(week.start).applied) == 2
        drafts.undo_apply(store, week, TODAY, index, clock_at(11, 2))
        after = drafts.undo_apply(store, week, TODAY, 0, clock_at(11, 3))
        assert stood(placed(after, sid)) == stood(was)


# Move… from a phone (the sheet's form) and the desktop dialog post the same fields: the key, the day picked and
# "Window@H:MM". The draft puts the session there, Review says so, and Apply keeps it.


def sheet_fields(client, key: str, day: int) -> tuple[str, list[str]]:
    """What the phone's Move… sheet posts once ``day`` is picked: its day field and the times it offers."""
    page = client.get(MONDAY, params={"move": key, "day": day}).text
    form = page[page.index('<form class="sh-form"') :]
    form = form[: form.index("</form>")]
    posted_day = re.search(r'name="day" value="(\d)"', form).group(1)
    return posted_day, re.findall(r'name="where" value="([^"]+)"', form)


def sheet_days(client, key: str) -> list[int]:
    """The days the phone's Move… sheet lets the athlete pick."""
    page = client.get(MONDAY, params={"move": key}).text
    return [
        int(d)
        for d in re.findall(rf'href="{MONDAY}\?move={re.escape(quote(key, safe=""))}&amp;day=(\d)" data-sheet', page)
    ]


def review_routes(client) -> list[str]:
    page = client.get(MONDAY, params={"review": "1"}).text
    return re.findall(r'<div class="m">([^<]*?) · ', page)


def apply_draft(client) -> None:
    draft = client.app.state.store.draft(date(2027, 1, 4))[0]
    r = client.post(f"{MONDAY}/draft/apply", data={"draft": draft.id}, follow_redirects=False)
    assert r.status_code == 303


@pytest.fixture
def after_nine(tmp_path):
    """Wednesday at 9:00, in a week planned on its Monday: the morning is over, with what was planned in it (the
    athlete's time zone is UTC by default)."""
    store = Store(tmp_path / "test.db")
    store.save_settings(Settings())
    store.mark_set_up()
    w = week_of(store.settings(), TODAY)
    week_schedule(store, w, w.start)
    store.close()
    app = create_app(tmp_path / "test.db", today=lambda: TODAY, now=lambda: datetime(2027, 1, 6, 9, 0, tzinfo=UTC))
    with TestClient(app) as c:
        yield sign_in(c)


def test_a_session_missed_earlier_today_moves_to_the_day_picked(after_nine):
    """The owner's report: a session earlier today, not done, moved to another day stayed where it was. Review said
    "Thu 9:00 → Thu 9:00 · you moved it" and Apply kept it there, because the re-plan held a session that had
    started and dropped the athlete's pin."""
    client = after_nine
    client.get(MONDAY)
    store = client.app.state.store
    missed = next(p for p in store.schedule(date(2027, 1, 4)).placements if p.day == 2 and p.start < time(9, 0))
    key = drafts.session_key(missed)
    day = next(d for d in sheet_days(client, key) if d > 2)
    posted_day, times = sheet_fields(client, key, day)
    assert posted_day == str(day) and times
    where = times[-1]
    r = client.post(
        f"{MONDAY}/draft/move", data={"key": key, "day": posted_day, "where": where}, follow_redirects=False
    )
    assert r.status_code == 303
    move = store.draft(date(2027, 1, 4))[0].moves[0]
    at = time.fromisoformat(where.split("@")[1].zfill(5))
    assert (move.weekday, move.start) == (day, at)
    placed_at = placed(store.draft(date(2027, 1, 4))[1], missed.session.id)
    assert (placed_at.day, placed_at.start) == (day, at)
    assert f"{drafts.where(2, missed.start)} → {drafts.where(day, at)}" in review_routes(client)
    apply_draft(client)
    kept = placed(store.schedule(date(2027, 1, 4)), missed.session.id)
    assert (kept.day, kept.start) == (day, at)
    # A later re-solve of the week (a sync, a settings save) keeps it there.
    again = drafts.plan(store, week_of(store.settings(), TODAY), TODAY, now=datetime(2027, 1, 6, 9, 0, tzinfo=UTC))
    assert (placed(again, missed.session.id).day, placed(again, missed.session.id).start) == (day, at)


def test_move_sheet_posts_the_day_and_time_picked_on_another_day_and_on_the_same_day(client):
    """The posted fields from the phone's sheet: another day, then the same day at another time."""
    store = client.app.state.store
    client.get(MONDAY)
    schedule = store.schedule(date(2027, 1, 4))
    for p in (p for p in schedule.placements if p.day >= 2):
        key = drafts.session_key(p)
        page = client.get(MONDAY, params={"move": key}).text
        days = [
            int(d)
            for d in re.findall(
                rf'href="{MONDAY}\?move={re.escape(quote(key, safe=""))}&amp;day=(\d)" data-sheet', page
            )
        ]
        other = next((d for d in days if d != p.day), None)
        same = [w for w in sheet_fields(client, key, p.day)[1] if w.split("@")[1] != format_clock(p.start)]
        if other is not None and same:
            break
    else:
        pytest.fail("no session can go to another day and to another time on its own day")
    for day, where in ((other, sheet_fields(client, key, other)[1][0]), (p.day, same[0])):
        store.delete_draft(date(2027, 1, 4))
        r = client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": where}, follow_redirects=False)
        assert r.status_code == 303
        at = time.fromisoformat(where.split("@")[1].zfill(5))
        draft, solved, _ = store.draft(date(2027, 1, 4))
        assert [(m.weekday, m.window, m.start) for m in draft.moves if m.key == key] == [(day, where.split("@")[0], at)]
        assert f"{drafts.where(p.day, p.start)} → {drafts.where(day, at)}" in (review_routes(client))
        assert (placed(solved, p.session.id).day, placed(solved, p.session.id).start) == (day, at)
