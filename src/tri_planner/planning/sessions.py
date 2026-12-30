"""What a plan is made of: phases, sports, a planned session, a week, and the muscles a strength session works.

`races.py` builds each phase's sessions from these, `running.py` a running plan's, and `plan.py` the season; nothing
here knows a race or the athlete's settings. A week's turn in its phase (`Week.turn`, `turn_of`) says which of the
phase's hard sessions it takes (`rotated`). Pure.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import StrEnum
from typing import Any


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


# The name of a swim's open-water version (`open_water.version`).
OPEN_WATER_SWIM = "Open-water swim"

# Between a secondary plan's id and its own session id ("plan-2/run-1"), in a week solved over several plans
# (`several_plans`).
PLAN_SEP = "/"
# What every stored plan's id starts with (`plans.next_id`): a URL tells a session's plan from the rest of its path by
# it (`sending/session_path.py`).
PLAN_PREFIX = "plan-"
# The id of an instance's first plan (`plans.Plan`): the plan of every week stored before plans had ids, and the plan
# a stored week belongs to when it names none (`week_types.Schedule.plan`).
FIRST_PLAN = f"{PLAN_PREFIX}1"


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
    # (`solver.solve`).
    rehearsal: bool = False
    # Race week's openers and shakeout: for the day before the race (`options.RACE_WEEK_COST`).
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
    # The day it goes on when that day has room (0 Monday to 6 Sunday): a running plan's long run on the runner's
    # long-run day (`running.py`, the `long_off_day` cost in `options.py`). None: no day of its own, and a stored
    # week doesn't hold it (`store._schedule_to_json`).
    day: int | None = None
    # The last day of the week it may go on (0 Monday to 6 Sunday): the last day of a plan without a race, in its
    # last week (`running.last_weekday`, `week_rules.plan_over`). None: any day, and a stored week doesn't hold it.
    until: int | None = None
    # The saved place the athlete picked for it this week (`settings.SavedPlace.id`); empty: the usual one.
    place: str = ""
    # A swim's open-water version (`open_water.version`): when the water can be swum in this week, as (day, start, end)
    # in minutes after midnight: its hours, in season, in daylight, without the forecast hours over a limit.
    water: tuple[tuple[int, int, int], ...] = field(default=(), compare=False)
    # The workout of a session the athlete built from steps (`added.built`, a `workouts.Workout`), in place of the
    # library's by name. Only a session added on top of the plan has one, and no stored week holds it.
    built: Any = field(default=None, compare=False, repr=False)

    @property
    def open_water(self) -> bool:
        """The open-water version of a swim (it is swum outdoors, in `Facility.OPEN_WATER`)."""
        return self.name == OPEN_WATER_SWIM

    @property
    def part(self) -> str:
        """What a strength session trains ("full body", "upper body and core"); empty for other sports."""
        return self.name.removeprefix(STRENGTH_PREFIX).strip().lower() if self.sport is Sport.STRENGTH else ""

    @property
    def upper(self) -> bool:
        """Strength that loads the arms, shoulders and back: what a swim test needs fresh."""
        return self.part in UPPER_PARTS

    @property
    def muscles(self) -> frozenset[str]:
        """The muscle groups a strength session works (`strength_muscles`); empty for other sports."""
        return strength_muscles(self.part) if self.sport is Sport.STRENGTH else frozenset()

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

    @property
    def plan(self) -> str:
        """The plan it belongs to in a week solved over several plans (`several_plans`): another plan's sessions
        carry its id before `PLAN_SEP` in theirs; those of the week's own plan (`week_types.Schedule.plan`), and every
        session of a single plan, are ""."""
        return self.id.split(PLAN_SEP, 1)[0] if PLAN_SEP in self.id else ""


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
    # The hours the week gives up because running fell behind and goes on from what was done (`Settings.run_resumes`):
    # ``hours`` are without them, so the swim and the bike keep what they had. 0: none.
    run_held: float = 0.0
    # The sport with priority this week (`Settings.priorities`), and the points of the split it gets from the others.
    priority: Sport | None = None
    priority_points: float = 0.0
    # A week below the week before it that isn't a recovery, taper or race week: the week before's hours, and why
    # this one is lower, for the Week page.
    lower_from: float | None = None
    lower_why: str | None = None
    # A taper week's longest ride and run, in minutes: the longest of the weeks before the taper, cut like the week's
    # hours (`season`). None: no cap.
    longest_ride: int | None = None
    longest_run: int | None = None
    # The week's days in the plan: 7, or fewer in a first week that starts after its Monday (the plan's start date).
    # Its hours are sized to them, and nothing goes on the days before (`planner.plan_week`).
    days: int = 7
    # One of the easy recovery weeks after the race the season before ended with (`Settings.post_race`).
    after_race: bool = False
    # Days off ill or injured, or the return after them, fall in this week (`breaks.py`): ``hours`` are what they
    # leave, and ``sized`` the week's hours without them, which its sessions are made from and then eased
    # (`planner.on_break`).
    paused: bool = False
    sized: float | None = None
    # A B race on the way makes some of this week's days lighter (`tune_ups.py`): the share of ``sized`` its training
    # keeps. ``hours`` are that training and the race.
    lighter: float | None = None
    # How many loading weeks of its phase came before it (`turn_of`): which of the phase's hard sessions it takes
    # (`rotated`), so a phase doesn't hold the same hard session every week.
    turn: int = 0

    @property
    def whole_hours(self) -> float:
        """The week's hours as they would be with the running it holds back (`run_held`), eased for days off and
        lighter days as the rest of it is. The hours rules' caps are of these (`planner.adjusted_week`)."""
        eased = self.lighter if self.lighter is not None else self.hours / self.sized if self.sized else 1.0
        return self.hours + self.run_held * eased

    @property
    def number(self) -> int:
        return self.index + 1

    @property
    def first_day(self) -> int:
        """The week's first day in the plan, 0 for Monday."""
        return 7 - self.days

    @property
    def first_date(self) -> date:
        return self.start + timedelta(days=self.first_day)


def turn_of(before: list[Week], phase: Phase) -> int:
    """A week's turn in ``phase``: the weeks of that phase ``before`` it that weren't recovery weeks. Days off, a
    test moved or a race on the way change no week's turn, so a re-plan never reshuffles the hard sessions."""
    return sum(1 for w in before if w.phase is phase and not w.recovery)


def with_turns(weeks: list[Week]) -> list[Week]:
    """``weeks`` each with its turn in its phase (`turn_of`)."""
    return [replace(w, turn=turn_of(weeks[:i], w.phase)) for i, w in enumerate(weeks)]


def rotated(names: tuple[str, ...], turn: int) -> tuple[str, ...]:
    """A phase's hard sessions in the order a week at ``turn`` takes them: each loading week starts one further
    along, so the session a week holds isn't the one the loading week before it held."""
    if not names:
        return names
    start = turn % len(names)
    return names[start:] + names[:start]


def without_no_day(data):
    """A session as a dict, or anything that holds some (a solved week, what stood when its races changed), without
    the day of a session that has none (`Session.day`) and the last day of one that has none (`Session.until`):
    only a running plan's sessions have them, and every other session is kept as it was before sessions had either."""
    if isinstance(data, dict):
        if "switched_from" in data:
            data = {k: v for k, v in data.items() if k not in ("day", "until", "built") or v is not None}
        return {k: without_no_day(v) for k, v in data.items()}
    if isinstance(data, list | tuple):
        return [without_no_day(v) for v in data]
    return data


# A run test's name, each test's shortest length, the shortest easy run and ride, and what a run-walk session's name
# starts with: `races.py` builds the triathlon's sessions with them and `running.py` a running plan's.
RUN_TEST = "Run test: 30-minute time trial (threshold pace)"
# The bike's threshold and VO2max sessions: the run has "Threshold intervals" and "VO2max intervals" of its own, and a
# name is one session (`workouts.LIBRARY`).
BIKE_THRESHOLD = "Threshold intervals (FTP)"
BIKE_VO2MAX = "VO2max intervals (bike)"
TEST_MINUTES = {Sport.SWIM: 45, Sport.BIKE: 60, Sport.RUN: 50}
SHORTEST_EASY = {Sport.RUN: 20, Sport.BIKE: 30}
RUN_WALK_PREFIX = "Run-walk: "


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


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


# Sessions that train legs: a long session or a test later that day or the next has tired legs (`Penalties.tired_legs`).
LEG_PARTS = {"full body", "lower", "legs"}
# Sessions that train the arms, shoulders and back (a swim test's muscles). Body weight (a day away) is full body.
UPPER_PARTS = {
    "full body",
    "upper",
    "push",
    "pull",
    "body weight",
    "upper body and core",
    "body weight, upper body and core",
}
# A strength session's versions for a threshold test (`planner.strength_versions`): no squats, deadlifts, lunges or
# jumps by a bike or run test, no pulling, pressing or shoulder work by a swim test (docs/training-science.md).
UPPER_AND_CORE = "upper body and core"
LOWER_AND_CORE = "lower body and core"
STRENGTH_PREFIX = "Strength: "


# The muscle groups strength works, for the rule that strength on two days running works different muscles
# (`week_rules.across_days`, docs/training-science.md): pressing (chest, shoulders, triceps), pulling (back, biceps)
# and the legs. Core goes with every session and doesn't count. A part not named here works everything.
PUSH, PULL, LEGS = "push", "pull", "legs"
ALL_MUSCLES = frozenset({PUSH, PULL, LEGS})
PART_MUSCLES = {
    "full body": ALL_MUSCLES,
    "body weight": ALL_MUSCLES,
    "upper": frozenset({PUSH, PULL}),
    "upper body and core": frozenset({PUSH, PULL}),
    "body weight, upper body and core": frozenset({PUSH, PULL}),
    "push": frozenset({PUSH}),
    "pull": frozenset({PULL}),
    "lower": frozenset({LEGS}),
    "legs": frozenset({LEGS}),
    "lower body and core": frozenset({LEGS}),
    "body weight, lower body and core": frozenset({LEGS}),
}


def strength_muscles(part: str) -> frozenset[str]:
    """The muscle groups a strength session ("full body", "upper body and core", "push") works."""
    return PART_MUSCLES.get(part, ALL_MUSCLES)
