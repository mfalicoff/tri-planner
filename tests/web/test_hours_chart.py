"""The Season page's weekly hours chart, stacked by sport, against the design's drawing
(docs/design/screens/season.html)."""

from __future__ import annotations

from datetime import date, timedelta

from tri_planner.planning.sessions import Phase, Week
from tri_planner.web.hours_chart import DESKTOP, PHONE, STACK, WeekHours, chart, hours_row

START = date(2026, 11, 30)
TODAY = date(2027, 2, 16)  # week 12
# 28 weeks: hours planned, hours done (to week 12) and the test weeks.
PLANNED = [7, 8, 8.5, 9, 9.5, 10, 7, 10, 10.5, 11, 7.5, 11, 11.5, 12, 8, 12, 12.5, 13, 13.5, 9, 13.5, 14, 14.5, 9.5]
PLANNED += [14, 13, 9, 5]
DONE = [6.6, 8, 7.7, 6.5, 9.2, 10.2, 6.9, 9.3, 10.5, 10.6, 7.7, 2.2]
TESTS = {1, 6, 10, 14, 19}


def split(hours: float, strength: float = 0) -> dict[str, float]:
    """Hours as minutes per sport: a quarter swimming, half riding, a quarter running, and strength."""
    m = hours * 60
    return {"swim": m / 4, "bike": m / 2, "run": m / 4, "strength": strength * 60}


def design_weeks() -> list[WeekHours]:
    weeks = []
    for i, hours in enumerate(PLANNED):
        week = Week(i, START + timedelta(weeks=i), Phase.BASE, hours, False, i == 27, i in TESTS)
        done = split(DONE[i]) if i < len(DONE) else None
        weeks.append(WeekHours(week, split(hours), done))
    return weeks


def test_a_week_with_hours_done_stacks_them_inside_the_planned_outline():
    c = chart(design_weeks(), TODAY, DESKTOP)
    assert [g["label"] for g in c["grid"]] == ["0", "4", "8", "12", "16 h"]
    assert [g["y"] for g in c["grid"]] == ["218", "166", "114", "62", "10"]
    first = c["columns"][0]
    assert first["planned"] == {"cls": "planned", "x": "38", "y": "127", "width": "33.7", "height": "91"}
    assert first["ahead"] == [] and first["planned_strength"] is None
    # Bike at the bottom, then swim and run; a 2-unit gap between two sports, none on top.
    done = first["done"]
    assert [s["sport"] for s in done] == ["bike", "swim", "run"]
    assert [s["cls"] for s in done] == ["seg done s-bike", "seg done s-swim", "seg done s-run"]
    assert [(s["y"], s["height"]) for s in done] == [("177.1", "40.9"), ("155.7", "19.4"), ("132.2", "21.5")]
    assert {s["x"] for s in done} == {"40"} and {s["width"] for s in done} == {"29.7"}
    assert first["label"] == "1" and first["label_x"] == "54.9" and first["href"] == "/week/2026-11-30"
    assert c["columns"][1]["test"] == "M92.6 110 l-4 -7 h8 z"
    assert c["columns"][11]["planned"]["cls"] == "planned"  # this week: done so far, inside the outline
    assert c["columns"][11]["done"][-1]["y"] == "189.4"
    assert c["today_x"] == "469.7"
    assert all(col["label"] for col in c["columns"])


def test_a_week_ahead_is_its_plan_stacked_in_lighter_colours():
    c = chart(design_weeks(), TODAY, DESKTOP)
    future = c["columns"][12]
    assert future["planned"] is None and future["done"] == []
    assert [s["cls"] for s in future["ahead"]] == ["seg ahead s-bike", "seg ahead s-swim", "seg ahead s-run"]
    last = c["columns"][27]["ahead"]
    assert last[0]["x"] == "1056.3" and last[0]["width"] == "33.7"
    assert last[-1]["y"] == "153"  # the top of the plan: 5 h


def test_strength_sits_on_top_and_stays_out_of_the_weekly_hours():
    weeks = design_weeks()
    w = weeks[0].week
    weeks[0] = WeekHours(w, split(7, strength=1.5), {**split(6), "strength": 45})
    weeks[20] = WeekHours(weeks[20].week, split(13.5, strength=1), None)
    c = chart(weeks, TODAY, DESKTOP)
    first = c["columns"][0]
    # The outline holds everything planned (8.5 h), its strength striped at the top, apart from the 7 weekly hours.
    assert first["planned"]["y"] == "107.5"
    assert first["planned_strength"] == {"x": "38", "y": "107.5", "width": "33.7", "height": "17.5"}
    assert [s["sport"] for s in first["done"]] == ["bike", "swim", "run", "strength"]
    assert first["done"][2]["y"] == "142"  # 6 h is at 140: the run leaves a 2-unit gap under the strength
    assert first["title"] == (
        "Week 1, Nov 30: planned 7 h: swim 1 h 45, bike 3 h 30, run 1 h 45; strength 1 h 30, not counted. "
        "Done 6 h: swim 1 h 30, bike 3 h, run 1 h 30; strength 45 min, not counted"
    )
    assert c["columns"][20]["ahead"][-1]["sport"] == "strength"


def test_the_bike_and_run_colours_are_never_next_to_each_other():
    assert STACK == ("bike", "swim", "run", "strength")


def test_a_sport_too_short_to_show_is_left_out_of_the_stack_not_the_title():
    weeks = design_weeks()
    weeks[0] = WeekHours(weeks[0].week, split(7), {"swim": 1, "bike": 300, "run": 60})
    col = chart(weeks, TODAY, PHONE)["columns"][0]
    assert [s["sport"] for s in col["done"]] == ["bike", "run"]
    assert "Done 6 h 01: swim 1 min, bike 5 h, run 1 h" in col["title"]


def test_phone_chart_labels_every_fourth_week():
    c = chart(design_weeks(), TODAY, PHONE)
    assert c["columns"][0]["planned"] == {"cls": "planned", "x": "27", "y": "98.9", "width": "9.6", "height": "69.1"}
    assert {s["x"] for s in c["columns"][0]["done"]} == {"28"}
    assert {s["width"] for s in c["columns"][0]["done"]} == {"7.6"}
    assert [col["label"] for col in c["columns"] if col["label"]] == ["1", "5", "9", "13", "17", "21", "25"]
    assert c["columns"][1]["test"] == "M43.4 85 l-4 -7 h8 z"
    assert c["today_x"] == "159.1"


def test_titles_say_planned_done_dropped_and_unplanned_weeks():
    weeks = design_weeks()
    weeks[0] = WeekHours(weeks[0].week, None, None)
    weeks[1] = WeekHours(weeks[1].week, split(8), split(8), dropped=2)
    weeks[20] = WeekHours(weeks[20].week, None, None)
    c = chart(weeks, TODAY, DESKTOP)
    assert c["columns"][0]["title"] == "Week 1, Nov 30: past, not planned"
    assert c["columns"][0]["planned"]["height"] == "91"  # the target until the week is planned
    assert c["columns"][1]["title"] == (
        "Week 2, Dec 7: planned 8 h: swim 2 h, bike 4 h, run 2 h, 2 sessions dropped. "
        "Done 8 h: swim 2 h, bike 4 h, run 2 h. Test week"
    )
    assert c["columns"][20]["title"] == "Week 21, Apr 19: 13 h 30 target, not planned yet"
    assert c["columns"][20]["planned"]["cls"] == "planned future" and c["columns"][20]["ahead"] == []


def test_scale_grows_past_16_hours_and_today_outside_the_plan_has_no_line():
    weeks = design_weeks()
    weeks[22] = WeekHours(weeks[22].week, split(17, strength=1.5), None)
    c = chart(weeks, date(2027, 7, 1), DESKTOP)
    assert [g["label"] for g in c["grid"]] == ["0", "5", "10", "15", "20 h"]  # strength counts for the scale
    assert c["today_x"] is None
    # Only weeks with hours done get a done stack; the others are past, so outlined, not ahead.
    assert sum(bool(col["done"]) for col in c["columns"]) == len(DONE)
    assert all(col["planned"]["cls"] == "planned" and not col["ahead"] for col in c["columns"])


def test_a_long_season_labels_fewer_weeks():
    weeks = [
        WeekHours(Week(i, START + timedelta(weeks=i), Phase.BASE, 8, False, False), split(8), None) for i in range(52)
    ]
    desktop = chart(weeks, START, DESKTOP)
    phone = chart(weeks, START, PHONE)
    assert [col["label"] for col in desktop["columns"]][:3] == ["1", None, "3"]
    assert [col["label"] for col in phone["columns"] if col["label"]][:3] == ["1", "9", "17"]


def test_the_table_view_gives_done_of_planned_per_sport():
    weeks = design_weeks()
    weeks[0] = WeekHours(weeks[0].week, split(8, strength=1), {**split(6), "strength": 30})
    weeks[1] = WeekHours(weeks[1].week, None, None)
    assert hours_row(weeks[0], current=True)["cells"] == [
        ("1.5", "2"),
        ("3", "4"),
        ("1.5", "2"),
        ("6", "8"),
        ("0.5", "1"),
    ]
    assert hours_row(weeks[1])["cells"] == [None, None, None, (None, "8"), None]  # the target, not solved
    assert hours_row(weeks[13])["cells"][3] == (None, "12")  # ahead: planned only
