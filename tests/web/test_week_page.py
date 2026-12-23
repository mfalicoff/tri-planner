"""The Week page's helpers: the heading's dates, the overfull banner, blocked time in a window, a card's details."""

from datetime import date, time

from tri_planner.core.settings import Settings, Window
from tri_planner.planning.sessions import Intensity, Phase, Session, Sport, Week
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.web.week_view import _busy, overfull, week_card
from tri_planner.web.words import week_dates

MONDAY = date(2027, 3, 8)
WEEK = Week(index=14, start=MONDAY, phase=Phase.BASE, hours=12, recovery=False, race_week=False)


def _schedule(placements, dropped=()):
    return Schedule(MONDAY, list(placements), [], list(dropped), [], 0, True)


def test_the_heading_dates_name_the_month_once_or_both_months():
    assert week_dates(date(2027, 2, 22), date(2027, 2, 28)) == "February 22–28"
    assert week_dates(date(2027, 3, 29), date(2027, 4, 4)) == "March 29 – April 4"
    # The year only when it isn't this year, and each end's year across New Year.
    assert week_dates(date(2026, 12, 14), date(2026, 12, 20), 2026) == "December 14–20"
    assert week_dates(date(2026, 12, 14), date(2026, 12, 20), 2027) == "December 14–20, 2026"
    assert week_dates(date(2026, 11, 30), date(2026, 12, 6), 2027) == "November 30 – December 6, 2026"
    for this_year in (2026, 2027):
        assert week_dates(date(2026, 12, 28), date(2027, 1, 3), this_year) == "December 28, 2026 – January 3, 2027"


def test_an_overfull_week_lists_what_was_dropped_and_shortened():
    ride = Session("bike-1", Sport.BIKE, "Long ride", 195, key=True, long=True)
    swim = Session("swim-1", Sport.SWIM, "Technique and drills", 45)
    banner = overfull(_schedule([Placement(ride, 5, "Morning", time(7), 156, True, True)], [swim]), WEEK)
    assert banner is not None
    assert banner["lines"] == [
        ("Dropped", "technique and drills, 45 min"),
        ("Shortened", "long ride, 3 h 15 to 2 h 36 (80%)"),
    ]
    assert banner["text"] == "What else is on this week leaves 2.6 h of the 12 h planned."


def test_a_week_that_fits_or_was_shortened_by_a_marked_change_has_no_banner():
    ride = Session("bike-3", Sport.BIKE, "Cadence and recovery", 60)
    assert overfull(_schedule([Placement(ride, 3, "Evening", time(19), 60, True, False)]), WEEK) is None
    marked = Placement(ride, 3, "Evening", time(20, 10), 50, True, True, mark="Shorter", mark_from="was 60 min")
    assert overfull(_schedule([marked]), WEEK) is None


def test_blocked_time_in_a_window_is_named_by_its_label():
    evening = Window(name="Evening", start=time(17, 30), end=time(21))
    weekend = Window(name="Morning", start=time(7), end=time(12))
    assert _busy(FixedEvent(3, time(17, 30), 90, FixedKind.BLOCKED, "Blocked"), evening) == "Busy until 19:00"
    assert _busy(FixedEvent(5, time(9, 45), 615, FixedKind.BLOCKED, "Away"), weekend) == "Away from 9:45"
    assert _busy(FixedEvent(5, time(7), 300, FixedKind.BLOCKED, "Away"), weekend) == "Away"


def test_a_card_says_where_how_long_and_how_to_fuel():
    settings = Settings()
    ride = Session("bike-1", Sport.BIKE, "Long ride", 180, key=True, long=True)
    card = week_card(settings, Placement(ride, 5, "Morning", time(8), 180, True, False))
    assert card["duration"] == "3 h" and card["icon"] == "indoor" and card["fuel"]
    hills = Session("run-2", Sport.RUN, "Hill repeats", 50, Intensity.HARD)
    card = week_card(settings, Placement(hills, 4, "Morning", time(6), 50, False, False))
    assert card == {**card, "duration": "50 min", "place": "Outdoors", "hard": True, "fuel": None}
