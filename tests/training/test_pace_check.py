"""New training paces suggested when key sessions keep missing or beating their targets (`pace_check`): the rule on
synthetic sessions, the days that don't count, and the athlete's answers on Today. Every threshold here is invented."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.core.pool import Pool, PoolUnit
from tri_planner.core.settings import DistanceUnit, Settings, ThresholdRecord, TrainingBreak
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import week_for
from tri_planner.planning.planner import ChangeKind, Rule
from tri_planner.planning.races import TESTS
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.planning.workouts import for_session
from tri_planner.replanning import pace_answers
from tri_planner.replanning.service import after_week_edit, week_schedule
from tri_planner.sending import send_workouts
from tri_planner.sources import health_import
from tri_planner.sources.health_import import NutritionDay
from tri_planner.storage.store import HealthDay, JobRun
from tri_planner.training import pace_check
from tri_planner.training.pace_check import Evidence, Explained, Outcome, Suggestion, Why, assess, trend
from tri_planner.web import personal_data, today
from tri_planner.web.app import create_app

MONDAY = date(2027, 1, 4)
TODAY = date(2027, 1, 29)  # a Friday, week 8
SETTINGS = Settings(swim_css_s_per_100m=112, run_threshold_s_per_km=285, ftp_w=240, threshold_hr=170)
SLOW, FAST, HELD = Outcome.SLOW, Outcome.FAST, Outcome.HELD
NAMES = {
    Sport.SWIM: "Threshold intervals (CSS)",
    Sport.BIKE: "Sweet-spot intervals",
    Sport.RUN: "Tempo or hills",
}


# The rule


def seen(*outcomes, off: float = 2, share: float = 0.02, **kw) -> list[Evidence]:
    """Sessions two days apart, off target by ``off``; ``(outcome, why)`` for one that doesn't count."""
    out = []
    for i, o in enumerate(outcomes):
        outcome, why = o if isinstance(o, tuple) else (o, None)
        out.append(Evidence(MONDAY + timedelta(days=2 * i), outcome, off, share, why, **kw))
    return out


@pytest.mark.parametrize("way", [SLOW, FAST])
def test_one_session_never_decides(way):
    assert trend(seen(way)) is None
    assert trend(seen(HELD, HELD, way)) is None
    assert trend(seen(HELD, way, HELD, way)) is None  # half of them isn't a pattern


@pytest.mark.parametrize("way", [SLOW, FAST])
def test_two_or_three_of_the_last_ones_do(way):
    assert trend(seen(way, way)) is way
    assert trend(seen(way, HELD, way)) is way
    assert trend(seen(way, HELD, way, way)) is way
    assert trend(seen(HELD, HELD, way, HELD, way, way)) is way  # the last four


def test_a_held_last_session_or_one_the_other_way_stops_it():
    assert trend(seen(SLOW, SLOW, HELD)) is None
    assert trend(seen(SLOW, FAST, SLOW, SLOW)) is None


def test_the_new_css_is_the_issues_example():
    s = assess(SETTINGS, Sport.SWIM, seen(SLOW, HELD, SLOW, SLOW))
    assert isinstance(s, Suggestion)
    assert (s.current, s.value, s.faster, s.capped) == (112, 114, False, False)
    assert len(s.off_target) == 3 and len(s.sessions) == 4


def test_each_sport_moves_the_right_way():
    def value(sport, way):
        return assess(SETTINGS, sport, seen(way, way, off=5, share=0.015)).value

    assert value(Sport.BIKE, SLOW) == 236 and value(Sport.BIKE, FAST) == 244
    assert value(Sport.RUN, SLOW) == 289 and value(Sport.RUN, FAST) == 281


def test_a_change_is_capped_at_3_percent_slower_and_2_faster():
    def change(sport, way):
        s = assess(SETTINGS, sport, seen(way, way, off=20, share=0.2))
        assert s.capped
        return s.value - s.current

    assert change(Sport.SWIM, SLOW) == 3 and change(Sport.SWIM, FAST) == -2
    assert change(Sport.BIKE, SLOW) == -7 and change(Sport.BIKE, FAST) == 4
    assert change(Sport.RUN, SLOW) == 8 and change(Sport.RUN, FAST) == -5


def test_a_change_too_small_to_matter_isnt_suggested():
    assert assess(SETTINGS, Sport.BIKE, seen(SLOW, SLOW, off=1, share=0.004)) is None


def test_a_yard_pools_seconds_are_stored_per_100_m():
    yards = SETTINGS.model_copy(update={"pool": Pool(length=25, unit=PoolUnit.YARDS)})
    assert assess(yards, Sport.SWIM, seen(SLOW, SLOW, off=2.8)).value == 115  # 2.8 s per 100 yd is 3.1 per 100 m


def test_sessions_left_out_dont_count_but_are_named():
    s = assess(SETTINGS, Sport.SWIM, seen(SLOW, (SLOW, Why.HEAT), SLOW))
    assert isinstance(s, Suggestion) and len(s.sessions) == 2 and [e.why for e in s.left_out] == [Why.HEAT]
    e = assess(SETTINGS, Sport.SWIM, seen(SLOW, HELD, (SLOW, Why.NIGHT)))
    assert isinstance(e, Explained) and [x.why for x in e.left_out] == [Why.NIGHT]
    # Beating targets on days that don't count isn't worth a note.
    assert assess(SETTINGS, Sport.SWIM, seen((FAST, Why.HEAT), (FAST, Why.HEAT))) is None


def test_no_threshold_no_suggestion():
    assert assess(Settings(), Sport.SWIM, seen(SLOW, SLOW)) is None


# Sessions as the watch records them


class Season:
    """An app with done key sessions, each following its workout with its repeats ``past`` a target's edge."""

    def __init__(self, tmp_path, **settings):
        self.day = TODAY
        self.now = lambda: datetime.combine(self.day, time(12), UTC)
        self.app = create_app(tmp_path / "p.db", today=lambda: self.day, now=self.now, run_jobs=False)
        self.store = self.app.state.store
        base = {"swim_css_s_per_100m": 112, "run_threshold_s_per_km": 285, "ftp_w": 240, "threshold_hr": 170}
        self.store.save_settings(self.store.settings().model_copy(update={**base, **settings}))
        self.schedules: dict[date, Schedule] = {}

    def add(self, day: date, sport: Sport, past: float, hr: int | None = 150, *, indoor=True, test=False, **kw) -> None:
        """``past``: seconds slower than the slow edge (fewer watts), or when negative faster than the fast one; 0 is
        in the middle of the target."""
        from tri_planner.planning.races import RaceEffort
        from tri_planner.training import intervals

        settings = self.store.settings()
        name = TESTS[sport] if test else kw.pop("name", NAMES[sport])
        s = Session(f"{sport.value}-{day.isoformat()}", sport, name, 60, Intensity.HARD, key=True, test=test)
        monday = day - timedelta(days=day.weekday())
        schedule = self.schedules.setdefault(monday, Schedule(monday, [], [], [], [], 0, True))
        schedule.placements.append(Placement(s, day.weekday(), "Morning", time(7), 60, indoor, False))
        self.store.save_schedule(schedule)
        steps = for_session(s, 60, settings.swim_css_s_per_100m, settings.pool).steps
        edges = intervals.work_steps(steps, settings, RaceEffort())
        unshown = settings.pool.pace_stored if sport is Sport.SWIM else lambda x: x
        laps, carry = [], 0
        for i, step in enumerate(steps):
            low, high = edges.get(i, (None, None))
            value = None
            if low is not None or high is not None:
                sign = -1 if sport is Sport.BIKE else 1
                middle = (low + high) / 2 if low and high else (low or high)
                value = low + sign * past if past > 0 else high + sign * past if past < 0 else middle
            for _ in range(step.repeats):
                # The rest after a ride's or run's last repeat is the start of its cool-down.
                seconds = step.seconds - (carry if step.repeats == 1 else 0)
                metres = step.distance_m or seconds * 3
                if sport is Sport.SWIM:
                    seconds = metres * (unshown(value) if value else 130) / 100
                elif sport is Sport.RUN:
                    metres = seconds / (value or 400) * 1000
                row = {"total_timer_time": seconds, "total_distance": metres, "intensity": 0}
                row |= {"avg_heart_rate": hr} if hr else {}
                row |= {"avg_power": round(value or 120)} if sport is Sport.BIKE else {}
                laps.append(row)
                if step.repeats > 1 and step.rest_seconds:
                    rest = {"total_timer_time": step.rest_seconds, "total_distance": 0, "intensity": 1}
                    laps.append(row | rest)
            carry = step.rest_seconds if step.repeats > 1 else 0
        start = datetime.combine(day, time(7), tzinfo=settings.zone()).astimezone(UTC)
        total = sum(x["total_timer_time"] for x in laps)
        fit = fit_file([{"timestamp": start}, {"timestamp": start + timedelta(seconds=total)}], laps=laps)
        kind = kw.pop("type_key", {"swim": "lap_swimming", "bike": "cycling", "run": "running"}[sport.value])
        distance = sum(x["total_distance"] for x in laps)
        a = Activity("garmin", s.id, sport.value, kind, None, start, total, distance, 130.0)
        self.store.save_activity(a, fit)

    def review(self):
        return pace_check.review(self.store, self.store.settings(), self.day)

    def client(self) -> TestClient:
        return sign_in(TestClient(self.app))


DAYS = [date(2027, 1, 12), date(2027, 1, 19), date(2027, 1, 26)]


@pytest.fixture
def plan(tmp_path):
    return Season(tmp_path)


@pytest.mark.parametrize(
    ("sport", "past", "value"),
    [(Sport.SWIM, 2, 114), (Sport.RUN, 4, 289), (Sport.BIKE, 5, 234), (Sport.SWIM, -2, 110), (Sport.RUN, -4, 281)],
)
def test_key_sessions_off_target_suggest_a_new_threshold(plan, sport, past, value):
    for day in DAYS:
        plan.add(day, sport, past)
    (s,) = plan.review()
    assert isinstance(s, Suggestion) and s.sport is sport and s.value == value and len(s.sessions) == 3


def test_nothing_is_suggested_for_a_sport_that_is_off_ill_or_injured(plan):
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)
    for sports, found in ((["swim"], 0), (["run"], 1)):
        off = TrainingBreak(kind="injured", start=TODAY, through=TODAY, sports=sports)
        plan.store.save_settings(plan.store.settings().model_copy(update={"breaks": [off]}))
        assert len(plan.review()) == found


def test_one_bad_session_or_sessions_on_target_suggest_nothing(plan):
    plan.add(DAYS[0], Sport.SWIM, 0)
    plan.add(DAYS[1], Sport.SWIM, 0)
    plan.add(DAYS[2], Sport.SWIM, 6)
    plan.add(DAYS[2], Sport.RUN, 20)
    found = pace_check.gather(plan.store, plan.store.settings(), TODAY)
    assert [e.outcome for e in found[Sport.SWIM]] == [HELD, HELD, SLOW] and len(found[Sport.RUN]) == 1
    assert plan.review() == []


def test_beating_targets_with_a_high_heart_rate_is_a_harder_session_not_a_new_threshold(plan):
    for day in DAYS:
        plan.add(day, Sport.RUN, -4, hr=168)  # tempo is under 94% of 170
    assert plan.review() == []


def test_without_a_heart_rate_the_effort_is_unknown(plan):
    for day in DAYS:
        plan.add(day, Sport.SWIM, -2, hr=None)
        plan.add(day, Sport.RUN, -4, hr=None)  # faster than tempo is still slower than threshold: it says nothing
    (s,) = plan.review()
    assert s.sport is Sport.SWIM and s.faster and not s.effort_known
    with plan.client() as c:
        assert "tell how hard they felt" in c.get("/today").text


def test_a_session_without_a_verdict_is_not_a_miss(plan):
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)
    for day in DAYS[1:]:
        a = plan.store.activity("garmin", f"swim-{day}")
        plan.store.save_activity(a, fit_file([{"timestamp": a.start}], laps=[]))
    assert plan.review() == []


def test_a_session_stopped_before_half_of_it_doesnt_tell(plan):
    from tri_planner.planning.races import RaceEffort
    from tri_planner.training.intervals import Interval, SetResult, Verdict

    def outcome(*verdicts):
        done = [Interval(0, "", "", "", 115, 111, "", v, 118.0) for v in verdicts]
        return pace_check.outcome_of(SetResult(Sport.SWIM, tuple(done)), (), RaceEffort())

    slow, on, missed = Verdict.TOO_EASY, Verdict.ON_TARGET, Verdict.NOT_DONE
    assert outcome(slow, missed, missed) is None
    assert outcome(on, on, missed, missed) is None  # not a miss: what was done was on pace
    assert outcome(slow, slow, slow, missed)[0] is SLOW
    assert outcome(slow, on, slow, on)[1] == 1.5  # the average over the repeats, those on target included
    assert outcome(slow, on, slow, Verdict.TOO_HARD, Verdict.TOO_HARD) is None


def test_old_sessions_dont_count(plan):
    plan.add(date(2027, 1, 5), Sport.SWIM, 2)
    plan.add(DAYS[2], Sport.SWIM, 2)
    assert plan.review() == []


def test_misses_against_an_old_threshold_dont_count_again(plan):
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)
    s = plan.store.settings()
    records = [ThresholdRecord(day=date(2026, 12, 7), swim_css_s_per_100m=108)]
    records.append(ThresholdRecord(day=DAYS[1], swim_css_s_per_100m=112))
    plan.store.save_settings(s.model_copy(update={"threshold_history": records}))
    assert plan.review() == []
    # Another sport's change leaves the swims alone.
    records[1] = ThresholdRecord(day=DAYS[1], swim_css_s_per_100m=108, ftp_w=240)
    plan.store.save_settings(s.model_copy(update={"threshold_history": records}))
    assert len(plan.review()) == 1


def test_a_test_starts_the_count_again(plan):
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)
    plan.add(DAYS[1] + timedelta(days=1), Sport.SWIM, 0, test=True)
    assert plan.review() == []


def test_a_test_days_away_settles_it(plan):
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)
    schedule = Schedule(date(2027, 2, 1), [], [], [], [], 0, True)
    test = Session("swim-9", Sport.SWIM, TESTS[Sport.SWIM], 45, Intensity.HARD, key=True, test=True)
    schedule.placements.append(Placement(test, 1, "Morning", time(7), 45, True, False))
    plan.store.save_schedule(schedule)
    assert plan.review() == []


def test_a_goals_race_pace_missed_says_nothing_about_the_threshold(plan):
    def race_intervals():
        for day in DAYS:
            plan.add(day, Sport.BIKE, 8, name="Race-pace intervals")

    race_intervals()
    assert len(plan.review()) == 1
    s = plan.store.settings()
    plan.store.save_settings(s.model_copy(update={"goal_seconds": 4 * 3600 + 1800}))
    assert plan.review() == []


# Days that don't count


def hot(plan, day: date, sport: Sport, feels: float = 36.0) -> None:
    hour = {"at": f"{day}T07:00:00+00:00", "temperature_c": feels - 2, "feels_like_c": feels}
    hour |= {"rain_mm": 0, "snow_cm": 0, "wind_kmh": 5, "code": 0}
    plan.store.save_activity_weather("garmin", f"{sport.value}-{day}", [hour])


def nights(plan, bad: dict[date, dict]) -> None:
    from tri_planner.training import readiness

    first = date(2026, 12, 10)
    for i in range((TODAY - first).days + 1):
        day = first + timedelta(days=i)
        night = {"hrv_ms": 60 + 2 * (i % 2), "sleep_seconds": 7.5 * 3600, "sleep_score": 80, "resting_hr": 50}
        plan.store.save_health(HealthDay("garmin", day, **{**night, "body_battery_high": 80, **bad.get(day, {})}))
    readiness.refresh(plan.store, first, TODAY)


def test_runs_in_heat_are_explained_not_suggested(plan):
    for day in DAYS:
        plan.add(day, Sport.RUN, 6, indoor=False)
        hot(plan, day, Sport.RUN)
    (e,) = plan.review()
    assert isinstance(e, Explained) and {x.why for x in e.left_out} == {Why.HEAT}
    with plan.client() as c:
        html = c.get("/today").text
        assert "Your run threshold stays at 4:45 /km" in html and "Jan 12 (in heat)" in html
        assert "as your run threshold from now on" not in html
        c.post("/today/pace/run", data={"answer": "seen"})
        assert "stays at 4:45" not in c.get("/today").text


def test_unknown_weather_is_said_not_taken_for_cool(plan):
    for day in DAYS:
        plan.add(day, Sport.RUN, 6, indoor=False)
    (s,) = plan.review()
    assert s.unknown == ["the weather", "readiness", "fuelling"]
    for day in DAYS:
        hot(plan, day, Sport.RUN, feels=12)
    (s,) = plan.review()
    assert s.unknown == ["readiness", "fuelling"]


@pytest.mark.parametrize(
    ("night", "why"),
    [({"sleep_seconds": 4 * 3600}, Why.NIGHT), ({"sleep_score": 30}, Why.NIGHT), ({"hrv_ms": 40}, Why.READINESS)],
)
def test_a_bad_night_or_low_readiness_doesnt_count(plan, night, why):
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)
    nights(plan, {DAYS[1]: night, DAYS[2]: night})
    (e,) = plan.review()
    assert isinstance(e, Explained) and [x.why for x in e.left_out] == [why, why]


def test_under_fuelled_days_dont_count(plan):
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)
    rows = []
    for i in range(28):
        day = TODAY - timedelta(days=i)
        rows.append(NutritionDay("macrofactor", day, calories_kcal=900, weight_kg=74))
    health_import.ensure_tables(plan.store)
    health_import.save_days(plan.store, rows, {r.day: set(health_import.FIELDS) for r in rows})
    (e,) = plan.review()
    assert isinstance(e, Explained) and {x.why for x in e.left_out} == {Why.FUELLING}


# The answers


def missed_swims(plan) -> None:
    for day in DAYS:
        plan.add(day, Sport.SWIM, 2)


def test_today_asks_and_nothing_changes_until_answered(plan):
    missed_swims(plan)
    with plan.client() as c:
        html = c.get("/today").text
    assert "Use 1:54 /100 m as your CSS from now on?" in html
    assert "You missed CSS pace in your last 3 threshold swims, by about 2 s per 100 m." in html
    assert "Use 1:54<" in html and "Keep 1:52<" in html and "Test it next week" in html
    assert plan.store.settings().swim_css_s_per_100m == 112


def test_the_estimate_is_in_race_days_forecast_once_there_is_one(plan, monkeypatch):
    from tri_planner.planning.races import estimate, format_goal, race_type
    from tri_planner.sources import race_forecast

    missed_swims(plan)
    hot = race_forecast.RaceForecast("", 0, 0, "", 33.0, 70.0, 20.0, 14)
    monkeypatch.setattr(race_forecast, "current", lambda *_: hot)
    s = hot.on(plan.store.settings())
    then = format_goal(estimate(race_type(s), s.model_copy(update={"swim_css_s_per_100m": 114})).seconds)
    with plan.client() as c:
        assert f"becomes {then})" in c.get("/today").text
    assert f"becomes {then})" in today.today_view(plan.store, TODAY)["paces"][0]["effect"]  # with no time given


def test_using_it_changes_the_threshold_its_history_and_the_watch(plan):
    missed_swims(plan)
    plan.store.save_settings(plan.store.settings().model_copy(update={"thresholds_updated": MONDAY}))
    plan.store.save_secret(send_workouts.KEY_NAME, "x", "xxxx", None)
    plan.store.set_state(send_workouts.METHOD_STATE, send_workouts.INTERVALS)
    job = send_workouts.send_job(plan.store, lambda: None, None, lambda: TODAY, plan.now)
    later = datetime.now(UTC) + timedelta(days=4000)  # after every solve, but before the change below
    plan.now = lambda: later + timedelta(hours=1)
    plan.store.save_job_run(JobRun(send_workouts.JOB, later, later, True, None, later, None, 0))
    assert not job.due()
    s = pace_check.suggestion(plan.store, Sport.SWIM, TODAY)
    pace_answers.use(plan.store, s, TODAY, plan.now())
    settings = plan.store.settings()
    assert settings.swim_css_s_per_100m == 114
    assert (
        pace_check.changed_on(settings, Sport.SWIM) == TODAY and pace_check.changed_on(settings, Sport.BIKE) == MONDAY
    )
    assert [(r.day, r.swim_css_s_per_100m) for r in settings.threshold_history] == [(MONDAY, 112), (TODAY, 114)]
    assert settings.ftp_w == 240
    assert plan.review() == [] and job.due()


def test_the_answers_through_the_page(plan):
    missed_swims(plan)
    with plan.client() as c:
        # A page left open that suggested another value changes nothing.
        c.post("/today/pace/swim", data={"answer": "use", "value": "120"})
        assert plan.store.settings().swim_css_s_per_100m == 112
        html = c.post("/today/pace/swim", data={"answer": "use", "value": "114"}).text
        assert "Your CSS is now 1:54 /100 m" in html and "from now on?" not in html
        assert plan.store.settings().swim_css_s_per_100m == 114
        # Sent twice, it changes once.
        c.post("/today/pace/swim", data={"answer": "use", "value": "114"})
        assert plan.store.settings().swim_css_s_per_100m == 114
        assert c.post("/today/pace/golf", data={"answer": "use"}).status_code == 400
        assert c.get("/today?pace=used-golf").status_code == 200


def test_a_declined_suggestion_comes_back_only_later_and_on_new_sessions(plan):
    missed_swims(plan)
    with plan.client() as c:
        html = c.post("/today/pace/swim", data={"answer": "keep", "value": "114"}).text
    assert "Your CSS stays at 1:52 /100 m" in html and "before Feb 12" in html
    assert plan.store.settings().swim_css_s_per_100m == 112 and plan.review() == []
    plan.add(date(2027, 2, 2), Sport.SWIM, 2)
    plan.add(date(2027, 2, 4), Sport.SWIM, 2)
    plan.day = date(2027, 2, 11)
    assert plan.review() == []  # new misses, but too soon
    plan.day = date(2027, 2, 12)
    (s,) = plan.review()
    assert [e.day for e in s.sessions] == [date(2027, 2, 2), date(2027, 2, 4)]


def test_after_the_wait_one_new_miss_isnt_enough(plan):
    missed_swims(plan)
    pace_answers.keep(plan.store, Sport.SWIM, TODAY)
    plan.add(date(2027, 2, 2), Sport.SWIM, 2)
    plan.day = date(2027, 2, 13)
    assert plan.review() == []


def test_a_test_goes_into_next_week_with_undo(plan):
    missed_swims(plan)
    settings = plan.store.settings()
    monday = date(2027, 2, 1)
    week = week_for(settings, monday)
    if week.test:
        pytest.skip("the default season tests that week")
    week_schedule(plan.store, week, TODAY)
    with plan.client() as c:
        html = c.post("/today/pace/swim", data={"answer": "test", "value": "114"}).text
        assert "Next week has a swim test" in html
        tests = [p for p in plan.store.schedule(monday).placements if p.session.test]
        assert [p.session.sport for p in tests] == [Sport.SWIM]
        (change,) = plan.store.edits(monday).active(ChangeKind.TEST)
        assert change.rule is Rule.PACES
        assert "as you asked" in c.get(f"/week/{monday}").text
        c.post(f"/week/{monday}/changes/{change.key}/undo")
    assert not any(p.session.test for p in plan.store.schedule(monday).placements)
    assert plan.store.settings().swim_css_s_per_100m == 112 and plan.review() == []
    after_week_edit(plan.store, week, TODAY)


def test_a_goal_the_new_threshold_puts_out_of_reach_is_said(plan):
    from tri_planner.planning.plan import season
    from tri_planner.planning.races import goal_check, race_type
    from tri_planner.web import pace_check_view

    missed_swims(plan)
    s = pace_check.suggestion(plan.store, Sport.SWIM, TODAY)
    said = set()
    for goal in range(4 * 3600, 7 * 3600, 60):
        settings = plan.store.settings().model_copy(update={"goal_seconds": goal})
        view = pace_check_view.suggestion_view(settings, s, TODAY, season(settings), True, False)
        new = pace_check.with_value(settings, s, TODAY)
        out = [goal_check(race_type(x), x, season(x), TODAY).out_of_reach for x in (settings, new)]
        words = {(True, True): "stays out of reach", (False, True): "is then out of reach", (False, False): ""}
        expected = words[tuple(out)]
        assert expected in view["goal"] and bool(expected) == bool(view["goal"])
        said.add(tuple(out))
    assert said == {(True, True), (False, True), (False, False)}


def test_units_and_a_plan_without_data(plan, tmp_path):
    for day in DAYS:
        plan.add(day, Sport.RUN, 6)
    plan.store.save_settings(plan.store.settings().model_copy(update={"distance_unit": DistanceUnit.MILES}))
    with plan.client() as c:
        html = c.get("/today").text
    assert "/mi as your run threshold from now on?" in html and "s per mi" in html
    empty = create_app(tmp_path / "none.db", today=lambda: TODAY, run_jobs=False).state.store
    assert pace_check.review(empty, empty.settings(), TODAY) == []


def test_the_kept_laps_are_read_once_and_go_with_synced_data(plan, monkeypatch):
    missed_swims(plan)
    (before,) = plan.review()
    monkeypatch.setattr(pace_check.workout_stats, "recorded_laps", lambda *a: pytest.fail("read again"))
    assert plan.review() == [before]
    monkeypatch.undo()
    # A new recording of the same workout is read again; deleting the activity takes its laps along.
    a = plan.store.activity("garmin", f"swim-{DAYS[0]}")
    plan.store.save_activity(a, plan.store.activity_fit(a.source, a.source_id))
    assert plan.store.activity_laps(a.source, a.source_id) is None
    assert plan.review() == [before]
    with plan.store.db:
        plan.store.db.execute("delete from activities")
    assert plan.store.db.execute("select count(*) from activity_laps").fetchone() == (0,)
    assert personal_data.TABLES["activity_laps"].synced


def test_a_run_on_hills_doesnt_count(plan):
    for day in DAYS:
        plan.add(day, Sport.RUN, 6)
        key = ("garmin", f"run-{day}")
        fit = pace_check.load.fit_summary(plan.store, plan.store.activity(*key))
        hilly = replace(fit, distance_m=10000.0, graded_distance_m=10500.0)
        plan.store.save_fit_summary(*key, vars(hilly))
    (e,) = plan.review()
    assert isinstance(e, Explained) and {x.why for x in e.left_out} == {Why.HILLS}
