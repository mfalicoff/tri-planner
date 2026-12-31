"""A bigger hard set next week when a sport's key sessions feel easy (`training/step_up.py`): when to suggest it,
and the athlete's answer.

`suggestion` holds it back whenever the plan or the athlete isn't ready for more: a recovery, test, taper, Peak or race
week, days off ill or injured, readiness not green today, form under the floor, fitness rising too fast, under-fuelling,
or next week's hours held or cut. A threshold suggestion for the sport goes first, and one week steps up in one sport
only. `accept` puts it into next week as a `Rule.STEP_UP` change with Undo; nothing changes without an answer, and the
sport isn't asked about again for `pace_check.QUIET_DAYS`, then on new sessions alone. Today asks
(`web/step_up_view.py`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..planning.plan import season
from ..planning.planner import Change, ChangeKind, Rule, week_sessions
from ..planning.sessions import Sport, Week, monday_of
from ..planning.week_types import Schedule
from ..storage.store import Store
from ..training import pace_check
from ..training.readiness import Level
from ..training.step_up import Bigger, Done, bigger_set, gather, room
from .adaptation import signals
from .service import solve_week

ANSWERS_STATE = "step_up_answers"


@dataclass(frozen=True)
class StepUp:
    sport: Sport
    week: Week  # the week it goes into
    bigger: Bigger
    sessions: tuple[Done, ...]  # the easy ones it rests on, oldest first
    running: bool = True  # they are the sport's latest hard ones, with none between that said nothing


def _answers(store: Store) -> dict[str, str]:
    try:
        return json.loads(store.state(ANSWERS_STATE) or "{}")
    except ValueError:
        return {}


def _answered(store: Store, sport: Sport, today: date) -> None:
    store.set_state(ANSWERS_STATE, json.dumps({**_answers(store), sport.value: today.isoformat()}))


def _week(store: Store, today: date) -> Week | None:
    """Next week, when it can take more: not one meant to be light or to test, nor one a rule has made lighter."""
    monday = monday_of(today)
    weeks = {w.start: w for w in season(store.settings())}
    this, following = weeks.get(monday), weeks.get(monday + timedelta(days=7))
    if this is None or this.paused or following is None or following.paused:
        return None
    if following.recovery or following.test or following.race_week:
        return None
    if following.phase.value not in pace_check.TEST_PHASES:
        return None
    edits = store.edits(following.start)
    if edits.active(ChangeKind.HOURS) or edits.active(ChangeKind.TEST) or edits.active(ChangeKind.HARDER):
        return None
    return following


def ready(store: Store, today: date) -> bool:
    """Whether the athlete is ready for more of a sport: green today, not deeply tired, nor building or eating wrong."""
    s, t = signals(store, today), store.settings().adaptation
    if s.readiness.get(today, Level.GREEN) is not Level.GREEN or s.fuelling is not None:
        return False
    return (s.form is None or s.form >= t.form_floor) and (s.ramp is None or s.ramp <= t.ramp_per_week)


def suggestion(store: Store, today: date) -> StepUp | None:
    """The one step up to ask about today, if any: the sport with the most easy sessions behind it."""
    settings = store.settings()
    week = _week(store, today)
    if week is None:
        return None
    answers, found = _answers(store), []
    for sport, sessions in gather(store, settings, today).items():
        if given := answers.get(sport.value):
            answered = date.fromisoformat(given)
            if today < pace_check.quiet_until(answered):
                continue
            sessions = [s for s in sessions if s.day > answered]
        if easy := room(sessions):
            found.append((sport, easy, sessions[-len(easy) :] == easy))
    if not found or not ready(store, today):
        return None
    paces = {s.sport for s in pace_check.review(store, settings, today)}
    planned = week_sessions(settings, week, store.edits(week.start))
    for sport, easy, running in sorted(found, key=lambda x: -len(x[1])):
        hard = next((s for s in planned if s.sport is sport and s.key and s.hard and not s.long and not s.test), None)
        if sport not in paces and hard is not None and (bigger := bigger_set(hard, settings)) is not None:
            return StepUp(sport, week, bigger, tuple(easy), running)
    return None


def squeezed(schedule: Schedule) -> set[str]:
    """The sessions a week dropped or shortened to fit."""
    return {s.id for s in schedule.dropped} | {p.session.id for p in schedule.placements if p.shortened}


def decline(store: Store, sport: Sport, today: date) -> None:
    _answered(store, sport, today)


def accept(store: Store, s: StepUp, today: date, now: datetime | None = None) -> bool:
    """Put the bigger set into its week, as a change with Undo there. False, and the week as it was, when the week can't
    fit the longer session without dropping or shortening one."""
    before = store.edits(s.week.start)
    change = Change(
        rule=Rule.STEP_UP,
        kind=ChangeKind.HARDER,
        reason=f"{len(s.sessions)} hard sessions were on target and felt easy.",
        session=s.bigger.session.id,
        extra=s.bigger.extra,
    )
    edits = before.model_copy(deep=True)
    edits.changes = [*(c for c in edits.changes if c.key != change.key), change]
    planned = store.schedule(s.week.start) or solve_week(store, s.week, today, now=now)
    store.save_edits(s.week.start, edits)
    schedule = solve_week(store, s.week, today, now=now)
    _answered(store, s.sport, today)
    placed = next((p for p in schedule.placements if p.session.id == change.session), None)
    if placed is None or placed.shortened or squeezed(schedule) - squeezed(planned):
        store.save_edits(s.week.start, before)
        store.save_schedule(planned)
        return False
    return True
