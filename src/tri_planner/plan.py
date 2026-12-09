"""Season plan: phases counted back from race day, weekly hours, and each week's sessions.

Structure follows common long-course practice (Friel, *The Triathlete's Training Bible*):
Prep, Base, Build, Peak and Taper, three loading weeks then a recovery week, and about
80% of the time at easy intensity.

Everything that depends on the race (its sports, phase and taper lengths, caps on long
sessions, and the sessions each phase holds) comes from its race type in `races.py`.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from .settings import FinishedWeek, Settings, StrengthSplit

if TYPE_CHECKING:
    from .races import RaceType


class Phase(StrEnum):
    PREP = "Prep"
    BASE = "Base"
    BUILD = "Build"
    PEAK = "Peak"
    TAPER = "Taper"


class Sport(StrEnum):
    SWIM = "swim"
    BIKE = "bike"
    RUN = "run"
    BRICK = "brick"
    STRENGTH = "strength"


class Intensity(StrEnum):
    EASY = "easy"
    MODERATE = "moderate"
    HARD = "hard"


@dataclass(frozen=True)
class Session:
    id: str
    sport: Sport
    name: str
    minutes: int
    intensity: Intensity = Intensity.EASY
    key: bool = False
    long: bool = False
    legs: bool = False  # strength that loads the legs
    priority: int = 20  # cost of dropping it
    # Which version of its workout this week (`workouts.LIBRARY` variants), chosen by `planner.variant_of`.
    variant: int = 0
    # Easy aerobic work (endurance and recovery runs and rides, strides at most) that can go on a commute. Never
    # intervals, tempo, long sessions or bricks: traffic, stops and a backpack make paces and power unreliable.
    commute: bool = False
    # A threshold test (a test week's swim CSS, 20-minute bike or 30-minute run test): it goes on fresh legs.
    test: bool = False
    # Peak's race rehearsal brick: done on fresh legs, so the day before holds no hard session and no long one
    # (`scheduler.solve`).
    rehearsal: bool = False
    # Race week's openers and shakeout: for the day before the race (`scheduler.RACE_WEEK_COST`).
    eve: bool = False
    # A version for a day away from home (`planner.away_swap`): what it was instead, "gym, 60 min". A strength swap
    # is body weight and needs no gym.
    swapped_from: str = ""
    # Why the plan changed this session's length before scheduling: another session of its sport, too short to be
    # worth doing, went into it (`races.fit_sport`). A line under Trade-offs.
    trade_off: str = ""
    # The length a key session's hard work is sized for, when easy minutes from a dropped session were folded into it
    # (`races.fit_sport`): the workout holds that session's work and the extra minutes go to its warm-up and
    # cool-down (`workouts.workout`). 0: sized for its minutes.
    work: int = 0
    # A test-day version of a strength session (`planner.strength_versions`): the muscles it trained instead ("full
    # body"). A row under "Changes the app made", with Undo.
    switched_from: str = ""

    @property
    def part(self) -> str:
        """What a strength session trains ("full body", "upper body and core"); empty for other sports."""
        return self.name.removeprefix(STRENGTH_PREFIX).strip().lower() if self.sport is Sport.STRENGTH else ""

    @property
    def upper(self) -> bool:
        """Strength that loads the arms, shoulders and back: what a swim test needs fresh."""
        return self.part in UPPER_PARTS

    @property
    def endurance(self) -> bool:
        return self.sport is not Sport.STRENGTH

    @property
    def hard(self) -> bool:
        return self.intensity is Intensity.HARD

    @property
    def fresh(self) -> bool:
        """A session that needs fresh legs: a threshold test, or a key hard session (intervals)."""
        return self.endurance and (self.test or (self.key and self.hard and not self.long))


@dataclass(frozen=True)
class Week:
    index: int  # 0-based
    start: date  # Monday
    phase: Phase
    hours: float
    recovery: bool
    race_week: bool
    # A test week: its threshold sessions become the swim CSS, 20-minute bike and 30-minute run tests.
    test: bool = False
    # The most running this week, in hours, while running ramps up more slowly than the week (`season`). None: the
    # run gets its share.
    run_hours: float | None = None
    # A week below the week before it that isn't a recovery, taper or race week: the week before's hours, and why
    # this one is lower, for the Week page.
    lower_from: float | None = None
    lower_why: str | None = None
    # A taper week's longest ride and run, in minutes: the longest of the weeks before the taper, cut like the week's
    # hours (`season`). None: no cap.
    longest_ride: int | None = None
    longest_run: int | None = None

    @property
    def number(self) -> int:
        return self.index + 1


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _round_half(x: float) -> float:
    return round(x * 2) / 2


def next_monday(today: date) -> date:
    """The default plan start: the Monday after today (today, if it is a Monday)."""
    return today + timedelta(days=-today.weekday() % 7)


# Race week trains at this share of the top of the hours range, race day not counted (docs/training-science.md,
# "Taper"): the last step of a taper that cut 20% three weeks out and a third two weeks out. Never below
# RACE_WEEK_MIN_HOURS, enough for a sprint's few short sessions.
RACE_WEEK = 0.3
RACE_WEEK_MIN_HOURS = 2.5

# A plan runs from 6 to 52 weeks, race week included.
MIN_WEEKS = 6
MAX_WEEKS = 52
# Prep grows to this before Base repeats a 4-week block.
MAX_PREP_WEEKS = 6
BLOCK_WEEKS = 4

_ORDER = list(Phase)

# A plan that starts below its hours ramps up by this share a week at most, and at least half an hour; running alone
# by a smaller share, at least a quarter of an hour (docs/training-science.md, "Starting volume"). Most of the week's
# hours are swim and bike, which load the body less than running.
RAMP_PER_WEEK = 0.15
RAMP_MIN_STEP = 0.5
RUN_RAMP_PER_WEEK = 0.10
RUN_RAMP_MIN_STEP = 0.25
# Recent training under this share of the lowest weekly hours adds a short Base block before Build, if the plan has
# room: Build keeps at least MIN_BUILD_WEEKS.
WELL_BELOW = 0.75
MIN_BUILD_WEEKS = 3


def plan_weeks(settings: Settings) -> int:
    """Weeks from the plan start to race week, race week included."""
    return (monday_of(settings.race_date) - monday_of(settings.plan_start)).days // 7 + 1


def check_length(settings: Settings) -> int:
    total = plan_weeks(settings)
    if not MIN_WEEKS <= total <= MAX_WEEKS:
        raise ValueError(
            f"Training must start {MIN_WEEKS} to {MAX_WEEKS} weeks before the race. This plan would be {total} weeks."
        )
    return total


def _phases(race: RaceType, total: int, count: int, after: Phase | None = None) -> list[Phase]:
    """Phases for the last `count` weeks of a `total`-week plan.

    Taper and Peak come from the race type. A short lead time trims Prep, then Base, and keeps
    Build; Build gets shorter only when there is no Base left. A long lead time adds Prep weeks
    and repeats 4-week Base blocks. `after` is the phase of the week before these: none of them
    goes back to an earlier phase.
    """
    taper = min(race.taper(total), count)
    peak = min(race.peak(total), count - taper)
    rest = count - taper - peak
    build = min(race.max_build_weeks, rest)
    rest -= build
    base = min(race.max_base_weeks, rest)
    prep = rest - base
    if prep > MAX_PREP_WEEKS:
        blocks = -(-(prep - MAX_PREP_WEEKS) // BLOCK_WEEKS)
        base += blocks * BLOCK_WEEKS
        prep -= blocks * BLOCK_WEEKS
    phases = [Phase.PREP] * prep + [Phase.BASE] * base + [Phase.BUILD] * build
    phases += [Phase.PEAK] * peak + [Phase.TAPER] * taper
    if after is not None:
        phases = [max(p, after, key=_ORDER.index) for p in phases]
    return phases


def season(settings: Settings) -> list[Week]:
    """Weeks from the plan start to race week, with phase, hours and recovery flags.

    Weeks in `settings.finished_weeks` keep their phase, hours and recovery flag; the weeks after
    the last of them are planned from there to race day.
    """
    total = check_length(settings)
    first = monday_of(settings.plan_start)
    race_monday = monday_of(settings.race_date)
    race = race_type(settings)
    kept = {f.start: f for f in settings.finished_weeks if first <= f.start < race_monday}
    mondays = [first + timedelta(weeks=i) for i in range(total)]
    done = max((i + 1 for i, m in enumerate(mondays) if m in kept), default=0)
    if done:
        whole = _phases(race, total, total)
        head = [Phase(kept[m].phase) if m in kept else whole[i] for i, m in enumerate(mondays[:done])]
        phases = head + _phases(race, total, total - done, after=head[-1])
    else:
        phases = _phases(race, total, total)

    lo, hi = settings.min_hours, settings.max_hours
    finished = [kept[m] for m in mondays[:done] if m in kept]
    start = starting_hours(settings, finished)
    # A figure measured after the plan started (Garmin connected in week 3) is where the weeks from then on start,
    # while none of them is finished. Otherwise finished weeks stand for the athlete's training since the start, and
    # the ramp continues from them.
    volume = settings.starting_volume
    fresh = (
        bool(done)
        and settings.starting_hours_override is None
        and volume is not None
        and first < volume.before
        and first + timedelta(weeks=done) <= volume.before
    )
    measured = settings.starting_hours_override is not None or settings.starting_volume is not None
    # The week the starting figure stands for: the plan's first, or the week a figure measured later was measured for.
    since = volume.before if settings.starting_hours_override is None and volume is not None else first
    if measured and start < lo * WELL_BELOW:
        phases = phases[:done] + _base_first(phases[done:], start, lo)
    # Running climbs from the athlete's own running, more slowly than the week, until it reaches its share.
    run_cap = None
    if measured and start < lo and done < total:
        ramp_from = done if fresh else next((i for i, m in enumerate(mondays[:done]) if m >= since), done)
        run_cap = _run_start(settings, race, phases[ramp_from], start)
    weeks: list[Week] = []
    position = {p: 0 for p in Phase}
    previous = lo
    # The hours of the last loading week planned, which the next one may exceed only by the ramp.
    load: float | None = None
    top = 0.0  # the most hours any loading week reached
    for i, phase in enumerate(phases):
        k = position[phase]
        position[phase] += 1
        race_week = i == total - 1
        if (f := kept.get(mondays[i])) is not None:
            lower_from = lower_why = None
            if i and f.hours < previous and not f.recovery and phase is not Phase.TAPER and not race_week:
                measured_here = mondays[i] == since and since > first
                lower_from, lower_why = previous, _lower_why(settings, phase, max(previous, load or 0), measured_here)
            previous = f.hours
            weeks.append(
                Week(i, mondays[i], phase, f.hours, f.recovery, race_week, lower_from=lower_from, lower_why=lower_why)
            )
            if not f.recovery and phase is not Phase.TAPER:
                load = f.hours
                top = max(top, f.hours)
                if run_cap is not None and not fresh and mondays[i] >= since:
                    # Running ramped through the finished weeks as it would have been planned.
                    run_cap = _next_run_cap(run_cap, f.hours * race.shares(settings, phase)[Sport.RUN])
            continue
        if i == done and fresh:
            load = None  # the measured figure, not the finished weeks, is where the weeks still to plan start
        before = previous if i else None  # the week before's hours
        loaded = load  # the last loading week's hours, before this week
        recovery = phase in (Phase.PREP, Phase.BASE, Phase.BUILD) and k % 4 == 3
        if recovery:
            hours = lo - 3 if phase is Phase.PREP else _round_half(previous * 0.7)
        elif phase is Phase.PREP:
            # Prep eases in below the hours range; from the athlete's own starting figure when there is one, an hour
            # under it (at most the low end) in its first week (docs/training-science.md, "Starting volume").
            ease = lo - 2 if k == 0 else lo - 1
            hours = max(ease, min(start, lo) - (1 if k == 0 else 0)) if measured else ease
        elif phase is Phase.BASE:
            block, w = divmod(k, 4)
            hours = min(lo + 0.5 * (block + w), hi - 1)
        elif phase is Phase.BUILD:
            block, w = divmod(k, 4)
            hours = min(lo + 2 + 0.5 * (block + w), hi)
        elif phase is Phase.PEAK:
            hours = hi if k == 0 else hi - 2
        elif race_week:
            hours = _round_half(hi * RACE_WEEK)
        else:  # taper: the last week before race week at two thirds, any earlier one at 80%
            hours = round(hi * (0.67 if i == total - 2 else 0.8))
        least = RACE_WEEK_MIN_HOURS if race_week else 3.0
        hours = max(hours, least)
        if phase is Phase.TAPER or race_week:
            # The taper cuts from the athlete's peak: a plan that ramped up and never reached the top of the range
            # tapers in proportion.
            peak = top or start
            if peak < hi:
                hours = max(_round_half(hours * peak / hi), least)
        else:
            # Start near the athlete's recent training and ramp up from there; a recovery week never goes above the
            # loading week before it.
            cap = start if load is None else max(_floor_half(load * (1 + RAMP_PER_WEEK)), load + RAMP_MIN_STEP)
            if recovery:
                cap = load if load is not None else start
            hours = max(min(hours, cap), 3.0)
            if not recovery:
                load = hours
                top = max(top, hours)
        run_hours = None
        if run_cap is not None and not race_week:
            if hours * race.shares(settings, phase)[Sport.RUN] > run_cap:
                run_hours = round(run_cap, 2)
            elif not recovery:
                run_cap = None  # running has caught up with its share
            if run_cap is not None and not recovery and phase is not Phase.TAPER:
                run_cap = max(run_cap * (1 + RUN_RAMP_PER_WEEK), run_cap + RUN_RAMP_MIN_STEP)
        previous = hours
        lower_from = lower_why = None
        if before is not None and hours < before and not recovery and phase is not Phase.TAPER and not race_week:
            lower_from, lower_why = before, _lower_why(settings, phase, max(before, loaded or 0), i == done and fresh)
        weeks.append(
            Week(
                index=i,
                start=mondays[i],
                phase=phase,
                hours=hours,
                recovery=recovery,
                race_week=race_week,
                run_hours=run_hours,
                lower_from=lower_from,
                lower_why=lower_why,
            )
        )
    tests = tested_weeks(weeks)
    weeks = [replace(w, test=True) if w.index in tests else w for w in weeks]
    return _taper_caps(settings, race, weeks)


def _taper_caps(settings: Settings, race: RaceType, weeks: list[Week]) -> list[Week]:
    """Each taper week (not race week) with its longest ride and run: the longest of the weeks before the taper, cut
    by the taper week's share of the most hours any of them reached, so no taper session is longer than the long
    sessions before it (docs/training-science.md, "Taper")."""
    before = [w for w in weeks if w.phase is not Phase.TAPER and not w.race_week]
    if not before or not any(w.phase is Phase.TAPER and not w.race_week for w in weeks):
        return weeks
    ride, run = _longest_before(settings, race, before)
    top = max(w.hours for w in before)
    out = []
    for w in weeks:
        if w.phase is Phase.TAPER and not w.race_week:
            share = min(w.hours / top, 1.0)
            w = replace(w, longest_ride=_floor_five(ride * share) or None, longest_run=_floor_five(run * share) or None)
        out.append(w)
    return out


# The longest ride and run before the taper, by the settings they were planned from: building every week's sessions
# takes milliseconds, and `season` runs often.
_LONGEST: dict[str, tuple[int, int]] = {}


def _longest_before(settings: Settings, race: RaceType, before: list[Week]) -> tuple[int, int]:
    """The longest ride (a brick's ride part at least: the brick less the longest run off the bike) and long run of
    the weeks `before` the taper."""
    key = settings.model_dump_json()
    if (found := _LONGEST.get(key)) is not None:
        return found
    ride = run = 0
    for w in before:
        for s in race.library(race, settings, w):
            if not s.long:
                continue
            if s.sport is Sport.BIKE:
                ride = max(ride, s.minutes)
            elif s.sport is Sport.BRICK:
                ride = max(ride, s.minutes - race.caps.brick_run)
            elif s.sport is Sport.RUN:
                run = max(run, s.minutes)
    if len(_LONGEST) >= 64:
        _LONGEST.clear()
    _LONGEST[key] = (ride, run)
    return ride, run


def _floor_five(x: float) -> int:
    return int(math.floor(x / 5 + 1e-9) * 5)


def starting_hours(settings: Settings, finished: list[FinishedWeek] | None = None) -> float:
    """Where the weeks still to plan start: the athlete's own figure from Settings, else their recent weekly hours,
    else the last finished week's hours, else the low end of the hours range (no history)."""
    if settings.starting_hours_override is not None:
        return max(_round_half(settings.starting_hours_override), 3.0)
    if settings.starting_volume is not None:
        return max(_round_half(settings.starting_volume.hours), 3.0)
    if finished:
        return finished[-1].hours
    return settings.min_hours


def _next_run_cap(run_cap: float, run: float) -> float | None:
    """The run cap after a finished loading week with ``run`` hours of its share: None once running has caught up."""
    if run <= run_cap:
        return None
    return max(run_cap * (1 + RUN_RAMP_PER_WEEK), run_cap + RUN_RAMP_MIN_STEP)


def _lower_why(settings: Settings, phase: Phase, before: float, measured: bool) -> str:
    """Why a week that isn't a recovery, taper or race week is below the week before: the figure measured after the
    plan started, Peak's second week, or the hours range in Settings."""
    if measured and settings.starting_volume is not None:
        v = settings.starting_volume
        return (
            f"Your synced training measured {v.hours:g} h a week before {v.before:%b %-d}: the weeks still to plan "
            "start from it and build again."
        )
    if phase is Phase.PEAK:
        return "Peak's second week eases off ahead of the taper."
    if before > settings.max_hours:
        return f"Your weekly hours in Settings go up to {settings.max_hours:g} h."
    return f"{phase.value} weeks follow your hours range in Settings ({settings.min_hours:g}–{settings.max_hours:g} h)."


def _run_start(settings: Settings, race: RaceType, phase: Phase, start: float) -> float:
    """The running the run ramp starts from: the athlete's recent running, else the run's share of the start."""
    volume = settings.starting_volume
    if settings.starting_hours_override is None and volume is not None and volume.run_hours is not None:
        return volume.run_hours
    return start * race.shares(settings, phase)[Sport.RUN]


def _base_first(phases: list[Phase], start: float, lo: float) -> list[Phase]:
    """A short Base block before Build, taken from Build's first weeks, when recent training is well below the hours:
    as many weeks as the ramp needs to reach the lowest hours, at most one block, while Build keeps its minimum."""
    need = math.ceil(math.log(lo / max(start, 1.0)) / math.log(1 + RAMP_PER_WEEK))
    base = phases.count(Phase.BASE)
    build = phases.count(Phase.BUILD)
    add = min(need, BLOCK_WEEKS) - base
    add = min(add, build - MIN_BUILD_WEEKS)
    if add <= 0:
        return phases
    first = phases.index(Phase.BUILD)
    return phases[:first] + [Phase.BASE] * add + phases[first + add :]


def _floor_half(x: float) -> float:
    return math.floor(x * 2 + 1e-9) / 2


def tested_weeks(weeks: list[Week]) -> set[int]:
    """Indexes of the test weeks: one in Prep, then the recovery week that closes each Base and Build block.

    The Prep test is the second Prep week (the first eases in), or the only one; a plan without Prep tests in its
    first week. Testing in a recovery week means the athlete arrives fresh, and each block after it trains from
    new thresholds.
    """
    prep = [w.index for w in weeks if w.phase is Phase.PREP]
    first = prep[min(1, len(prep) - 1)] if prep else weeks[0].index
    tests = set() if weeks[first].race_week else {first}
    tests |= {w.index for w in weeks if w.recovery and w.phase in (Phase.BASE, Phase.BUILD)}
    return tests


def next_test_week(weeks: list[Week], today: date) -> Week | None:
    """The first test week that has not ended by today."""
    return next((w for w in weeks if w.test and not is_past(w, today)), None)


def last_test_week(weeks: list[Week], day: date) -> Week | None:
    """The latest test week that has started by `day`."""
    return next((w for w in reversed(weeks) if w.test and w.start <= day), None)


def phase_lengths(weeks: list[Week]) -> list[tuple[Phase, int, date, date]]:
    """(phase, weeks, first day, last day) for each phase in the season, in order."""
    lengths: list[tuple[Phase, int, date, date]] = []
    for phase in Phase:
        mine = [w for w in weeks if w.phase is phase]
        if mine:
            lengths.append((phase, len(mine), mine[0].start, mine[-1].start + timedelta(days=6)))
    return lengths


def is_past(week: Week, today: date) -> bool:
    """The whole week is before today."""
    return week.start + timedelta(days=7) <= today


def keep_finished_weeks(old: Settings, new: Settings, today: date, planned: Collection[date]) -> Settings:
    """`new`, keeping every finished week of `old`'s plan as it was.

    A finished week is over and was planned (its Monday is in `planned`). Past weeks that were
    never planned, from a start date in the past, follow the new settings.
    """
    kept = {f.start: f for f in old.finished_weeks}
    for week in season(old):
        if is_past(week, today) and week.start in planned:
            kept[week.start] = FinishedWeek(
                start=week.start, phase=week.phase.value, hours=week.hours, recovery=week.recovery
            )
    return new.model_copy(update={"finished_weeks": [kept[m] for m in sorted(kept)]})


def week_for(settings: Settings, monday: date) -> Week | None:
    for week in season(settings):
        if week.start == monday:
            return week
    return None


def _m(x: float) -> int:
    """Round minutes to the nearest 5."""
    return max(15, int(round(x / 5) * 5))


@dataclass
class _Builder:
    sessions: list[Session] = field(default_factory=list)

    def add(self, sport: Sport, name: str, minutes: float, **kw) -> None:
        n = sum(1 for s in self.sessions if s.sport is sport)
        self.sessions.append(Session(id=f"{sport.value}-{n + 1}", sport=sport, name=name, minutes=_m(minutes), **kw))

    def fill(self, sport: Sport, name: str, minutes: float, longest: int) -> None:
        """Spread the remaining easy minutes over as few sessions as fit in `longest` minutes."""
        if minutes < 20:
            return
        count = math.ceil(minutes / longest)
        for _ in range(count):
            self.add(sport, name, minutes / count, priority=15, commute=sport in (Sport.RUN, Sport.BIKE))


def sessions_for(settings: Settings, week: Week) -> list[Session]:
    """The sessions the scheduler must place this week: the race type's, then strength."""
    race = race_type(settings)
    sessions = race.library(race, settings, week)
    if week.race_week:
        return sessions
    minutes = _strength_minutes(week)
    for i, part in enumerate(strength_parts(settings.strength_split, strength_count(settings, week))):
        sessions.append(
            Session(
                id=f"strength-{i + 1}",
                sport=Sport.STRENGTH,
                name=f"{STRENGTH_PREFIX}{part}",
                minutes=minutes,
                legs=part in LEG_PARTS,
                priority=35,
            )
        )
    return sessions


# What each strength session trains, in the order a week fills them: legs first, since the legs
# are what the athlete would miss most if the week holds fewer.
STRENGTH_ROTATION = {
    StrengthSplit.FULL_BODY: ("full body",),
    StrengthSplit.UPPER_LOWER: ("lower", "upper"),
    StrengthSplit.PUSH_PULL_LEGS: ("legs", "push", "pull"),
}
# Sessions that train legs: never the day before a long session.
LEG_PARTS = {"full body", "lower", "legs"}
# Sessions that train the arms, shoulders and back (a swim test's muscles). Body weight (a day away) is full body.
UPPER_PARTS = {"full body", "upper", "push", "pull", "body weight", "upper body and core"}
# A strength session's versions for a threshold test (`planner.strength_versions`): no squats, deadlifts, lunges or
# jumps by a bike or run test, no pulling, pressing or shoulder work by a swim test (docs/training-science.md).
UPPER_AND_CORE = "upper body and core"
LOWER_AND_CORE = "lower body and core"
STRENGTH_PREFIX = "Strength: "


def strength_parts(split: StrengthSplit, count: int) -> list[str]:
    rotation = STRENGTH_ROTATION[split]
    return [rotation[i % len(rotation)] for i in range(count)]


def strength_count(settings: Settings, week: Week) -> int:
    """Strength sessions this week: the athlete's number, lowered by the phase.

    A recovery week, and a Build week at the most hours, hold one fewer (never below one). Peak
    holds one fewer, at most two; Taper one; race week none.
    """
    n = settings.strength_sessions
    if n == 0 or week.race_week:
        return 0
    if week.phase in (Phase.PREP, Phase.BASE, Phase.BUILD):
        lighter = week.recovery or (week.phase is Phase.BUILD and week.hours >= settings.max_hours)
        return max(n - 1, 1) if lighter else n
    if week.phase is Phase.PEAK:
        return min(max(n - 1, 1), 2)
    return 1


def _strength_minutes(week: Week) -> int:
    if week.phase in (Phase.PREP, Phase.BASE):
        return 60
    if week.phase is Phase.BUILD:
        return 45
    return 30


def race_type(settings: Settings) -> RaceType:
    """The settings' race type (see `races.py`, which builds on the types here)."""
    from .races import race_type as lookup

    return lookup(settings)
