from datetime import date

import pytest

from tri_planner.core.settings import DistanceUnit, Settings
from tri_planner.core.zones import format_pace, parse_pace, zones
from tri_planner.planning.plan import season
from tri_planner.planning.races import FULL, HALF, OLYMPIC, SPRINT, custom_triathlon, estimate, flat_speed_mps
from tri_planner.web.goal_view import race_estimate
from tri_planner.web.thresholds_form import threshold_fields, thresholds_from_form, thresholds_note

# The design's invented athlete: FTP 245 W, run threshold 4:45 /km, CSS 1:52 /100 m, 74 kg.
ATHLETE = {"ftp_w": 245, "run_threshold_s_per_km": 285, "swim_css_s_per_100m": 112, "body_weight_kg": 74}


def test_no_zones_without_thresholds():
    assert zones(Settings()) is None


def test_zones_from_ftp_threshold_pace_and_css():
    rows = zones(Settings(**ATHLETE))
    assert [(z.number, z.name) for z in rows] == [
        (1, "Recovery"), (2, "Endurance"), (3, "Tempo"), (4, "Threshold"), (5, "VO2 max"),
    ]  # fmt: skip
    # Coggan power zones: 55, 75, 90 and 105% of FTP.
    assert [z.bike for z in rows] == ["under 135 W", "135–183 W", "184–219 W", "220–257 W", "over 257 W"]
    # Friel run pace zones: 129, 114, 106 and 99% of threshold pace.
    assert [z.run for z in rows] == ["slower than 6:08", "5:26–6:08", "5:03–5:25", "4:42–5:02", "faster than 4:42"]
    # CSS zones as in the design: CSS + 18, + 7, + 3 and − 2 s.
    assert [z.swim for z in rows] == ["slower than 2:10", "2:00–2:10", "1:56–1:59", "1:50–1:55", "faster than 1:50"]


def test_bike_zones_from_threshold_heart_rate_without_ftp():
    rows = zones(Settings(threshold_hr=170))
    assert [z.bike for z in rows] == ["under 116 bpm", "116–140 bpm", "141–159 bpm", "160–178 bpm", "over 178 bpm"]
    assert {z.run for z in rows} == {"–"} and {z.swim for z in rows} == {"–"}


def test_run_zones_in_miles():
    rows = zones(Settings(run_threshold_s_per_km=285, distance_unit=DistanceUnit.MILES))
    assert rows[3].run == "7:34–8:06"  # threshold 7:39 /mi


def test_paces():
    assert format_pace(285) == "4:45" and format_pace(59.6) == "1:00"
    assert parse_pace("4:45") == 285 and parse_pace(" ") is None
    for bad in ("4", "4:5", "4:60", "a:bc"):
        with pytest.raises(ValueError):
            parse_pace(bad)


def test_flat_speed_from_power():
    # About 33 km/h at 190 W for an 84 kg rider and bike on aero bars, and more power always goes faster.
    assert flat_speed_mps(190, 84) * 3.6 == pytest.approx(33, abs=1.5)
    assert flat_speed_mps(250, 84) > flat_speed_mps(190, 84) > flat_speed_mps(190, 100)


def test_estimate_from_thresholds():
    result = estimate(HALF, Settings(**ATHLETE))
    swim, t1, bike, t2, run = result.legs
    assert swim.swim_pace_s_per_100m == 121 and swim.seconds == 2300  # 1.9 km at 2:01, to 10 s
    assert (t1.seconds, t2.seconds) == (240, 180)
    assert bike.watts == pytest.approx(188.65) and 30 < bike.speed_kmh < 36
    assert run.run_pace_s_per_km == pytest.approx(316.7, abs=0.1) and run.seconds == 6680
    assert result.seconds == sum(leg.seconds for leg in result.legs)
    assert result.from_thresholds and not result.missing()


def test_estimate_without_thresholds_uses_typical_paces():
    result = estimate(HALF, Settings())
    assert not result.from_thresholds and [s.value for s in result.missing()] == ["swim", "bike", "run"]
    assert result.seconds == pytest.approx(HALF.typical_minutes() * 60, abs=30)


def test_longer_races_are_held_further_below_threshold():
    efforts = [r.effort for r in (SPRINT, OLYMPIC, HALF, FULL)]
    assert [e.bike_ftp for e in efforts] == sorted((e.bike_ftp for e in efforts), reverse=True)
    assert [e.run_threshold for e in efforts] == sorted((e.run_threshold for e in efforts), reverse=True)
    assert [e.swim_css_plus_s for e in efforts] == sorted(e.swim_css_plus_s for e in efforts)
    custom = custom_triathlon(1.9, 90, 21.1).effort
    assert (custom.bike_ftp, custom.run_threshold, custom.swim_css_plus_s) == (0.77, 0.9, 9)


def test_race_estimate_rows_badge_and_notes():
    settings = Settings(**ATHLETE, goal_seconds=6 * 3600, thresholds_updated=date(2027, 1, 30))
    shown = race_estimate(settings, HALF, season(settings), date(2027, 1, 6))
    assert [r["name"] for r in shown["rows"]] == ["Swim", "T1", "Bike", "T2", "Run"]
    assert shown["rows"][0]["pace"] == "2:01 /100 m" and shown["rows"][4]["pace"] == "5:17 /km"
    assert shown["rows"][2]["pace"].startswith("190 W · ")
    assert shown["badge"][0] == "good" and shown["badge"][1].endswith("min under goal")
    assert shown["source"] == " after week 8's tests"
    assert shown["assumes"] == (
        "the swim at CSS + 9 s, the bike at 77% of FTP on a flat course, and the run at 90% of threshold pace"
    )
    slow = race_estimate(Settings(**ATHLETE, goal_seconds=4 * 3600), HALF, season(Settings()), date(2027, 1, 6))
    assert slow["badge"][0] == "warn" and "over goal" in slow["badge"][1]
    partial = race_estimate(Settings(ftp_w=245), HALF, season(Settings()), date(2027, 1, 6))
    assert partial["missing"] == "swim and run" and partial["rows"][0]["pace"] == "Typical"


def test_thresholds_form_dates_a_change_and_keeps_an_unchanged_pace():
    current = Settings(run_threshold_s_per_km=285, distance_unit=DistanceUnit.MILES)
    shown = threshold_fields(current)
    form = {"thresholds_shown": "1", "run_pace": shown["run_pace"], "css": "", "ftp": "", "threshold_hr": ""}
    assert thresholds_from_form(current, form, date(2027, 1, 30))["run_threshold_s_per_km"] == 285
    assert "thresholds_updated" not in thresholds_from_form(current, form, date(2027, 1, 30))
    form.update({"ftp": "250", "css": "1:50"})
    values = thresholds_from_form(current, form, date(2027, 1, 30))
    assert values["ftp_w"] == 250 and values["swim_css_s_per_100m"] == 110
    assert values["thresholds_updated"] == date(2027, 1, 30)
    assert thresholds_from_form(current, {}, date(2027, 1, 30)) == {}
    with pytest.raises(ValueError):
        thresholds_from_form(current, {**form, "ftp": "2.5"}, date(2027, 1, 30))


def test_thresholds_note():
    weeks = season(Settings())
    assert thresholds_note(Settings(), weeks) == ""
    assert thresholds_note(Settings(ftp_w=245, thresholds_updated=date(2027, 1, 30)), weeks) == "From week 8's tests"
    assert thresholds_note(Settings(ftp_w=245, thresholds_updated=date(2027, 2, 3)), weeks) == "Set Feb 3"
    # Each named when they don't come from the same place, or when one has no known date.
    dates = {"ftp_w": date(2027, 1, 26), "run_threshold_s_per_km": date(2027, 1, 29)}
    mixed = Settings(**ATHLETE, threshold_dates=dates | {"swim_css_s_per_100m": date(2027, 2, 3)})
    assert thresholds_note(mixed, weeks) == "FTP and run threshold from week 8's tests; CSS set Feb 3"
    assert thresholds_note(Settings(**ATHLETE, threshold_dates=dates), weeks) == (
        "FTP and run threshold from week 8's tests"
    )
    assert thresholds_note(Settings(**ATHLETE), weeks) == ""
