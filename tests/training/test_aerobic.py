"""Aerobic efficiency and heart rate drift (`aerobic`, `aerobic_page`). Synthetic recordings and readings only."""

import math
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.core.settings import DistanceUnit, Settings
from tri_planner.planning.activity import Activity
from tri_planner.sources import macrofactor
from tri_planner.storage.store import Store
from tri_planner.training import aerobic, workout_stats
from tri_planner.training.aerobic import Reading, Session, Verdict, Why
from tri_planner.web import aerobic_page
from tri_planner.web.app import create_app

TODAY = date(2027, 2, 23)
START = datetime(2027, 2, 20, 9, tzinfo=UTC)
SETTINGS = Settings(threshold_hr=165, plan_start=date(2026, 12, 7), timezone="UTC")


def recorded(minutes: int = 60, timer=None, **columns) -> bytes:
    """A FIT file with a record a second; each column is a number or a function of the second."""
    rows = [
        {"timestamp": START + timedelta(seconds=i)} | {k: v(i) if callable(v) else v for k, v in columns.items()}
        for i in range(minutes * 60)
    ]
    return fit_file(rows, timer=timer)


def easy_run(minutes: int = 60, **more) -> bytes:
    return recorded(
        minutes,
        **{"heart_rate": 140, "speed": 2.8, "distance": lambda i: i * 2.8, "enhanced_altitude": 100.0} | more,
    )


def judged(fit: bytes, sport: str = "run", settings: Settings = SETTINGS, **more) -> Session:
    reading = aerobic.read(workout_stats.read(fit), sport)
    s = Session(TODAY, sport, reading, **more)
    return aerobic.replace(s, why=aerobic.judge(s, settings, settings.threshold_hr))


# One recording


def test_a_steady_easy_run_counts_with_its_metres_per_heartbeat():
    s = judged(easy_run())
    assert s.why is None
    assert s.reading.per_beat == pytest.approx(2.8 * 60 / 140)
    assert s.reading.seconds == 45 * 60 and s.reading.drift == pytest.approx(0)


def test_the_warm_up_and_the_end_are_left_out():
    warming = judged(easy_run(heart_rate=lambda i: 100 if i < 600 else 120 if i >= 3300 else 140))
    assert warming.why is None and warming.reading.hr == 140


def test_intervals_are_left_out_of_both_measures():
    s = judged(easy_run(speed=lambda i: 4.0 if i // 240 % 2 else 2.4, heart_rate=145))
    assert s.why is Why.UNEVEN and s.reading.drift is None


def test_a_run_without_heart_rate_or_with_a_patchy_one_is_left_out():
    none = judged(recorded(speed=2.8, distance=lambda i: i * 2.8, enhanced_altitude=100.0))
    assert none.why is Why.HEART_RATE and none.reading.per_beat is None
    dropout = judged(easy_run(heart_rate=lambda i: 0 if 1000 < i < 1600 else 140))
    assert dropout.why is Why.HEART_RATE
    locked = judged(easy_run(heart_rate=lambda i: 140 if i < 2000 else 165))  # a wrist sensor on the cadence
    assert locked.why is Why.HEART_RATE


def test_a_hilly_run_is_marked_and_a_flat_one_with_a_noisy_altimeter_is_not():
    # 30 m up and down every kilometre or so
    hilly = judged(easy_run(enhanced_altitude=lambda i: 100 + 15 * math.sin(i * 2.8 / 1000 * 2 * math.pi)))
    assert hilly.why is Why.HILLY and hilly.reading.hills > 20
    down = judged(easy_run(enhanced_altitude=lambda i: 300 - i * 2.8 * 0.02))
    assert down.why is Why.HILLY  # downhill all the way flatters as much
    assert judged(easy_run(enhanced_altitude=lambda i: 100 + i % 2)).why is None
    flat = recorded(heart_rate=140, speed=2.8, distance=lambda i: i * 2.8)
    assert judged(flat).why is Why.NO_ALTITUDE


def test_stops_and_pauses_are_not_training():
    def speed(i):
        return 0.0 if 1500 <= i < 1560 or 2400 <= i < 2460 else 2.8  # two traffic lights

    s = judged(easy_run(speed=speed))
    assert s.why is None and s.reading.seconds == 45 * 60 - 120
    timer = [(START + timedelta(seconds=1500), True), (START + timedelta(seconds=2100), False)]
    paused = judged(easy_run(timer=timer))
    assert paused.reading.seconds == 35 * 60 and paused.why is None


def test_too_short_too_hard_hot_after_another_or_on_a_treadmill():
    assert judged(easy_run(25)).why is Why.SHORT
    assert judged(easy_run(30)).why is None
    assert judged(easy_run(heart_rate=149)).why is Why.HARD  # from 90% of 165
    assert judged(easy_run(heart_rate=148)).why is None
    assert judged(easy_run(), hot=True).why is Why.HOT
    assert judged(easy_run(), after=True).why is Why.AFTER
    assert judged(easy_run(), indoors=True).why is Why.TREADMILL


def test_easy_without_a_threshold_heart_rate_goes_by_pace_or_power_and_without_any_isnt_guessed():
    none = SETTINGS.model_copy(update={"threshold_hr": None})
    assert judged(easy_run(), settings=none).why is Why.UNKNOWN_EFFORT
    pace = none.model_copy(update={"run_threshold_s_per_km": 285})  # easy from 5:25; the run is at 5:57
    assert judged(easy_run(), settings=pace).why is None
    assert judged(easy_run(speed=3.3), settings=pace).why is Why.HARD
    power = none.model_copy(update={"ftp_w": 240})
    assert judged(recorded(heart_rate=130, power=160), "bike", power).why is None
    assert judged(recorded(heart_rate=130, power=190), "bike", power).why is Why.HARD


def test_a_ride_needs_power_and_its_hills_dont_matter():
    ride = recorded(
        power=lambda i: 160 + 20 * math.sin(i / 50),
        heart_rate=130,
        enhanced_altitude=lambda i: 100 + 40 * math.sin(i / 200),
        distance=lambda i: i * 8.0,
    )
    s = judged(ride, "bike")
    assert s.why is None and s.reading.per_beat == pytest.approx(160 / 130, rel=0.01)
    assert judged(recorded(heart_rate=130, speed=8.0), "bike").why is Why.NO_POWER


def test_drift_needs_a_long_steady_session():
    rising = {"heart_rate": lambda i: 135 + i / 600}
    long = judged(easy_run(75, **rising))
    assert aerobic.drifts([long]) == [long] and 0.015 < long.reading.drift < 0.03
    short = judged(easy_run(50, **rising))
    assert short.why is None and short.reading.drift is not None and aerobic.drifts([short]) == []
    assert aerobic.drifts([judged(easy_run(75, **rising), hot=True)]) == []
    # Steady but not easy still has a drift to read.
    tempo = judged(easy_run(75, heart_rate=lambda i: 152 + i / 600))
    assert tempo.why is Why.HARD and aerobic.drifts([tempo]) == [tempo]


# The trend


def group(days_ago, per_beat, sport="run", hr=140.0, **more) -> list[Session]:
    return [
        Session(TODAY - timedelta(days=d), sport, Reading(3000, per_beat * hr / 60, hr, per_beat + e), **more)
        for d, e in zip(days_ago, (0.0, 0.01, -0.01, 0.0, 0.01, -0.01), strict=False)
    ]


NOW, THEN = (0, 7, 14, 20), (42, 49, 56, 62)


def test_faster_at_the_same_heart_rate_says_by_how_much():
    # 1.20 m a beat is 5:57 /km at 140 bpm; 1.25 is 5:43.
    t = aerobic.trend("run", group(NOW, 1.25) + group(THEN, 1.20), TODAY, SETTINGS)
    assert t.verdict is Verdict.BETTER
    assert t.title == "You run 14 s per km faster at the same heart rate than 6 weeks ago"
    assert t.detail == "5:43 /km against 5:57 /km at 140 bpm, from 4 recent and 4 earlier easy runs."
    miles = SETTINGS.model_copy(update={"distance_unit": DistanceUnit.MILES})
    t = aerobic.trend("run", group(NOW, 1.25) + group(THEN, 1.20), TODAY, miles)
    assert t.title.startswith("You run 23 s per mile faster") and "9:12 /mi" in t.detail


def test_slower_says_so_without_calling_it_lost_fitness():
    t = aerobic.trend("run", group(NOW, 1.20) + group(THEN, 1.25), TODAY, SETTINGS)
    assert t.verdict is Verdict.WORSE and "14 s per km slower" in t.title and "poor sleep" in t.detail


def test_rides_say_it_in_watts():
    t = aerobic.trend("bike", group(NOW, 1.25, "bike") + group(THEN, 1.18, "bike"), TODAY, SETTINGS)
    assert t.title == "You ride with 10 W more at the same heart rate than 6 weeks ago"


def test_a_small_or_a_scattered_change_is_not_claimed():
    small = aerobic.trend("run", group(NOW, 1.225) + group(THEN, 1.20), TODAY, SETTINGS)
    assert small.verdict is Verdict.SAME and small.title.startswith("No clear change")
    scattered = [
        aerobic.replace(s, reading=aerobic.replace(s.reading, per_beat=v))
        for s, v in zip(group(NOW, 1.25), (1.10, 1.40, 1.15, 1.35), strict=True)
    ]
    assert aerobic.trend("run", scattered + group(THEN, 1.20), TODAY, SETTINGS).verdict is Verdict.SAME


def test_no_verdict_with_too_few_sessions_or_other_heart_rates():
    few = aerobic.trend("run", group(NOW, 1.25) + group(THEN[:2], 1.20), TODAY, SETTINGS)
    assert few.verdict is Verdict.NONE
    assert few.detail == "4 since Feb 3 and 2 from Dec 23 to Jan 12. It takes 3 in each."
    # Sessions between the two groups are in neither.
    assert aerobic.trend("run", group((21, 28, 35, 41), 1.2), TODAY, SETTINGS).detail.startswith("0 since Feb 3 and 0")
    other = aerobic.trend("run", group(NOW, 1.25, hr=146.0) + group(THEN, 1.20), TODAY, SETTINGS)
    assert other.verdict is Verdict.NONE and "146 bpm lately against 140" in other.detail


def test_a_session_left_out_moves_nothing():
    kept = group(NOW, 1.25) + group(THEN, 1.20)
    hot = [aerobic.replace(s, why=Why.HOT) for s in group(NOW, 0.9)]
    assert aerobic.trend("run", kept + hot, TODAY, SETTINGS) == aerobic.trend("run", kept, TODAY, SETTINGS)


def test_rides_are_compared_in_one_place():
    trainer = group(NOW, 1.25, "bike", indoors=True) + group(THEN, 1.18, "bike", indoors=True)
    road = group(NOW, 1.4, "bike")
    rides = aerobic.one_place(trainer + road, TODAY)
    assert [s.why for s in rides] == [None] * 8 + [Why.PLACE] * 4


# Reading in the background, and the page


@pytest.fixture
def store(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    macrofactor.ensure_tables(store)
    store.save_settings(SETTINGS)
    store.mark_set_up()
    return store


def run(sid: str, start=START, minutes: float = 60, type_key: str = "running", sport: str = "run") -> Activity:
    return Activity("garmin", sid, sport, type_key, "Easy run", start, minutes * 60, 10000, utc_offset_min=0)


def keep(store: Store, sessions: list[Session]) -> None:
    for i, s in enumerate(sessions):
        at = datetime(s.day.year, s.day.month, s.day.day, 9, tzinfo=UTC)
        store.save_activity(run(f"{s.sport}{i}", at, sport=s.sport, type_key="indoor" if s.sport == "bike" else "run"))
        reading = aerobic.replace(s.reading, variation=0.03, hr_known=1.0, hills=2.0)
        store.save_aerobic_reading("garmin", f"{s.sport}{i}", aerobic.VERSION, vars(reading))


def test_the_job_reads_each_file_once_and_again_when_it_or_the_version_changes(store, monkeypatch):
    monkeypatch.setattr(aerobic_page.time, "sleep", lambda seconds: None)
    store.save_activity(run("1"), easy_run())
    store.save_activity(run("broken"), b"not a FIT file")
    store.save_activity(run("whole-race", minutes=20), easy_run())  # the file holds more than the activity
    store.save_activity(run("by-hand"))
    job = aerobic_page.read_job(store)
    assert job.on()
    job.run()
    kept = store.aerobic_readings(aerobic.VERSION)
    assert kept[("garmin", "1")]["hr"] == 140
    assert kept[("garmin", "broken")] == {} and kept[("garmin", "whole-race")] == {}
    assert len(kept) == 3 and not job.on() and not job.due()
    store.save_activity(run("1"), easy_run(heart_rate=150))
    job.run()
    assert store.aerobic_readings(aerobic.VERSION)[("garmin", "1")]["hr"] == 150
    monkeypatch.setattr(aerobic, "VERSION", aerobic.VERSION + 1)
    assert job.on()


def test_a_reading_goes_with_its_activity(store):
    store.save_activity(run("1"), easy_run())
    aerobic_page.read_activity(store, run("1"))
    with store.db:
        store.db.execute("delete from activities")
    assert store.aerobic_readings(aerobic.VERSION) == {}
    aerobic_page.read_activity(store, run("1"))  # deleted while its file was read
    assert store.aerobic_readings(aerobic.VERSION) == {}


def test_the_run_off_the_bike_and_the_treadmill_dont_count(store):
    store.save_activity(run("bike", START - timedelta(minutes=70), sport="bike", type_key="cycling"))
    for sid, start, key in (("off", START, "running"), ("mill", START + timedelta(hours=5), "treadmill_running")):
        store.save_activity(run(sid, start, type_key=key), easy_run())
        aerobic_page.read_activity(store, store.activity("garmin", sid))
    whys = [s.why for s in aerobic_page.sessions(store, SETTINGS, TODAY)]
    assert whys == [Why.AFTER, Why.TREADMILL]


def test_the_heat_on_record_marks_a_run(store):
    keep(store, group(NOW, 1.25))
    hour = {"at": START.isoformat(), "temperature_c": 34, "feels_like_c": 38, "rain_mm": 0, "snow_cm": 0}
    store.save_activity_weather("garmin", "run0", [{**hour, "wind_kmh": 5, "code": 0}])
    found = aerobic_page.sessions(store, SETTINGS, TODAY)
    assert [s.why for s in found] == [None, None, None, Why.HOT]
    view = aerobic_page.panel(store, TODAY).sports[0]
    assert view.marked == "Hot, not counted" and "marked" in view.desktop
    assert view.notes == ["No weather on record for these, so heat isn’t ruled out."]


def page(store: Store) -> str:
    client = sign_in(TestClient(create_app(store.path, today=lambda: TODAY)))
    r = client.get("/health")
    assert r.status_code == 200
    return r.text


def test_the_health_page_says_it_without_reading_a_file(store, monkeypatch):
    monkeypatch.setattr(workout_stats, "read", lambda data: pytest.fail("a page read a FIT file"))
    keep(store, group(NOW, 1.25) + group(THEN, 1.20) + group(NOW, 1.2, "bike"))
    store.save_activity(run("waiting", START - timedelta(days=1)), easy_run(30))
    text = page(store)
    assert "Is your easy training working?" in text
    assert "You run 14 s per km faster at the same heart rate than 6 weeks ago" in text
    assert "Too few comparable rides to say yet" in text and "Pace at 140 bpm" in text
    assert "still being read" in text


def test_without_runs_or_rides_the_page_is_as_it_was(store):
    assert "easy training working" not in page(store)


def test_rides_without_power_say_why(store):
    rides = [
        aerobic.replace(s, reading=aerobic.replace(s.reading, output=None, per_beat=None))
        for s in group(NOW, 1.2, "bike")
    ]
    keep(store, rides)
    assert "Rides can’t be compared without a power meter" in page(store)
