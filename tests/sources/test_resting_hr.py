"""Resting heart rate from the Garmin sync: where Garmin's answers have it, the daily heart rate for days the summaries
left empty, and the days synced before without one, filled in once. All data here is synthetic."""

import json
import logging
from datetime import UTC, date, datetime, time, timedelta

import pytest
import requests
from garmin_personal_api import GarminPersonalApiError, HttpError
from test_garmin import KEY, TODAY, FakeGarmin, activity, box, store_with_key
from test_notifications import MONDAY, Phone, flush, turn_on

from tri_planner.core.settings import Settings
from tri_planner.replanning import after_sync, notices, service
from tri_planner.replanning.adaptation import Rule
from tri_planner.sources import garmin, hr_zones
from tri_planner.storage.store import HealthDay, Store
from tri_planner.training import load, readiness
from tri_planner.training.readiness import Level, SignalName
from tri_planner.web.personal_data import delete_synced

RESTING = 47
LAST_WEEK = MONDAY - timedelta(weeks=1)
FIRST = TODAY - timedelta(days=garmin.HISTORY_DAYS)


def http_error(status: int) -> HttpError:
    return HttpError(status_code=status, method="GET", url="https://garmin.invalid/x", response_text="")


class Garmin(FakeGarmin):
    """Garmin with ``summary(day)`` as each day's fields in the daily summaries and ``daily(day)`` as the answer for a
    day's heart rate (an exception is raised). Counts the calls for each."""

    def __init__(self, summary=lambda day: {}, daily=lambda day: None, activities=None) -> None:
        super().__init__(activities)
        self.summary, self.daily = summary, daily

    def get_daily_summaries(self, start_date, end_date):
        self.calls.append(("summaries", start_date, end_date))
        return {
            "data": [
                {"calendarDate": d.isoformat(), "totalSteps": 100, **self.summary(d)}
                for d in self._days(start_date, end_date)
            ]
        }

    def get_daily_heart_rate(self, calendar_date):
        self.calls.append(("heart_rate", calendar_date))
        answer = self.daily(calendar_date)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def asked(self, what: str) -> list[tuple]:
        return [c[1:] for c in self.calls if c[0] == what]


def nested(value):
    return lambda day: {"heartRate": {"minValue": 41, "restingValue": value}}


def daily(value):
    return lambda day: {"calendarDate": day.isoformat(), "restingHeartRate": value}


def sync(store: Store, fake: FakeGarmin, today: date = TODAY):
    return garmin.sync(store, box(), lambda key: fake, today, UTC, readiness.refresh)


def resting(store: Store) -> dict[date, int]:
    return {h.day: h.resting_hr for h in store.health("garmin") if h.resting_hr is not None}


def synced_before(store: Store, days: int = garmin.HISTORY_DAYS, hrv=lambda day: 60) -> None:
    """An instance that synced up to today with an app that found no resting heart rate."""
    for i in range(days + 1):
        store.save_health(HealthDay("garmin", TODAY - timedelta(days=i), hrv_ms=hrv(TODAY - timedelta(days=i))))
    store.set_state(garmin.SYNCED_THROUGH, TODAY.isoformat())
    readiness.refresh(store, FIRST, TODAY)


# Where Garmin's answers have it


@pytest.mark.parametrize(
    "summary",
    [
        nested(RESTING),
        lambda day: {"restingHeartRate": RESTING},
        lambda day: {"heartRate": {"restingValue": 0}, "restingHeartRate": RESTING},
        lambda day: {"heartRate": None, "restingHeartRate": RESTING},
    ],
    ids=["nested", "flat", "nested-zero", "nested-null"],
)
def test_the_daily_summaries_have_it(tmp_path, summary):
    store, fake = store_with_key(tmp_path), Garmin(summary)
    sync(store, fake)
    assert resting(store) == {FIRST + timedelta(days=i): RESTING for i in range(57)}
    assert fake.asked("heart_rate") == [], "no call a day when the summaries have it"
    assert len(fake.asked("summaries")) == 5


@pytest.mark.parametrize(
    "summary",
    [
        lambda day: {},
        lambda day: {"restingHeartRate": None},
        nested(None),
        nested(0),
        nested(-1),
        nested(999),
        nested(True),
        nested(float("nan")),
        nested("47"),
    ],
    ids=["missing", "null", "nested-null", "zero", "negative", "too-high", "bool", "nan", "text"],
)
def test_a_day_the_summaries_leave_empty_comes_from_its_daily_heart_rate(tmp_path, summary):
    store = store_with_key(tmp_path)
    synced_before(store, days=2)
    sync(store, Garmin(summary, daily(RESTING)))
    assert set(resting(store)) == {TODAY - timedelta(days=i) for i in range(3)}
    assert set(resting(store).values()) == {RESTING}


def test_only_the_days_left_empty_are_asked_for(tmp_path):
    store = store_with_key(tmp_path)
    synced_before(store, days=2)
    gap = TODAY - timedelta(days=1)
    fake = Garmin(lambda day: {} if day == gap else nested(50)(day), daily(RESTING))
    sync(store, fake)
    assert fake.asked("heart_rate") == [(gap,)]
    assert resting(store) == {TODAY: 50, gap: RESTING, TODAY - timedelta(days=2): 50}


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        [],
        {"restingHeartRate": None},
        {"restingHeartRate": 0},
        {"calendarDate": "2026-01-01", "restingHeartRate": RESTING},
        http_error(404),
        http_error(400),
        requests.JSONDecodeError("not JSON", "<html>", 0),
        GarminPersonalApiError("unexpected"),
    ],
    ids=["none", "empty", "list", "null", "zero", "another-day", "404", "400", "not-json", "library"],
)
def test_an_empty_or_missing_daily_heart_rate_leaves_the_day_empty(tmp_path, answer):
    store = store_with_key(tmp_path)
    result = sync(store, Garmin(daily=lambda day: answer))
    assert result.connected and store.state(garmin.SYNCED_THROUGH) == TODAY.isoformat()
    assert resting(store) == {}
    assert store.health("garmin")[-1].hrv_ms == 60  # the rest is there


def test_a_stored_value_stays_when_garmin_stops_sending_it_and_todays_can_change(tmp_path):
    store = store_with_key(tmp_path)
    sync(store, Garmin(daily=daily(50)))
    sync(store, Garmin(daily=daily(RESTING)))
    assert resting(store)[TODAY] == RESTING, "today is read again"
    before = resting(store)
    sync(store, Garmin())
    assert resting(store) == before


def test_a_metric_that_isnt_json_doesnt_fail_the_sync(tmp_path):
    store, fake = store_with_key(tmp_path), FakeGarmin()

    def not_json(*args):
        raise requests.JSONDecodeError("not JSON", "<html>", 0)

    fake.get_daily_stress = fake.get_heart_rate_zones = not_json
    assert sync(store, fake).connected
    assert store.health("garmin")[-1].steps is not None


# The days synced before


def test_the_days_synced_before_are_filled_in_once_from_the_summaries(tmp_path):
    store, fake = store_with_key(tmp_path), Garmin(nested(RESTING))
    synced_before(store)
    sync(store, fake)
    assert len(resting(store)) == 57 and min(resting(store)) == FIRST
    # The usual call for the last days, and 4 for the 8 weeks before them.
    assert len(fake.asked("summaries")) == 5 and fake.asked("heart_rate") == []
    fake.calls.clear()
    sync(store, fake)
    assert fake.asked("summaries") == [(TODAY - timedelta(days=2), TODAY)] and fake.asked("heart_rate") == []


def test_days_garmin_has_nothing_for_are_asked_once_a_few_at_a_time(tmp_path):
    store, fake = store_with_key(tmp_path), Garmin()
    synced_before(store)
    old = []
    for _ in range(5):
        fake.calls.clear()
        sync(store, fake)
        days = [d for (d,) in fake.asked("heart_rate")]
        assert len(days) <= garmin.RESTING_HR_CALLS
        assert days[:3] == [TODAY, TODAY - timedelta(days=1), TODAY - timedelta(days=2)]
        old += days[3:]
    assert len(old) == len(set(old)) == 54 and days[3:] == []
    # The next day only the last days are asked for: none of the old ones again.
    fake.calls.clear()
    sync(store, fake, TODAY + timedelta(days=1))
    assert len(fake.asked("heart_rate")) == 3 and len(fake.asked("summaries")) == 1


@pytest.mark.parametrize("error", [http_error(429), http_error(500), requests.ConnectionError("no network")])
def test_an_interrupted_fill_keeps_what_it_found_and_goes_on_next_time(tmp_path, error):
    store = store_with_key(tmp_path)
    synced_before(store)
    left = [5]

    def answer(day):
        left[0] -= 1
        return daily(RESTING)(day) if left[0] >= 0 else error

    fake = Garmin(daily=answer)
    result = sync(store, fake)
    assert result.connected and store.state(garmin.SYNCED_THROUGH) == TODAY.isoformat()
    assert sorted(resting(store)) == [TODAY - timedelta(days=i) for i in range(4, -1, -1)]
    assert hr_zones.heart_rate_zones(store), "what comes after it in the sync still ran"
    left[0] = 1000
    fake.calls.clear()
    for _ in range(4):
        sync(store, fake)
    assert len(resting(store)) == 57
    assert len([d for (d,) in fake.asked("heart_rate") if d < TODAY - timedelta(days=2)]) == 52, "each old day once"


def test_an_interrupted_look_at_the_old_summaries_is_repeated(tmp_path):
    store, fake = store_with_key(tmp_path), Garmin(nested(RESTING))
    synced_before(store)
    answer = fake.get_daily_summaries

    def broken(a, b):
        if a == FIRST + timedelta(days=14):
            raise http_error(429)
        return answer(a, b)

    fake.get_daily_summaries = broken
    sync(store, fake)
    assert len(resting(store)) == 14 + 3
    fake.get_daily_summaries = answer
    fake.calls.clear()
    sync(store, fake)
    assert len(resting(store)) == 57 and fake.asked("heart_rate") == []
    assert len(fake.asked("summaries")) == 4, "the two weeks already filled in aren't asked for again"


def test_deleted_data_isnt_fetched_again(tmp_path):
    for state in ("before the first fill", "after it"):
        store = Store(tmp_path / f"{state}.db")
        garmin.save_key(store, box(), KEY)
        synced_before(store)
        if state == "after it":
            sync(store, Garmin(nested(RESTING)))
        delete_synced(store)
        fake = Garmin(nested(RESTING))
        sync(store, fake)
        assert min(resting(store)) == TODAY - timedelta(days=2), state
        assert len(fake.asked("summaries")) == 1 and fake.asked("heart_rate") == [], state


# What follows from it


def test_readiness_and_training_load_count_the_days_filled_in(tmp_path):
    store = store_with_key(tmp_path)
    store.save_settings(Settings(ftp_w=None))
    high = TODAY - timedelta(days=10)
    ride = activity(1, "road_biking", TODAY - timedelta(days=20))
    # Heart rate zones without a resting value, so training load needs the daily one.
    zones = [{"sport": "DEFAULT", "lactateThresholdHeartRateUsed": 165, "maxHeartRateUsed": 188}]
    synced_before(store)
    before = Garmin(activities=[ride])
    before.get_heart_rate_zones = lambda: zones
    store.save_activity(garmin.parse_activity(ride, UTC))
    garmin._sync_heart_rate_zones(store, before)
    assert load.actual_by_day(store, store.settings(), TODAY, UTC)[1] == {"effort": 1}
    assert readiness.for_day(store, high).signal(SignalName.RESTING_HR).value is None

    fake = Garmin(lambda day: nested(60 if day == high else RESTING)(day))
    fake.get_heart_rate_zones = lambda: zones
    sync(store, fake)
    signal = readiness.for_day(store, high).signal(SignalName.RESTING_HR)
    assert signal.value == 60 and signal.off and readiness.for_day(store, high).level is Level.YELLOW
    # A day after it, not filled in itself but with that day in its baseline, is scored again too.
    assert readiness.for_day(store, TODAY).signal(SignalName.RESTING_HR).baseline > RESTING
    assert load.actual_by_day(store, store.settings(), TODAY, UTC)[1] == {"heart rate": 1}


def solved(tmp_path) -> Store:
    """The default season with two weeks solved, up to ``MONDAY``'s."""
    store = Store(tmp_path / "plan.db")
    store.save_settings(Settings())
    store.mark_set_up()
    service.ensure_solved(store, LAST_WEEK, through=MONDAY)
    notices.ensure_tables(store)
    garmin.save_key(store, box(), KEY)
    return store


@pytest.mark.parametrize("low_today", [False, True], ids=["past-days", "today"])
def test_past_low_readiness_changes_nothing_and_todays_follows_the_rules(tmp_path, low_today):
    store = solved(tmp_path)
    hard = next(p for p in store.schedule(MONDAY).placements if p.session.endurance and p.session.hard and p.day > 2)
    today = MONDAY + timedelta(days=hard.day)
    now = datetime.combine(today, time(0, 5), tzinfo=UTC)
    turn_on(store, quiet=False)
    # HRV was already low on some past days (yellow); a high resting heart rate on them too makes them red.
    low = {MONDAY - timedelta(days=4), MONDAY - timedelta(days=5)} | ({today} if low_today else set())
    hrv = lambda day: 30 if day in low else 60 + day.day % 2  # noqa: E731
    for i in range(garmin.HISTORY_DAYS + 1):
        day = today - timedelta(days=i)
        store.save_health(HealthDay("garmin", day, hrv_ms=hrv(day)))
    store.set_state(garmin.SYNCED_THROUGH, today.isoformat())
    readiness.refresh(store, today - timedelta(days=garmin.HISTORY_DAYS), today)
    past, edits = store.schedule(LAST_WEEK), store.edits(LAST_WEEK)

    fake = Garmin(lambda day: nested(60 if day in low else RESTING)(day))
    fake.get_daily_hrv_summaries = lambda a, b: {
        "hrvSummaries": [{"calendarDate": d.isoformat(), "lastNightAvg": hrv(d)} for d in fake._days(a, b)]
    }
    after_sync.garmin_job(store, box, lambda key: fake, lambda: today, lambda: now).run()

    levels = {d: r.level for d, r in readiness.stored(store, today - timedelta(days=56), today).items()}
    assert {d for d, level in levels.items() if level is Level.RED} == low
    assert store.schedule(LAST_WEEK) == past and store.edits(LAST_WEEK) == edits, "a past week stays as it was"
    changes = [c for c in store.edits(MONDAY).changes if c.rule is Rule.READINESS]
    told = [n for n in notices.notices(store) if n.kind == "readiness"]
    phone = Phone()
    flush(store, phone, now)
    if low_today:
        assert hard.session.id in {c.session for c in changes} and [n.key for n in told] == [f"readiness:{today}"]
        assert not any(str(v) in m.text for m in phone.got for v in (60, RESTING))
    else:
        assert changes == [] and told == [] and "Low readiness today" not in [m.title for m in phone.got]


# Noticeable when Garmin's answers change


def test_fields_the_app_cant_read_are_named_once_a_day_without_values(tmp_path, caplog):
    store = store_with_key(tmp_path)
    fake = Garmin(lambda day: {"heartRate": {"renamedResting": 4747}}, lambda day: {"alsoRenamed": 4748})
    for today in (TODAY, TODAY, TODAY + timedelta(days=1)):
        sync(store, fake, today)
    [first, second] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    for name in ("heartRate.renamedResting", "alsoRenamed", "totalSteps"):
        assert name in first and name in second
    assert "4747" not in caplog.text and "4748" not in caplog.text
    assert "4747" not in json.dumps(store.state(garmin.RESTING_HR))


def test_nothing_is_said_when_garmin_sends_it(tmp_path, caplog):
    store = store_with_key(tmp_path)
    sync(store, Garmin(lambda day: nested(RESTING)(day) if day.day % 2 else {}))
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
