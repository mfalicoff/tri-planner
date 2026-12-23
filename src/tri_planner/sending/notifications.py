"""Notifications: a message to the athlete's phone when the app moves a session, when readiness is low on a day with a
hard session, and when a source keeps failing or its key is about to expire. Off until the athlete turns them on
(Settings → Connections → Notifications).

**What is noticed.** `notices.py` notes what the re-plans the app makes on its own change. `check_sources` reads the
background jobs' records.

**What is sent.** Each thing noticed is a row in `notices` with a key, so it is told once, also after a restart. A job
sends what is waiting every few minutes, outside the quiet hours on the clock where the athlete is. The words are made
then, from the week as it is: a session moved again, put back, done or over is left out, and a message with nothing
left isn't sent. All the plan's news waiting is one message, all the sources' another.

**Never twice.** A row is marked before it is sent. If the app stops then, or the server doesn't answer after getting
it, it counts as sent. One that surely wasn't is tried again a few times, further and further apart, then given up.
Nothing here raises into a sync or a re-plan.

**What is never in one.** Heart rate, HRV, sleep, weight, intake, places and the names of calendar events.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Protocol
from urllib.parse import urlsplit

from ..core.logs import describe_failure
from ..core.secret_box import SecretBox, SecretError
from ..planning.sessions import monday_of
from ..replanning.notices import (
    PREFS_STATE,
    TOPIC_NAME,
    Notice,
    Prefs,
    _add,
    _ahead,
    _article,
    _mark,
    _place,
    _readiness,
    _when,
    is_on,
    notices,
    prefs,
)
from ..replanning.service import athlete_zone
from ..sources import garmin
from ..storage.jobs import Job
from ..storage.store import Store
from ..storage.sync_status import JOB_LABELS, when
from ..training.matching import actuals_for

log = logging.getLogger(__name__)

JOB = "notifications"
EVERY = timedelta(minutes=5)
TOKEN_NAME = "notify_token"
LAST_STATE = "notify.last"
HOLD_STATE = "notify.hold"
PUBLIC_URL_ENV = "TRI_PLANNER_PUBLIC_URL"

MOST_LINES = 5
# A source "keeps failing" after this long and this many failures in a row: an hour's hiccup or one bad run isn't news.
FAILING_FOR = timedelta(hours=6)
FAILURES = 2
# After a failed send everything waits this long, longer each time; a notice is given up after `TRIES`.
WAITS = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2))
TRIES = 4
KEEP_DAYS = 90


@dataclass(frozen=True)
class Message:
    title: str
    text: str
    link: str | None = None


class NotSent(Exception):
    """A message that didn't go, in words for the athlete, without the topic, the token or the address. ``again``:
    trying later can help. ``unsure``: it may have arrived all the same."""

    def __init__(self, words: str, *, again: bool, unsure: bool = False) -> None:
        super().__init__(words)
        self.again = again
        self.unsure = unsure


class Channel(Protocol):
    """A way to send a message (`notify_ntfy.Ntfy` is the only one)."""

    def send(self, message: Message) -> None: ...


# (address, topic, token) -> how to send there. The app passes `notify_ntfy.Ntfy`.
Open = Callable[[str, str, str | None], Channel]
Box = Callable[[], SecretBox | None]


# On and off


def tail(secret: str) -> str:
    """The last 4 characters, as the pages show a secret; none of a short one, whose 4 would be much of it."""
    return secret[-4:] if len(secret) >= 12 else ""


def save(store: Store, box: SecretBox | None, chosen: Prefs, topic: str, token: str) -> bool:
    """Turn on, or change what is saved: an empty ``topic`` or ``token`` keeps the saved one, but a token never follows
    to another server. Returns whether a saved token was forgotten for that."""
    if box is None:
        raise SecretError("Set TRI_PLANNER_SECRET_KEY on the server first: the topic is stored encrypted with it.")
    if not topic and not is_on(store):
        raise ValueError("Give a topic.")
    was = prefs(store)
    forgot = False
    if was is not None and was.server != chosen.server and not token:
        forgot = store.delete_secret(TOKEN_NAME)
    store.set_state(PREFS_STATE, chosen.model_dump_json())
    if token:
        store.save_secret(TOKEN_NAME, box.encrypt(token), tail(token), None)
    if topic:
        store.save_secret(TOPIC_NAME, box.encrypt(topic), tail(topic), None)
    # What held messages back may be fixed now.
    store.set_state(HOLD_STATE, None)
    return forgot


def turn_off(store: Store) -> None:
    """Forget the topic, the token, the choices and everything waiting."""
    for name in (TOPIC_NAME, TOKEN_NAME):
        store.delete_secret(name)
    for name in (PREFS_STATE, LAST_STATE, HOLD_STATE):
        store.set_state(name, None)
    with store.db:
        store.db.execute("delete from notices")


def channel(store: Store, box: SecretBox | None, open_: Open) -> Channel:
    """How to send to where the athlete chose. A `SecretError` says why it can't be read."""
    chosen, topic, token = prefs(store), store.secret_ciphertext(TOPIC_NAME), store.secret_ciphertext(TOKEN_NAME)
    if chosen is None or topic is None:
        raise SecretError("Notifications are off.")
    if box is None:
        raise SecretError("The saved topic can't be read: the server's secret is missing.")
    return open_(chosen.server, box.decrypt(topic), box.decrypt(token) if token else None)


def site_address(env=os.environ) -> str | None:
    """The app's own address for a message's link (`TRI_PLANNER_PUBLIC_URL`), or None: messages then have no link. A
    background job has no request to read it from, and a request's Host could be anything."""
    text = (env.get(PUBLIC_URL_ENV) or "").strip().rstrip("/")
    try:
        parts = urlsplit(text)
        ok = parts.scheme in ("http", "https") and parts.hostname and "@" not in parts.netloc
    except ValueError:
        return None
    return text if ok and not (parts.path or parts.query or parts.fragment) else None


def _link(path: str) -> str | None:
    site = site_address()
    return f"{site}{path}" if site else None


# The words


def _said(was: dict[str, Any] | None, is_: dict[str, Any] | None, today: date) -> tuple[str, str]:
    """What happened to a session, as a title ("Long ride moved") and a sentence."""
    if is_ is None:
        assert was is not None
        return f"{was['name']} dropped", f"{was['name']}, {_when(was, today)}, was dropped."
    name = is_["name"]
    if was is None:
        return f"{name} added", f"{name} was added, {_when(is_, today)}."
    moved = (was["day"], was["minute"]) != (is_["day"], is_["minute"])
    where = ""
    if was["indoor"] != is_["indoor"]:
        where = ", indoors" if is_["indoor"] else ", outdoors"
    if was.get("open_water", False) != is_.get("open_water", False):
        to = "to open water" if is_.get("open_water") else "to the pool"
        return f"{was['name']} moved {to}", f"{was['name']} moved {to}, {_when(is_, today)}."
    if was["name"] != name:
        to = f"moved to {_when(is_, today)}" if moved else _when(is_, today)
        title = f"{was['name']} made easy" if was["hard"] and not is_["hard"] else f"{was['name']} changed"
        return title, f"{was['name']} became {_article(name)}{' and ' if moved else ', '}{to}{where}."
    if moved:
        return f"{name} moved", f"{name} moved from {_when(was, today)} to {_when(is_, today)}{where}."
    if where:
        return f"{name} moved {where[2:]}", f"{name}, {_when(is_, today)}, moved {where[2:]}."
    if was["commute"] == is_["commute"]:
        return f"{name} changed", f"{name}, {_when(is_, today)}, changed."
    on = "on" if is_["commute"] else "off"
    return f"{name} changed", f"{name}, {_when(is_, today)}, is {on} your commute now."


@dataclass(frozen=True)
class _Told:
    session: tuple[date, str]
    title: str
    text: str
    why: str
    undo: bool


def _moves(store: Store, rows: Sequence[Notice], today: date, now: datetime) -> list[_Told]:
    """What the waiting re-plans changed, a session once, from where it first was to where it is. Left out: one that is
    somewhere else by now (the athlete moved or put it back), back where it was, done, or over."""
    merged: dict[tuple[date, str], dict[str, Any]] = {}
    for n in rows:
        for c in n.data.get("changes", []):
            key = (date.fromisoformat(c["week"]), c["session"])
            merged[key] = {**c, "was": merged[key]["was"] if key in merged else c["was"]}
    out = []
    for (monday, sid), c in merged.items():
        schedule = store.schedule(monday)
        if schedule is None or c["was"] == c["now"]:
            continue
        p = next((p for p in schedule.placements if p.session.id == sid), None)
        if (_place(monday, p) if p else None) != c["now"]:
            continue
        if p is not None and actuals_for(store, schedule, today).session(p).done:
            continue
        if not _ahead(store, monday, c["now"] or c["was"], now):
            continue
        title, text = _said(c["was"], c["now"], today)
        out.append((c["now"] or c["was"], _Told((monday, sid), title, text, c["why"], c["undo"])))
    return [told for place, told in sorted(out, key=lambda x: (x[0]["day"], x[0]["minute"]))]


UNDO = "Undo is on the Week page, under Changes the app made."
SEE = "The Week page has the whole week."


def plan_message(store: Store, rows: Sequence[Notice], today: date, now: datetime) -> Message | None:
    """Everything waiting about the plan in one message, or None when none of it matters any more."""
    low = None
    # Only the day it is about.
    if any(n.key == f"readiness:{today.isoformat()}" for n in rows):
        low = _readiness(store, today, now)
    moves = [m for m in _moves(store, rows, today, now) if low is None or m.session not in low[2]]
    if low is None and not moves:
        return None
    lines = [m.text for m in moves[:MOST_LINES]]
    whys = {m.why for m in moves}
    if len(whys) == 1:
        lines.append(moves[0].why)
    else:
        lines = [f"{m.text} {m.why}" for m in moves[:MOST_LINES]]
    if len(moves) > MOST_LINES:
        lines.append(f"And {len(moves) - MOST_LINES} more.")
    week = moves[0].session[0] if moves else monday_of(today)
    if low is not None:
        week = monday_of(today)
        lines = [" ".join([low[0], *low[1]]), *lines]
        title = "Low readiness today"
    else:
        title = moves[0].title if len(moves) == 1 else f"{len(moves)} changes to your plan"
    lines.append(UNDO if low is not None or any(m.undo for m in moves) else SEE)
    return Message(title, "\n".join(lines), _link(f"/week/{week.isoformat()}"))


# The sources


def check_sources(store: Store, jobs: Sequence[Job], today: date, now: datetime) -> None:
    """A source that keeps failing, one that works again after that was told, and a Garmin key about to expire."""
    known = [n for n in notices(store) if n.key.startswith("failing:") and n.state != "over"]
    for job in jobs:
        if not job.listed:
            continue
        run = store.job_run(job.name)
        told = [n for n in known if n.key.split(":", 2)[1] == job.name]
        if not job.on() or run is None or run.ok:
            for n in told:
                # Told, and it works again: one message says so. Disconnected: nothing more to say.
                if n.state in ("sending", "sent") and job.on() and run is not None:
                    _add(store, n.key.replace("failing:", "works:", 1), "sync", {"job": job.name}, now)
            _mark(store, told, "over")
        elif run.failing_since and run.failures >= FAILURES and now - run.failing_since >= FAILING_FOR:
            _add(store, f"failing:{job.name}:{run.failing_since.isoformat()}", "sync", {"job": job.name}, now)
    key = garmin.key_status(store, today)
    if key is not None and key.expiring and key.expires_on:
        _add(store, f"expires:{key.expires_on.isoformat()}", "sync", {}, now)


def sync_message(store: Store, rows: Sequence[Notice], today: date, now: datetime, tz: tzinfo) -> Message | None:
    """Everything waiting about the sources in one message, or None when none of it is so any more."""
    said: list[tuple[str, str]] = []
    for n in rows:
        what = n.key.split(":", 1)[0]
        if what == "expires":
            key = garmin.key_status(store, today)
            if key is None or not key.expiring or not key.expires_on or n.key != f"expires:{key.expires_on}":
                continue
            left = {0: "today", 1: "tomorrow"}.get(key.days_left or 0) or f"in {key.days_left} days"
            by = f"{key.expires_on:%B} {key.expires_on.day}"
            text = f"The Garmin key expires {left}, on {by}. Paste a new one before then to keep the sync going."
            said.append((f"The Garmin key expires {left}", text))
            continue
        name = n.data.get("job", "")
        run, label = store.job_run(name), JOB_LABELS.get(name, name)
        if run is None or run.ok != (what == "works"):
            continue
        if what == "works":
            said.append((f"{label}: works again", f"{label} works again."))
        elif run.failing_since is not None:
            text = f"{label} has failed since {when(run.failing_since, now, tz)}. Settings, Connections says why."
            said.append((f"{label}: keeps failing", text))
    if not said:
        return None
    title = said[0][0] if len(said) == 1 else "News about your connections"
    return Message(title, "\n".join(text for _, text in said), _link("/settings/connections"))


# Sending


def _remember(store: Store, now: datetime, error: str | None) -> None:
    store.set_state(LAST_STATE, json.dumps({"at": now.isoformat(), "error": error}))


def last_send(store: Store) -> tuple[datetime, str | None] | None:
    """When a message last went or failed to, and why it failed."""
    text = store.state(LAST_STATE)
    if not text:
        return None
    data = json.loads(text)
    return datetime.fromisoformat(data["at"]), data["error"]


def _hold(store: Store) -> tuple[datetime | None, int]:
    text = store.state(HOLD_STATE)
    data = json.loads(text) if text else {}
    return (datetime.fromisoformat(data["until"]) if data else None), data.get("failed", 0)


def flush(store: Store, box: Box, open_: Open, now: datetime) -> None:
    """Send what is waiting, unless it is quiet hours or a failed send holds it back."""
    chosen = prefs(store)
    if chosen is None:
        return
    # The app stopped in the middle of these: they may have arrived, so they aren't sent again.
    _mark(store, notices(store, "sending"), "sent")
    until, failed = _hold(store)
    zone = athlete_zone(store, now)
    local = now.astimezone(zone)
    if chosen.is_quiet(local.time()) or (until is not None and now < until):
        return
    today = local.date()
    waiting = notices(store, "waiting")
    _mark(store, [n for n in waiting if not chosen.wants(n.kind)], "gone")
    waiting = [n for n in waiting if chosen.wants(n.kind)]
    groups = (
        ([n for n in waiting if n.kind != "sync"], lambda rows: plan_message(store, rows, today, now)),
        ([n for n in waiting if n.kind == "sync"], lambda rows: sync_message(store, rows, today, now, zone)),
    )
    for rows, words in groups:
        if not rows:
            continue
        try:
            message = words(rows)
        except Exception as e:
            log.error("Wording a notification failed: %s", describe_failure(e))
            message = None
        if message is None:
            _mark(store, rows, "gone")
        elif not _deliver(store, box, open_, rows, message, now, failed):
            return


def _deliver(
    store: Store, box: Box, open_: Open, rows: Sequence[Notice], message: Message, now: datetime, failed: int
) -> bool:
    """Send one message for its rows. Whether to go on with the next."""
    _mark(store, rows, "sending")
    try:
        channel(store, box(), open_).send(message)
    except (NotSent, SecretError) as e:
        unsure = isinstance(e, NotSent) and e.unsure
        again = isinstance(e, SecretError) or e.again
        _mark(store, [n for n in rows if unsure], "sent")
        _mark(store, [n for n in rows if not unsure and again and n.tries + 1 < TRIES], "waiting", tried=True)
        _mark(store, [n for n in rows if not unsure and not (again and n.tries + 1 < TRIES)], "gone")
        wait = now + WAITS[min(failed, len(WAITS) - 1)]
        store.set_state(HOLD_STATE, json.dumps({"until": wait.isoformat(), "failed": failed + 1}))
        _remember(store, now, str(e))
        log.warning("A notification couldn't be sent")
        return False
    except Exception as e:
        log.error("Sending a notification failed: %s", describe_failure(e))
        _mark(store, rows, "gone")
        _remember(store, now, "It stopped on an error inside Tri Planner.")
        return False
    _mark(store, rows, "sent")
    store.set_state(HOLD_STATE, None)
    _remember(store, now, None)
    return True


def send_test(store: Store, box: Box, open_: Open, now: datetime) -> str | None:
    """Send a test at once, quiet hours or not. Why it failed, or None."""
    message = Message(
        "Test from Tri Planner", "Notifications work. This is how they arrive.", _link("/settings/connections")
    )
    error = None
    try:
        channel(store, box(), open_).send(message)
        store.set_state(HOLD_STATE, None)
    except (NotSent, SecretError) as e:
        error = str(e)
    _remember(store, now, error)
    return error


def job(store: Store, box: Box, open_: Open, now: Callable[[], datetime], jobs: Callable[[], Sequence[Job]]) -> Job:
    """Notice what the sources' records say, and send what is waiting."""

    def run() -> None:
        moment = now()
        chosen = prefs(store)
        if chosen is None:
            return
        today = moment.astimezone(athlete_zone(store, moment)).date()
        if chosen.sync:
            check_sources(store, jobs(), today, moment)
        flush(store, box, open_, moment)
        with store.db:
            old = (moment - timedelta(days=KEEP_DAYS)).isoformat()
            store.db.execute("delete from notices where state != 'waiting' and created_at < ?", (old,))

    return Job(JOB, run, every=EVERY, active=lambda: is_on(store), listed=False)
