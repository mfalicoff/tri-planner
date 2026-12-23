"""Background jobs that run inside the app: syncs on an interval and work at a time of day.

The app is one process with no queue, so a small runner started with the app owns the schedule. Each job runs
either every ``every`` or daily at ``at`` in the athlete's time zone; a job with ``due`` also runs as soon as it says
there is work (checked each time the runner wakes, at least once a minute). A job never runs twice at once; a failure is
logged, recorded and retried at the job's next time. Job bodies are plain functions run in a worker thread, so
solver work doesn't block pages.

The jobs' status is JSON at ``/api/jobs``. A job doesn't run on its schedule while its source is disconnected
(`active`).
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo

from fastapi import FastAPI, HTTPException

from ..core.logs import describe_failure
from .store import JobRun, Store

log = logging.getLogger(__name__)

# The runner wakes up at least this often, so a time zone change or a clock jump is picked up.
MAX_SLEEP_SECONDS = 60.0


@dataclass(frozen=True)
class Job:
    name: str
    run: Callable[[], object]
    every: timedelta | None = None
    at: time | None = None
    # Whether there is work to do before the job's next time (for example, the plan changed).
    due: Callable[[], bool] | None = None
    # Whether the job has anything to run with (its source connected). An inactive job isn't run on its schedule;
    # Settings says it is stopped. "Run now" still runs it.
    active: Callable[[], bool] | None = None
    # Whether Settings' Sync status lists it: not for work inside the app that no source feeds.
    listed: bool = True

    def on(self) -> bool:
        return self.active is None or bool(self.active())

    def __post_init__(self) -> None:
        if (self.every is None) == (self.at is None):
            raise ValueError(f"Job {self.name!r} needs exactly one of `every` or `at`.")
        if self.every is not None and self.every <= timedelta(0):
            raise ValueError(f"Job {self.name!r} needs a positive interval.")

    def next_run(self, last: JobRun | None, now: datetime, tz: tzinfo) -> datetime:
        """When the job is next due. A due time in the past means "now"."""
        if self.due is not None and self.due():
            return now
        if self.every is not None:
            if last is None:
                return now
            return max(last.started_at + self.every, now)
        assert self.at is not None
        if last is None:
            return _next_at(self.at, now, tz)
        # A run missed while the app was down catches up once, then the job goes back to its time of day.
        return max(_next_at(self.at, last.started_at, tz), now)


def _next_at(at: time, after: datetime, tz: tzinfo) -> datetime:
    """The first ``at`` in ``tz`` strictly after ``after``."""
    local = after.astimezone(tz)
    day = local.date()
    while True:
        candidate = datetime.combine(day, at, tzinfo=tz)
        if candidate > after:
            return candidate.astimezone(UTC)
        day += timedelta(days=1)


class AlreadyRunning(Exception):
    pass


class UnknownJob(KeyError):
    pass


class JobRunner:
    def __init__(
        self,
        store: Store,
        jobs: Sequence[Job],
        tz: Callable[[], tzinfo],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        names = [j.name for j in jobs]
        if len(set(names)) != len(names):
            raise ValueError("Job names must be unique.")
        self.store = store
        self.jobs = {j.name: j for j in jobs}
        self.tz = tz
        self.now = now
        self.running: set[str] = set()
        self._tasks: list[asyncio.Task] = []

    @property
    def started(self) -> bool:
        return bool(self._tasks)

    def next_run(self, name: str) -> datetime:
        return self.jobs[name].next_run(self.store.job_run(name), self.now(), self.tz())

    async def run(self, name: str) -> JobRun:
        """Run one job now. Raises ``AlreadyRunning`` instead of starting a second copy."""
        job = self.jobs.get(name)
        if job is None:
            raise UnknownJob(name)
        if name in self.running:
            raise AlreadyRunning(name)
        self.running.add(name)
        started = self.now()
        try:
            await asyncio.to_thread(job.run)
        except Exception as e:  # a failed job must not stop the runner
            log.error("Job %s failed: %s", name, _log_text(e))
            record = JobRun(name, started, self.now(), ok=False, error=_describe(e))
        else:
            record = JobRun(name, started, self.now(), ok=True, error=None)
        finally:
            self.running.discard(name)
        self.store.save_job_run(record)
        # The stored record also carries the last good run and the run of failures.
        return self.store.job_run(name) or record

    def status(self) -> list[dict]:
        out = []
        for name in self.jobs:
            last = self.store.job_run(name)
            job = self.jobs[name]
            out.append(
                {
                    "name": name,
                    "every_seconds": int(job.every.total_seconds()) if job.every else None,
                    "at": job.at.isoformat(timespec="minutes") if job.at else None,
                    "running": name in self.running,
                    "last_run": last.as_dict() if last else None,
                    "active": job.on(),
                    "next_run": self.next_run(name).isoformat() if self.started and job.on() else None,
                }
            )
        return out

    # Scheduling

    def lifespan(self, enabled: bool | None = None) -> Callable[[object], AbstractAsyncContextManager[None]]:
        """An app lifespan that runs the schedule while the app is up (``enabled`` None: see the environment)."""

        @asynccontextmanager
        async def lifespan(app: object) -> AsyncIterator[None]:
            if jobs_enabled_by_default() if enabled is None else enabled:
                self.start()
            try:
                yield
            finally:
                await self.stop()

        return lifespan

    def start(self) -> None:
        if not self._tasks:
            self._tasks = [asyncio.create_task(self._loop(name), name=f"job:{name}") for name in self.jobs]

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _loop(self, name: str) -> None:
        while True:
            try:
                if not self.jobs[name].on():
                    await asyncio.sleep(MAX_SLEEP_SECONDS)
                    continue
                delay = (self.next_run(name) - self.now()).total_seconds()
            except Exception as e:
                log.error("Could not work out when job %s is next due: %s", name, describe_failure(e))
                delay = MAX_SLEEP_SECONDS
            if delay > 0:
                await asyncio.sleep(min(delay, MAX_SLEEP_SECONDS))
                continue
            try:
                await self.run(name)
            except AlreadyRunning:
                # Started by "Run now"; its record, once saved, sets the next time.
                await asyncio.sleep(1)


# Exceptions whose message is written for the athlete, never with a key or a personal value in it: logged and shown
# with their message. Any other exception's message can carry the values the job was working on.
WORDED_ERRORS = ("GarminSyncError", "SecretError", "SendError", "StopSending", "CalendarError")


def _log_text(e: Exception) -> str:
    """What failed and where, with the message only when it is one of the worded ones."""
    text = describe_failure(e)
    name = type(e).__name__
    message = str(e).splitlines()[0] if str(e) else ""
    if name in WORDED_ERRORS and message:
        return f"{name}: {message}{text[len(name) :]}"
    return text


def _describe(e: Exception) -> str:
    text = str(e).splitlines()[0] if str(e) else ""
    return f"{type(e).__name__}: {text}"[:300] if text else type(e).__name__


def jobs_enabled_by_default() -> bool:
    """Jobs run unless ``TRI_PLANNER_JOBS`` is ``0`` (the test suite sets it)."""
    return os.environ.get("TRI_PLANNER_JOBS", "1") != "0"


def add_routes(app: FastAPI, runner: JobRunner) -> None:
    """JSON status for every job, and "Run now"."""

    @app.get("/api/jobs")
    def job_status() -> dict:
        return {"scheduled": runner.started, "jobs": runner.status()}

    @app.post("/api/jobs/{name}/run")
    async def run_job(name: str) -> dict:
        try:
            record = await runner.run(name)
        except UnknownJob as e:
            raise HTTPException(404, "No such job.") from e
        except AlreadyRunning as e:
            raise HTTPException(409, "That job is already running.") from e
        return {"name": name, **record.as_dict()}
