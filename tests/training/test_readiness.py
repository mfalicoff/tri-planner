"""Daily readiness from HRV, sleep, resting heart rate and body battery. All data here is synthetic."""

import re
from dataclasses import replace
from datetime import UTC, date, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import ReadinessThresholds
from tri_planner.sources import garmin
from tri_planner.storage.store import HealthDay, Store
from tri_planner.training import readiness
from tri_planner.training.readiness import Level, SignalName, assess
from tri_planner.web.app import create_app

DAY = date(2027, 2, 16)
# A steady synthetic month: HRV alternating 58 and 66 ms (mean 62, sd about 4.1), 7 h 30 of sleep,
# resting heart rate 50 and body battery 80.
HRV = (58.0, 66.0)
SLEEP = 27000
RHR = 50
BB = 80


def month(days: int = 28, **last_night) -> list[HealthDay]:
    """``days`` steady nights before ``DAY``, then last night with the given fields changed."""
    rows = [
        HealthDay("garmin", DAY - timedelta(days=i), HRV[i % 2], SLEEP, 80, RHR, BB, 20) for i in range(1, days + 1)
    ]
    tonight = {"hrv_ms": 62.0, "sleep_seconds": SLEEP, "resting_hr": RHR, "body_battery_high": BB} | last_night
    return [*rows, HealthDay("garmin", DAY, **tonight)]


def test_all_signals_normal_is_green():
    r = assess(DAY, month())
    assert r.level is Level.GREEN and not r.off
    assert r.title == "Green: ready to train"
    assert r.reason == "Sleep, HRV and resting heart rate are all normal."


def test_hrv_below_its_normal_range_alone_is_yellow():
    r = assess(DAY, month(hrv_ms=52.0))
    hrv = r.signal(SignalName.HRV)
    assert r.level is Level.YELLOW and hrv.off
    # The normal range is the 28-night mean ± 1 standard deviation; the baseline is the 7-night mean.
    assert hrv.low == pytest.approx(62 - 4.07, abs=0.01) and hrv.high == pytest.approx(62 + 4.07, abs=0.01)
    assert hrv.baseline == pytest.approx((52 + 58 + 66 + 58 + 66 + 58 + 66) / 7)
    assert hrv.text == "52 ms · normal 58–66"
    assert r.reason == "HRV is below its normal range. Your other signals are normal."


def test_hrv_inside_its_range_is_normal():
    assert not assess(DAY, month(hrv_ms=59.0)).signal(SignalName.HRV).off


def test_short_sleep_alone_is_yellow():
    r = assess(DAY, month(sleep_seconds=6 * 3600 + 5 * 60))
    sleep = r.signal(SignalName.SLEEP)
    assert r.level is Level.YELLOW and sleep.off and sleep.baseline == SLEEP
    assert sleep.text == "6 h 05 min · usual 7 h 30"
    assert r.title == "Yellow: take it a little easier"
    assert r.reason == "Sleep was short. Your other signals are normal."
    assert [s.name.value for s in r.ordered] == ["sleep", "hrv", "resting_hr", "body_battery"]


def test_sleep_a_little_under_the_usual_is_normal():
    assert assess(DAY, month(sleep_seconds=SLEEP - 59 * 60)).level is Level.GREEN


def test_resting_heart_rate_up_alone_is_yellow():
    r = assess(DAY, month(resting_hr=55))
    rhr = r.signal(SignalName.RESTING_HR)
    assert r.level is Level.YELLOW and rhr.off and rhr.text == "55 bpm · baseline 50"
    assert r.reason == "Resting heart rate is up. Your other signals are normal."
    assert not assess(DAY, month(resting_hr=54)).signal(SignalName.RESTING_HR).off


def test_low_body_battery_alone_is_yellow():
    r = assess(DAY, month(body_battery_high=20))
    assert r.level is Level.YELLOW and r.signal(SignalName.BODY_BATTERY).text == "20 this morning"
    assert r.reason == "Body battery is low. Your other signals are normal."


def test_two_signals_clearly_off_is_red():
    r = assess(DAY, month(hrv_ms=44.0, resting_hr=58))
    assert r.level is Level.RED and r.title == "Red: recover today"
    assert r.reason == "HRV is below its normal range and resting heart rate is up."
    assert [s.name for s in r.ordered][:2] == [SignalName.HRV, SignalName.RESTING_HR]
    assert r.signal(SignalName.RESTING_HR).text == "58 bpm · baseline 50"


def test_three_signals_off_name_them_all():
    r = assess(DAY, month(hrv_ms=44.0, resting_hr=58, sleep_seconds=4 * 3600))
    assert r.level is Level.RED
    assert r.reason == "HRV is below its normal range, sleep was short and resting heart rate is up."


def test_missing_data_never_counts_as_off():
    # Only body battery came in last night, and it is fine: green, from that signal alone.
    r = assess(DAY, month(hrv_ms=None, sleep_seconds=None, resting_hr=None))
    assert r.level is Level.GREEN and r.reason == "Body battery is normal."
    assert r.signal(SignalName.HRV).text == "No data"
    # One signal off and the rest missing is yellow at most, never red.
    r = assess(DAY, month(hrv_ms=40.0, sleep_seconds=None, resting_hr=None, body_battery_high=None))
    assert r.level is Level.YELLOW and r.reason == "HRV is below its normal range."


def test_a_day_with_no_data_has_no_readiness():
    r = assess(DAY, month(hrv_ms=None, sleep_seconds=None, resting_hr=None, body_battery_high=None))
    assert r.level is None and r.title is None and r.reason is None
    assert assess(DAY, []).level is None


def test_baselines_wait_for_enough_history():
    # Ten nights isn't enough for HRV, sleep or resting heart rate: nothing judged, so no readiness.
    r = assess(DAY, month(days=10, hrv_ms=30.0, resting_hr=70, body_battery_high=None))
    assert r.level is None
    assert r.signal(SignalName.HRV).text == "30 ms · building a baseline"
    assert r.signal(SignalName.RESTING_HR).text == "70 bpm · building a baseline"
    # With a lower minimum from Settings they are judged.
    r = assess(DAY, month(days=10, hrv_ms=30.0, resting_hr=70), ReadinessThresholds(min_nights=7))
    assert r.level is Level.RED


def test_baselines_use_only_the_nights_before_the_day():
    # A month-old outlier outside the 28-night window doesn't move the baseline.
    rows = month(resting_hr=55)
    rows.append(HealthDay("garmin", DAY - timedelta(days=40), resting_hr=90))
    assert assess(DAY, rows).signal(SignalName.RESTING_HR).baseline == RHR


def test_thresholds_are_settings():
    loose = ReadinessThresholds(resting_hr_up_bpm=10, sleep_short_minutes=120)
    r = assess(DAY, month(resting_hr=58, sleep_seconds=SLEEP - 90 * 60), loose)
    assert r.level is Level.GREEN


def test_a_result_round_trips_through_its_stored_form():
    r = assess(DAY, month(hrv_ms=44.0, resting_hr=58))
    assert readiness.Readiness.from_dict(r.as_dict()) == r


# Storage and the sync


def test_refresh_stores_each_day_and_rescores_when_thresholds_change(tmp_path):
    store = Store(tmp_path / "t.db")
    for row in month(resting_hr=55):
        store.save_health(row)
    readiness.refresh(store, DAY, DAY)
    # The first refresh scores every day with health data, not just the range asked for.
    days = readiness.stored(store, DAY - timedelta(days=28), DAY)
    assert DAY in days and days[DAY].level is Level.YELLOW
    # The first night has no baselines yet: only body battery is judged.
    first = readiness.for_day(store, DAY - timedelta(days=28))
    assert first.level is Level.GREEN and first.reason == "Body battery is normal."
    settings = store.settings()
    store.save_settings(settings.model_copy(update={"readiness": ReadinessThresholds(resting_hr_up_bpm=8)}))
    readiness.refresh(store, DAY, DAY)
    assert readiness.for_day(store, DAY).level is Level.GREEN


def test_the_garmin_sync_scores_readiness(tmp_path):
    from test_garmin import TODAY, FakeGarmin, box, store_with_key

    store = store_with_key(tmp_path)
    garmin.sync(store, box(), lambda key: FakeGarmin(), TODAY, UTC, readiness.refresh)
    # The fake sends the same numbers every night: green once there are 14 nights of history.
    r = readiness.for_day(store, TODAY)
    assert r is not None and r.level is Level.GREEN
    assert r.signal(SignalName.BODY_BATTERY).value == 85


# The Week page


def week_client(tmp_path, today: date, rows: list[HealthDay]):
    app = create_app(tmp_path / "w.db", today=lambda: today)
    store = app.state.store
    for row in rows:
        store.save_health(row)
    readiness.refresh(store, today - timedelta(days=7), today)
    return sign_in(TestClient(app))


def test_the_week_shows_a_readiness_dot_under_past_days_and_today(tmp_path):
    today = date(2027, 2, 17)  # a Wednesday
    rows = [*month(sleep_seconds=4 * 3600), HealthDay("garmin", today, 40.0, SLEEP, 80, 60, BB, 20)]
    with week_client(tmp_path, today, rows) as c:
        html = c.get("/week/2027-02-15").text
    # Monday was green, Tuesday yellow (short sleep), today red; Thursday on has none.
    assert len(re.findall(r'class="wx" title="(?:Green|Yellow|Red): ', html)) == 3
    assert '<span class="dot dot-green" aria-hidden="true"></span>Green' in html
    assert '<span class="dot dot-yellow" aria-hidden="true"></span>Yellow' in html
    assert '<span class="dot dot-red" aria-hidden="true"></span>Red' in html
    assert 'title="Yellow: take it a little easier. Sleep was short. Your other signals are normal."' in html


def test_the_week_has_no_dots_without_health_data(tmp_path):
    with week_client(tmp_path, date(2027, 2, 17), []) as c:
        assert "readiness-row" not in c.get("/week/2027-02-15").text


# Warnings: they inform, and change neither the level nor the plan


def warned(score: int | None = 80, usual: int = SLEEP, t: ReadinessThresholds | None = None, **last_night):
    rows = [replace(h, sleep_seconds=usual) if h.day < DAY else h for h in month(**last_night)]
    return readiness.sleep_warnings(assess(DAY, rows), score, t)


def test_a_very_short_night_warns_and_leaves_the_level_alone():
    (w,) = warned(sleep_seconds=3 * 3600 + 600)
    assert w.last_night and w.title == "Very short night"
    assert w.text == "You slept 3 h 10 min, 4 h 20 min under your usual 7 h 30."
    assert assess(DAY, month(sleep_seconds=3 * 3600 + 600)).level is Level.YELLOW
    assert len(warned(sleep_seconds=SLEEP - 120 * 60)) == 1
    assert warned(sleep_seconds=SLEEP - 119 * 60) == []
    assert warned(sleep_seconds=SLEEP - 120 * 60, t=ReadinessThresholds(very_short_night_minutes=180)) == []


def test_a_night_under_the_floor_warns_whatever_the_usual():
    short = warned(usual=5 * 3600, sleep_seconds=3 * 3600 + 1800)
    assert short[0].text == "You slept 3 h 30 min, 1 h 30 min under your usual 5 h 00."
    # No usual yet: the length alone.
    new = readiness.sleep_warnings(assess(DAY, month(days=3, sleep_seconds=3 * 3600)), None)
    assert [w.text for w in new] == ["You slept 3 h 00 min."]


def test_a_very_low_sleep_score_warns_at_a_normal_length():
    (w,) = warned(score=42)
    assert w.last_night and w.text == "Garmin scored last night 42 out of 100, over 7 h 30 min of sleep."
    assert warned(score=50) == []
    # A very short night says it already.
    assert [w.title for w in warned(score=20, sleep_seconds=3 * 3600)] == ["Very short night"]


def test_a_usual_night_that_is_short_warns():
    (w,) = warned(usual=5 * 3600, sleep_seconds=5 * 3600)
    assert not w.last_night and w.text.startswith("Your usual night is 5 h 00 min; adults are advised")
    assert assess(DAY, month()).level is Level.GREEN
    assert warned(usual=6 * 3600, sleep_seconds=6 * 3600) == []


def test_missing_sleep_never_warns():
    assert warned(score=None, sleep_seconds=None) == []
    assert warned(score=None, usual=5 * 3600, sleep_seconds=None) == []
    assert warned(score=0, sleep_seconds=0) == []
    assert readiness.sleep_warnings(assess(DAY, []), None) == []


def test_the_plan_note_says_whether_the_plan_changed():
    note, hard = readiness.plan_note, readiness.HardSession("Tempo run")
    assert note(Level.GREEN, False, False, [hard]) is None
    assert note(Level.YELLOW, False, True, []) is None  # the session's card says what changed
    assert note(Level.YELLOW, False, False, []) == "Your plan has not been changed."
    assert note(Level.YELLOW, False, False, [hard]) == (
        "Your plan has not been changed. Today's hard session is still on: tempo run. Easing it is your call."
    )
    bad = note(Level.YELLOW, True, False, [hard])
    assert bad.startswith("Your plan has not been changed. ") and "doing it easy or moving it" in bad
    assert "test done tired" in note(Level.YELLOW, True, False, [readiness.HardSession("Run test", test=True)])
    assert note(Level.RED, True, True, []).startswith("Low readiness already changed today's plan.")
