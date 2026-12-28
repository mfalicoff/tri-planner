"""Sending planned swim, bike and run workouts to the Garmin watch, through intervals.icu.

Garmin's Personal API only reads (its Swagger docs list GET endpoints alone), so workouts go through intervals.icu:
the athlete links intervals.icu to Garmin Connect once and pastes an intervals.icu API key into Settings, stored
encrypted like the Garmin key (``secret_box``). Each workout becomes a planned workout on intervals.icu's calendar
(``POST /api/v1/athlete/0/events``, category WORKOUT, in its workout text format), which intervals.icu sends on to
Garmin Connect and the watch. Without a key nothing is sent: "FIT files only" leaves the FIT download
(`fit_workout.py`) on each session, which always works. Switching to FIT files only, or disconnecting intervals.icu
(which forgets the key), first removes the workouts the app sent for today on (`withdraw`), since nothing would keep
them up to date any more, and Settings says how many it removed or why it couldn't.

The job sends the next 7 days of workouts once a day at 6:00, after every re-plan and after a change of thresholds or
pool. It keeps what it sent per
session (the event id and a fingerprint of what was sent), so a session the plan moves or changes is updated in
place, one it drops is removed, and one that didn't change is left alone. Sessions on past days are never touched.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Any, Protocol
from urllib.parse import urlencode

import requests
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response

from ..core.secret_box import SecretBox, SecretError, last4
from ..core.settings import Settings
from ..planning import commute_view, conditions
from ..planning.plan import race_pace
from ..planning.sessions import Sport, Week, monday_of
from ..planning.week_types import Placement, Schedule
from ..replanning.service import TARGETS_CHANGED, added_sessions, week_at, week_schedule
from ..sources import weather
from ..storage.jobs import AlreadyRunning, Job, JobRunner
from ..storage.store import Store
from ..training import nutrition
from ..training.nutrition import body_weight
from . import session_path  # noqa: F401  (registers the `sid` path convertor these routes use)
from .fit_workout import file_name, fit_file
from .watch_workouts import WatchWorkout, for_session, intervals_text, is_sent

log = logging.getLogger(__name__)

JOB = "send-workouts"
KEY_NAME = "intervals_api_key"
METHOD_STATE = "watch.method"
LAST_SEND_STATE = "watch.last_send"
INTERVALS = "intervals"
FIT_ONLY = "fit"
METHODS = {INTERVALS: "intervals.icu", FIT_ONLY: "FIT files only"}

AHEAD_DAYS = 7
SEND_AT = time(6, 0)
BASE_URL = "https://intervals.icu"
TIMEOUT_S = 30
# Switching to FIT files only waits up to this long for a send already running to finish before removing what it sent.
WAIT_FOR_SEND_S = 60
# intervals.icu sits behind Cloudflare, which turns away some library user agents.
USER_AGENT = "Mozilla/5.0 (compatible; tri-planner)"
EVENT_TYPES = {Sport.SWIM: "Swim", Sport.BIKE: "Ride", Sport.RUN: "Run"}
TARGETS = {"power": "POWER", "heart_rate": "HR", "pace": "PACE"}

SCHEMA = """
create table if not exists watch_workouts (
    key text primary key,
    week_start text not null,
    session_id text not null,
    part text not null,
    day text not null,
    event_id text,
    fingerprint text,
    sent_at text,
    updated_at text,
    error text,
    failed_at text
);
"""


class SendError(Exception):
    """A send failure, worded for the athlete. Never carries the key."""


class StopSending(SendError):
    """A failure every later call would hit too (the key refused, intervals.icu unreachable): the send stops."""


class KeyRejected(ValueError):
    """A key that can't be saved, worded for the Settings page."""


def ensure_tables(store: Store) -> None:
    with store.db:
        store.db.executescript(SCHEMA)


# The key and the method


def method(store: Store) -> str:
    return INTERVALS if store.state(METHOD_STATE) == INTERVALS else FIT_ONLY


def save(store: Store, box: SecretBox | None, how: str, key: str) -> None:
    """Choose how workouts go to the watch; with intervals.icu, save a pasted key (or keep the saved one)."""
    if how not in METHODS:
        raise KeyRejected("Choose intervals.icu or FIT files only.")
    key = key.strip()
    if how == INTERVALS:
        if key:
            if box is None:
                raise KeyRejected("Set TRI_PLANNER_SECRET_KEY on the server first: it encrypts the key.")
            if len(key) < 10 or any(c.isspace() for c in key):
                raise KeyRejected("That doesn't look like an intervals.icu API key. Copy it again from intervals.icu.")
            store.save_secret(KEY_NAME, box.encrypt(key), last4(key), None)
        elif store.saved_secret(KEY_NAME) is None:
            raise KeyRejected("Paste your intervals.icu API key first.")
    store.set_state(METHOD_STATE, how)


def disconnect(store: Store) -> bool:
    """Forget the saved key and go back to FIT files only: the daily send stops (`send_job` is inactive). Whether a
    key was saved. Call `withdraw` first, while the key can still remove what was sent."""
    store.set_state(METHOD_STATE, FIT_ONLY)
    store.set_state(LAST_SEND_STATE, None)
    return store.delete_secret(KEY_NAME)


def load_key(store: Store, box: SecretBox | None) -> str | None:
    ciphertext = store.secret_ciphertext(KEY_NAME)
    if ciphertext is None:
        return None
    if box is None:
        raise SecretError("TRI_PLANNER_SECRET_KEY is not set, so the saved intervals.icu key can't be read.")
    return box.decrypt(ciphertext)


def connected(store: Store) -> bool:
    return method(store) == INTERVALS and store.saved_secret(KEY_NAME) is not None


# intervals.icu


class Calendar(Protocol):
    """Planned workouts on the athlete's calendar (intervals.icu; tests use a fake HTTP server)."""

    def create(self, event: dict) -> str: ...
    def update(self, event_id: str, event: dict) -> None: ...
    def delete(self, event_id: str) -> None: ...


class NotFound(Exception):
    """The event is gone from the calendar (the athlete deleted it there)."""


class IntervalsIcu:
    """intervals.icu's API with an athlete's API key: basic auth with the user ``API_KEY``; athlete ``0`` is the
    key's own athlete."""

    def __init__(self, key: str, base_url: str = BASE_URL, http: requests.Session | None = None) -> None:
        self._http = http or requests.Session()
        self._http.auth = ("API_KEY", key)
        self._http.headers["User-Agent"] = USER_AGENT
        self._events = f"{base_url.rstrip('/')}/api/v1/athlete/0/events"

    def __repr__(self) -> str:
        return "IntervalsIcu(...)"

    def _call(self, verb: str, url: str, **kwargs: Any) -> requests.Response:
        try:
            response = self._http.request(verb, url, timeout=TIMEOUT_S, **kwargs)
        except requests.RequestException:
            raise StopSending("Couldn't reach intervals.icu. The next send tries again.") from None
        if response.status_code == 404:
            raise NotFound
        if response.status_code in (401, 403):
            raise StopSending(_http_message(response.status_code))
        if response.status_code >= 400:
            raise SendError(_http_message(response.status_code))
        return response

    def create(self, event: dict) -> str:
        response = self._call("POST", self._events, params={"upsertOnUid": "false"}, json=event)
        try:
            return str(response.json()["id"])
        except (ValueError, KeyError, TypeError):
            raise SendError("intervals.icu sent something unexpected back.") from None

    def update(self, event_id: str, event: dict) -> None:
        self._call("PUT", f"{self._events}/{event_id}", json=event)

    def delete(self, event_id: str) -> None:
        self._call("DELETE", f"{self._events}/{event_id}")

    def close(self) -> None:
        self._http.close()


Connect = Callable[[str], Calendar]


def _http_message(status: int) -> str:
    if status in (401, 403):
        return "intervals.icu refused the API key. Check it in Settings."
    if status == 429:
        return "intervals.icu asked to slow down (429). The next send tries again."
    if status >= 500:
        return f"intervals.icu is not answering properly ({status}). The next send tries again."
    return f"intervals.icu turned the workout down ({status})."


# What to send


@dataclass(frozen=True)
class Planned:
    """One watch workout of a planned session, and the intervals.icu event that carries it."""

    key: str
    week_start: date
    session_id: str
    part: str
    day: date
    event: dict


def key_of(monday: date, session_id: str, part: str = "") -> str:
    return f"{monday.isoformat()}/{session_id}" + (f"/{part}" if part else "")


def workouts_for(
    settings: Settings, p: Placement, day: date, weight: float | None = None, hot: bool = False
) -> list[WatchWorkout]:
    """A placement's watch workouts on `day`, with race-pace steps at the goal's pace (`plan.race_pace`) and
    fuelling in the notes of long sessions: more to drink, and sodium, when its hours are ``hot`` (`is_hot`)."""
    if p.legs:
        return commute_workouts(settings, p, day)
    fuel = nutrition.session_fuelling(p.minutes, weight, settings, hot) if p.session.endurance else None
    return for_session(p.session, p.minutes, settings, race_pace(settings, day), fuel)


def is_hot(settings: Settings, forecast: conditions.Forecast | None, p: Placement, day: date, today: date) -> bool:
    """Whether an outdoor ride or run still ahead has an hour as hot as the heat limit, as the session page says. A
    workout already sent is updated when the forecast turns hot or cools."""
    if p.indoor or p.session.sport not in (Sport.BIKE, Sport.RUN, Sport.BRICK) or day < today:
        return False
    f = conditions.session_forecast(settings, forecast, day, p.span, today)
    return f is not None and f.hot


# Where each part of a session on the commute starts, and whether it is indoors, by its workout's part.
def part_place(p: Placement, part: str) -> tuple[time, bool]:
    leg = next((leg for leg in p.legs if leg.direction.value == part), None)
    return (leg.start, False) if leg is not None else (p.start, p.indoor)


def commute_workouts(settings: Settings, p: Placement, day: date) -> list[WatchWorkout]:
    """A session on the commute: one workout per part ("Easy run 1/2: to work", "Easy run 2/2: evening"). A leg is
    easy throughout (no strides on the commute); the part in a window is the session at its own length."""
    views = commute_view.parts(p)
    easy = replace(p.session, name="Easy ride" if p.session.sport is Sport.BIKE else "Easy run", variant=0)
    word = "Easy ride" if p.session.sport is Sport.BIKE else "Easy run"
    out = []
    for v in views:
        session = easy if v.leg is not None else p.session
        for w in for_session(session, v.minutes, settings, race_pace(settings, day)):
            part = v.leg.direction.value if v.leg is not None else "window"
            name = f"{word} {v.n}/{v.of}: {v.where.lower()}"
            out.append(replace(w, name=name, part=part))
    return out


def event(settings: Settings, w: WatchWorkout, day: date, p: Placement, external_id: str) -> dict:
    """The intervals.icu event for one workout, on its day at its start time (a commute part's own)."""
    start, indoor = part_place(p, w.part) if p.legs else (p.start, p.indoor)
    targets = {s.goal.kind.value for s in _flat(w)}
    target = next((TARGETS[k] for k in ("power", "pace", "heart_rate") if k in targets), "AUTO")
    return {
        "category": "WORKOUT",
        "start_date_local": datetime.combine(day, start).isoformat(timespec="seconds"),
        "type": EVENT_TYPES[w.sport],
        "name": w.name,
        "description": intervals_text(w, settings),
        "moving_time": w.seconds,
        "indoor": indoor or w.sport is Sport.SWIM,
        "target": target,
        "external_id": external_id,
    }


def _flat(w: WatchWorkout) -> Iterator:
    for s in w.steps:
        yield from getattr(s, "steps", (s,))


def planned(
    settings: Settings, week: Week, schedule: Schedule, p: Placement, weight: float | None, hot: bool = False
) -> list[Planned]:
    day = week.start + timedelta(days=p.day)
    out = []
    for w in workouts_for(settings, p, day, weight, hot):
        key = key_of(week.start, p.session.id, w.part)
        out.append(Planned(key, week.start, p.session.id, w.part, day, event(settings, w, day, p, key)))
    return out


def fingerprint(e: dict) -> str:
    return hashlib.sha256(json.dumps(e, sort_keys=True).encode()).hexdigest()[:32]


# What was sent


@dataclass(frozen=True)
class Sent:
    key: str
    week_start: date
    session_id: str
    part: str
    day: date
    event_id: str | None
    fingerprint: str | None
    sent_at: datetime | None
    updated_at: datetime | None
    error: str | None
    failed_at: datetime | None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def sent(store: Store) -> dict[str, Sent]:
    rows = store.db.execute(
        "select key, week_start, session_id, part, day, event_id, fingerprint, sent_at, updated_at, error, failed_at "
        "from watch_workouts"
    ).fetchall()
    return {
        r[0]: Sent(
            r[0],
            date.fromisoformat(r[1]),
            r[2],
            r[3],
            date.fromisoformat(r[4]),
            r[5],
            r[6],
            _dt(r[7]),
            _dt(r[8]),
            r[9],
            _dt(r[10]),
        )
        for r in rows
    }


def save_sent(store: Store, row: Sent) -> None:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    with store.db:
        store.db.execute(
            "insert into watch_workouts (key, week_start, session_id, part, day, event_id, fingerprint, sent_at, "
            "updated_at, error, failed_at) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict(key) do update set "
            "week_start = excluded.week_start, session_id = excluded.session_id, part = excluded.part, "
            "day = excluded.day, event_id = excluded.event_id, fingerprint = excluded.fingerprint, "
            "sent_at = excluded.sent_at, updated_at = excluded.updated_at, error = excluded.error, "
            "failed_at = excluded.failed_at",
            (
                row.key,
                row.week_start.isoformat(),
                row.session_id,
                row.part,
                row.day.isoformat(),
                row.event_id,
                row.fingerprint,
                iso(row.sent_at),
                iso(row.updated_at),
                row.error,
                iso(row.failed_at),
            ),
        )


def _forget(store: Store, key: str) -> None:
    with store.db:
        store.db.execute("delete from watch_workouts where key = ?", (key,))


# The send


@dataclass(frozen=True)
class SendResult:
    connected: bool
    created: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0


def _plan(store: Store, today: date, mondays: set[date], now: datetime | None = None) -> dict[str, Planned]:
    """Every watch workout from today on in the weeks starting on ``mondays``, by key."""
    settings = store.settings()
    targets = store.session_settings()
    weight = body_weight(store, settings, today)
    forecast = weather.current_forecast(store, settings, now)
    out: dict[str, Planned] = {}
    for monday in sorted(mondays):
        week = week_at(store, monday)
        if week is None:
            continue
        schedule = week_schedule(store, week, today)
        # The sessions the athlete added on top of the plan go to the watch like any other (`added.py`).
        for p in (*schedule.placements, *added_sessions(store, week.start)):
            day = week.start + timedelta(days=p.day)
            if day >= today and is_sent(p.session):
                hot = is_hot(settings, forecast, p, day, today)
                mine = targets.of(p.session, schedule.plan)  # its own plan's goal pace
                out.update((x.key, x) for x in planned(mine, week, schedule, p, weight, hot))
    return out


def _weeks(first: date, last: date) -> set[date]:
    return {monday_of(first) + timedelta(days=7 * i) for i in range((monday_of(last) - monday_of(first)).days // 7 + 1)}


def send(
    store: Store,
    box: SecretBox | None,
    connect: Connect,
    today: date,
    now: datetime,
    only: set[str] | None = None,
) -> SendResult:
    """Bring the watch in line with the plan: the next 7 days, and any later session already sent.

    ``only`` sends just those sessions ("Send now", by ``key_of`` without a part), wherever they are in the plan.
    """
    if not connected(store):
        return SendResult(connected=False)
    key = load_key(store, box)
    if key is None:
        return SendResult(connected=False)
    before = sent(store)
    window_end = today + timedelta(days=AHEAD_DAYS - 1)
    if only:
        plan = _plan(store, today, {date.fromisoformat(k.split("/")[0]) for k in only}, now)
        wanted = {k: p for k, p in plan.items() if key_of(p.week_start, p.session_id) in only}
        gone: list[Sent] = []
    else:
        # Sessions sent earlier (by Send now, or before a move) are kept up to date wherever they are now.
        mondays = _weeks(today, window_end) | {s.week_start for s in before.values() if s.event_id and s.day >= today}
        plan = _plan(store, today, mondays, now)
        wanted = {k: p for k, p in plan.items() if p.day <= window_end or (k in before and before[k].event_id)}
        gone = [s for s in before.values() if s.event_id and s.key not in plan and s.day >= today]
    counts = {"created": 0, "updated": 0, "removed": 0, "unchanged": 0}
    calendar = connect(key)
    failure: SendError | None = None
    stopped: StopSending | None = None  # once set, nothing more is sent: every later call would fail too
    try:
        for s in gone:
            try:
                calendar.delete(s.event_id or "")
            except NotFound:
                pass
            except SendError as e:
                failure = failure or e
                if isinstance(e, StopSending):
                    stopped = e
                    break
                continue  # kept, so the next send removes it
            _forget(store, s.key)
            counts["removed"] += 1
        for k, p in sorted(wanted.items(), key=lambda kv: (kv[1].day, kv[0])):
            row = before.get(k)
            fp = fingerprint(p.event)
            if row and row.event_id and row.fingerprint == fp and not only:
                # Already on the calendar as planned: nothing to send, so nothing that could fail.
                counts["unchanged"] += 1
                if row.error:
                    save_sent(store, _replace(row, error=None, failed_at=None))
                continue
            if stopped is not None:
                save_sent(store, _failed(row, p, str(stopped), now))
                continue
            try:
                if row and row.event_id:
                    try:
                        calendar.update(row.event_id, p.event)
                        event_id, change = row.event_id, "updated"
                    except NotFound:
                        event_id, change = calendar.create(p.event), "created"
                else:
                    event_id, change = calendar.create(p.event), "created"
            except SendError as e:
                failure = failure or e
                if isinstance(e, StopSending):
                    stopped = e
                save_sent(store, _failed(row, p, str(e), now))
                continue
            counts[change] += 1
            first = row.sent_at if row and row.event_id and change == "updated" else now
            save_sent(
                store,
                Sent(
                    k,
                    p.week_start,
                    p.session_id,
                    p.part,
                    p.day,
                    event_id,
                    fp,
                    first,
                    now if change == "updated" else None,
                    None,
                    None,
                ),
            )
    finally:
        close = getattr(calendar, "close", None)
        if callable(close):
            close()
    if not only:
        # "Last send" counts what intervals.icu holds as planned, not what the plan wanted to send.
        after = sent(store)
        in_window = [p for p in plan.values() if p.day <= window_end]
        store.set_state(
            LAST_SEND_STATE,
            json.dumps(
                {
                    "at": now.isoformat(),
                    "workouts": len(in_window),
                    "sent": sum(1 for p in in_window if _on_calendar(after.get(p.key))),
                    "error": str(failure) if failure is not None else None,
                    "first": today.isoformat(),
                    "last": window_end.isoformat(),
                }
            ),
        )
    if failure is not None:
        raise failure
    return SendResult(connected=True, **counts)


@dataclass(frozen=True)
class Withdrawn:
    """What `withdraw` did: workouts removed from intervals.icu, and those it couldn't remove, with why."""

    removed: int = 0
    left: int = 0
    error: str | None = None


def withdraw(store: Store, box: SecretBox | None, connect: Connect, today: date) -> Withdrawn:
    """Remove from intervals.icu (and so the watch) every workout the app sent for today on. Past days stay: they are
    the record of what was planned. A workout that couldn't be removed is kept, so a later send can update it."""
    rows = [s for s in sent(store).values() if s.day >= today]
    for s in rows:
        if not s.event_id:
            _forget(store, s.key)  # a send that failed: nothing on the calendar
    rows = [s for s in rows if s.event_id]
    if not rows:
        return Withdrawn()
    try:
        key = load_key(store, box)
    except SecretError as e:
        return Withdrawn(left=len(rows), error=str(e))
    if key is None:
        return Withdrawn(left=len(rows), error="No intervals.icu key is saved.")
    calendar = connect(key)
    removed, error = 0, None
    try:
        for s in sorted(rows, key=lambda s: (s.day, s.key)):
            try:
                calendar.delete(s.event_id or "")
            except NotFound:
                pass  # already gone from intervals.icu
            except SendError as e:
                error = error or str(e)
                if isinstance(e, StopSending):
                    break
                continue
            _forget(store, s.key)
            removed += 1
    finally:
        close = getattr(calendar, "close", None)
        if callable(close):
            close()
    return Withdrawn(removed, len(rows) - removed, error)


def withdrawn_text(done: Withdrawn) -> str | None:
    """The Settings notice's sentence about the workouts already sent, or None when there were none."""
    if done.left:
        n = done.left
        reason = f": {_first_sentence(done.error)}" if done.error else ""
        return (
            f"{n} workout{'s' if n != 1 else ''} sent to intervals.icu couldn't be removed{reason}. "
            "Delete them on the intervals.icu calendar."
        )
    if done.removed:
        n = done.removed
        were = "workouts sent to intervals.icu were" if n != 1 else "workout sent to intervals.icu was"
        return f"The {n} {were} removed from its calendar and your watch."
    return None


def _replace(row: Sent, **changes: Any) -> Sent:
    return replace(row, **changes)


def _on_calendar(row: Sent | None) -> bool:
    """Sent, and as the plan has it now: a row whose last send or update failed doesn't count."""
    return row is not None and row.event_id is not None and row.error is None


def _failed(row: Sent | None, p: Planned, error: str, now: datetime) -> Sent:
    if row is None:
        return Sent(p.key, p.week_start, p.session_id, p.part, p.day, None, None, None, None, error, now)
    return _replace(row, error=error, failed_at=now)


# The job


def send_job(
    store: Store,
    secret_box: Callable[[], SecretBox | None],
    connect: Connect,
    today: Callable[[], date],
    now: Callable[[], datetime],
) -> Job:
    """Daily at 6:00, and as soon as a re-plan changes a solved week."""

    def run() -> None:
        if not connected(store):
            return
        result = send(store, secret_box(), connect, today(), now())
        log.info(
            "Workouts sent: %s new, %s updated, %s removed, %s unchanged",
            result.created,
            result.updated,
            result.removed,
            result.unchanged,
        )

    def due() -> bool:
        if not connected(store):
            return False

        solved = store.last_solved_at()
        last = store.job_run(JOB)
        if solved is None or last is None:
            return solved is not None
        changed = store.state(TARGETS_CHANGED)
        return solved > last.finished_at or bool(changed and datetime.fromisoformat(changed) > last.finished_at)

    return Job(JOB, run, at=SEND_AT, due=due, active=lambda: connected(store))


def connector(base_url: str = BASE_URL) -> Connect:
    return lambda key: IntervalsIcu(key, base_url)


# What the pages show

LONG_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def when(t: datetime, now: datetime, tz) -> str:
    """As the watch card says it: "today 6:05", "yesterday 21:00", "Sunday 18:00", "Feb 14 18:00"."""
    local, today = t.astimezone(tz), now.astimezone(tz).date()
    clock = f"{local.hour}:{local.minute:02d}"
    days = (today - local.date()).days
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"yesterday {clock}"
    if 0 < days < 7:
        return f"{LONG_DAYS[local.weekday()]} {clock}"
    return f"{local:%b} {local.day} {clock}"


@dataclass(frozen=True)
class WatchCard:
    """The session page's "Garmin watch" card (docs/design/screens/session.html)."""

    state: str  # sent, updated, pending, failed or fit
    title: str
    text: str
    actions: bool  # Send now (or Try again) and Download FIT file


def _of(row: Sent, monday: date, session_id: str) -> bool:
    return row.week_start == monday and row.session_id == session_id


def _first_sentence(error: str) -> str:
    return error.split(". ")[0].rstrip(".")


def _all_sent(rows: list[Sent], p: Placement) -> bool:
    """Every watch workout of the session is on the calendar: both the ride and the run of a brick, and each part
    of a session on the commute (`commute_workouts`)."""
    if p.legs:
        parts = {v.leg.direction.value if v.leg is not None else "window" for v in commute_view.parts(p)}
    else:
        parts = {Sport.BIKE.value, Sport.RUN.value} if p.session.sport is Sport.BRICK else {""}
    return parts <= {s.part for s in rows if _on_calendar(s)}


NUMBER_WORDS = {2: "two", 3: "three"}


def session_card(
    store: Store, monday: date, p: Placement, today: date, now: datetime, finished: bool
) -> WatchCard | None:
    """The watch card for a session, or None (strength, or a past session that was never sent)."""
    if not is_sent(p.session):
        return None
    day = monday + timedelta(days=p.day)
    ahead = day >= today and not finished
    rows = [s for s in sent(store).values() if _of(s, monday, p.session.id)]
    tz = store.settings().zone()
    failed = next((s for s in rows if s.error), None)
    ok = [s for s in rows if s.event_id and not s.error]
    if not connected(store):
        if ok and not ahead:
            return WatchCard("sent", "Sent to your watch", f"Sent {when(ok[0].sent_at or now, now, tz)}.", False)
        if not ahead:
            return None
        return WatchCard(
            "fit",
            "Copy it to your watch",
            "Download the FIT file and copy it to the watch's GARMIN/NewFiles folder over USB. To send workouts "
            "on their own, connect intervals.icu in Settings.",
            True,
        )
    if failed is not None and ahead:
        at = when(failed.failed_at or now, now, tz)
        return WatchCard(
            "failed",
            "Couldn't send to your watch",
            f"{_first_sentence(failed.error or '')} ({at}). Check the key in Settings, or download the FIT file "
            "and copy it to the watch.",
            True,
        )
    if ok and (_all_sent(rows, p) or not ahead):
        first = when(min(s.sent_at or now for s in ok), now, tz)
        syncs = " Syncs the next time the watch connects." if ahead else ""
        updated = [s.updated_at for s in ok if s.updated_at]
        if p.legs:
            # A session on the commute is one workout per part.
            # Only the parts' names are read here, never a target: the stored settings do for any plan's session.
            works = commute_workouts(store.settings(), p, day)
            names = " and ".join(f'"{w.name}"' for w in works)
            title = f"On your watch as {NUMBER_WORDS.get(len(works), len(works))} workouts"
            done = f"updated {when(max(updated), now, tz)}" if updated else ""
            text = f"{names}. Sent {first}{', ' + done if done else ''}.{syncs}"
            return WatchCard("updated" if updated else "sent", title, text, ahead)
        if updated:
            text = f"Sent {first}, updated {when(max(updated), now, tz)} after the plan changed.{syncs}"
            return WatchCard("updated", "Updated on your watch", text, ahead)
        return WatchCard("sent", "Sent to your watch", f"Sent {first}.{syncs}", ahead)
    if not ahead:
        return None
    goes = day - timedelta(days=AHEAD_DAYS - 1)
    if goes <= today:
        text = "It goes to the watch with the next send, in a few minutes."
    else:
        text = (
            f"Workouts go to the watch {AHEAD_DAYS} days ahead. This one goes on {LONG_DAYS[goes.weekday()]}, "
            f"{goes:%b} {goes.day}."
        )
    return WatchCard("pending", "Not sent yet", text, True)


@dataclass(frozen=True)
class Marker:
    """The on-watch marker on a session card: sent (accent), failed (red) or not sent yet (grey)."""

    css: str  # "sent", "failed" or ""
    short: str  # the Week grid: "", "Failed"
    long: str  # Today and the week list: "On watch", "Updated on watch", "Not sent: failed", "Not sent yet"


def markers(store: Store, today: date) -> Callable[[date, Placement], Marker | None]:
    """A marker per session card (by its day) once workouts go to the watch; nothing in FIT-only mode."""
    if not connected(store):
        return lambda day, p: None
    rows = sent(store)

    def marker(day: date, p: Placement) -> Marker | None:
        monday = monday_of(day)
        if not is_sent(p.session) or day < today:
            return None
        mine = [s for s in rows.values() if _of(s, monday, p.session.id)]
        if any(s.error for s in mine):
            return Marker("failed", "Failed", "Not sent: failed")
        if _all_sent(mine, p):
            if any(s.updated_at for s in mine):
                return Marker("sent", "", "Updated on watch")
            return Marker("sent", "", "On watch")
        return Marker("", "", "Not sent yet")

    return marker


@dataclass(frozen=True)
class SettingsView:
    how: str
    key_last4: str | None
    # "Last send today 6:05: 8 workouts for Feb 16–22", "Last send today 6:05: 7 of 9 workouts for Feb 16–22
    # sent; intervals.icu turned the workout down (400)" or "Send failed today 6:05: intervals.icu refused the API key"
    last_send: str | None


def settings_view(store: Store, now: datetime) -> SettingsView:
    saved = store.saved_secret(KEY_NAME)
    last = store.state(LAST_SEND_STATE)
    text = None
    if last and connected(store):
        data = json.loads(last)
        first, end = date.fromisoformat(data["first"]), date.fromisoformat(data["last"])
        span = (
            f"{first:%b} {first.day}–{end.day}"
            if first.month == end.month
            else f"{first:%b} {first.day} – {end:%b} {end.day}"
        )
        n = data["workouts"]
        ok = data.get("sent", n)  # sends recorded before the count of accepted workouts
        error = data.get("error")
        at = when(datetime.fromisoformat(data["at"]), now, store.settings().zone())
        if error and ok == 0:
            text = f"Send failed {at}: {_first_sentence(error)}"
        elif ok < n or error:
            reason = f"; {_first_sentence(error)}" if error else ""
            text = f"Last send {at}: {ok} of {n} workout{'s' if n != 1 else ''} for {span} sent{reason}"
        else:
            text = f"Last send {at}: {n} workout{'s' if n != 1 else ''} for {span}"
    return SettingsView(method(store), saved.last4 if saved else None, text)


# Routes: the Settings connection, Send now and the FIT download


def find_placement(store: Store, monday: date, session_id: str, today: date) -> tuple[Week, Placement]:
    """A planned swim, ride or run by its week and id, or a 404."""
    week = week_at(store, monday)
    if week is not None:
        schedule = week_schedule(store, week, today)
        sessions = (*schedule.placements, *added_sessions(store, week.start))
        p = next((p for p in sessions if p.session.id == session_id), None)
        if p is not None and is_sent(p.session):
            return week, p
    raise HTTPException(404, "That session is not in the plan, or isn't a swim, ride or run.")


def session_workouts(store: Store, week: Week, p: Placement, today: date, now: datetime) -> list[WatchWorkout]:
    """One planned session's watch workouts, with the athlete's weight and the forecast, its race-pace steps at its
    own plan's goal (`plans.SessionSettings`)."""
    settings = store.session_settings().on(week.start, p.session)
    day = week.start + timedelta(days=p.day)
    hot = is_hot(settings, weather.current_forecast(store, settings, now), p, day, today)
    return workouts_for(settings, p, day, body_weight(store, settings, today), hot)


def install(
    app: FastAPI,
    store: Store,
    runner: JobRunner,
    today: Callable[[], date],
    secret_box: Callable[[], SecretBox | None],
    connect: Connect,
) -> None:
    ensure_tables(store)

    def box() -> SecretBox | None:
        try:
            return secret_box()
        except SecretError:
            return None

    def placement(monday: date, session_id: str) -> tuple[Week, Placement]:
        return find_placement(store, monday, session_id, today())

    async def take_back() -> Withdrawn:
        """Remove what was sent, unless a send is running (it would add back what it is sending): then try anyway
        once it is done."""
        for _ in range(int(WAIT_FOR_SEND_S / 0.2)):
            if JOB not in runner.running:
                break
            await asyncio.sleep(0.2)
        return await asyncio.to_thread(withdraw, store, box(), connect, today())

    def saved(query: dict[str, str], done: Withdrawn) -> RedirectResponse:
        if text := withdrawn_text(done):
            query["watch_withdrawn"] = text
        if done.left:
            query["watch_left"] = "true"
        return RedirectResponse(f"/settings/connections/watch?{urlencode(query)}", status_code=303)

    @app.post("/settings/watch")
    async def save_watch(request: Request):
        form = await request.form()
        how = str(form.get("how") or "")
        try:
            save(store, box(), how, str(form.get("key") or ""))
        except KeyRejected as e:
            return RedirectResponse(
                f"/settings/connections/watch?{urlencode({'watch_error': str(e)})}", status_code=303
            )
        if runner.started and connected(store):
            asyncio.get_running_loop().create_task(_run_quietly(runner))
        # Switching to FIT files only: nothing keeps the workouts already sent up to date, so they go.
        done = await take_back() if how == FIT_ONLY else Withdrawn()
        return saved({"watch_saved": "true"}, done)

    @app.post("/settings/watch/disconnect")
    async def disconnect_watch():
        done = await take_back()
        disconnect(store)
        return saved({"watch_disconnected": "true"}, done)

    @app.post("/session/{monday}/{session_id:sid}/send")
    async def send_now(monday: date, session_id: str, back: str | None = Query(None, alias="from")):
        week, p = placement(monday, session_id)
        try:
            await asyncio.to_thread(
                send, store, box(), connect, today(), runner.now(), {key_of(week.start, p.session.id)}
            )
        except (SendError, SecretError):
            pass  # recorded on the session; its watch card says what went wrong
        query = f"?from={back}" if back in ("today",) else ""
        return RedirectResponse(f"/session/{monday.isoformat()}/{session_id}{query}", status_code=303)

    @app.get("/session/{monday}/{session_id:sid}/workout.fit")
    def download(monday: date, session_id: str) -> Response:
        week, p = placement(monday, session_id)
        settings = store.settings()
        day = week.start + timedelta(days=p.day)
        files = [
            (file_name(w, day.isoformat()), fit_file(w, settings, runner.now()))
            for w in session_workouts(store, week, p, today(), runner.now())
        ]
        if len(files) == 1:
            name, data = files[0]
            return Response(data, media_type="application/vnd.ant.fit", headers=_attachment(name))
        # A brick is a ride and a run: one file each, in a zip.
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files:
                z.writestr(name, data)
        name = files[0][0].replace("-ride.fit", ".zip")
        return Response(out.getvalue(), media_type="application/zip", headers=_attachment(name))


def _attachment(name: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"}


async def _run_quietly(runner: JobRunner) -> None:
    try:
        await runner.run(JOB)
    except AlreadyRunning:
        pass
