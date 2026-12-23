"""Notifications: a message to the athlete's phone when the app moves a session, when readiness is low on a day with a
hard session, and when a source keeps failing or its key is about to expire. Off until the athlete turns them on
(Settings → Connections → Notifications).

**What is noticed.** `watching` wraps the re-plans the app makes on its own (after a sync, for the forecast, after the
athlete's calendar changed) and compares the next days before and after; what the athlete changes in the app is never
in one. `check_sources` reads the background jobs' records.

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
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel

from . import garmin
from .adaptation import low_reason
from .jobs import Job
from .logs import describe_failure
from .matching import actuals_for
from .plan import week_for
from .planner import ChangeKind, Rule, WeekEdits, first_minute
from .readiness import stored
from .scheduler import Placement, Schedule
from .secret_box import SecretBox, SecretError
from .service import _solving, athlete_zone, extend_break
from .sessions import monday_of
from .settings import format_clock
from .store import Store
from .sync_status import JOB_LABELS, when

log = logging.getLogger(__name__)

JOB = "notifications"
EVERY = timedelta(minutes=5)
TOPIC_NAME = "notify_topic"
TOKEN_NAME = "notify_token"
PREFS_STATE = "notify.settings"
LAST_STATE = "notify.last"
HOLD_STATE = "notify.hold"
PUBLIC_URL_ENV = "TRI_PLANNER_PUBLIC_URL"

AHEAD_DAYS = 7  # changes from today on, as many days as workouts are sent to the watch for
MOST_LINES = 5
# A source "keeps failing" after this long and this many failures in a row: an hour's hiccup or one bad run isn't news.
FAILING_FOR = timedelta(hours=6)
FAILURES = 2
# After a failed send everything waits this long, longer each time; a notice is given up after `TRIES`.
WAITS = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2))
TRIES = 4
KEEP_DAYS = 90

SCHEMA = """
create table if not exists notices (
    key text primary key,
    kind text not null,
    data text not null,
    created_at text not null,
    state text not null,
    tries integer not null default 0
);
"""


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


class Prefs(BaseModel):
    server: str
    moved: bool = True
    readiness: bool = True
    sync: bool = True
    quiet: bool = True
    quiet_from: time = time(22, 0)
    quiet_to: time = time(7, 0)

    def wants(self, kind: str) -> bool:
        return bool(getattr(self, kind))

    def is_quiet(self, at: time) -> bool:
        a, b = self.quiet_from, self.quiet_to
        if not self.quiet or a == b:
            return False
        return a <= at < b if a < b else at >= a or at < b


# (address, topic, token) -> how to send there. The app passes `notify_ntfy.Ntfy`.
Open = Callable[[str, str, str | None], Channel]
Box = Callable[[], SecretBox | None]


# On and off


def ensure_tables(store: Store) -> None:
    with store.db:
        store.db.executescript(SCHEMA)


def is_on(store: Store) -> bool:
    return store.saved_secret(TOPIC_NAME) is not None


def prefs(store: Store) -> Prefs | None:
    """What the athlete chose, or None while notifications are off."""
    text = store.state(PREFS_STATE)
    return Prefs.model_validate_json(text) if text and is_on(store) else None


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


# The rows


@dataclass(frozen=True)
class Notice:
    key: str
    kind: str
    data: dict[str, Any]
    state: str
    tries: int


def notices(store: Store, state: str | None = None) -> list[Notice]:
    rows = store.db.execute("select key, kind, data, state, tries from notices order by created_at, rowid").fetchall()
    return [Notice(r[0], r[1], json.loads(r[2]), r[3], r[4]) for r in rows if state in (None, r[3])]


def _add(store: Store, key: str, kind: str, data: dict[str, Any], now: datetime) -> bool:
    """Whether it is new: a key told before isn't told again."""
    if store.db.execute("select 1 from notices where key = ?", (key,)).fetchone():
        return False
    with store.db:
        store.db.execute(
            "insert into notices (key, kind, data, created_at, state) values (?, ?, ?, ?, 'waiting')",
            (key, kind, json.dumps(data), now.isoformat()),
        )
    return True


def _mark(store: Store, rows: Sequence[Notice], state: str, tried: bool = False) -> None:
    """``state``: waiting, sending, sent, gone (nothing to say any more, or given up) or over (a failure told, and its
    source works again). What was in it is kept only while it waits."""
    with store.db:
        for n in rows:
            data = json.dumps(n.data) if state in ("waiting", "sending") else "{}"
            store.db.execute(
                "update notices set state = ?, tries = tries + ?, data = ? where key = ?",
                (state, int(tried), data, n.key),
            )


# The plan: what a re-plan the app made on its own changed

SAID_WEATHER = "The forecast changed."
SAID_CALENDAR = "Your calendar changed."
SAID_READINESS = "Readiness is low."
SAID_HOURS = "That week's hours were lowered."
SAID_SYNC = "The week was planned again after a sync."


def _place(week_start: date, p: Placement) -> dict[str, Any]:
    return {
        "day": (week_start + timedelta(days=p.day)).isoformat(),
        "minute": first_minute(p),
        "indoor": p.indoor,
        "commute": bool(p.legs),
        "name": p.session.name,
        "hard": p.session.hard,
        # Only there: a re-plan noted before the app knew open water still reads the same.
        **({"open_water": True} if p.in_open_water else {}),
    }


@dataclass(frozen=True)
class _Week:
    schedule: Schedule
    edits: WeekEdits
    places: dict[str, dict[str, Any]]


def _weeks(store: Store, today: date) -> dict[date, _Week]:
    """The planned weeks the next days are in."""
    out = {}
    for monday in sorted({monday_of(today), monday_of(today + timedelta(days=AHEAD_DAYS - 1))}):
        schedule = store.schedule(monday)
        if schedule is not None and week_for(store.settings(), monday) is not None:
            places = {p.session.id: _place(monday, p) for p in schedule.placements}
            out[monday] = _Week(schedule, store.edits(monday), places)
    return out


@contextmanager
def watching(store: Store, today: date, now: datetime | None, cause: str) -> Iterator[None]:
    """Around a re-plan the app makes on its own: what it changes in the next days is told. ``cause`` is "sync",
    "weather" or "calendar". Does nothing while notifications are off."""
    chosen = prefs(store)
    if now is None or chosen is None or not (chosen.moved or chosen.readiness):
        yield
        return
    # No edit of the athlete's gets between the two looks at the week.
    with _solving:
        before = None
        try:
            # Days off the athlete asked for run on into a new week: that isn't news, so it comes first.
            extend_break(store, today, now)
            before = _weeks(store, today)
        except Exception as e:
            log.error("Looking at the weeks before a re-plan failed: %s", describe_failure(e))
        try:
            yield
        finally:
            if before is not None:
                try:
                    _record(store, chosen, before, today, now, cause)
                except Exception as e:
                    log.error("Noting what a re-plan changed failed: %s", describe_failure(e))


def _record(store: Store, chosen: Prefs, before: dict[date, _Week], today: date, now: datetime, cause: str) -> None:
    after = _weeks(store, today)
    if chosen.moved:
        changes = [
            {"week": monday.isoformat(), "session": sid, "was": was, "now": is_, "why": why, "undo": undo}
            for monday, week in after.items()
            if monday in before
            for sid, was, is_, why, undo in _changes(before[monday], week, cause)
            if any(x and 0 <= (date.fromisoformat(x["day"]) - today).days < AHEAD_DAYS for x in (was, is_))
        ]
        if changes:
            _add(store, f"moved:{now.isoformat()}:{cause}", "moved", {"changes": changes}, now)
    if chosen.readiness and cause == "sync" and _readiness(store, today, now) is not None:
        _add(store, f"readiness:{today.isoformat()}", "readiness", {}, now)


def _changes(before: _Week, after: _Week, cause: str) -> Iterator[tuple[str, dict | None, dict | None, str, bool]]:
    """Each session a re-plan changed: where it was and is, why, and whether the Week page has Undo for it."""
    placed = {p.session.id: p for p in after.schedule.placements}
    old = {c.key for c in before.edits.active()}
    new = [c for c in after.edits.active() if c.key not in old]
    rules = {c.session: c for c in new if c.session}
    for sid in [*before.places, *(s for s in after.places if s not in before.places)]:
        was, is_ = before.places.get(sid), after.places.get(sid)
        if was == is_:
            continue
        p, rule = placed.get(sid), rules.get(sid)
        if cause == "weather":
            # A swim the weather took out of open water has no Undo: the water stays shut.
            swam = was is not None and was.get("open_water")
            told = p is not None and p.weather_change is not None and not swam
            yield sid, was, is_, (p.weather_reason if p and p.weather_reason else SAID_WEATHER), told
        elif cause == "calendar":
            yield sid, was, is_, SAID_CALENDAR, False
        elif rule is not None and rule.rule is Rule.READINESS:
            yield sid, was, is_, SAID_READINESS, True
        elif rule is not None and rule.kind is ChangeKind.RETRY:
            yield sid, was, is_, rule.reason, is_ is not None
        elif any(c.kind is ChangeKind.HOURS for c in new):
            yield sid, was, is_, SAID_HOURS, False
        else:
            yield sid, was, is_, SAID_SYNC, False


# The words


def _clock(minute: int) -> str:
    return format_clock(time(minute // 60 % 24, minute % 60))


def _when(place: dict[str, Any], today: date) -> str:
    day = date.fromisoformat(place["day"])
    word = {0: "today", 1: "tomorrow"}.get((day - today).days) or f"{day:%A}"
    return f"{word} {_clock(place['minute'])}"


def _lower(name: str) -> str:
    return name[0].lower() + name[1:] if name[:1].isupper() and not name[1:2].isupper() else name


def _article(name: str) -> str:
    return f"{'an' if name[:1].lower() in 'aeiou' else 'a'} {_lower(name)}"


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


def _ahead(store: Store, week: date, place: dict[str, Any], now: datetime) -> bool:
    """Whether a place hasn't started yet, on the clock of its day (a trip's while there)."""
    day = date.fromisoformat(place["day"])
    zone = store.edits(week).zone_on(day.weekday(), store.settings().zone())
    return datetime.combine(day, time(place["minute"] // 60 % 24, place["minute"] % 60), zone) > now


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


def _readiness(store: Store, today: date, now: datetime) -> tuple[str, list[str], set[tuple[date, str]]] | None:
    """Low readiness on a day with a hard session still ahead: why, what the plan did about each, and which sessions
    those are. None when it isn't, or there is none (one the athlete put back with Undo is their call)."""
    monday = monday_of(today)
    schedule, settings = store.schedule(monday), store.settings()
    if schedule is None:
        return None
    t = settings.adaptation
    levels = {d: r.level for d, r in stored(store, today - timedelta(days=max(t.yellow_days, 1) - 1), today).items()}
    why = low_reason({d: level for d, level in levels.items() if level is not None}, today, t)
    if why is None:
        return None
    edits, actuals = store.edits(monday), actuals_for(store, schedule, today)
    placed = {p.session.id: p for p in schedule.placements}
    lines, sessions = [], set()
    for c in edits.changes:
        if c.rule is not Rule.READINESS or c.session is None or c.weekday != today.weekday() or c.start is None:
            continue
        sessions.add((monday, c.session))
        p = placed.get(c.session)
        minute = c.start.hour * 60 + c.start.minute
        if c.undone or not _ahead(store, monday, {"day": today.isoformat(), "minute": minute}, now):
            continue
        if p is not None and actuals.session(p).done:
            continue
        name = (c.was or "the hard session").split(" (")[0]
        name = name[:1].upper() + name[1:]
        if c.kind is ChangeKind.EASIER and p is not None:
            lines.append(f"{name} became {_article(p.session.name)}, {_when(_place(monday, p), today)}.")
        elif p is not None and p.day != c.weekday:
            lines.append(f"{name} is postponed to {_when(_place(monday, p), today)}.")
        elif p is None:
            lines.append(f"{name}, today {_clock(minute)}, is postponed: no later day this week fits it.")
    for p in schedule.placements:
        if (
            p.day == today.weekday()
            and p.session.endurance
            and p.session.hard
            and (monday, p.session.id) not in sessions
            and not actuals.session(p).done
            and _ahead(store, monday, _place(monday, p), now)
        ):
            lines.append(f"{p.session.name} is still planned, {_when(_place(monday, p), today)}.")
    return (why, lines, sessions) if lines else None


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
