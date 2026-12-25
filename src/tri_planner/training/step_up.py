"""Whether a sport's hard key sessions have room for more: the targets met, and it felt easy.

A load under the planned one doesn't say why. `read` tells the reasons apart for one hard key session: stopped short,
off its targets, or done as asked, and then whether the athlete found it easy (`Read`). Only the last is a reason for
more work. `room` asks for two of them running, and `bigger_set` finds the smallest longer session with a bigger hard
set at the same intensity. Off its targets, slower or faster, is `pace_check`'s to answer: the threshold is off, not
the amount of work.

How hard it felt is the athlete's own rating, typed in or given on the watch. Heart rate isn't used: it lags at the
start of each effort, so short intervals look easier than they were. Without a rating a session says nothing.

`replanning/step_up_answers.py` holds it back when the athlete or the week isn't ready for more, and puts it into next
week when they say so. The rule, its figures and their evidence are in docs/training-science.md ("When key sessions
feel easy").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from ..core.settings import Settings
from ..planning.activity import PLANNED_EFFORT
from ..planning.actuals import Status
from ..planning.plan import race_pace
from ..planning.planner import longer
from ..planning.sessions import Session, Sport, monday_of
from ..planning.workouts import Part, Step, for_session, stress
from ..storage.store import Store
from . import intervals, workout_stats
from .feel import feels, session_feel
from .intervals import SetResult, Verdict
from .pace_check import FIELDS, key_sessions

# An effort this many points under the plan's is easy, as `load.EFFORT_ABOVE` over it is well above: 6 or less for a
# hard session.
EFFORT_UNDER = 2
# This many easy ones running, with none that says otherwise since.
LEAST_SESSIONS = 2
# The minutes a session may grow by, the fewest that give a bigger set first, and how much bigger the set may get.
EXTRA_MINUTES = (5, 10, 15)
LEAST_MORE = 0.05
MOST_MORE = 0.34


class Read(StrEnum):
    """What one hard key session says about the next."""

    SHORT = "short"  # stopped early, or intervals left out: its load is low for that, not for being easy
    OFF = "off target"  # too slow or too fast: `pace_check` reads those
    FULL = "as asked"  # on target, and as hard as it is meant to be
    ROOM = "easy"  # on target, and it felt easy
    UNKNOWN = "unknown"  # no verdict for its intervals, or no rating


@dataclass(frozen=True)
class Done:
    day: date
    read: Read
    effort: int | None = None


def read(status: Status | None, result: SetResult, effort: int | None, planned: int) -> Read:
    """Tell apart why a hard session's load may be low. ``effort`` is the athlete's own rating out of 10 and
    ``planned`` the plan's."""
    if status is Status.PARTIAL or any(i.verdict in (Verdict.CUT_SHORT, Verdict.NOT_DONE) for i in result.intervals):
        return Read.SHORT
    if not result.intervals:
        return Read.UNKNOWN
    if not result.met:
        return Read.OFF
    if effort is None:
        return Read.UNKNOWN
    return Read.ROOM if effort <= planned - EFFORT_UNDER else Read.FULL


def gather(store: Store, settings: Settings, today: date) -> dict[Sport, list[Done]]:
    """What each hard key session of the last weeks says, by sport, oldest first (`pace_check.key_sessions`)."""
    out: dict[Sport, list[Done]] = {s: [] for s in FIELDS}
    found = list(key_sessions(store, settings, today))
    felt = feels(store, [a for *_, a in found], settings.zone())
    targets = store.session_settings()
    for day, p, result, activity in found:
        sport = p.session.sport
        steps = for_session(p.session, p.minutes, settings.swim_css_s_per_100m, settings.pool).steps
        laps = workout_stats.kept_laps(store, activity) or []
        mine = targets.on(monday_of(day), p.session, settings)  # its own plan's goal pace
        done = intervals.compare(sport, steps, laps, mine, race_pace(mine, day))
        feel = session_feel(result, felt)
        effort = None if feel.planned else feel.effort  # the plan's own effort isn't the athlete's word
        planned = PLANNED_EFFORT[p.session.intensity.value]
        out[sport].append(Done(day, read(result.status, done, effort, planned), effort))
    return out


def room(sessions: Sequence[Done]) -> list[Done]:
    """The easy sessions that leave room for more, oldest first: those since the last one that says otherwise, when
    there are enough. One that says nothing neither counts nor stops it."""
    easy: list[Done] = []
    for s in sessions:
        if s.read is Read.ROOM:
            easy.append(s)
        elif s.read is not Read.UNKNOWN:
            easy = []
    return easy if len(easy) >= LEAST_SESSIONS else []


@dataclass(frozen=True)
class Bigger:
    """A session's next step up: ``extra`` minutes, and its hard set before and after."""

    session: Session
    extra: int
    before: tuple[Step, ...]
    after: tuple[Step, ...]


def bigger_set(session: Session, settings: Settings) -> Bigger | None:
    """The fewest extra minutes that give the session more work at the same intensity, at most a third more. None when
    no such length does (its set is already the longest the library makes)."""

    def shape(s: Session) -> tuple[float, tuple[Step, ...]]:
        w = for_session(s, None, settings.swim_css_s_per_100m, settings.pool)
        return stress(w)[1], tuple(x for x in w.steps if x.part is Part.MAIN)

    hard, before = shape(session)
    if not hard:
        return None
    for extra in EXTRA_MINUTES:
        more, after = shape(longer(session, extra))
        if LEAST_MORE <= more / hard - 1 <= MOST_MORE:
            return Bigger(session, extra, before, after)
    return None
