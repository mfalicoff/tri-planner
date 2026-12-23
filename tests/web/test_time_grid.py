"""The Week page by the hour: which hours it shows, how tall a block is, and what a drag is told (`time_grid.py`).
Synthetic data only."""

import re
from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Window
from tri_planner.planning.sessions import Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.replanning.draft import Swap, Target, TimeChoice
from tri_planner.web import time_grid as tg
from tri_planner.web.app import create_app

MONDAY = date(2027, 2, 22)


def at(text: str) -> time:
    return time.fromisoformat(text)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=at(start), end=at(end))


def placed(id_: str, day: int, start: str, minutes: int, window: str = "Morning") -> Placement:
    return Placement(Session(id_, Sport.RUN, f"Run {id_}", minutes), day, window, at(start), minutes, False, False)


def week(placements=(), fixed=()) -> Schedule:
    return Schedule(MONDAY, list(placements), list(fixed), [], [], 0, True)


MORNING, EVENING = w("Morning", "05:45", "08:30"), w("Evening", "17:30", "21:00")
EVERY_DAY = [[MORNING, EVENING]] * 7


def test_the_hours_run_from_the_first_to_the_last_thing_and_fold_what_no_day_uses():
    shown = tg.build(EVERY_DAY, week()).bands
    assert [(b.text, b.folded) for b in shown] == [("5:00–9:00", False), ("9:00–17:00", True), ("17:00–21:00", False)]


def test_the_hours_come_from_the_athletes_own_week():
    # A night shift worker's one window, and an activity far outside it.
    windows = [[w("After shift", "13:00", "15:30")]] * 7
    race = FixedEvent(6, at("06:30"), 45, FixedKind.ACTIVITY, "Club")
    assert [(b.text, b.folded) for b in tg.build(windows, week()).bands] == [("13:00–16:00", False)]
    assert [(b.text, b.folded) for b in tg.build(windows, week(fixed=[race])).bands] == [
        ("6:00–8:00", False),
        ("8:00–13:00", True),
        ("13:00–16:00", False),
    ]


def test_a_gap_under_two_whole_hours_stays_open():
    assert [b.folded for b in tg.bands([(360, 480), (590, 660)])] == [False]  # 8:00 to 9:50
    assert [b.folded for b in tg.bands([(360, 480), (600, 660)])] == [False, True, False]  # 8:00 to 10:00


def test_a_week_with_nothing_in_it_still_has_hours():
    assert [b.text for b in tg.build([[]] * 7, week()).bands] == ["6:00–20:00"]


def test_blocked_time_and_a_late_event_stay_in_the_day():
    whole_day = FixedEvent(2, at("00:00"), 24 * 60, FixedKind.BLOCKED, "Blocked")
    late = FixedEvent(3, at("23:00"), 180, FixedKind.ACTIVITY, "Night game")
    grid = tg.build(EVERY_DAY, week(fixed=[whole_day, late]))
    busy = next(b for b in grid.days[2].blocks if b.kind == "busy")
    assert (busy.text, busy.sub) == ("Busy", "5:45–21:00")
    assert next(b for b in grid.days[3].blocks if b.kind == "event").end == tg.DAY == grid.bands[-1].end


@pytest.mark.parametrize(
    ("minutes", "tier"), [(5, "t15"), (29, "t15"), (30, "t30"), (45, "t45"), (60, "t60"), (75, "t75"), (240, "t75")]
)
def test_a_block_is_as_tall_as_its_session_is_long(minutes, tier):
    grid = tg.build(EVERY_DAY, week([placed("a", 0, "06:00", minutes)]))
    block = next(b for b in grid.days[0].blocks if b.kind == "session")
    assert block.tier == tier
    assert block.style == f"--at: 360; --len: {max(minutes, 15)}"


def test_things_at_the_same_time_stand_side_by_side():
    a, b, c = placed("a", 0, "06:00", 60), placed("b", 0, "06:30", 60), placed("c", 0, "07:30", 30)
    blocks = {x.item.session.id: x for x in tg.build(EVERY_DAY, week([a, b, c])).days[0].blocks if x.kind == "session"}
    assert [(blocks[k].lane, blocks[k].lanes) for k in "abc"] == [(0, 2), (1, 2), (0, 1)]


def test_a_block_over_the_edge_of_a_band_is_cut_there():
    grid = tg.build(EVERY_DAY, week([placed("a", 0, "06:00", 60)]))
    band = tg.Band(6 * 60, 6 * 60 + 30)
    assert [(b.at, b.minutes) for b in grid.days[0].within(band) if b.kind == "session"] == [(360, 30)]


def test_free_windows_and_days_without_one_say_so():
    windows = [[MORNING, EVENING]] * 4 + [[MORNING]] + [[MORNING, EVENING]] * 2
    grid = tg.build(windows, week([placed("a", 1, "06:00", 60)]), first_open=1)
    words = [[b.text for b in day.blocks] for day in grid.days]
    assert "Free" not in words[0]  # a day that is over
    assert words[1].count("Free") == 1
    assert "No evening window on Fridays" in words[4]


def test_a_draft_outlines_the_place_a_move_left_empty():
    was, now = placed("a", 2, "06:00", 60), placed("a", 3, "06:15", 60)
    grid = tg.build(EVERY_DAY, week([now]), was=week([was]))
    ghost = next(b for b in grid.days[2].blocks if b.kind == "ghost")
    assert (ghost.text, ghost.at) == ("Run a, now Thu 6:15", 360)
    # Not where something else went.
    taken = tg.build(EVERY_DAY, week([now, placed("b", 2, "06:30", 30)]), was=week([was]))
    assert not [b for b in taken.days[2].blocks if b.kind == "ghost"]


def choices(*starts: str, bad: tuple[str, ...] = ()) -> list[TimeChoice]:
    return [TimeChoice(at(s), at(s), s not in bad, "busy" if s in bad else "") for s in starts]


def test_the_hours_open_to_a_drag_come_from_the_quarter_hours_that_work():
    times = choices("06:00", "06:15", "06:30", "08:00", "08:15", bad=("06:30",))
    assert tg.open_ranges(times, 345, 600, 60) == [(360, 435), (480, 555)]
    # The few minutes at a window's edge that no quarter hour reaches are part of it.
    assert tg.open_ranges(choices("06:00"), 350, 425, 60) == [(350, 425)]
    assert tg.open_ranges(choices("06:00", bad=("06:00",)), 345, 600, 60) == []


def test_each_day_says_whether_it_can_take_what_is_dragged():
    swap = Swap(placed("long", 5, "07:00", 90), 2, "Morning", at("06:00"))
    ok = choices("06:00")
    targets = [
        Target(1, MORNING, True, times=ok),
        Target(2, MORNING, False, "Wed already has a run"),
        Target(3, MORNING, True, times=ok, swap=swap),
        Target(4, MORNING, True, times=choices("06:00", bad=("06:00",))),
        Target(5, MORNING, False, "Already over"),
        Target(5, EVENING, False, "No room for 60 min"),
    ]
    assert [(v["kind"], v["text"]) for v in tg.verdicts(targets, 1)] == [
        ("no", "Past"),
        ("ok", "Can go"),
        ("no", "Has a run"),
        ("swap", "Swaps run long"),
        ("no", "No time free"),
        ("no", "No room, 60 min"),
        ("no", "No window"),
    ]


def test_sunrise_and_sunset_are_the_days_own_where_one_day_shows():
    light = [(420 - d, 1080 + d) for d in range(7)]
    grid = tg.build(EVERY_DAY, week(), light=light, first_open=1)
    first, _, last = grid.bands
    assert grid.suns(first) == [(419, "Sunrise")] and grid.suns(first, 3) == [(417, "Sunrise")]
    assert grid.suns(last, 3) == [(1083, "Sunset")]
    assert tg.build(EVERY_DAY, week()).suns(first) == []


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "w.db", today=lambda: MONDAY, run_jobs=False)) as c:
        yield sign_in(c)


def test_a_phone_shows_the_list_until_the_calendar_is_picked_and_then_remembers(client):
    path = f"/week/{MONDAY}"
    assert 'class="hour-days"' not in client.get(path).text
    picked = client.get(f"{path}?view=calendar")
    assert 'class="hour-days"' in picked.text and 'class="days' not in picked.text
    assert "week_view=calendar" in picked.headers["set-cookie"]
    assert 'class="hour-days"' in client.get(path).text
    client.get(f"{path}?view=list")
    assert 'class="hour-days"' not in client.get(path).text
    client.get(f"{path}?view=nonsense")
    assert 'class="hour-days"' not in client.get(path).text


def test_the_calendar_opens_on_today_or_the_day_asked_for(client):
    shown = lambda page: re.findall(r'<section class="hour-day" data-day="(\d)" aria-labelledby="[^"]*">', page)  # noqa: E731
    path = f"/week/{MONDAY}?view=calendar"
    assert shown(client.get(path).text) == ["0"]
    assert shown(client.get(f"{path}&on=4").text) == ["4"]
    assert shown(client.get(f"{path}&on=9").text) == ["0"]


def test_every_session_is_on_the_grid_at_its_minute(client):
    page = client.get(f"/week/{MONDAY}").text
    grid = page[page.index('class="hg tg') :]
    for p in client.app.state.store.schedule(MONDAY).placements:
        assert re.search(rf'data-move="s:{p.session.id}" data-at="{p.start.hour * 60 + p.start.minute}"', grid), p
