"""What came of a week's plan: each session and other activity done, partly done or missed, and the training
nobody planned. `matching.py` works it out from the synced activities and the logs; the planner reads it. Pure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time
from enum import StrEnum

from .activity import Activity, SessionLog, _minutes
from .week_types import ADDED_SESSION, FixedEvent, Placement


class Status(StrEnum):
    DONE = "done"
    PARTIAL = "partial"
    MISSED = "missed"


@dataclass(frozen=True)
class Result:
    """What happened to one planned session or other activity. ``status`` is None while it is still ahead."""

    status: Status | None
    minutes: int = 0
    activities: tuple[Activity, ...] = ()
    # The athlete's own log, when this result comes from one.
    log: SessionLog | None = None
    # The activities are the ones the athlete linked to the session by hand.
    linked: bool = False

    @property
    def done(self) -> bool:
        return self.status in (Status.DONE, Status.PARTIAL)


@dataclass(frozen=True)
class Unplanned:
    activity: Activity
    day: int
    start: time  # local start time

    @property
    def minutes(self) -> int:
        return _minutes(self.activity.duration_s)


@dataclass
class WeekActuals:
    sessions: dict[str, Result] = field(default_factory=dict)
    fixed: dict[tuple[int, time, str], Result] = field(default_factory=dict)
    unplanned: list[Unplanned] = field(default_factory=list)
    # Swim, bike, run and multisport minutes this week, planned or not.
    done_minutes: int = 0

    def session(self, placement: Placement) -> Result:
        return self.sessions.get(placement.session.id, Result(None))

    def event(self, event: FixedEvent) -> Result:
        if event.added:  # a session the athlete added is matched and logged as a session (`Schedule.added`)
            return self.sessions.get(f"{ADDED_SESSION}{event.added}", Result(None))
        return self.fixed.get(_key(event), Result(None))


def _key(event: FixedEvent) -> tuple[int, time, str]:
    return (event.day, event.start, event.label)
