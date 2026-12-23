"""The Health page: Garmin's metrics against the athlete's own range, readiness history, gaps and no Garmin."""

import random
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.storage.store import HealthDay, Store
from tri_planner.training import readiness
from tri_planner.web import health, health_metrics
from tri_planner.web.app import create_app
from tri_planner.web.health_chart import scale

TODAY = date(2027, 2, 16)


def synthetic(days: int = 70, skip: set[date] = frozenset(), stress: bool = True) -> list[HealthDay]:
    """Invented nights around a steady usual, last night short."""
    rng = random.Random(3)
    out = []
    for i in range(days):
        day = TODAY - timedelta(days=days - 1 - i)
        if day in skip:
            continue
        short = day == TODAY
        out.append(
            HealthDay(
                "garmin",
                day,
                hrv_ms=60 if short else 60 + rng.randint(-6, 6),
                sleep_seconds=(6 * 60 + 5 if short else 7 * 60 + 30 + rng.randint(-15, 15)) * 60,
                sleep_score=70,
                resting_hr=50 if short else 50 + rng.choice((-1, 0, 1)),
                body_battery_high=80 + rng.randint(-8, 8),
                body_battery_low=25,
                stress_avg=28 + rng.randint(-4, 4) if stress and day < TODAY else None,
                steps=10000 + rng.randint(-2000, 2000) if day < TODAY else None,
                spo2_avg=96 if stress else None,
                vo2max_run=50 if day <= TODAY - timedelta(days=28) else 51,
                sleep_deep_seconds=3600 if short else None,
                sleep_light_seconds=12000 if short else None,
                sleep_rem_seconds=4500 if short else None,
                sleep_awake_seconds=1500 if short else None,
            )
        )
    return out


@pytest.fixture
def store(tmp_path) -> Store:
    s = Store(tmp_path / "t.db")
    s.save_settings(Settings())
    for h in synthetic():
        s.save_health(h)
    readiness.refresh(s, TODAY - timedelta(days=69), TODAY)
    return s


def client_for(tmp_path, store=None) -> TestClient:
    app = create_app(tmp_path / "t.db", today=lambda: TODAY, run_jobs=False, geocode=lambda name: None)
    return sign_in(TestClient(app))


def test_ranges_and_baselines_are_readinesss_own(store):
    days = health_metrics.merge(store.health())
    t = store.settings().readiness
    hrv = health_metrics.series(days, health_metrics.METRICS["hrv"])
    u = health_metrics.usual(health_metrics.METRICS["hrv"], hrv, TODAY, t)
    r = readiness.for_day(store, TODAY)
    signal = r.signal(readiness.SignalName.HRV)
    assert (u.low, u.high, u.baseline) == (signal.low, signal.high, signal.baseline)
    sleep = health_metrics.usual(
        health_metrics.METRICS["sleep"], health_metrics.series(days, health_metrics.METRICS["sleep"]), TODAY, t
    )
    assert sleep.baseline == r.signal(readiness.SignalName.SLEEP).baseline
    assert sleep.high - sleep.low == 2 * t.sleep_short_minutes * 60


def test_the_overview_cards(store):
    o = health.overview(store, TODAY)
    assert o.connected and o.last_night and o.readiness.level is readiness.Level.YELLOW
    assert len(o.dots) == 14 and o.dots[-1].day == TODAY
    cards = {c.metric.key: c for c in o.cards}
    assert cards["sleep"].value == "6 h 05" and cards["sleep"].badge == "Shorter than usual"
    assert [s[2] for s in cards["sleep"].stages] == ["Deep 1 h 00", "Light 3 h 20", "REM 1 h 15", "Awake 25 min"]
    assert cards["hrv"].badge == "In your range" and "7-day baseline" in cards["hrv"].lines[0]
    assert cards["stress"].unit == "yesterday" and "Garmin" in cards["stress"].lines[0]
    assert cards["vo2max"].sports == (("s-run", "Run", "51"),)
    assert cards["vo2max"].lines == ("Bike: no estimate. It needs a power meter.", "Run +1 in 4 weeks")
    assert cards["steps"].lines[0].startswith("Yesterday · 7-day average")
    assert all(c.spark for k, c in cards.items() if k != "vo2max")


def test_missing_metrics_and_a_night_without_data(tmp_path):
    store = Store(tmp_path / "t.db")
    for h in synthetic(skip={TODAY}, stress=False):
        store.save_health(h)
    readiness.refresh(store, TODAY - timedelta(days=69), TODAY)
    o = health.overview(store, TODAY)
    assert not o.last_night and o.readiness is None and o.yesterday is not None
    cards = {c.metric.key: c for c in o.cards}
    assert cards["stress"].missing and cards["stress"].lines == ("Your watch doesn’t record stress.",)
    assert cards["spo2"].missing
    assert cards["hrv"].badge == "Feb 15" and cards["hrv"].lines[0] == "No data last night"
    assert cards["body-battery"].lines[0] == "No morning value yet"


def test_one_metric_over_time_shows_gaps_and_nothing_filled_in(tmp_path):
    store = Store(tmp_path / "t.db")
    gap = {TODAY - timedelta(days=d) for d in range(20, 26)}
    for h in synthetic(days=100, skip=gap):
        store.save_health(h)
    page = health.metric_page(store, "resting-hr", health.Period.THREE_MONTHS, TODAY)
    assert page.first == TODAY - timedelta(days=90)
    label, value, unit, note = page.stats[3]
    # Resting heart rate is a daily value: the page counts days, not nights.
    assert (label, value, unit) == ("Days without data", "6", "of 91")
    assert note == "Jan 22–27"
    assert "January 22–27" in page.gap_note
    assert page.stats[2][3] == "From the last 28 days"
    assert page.chart_title == "Each day, with the day’s training"
    assert ('<span class="dt" style="background: var(--ink)"></span>', "Day’s resting heart rate") in page.key
    # 3 months ago, only 8 days came before the period: too few for a baseline.
    assert page.stats[1][3] == ""
    assert page.desktop.count('class="gap"') == 1 and "No data" in page.desktop
    # The line breaks at the gap: two runs of points, not one.
    assert page.desktop.count('class="vline"') == 2
    assert health.metric_page(store, "nonsense", health.Period.FOUR_WEEKS, TODAY) is None


def test_hrv_lists_the_nights_below_the_range(store):
    store.save_health(HealthDay("garmin", TODAY - timedelta(days=3), hrv_ms=30))
    page = health.metric_page(store, "hrv", health.Period.FOUR_WEEKS, TODAY)
    assert page.explain and page.below[0][0] == "Saturday, Feb 13" and page.below[0][2] == "30 ms"
    assert page.stats[3][0] == "Below your range"


def test_readiness_history_counts_and_lists_days(store):
    h = health.history(store, health.Period.FOUR_WEEKS, TODAY)
    assert sum(h.counts.values()) == 28 and h.counts["yellow"] >= 1
    assert len(h.rows) == 14 and h.rows[0].day == TODAY and h.more == 28
    assert any(off for _, off, _ in h.rows[0].signals)
    assert "Readiness" in h.desktop and h.desktop.count('class="band"') == 4


def test_the_scale_of_a_sparkline():
    u = health_metrics.Usual(55.0, 72.0, 62.0, (47.0, 73.0))
    assert scale(health_metrics.METRICS["hrv"], [50.0, 69.0], u) == (45, 75)
    sleep = health_metrics.Usual(6.5 * 3600, 8.5 * 3600, 7.5 * 3600, ())
    assert scale(health_metrics.METRICS["sleep"], [6 * 3600 + 300], sleep) == (5 * 3600, 8.5 * 3600)
    assert scale(health_metrics.METRICS["steps"], [13184.0], health_metrics.Usual()) == (0.0, 14000)


def test_the_pages_and_the_fifth_tab(tmp_path):
    client = client_for(tmp_path)
    store = client.app.state.store
    store.save_settings(Settings())
    r = client.get("/health")
    assert r.status_code == 200 and "No health data yet" in r.text and "/settings/connections" in r.text
    tabs = re.search(r'<nav class="tabs".*?</nav>', client.get("/today").text, re.S).group(0)
    assert tabs.count('class="tab"') == 5 and "i-heart" in tabs and 'href="/health"' in tabs
    for h in synthetic():
        store.save_health(h)
    readiness.refresh(store, TODAY - timedelta(days=69), TODAY)
    page = client.get("/health").text
    assert "Yellow: take it a little easier" in page and "It isn’t medical advice." in page
    for key in health_metrics.METRICS:
        for period in health.Period:
            assert client.get(f"/health/{key}?range={period.value}").status_code == 200, (key, period)
    assert client.get("/health/hrv?range=nonsense").status_code == 200
    assert client.get("/health/nonsense").status_code == 404
    r = client.get("/health/readiness?range=3m&days=28")
    assert r.status_code == 200 and r.text.count('class="rday"') == 28


def test_a_gap_across_months_and_the_baseline_3_months_ago(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings())
    gap = {date(2027, 1, 29) + timedelta(days=d) for d in range(6)} | {TODAY}
    for h in synthetic(days=140, skip=gap):
        store.save_health(h)
    page = health.metric_page(store, "resting-hr", health.Period.THREE_MONTHS, TODAY)
    latest, baseline, _, missing = page.stats
    assert latest[0] == "Latest · Feb 15" and latest[3] == "No data last night"
    assert baseline[3].startswith("3 months ago ") and baseline[3] != "3 months ago —"
    assert missing[:3] == ("Days without data", "7", "of 91")
    assert missing[3] == "Jan 29 – Feb 3 and last night"
    assert "January 29 – February 3 or last night" in page.gap_note
    # HRV is measured overnight: its page keeps counting nights.
    hrv = health.metric_page(store, "hrv", health.Period.THREE_MONTHS, TODAY)
    assert hrv.stats[3][0] == "Nights without data" and hrv.chart_title.startswith("Each night")


def _years_of_activities(store: Store, years: int) -> None:
    """A ride or a run every day for ``years`` years up to yesterday (invented)."""
    store.db.execute("pragma synchronous = off")  # a test database: no need to wait for the disk on each save
    from datetime import UTC, datetime

    from tri_planner.planning.activity import Activity

    for i in range(1, years * 365 + 1):
        day = TODAY - timedelta(days=i)
        sport = "bike" if i % 2 else "run"
        start = datetime(day.year, day.month, day.day, 11, 0, tzinfo=UTC)
        store.save_activity(Activity("garmin", str(i), sport, sport, f"Easy {sport}", start, 3600, avg_hr=140))


def _queries(store: Store, key: str, period: health.Period) -> tuple[int, health.MetricPage]:
    queries = []
    store.db.connection.set_trace_callback(queries.append)
    try:
        page = health.metric_page(store, key, period, TODAY)
    finally:
        store.db.connection.set_trace_callback(None)
    return len(queries), page


@pytest.mark.parametrize("key", ["hrv", "sleep", "resting-hr"])
def test_a_metric_page_reads_the_same_whatever_the_history(tmp_path, key):
    """Each night listed below the range used to re-read every activity and its FIT summary: thousands of queries
    with a few years of history. A page reads its own days, so its queries don't grow with the history."""
    counts = []
    for years in (1, 3):
        store = Store(tmp_path / f"{years}.db")
        store.save_settings(Settings())
        for h in synthetic():
            store.save_health(h)
        for back in (3, 6, 9, 12, 15):
            store.save_health(HealthDay("garmin", TODAY - timedelta(days=back), hrv_ms=30))
        _years_of_activities(store, years)
        health.metric_page(store, key, health.Period.FOUR_WEEKS, TODAY)  # the FIT summaries are kept once
        count, page = _queries(store, key, health.Period.FOUR_WEEKS)
        counts.append(count)
        if key == "hrv":
            assert len(page.below) >= 5 and page.below[0][1] == "After Friday’s easy run, 1 h 00 (load 42)"
    assert counts[0] == counts[1] and counts[0] <= 70
