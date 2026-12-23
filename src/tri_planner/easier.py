"""Easier versions of a session: the same one easy, without a sport that is off, or the shortest it is worth doing.

For low readiness and the return from days off (`planner.py`) and the lighter days around a B race
(`tune_up_week.py`). Pure.
"""

from __future__ import annotations

from dataclasses import replace

from .races import SHORTEST_EASY, SHORTEST_SWIM
from .sessions import Intensity, Session, Sport
from .workouts import brick_run

# The easy version of a hard session, by sport.
EASY_NAMES = {
    Sport.SWIM: "Easy swim",
    Sport.BIKE: "Easy spin",
    Sport.RUN: "Easy run",
    Sport.BRICK: "Easy brick",
}


def easy_version(session: Session) -> Session:
    """The same session at easy intensity: same sport, length and slot rules, no longer a key session or a test."""
    return replace(
        session, name=EASY_NAMES.get(session.sport, session.name), intensity=Intensity.EASY, key=False, test=False
    )


def _sports_of(sport: Sport) -> frozenset[str]:
    """The sports a session uses, as days off name them: a brick is a ride and a run."""
    return frozenset({"bike", "run"}) if sport is Sport.BRICK else frozenset({sport.value})


def _without(s: Session, out: frozenset[str] | set[str]) -> Session | None:
    """A session with some sports off: None when it is one of them, and a brick the ride or the run that is left."""
    left = _sports_of(s.sport) - set(out)
    if left == _sports_of(s.sport):
        return s
    if not left:
        return None
    run = min(s.minutes, brick_run(s.minutes))
    if "bike" in left:
        name = "Long ride" if s.long else "Endurance ride"
        s = replace(s, sport=Sport.BIKE, name=name, minutes=(s.minutes - run) // 5 * 5, intensity=Intensity.EASY)
    else:
        s = replace(s, sport=Sport.RUN, name="Easy run", minutes=run, intensity=Intensity.EASY, long=False, key=False)
    return replace(s, rehearsal=False, variant=0, work=0, trade_off="")


# The library's interval sessions have at least this priority (`races.triathlon_sessions`), easy in a recovery week too.
INTERVALS = 50


def _eased(s: Session) -> Session:
    """A session for the easy days of a return: easy, not long, and a brick only its ride. Strength as it is."""
    if not s.endurance:
        return s
    s = _without(s, {"run"}) if s.sport is Sport.BRICK else s
    assert s is not None
    if s.intensity is Intensity.EASY and not (s.long or s.key or s.sport is Sport.RUN or s.priority >= INTERVALS):
        return s
    return replace(
        easy_version(s), long=False, rehearsal=False, eve=False, variant=0, work=0, commute=False, trade_off=""
    )


def _least(s: Session) -> int:
    """The shortest a session of a return is worth doing."""
    if s.sport is Sport.SWIM:
        return min(s.minutes, SHORTEST_SWIM)
    return min(s.minutes, SHORTEST_EASY.get(s.sport, 30 if s.sport is Sport.BRICK else 20))
