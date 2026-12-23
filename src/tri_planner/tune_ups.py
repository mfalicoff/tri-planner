"""Races on the way to the main one (`Settings.tune_ups`): which the plan counts, how long each takes, the lighter
days before and after a B race, the sessions a C race takes the place of, and what the athlete is told (one too close to
the main race's taper). None moves the main race's phases or its test weeks: a B race takes hours off the weeks its days
are in only, and a C race none. The rules and their sources are in docs/training-science.md ("Races on the way").
Pure."""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta

from . import breaks
from .plan import season
from .races import REGISTRY, RaceType, custom_triathlon, estimate, format_km, shortest, to_target
from .sessions import Intensity, Phase, Session, Sport, Week, monday_of
from .settings import DAY_FULL, RacePriority, Settings, TuneUpRace

# The lighter days before a B race and after it, by its expected minutes (up to each limit).
LIGHTER_DAYS = ((90, 2, 2), (210, 3, 3), (math.inf, 4, 7))
# What a lighter day takes: easy sessions up to this long, and no leg strength.
LIGHT_MOST = 60
# The share of a usual day's training a lighter day counts for in its week's hours.
LIGHT_SHARE = 0.5
# A leg at least this share of the week's long session is that long session (as `planner.LONG_SHARE`).
LONG_SHARE = 0.9
SPORT_ORDER = (Sport.BIKE, Sport.RUN, Sport.SWIM)


@dataclass(frozen=True)
class LightDay:
    """A day a B race makes lighter, or the race's own day, which holds nothing else."""

    race: str
    when: str  # "race", "before" or "after"

    @property
    def words(self) -> str:
        return f"it's one of the lighter days {self.when} {self.race}"


def race_type_of(race: TuneUpRace) -> RaceType:
    """The race as a race type, for its legs and how hard they are held."""
    if race.type in REGISTRY:
        return REGISTRY[race.type]
    km = {s: race.legs_km.get(s, 0.0) for s in ("swim", "bike", "run")}
    whole = custom_triathlon(km["swim"], km["bike"], km["run"])
    # The legs it has, with a transition between two sports.
    legs = [leg for leg in whole.legs if leg.sport is None or leg.km]
    legs = [
        leg
        for i, leg in enumerate(legs)
        if leg.sport is not None
        or (any(o.sport for o in legs[:i]) and any(o.sport for o in legs[i + 1 :]) and legs[i - 1].sport)
    ]
    return replace(whole, legs=tuple(legs))


def legs(settings: Settings, race: TuneUpRace) -> dict[Sport, int]:
    """The minutes of each sport, a transition with the sport after it: the athlete's own time shared out like the
    estimate, else the estimate from their thresholds (`races.estimate`) on a flat course."""
    flat = settings.model_copy(update={"course": None})
    out: dict[Sport, float] = {}
    waiting = 0.0
    for leg in estimate(race_type_of(race), flat).legs:
        waiting += leg.seconds / 60
        if leg.leg.sport is not None:
            out[leg.leg.sport] = out.get(leg.leg.sport, 0.0) + waiting
            waiting = 0.0
    total = sum(out.values())
    whole = race.minutes or max(int(round(total / 5) * 5), 10)
    shares = {s: round(m / total * whole) for s, m in out.items()}
    longest = max(shares, key=lambda s: shares[s])
    shares[longest] += whole - sum(shares.values())
    return shares


def minutes(settings: Settings, race: TuneUpRace) -> int:
    return sum(legs(settings, race).values())


def sports(race: TuneUpRace) -> frozenset[str]:
    return frozenset(leg.sport.value for leg in race_type_of(race).legs if leg.sport is not None)


def distances(race: TuneUpRace, miles: bool = False) -> str:
    """ "1.5 km swim, 40 km bike, 10 km run"."""
    return ", ".join(
        f"{format_km(leg.km, miles)} {leg.sport.value}" for leg in race_type_of(race).legs if leg.sport is not None
    )


def left_out(settings: Settings, race: TuneUpRace) -> str | None:
    """Why the plan doesn't count a race; None when it does. The main race may have moved since it was added."""
    if race.day == settings.race_date:
        return f"Not planned: it's on {settings.race_name}'s day."
    if race.day > settings.race_date:
        return f"Not planned: it's after {settings.race_name}, when this season is over."
    if race.day >= monday_of(settings.race_date):
        return f"Not planned: it's in the week of {settings.race_name}, which leads up to that race alone."
    if race.day < settings.plan_start:
        return "Not planned: it's before your plan starts."
    off = breaks.sports_off(settings, monday_of(race.day)).get(race.day.weekday(), frozenset())
    if off & sports(race):
        return "Not planned: you're off ill or injured that day."
    return None


def planned(settings: Settings) -> list[TuneUpRace]:
    """The races the plan counts, by date."""
    return [r for r in settings.tune_ups if left_out(settings, r) is None]


def name_on(settings: Settings, day: date) -> str | None:
    """The name of the race the plan counts on a day."""
    return next((r.name for r in planned(settings) if r.day == day), None)


def in_week(settings: Settings, monday: date) -> list[TuneUpRace]:
    return [r for r in planned(settings) if monday_of(r.day) == monday] if settings.tune_ups else []


def around(settings: Settings, race: TuneUpRace) -> tuple[int, int]:
    """How many days before a race and after it are lighter, or would be if it were a B race."""
    took = minutes(settings, race)
    return next((before, after) for limit, before, after in LIGHTER_DAYS if took <= limit)


def light_days(settings: Settings, monday: date) -> dict[int, LightDay]:
    """The week's lighter days around B races and the races' own days, by weekday (`ScheduleRequest.light`).
    None in the main race's week, which is lighter already and leads up to that race alone."""
    out: dict[int, LightDay] = {}
    if not settings.tune_ups or monday >= monday_of(settings.race_date):
        return out
    for race in planned(settings):
        if race.priority is not RacePriority.B:
            continue
        before, after = around(settings, race)
        for i in range(-before, after + 1):
            day = (race.day - monday).days + i
            when = "before" if i < 0 else "after" if i else "race"
            if 0 <= day < 7 and (when == "race" or day not in out):
                out[day] = LightDay(race.name, when)
    return out


def refusal(light: dict[int, LightDay], s: Session, day: int) -> str | None:
    """Why a session can't go on a lighter day around a B race, or on the race's day; None when it can."""
    d = light.get(day)
    if d is None:
        return None
    if d.when == "race":
        return f"{DAY_FULL[day]} is {d.race}'s day, and holds nothing else"
    if s.sport is Sport.STRENGTH:
        return f"{DAY_FULL[day]} takes no leg strength: {d.words}" if s.legs else None
    if s.long or s.test or s.intensity is not Intensity.EASY or s.minutes > LIGHT_MOST:
        return f"{DAY_FULL[day]} takes only easy sessions of up to {LIGHT_MOST} min: {d.words}"
    return None


def lighter_hours(hours: float, light: dict[int, LightDay], first_day: int = 0) -> float:
    """What a week's lighter days leave of its ``hours``, the race itself not counted: a lighter day holds
    `LIGHT_SHARE` of a usual day's training, at most the one session it takes."""
    usual = hours / (7 - first_day)
    held = {None: usual, "race": 0.0}
    eased = min(usual * LIGHT_SHARE, LIGHT_MOST / 60)
    return sum(held.get(light[d].when if d in light else None, eased) for d in range(first_day, 7))


def raced_minutes(settings: Settings, monday: date) -> int:
    """The minutes of the week's B races, which come on top of its training. A C race is part of it."""
    return sum(minutes(settings, r) for r in in_week(settings, monday) if r.priority is RacePriority.B)


# The week's sessions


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
        from .workouts import brick_run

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
    from .planner import _eased, _least  # the planner reads this module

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


# What the athlete is told


def _date(day: date) -> str:
    return f"{day:%b} {day.day}"


def day_words(days: Iterable[int]) -> str:
    """Weekdays in a sentence: "Friday and Saturday"."""
    names = [DAY_FULL[d] for d in sorted(days)]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def week_notes(settings: Settings, monday: date, first_open: int = 0) -> list[str]:
    """The week's Trade-offs lines on a B race's lighter days, from the first day open when its races last changed."""
    light = {day: d for day, d in light_days(settings, monday).items() if day >= first_open}
    out = []
    if len(light) == 7 and all(d.when != "race" for d in light.values()) and len({d.race for d in light.values()}) == 1:
        race = next(iter(light.values())).race
        return [f"A lighter week around {race}: easy sessions of up to {LIGHT_MOST} min and no leg strength."]
    for when in ("before", "after"):
        by_race: dict[str, list[int]] = {}
        for day, d in light.items():
            if d.when == when:
                by_race.setdefault(d.race, []).append(day)
        for race, days in by_race.items():
            out.append(
                f"Lighter days {when} {race}: {day_words(days)} "
                f"{'takes' if len(days) == 1 else 'take'} only easy sessions of up to {LIGHT_MOST} min and no leg "
                "strength."
            )
    return out


def taper_start(weeks: list[Week]) -> date:
    """The first day of the main race's taper, race week when it has no other."""
    return next(w.start for w in weeks if w.phase is Phase.TAPER or w.race_week)


def warnings(settings: Settings, race: TuneUpRace, weeks: list[Week]) -> list[str]:
    """What is wrong with a planned race's date: its recovery runs into the main race's taper, or the race before it is
    too close. It stays in the plan: the athlete decides."""
    out = []
    before, after = around(settings, race)
    taper = taper_start(weeks)
    if race.day + timedelta(days=after) >= taper:
        needs = f"a race this long needs about {after} easier days after it"
        last = _date(taper - timedelta(days=after + 1))
        where = "It's in" if race.day >= taper else "Too close to"
        out.append(
            f"{where} the taper for {settings.race_name}, which starts on {_date(taper)}: {needs}, and you'd still be "
            f"recovering when you should be getting fresh. {last} or earlier leaves room."
        )
    earlier = [r for r in planned(settings) if r.day < race.day]
    if earlier:
        last_race = earlier[-1]
        gap = (race.day - last_race.day).days
        needs_days = around(settings, last_race)[1]
        if gap <= needs_days + (before if race.priority is RacePriority.B else 0):
            out.append(
                f"{gap} {'day' if gap == 1 else 'days'} after {last_race.name}, which needs about {needs_days} easier "
                "days after it: you may start this one tired."
            )
    return out


def check_new(settings: Settings, race: TuneUpRace, today: date) -> str | None:
    """Why a race just added or changed can't be saved; None when it can."""
    if race.day < today:
        return "This race is in the past. Pick a day still to come."
    if race.day >= monday_of(settings.race_date) or race.day < settings.plan_start:
        why = (left_out(settings, race) or "").removeprefix("Not planned: ")
        return why[:1].upper() + why[1:] or None
    return None
