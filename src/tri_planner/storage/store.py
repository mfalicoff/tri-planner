"""SQLite storage: settings, per-week edits, solved weeks, background job runs, the password hash, encrypted
secrets and synced data (activities, daily health and what training load reads from FIT files).

The athlete's plans are a list (`plans`, `planning/plans.py`): the stored settings always hold the primary plan's own
fields, and saving either keeps the two the same, in one transaction (`save_settings`, `save_plans`,
`restore_plans`, `LockedConnection`). An ended plan never changes and no save starts a plan. An instance from before
plans existed gets its race as its first plan when opened (`_migrate_plans`): nothing else of it changes; and what
a release from before plans wrote to the settings since (a downgrade and back) reaches the plan then
(`_reconcile_plans`). `session_settings` gives each session's own plan's settings, for its targets.

It also holds the sessions logged by hand (`activity.SessionLog`), finished seasons (`past_seasons`) and each
activity's own clock (`Activity.utc_offset_min`, `Activity.local_start`), so a change of Settings' time zone moves no
finished activity.

Older databases are brought up to date once, when opened: settings, week edits and solved weeks saved with slots move
to training windows, and of the keeps saved before #175 only the athlete's own stay (`_clean_keeps`,
`WeekEdits.placed_by_athlete`; `service.replan_cleaned` re-plans the weeks that changed).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path

from ..core.settings import Settings, SlotName, TimeRange, legacy_slot_times
from ..planning import calendars, plans
from ..planning.activity import PLANNED_EFFORT, Activity, SessionLog, distinct, offset_minutes
from ..planning.calendar_event import Occurrence as CalendarEvent
from ..planning.calendars import CalendarSource, Hide, SourceStatus
from ..planning.planner import Draft, Raced, WeekEdits
from ..planning.sessions import FIRST_PLAN, Intensity, Session, Sport, without_no_day
from ..planning.week_types import LEGACY_WINDOW_NAMES, DayBefore, FixedEvent, Placement, Schedule

SCHEMA = """
create table if not exists settings (id integer primary key check (id = 1), json text not null);
create table if not exists past_seasons (race_date text primary key, json text not null);
-- The athlete's plans (`plans.Plan`), in the order they were made; the settings hold the primary plan's own fields.
create table if not exists plans (id text primary key, position integer not null, json text not null);
create table if not exists week_edits (week_start text primary key, json text not null);
create table if not exists drafts (
    week_start text primary key,
    json text not null,
    schedule text,
    basis text
);
create table if not exists schedules (
    week_start text primary key,
    json text not null,
    solved_at text not null
);
-- Each solved week's planner details (`planner_details.py`), with "Show planner details" on: saved with the week.
create table if not exists planner_details (week_start text primary key, json text not null);
create table if not exists jobs (
    name text primary key,
    started_at text not null,
    finished_at text not null,
    ok integer not null,
    error text
);
create table if not exists auth (id integer primary key check (id = 1), password_hash text not null);
create table if not exists secrets (
    name text primary key,
    ciphertext text not null,
    last4 text not null,
    expires_on text,
    saved_at text not null
);
create table if not exists state (name text primary key, value text not null);
create table if not exists activities (
    source text not null,
    source_id text not null,
    sport text not null,
    type_key text not null,
    name text,
    start text not null,
    duration_s real not null,
    distance_m real,
    avg_hr real,
    max_hr real,
    avg_power real,
    max_power real,
    calories real,
    fit blob,
    synced_at text not null,
    primary key (source, source_id)
);
create index if not exists activities_start on activities (start);
create table if not exists session_logs (
    monday text not null,
    session_id text not null,
    sport text not null,
    name text not null,
    start text not null,
    status text not null,
    minutes integer not null,
    effort integer,
    logged_at text not null,
    primary key (monday, session_id)
);
-- Activities the athlete linked to a planned session by hand (`matching.match_week` honours them first): one session
-- per activity, and an activity's links go with it.
create table if not exists activity_links (
    source text not null,
    source_id text not null,
    monday text not null,
    session_id text not null,
    linked_at text not null,
    primary key (source, source_id)
);
create index if not exists activity_links_session on activity_links (monday, session_id);
create trigger if not exists activity_links_gone after delete on activities begin
    delete from activity_links where source = old.source and source_id = old.source_id;
end;
-- How a synced activity felt: the athlete's effort out of 10 and a short note (`feel.py`). Kept by activity, so it
-- stays through syncs and re-plans, moves with the activity when it is linked to another session, and goes with it.
create table if not exists activity_feels (
    source text not null,
    source_id text not null,
    effort integer,
    note text,
    saved_at text not null,
    primary key (source, source_id)
);
create trigger if not exists activity_feels_gone after delete on activities begin
    delete from activity_feels where source = old.source and source_id = old.source_id;
end;
-- The weather of the hours each outdoor activity was done in (`session_weather.py`): kept once, gone with its activity.
create table if not exists activity_weather (
    source text not null,
    source_id text not null,
    json text not null,
    primary key (source, source_id)
);
create trigger if not exists activity_weather_gone after delete on activities begin
    delete from activity_weather where source = old.source and source_id = old.source_id;
end;
-- The athlete's own calendars (`calendars.py`): each one and what its events mean (its link is in secrets), the events
-- read from it, only their times, title and busy or free, and the ones the athlete hid.
create table if not exists calendars (id text primary key, json text not null, status text);
create table if not exists calendar_events (
    calendar text not null,
    uid text not null,
    occurrence text not null,
    start text not null,
    end text not null,
    title text not null,
    all_day integer not null,
    free integer not null,
    repeats integer not null,
    primary key (calendar, uid, occurrence)
);
create index if not exists calendar_events_start on calendar_events (start);
create table if not exists calendar_hidden (
    calendar text not null,
    uid text not null,
    occurrence text not null,
    title text not null,
    start text not null,
    hidden_at text not null,
    primary key (calendar, uid, occurrence)
);
-- The laps of each swim's, ride's and run's recording (`workout_stats.read_laps_job`): read once, again when the file
-- changes, and gone with its activity.
create table if not exists activity_laps (
    source text not null,
    source_id text not null,
    json text not null,
    primary key (source, source_id)
);
create trigger if not exists activity_laps_gone after delete on activities begin
    delete from activity_laps where source = old.source and source_id = old.source_id;
end;
-- What aerobic efficiency, heart rate drift and the time at each effort read from each swim's, ride's and run's FIT
-- file (`aerobic.py`): read again when the reading's version or the file changes, gone with its activity.
create table if not exists aerobic_readings (
    source text not null,
    source_id text not null,
    version integer not null,
    json text not null,
    primary key (source, source_id)
);
create trigger if not exists aerobic_readings_gone after delete on activities begin
    delete from aerobic_readings where source = old.source and source_id = old.source_id;
end;
create table if not exists health_days (
    source text not null,
    day text not null,
    hrv_ms real,
    sleep_seconds integer,
    sleep_score integer,
    resting_hr integer,
    body_battery_high integer,
    body_battery_low integer,
    stress_avg integer,
    steps integer,
    spo2_avg real,
    vo2max_run real,
    vo2max_bike real,
    sleep_deep_seconds integer,
    sleep_light_seconds integer,
    sleep_rem_seconds integer,
    sleep_awake_seconds integer,
    primary key (source, day)
);
create table if not exists readiness_days (
    day text primary key,
    level text,
    json text not null
);
create table if not exists fit_summaries (
    source text not null,
    source_id text not null,
    json text not null,
    primary key (source, source_id)
);
"""

# Columns added after a table was first created: (table, column, definition).
MIGRATIONS = [
    ("jobs", "last_ok_at", "text"),
    ("jobs", "failing_since", "text"),
    ("jobs", "failures", "integer not null default 0"),
    ("health_days", "stress_avg", "integer"),
    ("health_days", "steps", "integer"),
    ("health_days", "spo2_avg", "real"),
    ("health_days", "vo2max_run", "real"),
    ("health_days", "vo2max_bike", "real"),
    ("health_days", "sleep_deep_seconds", "integer"),
    ("health_days", "sleep_light_seconds", "integer"),
    ("health_days", "sleep_rem_seconds", "integer"),
    ("health_days", "sleep_awake_seconds", "integer"),
    ("activities", "utc_offset_min", "integer"),
    ("session_logs", "note", "text"),
    ("session_logs", "effort_picked", "integer"),
]

HEALTH_FIELDS = (
    "hrv_ms",
    "sleep_seconds",
    "sleep_score",
    "resting_hr",
    "body_battery_high",
    "body_battery_low",
    "stress_avg",
    "steps",
    "spo2_avg",
    "vo2max_run",
    "vo2max_bike",
    "sleep_deep_seconds",
    "sleep_light_seconds",
    "sleep_rem_seconds",
    "sleep_awake_seconds",
)


@dataclass(frozen=True)
class JobRun:
    """A background job's last run. Times are timezone-aware."""

    name: str
    started_at: datetime
    finished_at: datetime
    ok: bool
    error: str | None
    # Kept across runs by the store: the start of the last good run, the start of the first failure in the
    # current run of failures, and how many runs in a row have failed.
    last_ok_at: datetime | None = None
    failing_since: datetime | None = None
    failures: int = 0

    def as_dict(self) -> dict:
        return {
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "result": "ok" if self.ok else "failed",
            "error": self.error,
        }


@dataclass(frozen=True)
class SavedSecret:
    """What may be shown about a saved secret: never the secret itself."""

    name: str
    last4: str
    expires_on: date | None
    saved_at: datetime


@dataclass(frozen=True)
class Feel:
    """How a done session felt: the athlete's effort out of 10 and a short private note, either of them optional.
    ``watch`` is the effort they gave on the watch, which is ``effort`` too until they type another (`feel.feels`);
    ``planned``: the effort is the plan's, from a log where they picked none."""

    effort: int | None = None
    note: str | None = None
    watch: int | None = None
    planned: bool = False

    @property
    def from_watch(self) -> bool:
        return self.watch is not None and self.effort == self.watch

    def __bool__(self) -> bool:
        return self.effort is not None or bool(self.note)


@dataclass(frozen=True)
class HealthDay:
    """One day of recovery data from one source. Fields a source didn't send are None."""

    source: str
    day: date
    hrv_ms: float | None = None
    sleep_seconds: int | None = None
    sleep_score: int | None = None
    resting_hr: int | None = None
    body_battery_high: int | None = None
    body_battery_low: int | None = None
    # Garmin's average stress (0-100) and steps for the day, the overnight SpO2 average (%), VO2 max per sport
    # (Garmin's estimate, ml/kg/min) and the night's sleep stages.
    stress_avg: int | None = None
    steps: int | None = None
    spo2_avg: float | None = None
    vo2max_run: float | None = None
    vo2max_bike: float | None = None
    sleep_deep_seconds: int | None = None
    sleep_light_seconds: int | None = None
    sleep_rem_seconds: int | None = None
    sleep_awake_seconds: int | None = None


class Rows:
    """A statement's rows, read while the connection was locked: a cursor read later could see another thread's."""

    def __init__(self, rows: list[tuple], description: tuple | None) -> None:
        self._rows = rows
        self.description = description

    def fetchone(self) -> tuple | None:
        return self._rows.pop(0) if self._rows else None

    def fetchall(self) -> list[tuple]:
        rows, self._rows = self._rows, []
        return rows

    def __iter__(self) -> Iterator[tuple]:
        return iter(self.fetchall())


class LockedConnection:
    """One SQLite connection shared by every thread, used by one thread at a time.

    Background jobs run in a worker thread while pages run in FastAPI's thread pool, so the store is used from
    several threads at once. Every statement holds one re-entrant lock until its rows are read, and ``with db:``
    holds it for the whole transaction, so another thread's statements never land inside it. One connection keeps
    ``:memory:`` stores, ``backup`` and the existing transactions working unchanged; the app is single-user, so
    waiting on the lock costs nothing that matters. A ``with db:`` inside another is part of the outer one's
    transaction: one commit when the outermost ends, or one rollback when it fails, so an operation made of several
    writes (the plans and the settings they go with) is stored whole or not at all.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.lock = threading.RLock()
        # How many ``with`` blocks the thread holding the lock is inside: only the outermost commits or rolls back.
        self.depth = 0

    def execute(self, sql: str, parameters: Iterable = ()) -> Rows:
        with self.lock:
            cursor = self.connection.execute(sql, parameters)
            return Rows(cursor.fetchall(), cursor.description)

    def executemany(self, sql: str, parameters: Iterable[Iterable]) -> None:
        with self.lock:
            self.connection.executemany(sql, parameters)

    def executescript(self, script: str) -> None:
        with self.lock:
            self.connection.executescript(script)

    def commit(self) -> None:
        with self.lock:
            self.connection.commit()

    def iterdump(self) -> Iterator[str]:
        with self.lock:
            return iter(list(self.connection.iterdump()))

    def backup(self, target: sqlite3.Connection) -> None:
        with self.lock:
            self.connection.backup(target)

    def close(self) -> None:
        with self.lock:
            self.connection.close()

    def __enter__(self) -> LockedConnection:
        self.lock.acquire()
        try:
            if self.depth == 0:
                self.connection.__enter__()
        except BaseException:
            self.lock.release()
            raise
        self.depth += 1
        return self

    def __exit__(self, *exc) -> bool:
        try:
            self.depth -= 1
            if self.depth:
                return False  # the block around this one ends the transaction
            return bool(self.connection.__exit__(*exc))
        finally:
            self.lock.release()


# The one-time clean-up of keeps saved before #175 (`Store._clean_keeps`): done, and the weeks still to re-plan.
KEEPS_CLEANED_ONCE = "keeps_cleaned"
KEEPS_CLEANED = "keeps_cleaned_weeks"
# The plan the stored settings hold the fields of while no plan is active (`Store.settings_plan`).
SETTINGS_PLAN = "settings_plan"


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = LockedConnection(sqlite3.connect(self.path, check_same_thread=False))
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        with self.db:
            for table, column, definition in MIGRATIONS:
                columns = {row[1] for row in self.db.execute(f"pragma table_info({table})")}
                if column not in columns:
                    self.db.execute(f"alter table {table} add column {column} {definition}")
            # The laps kept as one named value before `activity_laps`.
            self.db.execute("delete from state where name = 'pace_laps'")
        self._migrate_windows()
        self._fill_offsets()
        self._clean_keeps()
        self._fill_picked()
        self._migrate_plans()

    def _migrate_plans(self) -> None:
        """An instance from before plans were stored: its race, as its settings hold it, becomes its first plan, the
        primary one. The settings, the weeks and everything else stay exactly as they were."""
        if not self.has_settings():
            return
        if self.db.execute("select 1 from plans limit 1").fetchone() is None:
            self._write_plans([plans.from_settings(plans.FIRST_PLAN, self.settings())])
            return
        self._reconcile_plans()

    def _reconcile_plans(self) -> None:
        """A release from before plans were stored writes only the settings (a downgrade, a change made there, and
        back): the plan the settings hold the fields of takes them as they are now. An ended plan never changes, so
        the settings take its fields back instead. With the two the same, as every save here leaves them, nothing
        is written."""
        found, settings = self.plans(), self.settings()
        mine = self.settings_plan(found)
        if mine is None or (now := plans.with_settings(mine, settings)) == mine:
            return
        with self.db:
            if mine.status is plans.Status.ENDED:
                self._write_settings(plans.settings_of(mine, settings))
            else:
                self._write_plans([now if p.id == now.id else p for p in found])

    def _fill_picked(self) -> None:
        """Logs saved before they kept whether the athlete picked the effort: one equal to its session's planned effort
        wasn't picked, as far as can be told. Any other was, and so is one whose session left its week."""
        rows = self.db.execute(
            "select l.monday, l.session_id, l.effort, (select json_extract(p.value, '$.session.intensity') "
            "from schedules s, json_each(s.json, '$.placements') p where s.week_start = l.monday "
            "and json_extract(p.value, '$.session.id') = l.session_id) from session_logs l "
            "where l.effort_picked is null"
        ).fetchall()
        with self.db:
            self.db.executemany(
                "update session_logs set effort_picked = ? where monday = ? and session_id = ?",
                [(effort != PLANNED_EFFORT.get(intensity, 0), monday, sid) for monday, sid, effort, intensity in rows],
            )

    def _clean_keeps(self) -> None:
        """Keeps saved before #175, when an Undo of a draft kept every session it had moved, come off once: only the
        athlete's own stay (`WeekEdits.clean_keeps`, MAZ-474). The weeks it changed are re-planned when next shown
        (`service.ensure_solved`), from `KEEPS_CLEANED`."""
        if self.state(KEEPS_CLEANED_ONCE) is not None:
            return
        changed = []
        for week_start, text in self.db.execute("select week_start, json from week_edits").fetchall():
            edits = WeekEdits.model_validate_json(text)
            if edits.clean_keeps():
                self.save_edits(date.fromisoformat(week_start), edits)
                changed.append(week_start)
        if changed:
            self.set_state(KEEPS_CLEANED, json.dumps(changed))
        self.set_state(KEEPS_CLEANED_ONCE, "1")

    def keeps_cleaned(self) -> list[date]:
        """The weeks whose old keeps came off and that weren't re-planned since (`_clean_keeps`)."""
        raw = self.state(KEEPS_CLEANED)
        return [date.fromisoformat(d) for d in json.loads(raw)] if raw else []

    def _fill_offsets(self) -> None:
        """Activities saved before each kept its own clock get Settings' zone of now, once: from then on, changing
        the time zone in Settings doesn't move them to another day."""
        rows = self.db.execute("select source, source_id, start from activities where utc_offset_min is null")
        rows = rows.fetchall()
        if not rows:
            return
        tz = self.settings().zone()
        with self.db:
            self.db.executemany(
                "update activities set utc_offset_min = ? where source = ? and source_id = ?",
                [(offset_minutes(datetime.fromisoformat(start), tz), source, sid) for source, sid, start in rows],
            )

    def _migrate_windows(self) -> None:
        """Settings, week edits and solved weeks saved with three fixed slots move to training windows, once.

        Each slot becomes a window named after it (`settings.routine_from_slots`); what was in a slot moves to that
        window at the slot's start time, with the slot times the athlete had.
        """
        row = self.db.execute("select json from settings where id = 1").fetchone()
        if row is None:
            return
        raw = json.loads(row[0])
        if "slots" not in raw and "slot_times" not in raw:
            return
        times = legacy_slot_times(raw.get("slot_times"))
        settings = Settings.model_validate(raw)
        with self.db:
            for week_start, text in self.db.execute("select week_start, json from week_edits").fetchall():
                data = _edits_from_slots(json.loads(text), times)
                self.db.execute("update week_edits set json = ? where week_start = ?", (json.dumps(data), week_start))
            for week_start, text in self.db.execute("select week_start, json from schedules").fetchall():
                data = _schedule_from_slots(json.loads(text), times)
                self.db.execute("update schedules set json = ? where week_start = ?", (json.dumps(data), week_start))
            self.db.execute("update settings set json = ? where id = 1", (settings.model_dump_json(),))

    def close(self) -> None:
        self.db.close()

    # Settings

    def settings(self) -> Settings:
        row = self.db.execute("select json from settings where id = 1").fetchone()
        return Settings.model_validate_json(row[0]) if row else Settings()

    def save_settings(self, settings: Settings) -> None:
        """Store the settings, and the plan they hold the fields of with them (`settings_plan`): the first plan, when
        there is none yet. An ended plan never changes, and a save never starts a plan: while the settings hold an
        ended plan's fields, only the athlete's part of ``settings`` is stored and the plan's fields stay its own
        (the next plan is started by `plan_changes.start_plan`). One transaction."""
        with self.db:
            found = self.plans()
            current = self.settings_plan(found)
            if current is not None and current.status is plans.Status.ENDED:
                self._write_settings(plans.settings_of(current, settings))
                return
            self._write_settings(settings)
            if not found:
                self._write_plans([plans.from_settings(plans.FIRST_PLAN, settings)])
            elif current is not None and (now := plans.with_settings(current, settings)) != current:
                self._write_plans([now if p.id == now.id else p for p in found])

    def _write_settings(self, settings: Settings) -> None:
        self.db.execute(
            "insert into settings (id, json) values (1, ?) on conflict(id) do update set json = excluded.json",
            (settings.model_dump_json(exclude={"hours_left"}),),  # worked out from the plans, never stored
        )

    # The athlete's plans (`planning/plans.py`)

    def plans(self) -> list[plans.Plan]:
        """Every plan, in the order they were made."""
        rows = self.db.execute("select json from plans order by position").fetchall()
        return [plans.Plan.model_validate_json(r[0]) for r in rows]

    def settings_plan(self, found: list[plans.Plan] | None = None) -> plans.Plan | None:
        """The plan whose own fields the stored settings hold: the primary plan, or with no plan active the one that
        was last."""
        found = self.plans() if found is None else found
        if (primary := plans.primary_of(found)) is not None:
            return primary
        last = self.state(SETTINGS_PLAN)
        return next((p for p in found if p.id == last), found[-1] if found else None)

    def save_plans(self, found: list[plans.Plan]) -> None:
        """Store the plans as given (`plans.settle` and the other rules made them). When another plan is the primary
        now, the settings take its own fields in place of the last one's, which that plan keeps. The own fields of
        the plan the settings hold are the settings': they change with `save_settings`, never here. One
        transaction: the plans and the settings change together or not at all."""
        with self.db:
            before = self.settings_plan()
            if before is not None and before.status is not plans.Status.ENDED:
                found = [plans.with_settings(p, self.settings()) if p.id == before.id else p for p in found]
            self._write_plans(found)
            now = self.settings_plan(found)
            if now is None:
                return
            self.set_state(SETTINGS_PLAN, now.id)
            if before is None or before.id != now.id:
                self._write_settings(plans.settings_of(now, self.settings()))

    def restore_plans(self, found: list[plans.Plan], settings: Settings | None, mine: str | None) -> None:
        """The plans, the settings and the plan the settings hold exactly as they were (a change undone,
        `service.change_plans`, `service.save_and_replan`); ``settings`` None: none were stored. One transaction."""
        with self.db:
            self._write_plans(found)
            if settings is None:
                self.db.execute("delete from settings where id = 1")
            else:
                self._write_settings(settings)
            self.set_state(SETTINGS_PLAN, mine)

    def session_settings(self) -> plans.SessionSettings:
        """The settings each session's targets are read from: its own plan's (`plans.SessionSettings`)."""
        found = self.plans()
        mine = self.settings_plan(found) if len(found) > 1 else None
        return plans.SessionSettings(found, self.settings(), mine.id if mine else None, self.schedule_plan)

    def schedule_plan(self, week_start: date) -> str:
        """The plan the stored week belongs to (`Schedule.plan`); the first plan for a week that isn't stored."""
        row = self.db.execute(
            "select json_extract(json, '$.plan') from schedules where week_start = ?", (week_start.isoformat(),)
        ).fetchone()
        return (row[0] if row else None) or FIRST_PLAN

    def _write_plans(self, found: list[plans.Plan]) -> None:
        with self.db:  # inside its caller's transaction, when it has one (`LockedConnection`)
            self.db.execute("delete from plans")
            self.db.executemany(
                "insert into plans (id, position, json) values (?, ?, ?)",
                [(p.id, i, p.model_dump_json()) for i, p in enumerate(found)],
            )

    # Finished seasons: the settings each was planned with, its finished weeks included, by its race date
    # (`service.next_season`). Their solved weeks stay in `schedules`.

    def past_seasons(self) -> list[Settings]:
        """Every finished season, oldest first."""
        rows = self.db.execute("select json from past_seasons order by race_date").fetchall()
        return [Settings.model_validate_json(r[0]) for r in rows]

    def save_past_season(self, settings: Settings) -> None:
        with self.db:
            self.db.execute(
                "insert into past_seasons (race_date, json) values (?, ?) "
                "on conflict(race_date) do update set json = excluded.json",
                (settings.race_date.isoformat(), settings.model_dump_json()),
            )

    def delete_past_season(self, race_date: date) -> None:
        with self.db:
            self.db.execute("delete from past_seasons where race_date = ?", (race_date.isoformat(),))

    def has_settings(self) -> bool:
        return self.db.execute("select 1 from settings where id = 1").fetchone() is not None

    # First-run setup: done once the athlete creates their plan. An instance that saved settings before the
    # setup existed counts as set up.

    def is_set_up(self) -> bool:
        if self.state("setup_done") is not None:
            return True
        if self.has_settings():
            self.mark_set_up()
            return True
        return False

    def mark_set_up(self) -> None:
        self.set_state("setup_done", "1")

    # Sign-in: the password's Argon2 hash, never the password itself

    def password_hash(self) -> str | None:
        row = self.db.execute("select password_hash from auth where id = 1").fetchone()
        return row[0] if row else None

    def save_password_hash(self, password_hash: str) -> None:
        with self.db:
            self.db.execute(
                "insert into auth (id, password_hash) values (1, ?) "
                "on conflict(id) do update set password_hash = excluded.password_hash",
                (password_hash,),
            )

    # Week edits

    def edits(self, week_start: date) -> WeekEdits:
        """The week's edits, with its events from the athlete's calendars (`WeekEdits.calendar`) and what stood when its
        races or activities last changed (`WeekEdits.raced`)."""
        monday = week_start.isoformat()
        row = self.db.execute("select json from week_edits where week_start = ?", (monday,)).fetchone()
        edits = WeekEdits.model_validate_json(row[0]) if row else WeekEdits()
        solved = self.db.execute(
            "select json_extract(json, '$.raced') from schedules where week_start = ?", (monday,)
        ).fetchone()
        if solved and solved[0]:
            edits.raced = Raced.model_validate_json(solved[0])
        return self._with_calendar(week_start, edits)

    def _with_calendar(self, week_start: date, edits: WeekEdits) -> WeekEdits:
        events = self.calendar_events(week_start - timedelta(days=2), week_start + timedelta(days=9))
        if not events:
            return edits
        settings = self.settings()
        home = settings.zone()
        edits.calendar, edits.calendar_hidden = calendars.week_items(
            self.calendars(),
            events,
            self.calendar_hides(),
            settings.activities,
            week_start,
            lambda day: edits.zone_on(day, home),
        )
        return edits

    def save_edits(self, week_start: date, edits: WeekEdits) -> None:
        with self.db:
            self.db.execute(
                "insert into week_edits (week_start, json) values (?, ?) "
                "on conflict(week_start) do update set json = excluded.json",
                (week_start.isoformat(), edits.model_dump_json()),
            )

    # The athlete's own calendars (`calendars.py`)

    def calendars(self) -> list[CalendarSource]:
        rows = self.db.execute("select json from calendars order by rowid").fetchall()
        return [CalendarSource.model_validate_json(r[0]) for r in rows]

    def calendar_status(self, calendar: str) -> SourceStatus:
        row = self.db.execute("select status from calendars where id = ?", (calendar,)).fetchone()
        if row is None or not row[0]:
            return SourceStatus()
        d = json.loads(row[0])
        return SourceStatus(
            _dt(d["read_at"]), d["error"], _dt(d["failing_since"]), d.get("own") or 0, d.get("unread") or 0
        )

    def save_calendar(self, source: CalendarSource) -> None:
        with self.db:
            self.db.execute(
                "insert into calendars (id, json) values (?, ?) on conflict(id) do update set json = excluded.json",
                (source.id, source.model_dump_json()),
            )

    def save_calendar_status(self, calendar: str, status: SourceStatus) -> None:
        text = json.dumps(asdict(status), default=lambda t: t.isoformat())
        with self.db:
            self.db.execute("update calendars set status = ? where id = ?", (text, calendar))

    def delete_calendar(self, calendar: str) -> None:
        """Forget a calendar: its events and what was hidden of it too."""
        with self.db:
            self.db.execute("delete from calendars where id = ?", (calendar,))
            self.db.execute("delete from calendar_events where calendar = ?", (calendar,))
            self.db.execute("delete from calendar_hidden where calendar = ?", (calendar,))

    def save_calendar_events(self, calendar: str, events: list[CalendarEvent]) -> bool:
        """A calendar's events as just read, in the place of the ones before. False when the calendar was removed in
        the meantime."""
        with self.db:
            if self.db.execute("select 1 from calendars where id = ?", (calendar,)).fetchone() is None:
                return False
            self.db.execute("delete from calendar_events where calendar = ?", (calendar,))
            self.db.executemany(
                "insert or replace into calendar_events (calendar, uid, occurrence, start, end, title, all_day, free, "
                "repeats) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (calendar, e.uid, e.occurrence, e.start, e.end, e.title, e.all_day, e.free, e.repeats)
                    for e in events
                ],
            )
        return True

    def calendar_events(self, first: date | None = None, last: date | None = None) -> dict[str, list[CalendarEvent]]:
        """The events by calendar, those from ``first`` to ``last`` (UTC dates, both included) when given."""
        rows = self.db.execute(
            "select calendar, uid, occurrence, start, end, title, all_day, free, repeats from calendar_events "
            "where end >= ? and start < ? order by start, uid, occurrence",
            (first.isoformat() if first else "", (last + timedelta(days=1)).isoformat() if last else "a"),
        ).fetchall()
        out: dict[str, list[CalendarEvent]] = {}
        for r in rows:
            out.setdefault(r[0], []).append(CalendarEvent(*r[1:6], bool(r[6]), bool(r[7]), bool(r[8])))
        return out

    def calendar_hides(self) -> list[Hide]:
        rows = self.db.execute("select calendar, uid, occurrence, title, start, hidden_at from calendar_hidden")
        return [Hide(*r[:5], datetime.fromisoformat(r[5])) for r in rows.fetchall()]

    def save_hide(self, hide: Hide) -> None:
        with self.db:
            self.db.execute(
                "insert or replace into calendar_hidden (calendar, uid, occurrence, title, start, hidden_at) "
                "values (?, ?, ?, ?, ?, ?)",
                (hide.calendar, hide.uid, hide.occurrence, hide.title, hide.start, hide.hidden_at.isoformat()),
            )

    def delete_hide(self, calendar: str, uid: str, occurrence: str) -> None:
        with self.db:
            self.db.execute(
                "delete from calendar_hidden where calendar = ? and uid = ? and occurrence = ?",
                (calendar, uid, occurrence),
            )

    # Draft weeks (`draft.py`): the athlete's moves, the week solved around them, and what that solve started from

    def draft(self, week_start: date) -> tuple[Draft, Schedule | None, str | None] | None:
        row = self.db.execute(
            "select json, schedule, basis from drafts where week_start = ?", (week_start.isoformat(),)
        ).fetchone()
        if row is None:
            return None
        return Draft.model_validate_json(row[0]), _schedule_from_json(row[1]) if row[1] else None, row[2]

    def save_draft(self, week_start: date, draft: Draft, schedule: Schedule | None, basis: str | None) -> None:
        with self.db:
            self.db.execute(
                "insert into drafts (week_start, json, schedule, basis) values (?, ?, ?, ?) "
                "on conflict(week_start) do update set json = excluded.json, schedule = excluded.schedule, "
                "basis = excluded.basis",
                (
                    week_start.isoformat(),
                    draft.model_dump_json(),
                    _schedule_to_json(schedule) if schedule else None,
                    basis,
                ),
            )

    def delete_draft(self, week_start: date) -> None:
        with self.db:
            self.db.execute("delete from drafts where week_start = ?", (week_start.isoformat(),))

    # Schedules

    def schedule(self, week_start: date) -> Schedule | None:
        row = self.db.execute("select json from schedules where week_start = ?", (week_start.isoformat(),)).fetchone()
        return _schedule_from_json(row[0]) if row else None

    def save_fixed(self, week_start: date, fixed: list[FixedEvent]) -> None:
        """A stored week with what is already in its days changed and nothing else: a session the athlete added on
        top of the plan, or took off again (`service.add_session`). Not a solve: when the week was solved, and the
        planner details that explain it, stay."""
        schedule = self.schedule(week_start)
        if schedule is None:
            return
        with self.db:
            self.db.execute(
                "update schedules set json = ? where week_start = ?",
                (_schedule_to_json(replace(schedule, fixed=fixed)), week_start.isoformat()),
            )

    def save_schedule(self, schedule: Schedule) -> None:
        """Save a solved week, with its planner details when the solve made them; a solve without them (the switch
        off) removes the week's older ones, which no longer explain it."""
        week = schedule.week_start.isoformat()
        with self.db:
            self.db.execute(
                "insert into schedules (week_start, json, solved_at) values (?, ?, ?) "
                "on conflict(week_start) do update set json = excluded.json, solved_at = excluded.solved_at",
                (week, _schedule_to_json(schedule), datetime.now().isoformat()),
            )
            if schedule.details is None:
                self.db.execute("delete from planner_details where week_start = ?", (week,))
            else:
                self.db.execute(
                    "insert into planner_details (week_start, json) values (?, ?) "
                    "on conflict(week_start) do update set json = excluded.json",
                    (week, json.dumps(schedule.details)),
                )

    def planner_details(self, week_start: date) -> dict | None:
        """The planner details saved with a week's solve, or None (`planner_details.py`)."""
        row = self.db.execute(
            "select json from planner_details where week_start = ?", (week_start.isoformat(),)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def delete_schedule(self, week_start: date) -> None:
        with self.db:
            self.db.execute("delete from schedules where week_start = ?", (week_start.isoformat(),))
            self.db.execute("delete from planner_details where week_start = ?", (week_start.isoformat(),))

    def last_solved_at(self) -> datetime | None:
        """When a week was last solved (any week), timezone-aware."""
        row = self.db.execute("select max(solved_at) from schedules").fetchone()
        return datetime.fromisoformat(row[0]).astimezone() if row and row[0] else None

    def first_planned_week(self) -> date | None:
        (first,) = self.db.execute("select min(week_start) from schedules").fetchone()
        return date.fromisoformat(first) if first else None

    def schedules(self) -> dict[date, Schedule]:
        rows = self.db.execute("select week_start, json from schedules").fetchall()
        return {date.fromisoformat(w): _schedule_from_json(j) for w, j in rows}

    # Background jobs

    def job_run(self, name: str) -> JobRun | None:
        row = self.db.execute(
            "select name, started_at, finished_at, ok, error, last_ok_at, failing_since, failures "
            "from jobs where name = ?",
            (name,),
        ).fetchone()
        if row is None:
            return None
        return JobRun(
            row[0],
            datetime.fromisoformat(row[1]),
            datetime.fromisoformat(row[2]),
            bool(row[3]),
            row[4],
            last_ok_at=_dt(row[5]),
            failing_since=_dt(row[6]),
            failures=row[7] or 0,
        )

    def save_job_run(self, run: JobRun) -> None:
        """Record a run, keeping the last good run and the current run of failures across runs."""
        started = run.started_at.isoformat()
        with self.db:
            self.db.execute(
                "insert into jobs (name, started_at, finished_at, ok, error, last_ok_at, failing_since, failures) "
                "values (?, ?, ?, ?, ?, ?, ?, ?) "
                "on conflict(name) do update set started_at = excluded.started_at, "
                "finished_at = excluded.finished_at, ok = excluded.ok, error = excluded.error, "
                "last_ok_at = case when excluded.ok then excluded.started_at else jobs.last_ok_at end, "
                "failing_since = case when excluded.ok then null when jobs.ok then excluded.started_at "
                "else coalesce(jobs.failing_since, excluded.started_at) end, "
                "failures = case when excluded.ok then 0 else jobs.failures + 1 end",
                (
                    run.name,
                    started,
                    run.finished_at.isoformat(),
                    int(run.ok),
                    run.error,
                    started if run.ok else None,
                    None if run.ok else started,
                    0 if run.ok else 1,
                ),
            )

    # Small named values: sync progress, a dismissed banner

    def state(self, name: str) -> str | None:
        row = self.db.execute("select value from state where name = ?", (name,)).fetchone()
        return row[0] if row else None

    def set_state(self, name: str, value: str | None) -> None:
        with self.db:
            if value is None:
                self.db.execute("delete from state where name = ?", (name,))
            else:
                self.db.execute(
                    "insert into state (name, value) values (?, ?) "
                    "on conflict(name) do update set value = excluded.value",
                    (name, value),
                )

    # Secrets, encrypted before they get here (see secret_box.py)

    def save_secret(self, name: str, ciphertext: str, last4: str, expires_on: date | None) -> None:
        with self.db:
            self.db.execute(
                "insert into secrets (name, ciphertext, last4, expires_on, saved_at) values (?, ?, ?, ?, ?) "
                "on conflict(name) do update set ciphertext = excluded.ciphertext, last4 = excluded.last4, "
                "expires_on = excluded.expires_on, saved_at = excluded.saved_at",
                (name, ciphertext, last4, expires_on.isoformat() if expires_on else None, datetime.now().isoformat()),
            )

    def delete_secret(self, name: str) -> bool:
        """Forget a saved secret (Disconnect). Whether there was one."""
        with self.db:
            had = self.db.execute("select 1 from secrets where name = ?", (name,)).fetchone() is not None
            self.db.execute("delete from secrets where name = ?", (name,))
        return had

    def secret_ciphertext(self, name: str) -> str | None:
        row = self.db.execute("select ciphertext from secrets where name = ?", (name,)).fetchone()
        return row[0] if row else None

    def saved_secret(self, name: str) -> SavedSecret | None:
        row = self.db.execute(
            "select name, last4, expires_on, saved_at from secrets where name = ?", (name,)
        ).fetchone()
        if row is None:
            return None
        expires = date.fromisoformat(row[2]) if row[2] else None
        return SavedSecret(row[0], row[1], expires, datetime.fromisoformat(row[3]))

    # Synced activities: each stored once per source, however often it is synced

    def has_activity(self, source: str, source_id: str) -> bool:
        row = self.db.execute(
            "select 1 from activities where source = ? and source_id = ?", (source, source_id)
        ).fetchone()
        return row is not None

    def save_activity(self, activity: Activity, fit: bytes | None = None) -> None:
        """Insert an activity, or update its summary if it is already stored (keeping a stored FIT file)."""
        a = activity
        offset = a.utc_offset_min
        if offset is None:
            offset = offset_minutes(a.start, self.settings().zone())
        with self.db:
            self.db.execute(
                "insert into activities (source, source_id, sport, type_key, name, start, duration_s, distance_m, "
                "avg_hr, max_hr, avg_power, max_power, calories, fit, synced_at, utc_offset_min) "
                "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "on conflict(source, source_id) do update set sport = excluded.sport, type_key = excluded.type_key, "
                "name = excluded.name, start = excluded.start, duration_s = excluded.duration_s, "
                "distance_m = excluded.distance_m, avg_hr = excluded.avg_hr, max_hr = excluded.max_hr, "
                "avg_power = excluded.avg_power, max_power = excluded.max_power, calories = excluded.calories, "
                "fit = coalesce(excluded.fit, activities.fit), synced_at = excluded.synced_at, "
                "utc_offset_min = excluded.utc_offset_min",
                (
                    a.source,
                    a.source_id,
                    a.sport,
                    a.type_key,
                    a.name,
                    a.start.astimezone(UTC).isoformat(),
                    a.duration_s,
                    a.distance_m,
                    a.avg_hr,
                    a.max_hr,
                    a.avg_power,
                    a.max_power,
                    a.calories,
                    fit,
                    datetime.now().isoformat(),
                    offset,
                ),
            )
            if fit is not None:  # a new file: read it again for training load
                for table in ("fit_summaries", "activity_laps", "aerobic_readings"):
                    self.db.execute(f"delete from {table} where source = ? and source_id = ?", (a.source, a.source_id))

    def activities(self, source: str | None = None, *, every: bool = False) -> list[Activity]:
        """Synced activities in start order, each piece of training once (`activity.distinct`: an overlapping second
        recording or a multisport activity whose legs are here too is left out). ``every`` returns every stored row."""
        sql = (
            "select source, source_id, sport, type_key, name, start, duration_s, distance_m, avg_hr, max_hr, "
            "avg_power, max_power, calories, utc_offset_min from activities"
        )
        where, args = (" where source = ?", (source,)) if source else ("", ())
        rows = self.db.execute(sql + where + " order by start", args)
        found = [Activity(*r[:5], datetime.fromisoformat(r[5]), *r[6:]) for r in rows]
        return found if every else distinct(found)

    def activities_between(self, first: date, last: date) -> list[Activity]:
        """Activities that started from ``first`` to ``last`` (UTC dates, both included), in start order, each piece of
        training once (`activity.distinct`)."""
        rows = self.db.execute(
            "select source, source_id, sport, type_key, name, start, duration_s, distance_m, avg_hr, max_hr, "
            "avg_power, max_power, calories, utc_offset_min from activities where substr(start, 1, 10) between ? and ? "
            "order by start",
            (first.isoformat(), last.isoformat()),
        )
        return distinct([Activity(*r[:5], datetime.fromisoformat(r[5]), *r[6:]) for r in rows])

    def activities_done(self, first: date, last: date, tz: tzinfo) -> list[Activity]:
        """Activities done from ``first`` to ``last`` (both included) on the clock where each was done
        (`Activity.local_start`), in start order."""
        wide = self.activities_between(first - timedelta(days=1), last + timedelta(days=1))
        return [a for a in wide if first <= a.local_start(tz).date() <= last]

    # Sessions logged by hand (`matching.kept_logs`): one per planned session, replaced when logged again

    def save_log(self, log: SessionLog) -> None:
        with self.db:
            self.db.execute(
                "insert or replace into session_logs (monday, session_id, sport, name, start, status, minutes, effort, "
                "logged_at, note, effort_picked) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    log.monday.isoformat(),
                    log.session_id,
                    log.sport,
                    log.name,
                    log.start.isoformat(),
                    log.status,
                    log.minutes,
                    log.effort,
                    log.logged_at.isoformat(),
                    log.note,
                    log.picked,
                ),
            )

    def delete_log(self, monday: date, session_id: str) -> None:
        with self.db:
            self.db.execute(
                "delete from session_logs where monday = ? and session_id = ?", (monday.isoformat(), session_id)
            )

    def logs(self, monday: date | None = None) -> list[SessionLog]:
        """Every logged session, or one week's, in start order."""
        sql = (
            "select monday, session_id, sport, name, start, status, minutes, effort, logged_at, note, effort_picked "
            "from session_logs"
        )
        where, args = (" where monday = ?", (monday.isoformat(),)) if monday else ("", ())
        rows = self.db.execute(sql + where + " order by start", args)
        return [
            SessionLog(
                date.fromisoformat(r[0]),
                r[1],
                r[2],
                r[3],
                datetime.fromisoformat(r[4]),
                r[5],
                r[6],
                r[7],
                datetime.fromisoformat(r[8]),
                r[9],
                bool(r[10]),
            )
            for r in rows
        ]

    # How synced activities felt (`feel.py`)

    def save_feel(self, source: str, source_id: str, feel: Feel, *, now: datetime) -> None:
        """Save what the athlete typed about an activity, in place of what was saved. An empty one is kept too: they
        cleared it, so nothing carried over from a log shows in its place (`feel.feels`)."""
        with self.db:
            self.db.execute(
                "insert or replace into activity_feels (source, source_id, effort, note, saved_at) "
                "values (?, ?, ?, ?, ?)",
                (source, source_id, feel.effort, feel.note, now.isoformat()),
            )

    def feels(self, first: date, last: date) -> list[tuple[Activity, Feel | None, int | None]]:
        """The activities from ``first`` to ``last`` (UTC dates, both included) with how they felt, in start order:
        what the athlete typed (None: nothing) and the effort they gave on the watch, once its file was read
        (`load.read_fits`)."""
        rows = self.db.execute(
            "select a.source, a.source_id, a.sport, a.type_key, a.name, a.start, a.duration_s, a.distance_m, a.avg_hr, "
            "a.max_hr, a.avg_power, a.max_power, a.calories, a.utc_offset_min, f.saved_at, f.effort, f.note, "
            "json_extract(s.json, '$.effort') as watch from activities a "
            "left join activity_feels f on f.source = a.source and f.source_id = a.source_id "
            "left join fit_summaries s on s.source = a.source and s.source_id = a.source_id "
            "where a.start >= ? and a.start < ? and (f.saved_at is not null or watch is not null) order by a.start",
            (first.isoformat(), (last + timedelta(days=1)).isoformat()),
        )
        return [
            (Activity(*r[:5], datetime.fromisoformat(r[5]), *r[6:14]), Feel(*r[15:17]) if r[14] else None, r[17])
            for r in rows
        ]

    # Activities linked to sessions by hand (`matching.match_week`): an activity is linked to one session at most

    def link(self, activity: Activity, monday: date, session_id: str, *, now: datetime) -> None:
        """Link ``activity`` to the session, in place of any session it was linked to."""
        with self.db:
            self.db.execute(
                "insert or replace into activity_links (source, source_id, monday, session_id, linked_at) "
                "values (?, ?, ?, ?, ?)",
                (activity.source, activity.source_id, monday.isoformat(), session_id, now.isoformat()),
            )

    def unlink(self, source: str, source_id: str) -> None:
        with self.db:
            self.db.execute("delete from activity_links where source = ? and source_id = ?", (source, source_id))

    def unlink_session(self, monday: date, session_id: str) -> None:
        with self.db:
            self.db.execute(
                "delete from activity_links where monday = ? and session_id = ?", (monday.isoformat(), session_id)
            )

    def links(self, monday: date | None = None) -> dict[tuple[str, str], tuple[date, str]]:
        """Each linked activity, by ``(source, source_id)``, to its session's Monday and id; or one week's sessions'.
        Only activities still stored count."""
        sql = (
            "select l.source, l.source_id, l.monday, l.session_id from activity_links l "
            "join activities a on a.source = l.source and a.source_id = l.source_id"
        )
        where, args = (" where l.monday = ?", (monday.isoformat(),)) if monday else ("", ())
        rows = self.db.execute(sql + where + " order by l.linked_at", args)
        return {(r[0], r[1]): (date.fromisoformat(r[2]), r[3]) for r in rows}

    def linked_sessions(self) -> set[tuple[date, str]]:
        """Every session with an activity linked to it, as ``(monday, session_id)``."""
        return set(self.links().values())

    def activity(self, source: str, source_id: str) -> Activity | None:
        row = self.db.execute(
            "select source, source_id, sport, type_key, name, start, duration_s, distance_m, avg_hr, max_hr, "
            "avg_power, max_power, calories, utc_offset_min from activities where source = ? and source_id = ?",
            (source, source_id),
        ).fetchone()
        return Activity(*row[:5], datetime.fromisoformat(row[5]), *row[6:]) if row else None

    def tracked_from(self) -> date | None:
        """The first day any activity was synced for, from any source: before it, nothing can be missed."""
        row = self.db.execute("select min(substr(start, 1, 10)) from activities").fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def first_days(self) -> dict[tuple[str, str], date]:
        """The first day each source synced each sport for: ``(source, sport)`` to its earliest UTC start date."""
        rows = self.db.execute("select source, sport, min(substr(start, 1, 10)) from activities group by source, sport")
        return {(r[0], r[1]): date.fromisoformat(r[2]) for r in rows}

    def last_days(self) -> dict[tuple[str, str], date]:
        """The last day each source synced each sport for, as `first_days` has the first."""
        rows = self.db.execute("select source, sport, max(substr(start, 1, 10)) from activities group by source, sport")
        return {(r[0], r[1]): date.fromisoformat(r[2]) for r in rows}

    def activity_fit(self, source: str, source_id: str) -> bytes | None:
        row = self.db.execute(
            "select fit from activities where source = ? and source_id = ?", (source, source_id)
        ).fetchone()
        return row[0] if row else None

    def has_fit(self, source: str, source_id: str) -> bool:
        return bool(
            self.db.execute(
                "select 1 from activities where source = ? and source_id = ? and fit is not null", (source, source_id)
            ).fetchone()
        )

    # The laps of each recording, read once (`workout_stats.kept_laps`)

    def activity_laps(self, source: str, source_id: str) -> list | None:
        row = self.db.execute(
            "select json from activity_laps where source = ? and source_id = ?", (source, source_id)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def save_activity_laps(self, source: str, source_id: str, laps: list) -> None:
        """Keep them; nothing for an activity deleted while its file was read."""
        with self.db:
            self.db.execute(
                "insert or replace into activity_laps (source, source_id, json) "
                "select source, source_id, ? from activities where source = ? and source_id = ?",
                (json.dumps(laps), source, source_id),
            )

    def unread_laps(self, first: date) -> Activity | None:
        """The latest swim, ride or run since ``first`` whose recording's laps aren't kept yet."""
        row = self.db.execute(
            "select a.source, a.source_id from activities a "
            "left join activity_laps l on l.source = a.source and l.source_id = a.source_id "
            "where a.fit is not null and a.sport in ('swim', 'bike', 'run') and l.json is null "
            "and substr(a.start, 1, 10) >= ? order by a.start desc limit 1",
            (first.isoformat(),),
        ).fetchone()
        return self.activity(*row) if row else None

    # What training load reads from each FIT file, read once ({} when the file couldn't be read)

    def fit_summary(self, source: str, source_id: str) -> dict | None:
        row = self.db.execute(
            "select json from fit_summaries where source = ? and source_id = ?", (source, source_id)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def unread_fits(self, limit: int = 1) -> list[Activity]:
        """Activities whose FIT file is still to be read for the effort given on the watch, the latest first: no
        summary kept, or one kept before it was read."""
        rows = self.db.execute(
            "select a.source, a.source_id, a.sport, a.type_key, a.name, a.start, a.duration_s, a.distance_m, a.avg_hr, "
            "a.max_hr, a.avg_power, a.max_power, a.calories, a.utc_offset_min from activities a "
            "left join fit_summaries s on s.source = a.source and s.source_id = a.source_id "
            "where a.fit is not null and json_type(s.json, '$.effort') is null order by a.start desc limit ?",
            (limit,),
        )
        return [Activity(*r[:5], datetime.fromisoformat(r[5]), *r[6:]) for r in rows]

    def save_fit_summary(self, source: str, source_id: str, summary: dict) -> None:
        with self.db:
            self.db.execute(
                "insert into fit_summaries (source, source_id, json) values (?, ?, ?) "
                "on conflict(source, source_id) do update set json = excluded.json",
                (source, source_id, json.dumps(summary)),
            )

    def fit_summaries(self, keys: Iterable[tuple[str, str]]) -> dict[tuple[str, str], dict]:
        """`fit_summary` for many activities at once, by ``(source, source_id)``: those saved, in one query per 500."""
        wanted = set(keys)
        ids = sorted({source_id for _, source_id in wanted})
        found: dict[tuple[str, str], dict] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            rows = self.db.execute(
                f"select source, source_id, json from fit_summaries where source_id in ({', '.join('?' * len(chunk))})",
                chunk,
            )
            for source, source_id, text in rows:
                if (source, source_id) in wanted:
                    found[(source, source_id)] = json.loads(text)
        return found

    def save_fit_summaries(self, summaries: dict[tuple[str, str], dict]) -> None:
        """`save_fit_summary` for many activities, in one transaction."""
        with self.db:
            self.db.executemany(
                "insert into fit_summaries (source, source_id, json) values (?, ?, ?) "
                "on conflict(source, source_id) do update set json = excluded.json",
                [(source, source_id, json.dumps(s)) for (source, source_id), s in summaries.items()],
            )

    # What aerobic efficiency, drift and the time at each effort read from each file, once in the background
    # (`aerobic_page.py`)

    def aerobic_unread(self, version: int, limit: int = 1) -> list[Activity]:
        """Swims, rides and runs whose FIT file ``version`` of the reading hasn't read yet, the latest first."""
        rows = self.db.execute(
            "select a.source, a.source_id, a.sport, a.type_key, a.name, a.start, a.duration_s, a.distance_m, a.avg_hr, "
            "a.max_hr, a.avg_power, a.max_power, a.calories, a.utc_offset_min from activities a "
            "left join aerobic_readings r on r.source = a.source and r.source_id = a.source_id "
            "where a.fit is not null and a.sport in ('swim', 'bike', 'run') and (r.version is null or r.version < ?) "
            "order by a.start desc limit ?",
            (version, limit),
        )
        return [Activity(*r[:5], datetime.fromisoformat(r[5]), *r[6:]) for r in rows]

    def aerobic_readings(self, version: int) -> dict[tuple[str, str], dict]:
        """Every kept reading of ``version`` by ``(source, source_id)``; {} for a file that couldn't be read."""
        rows = self.db.execute("select source, source_id, json from aerobic_readings where version = ?", (version,))
        return {(source, source_id): json.loads(text) for source, source_id, text in rows}

    def save_aerobic_reading(self, source: str, source_id: str, version: int, reading: dict) -> None:
        """Keep a reading; nothing for an activity deleted while its file was read."""
        with self.db:
            self.db.execute(
                "insert or replace into aerobic_readings (source, source_id, version, json) "
                "select source, source_id, ?, ? from activities where source = ? and source_id = ?",
                (version, json.dumps(reading), source, source_id),
            )

    # Daily health: each endpoint fills its own fields of the day

    def activity_weather(self, source: str, source_id: str) -> list[dict] | None:
        """The hours an outdoor activity was done in (`session_weather.py`), or None when its weather isn't kept."""
        row = self.db.execute(
            "select json from activity_weather where source = ? and source_id = ?", (source, source_id)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def save_activity_weather(self, source: str, source_id: str, hours: list[dict]) -> None:
        """Keep an activity's weather. The first kept stays: a later forecast may be for another place."""
        with self.db:
            self.db.execute(
                "insert or ignore into activity_weather (source, source_id, json) values (?, ?, ?)",
                (source, source_id, json.dumps(hours)),
            )

    def delete_activity_weather(self, source: str, source_id: str) -> None:
        with self.db:
            self.db.execute("delete from activity_weather where source = ? and source_id = ?", (source, source_id))

    def save_health(self, day: HealthDay) -> None:
        values = [getattr(day, f) for f in HEALTH_FIELDS]
        updates = ", ".join(f"{f} = coalesce(excluded.{f}, health_days.{f})" for f in HEALTH_FIELDS)
        with self.db:
            self.db.execute(
                f"insert into health_days (source, day, {', '.join(HEALTH_FIELDS)}) "
                f"values (?, ?, {', '.join('?' for _ in HEALTH_FIELDS)}) "
                f"on conflict(source, day) do update set {updates}",
                (day.source, day.day.isoformat(), *values),
            )

    def health(self, source: str | None = None) -> list[HealthDay]:
        sql = f"select source, day, {', '.join(HEALTH_FIELDS)} from health_days"
        where, args = (" where source = ?", (source,)) if source else ("", ())
        rows = self.db.execute(sql + where + " order by day", args)
        return [HealthDay(r[0], date.fromisoformat(r[1]), *r[2:]) for r in rows]

    # Daily readiness, scored from health by `readiness.refresh`

    def save_readiness(self, day: date, level: str | None, data: str) -> None:
        with self.db:
            self.db.execute(
                "insert into readiness_days (day, level, json) values (?, ?, ?) "
                "on conflict(day) do update set level = excluded.level, json = excluded.json",
                (day.isoformat(), level, data),
            )

    def readiness_between(self, first: date, last: date) -> dict[date, str]:
        rows = self.db.execute(
            "select day, json from readiness_days where day between ? and ? order by day",
            (first.isoformat(), last.isoformat()),
        )
        return {date.fromisoformat(r[0]): r[1] for r in rows}

    def has_readiness(self) -> bool:
        return self.db.execute("select 1 from readiness_days limit 1").fetchone() is not None

    def earliest_synced_day(self, source: str) -> date | None:
        row = self.db.execute(
            "select min(d) from (select min(day) as d from health_days where source = ? "
            "union all select min(substr(start, 1, 10)) from activities where source = ?)",
            (source, source),
        ).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None


def _slot_place(d: dict, times: dict[SlotName, TimeRange], *, window: str | None = "window", end: str | None = None):
    """A dict saved with a ``slot`` as one with the slot's window and start time (and end)."""
    if d.get("slot") is None:
        d.pop("slot", None)
        return d
    slot = SlotName(d.pop("slot"))
    d.setdefault("start", times[slot].start.isoformat())
    if window:
        d.setdefault(window, LEGACY_WINDOW_NAMES[slot])
    if end:
        d.setdefault(end, times[slot].end.isoformat())
    return d


def _edits_from_slots(data: dict, times: dict[SlotName, TimeRange]) -> dict:
    for o in data.get("activities") or []:
        _slot_place(o, times, window=None)
    for h in data.get("hockey") or []:
        _slot_place(h, times, window=None)
    for b in data.get("blocked") or []:
        _slot_place(b, times, window=None, end="end")
    for c in data.get("changes") or []:
        _slot_place(c, times)
    for k in data.get("keep") or []:
        _slot_place(k, times)
    return data


def _schedule_from_slots(data: dict, times: dict[SlotName, TimeRange]) -> dict:
    for p in data.get("placements") or []:
        _slot_place(p, times)
        was = p.pop("was_slot", None)
        if was:
            p["was_window"] = LEGACY_WINDOW_NAMES[SlotName(was)]
            p["was_start"] = times[SlotName(was)].start.isoformat()
    for f in data.get("fixed") or []:
        if f.get("slot") is not None:
            slot = SlotName(f["slot"])
            if f.get("kind") == "blocked" or not f.get("minutes"):
                f["minutes"] = times[slot].minutes
        _slot_place(f, times, window=None)
    return data


def _json_default(value):
    if isinstance(value, time):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON")


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _schedule_to_json(schedule: Schedule) -> str:
    data = asdict(replace(schedule, details=None, solved=None))
    data.pop("details", None)  # saved on its own (`Store.planner_details`)
    if not data["plans_raced"]:
        # Only a week of several plans has it: a week of one plan is stored exactly as before there were several, so
        # a draft's basis (`draft.basis`, a hash of this text) is the same before and after an upgrade.
        del data["plans_raced"]
    if not data["plan_notes"]:
        del data["plan_notes"]  # the same
    if data["plan"] == FIRST_PLAN:
        del data["plan"]  # the same: a week of the first plan is stored as it was before plans had ids
    data["week_start"] = schedule.week_start.isoformat()
    # A session without a day of its own is stored exactly as before sessions had one (`sessions.without_no_day`),
    # so a draft's basis is the same before and after an upgrade.
    return json.dumps(without_no_day(data), default=_json_default)


def _session(d: dict) -> Session:
    d = {**d, "water": tuple(tuple(span) for span in d.get("water") or ())}
    return Session(**{**d, "sport": Sport(d["sport"]), "intensity": Intensity(d["intensity"])})


def placement_to_dict(p: Placement) -> dict:
    """A placement on its own as JSON holds it, as in a stored week."""
    return json.loads(json.dumps(without_no_day(asdict(p)), default=_json_default))


def placement_from_dict(d: dict) -> Placement:
    return Placement.from_dict(d, _session(d["session"]))


def _schedule_from_json(text: str) -> Schedule:
    d = json.loads(text)
    return Schedule(
        week_start=date.fromisoformat(d["week_start"]),
        placements=[placement_from_dict(p) for p in d["placements"]],
        fixed=[FixedEvent.from_dict(f) for f in d["fixed"]],
        dropped=[_session(s) for s in d["dropped"]],
        tradeoffs=d["tradeoffs"],
        cost=d["cost"],
        optimal=d["optimal"],
        before=DayBefore.from_dict(d["before"]) if d.get("before") else None,
        not_kept=d.get("not_kept") or {},
        test_drops=d.get("test_drops") or {},
        blocked_by=d.get("blocked_by") or {},
        drop_reasons=d.get("drop_reasons") or {},
        decisions=d.get("decisions") or [],
        raced=d.get("raced"),
        plans_raced=d.get("plans_raced") or {},
        plan_notes=d.get("plan_notes") or [],
        plan=d.get("plan") or FIRST_PLAN,
    )


def default_db_path() -> str:
    return os.environ.get("TRI_PLANNER_DB", "data/tri-planner.db")
