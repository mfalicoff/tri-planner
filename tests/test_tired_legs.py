"""Tired legs and kept sessions (MAZ-474): leg strength or a leg-loading activity earlier the same day or the day
before a long session or a bike or run test is one soft rule, the athlete's call; a kept session pays its soft costs
and is asked about; the one-time clean-up of old keeps; Let the planner rearrange this week, with Undo; four hard days
in a row asks. Synthetic data only."""

from dataclasses import replace
from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from rules import assert_asks_the_athlete, assert_hard_rules
from signin import sign_in

from tri_planner import decisions
from tri_planner.app import create_app
from tri_planner.plan import Intensity, Session, Sport
from tri_planner.planner import AppliedDraft, Choice, DraftMove, Keep, WeekEdits
from tri_planner.planner_details import Explainer
from tri_planner.scheduler import FixedEvent, FixedKind, Pin, ScheduleRequest, solve
from tri_planner.service import replan_cleaned
from tri_planner.settings import ActivityIntensity, Settings, Window, parse_clock
from tri_planner.store import KEEPS_CLEANED_ONCE, Store

WEEK = date(2027, 7, 5)  # a Monday in summer: outdoor rides and bricks
SETTINGS = Settings(strength_sessions=0)


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    one_worker(0)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


WINDOWS = [[w("Morning", "6:00", "9:00"), w("Evening", "17:00", "21:00")] for _ in range(7)]
LEGS = Session("legs", Sport.STRENGTH, "Strength: lower body", 45, legs=True)
UPPER = Session("upper", Sport.STRENGTH, "Strength: upper body", 45)
BRICK = Session("brick", Sport.BRICK, "Brick", 85, Intensity.MODERATE, key=True, long=True)
LONG_RIDE = Session("long-ride", Sport.BIKE, "Long ride", 150, long=True, key=True)
RUN_TEST = Session("run-test", Sport.RUN, "Run test", 50, Intensity.HARD, test=True)


def pin(day: int, window: str, at: str, indoor: bool) -> Pin:
    return Pin(day, window, parse_clock(at), None, indoor, ())


def request(sessions, kept=None, fixed=()) -> ScheduleRequest:
    return ScheduleRequest(
        week_start=WEEK, sessions=list(sessions), windows=WINDOWS, kept=kept or {}, fixed=list(fixed), changeover=0
    )


def tired(settings, req, schedule):
    ex = Explainer.for_schedule(settings, req, schedule)
    assert ex.cost == schedule.cost  # Planner details' total is CP-SAT's objective
    return [t for t in ex.base.terms if t.rule == "tired_legs"]


def placed(schedule, sid):
    return next(p for p in schedule.placements if p.session.id == sid)


def test_leg_strength_the_same_day_or_the_day_before_a_long_session_costs_the_same():
    same = request(
        [LEGS, BRICK], kept={"legs": pin(4, "Morning", "6:00", True), "brick": pin(4, "Evening", "17:00", False)}
    )
    before = replace(same, kept={**same.kept, "legs": pin(3, "Morning", "6:00", True)})
    a, b = solve(SETTINGS, same), solve(SETTINGS, before)
    assert (placed(a, "legs").day, placed(b, "legs").day) == (4, 3)
    ta, tb = tired(SETTINGS, same, a), tired(SETTINGS, before, b)
    assert [t.cost for t in ta] == [t.cost for t in tb] == [SETTINGS.penalties.tired_legs]
    assert "earlier on Friday, before Brick" in ta[0].words
    assert "on Thursday, the day before Brick" in tb[0].words
    # Free to place them, the planner keeps them apart: no tired legs.
    free = request([LEGS, BRICK])
    assert not tired(SETTINGS, free, solve(SETTINGS, free))


def test_leg_strength_the_day_before_a_run_test_is_tired_legs_not_a_hard_rule():
    # (Leg strength on a test's own day stays a hard rule: strength on a test's day spares the test's muscles.)
    req = request(
        [LEGS, RUN_TEST], kept={"legs": pin(1, "Morning", "6:00", True), "run-test": pin(2, "Evening", "17:00", False)}
    )
    schedule = solve(SETTINGS, req)
    assert (placed(schedule, "legs").day, placed(schedule, "run-test").day) == (1, 2)
    [t] = tired(SETTINGS, req, schedule)
    assert t.cost == 12 and "on Tuesday, the day before Run test" in t.words
    assert_hard_rules(SETTINGS, schedule, windows=WINDOWS)


def test_a_leg_loading_activity_earlier_the_same_day_or_the_day_before_a_long_session_costs_the_same():
    game = FixedEvent(2, time(6), 90, FixedKind.ACTIVITY, "Climbing", ActivityIntensity.MODERATE, legs=True)
    same = request([LONG_RIDE], kept={"long-ride": pin(2, "Evening", "17:00", False)}, fixed=[game])
    before = replace(same, kept={"long-ride": pin(3, "Morning", "6:00", False)})
    ta = tired(SETTINGS, same, solve(SETTINGS, same))
    tb = tired(SETTINGS, before, solve(SETTINGS, before))
    assert [t.cost for t in ta] == [t.cost for t in tb] == [12]
    assert "Climbing earlier on Wednesday loads the legs" in ta[0].words
    assert "Climbing on Wednesday loads the legs, the day before" in tb[0].words


def test_upper_body_strength_before_a_long_session_is_still_the_small_rule():
    req = request(
        [UPPER, BRICK], kept={"upper": pin(4, "Morning", "6:00", True), "brick": pin(4, "Evening", "17:00", False)}
    )
    ex = Explainer.for_schedule(SETTINGS, req, solve(SETTINGS, req))
    rules = {t.rule for t in ex.base.terms}
    assert "long_after_strength" in rules and "tired_legs" not in rules


def test_a_kept_session_pays_its_costs_and_the_trade_off_is_asked():
    """The owner's Friday: leg strength in the morning, the long brick that evening, both kept. The keeps pay (the
    brick a long session on a weekday, both tired legs), and Your call asks, offering to move the legs or the brick."""
    settings = SETTINGS
    req = request(
        [LEGS, BRICK], kept={"legs": pin(4, "Morning", "6:00", True), "brick": pin(4, "Evening", "17:00", False)}
    )
    schedule = solve(settings, req)
    ex = Explainer.for_schedule(settings, req, schedule)
    costs = {t.rule: t.cost for t in ex.base.terms}
    assert costs["long_on_weekday"] == settings.penalties.long_on_weekday
    assert costs["tired_legs"] == settings.penalties.tired_legs
    assert schedule.cost == ex.cost == sum(t.cost for t in ex.base.terms)
    found = decisions.find(settings, req, schedule)
    schedule.decisions = [x.as_dict() for x in found]
    d = next(x for x in found if "tired_legs" in x.rules)
    assert d.session == "brick"  # the latest of the two
    moves = [o for o in d.options if o.kind == "move"]
    assert any(o.session is None for o in moves)  # the brick
    other = [o for o in moves if o.session == "legs"]
    assert other and all(o.label.startswith("Strength: lower body to ") for o in other)
    assert_asks_the_athlete(settings, req, schedule)


def test_four_hard_days_in_a_row_asks_and_says_so():
    bike_test = Session("bike-test", Sport.BIKE, "Bike test", 60, Intensity.HARD, test=True)
    swim_test = Session("swim-test", Sport.SWIM, "Swim test", 45, Intensity.HARD, test=True)
    game = FixedEvent(2, time(19, 30), 90, FixedKind.ACTIVITY, "Game", ActivityIntensity.HARD)
    req = request(
        [bike_test, RUN_TEST, swim_test],
        kept={
            "bike-test": pin(0, "Morning", "6:00", False),
            "run-test": pin(1, "Morning", "6:00", False),
            "swim-test": pin(3, "Morning", "6:00", True),
        },
        fixed=[game],
    )
    schedule = solve(SETTINGS, req)
    assert {placed(schedule, s).day for s in ("bike-test", "run-test", "swim-test")} == {0, 1, 3}
    found = decisions.find(SETTINGS, req, schedule)
    schedule.decisions = [x.as_dict() for x in found]
    asked = [d for d in found if "hard_back_to_back" in d.rules]
    assert asked
    assert any("Monday to Thursday, 4 hard days in a row" in d.cost for d in asked)
    assert_asks_the_athlete(SETTINGS, req, schedule)


def test_the_one_time_clean_up_keeps_only_the_athletes_own_keeps(tmp_path):
    path = tmp_path / "keeps.db"
    store = Store(path)
    monday = date(2027, 1, 4)

    def keep(sid: str, day: int, **kw) -> Keep:
        return Keep(session=sid, weekday=day, window="Morning", start=time(6), indoor=False, **kw)

    edits = WeekEdits(
        keep=[
            keep("moved", 1),  # moved in a draft the athlete applied
            keep("weather", 2, weather_ok=True),  # Undo of a weather move
            keep("decided", 3),  # kept answering a decision
            keep("stray-1", 4),  # put back by an Undo of a draft, before #175
            keep("stray-2", 5),
        ],
        applied=[
            AppliedDraft(
                moves=[
                    DraftMove(
                        session="moved", weekday=1, window="Morning", start=time(6), from_weekday=0, from_start=time(6)
                    )
                ],
                kept=[keep("moved", 1)],
            )
        ],  # fmt: skip
        choices=[Choice(session="decided", action="keep", weekday=3, start=time(6))],
    )
    store.save_edits(monday, edits)
    store.set_state(KEEPS_CLEANED_ONCE, None)  # as an instance saved before the clean-up
    store.close()

    store = Store(path)
    assert {k.session for k in store.edits(monday).keep} == {"moved", "weather", "decided"}
    assert store.keeps_cleaned() == [monday]
    # Once only: a keep made later stays through the next start.
    edits = store.edits(monday)
    edits.keep_session(keep("stray-3", 6))
    store.save_edits(monday, edits)
    store.close()
    store = Store(path)
    assert "stray-3" in {k.session for k in store.edits(monday).keep}
    # The week is re-planned once when next shown; a week never planned is left alone.
    replan_cleaned(store, date(2027, 1, 4))
    assert store.keeps_cleaned() == []


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6))
    with TestClient(app) as c:
        yield sign_in(c)


def test_let_the_planner_rearrange_this_week_clears_every_open_keep_with_undo(client):
    monday = date(2027, 1, 11)
    url = f"/week/{monday.isoformat()}"
    page = client.get(url).text
    assert "Let the planner rearrange this week" not in page  # nothing kept
    store = client.app.state.store
    schedule = store.schedule(monday)
    first, second = schedule.placements[0], schedule.placements[-1]
    edits = store.edits(monday)
    edits.keep_session(Keep.of(first))
    edits.keep_session(Keep.of(second))
    edits.choices.append(Choice(session=second.session.id, action="keep", rules=["long_on_weekday"]))
    store.save_edits(monday, edits)
    page = client.get(url).text
    assert "Let the planner rearrange this week" in page
    r = client.post(f"{url}/rearrange", follow_redirects=False)
    assert r.status_code == 303
    edits = store.edits(monday)
    assert not edits.keep
    assert [c.action for c in edits.choices] == ["rearrange"]
    page = client.get(url).text
    assert "You let the planner rearrange the week" in page and "2 sessions you had kept in place may move" in page
    assert "Let the planner rearrange this week" not in page
    # Again from another tab: nothing kept any more.
    r = client.post(f"{url}/rearrange", follow_redirects=False)
    assert r.headers["location"].endswith("notice=rearranged")
    # Undo puts the keeps and the answer back.
    client.post(f"{url}/choices/0/undo")
    edits = store.edits(monday)
    assert {k.session for k in edits.keep} == {first.session.id, second.session.id}
    assert [c.action for c in edits.choices] == ["keep"]


def test_static_files_are_checked_on_every_load_so_an_upgrade_never_shows_a_blank_icon(client):
    """The empty box before "You kept it here": a browser kept an `app.css` from before the icon existed."""
    r = client.get("/static/app.css")
    assert r.headers["cache-control"] == "no-cache" and ".i-user" in r.text
    again = client.get("/static/app.css", headers={"if-none-match": r.headers["etag"]})
    assert again.status_code == 304


def test_the_owner_shape_keeps_every_strength_session_or_asks_week_after_week():
    """Five strength sessions, the gym open only in the morning on weekdays, a hard game midweek (synthetic): each
    week holds every strength session or asks about the one with no place, and every tired-legs cost is asked."""
    from test_decisions import _with_request
    from test_hard_activity_day import TODAY, athlete

    from tri_planner.plan import season

    settings = athlete()
    previous = None
    for week in [w for w in season(settings) if w.start >= TODAY][:4]:
        schedule, req = _with_request(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule)
        assert_asks_the_athlete(settings, req, schedule)
        placed_ids = {p.session.id for p in schedule.placements}
        asked = {d["session"]: d for d in schedule.decisions}
        for s in req.sessions:
            if s.sport is Sport.STRENGTH and s.id not in placed_ids:
                assert asked[s.id]["dropped"], (week.number, s.name)
        previous = schedule
