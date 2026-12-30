"""A sport well behind its plan (`service.sports_behind`): when Today asks whether to give it priority for a few weeks
(`service.set_priority`), and the athlete's answer.

`suggestion` holds it back whenever more of the sport isn't the answer: readiness not green today, form under the floor,
fitness rising too fast or under-fuelling (`step_up_answers.ready`), next week's hours held or cut, days off ill or
injured now or next week, or every sport of the plan behind (no split makes up for too few hours). Running isn't asked
about: the plan goes on from the running done by itself (`service.resume_running`), which `running_note` tells of.
Nothing changes without an answer. `accept` takes the change back when a week can't fit it, and Today doesn't ask again
for `pace_check.QUIET_DAYS` after an answer, nor while a priority is on. Today asks (`web/behind_view.py`).
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..core.settings import Settings, SportPriority
from ..planning.plan import run_resume, season, sessions_for
from ..planning.planner import ChangeKind
from ..planning.races import race_type
from ..planning.sessions import Sport, Week, monday_of
from ..storage.store import Store
from ..training import pace_check
from ..training.sport_progress import Behind
from . import service
from .service import _solving
from .step_up_answers import ready, squeezed

ANSWERED_STATE = "behind_answered"
# The weeks a priority from Today lasts, fewer when the taper is nearer.
PRIORITY_WEEKS = 3
# Less than this more in its best week isn't worth asking about.
LEAST_MORE = 10


@dataclass(frozen=True)
class Gain:
    """What a priority changes in the weeks it holds, in minutes a week."""

    least: int
    most: int
    # The sports the time comes from, in the race's order.
    givers: tuple[Sport, ...]


@dataclass(frozen=True)
class Suggestion:
    behind: Behind
    priority: SportPriority
    gain: Gain

    @property
    def sport(self) -> Sport:
        return self.behind.sport


def _minutes(settings: Settings, week: Week) -> dict[str, float]:
    out: dict[str, float] = {}
    for s in sessions_for(settings, week):
        for sport, m in service.split_minutes(s.sport.value, s.minutes).items():
            out[sport] = out.get(sport, 0.0) + m
    return out


def gain(settings: Settings, priority: SportPriority) -> Gain | None:
    """What ``priority`` gives its sport over the plan without any, or None when no week holds it."""
    without = settings.model_copy(update={"priorities": [p for p in settings.priorities if p.start != priority.start]})
    with_it = without.model_copy(update={"priorities": [*without.priorities, priority]})
    mine, more, lost = priority.sport, [], dict.fromkeys(race_type(settings).sports, 0.0)
    for w, plain in zip(season(with_it), season(without), strict=True):
        if w.priority is None or not priority.holds(w.start):
            continue
        now, was = _minutes(with_it, w), _minutes(without, plain)
        more.append(now.get(mine, 0.0) - was.get(mine, 0.0))
        for s in lost:
            lost[s] += was.get(s.value, 0.0) - now.get(s.value, 0.0)
    if not more:
        return None
    givers = tuple(s for s, m in lost.items() if s.value != mine and m >= 5)
    return Gain(int(5 * round(max(min(more), 0) / 5)), int(5 * round(max(more) / 5)), givers)


def _start(store: Store, settings: Settings, today: date) -> date | None:
    """Next Monday, when next week can hold a priority."""
    monday = monday_of(today)
    weeks = {w.start: w for w in season(settings)}
    this, following = weeks.get(monday), weeks.get(monday + timedelta(days=7))
    if this is None or this.paused or following is None or following.paused:
        return None
    if store.edits(following.start).active(ChangeKind.HOURS):
        return None
    if any(p.until > following.start or p.holds(monday) for p in settings.priorities):
        return None
    return following.start


def _quiet(store: Store, today: date) -> bool:
    answered = store.state(ANSWERED_STATE)
    return bool(answered) and today < pace_check.quiet_until(date.fromisoformat(answered))


def suggestion(store: Store, today: date) -> Suggestion | None:
    """The sport to ask about today, if any: of those behind, the furthest one a priority can help."""
    settings = store.settings()
    mine = store.settings_plan(store.plans())
    if settings.run_plan is not None or (mine is not None and not (mine.active and mine.primary)):
        return None
    if _quiet(store, today) or (start := _start(store, settings, today)) is None:
        return None
    sports, found = race_type(settings).sports, service.sports_behind(store, today)
    if not found or {b.sport for b in found} >= set(sports) or not ready(store, today):
        return None
    for b in found:
        if b.sport is Sport.RUN or b.sport not in sports or len(sports) < 2:
            continue
        asked = SportPriority(sport=b.sport.value, start=start, weeks=PRIORITY_WEEKS)
        tried = settings.model_copy(update={"priorities": [*settings.priorities, asked]})
        held = {w.start for w in season(tried) if w.priority is not None}
        weeks = next((i for i in range(PRIORITY_WEEKS) if start + timedelta(weeks=i) not in held), PRIORITY_WEEKS)
        if not weeks:
            continue  # a week can go without it (the taper, or too few hours): never the first one
        asked = asked.model_copy(update={"weeks": weeks})
        change = gain(settings, asked)
        if change is not None and change.most >= LEAST_MORE:
            return Suggestion(b, asked, change)
    return None


def running_note(store: Store, today: date) -> tuple[Week, Behind | None] | None:
    """Next week, when its running was just held to what was done (`service.resume_running`) and still is, with how far
    behind running is. None in every other week: the Week page says it there."""
    settings = store.settings()
    monday = monday_of(today) + timedelta(days=7)
    resume = run_resume(settings, monday)
    week = next((w for w in season(settings) if w.start == monday), None)
    if resume is None or resume.start != monday or week is None or not week.run_held or week.paused:
        return None
    return week, next((b for b in service.sports_behind(store, today) if b.sport is Sport.RUN), None)


def decline(store: Store, today: date) -> None:
    store.set_state(ANSWERED_STATE, today.isoformat())


def accept(store: Store, s: Suggestion, today: date, now: datetime | None = None, later=None) -> bool:
    """Give the sport its priority, which the Week page can undo. False, and the plan as it was, when one of the weeks
    can't fit it without dropping or shortening a session it held in full. ``later`` runs what is left of an earlier
    save's re-plan after the response (`service.save_and_replan`)."""
    weeks = [s.priority.start + timedelta(weeks=i) for i in range(s.priority.weeks)]
    with _solving:
        try:
            # Weeks an earlier save has yet to re-plan are solved first: compared with those, this would answer for
            # both.
            service.finish_pending(store, s.priority.until + timedelta(weeks=1), today, now)
            planned = store.schedules()
            service.set_priority(
                store,
                s.sport,
                s.priority.weeks,
                today,
                s.priority.start,
                now,
                later=later,
                fits=lambda: not _gives_way(store, planned, weeks),
            )
        except service.DoesNotFit:
            return False
        finally:
            decline(store, today)  # answered, either way
    return True


def _gives_way(store: Store, planned: dict, weeks: Collection[date]) -> bool:
    for monday in weeks:
        was, schedule = planned.get(monday), store.schedule(monday)
        if was is not None and schedule is not None and squeezed(schedule) - squeezed(was):
            return True
    return False
