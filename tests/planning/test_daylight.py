"""Long sessions in the morning and before strength, outdoor sessions in daylight (`daylight.py`, `options`)."""

import time as clock
from datetime import date, time
from zoneinfo import ZoneInfo

from rules import assert_hard_rules
from test_fresh_legs import persona

from tri_planner.core.settings import Location, Settings
from tri_planner.planning.daylight import dark, sun_times
from tri_planner.planning.options import LATE, day_light
from tri_planner.planning.plan import season
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.sessions import Session, Sport
from tri_planner.planning.trade_offs import NO_TOWN, explain
from tri_planner.planning.week_types import Placement, Schedule, minute_of

# Invented coordinates in a northern winter (no one's address): sunset before 17:00 in December.
NORTH = Location(name="Test town", latitude=43.7, longitude=-79.4)


def hm(minutes: int) -> str:
    return f"{minutes // 60}:{minutes % 60:02d}"


def near(minutes: int, expected: str, slack: int = 4) -> bool:
    h, m = expected.split(":")
    return abs(minutes - (int(h) * 60 + int(m))) <= slack


def test_sunrise_and_sunset():
    toronto = ZoneInfo("America/Toronto")
    rise, set_ = sun_times(date(2026, 12, 21), 43.7, -79.4, toronto)
    assert near(rise, "7:48") and near(set_, "16:43"), (hm(rise), hm(set_))
    rise, set_ = sun_times(date(2026, 6, 21), 43.7, -79.4, toronto)  # daylight saving time
    assert near(rise, "5:36") and near(set_, "21:03"), (hm(rise), hm(set_))
    rise, set_ = sun_times(date(2026, 6, 21), -33.9, 151.2, ZoneInfo("Australia/Sydney"))
    assert near(rise, "7:00") and near(set_, "16:54"), (hm(rise), hm(set_))
    # Polar night: dark all day. Midnight sun: never dark.
    oslo = ZoneInfo("Europe/Oslo")
    assert sun_times(date(2026, 12, 21), 78, 15, oslo) == (0, 0)
    assert sun_times(date(2026, 6, 21), 78, 15, oslo) == (0, 24 * 60)
    assert dark((0, 0), 600, 660) and not dark((0, 24 * 60), 0, 24 * 60)


def qa() -> Settings:
    s = persona()
    s.timezone = "America/Toronto"
    s.location = NORTH
    return s


def assert_long_in_the_morning_and_daylight(s: Settings, schedule: Schedule, number: int) -> None:
    for p in schedule.placements:
        name = (number, p.session.name, p.day, p.start)
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        if p.session.long:
            assert start < LATE, name
            lifted = [q for q in schedule.placements if q.day == p.day and q.session.sport is Sport.STRENGTH]
            assert not [q for q in lifted if q.start < p.start], name
        if not p.indoor and p.minutes and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            assert not dark(day_light(s, schedule.week_start, p.day), start, end), name


def test_the_qa_weeks_put_long_sessions_in_the_weekend_morning():
    # Weeks 3 to 6 of the QA season put the long run at 16:00 or after strength in the evening, outdoors after
    # sunset, with the morning free.
    s = qa()
    weeks = season(s)
    previous = None
    for week in weeks[:6]:
        schedule = plan_week(s, week, previous_week=previous)
        if week.number >= 3:
            assert [p for p in schedule.placements if p.session.long], week.number
            assert_long_in_the_morning_and_daylight(s, schedule, week.number)
            notes = " ".join(schedule.tradeoffs)
            assert "not in the morning" not in notes
            assert not [n for n in schedule.tradeoffs if n.startswith("Long") and "comes after" in n]
            assert "outdoors after dark" not in notes and "outdoors before sunrise" not in notes
        previous = schedule


def test_every_week_of_the_qa_season_with_a_location_keeps_the_rules_and_solves_fast():
    s = qa()
    previous = None
    for week in season(s):
        started = clock.perf_counter()
        schedule = plan_week(s, week, previous_week=previous)
        assert clock.perf_counter() - started < 5, week.number
        assert_hard_rules(s, schedule, day_before(previous))
        assert not schedule.dropped, (week.number, [x.name for x in schedule.dropped])
        previous = schedule


def test_without_a_location_there_is_no_darkness():
    s = persona()
    assert s.location is None
    assert day_light(s, date(2026, 12, 7), 0) is None
    schedule = plan_week(s, season(s)[5])
    assert not [t for t in schedule.tradeoffs if "dark" in t or "sunrise" in t]
    # .. but the Trade-offs say why: daylight needs a town.
    assert NO_TOWN in schedule.tradeoffs


def session(name: str, sport: Sport, minutes: int, **kw) -> Session:
    return Session(id=name, sport=sport, name=name, minutes=minutes, **kw)


def placed(s: Session, day: int, start: str, *, indoor: bool = False, window: str = "Evening") -> Placement:
    h, m = start.split(":")
    return Placement(s, day, window, time(int(h), int(m)), s.minutes, indoor, False)


def test_the_trade_offs_say_why():
    s = qa()
    run = session("Easy run", Sport.RUN, 45)
    treadmill = session("Recovery run", Sport.RUN, 30)
    long_run = session("Long run", Sport.RUN, 70, long=True)
    lift = session("Strength: full body", Sport.STRENGTH, 60, legs=True)
    week = date(2026, 12, 7)
    schedule = Schedule(
        week_start=week,
        placements=[
            placed(run, 1, "17:45"),
            placed(treadmill, 3, "6:00", indoor=True, window="Morning"),
            placed(lift, 6, "17:00"),
            placed(long_run, 6, "18:10"),
        ],
        fixed=[],
        dropped=[],
        tradeoffs=[],
        cost=0,
        optimal=True,
    )
    notes = explain(s, schedule)
    sunset = hm(day_light(s, week, 1)[1])
    sunrise = hm(day_light(s, week, 3)[0])
    assert f"Easy run on Tue is outdoors after dark (sunset {sunset})." in notes
    assert f"Recovery run on Thu moved indoors: outdoors it would be before sunrise ({sunrise})." in notes
    assert "Long run on Sun starts at 18:10, not in the morning." in notes
    assert "Long run on Sun comes after Strength: full body the same day." in notes
    # The same week without a location says nothing about the dark.
    s.location = None
    assert not [n for n in explain(s, schedule) if "dark" in n or "sunrise" in n]
    assert NO_TOWN in explain(s, schedule)


def test_the_no_town_note_only_comes_with_an_outdoor_run_or_ride():
    s = qa()
    s.location = None
    week = date(2026, 12, 7)

    def notes(*placements: Placement) -> list[str]:
        week_of = Schedule(
            week_start=week, placements=list(placements), fixed=[], dropped=[], tradeoffs=[], cost=0, optimal=True
        )
        return explain(s, week_of)

    swim = session("Swim", Sport.SWIM, 45)
    lift = session("Strength", Sport.STRENGTH, 45)
    run = session("Easy run", Sport.RUN, 45)
    ride = session("Endurance ride", Sport.BIKE, 60)
    assert NO_TOWN not in notes(placed(swim, 0, "6:00"), placed(lift, 2, "6:00"))
    assert NO_TOWN not in notes(placed(run, 0, "6:00", indoor=True), placed(ride, 2, "6:00", indoor=True))
    assert notes(placed(run, 0, "6:00"), placed(ride, 2, "6:00")).count(NO_TOWN) == 1
    # With a town the daylight rule speaks for itself.
    s.location = NORTH
    assert NO_TOWN not in notes(placed(run, 0, "6:00"))


def test_a_dark_morning_moves_the_long_run_later_in_the_window():
    # A Sunday morning window from 6:00: the long run starts at sunrise, not in the dark before it.
    s = qa()
    week = season(s)[5]
    schedule = plan_week(s, week)
    long_run = next(p for p in schedule.placements if p.session.long and p.session.sport is Sport.RUN)
    rise, _ = day_light(s, schedule.week_start, long_run.day)
    assert not long_run.indoor
    assert minute_of(long_run.start) >= rise
