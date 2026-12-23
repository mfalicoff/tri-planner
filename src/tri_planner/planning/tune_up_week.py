"""A week's sessions with its races on the way (`tune_ups.py`): the sessions a C race takes the place of, the week
shaped to a B race's lighter days (`fit`), and the sessions done or over when a race changes midweek, which stay as they
were (`stand`). The rules and their sources are in docs/training-science.md ("Races on the way"). Pure.

What stays as it was when a race or a counted activity changes midweek is kept with the week (`planner.Raced`).
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import replace

from ..core.settings import RacePriority, Settings, TuneUpRace
from .easier import _eased, _least
from .plan import season
from .races import shortest, to_target
from .sessions import Intensity, Session, Sport, Week
from .tune_ups import LIGHT_MOST, LightDay, _date, in_week, legs, light_days, raced_minutes
from .workouts import brick_run

# A leg at least this share of the week's long session is that long session (as `planner.LONG_SHARE`).
LONG_SHARE = 0.9
SPORT_ORDER = (Sport.BIKE, Sport.RUN, Sport.SWIM)


# No session stood: the week was planned before it began.
NONE_STOOD: dict[str, int] = {}


def fit(
    settings: Settings, week: Week, sessions: list[Session], stood: dict[str, int] = NONE_STOOD, first_open: int = 0
) -> tuple[list[Session], dict[str, dict[Sport, Session]]]:
    """The week's sessions with its races: each C race in the place of the sessions it stands for, and the week shaped
    to a B race's lighter days. With them, what each C race took the place of, by its id and sport.

    ``stood``: the sessions done or over when the week's inputs last changed (`planner.Raced`), which stay as they were,
    each with the minutes it had lost (`without_minutes`), and ``first_open`` the first day still open then."""
    took: dict[str, dict[Sport, Session]] = {}
    if not settings.tune_ups:
        return sessions, took
    for race in in_week(settings, week.start):
        if race.priority is RacePriority.C:
            before = sessions
            sessions, took[race.id] = _through(settings, race, sessions, stood)
            lost = [s for s in before if s.test and s in took[race.id].values()]
            sessions = _noted(sessions, _no_tests(settings, week, lost, f"{race.name} takes its place", race.name))
    if light := light_days(settings, week.start):
        sessions = _lighter(settings, week, light, sessions, stood, first_open)
    return sessions, took


def stand(
    sessions: list[Session], stood: list[Session], as_changed: Collection[str] = (), apart: Collection[str] = ()
) -> tuple[list[Session], dict[str, int]]:
    """The week's sessions with those in ``stood`` (done, or over, when its races or other activities changed) as they
    were, each in the place of the planned one it was: of its name, else its id, among those of its sport no harder nor
    longer than it. One with no match is on top. A planned session whose id one of them has gets a new id.
    ``as_changed``: the sessions a rule made easier, which stay in the place of their id. ``apart``: planned sessions
    that none of them was.

    With them, by id, the minutes an easy one had lost by then to a race or activity longer than what it replaced."""

    def weight(s: Session) -> int:
        return 2 if s.long else 1 if s.hard or s.test or s.key else 0

    def ride(s: Session) -> Sport:
        return Sport.BIKE if s.sport is Sport.BRICK else s.sport

    left, out = [s for s in sessions if s.id not in apart], []
    for was in stood:
        kept = was.id in as_changed or was.swapped_from or was.switched_from
        mine = [s for s in left if (s.id == was.id if kept else ride(s) is ride(was) and weight(s) <= weight(was))]
        place = min(
            mine,
            key=lambda s: (s.name != was.name, weight(was) - weight(s), s.id != was.id, abs(s.minutes - was.minutes)),
            default=None,
        )
        if place is not None:
            left.remove(place)
        if place is not None and was.swapped_from:
            was = place  # a day away's version is made from the planned session (`planner.away_swaps`)
        out.append((place, replace(was, trade_off=place.trade_off if place is not None else "")))
    ids = {s.id for s in [*sessions, *stood]}
    held = {s.id for s in stood}
    lost = {
        was.id: max(place.minutes - was.minutes, 0)
        if place is not None and place.sport is was.sport and not (place.key or place.long)
        else 0
        for place, was in out
    }
    at = {id(place): was for place, was in out if place is not None}
    week = []
    for s in sessions:
        if id(s) in at:
            week.append(at[id(s)])
        elif s.id in held:
            new = next(i for n in range(1, 99) if (i := f"{s.sport.value}-{n}") not in ids)
            ids.add(new)
            week.append(replace(s, id=new))
        else:
            week.append(s)
    return week + [was for place, was in out if place is None], lost


def _through(
    settings: Settings, race: TuneUpRace, sessions: list[Session], stood: dict[str, int]
) -> tuple[list[Session], dict]:
    """A race trained through: each of its sports takes the place of that sport's long session when it is about as long
    (a ride and a run together, or a long ride alone, of the long brick), else of its hard session (a test, in a test
    week), else of an easy one; never of one that stood (`stand`). Minutes over the session's come off the sport's easy
    ones, as for a club session (`planner.count_activities`). The race rehearsal is never replaced."""
    left, took = list(sessions), {}
    todo = legs(settings, race)
    brick = next((s for s in left if s.sport is Sport.BRICK and s.long and not s.rehearsal and s.id not in stood), None)
    ride = todo.get(Sport.BIKE, 0)
    if brick is not None and ride:
        alone = brick.minutes - brick_run(brick.minutes)
        if ride + todo.get(Sport.RUN, 0) >= LONG_SHARE * (brick.minutes if Sport.RUN in todo else alone):
            left.remove(brick)
            over = ride + todo.get(Sport.RUN, 0) - brick.minutes
            for sport in (Sport.BIKE, Sport.RUN):
                if todo.pop(sport, None):
                    took[sport] = brick
            left = without_minutes(left, Sport.BIKE, over, stood)
    for sport, took_minutes in todo.items():
        pool = [s for s in left if s.sport is sport and not s.rehearsal and s.id not in stood]
        long = next((s for s in pool if s.long), None)
        if long is not None and took_minutes >= LONG_SHARE * long.minutes:
            chosen = long
        else:
            short = [s for s in pool if not s.long]
            alike = [s for s in short if s.test or s.hard] or [s for s in pool if s.key and not s.long] or short
            if not alike:
                continue
            chosen = min(alike, key=lambda s: (abs(s.minutes - took_minutes), s.id))
        left.remove(chosen)
        took[sport] = chosen
        left = without_minutes(left, sport, took_minutes - chosen.minutes, stood)
    return left, took


def without_minutes(
    sessions: list[Session], sport: Sport, over: int, stood: dict[str, int] = NONE_STOOD
) -> list[Session]:
    """The sessions with ``over`` minutes off the sport's easy ones, longest first; one cut below its shortest useful
    length goes. Those in ``stood`` keep theirs, and the minutes they had already lost count: they are used up here, so
    that nothing comes off twice."""
    left = list(sessions)
    for s in left:
        if s.sport is sport and over > 0 and stood.get(s.id):
            used = min(over, stood[s.id])
            stood[s.id] -= used
            over -= used
    easies = [s for s in left if s.sport is sport and not s.key and not s.long and s.id not in stood]
    for easy in sorted(easies, key=lambda s: -s.minutes):
        if over <= 0:
            break
        cut = min(over, easy.minutes)
        over -= cut
        i = left.index(easy)
        if easy.minutes - cut < shortest(easy):
            left.pop(i)
        else:
            left[i] = replace(easy, minutes=easy.minutes - cut)
    return left


def _lighter(
    settings: Settings,
    week: Week,
    light: dict[int, LightDay],
    sessions: list[Session],
    stood: dict[str, int],
    first_open: int,
) -> list[Session]:
    """The week's sessions for a B race's lighter days. The days left take the long sessions a free weekend day holds
    (the ride first) and a hard session or test for every two other days (tests first; bike, run, then swim). The rest
    is easy, or goes when the week's hours can't hold it. What stood (`stand`) stays as it was and counts in the hours,
    and only the days from ``first_open`` are left."""
    held = [s for s in sessions if s.id in stood]
    ahead = [s for s in sessions if s.id not in stood]
    days = range(max(week.first_day, first_open), 7)
    free = [d for d in days if d not in light]
    longs = sorted((s for s in ahead if s.long), key=lambda s: (not s.rehearsal, s.sport is Sport.RUN))
    kept = longs[: sum(1 for d in free if d >= 5)]
    hard = [s for s in ahead if s.endurance and not s.long and s.intensity is not Intensity.EASY]
    hard.sort(key=lambda s: (not s.test, SPORT_ORDER.index(s.sport)))
    kept += hard[: math.ceil(max(len(free) - len(kept), 0) / 2)]
    most = LIGHT_MOST if len(free) <= 2 else 90
    strength = [s for s in sessions if s.sport is Sport.STRENGTH]
    lifted = [s for s in held if s.sport is Sport.STRENGTH]
    whole = sum(1 for d in range(week.first_day, 7) if d not in light)
    lifts = max(round(len(strength) * whole / 7), 1 if whole > 2 else 0, len(lifted))
    lifts = min(lifts, len(lifted) + len(free))
    to_lift = [s for s in strength if s not in lifted][: lifts - len(lifted)]

    def easy(s: Session) -> Session:
        s = _eased(s)
        return replace(s, minutes=min(s.minutes, LIGHT_MOST if s.sport is Sport.RUN else most))

    firm = [s for s in ahead if s in kept]
    rest = [easy(s) for s in ahead if s.endurance and s not in kept]
    target = max(week.hours * 60 - raced_minutes(settings, week.start), 0) if not week.paused else None
    if target is None:
        target = (week.sized or week.hours) * 60 * (week.lighter or 1.0)  # its days off come off after
    target = max(target - sum(s.minutes for s in held if s.endurance), 0)
    # One over an hour needs a day that isn't lighter, one a sport a day, with two to spare.
    for sport in SPORT_ORDER:
        fits = max(len(free) - sum(1 for s in firm if s.sport is sport) - 2, 0)
        over = [s for s in rest if s.sport is sport and s.minutes > LIGHT_MOST][fits:]
        rest = [replace(s, minutes=LIGHT_MOST) if s in over else s for s in rest]
    # Fewer sessions before shorter ones: two on a free day, one on a lighter one, and none under its shortest.
    room = 2 * len(free) + sum(1 for d in days if d in light and light[d].when != "race")

    def least() -> int:
        return sum(s.minutes for s in firm) + sum(_least(s) for s in rest)

    while len(rest) > 1 and (least() > target or len(firm) + len(rest) > room):
        doubled = [s for s in rest if any(o is not s and o.sport is s.sport for o in firm + rest)]
        rest.remove(min(doubled or rest, key=lambda s: (s.priority, s.minutes)))
    spare = target - sum(s.minutes for s in firm)
    easies = sum(s.minutes for s in rest)
    if easies > max(spare, 0):
        rest = [
            replace(s, minutes=max(_least(s), int(s.minutes * max(spare, 0) / easies // 5) * 5), work=0) for s in rest
        ]
    out = to_target(firm + rest, target, lambda s: LIGHT_MOST)
    by_id = {s.id: s for s in [*held, *out, *to_lift]}
    out = [by_id[s.id] for s in sessions if s.id in by_id]
    race = next(iter(light.values())).race
    notes = _no_tests(
        settings, week, [s for s in hard if s.test and s not in kept], f"the days around {race} are lighter", race
    )
    if gone := [s for s in longs if s not in kept]:
        names = " and ".join("no brick" if s.sport is Sport.BRICK else f"no {s.name.lower()}" for s in gone)
        notes.append(
            f"This week has {names}: the days around {race} are lighter, and the main plan goes on after them."
        )
    if lifts < len(strength):
        said = (
            f"{lifts} strength {'session' if lifts == 1 else 'sessions'}, not {len(strength)},"
            if lifts
            else "No strength"
        )
        notes.append(f"{said} this week: {race} comes first.")
    return _noted(out, notes)


def _no_tests(settings: Settings, week: Week, lost: list[Session], why: str, race: str) -> list[str]:
    """Why a test week misses tests, and when the next test week is: test weeks don't move for a race."""
    if not lost:
        return []
    names = " or ".join(f"{s.sport.value}" for s in lost)
    later = next((w for w in season(settings) if w.test and w.start > week.start), None)
    when = f" The next test week is week {later.number}, from {_date(later.start)}." if later else ""
    return [f"No {names} test this week: {why}.{when}"]


def _noted(sessions: list[Session], notes: list[str]) -> list[Session]:
    """The notes as a Trade-offs line, on the week's first session (`Session.trade_off`)."""
    if not notes or not sessions:
        return sessions
    first, *others = sessions
    return [replace(first, trade_off=" ".join([first.trade_off, *notes]).strip()), *others]
