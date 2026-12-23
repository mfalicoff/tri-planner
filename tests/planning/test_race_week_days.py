"""Race week on any weekday: all its training comes before the race, sized to the days there are (synthetic data)."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning.plan import race_week_hours, season
from tri_planner.planning.planner import Keep, WeekEdits, plan_week, week_windows
from tri_planner.replanning.draft import Movable, targets
from tri_planner.replanning.service import solve_week
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app

MONDAY = date(2027, 6, 7)
START = date(2027, 1, 4)


def race_on(day: int, **kw) -> Settings:
    return Settings(plan_start=START, race_date=MONDAY + timedelta(days=day), **kw)


def race_week(settings: Settings):
    return next(w for w in season(settings) if w.race_week)


@pytest.mark.parametrize("race_type", ["sprint", "70.3", "ironman"])
@pytest.mark.parametrize("day", range(7))
def test_all_of_race_week_comes_before_the_race(race_type, day):
    s = race_on(day, race_type=race_type)
    week = race_week(s)
    schedule = plan_week(s, week)
    assert all(p.day < day for p in schedule.placements)
    assert not schedule.dropped
    assert abs(sum(p.session.minutes for p in schedule.placements) - week.hours * 60) <= 15
    assert_hard_rules(s, schedule)


def test_race_week_shrinks_only_with_fewer_than_four_days_before_the_race():
    assert [race_week_hours(4.5, d) for d in range(7)] == [0, 1, 2, 3.5, 4.5, 4.5, 4.5]
    assert race_week_hours(2.5, 3) == 2.5  # never more than the whole week's


def test_the_day_before_a_race_on_tuesday_takes_only_openers_and_a_shakeout():
    s = race_on(1)
    assert all(p.session.eve for p in plan_week(s, race_week(s)).placements)


def test_a_session_kept_on_saturday_comes_before_a_race_moved_to_friday():
    before = race_on(6)
    keep = Keep.of(next(p for p in plan_week(before, race_week(before)).placements if p.day == 5))
    s = race_on(4)
    schedule = plan_week(s, race_week(s), WeekEdits(keep=[keep]))
    assert keep.session in {p.session.id for p in schedule.placements}
    assert all(p.day < 4 for p in schedule.placements)


def test_dragging_and_the_details_say_the_race_is_over_but_an_activity_can_go_there():
    s = race_on(5)
    week = race_week(s)
    req_windows = week_windows(s, None)
    schedule = plan_week(s, week)
    p = schedule.placements[0]
    session = Movable("s:x", p.session.name, p.day, p.start, p.minutes, placement=p)
    sunday = [t for t in targets(s, schedule, req_windows, session, 0, 0) if t.day == 6]
    assert sunday and all(not t.ok and t.reason == "After the race" for t in sunday)
    game = Movable("e:x", "Game", 0, time(18), 60)
    there = targets(s, schedule, req_windows, game, 0, 0)
    assert not any(t.reason == "After the race" for t in there)
    assert all(t.reason == "Race day" for t in there if t.day == 5)


@pytest.mark.parametrize("day", [0, 1, 5])
def test_the_pages_show_race_week_with_the_race_on_any_day(tmp_path, day):
    store = Store(tmp_path / "t.db")
    store.save_settings(race_on(day, show_planner_details=True))
    week = race_week(store.settings())
    today = week.start - timedelta(days=3)
    solve_week(store, week, today)
    now = datetime.combine(today, time(12), ZoneInfo("America/Toronto"))
    client = sign_in(TestClient(create_app(tmp_path / "t.db", today=lambda: today, now=lambda: now)))
    for path in ("/", "/season", f"/week/{week.start}", f"/week/{week.start}/details", "/nutrition"):
        page = client.get(path)
        assert page.status_code == 200, path
