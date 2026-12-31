"""Season plan: phases counted back from race day, weekly hours, and each week's sessions.

Structure follows common long-course practice (Friel, *The Triathlete's Training Bible*):
Prep, Base, Build, Peak and Taper, three loading weeks then a recovery week, and about
80% of the time at easy intensity.

Everything that depends on the race (its sports, phase and taper lengths, caps on long
sessions, and the sessions each phase holds) comes from its race type in `races.py`. A running plan
(`Settings.run_plan`) has its own weeks, from `running.py`; `season` is where they come in.

**Weekly hours.** A late start ramps up from the athlete's recent training, measured by `service.recent_volume` with
other cardio at a weight, or from their own figure in Settings. Running ramps from their own measured running, more
slowly than the week, whatever their hours. A first week that starts after its Monday is sized to its days
(`Week.days`).

**Priority.** One sport can get a few points more of the split for a few weeks (`Settings.priorities`,
`Week.priority`), out of the others' time. The week's hours, and the most running it may hold, are worked out without
it, so it only moves time between the sports. Running gets only what its ramp leaves room for, and it doesn't reach
into the taper, race week, the recovery after a race or the return from days off.

**Phases after a race change** (`_phases`, with the finished weeks' phases): Prep never comes back once Base started,
Build stays within the race's longest, and a fresh Base block goes in when there is room; `phase_notes` says so on the
Season page. A season that follows a race starts with recovery weeks (`post_race_weeks`).

**Strength**: the sessions a week (`strength_count`, with the Trade-offs line `strength_note`) and the muscles each
works (`sessions.strength_muscles`), an upper/lower split when full body doesn't fit on days apart (`week_split`).

**Taper**: its long sessions are never longer than the ones before it (`_taper_caps`).
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import replace
from datetime import date, timedelta

from ..core import breaks
from ..core.settings import BreakKind, FinishedWeek, RunResume, Settings, StrengthSplit, TrainingBreak
from . import running, tune_ups
from .races import PRIORITY_POINTS, RaceEffort, RaceType, least_race_week_run, race_pace_effort, race_type
from .sessions import LEG_PARTS, STRENGTH_PREFIX, Phase, Session, Sport, Week, monday_of, with_turns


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
# All of race week's training comes before the race: with fewer days than this before it, the hours are cut in
# proportion.
RACE_WEEK_DAYS = 4


def race_week_hours(hours: float, days: int) -> float:
    """Race week's hours with ``days`` days before the race: at least an hour a day, enough for the short sessions
    `races.race_week_sessions` keeps, and none for a race on Monday."""
    if days >= RACE_WEEK_DAYS:
        return hours
    return min(hours, max(_round_half(hours * days / RACE_WEEK_DAYS), float(days)))


# A plan runs from 6 to 52 weeks, race week included.
MIN_WEEKS = 6
MAX_WEEKS = 52
# Prep grows to this before Base repeats a 4-week block.
MAX_PREP_WEEKS = 6
BLOCK_WEEKS = 4

# A plan that starts below its hours ramps up by this share a week at most, and at least half an hour; running alone
# by a smaller share, at least a quarter of an hour (docs/training-science.md, "Starting volume"). Most of the week's
# hours are swim and bike, which load the body less than running.
RAMP_PER_WEEK = 0.15
RAMP_MIN_STEP = 0.5
RUN_RAMP_PER_WEEK = 0.10
RUN_RAMP_MIN_STEP = 0.25
# A first week with fewer days than this in the plan (a start on a Thursday or later) holds no threshold tests: they
# go to the next week, which has room for three on fresh legs.
MIN_TEST_DAYS = 5
# The fewest hours a first week that starts late in its week holds.
MIN_FIRST_WEEK_HOURS = 1.0

# The recovery weeks after the race a season follows, as shares of the low end of the hours range: the first, then
# the second (docs/training-science.md, "After a race").
POST_RACE_SHARES = (0.5, 0.7)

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


def _phases(race: RaceType, total: int, count: int, head: list[Phase] | None = None) -> list[Phase]:
    """Phases for the last `count` weeks of a `total`-week plan.

    Taper and Peak come from the race type. A short lead time trims Prep, then Base, and keeps
    Build; Build gets shorter only when there is no Base left. A long lead time adds Prep weeks
    and repeats 4-week Base blocks.

    `head` holds the phases of the finished weeks before these. Once Base has started, Prep doesn't come back: its
    weeks are Base. Build the finished weeks began goes on into these weeks, so the whole Build stays within the
    race's longest; the weeks left over are Base, between the two. With room for a whole Base block (BLOCK_WEEKS)
    and a Build at least as long, these weeks start again from Base instead (the race moved later, or changed for a
    longer one) and get a full Build of their own.
    """
    taper = min(race.taper(total), count)
    peak = min(race.peak(total), count - taper)
    rest = count - taper - peak
    build = min(race.max_build_weeks, rest)
    built = _trailing(head or [], Phase.BUILD)
    if built:
        going_on = min(max(race.max_build_weeks - built, 0), rest)
        afresh = min(race.max_build_weeks, rest - BLOCK_WEEKS) if rest > BLOCK_WEEKS else 0
        if going_on > afresh:
            build = going_on
            rest -= build
            return [Phase.BASE] * rest + [Phase.BUILD] * build + [Phase.PEAK] * peak + [Phase.TAPER] * taper
        build = afresh
    rest -= build
    base = min(race.max_base_weeks, rest)
    prep = rest - base
    if prep > MAX_PREP_WEEKS:
        blocks = -(-(prep - MAX_PREP_WEEKS) // BLOCK_WEEKS)
        base += blocks * BLOCK_WEEKS
        prep -= blocks * BLOCK_WEEKS
    phases = [Phase.PREP] * prep + [Phase.BASE] * base + [Phase.BUILD] * build
    phases += [Phase.PEAK] * peak + [Phase.TAPER] * taper
    if head and head[-1] is not Phase.PREP:
        phases = [Phase.BASE if p is Phase.PREP else p for p in phases]
    return phases


def _trailing(phases: list[Phase], phase: Phase) -> int:
    """How many of the last `phases` in a row are `phase`."""
    n = 0
    for p in reversed(phases):
        if p is not phase:
            break
        n += 1
    return n


def season(settings: Settings) -> list[Week]:
    """Weeks from the plan start to race week, with phase, hours and recovery flags.

    Weeks in `settings.finished_weeks` keep their phase, hours and recovery flag; the weeks after
    the last of them are planned from there to race day. A running plan's weeks are its own (`running.season`), with
    what every plan shares added here (`_catalogue_weeks`).
    """
    if settings.run_plan is not None:
        return _catalogue_weeks(settings, running.season(settings))
    race = race_type(settings)
    without: frozenset[date] = frozenset()
    # The weeks known to do better with their priority, as they were judged. A finished week keeps what it had.
    judged: dict[date, Week] = {}
    finished = {f.start for f in settings.finished_weeks}

    def less_time(w: Week) -> bool:
        if w.priority is None or w.start in finished or judged.get(w.start) == w:
            return False
        if not _priority_helps(settings, race, w):
            return True
        judged[w.start] = w
        return False

    while True:
        weeks = _season(settings, without)
        # The first week whose sport would get less time with its priority goes without, and the season is planned
        # again: running in the weeks after it ramps up from what that week really has.
        less = next((w.start for w in weeks if less_time(w)), None)
        if less is None:
            return weeks
        without |= {less}


def _season(settings: Settings, without: frozenset[date]) -> list[Week]:
    """`season` for a triathlon or another race with a split, its weeks ``without`` a priority having none."""
    total = check_length(settings)
    first = monday_of(settings.plan_start)
    race_monday = monday_of(settings.race_date)
    race = race_type(settings)
    kept = {f.start: f for f in settings.finished_weeks if first <= f.start < race_monday}
    # Week 1 starts on the plan's start date: a start after Monday leaves it fewer days, and fewer hours.
    first_days = 7 - settings.plan_start.weekday()
    mondays = [first + timedelta(weeks=i) for i in range(total)]
    done = max((i + 1 for i, m in enumerate(mondays) if m in kept), default=0)
    # A season that follows a race starts with recovery weeks after it, Prep weeks without tests.
    post = post_race_weeks(settings, mondays)
    lead = [Phase.PREP] * post
    if done:
        whole = lead + _phases(race, total, total - post, lead)
        head = [Phase(kept[m].phase) if m in kept else whole[i] for i, m in enumerate(mondays[:done])]
        head += [Phase.PREP] * max(post - done, 0)
        phases = head + _phases(race, total, total - len(head), head)
    else:
        phases = lead + _phases(race, total, total - post, lead)

    lo, hi = settings.min_hours, settings.max_hours
    finished = [kept[m] for m in mondays[:done] if m in kept]
    start = starting_hours(settings, finished)
    # A figure measured after the plan started (Garmin connected in week 3) is where the weeks from then on start,
    # while none of them is finished. Otherwise finished weeks stand for the athlete's training since the start, and
    # the ramp continues from them.
    volume = settings.starting_volume
    own = own_starting_hours(settings)
    fresh = (
        bool(done)
        and own is None
        and volume is not None
        and first < volume.before
        and first + timedelta(weeks=done) <= volume.before
    )
    measured = own is not None or settings.starting_volume is not None
    # The week the starting figure stands for: the plan's first, or the week a figure measured later was measured for.
    since = volume.before if own is None and volume is not None else first
    if measured and start < lo * WELL_BELOW:
        phases = phases[:done] + _base_first(phases[done:], start, lo)
    # Running climbs from the athlete's own running, more slowly than the week, until it reaches its share: from their
    # measured running whatever their total hours (a swimmer at the top of the range may run little), else from the
    # run's share of a start below the range.
    run_cap = None
    if measured and done < total and (start < lo or measured_running(settings) is not None):
        ramp_from = done if fresh else next((i for i, m in enumerate(mondays[:done]) if m >= since), done)
        run_cap = _run_start(settings, race, phases[ramp_from], start)
    # The same ramp from what the athlete ran, once running fell behind its plan (`Settings.run_resumes`).
    # Not while running is limited after an injury: that has its own cap, and gives the rides what it takes off.
    resumes_at = {r.start: r.hours for r in settings.run_resumes if not r.undone and settings.run_limit is None}
    resumed: float | None = None
    # The share of its running the last loading week kept. The easier weeks (recovery, the taper, race week) keep the
    # same share of theirs, so they stay easier.
    kept_share: float | None = None
    # The last loading week's running, which a priority for running ramps up from.
    ran: float | None = None

    def favoured(monday: date, phase: Phase, hours: float, easier: bool) -> tuple[Sport | None, float]:
        """The sport with priority that week and its points. Running gets only what its ramp leaves room for: none
        while it is held to a ramp below its share, or limited after an injury."""
        sport = next((Sport(p.sport) for p in settings.priorities if p.holds(monday)), None)
        if monday in without or sport is None or sport not in race.sports or hours <= 0:
            return None, 0.0
        points = float(PRIORITY_POINTS)
        if sport is Sport.RUN:
            if ran is None or settings.run_limit is not None:
                return None, 0.0
            ramped = ran if easier else max(ran * (1 + RUN_RAMP_PER_WEEK), ran + RUN_RAMP_MIN_STEP)
            most = min([ramped, *(cap for cap in (run_cap, resumed) if cap is not None)])
            room = (most / hours - race.shares(settings, phase)[Sport.RUN]) * 100
            points = min(points, math.floor(room * 10) / 10)
        return (sport, points) if points > 0 else (None, 0.0)

    weeks: list[Week] = []
    position = {p: 0 for p in Phase}
    previous = lo
    # The hours of the last loading week planned, which the next one may exceed only by the ramp.
    load: float | None = None
    top = 0.0  # the most hours any loading week reached
    for i, phase in enumerate(phases):
        off = breaks.touching(settings, mondays[i])
        # The week a break started in was planned as usual; what it takes off comes off its sessions. The weeks after
        # it, until the return is over, ramp up from nothing: they hold the training before the break, eased.
        resumes = any(b.start < mondays[i] for b in off)
        if i and (phases[i - 1] is not phase or i == post):
            # A phase that comes back (Build, Base, Build after a race change) starts over, and Prep after the
            # recovery weeks after a race.
            position[phase] = 0
        k = position[phase]
        position[phase] += 1
        race_week = i == total - 1
        days = first_days if i == 0 else 7
        after_race = i < post
        resumed = resumes_at.get(mondays[i], resumed)
        if (f := kept.get(mondays[i])) is not None:
            # A short first week stands for a whole week of its hours: the ramp goes on from that.
            full = ((f.sized or f.hours) + f.run_held) * 7 / f.days
            lower_from = lower_why = None
            if i and full < previous and not f.recovery and phase is not Phase.TAPER and not race_week:
                measured_here = mondays[i] == since and since > first
                # Against the hours the week before really had, without the running it held back.
                shown = previous - weeks[-1].run_held
                if f.hours < shown:
                    why = _lower_why(settings, phase, max(previous, load or 0), measured_here)
                    lower_from, lower_why = shown, why
            previous = full
            sport, points = Sport(f.priority) if f.priority else None, f.priority_points
            weeks.append(
                Week(
                    i,
                    mondays[i],
                    phase,
                    f.hours,
                    f.recovery,
                    race_week,
                    lower_from=lower_from,
                    lower_why=lower_why,
                    days=days,
                    after_race=after_race,
                    paused=bool(off),
                    sized=f.sized,
                    run_held=f.run_held,
                    priority=sport,
                    priority_points=points,
                )
            )
            if load is not None and (lost := breaks.lost_load(settings, off, mondays[i])):
                load = previous = _floor_half(load * (1 - lost))
                resumed = None if resumed is None else resumed * (1 - lost)
                ran = None if ran is None else ran * (1 - lost)
            elif not f.recovery and phase is not Phase.TAPER and not resumes:
                load = full
                top = max(top, full)
                run = full * race.shares(settings, phase)[Sport.RUN]
                ran = (full - f.run_held) * race.shares(settings, phase, sport, points)[Sport.RUN]
                ran = min([ran, *(cap for cap in (run_cap, resumed) if cap is not None and run > cap)])
                if resumed is not None:
                    if f.run_held:
                        # By what the week gave up: the plan's running may be sized from other figures since.
                        kept_share = resumed / (resumed + f.run_held)
                        resumed = _next_run_cap(resumed, resumed + f.run_held)
                    elif not f.run_limited or run <= resumed:
                        resumed = None  # running had caught up with its plan
                    # Else running was limited after an injury that week: it goes on from where it was.
                if run_cap is not None and not fresh and mondays[i] >= since:
                    # Running ramped through the finished weeks as it would have been planned.
                    run_cap = _next_run_cap(run_cap, run)
            continue
        if i == done and fresh:
            load = None  # the measured figure, not the finished weeks, is where the weeks still to plan start
        before = previous if i else None  # the week before's hours
        loaded = load  # the last loading week's hours, before this week
        recovery = after_race or (phase in (Phase.PREP, Phase.BASE, Phase.BUILD) and k % 4 == 3)
        if after_race:
            # Easy weeks after the race, the second a little more than the first (docs/training-science.md, "After
            # a race").
            hours = _round_half(lo * POST_RACE_SHARES[min(i, len(POST_RACE_SHARES) - 1)])
        elif recovery:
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
            if recovery or (resumes and load is not None):
                cap = load if load is not None else start
            hours = max(min(hours, cap), 3.0)
            if not recovery and not resumes:
                load = hours
                top = max(top, hours)
        run_hours = None
        sport, points = None, 0.0
        if not (after_race or race_week or resumes or phase is Phase.TAPER):
            sport, points = favoured(mondays[i], phase, hours, recovery)
        run = hours * race.shares(settings, phase)[Sport.RUN]  # without a priority: it changes no hours and no ramp
        if run_cap is not None and not race_week:
            if run > run_cap:
                run = run_cap
                run_hours = round(run_cap, 2)
            elif not recovery:
                run_cap = None  # running has caught up with its share
            if run_cap is not None and not recovery and phase is not Phase.TAPER and not resumes:
                run_cap = max(run_cap * (1 + RUN_RAMP_PER_WEEK), run_cap + RUN_RAMP_MIN_STEP)
        held = 0.0
        if resumed is not None:
            easier = recovery or race_week or phase is Phase.TAPER
            most = min(resumed, run * kept_share) if easier and kept_share is not None else resumed
            if run > most:
                # Running goes on from what was done. The week gives the rest up: the swim and the bike keep theirs.
                run_hours, held = round(most, 2), run - most
                if not easier and not resumes:
                    kept_share = most / run
                    resumed = _next_run_cap(resumed, run)
            elif not easier:
                resumed = None  # running has caught up with its plan
        if not (recovery or race_week or resumes or phase is Phase.TAPER):
            ran = (hours - held) * race.shares(settings, phase, sport, points)[Sport.RUN]
            ran = ran if run_hours is None else min(ran, run_hours)
        if not resumes:
            previous = hours
        lower_from = lower_why = None
        if (
            not off
            and before is not None
            and hours < before
            and not recovery
            and phase is not Phase.TAPER
            and not race_week
        ):
            shown = before - weeks[-1].run_held  # as above
            if hours - held < shown:
                why = _lower_why(settings, phase, max(before, loaded or 0), i == done and fresh)
                lower_from, lower_why = shown, why
        whole = hours
        if days < 7:
            # The ramp counts the whole week's hours; the week holds its days' share of them.
            hours = max(_round_half(hours * days / 7), MIN_FIRST_WEEK_HOURS)
            if run_hours is not None:
                run_hours = round(run_hours * days / 7, 2)
        if race_week:
            hours = race_week_hours(hours, settings.race_date.weekday())
        if held:
            # Of the days the week has. The weeks after it ramp up from the week without this.
            held = round(held * hours / whole, 2)
            if race_week and run_hours is not None:
                # Never less than the runs race week always has.
                least = least_race_week_run(settings.race_date.weekday()) / 60
                run = run * hours / whole
                run_hours = round(max(run_hours * hours / whole, min(least, run)), 2)
                held = max(round(run - run_hours, 2), 0.0)
                run_hours = run_hours if held else None
            hours = round(hours - held, 2)
        sized = None
        if off:
            sized = hours
            shares = race.shares(settings, phase, sport, points)
            left = sum(x * breaks.share(settings, mondays[i], s.value) for s, x in shares.items())
            hours = _round_half(hours * left)
            if load is not None and (lost := breaks.lost_load(settings, off, mondays[i])):
                # A long break: the weeks after the return build again from a little less.
                load = previous = max(_floor_half(load * (1 - lost)), 3.0)
                resumed = None if resumed is None else resumed * (1 - lost)
                ran = None if ran is None else ran * (1 - lost)
        lighter = None
        if not race_week and (light := tune_ups.light_days(settings, mondays[i])):
            # Only this week's own hours: the weeks after it ramp up from the week without the race. A recovery week
            # is light already, so it gives up only what goes under the loading week's lighter days.
            sized = hours if sized is None else sized
            # Running held back doesn't count as lighter already: the same share comes off as off the plan's own week.
            full = hours if off else hours + held
            loading = load if recovery and load and not off else full
            training = min(full, tune_ups.lighter_hours(loading, light, 7 - days))
            if held and not off:
                training *= hours / full
            lighter = training / sized
            hours = _round_half(training + tune_ups.raced_minutes(settings, mondays[i]) / 60)
        weeks.append(
            Week(
                index=i,
                start=mondays[i],
                phase=phase,
                hours=hours,
                recovery=recovery,
                race_week=race_week,
                run_hours=run_hours,
                run_held=held,
                priority=sport,
                priority_points=points,
                lower_from=lower_from,
                lower_why=lower_why,
                days=days,
                after_race=after_race,
                paused=bool(off),
                sized=sized,
                lighter=lighter,
            )
        )
    tests = _tests_after_breaks(settings, weeks, tested_weeks(weeks))
    weeks = [replace(w, test=True) if w.index in tests else w for w in weeks]
    weeks = _taper_caps(settings, race, with_turns(weeks))
    return _held_to_what_is_left(settings, weeks, kept)


def _priority_helps(settings: Settings, race: RaceType, week: Week) -> bool:
    """Whether the sport with priority gets at least the time it has without, in a week no longer: with few hours,
    fitting the sessions to their shortest lengths can drop one of its own, or take the week over what it was. Never in
    a week a B race makes lighter: whole sessions come off it afterwards (`tune_up_week.py`), and another split can
    make those the sport's own."""
    if week.lighter is not None:
        return False
    week = replace(week, hours=week.sized or week.hours)  # as `sessions_for` sizes them
    sports = (week.priority, Sport.BRICK) if week.priority is not Sport.SWIM else (Sport.SWIM,)

    def minutes(w: Week) -> tuple[int, int]:
        sessions = race.library(race, settings, w)
        return sum(s.minutes for s in sessions if s.sport in sports), sum(s.minutes for s in sessions)

    (mine, all_), (plain, whole) = minutes(week), minutes(replace(week, priority=None, priority_points=0.0))
    return mine >= plain and all_ <= whole


def _held_to_what_is_left(settings: Settings, weeks: list[Week], kept) -> list[Week]:
    """A plan sharing the athlete's hours with the plans before it (`Settings.hours_left`, `plans.hours_left`) has no
    week over what they leave: the hours range can't end under 3 h, so with less than that left its biggest weeks are
    held there. Finished weeks stay as they were. A plan alone (no figure) is as it was."""
    left = settings.hours_left
    if left is None:
        return weeks
    return [
        w
        if w.start in kept or w.hours <= left
        else replace(w, hours=left, sized=min(w.sized, left) if w.sized else None)
        for w in weeks
    ]


def _catalogue_weeks(settings: Settings, weeks: list[Week]) -> list[Week]:
    """A catalogue plan's weeks (`running.season`) with what a triathlon season's weeks have too: the lighter days
    around a B race on the way (`Week.lighter`, with the race in the week's hours), and no test on days off ill or
    injured (`_tests_after_breaks`)."""
    out = []
    load = None  # the last loading week's hours
    for w in weeks:
        if not w.recovery and not w.paused and w.phase is not Phase.TAPER:
            load = w.hours
        if not w.race_week and (light := tune_ups.light_days(settings, w.start)):
            # As in a triathlon season: only this week's own hours, and a recovery week gives up only what goes
            # under the loading week's lighter days.
            sized = w.hours if w.sized is None else w.sized
            loading = load if w.recovery and load and not w.paused else w.hours
            training = min(w.hours, tune_ups.lighter_hours(loading, light, w.first_day))
            raced = tune_ups.raced_minutes(settings, w.start) / 60
            w = replace(w, sized=sized, lighter=training / sized, hours=round(training + raced, 2))
        out.append(w)
    # Only days off from the plan's own sports move its tests.
    sports = {s.value for s in race_type(settings).sports}
    own = settings.model_copy(update={"breaks": [b for b in settings.breaks if sports & set(b.sports)]})
    tests = _tests_after_breaks(own, out, {w.index for w in out if w.test})
    return [replace(w, test=w.index in tests) for w in out]


def _tests_after_breaks(settings: Settings, weeks: list[Week], tests: set[int]) -> set[int]:
    """The test weeks with none on days off ill or injured or while easing back: each goes to the first week after the
    return, unless that is Peak or later or the next test week is as near. After a long break there is always one,
    since the thresholds may have dropped. The week a break started in keeps its tests: some may be done."""
    out = set(tests)
    if not settings.breaks:
        return out
    moved = set()
    for w in weeks:
        off = breaks.touching(settings, w.start)
        started = any(w.start <= b.start for b in off)
        long = any(b.end and breaks.days_off(settings, b) >= breaks.LONG_BREAK for b in off)
        if w.index in out and off or long:
            moved.add(w.index)
            if not started:
                out.discard(w.index)
    for i in sorted(moved):
        later = next((w for w in weeks[i + 1 :] if not w.paused), None)
        if later is None or later.race_week or later.phase in (Phase.PEAK, Phase.TAPER):
            continue
        if not out & {later.index, later.index + 1}:
            out.add(later.index)
    return out


def _taper_caps(settings: Settings, race: RaceType, weeks: list[Week]) -> list[Week]:
    """Each taper week (not race week) with its longest ride and run: the longest of the weeks before the taper, cut
    by the taper week's share of the most hours any of them reached, so no taper session is longer than the long
    sessions before it (docs/training-science.md, "Taper")."""
    before = [w for w in weeks if w.phase is not Phase.TAPER and not w.race_week]
    before = [w for w in before if not w.paused] or before
    # A week with a B race or a sport's priority counts as it would be without it: neither changes the taper.
    before = [replace(w, priority=None, priority_points=0.0) for w in before]
    before = [replace(w, hours=w.sized) if w.sized and not w.paused else w for w in before]
    if not before or not any(w.phase is Phase.TAPER and not w.race_week for w in weeks):
        return weeks
    ride, run = _longest_before(settings, race, before)
    top = max(w.hours for w in before)
    out = []
    for w in weeks:
        if w.phase is Phase.TAPER and not w.race_week:
            full = w.sized if w.sized and not w.paused else w.hours
            share = min(full / top, 1.0)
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
    """Where the weeks still to plan start: the athlete's own figure from Settings (before any week is finished),
    else their recent weekly hours, else the last finished week's hours, else the low end of the hours range (no
    history)."""
    if (own := own_starting_hours(settings)) is not None:
        return max(_round_half(own), 3.0)
    if settings.starting_volume is not None:
        return max(_round_half(settings.starting_volume.hours), 3.0)
    if finished:
        return finished[-1].hours
    return settings.min_hours


def own_starting_hours(settings: Settings) -> float | None:
    """The athlete's own starting figure from Settings, while it counts: before any week of the plan is finished.
    From then on the finished weeks stand for their training, and the plan goes on from them."""
    if settings.starting_hours_override is None or started_weeks(settings):
        return None
    return settings.starting_hours_override


def started_weeks(settings: Settings) -> list[FinishedWeek]:
    """The plan's finished weeks (those of this season, not one before it)."""
    first, race_monday = monday_of(settings.plan_start), monday_of(settings.race_date)
    return [f for f in settings.finished_weeks if first <= f.start < race_monday]


def run_resume(settings: Settings, monday: date) -> RunResume | None:
    """The one that holds the running of the week starting ``monday`` (`Week.run_held`), if any."""
    found = [r for r in settings.run_resumes if not r.undone and r.start <= monday]
    return max(found, key=lambda r: r.start, default=None)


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


def measured_running(settings: Settings) -> float | None:
    """The athlete's recent weekly running in hours, measured from their synced training, which the run ramp starts
    from; None without it, or when their own starting figure in Settings stands in for the measured one."""
    volume = settings.starting_volume
    if own_starting_hours(settings) is None and volume is not None:
        return volume.run_hours
    return None


def _run_start(settings: Settings, race: RaceType, phase: Phase, start: float) -> float:
    """The running the run ramp starts from: the athlete's recent running, else the run's share of the start."""
    if (run := measured_running(settings)) is not None:
        return run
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


def recovery_weeks_after(race: RaceType) -> int:
    """Recovery weeks after a race of this type before the next season trains: one after a race with a one-week taper
    (sprint, Olympic), two after a longer one (docs/training-science.md, "After a race")."""
    return 1 if race.taper_weeks <= 1 else 2


def post_race_weeks(settings: Settings, mondays: list[date]) -> int:
    """How many of the season's first weeks are recovery after the race the season before ended with: those within
    `PostRace.weeks` after its race week, never all but the last two."""
    after = settings.post_race
    if after is None or not after.weeks:
        return 0
    until = monday_of(after.race_date) + timedelta(weeks=after.weeks + 1)
    return min(sum(1 for m in mondays if m < until), max(len(mondays) - 2, 0))


def tested_weeks(weeks: list[Week]) -> set[int]:
    """Indexes of the test weeks: one in Prep, then the recovery week that closes each Base and Build block.

    The Prep test is the second Prep week (the first eases in), or the only one; a plan without Prep tests in its
    first week, or the second when the first starts too late in its week (MIN_TEST_DAYS). The recovery weeks after
    a race the season follows hold none: they count from the week after them. Testing in a recovery week
    means the athlete arrives fresh, and each block after it trains from new thresholds.
    """
    prep = [w.index for w in weeks if w.phase is Phase.PREP and not w.after_race]
    fresh = [w.index for w in weeks if not w.after_race]
    first = prep[min(1, len(prep) - 1)] if prep else fresh[0]
    if weeks[first].days < MIN_TEST_DAYS and first + 1 < len(weeks):
        first += 1  # a first week that starts late has too few days for three tests on fresh legs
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
    """(phase, weeks, first day, last day) for each run of weeks in one phase, in order. A phase comes twice when a
    race change took the weeks still to plan back to an earlier one (Build, Base, then Build again)."""
    lengths: list[tuple[Phase, int, date, date]] = []
    for w in weeks:
        end = w.start + timedelta(days=6)
        if lengths and lengths[-1][0] is w.phase:
            phase, count, first, _ = lengths[-1]
            lengths[-1] = (phase, count + 1, first, end)
        else:
            lengths.append((w.phase, 1, w.first_date, end))
    return lengths


def phase_notes(settings: Settings, weeks: list[Week]) -> list[str]:
    """The Season page's lines on a phase cut short: the finished weeks were planned for another race date or
    distance, and the weeks still to plan went back to an earlier phase (`_phases`)."""
    race = race_type(settings)
    first = weeks[0].start
    runs = phase_lengths(weeks)
    order = list(Phase)
    notes = []
    for i, (phase, count, _, _) in enumerate(runs[:-1]):
        after = runs[i + 1][0]
        if order.index(after) >= order.index(phase):
            continue
        weeks_word = "week" if count == 1 else "weeks"
        later = runs[i + 2] if i + 2 < len(runs) else None
        if phase is Phase.BUILD and after is Phase.BASE and later is not None and later[0] is Phase.BUILD:
            base = runs[i + 1][1]
            if base < BLOCK_WEEKS:
                notes.append(
                    f"Build pauses for {base} Base {'week' if base == 1 else 'weeks'} after the {count} Build "
                    f"{weeks_word} done for your earlier race: the whole Build stays within the {race.label}'s "
                    f"longest, {race.max_build_weeks} weeks."
                )
                continue
            notes.append(
                f"Build stopped after {count} {weeks_word} when your race changed: the weeks still to plan start "
                f"again from Base, then {later[1]} weeks of Build for the {race.label}."
            )
            continue
        notes.append(
            f"{phase.value} stopped after {count} {weeks_word} when your race changed: the weeks still to plan "
            f"follow the {race.label} from {after.value}."
        )
    return notes + [_break_note(settings, b) for b in settings.breaks if first <= b.start]


def _break_note(settings: Settings, b: TrainingBreak) -> str:
    """The Season page's line on days off ill or injured, and what the plan does after them."""
    what = "Off ill" if b.kind is BreakKind.ILL else f"Off injured ({' and '.join(b.sports)})"
    if b.end is None:
        return (
            f"{what} since {b.start:%b} {b.start.day}. The plan assumes you are back on {breaks.back(b):%b} "
            f"{breaks.back(b).day} and eases in from there; it changes when you say you're back."
        )
    last, full = b.end - timedelta(days=1), breaks.full_from(settings, b)
    dates = f"{b.start:%b} {b.start.day}" + (f" to {last:%b} {last.day}" if last != b.start else "")
    return f"{what} {dates}: training eases back in, and the full plan is on again from {full:%b} {full.day}."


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
            was = kept.get(week.start)
            kept[week.start] = FinishedWeek(
                start=week.start,
                phase=week.phase.value,
                hours=week.hours,
                recovery=week.recovery,
                days=week.days,
                sized=week.sized,
                run_held=week.run_held,
                priority=week.priority.value if week.priority else None,
                priority_points=week.priority_points,
                run_limited=was.run_limited if was is not None else old.run_limit is not None,
            )
    return new.model_copy(update={"finished_weeks": [kept[m] for m in sorted(kept)]})


def week_for(settings: Settings, monday: date) -> Week | None:
    for week in season(settings):
        if week.start == monday:
            return week
    return None


def sessions_for(settings: Settings, week: Week) -> list[Session]:
    """The sessions the scheduler must place this week: the race type's, then strength."""
    race = race_type(settings)
    if week.sized is not None:
        week = replace(week, hours=week.sized)
    sessions = race.library(race, settings, week)
    if week.race_week:
        return sessions
    until = running.last_weekday(settings, week) if settings.run_plan is not None else None
    minutes = strength_minutes(settings, week)
    note = strength_note(settings, week)
    count = strength_count(settings, week)
    if week_split(settings.strength_split, count) is not settings.strength_split:
        split = (
            f"This week's {count} strength sessions are an upper/lower split, not full body: more than "
            f"{MOST_FULL_BODY} full-body sessions don't fit on days apart, and upper and lower body can go on days "
            "running."
        )
        note = f"{note} {split}" if note else split
    for i, part in enumerate(strength_parts(settings.strength_split, count)):
        sessions.append(
            Session(
                id=f"strength-{i + 1}",
                sport=Sport.STRENGTH,
                name=f"{STRENGTH_PREFIX}{part}",
                minutes=minutes,
                legs=part in LEG_PARTS,
                priority=35,
                trade_off=note if i == 0 else "",
                until=until,
            )
        )
    return sessions


def strength_note(settings: Settings, week: Week) -> str:
    """The Trade-offs line of a week that holds fewer strength sessions than Settings asks (`strength_count`), with
    why; empty otherwise, and in race week, which holds none."""
    n, held = settings.strength_sessions, strength_count(settings, week)
    if held >= n or week.race_week:
        return ""
    fewer = f"{held} strength {'session' if held == 1 else 'sessions'} of the {n} in Settings"
    if week.recovery:
        why = "a recovery week lightens the load"
    elif week.phase is Phase.BUILD:
        why = f"a Build week at your most hours ({settings.max_hours:g} h) holds one fewer, to leave room to absorb it"
    elif week.phase is Phase.PEAK:
        why = "Peak holds one fewer, at most two, to keep what you built while the race nears"
    else:
        why = "the taper keeps one, enough to hold your strength"
    return f"This week holds {fewer}: {why}."


# What each strength session trains, in the order a week fills them: legs first, since the legs
# are what the athlete would miss most if the week holds fewer.
STRENGTH_ROTATION = {
    StrengthSplit.FULL_BODY: ("full body",),
    StrengthSplit.UPPER_LOWER: ("lower", "upper"),
    StrengthSplit.PUSH_PULL_LEGS: ("legs", "push", "pull"),
}


# The most full-body sessions a week holds on days apart, every week: four fit Monday, Wednesday, Friday and Sunday,
# but then the next Monday can't hold one. More than this, and a full-body week becomes an upper/lower split.
MOST_FULL_BODY = 3


def week_split(split: StrengthSplit, count: int) -> StrengthSplit:
    """The split a week's strength takes: full body as set, unless the week asks for more full-body sessions than fit
    on days apart (`MOST_FULL_BODY`); then upper/lower, which may go on days running (MAZ-471)."""
    if split is StrengthSplit.FULL_BODY and count > MOST_FULL_BODY:
        return StrengthSplit.UPPER_LOWER
    return split


def strength_parts(split: StrengthSplit, count: int) -> list[str]:
    rotation = STRENGTH_ROTATION[week_split(split, count)]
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
        lighter = week.recovery or (week.phase is Phase.BUILD and week.hours + week.run_held >= settings.max_hours)
        return max(n - 1, 1) if lighter else n
    if week.phase is Phase.PEAK:
        return min(max(n - 1, 1), 2)
    return 1


def strength_minutes(settings: Settings, week: Week) -> int:
    """A strength session's length this week: the athlete's usual one (Settings), else 60 minutes in Prep and Base and
    45 in Build. Peak and Taper hold 30 at most either way, to keep the lighter load near the race."""
    own = settings.strength_minutes
    if week.phase in (Phase.PREP, Phase.BASE):
        return own or 60
    if week.phase is Phase.BUILD:
        return own or 45
    return min(own or 30, 30)


def race_pace(settings: Settings, day: date) -> RaceEffort:
    """`race_pace_effort` for a session on `day`: the weeks left are counted from that day."""
    return race_pace_effort(race_type(settings), settings, season(settings), day)
