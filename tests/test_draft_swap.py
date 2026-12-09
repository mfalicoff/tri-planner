"""Draft weeks: swapping the weekend's long sessions, drops where a session already is, the applied row, and a draft
that outlives its week. Synthetic data on the default season."""

import re
from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner import draft as drafts
from tri_planner.app import create_app
from tri_planner.plan import Sport, season
from tri_planner.service import week_schedule
from tri_planner.settings import Settings
from tri_planner.store import Store

# Week 17 of the default season: the long run on Saturday, the brick on Sunday, both in the morning.
MONDAY = date(2027, 3, 29)
TODAY = MONDAY


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "swap.db")
    s.save_settings(Settings())
    s.mark_set_up()
    yield s
    s.close()


@pytest.fixture
def week(store):
    w = next(w for w in season(store.settings()) if w.start == MONDAY)
    week_schedule(store, w, TODAY)
    return w


def placed(schedule, sid):
    return next(p for p in schedule.placements if p.session.id == sid)


def weekend(store, week):
    schedule = store.schedule(week.start)
    brick = next(p for p in schedule.placements if p.session.sport is Sport.BRICK)
    run = next(p for p in schedule.placements if p.session.long and p.session.sport is Sport.RUN)
    assert {brick.day, run.day} == {5, 6}, "the scenario: the long run and the brick on the weekend"
    return brick, run


def test_the_brick_dropped_on_the_long_runs_day_offers_a_swap(store, week):
    brick, run = weekend(store, week)
    _, found = drafts.target_list(store, week, TODAY, f"s:{brick.session.id}")
    there = [t for t in found if t.day == run.day and t.ok]
    assert there, "the long run's day takes the brick as a swap"
    t = there[0]
    assert t.swap is not None and t.swap.placement.session.id == run.session.id
    assert t.swap.day == brick.day and t.swap.window == brick.window
    assert t.swap.short == "Swap with the long run"
    goes = "Sunday" if brick.day == 6 else "Saturday"
    assert t.swap.text.startswith(f"Swaps with the long run, which goes to {goes}")


def test_a_swap_moves_both_into_the_draft_and_the_rules_hold(store, week):
    brick, run = weekend(store, week)
    _, found = drafts.target_list(store, week, TODAY, f"s:{brick.session.id}")
    t = next(t for t in found if t.day == run.day and t.ok and t.window.name == run.window)
    schedule = drafts.move(store, week, TODAY, f"s:{brick.session.id}", t.day, t.window.name, t.slots[0].position)
    assert placed(schedule, brick.session.id).day == run.day
    assert placed(schedule, run.session.id).day == brick.day
    assert not schedule.not_kept
    assert_hard_rules(store.settings(), schedule)
    draft, _ = drafts.current(store, week, TODAY)
    assert {(m.session, m.swap) for m in draft.moves} == {
        (brick.session.id, run.session.id),
        (run.session.id, brick.session.id),
    }
    view = drafts.view(store.settings(), week, store.schedule(week.start), draft, schedule)
    notes = {r["name"]: r["note"] for r in view["rows"] if r["kind"] == "by-you"}
    assert notes[brick.session.name] == "You swapped it with the long run."
    assert notes[run.session.name] == f"You swapped it with the {drafts.lower_first(brick.session.name)}."
    assert view["marks"][brick.session.id]["label"] == "Swapped"
    # Undo of either half undoes the swap.
    drafts.undo_move(store, week, TODAY, 1)
    draft, schedule = drafts.current(store, week, TODAY)
    assert draft.moves == []
    assert placed(schedule, brick.session.id).day == brick.day


def test_the_long_run_dropped_on_the_bricks_day_swaps_too(store, week):
    brick, run = weekend(store, week)
    _, found = drafts.target_list(store, week, TODAY, f"s:{run.session.id}")
    t = next(t for t in found if t.day == brick.day and t.ok)
    assert t.swap is not None and t.swap.placement.session.id == brick.session.id


def test_the_swap_is_offered_in_move_and_while_dragging(store, week, tmp_path):
    app = create_app(store.path, today=lambda: TODAY)
    with TestClient(app) as c:
        sign_in(c)
        brick, run = weekend(Store(store.path), week)  # as the app solved it on starting
        page = f"/week/{MONDAY.isoformat()}"
        key = f"s:{brick.session.id}"
        r = c.get(page, params={"move": key, "day": run.day})
        assert r.status_code == 200
        panel = r.text[r.text.index('id="move"') :]
        day = "Sat" if run.day == 5 else "Sun"
        assert f"{day} · swap" in panel
        assert "Swaps with the long run, which goes to" in panel
        # The duration reads as on the card: hours and minutes.
        h, m = divmod(brick.minutes, 60)
        assert f"· {h} h {m:02d}" in panel if m else f"· {h} h" in panel
        assert "Swaps with the long run" in r.text[r.text.index('id="drag-data"') :]
        where = re.search(r'name="where" value="([^"]+)"', panel).group(1)
        r = c.post(f"{page}/draft/move", data={"key": key, "day": run.day, "where": where}, follow_redirects=False)
        assert r.status_code == 303
        assert "You swapped it with the long run." in c.get(page).text


def test_a_drop_where_the_session_already_is_does_nothing(store, week):
    brick, run = weekend(store, week)
    before = store.schedule(week.start)
    for p in (brick, run):
        _, found = drafts.target_list(store, week, TODAY, f"s:{p.session.id}")
        t = next(t for t in found if t.day == p.day and t.window.name == p.window)
        slot = next(s for s in t.slots if s.start == p.start)
        drafts.move(store, week, TODAY, f"s:{p.session.id}", p.day, p.window, slot.position)
    assert store.draft(week.start) is None, "no draft opens"
    assert store.schedule(week.start).placements == before.placements
    # In an open draft, a drop on its own slot leaves the draft as it was.
    other = next(p for p in before.placements if p.day >= 1 and p.session.sport is Sport.SWIM)
    _, found = drafts.target_list(store, week, TODAY, f"s:{other.session.id}")
    t = next(t for t in found if t.ok and t.swap is None and t.day != other.day)
    drafts.move(store, week, TODAY, f"s:{other.session.id}", t.day, t.window.name, t.slots[0].position)
    draft, schedule = drafts.current(store, week, TODAY)
    _, found = drafts.target_list(store, week, TODAY, f"s:{brick.session.id}")
    now = placed(schedule, brick.session.id)
    t = next(t for t in found if t.day == now.day and t.window.name == now.window)
    slot = next(s for s in t.slots if s.start == now.start)
    drafts.move(store, week, TODAY, f"s:{brick.session.id}", now.day, now.window, slot.position)
    again, _ = drafts.current(store, week, TODAY)
    assert again.moves == draft.moves


def test_a_session_moved_back_where_it_was_is_no_move(store, week):
    before = store.schedule(week.start)
    swim = next(p for p in before.placements if p.day >= 1 and p.session.sport is Sport.SWIM)
    key = f"s:{swim.session.id}"
    _, found = drafts.target_list(store, week, TODAY, key)
    t = next(t for t in found if t.ok and t.swap is None and t.day != swim.day)
    drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
    _, found = drafts.target_list(store, week, TODAY, key)
    home = next(t for t in found if t.day == swim.day and t.window.name == swim.window and t.ok)
    slot = next(s for s in home.slots if s.start == swim.start)
    drafts.move(store, week, TODAY, key, swim.day, swim.window, slot.position)
    draft, _ = drafts.current(store, week, TODAY)
    assert draft.moves == []


def test_the_applied_row_lists_only_what_changed(store, week):
    brick, run = weekend(store, week)
    before = store.schedule(week.start)
    swim = next(p for p in before.placements if p.day >= 1 and p.session.sport is Sport.SWIM)
    _, found = drafts.target_list(store, week, TODAY, f"s:{swim.session.id}")
    t = next(t for t in found if t.ok and t.swap is None and t.day != swim.day)
    drafts.move(store, week, TODAY, f"s:{swim.session.id}", t.day, t.window.name, t.slots[0].position)
    # As drafts written before a drop on its own slot did nothing: the brick "moved" where it was, and a move the
    # draft couldn't keep, the long run next to it (a day holds one long session).
    draft, _ = drafts.current(store, week, TODAY)
    draft.moves.append(
        drafts.DraftMove(
            session=brick.session.id,
            weekday=brick.day,
            window=brick.window,
            start=brick.start,
            from_weekday=brick.day,
            from_start=brick.start,
        )
    )
    draft.moves.append(
        drafts.DraftMove(
            session=run.session.id,
            weekday=brick.day,
            window="Evening",
            start=brick.start.replace(hour=16),
            from_weekday=run.day,
            from_start=run.start,
        )
    )
    schedule = drafts._save(store, week, draft, TODAY)
    assert run.session.id in schedule.not_kept
    drafts.apply(store, week, TODAY)
    edits = store.edits(week.start)
    record = edits.applied[0]
    assert [m.session for m in record.moves] == [swim.session.id]
    rows = drafts.applied_rows(store.settings(), edits, store.schedule(week.start))
    assert "long run" not in rows[0]["what"] and "brick" not in rows[0]["what"]
    now = placed(store.schedule(week.start), swim.session.id)
    assert rows[0]["what"].startswith(f"You applied a draft: {swim.session.name[:1].lower()}")
    assert drafts.where(now.day, now.start) in rows[0]["what"]


def test_a_draft_ends_with_its_week(store, week):
    swim = next(p for p in store.schedule(week.start).placements if p.day >= 1 and p.session.sport is Sport.SWIM)
    _, found = drafts.target_list(store, week, TODAY, f"s:{swim.session.id}")
    t = next(t for t in found if t.ok and t.swap is None and t.day != swim.day)
    drafts.move(store, week, TODAY, f"s:{swim.session.id}", t.day, t.window.name, t.slots[0].position)
    assert drafts.current(store, week, TODAY + timedelta(days=6)) is not None, "still open on Sunday"
    next_monday = TODAY + timedelta(days=7)
    assert drafts.current(store, week, next_monday) is None
    assert store.draft(week.start) is None, "deleted, not applied"
    assert store.edits(week.start).applied == []
    with pytest.raises(ValueError):
        drafts.apply(store, week, next_monday)


def test_a_finished_week_shows_no_draft_on_its_page(store, week, tmp_path):
    swim = next(p for p in store.schedule(week.start).placements if p.day >= 1 and p.session.sport is Sport.SWIM)
    _, found = drafts.target_list(store, week, TODAY, f"s:{swim.session.id}")
    t = next(t for t in found if t.ok and t.swap is None and t.day != swim.day)
    drafts.move(store, week, TODAY, f"s:{swim.session.id}", t.day, t.window.name, t.slots[0].position)
    app = create_app(store.path, today=lambda: TODAY + timedelta(days=8))
    with TestClient(app) as c:
        sign_in(c)
        r = c.get(f"/week/{MONDAY.isoformat()}")
        assert r.status_code == 200
        assert "Apply draft" not in r.text and "re-planned around your move" not in r.text
        assert c.post(f"/week/{MONDAY.isoformat()}/draft/apply", follow_redirects=False).status_code == 400


def test_a_second_long_session_is_refused_up_front_when_the_other_cant_move():
    from tri_planner.planner import plan_week

    settings = Settings()
    for w in season(settings):
        schedule = plan_week(settings, w)
        ride = next((p for p in schedule.placements if p.session.long and p.session.sport is Sport.BIKE), None)
        run = next((p for p in schedule.placements if p.session.long and p.session.sport is Sport.RUN), None)
        if ride and run and ride.day != run.day:
            break
    # Nothing else on the long ride's day that a run would clash with: only the long-session rule is in play.
    keep = [p for p in schedule.placements if p.day != ride.day or p is ride or p.session.sport is Sport.SWIM]
    schedule = replace(schedule, placements=keep)
    thing = drafts.Movable(f"s:{run.session.id}", run.session.name, run.day, run.start, run.minutes, run)
    windows = settings.routine.week()
    gap = settings.changeover_minutes
    # The long ride can move: the long run's drop on its day is a swap.
    found = drafts.targets(settings, schedule, windows, thing, 0, gap, held=drafts.Holds())
    assert any(t.ok and t.swap and t.swap.placement is ride for t in found if t.day == ride.day)
    # Done (or otherwise fixed): no swap, and the day says why straight away, not after the re-plan.
    held = drafts.Holds({ride.session.id}, set(), {ride.session.id})
    found = drafts.targets(settings, schedule, windows, thing, 0, gap, held=held)
    there = [t for t in found if t.day == ride.day]
    assert there and all(not t.ok and "a day holds one long session" in t.long_reason for t in there)
