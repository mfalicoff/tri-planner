"""How easy training really was (`intensity`, `intensity_page`). Synthetic recordings and readings only."""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.core.settings import DistanceUnit, Settings
from tri_planner.planning import races, workouts
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.plan import season
from tri_planner.planning.planner import week_sessions
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.sources import macrofactor
from tri_planner.storage.store import Store
from tri_planner.training import aerobic, intensity, workout_stats
from tri_planner.training.intensity import EasySession, Split
from tri_planner.training.workout_stats import Basis
from tri_planner.web import aerobic_page, intensity_page
from tri_planner.web.app import create_app

TODAY = date(2027, 2, 23)  # a Tuesday, in week 12
START = datetime(2027, 2, 20, 9, tzinfo=UTC)
SETTINGS = Settings(
    threshold_hr=165,
    ftp_w=240,
    run_threshold_s_per_km=285,
    swim_css_s_per_100m=110,
    plan_start=date(2026, 12, 7),
    race_date=date(2027, 6, 13),
    timezone="UTC",
)


def recorded(minutes: float, **columns) -> bytes:
    """A FIT file with a record a second; each column is a number or a function of the second."""
    return fit_file(
        [
            {"timestamp": START + timedelta(seconds=i)} | {k: v(i) if callable(v) else v for k, v in columns.items()}
            for i in range(round(minutes * 60))
        ]
    )


def found(fit: bytes, sport: str) -> dict:
    return aerobic.read(workout_stats.read(fit), sport).effort


def measured(fit: bytes, sport: str, settings: Settings = SETTINGS, **more):
    return intensity.measure(found(fit, sport), sport, settings, settings.threshold_hr, **more)


# One recording, by each kind of data


def test_a_ride_goes_by_power():
    # 20 min at 150 W (zone 2), 20 at 200 (zone 3), 20 at 230 (zone 4), with a low heart rate that has no say.
    basis, split = measured(recorded(60, power=lambda i: (150, 200, 230)[i // 1200], heart_rate=110), "bike")
    assert basis is Basis.POWER and split.total == 3600
    assert split.easy == pytest.approx(1200, abs=30) and split.hard == pytest.approx(1200, abs=30)
    assert sum(split.percents) == 100


def test_power_that_jumps_about_is_judged_by_the_effort():
    # Between 100 and 220 W every few seconds: an easy 160 on average, though half the seconds are over zone 2.
    _, split = measured(recorded(30, power=lambda i: 100 if i // 5 % 2 else 220), "bike")
    assert split.easy_share > 0.98


def test_a_ride_without_power_goes_by_heart_rate():
    # Cycling's zones: easy ends at 83% of 165 (137 bpm), moderate at 94% (155).
    basis, split = measured(recorded(30, heart_rate=lambda i: 130 if i < 900 else 145), "bike")
    assert basis is Basis.HEART_RATE and (split.easy, split.moderate, split.hard) == (900, 900, 0)


def test_a_run_goes_by_pace_and_by_heart_rate_on_hills_and_treadmills():
    run = recorded(30, speed=2.8, heart_rate=152)  # 5:57 /km is easy; 152 bpm is in zone 3
    basis, split = measured(run, "run")
    assert basis is Basis.PACE and split.easy_share == 1
    for where in ({"hilly": True}, {"indoors": True}):
        basis, split = measured(run, "run", **where)
        assert basis is Basis.HEART_RATE and split.moderate == 1800
    no_heart = recorded(30, speed=2.8)
    assert measured(no_heart, "run") and measured(no_heart, "run", hilly=True) is None


def test_miles_judge_a_run_the_same():
    miles = SETTINGS.model_copy(update={"distance_unit": DistanceUnit.MILES})
    run = recorded(30, speed=lambda i: 2.8 if i < 900 else 3.3)
    assert measured(run, "run", miles) == measured(run, "run")


def swim(laps, lengths_s: float | None = None) -> workout_stats.Recording:
    return workout_stats.Recording(
        seconds=1800, laps=tuple(workout_stats.Lap(s, m, rest) for s, m, rest in laps), swum_s=lengths_s
    )


def test_a_swim_goes_by_its_laps_and_rests_at_the_wall_are_nothing():
    # 400 m at 2:10 /100 m (easy), 60 s at the wall, 200 m at CSS (hard), a rest.
    laps = [(520, 400, False), (60, 0, True), (220, 200, False), (30, 0, True)]
    kept = intensity.facts(swim(laps, 740), "swim")
    basis, split = intensity.measure(kept, "swim", SETTINGS, 165)
    assert basis is Basis.PACE and (split.easy, split.moderate, split.hard) == (520, 0, 220)


def test_rests_inside_an_unmarked_lap_dont_make_a_swim_easy():
    one_lap = [(1500, 1000, False)]  # 2:30 /100 m with the rests, 1:50 without
    split = intensity.measure(intensity.facts(swim(one_lap, 1100), "swim"), "swim", SETTINGS, None)[1]
    assert split.hard == pytest.approx(1100) and split.easy == 0


def test_a_session_with_nothing_to_go_by_is_left_out():
    bare = SETTINGS.model_copy(
        update={"ftp_w": None, "threshold_hr": None, "run_threshold_s_per_km": None, "swim_css_s_per_100m": None}
    )
    assert measured(recorded(30, power=150), "bike", bare) is None
    assert measured(recorded(30, speed=2.8), "run", bare) is None
    assert intensity.measure(intensity.facts(swim([(520, 400, False)]), "swim"), "swim", bare, None) is None
    assert measured(recorded(30, speed=8.0), "bike") is None  # speed alone says nothing on a bike
    assert intensity.measure(None, "run", SETTINGS, 165) is None
    # A heart rate for half of the ride only.
    assert measured(recorded(30, heart_rate=lambda i: 130 if i < 900 else 255), "bike") is None


def test_standing_still_isnt_easy_training():
    stops = recorded(30, speed=lambda i: 0.0 if 600 <= i < 900 else 2.8, heart_rate=130)
    assert found(stops, "run")["of"] == 1500
    trainer = recorded(30, speed=0.0, heart_rate=130)  # a trainer the watch thinks stands still
    assert measured(trainer, "bike")[1].easy == 1800


def test_the_reading_keeps_facts_and_a_new_threshold_judges_them_again():
    kept = found(recorded(30, power=175), "bike")
    assert kept["power"] == {"from": 175, "s": [1800]}
    easy, hard = (
        intensity.measure(kept, "bike", SETTINGS.model_copy(update={"ftp_w": w}), None)[1] for w in (240, 190)
    )
    assert easy.easy_share == 1 and hard.hard == 1800


# The plan, measured the same way

EFFORT = races.RaceEffort()


def planned(name: str, sport: Sport, minutes: int, level: Intensity = Intensity.EASY) -> Split:
    return intensity.planned(workouts.workout(name, sport, level, minutes).steps, EFFORT)[sport.value]


def test_the_plans_split_is_its_workouts_minutes_by_their_targets():
    ride = workouts.sweet_spot(75)
    split = intensity.planned(ride.steps, EFFORT)["bike"]
    work = next(s for s in ride.steps if s.repeats > 1)
    assert split.total == 75 * 60  # the rests between repeats are easy riding
    assert split.moderate + split.hard == pytest.approx(work.repeats * work.seconds)
    assert split.moderate == pytest.approx(work.repeats * work.seconds * 0.4)  # 88–90 of 88–93% of FTP


def test_a_swims_planned_rests_at_the_wall_arent_counted():
    w = workouts.css_intervals(45)
    rests = sum((s.repeats - 1) * s.rest_seconds for s in w.steps)
    assert rests and intensity.planned(w.steps, EFFORT)["swim"].total == w.total_seconds - rests


def test_a_brick_is_split_by_its_ride_and_its_run():
    split = intensity.planned(workouts.brick(120, race=True).steps, EFFORT)
    assert set(split) == {"bike", "run"} and split["bike"].moderate and split["run"].moderate


def test_a_ride_done_as_planned_measures_as_the_plan():
    """The acceptance of the whole comparison: a recording that holds each step's target has the plan's split."""
    watts = {1: 110, 2: 155, 3: 198, 4: 228, 5: 270}
    for w in (workouts.race_pace_intervals(90), workouts._steady(Sport.BIKE, 60), workouts.long_ride_with_efforts(180)):
        seconds = []
        for s in w.steps:
            zone = workouts.zones_of(s.sport, s.target, EFFORT)[1]
            for n in range(s.repeats):
                seconds += [watts[zone]] * s.seconds
                if n < s.repeats - 1:
                    seconds += [watts[s.rest.high]] * s.rest_seconds
        done = measured(recorded(len(seconds) / 60, power=lambda i, x=seconds: x[i]), "bike")[1]
        plan = intensity.planned(w.steps, EFFORT)["bike"]
        assert done.easy_share == pytest.approx(plan.easy_share, abs=0.02)


@pytest.mark.parametrize("race_type", ["sprint", "olympic", "70.3", "ironman"])
def test_the_plans_80_percent_is_time_not_sessions(race_type):
    settings = SETTINGS.model_copy(update={"race_type": race_type})
    total, easy, count = Split(), 0, 0
    for week in season(settings):
        for s in week_sessions(settings, week, None):
            if s.sport is Sport.STRENGTH:
                continue
            steps = workouts.for_session(s, None, 110).steps
            total += intensity.together(intensity.planned(steps, races.race_type(settings).effort).values())
            easy, count = easy + (s.intensity is Intensity.EASY), count + 1
    assert 0.78 <= total.easy_share <= 0.92
    assert easy / count < 0.75


# Easy sessions regularly too hard


def easy_ride(days_ago: int, above: float, **more) -> EasySession:
    done = more.pop("done", Split(3600 * (1 - above), 3600 * above, 0))
    return EasySession(
        TODAY - timedelta(days=days_ago), "bike", "Endurance ride", "/x", Split(3600), done, Basis.POWER, **more
    )


def test_three_easy_rides_too_hard_are_named_the_latest_first():
    rides = [easy_ride(d, above) for d, above in ((20, 0.6), (13, 0.7), (6, 0.8), (2, 0.1))]
    (said,) = intensity.easy_too_hard(rides)
    assert [s.above for s in said.sessions] == pytest.approx([0.8, 0.7, 0.6]) and said.judged == 4
    note = intensity_page._note(said)
    assert note.title == "3 of your last 4 easy rides were harder than easy"
    assert note.sessions[0][:2] == ("Endurance ride, Feb 17", "80% above easy") and "FTP" in note.detail


def test_nothing_is_said_when_it_is_rare_close_or_thin():
    assert not intensity.easy_too_hard([easy_ride(d, 0.9) for d in (2, 6)])  # two sessions
    assert not intensity.easy_too_hard([easy_ride(d, 0.45) for d in range(8)])  # near the line
    mostly_easy = [easy_ride(d, 0.9) for d in range(3)] + [easy_ride(d, 0.1) for d in range(3, 8)]
    assert not intensity.easy_too_hard(mostly_easy)
    assert not intensity.easy_too_hard([easy_ride(d, 0, done=None) for d in range(6)])


def test_hills_and_heat_arent_held_against_a_session():
    explained = [easy_ride(d, 0.9, explained=True) for d in range(4)]
    assert not intensity.easy_too_hard(explained)
    (said,) = intensity.easy_too_hard(explained[:1] + [easy_ride(d, 0.9) for d in (5, 9, 12)])
    assert said.judged == 3 and intensity_page._note(said).more == "1 on hills or in heat isn’t counted."


# The weeks, and the page


@pytest.fixture
def store(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    macrofactor.ensure_tables(store)
    store.save_settings(SETTINGS)
    store.mark_set_up()
    return store


WEEKS = season(SETTINGS)
RIDE = {"of": 3600, "power": {"from": 150, "s": [3600]}}
HARD_RIDE = {"of": 3600, "power": {"from": 200, "s": [3600]}}
RUN = {"of": 3600, "speed": {"from": 280, "s": [3600]}}


def activity(sid: str, sport: str, day: date, minutes: float = 60, hour: int = 9, type_key: str = "") -> Activity:
    start = datetime.combine(day, time(hour), UTC)
    return Activity("garmin", sid, sport, type_key or sport, "x", start, minutes * 60, utc_offset_min=0)


def do(store: Store, sid: str, sport: str, day: date, effort: dict | None, minutes: float = 60, **more) -> None:
    store.save_activity(activity(sid, sport, day, minutes, **more))
    reading = vars(aerobic.Reading(effort=effort)) if effort else {}
    store.save_aerobic_reading("garmin", sid, aerobic.VERSION, reading)


def placed(session: Session, day: int) -> Placement:
    return Placement(session, day, "Morning", time(9), session.minutes, indoor=False, shortened=False)


def plan_week(store: Store, monday: date) -> None:
    """Two endurance rides, an interval ride and an easy run, an hour each."""
    hard = Session("bike-9", Sport.BIKE, "Sweet-spot intervals", 60, Intensity.HARD, key=True)
    sessions = [Session(f"bike-{n}", Sport.BIKE, "Endurance ride", 60) for n in (1, 2)]
    sessions += [hard, Session("run-1", Sport.RUN, "Easy run", 60)]
    placements = [placed(x, day) for x, day in zip(sessions, (0, 2, 4, 6), strict=True)]
    store.save_schedule(Schedule(monday, placements, [], [], [], 0, True))


def splits(store: Store, today: date = TODAY, settings: Settings = SETTINGS):
    measure = intensity_page._Measure(store, settings, today)
    return intensity_page.week_splits(store, settings, WEEKS, today, measure, EFFORT)


def monday(weeks_ago: int) -> date:
    return date(2027, 2, 22) - timedelta(weeks=weeks_ago)


def test_a_swim_in_open_water_isnt_judged_by_its_pace(store):
    plan_week(store, monday(1))
    laps = {"laps": [[1200.0, 1000.0]]}
    do(store, "pool", "swim", monday(1), laps, minutes=20, type_key="lap_swimming")
    do(store, "lake", "swim", monday(1) + timedelta(days=1), laps, minutes=20, type_key="open_water_swimming")
    week = splits(store)[-2]
    assert week.minutes["swim"] == 40 and week.measured["swim"] == 20
    assert "Strength, the race, swims in open water and other activities" in page(store)


def test_a_mixed_week_by_sport_with_a_session_left_out(store):
    plan_week(store, monday(1))
    do(store, "a", "bike", monday(1), RIDE)
    do(store, "b", "bike", monday(1) + timedelta(days=2), HARD_RIDE)
    do(store, "c", "run", monday(1) + timedelta(days=6), RUN)
    do(store, "none", "run", monday(1) + timedelta(days=4), None, minutes=30)
    do(store, "gym", "strength", monday(1) + timedelta(days=1), None)
    do(store, "game", "other", monday(1) + timedelta(days=1), None, hour=20)
    week = splits(store)[-2]
    assert week.done == {"bike": Split(3600, 3600, 0), "run": Split(3600, 0, 0)}
    assert week.minutes == {"bike": 120, "run": 90} and week.measured == {"bike": 120, "run": 60}
    row = intensity_page._week_row(week)
    assert row.done == (67, 33, 0) and row.partly == "from 3 h of 3.5 h"
    assert row.plan and 80 < row.plan[0] < 100
    assert intensity_page._table_row(week)["cells"][0] == (None, None)  # no swims


def test_a_week_with_no_activities(store):
    plan_week(store, monday(1))
    do(store, "old", "bike", monday(3), RIDE)
    week = splits(store)[-2]
    assert week.done == {} and week.minutes == {} and intensity_page._week_row(week).done is None
    text = page(store)
    assert "Nothing measured" in text


def test_a_sport_without_data_is_left_out_of_both_sides(store):
    plan_week(store, monday(1))
    for n in range(4):
        do(store, f"r{n}", "run", monday(1) + timedelta(days=n), RUN)
    do(store, "ride", "bike", monday(1) + timedelta(days=5), None)
    (week,) = [w for w in splits(store) if w.week.start == monday(1)]
    assert week.compared("bike") == Split() and week.compared("run").easy_share == 1
    assert intensity_page._headline([week])[0] == "100% of your training was easy, close to the plan’s 100%"
    assert intensity_page._left_out([week]) == [
        "Rides aren’t in it: they need power and your FTP, or heart rate and your threshold heart rate."
    ]


def test_a_session_logged_by_hand_counts_as_not_measured(store):
    plan_week(store, monday(1))
    do(store, "a", "bike", monday(1), RIDE)
    at = datetime.combine(monday(1) + timedelta(days=6), time(9), UTC)
    store.save_log(SessionLog(monday(1), "run-1", "run", "Easy run", at, "done", 60, 3, at))
    week = splits(store)[-2]
    assert week.minutes["run"] == 60 and "run" not in week.measured


def test_the_race_isnt_training(store):
    last = WEEKS[-1]
    do(store, "race", "bike", SETTINGS.race_date, HARD_RIDE)
    do(store, "openers", "bike", last.start, RIDE)
    week = splits(store, today=SETTINGS.race_date)[-1]
    assert week.done == {"bike": Split(3600)} and week.minutes == {"bike": 60}


def test_the_headline_says_which_way_and_not_when_little_is_measured():
    def week(done: Split, minutes: float) -> intensity_page.WeekSplit:
        plan = {"bike": Split(80, 20)}
        measured = {"bike": done.total / 60}
        return intensity_page.WeekSplit(WEEKS[0], plan, {"bike": done}, {"bike": minutes}, measured)

    def said(easy: float, hours: float = 5, of: float = 5) -> str:
        return intensity_page._headline([week(Split(easy * hours * 3600, (1 - easy) * hours * 3600), of * 60)])[0]

    assert said(0.7) == "70% of your training was easy; the plan had 80%"
    assert said(0.78) == "78% of your training was easy, close to the plan’s 80%"
    assert said(0.95) == "95% of your training was easy, more than the plan’s 80%"
    assert said(0.7, hours=2, of=2) == said(0.7, hours=4, of=9) == "Too little measured to compare yet"
    assert intensity_page._headline([])[0] == "Nothing to compare yet"


def test_easy_rides_too_hard_are_named_from_their_sessions(store):
    for n in range(1, 4):
        plan_week(store, monday(n))
        do(store, f"a{n}", "bike", monday(n), HARD_RIDE)
        do(store, f"hard{n}", "bike", monday(n) + timedelta(days=4), HARD_RIDE)  # it was meant to be
    text = page(store)
    assert "3 of your last 3 easy rides were harder than easy" in text
    assert f'<a href="/session/{monday(1).isoformat()}/bike-1">Endurance ride, Feb 15</a>' in text
    assert "Sweet-spot intervals, " not in text
    # In the heat, two of the three left aren't a habit.
    hour = {"at": datetime.combine(monday(1), time(9), UTC).isoformat(), "temperature_c": 34, "feels_like_c": 38}
    store.save_activity_weather("garmin", "a1", [{**hour, "rain_mm": 0, "snow_cm": 0, "wind_kmh": 5, "code": 0}])
    assert "were harder than easy" not in page(store)


def page(store: Store, url: str = "/season") -> str:
    client = sign_in(TestClient(create_app(store.path, today=lambda: TODAY)))
    r = client.get(url)
    assert r.status_code == 200
    return r.text


def test_the_season_page_reads_no_file(store, monkeypatch):
    monkeypatch.setattr(workout_stats, "read", lambda data: pytest.fail("a page read a FIT file"))
    plan_week(store, monday(1))
    for n in range(4):
        do(store, f"r{n}", "bike", monday(1) + timedelta(days=n), RIDE)
    store.save_activity(activity("waiting", "swim", monday(2)), recorded(5, heart_rate=120))
    text = page(store)
    assert "How easy was your training?" in text and "100% of your training was easy" in text
    assert "still being read" in text and "your plan doesn’t change" in text


def test_without_recordings_the_page_is_as_it_was(store):
    store.save_activity(activity("a", "bike", monday(1)))
    assert "How easy was your training?" not in page(store)


def test_the_job_reads_swims_too(store, monkeypatch):
    monkeypatch.setattr(aerobic_page.time, "sleep", lambda seconds: None)
    laps = [{"total_timer_time": 520, "total_distance": 400, "intensity": 0}]
    beats = [{"timestamp": START + timedelta(seconds=i), "heart_rate": 120} for i in range(520)]
    store.save_activity(activity("s", "swim", START.date(), 9), fit_file(beats, laps=laps))
    aerobic_page.read_job(store).run()
    assert store.aerobic_readings(aerobic.VERSION)[("garmin", "s")]["effort"] == {"laps": [[520.0, 400.0]]}


def test_a_finished_season_is_compared_as_a_whole_without_what_to_do_now(store):
    old = SETTINGS.model_copy(update={"plan_start": date(2026, 6, 1), "race_date": date(2026, 11, 29)})
    store.save_past_season(old)
    for n in (6, 12, 18):
        start = date(2026, 6, 1) + timedelta(weeks=n)
        plan_week(store, start)
        do(store, f"a{n}", "bike", start, HARD_RIDE)
        do(store, f"b{n}", "bike", start + timedelta(days=2), RIDE)
    text = page(store, "/season?race=2026-11-29")
    assert "50% of your training was easy; the plan had" in text and "Jul 13 – Oct 11" in text
    assert "harder than easy" not in text
