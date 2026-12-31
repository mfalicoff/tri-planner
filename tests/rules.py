"""Checks every hard rule on a solved week. Shared by the tests."""

from dataclasses import replace
from datetime import timedelta

from tri_planner.core import breaks
from tri_planner.core.settings import DAY_NAMES, Facility, Settings, TimeRange, Window
from tri_planner.planning import running, tune_ups
from tri_planner.planning.daylight import dark
from tri_planner.planning.options import (
    COMMUTE_OVER,
    GRID,
    _grid_starts,
    commute_eligible,
    commute_slack,
    day_light,
    drop_cost,
    run_in_dark,
    trimmable,
)
from tri_planner.planning.plan import (
    BLOCK_WEEKS,
    RUN_RAMP_MIN_STEP,
    RUN_RAMP_PER_WEEK,
    season,
    sessions_for,
)
from tri_planner.planning.planner import WeekEdits, week_settings
from tri_planner.planning.races import BODY_WEIGHT, PRIORITY_POINTS, least_race_week_run, race_type, shortest
from tri_planner.planning.sessions import PLAN_SEP, Intensity, Phase, Session, Sport, Week, monday_of
from tri_planner.planning.venues import (
    at_home,
    brick_run_outdoors,
    indoor_place,
    placement_place,
    session_ranges,
    trip_minutes,
)
from tri_planner.planning.week_rules import across_plans, hard_effort
from tri_planner.planning.week_types import (
    COMMUTE,
    NIGHT_REST,
    DayBefore,
    FixedKind,
    Schedule,
    _uses,
    busy_spans,
    clock,
    minute_of,
)


def _merged_open(settings: Settings, day: int, sport: Sport, window: Window) -> list[TimeRange]:
    """When a gym with the equipment for it (bikes, or for a run, treadmills) or, for a run, an indoor track is open in
    the window: an indoor session there needs no home hours. A gym's equipment is never assumed."""
    gym = settings.gym_treadmills if sport is Sport.RUN else settings.gym_bikes
    places = ([Facility.GYM] if gym else []) + ([Facility.TRACK] if sport is Sport.RUN else [])
    return [r for place in places for r in settings.open_ranges(day, window.span, place)]


def assert_phase_rules(settings: Settings, weeks: list[Week]) -> None:
    """The season's phases (`plan.season`): Prep never comes back once Base or Build has started, and the Build
    before Peak stays within the race's longest, counting any Build the finished weeks did before it through a Base
    gap shorter than a block (a race change mid-Build). Finished weeks planned for another race keep their phases."""
    finished = {f.start for f in settings.finished_weeks}
    phases = [w.phase for w in weeks]
    started = next((i for i, p in enumerate(phases) if p is not Phase.PREP), len(phases))
    for w in weeks[started:]:
        assert w.phase is not Phase.PREP or w.start in finished, f"week {w.number} goes back to Prep"
    longest = race_type(settings).max_build_weeks
    i = len(weeks)
    while i and weeks[i - 1].phase is not Phase.BUILD:
        i -= 1
    build: list[Week] = []
    while i:
        run = []
        while i and weeks[i - 1].phase is Phase.BUILD:
            i -= 1
            run.append(weeks[i])
        build += run
        gap = 0
        while i and weeks[i - 1].phase is Phase.BASE:
            i -= 1
            gap += 1
        if not gap or gap >= BLOCK_WEEKS or not i or weeks[i - 1].phase is not Phase.BUILD:
            break
    planned = [w for w in build if w.start not in finished]
    if planned:
        done = len(build) - len(planned)
        assert len(build) <= max(longest, done), f"Build runs {len(build)} weeks, past the race's longest, {longest}"
    # The recovery weeks after the race a season follows: easy Prep weeks, no tests, at most the low end of the hours.
    for w in weeks:
        if w.after_race:
            assert w.phase is Phase.PREP and w.recovery and not w.test, f"week {w.number} after the race"
            assert w.hours <= settings.min_hours, f"week {w.number} after the race holds {w.hours} h"
    # A first week that starts too late in its week holds no tests.
    assert weeks[0].days >= 5 or not weeks[0].test, "three tests in a first week of a few days"


def assert_resumed_running(settings: Settings, weeks: list[Week]) -> None:
    """Running that fell behind (`Settings.run_resumes`) goes on from what was done: the first week holds no more than
    that, and each loading week after it at most the run ramp more, until running is back at the plan's own. A recovery,
    taper or race week holds no more than the loading week before it. The swim and the bike never get what it gives
    up: the week is that much shorter."""
    plain = {w.start: w for w in season(settings.model_copy(update={"run_resumes": [], "finished_weeks": []}))}
    for r in settings.run_resumes:
        if r.undone:
            continue
        cap = last = r.hours
        for w in (w for w in weeks if w.start >= r.start):
            if not w.run_held:
                if w.recovery or w.paused:
                    continue
                break
            assert w.run_hours is not None and w.run_hours <= cap + 0.01, f"week {w.number} runs past the ramp"
            # The week's runs themselves: the 5-minute rounding of its other sessions may add up to one step to them.
            runs = sum(s.minutes for s in sessions_for(settings, w) if s.sport is Sport.RUN and not s.test)
            assert runs <= round(cap * 60) + RUN_RAMP_MIN_STEP * 60, f"week {w.number} holds {runs} min of running"
            if not settings.finished_weeks and not w.paused and w.lighter is None and not w.race_week:
                assert abs(w.hours + w.run_held - plain[w.start].hours) < 0.02, f"week {w.number}"
            if w.recovery or w.race_week or w.phase is Phase.TAPER:
                least = least_race_week_run(settings.race_date.weekday()) / 60 if w.race_week else 0
                assert w.run_hours <= max(last, least) + 0.01, f"week {w.number} is an easier one, and runs more"
            else:
                last = w.run_hours
                cap = max(cap * (1 + RUN_RAMP_PER_WEEK), cap + RUN_RAMP_MIN_STEP)


def assert_priority(settings: Settings, weeks: list[Week]) -> None:
    """One sport's priority (`Settings.priorities`) only moves time between the sports: every week has the hours, the
    most running and the running held back it has without it, no week is longer, and only weeks in its range that aren't
    a taper, race or recovery-after-a-race week, one a B race makes lighter or the return from days off have another
    split. Running with priority stays within the run ramp from the loading week before."""
    finished = [f.model_copy(update={"priority": None, "priority_points": 0.0}) for f in settings.finished_weeks]
    plain = season(settings.model_copy(update={"priorities": [], "finished_weeks": finished}))
    race, ran = race_type(settings), None
    for w, p in zip(weeks, plain, strict=True):
        if w.priority is None:
            assert w == p, f"week {w.number} has no priority, and changed"
        else:
            same = replace(w, priority=None, priority_points=0.0)
            if w.paused:  # what days off leave depends on the sports' shares
                same = replace(same, hours=p.hours)
            assert same == p, f"week {w.number} has other hours or running to hold"
            if w.start not in {f.start for f in settings.finished_weeks}:
                planned = [replace(x, hours=x.sized or x.hours) for x in (w, p)]
                now, was = (sum(s.minutes for s in race.library(race, settings, x)) for x in planned)
                assert now <= was, f"week {w.number} is longer with priority"
            held = [x for x in settings.priorities if x.holds(w.start)]
            assert held and w.priority.value == held[0].sport, f"week {w.number} has priority"
            assert not (w.race_week or w.after_race or w.phase is Phase.TAPER), f"week {w.number} has priority"
            if w.start not in {f.start for f in settings.finished_weeks}:
                assert w.lighter is None, f"week {w.number} has priority around a B race"
            assert 0 < w.priority_points <= PRIORITY_POINTS
        run = w.hours * race.shares(settings, w.phase, w.priority, w.priority_points)[Sport.RUN]
        run = run if w.run_hours is None else min(run, w.run_hours)
        if w.priority is Sport.RUN:
            most = ran if w.recovery else max(ran * (1 + RUN_RAMP_PER_WEEK), ran + RUN_RAMP_MIN_STEP)
            assert run <= most + 0.02, f"week {w.number} runs past the ramp"
        if not (w.recovery or w.race_week or w.after_race or w.paused or w.phase is Phase.TAPER):
            ran = run


def assert_running_plan_rules(settings: Settings, weeks: list[Week]) -> None:
    """A running plan's weeks and the runs they hold (`running.season`, `running.sessions`;
    docs/training-science.md, "Running plans" and "Training curve"), whatever its training curve. Every figure is
    of the runs the runner is handed, not of the week's hours alone:

    - **A week is its runs.** The minutes of a week's runs are the week's hours, and no run is shorter than
      `running.SHORTEST_RUN`.
    - **The ramp.** The runs of a loading week come to at most `running.RAMP_MOST` more than those of the loading
      week before. No run is more than that longer than the longest run of the four weeks before it (a run test and
      the plan's own goal run aside; the shortest run there is stands for a shorter one).
    - **The long run.** A week marks one long run at most, the one the season sized (`Week.longest_run`), and no
      run of the week is longer than it.
    - **The taper.** A taper week and race week hold less than the last loading week (a time trial aside), and
      race week no more than the week before it.
    - **Lighter weeks.** Never rarer than every `running.LIGHTER_RAREST`-th week of Base and Build; the run-walk
      plans (start running, return to running), whose steps are a few minutes, have none.
    - **Hard and easy.** At most two hard runs a week, one with three runs a week or fewer, a test aside; none in a
      lighter week; and the hard sessions, warm-ups included, are at most `running.HARD_SESSIONS_MOST` of the
      week's running.
    - **Run tests** are `running.TEST_EVERY` weeks apart at least.
    - **The last day.** In the last week of a plan without a race, every session ends with the plan
      (`Session.until`).

    A week with days off ill or injured or a B race on the way counts as it would be without them (`Week.sized`,
    as `plan.sessions_for` builds it); a first week of fewer than seven days isn't a step of the ramp; finished
    weeks stand as they were; and days off may move a run test (`plan._tests_after_breaks`), so a plan with days off
    holds its hours at most and its tests where they went."""
    template = running.template_of(settings)
    asked = running.runs_a_week(settings.run_plan)
    finished = {f.start for f in settings.finished_weeks}
    days_off = bool(settings.breaks)
    made = {w.index: [s for s in sessions_for(settings, w) if s.sport is Sport.RUN] for w in weeks}
    hours = {w.index: round((w.sized or w.hours) * 60) for w in weeks}
    # A finished week stands for its hours, whatever runs it would hold now.
    minutes = {w.index: hours[w.index] if w.start in finished else sum(s.minutes for s in made[w.index]) for w in weeks}

    def goal_run(s: Session) -> bool:
        return s.test or s.name == running.FIRST_RUN

    load = None  # the last loading week's minutes
    before: Week | None = None
    in_a_row = 0
    tested = None
    for w in weeks:
        runs, total, number = made[w.index], minutes[w.index], f"week {w.number}"
        whole = w.days == 7 and running.last_weekday(settings, w) is None
        if w.start not in finished:
            assert total <= hours[w.index] + 1, f"{number} holds {total} min of running, its hours {hours[w.index]}"
            assert days_off or total >= hours[w.index] - 1, f"{number} holds {total} min, its hours {hours[w.index]}"
            assert all(s.minutes >= running.SHORTEST_RUN for s in runs), f"{number} has a run of a few minutes"
        long = [s for s in runs if s.long]
        assert len(long) <= 1, f"{number} has {len(long)} long runs"
        if long:
            assert long[0].minutes == w.longest_run or w.start in finished, f"{number}'s long run isn't the season's"
            longer = [s.name for s in runs if s.minutes > long[0].minutes]
            assert not longer, f"{number}: {longer} longer than the long run"
        recent = [x for x in weeks[max(w.index - 4, 0) : w.index] if x.start not in finished]
        if recent and before is not None and before.days == 7 and w.start not in finished and not w.race_week:
            longest = max([s.minutes for x in recent for s in made[x.index]] + [running.SHORTEST])
            for s in runs:
                jump = f"{number}'s {s.name} is {s.minutes} min, the longest run before it {longest}"
                assert goal_run(s) or s.minutes <= longest * (1 + running.RAMP_MOST) + 1, jump
        loading = not (w.recovery or w.phase is Phase.TAPER or w.race_week)
        if loading and whole:
            if load is not None and w.start not in finished:
                assert total <= load * (1 + running.RAMP_MOST) + 1, f"{number} runs {total} min after {load}"
            load = total
        elif not loading and load is not None and w.start not in finished and not w.recovery:
            rest = sum(s.minutes for s in runs if not goal_run(s))
            assert rest <= load, f"{number} (taper) runs {rest} min, the last loading week {load}"
            if w.race_week and before is not None and before.start not in finished:
                assert total <= minutes[before.index], f"race week runs {total} min, the week before it less"
        if template not in (running.START, running.RETURN):
            in_a_row = in_a_row + 1 if w.phase in (Phase.BASE, Phase.BUILD) and not w.recovery else 0
            assert in_a_row < running.LIGHTER_RAREST, f"no lighter week in the {in_a_row} weeks to {number}"
        hard = [s for s in runs if s.hard and not s.test]
        assert len(hard) <= (1 if asked <= 3 else 2), f"{number} has {len(hard)} hard runs"
        assert not (w.recovery and hard), f"{number} is a lighter week with a hard run"
        sessions = sum(s.minutes for s in runs if s.key and not s.long and not s.test)
        if not w.race_week and w.start not in finished:
            share = f"{number}: {sessions} min of hard sessions in {total} min of running"
            assert sessions <= total * running.HARD_SESSIONS_MOST + 1, share
        if w.test and not days_off:
            assert tested is None or w.index - tested >= running.TEST_EVERY, f"{number} tests again after {tested}"
            tested = w.index
        if (until := running.last_weekday(settings, w)) is not None:
            assert all(s.until == until for s in sessions_for(settings, w)), f"{number} goes on after the plan"
        before = w


def assert_season_start(week: Week, schedule: Schedule) -> None:
    """Nothing goes before the plan's start date: a first week that starts after its Monday leaves those days
    empty."""
    for p in schedule.placements:
        assert p.day >= week.first_day, f"{p.session.name} on day {p.day}, before the plan starts"


def assert_hard_rules(
    settings: Settings,
    schedule: Schedule,
    before: DayBefore | None = None,
    windows: list[list[Window]] | None = None,
    locked: set[str] = frozenset(),
    away: dict[int, frozenset[str]] | None = None,
    no_commute: set[int] = frozenset(),
    as_planned: set[str] = frozenset(),
    hours: dict[str, dict[int, list[TimeRange]]] | None = None,
) -> None:
    """``hours`` are the places' opening hours on single days of this week (`WeekEdits.hours`): every check that reads
    opening hours, the facility-hours one first, reads a day's own.

    ``windows`` are the week's windows (the usual routine when not given); sessions in ``locked`` were done where they
    happened, so the placement rules don't apply to them. ``away`` are the week's days away from home with what is
    there (`ScheduleRequest.away`); ``no_commute`` the days without a commute this week
    (`ScheduleRequest.commute_off`); ``as_planned`` the strength sessions the athlete kept as planned on a test's day
    (`ScheduleRequest.as_planned`)."""
    settings = week_settings(settings, WeekEdits(hours=hours or {}))
    windows = windows or settings.routine.week()
    gap = settings.changeover_minutes
    for p in schedule.placements:
        if p.session.id in locked:
            continue
        # A plan without a race ends on its last day: nothing of it goes after (`week_rules.plan_over`).
        assert p.session.until is None or p.day <= p.session.until, f"{p.session.name} is after its plan's last day"
        name = f"{p.session.name} on day {p.day}"
        if away and p.day in away:
            assert not p.legs, f"{name} is on the commute on a day away"
        if p.legs and not p.minutes:
            assert p.window == COMMUTE, f"{name} is wholly on the commute but names a window"
            continue
        window = next((w for w in windows[p.day] if w.name == p.window), None)
        assert window is not None, f"{name} is in {p.window}, which isn't a window that day"
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        # Inside its window.
        assert minute_of(window.start) <= start and end <= minute_of(window.end), f"{name} is outside {window.name}"
        # Pool, gym and track sessions fit inside the place's opening hours; indoors needs a trainer, treadmill,
        # gym or track.
        # On a day away, only what is there: no home pool, gym or trainer, and no commute.
        ranges = session_ranges(settings, away, p.session, p.day, window.span, p.indoor)
        assert ranges, f"{name} placed {'indoors' if p.indoor else 'outdoors'} where it can't happen"
        assert any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in ranges), (
            f"{name} ({p.start}–{p.end}) is not inside the opening hours"
        )
        if p.session.sport is Sport.STRENGTH or (p.session.sport is Sport.SWIM and not p.session.open_water):
            assert p.indoor
        # A brick is indoors only when both its parts are: its run off the bike on a treadmill (in the home training
        # hours), at an open gym or track, or on a treadmill where the athlete is away. Otherwise that run is
        # outdoors, and says so, so it meets the forecast and the dark.
        run_out = brick_run_outdoors(settings, away, p.session, p.day, start, p.minutes, p.indoor)
        assert p.run_outdoors == run_out, f"{name}: its run off the bike is {'out' if run_out else 'in'}doors"
        # The home trainer and treadmill only in the home training hours (an apartment's quiet hours), end included:
        # an indoor run or ride outside them is at a gym or track that is open.
        home = settings.home_on(p.day)
        if p.indoor and home is not None and at_home(settings, p.day, p.session.sport, True, (away or {}).get(p.day)):
            at_place = _merged_open(settings, p.day, p.session.sport, window)
            inside = any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in home + at_place)
            assert inside, f"{name} ({p.start}–{p.end}) is on home equipment outside the home training hours"
        # An indoor run or ride at the gym needs the gym's treadmills or bikes, ticked in Settings: never assumed.
        if p.indoor and not (away and p.day in away) and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            if indoor_place(settings, p) is Facility.GYM:
                kit = settings.gym_treadmills if p.session.sport is Sport.RUN else settings.gym_bikes
                assert kit, f"{name} is at a gym without {'treadmills' if p.session.sport is Sport.RUN else 'bikes'}"
        # Strength needs a gym, or is body weight when there is none.
        if p.session.sport is Sport.STRENGTH and not settings.has_gym and not (away and p.day in away):
            assert p.session.name.startswith(BODY_WEIGHT), f"{name} needs a gym, and there is none"
    # Running limited after an injury: easy run-walk only, no test, no brick, a rest day between runs, none longer
    # than this week's longest run.
    if settings.run_limit is not None:
        cap = settings.run_limit.longest(schedule.week_start)
        runs = [p for p in schedule.placements if Sport.RUN in _uses(p.session) and p.session.id not in locked]
        for p in runs:
            name = f"{p.session.name} on day {p.day}"
            assert p.session.sport is Sport.RUN, f"{name}: a brick while running is limited"
            assert not p.session.test and p.session.intensity is Intensity.EASY, f"{name}: not easy while limited"
            assert p.total_minutes <= cap, f"{name} ({p.total_minutes} min) is over the longest run ({cap} min)"
            next_to = [q for q in schedule.placements if Sport.RUN in _uses(q.session) and abs(q.day - p.day) == 1]
            assert not next_to, f"{name} and a run on the day before or after while running is limited"
    # Days off ill or injured: nothing in a sport that is off, and only easy sessions, none long, on the easy days of
    # the return. No other activity counts as a sport that is off.
    off, gentle = breaks.sports_off(settings, schedule.week_start), breaks.sports_easy(settings, schedule.week_start)
    for p in schedule.placements:
        if p.session.id in locked:
            continue
        name = f"{p.session.name} on day {p.day}"
        assert not {s.value for s in _uses(p.session)} & off.get(p.day, frozenset()), f"{name}, a day off"
        if p.session.endurance and {s.value for s in _uses(p.session)} & gentle.get(p.day, frozenset()):
            easy = p.session.intensity is Intensity.EASY and not p.session.long
            assert easy, f"{name}, an easy day of the return"
    for f in schedule.fixed:
        if f.kind is FixedKind.ACTIVITY and f.sport:
            assert f.sport not in off.get(f.day, frozenset()), f"{f.label} on day {f.day}, a day off"
    # No session overlaps anything else that day, and each is at least the changeover away from the next thing.
    for day in range(7):
        sessions = [
            (minute_of(t.start), minute_of(t.start) + t.minutes, f"{p.session.name} ({t.where})", p.session.id)
            for p in schedule.placements
            if p.day == day
            for t in p.parts
        ]
        events = [
            (minute_of(f.start), minute_of(f.start) + max(f.minutes, 1), f.label, None)
            for f in schedule.fixed
            if f.day == day
        ]
        for a0, a1, a, aid in sessions:
            if aid in locked:
                continue
            for b0, b1, b, bid in sessions + events:
                if b == a or bid in locked:
                    continue
                assert b0 >= a1 + gap or a0 >= b1 + gap, f"{a} and {b} on day {day} are closer than the changeover"
    # Something that ran past midnight keeps the next morning: nothing starts before its real end plus a night's rest
    # after an other activity, or the changeover after blocked time; Monday after the week before's Sunday too.
    first_free = {0: before.busy_until} if before is not None and before.busy_until else {}
    for f in schedule.fixed:
        over = minute_of(f.start) + f.minutes - 24 * 60
        if over > 0 and f.day < 6:
            rest = max(NIGHT_REST, gap) if f.kind is FixedKind.ACTIVITY else gap
            first_free[f.day + 1] = max(first_free.get(f.day + 1, 0), over + rest)
    for p in schedule.placements:
        if p.day in first_free and p.session.id not in locked:
            for t in p.parts:
                assert minute_of(t.start) >= first_free[p.day], (
                    f"{p.session.name} on day {p.day} starts at {t.start}, "
                    "before the rest after something past midnight"
                )
    race = min((f.day for f in schedule.fixed if f.kind is FixedKind.RACE), default=7)
    for p in schedule.placements:
        assert p.day < race or p.session.id in locked, f"{p.session.name} on or after race day"

    for day in range(7):
        todays = [p.session for p in schedule.placements if p.day == day]
        fixed = [f for f in schedule.fixed if f.day == day and f.counts_as_session]
        for sport in (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH):
            uses = [
                s for s in todays if s.sport is sport or (s.sport is Sport.BRICK and sport in (Sport.BIKE, Sport.RUN))
            ]
            assert len(uses) <= 1, f"{sport} twice on day {day}"
            # An other activity that counts as this sport (a club ride, a swim squad) is that day's session of it.
            if any(f.kind is FixedKind.ACTIVITY and f.sport == sport.value for f in fixed):
                open_uses = [s for s in uses if s.id not in locked]
                assert not open_uses, f"{sport} on day {day}, which already has an activity that counts as {sport}"
        assert sum(s.endurance and s.hard for s in todays) <= 1, f"two hard sessions on day {day}"
        assert sum(s.long for s in todays) <= 1, f"two long sessions on day {day}"
        if any(f.long for f in fixed):
            assert not [s for s in todays if s.long and s.id not in locked], (
                f"a long session on day {day}, whose activity is already the long session"
            )
        # What is done can go over a cap lowered since; then the day takes nothing more.
        done = sum(1 for s in todays if s.id in locked)
        assert len(todays) + len(fixed) <= max(settings.max_sessions_per_day, len(fixed) + done), (
            f"{len(todays) + len(fixed)} things on day {day}"
        )

    # Strength on two days running works different muscles (upper body one day, the legs the other): no muscle group
    # two days running, nor on Monday after Sunday's strength worked it.
    lifts = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH]
    for a in lifts:
        for b in lifts:
            if b.day == a.day + 1 and not (a.session.id in locked and b.session.id in locked):
                same = a.session.muscles & b.session.muscles
                assert not same, f"strength on days {a.day} and {b.day} works {sorted(same)} both days"
    if before is not None and before.strength:
        for p in lifts:
            if p.day == 0 and p.session.id not in locked:
                assert not p.session.muscles & before.muscles, "strength on Monday works muscles Sunday's did"
    # Leg strength or a leg-loading activity before a long session or a bike or run test, the same day or the day
    # before, is tired legs (MAZ-474): a soft cost the athlete decides, checked by `assert_asks_the_athlete`.
    # The race rehearsal brick goes on fresh legs: no hard session and no long one the day before it.
    rehearsal_days = {p.day for p in schedule.placements if p.session.rehearsal and p.session.id not in locked}
    for p in schedule.placements:
        if p.day + 1 in rehearsal_days and p.session.id not in locked:
            assert not (p.session.long or (p.session.endurance and p.session.hard)), (
                f"{p.session.name} on day {p.day}, the day before the race rehearsal brick"
            )
    if before is not None and (before.hard or before.long):
        assert 0 not in rehearsal_days, "race rehearsal brick on Monday after a hard or long Sunday"
    # A threshold test never comes after a long session the same day, nor a swim test after leg strength (leg strength
    # before a bike or run test is tired legs, soft).
    for p in schedule.placements:
        if not p.session.test or p.session.id in locked:
            continue
        for q in schedule.placements:
            legs = q.session.sport is Sport.STRENGTH and q.session.legs
            tires = q.session.long or (legs and p.session.sport is Sport.SWIM)
            if q.day == p.day and q is not p and tires and q.session.id not in locked:
                assert minute_of(q.start) > minute_of(p.start), (
                    f"{p.session.name} on day {p.day} comes after {q.session.name}"
                )
        # On a test's day, no strength that loads the test's muscles: the legs for a bike or run test, the arms,
        # shoulders and back for a swim test. A version switched for a test goes on a test's day or the day before.
        for q in schedule.placements:
            if q.day != p.day or q.session.sport is not Sport.STRENGTH or q.session.id in locked | as_planned:
                continue
            legs = p.session.sport in (Sport.BIKE, Sport.RUN) and q.session.legs
            arms = p.session.sport is Sport.SWIM and q.session.upper
            assert not (legs or arms), f"{q.session.name} on day {p.day}, the day of the {p.session.sport} test"
    # The long run is the week's longest run: no other run is placed longer, a shortened long run included.
    runs = [p for p in schedule.placements if p.session.sport is Sport.RUN]
    for long in (p for p in runs if p.session.long):
        for q in runs:
            if q is long or {q.session.id, long.session.id} <= locked:
                continue
            assert q.total_minutes <= long.total_minutes, (
                f"{q.session.name} ({q.total_minutes} min) is longer than the long run ({long.total_minutes} min)"
            )
    tests = {p.day for p in schedule.placements if p.session.test}
    for q in schedule.placements:
        # A switched version done or started before the week changed stays where it was.
        if q.session.switched_from and q.session.id not in locked:
            assert {q.day, q.day + 1} & tests, f"{q.session.name} on day {q.day}, with no test that day or the next"
    assert_commute_rules(settings, schedule, locked, no_commute)
    assert_hard_activity_days(schedule, locked)
    assert_tune_up_rules(settings, schedule, locked)
    assert_daylight_rules(settings, schedule, windows, locked, away)
    assert_travel_rules(settings, schedule, windows, locked, away)
    assert_quarter_hours(settings, schedule, windows, locked, away, before)


def assert_open_water_rules(
    settings: Settings, week: Week, schedule: Schedule, shut: dict | None = None, away: set[int] = frozenset()
) -> None:
    """Open-water swims (`open_water.py`): only with hours for it and a town, for a race with a swim, in Build and Peak,
    at most one a week and never a test, hard or key; in the place's hours and season, between sunrise and sunset,
    never in an hour the forecast shuts (``shut``, `open_water.shut_hours`) nor on a day ``away``. The version is always
    in open water: a swim in the pool is the pool session."""
    wet = [p for p in schedule.placements if p.session.open_water]
    if not wet:
        return
    assert settings.has_open_water and settings.location is not None
    assert any(leg.sport is Sport.SWIM for leg in race_type(settings).legs)
    assert week.phase in (Phase.BUILD, Phase.PEAK) and not week.paused
    assert len(wet) == 1, "two open-water swims in a week"
    for p in wet:
        assert not p.indoor and not p.session.test and not p.session.hard and not p.session.key
        assert p.day not in away, "open water on a day away"
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        first, last = settings.open_water_months
        month = (week.start + timedelta(days=p.day)).month
        assert (first <= month <= last) if first <= last else (month >= first or month <= last), "out of season"
        assert not dark(day_light(settings, week.start, p.day), start, end), "open water in the dark"
        hours = settings.facilities[Facility.OPEN_WATER].on(p.day)
        assert any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in hours), "outside its hours"
        bad = [h for h in range(start // 60, (end - 1) // 60 + 1) if (p.day, h) in (shut or {})]
        assert not bad, f"open water in hours the forecast shuts: {bad}"


def assert_quarter_hours(
    settings: Settings,
    schedule: Schedule,
    windows: list[list[Window]] | None = None,
    locked: set[str] = frozenset(),
    away: dict[int, frozenset[str]] | None = None,
    before: DayBefore | None = None,
    chosen: set[str] = frozenset(),
) -> None:
    """The planner's starts are on the quarter hour (`options.GRID`). The exceptions are starts something fixed
    decides, and only when the quarter hour after it leaves no room: a window or the session's place opening, and the
    end of an other activity or blocked time with the changeover (and the trip to the place). Commute legs are at
    the leave times; ``chosen`` sessions are where the athlete put them (`ScheduleRequest.kept` or ``pinned``)."""
    windows = windows or settings.routine.week()
    busy = busy_spans(schedule.fixed, settings.changeover_minutes, before)
    for p in schedule.placements:
        if p.session.id in locked or p.session.id in chosen or not p.minutes:
            continue
        start = minute_of(p.start)
        if start % GRID == 0:
            continue
        window = next(w for w in windows[p.day] if w.name == p.window)
        ranges = session_ranges(settings, away, p.session, p.day, window.span, bool(p.indoor))
        fixed = busy.get(p.day, [])
        allowed = set(_grid_starts(ranges, p.minutes, fixed, trip_minutes(settings)))
        assert start in allowed, (
            f"{p.session.name} on {DAY_NAMES[p.day]} starts at {p.start:%H:%M}, off the quarter hour with room on it"
        )


def assert_travel_rules(
    settings: Settings,
    schedule: Schedule,
    windows: list[list[Window]] | None = None,
    locked: set[str] = frozenset(),
    away: dict[int, frozenset[str]] | None = None,
) -> None:
    """Travel to the pool, gym or track (`Settings.travel_minutes`). A session at a place starts at least the trip
    there after its window opens and ends at least the trip home before it closes; two sessions one after the other
    in a window, in different buildings, sit at least both trips (via home) and the changeover apart; and no trip
    runs into an other activity or blocked time. Days away keep their own places."""
    if not settings.travels:
        return
    windows = windows or settings.routine.week()
    gap = settings.changeover_minutes
    placed = [
        p for p in schedule.placements if p.minutes and p.session.id not in locked and not (away and p.day in away)
    ]
    for p in placed:
        trip = settings.travel_to(placement_place(settings, p))
        if not trip:
            continue
        name = f"{p.session.name} on day {p.day}"
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        window = next(w for w in windows[p.day] if w.name == p.window)
        assert start - trip >= minute_of(window.start), f"{name} starts before the trip there fits in {window.name}"
        assert end + trip <= minute_of(window.end), f"{name} ends too late to get home within {window.name}"
        for f in schedule.fixed:
            if f.day != p.day:
                continue
            a, b = minute_of(f.start), minute_of(f.start) + max(f.minutes, 1)
            assert b + gap <= start - trip or a >= end + gap + trip, f"{name}: the trip runs into {f.label}"
    for day in range(7):
        for w in windows[day]:
            here = sorted((p for p in placed if p.day == day and p.window == w.name), key=lambda p: p.start)
            for before, after in zip(here, here[1:], strict=False):
                a, b = placement_place(settings, before), placement_place(settings, after)
                if settings.building(a) == settings.building(b):
                    continue
                need = gap + settings.travel_to(a) + settings.travel_to(b)
                apart = minute_of(after.start) - minute_of(before.start) - before.minutes
                assert apart >= need, (
                    f"{before.session.name} and {after.session.name} on day {day} are {apart} min apart, not {need}"
                )


def _free(schedule: Schedule, p, start: int, end: int, gap: int) -> bool:
    """Whether ``start``–``end`` on ``p``'s day is clear of everything else that day, the changeover included."""
    others = [
        (minute_of(t.start), minute_of(t.start) + t.minutes)
        for q in schedule.placements
        if q.day == p.day and q is not p
        for t in q.parts
    ]
    others += [(minute_of(f.start), minute_of(f.start) + max(f.minutes, 1)) for f in schedule.fixed if f.day == p.day]
    return all(b0 >= end + gap or start >= b1 + gap for b0, b1 in others)


def assert_daylight_rules(
    settings: Settings,
    schedule: Schedule,
    windows: list[list[Window]] | None = None,
    locked: set[str] = frozenset(),
    away: dict[int, frozenset[str]] | None = None,
) -> None:
    """Running in the dark (`workouts.fast_running`, `Settings.easy_runs_after_dark`; days away keep their own
    daylight and aren't checked). Fast running is outdoors in the dark only as a last resort: no start in its own
    window was free in daylight or indoors (a treadmill in the home training hours, an open gym or track), and
    Trade-offs says so. An easy run in the dark is flagged under Trade-offs with the setting off, as before, and not
    with it on."""
    if settings.location is None:
        return
    windows = windows or settings.routine.week()
    gap = settings.changeover_minutes
    for p in schedule.placements:
        if p.session.id in locked or (away and p.day in away) or not p.minutes:
            continue
        if p.session.sport not in (Sport.RUN, Sport.BRICK):
            continue
        light = day_light(settings, schedule.week_start, p.day)
        name = f"{p.session.name} on {DAY_NAMES[p.day]}"
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        if run_in_dark(settings, p, light):
            assert any(n.startswith(name) and "no daylight or treadmill time" in n for n in schedule.tradeoffs), (
                f"{name}: fast running outdoors in the dark, unsaid"
            )
            window = next(w for w in windows[p.day] if w.name == p.window)
            for indoor in (False, True):
                for r in session_ranges(settings, away, p.session, p.day, window.span, indoor):
                    for st in _grid_starts([r], p.minutes):
                        run_out = brick_run_outdoors(settings, away, p.session, p.day, st, p.minutes, indoor)
                        moved = replace(p, start=clock(st), indoor=indoor, run_outdoors=run_out)
                        if not run_in_dark(settings, moved, light) and _free(schedule, p, st, st + p.minutes, gap):
                            raise AssertionError(f"{name}: fast running in the dark with {clock(st)} free")
        elif p.session.sport is Sport.RUN and not p.indoor and dark(light, start, end):
            flagged = any(
                n.startswith(f"{name} is outdoors {words}")
                for n in schedule.tradeoffs
                for words in ("after dark", "before sunrise", "in the dark")
            )
            if settings.easy_runs_after_dark:
                assert not flagged, f"{name}: an easy run in the dark, which the athlete allowed, is flagged"
            else:
                assert flagged, f"{name}: an easy run outdoors in the dark, unsaid"


def assert_hard_activity_days(schedule: Schedule, locked: set[str] = frozenset()) -> None:
    """A hard session or the race rehearsal on the day of a hard other activity (`Penalties.hard_on_activity_day`, a
    strong soft rule) only when no other day had room, and Trade-offs says so."""
    for p in schedule.placements:
        if p.session.id in locked or not hard_effort(p.session):
            continue
        game = next((f for f in schedule.fixed if f.day == p.day and f.hard_activity), None)
        if game is not None:
            said = f"{p.session.name} on {DAY_NAMES[p.day]} shares the day with {game.label}"
            assert any(t.startswith(said) for t in schedule.tradeoffs), f"{said}, and Trade-offs doesn't say why"


def assert_tune_up_rules(settings: Settings, schedule: Schedule, locked: set[str] = frozenset()) -> None:
    """Races on the way to the main one (`Settings.tune_ups`, docs/training-science.md, "Races on the way"). Each one
    the plan counts is in its week, never as the main race. A B race's day holds nothing else, and the lighter days
    around it only easy sessions of up to an hour and no leg strength. No other session of a race's sports goes on
    its day."""
    here = [r for r in tune_ups.planned(settings) if monday_of(r.day) == schedule.week_start]
    events = {f.activity: f for f in schedule.fixed if f.race}
    assert set(events) == {r.id for r in here}
    placed = [p for p in schedule.placements if p.session.id not in locked]
    for race in here:
        event = events[race.id]
        assert event.day == race.day.weekday() and event.kind is FixedKind.ACTIVITY and event.race == race.priority
        for p in (p for p in placed if p.day == event.day):
            assert race.priority == "C", f"{p.session.name} is on {race.name}'s day, a B race's"
            sports = {"bike", "run"} if p.session.sport is Sport.BRICK else {p.session.sport.value}
            assert not sports & set(event.by_sport), f"{p.session.name} doubles a sport of {race.name}"
    for race in tune_ups.planned(settings):
        if race.priority != "B" or schedule.week_start >= monday_of(settings.race_date):
            continue
        before, after = tune_ups.around(settings, race)
        assert before >= 2 and after >= 2
        for p in placed:
            gap = (schedule.week_start + timedelta(days=p.day) - race.day).days
            if gap and -before <= gap <= after:
                name = (
                    f"{p.session.name} on day {p.day}, {abs(gap)} days {'before' if gap < 0 else 'after'} {race.name}"
                )
                if p.session.sport is Sport.STRENGTH:
                    assert not p.session.legs, f"{name} works the legs"
                else:
                    assert p.session.intensity is Intensity.EASY and not p.session.long and not p.session.test, name
                    assert p.total_minutes <= 60, f"{name} takes {p.total_minutes} min"


def assert_commute_rules(
    settings: Settings, schedule: Schedule, locked: set[str] = frozenset(), no_commute: set[int] = frozenset()
) -> None:
    """Sessions on the commute: only easy runs and rides, on the commute's days (rides too in winter: the commute is
    the athlete's own transport), on legs of the commute's fixed length and times, with the legs the athlete allows
    (both when the trip home is always active, the leg home only without a shower), and the legs plus the rest in a
    window adding up to the session, or the legs alone within `commute_slack` under it or at most double it
    (`COMMUTE_OVER`)."""
    commute = settings.commute
    on_commute = [p for p in schedule.placements if p.legs and p.session.id not in locked]
    if commute is None:
        assert not on_commute, "a session on the commute without a commute"
        return
    for p in on_commute:
        name = f"{p.session.name} on day {p.day}"
        assert commute_eligible(p.session), f"{name} is on the commute but isn't an easy run or ride"
        assert p.day in commute.days, f"{name} is on the commute on a day it isn't possible"
        # Not on a day without a commute this week: skipped, away, or with every usual window changed.
        assert p.day not in no_commute, f"{name} is on the commute on a day without one this week"
        directions = tuple(leg.direction for leg in p.legs)
        assert directions in commute.leg_sets(), f"{name} has legs {directions}, which the commute doesn't allow"
        for leg in p.legs:
            assert leg.start == commute.leaves(leg.direction), f"{name}: a leg at {leg.start}, not its own time"
            assert leg.minutes == commute.minutes(p.session.sport.value), f"{name}: a leg isn't the route's time"
        legs = sum(leg.minutes for leg in p.legs)
        if p.minutes:
            assert p.minutes >= commute.min_remainder, f"{name}: the rest in a window is too short"
            assert legs + p.minutes == p.session.minutes, f"{name}: legs and the rest don't add up to the session"
        else:
            # Legs alone carry a session only when they come close under its length, or at most double it.
            slack = commute_slack(p.session)
            assert p.session.minutes - slack <= legs <= COMMUTE_OVER * p.session.minutes, (
                f"{name}: {legs} min of legs for {p.session.minutes}"
            )
    # A session trimmed for legs over another is still worth doing.
    unlocked = [p for p in schedule.placements if p.session.id not in locked]
    for p in unlocked:
        if p.trimmed:
            name = f"{p.session.name} on day {p.day}"
            assert trimmable(p.session) and not p.legs, f"{name} is trimmed but isn't an easy run or ride in a window"
            assert p.minutes == p.session.minutes - p.trimmed >= shortest(p.session), f"{name}: trimmed too short"
    for sport in (Sport.RUN, Sport.BIKE):
        # Minutes taken off other sessions only ever make up for legs over a session.
        over = sum(max(p.total_minutes - p.session.minutes, 0) for p in on_commute if p.session.sport is sport)
        given = sum(p.trimmed for p in unlocked if p.session.sport is sport)
        assert given <= over, f"{given} min taken off the {sport.value} sessions for {over} min of legs over"
    days = {p.day for p in schedule.placements if p.legs}
    done = {p.day for p in schedule.placements if p.legs and p.session.id in locked}
    assert len(days) <= max(commute.max_days, len(done)), "more commute days than the most a week"


def assert_retry_rules(
    schedule: Schedule, retried: set[str], recover_days: set[int] = frozenset(), first_open: int = 0
) -> None:
    """A missed hard session made up, or a test postponed for low readiness (``retried``), on an open day is neither on
    a day that holds a long session nor on a red readiness day or the day after one (``recover_days``)."""
    for p in schedule.placements:
        if p.session.id not in retried or not (p.session.endurance and p.session.hard) or p.day < first_open:
            continue
        name = f"{p.session.name} made up on day {p.day}"
        assert p.day not in recover_days, f"{name}, a red readiness day or the day after"
        assert not any(q.day == p.day and q.session.long for q in schedule.placements if q is not p), (
            f"{name}, the long-session day"
        )


def assert_replan_rules(
    schedule: Schedule, before: Schedule, first_open: int, opens: int = 0, red_days: set[int] = frozenset()
) -> None:
    """A re-solve puts nothing in the part of today that is over (before minute ``opens`` on ``first_open``), and
    adds nothing to a red readiness day (``red_days``): what was already there stays, at its own time if it had
    started. ``before`` is the solve it re-planned."""
    from tri_planner.planning.planner import first_minute

    was = {p.session.id: p for p in before.placements}
    for p in schedule.placements:
        last = was.get(p.session.id)
        same = last is not None and (last.day, last.window, last.start, last.legs) == (p.day, p.window, p.start, p.legs)
        if p.day == first_open and not same:
            assert first_minute(p) >= opens, f"{p.session.name} placed on day {p.day} before now"
        if p.day in red_days:
            assert last is not None and last.day == p.day, f"{p.session.name} added to red day {p.day}"


def assert_weather_replan_rules(schedule: Schedule, before: Schedule, forced: set[str], recover: set[int]) -> None:
    """The evening re-plan (``before`` to ``schedule``) moves only the sessions the forecast forced: every other one
    stays where it was, and one dropped stays dropped. Each session that moved says so ("Changes the app made"),
    and no hard session moves onto a day in ``recover`` (red readiness and the day after it)."""
    was = {p.session.id: p for p in before.placements}
    for p in schedule.placements:
        last = was.get(p.session.id)
        assert last is not None, f"{p.session.name} was added by the evening re-plan"
        same = (last.day, last.window, last.start, last.indoor, last.legs) == (
            p.day,
            p.window,
            p.start,
            p.indoor,
            p.legs,
        )
        if same:
            continue
        assert p.session.id in forced, f"{p.session.name} moved though the forecast didn't force it"
        assert p.weather_change, f"{p.session.name} moved with no row in Changes the app made"
        # The row says what happened: never "indoors" for a session outdoors, nor for a brick whose run is outdoors
        # without saying the run still is.
        if "indoors" in p.weather_change:
            assert p.indoor, f"{p.session.name} is outdoors, but its row says {p.weather_change!r}"
            if p.run_outdoors:
                assert "run off the bike still outdoors" in p.weather_change, p.weather_change
        if p.day != last.day and p.session.endurance and p.session.hard:
            assert p.day not in recover, f"{p.session.name} moved onto day {p.day}, after red readiness"


def assert_plan_rules(settings: Settings, schedule: Schedule, plans: set[str], locked: set[str] = frozenset()) -> None:
    """The rules between plans in a week solved over several (`several_plans`, docs/training-science.md, "Several
    plans"); ``plans`` are the ids of the plans other than the week's own, and ``schedule`` comes from the solve
    (`Schedule.solved`).

    - Every session is the week's own plan's (no plan in its id; the primary plan's, unless the week was first
      solved while another plan was, `Schedule.plan`) or one of the other plans', its id under the plan's;
      strength is in the week once, with the week's own plan.
    - Hard days and long sessions count every plan: a day holds one hard session and one long session, whichever
      plans they come from.
    - Key sessions before the others, and within each the primary plan first: leaving out a primary plan's key
      session costs more than a secondary plan's key session, that more than a primary plan's other session, and
      that more than a secondary plan's other session; each more than all those below it together.
    - Legs are shared: a hard ride, run or brick of one plan earlier the same day or the day before a key one of
      another is tired legs, priced as the solver's cost of that day (the athlete's call, `assert_asks_the_athlete`).
    """
    from tri_planner.planning.planner_details import Explainer

    sessions = [p.session for p in schedule.placements] + schedule.dropped
    for s in sessions:
        assert s.plan in plans | {""}, f"{s.name} ({s.id}) is of no plan of the week"
        assert s.id.startswith(f"{s.plan}{PLAN_SEP}") == bool(s.plan), f"{s.id} doesn't carry its plan's id"
        assert not (s.plan and s.sport is Sport.STRENGTH), f"{s.name} ({s.id}): strength from a secondary plan"
    for day in range(7):
        todays = [p.session for p in schedule.placements if p.day == day]
        hard = [s for s in todays if s.endurance and s.hard]
        assert len(hard) <= 1, f"two hard sessions on day {day}: {[s.id for s in hard]}"
        long = [s for s in todays if s.long]
        assert len(long) <= 1, f"two long sessions on day {day}: {[s.id for s in long]}"
    assert schedule.solved is not None, "a week of several plans is checked from its solve"
    req = schedule.solved[0]

    def rank(s) -> int:
        return 2 * s.key + (s.plan == req.primary or s.sport is Sport.STRENGTH)

    ranked = [s for s in req.sessions if s.id not in req.pinned]
    for s in ranked:
        below = sum(drop_cost(req, o) for o in ranked if rank(o) < rank(s))
        assert drop_cost(req, s) > below, f"{s.name} ({s.id}) costs less to drop than the sessions that go before it"
    ex = Explainer.for_schedule(settings, req, schedule)
    assert ex.cost == schedule.cost, "Planner details' total is not the solver's cost"
    tired = {t.day for t in ex.base.terms if t.rule == "tired_legs"}
    for p in schedule.placements:
        for q in schedule.placements:
            if not across_plans(q.session, p.session) or {p.session.id, q.session.id} <= locked:
                continue
            earlier = q.day == p.day and q.minutes and p.minutes and minute_of(q.start) < minute_of(p.start)
            if q.day == p.day - 1 or earlier:
                assert p.day in tired, (
                    f"{q.session.name} ({q.session.id}) before {p.session.name} ({p.session.id}) on day {p.day} "
                    "costs no tired legs"
                )


def assert_asks_the_athlete(
    settings: Settings, req, schedule: Schedule, accepted: dict[str, set[str]] | None = None
) -> None:
    """Your call (docs/training-science.md): no session is dropped while a place exists for it, and every cost of a
    rule set to ask is a decision for the athlete.

    A dropped session has no place the hard rules allow with the rest of the week where it is (the planner drops one
    only when nothing else fits: a place it could take would cost less than dropping it), and it is a decision unless
    the athlete skipped it. Each cost the week carries under a rule set to ask concerns a session with a decision,
    unless every open session it concerns was answered for that rule (``accepted``, `WeekEdits.accepted`), or it is
    a move indoors (asked only when the forecast or the dark doesn't force it, which the explainer checks)."""
    from tri_planner.planning.planner_details import Explainer

    ex = Explainer.for_schedule(settings, req, schedule)
    asked = {d["session"] for d in schedule.decisions}
    sessions = {s.id for s in req.sessions}
    for s in schedule.dropped:
        if s.id not in sessions:
            continue
        free = [a for a in ex.alternatives(s.id) if a.allowed]
        assert not free, f"{s.name} dropped though {DAY_NAMES[free[0].day]} {free[0].window} is allowed"
        assert s.id in asked, f"{s.name} dropped without asking"
    first, opens = req.first_open_day, req.opens
    open_ids = {
        p.session.id
        for p in schedule.placements
        if p.session.id not in req.locked
        and p.session.id in ex.at
        and (p.day > first or (p.day == first and minute_of(p.start) >= opens))
    }
    for t in ex.base.terms:
        if t.rule == "drop" or t.cost <= 0 or not settings.ask.asks(t.rule):
            continue
        concerned = [sid for sid in t.sessions if sid in open_ids]
        if not concerned or t.rule in ("indoor", "long_run_indoor"):
            continue
        assert any(sid in asked for sid in concerned) or all(
            settings.ask.rule_of(t.rule) in (accepted or {}).get(sid, set()) for sid in concerned
        ), f"{t.rule} ({t.words}) asks nobody"
