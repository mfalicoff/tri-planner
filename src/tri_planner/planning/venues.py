"""Where a session can happen: at home, at the pool, gym or indoor track, in open water or where the athlete is away,
when each is open, and the trips between them.

- **At home**: the home trainer and treadmill only in the home training hours (`place_ranges`, `home_hours_words`),
  preferred there over the gym, whose bikes and treadmills count only when ticked (`indoor_places`,
  `options.AWAY_FROM_HOME`). Strength is at home without a gym.
- **Trips** to the pool, gym or track, around a session there and between places (`session_place`, `travel_between`,
  `trip_minutes`; `trade_offs.travel_notes` says so).
- **Days away from home**: only what is there counts (`ScheduleRequest.away`, `place_ranges`), and a session's
  version for them goes instead (`ScheduleRequest.swaps`, `options.SWAP_COST`).
- **A brick** is indoors only when its run off the bike is too, else that run meets the forecast
  (`brick_run_outdoors`, `Placement.outdoor_spans`).

`closed` says why a session can't happen in a window at all. The names the athlete gave their places are
`places.py`'s. Pure.
"""

from __future__ import annotations

from ..core.settings import DAY_FULL, Facility, Settings, TimeRange, Window, format_ranges
from ..core.wording import format_clock
from .races import BODY_WEIGHT
from .sessions import Session, Sport
from .week_types import Placement, clock, minute_of
from .workouts import brick_run


def _merged(ranges: list[TimeRange]) -> list[TimeRange]:
    out: list[TimeRange] = []
    for r in sorted(ranges, key=lambda r: r.start):
        if out and r.start <= out[-1].end:
            if r.end > out[-1].end:
                out[-1] = TimeRange(start=out[-1].start, end=r.end)
        else:
            out.append(r)
    return out


def place_ranges(
    settings: Settings,
    day: int,
    span: TimeRange,
    sport: Sport,
    indoor: bool,
    away: frozenset[str] | None = None,
    body_weight: bool = False,
) -> list[TimeRange]:
    """Where in ``span`` a session can happen: outdoors anywhere in it; at a pool, gym or track only while open;
    at home (trainer, treadmill) only in the home training hours (`Settings.home_ranges`, any time without them).
    Strength without any gym is body weight at home, any time. Empty: it can't happen there that way.

    On a day ``away`` from home only what is there counts, at any time in the window: a pool, a gym, a treadmill,
    an indoor bike, running outdoors, the athlete's own bike. Body-weight strength needs nothing."""
    if away is not None:
        return [span] if _away_can(away, sport, indoor, body_weight) else []
    if sport is Sport.SWIM:
        return settings.open_ranges(day, span, Facility.POOL) if indoor else []
    if sport is Sport.STRENGTH:
        if not indoor:
            return []
        return settings.open_ranges(day, span, Facility.GYM) if settings.has_gym else [span]
    if not indoor:
        return [span]
    kit = settings.home_treadmill if sport is Sport.RUN else settings.home_trainer  # a ride or brick: the trainer
    home = settings.home_ranges(day, span) if kit else []
    away_from_home = [r for f in indoor_places(settings, sport) for r in settings.open_ranges(day, span, f)]
    return _merged(home + away_from_home)


def indoor_places(settings: Settings, sport: Sport) -> tuple[Facility, ...]:
    """The places away from home an indoor run, ride or brick can use: the indoor track for a run, and the gym only
    with the equipment the athlete ticked for it (`Settings.gym_bikes`, `Settings.gym_treadmills`), never assumed."""
    if sport is Sport.RUN:
        return (Facility.TRACK, Facility.GYM) if settings.gym_treadmills else (Facility.TRACK,)
    return (Facility.GYM,) if settings.gym_bikes else ()


def at_home(settings: Settings, day: int, sport: Sport, indoor: bool, away: frozenset[str] | None = None) -> bool:
    """Whether an indoor run, ride or brick on ``day`` can use the home treadmill or trainer."""
    if not indoor or away is not None:
        return False
    if sport is Sport.RUN:
        return settings.home_treadmill
    return sport in (Sport.BIKE, Sport.BRICK) and settings.home_trainer


def indoor_place(settings: Settings, p: Placement) -> Facility | None:
    """Where an indoor run, ride or brick at home happens: None on the home treadmill or trainer (it fits the home
    training hours), else the indoor track or gym open over its whole time, the place `place_ranges` let it go
    (MAZ-446: a 6:00 ride before home training starts is at the gym). None too when nothing else is open then."""
    sport = p.session.sport
    if not p.indoor or p.away or sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return None
    start, end = minute_of(p.start), minute_of(p.start) + p.minutes
    return _indoor_facility(settings, sport, p.day, start, end)


def _indoor_facility(settings: Settings, sport: Sport, day: int, start: int, end: int) -> Facility | None:
    """`indoor_place` for an indoor run, ride or brick at home from ``start`` to ``end``."""
    span = TimeRange(start=clock(start), end=clock(min(end, 24 * 60 - 1)))

    def covers(ranges: list[TimeRange]) -> bool:
        return any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in ranges)

    if at_home(settings, day, sport, True) and covers(settings.home_ranges(day, span)):
        return None
    return next((f for f in indoor_places(settings, sport) if covers(settings.open_ranges(day, span, f))), None)


def session_place(
    settings: Settings,
    away: dict[int, frozenset[str]] | None,
    s: Session,
    day: int,
    start: int,
    minutes: int,
    indoor: bool,
) -> Facility | None:
    """Where a session happens, for the travel to it: the pool or open water for a swim, the gym for strength
    (body weight is at home), the indoor track or gym for an indoor run or ride that isn't on the home
    treadmill or trainer (`indoor_place`); None at home, outdoors from the door, and on a day
    away, which keeps its own places."""
    if (away and day in away) or not minutes:
        return None
    if s.sport is Sport.SWIM:
        return Facility.OPEN_WATER if s.open_water and not indoor else Facility.POOL
    if s.sport is Sport.STRENGTH:
        body_weight = bool(s.swapped_from) or s.name == BODY_WEIGHT
        return Facility.GYM if settings.has_gym and not body_weight else None
    if not indoor:
        return None
    return _indoor_facility(settings, s.sport, day, start, start + minutes)


def travel_between(settings: Settings, a: Facility | None, b: Facility | None) -> int:
    """Minutes to get from place ``a`` to place ``b`` (None: home or the door): nothing within one building, else
    home from ``a`` and on to ``b``."""
    if settings.building(a) == settings.building(b):
        return 0
    return settings.travel_to(a) + settings.travel_to(b)


def placement_place(settings: Settings, p: Placement) -> Facility | None:
    """`session_place` of a placement."""
    if p.away:
        return None
    return session_place(settings, None, p.session, p.day, minute_of(p.start), p.minutes, p.indoor)


def home_hours_words(
    settings: Settings, session: Session, day: int, start: int, end: int, away: dict[int, frozenset[str]] | None = None
) -> str | None:
    """ "home training hours are 7:00–21:00" when a run, ride or brick could use the home treadmill or trainer but
    ``start``–``end`` (minutes after midnight) is outside the home training hours that day; None otherwise."""
    if not at_home(settings, day, session.sport, True, (away or {}).get(day)):
        return None
    hours = settings.home_on(day)
    if hours is None or any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in hours):
        return None
    if not hours:
        return f"no home training on {DAY_FULL[day]}"
    return f"home training hours are {format_ranges(hours)}"


def _away_can(there: frozenset[str], sport: Sport, indoor: bool, body_weight: bool) -> bool:
    if not there:  # nothing to train with: no training
        return False
    if sport is Sport.SWIM:
        return indoor and "pool" in there
    if sport is Sport.STRENGTH:
        return indoor and (body_weight or "gym" in there)
    run = ("treadmill" in there) if indoor else ("run_outdoors" in there)
    bike = ("indoor_bike" in there) if indoor else ("bike" in there)
    if sport is Sport.RUN:
        return run
    if sport is Sport.BIKE:
        return bike
    return bike and (run or "run_outdoors" in there)  # a brick: the ride, then the run (outdoors after an indoor ride)


def session_ranges(
    settings: Settings, away: dict[int, frozenset[str]] | None, s: Session, day: int, span: TimeRange, indoor: bool
) -> list[TimeRange]:
    """`place_ranges` for a session on a day of a week with days ``away`` (`ScheduleRequest.away`). A swim outdoors is
    in open water, in the hours its version carries (`Session.water`), never on a day away."""
    if s.sport is Sport.SWIM and not indoor:
        lo, hi = minute_of(span.start), minute_of(span.end)
        here = [(max(a, lo), min(b, hi)) for d, a, b in s.water if d == day and not (away and day in away)]
        return [TimeRange(start=clock(a), end=clock(b)) for a, b in here if a < b]
    body_weight = bool(s.swapped_from) or s.name == BODY_WEIGHT
    return place_ranges(settings, day, span, s.sport, indoor, (away or {}).get(day), body_weight)


def brick_run_outdoors(
    settings: Settings,
    away: dict[int, frozenset[str]] | None,
    s: Session,
    day: int,
    start: int,
    minutes: int,
    indoor: bool,
) -> bool:
    """Whether an indoor brick's run off the bike (its last `workouts.brick_run` minutes from ``start``) is outdoors:
    no home treadmill in its home training hours, no open gym or track, nor a treadmill on a day away. A brick is
    indoors only when both its parts are."""
    if s.sport is not Sport.BRICK or not indoor or not minutes:
        return False
    end = start + minutes
    run = (end - brick_run(minutes), end)
    ranges = place_ranges(
        settings, day, TimeRange(start=clock(run[0]), end=clock(run[1])), Sport.RUN, True, (away or {}).get(day)
    )
    return not any(
        minute_of(r.start) <= run[0] and (run[1] <= minute_of(r.end) or r.end == clock(run[1])) for r in ranges
    )


def trip_minutes(settings: Settings) -> tuple[int, ...]:
    """The trips a session can start after, from the end of something fixed: none, and each place's travel time."""
    return (0, *sorted({m for m in settings.travel_minutes.values() if m > 0}))


# What a session needs that a day away may not have, in "no pool where you are".
AWAY_NEEDS = {Sport.SWIM: "pool", Sport.STRENGTH: "gym", Sport.RUN: "treadmill or running", Sport.BIKE: "bike"}
FACILITY_NAMES = {
    Facility.POOL: "pool",
    Facility.GYM: "gym",
    Facility.TRACK: "track",
    Facility.OPEN_WATER: "open water",
}


def closed(
    settings: Settings, session: Session, day: int, window: Window, away: dict[int, frozenset[str]] | None = None
) -> str | None:
    """Why a session can't happen in a window at all, whatever else is there: "the pool is closed", "the gym
    closes at 16:00", or on a day away "no pool where you are". None when some way of doing it is open then."""
    if any(session_ranges(settings, away, session, day, window.span, indoor) for indoor in (True, False)):
        return None
    if away and day in away:
        return f"no {AWAY_NEEDS.get(session.sport, 'bike')} where you are"
    place = {Sport.SWIM: Facility.POOL, Sport.STRENGTH: Facility.GYM}.get(session.sport, Facility.GYM)
    hours = settings.facilities.get(place)
    ranges = hours.on(day) if hours is not None else []
    word = FACILITY_NAMES[place]
    trip = settings.travel_to(place)
    if trip and any(r.overlap(window.span) for r in ranges):
        # Open in the window, but not long enough for the trip there, the session and the trip home.
        hours = ", ".join(str(r) for r in ranges)
        return f"the {word} is open {hours} and {trip} min away, too short a time there in the {window.name.lower()}"
    before = [r for r in ranges if r.end <= window.start]
    if before and not any(r.start >= window.end for r in ranges):
        return f"the {word} closes at {format_clock(max(r.end for r in before))}"
    return f"the {word} is closed then"
