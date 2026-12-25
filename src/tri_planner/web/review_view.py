"""A finished week's review on its Week page (`week_review.py`): gathers its facts from the store, the same ones the
Week, Season and Health pages show, and says when Today links to it. No recording is read here."""

from __future__ import annotations

from datetime import date, timedelta

from ..core import breaks
from ..core.settings import BREAK_SPORTS, BreakKind, Settings
from ..planning.actuals import WeekActuals
from ..planning.plan import is_past
from ..planning.planner import WeekEdits, _base_sessions, week_sessions
from ..planning.sessions import Week
from ..planning.week_types import Schedule
from ..replanning.adaptation import Row
from ..replanning.service import done_by_sport_by_week, done_known_from, planned_by_sport, season_with
from ..storage.store import Store
from ..training import (
    load,
    nutrition,
    readiness,
    workout_stats,
)
from ..training.intervals import SetResult, Verdict
from . import today as today_page
from .break_view import SPORT_WORDS
from .week_review import DaysOff, Facts, OnTarget, Review, build

# The Monday of the last week whose review was opened, so Today stops linking to it.
SEEN_STATE = "week_review_seen"
# Today links to last week's review on the first days of the week, until it is opened.
LINK_DAYS = 3


def review(
    store: Store, week: Week, schedule: Schedule, actuals: WeekActuals, edits: WeekEdits, changes: list, today: date
) -> Review | None:
    """None while the week isn't over, or when it was never planned."""
    monday, sunday = week.start, week.start + timedelta(days=6)
    found = season_with(store, monday)
    if not is_past(week, today) or store.schedule(monday) is None or found is None:
        return None
    settings, weeks = found
    since = done_known_from(store)
    known = since is not None and sunday >= since
    days = {}
    from_logs = settled = False
    waiting = known and load.fits_waiting(store)
    if known and not waiting:
        season = load.season_load(store, settings, weeks, today)
        days = {d.day: d for d in season.days}
        from_logs = season.from_logs
        # As the rules ask of form (`adaptation.signals`): from zero it means something only after the fitness time.
        settled = from_logs or (sunday - since).days + 1 >= load.FITNESS_DAYS
    after = next((x for i in range(7) if (x := days.get(sunday - timedelta(days=i)))), None)
    next_found = season_with(store, monday + timedelta(days=7))
    next_monday = monday + timedelta(days=7)
    now = store.settings()
    ready = readiness.stored(store, monday, sunday)
    return build(
        Facts(
            week=week,
            schedule=schedule,
            actuals=actuals,
            edits=edits,
            thresholds=now.adaptation,
            planned=planned_by_sport(schedule),
            done=done_by_sport_by_week(store).get(monday, {}) if known else None,
            on_target=_on_target(store, now, schedule, actuals),
            skipped=_skipped(settings, week, edits),
            key_names=frozenset(s.name for s in _base_sessions(settings, week, edits) if s.key),
            # What changed in the athlete's calendars moved sessions too; what they hid themselves isn't the app's.
            changes=[*changes, *(Row("week", n.text, n.detail, None) for n in edits.calendar_notes)],
            # With nothing recorded before the week, there is no start to compare with.
            before=days.get(monday - timedelta(days=1)) if known and since < monday or from_logs else None,
            after=after,
            settled=settled,
            from_logs=from_logs,
            load_waiting=waiting,
            readiness={d: r.level for d, r in ready.items() if r.level is not None},
            bad_nights=_bad_nights(store, now, ready),
            fuelling=nutrition.under_fuelled(store, next_monday),
            next_week=next((w for w in next_found[1] if w.start == next_monday), None) if next_found else None,
            next_schedule=store.schedule(next_monday),
            next_edits=store.edits(next_monday),
            off=_days_off(settings, monday),
            next_off=_days_off(next_found[0], next_monday) if next_found else (),
        )
    )


def _days_off(settings: Settings, monday: date) -> list[DaysOff]:
    return [
        DaysOff(
            b.kind is BreakKind.ILL,
            tuple(i for i, day in enumerate(breaks.week_days(monday)) if breaks.is_off(b, day)),
            () if set(b.sports) == set(BREAK_SPORTS) else tuple(SPORT_WORDS[s] for s in b.sports),
        )
        for b in breaks.touching(settings, monday)
    ]


def _on_target(store: Store, settings: Settings, schedule: Schedule, actuals: WeekActuals) -> dict[str, OnTarget]:
    """Each done key session's main sets against their targets, as its own page says it, once its laps are read."""
    out = {}
    targets = store.session_settings()
    for p in schedule.placements:
        result = actuals.session(p)
        if not p.session.key or not result.done:
            continue
        day = schedule.week_start + timedelta(days=p.day)
        sets = today_page.main_sets(
            targets.of(p.session, schedule.plan, settings),
            p,
            day,
            result,
            lambda activity: workout_stats.kept_laps(store, activity, read=False),
        )
        judged = [r for r in sets if r.reason is None]
        if judged:
            words = today_page.verdict_words(sets).removeprefix(", ")
            out[p.session.id] = OnTarget(words, all(r.met for r in judged), _too_hard(judged))
    return out


def _too_hard(sets: list[SetResult]) -> bool:
    off = [i for r in sets for i in r.intervals if i.verdict is not Verdict.ON_TARGET]
    return sum(i.verdict is Verdict.TOO_HARD for i in off) * 2 > len(off)


def _skipped(settings: Settings, week: Week, edits: WeekEdits) -> list:
    """The key sessions the athlete took out of the week (Skip this week): it no longer holds them."""
    gone = edits.skipped()
    if not gone:
        return []
    whole = edits.model_copy(update={"choices": []})
    return [s for s in week_sessions(settings, week, whole) if s.id in gone and s.key]


def _bad_nights(store: Store, settings: Settings, ready: dict[date, readiness.Readiness]) -> list[date]:
    """The days that began with a night much shorter than usual, very short or poorly scored (Today's warnings)."""
    if not ready:
        return []
    scores: dict[date, int] = {}
    for h in store.health():
        if h.day in ready and h.sleep_score is not None:
            scores.setdefault(h.day, h.sleep_score)
    out = []
    for day, r in sorted(ready.items()):
        if readiness.bad_night(r, scores.get(day), settings.readiness):
            out.append(day)
    return out


def seen(store: Store, monday: date, today: date) -> None:
    """The review of last week was opened: Today stops linking to it."""
    if monday == _last_monday(today) and store.state(SEEN_STATE) != monday.isoformat():
        store.set_state(SEEN_STATE, monday.isoformat())


def to_read(store: Store, today: date) -> Week | None:
    """The week whose review Today links to, or None."""
    monday = _last_monday(today)
    if today.weekday() >= LINK_DAYS or store.state(SEEN_STATE) == monday.isoformat() or store.schedule(monday) is None:
        return None
    found = season_with(store, monday)
    return next((w for w in found[1] if w.start == monday), None) if found else None


def _last_monday(today: date) -> date:
    return today - timedelta(days=today.weekday() + 7)
