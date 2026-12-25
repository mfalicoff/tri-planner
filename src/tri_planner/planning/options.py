"""Each way a session can happen in its week, with what it costs (`_options`), and what leaving it out costs
(`drop_cost`). `solver.py` turns the options into an OR-Tools CP-SAT model and picks among them;
`planner_details.py` prices them without a solve.

Hard rules are constraints. Soft rules are penalties in the objective. Every session may be dropped, at a cost above
any place it could take (`drop_cost`), so the solver always returns a week, and drops a session only when no place
is left for it; the athlete then decides (`decisions.py`).

Start times are on a 5-minute grid. Each way a session can happen (day, window, length, indoors or out, and for
outdoor sessions a stretch of start times with the same forecast) is one option with its own start variable, limited
to the starts where the session fits the window and, at a pool, gym or track, the opening hours. The solver picks
options and orders them; the start times are then packed as early as each window allows.

- **Start times**: on the quarter hour, unless only the end of something fixed or an opening off it leaves room
  (`GRID`, `_grid_starts`). A re-plan leaves every session as the last solve had it, start included, wherever that
  costs the same (`ScheduleRequest.stood`, `solver._nothing_moves`: a second small solve, on purpose no cost, so
  Planner details has none).
- **Outdoors**: in daylight (`day_light`); fast running in daylight or indoors whatever the setting, and easy runs
  in the dark when the athlete allows it (`dark_cost`, `run_in_dark`); the forecast by the hours a session is out in
  (`span_penalty`, `weather_weight`).
- **Commutes**: easy runs and rides on the commute, preferred, in any month: `Leg`s at fixed times and lengths, up
  to double the session, the rest in a window that day (`_commute_options`, `COMMUTE_OVER`), the minutes over coming
  off another easy session (`_trims`).
- **Race week**: race-pace sessions early and openers the day before (`race_week_cost`).
- **What the athlete moved**: a draft's soft pins (`ScheduleRequest.pinned`, `DRAG_PIN`) and why one wasn't kept
  (`solver.not_kept`); a kept session pays its soft costs at its kept place (`_NOT_KEPT_COSTS`, `held_in_place`).
- **Today**: nothing new before now (`ScheduleRequest.opens`). A session already started that no longer fits the
  week stays as it was, and the rest is solved around it (`ScheduleRequest.locked`).

Pure.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta

from ..core.settings import Commute, Facility, Settings, TimeRange, Window
from .daylight import dark, sun_times
from .races import shortest
from .sessions import Session, Sport
from .venues import brick_run_outdoors, closed, session_place, session_ranges, trip_minutes
from .week_rules import break_refusal, plan_over, race_closes, several_plans
from .week_types import (
    COMMUTE,
    FixedKind,
    Leg,
    Placement,
    ScheduleRequest,
    _overlaps,
    busy_spans,
    minute_of,
    version_of,
)
from .workouts import brick_run, fast_running

SHORT_FACTOR = 0.8
# Start times the planner picks are on the quarter hour (:00, :15, :30, :45), so they read well in a calendar. A
# start fixed by something else (the end of an other activity or blocked time plus the changeover or the trip, a
# window or facility opening off the quarter hour) is used as it is only when the quarter hour after it leaves no
# room (`_grid_starts`); commute legs are at the leave times, and a session the athlete kept stays at its time.
GRID = 15
# Lengths change (a commute's trims) by this many minutes.
STEP = 5
# What it costs not to keep a session where the athlete put it in a draft week (`ScheduleRequest.pinned`): above
# every soft-rule penalty Settings allows (50) and above dropping any one session (a long session, 100), so only a
# hard rule stops it.
DRAG_PIN = 150
# Dropping a session costs this and its priority at `DROP_PRIORITY` a point: above any sum of soft-rule costs a place
# can carry, so the planner never drops a session while a place exists (docs/training-science.md, "Your call").
# Between sessions that can't all fit, priority decides before how many go, and a key session outweighs every other
# session of the week together (`drop_cost`).
DROP = 1000
DROP_PRIORITY = 200
# The most priority a session has (a long session).
TOP_PRIORITY = 100
# Placing a session's version for a day away (a ride as a run, gym strength as body weight) instead of the session:
# above moving a session home, below dropping it.
SWAP_COST = 4
# Taken off for a swim in open water when it is open (`ScheduleRequest.water`): above a move and a third thing in a
# day, so it goes there over the pool, and below the rules that protect hard and long sessions.
OPEN_WATER_BONUS = 3
# A long session starting at this minute of the day or later is late (`Penalties.long_late`).
LATE = 12 * 60
# Race week: a key session (the race-pace ride and run) in the last two days before the race, or the openers and the
# shakeout on another day than the one before it, costs this much (docs/training-science.md, "Taper").
RACE_WEEK_COST = 3
# A set of commute legs carries a session alone when the legs come close to its length or run over it: under it,
# within the shorter of these minutes and this share of it; over it, up to double the session (`COMMUTE_OVER`), since
# the commute is the athlete's own transport and saves them a window (docs/training-science.md, commutes). Further
# off, the session goes in a window. Legs over the session take the extra from another easy session of the sport that
# week when there is one (`_trims`); otherwise the week's easy running or riding grows by it.
COMMUTE_SLACK = 10
COMMUTE_SLACK_SHARE = 0.2
# The most commute legs may carry, as a multiple of the easy session they replace.
COMMUTE_OVER = 2


@dataclass(frozen=True)
class _Option:
    session: Session
    day: int
    window: str
    minutes: int
    indoor: bool
    shortened: bool
    weather: int
    cost: int
    # The start times it may take, in minutes after midnight.
    starts: tuple[int, ...]
    # The commute legs it is partly or wholly done on; ``minutes`` is then the rest in the window (0: none).
    legs: tuple[Leg, ...] = ()
    # Minutes the legs run over the session (`commute_legs`), and minutes taken off a session to make up for that.
    over: int = 0
    trim: int = 0
    # Where it happens: the pool, gym or indoor track, or None at home, from the door or on a day away
    # (`session_place`). With travel times set, the trips there and back sit around it (`solve`).
    place: Facility | None = None
    # What ``cost`` is made of, by rule name (`Penalties` field names, or the scheduler's constants in lower case):
    # the planner details (`planner_details.py`) name each part. They add up to ``cost``.
    parts: tuple[tuple[str, int], ...] = ()


def drop_cost(req: ScheduleRequest, s: Session) -> int:
    """What leaving a session out of the week costs: `DROP` and its priority. A key session costs more than all the
    sessions that aren't key together, so none is dropped to make room for them, however many they are. One the
    athlete put somewhere in a draft is as safe as the week's most important key session, and a little more.

    In a week of several plans (`several_plans`) key sessions still come before the others, and within each the
    primary plan before a secondary one: a primary plan's key session, a secondary plan's key session, a primary
    plan's other session, a secondary plan's other session (`_rank`). A session costs more than all those of the
    ranks below it together; one the athlete put somewhere ranks with the primary plan's key sessions."""
    if not several_plans(req.sessions):
        return _drop_cost(req, s, req.sessions)

    def own(o: Session) -> int:
        pinned = o.id in req.pinned
        return DROP + DROP_PRIORITY * (max(o.priority, TOP_PRIORITY) if pinned else o.priority) + DRAG_PIN * pinned

    below = 0  # what every session of the ranks below costs together
    for rank in range(_rank(req, s)):
        below += sum(below + own(o) for o in req.sessions if _rank(req, o) == rank)
    return below + own(s)


def _rank(req: ScheduleRequest, s: Session) -> int:
    """Where a session stands when a week of several plans can't hold everything, the first to go lowest
    (`drop_cost`)."""
    if s.id in req.pinned:
        return 3
    # Strength is the athlete's routine, not a plan's: it stands with the primary plan's sessions.
    return 2 * s.key + (s.plan == req.primary or s.sport is Sport.STRENGTH)


def _drop_cost(req: ScheduleRequest, s: Session, among: list[Session]) -> int:
    def by_priority(priority: int) -> int:
        return DROP + DROP_PRIORITY * priority

    pinned = s.id in req.pinned
    if not (s.key or pinned):
        return by_priority(s.priority)
    others = sum(by_priority(o.priority) for o in among if not o.key and o.id not in req.pinned)
    return others + (by_priority(max(s.priority, TOP_PRIORITY)) + DRAG_PIN if pinned else by_priority(s.priority))


def held_in_place(req: ScheduleRequest, options: list[_Option]) -> set[str]:
    """The kept sessions the week really holds where they were kept. One whose place can't take it any more is placed
    as usual (`_options`), and every rule applies to it as to any other session."""
    places: dict[str, set[tuple[int, str]]] = defaultdict(set)
    for o in options:
        places[o.session.id].add((o.day, o.window))
    return {sid for sid, pin in req.kept.items() if places.get(sid) == {pin.place}}


# An indoor run or ride at the gym or track rather than on the home trainer or treadmill costs this much: with the
# home training hours open later in the window, it goes there (MAZ-465), even with no travel time set.
AWAY_FROM_HOME = 1


# A threshold test outdoors weighs the forecast's penalty this many times: a test in heat, wind or rain reads low and
# sets every zone for the next block too easy (docs/training-science.md, Heat), so it goes to better hours or indoors
# before any other session would.
TEST_WEATHER = 2


def weather_weight(s: Session) -> int:
    """How many times a session outdoors weighs the forecast's penalty: a threshold test (`TEST_WEATHER`); a long
    session, out for hours in it, so freezing rain or heavy snow on the weekend still sends it indoors or to another
    day over `Penalties.long_on_weekday`; and a hard session, since heat strain and the risk of heat illness rise with
    intensity, so intervals go to cooler hours or indoors over a hard day back to back (MAZ-468)."""
    return TEST_WEATHER if s.test or s.long or s.hard else 1


def span_penalty(weather: dict[tuple[int, int], int], day: int, start: int, end: int) -> int:
    """The worst outdoor penalty of the hours ``start``–``end`` (minutes after midnight) touch on a day."""
    if not weather:
        return 0
    return max((weather.get((day, h), 0) for h in range(start // 60, (max(end, start + 1) - 1) // 60 + 1)), default=0)


def _grid_starts(
    ranges: list[TimeRange],
    minutes: int,
    busy: list[tuple[int, int]] | None = None,
    trips: tuple[int, ...] = (0,),
    at: int | None = None,
) -> list[int]:
    """The starts for ``minutes`` in each range: the quarter hours (`GRID`), and a start something else fixes when
    the quarter hour after it leaves no room before the range ends or the next thing ``busy`` starts. Those are the
    range's own start and the ends of ``busy`` (with its changeover) plus each of the ``trips``. ``at``: a start
    the athlete chose (a kept or pinned session's), taken as it is wherever it fits a range."""
    busy = busy or []
    starts: list[int] = []
    for r in ranges:
        a0, a1 = minute_of(r.start), minute_of(r.end)
        lo = math.ceil(a0 / GRID) * GRID
        hi = (a1 - minutes) // GRID * GRID
        starts.extend(range(lo, hi + 1, GRID))
        anchors = {a0} | {end + trip for _, end in busy for trip in trips}
        for a in sorted(anchors):
            if not a % GRID or not a0 <= a <= a1 - minutes:
                continue
            limit = min([a1] + [b0 for b0, _ in busy if b0 >= a])
            if a + minutes <= limit < math.ceil(a / GRID) * GRID + minutes:
                starts.append(a)
        if at is not None and a0 <= at <= a1 - minutes:
            starts.append(at)
    return sorted(set(starts))


def ways(
    settings: Settings, away: dict[int, frozenset[str]] | None, s: Session, day: int, span: TimeRange, month: int
) -> list[tuple[bool, int]]:
    """(indoor, extra cost) for each way a session can happen in a window, in a week with days ``away``."""
    p = settings.penalties
    if s.open_water:
        return [(False, 0), (True, 0)]
    if s.sport in (Sport.SWIM, Sport.STRENGTH):
        return [(True, 0)]
    if s.sport is Sport.RUN:
        return [(False, 0), (True, p.long_run_indoor if s.long else p.indoor)]
    if settings.ride_outdoors(month) or not session_ranges(settings, away, s, day, span, True):
        return [(False, 0), (True, p.indoor)]
    return [(True, 0)]


def _window_options(
    settings: Settings,
    req: ScheduleRequest,
    s: Session,
    day: int,
    w: Window,
    minutes: int,
    cost: int,
    *,
    shortened: bool = False,
    legs: tuple[Leg, ...] = (),
    weather: int = 0,
    parts: tuple[tuple[str, int], ...] = (),
    at: int | None = None,
) -> list[_Option]:
    """The ways ``minutes`` of a session fit a window, each at ``cost`` plus its own: indoors, and outdoors one option
    per stretch of starts with the same forecast. ``legs`` and ``weather`` are the commute legs it comes with and
    their forecast's penalty. ``parts`` names what ``cost`` is made of (`_Option.parts`); ``at`` is a start the
    athlete chose there, kept even off the quarter hour."""
    p = settings.penalties
    month = (req.week_start + timedelta(days=day)).month
    light = None if day in req.elsewhere else day_light(settings, req.week_start, day)
    out: list[_Option] = []
    busy = busy_spans(req.fixed, req.changeover, req.before).get(day, [])
    for indoor, extra in ways(settings, req.away, s, day, w.span, month):
        ranges = session_ranges(settings, req.away, s, day, w.span, indoor)
        starts = _grid_starts(ranges, minutes, busy, trip_minutes(settings), at)
        if day == req.first_open_day and req.opens:
            starts = [st for st in starts if st >= req.opens]
        # Starts in a row with the same forecast, darkness, time of day and place are one option. A session at a
        # place leaves the trip there after the window opens and the trip home before it closes.
        groups: list[tuple[tuple, list[int]]] = []
        lo, hi = minute_of(w.start), minute_of(w.end)
        indoor_kit = indoor and s.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK)
        for st in starts:
            there = (
                session_place(settings, req.away, s, day, st, minutes, indoor)
                if settings.travels or indoor_kit
                else None
            )
            place = there if settings.travels else None  # the trips around it; none without travel times
            trip = settings.travel_to(place)
            if trip and (st - trip < lo or st + minutes + trip > hi):
                continue
            pen = 0 if indoor else span_penalty(req.weather, day, st, st + minutes) * weather_weight(s)
            # The home trainer or treadmill over the gym's or track's, where the home training hours allow it.
            terms: list[tuple[str, int]] = []
            if indoor_kit and there is not None:
                terms.append(("away_from_home", AWAY_FROM_HOME))
            if not indoor:
                terms.append(dark_term(settings, s, light, st, minutes, True))
            if brick_run_outdoors(settings, req.away, s, day, st, minutes, indoor):
                # The run off an indoor ride is outdoors: it meets the forecast and the dark.
                run = (st + minutes - brick_run(minutes), st + minutes)
                pen = span_penalty(req.weather, day, *run)
                terms.append(dark_term(settings, s, light, st, minutes, False))
            if s.long and st >= LATE:
                terms.append(("long_late", p.long_late))
            own = tuple(t for t in terms if t[1])
            key = (pen, own, place)
            if groups and groups[-1][0] == key and groups[-1][1][-1] == st - GRID:
                groups[-1][1].append(st)
            else:
                groups.append((key, [st]))
        for (pen, own, place), sts in groups:
            total = max(pen, weather)
            price = cost + extra + pen + weather + sum(c for _, c in own)
            way = (("long_run_indoor" if s.sport is Sport.RUN and s.long else "indoor", extra),)
            named = _named(*parts, *way, ("weather", pen), ("commute_weather", weather), *own)
            out.append(
                _Option(
                    s, day, w.name, minutes, indoor, shortened, total, price, tuple(sts), legs, place=place, parts=named
                )
            )
    return out


def _named(*parts: tuple[str, int]) -> tuple[tuple[str, int], ...]:
    """An option's cost parts (`_Option.parts`) without the zeros."""
    return tuple(t for t in parts if t[1])


def dark_cost(
    settings: Settings, s: Session, light: tuple[int, int] | None, start: int, minutes: int, ride_outdoors: bool
) -> int:
    """`dark_term`'s cost."""
    return dark_term(settings, s, light, start, minutes, ride_outdoors)[1]


def dark_term(
    settings: Settings, s: Session, light: tuple[int, int] | None, start: int, minutes: int, ride_outdoors: bool
) -> tuple[str, int]:
    """The daylight rule's cost of a session's outdoor minutes ``start``–``start + minutes`` (or of only an indoor
    brick's run off the bike, without ``ride_outdoors``), with the rule's name. Fast running in the dark
    (`workouts.fast_running`) costs `Penalties.fast_run_after_dark`, kept one below the session's priority so a last
    resort beats dropping it; easy running in the dark is free with `Settings.easy_runs_after_dark`; anything else
    outdoors in the dark (rides, a brick's ride, every run with the setting off) costs
    `Penalties.outdoors_after_dark`."""
    if light is None or not minutes or s.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return "outdoors_after_dark", 0
    p = settings.penalties
    end = start + minutes
    if s.sport is Sport.BRICK:
        ride, run = (start, end - brick_run(minutes)), (end - brick_run(minutes), end)
    elif s.sport is Sport.RUN:
        ride, run = None, (start, end)
    else:
        ride, run = (start, end), None
    ride_dark = ride_outdoors and ride is not None and dark(light, *ride)
    run_dark = run is not None and dark(light, *run)
    if run_dark and fast_running(s):
        return "fast_run_after_dark", max(min(p.fast_run_after_dark, s.priority - 1), p.outdoors_after_dark)
    if ride_dark or (run_dark and not settings.easy_runs_after_dark):
        return "outdoors_after_dark", p.outdoors_after_dark
    return "outdoors_after_dark", 0


def run_in_dark(settings: Settings, p: Placement, light: tuple[int, int] | None) -> bool:
    """Whether a placement's fast running is outdoors in the dark: the last resort Trade-offs owns up to."""
    if light is None or not p.minutes or not fast_running(p.session):
        return False
    if p.indoor and not p.run_outdoors:
        return False
    end = minute_of(p.start) + p.minutes
    start = end - brick_run(p.minutes) if p.session.sport is Sport.BRICK else minute_of(p.start)
    return dark(light, start, end)


def day_light(settings: Settings, week_start: date, day: int) -> tuple[int, int] | None:
    """Sunrise and sunset on a day of the week, in minutes after midnight; None without a location."""
    loc = settings.location
    if loc is None:
        return None
    return sun_times(week_start + timedelta(days=day), loc.latitude, loc.longitude, settings.zone())


def commute_eligible(session: Session) -> bool:
    """Easy aerobic runs and rides only: never hard, key or long sessions, or bricks."""
    return (
        session.commute
        and session.sport in (Sport.RUN, Sport.BIKE)
        and not (session.hard or session.key or session.long)
    )


def leg_penalty(weather: dict[tuple[int, int], int], day: int, legs: tuple[Leg, ...]) -> int:
    """The worst outdoor penalty of the legs' hours."""
    return max(
        (span_penalty(weather, day, minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in legs),
        default=0,
    )


def commute_slack(session: Session) -> int:
    """How far a session's commute legs may be from its length, over or under (`COMMUTE_SLACK`)."""
    return min(COMMUTE_SLACK, round(session.minutes * COMMUTE_SLACK_SHARE))


def commute_legs(commute: Commute, session: Session) -> list[tuple[tuple[Leg, ...], int]]:
    """Each set of legs a session can be done on, with the minutes left for a window (0: the legs carry it).

    Legs have a fixed length. A set uses only the legs the session needs (unless every commute day has both), and
    leaves nothing or at least the commute's ``min_remainder``. Legs within `commute_slack` under the session, or over
    it up to double its length (`COMMUTE_OVER`) when no set comes in at or under it, carry it alone. Bike legs don't
    follow the outdoor riding months: a commute is the athlete's own transport, ridden whenever they set it up
    (daylight and the weather still count).
    """
    leg = commute.minutes(session.sport.value)
    if leg is None:
        return []
    out = []
    for directions in commute.leg_sets():
        legs = tuple(Leg(d, commute.leaves(d), leg) for d in directions)
        if len(legs) > 1 and leg * (len(legs) - 1) >= session.minutes and len(commute.leg_sets()) > 1:
            continue  # one leg already covers it
        if commute_misfit(commute, session, len(legs)):
            continue
        rest = session.minutes - leg * len(legs)
        out.append((legs, rest if rest >= commute.min_remainder else 0))
    if any(leg * len(legs) <= session.minutes for legs, _ in out):
        # Legs over the session only when nothing comes in at or under it.
        out = [(legs, rest) for legs, rest in out if leg * len(legs) <= session.minutes]
    return out


def commute_misfit(commute: Commute, session: Session, legs: int) -> str | None:
    """Why ``legs`` legs don't carry the session (`commute_legs`): "would make it 80 min, more than double the 35
    planned", "would leave 15 min, too short on its own". None when they do, or with no leg for the sport."""
    leg = commute.minutes(session.sport.value)
    if leg is None:
        return None
    total = leg * legs
    rest = session.minutes - total
    if total > COMMUTE_OVER * session.minutes:
        return f"would make it {total} min, more than double the {session.minutes} planned"
    if commute_slack(session) < rest < commute.min_remainder:
        return f"would leave {rest} min, too short on its own"
    return None


def leg_in_dark(light: tuple[int, int] | None, leg: Leg) -> bool:
    """Whether a commute leg is before sunrise or after sunset (False without a location)."""
    if light is None:
        return False
    a = minute_of(leg.start)
    return a < light[0] or a + leg.minutes > light[1]


def _commute_options(
    settings: Settings,
    req: ScheduleRequest,
    s: Session,
    day: int,
    windows: list[Window],
    busy: list[tuple[int, int]],
    at: int | None = None,
) -> list[_Option]:
    """The ways a session can go on the commute on ``day``: its legs, and the rest in one of the day's windows."""
    commute = req.the_commute(settings)
    if commute is None or not commute_eligible(s) or day not in commute.days or day in req.commute_off:
        return []
    if s.id in req.window_only:
        return []
    p = settings.penalties
    moved = max(p.moved, req.move_cost)
    light = day_light(settings, req.week_start, day)
    out: list[_Option] = []
    for legs, rest in commute_legs(commute, s):
        spans = [(minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in legs]
        if any(_overlaps(a, b) for a in spans for b in busy):
            continue
        if day == req.first_open_day and any(a < req.opens for a, _ in spans):
            continue  # a leg already under way or over
        weather = leg_penalty(req.weather, day, legs)
        if weather and not commute.bad_weather:
            continue
        cost = -p.commute_bonus
        parts = [("commute_bonus", -p.commute_bonus)]
        if s.sport is Sport.BIKE and any(leg_in_dark(light, leg) for leg in legs):
            cost += p.outdoors_after_dark  # a ride home with lights: allowed, at the cost of any ride in the dark
            parts.append(("outdoors_after_dark", p.outdoors_after_dark))
        prev = req.previous.get(s.id)
        if not rest:
            if prev is not None and prev != (day, COMMUTE):
                cost += moved
                parts.append(("moved", moved))
            total = sum(leg.minutes for leg in legs)
            if total < s.minutes:
                cost += p.moved  # short of the planned length (legs over it pay for a trim): exact legs are better
                parts.append(("moved", p.moved))
            first = minute_of(legs[0].start)
            over = max(total - s.minutes, 0)
            cost += over // 10  # a point for each full 10 minutes over: legs closest to the session first
            parts.append(("commute_over", over // 10))
            named = _named(*parts, ("commute_weather", weather))
            out.append(
                _Option(
                    s, day, COMMUTE, 0, False, False, weather, cost + weather, (first,), legs, over=over, parts=named
                )
            )
            continue
        for w in windows:
            extra = moved if prev is not None and prev != (day, w.name) else 0
            out += _window_options(
                settings,
                req,
                s,
                day,
                w,
                rest,
                cost + extra,
                legs=legs,
                weather=weather,
                parts=(*parts, ("moved", extra)),
                at=at,
            )
    return out


def _rest(session: Session, legs: tuple[Leg, ...]) -> int:
    """The minutes of a session left for a window after its commute legs (all of it without legs)."""
    return max(session.minutes - sum(leg.minutes for leg in legs), 0) if legs else session.minutes


def _options(settings: Settings, req: ScheduleRequest) -> list[_Option]:
    p = settings.penalties
    moved = max(p.moved, req.move_cost)
    windows = req.windows or settings.routine.week()
    busy = busy_spans(req.fixed, 0, req.before)
    race_days = {f.day for f in req.fixed if f.kind is FixedKind.RACE}
    options: list[_Option] = []
    for s in req.sessions:
        if s.id in req.locked:
            pin = req.locked[s.id]
            swap = req.swaps.get(s.id)
            here = next((w for w in windows[pin.day] if w.name == pin.window), None) if pin.day < len(windows) else None
            if swap is not None and here is not None and closed(settings, s, pin.day, here, req.away) is not None:
                s = swap  # done or over on a day away: the version that was there
            options.append(
                _Option(
                    s,
                    pin.day,
                    pin.window,
                    pin.minutes if pin.minutes is not None else s.minutes,
                    bool(pin.indoor),
                    False,
                    0,
                    0,
                    (minute_of(pin.start),),
                    pin.legs,
                )
            )
            continue
        kept = req.kept.get(s.id) if s.id not in req.pinned else None
        if kept is not None:
            rest = _rest(s, kept.legs)
            here = [(minute_of(kept.start), minute_of(kept.start) + rest)] if rest else []
            here += [(minute_of(leg.start), minute_of(leg.start) + leg.minutes) for leg in kept.legs]
            over = kept.day < req.first_open_day or (
                kept.day == req.first_open_day and minute_of(kept.start) < req.opens
            )
            raced = race_closes(req.fixed, kept.day) is not None and not over
            if raced or any(_overlaps(h, b) for h in here for b in busy[kept.day]):
                kept = None  # something else has its time, or the race moved to its day or before it
        first = len(options)
        lengths = [(s.minutes, False)]
        if s.long:
            lengths.append((int(round(s.minutes * SHORT_FACTOR / 5) * 5), True))
        mine = req.pinned.get(s.id) or kept
        for day in range(7):
            # The start the athlete chose that day, a valid start even off the quarter hour.
            chosen = minute_of(mine.start) if mine is not None and mine.day == day else None
            if kept is None or day != kept.day:
                if day < req.first_open_day or race_closes(req.fixed, day) or plan_over(s, day):
                    continue
                if day in req.easy_days and s.endurance and s.hard:
                    continue
                if day in req.recover_days and _retried_hard(req, s):
                    continue
                if break_refusal(req.off, req.gentle, s, day, req.light):
                    continue
                if day in req.red_days and _new_on(req, s, day):
                    continue
            today = windows[day] if day < len(windows) else []
            for w in today:
                for minutes, shortened in lengths:
                    cost = 0
                    parts = []
                    if shortened:
                        cost += p.shortened
                        parts.append(("shortened", p.shortened))
                    if s.long and s.day is not None:
                        # A long run with a day of its own (`Session.day`): off it costs what a long session on a
                        # weekday does, whichever day it is, and on it nothing, a weekday included.
                        if day != s.day:
                            cost += p.long_on_weekday
                            parts.append(("long_off_day", p.long_on_weekday))
                    elif s.long and day < 5:
                        cost += p.long_on_weekday
                        parts.append(("long_on_weekday", p.long_on_weekday))
                    cost += race_week_cost(s, day, race_days)
                    parts.append(("race_week_cost", race_week_cost(s, day, race_days)))
                    prev = req.previous.get(s.id)
                    if prev is not None and prev != (day, w.name):
                        cost += moved
                        parts.append(("moved", moved))
                    options += _window_options(
                        settings, req, s, day, w, minutes, cost, shortened=shortened, parts=tuple(parts), at=chosen
                    )
                    if (wet := req.water.get(s.id)) is not None and not shortened:
                        # The same swim in open water, where its version's hours allow it.
                        less = ("open_water_bonus", -OPEN_WATER_BONUS)
                        options += [
                            o
                            for o in _window_options(
                                settings,
                                req,
                                wet,
                                day,
                                w,
                                wet.minutes,
                                cost - OPEN_WATER_BONUS,
                                parts=(*parts, less),
                                at=chosen,
                            )
                            if not o.indoor
                        ]
            swap = req.swaps.get(s.id)
            if swap is not None and day in req.away and not break_refusal(req.off, req.gentle, swap, day, req.light):
                for w in today:
                    options += _window_options(
                        settings, req, swap, day, w, swap.minutes, SWAP_COST, parts=(("swap_cost", SWAP_COST),)
                    )
            for version in req.switches.get(s.id, []):
                for w in today:
                    options += _window_options(
                        settings,
                        req,
                        version,
                        day,
                        w,
                        version.minutes,
                        p.test_day_switch,
                        parts=(("test_day_switch", p.test_day_switch),),
                    )
            options += _commute_options(settings, req, s, day, today, busy[day], chosen)
        pin = req.pinned.get(s.id)
        if pin is not None:
            # Where the athlete put it, at their start time: no extra cost; elsewhere in that window (before or
            # after other sessions than they chose) as much as a move, or the drag pin for a time they chose;
            # anywhere else, or on the commute, the drag pin.
            at = minute_of(pin.start)
            exact = []
            for j in range(first, len(options)):
                o = options[j]
                if (o.day, o.window) == pin.place and not o.legs:
                    if at in o.starts:
                        exact.append(replace(o, starts=(at,)))
                    extra = ("drag_pin", DRAG_PIN) if pin.exact else ("moved", p.moved)
                    options[j] = replace(o, cost=o.cost + extra[1], parts=(*o.parts, extra))
                else:
                    options[j] = replace(o, cost=o.cost + DRAG_PIN, parts=(*o.parts, ("drag_pin", DRAG_PIN)))
            options += exact
        if kept is not None:
            # Only the kept place, as it was, with the soft costs it has there (MAZ-474: a keep means "don't move it
            # without asking", not "free"): a long session on a weekday, in the dark, indoors. Not a move, and the
            # forecast only as `_kept_weather` says. If it can't hold the session any more (a closed
            # facility, a shorter window, a leg that the weather or the commute settings rule out) the session is
            # placed as usual; on a day that is over it stays regardless.
            at = minute_of(kept.start)
            there = [
                o
                for o in options[first:]
                if (o.day, o.window) == kept.place
                and o.indoor == bool(kept.indoor)
                and not o.shortened
                and o.legs == kept.legs
                and (at in o.starts or (kept.legs and not o.minutes))
            ]
            # The version kept there; as planned when the week has no such version any more (home again, no test).
            versions = [v for v in (req.swaps.get(s.id), req.water.get(s.id), *req.switches.get(s.id, [])) if v]
            chose = next((v for v in versions if version_of(v) == kept.version), s)
            if not over and not any(version_of(o.session) == version_of(chose) for o in there):
                chose = s
            there = [o for o in there if version_of(o.session) == version_of(chose)]
            if there or over:
                # Indoors at the kept day and time, when the weather forces it and it can (`kept_indoors`).
                inside = [
                    replace(o, starts=(at,))
                    for o in options[first:]
                    if s.id in req.kept_indoors
                    and not over
                    and not kept.legs
                    and not kept.indoor
                    and (o.day, o.window) == kept.place
                    and o.indoor
                    and not o.shortened
                    and not o.legs
                    and at in o.starts
                    and o.weather == 0
                ]
                del options[first:]
                rest = _rest(chose, kept.legs)
                trim = 0
                if not kept.legs and kept.minutes is not None and kept.minutes < s.minutes and trimmable(s):
                    # Trimmed for commute legs (`_trims`): it stays as short, so the sport's minutes don't grow.
                    trim, rest = s.minutes - kept.minutes, kept.minutes
                indoor = bool(kept.indoor)
                # The forecast over its outdoor hours, so Trade-offs says when it is outdoors in bad weather. Only
                # with an indoor way to weigh it against does it cost anything.
                pen = 0 if over else _kept_weather(settings, req, chose, kept.day, at, rest, indoor, kept.legs)
                # The cheapest way there, as the place it is kept at (`session_place`: home over the gym when it can).
                own = (
                    ()
                    if over
                    else tuple(t for t in min(there, key=lambda o: o.cost).parts if t[0] not in _NOT_KEPT_COSTS)
                )
                options.append(
                    _Option(
                        chose,
                        kept.day,
                        kept.window,
                        rest,
                        indoor,
                        False,
                        pen,
                        (pen if inside else 0) + sum(c for _, c in own),
                        (at,),
                        kept.legs,
                        trim=trim,
                        parts=_named(*own, ("weather", pen if inside else 0)),
                        place=None
                        if over or not settings.travels
                        else session_place(settings, req.away, chose, kept.day, at, rest, indoor),
                    )
                )
                options += inside[:1]
            else:
                del options[first:]
                options += [o for o in _options(settings, _without_kept(req, s)) if o.session.id == s.id]
    return options + _trims(req, options)


# The costs of the kept place a kept session doesn't pay: it isn't a move, and the forecast is `_kept_weather`'s.
_NOT_KEPT_COSTS = frozenset({"moved", "drag_pin", "weather", "commute_weather"})


def _kept_weather(
    settings: Settings,
    req: ScheduleRequest,
    s: Session,
    day: int,
    start: int,
    minutes: int,
    indoor: bool,
    legs: tuple[Leg, ...],
) -> int:
    """The weather penalty of a kept session's outdoor hours: its legs, the part in a window when outdoors, or an
    indoor brick's run off the bike when that is outdoors."""
    if s.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return 0
    pen = leg_penalty(req.weather, day, legs) if legs else 0
    if minutes and not indoor:
        pen = max(pen, span_penalty(req.weather, day, start, start + minutes) * weather_weight(s))
    elif brick_run_outdoors(settings, req.away, s, day, start, minutes, indoor):
        pen = max(pen, span_penalty(req.weather, day, start + minutes - brick_run(minutes), start + minutes))
    return pen


def race_week_cost(session: Session, day: int, race_days: set[int]) -> int:
    """Race week keeps the last days before the race light: the race-pace sessions early, the openers and the
    shakeout the day before."""
    race = min(race_days, default=None)
    if race is None or day > race:
        return 0
    if session.eve and day != race - 1:
        return RACE_WEEK_COST
    if session.key and day >= race - 2:
        return RACE_WEEK_COST
    return 0


def trimmable(session: Session) -> bool:
    """An easy run or ride that may give minutes to commute legs over another session (`_trims`)."""
    return session.sport in (Sport.RUN, Sport.BIKE) and not (
        session.hard or session.key or session.long or session.test
    )


def _trims(req: ScheduleRequest, options: list[_Option]) -> list[_Option]:
    """Shorter versions of the easy runs and rides in a window, 5 minutes at a time down to their shortest useful
    length, for each sport whose commute legs can run over a session: the legs' extra comes off one of them."""
    over: dict[Sport, int] = defaultdict(int)
    for o in options:
        over[o.session.sport] = max(over[o.session.sport], o.over)
    sessions = {s.id: s for s in req.sessions}
    out = []
    for o in options:
        s = o.session
        if not over[s.sport] or o.legs or o.shortened or o.trim or o.minutes != s.minutes:
            continue
        if sessions.get(s.id) is not s or s.id in req.locked or s.id in req.kept or not trimmable(s):
            continue
        for trim in range(STEP, over[s.sport] + STEP, STEP):
            if s.minutes - trim < shortest(s):
                break
            out.append(replace(o, minutes=s.minutes - trim, cost=o.cost + 1, trim=trim, parts=(*o.parts, ("trim", 1))))
    return out


def _new_on(req: ScheduleRequest, s: Session, day: int) -> bool:
    """Whether placing the session on ``day`` adds it there: the last solve had it on another day (or nowhere), and
    the athlete didn't put it there."""
    prev = req.previous.get(s.id)
    pin = req.pinned.get(s.id)
    return (prev is None or prev[0] != day) and (pin is None or pin.day != day)


def _retried_hard(req: ScheduleRequest, s: Session) -> bool:
    """A missed hard session a rule sends back into the open days."""
    return s.id in req.retried and s.endurance and s.hard


def _without_kept(req: ScheduleRequest, s: Session) -> ScheduleRequest:
    """The request for one session as if it had never been kept, everything else about the week the same."""
    return replace(req, sessions=[s], locked={}, kept={}, pinned={})


def _placed_minutes(o: _Option) -> int:
    """An option's minutes, its commute legs included."""
    return o.minutes + sum(leg.minutes for leg in o.legs)


@dataclass(frozen=True)
class _Span:
    """Minutes of a day something takes: a session with its changeover, or a trip to or from ``building``."""

    start: int
    end: int
    building: Facility | None = None
    trip: bool = False

    def clashes(self, other: _Span) -> bool:
        """Two things that can't share time: a trip shares it only with its own building's sessions and trips."""
        if not _overlaps((self.start, self.end), (other.start, other.end)):
            return False
        return not ((self.trip or other.trip) and self.building == other.building)


def _spans(settings: Settings, o: _Option, st: int, gap: int) -> list[_Span]:
    """A session at ``st`` with its changeover, and the trips there and back when its place takes travel."""
    building = settings.building(o.place)
    out = [_Span(st, st + o.minutes + gap, building)]
    if trip := settings.travel_to(o.place):
        out += [
            _Span(st - trip, st, building, True),
            _Span(st + o.minutes, st + o.minutes + gap + trip, building, True),
        ]
    return out
