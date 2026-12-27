"""What Today says about a bigger hard set next week (`step_up_answers.py`, docs/design/screens/today.html: step-up,
step-up-used): the question with its reason, what it takes, and the note after the athlete's answer."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from ..core.settings import Settings
from ..planning.plan import race_pace, season
from ..planning.planner import ChangeKind, Rule, week_sessions
from ..planning.sessions import Sport, monday_of
from ..planning.workouts import Part, Step, amount, for_session, listed, stepped
from ..replanning.step_up_answers import StepUp
from ..storage.store import Store
from ..training.pace_check import quiet_until

SESSION = {Sport.SWIM: "swim", Sport.BIKE: "ride", Sport.RUN: "run"}
HELD = {Sport.SWIM: "pace", Sport.BIKE: "power", Sport.RUN: "pace"}
ANSWERED = ("used", "kept", "no-fit")


def _set(steps: Sequence[Step], settings: Settings, day: date) -> tuple[str, str]:
    """A hard set's work and what it is at: ("5 × 12 min", "of sweet spot"), ("7 × 200 m", "at CSS"), and a pyramid's
    efforts one by one ("5, 6, 8, 6 and 5 min", "of threshold")."""
    step = max(steps, key=lambda s: (s.target.high if s.target else 0, s.repeats * s.seconds))
    at = step.label if step.label.startswith("at ") else f"of {step.label}"
    if pyramid := stepped(list(steps)):
        return listed(pyramid[0]), at
    one = amount(step, step.seconds, step.target, settings, race_pace(settings, day))
    return (f"{step.repeats} × {one}" if step.repeats > 1 else one), at


def _short(work: str) -> str:
    """ "5 × 12" for "5 × 12 min", as the buttons say it, and "5, 6, 8, 6 and 5" for a pyramid. A distance and a
    single block keep their unit."""
    return work.removesuffix(" min") if "×" in work or " and " in work else work


def suggestion_view(settings: Settings, s: StepUp) -> dict:
    sport, noun = s.sport, SESSION[s.sport]
    (before, at), (after, _) = (_set(x, settings, s.week.start) for x in (s.bigger.before, s.bigger.after))
    n = len(s.sessions)
    efforts = [str(d.effort) for d in s.sessions]
    rated = ", ".join(efforts[:-1]) + f" and {efforts[-1]}"
    which = f"your last {n} hard {noun}s" if s.running else f"{n} of your latest hard {noun}s"
    was = _short(before) if after.endswith(" min") and before.endswith(" min") else before
    return {
        "sport": sport.value,
        "value": f"{s.week.start.isoformat()}/{s.bigger.session.id}/{s.bigger.extra}",
        "question": f"Do {after} {at} next week instead of {was}?",
        "reason": f"You were on target in {which}, and rated them {rated} out of 10. "
        f"A hard {noun} is meant to feel like 8.",
        "effect": f"The {noun} gets {s.bigger.extra} min longer, at the same {HELD[sport]}. "
        "No other session is dropped or shortened for it.",
        "use": f"Do {_short(after)}",
        "keep": f"Keep {_short(before)}",
    }


def answered_view(store: Store, settings: Settings, answer: str | None, today: date) -> dict | None:
    """The note after an answer (``answer`` is "used-bike"); None for anything else, or once it was undone."""
    how, _, name = (answer or "").rpartition("-")
    sport = next((s for s in SESSION if s.value == name), None)
    if how not in ANSWERED or sport is None:
        return None
    again = quiet_until(today)
    wait = f"The app won't ask again before {again:%b} {again.day}, and then only about sessions done after today."
    if how == "kept":
        return {"title": f"Next week's hard {SESSION[sport]} stays as it is", "text": wait, "week": None}
    if how == "no-fit":
        return {"title": "The bigger set doesn't fit next week", "text": f"Nothing changed. {wait}", "week": None}
    monday = monday_of(today) + timedelta(days=7)
    week = next((w for w in season(settings) if w.start == monday), None)
    if week is None:
        return None
    edits = store.edits(monday)
    extra = {c.session: c.extra for c in edits.active(ChangeKind.HARDER) if c.rule is Rule.STEP_UP}
    found = next((s for s in week_sessions(settings, week, edits) if s.id in extra and s.sport is sport), None)
    if found is None:
        return None
    workout = for_session(found, None, settings.swim_css_s_per_100m, settings.pool)
    work, _ = _set([s for s in workout.steps if s.part is Part.MAIN], settings, monday)
    name = found.name if found.name.split()[0].isupper() else found.name[:1].lower() + found.name[1:]
    verb = "are" if found.name.split(" (")[0].endswith("s") else "is"
    return {
        "title": f"Next week's {name} {verb} {work}",
        "text": f"The {SESSION[sport]} is {extra[found.id]} min longer, at the same {HELD[sport]}.",
        "week": monday.isoformat(),
    }
