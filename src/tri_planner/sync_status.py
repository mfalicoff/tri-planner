"""What the Settings "Sync status" panel and the Garmin source show: each job's last run and next run, in words."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, tzinfo

from .jobs import WORDED_ERRORS, JobRunner
from .store import JobRun

JOB_LABELS = {
    "garmin": "Garmin sync",
    "send-workouts": "Send workouts",
    "calendars": "Your calendars",
    "forecast": "Forecast",
    "replan": "Evening re-plan",
}

# Jobs that also run as soon as there is work: their next run reads "after a change, or 6:00 tomorrow".
RUNS_AFTER_A_CHANGE = ("send-workouts",)


def when(t: datetime, now: datetime, tz: tzinfo) -> str:
    """A time near now, as Settings shows it: "7:00", "yesterday 21:00", "Mon 18:00", "8:00 tomorrow"."""
    local, today = t.astimezone(tz), now.astimezone(tz).date()
    clock = f"{local.hour}:{local.minute:02d}"
    days = (local.date() - today).days
    if days == 0:
        return clock
    if days == -1:
        return f"yesterday {clock}"
    if days == 1:
        return f"{clock} tomorrow"
    if -7 < days < 7:
        return f"{local:%a} {clock}"
    return f"{local:%b} {local.day} {clock}"


def error_text(error: str | None) -> str | None:
    """A failed run in words. A worded error is the job's own message; anything else went wrong inside Tri Planner
    (a database error, a bug), not at the source the job reads, so it doesn't read as the source's fault."""
    if error is None:
        return None
    name, _, message = error.partition(": ")
    if name in WORDED_ERRORS and message:
        return message
    return f"Stopped on an error inside Tri Planner ({name}), not at the source. The next run tries again."


@dataclass(frozen=True)
class JobRow:
    name: str
    label: str
    running: bool
    last: JobRun | None
    last_at: str | None
    last_ok_at: str | None
    failing_since: str | None
    next_at: str | None
    error: str | None
    # Its source is disconnected, so it doesn't run on its schedule (`Job.active`).
    stopped: bool = False

    @property
    def failing(self) -> bool:
        return self.last is not None and not self.last.ok


def job_rows(runner: JobRunner, now: datetime, tz: tzinfo) -> list[JobRow]:
    rows = []
    # In the order Settings lists them (JOB_LABELS), then any other job.
    order = list(JOB_LABELS)
    for name in sorted(runner.jobs, key=lambda n: order.index(n) if n in order else len(order)):
        if not runner.jobs[name].listed:
            continue
        last = runner.store.job_run(name)
        stopped = not runner.jobs[name].on()
        rows.append(
            JobRow(
                name=name,
                label=JOB_LABELS.get(name, name.replace("-", " ").capitalize()),
                running=name in runner.running,
                last=last,
                last_at=when(last.started_at, now, tz) if last else None,
                last_ok_at=when(last.last_ok_at, now, tz) if last and last.last_ok_at else None,
                failing_since=when(last.failing_since, now, tz) if last and last.failing_since else None,
                next_at=None if stopped else _next(runner, name, now, tz),
                error=error_text(last.error) if last else None,
                stopped=stopped,
            )
        )
    return rows


def _next(runner: JobRunner, name: str, now: datetime, tz: tzinfo) -> str | None:
    if not runner.started:
        return None
    at = when(runner.next_run(name), now, tz)
    return f"after a change, or {at}" if name in RUNS_AFTER_A_CHANGE else at
