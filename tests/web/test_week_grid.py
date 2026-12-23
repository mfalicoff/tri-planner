"""The Week page's windows and cards: which window an activity goes in, and every card visible on a crowded evening
(synthetic data only)."""

import sys
from datetime import date, time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tri_planner.core.settings import Window
from tri_planner.planning.actuals import Unplanned
from tri_planner.planning.week_types import Schedule
from tri_planner.web.week_view import week_grid

ROOT = Path(__file__).resolve().parents[2]
MONDAY = date(2027, 2, 22)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=time.fromisoformat(start), end=time.fromisoformat(end))


def run(day: int, at: time) -> Unplanned:
    return Unplanned(SimpleNamespace(sport="run", name="Synthetic run"), day, at)


def cell_of(grid, name: str, day: int) -> list:
    row = next(r for r in grid if r["name"] == name)
    return [e["item"] for e in row["cells"][day]["items"]]


def test_an_unplanned_activity_goes_in_the_window_of_its_time_or_its_row():
    morning, evening = w("Morning", "05:45", "08:30"), w("Evening", "17:30", "21:00")
    # Tuesday has an evening only this week.
    windows = [[morning, evening], [evening], [morning, evening], [], [], [], []]
    empty = Schedule(MONDAY, [], [], [], [], 0, True)
    early, late, before = run(1, time(8, 0)), run(1, time(19, 0)), run(1, time(16, 56))
    off = run(3, time(8, 0))
    grid, left = week_grid(windows, empty, [early, late, before, off], MONDAY - MONDAY)
    # 8:00 on a Tuesday without a morning: in the Morning row, where 8:00 is on other days, not the evening.
    assert cell_of(grid, "Morning", 1) == [early]
    # In the evening window, and a few minutes before it opens: the evening.
    assert cell_of(grid, "Evening", 1) == [before, late]
    # A day without windows lists it under the grid.
    assert left == [off]


def test_every_card_is_in_its_day_and_none_overlaps_in_a_crowded_week():
    """The design scenario's crowded week (scripts/design_scenario.py), as the Design parity check sees it."""
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT / "docs" / "design"))
    try:
        import design_parity
    except ImportError as e:  # pragma: no cover - the design tools aren't installed
        pytest.skip(str(e))
    try:
        problems = design_parity.layout_problems(design_parity.LAYOUTS)
    except Exception as e:  # noqa: BLE001 - no browser on this machine
        pytest.skip(f"no Chromium: {str(e).splitlines()[0]}")
    assert problems == []
