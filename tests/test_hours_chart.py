"""The Season page's weekly hours chart against the design's drawing (docs/design/screens/season.html)."""

from __future__ import annotations

from datetime import date, timedelta

from tri_planner.hours_chart import DESKTOP, PHONE, WeekHours, chart
from tri_planner.plan import Phase, Week

START = date(2026, 11, 30)
TODAY = date(2027, 2, 16)  # week 12
# The design's 28 weeks: hours planned, hours done (to week 12) and the test weeks.
PLANNED = [7, 8, 8.5, 9, 9.5, 10, 7, 10, 10.5, 11, 7.5, 11, 11.5, 12, 8, 12, 12.5, 13, 13.5, 9, 13.5, 14, 14.5, 9.5]
PLANNED += [14, 13, 9, 5]
DONE = [6.6, 8, 7.7, 6.5, 9.2, 10.2, 6.9, 9.3, 10.5, 10.6, 7.7, 2.2]
TESTS = {1, 6, 10, 14, 19}


def design_weeks() -> list[WeekHours]:
    weeks = []
    for i, hours in enumerate(PLANNED):
        week = Week(i, START + timedelta(weeks=i), Phase.BASE, hours, False, i == 27, i in TESTS)
        weeks.append(WeekHours(week, hours, DONE[i] if i < len(DONE) else None))
    return weeks


def test_desktop_chart_draws_the_design_geometry():
    c = chart(design_weeks(), TODAY, DESKTOP)
    assert [g["label"] for g in c["grid"]] == ["0", "4", "8", "12", "16 h"]
    assert [g["y"] for g in c["grid"]] == ["218", "166", "114", "62", "10"]
    first = c["columns"][0]
    assert first["planned"] == {"cls": "planned", "x": "38", "y": "127", "width": "33.7", "height": "91"}
    assert first["done"] == {"x": "40", "y": "132.2", "width": "29.7", "height": "85.8"}
    assert first["label"] == "1" and first["label_x"] == "54.9" and first["href"] == "/week/2026-11-30"
    assert c["columns"][1]["test"] == "M92.6 110 l-4 -7 h8 z"
    assert c["columns"][11]["done"]["y"] == "189.4"  # this week: done so far, under a solid planned bar
    assert c["columns"][11]["planned"]["cls"] == "planned"
    future = c["columns"][12]
    assert future["planned"]["cls"] == "planned future" and future["done"] is None
    assert c["columns"][27]["planned"] == {
        "cls": "planned future",
        "x": "1056.3",
        "y": "153",
        "width": "33.7",
        "height": "65",
    }
    assert c["today_x"] == "469.7"
    assert all(col["label"] for col in c["columns"])


def test_phone_chart_labels_every_fourth_week():
    c = chart(design_weeks(), TODAY, PHONE)
    assert c["columns"][0]["planned"] == {"cls": "planned", "x": "27", "y": "98.9", "width": "9.6", "height": "69.1"}
    assert c["columns"][0]["done"] == {"x": "28", "y": "102.8", "width": "7.6", "height": "65.2"}
    assert [col["label"] for col in c["columns"] if col["label"]] == ["1", "5", "9", "13", "17", "21", "25"]
    assert c["columns"][1]["test"] == "M43.4 85 l-4 -7 h8 z"
    assert c["today_x"] == "159.1"


def test_titles_say_planned_done_dropped_and_unplanned_weeks():
    weeks = design_weeks()
    weeks[0] = WeekHours(weeks[0].week, None, None)
    weeks[1] = WeekHours(weeks[1].week, 8, 8, dropped=2)
    weeks[20] = WeekHours(weeks[20].week, None, None)
    c = chart(weeks, TODAY, DESKTOP)
    assert c["columns"][0]["title"] == "Week 1, Nov 30: past, not planned"
    assert c["columns"][0]["planned"]["height"] == "91"  # the target until the week is planned
    assert c["columns"][1]["title"] == "Week 2, Dec 7: 8 h planned, 2 sessions dropped, 8 h done, test week"
    assert c["columns"][20]["title"] == "Week 21, Apr 19: 13.5 h target, not planned yet"


def test_scale_grows_past_16_hours_and_today_outside_the_plan_has_no_line():
    weeks = design_weeks()
    weeks[22] = WeekHours(weeks[22].week, 18.5, None)
    c = chart(weeks, date(2027, 7, 1), DESKTOP)
    assert [g["label"] for g in c["grid"]] == ["0", "5", "10", "15", "20 h"]
    assert c["today_x"] is None
    assert all(col["planned"]["cls"] == "planned" for col in c["columns"])
    # Only weeks with hours done get a done bar.
    assert sum(col["done"] is not None for col in c["columns"]) == len(DONE)


def test_a_long_season_labels_fewer_weeks():
    weeks = [WeekHours(Week(i, START + timedelta(weeks=i), Phase.BASE, 8, False, False), 8, None) for i in range(52)]
    desktop = chart(weeks, START, DESKTOP)
    phone = chart(weeks, START, PHONE)
    assert [col["label"] for col in desktop["columns"]][:3] == ["1", None, "3"]
    assert [col["label"] for col in phone["columns"] if col["label"]][:3] == ["1", "9", "17"]
