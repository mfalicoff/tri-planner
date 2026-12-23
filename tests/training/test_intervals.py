"""Each work interval of a done session against its target (`intervals`), from synthetic FIT laps, and what the session
page says about it."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.core.pool import Pool, PoolUnit
from tri_planner.core.settings import DistanceUnit, Settings
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import season, sessions_for, week_for
from tri_planner.planning.races import RaceEffort
from tri_planner.planning.sessions import Intensity, Sport
from tri_planner.planning.workouts import for_session, workout
from tri_planner.replanning.service import week_schedule
from tri_planner.training import intervals, workout_stats
from tri_planner.training.intervals import Reason, Verdict
from tri_planner.web.app import create_app

START = datetime(2027, 1, 5, 7, 0, tzinfo=UTC)
SETTINGS = Settings(swim_css_s_per_100m=112, run_threshold_s_per_km=285, ftp_w=240)
ON, EASY, HARD = Verdict.ON_TARGET, Verdict.TOO_EASY, Verdict.TOO_HARD


def lap(seconds: float, metres: float = 0, watts: float | None = None, rest: bool = False) -> dict:
    out = {"total_timer_time": seconds, "total_distance": metres, "intensity": int(rest)}
    return out | ({"avg_power": watts} if watts is not None else {})


def compared(w, laps: list[dict], settings: Settings = SETTINGS, sport: Sport | None = None) -> intervals.SetResult:
    """``w`` against a FIT file with these laps."""
    seconds = sum(x["total_timer_time"] for x in laps)
    recorded = workout_stats.read(
        fit_file([{"timestamp": START}, {"timestamp": START + timedelta(seconds=seconds)}], laps=laps)
    )
    sport = sport or w.steps[0].sport
    return intervals.compare(sport, w.steps, workout_stats.averaged(recorded, recorded.laps), settings, RaceEffort())


def verdicts(r: intervals.SetResult) -> list[Verdict]:
    return [i.verdict for i in r.intervals]


# An endurance swim at a 1:52 CSS: 400, 4 × 50 drill, 4 × 500 at 2:00–2:10 /100 m with 30 s rest, 200.
SWIM = workout("Endurance swim", Sport.SWIM, Intensity.EASY, 60, 112)


def swim_laps(*reps: float, rest: float = 30) -> list[dict]:
    warm = [lap(500, 400), *[lap(68, 50), lap(15, rest=True)] * 4]
    main = [x for seconds in reps for x in (lap(seconds, 500), lap(rest, rest=True))]
    return [*warm, *main, lap(260, 200)]


# Sweet spot, 75 min: warm-up 5 + 10, 3 × 12 at 211–223 W with 4 easy, then 4 (8 less the last rest) + 8 easy.
RIDE = workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75)


def ride_laps(*watts: float) -> list[dict]:
    main = [x for w in watts for x in (lap(720, 6000, w), lap(240, 1500, 110, rest=True))]
    return [lap(300, 2000, 120), lap(600, 5000, 160), *main, lap(240, 1500, 140), lap(480, 3000, 100)]


# Tempo: 15 min warm-up, 3 × 8 min in zone 3 with 2 easy, then a cool-down.
RUN = workout("Tempo or hills", Sport.RUN, Intensity.HARD, 55)


def run_laps(*paces: float) -> list[dict]:
    """The run followed, its repeats at these paces (seconds per km)."""
    out, reps = [], iter(paces)
    carry = 0
    for s in RUN.steps:
        for _ in range(s.repeats):
            pace = next(reps) if s.repeats > 1 else 380
            out.append(lap(s.seconds - carry, (s.seconds - carry) / pace * 1000))
            carry = 0
            if s.repeats > 1:
                out.append(lap(s.rest_seconds, s.rest_seconds / 420 * 1000, rest=True))
        carry = s.rest_seconds if s.repeats > 1 else 0
    return out


def test_every_swim_repeat_on_pace_with_its_target_and_what_was_done():
    r = compared(SWIM, swim_laps(605, 614, 612, 610))
    assert verdicts(r) == [ON] * 4 and r.met and r.reason is None
    first = r.intervals[0]
    assert (first.amount, first.label, first.target, first.unit) == ("500 m", "steady", "2:00–2:10 /100 m", "/100 m")
    assert (first.easier, first.harder, first.done) == (130, 120, 121)
    assert (first.seconds, first.metres) == (605, 500)


def test_long_rests_at_the_wall_never_count():
    """Two minutes at the wall instead of 30 s: the whole swim's pace is far off, every repeat is on target."""
    laps = swim_laps(605, 614, 612, 610, rest=150)
    assert sum(x["total_timer_time"] for x in laps) / sum(x["total_distance"] for x in laps) * 100 > 130
    assert verdicts(compared(SWIM, laps)) == [ON] * 4
    # A lap at the wall is a rest even when the watch doesn't mark it.
    unmarked = [x | {"intensity": 0} for x in laps]
    assert verdicts(compared(SWIM, unmarked)) == [ON] * 4


def test_some_missed():
    r = compared(SWIM, swim_laps(605, 660, 612, 585))
    assert verdicts(r) == [ON, EASY, ON, HARD]
    assert r.on_target == 2 and not r.met
    assert compared(SWIM, swim_laps(605, 660, 612, 610)).met  # 3 of 4 is enough


def test_the_shown_edges_are_on_target_and_nothing_past_them():
    assert intervals.judge(Sport.SWIM, 130.4, 130, 120) is ON
    assert intervals.judge(Sport.SWIM, 130.6, 130, 120) is EASY
    assert intervals.judge(Sport.SWIM, 119.4, 130, 120) is HARD
    assert intervals.judge(Sport.BIKE, 210.6, 211, 223) is ON
    assert intervals.judge(Sport.BIKE, 224, 211, 223) is HARD
    # Open edges: a watt target of zone 5, a pace of zone 1.
    assert intervals.judge(Sport.BIKE, 400, 252, None) is ON and intervals.judge(Sport.BIKE, 240, 252, None) is EASY
    assert intervals.judge(Sport.RUN, 500, None, 367) is ON and intervals.judge(Sport.RUN, 350, None, 367) is HARD


def test_stopping_early_leaves_repeats_cut_short_and_not_done():
    laps = swim_laps(605, 614)[:-2] + [lap(30, rest=True), lap(240, 200)]
    r = compared(SWIM, laps)
    assert verdicts(r) == [ON, ON, Verdict.CUT_SHORT, Verdict.NOT_DONE]
    assert r.intervals[2].done == 120 and r.intervals[3].done is None


def test_extra_or_missing_laps_give_no_verdict():
    good = swim_laps(605, 614, 612, 610)
    split = [*good[:9], lap(300, 250), lap(305, 250), *good[10:]]  # the first 500 cut in two by a press of lap
    without_a_rest = [*good[:10], *good[11:]]
    for laps in (split, without_a_rest, [*good, lap(60, 50), lap(60, 50)], [lap(3400, 2800)]):
        r = compared(SWIM, laps)
        assert r.reason is Reason.UNMATCHED and not r.intervals and not r.met
    # One lap after the workout ended is the watch still running.
    assert verdicts(compared(SWIM, [*good, lap(45)])) == [ON] * 4


def test_rests_that_no_lap_shows_give_no_verdict():
    """Laps of the repeats only, or repeats with their rest inside: the pace can't be told from the rest."""
    r = compared(SWIM, [x for x in swim_laps(605, 614, 612, 610) if x["total_distance"]])
    assert r.reason is Reason.UNMATCHED


def test_a_repeat_marked_as_a_rest_gives_no_verdict():
    laps = swim_laps(605, 614, 612, 610)
    laps[9]["intensity"] = 1
    assert compared(SWIM, laps).reason is Reason.UNMATCHED


def test_no_laps():
    assert intervals.compare(Sport.SWIM, SWIM.steps, [], SETTINGS, RaceEffort()).reason is Reason.NO_LAPS


def test_bike_power():
    r = compared(RIDE, ride_laps(215, 200, 222))
    assert [i.target for i in r.intervals] == ["211–223 W"] * 3
    assert verdicts(r) == [ON, EASY, ON] and [i.done for i in r.intervals] == [215, 200, 222]
    assert verdicts(compared(RIDE, ride_laps(215, 240, 222))) == [ON, HARD, ON]


def test_a_ride_without_power_has_no_verdict():
    laps = [{k: v for k, v in x.items() if k != "avg_power"} for x in ride_laps(215, 215, 215)]
    assert compared(RIDE, laps).reason is Reason.NO_VALUE


def test_power_from_the_recording_when_the_laps_have_none():
    r = workout_stats.Recording(seconds=20, power=(100.0,) * 10 + (200.0,) * 10)
    laps = workout_stats.averaged(r, [workout_stats.Lap(10, 0, False), workout_stats.Lap(10, 0, False)])
    assert [x.avg_power for x in laps] == [100, 200]


@pytest.mark.parametrize("unit", [DistanceUnit.KM, DistanceUnit.MILES])
def test_run_pace_in_the_athletes_unit(unit):
    settings = SETTINGS.model_copy(update={"distance_unit": unit})
    count = next(s.repeats for s in RUN.steps if s.repeats > 1)
    r = compared(RUN, run_laps(*[310] * (count - 1), 360), settings)
    assert verdicts(r) == [ON] * (count - 1) + [EASY]
    assert r.intervals[0].unit == ("/km" if unit is DistanceUnit.KM else "/mi")
    assert r.intervals[0].target.endswith(r.intervals[0].unit)


def test_a_yard_pool_compares_in_yards():
    pool = Pool(length=25, unit=PoolUnit.YARDS)
    settings = SETTINGS.model_copy(update={"pool": pool})
    w = workout("Endurance swim", Sport.SWIM, Intensity.EASY, 60, 112, pool=pool)
    r = compared(w, followed(w, slow=(0,)), settings)
    assert verdicts(r) == [EASY] + [ON] * (len(r.intervals) - 1)
    first = r.intervals[0]
    assert first.unit == "/100 yd" and first.target.endswith("/100 yd") and first.amount.endswith(" yd")
    assert first.done == pytest.approx(140 * 0.9144)


def test_auto_laps_every_kilometre_give_no_verdict():
    assert compared(RUN, [lap(330, 1000)] * 10).reason is Reason.UNMATCHED


def test_only_work_with_numbers_to_meet_counts():
    # Strides are by feel: the easy running before them is what has a target.
    strides = workout("Easy run with strides", Sport.RUN, Intensity.EASY, 40)
    assert list(intervals.work_steps(strides.steps, SETTINGS, RaceEffort())) == [0]
    # The easy swim between a test's two time trials is a rest.
    test = workout("Swim test: 400 m and 200 m time trials (CSS)", Sport.SWIM, Intensity.HARD, 45)
    work = intervals.work_steps(test.steps, SETTINGS, RaceEffort())
    assert [test.steps[i].distance_m for i in work] == [400, 200]
    walk = workout("Run-walk: 4 min run, 1 min walk", Sport.RUN, Intensity.EASY, 30)
    assert not intervals.work_steps(walk.steps, SETTINGS, RaceEffort())


def test_no_threshold_is_no_target():
    for w in (SWIM, RIDE, RUN):
        assert intervals.compare(w.steps[0].sport, w.steps, [], Settings(), RaceEffort()).reason is Reason.NO_TARGET


# The session page


def page(tmp_path, name: str, laps_for, log_as=None, **thresholds) -> str:
    """The page of the week's session ``name``, done yesterday with the laps ``laps_for(its workout)`` gives."""
    monday = date(2027, 1, 4)
    clock = [monday]
    app = create_app(tmp_path / "s.db", today=lambda: clock[0], run_jobs=False)
    store = app.state.store
    store.save_settings(store.settings().model_copy(update={"swim_css_s_per_100m": 112, **thresholds}))
    week = week_for(store.settings(), monday)
    p = next(p for p in week_schedule(store, week, monday).placements if p.session.name == name)
    clock[0] = monday + timedelta(days=p.day + 1)
    day = monday + timedelta(days=p.day)
    start = datetime(day.year, day.month, day.day, 7, 0, tzinfo=store.settings().zone()).astimezone(UTC)
    laps = laps_for(for_session(p.session, p.minutes, 112))
    seconds = sum(x["total_timer_time"] for x in laps) or p.minutes * 60
    fit = fit_file([{"timestamp": start}, {"timestamp": start + timedelta(seconds=seconds)}], laps=laps or None)
    metres = sum(x["total_distance"] for x in laps) or 2000
    store.save_activity(Activity("garmin", "1", p.session.sport.value, "x", None, start, seconds, metres, 130.0), fit)
    with sign_in(TestClient(app)) as c:
        return c.get(f"/session/{monday}/{p.session.id}").text


def followed(w, slow: tuple[int, ...] = (), rest: float = 120) -> list[dict]:
    """The laps of a swim that followed ``w`` at 2:03 /100 m, the main set's repeats in ``slow`` at 2:20."""
    laps, n = [], 0
    for s in w.steps:
        for _ in range(s.repeats):
            pace = 123
            if s.part.value == "Main set":
                pace = 140 if n in slow else 123
                n += 1
            laps.append(lap(s.distance_m * pace / 100, s.distance_m))
            if s.repeats > 1:
                laps.append(lap(rest, rest=True))
    return laps


def test_the_page_shows_each_repeat_and_one_verdict(tmp_path):
    count = []
    html = page(tmp_path, "Endurance swim", lambda w: count.append(w.steps[2].repeats) or followed(w))
    n = count[0]
    words = f"{n} of {n} reps on pace" if n > 1 else "pace on target"
    assert "Main set pace" in html and words in html
    assert "2:00–2:10 /100 m" in html and "2:03 /100 m" in html
    assert "<td>Pace</td>" not in html  # the whole session's pace is the stats', without the rests
    assert "off target" not in html and "No pace verdict" not in html


def test_the_page_says_a_missed_repeat_was_too_slow(tmp_path):
    html = page(tmp_path, "Endurance swim", lambda w: followed(w, slow=(0,)))
    assert "too slow" in html and "2:20 /100 m" in html


def test_the_page_says_why_there_is_no_verdict(tmp_path):
    html = page(tmp_path, "Endurance swim", lambda w: [lap(3000, 2000)])
    assert "No pace verdict: the swim&#39;s laps don&#39;t match the workout&#39;s steps." in html
    assert "on pace" not in html and "on target" not in html and "off target" not in html
    assert "Main set pace" not in html


def test_a_ride_or_run_of_one_block_shows_its_own_value(tmp_path):
    html = page(
        tmp_path,
        "Long run",
        lambda w: [lap(s.seconds, s.seconds / (350 if s.part.value == "Main set" else 420) * 1000) for s in w.steps],
        run_threshold_s_per_km=285,
    )
    assert "Main set pace" in html and "5:50 /km" in html and "pace on target" in html
    assert "one by one" not in html


@pytest.mark.parametrize("split", [True, False])
def test_a_brick_compares_the_ride_and_the_run(tmp_path, split):
    """Each part by the laps of its own activity; one multisport activity can't be told apart."""
    first = date(2027, 1, 4)
    clock = [first]
    app = create_app(tmp_path / "b.db", today=lambda: clock[0], run_jobs=False)
    store = app.state.store
    store.save_settings(store.settings().model_copy(update={"ftp_w": 240, "run_threshold_s_per_km": 285}))
    week = next(
        w for w in season(store.settings()) if any(s.sport is Sport.BRICK for s in sessions_for(store.settings(), w))
    )
    clock[0] = week.start
    p = next(p for p in week_schedule(store, week, week.start).placements if p.session.sport is Sport.BRICK)
    day = week.start + timedelta(days=p.day)
    clock[0] = day + timedelta(days=1)
    at = datetime(day.year, day.month, day.day, 8, 0, tzinfo=store.settings().zone()).astimezone(UTC)
    steps = for_session(p.session, p.minutes).steps
    effort = RaceEffort()
    for sport in (Sport.BIKE, Sport.RUN) if split else ():
        its = [s for s in steps if s.sport is sport]
        edges = intervals.work_steps(its, store.settings(), effort)
        laps = []
        for i, s in enumerate(its):
            low, high = edges.get(i, (600, 600))
            value = (low + high) / 2
            laps.append(lap(s.seconds, s.seconds / (value if sport is Sport.RUN else 120) * 1000, value))
        seconds = sum(s.seconds for s in its)
        fit = fit_file([{"timestamp": at}, {"timestamp": at + timedelta(seconds=seconds)}], laps=laps)
        store.save_activity(Activity("garmin", sport.value, sport.value, "x", None, at, seconds, 9000, 130.0), fit)
        at += timedelta(seconds=seconds + 120)
    if not split:
        store.save_activity(Activity("garmin", "1", "other", "multi_sport", None, at, p.minutes * 60, 60000, 130.0))
    with sign_in(TestClient(app)) as c:
        html = c.get(f"/session/{week.start}/{p.session.id}").text
    if split:
        assert "Ride power" in html and "Run pace" in html
        assert "ride: power on target, run: pace on target" in html
    else:
        assert "No power verdict: the ride isn&#39;t one activity of its own" in html
        assert "No pace verdict: the run isn&#39;t one activity of its own" in html
