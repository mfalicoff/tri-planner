"""Whether a sport is falling behind its plan: its planned and done minutes over the last finished weeks.

`behind` reads the weeks the service gathers (`replanning/service.sport_weeks`) and names each sport well under its
plan (`Behind`), the one furthest behind first. It takes more than one short week: a sport is behind when it is short
over all the weeks together and in at least `SHORT_WEEKS` of them, by a share (`BEHIND_SHARE`) and by an amount that
matters (`BEHIND_MINUTES`). It says what happened, never why, and changes nothing.

Only weeks that can be judged are given to it: over, planned, with what was done known, and no race in them, nor days
off ill or injured or the return after them. The rule, its figures and their evidence are in
docs/training-science.md ("When a sport falls behind").
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from ..planning.sessions import Sport

# The finished weeks looked at.
WEEKS = 3
# A sport is behind when it is short in at least this many weeks, so one bad week never counts.
SHORT_WEEKS = 2
# Short: under this share of the planned minutes.
BEHIND_SHARE = 0.75
# And missing at least this many minutes a week on average, so a sport with little planned isn't behind over one
# short session.
BEHIND_MINUTES = 20

SPORTS = (Sport.SWIM, Sport.BIKE, Sport.RUN)


@dataclass(frozen=True)
class SportWeek:
    """A finished week's minutes per sport, by sport value ("run"): a brick as its ride and its run. ``planned`` holds
    the sports whose training is known, at 0 where the week planned none of it; the others say nothing."""

    monday: date
    planned: Mapping[str, float]
    done: Mapping[str, float]


@dataclass(frozen=True)
class Behind:
    sport: Sport
    # Minutes over the weeks looked at.
    planned: float
    done: float
    # The Mondays of the weeks looked at that say something of the sport, and of those it was short in, oldest first.
    weeks: tuple[date, ...]
    short: tuple[date, ...]

    @property
    def share(self) -> float:
        """The share of the planned minutes that was done."""
        return self.done / self.planned


def _short(planned: float, done: float) -> bool:
    return done < planned * BEHIND_SHARE


def behind(weeks: Sequence[SportWeek]) -> list[Behind]:
    """The sports behind their plan over ``weeks``, the smallest share done first."""
    out = []
    for sport in SPORTS:
        rows = [
            (w.monday, w.planned[sport.value], w.done.get(sport.value, 0.0))
            for w in sorted(weeks, key=lambda w: w.monday)
            if sport.value in w.planned
        ]
        short = tuple(monday for monday, planned, done in rows if _short(planned, done))
        if len(short) < SHORT_WEEKS:
            continue
        planned, done = sum(r[1] for r in rows), sum(r[2] for r in rows)
        if _short(planned, done) and planned - done >= BEHIND_MINUTES * len(rows):
            out.append(Behind(sport, planned, done, tuple(r[0] for r in rows), short))
    return sorted(out, key=lambda b: b.share)
