"""Race types: everything race-specific the plan reads.

A race type says which sports a race has, how its time splits into legs, how a balanced
athlete's week splits between its sports (weaker sports get more), how long its phases
and taper are, the caps on its long sessions, and which sessions each phase holds (its session
library; a triathlon's hard swim, ride and run take turns through their phase's, `SWIM_HARD`, `BIKE_HARD`, `RUN_HARD`).
`plan.season` and `plan.sessions_for` read everything race-specific from here, so a new kind of race is a
new `RaceType`, not a change to the plan.

The triathlon distances are defined here: Sprint, Olympic, 70.3, Ironman, and Custom, whose
caps, taper and hours are interpolated from its leg distances between the standard ones. A running plan
(`Settings.run_plan`) is a race type with one run leg, built from its template in `running.py` (`running_type`);
whether a plan ends with a race at all is `has_race`.

A race type also has the minimum long run and the shortest useful length of each session. One too short is folded into
the rest of its sport (`fit_sport`), its minutes easy in a key session (`Session.work`), and a test or recovery week
is kept within its hours by dropping whole sessions (`to_target`). `home_versions` gives the week's versions for what
the athlete has: body-weight strength without a gym, easy run-walk while running is limited. Race week is sized from
the race, the athlete's hours and the days before the race (`race_week_sessions`).

The race estimate comes from the thresholds. The goal time has its split per leg, the race-pace effort, the leg
furthest behind and the realism check.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import date
from enum import StrEnum

from ..core import breaks
from ..core.settings import CUSTOM, RunLimit, Settings
from . import course, running
from .course import bike_watts, flat_speed_mps
from .sessions import (
    BIKE_THRESHOLD,
    BIKE_VO2MAX,
    RUN_TEST,
    RUN_WALK_PREFIX,
    SHORTEST_EASY,
    TEST_MINUTES,
    Intensity,
    Phase,
    Session,
    Sport,
    Week,
    _Builder,
    rotated,
)

# Reference paces for a race's typical duration, used to split a goal time into legs.
# Minutes per km: swim 2:00 /100 m, bike 31 km/h, run 5:15 /km; a 70.3 comes to 5:30.
REFERENCE_PACE = {Sport.SWIM: 20.0, Sport.BIKE: 60 / 31, Sport.RUN: 5.25}


@dataclass(frozen=True)
class Leg:
    """One part of the race: a sport over a distance, or a transition (no sport)."""

    name: str
    sport: Sport | None = None
    km: float = 0.0
    minutes: float = 0.0  # a transition's typical length; legs with a sport use the reference pace

    @property
    def typical_minutes(self) -> float:
        if self.sport is None:
            return self.minutes
        return self.km * REFERENCE_PACE.get(self.sport, 6.0)


@dataclass(frozen=True)
class Caps:
    """Longest sessions, in minutes."""

    long_ride: int = 240
    brick_ride: int = 210
    long_run: int = 120
    brick_run: int = 40
    # The shortest long run, whatever the week's run time or the run ramp: an easy long run of about this long is
    # where a race of this distance starts (docs/training-science.md, "Starting volume").
    min_long_run: int = 60
    # The longest endurance swim; more endurance swimming becomes another swim.
    endurance_swim: int = 90


@dataclass(frozen=True)
class RaceEffort:
    """How hard a race's legs are held, from the athlete's thresholds (see `estimate`).

    Longer races are held further below threshold. The figures are coaching guidance, not measurements
    (docs/training-science.md, "Race estimate").
    """

    swim_css_plus_s: float = 9.0  # seconds per 100 m slower than CSS
    bike_ftp: float = 0.77  # share of FTP
    run_threshold: float = 0.90  # share of threshold speed


SessionLibrary = Callable[["RaceType", Settings, Week], list[Session]]


class SplitGroup(StrEnum):
    """Phases that share a sport split: the rows of the split in Settings."""

    BASE = "base"  # Prep and Base
    BUILD = "build"
    PEAK = "peak"  # Peak and Taper


SPLIT_LABELS = {SplitGroup.BASE: "Prep and Base", SplitGroup.BUILD: "Build", SplitGroup.PEAK: "Peak and Taper"}


def split_group(phase: Phase) -> SplitGroup:
    if phase in (Phase.PREP, Phase.BASE):
        return SplitGroup.BASE
    if phase is Phase.BUILD:
        return SplitGroup.BUILD
    return SplitGroup.PEAK


# Whole percent of the week per sport, in the race type's sport order, by split group.
Split = dict[SplitGroup, tuple[int, ...]]

# Points of the week each weaker sport gains, taken from the other sports in proportion to their share.
WEAKER_POINTS = 4
# The most points a sport with priority for a few weeks gains (`Settings.priorities`), taken the same way, on top of
# the weaker sports, the goal's emphasis or the athlete's own split.
PRIORITY_POINTS = 4


def weaken(percents: tuple[int, ...], sports: tuple[Sport, ...], weaker: Collection[Sport]) -> tuple[int, ...]:
    """`percents` with `WEAKER_POINTS` more for each weaker sport, still adding up to 100.

    No weaker sport, or every sport weaker, leaves the split as it is.
    """
    weak = [i for i, s in enumerate(sports) if s in weaker]
    strong = [i for i, s in enumerate(sports) if s not in weaker]
    if not weak or not strong:
        return percents
    out = [float(p) for p in percents]
    points = WEAKER_POINTS * len(weak)
    strong_total = sum(percents[i] for i in strong)
    for i in weak:
        out[i] += WEAKER_POINTS
    for i in strong:
        out[i] -= points * percents[i] / strong_total
    return whole_percent(out)


def whole_percent(values: list[float]) -> tuple[int, ...]:
    """`values` rounded to whole percent adding up to 100; the remainder goes to the largest."""
    rounded = [round(v) for v in values]
    rounded[max(range(len(values)), key=lambda i: values[i])] += 100 - sum(rounded)
    return tuple(rounded)


@dataclass(frozen=True)
class RaceType:
    key: str
    label: str
    legs: tuple[Leg, ...]
    # Suggested weekly training hours (the athlete can change them).
    hours: tuple[float, float]
    library: SessionLibrary
    # A balanced athlete's share of the week per sport, by split group (whole percent, in
    # `sports` order). Weaker sports move it (`suggested_split`). None: equal shares.
    split: Split | None = field(default=None, hash=False)
    caps: Caps = Caps()
    bricks: bool = False
    taper_weeks: int = 2
    # The taper on a plan shorter than `long_plan_weeks` (None: always `taper_weeks`).
    short_plan_taper_weeks: int | None = None
    long_plan_weeks: int = 20
    peak_weeks: int = 2
    max_build_weeks: int = 8
    max_base_weeks: int = 12
    # Share of the main sport's time in Build and Peak spent at race pace, per sport.
    race_pace: dict[Sport, float] | None = None
    # Shown under the distance picker.
    summary: str = ""
    effort: RaceEffort = RaceEffort()

    @property
    def sports(self) -> tuple[Sport, ...]:
        seen: list[Sport] = []
        for leg in self.legs:
            if leg.sport is not None and leg.sport not in seen:
                seen.append(leg.sport)
        return tuple(seen)

    @property
    def km(self) -> float:
        return sum(leg.km for leg in self.legs)

    def summary_in(self, miles: bool = False) -> str:
        """The distance picker's line in the athlete's unit: "1.9 km swim, 90 km bike, 21.1 km run." or "1.2 mi swim,
        56 mi bike, 13.1 mi run.". A race without its own line has none."""
        if not self.summary or not miles:
            return self.summary
        legs = [f"{format_km(leg.km, miles)} {leg.name.lower()}" for leg in self.legs if leg.sport is not None]
        return ", ".join(legs) + "."

    def taper(self, total_weeks: int) -> int:
        if self.short_plan_taper_weeks is not None and total_weeks < self.long_plan_weeks:
            return self.short_plan_taper_weeks
        return self.taper_weeks

    def peak(self, total_weeks: int) -> int:
        return self.peak_weeks if total_weeks >= 10 else 1

    def typical_minutes(self) -> float:
        return sum(leg.typical_minutes for leg in self.legs)

    def goal_split(self, goal_seconds: int, minutes: list[float] | None = None) -> list[tuple[Leg, int]]:
        """The goal time split over the legs in proportion to their typical times, or to ``minutes`` (`goal_legs`)."""
        minutes = minutes or [leg.typical_minutes for leg in self.legs]
        total = sum(minutes)
        split: list[tuple[Leg, int]] = []
        used = 0
        for i, leg in enumerate(self.legs):
            if i == len(self.legs) - 1:
                seconds = goal_seconds - used
            else:
                seconds = round(goal_seconds * minutes[i] / total)
            used += seconds
            split.append((leg, seconds))
        return split

    def suggested_split(self, weaker: Collection[str]) -> Split:
        """The split suggested for an athlete weaker at the sports in `weaker` (sport values)."""
        sports = self.sports
        even = whole_percent([100 / len(sports)] * len(sports))
        base = self.split or {group: even for group in SplitGroup}
        weak = {s for s in sports if s.value in weaker}
        return {group: weaken(base[group], sports, weak) for group in SplitGroup}

    def own_split(self, settings: Settings) -> Split | None:
        """The athlete's own split from Advanced, in percent, or None when they follow the suggestion."""
        if self.sports != TRIATHLON_SPORTS:
            return None
        rows = {SplitGroup.BASE: settings.split_base, SplitGroup.BUILD: settings.split_build}
        rows[SplitGroup.PEAK] = settings.split_peak
        if all(row is None for row in rows.values()):
            return None
        suggested = self.suggested_split(self.weaker(settings))
        return {
            group: suggested[group] if row is None else whole_percent([v * 100 for v in row])
            for group, row in rows.items()
        }

    def sport_split(self, settings: Settings) -> Split:
        """The split the plan uses: the athlete's own, or the suggested one."""
        return self.own_split(settings) or self.suggested_split(self.weaker(settings))

    def weaker(self, settings: Settings) -> list[str]:
        """The sports the split favours: the athlete's weaker sports, and the one furthest behind its goal time
        (`goal_emphasis`), if it isn't one of them already."""
        sport = goal_emphasis(self, settings)
        if sport is None or sport.value in settings.weaker_sports:
            return list(settings.weaker_sports)
        return [*settings.weaker_sports, sport.value]

    def shares(
        self, settings: Settings, phase: Phase, priority: Sport | None = None, points: float = 0
    ) -> dict[Sport, float]:
        """Share of the week's endurance time per sport in `phase`, with ``points`` more for the sport with
        ``priority`` that week (`Week.priority`), from the others in proportion to their share."""
        percents = self.sport_split(settings)[split_group(phase)]
        shares = {sport: p / 100 for sport, p in zip(self.sports, percents, strict=True)}
        others = sum(s for sport, s in shares.items() if sport is not priority)
        if priority not in shares or not points or not others:
            return shares
        more = min(points / 100, others / 2)  # never all the others have, whatever the athlete's own split
        return {sport: s + more if sport is priority else s - more * s / others for sport, s in shares.items()}

    def race_minutes(self, goal_seconds: int | None) -> int:
        """How long race day's race takes: the goal time, or the typical time."""
        minutes = goal_seconds / 60 if goal_seconds else self.typical_minutes()
        return int(round(minutes / 5) * 5)


# --- Triathlon ---------------------------------------------------------------------------


TRIATHLON_SPORTS = (Sport.SWIM, Sport.BIKE, Sport.RUN)


def _split(base: tuple[int, int, int], build: tuple[int, int, int], peak: tuple[int, int, int]) -> Split:
    return {SplitGroup.BASE: base, SplitGroup.BUILD: build, SplitGroup.PEAK: peak}


# A triathlon's hard ride and hard run, by phase: each loading week of a phase takes the next one (`Week.turn`,
# `hard_session`), so no phase is the same hard session every week (docs/training-science.md, "Variety"). Prep, a
# few weeks of easing in, keeps the first. A short race (a bike leg up to `SHORT_BIKE_KM`, a run leg up to
# `SHORT_RUN_KM`) is raced near threshold: it builds with threshold and VO2max work and holds its race pace in
# repeats; a longer one holds race pace steadily, as it is raced. The ride's and the run's lists are in a different
# order, so a week never holds the same kind of hard work in both (VO2max on the bike and on the run).
SHORT_BIKE_KM = 40.0
SHORT_RUN_KM = 10.0
Rotation = dict[Phase, tuple[str, ...]]
_BIKE_BASE = ("Sweet-spot intervals", "Tempo ride")
_RUN_BASE = ("Tempo or hills", "Hill repeats")
BIKE_HARD: dict[bool, Rotation] = {
    True: {
        Phase.BASE: _BIKE_BASE,
        Phase.BUILD: (BIKE_THRESHOLD, BIKE_VO2MAX, "Race-pace intervals"),
        Phase.PEAK: ("Race-pace intervals", BIKE_VO2MAX),
    },
    False: {
        Phase.BASE: _BIKE_BASE,
        Phase.BUILD: ("Race-pace intervals", BIKE_THRESHOLD, "Sweet-spot intervals"),
        Phase.PEAK: ("Race-pace intervals", BIKE_THRESHOLD),
    },
}
RUN_HARD: dict[bool, Rotation] = {
    True: {
        Phase.BASE: _RUN_BASE,
        Phase.BUILD: ("VO2max intervals", "Tempo run", "Threshold intervals"),
        Phase.PEAK: ("Race-pace repeats", "Threshold intervals"),
    },
    False: {
        Phase.BASE: _RUN_BASE,
        Phase.BUILD: ("Threshold intervals", "Tempo run", "Race-pace run"),
        Phase.PEAK: ("Race-pace run", "Tempo run"),
    },
}
# The hard swim, for every distance: CSS sets all through, a speed set beside them in Base and Build, and the race's
# own pace in long repeats from Build on. The taper keeps CSS; race week has its swim with race-pace efforts.
SWIM_HARD: Rotation = {
    Phase.BASE: ("Threshold intervals (CSS)", "Speed set"),
    Phase.BUILD: ("Threshold intervals (CSS)", "Race-pace swim", "Speed set"),
    Phase.PEAK: ("Race-pace swim", "Threshold intervals (CSS)"),
}
# The most minutes of a hard ride (the run's are `running.HARD_MOST`): the repeats fill a session this long, and
# what the week's riding has beyond it is endurance riding.
BIKE_HARD_MOST = {"Tempo ride": 90, BIKE_THRESHOLD: 80, BIKE_VO2MAX: 70}


def _leg_km(race: RaceType, sport: Sport) -> float:
    return sum(leg.km for leg in race.legs if leg.sport is sport)


def short_leg(race: RaceType, sport: Sport) -> bool:
    """Whether the race's bike or run leg is a short one, raced near threshold."""
    return _leg_km(race, sport) <= (SHORT_BIKE_KM if sport is Sport.BIKE else SHORT_RUN_KM)


def hard_session(race: RaceType, sport: Sport, week: Week) -> str:
    """The hard swim, ride or run a week holds: its phase's next one (`SWIM_HARD`, `BIKE_HARD`, `RUN_HARD`), and
    the first of Base's in Prep and the taper."""
    if sport is Sport.SWIM:
        names = SWIM_HARD
    else:
        names = (BIKE_HARD if sport is Sport.BIKE else RUN_HARD)[short_leg(race, sport)]
    if week.phase not in names:  # Prep eases in, and the taper stays simple
        return names[Phase.BASE][0]
    return rotated(names[week.phase], week.turn)[0]


def hard_most(sport: Sport, name: str, otherwise: int) -> int:
    """The most minutes of the hard session ``name``; ``otherwise`` for one without a figure of its own."""
    if sport is Sport.BIKE:
        return BIKE_HARD_MOST.get(name, otherwise)
    return min(running.HARD_MOST.get(name, otherwise), otherwise)


def race_pace_run_name(race: RaceType) -> str:
    """The run at race pace of a taper and race week: repeats for a short run leg, one steady block for a longer one
    (as a running plan's, `running.py`)."""
    return "Race-pace repeats" if short_leg(race, Sport.RUN) else "Race-pace run"


def triathlon_sessions(race: RaceType, settings: Settings, week: Week) -> list[Session]:
    """Swim, bike and run sessions for one week of a triathlon plan."""
    total = week.hours * 60
    shares = race.shares(settings, week.phase, week.priority, week.priority_points)
    swim, bike, run = (total * shares[s] for s in (Sport.SWIM, Sport.BIKE, Sport.RUN))
    if week.run_hours is not None and run > week.run_hours * 60:
        # Running ramps up more slowly than the week (`plan.season`): the rest goes to the swim and the bike.
        extra = run - week.run_hours * 60
        run = week.run_hours * 60
        rest = shares[Sport.SWIM] + shares[Sport.BIKE]
        swim += extra * shares[Sport.SWIM] / rest
        bike += extra * shares[Sport.BIKE] / rest
    hard = Intensity.EASY if week.recovery else Intensity.HARD
    caps = race.caps
    shortest_long_run = min(caps.min_long_run, caps.long_run)
    usual_long_run = shortest_long_run
    run_test = week.test
    if week.run_hours is not None:
        # Running is still building up from the athlete's own (`plan.season`): the long run's floor and a test week's
        # run test fit inside the week's running instead of outgrowing it (`_ramp_notes` says so).
        shortest_long_run = min(
            shortest_long_run, max(int(run * RAMPING_LONG_SHARE) // 5 * 5, SHORTEST_EASY[Sport.RUN])
        )
        if run_test and run < TEST_MINUTES[Sport.RUN] + shortest_long_run:
            run_test = False
    pace = race.race_pace or {}
    b = _Builder()

    if week.race_week:
        return race_week_sessions(race, swim, bike, run, total, settings.race_date.weekday())

    key = not week.recovery
    test = week.test

    # Swim: technique, endurance, and the hard swim (CSS, a speed set or the race's pace).
    b.add(Sport.SWIM, "Technique and drills", swim * 0.27, priority=15)
    endurance = swim * 0.36
    count = math.ceil(endurance / caps.endurance_swim)
    for _ in range(count):
        b.add(Sport.SWIM, "Endurance swim", endurance / count, priority=25)
    if test:
        b.add(Sport.SWIM, test_name(settings, Sport.SWIM), max(swim * 0.37, TEST_MINUTES[Sport.SWIM]), **_TEST)
    else:
        b.add(Sport.SWIM, hard_session(race, Sport.SWIM, week), swim * 0.37, intensity=hard, key=key, priority=50)

    if week.phase in (Phase.PREP, Phase.BASE):
        long_ride = min(bike * 0.5, caps.long_ride)
        ride = hard_session(race, Sport.BIKE, week)
        intervals = min(bike * 0.25, hard_most(Sport.BIKE, ride, 90))
        b.add(Sport.BIKE, "Long ride", long_ride, key=True, long=True, priority=100)
        intervals = _hard_or_test(b, week, Sport.BIKE, ride, intervals, hard, key)
        b.fill(Sport.BIKE, "Endurance ride", bike - long_ride - intervals, 90)
        long_run = max(min(run * 0.4, caps.long_run), shortest_long_run)
        fast = hard_session(race, Sport.RUN, week)
        tempo = min(run * 0.25, hard_most(Sport.RUN, fast, 60))
        b.add(
            Sport.RUN,
            "Long run",
            long_run,
            key=True,
            long=True,
            priority=100,
        )
        tempo = _hard_or_test(b, week, Sport.RUN, fast, tempo, hard, key, run_test)
        b.fill(Sport.RUN, "Easy run with strides", run - long_run - tempo, min(60, long_run))
        run_left, bike_left = run, bike
    elif week.phase is Phase.TAPER:
        # The week's long sessions, at race pace: on the long-session days, in the morning, one a day, and never
        # longer than the long sessions before the taper (`Week.longest_ride`, `longest_run`).
        ride = min(bike * TAPER_LONG, caps.long_ride, week.longest_ride or math.inf)
        b.add(Sport.BIKE, "Race-pace ride", ride, intensity=Intensity.MODERATE, key=True, long=True, priority=60)
        b.fill(Sport.BIKE, "Easy ride", bike - ride, 90)
        long_run = min(max(min(run * TAPER_LONG, caps.long_run), shortest_long_run), week.longest_run or math.inf)
        b.add(
            Sport.RUN, race_pace_run_name(race), long_run, intensity=Intensity.MODERATE, key=True, long=True,
            priority=60,
        )  # fmt: skip
        b.fill(Sport.RUN, "Easy run", run - long_run, min(60, long_run))
        run_left, bike_left = run, bike
    else:  # Build and Peak: the long ride becomes a brick, if the race has them.
        if race.bricks:
            brick_ride = min(bike * 0.45, caps.brick_ride)
            brick_run = min(run * 0.2, caps.brick_run)
            rehearsal = week.phase is Phase.PEAK
            b.add(
                Sport.BRICK,
                "Race rehearsal brick" if rehearsal else "Brick: long ride then run",
                brick_ride + brick_run,
                intensity=Intensity.MODERATE,
                key=True,
                long=True,
                priority=100,
                rehearsal=rehearsal,
            )
        else:
            brick_ride = min(bike * 0.45, caps.long_ride)
            brick_run = 0.0
            b.add(Sport.BIKE, "Long ride with race-pace efforts", brick_ride, key=True, long=True, priority=100)
        ride = hard_session(race, Sport.BIKE, week)
        intervals = min(bike * pace.get(Sport.BIKE, 0.25), hard_most(Sport.BIKE, ride, 100))
        intervals = _hard_or_test(b, week, Sport.BIKE, ride, intervals, hard, key)
        b.fill(Sport.BIKE, "Endurance ride", bike - brick_ride - intervals, 90)
        rest = run - brick_run
        long_run = max(min(rest * 0.45, caps.long_run), shortest_long_run)
        fast = hard_session(race, Sport.RUN, week)
        race_pace = min(rest * pace.get(Sport.RUN, 0.3), hard_most(Sport.RUN, fast, 60))
        b.add(
            Sport.RUN,
            "Long run",
            long_run,
            key=True,
            long=True,
            priority=100,
        )
        race_pace = _hard_or_test(b, week, Sport.RUN, fast, race_pace, hard, key, run_test)
        b.fill(Sport.RUN, "Easy run", rest - long_run - race_pace, min(60, long_run))
        run_left = rest
        bike_left = bike - brick_ride if race.bricks else bike
    sessions = b.sessions
    for sport, minutes in ((Sport.SWIM, swim), (Sport.BIKE, bike_left), (Sport.RUN, run_left)):
        sessions = fit_sport(sessions, sport, minutes, lambda s: _longest(race, s))
    light = week.test or week.recovery
    sessions = to_target(_longest_run_is_long(sessions), total, lambda s: _longest(race, s), drop=light)
    if week.run_hours is not None:
        # The week's running, as every other line about it says (not what is left after a brick's run).
        sessions = _ramp_notes(sessions, usual_long_run, round(run), week.test and not run_test)
    return sessions


def _ramp_notes(sessions: list[Session], usual: int, run: int, no_test: bool) -> list[Session]:
    """Under Trade-offs, on the long run: why it is shorter than the race's usual floor and why a test week has no run
    test, while running builds up from the athlete's own (``run`` minutes this week)."""
    long = next((s for s in sessions if s.sport is Sport.RUN and s.long), None)
    if long is None:
        return sessions
    notes = []
    if long.minutes < usual:
        notes.append(f"{LONG_RUN_SHORT} {usual} min: your running is still building up: {run} min this week.")
    if no_test:
        test = f"the {TEST_MINUTES[Sport.RUN]}-minute test and the long run"
        notes.append(
            f"No run test this test week: its {run} min of running can't hold {test} while your running builds up."
        )
    if not notes:
        return sessions
    note = " ".join([long.trade_off, *notes]).strip()
    return [replace(s, trade_off=note) if s is long else s for s in sessions]


# The start of `_ramp_notes`'s line on a long run under the race's usual floor; with running limited the limit's
# own line says why runs are short (`limit_running`), so this one goes.
LONG_RUN_SHORT = "Long run shorter than the race's usual"

# While running builds up from the athlete's own (`Week.run_hours`), the long run's floor is at most this share of the
# week's running, so the floor never outgrows the ramp (docs/training-science.md).
RAMPING_LONG_SHARE = 0.5

# A taper week's race-pace ride and run: this share of the sport's week, as Peak's long run is of its run.
TAPER_LONG = 0.45


# Race week's race-pace ride and run: at most these shares of the race's longest ride and long run (90 and 55
# minutes for an Ironman, 60 and 35 for a 70.3); the openers at most OPENERS_MOST minutes.
RACE_WEEK_SHARE = 0.25
RACE_WEEK_RUN = 0.3
OPENERS_MOST = 45


def least_race_week_run(days: int) -> int:
    """The fewest minutes of running `race_week_sessions` plans with ``days`` days before the race."""
    return 0 if days == 0 else RACE_WEEK_SHAKEOUT if days == 1 else RACE_WEEK_PACE_RUN + RACE_WEEK_SHAKEOUT


def race_week_sessions(race: RaceType, swim: float, bike: float, run: float, total: float, days: int) -> list[Session]:
    """Race week (docs/training-science.md, "Taper"): volume down, intensity and frequency kept. A swim with
    race-pace efforts and, with room, a short one; a ride and a run at race pace as long as the race calls for (a
    share of its longest ride and long run, at least 30 and 25 minutes); openers on the bike and a shakeout run
    for the day before; with room, a run with strides and an easy ride. Together they make the week's hours
    (`to_target`), so the Week page's target is what is planned.

    ``days`` come before the race, and all of it goes on them. With two there is no room for the short swim, the
    easy ride and the run with strides; with one, only the openers and the shakeout; with none, nothing."""
    if days == 0:
        return []
    caps = race.caps
    b = _Builder()
    early, extras = days > 1, days > 2
    two = extras and swim >= 40
    first = max(swim * 0.6, SHORTEST_SWIM) if two else max(swim, SHORTEST_SWIM)
    if early:
        b.add(Sport.SWIM, "Easy swim with race-pace efforts", first, priority=10)
    if two:
        b.add(Sport.SWIM, "Short swim", max(swim - first, 20), priority=5)
    ride = max(min(bike * 0.55, caps.long_ride * RACE_WEEK_SHARE), SHORTEST_EASY[Sport.BIKE])
    if early:
        b.add(Sport.BIKE, "Race-pace ride", ride, intensity=Intensity.MODERATE, key=True, priority=20)
    openers = min(max(bike - ride, 20), OPENERS_MOST)
    b.add(Sport.BIKE, "Ride with race-pace openers", openers, intensity=Intensity.MODERATE, priority=15, eve=True)
    if extras and bike - ride - openers >= SHORTEST_EASY[Sport.BIKE]:
        b.add(Sport.BIKE, "Easy ride", bike - ride - openers, priority=5, commute=True)
    pace = max(min(run * 0.45, caps.long_run * RACE_WEEK_RUN), RACE_WEEK_PACE_RUN)
    if early:
        b.add(Sport.RUN, race_pace_run_name(race), pace, intensity=Intensity.MODERATE, key=True, priority=20)
    strides = 0.0
    if extras and run - pace >= SHORTEST_EASY[Sport.RUN] + 15:
        strides = max(run * 0.35, SHORTEST_EASY[Sport.RUN])
        b.add(Sport.RUN, "Run with strides", strides, priority=10, commute=True)
    shakeout = min(max(run - pace - strides, RACE_WEEK_SHAKEOUT), 20)
    b.add(Sport.RUN, "Short shakeout run", shakeout, priority=5, commute=True, eve=True)
    return to_target(b.sessions, total, lambda s: OPENERS_MOST if s.eve else math.inf)


# The shortest length each kind of session is worth doing (docs/training-science.md, "Shortest sessions"). A pool
# session under half an hour is mostly getting there, warming up and cooling down; a key run or ride needs room for
# a warm-up, about 20 minutes of work and a cool-down; an easy run or ride under these is hardly worth changing for.
# Long sessions and tests keep their own lengths (`Caps.min_long_run`, `TEST_MINUTES`). The shortest easy run and ride
# are `sessions.SHORTEST_EASY`.
SHORTEST_SWIM = 30
RACE_WEEK_PACE_RUN = 25
RACE_WEEK_SHAKEOUT = 15
SHORTEST_KEY = {Sport.RUN: 40, Sport.BIKE: 45}
_SPORT_WORDS = {Sport.SWIM: "swimming", Sport.BIKE: "cycling", Sport.RUN: "running"}
_SPORT_NOUNS = {Sport.SWIM: "swims", Sport.BIKE: "rides", Sport.RUN: "runs"}


def _longest(race: RaceType, s: Session) -> float:
    """The race's cap on a session that minutes freed by a dropped one may grow."""
    if s.long:
        return race.caps.long_run if s.sport is Sport.RUN else race.caps.long_ride
    if s.name == "Endurance swim":
        return race.caps.endurance_swim
    return math.inf


def _first_lower(name: str) -> str:
    return name[:1].lower() + name[1:]


def shortest(session: Session) -> int:
    """The shortest a session is worth doing: a long session and a test as long as the plan made them."""
    if session.long or session.test:
        return session.minutes
    if session.sport is Sport.SWIM:
        return SHORTEST_SWIM
    if session.key:
        return SHORTEST_KEY[session.sport]
    return SHORTEST_EASY[session.sport]


def fit_sport(
    sessions: list[Session], sport: Sport, budget: float, longest: Callable[[Session], float] = lambda s: math.inf
) -> list[Session]:
    """Each of `sport`'s sessions at least its shortest useful length, within the sport's minutes this week.

    When the minutes can't hold every session at its shortest, the least important one goes (the lowest priority, the
    shorter of two) and its minutes go to the others, saying so under Trade-offs; never a long session or a test. Then
    a session still under its shortest takes minutes the sport has spare, then from the others' room above their own
    shortest. Minutes freed and not needed go to the sessions that are neither long nor tests, in proportion, none
    past its `longest` (the race's caps); what none can take is left out of the week.
    """
    mine = [s for s in sessions if s.sport is sport]
    if not mine:
        return sessions
    budget = max(budget, sum(s.minutes for s in mine))
    kept = list(mine)
    gone: list[Session] = []
    while sum(shortest(s) for s in kept) > budget:
        movable = [s for s in kept if not s.long and not s.test]
        if not movable or len(kept) == 1:
            break
        drop = min(movable, key=lambda s: (s.priority, s.minutes))
        kept.remove(drop)
        gone.append(drop)
    minutes = {s.id: float(s.minutes) for s in kept}
    spare = budget - sum(minutes.values())
    for s in kept:
        need = shortest(s) - minutes[s.id]
        if need <= 0:
            continue
        take = min(need, spare)
        minutes[s.id] += take
        spare -= take
        need -= take
        donors = [d for d in kept if d is not s and not d.long and not d.test and minutes[d.id] > shortest(d)]
        room = sum(minutes[d.id] - shortest(d) for d in donors)
        if need > 0 and room > 0:
            share = min(need, room) / room
            for d in donors:
                moved = (minutes[d.id] - shortest(d)) * share
                minutes[d.id] -= moved
                minutes[s.id] += moved
    # Freed minutes go to the easy sessions first, like with like (a technique swim into the endurance swim), then the
    # long session, then a key one; never into a test.
    takers = (
        [s for s in kept if not s.long and not s.test and not s.key]
        or [s for s in kept if s.long and not s.test]
        or [s for s in kept if not s.test]
    )
    while gone and spare > 0.5 and (takers := [s for s in takers if minutes[s.id] < longest(s)]):
        whole = sum(minutes[s.id] for s in takers)
        given = 0.0
        for s in takers:
            more = min(spare * minutes[s.id] / whole, longest(s) - minutes[s.id])
            minutes[s.id] += more
            given += more
        spare -= given
    out = {s.id: replace(s, minutes=_five(minutes[s.id])) for s in kept}
    if gone:
        # Minutes folded into a key session stay easy: its work stays sized for the length it had (`Session.work`).
        for s in kept:
            grown = out[s.id]
            if s.key and not s.long and not s.test and grown.minutes > s.minutes:
                work = max(s.minutes, shortest(s), s.work)
                out[s.id] = replace(grown, work=work if work < grown.minutes else 0)
        gainers = sorted((s for s in kept if minutes[s.id] - s.minutes >= 2.5), key=lambda s: s.minutes - minutes[s.id])
        names = " and ".join(f"{_first_lower(s.name)} ({s.minutes} min)" for s in gone)
        note = (
            f"No {names} this week: {round(budget)} min of {_SPORT_WORDS[sport]} can't hold every "
            f"{_SPORT_NOUNS[sport][:-1]} at a length worth doing"
        )
        if not gainers:
            note += "."
        elif len(gainers) == 1 and out[gainers[0].id].work:
            note += (
                f", so {'its' if len(gone) == 1 else 'their'} time went to the {_first_lower(gainers[0].name)}'s "
                "easy warm-up and cool-down."
            )
        elif len(gainers) == 1:
            note += f", so {'its' if len(gone) == 1 else 'their'} time went to the {_first_lower(gainers[0].name)}."
        else:
            note += f", so {'its' if len(gone) == 1 else 'their'} time went to the other {_SPORT_NOUNS[sport]}."
        to = gainers[0] if gainers else max(kept, key=lambda s: s.priority)
        out[to.id] = replace(out[to.id], trade_off=f"{out[to.id].trade_off} {note}".strip())
    return [out.get(s.id, s) for s in sessions if s.sport is not sport or s.id in out]


def _longest_run_is_long(sessions: list[Session]) -> list[Session]:
    """The long run is the week's longest run: one shorter than another run (a test run in a small week) grows to it."""
    runs = [s for s in sessions if s.sport is Sport.RUN]
    long = next((s for s in runs if s.long), None)
    if long is None:
        return sessions
    longest = max(s.minutes for s in runs)
    return [replace(s, minutes=longest) if s is long else s for s in sessions]


def to_target(
    sessions: list[Session],
    target: float,
    longest: Callable[[Session], float] = lambda s: math.inf,
    *,
    drop: bool = False,
) -> list[Session]:
    """The week's swim, bike and run sessions adding up to its target minutes (to the nearest 5) after each was
    rounded to 5 minutes: the difference comes off, or goes onto, the longest easy session, 5 minutes at a time.

    Off: an easy session (not long, key or a test) above its shortest useful length; when none is left, a key
    session that isn't a test. On: an easy swim or ride below its `longest` (the race's caps), never a run, which
    ramps more slowly than the week. What can't come off (a small week's tests and long sessions keep their own
    lengths) stays, and Trade-offs says so.

    With ``drop`` (a test or recovery week, which must stay light), a week still more than `OVER_LEEWAY` over drops
    whole sessions that are neither tests nor the long run (every week keeps one), never a sport's last one: each
    time the one whose minutes come nearest what is over (the less important of two as near), saying so under
    Trade-offs (docs/training-science.md, "Test weeks").
    """
    goal = int(round(target / 5) * 5)
    minutes = {s.id: s.minutes for s in sessions}
    endurance = [s for s in sessions if s.endurance]
    easy = [s for s in endurance if not (s.long or s.key or s.test)]
    key = [s for s in endurance if s.key and not (s.long or s.test)]

    def biggest(pool: list[Session], fits: Callable[[Session], bool]) -> Session | None:
        able = [s for s in pool if fits(s)]
        return max(able, key=lambda s: minutes[s.id], default=None)

    diff = sum(minutes[s.id] for s in endurance) - goal
    while diff > 0:
        s = biggest(easy, lambda s: minutes[s.id] - 5 >= shortest(s)) or biggest(
            key, lambda s: minutes[s.id] - 5 >= shortest(s)
        )
        if s is None:
            break
        minutes[s.id] -= 5
        diff -= 5
    gone: list[Session] = []
    while drop and diff > OVER_LEEWAY:
        kept = [s for s in endurance if s not in gone]
        able = [
            s
            for s in kept
            if not s.test
            and not (s.long and s.sport is Sport.RUN)
            and abs(diff - minutes[s.id]) < diff
            and all(any(sp in _sports(o) for o in kept if o is not s) for sp in _sports(s))
        ]
        if not able:
            break
        s = min(able, key=lambda s: (abs(diff - minutes[s.id]), s.priority))
        gone.append(s)
        diff -= minutes[s.id]
    easy = [s for s in easy if s not in gone]
    while diff < 0:
        s = biggest(easy, lambda s: s.sport in (Sport.SWIM, Sport.BIKE) and minutes[s.id] + 5 <= longest(s))
        if s is None:
            break
        minutes[s.id] += 5
        diff += 5
    out = [replace(s, minutes=minutes[s.id]) if minutes[s.id] != s.minutes else s for s in sessions if s not in gone]
    if gone:
        names = " and ".join(f"{_first_lower(s.name)} ({s.minutes} min)" for s in gone)
        why = "test week" if any(s.test for s in out) else "recovery week"
        note = f"No {names} this week: the {why} stays within its {goal / 60:g} h."
        holder = next((s for s in out if s.test), None) or max(
            (s for s in out if s.endurance), key=lambda s: s.priority, default=None
        )
        if holder is not None:
            joined = f"{holder.trade_off} {note}".strip()
            out = [replace(s, trade_off=joined) if s is holder else s for s in out]
    if diff > 0:
        # Said under Trade-offs, on the first test or long session without a note of its own.
        note = (
            f"This week's sessions come to {diff} min over its {goal / 60:g} h: tests and long sessions keep the "
            "shortest lengths worth doing."
        )
        firm = [s for s in out if s.endurance and (s.test or s.long)]
        holder = next((s for s in firm if not s.trade_off), firm[0] if firm else None)
        if holder is not None:
            joined = f"{holder.trade_off} {note}".strip()
            out = [replace(s, trade_off=joined) if s is holder else s for s in out]
    return out


# A test or recovery week runs at most this many minutes over its hours before a whole session goes (`to_target`).
OVER_LEEWAY = 15


def _sports(s: Session) -> set[Sport]:
    """The sports a session trains: a brick is a ride and a run."""
    return {Sport.BIKE, Sport.RUN} if s.sport is Sport.BRICK else {s.sport}


# A test week's threshold sessions become tests (see `plan.tested_weeks`): hard and key even in a recovery week,
# and at least long enough for a warm-up, the test and a cool-down.
SWIM_TEST = "Swim test: 400 m and 200 m time trials (CSS)"
BIKE_TEST = "Bike test: 20-minute time trial (FTP)"
# In a yard pool the time trials are 400 and 200 yards (`pool.Pool.test_distances`).
SWIM_TEST_YARDS = "Swim test: 400 yd and 200 yd time trials (CSS)"
TESTS = {Sport.SWIM: SWIM_TEST, Sport.BIKE: BIKE_TEST, Sport.RUN: RUN_TEST}
_TEST = {"intensity": Intensity.HARD, "key": True, "priority": 60, "test": True}


def test_name(settings: Settings, sport: Sport) -> str:
    """What the sport's threshold test is called, with the swim's distances in the pool's unit."""
    return SWIM_TEST_YARDS if sport is Sport.SWIM and settings.pool.yards else TESTS[sport]


def is_test_name(sport: Sport, name: str) -> bool:
    """Whether a session is the sport's threshold test, in either unit (a week solved before the pool changed)."""
    return name == TESTS.get(sport) or (sport is Sport.SWIM and name == SWIM_TEST_YARDS)


def _hard_or_test(
    b: _Builder,
    week: Week,
    sport: Sport,
    name: str,
    minutes: float,
    hard: Intensity,
    key: bool,
    test: bool | None = None,
) -> float:
    """Add the week's hard session for `sport`, or its test in a test week (unless ``test`` is False: the run test
    in a week whose running can't hold it). Returns the minutes used."""
    if week.test if test is None else test:
        minutes = max(minutes, TEST_MINUTES[sport])
        b.add(sport, TESTS[sport], minutes, **_TEST)
    else:
        b.add(sport, name, minutes, intensity=hard, key=key, priority=50)
    return minutes


def _triathlon(
    key: str,
    label: str,
    swim: float,
    bike: float,
    run: float,
    t1: float,
    t2: float,
    **kw,
) -> RaceType:
    legs = (
        Leg("Swim", Sport.SWIM, swim),
        Leg("T1", minutes=t1),
        Leg("Bike", Sport.BIKE, bike),
        Leg("T2", minutes=t2),
        Leg("Run", Sport.RUN, run),
    )
    summary = f"{_km(swim)} swim, {_km(bike)} bike, {_km(run)} run."
    return RaceType(
        key=key,
        label=label,
        legs=legs,
        library=triathlon_sessions,
        bricks=True,
        summary=summary,
        **kw,
    )


def _km(km: float) -> str:
    return f"{km:g} km"


SPRINT = _triathlon(
    "sprint",
    "Sprint",
    0.75,
    20,
    5,
    t1=3,
    t2=2,
    hours=(4.0, 7.0),
    split=_split((22, 43, 35), (20, 45, 35), (20, 45, 35)),
    caps=Caps(long_ride=90, brick_ride=60, long_run=60, brick_run=15, endurance_swim=60, min_long_run=30),
    taper_weeks=1,
    race_pace={Sport.BIKE: 0.3, Sport.RUN: 0.35},
    effort=RaceEffort(swim_css_plus_s=2, bike_ftp=0.92, run_threshold=1.0),
)
OLYMPIC = _triathlon(
    "olympic",
    "Olympic",
    1.5,
    40,
    10,
    t1=3,
    t2=2,
    hours=(6.0, 10.0),
    split=_split((22, 45, 33), (20, 47, 33), (19, 47, 34)),
    caps=Caps(long_ride=150, brick_ride=90, long_run=90, brick_run=20, endurance_swim=75, min_long_run=45),
    taper_weeks=1,
    race_pace={Sport.BIKE: 0.3, Sport.RUN: 0.35},
    effort=RaceEffort(swim_css_plus_s=5, bike_ftp=0.85, run_threshold=0.95),
)
HALF = _triathlon(
    "70.3",
    "70.3",
    1.9,
    90,
    21.1,
    t1=4,
    t2=3,
    hours=(12.0, 15.0),
    split=_split((20, 46, 34), (18, 50, 32), (16, 50, 34)),
    caps=Caps(long_ride=240, brick_ride=210, long_run=120, brick_run=40, endurance_swim=90, min_long_run=60),
    taper_weeks=2,
    race_pace={Sport.BIKE: 0.25, Sport.RUN: 0.3},
    effort=RaceEffort(swim_css_plus_s=9, bike_ftp=0.77, run_threshold=0.90),
)
FULL = _triathlon(
    "ironman",
    "Ironman",
    3.8,
    180,
    42.2,
    t1=6,
    t2=4,
    hours=(14.0, 20.0),
    split=_split((18, 50, 32), (16, 54, 30), (15, 54, 31)),
    caps=Caps(long_ride=360, brick_ride=300, long_run=180, brick_run=60, endurance_swim=75, min_long_run=75),
    taper_weeks=3,
    short_plan_taper_weeks=2,
    race_pace={Sport.BIKE: 0.2, Sport.RUN: 0.25},
    effort=RaceEffort(swim_css_plus_s=12, bike_ftp=0.68, run_threshold=0.80),
)

TRIATHLONS = (SPRINT, OLYMPIC, HALF, FULL)
DEFAULT = HALF.key

# Every distance the Race settings offer, in order.
CHOICES: list[tuple[str, str]] = [(r.key, r.label) for r in TRIATHLONS] + [(CUSTOM, "Custom")]


def _interpolate(x: float, xs: list[float], ys: list[float]) -> float:
    """Piecewise-linear, clamped to the ends."""
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect_left(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def _by(leg: Sport, values: Callable[[RaceType], float], x: float) -> float:
    xs = [next(lg.km for lg in r.legs if lg.sport is leg) for r in TRIATHLONS]
    return _interpolate(x, xs, [values(r) for r in TRIATHLONS])


def _five(x: float) -> int:
    return int(round(x / 5) * 5)


def _half_hour(x: float) -> float:
    return round(x * 2) / 2


def custom_triathlon(swim: float, bike: float, run: float) -> RaceType:
    """A triathlon over any distances: caps follow the bike and run legs, the rest the total."""
    total = swim + bike + run
    kms = [r.km for r in TRIATHLONS]

    def over_total(values: Callable[[RaceType], float]) -> float:
        return _interpolate(total, kms, [values(r) for r in TRIATHLONS])

    caps = Caps(
        long_ride=_five(_by(Sport.BIKE, lambda r: r.caps.long_ride, bike)),
        brick_ride=_five(_by(Sport.BIKE, lambda r: r.caps.brick_ride, bike)),
        long_run=_five(_by(Sport.RUN, lambda r: r.caps.long_run, run)),
        brick_run=_five(_by(Sport.RUN, lambda r: r.caps.brick_run, run)),
        endurance_swim=_five(_by(Sport.SWIM, lambda r: r.caps.endurance_swim, swim)),
        min_long_run=_five(_by(Sport.RUN, lambda r: r.caps.min_long_run, run)),
    )
    taper = 1 if total < 80 else 2 if total < 170 else 3
    split = {
        group: whole_percent([over_total(lambda r, g=group, i=i: (r.split or {})[g][i]) for i in range(3)])
        for group in SplitGroup
    }
    return _triathlon(
        CUSTOM,
        "Custom",
        swim,
        bike,
        run,
        t1=round(over_total(lambda r: r.legs[1].minutes)),
        t2=round(over_total(lambda r: r.legs[3].minutes)),
        hours=(_half_hour(over_total(lambda r: r.hours[0])), _half_hour(over_total(lambda r: r.hours[1]))),
        caps=caps,
        split=split,
        taper_weeks=taper,
        short_plan_taper_weeks=2 if taper == 3 else None,
        race_pace={
            Sport.BIKE: round(_by(Sport.BIKE, lambda r: (r.race_pace or {})[Sport.BIKE], bike), 3),
            Sport.RUN: round(_by(Sport.RUN, lambda r: (r.race_pace or {})[Sport.RUN], run), 3),
        },
        effort=RaceEffort(
            swim_css_plus_s=round(_by(Sport.SWIM, lambda r: r.effort.swim_css_plus_s, swim)),
            bike_ftp=round(_by(Sport.BIKE, lambda r: r.effort.bike_ftp, bike), 2),
            run_threshold=round(_by(Sport.RUN, lambda r: r.effort.run_threshold, run), 2),
        ),
    )


REGISTRY: dict[str, RaceType] = {r.key: r for r in TRIATHLONS}


def _running_library(race: RaceType, settings: Settings, week: Week) -> list[Session]:
    return running.sessions(settings, week)


def running_type(settings: Settings) -> RaceType:
    """A running plan as a race type with one run leg (`running.py`): its template's name and taper, the long run's
    floor and cap for its distance, race effort by the distance, and the week's runs as its library."""
    template = running.template_of(settings)
    km = running.distance(template, settings.run_plan)
    floor, cap = running.long_run_range(km)
    return RaceType(
        key=template.key,
        label=template.label,
        legs=(Leg("Run", Sport.RUN, km),),
        hours=(0.0, 0.0),
        library=_running_library,
        caps=Caps(long_run=cap, min_long_run=floor, brick_run=0),
        taper_weeks=template.taper,
        summary=template.summary,
        effort=RaceEffort(run_threshold=round(running.effort_share(km or running.FIVE_K), 3)),
    )


def has_race(settings: Settings) -> bool:
    """Whether the plan ends with a race on `Settings.race_date`: every triathlon, and a running plan that is for an
    event. A running plan for a time or a habit only ends that day."""
    return settings.run_plan is None or running.has_race(settings)


def race_type(settings: Settings) -> RaceType:
    """The race type the settings describe: a running plan's (`running_type`), a custom triathlon or one of
    `REGISTRY`."""
    if settings.run_plan is not None:
        return running_type(settings)
    if settings.race_type == CUSTOM:
        legs = settings.custom_legs_km
        return custom_triathlon(legs.get("swim", 1.9), legs.get("bike", 90.0), legs.get("run", 21.1))
    return REGISTRY[settings.race_type]


def all_types(settings: Settings) -> list[RaceType]:
    """Every distance the Race settings offer, Custom with the settings' leg distances."""
    legs = settings.custom_legs_km
    custom = custom_triathlon(legs.get("swim", 1.9), legs.get("bike", 90.0), legs.get("run", 21.1))
    return [*TRIATHLONS, custom]


KM_PER_MILE = 1.609344


def format_km(km: float, miles: bool = False) -> str:
    """A race distance: "113 km", "21.1 km"; with miles, "70 mi", "13.1 mi" (whole miles from 50)."""
    if miles:
        mi = km / KM_PER_MILE
        return f"{round(mi):d} mi" if mi >= 50 else f"{round(mi, 1):g} mi"
    return f"{round(km):d} km" if km >= 100 else f"{round(km, 1):g} km"


def format_goal(seconds: int | None, *, short: bool = False) -> str:
    """5:45:00, or 5:45 with `short` when there are no seconds."""
    if seconds is None:
        return ""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    if short and s == 0:
        return f"{h}:{m:02d}"
    return f"{h}:{m:02d}:{s:02d}"


def parse_goal(text: str) -> int | None:
    """Seconds from "h:mm:ss" or "h:mm"; empty means no goal."""
    text = text.strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        raise ValueError("Write the goal time as h:mm:ss, for example 5:45:00.")
    h, m, s = (int(p) for p in [*parts, "0"][:3])
    if m >= 60 or s >= 60:
        raise ValueError("Write the goal time as h:mm:ss, for example 5:45:00.")
    return h * 3600 + m * 60 + s


# --- Race estimate -----------------------------------------------------------------------

# The course and the weather change speeds, never the efforts (`course.py`). Without `Settings.course` it is flat, calm
# and cool.
BIKE_KG = 10.0  # bike, bottles and kit
RIDER_KG = 75.0  # when Settings has no body weight


def total_kg(settings: Settings) -> float:
    return (settings.body_weight_kg or RIDER_KG) + BIKE_KG


@dataclass(frozen=True)
class LegConditions:
    """One leg's slopes and the race's weather, for `course.py`'s bike and run models."""

    slopes: course.Slopes
    weather: course.Conditions

    @property
    def run_factor(self) -> float:
        return course.run_factor(self.slopes, self.weather)

    def bike_speed(self, watts: float, kg: float) -> float:
        return course.bike_speed_mps(watts, kg, self.slopes, self.weather)

    def bike_watts(self, speed_mps: float, kg: float) -> float:
        return course.course_watts(speed_mps, kg, self.slopes, self.weather)


def leg_conditions(leg: Leg, settings: Settings) -> LegConditions:
    c = settings.course
    hills = {Sport.BIKE: c.bike, Sport.RUN: c.run}.get(leg.sport) if c else None
    return LegConditions(course.slopes(hills, leg.km, leg.sport or ""), course.conditions(c))


def typical_minutes_on(leg: Leg, settings: Settings) -> float:
    """The leg's typical length on the race's course: the reference pace's effort over its hills and in its weather."""
    if settings.course is None or leg.sport not in (Sport.BIKE, Sport.RUN):
        return leg.typical_minutes
    on = leg_conditions(leg, settings)
    if leg.sport is Sport.RUN:
        return leg.typical_minutes * on.run_factor
    flat = leg.km * 1000 / (leg.typical_minutes * 60)
    kg = total_kg(settings)
    return leg.typical_minutes * flat / on.bike_speed(bike_watts(flat, kg), kg)


def goal_legs(race: RaceType, settings: Settings) -> list[tuple[Leg, int]]:
    """The goal time split over the legs in proportion to their typical times on the race's course."""
    return race.goal_split(settings.goal_seconds or 0, [typical_minutes_on(leg, settings) for leg in race.legs])


@dataclass(frozen=True)
class LegEstimate:
    leg: Leg
    seconds: int
    # Set for the legs estimated from a threshold; a leg without one uses the typical pace (`REFERENCE_PACE`).
    swim_pace_s_per_100m: float | None = None
    watts: float | None = None
    speed_kmh: float | None = None
    run_pace_s_per_km: float | None = None

    @property
    def from_threshold(self) -> bool:
        return any(x is not None for x in (self.swim_pace_s_per_100m, self.watts, self.run_pace_s_per_km))


@dataclass(frozen=True)
class RaceEstimate:
    legs: list[LegEstimate]

    @property
    def seconds(self) -> int:
        return sum(leg.seconds for leg in self.legs)

    @property
    def from_thresholds(self) -> bool:
        return any(leg.from_threshold for leg in self.legs)

    def missing(self) -> list[Sport]:
        """Sports estimated at the typical pace, for want of a threshold."""
        return [leg.leg.sport for leg in self.legs if leg.leg.sport is not None and not leg.from_threshold]


def _ten(seconds: float) -> int:
    return int(round(seconds / 10) * 10)


def estimate(race: RaceType, settings: Settings) -> RaceEstimate:
    """Each leg's time from the athlete's thresholds and the race's `RaceEffort`; transitions at their typical length.

    Swim at CSS plus a few seconds per 100 m, bike at a share of FTP turned into speed on the race's course, run at a
    share of threshold speed over the course's hills. Heat takes its share off both. A leg whose threshold is unknown
    uses the typical pace. Legs round to 10 seconds.
    """
    effort = race.effort
    legs: list[LegEstimate] = []
    for leg in race.legs:
        if leg.sport is Sport.SWIM and settings.swim_css_s_per_100m:
            pace = settings.swim_css_s_per_100m + effort.swim_css_plus_s
            legs.append(LegEstimate(leg, _ten(leg.km * 10 * pace), swim_pace_s_per_100m=pace))
        elif leg.sport is Sport.BIKE and settings.ftp_w:
            watts = settings.ftp_w * effort.bike_ftp
            on = leg_conditions(leg, settings)
            speed = on.bike_speed(watts, total_kg(settings))
            watts *= 1 - on.weather.heat_loss
            legs.append(LegEstimate(leg, _ten(leg.km * 1000 / speed), watts=watts, speed_kmh=speed * 3.6))
        elif leg.sport is Sport.RUN and settings.run_threshold_s_per_km:
            pace = settings.run_threshold_s_per_km / effort.run_threshold * leg_conditions(leg, settings).run_factor
            legs.append(LegEstimate(leg, _ten(leg.km * pace), run_pace_s_per_km=pace))
        else:
            legs.append(LegEstimate(leg, _ten(typical_minutes_on(leg, settings) * 60)))
    return RaceEstimate(legs)


# --- Goal time -----------------------------------------------------------------------------

# How much each threshold can reasonably improve per week, by phase: FTP as a share of watts, CSS and run threshold as a
# share of speed. Base builds the most; Build less; Peak and Taper hold what is there. A recovery week counts like any
# other. These are the app's assumptions for the realism check (docs/training-science.md, "Goal time"), shown on the
# Season page.
IMPROVEMENT: dict[Sport, dict[Phase, float]] = {
    Sport.SWIM: {Phase.PREP: 0.005, Phase.BASE: 0.005, Phase.BUILD: 0.0025, Phase.PEAK: 0.0, Phase.TAPER: 0.0},
    Sport.BIKE: {Phase.PREP: 0.01, Phase.BASE: 0.01, Phase.BUILD: 0.005, Phase.PEAK: 0.0, Phase.TAPER: 0.0},
    Sport.RUN: {Phase.PREP: 0.0075, Phase.BASE: 0.0075, Phase.BUILD: 0.004, Phase.PEAK: 0.0, Phase.TAPER: 0.0},
}
# A leg's gap to its goal, as a share of the goal leg, that moves the split toward it.
EMPHASIS_GAP = 0.02


@dataclass(frozen=True)
class LegGoal:
    """One leg's goal against the estimate now and the best the weeks left can reasonably reach."""

    leg: Leg
    goal_seconds: int
    now_seconds: int  # the estimate from today's thresholds (or the typical pace)
    reachable_seconds: int  # the estimate from the thresholds improved over the weeks left
    from_threshold: bool

    @property
    def gap_seconds(self) -> int:
        """How much slower the estimate is than the goal; negative when it is faster."""
        return self.now_seconds - self.goal_seconds

    @property
    def gap_share(self) -> float:
        return self.gap_seconds / self.goal_seconds if self.goal_seconds else 0.0

    @property
    def reachable(self) -> bool:
        return self.reachable_seconds <= self.goal_seconds

    @property
    def target_seconds(self) -> int:
        """What race-pace sessions aim for: the goal when it is faster than today's estimate, the best reachable
        time when the leg falls short of its goal, and today's estimate when the athlete is already ahead of the goal
        (race pace never drops below what they can hold).

        A leg without a threshold (or a transition) can't be judged, so it keeps its goal."""
        if not self.from_threshold:
            return self.goal_seconds
        return max(min(self.goal_seconds, self.now_seconds), self.reachable_seconds)


@dataclass(frozen=True)
class GoalCheck:
    legs: list[LegGoal]
    weeks_left: int
    # The settings with the thresholds `improved` over the weeks left: the best they can reasonably reach.
    reached: Settings

    @property
    def emphasis(self) -> Sport | None:
        return _emphasis(self.legs)

    @property
    def short_legs(self) -> list[LegGoal]:
        """Legs with a threshold that can't reasonably reach their share of the goal in the weeks left."""
        return [g for g in self.legs if g.from_threshold and not g.reachable]

    @property
    def spare_legs(self) -> list[LegGoal]:
        """Legs with a threshold that can go faster than their share, so they can make up for a short one."""
        return [g for g in self.legs if g.from_threshold and g.reachable_seconds < g.goal_seconds]

    @property
    def out_of_reach(self) -> bool:
        """Whether the whole race, with the best each leg can reach, is slower than the goal. A leg without a
        threshold can't be judged, so it counts at its share. Compared to the second: a goal met exactly is in reach."""
        best = sum(g.reachable_seconds if g.from_threshold else g.goal_seconds for g in self.legs)
        return best > sum(g.goal_seconds for g in self.legs)

    @property
    def realistic_seconds(self) -> int:
        """The goal to suggest when this one is `out_of_reach`: what the race-pace targets add up to, rounded up to
        the minute. No target is faster than its leg can reach, so it is then always slower than the goal."""
        total = sum(g.target_seconds for g in self.legs)
        return math.ceil(total / 60) * 60


def _emphasis(legs: list[LegGoal]) -> Sport | None:
    """The sport whose leg is furthest behind its goal, if it is clearly behind and has a threshold to tell."""
    behind = [g for g in legs if g.leg.sport is not None and g.from_threshold and g.gap_share >= EMPHASIS_GAP]
    if not behind:
        return None
    return max(behind, key=lambda g: g.gap_share).leg.sport


def detrained(settings: Settings, day: date) -> Settings:
    """The settings with each threshold as it is likely to be on ``day`` after days off ill or injured
    (`breaks.deficit`); the same settings without any."""
    if not settings.breaks:
        return settings
    lost = {s: breaks.deficit(settings, s.value, day) for s in IMPROVEMENT}
    update: dict[str, float | int] = {}
    if settings.ftp_w and lost[Sport.BIKE]:
        update["ftp_w"] = round(settings.ftp_w * (1 - lost[Sport.BIKE]))
    if settings.run_threshold_s_per_km and lost[Sport.RUN]:
        update["run_threshold_s_per_km"] = settings.run_threshold_s_per_km / (1 - lost[Sport.RUN])
    if settings.swim_css_s_per_100m and lost[Sport.SWIM]:
        update["swim_css_s_per_100m"] = settings.swim_css_s_per_100m / (1 - lost[Sport.SWIM])
    return settings.model_copy(update=update) if update else settings


def improved(settings: Settings, weeks: list[Week], today: date) -> Settings:
    """The settings with each threshold improved by `IMPROVEMENT` over the weeks that haven't started by `today`. A
    week with days off ill or injured in a sport, or easing back into it, improves nothing there, and what the break
    cost that isn't back by race day comes off."""
    away = {w.start: {s for b in breaks.touching(settings, w.start) for s in b.sports} for w in weeks if w.paused}
    settings = detrained(settings, settings.race_date)
    gains = {sport: 1.0 for sport in IMPROVEMENT}
    for week in weeks:
        if week.start > today and not week.race_week:
            for sport, by_phase in IMPROVEMENT.items():
                if sport.value in away.get(week.start, ()):
                    continue
                gains[sport] *= 1 + by_phase[week.phase]
    update: dict[str, float | int] = {}
    if settings.ftp_w:
        update["ftp_w"] = round(settings.ftp_w * gains[Sport.BIKE])
    if settings.run_threshold_s_per_km:
        update["run_threshold_s_per_km"] = settings.run_threshold_s_per_km / gains[Sport.RUN]
    if settings.swim_css_s_per_100m:
        update["swim_css_s_per_100m"] = settings.swim_css_s_per_100m / gains[Sport.SWIM]
    return settings.model_copy(update=update)


def goal_check(race: RaceType, settings: Settings, weeks: list[Week], today: date) -> GoalCheck | None:
    """Each leg's goal against the estimate now and at race day; None without a goal."""
    if not settings.goal_seconds:
        return None
    now = estimate(race, detrained(settings, breaks.estimate_day(settings, today)))
    reached = improved(settings, weeks, today)
    best = estimate(race, reached)
    legs = [
        LegGoal(leg, goal, n.seconds, b.seconds if n.from_threshold else n.seconds, n.from_threshold)
        for (leg, goal), n, b in zip(goal_legs(race, settings), now.legs, best.legs, strict=True)
    ]
    left = sum(1 for w in weeks if w.start > today and not w.race_week)
    return GoalCheck(legs, left, reached)


def goal_emphasis(race: RaceType, settings: Settings) -> Sport | None:
    """The sport the goal moves the split toward: the leg with the biggest gap between today's estimate and its goal.

    None without a goal, or when no leg with a threshold is clearly behind.
    """
    if not settings.goal_seconds or not any(
        (settings.ftp_w, settings.run_threshold_s_per_km, settings.swim_css_s_per_100m)
    ):
        return None
    now = estimate(race, settings)
    legs = [
        LegGoal(leg, goal, n.seconds, n.seconds, n.from_threshold)
        for (leg, goal), n in zip(goal_legs(race, settings), now.legs, strict=True)
    ]
    return _emphasis(legs)


def race_pace_effort(race: RaceType, settings: Settings, weeks: list[Week], today: date) -> RaceEffort:
    """The effort race-pace sessions are held to, relative to today's thresholds.

    With a goal, each leg with a threshold targets its share of the goal (`LegGoal.target_seconds`: the goal, the best
    reachable time when the leg falls short of it, or today's estimate when the athlete is ahead of it). Without a
    goal, or for a leg without a threshold, it is the race type's usual effort, the same one the estimate uses.
    """
    effort = race.effort
    check = goal_check(race, settings, weeks, today)
    if check is None:
        return effort
    swim, bike, run = effort.swim_css_plus_s, effort.bike_ftp, effort.run_threshold
    for g in check.legs:
        if not g.from_threshold or not g.leg.km:
            continue
        seconds = g.target_seconds
        if g.leg.sport is Sport.SWIM and settings.swim_css_s_per_100m:
            swim = round(seconds / (g.leg.km * 10) - settings.swim_css_s_per_100m, 1)
        elif g.leg.sport is Sport.BIKE and settings.ftp_w:
            watts = leg_conditions(g.leg, settings).bike_watts(g.leg.km * 1000 / seconds, total_kg(settings))
            bike = round(watts / settings.ftp_w, 3)
        elif g.leg.sport is Sport.RUN and settings.run_threshold_s_per_km:
            flat = seconds / g.leg.km / leg_conditions(g.leg, settings).run_factor
            run = round(settings.run_threshold_s_per_km / flat, 3)
    return RaceEffort(swim_css_plus_s=swim, bike_ftp=bike, run_threshold=run)


@dataclass(frozen=True)
class LegTarget:
    """A leg's race-pace target from the goal."""

    leg: Leg
    seconds: int
    swim_pace_s_per_100m: float | None = None
    speed_kmh: float | None = None
    watts: float | None = None
    run_pace_s_per_km: float | None = None


def leg_targets(race: RaceType, settings: Settings, check: GoalCheck) -> list[LegTarget]:
    """Each leg's target: the pace, speed (and power with an FTP) that finishes it in its share of the goal. On a
    course, the effort that does, as the flat and cool pace race-pace sessions hold it at (`race_pace_effort`)."""
    out = []
    for g in check.legs:
        seconds = g.target_seconds
        sport, km = g.leg.sport, g.leg.km
        if sport is Sport.SWIM and km:
            out.append(LegTarget(g.leg, seconds, swim_pace_s_per_100m=seconds / (km * 10)))
        elif sport is Sport.BIKE and km:
            speed, kg = km * 1000 / seconds, total_kg(settings)
            watts = leg_conditions(g.leg, settings).bike_watts(speed, kg)
            if settings.course is not None:
                speed = flat_speed_mps(watts, kg)
            watts = watts if settings.ftp_w else None
            out.append(LegTarget(g.leg, seconds, speed_kmh=speed * 3.6, watts=watts))
        elif sport is Sport.RUN and km:
            pace = seconds / km / leg_conditions(g.leg, settings).run_factor
            out.append(LegTarget(g.leg, seconds, run_pace_s_per_km=pace))
        else:
            out.append(LegTarget(g.leg, seconds))
    return out


# Strength without a gym: body weight, about two thirds as long (fewer exercises, no setup). A day away without a gym
# (`planner.away_swaps`) and an athlete with no gym at all (`home_versions`) get the same version.
BODY_WEIGHT = "Strength: body weight"
BODY_WEIGHT_SHARE = 2 / 3


def body_weight(s: Session, **changes) -> Session:
    """A strength session as body-weight strength, which needs no gym: the same muscles, two thirds of the time."""
    minutes = max(20, round(s.minutes * BODY_WEIGHT_SHARE / 5) * 5)
    return replace(s, name=BODY_WEIGHT, minutes=minutes, **changes)


# Running limited after an injury (`Settings.run_limit`): every run is easy run-walk, named with its ratio so the
# workout (`workouts.run_walk`) and the watch know it (`sessions.RUN_WALK_PREFIX`).


def run_walk_name(limit: RunLimit) -> str:
    """ "Run-walk: 4 min run, 1 min walk", or "Easy run" without walk breaks."""
    if not limit.walk_minutes:
        return "Easy run"
    return f"{RUN_WALK_PREFIX}{limit.run_minutes} min run, {limit.walk_minutes} min walk"


def limit_running(sessions: list[Session], limit: RunLimit, week_start: date) -> list[Session]:
    """The week's sessions with running limited (docs/training-science.md, "Returning to running"): every run easy
    run-walk and no longer than the longest run this week (`RunLimit.longest`); no run test and no race-pace or hard
    run; a brick a ride (running off the bike comes last). The run minutes left out go to the easy and endurance
    rides, so the week keeps its hours on the bike. The first run says so under Trade-offs."""
    cap = limit.longest(week_start)
    name = run_walk_name(limit)
    out: list[Session] = []
    freed = 0
    left: list[str] = []
    for s in sessions:
        if s.sport is Sport.RUN:
            minutes = min(s.minutes, cap)
            s = replace(s, trade_off=_without(s.trade_off, LONG_RUN_SHORT))
            freed += s.minutes - minutes
            if s.test:
                left.append("run test")
            elif s.intensity is not Intensity.EASY:
                left.append("race-pace or hard runs")
            out.append(
                replace(
                    s, name=name, minutes=minutes, intensity=Intensity.EASY, key=False, test=False, commute=False,
                    variant=0, work=0, eve=False,
                )
            )  # fmt: skip
        elif s.sport is Sport.BRICK:
            left.append("brick runs (bricks are rides)")
            ride = "Long ride with race-pace efforts" if s.rehearsal else "Long ride" if s.long else "Endurance ride"
            out.append(
                replace(
                    s, sport=Sport.BIKE, name=ride, intensity=Intensity.MODERATE if s.hard else s.intensity,
                    rehearsal=False, commute=False, variant=0, work=0,
                )
            )  # fmt: skip
        else:
            out.append(s)
    takers = [i for i, s in enumerate(out) if s.sport is Sport.BIKE and not (s.hard or s.test or s.long)]
    takers = takers or [i for i, s in enumerate(out) if s.sport is Sport.BIKE and s.long]
    given = 0
    if takers and freed >= 5:
        whole = sum(out[i].minutes for i in takers)
        for i in takers:
            more = int(freed * out[i].minutes / whole) // 5 * 5
            out[i] = replace(out[i], minutes=out[i].minutes + more)
            given += more
    first = next((i for i, s in enumerate(out) if s.sport is Sport.RUN), None)
    if first is not None:
        words = [f"every run is easy {'run-walk' if limit.walk_minutes else 'running'}, none longer than {cap} min"]
        words += list(dict.fromkeys(f"no {x}" for x in left))
        note = "Running is limited: " + ", ".join(words)
        if given:
            note += f"; {given} min went to the bike"
        s = out[first]
        out[first] = replace(s, trade_off=f"{s.trade_off} {note}.".strip())
    return out


def _without(note: str, start: str) -> str:
    """``note`` without its sentences that begin with ``start``."""
    return " ".join(part for part in re.split(r"(?<=\.)\s+", note) if part and not part.startswith(start)).strip()


def home_versions(settings: Settings, sessions: list[Session], week_start: date) -> list[Session]:
    """The week's sessions for what the athlete has at home: body-weight strength without a gym, and running limited
    after an injury (`limit_running`)."""
    if not settings.has_gym:
        # The athlete's own length (`Settings.strength_minutes`) is for the strength they do: not two thirds of it.
        own = settings.strength_minutes is not None
        sessions = [
            (replace(body_weight(s), minutes=s.minutes) if own else body_weight(s))
            if s.sport is Sport.STRENGTH and s.name != BODY_WEIGHT
            else s
            for s in sessions
        ]
    if settings.run_limit is not None:
        sessions = limit_running(sessions, settings.run_limit, week_start)
    return sessions
