"""Putting a session at a time, in 15-minute steps (MAZ-473): each window's quarter hours with why the others can't
work, from a drag and from Move…; the time kept as a pin across re-plans, moved only for safety and saying so; and
the calendar feed at that time. Synthetic data only."""

import json
import os
import re
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Facility, FacilityHours, Settings, Window, parse_clock
from tri_planner.core.wording import format_clock
from tri_planner.planning.options import GRID
from tri_planner.planning.plan import week_for
from tri_planner.planning.planner import Draft, DraftMove
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Pin, Placement, Schedule, minute_of
from tri_planner.replanning import draft as drafts
from tri_planner.replanning.service import after_week_edit
from tri_planner.sending import calendar_feed as cf
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 6)  # a Wednesday
MONDAY = "/week/2027-01-04"
WEEK = date(2027, 1, 4)


@pytest.fixture(autouse=True)
def _one_week(one_worker):
    """One worker and a fixed seed: of the solver's equally good weeks, the same one every run."""
    one_worker(int(os.environ.get("TRI_PLANNER_TEST_SEED", "0")))


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: TODAY, now=lambda: datetime(2027, 1, 6, 7, 0, tzinfo=UTC))
    with TestClient(app) as c:
        yield sign_in(c)


def drag_data(client) -> dict:
    page = client.get(MONDAY).text
    return json.loads(re.search(r'<script[^>]*id="drag-data"[^>]*>(.*?)</script>', page, re.S).group(1))["things"]


def starts(target: dict) -> list[tuple[int, bool, str]]:
    """A drop target's quarter hours: (minute, ok, why not or what it means)."""
    return [(m, ok, text) for first, last, ok, text in target["times"] for m in range(first, last + 1, GRID)]


def a_time(client, ok: bool = True) -> tuple[str, int, str, int]:
    """A session and a quarter hour it can (or can't) start at elsewhere: key, day, window, minute. A start off the
    window's own start, so it isn't one a before-or-after place gives."""
    for key, thing in drag_data(client).items():
        if not key.startswith("s:"):
            continue
        for where, t in thing["targets"].items():
            if not t["ok"] or t.get("swap"):
                continue
            day, window = where.split("|", 1)
            for m, good, _ in starts(t):
                if good == ok and m > t["from"] + GRID:
                    return key, int(day), window, m
    pytest.fail(f"no {'open' if ok else 'refused'} quarter hour in the week")


def clock(m: int) -> str:
    return format_clock(time(m // 60, m % 60))


def placed(schedule, sid):
    return next(p for p in schedule.placements if p.session.id == sid)


# The quarter hours of a window


def lift(sid: str = "strength-1") -> Session:
    return Session(sid, Sport.STRENGTH, "Strength: upper", 45, Intensity.EASY)


def test_each_quarter_hour_says_whether_it_can_work_and_why_not():
    settings = Settings(activities=[], facilities={Facility.GYM: FacilityHours.from_text("17:45–21:00", "17:45–21:00")})
    window = Window(name="Evening", start=time(17, 30), end=time(21, 0))
    busy = FixedEvent(2, time(19, 30), 60, FixedKind.BLOCKED, "Busy")
    schedule = Schedule(WEEK, [], [busy], [], [], 0, True)
    s = lift()
    p = Placement(s, 0, "Evening", time(18), 45, True, False)
    thing = drafts.Movable("s:strength-1", s.name, 0, p.start, 45, placement=p)
    found = {format_clock(c.start): c for c in drafts.times(settings, schedule, thing, 2, window, 10)}
    assert all(minute_of(parse_clock(t)) % GRID == 0 for t in found)
    assert list(found)[0] == "17:30" and list(found)[-1] == "20:15"
    # Before the gym opens, too close to the busy time with the changeover, during it, and after it.
    assert not found["17:30"].ok and found["17:30"].reason == "the gym is open 17:45–21:00"
    assert found["17:45"].ok and found["18:30"].ok
    assert (
        not found["18:45"].ok
        and "too close to the busy time (19:30–20:30): the 10 min changeover" in found["18:45"].reason
    )
    assert not found["19:30"].ok and found["19:30"].reason == "busy 19:30–20:30"
    assert not found["20:15"].ok and found["20:15"].reason == "busy 19:30–20:30"
    # A session the re-plan can move makes room, and says so.
    other = Placement(
        Session("swim-1", Sport.SWIM, "Endurance swim", 45, Intensity.EASY), 2, "Evening", time(18), 45, True, False
    )
    with_swim = Schedule(WEEK, [other], [busy], [], [], 0, True)
    found = {format_clock(c.start): c for c in drafts.times(settings, with_swim, thing, 2, window, 10)}
    assert found["18:00"].ok and found["18:00"].note == "the swim moves"
    # Unless it stays where it is (done, kept, or placed by the athlete): then it's refused.
    found = {format_clock(c.start): c for c in drafts.times(settings, with_swim, thing, 2, window, 10, held={"swim-1"})}
    assert not found["18:00"].ok and found["18:00"].reason == "the swim is 18:00–18:45"


def test_the_trip_to_the_gym_has_to_fit_the_window_too():
    settings = Settings(activities=[], travel_minutes={Facility.GYM: 30})
    window = Window(name="Evening", start=time(17, 30), end=time(19, 30))
    s = lift()
    p = Placement(s, 0, "Evening", time(18), 45, True, False)
    thing = drafts.Movable("s:strength-1", s.name, 0, p.start, 45, placement=p)
    found = {
        format_clock(c.start): c
        for c in drafts.times(settings, Schedule(WEEK, [], [], [], [], 0, True), thing, 2, window, 10)
    }
    assert not found["17:45"].ok and found["17:45"].reason == "no room for the 30 min trip each way to the gym"
    assert found["18:00"].ok and found["18:15"].ok
    assert not found["18:30"].ok


# Placing at a time, from a drag and from Move…


def test_a_drag_puts_the_session_at_the_quarter_hour_and_the_re_plan_keeps_it(client):
    store = client.app.state.store
    key, day, window, m = a_time(client)
    r = client.post(
        f"{MONDAY}/draft/move",
        data={"key": key, "day": day, "window": window, "position": 0, "start": clock(m)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    draft, schedule, _ = store.draft(WEEK)
    move = next(x for x in draft.moves if x.key == key)
    assert (move.weekday, move.window, minute_of(move.start), move.at_time) == (day, window, m, True)
    sid = key.removeprefix("s:")
    p = placed(schedule, sid)
    assert (p.day, p.window, minute_of(p.start)) == (day, window, m) and sid not in schedule.not_kept
    # Applied, the time is kept by the week, and a re-plan of the week keeps it.
    week = week_for(store.settings(), WEEK)
    drafts.apply(store, week, TODAY)
    assert minute_of(placed(store.schedule(WEEK), sid).start) == m
    after_week_edit(store, week, TODAY)
    p = placed(store.schedule(WEEK), sid)
    assert (p.day, minute_of(p.start)) == (day, m)
    # The calendar feed has it at that time.
    settings = store.settings()
    (event,) = [e for e in cf.placement_events(settings, WEEK, p, settings.zone()) if not p.legs]
    local = event.start.astimezone(settings.zone())
    assert (local.date(), local.hour * 60 + local.minute) == (WEEK + timedelta(days=day), m)


def test_move_offers_the_quarter_hours_and_puts_it_at_the_one_picked(client):
    store = client.app.state.store
    key, day, window, m = a_time(client)
    page = client.get(MONDAY, params={"move": key, "day": day}).text
    panel = page[page.index('id="move"') :]
    values = re.findall(r'name="where" value="([^"]+)"', panel[: panel.index("</section>")])
    assert f"{window}@{clock(m)}" in values
    assert all(minute_of(parse_clock(v.split("@")[1])) % GRID == 0 for v in values)
    r = client.post(
        f"{MONDAY}/draft/move", data={"key": key, "day": day, "where": f"{window}@{clock(m)}"}, follow_redirects=False
    )
    assert r.status_code == 303
    draft, schedule, _ = store.draft(WEEK)
    assert minute_of(placed(schedule, key.removeprefix("s:")).start) == m


def test_a_time_that_cant_work_is_refused_with_its_reason(client):
    key, day, window, m = a_time(client, ok=False)
    why = next(text for mm, ok, text in starts(drag_data(client)[key]["targets"][f"{day}|{window}"]) if mm == m)
    r = client.post(
        f"{MONDAY}/draft/move",
        data={"key": key, "day": day, "window": window, "position": 0, "start": clock(m)},
        follow_redirects=False,
    )
    assert r.status_code == 400 and f"not at {clock(m)}: {why}" in r.text.replace("&#39;", "'")
    assert client.app.state.store.draft(WEEK) is None
    # Off the quarter hour, or outside the window: not a time it offers.
    r = client.post(
        f"{MONDAY}/draft/move",
        data={"key": key, "day": day, "window": window, "start": clock(m + 5)},
        follow_redirects=False,
    )
    assert r.status_code == 400 and "isn't a time in the" in r.text.replace("&#39;", "'")


# Kept as the athlete's choice, moved only for safety


def test_an_exact_pin_holds_its_time_where_a_window_pin_may_slide(client):
    store = client.app.state.store
    key, day, window, m = a_time(client)
    sid = key.removeprefix("s:")
    week = week_for(store.settings(), WEEK)
    shown = store.schedule(WEEK)
    was = placed(shown, sid)
    move = DraftMove(
        session=sid,
        weekday=day,
        window=window,
        start=time(m // 60, m % 60),
        from_weekday=was.day,
        from_start=was.start,
        at_time=True,
    )
    assert move.pin == Pin(day, window, move.start, exact=True)
    schedule = drafts._save(store, week, Draft(moves=[move]), TODAY)
    assert minute_of(placed(schedule, sid).start) == m and sid not in schedule.not_kept


def test_applied_the_time_is_the_athletes_keep_which_moves_only_for_safety(client):
    """Applied, a time-pin becomes the week's keep at that day and time: later re-plans keep it there, and only the
    evening weather re-plan moves it, indoors at the same time with a row saying why and Undo
    (test_weather_moves.py, a session the athlete placed); readiness changes are the app's own, each with its row."""
    store = client.app.state.store
    key, day, window, m = a_time(client)
    sid = key.removeprefix("s:")
    client.post(f"{MONDAY}/draft/move", data={"key": key, "day": day, "window": window, "start": clock(m)})
    week = week_for(store.settings(), WEEK)
    drafts.apply(store, week, TODAY)
    keep = store.edits(WEEK).kept(sid)
    assert (keep.weekday, keep.window, minute_of(keep.start), keep.weather_ok) == (day, window, m, False)
