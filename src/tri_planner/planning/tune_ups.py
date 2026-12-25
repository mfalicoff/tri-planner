"""Races on the way to the main one (`Settings.tune_ups`): which the plan counts, how long each takes, the lighter
days before and after a B race, the sessions a C race takes the place of, and what the athlete is told (one too close to
the main race's taper). None moves the main race's phases or its test weeks: a B race takes hours off the weeks its days
are in only, and a C race none. The rules and their sources are in docs/training-science.md ("Races on the way").
Pure.

In a week, each of these races is a hard other activity with `FixedEvent.race`, never `FixedKind.RACE`, which is the
main race alone. `light_days` are the scheduler's `ScheduleRequest.light`; `left_out` says why one isn't planned and
`warnings` what is wrong with its date. The week's sessions around them are `tune_up_week.py`'s.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta

from ..core import breaks
from ..core.settings import DAY_FULL, RacePriority, Settings, TuneUpRace
from .races import REGISTRY, RaceType, custom_triathlon, estimate, format_km, has_race
from .sessions import Intensity, Phase, Session, Sport, Week, monday_of

# The lighter days before a B race and after it, by its expected minutes (up to each limit).
LIGHTER_DAYS = ((90, 2, 2), (210, 3, 3), (math.inf, 4, 7))
# What a lighter day takes: easy sessions up to this long, and no leg strength.
LIGHT_MOST = 60
# The share of a usual day's training a lighter day counts for in its week's hours.
LIGHT_SHARE = 0.5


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
    """Why the plan doesn't count a race; None when it does. The main race may have moved since it was added. A plan
    that ends without a race (`races.has_race`) says its last day, not a race's."""
    if not has_race(settings):
        if race.day > settings.race_date:
            return "Not planned: it's after your plan's last day."
        if race.day >= monday_of(settings.race_date):
            return "Not planned: it's in your plan's last week."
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


def taper_start(weeks: list[Week]) -> date | None:
    """The first day of the main race's taper, race week when it has no other; None for a plan with neither (a
    running plan without a race or a time to run)."""
    return next((w.start for w in weeks if w.phase is Phase.TAPER or w.race_week), None)


def warnings(settings: Settings, race: TuneUpRace, weeks: list[Week]) -> list[str]:
    """What is wrong with a planned race's date: its recovery runs into the main race's taper, or the race before it is
    too close. It stays in the plan: the athlete decides."""
    out = []
    before, after = around(settings, race)
    taper = taper_start(weeks)
    if taper is not None and race.day + timedelta(days=after) >= taper:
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
