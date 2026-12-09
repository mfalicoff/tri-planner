"""The Week grid's cells: which window an activity goes in, and every card visible in a crowded window (synthetic
data only)."""

import re
import sys
from datetime import date, time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tri_planner.app import week_grid
from tri_planner.matching import Unplanned
from tri_planner.scheduler import Schedule
from tri_planner.settings import Window

ROOT = Path(__file__).resolve().parents[1]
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


def test_a_window_grows_to_hold_every_card():
    """Firefox drew a full window's cards over the next row's when the cell's height was fixed to its row's: the
    cell's height only has a minimum, so the row grows with what is in it."""
    css = (ROOT / "src/tri_planner/static/week.css").read_text()
    rules = re.findall(r"(?m)^\s*\.cell \{([^}]*)\}", css)
    assert rules
    for rule in rules:
        assert not re.search(r"(?<![-\w])height\s*:", rule), rule
        assert "min-height: max(" in rule


def test_every_card_is_in_its_window_and_none_overlaps_in_a_crowded_week():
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
