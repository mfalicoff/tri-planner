"""Travel to the pool, gym or track (`Settings.travel_minutes`, `Settings.same_building`): two sessions at different
places leave the trip between them and the changeover, a session at a place leaves the trip there and home inside
its window, and with no travel set the plan is as before (synthetic data only)."""

import time as clock
from datetime import date, time

from rules import assert_hard_rules, assert_travel_rules

from tri_planner.core.settings import Facility, FacilityHours, Settings, Window
from tri_planner.planning.options import _options
from tri_planner.planning.plan import season
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.trade_offs import explain
from tri_planner.planning.venues import placement_place
from tri_planner.planning.week_types import Placement, Schedule, ScheduleRequest, minute_of
from tri_planner.replanning import draft
from tri_planner.replanning.draft import Movable
from tri_planner.web import week_phone

MONDAY = date(2027, 1, 4)
ALL_DAY = FacilityHours.from_text("5:00–22:00", "5:00–22:00")


def athlete(**travel: int) -> Settings:
    """A pool, gym and track open all day, nothing at home, and these one-way trips ("pool": 20)."""
    return Settings(
        home_trainer=False,
        home_treadmill=False,
        facilities={Facility.POOL: ALL_DAY, Facility.GYM: ALL_DAY, Facility.TRACK: ALL_DAY},
        travel_minutes={Facility(k): v for k, v in travel.items()},
    )


def monday_only(start: str, end: str) -> list[list[Window]]:
    h1, m1 = map(int, start.split(":"))
    h2, m2 = map(int, end.split(":"))
    return [[Window(name="Morning", start=time(h1, m1), end=time(h2, m2))]] + [[] for _ in range(6)]


def run(minutes: int = 40) -> Session:
    return Session("run-1", Sport.RUN, "Easy run", minutes)


def swim(minutes: int = 45) -> Session:
    return Session("swim-1", Sport.SWIM, "Endurance swim", minutes)


def strength(minutes: int = 60) -> Session:
    return Session("strength-1", Sport.STRENGTH, "Strength: full body", minutes, legs=True)


def week_of(s: Settings, windows: list[list[Window]], *sessions: Session) -> Schedule:
    req = ScheduleRequest(week_start=MONDAY, sessions=list(sessions), windows=windows)
    schedule = solve(s, req, time_limit=5)
    assert_travel_rules(s, schedule, windows)
    return schedule


def by_id(schedule: Schedule) -> dict[str, Placement]:
    return {p.session.id: p for p in schedule.placements}


def apart(first: Placement, second: Placement) -> int:
    a, b = sorted((first, second), key=lambda p: p.start)
    return minute_of(b.start) - minute_of(a.start) - a.minutes


def test_a_run_then_strength_at_the_gym_leaves_the_trip_and_the_changeover():
    s = athlete(gym=15)
    windows = monday_only("6:00", "9:00")
    placed = by_id(week_of(s, windows, run(), strength()))
    assert set(placed) == {"run-1", "strength-1"}
    lift = placed["strength-1"]
    assert placement_place(s, lift) is Facility.GYM and placement_place(s, placed["run-1"]) is None
    assert apart(placed["run-1"], lift) >= 15 + s.changeover_minutes
    # The trip there after the window opens, and home before it closes.
    assert minute_of(lift.start) >= 6 * 60 + 15 and minute_of(lift.start) + lift.minutes + 15 <= 9 * 60


def test_a_swim_then_a_run_from_home_leaves_the_trip_home():
    s = athlete(pool=20)
    placed = by_id(week_of(s, monday_only("6:00", "8:30"), swim(), run()))
    assert set(placed) == {"swim-1", "run-1"}
    assert apart(placed["swim-1"], placed["run-1"]) >= 20 + s.changeover_minutes


def test_two_places_take_both_trips_and_one_building_only_the_changeover():
    # A swim and strength in 2 h 15: 15 there, 45, the changeover to the quarter hour, 45 and 15 home fit in one
    # building; through home they take 2 h 45, so one of them doesn't fit.
    windows = monday_only("6:00", "8:15")
    apart_places = athlete(pool=15, gym=15)
    assert len(week_of(apart_places, windows, swim(), strength(45)).placements) == 1
    one_building = apart_places.model_copy(update={"same_building": [(Facility.POOL, Facility.GYM)]})
    placed = by_id(week_of(one_building, windows, swim(), strength(45)))
    assert set(placed) == {"swim-1", "strength-1"}
    assert one_building.changeover_minutes <= apart(placed["swim-1"], placed["strength-1"]) < 15 + 15


def test_a_window_too_short_for_the_trips_leaves_the_session_out():
    s = athlete(pool=30)
    schedule = week_of(s, monday_only("6:00", "7:30"), swim(45))
    assert not schedule.placements and [x.id for x in schedule.dropped] == ["swim-1"]


def test_without_travel_nothing_changes():
    s = athlete(pool=0, gym=0)
    assert not s.travels and s.travel_minutes == {}
    req = ScheduleRequest(week_start=MONDAY, sessions=[swim(), strength(), run()], windows=monday_only("6:00", "9:00"))
    assert all(o.place is None for o in _options(s, req))
    # A body-weight session, a run outdoors and a day away are at home: no trip.
    travel = athlete(pool=20, gym=15)
    body = Session("strength-2", Sport.STRENGTH, "Strength: body weight", 30, swapped_from="gym, 60 min")
    lift = Placement(body, 0, "Morning", time(6), 30, True, False)
    assert placement_place(travel, lift) is None
    assert placement_place(travel, Placement(run(), 0, "Morning", time(6), 40, False, False)) is None


def test_the_trade_offs_say_when_travel_sets_the_start():
    s = athlete(gym=15)
    schedule = Schedule(
        MONDAY,
        [
            Placement(run(), 1, "Morning", time(6), 40, False, False),
            Placement(strength(), 1, "Morning", time(7, 5), 60, True, False),
        ],
        [],
        [],
        [],
        0,
        True,
    )
    assert "Strength: full body on Tue at 7:05: 15 min to the gym after the easy run." in explain(s, schedule)
    # Later than it needs to be: nothing to say.
    later = Schedule(
        MONDAY,
        [schedule.placements[0], Placement(strength(), 1, "Morning", time(8), 60, True, False)],
        [],
        [],
        [],
        0,
        True,
    )
    assert not [n for n in explain(s, later) if "min to the gym" in n]


def test_a_season_with_travel_keeps_every_rule_and_solves_fast():
    s = Settings().model_copy(
        update={
            "travel_minutes": {Facility.POOL: 20, Facility.GYM: 15, Facility.TRACK: 10},
            "same_building": [(Facility.POOL, Facility.GYM)],
        }
    )
    previous = None
    weeks = season(s)
    for week in weeks:
        started = clock.perf_counter()
        schedule = plan_week(s, week, previous_week=previous)
        assert clock.perf_counter() - started < 5, week.number
        assert_hard_rules(s, schedule, day_before(previous))
        previous = schedule
    assert any(placement_place(s, p) for p in previous.placements) or len(weeks) < 3


def test_a_hard_swim_keeps_its_trips_too():
    # A hard swim keeps its trips like any other.
    s = athlete(pool=20)
    css = Session("swim-2", Sport.SWIM, "Threshold intervals (CSS)", 60, Intensity.HARD, key=True)
    placed = by_id(week_of(s, monday_only("6:00", "8:00"), css))
    assert minute_of(placed["swim-2"].start) >= 6 * 60 + 20


def test_dragging_strength_next_to_a_run_leaves_the_trip_and_a_refused_window_says_why():
    s = athlete(gym=15)
    easy = Placement(run(), 0, "Morning", time(6), 40, False, False)
    lift = Placement(strength(), 2, "Morning", time(7), 60, True, False)
    schedule = Schedule(MONDAY, [easy, lift], [], [], [], 0, True)
    thing = Movable("s:strength-1", lift.session.name, 2, lift.start, 60, placement=lift)
    gap = s.changeover_minutes
    roomy = Window(name="Morning", start=time(6), end=time(9))
    found = draft.slots(s, schedule, thing, 0, roomy, gap)
    # Before the run: 15 min to the gym after 6:00, and the run waits for the trip home and the changeover, to the
    # quarter hour. After it: 6:40, the changeover and 15 min to the gym, then the quarter hour.
    assert [(sl.start, sl.end) for sl in found] == [(time(6, 15), time(7, 15)), (time(7, 15), time(8, 15))]
    assert "moves to 7:45" in found[0].shifts
    windows = monday_only("6:00", "8:00")
    windows[2] = [Window(name="Morning", start=time(6), end=time(9))]
    targets = draft.targets(s, schedule, windows, thing, 0, gap)
    monday = next(t for t in targets if t.day == 0)
    assert not monday.ok
    assert monday.reason == "No room for the trip"
    assert monday.long_reason == "no room for the trip: 60 min and 15 min each way to the gym"
    # Without travel the same window takes it.
    near = athlete()
    assert [t for t in draft.targets(near, schedule, windows, thing, 0, gap) if t.day == 0][0].ok


def test_the_phones_move_sheet_says_in_the_days_row_when_the_trip_leaves_no_room():
    # Move… on a phone gives each day's reason in its row, travel's too (week_phone.move_days).
    s = athlete(gym=15)
    easy = Placement(run(), 0, "Morning", time(6), 40, False, False)
    lift = Placement(strength(), 2, "Morning", time(7), 60, True, False)
    schedule = Schedule(MONDAY, [easy, lift], [], [], [], 0, True)
    thing = Movable("s:strength-1", lift.session.name, 2, lift.start, 60, placement=lift)
    windows = monday_only("6:00", "8:00")
    windows[2] = [Window(name="Morning", start=time(6), end=time(9))]
    targets = draft.targets(s, schedule, windows, thing, 0, s.changeover_minutes)
    monday = next(r for r in week_phone.move_days(schedule, thing, targets, 0) if r["day"] == 0)
    assert (monday["kind"], monday["go"]) == ("no", False)
    assert monday["text"] == "No room for the trip: 60 min and 15 min each way to the gym"
