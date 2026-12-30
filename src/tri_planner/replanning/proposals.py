"""A change shown before it is made: what an agent proposes (`web/agent_tools.py`), then applies.

`propose` makes the change on a copy of the database in memory, through the same functions the pages use, so every rule
holds and a refusal says why, and keeps the rows it would change. Nothing of it is stored. The copy (`_copy`) goes
without the recordings and the secrets, and is made one at a time: asking for several at once takes no more memory than
one. `apply` writes exactly those rows: the weeks are not solved a second time, so what is applied is what was shown.

- **Stale**: `apply` refuses once anything the change was worked out from is different (the settings, the plans, the
  athlete's edits, what was done, the calendars, the forecast, readiness and leg sets: `READ`), any row it would write
  is no longer as it was, the day is another, `LASTS` is over, or a session it moves would have started already.
- **The weeks left for later**: a change that reaches far re-plans its first weeks before it is shown; the rest follow
  in the background once it is applied (`service.replan_later`), as after a save in Settings.
- **One at a time each**: a proposal is applied once. They are kept in memory only (`Proposals`), so a restart forgets
  them, and the agent proposes again.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..core.settings import BreakKind
from ..core.wording import format_clock
from ..planning.plan import is_past
from ..planning.planner import opens_at
from ..planning.sessions import Sport, Week, monday_of
from ..planning.week_types import Placement, Schedule
from ..sources.weather import STATE_KEY as FORECAST
from ..storage.store import Store, _schedule_from_json
from ..training.load import recent_load
from . import asked, draft, service
from .adaptation import SPORT_NAMES

LASTS = timedelta(minutes=30)
MOST = 20

# The tables a change to the plan writes, and what names a row in each.
WRITTEN = {
    "settings": "id",
    "past_seasons": "race_date",
    "plans": "id",
    "week_edits": "week_start",
    "drafts": "week_start",
    "schedules": "week_start",
    "planner_details": "week_start",
    "state": "name",
}
# What a change is worked out from besides the rows it writes.
READ = (
    "select * from settings",
    "select * from plans order by id",
    "select * from week_edits order by week_start",
    "select * from session_logs order by monday, session_id",
    "select * from activity_links order by source, source_id",
    "select id, json from calendars order by id",
    "select * from calendar_events order by calendar, uid, occurrence",
    "select * from calendar_hidden order by calendar, uid, occurrence",
    "select source, source_id, sport, type_key, start, duration_s from activities order by source, source_id",
    f"select json_remove(value, '$.fetched_at') from state where name = '{FORECAST}'",
    "select day, level from readiness_days order by day",
    "select source, day, leg_sets from strength_days order by source, day",
)

# What the copy goes without: secrets, and what is read from recordings only to be shown.
NOT_COPIED = {"auth", "secrets", "import_tokens", "agent_tokens", "activity_laps", "aerobic_readings"}
# One proposal is worked out at a time, and few wait for it: each holds a thread the pages need too.
_working = threading.Lock()
_places = threading.BoundedSemaphore(4)

Row = tuple | None


class Stale(ValueError):
    """The proposal no longer stands: the plan changed since, or it is too old."""


@dataclass(frozen=True)
class Made:
    """What a change on the copy was: a line that says it, and its name in `asked`."""

    what: str
    name: str


@dataclass(frozen=True)
class Shown:
    """One week as it is and as it would be. ``before`` is None for a week not planned yet."""

    monday: date
    before: Schedule | None
    after: Schedule


@dataclass(frozen=True)
class Proposal:
    id: str
    made: Made
    at: datetime
    today: date
    weeks: list[Shown]
    basis: str
    rows: dict[tuple[str, object], tuple[Row, Row]] = field(repr=False)
    # The weeks re-planned in the background once it is applied.
    later: list[date] = field(default_factory=list)
    # The first time, on the athlete's clock, something it puts in a new place starts.
    first: datetime | None = None


# A change: made on the store it is given, with ``later`` for the weeks that can wait.
Change = Callable[[Store, Callable], Made]


def propose(store: Store, change: Change, today: date, now: datetime, until: date) -> Proposal:
    """Make ``change`` on a copy and say what it does. ValueError, in the change's own words, when it can't be made.
    Weeks before ``until`` that an earlier save has yet to re-plan are solved first: the comparison is with those."""
    left: set[date] = set()

    def later(_run: Callable, _store: Store, mondays: list[date], *_: object) -> None:
        left.update(mondays)

    if not _places.acquire(blocking=False):
        raise ValueError("Several changes are being worked out already. Try again in a moment.")
    try:
        with _working:
            return _worked_out(store, change, today, now, until, later, left)
    finally:
        _places.release()


def _worked_out(
    store: Store, change: Change, today: date, now: datetime, until: date, later: Callable, left: set[date]
) -> Proposal:
    with service._solving:
        try:
            service.finish_pending(store, until, today, now)
        except service.NotApplied as e:
            raise ValueError("The plan is being worked out again. Try in a minute.") from e
        _read_recordings(store, today)
        copy = _copy(store)
    return _on_copy(copy, change, today, now, later, left)


def _on_copy(copy: Store, change: Change, today: date, now: datetime, later: Callable, left: set[date]) -> Proposal:
    try:
        was, basis = _rows(copy), _basis(copy)
        try:
            made = change(copy, later)
        except service.NotApplied as e:
            raise ValueError("A week can't be planned that way, so nothing changed.") from e
        rows = {
            key: (was.get(key), row)
            for key, row in {**dict.fromkeys(was), **_rows(copy)}.items()
            if not _same(key[0], was.get(key), row)
        }
        weeks = _shown(rows)
        if not rows:
            raise ValueError("That changes nothing.")
        first = _first(weeks, _local(copy, now))
    finally:
        copy.db.connection.close()
    return Proposal(secrets.token_urlsafe(8), made, now, today, weeks, basis, rows, sorted(left), first)


def apply(store: Store, p: Proposal, today: date, now: datetime, later: Callable) -> None:
    """Store what ``p`` showed, all of it or, when it is `Stale`, nothing. ``later`` runs a callable in the
    background."""
    with service._solving:
        with store.db:
            if not timedelta(0) <= now - p.at <= LASTS or today != p.today:
                raise Stale("That proposal is too old. Propose it again to see the week as it is now.")
            is_now = _rows(store)
            if _basis(store) != p.basis or any(
                not _same(k[0], before, is_now.get(k)) for k, (before, _) in p.rows.items()
            ):
                raise Stale("The plan has changed since that was proposed. Propose it again.")
            if p.first is not None and p.first < _local(store, now):
                raise Stale("A session it moves would have started already. Propose it again.")
            for (table, key), (_, row) in p.rows.items():
                store.db.execute(f"delete from {table} where {WRITTEN[table]} = ?", (key,))
                if row is not None:
                    if table == "schedules":  # solved as of now: what follows a new week (the watch) looks at when
                        row = (*row[:2], datetime.now().isoformat())
                    store.db.execute(f"insert into {table} values ({', '.join('?' * len(row))})", row)
            asked.mark(store, p.made.name)
        if p.later:
            service.replan_later(store, p.later, [w.monday for w in p.weeks], today, now, later)


class Proposals:
    """The proposals not applied yet, in this process's memory: the last `MOST`, while they last."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: dict[str, Proposal] = {}

    def add(self, p: Proposal) -> None:
        with self._lock:
            self._kept = {k: v for k, v in self._kept.items() if p.at - v.at <= LASTS}
            self._kept[p.id] = p
            for old in list(self._kept)[:-MOST]:
                del self._kept[old]

    def take(self, id_: str) -> Proposal:
        """The proposal, which is gone from here on: applied once, or refused as stale and proposed again."""
        with self._lock:
            found = self._kept.pop(id_, None)
        if found is None:
            raise Stale("No such proposal: it was applied already, or it is too old. Propose it again.")
        return found


# The changes


def move(store: Store, session: str, day: date, at: str | None, today: date, now: datetime) -> Made:
    """Move a session to ``day`` of its week, at a quarter hour of the athlete's own ("17:30") or, without one, where
    it fits first: a draft of one move, applied (`draft.py`)."""
    week = _open_week(store, monday_of(day), today)
    if store.draft(week.start) is not None:
        raise ValueError("The athlete has a draft open for that week. It has to be applied or discarded first.")
    schedule = store.schedule(week.start)
    was = next((p for p in schedule.placements if p.session.id == session), None) if schedule else None
    if was is None:
        raise ValueError(f"That week has no session {session!r}. Read the week for its sessions' ids.")
    local = now.astimezone(service.athlete_zone(store, now))
    opens, key = opens_at(week, today, local), draft.session_key(was)
    if day < today:
        raise ValueError("That day is over.")
    _, targets = draft.target_list(store, week, today, key, opens, now)
    targets = [t for t in targets if t.day == day.weekday()]
    start = _clock(at) if at else None
    if start is not None:
        targets = [t for t in targets if any(c.start == start for c in t.times)]
    if not targets:
        raise ValueError(f"{f'{day:%A}'} has no training window {'at ' + at if at else 'to put it in'}.")
    target = next((t for t in targets if t.ok), None)
    if target is None:
        raise ValueError(f"It can't go there: {targets[0].long_reason or targets[0].reason}.")
    draft.move(store, week, today, key, target.day, target.window.name, target.slots[0].position, opens, now, start)
    found = store.draft(week.start)
    if found is None:
        raise ValueError("It is there already.")
    moved, planned, _ = found
    if session in planned.not_kept:
        raise ValueError(f"It can't be kept there: {planned.not_kept[session]}")
    draft.apply(store, week, today, now, moved.id)
    p = next(p for p in store.schedule(week.start).placements if p.session.id == session)
    return Made(f"{p.session.name} moved to {_when(week.start, p)}", moved.id)


def priority(
    store: Store, sport: Sport, weeks: int, start: date | None, today: date, now: datetime, later: Callable
) -> Made:
    """Give a sport priority for a few weeks (`service.set_priority`)."""
    p = service.set_priority(store, sport, weeks, today, start, now, later=later)
    last = p.until - timedelta(days=1)
    return Made(f"{SPORT_NAMES[sport]} has priority until {last:%B} {last.day}", f"priority-{p.start.isoformat()}")


def days_off(
    store: Store, kind: BreakKind, start: date, sports: list[str], today: date, now: datetime, later: Callable
) -> Made:
    """Take training off from ``start`` until the athlete says they are back (`service.start_break`)."""
    b = service.start_break(store, kind, start, sports, today, now, later=later)
    return Made(f"Days off, {kind.value}, from {b.start:%B} {b.start.day}", b.id)


def _open_week(store: Store, monday: date, today: date) -> Week:
    week = service.week_at(store, monday)
    if week is None:
        raise ValueError("That day isn't in the plan.")
    if is_past(week, today):
        raise ValueError("That week is over.")
    return week


def _clock(text: str):
    try:
        return datetime.strptime(text, "%H:%M").time()
    except ValueError:
        raise ValueError("Give the time as hours and minutes, such as 17:30.") from None


def _when(monday: date, p: Placement) -> str:
    return f"{monday + timedelta(days=p.day):%A} {format_clock(p.start)}"


# The rows


def _read_recordings(store: Store, today: date) -> None:
    """Keep what the recent recordings say of the training load, for the budget several plans share: the copy goes
    without the recordings themselves."""
    if len(store.plans()) > 1:  # one that has ended still shares its last weeks
        for week in range(-4, 2):  # days off can start four weeks back
            recent_load(store, store.settings(), monday_of(today) + timedelta(weeks=week), today)


def _copy(store: Store) -> Store:
    """The database in memory, but for `NOT_COPIED` and the recordings' files."""
    copy = Store(":memory:")
    with store.db.lock:
        tables = store.db.execute(
            "select name, sql from sqlite_master where type = 'table' and name not like 'sqlite_%'"
        ).fetchall()
        for table, sql in tables:
            if table in NOT_COPIED:
                continue
            if not copy.db.execute("select 1 from sqlite_master where name = ?", (table,)).fetchall():
                copy.db.execute(sql)
            columns = [r[1] for r in store.db.execute(f"pragma table_info({table})")]
            wanted = ", ".join("null" if (table, c) == ("activities", "fit") else c for c in columns)
            rows = [tuple(r) for r in store.db.execute(f"select {wanted} from {table}").fetchall()]
            copy.db.execute(f"delete from {table}")
            into = f"insert into {table} ({', '.join(columns)}) values ({', '.join('?' * len(columns))})"
            copy.db.executemany(into, rows)
    copy.db.commit()
    return copy


def _rows(store: Store) -> dict[tuple[str, object], tuple]:
    out: dict[tuple[str, object], tuple] = {}
    for table, name in WRITTEN.items():
        columns = [r[1] for r in store.db.execute(f"pragma table_info({table})")]
        at = columns.index(name)
        for row in store.db.execute(f"select {', '.join(columns)} from {table}").fetchall():
            out[(table, row[at])] = tuple(row)
    return out


def _same(table: str, a: Row, b: Row) -> bool:
    """A week solved again to the same is no change: only when it was solved differs."""
    if table == "schedules" and a is not None and b is not None:
        return a[:2] == b[:2]
    return a == b


def _basis(store: Store) -> str:
    h = hashlib.sha256()
    for sql in READ:
        h.update(repr([tuple(r) for r in store.db.execute(sql).fetchall()]).encode())
    return h.hexdigest()


def _shown(rows: dict[tuple[str, object], tuple[Row, Row]]) -> list[Shown]:
    out = []
    for (table, key), (before, after) in rows.items():
        if table == "schedules" and after is not None:
            was = _schedule_from_json(before[1]) if before is not None else None
            out.append(Shown(date.fromisoformat(str(key)), was, _schedule_from_json(after[1])))
    return sorted(out, key=lambda w: w.monday)


def _local(store: Store, now: datetime) -> datetime:
    """``now`` on the athlete's clock, naive as the weeks' times are."""
    return now.astimezone(service.athlete_zone(store, now)).replace(tzinfo=None)


def _first(weeks: list[Shown], now: datetime) -> datetime | None:
    """When the first thing still ahead starts that wasn't there before."""
    starts: list[datetime] = []
    for w in weeks:
        was = {(p.session.id, p.day, p.start) for p in w.before.placements} if w.before else set()
        fixed = {(f.day, f.start, f.label) for f in w.before.fixed} if w.before else set()
        new = [(p.day, p.start) for p in w.after.placements if (p.session.id, p.day, p.start) not in was]
        new += [(f.day, f.start) for f in w.after.fixed if (f.day, f.start, f.label) not in fixed]
        starts += [datetime.combine(w.monday + timedelta(days=day), start) for day, start in new]
    return min((s for s in starts if s >= now), default=None)
