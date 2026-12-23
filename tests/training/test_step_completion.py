"""Per-step completion: a done session's FIT laps against its workout's steps, and the purpose badge. Synthetic."""

from datetime import UTC, date, datetime, timedelta

from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import week_for
from tri_planner.planning.sessions import Intensity, Sport, monday_of
from tri_planner.planning.workouts import RECOVERY_PURPOSE, RED_DAY_STRENGTH, for_session, purpose, workout
from tri_planner.replanning.service import week_schedule
from tri_planner.storage.store import HealthDay
from tri_planner.training import readiness
from tri_planner.training.load import read_fit
from tri_planner.training.matching import step_completion
from tri_planner.web.app import create_app

START = datetime(2027, 1, 5, 7, 0, tzinfo=UTC)


def _record(seconds: float) -> dict:
    return {"timestamp": START + timedelta(seconds=seconds)}


def _swim_laps(cool_metres: int = 150) -> list[tuple[float, float]]:
    """A 60-minute endurance swim at a 1:52 CSS (400, 4 × 50 drill, 4 × 500, 200) as a watch records it."""
    laps = [(500.0, 400.0)] + [(68.0, 50.0), (15.0, 0.0)] * 4 + [(590.0, 500.0), (30.0, 0.0)] * 4
    return [*laps, (200.0, float(cool_metres))]


def test_fit_laps_are_read():
    laps = [{"total_timer_time": t, "total_distance": d} for t, d in ((300, 0), (720, 6000), (240, 0))]
    summary = read_fit(fit_file([_record(0), _record(1260)], laps=laps))
    assert summary is not None and summary.laps == ((300.0, 0.0), (720.0, 6000.0), (240.0, 0.0))


def test_a_followed_swim_marks_each_step_and_the_short_cool_down():
    w = workout("Endurance swim", Sport.SWIM, Intensity.EASY, 60, 112)
    done = step_completion(w.steps, tuple(_swim_laps()))
    assert done is not None
    assert [d.complete for d in done] == [True, True, True, False]
    assert (done[-1].planned, done[-1].done, done[-1].metres) == (200, 150, True)
    # The whole cool-down done, and one more lap after the workout ended: all complete.
    full = step_completion(w.steps, (*_swim_laps(200), (60.0, 0.0)))
    assert full is not None and all(d.complete for d in full)


def test_a_ride_matches_with_the_rest_folded_into_the_cool_down():
    w = workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75)
    # Warm-up 5 + 10, 3 × (12 + 4 rest), then the cool-down's 8 minutes less the last rest, then 8.
    laps = [(300, 0), (600, 0), *[(720, 0), (240, 0)] * 3, (240, 0), (480, 0)]
    done = step_completion(w.steps, tuple((float(s), float(m)) for s, m in laps))
    assert done is not None and all(d.complete for d in done)
    # Stopped 3 minutes into the last repeat: the repeats aren't complete and the cool-down isn't reached.
    stopped = step_completion(w.steps, tuple((float(s), 0.0) for s, _ in laps[:6]) + ((180.0, 0.0),))
    assert stopped is not None
    assert [d.complete for d in stopped[2:3]] == [False] and not stopped[3].reached


def test_laps_that_dont_follow_the_workout_give_no_marks():
    w = workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75)
    assert step_completion(w.steps, ()) is None
    assert step_completion(w.steps, ((4500.0, 0.0),)) is None  # one lap for the whole ride
    assert step_completion(w.steps, tuple((300.0, 0.0) for _ in range(15))) is None  # auto-laps every 5 minutes
    run = workout("Long run", Sport.RUN, Intensity.EASY, 60)
    assert step_completion(run.steps, tuple((300.0, 1000.0) for _ in range(12))) is None  # auto-laps every km


def test_purpose_by_session_type():
    assert purpose("Sweet-spot intervals", Sport.BIKE, Intensity.HARD) == "builds threshold"
    assert purpose("Race rehearsal brick", Sport.BRICK, Intensity.HARD) == "race rehearsal"
    assert purpose("Sweet-spot intervals", Sport.BIKE, Intensity.EASY) == RECOVERY_PURPOSE
    assert purpose("Strength: legs", Sport.STRENGTH, Intensity.EASY) == "strength and durability"
    assert purpose("Something new", Sport.RUN, Intensity.EASY) == ""


def _done_swim(tmp_path, laps_for):
    """A swim done yesterday with the laps ``laps_for(planned workout)`` gives, and its session page."""
    monday = date(2027, 1, 4)
    clock = [monday]
    app = create_app(tmp_path / "s.db", today=lambda: clock[0])
    store = app.state.store
    store.save_settings(store.settings().model_copy(update={"swim_css_s_per_100m": 112}))
    week = week_for(store.settings(), monday)
    schedule = week_schedule(store, week, monday)
    # The endurance swim, wherever the solver put it, done the day before "today". Not just the first swim: the
    # solver runs several workers against a time limit, so which swim comes first varies from run to run, and the
    # threshold swim's last line (easy then kick) still counts as complete when only its last lap is short.
    p = next(p for p in schedule.placements if p.session.name == "Endurance swim")
    clock[0] = monday + timedelta(days=p.day + 1)
    laps = laps_for(for_session(p.session, p.minutes, 112))
    day = week.start + timedelta(days=p.day)
    start = datetime(day.year, day.month, day.day, 7, 0, tzinfo=store.settings().zone()).astimezone(UTC)
    fit = fit_file([{"timestamp": start}, {"timestamp": start + timedelta(minutes=p.minutes)}], laps=laps)
    distance = sum(lap["total_distance"] for lap in laps)
    store.save_activity(
        Activity("garmin", "1", "swim", "lap_swimming", None, start, p.minutes * 60 - 60, distance, 130.0), fit
    )
    with sign_in(TestClient(app)) as c:
        return c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text


def _followed(w, short_by: int = 50) -> list[dict]:
    """The laps of a watch that followed ``w``, the last step stopped ``short_by`` metres early."""
    laps = []
    for s in w.steps:
        for _ in range(s.repeats):
            laps.append({"total_timer_time": s.seconds, "total_distance": s.distance_m})
            if s.repeats > 1 and s.rest_seconds:
                laps.append({"total_timer_time": s.rest_seconds, "total_distance": 0})
    last = w.steps[-1]
    laps[-1] = {"total_timer_time": last.seconds * 0.7, "total_distance": last.distance_m - short_by}
    return laps


def test_a_done_swim_shows_a_tick_per_step_and_what_was_done(tmp_path):
    shorts = []
    html = _done_swim(tmp_path, lambda w: shorts.append(w.steps[-1].distance_m - 50) or _followed(w))
    assert html.count('class="i i-check done-mark"') >= 2
    assert f'<span class="status status-partial small num">{shorts[0]:,} m</span>' in html
    assert 'class="zone' not in html


def test_a_done_swim_without_matching_laps_shows_no_marks(tmp_path):
    html = _done_swim(tmp_path, lambda w: [{"total_timer_time": 3000, "total_distance": 2000}])
    assert "done-mark" not in html and "status-partial small" not in html
    assert 'class="zone' in html


def test_session_details_say_why_a_session_is_in_the_plan(tmp_path):
    today = date(2027, 1, 6)
    app = create_app(tmp_path / "p.db", today=lambda: today)
    store = app.state.store
    week = week_for(store.settings(), monday_of(today))
    p = next(p for p in week_schedule(store, week, today).placements if p.day >= today.weekday())
    with sign_in(TestClient(app)) as c:
        html = c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text
    why = purpose(p.session.name, p.session.sport, p.session.intensity)
    assert why and f'<span class="badge">{week.phase.value} · {why}</span>' in html


def test_strength_on_a_red_day_keeps_the_loads_lighter(tmp_path):
    first = date(2027, 1, 4)
    app = create_app(tmp_path / "red.db", today=lambda: first)
    store = app.state.store
    week = week_for(store.settings(), first)
    schedule = week_schedule(store, week, first)
    p = next(p for p in schedule.placements if p.session.sport is Sport.STRENGTH)
    today = week.start + timedelta(days=p.day)
    app = create_app(tmp_path / "red.db", today=lambda: today)
    store = app.state.store
    for i in range(1, 29):
        store.save_health(HealthDay("garmin", today - timedelta(days=i), (58.0, 66.0)[i % 2], 27000, 80, 50, 80, 20))
    # Last night: HRV far down and resting heart rate up: red.
    store.save_health(HealthDay("garmin", today, 35.0, 27000, 80, 60, 80, 20))
    readiness.refresh(store, today - timedelta(days=7), today)
    with sign_in(TestClient(app)) as c:
        html = c.get("/today").text
    assert "Red:" in html
    assert f'<div class="target-box">{RED_DAY_STRENGTH}</div>' in html
