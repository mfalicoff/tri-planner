"""SQLite storage: settings, per-week edits, solved weeks, background job runs and the password hash."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from .plan import Intensity, Session, Sport
from .planner import WeekEdits
from .scheduler import DayBefore, FixedEvent, Placement, Schedule
from .settings import Settings, SlotName

SCHEMA = """
create table if not exists settings (id integer primary key check (id = 1), json text not null);
create table if not exists week_edits (week_start text primary key, json text not null);
create table if not exists schedules (
    week_start text primary key,
    json text not null,
    solved_at text not null
);
create table if not exists jobs (
    name text primary key,
    started_at text not null,
    finished_at text not null,
    ok integer not null,
    error text
);
create table if not exists auth (id integer primary key check (id = 1), password_hash text not null);
"""


@dataclass(frozen=True)
class JobRun:
    """A background job's last run. Times are timezone-aware."""

    name: str
    started_at: datetime
    finished_at: datetime
    ok: bool
    error: str | None

    def as_dict(self) -> dict:
        return {
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "result": "ok" if self.ok else "failed",
            "error": self.error,
        }


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # Settings

    def settings(self) -> Settings:
        row = self.db.execute("select json from settings where id = 1").fetchone()
        return Settings.model_validate_json(row[0]) if row else Settings()

    def save_settings(self, settings: Settings) -> None:
        with self.db:
            self.db.execute(
                "insert into settings (id, json) values (1, ?) on conflict(id) do update set json = excluded.json",
                (settings.model_dump_json(),),
            )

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
        row = self.db.execute("select json from week_edits where week_start = ?", (week_start.isoformat(),)).fetchone()
        return WeekEdits.model_validate_json(row[0]) if row else WeekEdits()

    def save_edits(self, week_start: date, edits: WeekEdits) -> None:
        with self.db:
            self.db.execute(
                "insert into week_edits (week_start, json) values (?, ?) "
                "on conflict(week_start) do update set json = excluded.json",
                (week_start.isoformat(), edits.model_dump_json()),
            )

    # Schedules

    def schedule(self, week_start: date) -> Schedule | None:
        row = self.db.execute("select json from schedules where week_start = ?", (week_start.isoformat(),)).fetchone()
        return _schedule_from_json(row[0]) if row else None

    def save_schedule(self, schedule: Schedule) -> None:
        with self.db:
            self.db.execute(
                "insert into schedules (week_start, json, solved_at) values (?, ?, ?) "
                "on conflict(week_start) do update set json = excluded.json, solved_at = excluded.solved_at",
                (schedule.week_start.isoformat(), _schedule_to_json(schedule), datetime.now().isoformat()),
            )

    def schedules(self) -> dict[date, Schedule]:
        rows = self.db.execute("select week_start, json from schedules").fetchall()
        return {date.fromisoformat(w): _schedule_from_json(j) for w, j in rows}

    # Background jobs

    def job_run(self, name: str) -> JobRun | None:
        row = self.db.execute(
            "select name, started_at, finished_at, ok, error from jobs where name = ?", (name,)
        ).fetchone()
        if row is None:
            return None
        return JobRun(row[0], datetime.fromisoformat(row[1]), datetime.fromisoformat(row[2]), bool(row[3]), row[4])

    def save_job_run(self, run: JobRun) -> None:
        with self.db:
            self.db.execute(
                "insert into jobs (name, started_at, finished_at, ok, error) values (?, ?, ?, ?, ?) "
                "on conflict(name) do update set started_at = excluded.started_at, "
                "finished_at = excluded.finished_at, ok = excluded.ok, error = excluded.error",
                (run.name, run.started_at.isoformat(), run.finished_at.isoformat(), int(run.ok), run.error),
            )


def _schedule_to_json(schedule: Schedule) -> str:
    data = asdict(schedule)
    data["week_start"] = schedule.week_start.isoformat()
    return json.dumps(data)


def _session(d: dict) -> Session:
    return Session(**{**d, "sport": Sport(d["sport"]), "intensity": Intensity(d["intensity"])})


def _schedule_from_json(text: str) -> Schedule:
    d = json.loads(text)
    return Schedule(
        week_start=date.fromisoformat(d["week_start"]),
        placements=[
            Placement(**{**p, "session": _session(p["session"]), "slot": SlotName(p["slot"])}) for p in d["placements"]
        ],
        fixed=[FixedEvent.from_dict(f) for f in d["fixed"]],
        dropped=[_session(s) for s in d["dropped"]],
        tradeoffs=d["tradeoffs"],
        cost=d["cost"],
        optimal=d["optimal"],
        before=DayBefore.from_dict(d["before"]) if d.get("before") else None,
    )
