"""The athlete's data: download everything as one JSON file, delete synced data, reset the instance, and keep
personal values out of logs (``logs.py``).

Every table in the database has an entry in ``TABLES``, saying whether the export writes its rows or only that a
secret is set, and whether deleting synced data clears it (a test checks the list against ``sqlite_master``, so a
new table can't be missed). Secrets never leave: not the password hash, the Garmin key or its ciphertext, nor an
import token's hash. FIT files are stored in the database with their activity, so deleting covers them too.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

from ..core.logs import quiet_logs
from ..replanning.service import after_settings_change
from ..sources import health_import, hr_zones, macrofactor
from ..storage.store import LockedConnection, Store
from ..training import readiness
from . import auth as signin

EXPORT_FORMAT = "tri-planner-export"
EXPORT_VERSION = 1


@dataclass(frozen=True)
class Table:
    """How one table is exported and deleted.

    ``secret`` tables export only the names of what is set (``name_column``), never a value, hash or ciphertext.
    ``synced`` tables hold data that came from a source (Garmin, Apple Health, MacroFactor) and go when the
    athlete deletes synced data; the rest (plan, settings, keys, job runs) stay until a reset.
    """

    synced: bool = False
    secret: bool = False
    name_column: str | None = None


TABLES: dict[str, Table] = {
    # Plan and settings
    "settings": Table(),
    "plans": Table(),  # the athlete's plans: what each is for, which comes first, its own settings
    "week_edits": Table(),
    "drafts": Table(),  # draft weeks: moves and the week solved around them
    "schedules": Table(),
    "planner_details": Table(),  # why each solved week is as it is, with "Show planner details" on
    "state": Table(),  # small named values; the synced ones are in SYNCED_STATE
    "jobs": Table(),  # what ran and whether it worked
    "watch_workouts": Table(),  # workouts sent to the watch: event ids and when, never the key
    "garmin_connect_workouts": Table(),  # workouts sent with Send to Garmin Connect: their ids there and when
    "session_logs": Table(),  # sessions logged by hand: done or skipped, the minutes, the effort and the note
    "calendars": Table(),  # the athlete's calendars and what their events mean; each link is in secrets
    # The weeks are planned around these, so they go with their calendar (Remove) or a reset, not with synced data.
    "calendar_events": Table(),  # each event's time, title and busy or free
    "calendar_hidden": Table(),  # the events the athlete hid
    "past_seasons": Table(),  # finished seasons: the settings each was planned with, its finished weeks included
    "notices": Table(),  # what notifications told or wait to tell; their topic and token are in secrets
    # Secrets: only that they are set
    "auth": Table(secret=True),
    "secrets": Table(secret=True, name_column="name"),
    "import_tokens": Table(secret=True, name_column="name"),
    "agent_tokens": Table(secret=True, name_column="name"),
    # Synced data
    "activities": Table(synced=True),  # with each activity's FIT file
    "fit_summaries": Table(synced=True),
    # sessions linked by hand to a synced activity; they go with it
    "activity_links": Table(synced=True),
    "activity_feels": Table(synced=True),  # how each activity felt: the athlete's effort and note; they go with it
    "activity_weather": Table(synced=True),  # the weather each outdoor activity was done in
    "activity_laps": Table(synced=True),  # the laps read from each FIT file
    "aerobic_readings": Table(synced=True),  # what the pages read from each swim's, ride's and run's file
    "health_days": Table(synced=True),
    "readiness_days": Table(synced=True),
    "nutrition_days": Table(synced=True),
    "strength_sets": Table(synced=True),
    "strength_days": Table(synced=True),
}

# Named values that come from synced data, cleared with it. Garmin's sync progress stays, so the next sync
# carries on from today rather than loading the deleted weeks again.
SYNCED_STATE = (
    hr_zones.HR_ZONES_STATE,
    readiness.THRESHOLDS_STATE,
    macrofactor.STATE_KEY,
    f"{health_import.SOURCE}.last_received",
)


def table_names(db: sqlite3.Connection | LockedConnection) -> list[str]:
    rows = db.execute("select name from sqlite_master where type = 'table' and name not like 'sqlite_%' order by name")
    return [r[0] for r in rows]


# Export


def export_filename(today: date) -> str:
    return f"tri-planner-export-{today.isoformat()}.json"


def _value(column: str, value: object) -> tuple[str, object]:
    if isinstance(value, bytes):
        return f"{column}_base64", base64.b64encode(value).decode()
    if column == "json" and isinstance(value, str):
        try:
            return column, json.loads(value)
        except ValueError:
            return column, value
    return column, value


def _rows(db: sqlite3.Connection, table: str) -> Iterator[dict]:
    cursor = db.execute(f'select * from "{table}" order by rowid')
    columns = [c[0] for c in cursor.description]
    while batch := cursor.fetchmany(100):
        for row in batch:
            yield dict(_value(c, v) for c, v in zip(columns, row, strict=True))


def _secret_names(db: sqlite3.Connection, table: str, spec: Table) -> list[dict]:
    if spec.name_column is None:
        return [{"set": True}] if db.execute(f'select 1 from "{table}" limit 1').fetchone() else []
    rows = db.execute(f'select "{spec.name_column}" from "{table}" order by 1')
    return [{"name": r[0], "set": True} for r in rows]


def export_chunks(db: sqlite3.Connection, now: datetime) -> Iterator[str]:
    """The export as JSON text, a row at a time, so FIT files don't all sit in memory at once.

    ``{"format", "version", "exported_at", "tables": {table: [row, ...]}, "secrets": {table: [{"name", "set"}]}}``.
    A table this module doesn't know is left out rather than risk exporting a secret.
    """
    head = {"format": EXPORT_FORMAT, "version": EXPORT_VERSION, "exported_at": now.isoformat()}
    yield json.dumps(head)[:-1]
    names = [t for t in table_names(db) if t in TABLES]
    yield ', "tables": {'
    for i, table in enumerate(t for t in names if not TABLES[t].secret):
        yield ("" if i == 0 else ", ") + json.dumps(table) + ": ["
        for j, row in enumerate(_rows(db, table)):
            yield ("" if j == 0 else ", ") + json.dumps(row)
        yield "]"
    secrets = {t: _secret_names(db, t, TABLES[t]) for t in names if TABLES[t].secret}
    yield '}, "secrets": ' + json.dumps(secrets) + "}"


def _snapshot(store: Store) -> sqlite3.Connection:
    """A copy of the database to export from, taken in one step, so writes can carry on while the file downloads.

    The copy is a temporary file next to the database, unlinked once written: it goes away when the connection
    closes, even if the download is cut off.
    """
    if store.path == ":memory:":
        copy = sqlite3.connect(":memory:", check_same_thread=False)
    else:
        folder = Path(store.path).resolve().parent
        fd, name = tempfile.mkstemp(prefix=".export-", suffix=".db", dir=folder)
        os.close(fd)
        try:
            copy = sqlite3.connect(name, check_same_thread=False)
            store.db.backup(copy)
            copy.execute("select count(*) from sqlite_master").fetchone()  # open the file before it is unlinked
        finally:
            Path(name).unlink()
        return copy
    store.db.backup(copy)
    return copy


def export_response(store: Store, today: date, now: datetime) -> StreamingResponse:
    db = _snapshot(store)

    def body() -> Iterator[bytes]:
        try:
            for chunk in export_chunks(db, now):
                yield chunk.encode()
        finally:
            db.close()

    return StreamingResponse(
        body(),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{export_filename(today)}"',
            "Cache-Control": "no-store",
        },
    )


# Delete and reset


@dataclass(frozen=True)
class Counts:
    activities: int
    health_days: int
    nutrition_days: int


def counts(store: Store) -> Counts:
    def one(sql: str) -> int:
        return store.db.execute(sql).fetchone()[0]

    return Counts(
        one("select count(*) from activities"),
        one("select count(distinct day) from health_days"),
        one("select count(distinct day) from nutrition_days"),
    )


def has_feels(store: Store) -> bool:
    """Whether the athlete said how a synced activity felt: words of their own, which go with the activity."""
    return bool(
        store.db.execute("select 1 from activity_feels where effort is not null or note is not null").fetchone()
    )


def _plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def counts_text(c: Counts) -> str:
    return (
        f"{_plural(c.activities, 'activity', 'activities')}, "
        f"{_plural(c.health_days, 'day', 'days')} of health data and "
        f"{_plural(c.nutrition_days, 'day', 'days')} of nutrition"
    )


def delete_synced(store: Store) -> None:
    """Delete activities (with their FIT files), daily health, readiness, nutrition and strength sets.

    The plan, settings, keys, job runs and Garmin's sync progress stay. The freed pages are wiped.
    """
    with store.db:
        for table in table_names(store.db):
            if table in TABLES and TABLES[table].synced:
                store.db.execute(f'delete from "{table}"')
        store.db.executemany("delete from state where name = ?", [(k,) for k in SYNCED_STATE])
    store.db.execute("vacuum")


def reset(store: Store) -> None:
    """Delete everything in every table, so the next visit starts the first-run setup."""
    with store.db:
        for table in table_names(store.db):
            store.db.execute(f'delete from "{table}"')
    store.db.execute("vacuum")


# Routes

CONFIRM = {
    "delete": {
        "title": "Delete all synced data?",
        "word": "delete",
        "button": "Delete synced data",
        "action": "/settings/data/delete",
    },
    "reset": {
        "title": "Reset this instance?",
        "word": "reset",
        "button": "Reset this instance",
        "action": "/settings/data/reset",
    },
}


def install(app: FastAPI, store: Store, templates: Jinja2Templates, today) -> None:
    """``GET /settings/data/export``, and the delete and reset confirmations with their ``POST``."""
    quiet_logs()

    @app.get("/settings/data/export")
    def download(request: Request) -> StreamingResponse:
        return export_response(store, today(), datetime.now(UTC))

    def confirm_page(request: Request, kind: str, error: str | None = None, status: int = 200) -> HTMLResponse:
        response = templates.TemplateResponse(
            request,
            "confirm_delete.html",
            {
                "kind": kind,
                **CONFIRM[kind],
                "counts": counts_text(counts(store)),
                "feels": has_feels(store),
                "error": error,
            },
            status_code=status,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    def confirmed(form, kind: str) -> bool:
        return str(form.get("confirm") or "").strip().lower() == CONFIRM[kind]["word"]

    @app.get("/settings/data/delete", response_class=HTMLResponse)
    def confirm_delete(request: Request):
        return confirm_page(request, "delete")

    @app.get("/settings/data/reset", response_class=HTMLResponse)
    def confirm_reset(request: Request):
        return confirm_page(request, "reset")

    @app.post("/settings/data/delete")
    async def do_delete(request: Request):
        if not confirmed(await request.form(), "delete"):
            return confirm_page(request, "delete", "Type delete to confirm.", status=400)
        delete_synced(store)
        # Readiness and leg sets were part of the plan's inputs: re-plan the weeks not done yet without them.
        after_settings_change(store, today(), request.app.state.jobs.now())
        return RedirectResponse("/settings/app?deleted=true", status_code=303)

    @app.post("/settings/data/reset")
    async def do_reset(request: Request):
        if not confirmed(await request.form(), "reset"):
            return confirm_page(request, "reset", "Type reset to confirm.", status=400)
        reset(store)
        response = RedirectResponse("/setup", status_code=303)
        response.delete_cookie(signin.COOKIE)
        return response
