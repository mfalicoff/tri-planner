"""A finished workout's stats (`workout_stats`) and the pages that show them. Synthetic recordings only."""

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from jinja2 import Environment, FileSystemLoader
from signin import sign_in

from tri_planner.core import zones
from tri_planner.core.pool import Pool, PoolUnit
from tri_planner.core.settings import Settings
from tri_planner.planning import workouts
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import season
from tri_planner.planning.races import RaceEffort
from tri_planner.planning.sessions import Sport
from tri_planner.replanning.service import ensure_solved
from tri_planner.sources import hr_zones, macrofactor
from tri_planner.storage.store import Store
from tri_planner.training import workout_stats
from tri_planner.web.app import create_app

NO_HEART_RATE = 255  # what a FIT file holds when the watch had none
START = datetime(2027, 1, 11, 7, tzinfo=UTC)


def samples(seconds: int, **columns) -> list[dict]:
    """A record a second; each column is a number or a function of the second."""
    return [
        {"timestamp": START + timedelta(seconds=i)}
        | {name: value(i) if callable(value) else value for name, value in columns.items()}
        for i in range(seconds)
    ]


def activity(sport: str, minutes: float, metres: float | None = None, sid: str = "1", start=START, **more) -> Activity:
    return Activity("garmin", sid, sport, sport, None, start, minutes * 60, metres, utc_offset_min=0, **more)


def stats_of(tmp_path, a: Activity, fit: bytes | None, settings: Settings) -> workout_stats.Stats:
    store = Store(tmp_path / "t.db")
    macrofactor.ensure_tables(store)
    store.save_activity(a, fit)
    return workout_stats.stats(store, a, settings)


def tile(stats: workout_stats.Stats, label: str) -> workout_stats.Tile | None:
    return next((t for t in stats.tiles if t.label == label), None)


# The recording


def test_pauses_long_gaps_and_the_recovery_are_not_training():
    rows = samples(600, heart_rate=140, distance=lambda i: i * 3.0)
    del rows[100:160]  # a minute without records: a pause
    timer = [(START + timedelta(seconds=300), True), (START + timedelta(seconds=360), False)]
    timer.append((START + timedelta(seconds=540), True))  # stopped for good; the watch recorded another minute
    r = workout_stats.read(fit_file(rows, timer=timer))
    assert r.seconds == 540 - 61 - 60


def test_a_file_that_is_not_fit_or_holds_no_records_reads_as_nothing():
    assert workout_stats.read(b"not a FIT file") is None
    assert workout_stats.read(fit_file([], session={"timestamp": START, "total_distance": 1000})) is None


def test_records_seconds_apart_hold_their_values_and_distance_is_drawn_between():
    r = workout_stats.read(fit_file(samples(31, heart_rate=150, distance=lambda i: i * 4.0)[::5]))
    assert r.seconds == 31
    assert r.distance[7] == pytest.approx(28)


# The measures


def recording(**columns) -> workout_stats.Recording:
    n = len(next(iter(columns.values())))
    return workout_stats.Recording(seconds=n, **{k: tuple(v) for k, v in columns.items()})


def test_drift_is_what_each_heartbeat_lost_in_the_second_half():
    # Ten minutes of warm-up and the last five are left out: heart rate still rising, or already falling.
    r = recording(speed=[3.0] * 3900, hr=[110.0] * 600 + [140.0] * 1500 + [147.0] * 1500 + [120.0] * 300)
    assert workout_stats.drift(r, "run") == pytest.approx(1 - 140 / 147)
    even = recording(speed=[3.0] * 3600, hr=[140.0] * 1800 + [147.0] * 1800)
    assert workout_stats.efficiency(even, "run") == pytest.approx(3.0 * 60 / 143.5)


def test_drift_needs_a_long_steady_effort():
    assert workout_stats.drift(recording(speed=[3.0] * 2000, hr=[140.0] * 2000), "run") is None  # 18 min between
    faster = [2.9] * 2000 + [3.1] * 1900  # steady minutes, but not the same effort in both halves
    assert workout_stats.drift(recording(speed=faster, hr=[140.0] * 3900), "run") is None
    intervals = [250.0 if i // 240 % 2 else 120.0 for i in range(3600)]
    assert workout_stats.drift(recording(power=intervals, hr=[140.0] * 3600), "bike") is None
    assert workout_stats.drift(recording(speed=[3.0] * 3600), "run") is None  # no heart rate


def test_climbing_ignores_the_noise():
    noisy = [100 + (i % 2) * 2 for i in range(600)]
    assert workout_stats.climbed(noisy) == 0
    assert workout_stats.climbed([100 + i / 10 for i in range(601)]) == pytest.approx(60, abs=3)


def test_best_efforts():
    power = [150.0] * 600 + [300.0] * 60 + [150.0] * 600
    assert workout_stats.best_average(power, 60) == 300
    assert workout_stats.best_average(power, 2000) is None
    course, d = [], 0.0
    for i in range(1200):
        course.append(d)
        d += 5.0 if 400 <= i < 600 else 2.5
    assert workout_stats.fastest(course, 1000) == 200
    assert workout_stats.fastest(course, 10000) is None


@pytest.mark.parametrize(
    ("value", "bounds", "lower", "zone"),
    [
        (135, (135, 184, 220, 257), False, 1),  # a boundary starts the harder zone
        (257, (135, 184, 220, 257), False, 3),  # the last one ends zone 4
        (258, (135, 184, 220, 257), False, 4),
        (130, (130, 119, 115, 110), True, 1),
        (110, (130, 119, 115, 110), True, 3),
        (109, (130, 119, 115, 110), True, 4),
    ],
)
def test_zones_split_where_settings_shows_them(value, bounds, lower, zone):
    assert workout_stats._zone(value, bounds, lower) == zone


# What is shown


def test_a_swim_counts_the_time_swum_and_shows_its_rests(tmp_path):
    laps = []
    for _ in range(4):
        laps.append({"total_timer_time": 224, "total_distance": 200, "intensity": 0})
        laps.append({"total_timer_time": 30, "total_distance": 0, "intensity": 1})
    fit = fit_file(samples(4 * 254, heart_rate=140), laps=laps)
    s = stats_of(tmp_path, activity("swim", 4 * 254 / 60, 800), fit, Settings(swim_css_s_per_100m=112))
    assert (tile(s, "Pace").value, tile(s, "Pace").unit) == ("1:52", "/100 m")
    assert len(s.laps) == 4 and all(row.rest == "0:30" and row.pace == "1:52 /100 m" for row in s.laps)
    assert [z.percent for z in s.zones[0].rows] == [0, 0, 0, 100, 0]
    assert [p["title"] for p in s.charts["desktop"]["panels"]] == ["Heart rate, bpm"]


def test_a_yard_pool_shows_its_swims_in_yards(tmp_path):
    lap = {"total_timer_time": 200, "total_distance": 182.88, "intensity": 0}  # 200 yd at 1:40 /100 yd
    fit = fit_file(samples(800, heart_rate=140), laps=[lap] * 4)
    settings = Settings(swim_css_s_per_100m=109, pool=Pool(length=25, unit=PoolUnit.YARDS))
    s = stats_of(tmp_path, activity("swim", 800 / 60, 4 * 182.88), fit, settings)
    assert (tile(s, "Distance").value, tile(s, "Distance").unit) == ("800", "yd")
    assert (tile(s, "Pace").value, tile(s, "Pace").unit) == ("1:40", "/100 yd")
    assert all((row.distance, row.pace) == ("200 yd", "1:40 /100 yd") for row in s.laps)
    assert s.zones[0].basis == "By pace of each lap, CSS 1:40 /100 yd"
    assert [z.percent for z in s.zones[0].rows] == [0, 0, 0, 100, 0]


def test_a_run_recorded_as_one_lap_is_split_and_its_pace_is_drawn_faster_up(tmp_path):
    fit = fit_file(samples(1801, heart_rate=150, speed=3.0, distance=lambda i: i * 3.0, cadence=85))
    s = stats_of(tmp_path, activity("run", 30, 5400), fit, Settings(run_threshold_s_per_km=285))
    assert s.lap_title == "Splits" and len(s.laps) == 6
    assert s.laps[0].pace == "5:33 /km" and s.laps[-1].distance == "0.39 km"
    assert tile(s, "Cadence").value == "170"
    assert [b.label for b in s.bests] == ["1 km", "5 km"]
    assert sum(z.percent for z in s.zones[0].rows) == 100


def test_the_values_under_the_pointer_are_the_ones_drawn(tmp_path):
    rows = samples(1801, heart_rate=lambda i: 140 if i < 900 else 150, speed=3.0, distance=lambda i: i * 3.0)
    settings = Settings(run_threshold_s_per_km=285)
    charts = stats_of(tmp_path, activity("run", 30, 5400), fit_file(rows), settings).charts
    points = charts["points"]
    assert [r["name"] for r in points["rows"]] == ["Pace", "Heart rate"]
    pace, heart = (r["values"] for r in points["rows"])
    assert pace[60] == "5:33 /km" and (heart[10], heart[-10]) == ("140 bpm", "150 bpm")
    assert points["at"][120] == "15:04" and points["far"][120] == "2.71 km"
    # Each size of the chart has a height for every point it says a value at.
    for size in ("desktop", "phone"):
        assert all(len(p["ys"]) == len(points["at"]) for p in charts[size]["panels"])


def test_a_point_without_a_value_says_so():
    r = recording(power=[200.0] * 1500, hr=[140.0] * 600 + [None] * 300 + [140.0] * 600)
    charts = workout_stats._charts(r, "bike", Settings())
    heart = next(row for row in charts["points"]["rows"] if row["name"] == "Heart rate")
    drawn = next(p for p in charts["phone"]["panels"] if p["css"] == "heart")
    assert "–" in heart["values"] and [v == "–" for v in heart["values"]] == [y is None for y in drawn["ys"]]
    assert set(charts["points"]["far"]) == {""}  # no distance recorded: none is said


def test_miles_change_every_figure(tmp_path):
    rows = samples(1801, heart_rate=150, speed=3.0, distance=lambda i: i * 3.0, enhanced_altitude=lambda i: 50 + i / 20)
    settings = Settings(run_threshold_s_per_km=285, distance_unit="mi")
    s = stats_of(tmp_path, activity("run", 30, 5400), fit_file(rows), settings)
    assert tile(s, "Distance").unit == "mi" and tile(s, "Pace").unit == "/mi" and tile(s, "Climbing").unit == "ft"
    assert s.laps[0].pace.endswith("/mi") and s.bests[0].label == "1 mile"


def test_a_ride_without_power_shows_speed_and_heart_rate_zones(tmp_path):
    fit = fit_file(samples(1500, heart_rate=140, speed=8.0, distance=lambda i: i * 8.0))
    s = stats_of(tmp_path, activity("bike", 25, 12000), fit, Settings(threshold_hr=165))
    assert tile(s, "Speed").value == "28.8" and tile(s, "Power") is None and tile(s, "Efficiency") is None
    assert s.zones[0].basis.startswith("By heart rate") and s.zones[0].rows[2].percent == 100
    assert s.bests == []


def test_without_thresholds_there_are_no_zones(tmp_path):
    fit = fit_file(samples(1500, heart_rate=140, speed=3.0, distance=lambda i: i * 3.0))
    assert stats_of(tmp_path, activity("run", 25, 4500), fit, Settings()).zones == []


def test_a_run_shows_its_zones_by_pace_and_by_heart_rate(tmp_path):
    # Running's limits at a threshold of 170: 144, 153, 162, and zone 5 from the threshold itself.
    beats = [143] * 300 + [144] * 300 + [152] * 300 + [153] * 300 + [169] * 300 + [170] * 300
    fit = fit_file(samples(1800, heart_rate=lambda i: beats[i], speed=3.0, distance=lambda i: i * 3.0))
    settings = Settings(run_threshold_s_per_km=285, threshold_hr=170)
    pace, heart = stats_of(tmp_path, activity("run", 30, 5400), fit, settings).zones
    assert (pace.label, heart.label) == ("Pace", "Heart rate")
    assert heart.basis == "By heart rate, threshold 170 bpm from Settings"
    assert [z.range for z in heart.rows] == [
        "under 144 bpm",
        "144–152 bpm",
        "153–161 bpm",
        "162–169 bpm",
        "over 169 bpm",
    ]
    assert [z.time for z in heart.rows] == ["5:00", "10:00", "5:00", "5:00", "5:00"]
    assert "short intervals" in heart.notes[0] and "one threshold" in heart.notes[0]


def test_a_bricks_two_switches_are_apart(tmp_path):
    settings = Settings(run_threshold_s_per_km=285, ftp_w=245, threshold_hr=165)
    fit = fit_file(samples(1500, heart_rate=140, speed=3.0, power=180))
    ride = stats_of(tmp_path, activity("bike", 25, 9000, "ride"), fit, settings)
    run = stats_of(tmp_path, activity("run", 25, 4500, "run"), fit, settings)
    templates = Path(workout_stats.__file__).parents[1] / "templates"
    macro = Environment(loader=FileSystemLoader(templates)).get_template("_workout_stats.html").module.workout_stats
    page = macro(ride, 1, True) + macro(run, 2, True)
    assert page.count('name="zones-by-1"') == page.count('name="zones-by-2"') == 2
    assert "Time in zones by power or heart rate · Bike" in page and "Time in zones by pace or heart rate · Run" in page


def test_one_basis_shows_alone(tmp_path):
    fit = fit_file(samples(1500, heart_rate=139, speed=3.0, distance=lambda i: i * 3.0))
    a = activity("run", 25, 4500)
    (only,) = stats_of(tmp_path, a, fit, Settings(threshold_hr=165)).zones
    assert only.key == "heart" and [z.percent for z in only.rows] == [100, 0, 0, 0, 0]
    # An FTP but no power meter on this ride: heart rate, in the bike's limits.
    ride = activity("bike", 25, 12000)
    (only,) = stats_of(tmp_path, ride, fit, Settings(ftp_w=245, threshold_hr=165)).zones
    assert only.key == "heart" and only.rows[2].percent == 100
    without = fit_file(samples(1500, speed=3.0, distance=lambda i: i * 3.0))
    (only,) = stats_of(tmp_path, a, without, Settings(run_threshold_s_per_km=285, threshold_hr=165)).zones
    assert only.key == "pace"


def test_heart_rate_missing_for_part_of_a_workout_is_said_not_stretched(tmp_path):
    a, settings = activity("run", 25, 4500), Settings(threshold_hr=165)

    def heart(known: int):
        rows = samples(1500, speed=3.0, heart_rate=lambda i: 139 if i >= 1500 - known else NO_HEART_RATE)
        (view,) = stats_of(tmp_path, a, fit_file(rows), settings).zones
        return view

    part = heart(900)
    assert part.notes[0].startswith("Heart rate was recorded for 15:00 of 25:00.") and part.rows[0].percent == 60
    nearly = heart(1470)
    assert not any("recorded" in n for n in nearly.notes) and nearly.rows[0].percent == 100


def test_garmins_threshold_heart_rate_counts_for_its_sport_and_is_named(tmp_path):
    store = Store(tmp_path / "t.db")
    zones = {"run": hr_zones.HeartRateZones(threshold_hr=172.0), "default": hr_zones.HeartRateZones(max_hr=190.0)}
    hr_zones.save_heart_rate_zones(store, zones)
    fit = fit_file(samples(1500, heart_rate=140, speed=3.0))
    (run,) = stats_of(tmp_path, activity("run", 25, 4500), fit, Settings()).zones
    assert run.basis == "By heart rate, threshold 172 bpm from Garmin"
    assert "one threshold" not in run.notes[0]  # the threshold is the run's own
    (ride,) = stats_of(tmp_path, activity("bike", 25, 9000), fit, Settings()).zones
    assert ride.basis == "By heart rate, threshold 171 bpm estimated from your heart rate zones in Garmin"
    (own,) = stats_of(tmp_path, activity("run", 25, 4500), fit, Settings(threshold_hr=165)).zones
    assert own.basis.endswith("165 bpm from Settings")


def test_run_targets_by_heart_rate_keep_the_limits_they_had():
    settings = Settings(threshold_hr=170)
    assert zones.zones(settings)[1].bike == "116–140 bpm"
    assert zones.heart_rate_bounds("bike", 170) == [round(170 * b) for b in zones.HEART_RATE_BOUNDS]
    easy = workouts.target_text(Sport.RUN, workouts.Target(2, 2), settings, RaceEffort())
    assert easy == workouts.target_text(Sport.BIKE, workouts.Target(2, 2), settings, RaceEffort()) == "116–140 bpm"


def test_without_a_recording_the_totals_show_and_say_so(tmp_path):
    s = stats_of(tmp_path, activity("run", 30, 5000, avg_hr=150.0), None, Settings())
    assert tile(s, "Time").value == "30:00" and tile(s, "Heart rate").value == "150"
    assert s.charts is None and s.laps == [] and "no recording" in s.missing and not s.recorded


def test_imported_strength_shows_its_working_sets(tmp_path):
    store = Store(tmp_path / "t.db")
    macrofactor.ensure_tables(store)
    a = Activity("macrofactor", "2027-01-11#1", "strength", "strength", "Upper", START, 3600.0, utc_offset_min=0)
    store.save_activity(a)
    names = [r[1] for r in store.db.execute("pragma table_info(strength_sets)")]
    for n, (exercise, kind, kg, reps) in enumerate(
        [
            ("Row", "Warm Up", 30, 10),
            ("Row", "Standard", 60, 8),
            ("Row", "Standard", 62.5, 8),
            ("Pull Up", None, None, 6),
        ]
    ):
        row = {"source": a.source, "workout_id": a.source_id, "position": n, "day": "2027-01-11"}
        row |= {"exercise": exercise, "set_type": kind, "weight_kg": kg, "reps": reps, "warmup": kind == "Warm Up"}
        row = {k: v for k, v in row.items() if k in names}
        store.db.execute(
            f"insert into strength_sets ({', '.join(row)}) values ({', '.join('?' * len(row))})", list(row.values())
        )
    s = workout_stats.stats(store, a, Settings())
    assert [(r.exercise, r.sets) for r in s.strength] == [("Row", "8 × 60 kg, 8 × 62.5 kg"), ("Pull Up", "6")]
    assert s.recorded


# The pages


def _app(tmp_path):
    app = create_app(tmp_path / "t.db", today=lambda: date(2027, 1, 17), run_jobs=False)
    store = app.state.store
    store.save_settings(
        Settings(plan_start=date(2027, 1, 4), race_date=date(2027, 6, 13), run_threshold_s_per_km=285, ftp_w=245)
    )
    ensure_solved(store, date(2027, 1, 11))
    return app, store


def test_a_done_session_shows_its_stats_and_an_unplanned_activity_opens_its_own(tmp_path):
    app, store = _app(tmp_path)
    week = next(w for w in season(store.settings()) if w.start == date(2027, 1, 11))
    p = next(p for p in store.schedule(week.start).placements if p.session.sport is Sport.RUN and p.day < 6)
    day = week.start + timedelta(days=p.day)
    tz = store.settings().zone()
    start = datetime.combine(day, p.start, tz).astimezone(UTC)
    rows = samples(p.minutes * 60, heart_rate=145, speed=3.0, distance=lambda i: i * 3.0)
    store.save_activity(activity("run", p.minutes, p.minutes * 180.0, "planned", start), fit_file(rows))
    extra = datetime.combine(week.start, time(21, 30), tz).astimezone(UTC)
    walk = Activity("garmin", "a/b #1", "other", "walking", "Evening <walk>", extra, 1500.0, 2000.0, utc_offset_min=0)
    store.save_activity(walk, fit_file(samples(1500, heart_rate=100)))
    href = workout_stats.activity_href(walk)
    with sign_in(TestClient(app)) as c:
        page = c.get(f"/session/{week.start}/{p.session.id}").text
        assert ">Stats<" in page and "Over the workout" in page and "Time in zones" in page
        grid = c.get(f"/week/{week.start}").text
        assert grid.count(f'href="{href}"') >= 2  # the grid and the phone's list
        own = c.get(href)
        assert own.status_code == 200
        assert "Not planned" in own.text and "Link to a planned session…" in own.text
        assert "Evening &lt;walk&gt;" in own.text and "<walk>" not in own.text
        planned = c.get("/activity/garmin/planned").text
        assert "Counts for" in planned and f"/session/{week.start}/{p.session.id}" in planned
        assert c.get("/activity/garmin/nope").status_code == 404


def test_the_page_needs_signing_in(tmp_path):
    app, store = _app(tmp_path)
    store.save_activity(activity("run", 30, 5000))
    with TestClient(app) as c:
        response = c.get("/activity/garmin/1", follow_redirects=False)
        assert response.status_code != 200
