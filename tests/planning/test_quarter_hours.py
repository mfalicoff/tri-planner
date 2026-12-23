"""The planner starts sessions on the quarter hour (MAZ-473), so planned times read well in a calendar: :00, :15,
:30 or :45. A start fixed by something else (an other activity or blocked time with the changeover, a window that
opens off the quarter hour) is used as it is only when the quarter hour after it leaves no room; a start the
athlete chose stays. Synthetic data only."""

from datetime import date, time

from rules import assert_hard_rules, assert_quarter_hours

from tri_planner.core.settings import Settings, TimeRange, Window, parse_clock
from tri_planner.planning.options import GRID, _grid_starts
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import FixedEvent, FixedKind, Pin, ScheduleRequest, minute_of

WEEK = date(2027, 3, 1)


def at(text: str) -> int:
    return minute_of(parse_clock(text))


def span(a: str, b: str) -> TimeRange:
    return TimeRange(start=parse_clock(a), end=parse_clock(b))


def lift(sid: str = "strength-1", minutes: int = 50) -> Session:
    """Upper-body strength: the gym is open all evening by default."""
    return Session(sid, Sport.STRENGTH, "Strength: upper", minutes, Intensity.EASY)


def evenings(start: str, end: str) -> list[list[Window]]:
    return [[Window(name="Evening", start=parse_clock(start), end=parse_clock(end))] for _ in range(7)]


def test_starts_are_on_the_quarter_hour():
    assert GRID == 15
    assert _grid_starts([span("6:10", "8:00")], 45) == [at("6:15"), at("6:30"), at("6:45"), at("7:00"), at("7:15")]


def test_an_opening_off_the_quarter_hour_is_used_only_when_the_quarter_hour_leaves_no_room():
    assert _grid_starts([span("6:10", "7:00")], 50) == [at("6:10")]
    assert at("6:10") not in _grid_starts([span("6:10", "7:15")], 50)


def test_the_end_of_something_fixed_is_used_only_when_the_quarter_hour_leaves_no_room():
    busy = [(at("17:00"), at("18:05"))]  # an activity to 17:55, with the changeover
    assert at("18:05") in _grid_starts([span("17:00", "19:00")], 50, busy)
    assert at("18:05") not in _grid_starts([span("17:00", "19:30")], 50, busy)
    # With a trip to the place after it.
    assert at("18:35") in _grid_starts([span("17:00", "19:25")], 50, busy, (0, 30))
    # Room on the quarter hour before the next fixed thing: that's taken.
    later = busy + [(at("19:10"), at("20:00"))]
    assert at("18:05") not in _grid_starts([span("17:00", "21:00")], 50, later)
    tight = busy + [(at("19:00"), at("20:00"))]
    assert at("18:05") in _grid_starts([span("17:00", "21:00")], 50, tight)


def test_a_chosen_start_stays_off_the_quarter_hour():
    assert at("6:35") in _grid_starts([span("6:00", "8:00")], 45, at=at("6:35"))
    assert at("7:35") not in _grid_starts([span("6:00", "8:00")], 45, at=at("7:35"))  # it doesn't fit


def test_the_solver_starts_on_the_quarter_hour_and_after_an_activity_when_only_that_fits():
    settings = Settings(activities=[])
    windows = evenings("17:00", "19:00")
    # Blocked time to 17:55 each day but Sunday: with the changeover the quarter hour after it, 18:15, leaves no room
    # for 50 minutes before 19:00, so the session starts at 18:05; on Sunday it starts on the quarter hour.
    fixed = [FixedEvent(d, time(17), 55, FixedKind.BLOCKED, "Busy") for d in range(6)]
    sessions = [lift(f"strength-{i}") for i in range(1, 4)]
    req = ScheduleRequest(WEEK, sessions, windows=windows, fixed=fixed)
    schedule = solve(settings, req)
    assert len(schedule.placements) == 3
    for p in schedule.placements:
        assert minute_of(p.start) == (at("18:05") if p.day < 6 else minute_of(p.start) // GRID * GRID)
    assert_hard_rules(settings, schedule, windows=windows)
    # Without the blocked time, all on the quarter hour.
    free = solve(settings, ScheduleRequest(WEEK, sessions, windows=windows))
    assert {minute_of(p.start) % GRID for p in free.placements} == {0}
    assert_quarter_hours(settings, free, windows)


def test_a_pin_off_the_quarter_hour_is_kept_where_the_athlete_put_it():
    settings = Settings(activities=[])
    windows = evenings("17:00", "20:00")
    pin = Pin(2, "Evening", time(17, 35))
    req = ScheduleRequest(WEEK, [lift()], windows=windows, pinned={"strength-1": pin})
    (p,) = solve(settings, req).placements
    assert (p.day, p.start) == (2, time(17, 35))
