"""The athlete's answers to a suggested threshold (`pace_check.py`): use it, keep the one they have, or put a test into
next week.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from ..planning.plan import season
from ..planning.planner import Change, ChangeKind, Rule
from ..planning.sessions import Sport
from ..storage.store import Store
from ..training.pace_check import ANSWERS_STATE, Suggestion, _answers, test_week, with_value
from .service import save_and_replan, solve_week


def _save_answer(store: Store, sport: Sport, **values: str) -> None:
    answers = _answers(store)
    answers[sport.value] = {**answers.get(sport.value, {}), **values}
    store.set_state(ANSWERS_STATE, json.dumps(answers))


def use(store: Store, s: Suggestion, today: date, now: datetime | None = None, later=None) -> None:
    """Use the suggested threshold from today on. Raises `service.NotApplied` when the plan can't be made with it,
    and `plans.Refused` when it would leave a plan without room in the weekly hours."""
    settings = store.settings()
    save_and_replan(store, settings, with_value(settings, s, today), today, now, later=later)
    _save_answer(store, s.sport, answered=today.isoformat())


def keep(store: Store, sport: Sport, today: date) -> None:
    _save_answer(store, sport, answered=today.isoformat())


def seen(store: Store, sport: Sport, today: date) -> None:
    """The athlete has read a `pace_check.Explained`: it is shown again only for another session left out."""
    _save_answer(store, sport, seen=today.isoformat())


def ask_for_test(store: Store, sport: Sport, today: date, now: datetime | None = None) -> bool:
    """Put the sport's test into next week, as a change with Undo there. False when no test fits it."""
    settings = store.settings()
    week = test_week(store, settings, season(settings), sport, today)
    if week is None:
        return False
    before = store.edits(week.start)
    change = Change(
        rule=Rule.PACES,
        kind=ChangeKind.TEST,
        reason="Your key sessions kept missing or beating their targets.",
        sport=sport.value,
    )
    edits = before.model_copy(deep=True)
    edits.changes = [*(c for c in edits.changes if c.key != change.key), change]
    planned = store.schedule(week.start)
    store.save_edits(week.start, edits)
    if planned is not None:
        schedule = solve_week(store, week, today, now=now)
        if not any(p.session.test and p.session.sport is sport for p in schedule.placements):
            store.save_edits(week.start, before)
            store.save_schedule(planned)
            return False
    _save_answer(store, sport, answered=today.isoformat())
    return True
