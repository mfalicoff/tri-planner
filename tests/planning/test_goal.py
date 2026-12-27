"""The goal time: its split per leg, race-pace targets, the split toward the biggest gap, the realism check and
the trend at each test week. Without a goal the plan is as it was."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.core.settings import Settings, ThresholdRecord
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import race_pace, season
from tri_planner.planning.races import (
    FULL,
    HALF,
    OLYMPIC,
    SPRINT,
    TESTS,
    TRIATHLONS,
    GoalCheck,
    LegGoal,
    SplitGroup,
    bike_watts,
    custom_triathlon,
    flat_speed_mps,
    goal_check,
    goal_emphasis,
    improved,
    race_pace_effort,
)
from tri_planner.planning.sessions import Sport
from tri_planner.planning.workouts import RACE_BAND
from tri_planner.replanning.service import ensure_solved
from tri_planner.sending.watch_workouts import Kind, Repeat, for_session
from tri_planner.storage.store import Store
from tri_planner.training.threshold_tests import (
    best_average,
    best_distance,
    css_from,
    ftp_from,
    latest,
    read_test,
    run_threshold_from,
)
from tri_planner.web.app import create_app
from tri_planner.web.goal_view import goal_trend, race_estimate
from tri_planner.web.thresholds_form import thresholds_from_form

# The design's invented athlete: FTP 245 W, run threshold 4:45 /km, CSS 1:52 /100 m, 74 kg.
ATHLETE = {"ftp_w": 245, "run_threshold_s_per_km": 285, "swim_css_s_per_100m": 112, "body_weight_kg": 74}
TODAY = date(2027, 1, 6)


# The goal split


@pytest.mark.parametrize("race", [*TRIATHLONS, custom_triathlon(3, 120, 30)], ids=lambda r: r.key)
def test_goal_splits_into_every_leg_and_adds_up(race):
    goal = round(race.typical_minutes() * 60 * 0.9)
    split = race.goal_split(goal)
    assert [leg for leg, _ in split] == list(race.legs)
    assert sum(s for _, s in split) == goal
    swim, bike = split[0][1], split[2][1]
    assert swim / bike == pytest.approx(race.legs[0].typical_minutes / race.legs[2].typical_minutes, rel=0.01)


def test_longer_races_give_the_legs_more_time():
    def run_share(race):
        return race.goal_split(36000)[-1][1]

    assert [run_share(r) for r in (SPRINT, OLYMPIC, HALF, FULL)] == sorted(run_share(r) for r in TRIATHLONS)


def test_bike_watts_is_the_inverse_of_flat_speed():
    speed = flat_speed_mps(200, 84)
    assert bike_watts(speed, 84) == pytest.approx(200, rel=1e-4)


# Race-pace targets


def test_race_pace_sessions_target_the_goal_pace():
    settings = Settings(**ATHLETE, goal_seconds=5 * 3600 + 5 * 60)
    check = goal_check(HALF, settings, season(settings), TODAY)
    run_goal = next(g for g in check.legs if g.leg.sport is Sport.RUN)
    # The run is behind a 5:05 goal today, and can reach it by race day.
    assert run_goal.gap_seconds > 0 and run_goal.reachable
    effort = race_pace_effort(HALF, settings, season(settings), TODAY)
    goal_pace = run_goal.goal_seconds / 21.1
    assert settings.run_threshold_s_per_km / effort.run_threshold == pytest.approx(goal_pace, rel=0.002)

    # The session page and the watch hold race-pace steps to that pace, ± the race band.
    session = next(s for s in _build_sessions(settings) if s.name == "Race-pace run")
    steps = [s for w in for_session(session, 40, settings, effort) for s in w.steps if not isinstance(s, Repeat)]
    main = next(s for s in steps if s.label == "at race pace")
    assert main.goal.kind is Kind.PACE
    assert main.goal.easier == round(285 / (effort.run_threshold - RACE_BAND))
    assert main.goal.easier > goal_pace > main.goal.harder


def test_race_pace_bike_power_and_swim_pace_follow_the_goal():
    settings = Settings(**ATHLETE, goal_seconds=5 * 3600 + 5 * 60)
    check = goal_check(HALF, settings, season(settings), TODAY)
    effort = race_pace_effort(HALF, settings, season(settings), TODAY)
    bike = next(g for g in check.legs if g.leg.sport is Sport.BIKE)
    speed = flat_speed_mps(245 * effort.bike_ftp, 84)
    assert 90_000 / speed == pytest.approx(bike.goal_seconds, rel=0.005)
    # The swim can't reach its share: race pace is the best reachable swim.
    swim = next(g for g in check.legs if g.leg.sport is Sport.SWIM)
    assert not swim.reachable
    assert 112 + effort.swim_css_plus_s == pytest.approx(swim.reachable_seconds / 19, abs=0.1)


def test_a_leg_ahead_of_its_goal_keeps_todays_pace():
    # A 5:30 goal is slower than this athlete can ride: race pace doesn't drop below what they hold today.
    settings = Settings(**ATHLETE, goal_seconds=5 * 3600 + 30 * 60)
    bike = next(g for g in goal_check(HALF, settings, season(settings), TODAY).legs if g.leg.sport is Sport.BIKE)
    assert bike.gap_seconds < 0 and bike.target_seconds == bike.now_seconds
    effort = race_pace_effort(HALF, settings, season(settings), TODAY)
    assert effort.bike_ftp == pytest.approx(HALF.effort.bike_ftp, abs=0.005)


def test_an_out_of_reach_leg_targets_what_it_can_reach():
    # A 4:30 70.3 is far beyond FTP 245 W in the weeks left.
    settings = Settings(**ATHLETE, goal_seconds=4 * 3600 + 30 * 60)
    weeks = season(settings)
    check = goal_check(HALF, settings, weeks, TODAY)
    bike = next(g for g in check.legs if g.leg.sport is Sport.BIKE)
    assert not bike.reachable and bike.target_seconds == bike.reachable_seconds > bike.goal_seconds
    effort = race_pace_effort(HALF, settings, weeks, TODAY)
    assert 245 * effort.bike_ftp == pytest.approx(check.reached.ftp_w * HALF.effort.bike_ftp, rel=0.01)


def test_race_pace_targets_need_thresholds():
    # No threshold, no numbers to hold: race pace stays the race type's usual effort.
    settings = Settings(goal_seconds=5 * 3600)
    assert race_pace_effort(HALF, settings, season(settings), TODAY) == HALF.effort


# The gap to the goal moves the split, never the hours


def test_the_biggest_gap_gets_more_of_the_split_within_the_hours():
    # The swim is furthest behind a 5:15 goal (CSS 1:55 against a goal pace near 1:55 /100 m with CSS + 9 s).
    athlete = {"ftp_w": 240, "run_threshold_s_per_km": 280, "swim_css_s_per_100m": 120, "body_weight_kg": 74}
    settings = Settings(**athlete, goal_seconds=5 * 3600 + 15 * 60)
    assert goal_emphasis(HALF, settings) is Sport.SWIM
    without = Settings(**athlete)
    with_goal, plain = HALF.sport_split(settings), HALF.sport_split(without)
    for group in SplitGroup:
        assert with_goal[group][0] > plain[group][0] and sum(with_goal[group]) == 100
    # The same mechanism as a weaker sport.
    assert with_goal == HALF.suggested_split(["swim"])
    # Weekly hours don't change.
    assert [w.hours for w in season(settings)] == [w.hours for w in season(without)]


def test_the_emphasis_moves_to_the_run_when_it_is_furthest_behind():
    settings = Settings(**{**ATHLETE, "run_threshold_s_per_km": 330}, goal_seconds=5 * 3600 + 30 * 60)
    assert goal_emphasis(HALF, settings) is Sport.RUN
    assert HALF.weaker(settings) == ["run"]
    # Already a weaker sport: nothing more.
    settings = settings.model_copy(update={"weaker_sports": ["run"]})
    assert HALF.weaker(settings) == ["run"]


def test_no_emphasis_when_on_goal_or_with_an_own_split():
    assert goal_emphasis(HALF, Settings(**ATHLETE, goal_seconds=6 * 3600)) is None
    own = Settings(**ATHLETE, goal_seconds=4 * 3600 + 45 * 60, split_base=(0.2, 0.5, 0.3))
    assert HALF.sport_split(own)[SplitGroup.BASE] == (20, 50, 30)


# Realism


def test_thresholds_improve_by_the_table_over_the_weeks_left():
    settings = Settings(**ATHLETE)
    weeks = season(settings)
    better = improved(settings, weeks, TODAY)
    assert better.ftp_w > 245 and better.run_threshold_s_per_km < 285 and better.swim_css_s_per_100m < 112
    # Nothing left to gain on race week.
    assert improved(settings, weeks, weeks[-1].start) == settings


def test_an_out_of_reach_goal_says_so_and_suggests_a_realistic_one():
    settings = Settings(**ATHLETE, goal_seconds=4 * 3600 + 30 * 60)
    shown = race_estimate(settings, HALF, season(settings), TODAY)
    assert shown["short_legs"] and shown["realistic"] and shown["made_up"] == ""
    assert any(t.startswith("The bike goal of ") and "needs an FTP of about" in t for t in shown["short_legs"])
    check = goal_check(HALF, settings, season(settings), TODAY)
    assert check.realistic_seconds > settings.goal_seconds and check.realistic_seconds % 60 == 0


def test_a_reachable_goal_has_no_warning():
    shown = race_estimate(Settings(**ATHLETE, goal_seconds=5 * 3600 + 45 * 60), HALF, season(Settings()), TODAY)
    assert shown["short_legs"] == [] and shown["realistic"] == "" and shown["made_up"] == ""
    assert shown["targets"].startswith("swim ") and "/100 m" in shown["targets"] and " W · " in shown["targets"]
    assert [r["goal"] for r in shown["rows"]][0] and all(r["goal"] for r in shown["rows"])


def _check(*legs: tuple[int, int, int], known: bool = True) -> GoalCheck:
    """A goal check from (goal, now, reachable) seconds for the swim, bike and run, and a transition at its goal."""
    swim, t1, bike, _, run = HALF.legs
    sports = [LegGoal(leg, *times, from_threshold=known) for leg, times in zip((swim, bike, run), legs, strict=True)]
    return GoalCheck([*sports, LegGoal(t1, 300, 400, 400, from_threshold=False)], 10, Settings(**ATHLETE))


def test_one_short_leg_is_not_out_of_reach_when_the_total_is_within_the_goal():
    check = _check((2000, 2200, 2100), (9000, 8900, 8800), (6000, 6000, 5900))
    assert [g.leg.sport for g in check.short_legs] == [Sport.SWIM]
    assert [g.leg.sport for g in check.spare_legs] == [Sport.BIKE, Sport.RUN]
    assert not check.out_of_reach


def test_a_goal_the_whole_race_cannot_meet_is_out_of_reach():
    check = _check((2000, 2400, 2300), (9000, 8900, 8800), (6000, 6000, 5950))
    assert check.out_of_reach
    # Never faster than the athlete's own goal.
    assert check.realistic_seconds > sum(g.goal_seconds for g in check.legs)


def test_every_leg_within_its_share_is_in_reach():
    check = _check((2000, 2100, 1990), (9000, 9000, 8800), (6000, 6100, 6000))
    assert check.short_legs == [] and not check.out_of_reach


def test_a_goal_met_exactly_is_in_reach():
    # 300 s for the transition: 17,300 s in all, not a whole minute, so rounding up first would flag it.
    exact = _check((2000, 2200, 2100), (9000, 9000, 8900), (6000, 6000, 6000))
    assert exact.short_legs and not exact.out_of_reach
    over = _check((2000, 2200, 2101), (9000, 9000, 8900), (6000, 6000, 6000))
    assert over.out_of_reach


def test_legs_without_thresholds_do_not_decide():
    assert not _check((2000, 2400, 2400), (9000, 9900, 9900), (6000, 6600, 6600), known=False).out_of_reach


def test_no_goal_suggests_a_faster_one():
    warned = set()
    for minutes in range(4 * 60, 6 * 60 + 30, 5):
        settings = Settings(**ATHLETE, goal_seconds=minutes * 60)
        weeks = season(settings)
        check = goal_check(HALF, settings, weeks, TODAY)
        shown = race_estimate(settings, HALF, weeks, TODAY)
        assert bool(shown["realistic"]) is check.out_of_reach
        assert bool(shown["made_up"]) is bool(check.short_legs and not check.out_of_reach)
        if check.out_of_reach:
            assert check.realistic_seconds > settings.goal_seconds
        warned.add(check.out_of_reach)
    assert warned == {True, False}


def test_the_season_page_says_which_legs_make_up_for_a_short_one(tmp_path):
    def page(goal: int) -> str:
        app = create_app(tmp_path / f"{goal}.db", today=lambda: TODAY)
        with TestClient(app) as client:
            sign_in(client)
            client.app.state.store.save_settings(Settings(**ATHLETE, goal_seconds=goal))
            return client.get("/season").text

    short = page(5 * 3600 + 5 * 60)
    assert "The swim falls short of its share of the goal, but the bike and run can make up for it." in short
    assert "The swim goal of " in short and "can reasonably reach about" in short
    assert "what you can reach where a leg falls short of it" in short
    assert "The goal looks out of reach" not in short and "A realistic goal" not in short
    over = page(4 * 3600 + 30 * 60)
    assert "The goal looks out of reach" in over and "A realistic goal is about" in over
    assert "make up for" not in over


def test_leg_goals_and_race_pace_notes_show_only_when_a_leg_is_behind():
    on_track = race_estimate(Settings(**ATHLETE, goal_seconds=5 * 3600 + 45 * 60), HALF, season(Settings()), TODAY)
    assert not any(r["behind"] for r in on_track["rows"]) and on_track["goal_detail"] is False
    settings = Settings(**ATHLETE, goal_seconds=4 * 3600 + 30 * 60)
    assert race_estimate(settings, HALF, season(settings), TODAY)["goal_detail"] is True


# No goal: the plan as before


def test_without_a_goal_nothing_changes():
    settings = Settings(**ATHLETE)
    weeks = season(settings)
    assert goal_check(HALF, settings, weeks, TODAY) is None
    assert goal_emphasis(HALF, settings) is None
    assert race_pace_effort(HALF, settings, weeks, TODAY) == HALF.effort
    assert race_pace(settings, TODAY) == HALF.effort
    assert HALF.sport_split(settings) == HALF.suggested_split([])
    shown = race_estimate(settings, HALF, weeks, TODAY)
    assert shown["targets"] == "" and shown["trend"] == [] and shown["short_legs"] == []
    assert all(r["goal"] == "" for r in shown["rows"])


# The trend at each test week


def test_trend_shows_the_estimate_at_each_test_week_from_the_thresholds_then():
    history = [
        ThresholdRecord(day=date(2026, 12, 8), ftp_w=220, run_threshold_s_per_km=300, swim_css_s_per_100m=118),
        ThresholdRecord(day=date(2026, 12, 18), ftp_w=230, run_threshold_s_per_km=295, swim_css_s_per_100m=116),
        ThresholdRecord(day=date(2027, 1, 29), ftp_w=245, run_threshold_s_per_km=285, swim_css_s_per_100m=112),
    ]
    settings = Settings(**ATHLETE, goal_seconds=5 * 3600 + 45 * 60, threshold_history=history)
    trend = goal_trend(settings, HALF, season(settings), date(2027, 2, 3))
    assert [t["label"] for t in trend] == ["Start", "Week 2", "Week 8"]
    times = [t["time"] for t in trend]
    assert times == sorted(times, reverse=True) and len(set(times)) == 3
    assert all(t["words"].endswith("goal") for t in trend)


def test_saving_thresholds_records_their_history():
    current = Settings(**ATHLETE, thresholds_updated=date(2026, 12, 18))
    form = {"thresholds_shown": "1", "ftp": "250", "run_pace": "4:45", "css": "1:52", "threshold_hr": ""}
    values = thresholds_from_form(current, form, date(2027, 1, 29))
    history = values["threshold_history"]
    # Thresholds from before the history count from the day they were set.
    assert [(r.day, r.ftp_w) for r in history] == [(date(2026, 12, 18), 245), (date(2027, 1, 29), 250)]
    # Threshold heart rate alone isn't part of the estimate.
    form = {**form, "ftp": "245", "threshold_hr": "170"}
    assert "threshold_history" not in thresholds_from_form(current, form, date(2027, 1, 29))


# Thresholds from synced test activities

T0 = datetime(2027, 1, 26, 7, 0, tzinfo=UTC)


def _samples(seconds: int, **fields) -> list[dict]:
    return [{"timestamp": T0 + timedelta(seconds=i), **{k: f(i) for k, f in fields.items()}} for i in range(seconds)]


def test_best_twenty_minutes_of_power_gives_ftp():
    # Warm-up at 150 W, 20 minutes at 260 W, cool-down at 120 W.
    ride = _samples(3600, power=lambda i: 260 if 900 <= i < 2100 else 150 if i < 900 else 120)
    test = read_test(fit_file(ride))
    assert best_average(test.power, 1200) == pytest.approx(260, abs=0.2)
    assert ftp_from(test) == 247


def test_best_thirty_minutes_of_distance_gives_threshold_pace():
    # 3.5 m/s for 30 minutes inside an easy run.
    speeds = [2.5] * 600 + [3.5] * 1800 + [2.5] * 600
    distance = [sum(speeds[:i]) for i in range(len(speeds))]
    test = read_test(fit_file(_samples(3000, distance=lambda i: distance[i])))
    assert best_distance(test.distance, 1800) == pytest.approx(6300, abs=4)
    assert run_threshold_from(test) == 286


def test_css_from_the_400_and_200_laps():
    laps = [{"total_timer_time": t, "total_distance": d} for d, t in ((300, 360), (400, 400), (200, 185), (100, 150))]
    test = read_test(fit_file(_samples(10), laps=laps))
    assert css_from(test) == 108  # (400 − 185) / 2
    assert css_from(read_test(fit_file(_samples(10)))) is None


def test_too_short_tests_give_nothing():
    test = read_test(fit_file(_samples(600, power=lambda i: 300)))
    assert ftp_from(test) is None and run_threshold_from(test) is None


def test_settings_offer_the_synced_test_results_and_use_them(tmp_path):
    test_week = date(2027, 1, 25)
    today = test_week + timedelta(days=5)
    app = create_app(tmp_path / "t.db", today=lambda: today)
    with TestClient(app) as client:
        sign_in(client)
        store: Store = client.app.state.store
        store.save_settings(store.settings().model_copy(update=ATHLETE | {"thresholds_updated": date(2026, 12, 18)}))
        # Planned ahead, from its Monday, as weeks are: a first solve on its Saturday leaves the days before empty.
        ensure_solved(store, test_week, through=test_week)
        schedule = store.schedule(test_week)
        bike = next(p for p in schedule.placements if p.session.name == TESTS[Sport.BIKE])
        start = datetime.combine(test_week + timedelta(days=bike.day), bike.start)
        start = start.replace(tzinfo=store.settings().zone()).astimezone(UTC)
        ride = [
            {"timestamp": start + timedelta(seconds=i), "power": 270 if 900 <= i < 2100 else 150}
            for i in range(bike.minutes * 60)
        ]
        activity = Activity("garmin", "t1", "bike", "cycling", "Bike test", start, bike.minutes * 60)
        store.save_activity(activity, fit_file(ride))

        results = latest(store, season(store.settings()), today)
        assert results is not None and results.values() == {"ftp_w": 256} and results.week.number == 8

        page = client.get("/settings/thresholds").text
        assert "Week 8's tests" in page and "FTP 256 W" in page and "Use these" in page
        r = client.post("/settings/thresholds/tests", follow_redirects=False)
        assert r.status_code == 303
        s = store.settings()
        assert s.ftp_w == 256 and s.threshold_dates["ftp_w"] == today
        assert s.threshold_dates["swim_css_s_per_100m"] == date(2026, 12, 18)
        assert [(r.day, r.ftp_w) for r in s.threshold_history] == [(date(2026, 12, 18), 245), (today, 256)]
        # Used: no longer offered.
        assert "Use these" not in client.get("/settings/thresholds").text


def _build_sessions(settings: Settings):
    from tri_planner.planning.plan import sessions_for

    # Build's loading weeks: a phase's hard sessions take turns, so the race-pace run and the race-pace intervals
    # are in different weeks.
    weeks = [w for w in season(settings) if w.phase.value == "Build" and not w.recovery and not w.test]
    return [s for w in weeks for s in sessions_for(settings, w)]
