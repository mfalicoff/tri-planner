"""Send to Garmin Connect: an optional button on a session's page that puts its workout straight on the athlete's
Garmin Connect calendar, without intervals.icu.

Garmin has no public way for one athlete to do this (its Personal API only reads), so this uses the *unofficial* API of
Garmin's own apps, through the ``garminconnect`` library. It can stop working whenever Garmin changes something, so it
is off until the athlete signs in under Settings, is only ever used when they press the button (no job sends with it),
and the FIT download stays next to it.

The password is used once, to sign in, and never stored or logged. What is stored is Garmin's sign-in token, encrypted
with the server secret like the other keys (``secret_box``). Garmin renews the token as it is used, so it is saved
again after every call that changed it. A sign-in waiting for its verification code is only held in memory.

`payload` writes a watch workout in Garmin's own format. A swim's rests are Garmin's "fixed rest", and its pace goes in
the secondary target, which is where Garmin keeps a swim's intensity (in the first one a watch shows it per km).
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Query
from fastapi.responses import RedirectResponse

from ..core.secret_box import SecretBox, SecretError
from ..core.settings import Settings
from ..planning.sessions import Sport
from ..storage.jobs import JobRunner
from ..storage.store import Store
from . import session_path  # noqa: F401  (registers the `sid` path convertor these routes use)
from .send_workouts import find_placement, key_of, session_workouts, when
from .watch_workouts import Goal, Kind, Repeat, StepKind, WatchStep, WatchWorkout, target_words

log = logging.getLogger(__name__)

TOKEN_NAME = "garmin_connect_token"
# How long a sign-in waits for its verification code.
CODE_WAIT = timedelta(minutes=10)
PAGE = "/settings/connections/watch"
MAX_TEXT = 500

SCHEMA = """
create table if not exists garmin_connect_workouts (
    key text primary key,
    workout_id text,
    day text,
    sent_at text,
    error text
);
"""


class GarminConnectError(Exception):
    """A failure worded for the athlete. Never carries the password, the code or the token."""


class SignInRefused(GarminConnectError):
    """Garmin no longer takes the saved sign-in."""


class NotFound(Exception):
    """The workout is gone from Garmin Connect (the athlete deleted it there)."""


def ensure_tables(store: Store) -> None:
    with store.db:
        store.db.executescript(SCHEMA)


# Garmin Connect


class Account(Protocol):
    """A Garmin Connect account signed in to (tests use a fake)."""

    def token(self) -> str: ...
    def create(self, workout: dict) -> str: ...
    def update(self, workout_id: str, workout: dict) -> None: ...
    def delete(self, workout_id: str) -> None: ...
    def schedule(self, workout_id: str, day: date) -> None: ...


class PendingSignIn(Protocol):
    """A sign-in waiting for the verification code Garmin sent."""

    def finish(self, code: str) -> Account: ...


class Connector(Protocol):
    def sign_in(self, email: str, password: str) -> Account | PendingSignIn: ...
    def resume(self, token: str) -> Account: ...


def _call(what: Callable[[], Any], signing_in: bool = False) -> Any:
    """Run a library call, with its failures worded for the athlete and nothing of the library's text in them."""
    from garminconnect import (  # slow to load, and only a sign-in or a send needs it
        GarminConnectAuthenticationError,
        GarminConnectConnectionError,
        GarminConnectTooManyRequestsError,
    )

    refused = (
        "Garmin didn't accept that sign-in. Check the email, password and code."
        if signing_in
        else "Garmin no longer accepts the saved sign-in. Sign in again in Settings."
    )
    slow = "Garmin is turning sign-ins or requests away for now. Try again later."
    try:
        return what()
    except GarminConnectAuthenticationError:
        raise SignInRefused(refused) from None
    except GarminConnectTooManyRequestsError:
        raise GarminConnectError(slow) from None
    except GarminConnectConnectionError as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 404:
            raise NotFound from None
        if status in (401, 403) and not signing_in:
            raise SignInRefused(refused) from None
        if status == 429:
            raise GarminConnectError(slow) from None
        if status is not None and 400 <= status < 500:
            raise GarminConnectError(f"Garmin Connect turned the workout down ({status}).") from None
        raise GarminConnectError("Couldn't get through to Garmin Connect. Try again later.") from None
    except Exception as e:  # an unofficial API: anything can come back
        log.warning("Garmin Connect call failed: %s", type(e).__name__)
        raise GarminConnectError("Garmin Connect answered in a way the app doesn't understand.") from None


class LibraryAccount:
    def __init__(self, api: Any) -> None:
        self._api = api

    def __repr__(self) -> str:
        return "LibraryAccount(...)"

    def token(self) -> str:
        return self._api.client.dumps()

    def create(self, workout: dict) -> str:
        return _call(lambda: str(self._api.upload_workout(workout)["workoutId"]))

    def update(self, workout_id: str, workout: dict) -> None:
        _call(lambda: self._api.update_workout(workout_id, workout))

    def delete(self, workout_id: str) -> None:
        _call(lambda: self._api.delete_workout(workout_id))

    def schedule(self, workout_id: str, day: date) -> None:
        _call(lambda: self._api.schedule_workout(workout_id, day.isoformat()))


class LibraryPending:
    def __init__(self, api: Any, state: Any) -> None:
        self._api, self._state = api, state

    def __repr__(self) -> str:
        return "LibraryPending(...)"

    def finish(self, code: str) -> Account:
        _call(lambda: self._api.resume_login(self._state, code), signing_in=True)
        return LibraryAccount(self._api)


class GarminConnect:
    """Garmin Connect through the ``garminconnect`` library, loaded only when it is used."""

    def sign_in(self, email: str, password: str) -> Account | PendingSignIn:
        from garminconnect import Garmin

        api = Garmin(email, password, return_on_mfa=True)
        status, state = _call(api.login, signing_in=True)
        # Used once: the library keeps it on the object otherwise.
        api.password = None
        return LibraryPending(api, state) if status is not None else LibraryAccount(api)

    def resume(self, token: str) -> Account:
        from garminconnect import Garmin

        api = Garmin()
        _call(lambda: api.client.loads(token))
        return LibraryAccount(api)


# The sign-in


def signed_in(store: Store) -> bool:
    return store.saved_secret(TOKEN_NAME) is not None


def save_token(store: Store, box: SecretBox, account: Account) -> None:
    token = account.token()
    try:
        lasting = bool(json.loads(token).get("di_refresh_token"))
    except (ValueError, AttributeError):
        lasting = False
    if not lasting:
        raise GarminConnectError("Garmin signed in but gave nothing that lasts, so it can't be saved. Try again later.")
    # No last 4 characters: a token isn't something the athlete would recognise.
    store.save_secret(TOKEN_NAME, box.encrypt(token), "", None)


# The workout in Garmin's format

SPORTS = {Sport.RUN: (1, "running"), Sport.BIKE: (2, "cycling"), Sport.SWIM: (4, "swimming")}
STEP_TYPES = {
    StepKind.WARM_UP: (1, "warmup"),
    StepKind.COOL_DOWN: (2, "cooldown"),
    StepKind.ACTIVE: (3, "interval"),
    StepKind.REST: (5, "rest"),
}
TIME, DISTANCE, ITERATIONS, FIXED_REST = (2, "time"), (3, "distance"), (7, "iterations"), (8, "fixed.rest")
NO_TARGET, POWER, HEART_RATE, PACE = (1, "no.target"), (2, "power.zone"), (4, "heart.rate.zone"), (6, "pace.zone")


def _typed(name: str, value: tuple[int, str]) -> dict:
    return {f"{name}Id": value[0], f"{name}Key": value[1], "displayOrder": value[0]}


def _target(sport: Sport, g: Goal) -> dict:
    """The goal as Garmin's target: watts, beats per minute, or metres per second from slower to faster."""
    none = _typed("workoutTargetType", NO_TARGET)
    if g.kind is Kind.OPEN:
        return {"targetType": none}
    if g.kind is Kind.PACE:
        metres = 100 if sport is Sport.SWIM else 1000
        kind, low, high = PACE, round(metres / g.easier, 4), round(metres / g.harder, 4)
    else:
        kind, low, high = POWER if g.kind is Kind.POWER else HEART_RATE, g.easier, g.harder
    target = _typed("workoutTargetType", kind)
    if sport is Sport.SWIM:
        return {
            "targetType": none,
            "secondaryTargetType": target,
            "secondaryTargetValueOne": low,
            "secondaryTargetValueTwo": high,
        }
    return {"targetType": target, "targetValueOne": low, "targetValueTwo": high}


def _description(sport: Sport, s: WatchStep, settings: Settings) -> str:
    """What the step says: its label, a swim's pace per 100 m in words too, the effort when there is no target."""
    parts = [s.label[:1].upper() + s.label[1:]]
    if sport is Sport.SWIM and s.goal.kind is Kind.PACE:
        parts.append(target_words(sport, s.goal, settings).removesuffix(" Pace"))
    elif s.goal.kind is Kind.OPEN and s.goal.rpe:
        parts.append(s.goal.rpe)
    if s.note:
        parts.append(s.note)
    return ". ".join(parts)[:MAX_TEXT]


def payload(w: WatchWorkout, settings: Settings) -> dict:
    """The workout as Garmin Connect stores one."""
    order = 0

    def step(s: WatchStep) -> dict:
        nonlocal order
        order += 1
        if s.metres:
            condition, amount = DISTANCE, s.metres
        elif w.sport is Sport.SWIM and s.kind is StepKind.REST:
            condition, amount = FIXED_REST, s.seconds
        else:
            condition, amount = TIME, s.seconds
        return {
            "type": "ExecutableStepDTO",
            "stepOrder": order,
            "stepType": _typed("stepType", STEP_TYPES[s.kind]),
            "description": _description(w.sport, s, settings),
            "endCondition": {**_typed("conditionType", condition), "displayable": True},
            "endConditionValue": float(amount),
            **_target(w.sport, s.goal),
        }

    def repeat(r: Repeat) -> dict:
        nonlocal order
        order += 1
        return {
            "type": "RepeatGroupDTO",
            "stepOrder": order,
            "stepType": _typed("stepType", (6, "repeat")),
            "numberOfIterations": r.count,
            "smartRepeat": False,
            "endCondition": {**_typed("conditionType", ITERATIONS), "displayable": False},
            "endConditionValue": float(r.count),
            "workoutSteps": [step(s) for s in r.steps],
        }

    sport = _typed("sportType", SPORTS[w.sport])
    return {
        "workoutName": w.name,
        "description": w.notes[:MAX_TEXT],
        "sportType": sport,
        "estimatedDurationInSecs": w.seconds,
        "workoutSegments": [
            {
                "segmentOrder": 1,
                "sportType": sport,
                "workoutSteps": [repeat(s) if isinstance(s, Repeat) else step(s) for s in w.steps],
            }
        ],
    }


# What was sent


@dataclass(frozen=True)
class Sent:
    key: str
    workout_id: str | None = None
    day: date | None = None  # the day it is on the calendar; None while it isn't on it
    sent_at: datetime | None = None
    error: str | None = None


def sent(store: Store, session_key: str) -> list[Sent]:
    """What was sent of one session: a row per workout (a brick's ride and run)."""
    rows = store.db.execute("select key, workout_id, day, sent_at, error from garmin_connect_workouts").fetchall()
    return [
        Sent(
            r[0],
            r[1],
            date.fromisoformat(r[2]) if r[2] else None,
            datetime.fromisoformat(r[3]) if r[3] else None,
            r[4],
        )
        for r in rows
        if r[0] == session_key or r[0].startswith(session_key + "/")
    ]


def _save(store: Store, row: Sent) -> None:
    with store.db:
        store.db.execute(
            "insert or replace into garmin_connect_workouts (key, workout_id, day, sent_at, error) "
            "values (?, ?, ?, ?, ?)",
            (
                row.key,
                row.workout_id,
                row.day.isoformat() if row.day else None,
                row.sent_at.isoformat() if row.sent_at else None,
                row.error,
            ),
        )


# One send at a time: Garmin renews the token as it is used, and two at once would renew the same one.
_sending = threading.Lock()


def send(
    store: Store,
    box: SecretBox | None,
    connector: Connector,
    workouts: list[tuple[str, WatchWorkout]],
    day: date,
    now: datetime,
) -> None:
    """Put a session's workouts (each with its key) on the Garmin Connect calendar on ``day``. Sending again updates
    the workout already there, and one that moved to another day is replaced. A failure is kept on the session."""
    with _sending:
        settings = store.settings()
        failure: GarminConnectError | None = None
        account: Account | None = None
        token = ""
        try:
            ciphertext = store.secret_ciphertext(TOKEN_NAME)
            if ciphertext is None or box is None:
                raise GarminConnectError("Sign in to Garmin Connect in Settings first.")
            try:
                token = box.decrypt(ciphertext)
            except SecretError as e:
                raise GarminConnectError(str(e)) from None
            account = connector.resume(token)
        except GarminConnectError as e:
            failure = e
        try:
            for key, w in workouts:
                row = next((s for s in sent(store, key) if s.key == key), Sent(key))
                if failure is not None or account is None:
                    _save(store, replace(row, error=str(failure)))
                    continue
                try:
                    _send_one(store, account, row, payload(w, settings), day, now)
                except GarminConnectError as e:
                    failure = e
                    current = next((s for s in sent(store, key) if s.key == key), row)
                    _save(store, replace(current, error=str(e)))
        finally:
            if account is not None and box is not None and account.token() != token and signed_in(store):
                try:
                    save_token(store, box, account)
                except GarminConnectError:
                    pass  # the saved one stays
    if failure is not None:
        raise failure


def _send_one(store: Store, account: Account, row: Sent, workout: dict, day: date, now: datetime) -> None:
    workout_id = row.workout_id
    if workout_id and row.day not in (None, day):
        # On another day: a new workout, so the old day's entry goes with the old one.
        try:
            account.delete(workout_id)
        except NotFound:
            pass
        workout_id = None
        _save(store, Sent(row.key))
    scheduled = workout_id is not None and row.day == day
    if workout_id:
        try:
            account.update(workout_id, workout)
        except NotFound:
            workout_id, scheduled = None, False
    try:
        if not workout_id:
            workout_id = account.create(workout)
            # Kept before it is scheduled, so a failure there doesn't leave a second copy behind next time.
            _save(store, Sent(row.key, workout_id))
        if not scheduled:
            account.schedule(workout_id, day)
    except NotFound:
        raise GarminConnectError("Garmin Connect turned the workout down (404).") from None
    _save(store, Sent(row.key, workout_id, day, now))


# What the pages show


@dataclass(frozen=True)
class SessionButton:
    """The button in a session's "Garmin watch" card, and the line under it."""

    again: bool
    text: str
    failed: bool = False


def session_button(store: Store, session_key: str, day: date, now: datetime) -> SessionButton | None:
    """None until the athlete has signed in: the page is then as it was without this."""
    if not signed_in(store):
        return None
    rows = sent(store, session_key)
    failed = next((r for r in rows if r.error), None)
    if failed is not None:
        return SessionButton(True, f"Not sent to Garmin Connect: {failed.error}", True)
    done = [r for r in rows if r.sent_at and r.day]
    if not done:
        return SessionButton(False, "")
    at = when(min(r.sent_at for r in done if r.sent_at), now, store.settings().zone())
    if any(r.day != day for r in done):
        return SessionButton(True, f"Sent to Garmin Connect {at}, before it moved to another day. Send it again.")
    return SessionButton(True, f"Sent to Garmin Connect {at}. If the plan changes it, send it again.")


@dataclass(frozen=True)
class SettingsView:
    signed_in: bool
    waiting: bool  # for the verification code


class _Waiting:
    """The one sign-in waiting for its code, in memory only."""

    def __init__(self) -> None:
        self._held: tuple[PendingSignIn, datetime] | None = None

    def hold(self, pending: PendingSignIn, now: datetime) -> None:
        self._held = (pending, now)

    def get(self, now: datetime) -> PendingSignIn | None:
        if self._held is not None and now - self._held[1] > CODE_WAIT:
            self._held = None
        return self._held[0] if self._held else None

    def clear(self) -> None:
        self._held = None


# Routes


def install(
    app: FastAPI,
    store: Store,
    runner: JobRunner,
    today: Callable[[], date],
    secret_box: Callable[[], SecretBox | None],
    connector: Connector,
) -> None:
    ensure_tables(store)
    waiting = _Waiting()

    def clock() -> datetime:
        return runner.now().astimezone(UTC)

    def box() -> SecretBox | None:
        try:
            return secret_box()
        except SecretError:
            return None

    def back(**query: str) -> RedirectResponse:
        q = f"?{urlencode(query)}" if query else ""
        return RedirectResponse(f"{PAGE}{q}#garmin-connect", status_code=303)

    app.state.garmin_connect_view = lambda: SettingsView(signed_in(store), waiting.get(clock()) is not None)

    @app.post("/settings/garmin-connect")
    def sign_in(email: str = Form(""), password: str = Form("")):
        b = box()
        if b is None:
            return back(connect_error="Set TRI_PLANNER_SECRET_KEY on the server first: it encrypts the sign-in.")
        if not email.strip() or not password:
            return back(connect_error="Enter your Garmin email and password.")
        waiting.clear()
        try:
            got = connector.sign_in(email.strip(), password)
            if hasattr(got, "finish"):
                waiting.hold(got, clock())
                return back()
            save_token(store, b, got)
        except GarminConnectError as e:
            return back(connect_error=str(e))
        except NotFound:
            return back(connect_error="Couldn't get through to Garmin Connect. Try again later.")
        return back(connect_saved="true")

    @app.post("/settings/garmin-connect/code")
    def enter_code(code: str = Form("")):
        b, pending = box(), waiting.get(clock())
        if b is None or pending is None:
            waiting.clear()
            return back(connect_error="That sign-in ran out of time. Sign in again.")
        if not code.strip():
            return back(connect_error="Enter the code Garmin sent you.")
        try:
            save_token(store, b, pending.finish(code.strip()))
        except GarminConnectError as e:
            return back(connect_error=str(e))  # still waiting: a mistyped code can be entered again
        except NotFound:
            return back(connect_error="Couldn't get through to Garmin Connect. Try again later.")
        waiting.clear()
        return back(connect_saved="true")

    @app.post("/settings/garmin-connect/disconnect")
    def disconnect():
        waiting.clear()
        with _sending:  # a send under way would save its renewed token
            store.delete_secret(TOKEN_NAME)
        return back(connect_removed="true")

    @app.post("/session/{monday}/{session_id:sid}/garmin-connect")
    def send_session(monday: date, session_id: str, origin: str | None = Query(None, alias="from")):
        week, p = find_placement(store, monday, session_id, today())
        day = week.start + timedelta(days=p.day)
        if signed_in(store) and day >= today():
            works = session_workouts(store, week, p, today(), runner.now())
            keyed = [(key_of(week.start, p.session.id, w.part), w) for w in works]
            try:
                send(store, box(), connector, keyed, day, clock())
            except GarminConnectError:
                pass  # kept on the session; its watch card says what went wrong
        query = "?from=today" if origin == "today" else ""
        return RedirectResponse(f"/session/{monday.isoformat()}/{session_id}{query}", status_code=303)
