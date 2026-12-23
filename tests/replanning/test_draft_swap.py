"""Draft weeks: swapping the weekend's long sessions, drops where a session already is, the applied row, and a draft
that outlives its week. Synthetic data on the default season."""

import re
from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import DAY_NAMES, Settings, parse_clock
from tri_planner.planning.plan import season
from tri_planner.planning.sessions import Sport
from tri_planner.replanning import draft as drafts
from tri_planner.replanning.service import week_schedule
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app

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
def week(store, one_worker):
    # The scenario is one of the equally good weeks: the solver returns it every run. In others the weekend's
    # mornings hold more sessions, and the brick and the long run can't swap.
    one_worker(0)
    w = next(w for w in season(store.settings()) if w.start == MONDAY)
    week_schedule(store, w, TODAY)
    return w


def placed(schedule, sid):
    return next(p for p in schedule.placements if p.session.id == sid)


def spot(p):
    return p.day, p.window, p.start


def plain_move(store, week, schedule=None):
    """A session on an open day with a place on another day that isn't a swap, and that place."""
    schedule = schedule or store.schedule(week.start)
    for p in schedule.placements:
        if p.day < 1 or p.session.long or p.legs:
            continue
        _, found = drafts.target_list(store, week, TODAY, f"s:{p.session.id}")
        t = next((t for t in found if t.ok and t.swap is None and t.day != p.day), None)
        if t is not None:
            return p, t
    raise AssertionError("no session with a plain move")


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
    t = next(t for t in found if t.day == run.day and t.ok)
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
        # The week as the app solved it on starting: a session with a swap on another day.
        here = Store(store.path)
        found = None
        for key in drafts.movable_now(here, week, TODAY)[1]:
            if key.startswith("s:"):
                thing, targets = drafts.target_list(here, week, TODAY, key)
                t = next((t for t in targets if t.ok and t.swap is not None), None)
                if t is not None:
                    found = (key, thing, t)
                    break
        assert found, "a session with a swap"
        key, thing, t = found
        page = f"/week/{MONDAY.isoformat()}"
        r = c.get(page, params={"move": key, "day": t.day})
        assert r.status_code == 200
        panel = r.text[r.text.index('id="move"') :]
        assert f"{DAY_NAMES[t.day]} · swap" in panel
        assert t.swap.text in panel
        # The duration reads as on the card: hours and minutes past two hours.
        assert f"· {thing.minutes} min" in panel if thing.minutes < 120 else " h" in panel.split("·")[1]
        assert t.swap.text in r.text[r.text.index('id="drag-data"') :]
        where = re.search(r'name="where" value="([^"]+)"', panel).group(1)
        r = c.post(f"{page}/draft/move", data={"key": key, "day": t.day, "where": where}, follow_redirects=False)
        assert r.status_code == 303
        assert f"You swapped it with {drafts.named(t.swap.placement.session)}." in c.get(page).text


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
    other, t = plain_move(store, week, before)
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
    for swim in [p for p in before.placements if p.day >= 1 and not p.session.long and not p.legs]:
        key = f"s:{swim.session.id}"
        _, found = drafts.target_list(store, week, TODAY, key)
        t = next((t for t in found if t.ok and t.swap is None and t.day != swim.day), None)
        if t is None:
            continue
        drafts.move(store, week, TODAY, key, t.day, t.window.name, t.slots[0].position)
        _, found = drafts.target_list(store, week, TODAY, key)
        home = next((t for t in found if t.day == swim.day and t.window.name == swim.window), None)
        if home is None or not home.ok or home.swap is not None:
            drafts.discard(store, week)  # the re-plan filled its place: try another
            continue
        # Back on its day and window, with as many of the week's sessions before it there as before.
        ahead = [
            p
            for p in before.placements
            if p.day == swim.day and p.window == swim.window and p is not swim and p.start < swim.start
        ]
        drafts.move(store, week, TODAY, key, swim.day, swim.window, len(ahead))
        draft, _ = drafts.current(store, week, TODAY)
        assert draft.moves == []
        return
    raise AssertionError("no session could go and come back")


def test_the_applied_row_lists_only_what_changed(store, week):
    brick, run = weekend(store, week)
    before = store.schedule(week.start)
    swim, t = plain_move(store, week, before)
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
    after = store.schedule(week.start)
    edits = store.edits(week.start)
    record = edits.applied[0]
    # The rule, not one tie's outcome: the row lists the moves whose session ended somewhere else, in the draft's
    # order. The brick's pin to its own slot is soft, so the solver may keep it there or, on a tie, move it; the
    # long run's move wasn't kept, so it is never listed.
    moved = [
        m.session
        for m in draft.moves
        if m.session not in after.not_kept and spot(placed(after, m.session)) != spot(placed(before, m.session))
    ]
    assert moved[0] == swim.session.id and run.session.id not in moved
    assert [m.session for m in record.moves] == moved
    rows = drafts.applied_rows(store.settings(), edits, after)
    assert "long run" not in rows[0]["what"]
    assert (drafts.lower_first(brick.session.name) in rows[0]["what"]) == (brick.session.id in moved)
    now = placed(after, swim.session.id)
    assert rows[0]["what"].startswith(f"You applied a draft: {swim.session.name[:1].lower()}")
    assert drafts.where(now.day, now.start) in rows[0]["what"]


def test_a_draft_ends_with_its_week(store, week):
    swim, t = plain_move(store, week)
    drafts.move(store, week, TODAY, f"s:{swim.session.id}", t.day, t.window.name, t.slots[0].position)
    assert drafts.current(store, week, TODAY + timedelta(days=6)) is not None, "still open on Sunday"
    next_monday = TODAY + timedelta(days=7)
    assert drafts.current(store, week, next_monday) is None
    assert store.draft(week.start) is None, "deleted, not applied"
    assert store.edits(week.start).applied == []
    with pytest.raises(ValueError):
        drafts.apply(store, week, next_monday)


def test_a_finished_week_shows_no_draft_on_its_page(store, week, tmp_path):
    swim, t = plain_move(store, week)
    drafts.move(store, week, TODAY, f"s:{swim.session.id}", t.day, t.window.name, t.slots[0].position)
    app = create_app(store.path, today=lambda: TODAY + timedelta(days=8))
    with TestClient(app) as c:
        sign_in(c)
        r = c.get(f"/week/{MONDAY.isoformat()}")
        assert r.status_code == 200
        assert "Apply draft" not in r.text and "re-planned around your move" not in r.text
        r = c.post(f"/week/{MONDAY.isoformat()}/draft/apply", follow_redirects=False)
        assert r.headers["location"] == f"/week/{MONDAY.isoformat()}?notice=over"


def test_a_second_long_session_is_refused_up_front_when_the_other_cant_move():
    from tri_planner.planning.planner import plan_week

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


def test_the_long_run_is_never_offered_a_swap_that_puts_it_the_day_before_the_rehearsal_brick():
    from tri_planner.planning.planner import plan_week

    settings = Settings()
    for w in season(settings):
        schedule = plan_week(settings, w)
        brick = next((p for p in schedule.placements if p.session.rehearsal), None)
        run = next((p for p in schedule.placements if p.session.long and p.session.sport is Sport.RUN), None)
        if brick and run and run.day == brick.day + 1:
            break
    else:
        pytest.skip("no Peak week with the long run the day after the rehearsal brick")
    thing = drafts.Movable(f"s:{run.session.id}", run.session.name, run.day, run.start, run.minutes, run)
    found = drafts.targets(
        settings, schedule, settings.routine.week(), thing, 0, settings.changeover_minutes, held=drafts.Holds()
    )
    # The swap would put the long run the day before the rehearsal: refused, and the target says so.
    on_brick_day = [t for t in found if t.day == brick.day]
    assert on_brick_day and all(not t.ok and t.swap is None for t in on_brick_day)
    assert all("nothing hard or long goes the day before the rehearsal" in t.long_reason for t in on_brick_day)
    # The rule itself, both ways round.
    assert "the race rehearsal brick is the next day" in drafts.rule_across_days(
        run.session, brick.day - 1, [brick], [], None
    )
    later = replace(run, day=brick.day - 1)
    assert "goes on fresh legs" in drafts.rule_across_days(brick.session, brick.day, [later], [], None)


def _test_weekend():
    """Week 1 of an athlete whose pool opens only in the afternoon at weekends and whose gym closes at 14:00: the swim
    test on Saturday evening, the run test on Sunday morning, leg strength after it on Sunday morning, kept there."""
    from test_hard_activity_day import athlete

    from tri_planner.planning.planner import plan_week

    settings = athlete()
    w = next(w for w in season(settings) if w.start == date(2026, 12, 14))
    schedule = plan_week(settings, w)

    def find(pred):
        return next(p for p in schedule.placements if pred(p.session))

    swim = find(lambda s: s.test and s.sport is Sport.SWIM)
    run = find(lambda s: s.test and s.sport is Sport.RUN)
    legs = find(lambda s: s.sport is Sport.STRENGTH and s.legs)
    at = {
        swim.session.id: replace(swim, day=5, window="Evening", start=parse_clock("17:15"), indoor=True),
        run.session.id: replace(run, day=6, window="Morning", start=parse_clock("7:45"), indoor=False),
        legs.session.id: replace(legs, day=6, window="Morning", start=parse_clock("9:15"), indoor=True),
    }
    # The rest of the week is over (Saturday is today).
    rest = [replace(p, day=min(p.day, 4)) for p in schedule.placements if p.session.id not in at]
    schedule = replace(schedule, placements=rest + list(at.values()))
    held = drafts.Holds({*at, *(p.session.id for p in rest)}, set(), {p.session.id for p in rest})
    return settings, schedule, held, at[swim.session.id], at[run.session.id], at[legs.session.id]


def _targets(settings, schedule, held, p):
    thing = drafts.Movable(f"s:{p.session.id}", p.session.name, p.day, p.start, p.minutes, p)
    windows = settings.routine.week()
    return drafts.targets(settings, schedule, windows, thing, 5, settings.changeover_minutes, held=held)


def test_a_test_dropped_after_leg_strength_that_stays_is_refused_with_the_rule():
    settings, schedule, held, swim, run, legs = _test_weekend()
    # Sunday's pool opens after the gym closes: the swim test would come after the leg strength kept there.
    sunday = [t for t in _targets(settings, schedule, held, swim) if t.day == 6 and t.window.name == "Evening"]
    assert sunday and not sunday[0].ok and sunday[0].swap is None
    assert sunday[0].long_reason == (
        f"{legs.session.name} is earlier on Sunday and stays there, and a swim test goes before leg strength the"
        " same day"
    )
    # The run test to Saturday: no swap with the swim test, and the reason says why.
    saturday = [t for t in _targets(settings, schedule, held, run) if t.day == 5 and t.window.name == "Evening"]
    assert saturday and not saturday[0].ok
    assert "a swap with the swim test" in saturday[0].long_reason
    assert "a swim test goes before leg strength the same day" in saturday[0].long_reason
    # Leg strength the re-plan can move: the swap is offered, the order left to the re-plan.
    loose = drafts.Holds(held.sessions - {legs.session.id}, set(), held.done)
    sunday = [t for t in _targets(settings, schedule, loose, swim) if t.day == 6 and t.window.name == "Evening"]
    assert sunday[0].ok and sunday[0].swap is not None and sunday[0].swap.placement is run


def test_the_order_rule_both_ways_round():
    settings, schedule, held, swim, run, legs = _test_weekend()
    on = schedule.placements
    assert drafts.order_refusal(swim.session, 6, 16 * 60 + 30, on, held.sessions) is not None
    assert drafts.order_refusal(swim.session, 6, 8 * 60, on, held.sessions) is None
    # Leg strength before a swim test that stays later the same day.
    kept_swim = [replace(swim, day=6, start=parse_clock("17:00")), *[p for p in on if p is not swim]]
    assert "is later on Sunday" in drafts.order_refusal(legs.session, 6, 9 * 60, kept_swim, held.sessions)
    # Not held: the re-plan orders it.
    assert drafts.order_refusal(swim.session, 6, 16 * 60 + 30, on, set()) is None
