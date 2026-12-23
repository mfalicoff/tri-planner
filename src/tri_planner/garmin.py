"""Garmin sync through Garmin's Personal API: activities with their FIT files, daily HRV, sleep (with its stages),
resting heart rate, body battery, stress, steps, SpO2 and VO2 max per sport, and the heart rate zones training load
scores activities against. A metric the athlete's watch doesn't record is simply absent.

The athlete pastes a Personal API key into Settings. It is stored encrypted (``secret_box``) and shown only by its
last 4 characters. An hourly job exchanges it for a bearer token (kept in memory only, never in a file), then pulls
everything since the last sync, or the last 8 weeks on the first one. Every activity is stored once per Garmin id.

Garmin publishes no rate limits, so the sync stays modest: activities are paged 50 at a time and daily data is asked
for two weeks at a time. Field names follow Garmin Connect's JSON; a field that is missing is stored as unknown.

Resting heart rate comes with the daily summaries. A day they have none for is read from its daily heart rate, one
call a day, and the days synced before without one are filled in once (`_fill_resting_hr`).
"""

from __future__ import annotations

import base64
import io
import json
import logging
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any, Protocol

import requests
from garmin_personal_api import (
    BearerToken,
    GarminPersonalApiClient,
    GarminPersonalApiError,
    HttpError,
    PersonalApiAuthenticator,
)

from . import load, readiness
from .activity import Activity
from .jobs import Job
from .secret_box import SecretBox, SecretError, last4
from .store import HealthDay, Store

log = logging.getLogger(__name__)

SOURCE = "garmin"
JOB = "garmin"
KEY_NAME = "garmin_api_key"
SYNCED_THROUGH = "garmin_synced_through"
REMIND_AFTER = "garmin_key_reminder_after"
RESTING_HR = "garmin_resting_hr"  # what `_fill_resting_hr` has already asked for

HISTORY_DAYS = 56  # the first sync goes back 8 weeks, so load has a starting point
OVERLAP_DAYS = 2  # later syncs look back a little, for activities uploaded late
PAGE_SIZE = 50
MAX_PAGES = 40
CHUNK_DAYS = 14
RESTING_HR_CALLS = 20  # days whose daily heart rate one sync asks for at most; the next one goes on
RESTING_HR_RANGE = (20, 150)  # bpm; anything else (Garmin's 0 for "none") isn't a resting heart rate
WARN_DAYS = 14  # Settings and the banner warn this long before the key expires
EVERY = timedelta(hours=1)


class GarminApi(Protocol):
    """The part of ``GarminPersonalApiClient`` the sync uses (tests pass a fake with synthetic data)."""

    def search_activities(self, *, start: int, limit: int, start_date: date, end_date: date) -> Any: ...
    def download_activity(self, activity_id: int | str) -> bytes: ...
    def get_daily_hrv_summaries(self, start_date: date, end_date: date) -> Any: ...
    def get_daily_sleep_summaries(self, start_date: date, end_date: date) -> Any: ...
    def get_daily_body_battery(self, start_date: date, end_date: date) -> Any: ...
    def get_daily_summaries(self, start_date: date, end_date: date) -> Any: ...
    def get_daily_stress(self, start_date: date, end_date: date) -> Any: ...
    def get_daily_steps(self, start_date: date, end_date: date) -> Any: ...
    def get_daily_vo2_max(self, start_date: date, end_date: date, *, sport: Any = None) -> Any: ...
    def get_daily_spo2(self, calendar_date: date) -> Any: ...
    def get_daily_heart_rate(self, calendar_date: date) -> Any: ...
    def get_heart_rate_zones(self) -> Any: ...


Connect = Callable[[str], GarminApi]


class GarminSyncError(Exception):
    """A sync failure, worded for the Settings page. Never carries the key."""


class KeyRejected(ValueError):
    """A key that can't be saved, worded for the Settings page."""


# The bearer token: in memory only


class _MemoryAuthenticator(PersonalApiAuthenticator):
    """Garmin's authenticator, with its token cache kept in memory instead of a plain-text file."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._tokens: dict[str, BearerToken] = {}

    def _read_cached_token(self, fingerprint: str) -> BearerToken | None:
        return self._tokens.get(fingerprint)

    def _write_cached_token(self, fingerprint: str, token: BearerToken) -> None:
        self._tokens = {fingerprint: token}


class GarminConnector:
    """Turns a key into a client, reusing the bearer token (valid 24 hours) between syncs."""

    def __init__(self, **kwargs: Any) -> None:
        self._auth = _MemoryAuthenticator(**kwargs)

    def __call__(self, key: str) -> GarminApi:
        token = self._auth.obtain_token(key)
        return GarminPersonalApiClient(token.access_token)


# The key


def save_key(store: Store, box: SecretBox | None, key: str, expires_on: date | None = None) -> None:
    """Encrypt and store a pasted key. Its expiry comes from the key itself when it carries one."""
    if box is None:
        raise KeyRejected("Set TRI_PLANNER_SECRET_KEY on the server first: it encrypts the key.")
    key = key.strip()
    if not key:
        raise KeyRejected("Paste the key first.")
    if len(key) < 16 or any(c.isspace() for c in key):
        raise KeyRejected("That doesn't look like a Personal API key. Copy it again from Garmin Connect.")
    expires_on = _jwt_expiry(key) or expires_on
    store.save_secret(KEY_NAME, box.encrypt(key), last4(key), expires_on)


def disconnect(store: Store) -> bool:
    """Forget the saved key (Disconnect): the hourly sync stops (`sync_job` is inactive without a key). What was synced
    stays. Whether a key was saved."""
    store.set_state(REMIND_AFTER, None)
    return store.delete_secret(KEY_NAME)


def load_key(store: Store, box: SecretBox | None) -> str | None:
    ciphertext = store.secret_ciphertext(KEY_NAME)
    if ciphertext is None:
        return None
    if box is None:
        raise SecretError("TRI_PLANNER_SECRET_KEY is not set, so the saved Garmin key can't be read.")
    return box.decrypt(ciphertext)


def _jwt_expiry(key: str) -> date | None:
    """A key that is a JWT carries its expiry; any other key doesn't."""
    parts = key.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        return datetime.fromtimestamp(float(payload["exp"]), UTC).date()
    except (ValueError, KeyError, TypeError):
        return None


# The sync


@dataclass(frozen=True)
class SyncResult:
    connected: bool
    start: date | None = None
    end: date | None = None
    new_activities: int = 0


def sync(store: Store, box: SecretBox | None, connect: Connect, today: date, tz: tzinfo) -> SyncResult:
    """Pull everything since the last sync (or the last 8 weeks). Does nothing without a key."""
    key = load_key(store, box)
    if key is None:
        return SyncResult(connected=False)
    synced_through = store.state(SYNCED_THROUGH)
    if synced_through:
        start = min(date.fromisoformat(synced_through), today) - timedelta(days=OVERLAP_DAYS)
    else:
        start = today - timedelta(days=HISTORY_DAYS)
    try:
        client = connect(key)
        try:
            new = _sync_activities(store, client, start, today, tz)
            answer = _sync_health(store, client, start, today)
            filled = _fill_resting_hr(store, client, start, today, answer)
            readiness.refresh(store, min(start, filled or start), today)
            _sync_heart_rate_zones(store, client)
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
    except HttpError as e:
        raise GarminSyncError(_http_message(e.status_code)) from None
    except requests.RequestException:
        raise GarminSyncError("Couldn't reach Garmin. The next sync tries again.") from None
    except GarminPersonalApiError as e:
        raise GarminSyncError(f"Garmin sent something unexpected: {_first_line(e)}") from None
    store.set_state(SYNCED_THROUGH, today.isoformat())
    return SyncResult(connected=True, start=start, end=today, new_activities=new)


def _http_message(status: int) -> str:
    if status in (401, 403):
        return (
            f"Garmin refused the key ({status}). Check that it's registered and active in Garmin's developer portal, "
            "or create a new one."
        )
    if status == 429:
        return "Garmin asked to slow down (429). The next sync tries again."
    if status >= 500:
        return f"Garmin is not answering properly ({status}). The next sync tries again."
    return f"Garmin turned the request down ({status})."


def _first_line(e: Exception) -> str:
    return (str(e).splitlines() or [type(e).__name__])[0][:200]


def _sync_activities(store: Store, client: GarminApi, start: date, end: date, tz: tzinfo) -> int:
    new = 0
    for page in range(MAX_PAGES):
        rows = _rows(
            client.search_activities(start=page * PAGE_SIZE, limit=PAGE_SIZE, start_date=start, end_date=end),
            "activities",
            "activityList",
        )
        for row in rows:
            activity = parse_activity(row, tz)
            if activity is None:
                continue
            if not store.has_activity(SOURCE, activity.source_id):
                new += 1
            fit = None
            if store.activity_fit(SOURCE, activity.source_id) is None:
                fit = _download_fit(client, activity.source_id)
            store.save_activity(activity, fit)
        if len(rows) < PAGE_SIZE:
            break
    return new


def _download_fit(client: GarminApi, activity_id: str) -> bytes | None:
    try:
        content = client.download_activity(activity_id)
    except HttpError as e:
        if e.status_code in (400, 404):  # an activity entered by hand has no file
            return None
        raise
    except GarminPersonalApiError:
        return None
    return fit_from_download(content)


def fit_from_download(content: bytes) -> bytes:
    """Garmin sends the original file in a ZIP; keep the FIT file inside it."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            for name in z.namelist():
                if name.lower().endswith(".fit"):
                    return z.read(name)
    except zipfile.BadZipFile:
        pass
    return content


class _RestingHr:
    """What Garmin's answers said about resting heart rate in one sync: the days that had one, and the names of the
    fields in those that didn't."""

    def __init__(self) -> None:
        self.days: set[date] = set()
        self.unknown: set[str] = set()

    def read(self, day: date, row: dict) -> int | None:
        value = _resting_hr(row)
        if value is not None:
            self.days.add(day)
        else:
            nested = row.get("heartRate")
            self.unknown |= {str(k) for k in row}
            self.unknown |= {f"heartRate.{k}" for k in nested} if isinstance(nested, dict) else set()
        return value


def _sync_health(store: Store, client: GarminApi, start: date, end: date) -> _RestingHr:
    resting = _RestingHr()
    for a, b in _chunks(start, end):
        for row in _rows(client.get_daily_hrv_summaries(a, b), "hrvSummaries"):
            if (day := _day(row)) is not None:
                store.save_health(HealthDay(SOURCE, day, hrv_ms=_num(row, "lastNightAvg", "lastNight5MinHigh")))
        for row in _rows(client.get_daily_sleep_summaries(a, b), "dailySleepDTOList", "sleepSummaries", "data"):
            row = row.get("dailySleepDTO", row)
            if (day := _day(row)) is not None:
                store.save_health(
                    HealthDay(
                        SOURCE,
                        day,
                        sleep_seconds=_int(row, "sleepTimeSeconds", "sleepDurationInSeconds"),
                        sleep_score=_sleep_score(row),
                        sleep_deep_seconds=_int(row, "deepSleepSeconds", "deepSleepDurationInSeconds"),
                        sleep_light_seconds=_int(row, "lightSleepSeconds", "lightSleepDurationInSeconds"),
                        sleep_rem_seconds=_int(row, "remSleepSeconds", "remSleepInSeconds"),
                        sleep_awake_seconds=_int(row, "awakeSleepSeconds", "awakeDurationInSeconds"),
                    )
                )
        for row in _rows(client.get_daily_summaries(a, b), *SUMMARIES):
            if (day := _day(row)) is not None:
                store.save_health(
                    HealthDay(
                        SOURCE,
                        day,
                        resting_hr=resting.read(day, row),
                        body_battery_high=_int(row, "bodyBatteryHighestValue"),
                        body_battery_low=_int(row, "bodyBatteryLowestValue"),
                        stress_avg=_stress(row),
                        steps=_int(row, "totalSteps", "steps"),
                        spo2_avg=_num(row, "averageSpo2", "averageSpO2"),
                    )
                )
        for row in _rows(client.get_daily_body_battery(a, b), "bodyBattery", "data"):
            if (day := _day(row)) is not None:
                high, low = _body_battery_range(row)
                store.save_health(HealthDay(SOURCE, day, body_battery_high=high, body_battery_low=low))
        _sync_more(store, client, a, b)
    return resting


def _fill_resting_hr(store: Store, client: GarminApi, start: date, end: date, answer: _RestingHr) -> date | None:
    """Resting heart rate for the days the daily summaries just read (``answer``, from ``start``) left empty, and for
    the days of the last 8 weeks synced without one. Returns the earliest day filled in.

    The days before ``start`` get their summaries read again, once. Any day still empty is asked for its daily heart
    rate, the latest first and at most ``RESTING_HR_CALLS`` a sync: once if it is older than ``OVERLAP_DAYS``, every
    sync until then, as its value can still come or change. Only days with something stored count, so deleted data
    stays deleted. A failure ends it quietly: what was found is kept, and the next sync goes on from there.
    """
    first = end - timedelta(days=HISTORY_DAYS)
    done = json.loads(store.state(RESTING_HR) or "{}")
    asked = {d for text in done.get("asked", []) if (d := date.fromisoformat(text)) >= first}
    empty = {h.day for h in store.health(SOURCE) if first <= h.day <= end and h.resting_hr is None}
    found: dict[date, int] = {}
    try:
        if not done.get("summaries"):
            for a, b in _chunks(first, start - timedelta(days=1)):
                if not any(a <= d <= b for d in empty):
                    continue
                for row in _rows(_optional(client.get_daily_summaries, a, b), *SUMMARIES):
                    if (day := _day(row)) in empty and (value := answer.read(day, row)) is not None:
                        found[day] = value
            done["summaries"] = True
        recent = {end - timedelta(days=i) for i in range(OVERLAP_DAYS + 1)}
        ask = (recent | (empty - asked)) - answer.days
        for day in sorted(ask, reverse=True)[:RESTING_HR_CALLS]:
            row = _optional(client.get_daily_heart_rate, day)
            asked.add(day)
            if isinstance(row, dict) and _day(row) in (None, day) and (value := answer.read(day, row)) is not None:
                found[day] = value
    except (GarminPersonalApiError, requests.RequestException) as e:
        log.info("Filling in resting heart rate stopped (%s). The next sync goes on.", type(e).__name__)
    for day, value in found.items():
        store.save_health(HealthDay(SOURCE, day, resting_hr=value))
    if answer.unknown and not answer.days and done.get("told") != end.isoformat():
        # Once a day, and only names: Garmin's values never go in the log.
        names = ", ".join(sorted(answer.unknown))[:1000]
        log.warning("Garmin's answers had no resting heart rate the app can read. Fields in them: %s", names)
        done["told"] = end.isoformat()
    done["asked"] = sorted(d.isoformat() for d in asked)
    store.set_state(RESTING_HR, json.dumps(done))
    return min(found, default=None)


def _sync_more(store: Store, client: GarminApi, start: date, end: date) -> None:
    """Stress, steps, VO2 max and SpO2. A watch that doesn't record one of them gets an empty answer or a 404 from
    Garmin, which leaves it absent; the rest of the sync goes on."""
    for row in _rows(_optional(client.get_daily_stress, start, end), "values", "data", "stress"):
        if (day := _day(row)) is not None:
            store.save_health(HealthDay(SOURCE, day, stress_avg=_stress(row)))
    for row in _rows(_optional(client.get_daily_steps, start, end), "values", "data", "steps"):
        if (day := _day(row)) is not None:
            store.save_health(HealthDay(SOURCE, day, steps=_int(_values(row), "totalSteps", "steps")))
    for row in _rows(_optional(client.get_daily_vo2_max, start, end), "data", "maxMet"):
        for sport, field in (("generic", "vo2max_run"), ("running", "vo2max_run"), ("cycling", "vo2max_bike")):
            part = row.get(sport)
            if isinstance(part, dict) and (day := _day(part) or _day(row)) is not None:
                value = _num(part, "vo2MaxPreciseValue", "vo2MaxValue")
                if value is not None:
                    store.save_health(HealthDay(SOURCE, day, **{field: value}))
    known = {h.day for h in store.health(SOURCE) if start <= h.day <= end and h.spo2_avg is not None}
    day = start
    while day <= end:
        if day not in known:
            row = _optional(client.get_daily_spo2, day)
            value = _num(row, "averageSpO2", "averageSpo2", "avgSleepSpO2") if isinstance(row, dict) else None
            if value is not None:
                store.save_health(HealthDay(SOURCE, day, spo2_avg=value))
        day += timedelta(days=1)


def _optional(call: Callable[..., Any], *args: Any) -> Any:
    """Garmin's answer, or None when it has nothing for this watch (400, 404) or doesn't send JSON for it."""
    try:
        return call(*args)
    except HttpError as e:
        if e.status_code in (400, 404):
            return None
        raise
    except (GarminPersonalApiError, requests.JSONDecodeError):
        return None


def _sync_heart_rate_zones(store: Store, client: GarminApi) -> None:
    """Garmin's heart rate zones, for training load. Keeps the saved ones if Garmin doesn't send any."""
    try:
        zones = load.parse_heart_rate_zones(client.get_heart_rate_zones())
    except (HttpError, GarminPersonalApiError, requests.JSONDecodeError):
        return
    if zones:
        load.save_heart_rate_zones(store, zones)


def _chunks(start: date, end: date) -> Iterator[tuple[date, date]]:
    a = start
    while a <= end:
        b = min(a + timedelta(days=CHUNK_DAYS - 1), end)
        yield a, b
        a = b + timedelta(days=1)


# Reading Garmin's JSON

SUMMARIES = ("data", "dailySummaries")  # where the daily summaries are in their answer

SPORTS = (
    ("swim", ("swim",)),
    ("strength", ("strength",)),
    ("bike", ("cycling", "biking", "bike", "ride", "spinning")),
    ("run", ("run",)),
)


def sport_for(type_key: str) -> str:
    """Garmin's activity type as swim, bike, run, strength or other (hockey and everything else)."""
    key = type_key.lower()
    if any(w in key for w in ("multi_sport", "triathlon", "duathlon")):
        return "other"
    for sport, words in SPORTS:
        if any(w in key for w in words):
            return sport
    return "other"


def parse_activity(row: dict, tz: tzinfo) -> Activity | None:
    activity_id = row.get("activityId")
    if activity_id is None:
        return None
    start = _start(row, tz)
    duration = _num(row, "duration", "elapsedDuration", "movingDuration")
    if start is None or duration is None:
        return None
    activity_type = row.get("activityType")
    type_key = (activity_type.get("typeKey") if isinstance(activity_type, dict) else activity_type) or "other"
    return Activity(
        source=SOURCE,
        source_id=str(activity_id),
        sport=sport_for(str(type_key)),
        type_key=str(type_key),
        name=row.get("activityName"),
        start=start,
        duration_s=duration,
        distance_m=_num(row, "distance"),
        avg_hr=_num(row, "averageHR", "averageHeartRate"),
        max_hr=_num(row, "maxHR", "maxHeartRate"),
        avg_power=_num(row, "avgPower", "averagePower"),
        max_power=_num(row, "maxPower"),
        calories=_num(row, "calories"),
        utc_offset_min=_offset(row, start),
    )


def _offset(row: dict, start: datetime) -> int | None:
    """Minutes the watch's clock was ahead of UTC (its local start against the UTC one), so the activity stays on the
    day and at the time it was done where it was done. None when Garmin didn't send both: Settings' zone then."""
    local = _naive(row.get("startTimeLocal"))
    if local is None or not isinstance(row.get("startTimeGMT"), str):
        return None
    minutes = round((local - start.astimezone(UTC).replace(tzinfo=None)).total_seconds() / 60)
    # Real offsets are within -12 h and +14 h, in quarter hours.
    return minutes if -12 * 60 <= minutes <= 14 * 60 and minutes % 15 == 0 else None


def _naive(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace(" ", "T"))
    except ValueError:
        return None
    return t.replace(tzinfo=None) if t.tzinfo is None else None


def _start(row: dict, tz: tzinfo) -> datetime | None:
    for field, zone in (("startTimeGMT", UTC), ("startTimeLocal", tz)):
        value = row.get(field)
        if isinstance(value, str) and value:
            try:
                t = datetime.fromisoformat(value.replace(" ", "T"))
            except ValueError:
                continue
            return (t if t.tzinfo else t.replace(tzinfo=zone)).astimezone(UTC)
    return None


def _rows(payload: Any, *keys: str) -> list[dict]:
    if isinstance(payload, dict):
        payload = next((payload[k] for k in keys if isinstance(payload.get(k), list)), [])
    return [r for r in payload if isinstance(r, dict)] if isinstance(payload, list) else []


def _day(row: dict) -> date | None:
    value = row.get("calendarDate") or row.get("date")
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _num(row: dict, *names: str) -> float | None:
    for name in names:
        value = row.get(name)
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
    return None


def _int(row: dict, *names: str) -> int | None:
    value = _num(row, *names)
    return round(value) if value is not None else None


def _resting_hr(row: dict) -> int | None:
    """The day's resting heart rate. Garmin's Personal API schema has it under ``heartRate`` as ``restingValue`` in the
    daily summaries (v2), and as ``restingHeartRate`` in the daily heart rate, as in Garmin Connect's older summaries;
    the last name is the one in Garmin's Health API."""
    nested = row.get("heartRate")
    low, high = RESTING_HR_RANGE
    for part, name in (
        (nested if isinstance(nested, dict) else {}, "restingValue"),
        (row, "restingHeartRate"),
        (row, "restingHeartRateInBeatsPerMinute"),
    ):
        value = _num(part, name)
        if value is not None and low <= value <= high:
            return round(value)
    return None


def _values(row: dict) -> dict:
    """Garmin's stats endpoints nest the day's figures under ``values``."""
    values = row.get("values")
    return values if isinstance(values, dict) else row


def _stress(row: dict) -> int | None:
    """The day's average stress (0-100). Garmin sends -1 or -2 when there wasn't enough data."""
    value = _int(_values(row), "overallStressLevel", "averageStressLevel")
    return value if value is not None and value >= 0 else None


def _sleep_score(row: dict) -> int | None:
    scores = row.get("sleepScores")
    overall = scores.get("overall") if isinstance(scores, dict) else None
    if isinstance(overall, dict) and (value := _int(overall, "value")) is not None:
        return value
    return _int(row, "sleepScore", "overallScore")


def _body_battery_range(row: dict) -> tuple[int | None, int | None]:
    high, low = _int(row, "highest", "bodyBatteryHighestValue"), _int(row, "lowest", "bodyBatteryLowestValue")
    values = [
        v[1]
        for v in row.get("bodyBatteryValuesArray") or []
        if isinstance(v, list) and len(v) > 1 and isinstance(v[1], int | float)
    ]
    if values:
        high = high if high is not None else round(max(values))
        low = low if low is not None else round(min(values))
    return high, low


# The job


def sync_job(
    store: Store,
    secret_box: Callable[[], SecretBox | None],
    connect: Connect,
    today: Callable[[], date],
    now: Callable[[], datetime] | None = None,
) -> Job:
    def run() -> None:
        if store.saved_secret(KEY_NAME) is None:
            return  # not connected: nothing to do, and no server secret needed
        result = sync(store, secret_box(), connect, today(), store.settings().zone())
        if result.connected:
            log.info("Garmin sync: %s new activities, %s to %s", result.new_activities, result.start, result.end)
            from .load import READ_AFTER_SYNC, read_fits
            from .notifications import watching
            from .service import adapt_after_sync
            from .session_weather import keep_after

            keep_after(store, now() if now else None)
            read_fits(store, store.unread_fits(READ_AFTER_SYNC))
            # The rules that change the plan read what the sync brought (`adaptation.py`).
            with watching(store, today(), now() if now else None, "sync"):
                adapt_after_sync(store, today(), now() if now else None)

    return Job(JOB, run, every=EVERY, active=lambda: store.saved_secret(KEY_NAME) is not None)


# What Settings and the banners show


@dataclass(frozen=True)
class KeyStatus:
    last4: str
    expires_on: date | None
    days_left: int | None

    @property
    def expiring(self) -> bool:
        return self.days_left is not None and 0 <= self.days_left <= WARN_DAYS

    @property
    def expired(self) -> bool:
        return self.days_left is not None and self.days_left < 0


def key_status(store: Store, today: date) -> KeyStatus | None:
    saved = store.saved_secret(KEY_NAME)
    if saved is None:
        return None
    days = (saved.expires_on - today).days if saved.expires_on else None
    return KeyStatus(saved.last4, saved.expires_on, days)


def show_expiry_banner(store: Store, today: date) -> KeyStatus | None:
    """The key, when it expires within two weeks and the athlete hasn't asked to be reminded later."""
    key = key_status(store, today)
    if key is None or not (key.expiring or key.expired):
        return None
    after = store.state(REMIND_AFTER)
    if after and today < date.fromisoformat(after) and not key.expired:
        return None
    return key


def remind_later(store: Store, today: date, days: int = 3) -> None:
    store.set_state(REMIND_AFTER, (today + timedelta(days=days)).isoformat())


def history_weeks(store: Store, today: date) -> int | None:
    first = store.earliest_synced_day(SOURCE)
    return None if first is None else max(1, round((today - first).days / 7))
