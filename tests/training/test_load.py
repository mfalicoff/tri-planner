"""Training load: each formula, the FIT reader, fitness, fatigue and form, and the Season chart (synthetic data)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.core.settings import ActivityIntensity, OtherActivity, Settings
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import race_pace, season
from tri_planner.planning.planned_load import race_tss
from tri_planner.planning.planner import week_sessions
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement
from tri_planner.planning.workouts import for_session
from tri_planner.sources import hr_zones
from tri_planner.sources.hr_zones import HeartRateZones, parse_heart_rate_zones
from tri_planner.storage.store import HealthDay, Store
from tri_planner.training import load
from tri_planner.training.load import (
    FitSummary,
    LoadDay,
    Thresholds,
    activity_effort,
    activity_stress,
    effort_tss,
    heart_rate_tss,
    load_series,
    normalized_power,
    placement_tss,
    power_tss,
    read_fit,
    run_pace_tss,
    swim_tss,
    thresholds_for,
)
from tri_planner.web.app import create_app
from tri_planner.web.load_chart import DESKTOP, PHONE, chart, signed

T0 = datetime(2027, 1, 5, 7, 0, tzinfo=UTC)


def activity(sport: str, minutes: float = 60, source_id: str = "1", start: datetime = T0, **extra) -> Activity:
    return Activity("garmin", source_id, sport, extra.pop("type_key", sport), extra.pop("name", None), start,
                    minutes * 60, **extra)  # fmt: skip


# Formulas


def test_an_hour_at_threshold_is_100():
    assert load.tss(3600, 1.0) == pytest.approx(100)
    assert power_tss(3600, 250, 250) == pytest.approx(100)
    assert run_pace_tss(3600, 1000 / 285, 285) == pytest.approx(100)
    assert swim_tss(3600, 100 / 112, 112) == pytest.approx(100)
    assert heart_rate_tss(3600, 165, 165, 50) == pytest.approx(100)


def test_power_tss_is_hours_times_if_squared():
    # 2 h at NP 200 W with FTP 250 W: IF 0.8, so 2 × 0.64 × 100
    assert power_tss(7200, 200, 250) == pytest.approx(128)


def test_run_pace_tss():
    # threshold 5:00 /km (3.33 m/s); 1 h at 6:15 /km (2.67 m/s) is IF 0.8
    assert run_pace_tss(3600, 1000 / 375, 300) == pytest.approx(64)


def test_swim_tss_cubes_the_intensity_factor():
    # CSS 2:00 /100 m; 30 min at 2:30 /100 m is IF 0.8: 0.5 × 0.512 × 100
    assert swim_tss(1800, 100 / 150, 120) == pytest.approx(25.6)


def test_heart_rate_tss_uses_the_reserve_up_to_threshold():
    # rest 50, threshold 170: an average of 146 is 80% of the reserve
    assert heart_rate_tss(3600, 146, 170, 50) == pytest.approx(64)
    assert heart_rate_tss(3600, 40, 170, 50) == 0  # below resting counts as nothing
    assert heart_rate_tss(3600, 400, 170, 50) == pytest.approx(225)  # capped at IF 1.5
    with pytest.raises(ValueError):
        heart_rate_tss(3600, 140, 50, 60)


def test_effort_and_planned_sessions_use_the_intensity_factors():
    assert effort_tss(3600, "easy") == pytest.approx(42.25)
    assert effort_tss(3600, "moderate") == pytest.approx(64)
    assert effort_tss(3600, "hard") == pytest.approx(81)
    assert placement_tss(90, Intensity.MODERATE) == pytest.approx(96)


PACED = Settings(ftp_w=230, run_threshold_s_per_km=300, swim_css_s_per_100m=115)


def done_as_planned(s: Session, settings: Settings) -> float:
    """What the session scores as a synced activity, done second by second at the middle of its targets."""
    race = race_pace(settings, date(2027, 1, 4))
    total = 0.0
    steps = for_session(s, s.minutes, settings.swim_css_s_per_100m, settings.pool).steps
    for sport in {x.sport for x in steps}:
        rates: list[float] = []  # the share of threshold, each second
        for x in (x for x in steps if x.sport is sport):
            for i in range(x.repeats):
                if i:
                    rest = load._step_factor(sport, x.rest, settings, race, False) if x.rest else 0.0
                    rates += [rest] * x.rest_seconds
                rates += [load._step_factor(sport, x.target, settings, race, False)] * x.seconds
        minutes = len(rates) / 60
        if sport is Sport.BIKE:
            watts = normalized_power([(float(t), r * settings.ftp_w) for t, r in enumerate(rates)])
            a, fit = activity("bike", minutes), FitSummary(normalized_power=watts)
        else:
            threshold = 1000 / settings.run_threshold_s_per_km if sport is Sport.RUN else 100 / 115
            a, fit = activity(sport.value, minutes, distance_m=sum(rates) * threshold), None
        total += activity_stress(a, thresholds_for(sport.value, {}, None, settings), fit).tss
    return total


def test_a_session_done_as_planned_scores_its_planned_load():
    seen = set()
    for week in season(PACED):
        for s in week_sessions(PACED, week, None):
            if s.sport is Sport.STRENGTH or s.name in seen:
                continue
            seen.add(s.name)
            planned = load.session_tss(s, s.minutes, PACED, race_pace(PACED, date(2027, 1, 4)))
            assert planned == pytest.approx(done_as_planned(s, PACED), rel=0.06, abs=1), s.name
    assert len(seen) > 10


def test_planned_load_counts_the_easy_parts_of_a_hard_session():
    tempo = next(
        s for w in season(PACED) for s in week_sessions(PACED, w, None) if s.name == "Tempo or hills" and s.hard
    )
    race = race_pace(PACED, date(2027, 1, 4))
    whole = placement_tss(tempo.minutes, tempo.intensity)
    assert load.session_tss(tempo, tempo.minutes, PACED, race) < whole * 0.95
    assert load.session_tss(tempo, tempo.minutes, Settings(), race) < whole * 0.95  # no thresholds: by zone


def test_planned_load_is_on_the_scale_the_done_session_will_be():
    easy = Session("s", Sport.RUN, "Easy run", 40, Intensity.EASY)
    run = Placement(easy, 0, "Morning", time(7), 40, False, False)
    day = date(2027, 1, 4)
    by_hand = load.planned_tss(run, day, PACED, frozenset())
    assert by_hand == load.planned_tss(run, day, PACED, frozenset({"strength"})) == placement_tss(40, Intensity.EASY)
    assert load.planned_tss(run, day, PACED, frozenset({"run"})) > by_hand * 1.3  # by pace, an easy run scores more
    lift = Placement(
        Session("g", Sport.STRENGTH, "Strength", 60, Intensity.EASY), 0, "Morning", time(7), 60, False, False
    )
    assert load.planned_tss(lift, day, PACED, frozenset({"strength"})) == activity_stress(
        activity("strength"), Thresholds()
    ).tss  # fmt: skip


def test_race_tss_falls_with_duration():
    assert race_tss(60) == pytest.approx(90.25)  # IF 0.95
    assert race_tss(330) == pytest.approx(5.5 * 64)  # a 70.3 at IF 0.8
    assert race_tss(660) == pytest.approx(11 * 49)  # an Ironman at IF 0.7
    assert load.fixed_tss(FixedEvent(6, time(7), 330, FixedKind.RACE, "Race")) == pytest.approx(352)
    assert load.fixed_tss(FixedEvent(1, time(17), 120, FixedKind.BLOCKED, "Blocked")) == 0
    hockey = FixedEvent(2, time(17), 60, FixedKind.ACTIVITY, "Hockey", ActivityIntensity.HARD)
    assert load.fixed_tss(hockey) == pytest.approx(81)


def test_normalized_power_steady_and_surging():
    steady = [(float(t), 200.0) for t in range(600)]
    assert normalized_power(steady) == pytest.approx(200)
    # 30 s on, 30 s off at 400/0 W averages 200 W; the rolling average is a triangle wave, so NP is 400 × (1/5)^¼
    surges = [(float(t), 400.0 if (t // 30) % 2 == 0 else 0.0) for t in range(1200)]
    assert normalized_power(surges) == pytest.approx(400 * 0.2**0.25, rel=0.01)
    assert normalized_power(steady[:20]) is None  # under 30 s


def test_normalized_power_holds_values_across_sparse_records_and_skips_pauses():
    smart = [(float(t), 250.0) for t in range(0, 600, 4)]  # one record every 4 s
    assert normalized_power(smart) == pytest.approx(250)
    paused = [(float(t), 250.0) for t in range(300)] + [(float(t), 250.0) for t in range(900, 1200)]
    assert normalized_power(paused) == pytest.approx(250)


# FIT files


def samples(seconds: int, **fields) -> list[dict]:
    return [{"timestamp": T0 + timedelta(seconds=i), **{k: f(i) for k, f in fields.items()}} for i in range(seconds)]


def test_read_fit_power_distance_and_moving_time():
    ride = samples(1800, power=lambda i: 220, speed=lambda i: 8.0 if i < 1200 else 0.0, distance=lambda i: 8.0 * i)
    summary = read_fit(fit_file(ride))
    assert summary.normalized_power == pytest.approx(220)
    assert summary.moving_s == pytest.approx(1200, abs=2)
    assert summary.distance_m == pytest.approx(8.0 * 1799)


def test_read_fit_falls_back_to_the_session_summary():
    summary = read_fit(fit_file([], {"timestamp": T0, "total_distance": 2000, "normalized_power": 230}))
    assert summary == FitSummary(normalized_power=230, moving_s=None, distance_m=2000)


def test_read_fit_rejects_files_that_are_not_fit():
    assert read_fit(b"not a fit file") is None
    assert read_fit(b"") is None


def test_fit_summary_is_read_once_and_again_for_a_new_file(tmp_path):
    store = Store(tmp_path / "t.db")
    ride = activity("bike")
    store.save_activity(ride, fit_file(samples(600, power=lambda i: 200)))
    assert load.fit_summary(store, ride).normalized_power == pytest.approx(200)
    assert store.fit_summary("garmin", "1") is not None
    store.save_activity(ride, fit_file(samples(600, power=lambda i: 300)))  # a replaced file is read again
    assert load.fit_summary(store, ride).normalized_power == pytest.approx(300)
    store.save_activity(activity("bike", source_id="2"), b"garbage")
    assert load.fit_summary(store, activity("bike", source_id="2")) is None
    assert store.fit_summary("garmin", "2") == load.UNREADABLE


# Scoring activities

HR = Thresholds(threshold_hr=170, resting_hr=50)


def test_ride_uses_power_when_ftp_is_known():
    ride = activity("bike", 120, avg_power=180, avg_hr=146)
    fit = FitSummary(normalized_power=200)
    assert activity_stress(ride, Thresholds(ftp_w=250, threshold_hr=170, resting_hr=50), fit) == load.Stress(
        pytest.approx(128), "power"
    )
    # Without a FIT file the summary's average power is used
    assert activity_stress(ride, Thresholds(ftp_w=250)).tss == pytest.approx(2 * 0.72**2 * 100)
    # Without an FTP, heart rate
    assert activity_stress(ride, HR, fit).method == "heart rate"


def test_run_and_swim_use_pace_when_their_threshold_is_known():
    run = activity("run", 60, distance_m=1000 / 375 * 3600, avg_hr=150)
    assert activity_stress(run, Thresholds(run_pace_s_per_km=300)) == load.Stress(pytest.approx(64), "pace")
    swim = activity("swim", 30, distance_m=1200)
    assert activity_stress(swim, Thresholds(swim_css_s_per_100m=120)).tss == pytest.approx(25.6)
    # Moving time from the FIT file sets the speed
    fit = FitSummary(moving_s=1800 * 0.8)
    assert activity_stress(swim, Thresholds(swim_css_s_per_100m=120), fit).tss == pytest.approx(0.5 * 1.0 * 100)


def test_heart_rate_then_effort_without_thresholds():
    run = activity("run", 60, avg_hr=146)
    assert activity_stress(run, HR) == load.Stress(pytest.approx(64), "heart rate")
    assert activity_stress(run, Thresholds(threshold_hr=170)).method == "effort"  # no resting HR
    assert activity_stress(activity("run", 60), HR, effort="easy") == load.Stress(pytest.approx(42.25), "effort")


def test_strength_and_other_activities_use_perceived_effort():
    lift = activity("strength", 60, avg_hr=120)
    assert activity_stress(lift, HR, effort="moderate") == load.Stress(pytest.approx(64), "effort")
    hockey = activity("other", 90, type_key="ice_hockey", name="Synthetic game")
    assert activity_stress(hockey, HR, effort="hard").tss == pytest.approx(121.5)


def test_effort_comes_from_a_matching_other_activity():
    settings = Settings(activities=[OtherActivity(name="Hockey game", intensity=ActivityIntensity.HARD)])
    assert activity_effort(activity("other", type_key="ice_hockey"), settings) == "hard"
    assert activity_effort(activity("other", type_key="climbing"), settings) == "moderate"
    assert activity_effort(activity("strength"), settings) == "moderate"
    assert activity_effort(activity("run"), settings) == "easy"


# Heart rate zones


def test_garmin_zones_by_sport():
    zones = parse_heart_rate_zones(
        [
            {"sport": "DEFAULT", "lactateThresholdHeartRateUsed": 165, "maxHeartRateUsed": 188, "zone5Floor": 170},
            {"sport": "CYCLING", "maxHeartRateUsed": 180, "zone5Floor": 160, "restingHeartRateUsed": 48},
            {"sport": "RUNNING", "maxHeartRateUsed": 190},
            {"sport": "PADDLING", "lactateThresholdHeartRateUsed": 150},
            "junk",
        ]
    )
    assert set(zones) == {"default", "bike", "run"}
    assert zones["default"].threshold() == 165
    assert zones["bike"].threshold() == 160  # the floor of zone 5
    assert zones["run"].threshold() == pytest.approx(171)  # 90% of the maximum
    assert thresholds_for("bike", zones, 55) == Thresholds(threshold_hr=160, resting_hr=48)
    assert thresholds_for("swim", zones, 55) == Thresholds(threshold_hr=165, resting_hr=55)
    assert thresholds_for("run", {}, None) == Thresholds()
    assert parse_heart_rate_zones(None) == {}


def test_zones_round_trip_through_the_store(tmp_path):
    store = Store(tmp_path / "t.db")
    assert hr_zones.heart_rate_zones(store) == {}
    zones = {"default": HeartRateZones(threshold_hr=165, max_hr=188)}
    hr_zones.save_heart_rate_zones(store, zones)
    assert hr_zones.heart_rate_zones(store) == zones
    store.set_state(hr_zones.HR_ZONES_STATE, "{broken")
    assert hr_zones.heart_rate_zones(store) == {}


def test_recent_resting_hr_is_the_two_week_median(tmp_path):
    store = Store(tmp_path / "t.db")
    today = date(2027, 1, 20)
    for i, hr in enumerate([48, 50, 70, 52]):
        store.save_health(HealthDay("garmin", today - timedelta(days=i), resting_hr=hr))
    store.save_health(HealthDay("garmin", today - timedelta(days=30), resting_hr=90))
    assert load.recent_resting_hr(store, today) == 51
    assert load.recent_resting_hr(Store(tmp_path / "e.db"), today) is None


# Fitness, fatigue and form


def test_series_moves_1_42nd_and_1_7th_of_the_way_each_day():
    start = date(2027, 1, 1)
    days = load_series({start: 100}, start, start + timedelta(days=1), projected_after=start)
    assert days[0].fitness == pytest.approx(100 / 42)
    assert days[0].fatigue == pytest.approx(100 / 7)
    assert days[0].form == pytest.approx(100 / 42 - 100 / 7)
    assert days[1].fitness == pytest.approx(100 / 42 * 41 / 42)
    assert not days[0].projected and days[1].projected


def test_steady_load_settles_at_the_daily_tss():
    start = date(2027, 1, 1)
    daily = {start + timedelta(days=i): 60.0 for i in range(400)}
    last = load_series(daily, start, start + timedelta(days=399), projected_after=start)[-1]
    assert last.fitness == pytest.approx(60, abs=0.01)
    assert last.fatigue == pytest.approx(60, abs=0.01)
    assert last.form == pytest.approx(0, abs=0.01)


def test_a_taper_raises_form():
    start = date(2027, 1, 1)
    daily = {start + timedelta(days=i): 70.0 for i in range(84)}
    daily |= {start + timedelta(days=84 + i): 30.0 for i in range(14)}
    days = load_series(daily, start, start + timedelta(days=97), projected_after=start)
    assert days[83].form < 0 < days[97].form


# The season


def synthetic_store(tmp_path, today: date, with_activities: bool = True) -> tuple[Store, Settings]:
    store = Store(tmp_path / "t.db")
    settings = Settings(plan_start=today - timedelta(days=today.weekday()) - timedelta(weeks=4),
                        race_date=today + timedelta(weeks=14))  # fmt: skip
    store.save_settings(settings)
    if with_activities:
        hr_zones.save_heart_rate_zones(store, {"default": HeartRateZones(threshold_hr=170, resting_hr=50)})
        for i in range(1, 60):
            start = datetime.combine(today - timedelta(days=i), datetime.min.time(), UTC) + timedelta(hours=12)
            store.save_activity(activity("run", 50, source_id=str(i), start=start, avg_hr=140))
    return store, settings


def test_season_load_actual_then_projected(tmp_path):
    from tri_planner.replanning.service import ensure_solved

    today = date(2027, 1, 20)
    store, settings = synthetic_store(tmp_path, today)
    ensure_solved(store, today)
    weeks = season(settings)
    result = load.season_load(store, settings, weeks, today)
    assert result.days[0].day == weeks[0].start and result.days[-1].day == settings.race_date
    assert result.has_activities and result.methods == {"heart rate": 59}
    # The activities before the plan start already count on its first day
    assert result.days[0].fitness > 10
    assert result.today.day == today and not result.today.projected
    assert all(d.projected == (d.day > today) for d in result.days)
    # Projected days carry the planned sessions
    assert sum(d.tss for d in result.days if d.projected) > 1000
    # Race-day fitness and form are what the athlete starts the race with
    assert result.race.day == settings.race_date - timedelta(days=1)
    assert result.days[-1].tss > 100  # the race itself


def test_today_counts_the_plan_until_something_is_done(tmp_path):
    from tri_planner.replanning.service import ensure_solved

    today = date(2027, 1, 20)
    store, settings = synthetic_store(tmp_path, today, with_activities=False)
    ensure_solved(store, today)
    weeks = season(settings)
    planned = load.planned_by_day(store.schedules().values(), settings).get(today, 0)
    assert load.season_load(store, settings, weeks, today).today.tss == pytest.approx(planned)
    noon = datetime.combine(today, datetime.min.time(), UTC) + timedelta(hours=12)
    store.save_activity(activity("strength", 30, source_id="x", start=noon))
    result = load.season_load(store, settings, weeks, today)
    assert result.today.tss == pytest.approx(effort_tss(1800, "moderate"))
    assert result.has_activities


def test_activities_count_on_their_local_day(tmp_path):
    store = Store(tmp_path / "t.db")
    settings = Settings(timezone="America/Toronto")
    store.save_settings(settings)
    late = datetime(2027, 1, 6, 2, 0, tzinfo=UTC)  # 21:00 on Jan 5 in Toronto
    store.save_activity(activity("strength", 60, start=late))
    days, methods = load.actual_by_day(store, settings, date(2027, 1, 10), settings.zone())
    assert set(days) == {date(2027, 1, 5)} and methods == {"effort": 1}


# The chart


def day(i: int, fitness: float, fatigue: float, projected: bool) -> LoadDay:
    return LoadDay(date(2027, 3, 1) + timedelta(days=i), 0, fitness, fatigue, projected)


def test_chart_geometry_matches_the_design_frame():
    days = [day(i, 40 + i, 50 + i, i > 10) for i in range(31)]  # Mar 1 to Mar 31
    c = chart(days, days[10].day, DESKTOP)
    assert c["grid"] == [("120.8", "30"), ("65.4", "60"), ("10", "90")]  # the design's lines at 30, 60 and 90
    assert c["fitness"].startswith("M48 ") and c["fitness_future"].endswith(f"L1092 {176.2 - 70 * 166.2 / 90:.1f}")
    assert c["today_x"] == "396" and c["months"] == [("48", "Mar")]
    assert c["form_floor"] == "267"
    first = c["bars"][0]
    assert first == {"cls": "form", "x": "47.3", "y": "234.1", "h": "11"}
    assert c["bars"][-1]["cls"] == "form future"
    assert len(chart(days, days[10].day, PHONE)["bars"]) == 11  # every third day on phone


def test_chart_marks_low_form_and_clamps_bars():
    days = [day(0, 10, 80, False), day(1, 100, 0, False)]
    bars = chart(days, None, DESKTOP)["bars"]
    assert bars[0]["cls"] == "form low" and float(bars[0]["h"]) == pytest.approx(278 - 234.1, abs=0.1)
    assert float(bars[1]["y"]) == pytest.approx(176.2 + 4, abs=0.1)


def test_chart_before_and_after_the_plan():
    future = [day(i, 10, 10, True) for i in range(5)]
    c = chart(future, None, DESKTOP)
    assert c["fitness"] == "" and c["fitness_future"].startswith("M48") and c["today_x"] is None
    past = [day(i, 10, 10, False) for i in range(5)]
    c = chart(past, None, DESKTOP)
    assert c["fitness"].startswith("M48") and c["fitness_future"] == ""


def test_signed():
    assert [signed(22.4), signed(-6.2), signed(0.3), signed(-0.4)] == ["+22", "−6", "0", "0"]


# The Season page


def test_season_page_shows_the_load_card(tmp_path):
    today = date(2027, 1, 20)
    store, _ = synthetic_store(tmp_path, today)
    store.close()
    client = TestClient(create_app(tmp_path / "t.db", today=lambda: today))
    sign_in(client)
    page = client.get("/season").text
    assert "Fitness, fatigue and form" in page and "Training stress, daily" in page
    assert page.count('class="fitness"') == 2 and page.count('class="fitness future"') == 2
    assert "Projected race-day fitness" in page and "No activities synced yet" not in page


def test_season_page_without_activities_counts_what_is_logged(tmp_path):
    today = date(2027, 1, 20)
    store, _ = synthetic_store(tmp_path, today, with_activities=False)
    store.close()
    client = TestClient(create_app(tmp_path / "t.db", today=lambda: today))
    sign_in(client)
    page = client.get("/season").text
    assert "No data source, so this counts the sessions you log on Today" in page
    assert "Sessions you haven't logged count as planned" in page and 'href="/settings/hours"' in page
    assert "No activities synced yet" not in page


# Grade-adjusted pace


def test_running_cost_follows_minetti():
    assert load.running_cost(0) == pytest.approx(3.6)
    assert load.running_cost(0.10) == pytest.approx(5.97, abs=0.01)
    assert load.running_cost(-0.10) == pytest.approx(2.15, abs=0.01)
    assert load.running_cost(0.9) == load.running_cost(0.45)  # held within the measured range


def test_graded_distance_flat_uphill_and_out_and_back():
    flat = [(d, 100.0) for d in range(0, 1001, 10)]
    assert load.graded_distance(flat) == pytest.approx(1000)
    up = [(d, 100 + d * 0.05) for d in range(0, 1001, 10)]
    assert load.graded_distance(up) == pytest.approx(1000 * load.running_cost(0.05) / 3.6)
    # Up and back down costs more than the flat: downhill gives back less than uphill takes.
    out_back = up + [(1000 + d, 150 - d * 0.05) for d in range(10, 1001, 10)]
    assert 2000 < load.graded_distance(out_back) < load.graded_distance(up) * 2
    assert load.graded_distance([(0, 1)]) is None


def test_hilly_run_scores_more_than_its_flat_speed():
    hill = samples(
        1800, speed=lambda i: 3.0, distance=lambda i: 3.0 * i, enhanced_altitude=lambda i: 100 + 0.15 * min(i, 900)
    )
    summary = read_fit(fit_file(hill))
    # Half the run climbs at 5%, which costs about 29% more than the flat.
    assert summary.graded_distance_m == pytest.approx(summary.distance_m * 1.145, rel=0.01)
    run = activity("run", 30, distance_m=5400)
    th = Thresholds(run_pace_s_per_km=285)
    flat = load.activity_stress(run, th, FitSummary(moving_s=1800, distance_m=5400))
    graded = load.activity_stress(run, th, summary)
    assert graded.method == "pace" and graded.tss > flat.tss * 1.25


def test_old_run_summaries_are_read_again_for_grade(tmp_path):
    store = Store(tmp_path / "t.db")
    run = activity("run", source_id="9")
    flat = samples(600, speed=lambda i: 3.0, distance=lambda i: 3.0 * i, enhanced_altitude=lambda i: 50)
    store.save_activity(run, fit_file(flat))
    store.save_fit_summary("garmin", "9", {"normalized_power": None, "moving_s": 600, "distance_m": 1797})
    assert load.fit_summary(store, run).graded_distance_m == pytest.approx(1797)
    assert "graded_distance_m" in store.fit_summary("garmin", "9")


def test_thresholds_from_settings_come_first():
    zones = {"default": hr_zones.HeartRateZones(threshold_hr=165, resting_hr=48)}
    settings = Settings(ftp_w=245, run_threshold_s_per_km=285, swim_css_s_per_100m=112, threshold_hr=172)
    th = load.thresholds_for("bike", zones, None, settings)
    assert (th.ftp_w, th.run_pace_s_per_km, th.swim_css_s_per_100m) == (245, 285, 112)
    assert (th.threshold_hr, th.resting_hr) == (172, 48)
    assert load.thresholds_for("bike", zones, None, Settings()).threshold_hr == 165


# Reading only what a page needs


def test_actual_by_day_for_a_range_is_the_whole_history_cut_to_it(tmp_path):
    from tri_planner.planning.activity import SessionLog
    from tri_planner.replanning.service import ensure_solved

    today = date(2027, 1, 20)
    store, settings = synthetic_store(tmp_path, today)
    # Late in the evening on a clock behind UTC: the next UTC day, but the local day before.
    late = datetime(2027, 1, 10, 3, 30, tzinfo=UTC)
    store.save_activity(activity("bike", 40, source_id="late", start=late, avg_hr=150, utc_offset_min=-300))
    ensure_solved(store, today)
    for monday, schedule in sorted(store.schedules().items())[:2]:
        p = schedule.placements[0]
        start = datetime.combine(monday + timedelta(days=p.day), time(18))
        store.save_log(SessionLog(monday, p.session.id, p.session.sport.value, p.session.name, start, "done", 45, 6,
                                  start))  # fmt: skip
    tz = settings.zone()
    whole, methods = load.actual_by_day(store, settings, today, tz)
    assert methods["effort"] == 2  # the two logs count
    start = settings.plan_start
    ranges = [(date(2027, 1, 9), date(2027, 1, 9)), (date(2027, 1, 10), date(2027, 1, 16)),
              (start, start + timedelta(days=13)), (min(whole), today)]  # fmt: skip
    for first, last in ranges:
        part, _ = load.actual_by_day(store, settings, today, tz, first, last)
        assert part == {d: v for d, v in whole.items() if first <= d <= last}
    assert whole[date(2027, 1, 9)] > whole[date(2027, 1, 8)]  # the late ride counts on its local day


def test_fit_summaries_are_read_in_one_query_and_kept_together(tmp_path):
    store = Store(tmp_path / "t.db")
    ride = activity("bike", 60, source_id="1")
    store.save_activity(ride, fit_file(samples(600, power=lambda i: 200)))
    runs = [activity("run", 30, source_id=str(i), start=T0 + timedelta(days=i)) for i in range(2, 40)]
    for r in runs:
        store.save_activity(r)
    first = load.fit_summaries(store, [ride, *runs])
    assert first[("garmin", "1")].normalized_power == pytest.approx(200)
    assert all(first[("garmin", r.source_id)] is None for r in runs)
    queries = []
    store.db.connection.set_trace_callback(queries.append)
    again = load.fit_summaries(store, [ride, *runs])
    store.db.connection.set_trace_callback(None)
    assert again == first and len(queries) == 1
