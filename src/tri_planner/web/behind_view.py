"""What Today says about a sport well behind its plan (`behind_answers.py`, docs/design/screens/today.html: behind,
behind-used, behind-run): the question with what was done and what a priority takes from the other sports, the note
after the athlete's answer, and the note when running already goes on from what was done."""

from __future__ import annotations

from datetime import date, timedelta

from ..core.wording import hours_minutes
from ..planning.plan import run_resume
from ..planning.sessions import Sport, monday_of
from ..replanning import behind_answers
from ..replanning.adaptation import COUNT_WORDS, SPORT_NAMES
from ..replanning.behind_answers import Gain, Suggestion
from ..storage.store import Store
from ..training.pace_check import quiet_until
from ..training.sport_progress import Behind

DID = {Sport.SWIM: "swam", Sport.BIKE: "rode", Sport.RUN: "ran"}
THE = {Sport.SWIM: "the swim", Sport.BIKE: "the bike", Sport.RUN: "the run"}
ANSWERED = ("used", "kept", "no-fit")


def _done(b: Behind, today: date) -> str:
    """ "You swam 3 h 05 of the 7 h 20 planned over the last 3 weeks", to 5 minutes, or over 2 of the last 3 weeks when
    one of them says nothing (a race, days off)."""
    done, planned = (5 * round(m / 5) for m in (b.done, b.planned))
    n, since = len(b.weeks), (monday_of(today) - b.weeks[0]).days // 7
    return (
        f"You {DID[b.sport]} {hours_minutes(done) if done else 'none'} of the {hours_minutes(planned)} planned over "
        f"{f'the last {n}' if n == since else f'{n} of the last {since}'} weeks"
    )


def _more(g: Gain) -> tuple[str, str]:
    much = f"{g.least} to {g.most} min" if 0 < g.least < g.most else f"up to {g.most} min"
    if g.least == g.most:
        much = f"about {g.most} min"
    givers = " and ".join(THE[s] for s in g.givers) or "the other sports"
    return f"{much} more a week", f"taken from {givers}"


def _last(until: date) -> str:
    last = until - timedelta(days=1)
    return f"{last:%B} {last.day}"


def suggestion_view(s: Suggestion | None, today: date) -> dict | None:
    if s is None:
        return None
    name, (more, givers) = SPORT_NAMES[s.sport], _more(s.gain)
    n = s.priority.weeks
    return {
        "sport": s.sport.value,
        "value": f"{s.priority.start.isoformat()}/{s.sport.value}/{n}",
        "tag": f"Your call on the next {n} weeks" if n > 1 else "Your call on next week",
        "question": f"Give {name.lower()} priority until {_last(s.priority.until)}?",
        "reason": f"{_done(s.behind, today)}.",
        "effect": f"{name} gets {more}, {givers}. Your weeks get no longer, and what you missed isn't added on top.",
    }


def answered_view(store: Store, answer: str | None, today: date) -> dict | None:
    """The note after an answer (``answer`` is "used-swim"); None for anything else, or once it was undone."""
    how, _, value = (answer or "").rpartition("-")
    sport = next((s for s in (Sport.SWIM, Sport.BIKE) if s.value == value), None)
    if how not in ANSWERED or sport is None:
        return None
    name, again = SPORT_NAMES[sport], quiet_until(today)
    wait = f"The app won't ask again before {again:%b} {again.day}."
    if how == "kept":
        return {"title": f"{name} stays as planned", "text": wait, "week": None}
    if how == "no-fit":
        title = f"A priority for {name.lower()} doesn't fit your next weeks"
        return {"title": title, "text": f"Nothing changed. {wait}", "week": None}
    settings, start = store.settings(), monday_of(today) + timedelta(days=7)
    found = next((p for p in settings.priorities if p.sport == sport.value and p.holds(start)), None)
    if found is None or (g := behind_answers.gain(settings, found)) is None:
        return None
    more, givers = _more(g)
    return {
        "title": f"{name} has priority until {_last(found.until)}",
        "text": f"It gets {more} from Monday, {givers}.",
        "week": start.isoformat(),
    }


def running_view(store: Store, today: date) -> dict | None:
    """The note when next week's running goes on from what was done (`service.resume_running`)."""
    note = behind_answers.running_note(store, today)
    if note is None:
        return None
    week, b = note
    now, planned = (hours_minutes(5 * round(h * 12)) for h in (week.run_hours, week.run_hours + week.run_held))
    if b is not None:
        why = _done(b, today)
    else:
        resume = run_resume(store.settings(), week.start)
        ran = hours_minutes(5 * round(resume.ran * 12))
        why = f"You ran {ran} a week over the last {COUNT_WORDS.get(resume.weeks, resume.weeks)} weeks"
    return {
        "title": f"Next week's running is {now} instead of {planned}",
        "text": f"{why}, so running builds up again from there.",
        "week": week.start.isoformat(),
    }
