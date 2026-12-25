"""What Today says about a suggested threshold (`pace_check.py`, docs/design/screens/today.html: new-paces,
paces-explained, paces-used): the question with its reason, what would change, and the athlete's answers. Pure."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from ..core.settings import Settings
from ..core.zones import format_pace, run_pace_shown, run_pace_unit, swim_pace_text
from ..planning.plan import season
from ..planning.races import GoalCheck, estimate, format_goal, goal_check, race_type
from ..planning.sessions import Sport, Week
from ..training.pace_check import FIELDS, Evidence, Explained, Suggestion, quiet_until, with_value

NAMES = {Sport.SWIM: "CSS", Sport.BIKE: "FTP", Sport.RUN: "run threshold"}
TARGETS = {Sport.SWIM: "CSS pace", Sport.BIKE: "your power targets", Sport.RUN: "your pace targets"}
SESSIONS = {Sport.SWIM: "threshold swims", Sport.BIKE: "hard rides", Sport.RUN: "hard runs"}
WHAT = {Sport.SWIM: "swim pace", Sport.BIKE: "bike power", Sport.RUN: "run pace"}


def value_text(settings: Settings, sport: Sport, value: int) -> str:
    """ "1:54 /100 m", "245 W", "4:45 /km"."""
    if sport is Sport.BIKE:
        return f"{value} W"
    if sport is Sport.SWIM:
        return swim_pace_text(settings, value)
    return f"{format_pace(run_pace_shown(settings, value))} {run_pace_unit(settings)}"


def _off_text(settings: Settings, sport: Sport, off: float) -> str:
    n = max(1, round(off))
    if sport is Sport.BIKE:
        return f"{n} W"
    unit = settings.pool.pace_unit if sport is Sport.SWIM else run_pace_unit(settings)
    return f"{n} s per {unit.removeprefix('/')}"


def _day(day: date) -> str:
    return f"{day:%b} {day.day}"


def _join(items: Sequence[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _count(sport: Sport, off: int, of: int) -> str:
    which = f"{off} of your last {of}" if off < of else f"your last {of}"
    return f"{which} {SESSIONS[sport]}"


def _left_out(sessions: Sequence[Evidence]) -> str:
    """ "Feb 10 (in heat) and Feb 17 (after a bad night)"."""
    return _join([f"{_day(e.day)} ({e.why.value})" for e in sessions if e.why is not None])


def _goal(before: GoalCheck | None, after: GoalCheck | None, settings: Settings) -> str:
    """What the new threshold does to the goal, when it changes whether the goal is in reach, or it stays out."""
    if after is None or before is None:
        return ""
    goal = format_goal(settings.goal_seconds, short=True)
    if after.out_of_reach:
        realistic = format_goal(after.realistic_seconds, short=True)
        verb = "stays" if before.out_of_reach else "is then"
        return f"Your goal of {goal} {verb} out of reach: about {realistic} is realistic."
    return f"Your goal of {goal} is then within reach." if before.out_of_reach else ""


def suggestion_view(
    settings: Settings, s: Suggestion, today: date, weeks: Sequence[Week], test_next_week: bool, watch: bool
) -> dict:
    """The card on Today. ``test_next_week`` is whether a test fits next week, ``watch`` whether workouts are sent."""
    sport, off = s.sport, s.off_target
    new = with_value(settings, s, today)
    race = race_type(settings)
    verb = "beat" if s.faster else "missed"
    reason = f"You {verb} {TARGETS[sport]} in {_count(sport, len(off), len(s.sessions))}, by about "
    reason += (
        f"{_off_text(settings, sport, s.off)}. Your {NAMES[sport]} is {value_text(settings, sport, s.current)} now."
    )
    if s.capped:
        reason += " The app changes it only a little at a time; a test would show if it is more."

    was, then = (format_goal(estimate(race, x).seconds) for x in (settings, new))
    follow = ["your targets from today on", *(["the workouts on your watch"] if watch else [])]
    effect = f"{_join([*follow, 'the race estimate'])} change with it"
    effect = effect[0].upper() + effect[1:] + (f" ({was} becomes {then})." if was != then else ".")

    notes = []
    if s.faster and s.effort_known:
        notes.append("Your heart rate stayed where those targets ask for it.")
    elif s.faster:
        notes.append("The app can't tell how hard they felt. Use it only if they felt no harder than usual.")
    elif s.unknown:
        notes.append(f"Not known for all of them, so it could still explain a miss: {_join(s.unknown)}.")
    if s.left_out:
        notes.append(f"Not counted: {_left_out(s.left_out)}.")
    if not test_next_week and (test := next((w for w in weeks if w.test and w.start > today), None)) is not None:
        notes.append(f"The next tests are in week {test.number}.")
    return {
        "kind": "suggestion",
        "sport": sport.value,
        "value": s.value,
        "tag": f"Your call on {WHAT[sport]}",
        "question": f"Use {value_text(settings, sport, s.value)} as your {NAMES[sport]} from now on?",
        "reason": reason,
        "effect": effect,
        "goal": _goal(
            goal_check(race, settings, season(settings), today), goal_check(race, new, season(new), today), settings
        ),
        "notes": " ".join(notes),
        "use": f"Use {value_text(settings, sport, s.value).split(' /')[0]}",
        "keep": f"Keep {value_text(settings, sport, s.current).split(' /')[0]}",
        "test": test_next_week,
    }


def explained_view(settings: Settings, e: Explained) -> dict:
    """The note when the days explain the misses: the threshold stays."""
    count = _count(e.sport, len(e.missed), len(e.sessions))
    verb = "don't" if len(e.left_out) > 1 else "doesn't"
    return {
        "kind": "explained",
        "sport": e.sport.value,
        "title": f"Your {NAMES[e.sport]} stays at {value_text(settings, e.sport, e.current)}",
        "text": f"You missed {TARGETS[e.sport]} in {count}. {_left_out(e.left_out)} {verb} count, "
        "since that alone can slow you down.",
    }


# What Today says after an answer: the query value, by what the athlete chose.
ANSWERED = ("used", "kept", "test", "no-test", "failed", "refused")
# Why the last suggested threshold the athlete chose to use was refused (`plans.Refused`), for Today to say.
REFUSED_STATE = "pace_refused"


def answered_view(settings: Settings, answer: str | None, today: date, refused: str | None = None) -> dict | None:
    """The note after an answer (``answer`` is "used-swim"); None for anything else. ``refused``: why the save was
    refused, for "refused"."""
    how, _, name = (answer or "").rpartition("-")
    sport = next((s for s in FIELDS if s.value == name), None)
    value = getattr(settings, FIELDS[sport]) if sport else None
    if how not in ANSWERED or sport is None or not value:
        return None
    shown, name = value_text(settings, sport, value), NAMES[sport]
    again = _day(quiet_until(today))
    if how == "used":
        title, text = f"Your {name} is now {shown}", "Your targets from today on and the race estimate use it."
    elif how == "kept":
        title = f"Your {name} stays at {shown}"
        text = f"The app won't ask again before {again}, and then only about sessions done after today."
    elif how == "test":
        title = f"Next week has a {sport.value} test"
        text = f"It takes the place of that week's hard {sport.value} session. Until then your {name} stays at {shown}."
    elif how == "no-test":
        title, text = "The test doesn't fit next week", f"Nothing changed: your {name} is still {shown}."
    elif how == "refused":
        title = f"Your {name} is still {shown}"
        text = refused or "The new one can't be used with your plans as they are, so nothing changed."
    else:
        title = f"Your {name} is still {shown}"
        text = "The plan couldn't be made with the new one, so nothing changed. Try again in a moment."
    return {"title": title, "text": text, "settings": how in ("used", "kept")}
