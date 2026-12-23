"""What the athlete is told about, noted as it happens: a session the app moved on its own, and low readiness on a day
with a hard session. `notifications.py` words what waits here and sends it.

`watching` wraps the re-plans the app makes on its own (after a sync, for the forecast, after the athlete's calendar
changed) and compares the next days before and after; what the athlete changes in the app is never in one. Each thing
noticed is a row in the ``notices`` table with a key, so it is told once, also after a restart. Nothing is noted while
notifications are off, and nothing here raises into a sync or a re-plan.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from pydantic import BaseModel

from ..core.logs import describe_failure
from ..core.wording import format_clock
from ..planning.plan import week_for
from ..planning.planner import ChangeKind, Rule, WeekEdits, first_minute
from ..planning.sessions import monday_of
from ..planning.week_types import Placement, Schedule
from ..storage.store import Store
from ..training.matching import actuals_for
from ..training.readiness import stored
from .adaptation import low_reason
from .service import _solving, extend_break

log = logging.getLogger(__name__)

TOPIC_NAME = "notify_topic"


PREFS_STATE = "notify.settings"


AHEAD_DAYS = 7  # changes from today on, as many days as workouts are sent to the watch for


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


def ensure_tables(store: Store) -> None:
    with store.db:
        store.db.executescript(SCHEMA)


def is_on(store: Store) -> bool:
    return store.saved_secret(TOPIC_NAME) is not None


def prefs(store: Store) -> Prefs | None:
    """What the athlete chose, or None while notifications are off."""
    text = store.state(PREFS_STATE)
    return Prefs.model_validate_json(text) if text and is_on(store) else None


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


def _ahead(store: Store, week: date, place: dict[str, Any], now: datetime) -> bool:
    """Whether a place hasn't started yet, on the clock of its day (a trip's while there)."""
    day = date.fromisoformat(place["day"])
    zone = store.edits(week).zone_on(day.weekday(), store.settings().zone())
    return datetime.combine(day, time(place["minute"] // 60 % 24, place["minute"] % 60), zone) > now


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
