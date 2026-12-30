"""Keeps stored weeks solved: after an edit, after a settings change, or on first view.

Weeks that are over and were never planned (a start date in the past, to join a plan midway)
stay unsolved: they show as past. Stored weeks for Mondays no longer in the plan, after the
start or race date moved, are left alone and ignored.

- **A settings save** re-plans only the weeks it can change, the next two at once and the rest in the background
  (`after_settings_change`, `SHOWN_ONLY`), and is undone whole if a week fails to solve (`save_and_replan`).
- **The evening re-plan** moves only what the forecast forces (`weather_replan`, `forced_by_weather`): a session the
  athlete placed goes indoors at its day and time, and one put back with Undo stays (`Keep.weather_ok`). Its rows say
  what happened (`conditions.describe_move`).
- **The rules that change the plan** run after each sync (`adapt`), and their changes are undone here (`undo`).
- **Your call**: the answers (`choose`, `accept_all`, `undo_choice`) and letting the planner rearrange a week
  (`rearrange`).
- **Days off ill or injured** (`start_break`, `end_break`, `undo_break`, `extend_break`; the rules are `breaks.py`'s).
- **A race after the one that is over** starts a new season and keeps the finished one (`next_season`, `season_with`).
- **Reset this week** (`reset_week`, over `WeekEdits.reset`): everything the athlete changed that is still ahead comes
  off and the week is planned `afresh`, with Undo.
- **An import that changes the leg sets done** re-plans the weeks it matters to (`replan_leg_sets`).
- **A session the athlete adds on top of the plan** (`add_session`, `remove_added`; `planning/added.py`) re-plans
  nothing: it goes into the stored week as something already in the day.
- **Every active plan** (`planning/plans.py`): a week is solved once over the plans that have a week then
  (`week_plans`, `plan`), with the load of the days before it for their shared budget (`load.recent_load`); the weeks
  to keep solved are every active plan's (`all_weeks`, `week_at`). A week no plan trains in is not solved, whatever
  is edited in it: a plan that stopped never comes back through its weeks. One plan is solved exactly as before
  there were several. Starting, pausing, resuming and ending a plan and changing which comes first are
  `plan_changes.py`'s, which re-plans through `change_plans` here: all of it or nothing. A settings save puts the
  plans back with the settings when it fails, and is refused when it would leave a plan without room in the
  athlete's hours (`settings_refusal`); a change nobody asked for that would is left out (`fits`).
- **A week planned at the solver's time limit** (`Schedule.optimal` False) is stored like any other and logged
  (`solve_week`); Planner details says so.
- **What the Season page counts**: the hours by sport, planned and done (`planned_by_sport`, `done_by_sport_by_week`),
  and the athlete's recent training a plan starts from (`recent_volume`).
- **A sport falling behind its plan** (`sports_behind`): the finished weeks that can be judged (`sport_weeks`), read by
  `training/sport_progress.py`.
- **Running that fell behind** goes on from what was done (`resume_running`, `Settings.run_resumes`): next week and the
  weeks after it hold less running, and give up the rest, until the ramp has caught up. Its row has Undo
  (`undo_run_resume`).
- **One sport's priority for a few weeks** (`set_priority`, `Settings.priorities`): the split of those weeks only.
  It ends by itself, or early (`end_priority`).
"""

from __future__ import annotations

import itertools
import json
import logging
import threading
import weakref
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, tzinfo

from ..core import breaks
from ..core.settings import (
    PRIORITY_WEEKS_MOST,
    ActivityIntensity,
    BreakKind,
    PostRace,
    RunResume,
    Settings,
    SportPriority,
    StartingVolume,
    TrainingBreak,
    parse_clock,
)
from ..core.wording import format_clock
from ..planning import plans, running
from ..planning.activity import Activity, counts_as_training, is_multisport, local_day, log_activity, log_day
from ..planning.added import Added
from ..planning.added import event as added_event
from ..planning.added import placements as added_placements
from ..planning.catalogue import OPEN_WEEKS
from ..planning.conditions import describe_move, hour_weather, penalties, reasons, span_weather
from ..planning.decisions import Decision, from_dict, open_decisions
from ..planning.open_water import shut_hours, shut_reason
from ..planning.plan import is_past, keep_finished_weeks, recovery_weeks_after, season, sessions_for
from ..planning.planner import (
    ChangeKind,
    Choice,
    Keep,
    Paused,
    WeekEdits,
    first_minute,
    fixed_events,
    not_easy_while_easing,
    occurrences_for,
    opens_at,
    water_move,
    week_sessions,
    week_settings,
    week_windows,
    zone_now,
)
from ..planning.races import has_race, race_type
from ..planning.sessions import FIRST_PLAN, SHORTEST_EASY, Phase, Sport, Week, monday_of
from ..planning.several_plans import PlanPart, plan_weeks
from ..planning.tune_ups import light_days
from ..planning.week_types import FixedEvent, FixedKind, Pin, Placement, Schedule, minute_of, version_of
from ..planning.workouts import brick_run
from ..sources.macrofactor import leg_sets_done, without_duplicates
from ..sources.weather import current_forecast
from ..storage.store import KEEPS_CLEANED, SETTINGS_PLAN, Store, _schedule_from_json, _schedule_to_json
from ..training.load import recent_load
from ..training.matching import actuals_for, kept_logs, tracked_by_sport, tri_minutes_by_week
from ..training.pace_check import gather
from ..training.readiness import Level, stored
from ..training.sport_progress import WEEKS, Behind, SportWeek, behind
from . import adaptation, asked

log = logging.getLogger(__name__)


def athlete_zone(store: Store, now: datetime) -> tzinfo:
    """The clock the athlete lives on now: a trip's on its days there, else Settings' (`planner.zone_now`)."""
    return zone_now(store.settings().zone(), store.edits, now)


def done_logs(store: Store, tz) -> list[Activity]:
    """The sessions logged done by hand that no synced activity replaced, as activities."""
    activities = store.activities()
    logs = kept_logs(store.logs(), activities, tz, store.schedules(), store.linked_sessions())
    return [log_activity(log) for log in logs if log.done]


def done_minutes_by_week(store: Store) -> dict[date, int]:
    """Swim, bike and run minutes done in each week, synced or logged by hand, by Monday."""
    tz = store.settings().zone()
    schedules = store.schedules()
    tri = {
        (monday, p.session.id)
        for monday, s in schedules.items()
        for p in s.placements
        if p.session.sport.value in ("swim", "bike", "run", "brick")
    }
    linked = {key for key, session in store.links().items() if session in tri}
    return tri_minutes_by_week(store.activities() + done_logs(store, tz), tz, linked)


# The sports the Season chart stacks. Swim, bike and run are the weekly hours; strength is drawn but not counted.
CHART_SPORTS = ("swim", "bike", "run", "strength")
ENDURANCE = CHART_SPORTS[:3]


def split_minutes(sport: str, minutes: float) -> dict[str, float]:
    """Minutes of one sport, or a brick's (multisport) as its ride and its run off the bike (`workouts.brick_run`)."""
    if sport != "brick":
        return {sport: minutes} if sport in CHART_SPORTS else {}
    run = min(minutes, brick_run(round(minutes)))
    return {"bike": minutes - run, "run": run}


def planned_by_sport(schedule: Schedule) -> dict[str, float]:
    """A solved week's planned minutes per sport, a brick as its ride and its run, and an other activity that counts
    as a sport (a club ride) in that sport, as `Schedule.planned_minutes` counts them; strength too."""
    out: dict[str, float] = defaultdict(float)
    for p in schedule.placements:
        for sport, m in split_minutes(p.session.sport.value, p.total_minutes).items():
            out[sport] += m
    for f in schedule.fixed:
        for sport, m in f.by_sport.items():
            out[sport] += m
    return dict(out)


def done_known_from(store: Store) -> date | None:
    """The first day what was done is known: the first synced activity, or, without a data source, the week of the
    first session logged by hand. None before either."""
    if (first := store.tracked_from()) is not None:
        return first
    tz = store.settings().zone()
    return min((monday_of(log_day(log, tz)) for log in store.logs()), default=None)


def done_by_sport_by_week(store: Store, leave_out: Collection[date] = ()) -> dict[date, dict[str, float]]:
    """Minutes done per sport in each week, by Monday: synced activities (each piece of training once) and sessions
    logged done by hand that no synced activity replaced.

    A swim, ride or run counts as itself and a multisport activity as a brick (its ride and its run). Strength counts
    as strength. Any other activity counts only when the athlete linked it to a planned session (`links`): then as
    that session's sport. As in `done_minutes_by_week`, a swim, ride or run linked to a strength session stays itself.
    ``leave_out``: days that don't count (a race).
    """
    tz = store.settings().zone()
    sessions = {
        (monday, p.session.id): p.session.sport.value for monday, s in store.schedules().items() for p in s.placements
    }
    linked = {key: sessions[session] for key, session in store.links().items() if session in sessions}
    weeks: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for a in without_duplicates(store.activities(), tz) + done_logs(store, tz):
        if is_multisport(a):
            sport = "brick"
        elif counts_as_training(a) or a.sport == "strength":
            sport = a.sport
        elif (key := (a.source, a.source_id)) in linked:
            sport = linked[key]
        else:
            continue
        day = local_day(a, tz)
        if day in leave_out:
            continue
        week = weeks[day - timedelta(days=day.weekday())]
        for s, m in split_minutes(sport, a.duration_s / 60).items():
            week[s] += m
    return {monday: dict(sports) for monday, sports in weeks.items()}


def _known_sports(store: Store, schedule: Schedule, today: date) -> set[str]:
    """The sports of the finished week that the app knows were done or not: a source covered the sport from the week's
    first day and has synced something since the week ended (one that stopped says nothing), or the athlete logged
    every session of the sport by hand."""
    monday = schedule.week_start
    first, last = tracked_by_sport(store.first_days()), tracked_by_sport(store.last_days(), latest=True)
    over = monday + timedelta(days=7)
    known = {s for s in ENDURANCE if s in first and first[s] <= monday and last[s] >= over}
    actuals = actuals_for(store, schedule, today)
    told: dict[str, list[bool]] = defaultdict(list)
    for p in schedule.placements:
        result = actuals.session(p)
        for sport in split_minutes(p.session.sport.value, p.total_minutes):
            told[sport].append(result.done or result.log is not None)
    return known | {s for s in ENDURANCE if told[s] and all(told[s])}


def _planned_known(store: Store, schedule: Schedule, today: date) -> dict[str, float]:
    """A finished week's planned minutes per sport, 0 for a sport it held none of, for the sports `_known_sports` has.
    An other activity that counts as a sport (a club run) is part of the plan; a session the athlete added on top of it
    isn't. A session the athlete skipped was planned, though the week no longer holds it (`Choice.took_minutes`)."""
    out = dict.fromkeys(_known_sports(store, schedule, today), 0.0)
    minutes = [(p.session.sport.value, p.total_minutes) for p in schedule.placements]
    minutes += [(c.took_sport, c.took_minutes) for c in store.edits(schedule.week_start).choices if c.action == "skip"]
    minutes += [(sport, m) for f in schedule.fixed if not f.added for sport, m in f.by_sport.items()]
    for sport, total in minutes:
        for s, m in split_minutes(sport, total).items():
            if s in out:
                out[s] += m
    return out


def sport_weeks(store: Store, today: date, count: int = WEEKS) -> list[SportWeek]:
    """The last ``count`` finished weeks, oldest first, less those that say nothing about a sport falling
    behind: never planned, nothing known of what was done, one with a race in it, the recovery after a race, and any
    with days off ill or injured or the return after them."""
    done = done_by_sport_by_week(store)
    out = []
    for back in range(count, 0, -1):
        monday = monday_of(today) - timedelta(weeks=back)
        schedule, found = store.schedule(monday), season_with(store, monday)
        if schedule is None or found is None or any(f.race or f.kind is FixedKind.RACE for f in schedule.fixed):
            continue
        week = next((w for w in found[1] if w.start == monday), None)
        if week is None or week.race_week or week.after_race or week.paused:
            continue
        if planned := _planned_known(store, schedule, today):
            out.append(SportWeek(monday, planned, done.get(monday, {})))
    return out


def sports_behind(store: Store, today: date) -> list[Behind]:
    """The sports behind their plan over the last finished weeks, the furthest behind first."""
    return behind(sport_weeks(store, today))


# Running that fell behind goes on from the average of this many finished weeks, as a plan starts from recent training
# (`RECENT_WEEKS`): the weeks before it fell behind still count for what the legs are used to.
RESUME_WEEKS = 6


def resume_running(store: Store, today: date, now: datetime | None = None) -> bool:
    """When running is behind its plan (`sports_behind`): from next week on it goes on from what the athlete ran, up by
    the run ramp a week, instead of from what was planned (`Settings.run_resumes`). Returns whether the plan changed.

    Only a plan with other sports beside running (a running plan ramps by its own rules), and not while running is
    limited after an injury. Not into the taper, race week or the recovery after a race, nor around days off ill or
    injured, which have their own return. Only whole weeks of this plan count, and once it has acted, or was undone,
    only weeks since then."""
    with _solving:  # no settings save gets between reading them and storing them
        settings = store.settings()
        mine = store.settings_plan(store.plans())
        if settings.run_plan is not None or settings.run_limit is not None:
            return False
        if Sport.RUN not in race_type(settings).sports or (mine is not None and not (mine.active and mine.primary)):
            return False
        monday = monday_of(today)
        weeks = {w.start: w for w in season(settings)}
        this, following = weeks.get(monday), weeks.get(monday + timedelta(days=7))
        if this is None or this.paused or following is None or following.paused:
            return False
        if following.race_week or following.after_race or following.phase is Phase.TAPER:
            return False
        since = [r.start for r in settings.run_resumes]
        since += [monday_of(r.undone) + timedelta(days=7) for r in settings.run_resumes if r.undone]
        if since and max(since) > monday:
            return False
        judged = [w for w in sport_weeks(store, today) if w.monday >= max([settings.plan_start, *since])]
        if not any(b.sport is Sport.RUN for b in behind(judged)):
            return False
        ran = [
            w.done.get("run", 0.0)
            for w in sport_weeks(store, today, RESUME_WEEKS)
            if "run" in w.planned and w.monday >= settings.plan_start
        ]
        average = sum(ran) / len(ran)
        # Never less than one short run a week.
        hours = max(average, SHORTEST_EASY[Sport.RUN]) / 60
        resume = RunResume(start=following.start, hours=round(hours, 2), ran=round(average / 60, 2), weeks=len(ran))
        new = settings.model_copy(update={"run_resumes": [*settings.run_resumes, resume]})
        if not any(w.run_held for w in season(new) if w.start == following.start):
            return False  # next week's running is no more than that already
        save_and_replan(store, settings, new, today, now)
    log.info("Running fell behind: from the week of %s it goes on from what was done", following.start)
    return True


def undo_run_resume(store: Store, today: date, start: date, now: datetime | None = None) -> None:
    """Undo `resume_running`'s change from the week of ``start``: the weeks not over yet have the plan's own running
    again, and the finished ones stay as they were."""
    with _solving:
        settings = store.settings()
        if not any(r.start == start and not r.undone for r in settings.run_resumes):
            raise ValueError("no such change")
        changed = [r.model_copy(update={"undone": today}) if r.start == start else r for r in settings.run_resumes]
        new = settings.model_copy(update={"run_resumes": changed})
        new = keep_finished_weeks(settings, new, today, store.schedules().keys())
        save_and_replan(store, settings, new, today, now)


def _sizes(settings: Settings, week: Week) -> list[tuple[str, int]]:
    return [(s.id, s.minutes) for s in sessions_for(settings, week)]


def set_priority(
    store: Store,
    sport: Sport,
    weeks: int,
    today: date,
    start: date | None = None,
    now: datetime | None = None,
    later=None,
    fits: Callable[[], bool] | None = None,
) -> SportPriority:
    """Give one sport priority from the week of ``start`` (next week when not given), for ``weeks`` weeks, and re-plan
    those (`Settings.priorities`, `plan.season`). Raises ValueError saying why it can't, and changes nothing then.
    ``later`` and ``fits`` as for `save_and_replan`."""
    with _solving:
        settings = store.settings()
        race = race_type(settings)
        mine = store.settings_plan(store.plans())
        if mine is not None and not mine.active:
            raise ValueError("The plan isn't running now.")
        if settings.run_plan is not None or len(race.sports) < 2 or sport not in race.sports:
            raise ValueError(f"This plan has no {sport.value} to give priority over other sports.")
        if not 1 <= weeks <= PRIORITY_WEEKS_MOST:
            raise ValueError(f"A priority lasts 1 to {PRIORITY_WEEKS_MOST} weeks.")
        if sport is Sport.RUN and settings.run_limit is not None:
            raise ValueError("Running is limited after an injury, so it can't have priority.")
        this = monday_of(today)
        start = monday_of(start) if start is not None else this + timedelta(days=7)
        if start < this:
            raise ValueError("That week is over.")
        new = SportPriority(sport=sport.value, start=start, weeks=weeks)
        if any(p.start < new.until and start < p.until for p in settings.priorities):
            raise ValueError("A sport has priority in those weeks already. End that first.")
        changed = settings.model_copy(update={"priorities": [*settings.priorities, new]})
        # The same sessions as before, the points lost to a cap on running or to rounding, are no priority either.
        pairs = zip(season(changed), season(settings), strict=True)
        if all(_sizes(changed, w) == _sizes(settings, was) for w, was in pairs if new.holds(w.start)):
            held = " Running builds up at its own pace now." if sport is Sport.RUN else ""
            raise ValueError(f"A priority changes nothing in those weeks.{held}")
        save_and_replan(store, settings, changed, today, now, later=later, fits=fits, through=new.until)
    return new


def end_priority(store: Store, today: date, start: date, now: datetime | None = None) -> None:
    """End the priority from the week of ``start`` now: this week and the ones after it have the plan's own split
    again, and the finished ones stay as they were."""
    with _solving:
        settings = store.settings()
        found = next((p for p in settings.priorities if p.start == start and p.until > monday_of(today)), None)
        if found is None:
            raise ValueError("no such change")
        ended = [p.model_copy(update={"ended": today}) if p is found else p for p in settings.priorities]
        new = settings.model_copy(update={"priorities": ended})
        new = keep_finished_weeks(settings, new, today, store.schedules().keys())
        save_and_replan(store, settings, new, today, now)
        asked.forget(store, f"priority-{start.isoformat()}")


# Recent training is the average of up to this many weeks before the plan's first open week, and needs at least
# MIN_RECENT_WEEKS of synced swim, bike or run history (docs/training-science.md, "Starting volume").
RECENT_WEEKS = 6
MIN_RECENT_WEEKS = 4


# Other cardio counts toward recent training at a reduced weight: an hour of it builds less swim, bike and run fitness
# than an hour of those (docs/training-science.md, "Starting volume"). Synced activities by words in the source's
# type; anything not listed (walking, yoga, golf, climbing, strength) doesn't count.
OTHER_CARDIO: tuple[tuple[float, tuple[str, ...]], ...] = (
    # Continuous whole-body endurance work.
    (0.75, ("rowing", "cross_country", "skate_ski", "nordic", "elliptical", "stair", "skierg")),
    # Intermittent team and racket sports, and long efforts at a lower intensity.
    (
        0.5,
        (
            "hockey",
            "soccer",
            "football",
            "basketball",
            "rugby",
            "lacrosse",
            "handball",
            "volleyball",
            "tennis",
            "squash",
            "badminton",
            "padel",
            "pickleball",
            "racquet",
            "hiking",
            "mountaineering",
            "backcountry",
            "skating",
            "paddl",
            "kayak",
            "canoe",
            "boxing",
        ),
    ),
)
# The athlete's other activities in Settings, by their intensity: a hard one (a hockey game) like a team sport, a
# moderate one at half that, an easy one (a family evening, coaching) not at all.
ROUTINE_WEIGHT = {ActivityIntensity.HARD: 0.5, ActivityIntensity.MODERATE: 0.25, ActivityIntensity.EASY: 0.0}


def cardio_weight(activity: Activity) -> float:
    """How much a synced activity that isn't swim, bike or run counts toward recent training (0: not at all)."""
    if counts_as_training(activity) or activity.sport == "strength":
        return 0.0
    key = activity.type_key.lower()
    return next((weight for weight, words in OTHER_CARDIO if any(w in key for w in words)), 0.0)


def routine_cardio_hours(settings: Settings) -> float:
    """A usual week of the athlete's other activities in Settings, as hours of training after their weight. One that
    counts as a sport (a club ride) is left out: synced, it is already that sport's hours, as the plan counts it."""
    return sum(
        len(a.times) * a.minutes / 60 * ROUTINE_WEIGHT[a.intensity] for a in settings.activities if a.sport is None
    )


def _counts(a: Activity) -> bool:
    """Whether a synced activity counts toward recent training."""
    return counts_as_training(a) or cardio_weight(a) > 0


def first_synced_week(store: Store, settings: Settings) -> date | None:
    """The Monday of the first week with a synced activity that counts toward recent training, if any."""
    tz = settings.zone()
    days = [local_day(a, tz) for a in store.activities() if _counts(a)]
    return monday_of(min(days)) if days else None


def recent_volume(
    store: Store, before: date, settings: Settings | None = None, today: date | None = None
) -> StartingVolume | None:
    """Average weekly training in the full weeks before the Monday ``before``, counted from the first week with a synced
    activity that counts: swim, bike and run hours, plus other cardio at its weight. Other cardio in a week is the
    larger of the synced activities and the usual week of ``settings``' other activities, so a synced hockey game the
    settings also hold counts once. Only finished weeks count: with ``today`` before ``before``, the weeks end with
    the last one before ``today``'s. None with less than MIN_RECENT_WEEKS of history."""
    settings = settings or store.settings()
    tz = settings.zone()
    end = min(before, monday_of(today)) if today is not None else before
    first = end - timedelta(weeks=RECENT_WEEKS)

    since = first_synced_week(store, settings)
    if since is None:
        return None
    activities = [a for a in store.activities_between(first - timedelta(days=1), end) if _counts(a)]
    weeks = [first + timedelta(weeks=i) for i in range(RECENT_WEEKS) if first + timedelta(weeks=i) >= since]
    if len(weeks) < MIN_RECENT_WEEKS:
        return None
    minutes = tri_minutes_by_week(activities, tz)
    runs = tri_minutes_by_week([a for a in activities if a.sport == "run"], tz)
    synced: dict[date, float] = defaultdict(float)
    for a in activities:
        if (weight := cardio_weight(a)) > 0:
            synced[monday_of(local_day(a, tz))] += a.duration_s / 3600 * weight
    routine = routine_cardio_hours(settings)
    tri = sum(minutes.get(m, 0) for m in weeks) / 60 / len(weeks)
    other = sum(max(synced.get(m, 0.0), routine) for m in weeks) / len(weeks)
    run = sum(runs.get(m, 0) for m in weeks) / 60 / len(weeks)
    return StartingVolume(
        hours=round(tri + other, 1),
        weeks=len(weeks),
        before=before,
        other_hours=round(other, 1),
        run_hours=round(run, 2) if run > 0 else None,
    )


def with_starting_volume(store: Store, old: Settings | None, new: Settings, today: date) -> Settings:
    """``new`` with the athlete's recent training measured again when the plan is new (before the end of its first
    week) or its start or race date changed. A plan that started without a figure measures history that first
    arrives later (Garmin connected in week 3) if it reaches back before the plan's start, and the weeks still to
    plan start from it. Otherwise the plan keeps the figure it was made from (`unmeasured_reason` says why there is
    none)."""
    dates = old is None or (old.plan_start, old.race_date) != (new.plan_start, new.race_date)
    first = monday_of(new.plan_start)
    # Before the plan starts, the figure follows the latest history and other activities.
    unstarted = today < first + timedelta(days=7)
    if not dates and not unstarted:
        if new.starting_volume is not None:
            return new
        # A plan that started without a figure measures history only once it reaches back before the plan: training
        # synced since then is the plan's own, which its finished weeks already stand for.
        since = first_synced_week(store, new)
        if since is None or since >= first:
            return new
    before = max(first, monday_of(today))
    return new.model_copy(update={"starting_volume": recent_volume(store, before, new, today)})


def next_season(store: Store, old: Settings, new: Settings, today: date) -> tuple[Settings, Settings | None]:
    """A race date after a race that is over starts a new season: ``new`` from the week after that race (or today,
    if later; or the start date the athlete set, if later still), its first weeks recovery after it
    (`plan.post_race_weeks`), with no finished weeks and no starting figure of the season before. Returns the new
    settings and the finished season to keep (`Store.save_past_season`), every planned week of it finished; or
    ``new`` as it was and None when the save doesn't start a season."""
    # A plan that only ends on its last day (a running plan for a habit or a time) raced nothing: no season follows.
    if not (has_race(old) and old.race_date < today and new.race_date > old.race_date):
        return new, None
    finished = keep_finished_weeks(old, old, today, store.schedules().keys())
    start = max(today, monday_of(old.race_date) + timedelta(days=7))
    if new.plan_start != old.plan_start and new.plan_start > start:
        start = new.plan_start
    after = PostRace(race_name=old.race_name, race_date=old.race_date, weeks=recovery_weeks_after(race_type(old)))
    update: dict = {"plan_start": start, "finished_weeks": [], "run_resumes": [], "priorities": [], "post_race": after}
    if new.starting_hours_override == old.starting_hours_override:
        update["starting_hours_override"] = None  # a figure for the season before; the new one measures again
    if new.tune_ups:
        update["tune_ups"] = [r for r in new.tune_ups if r.day >= start]  # the finished season keeps its own
    if new.course == old.course:
        update["course"] = None  # the last race's hills and weather
    return new.model_copy(update=update), finished


def season_with(store: Store, monday: date) -> tuple[Settings, list[Week]] | None:
    """The season that holds the week starting ``monday``, with its weeks: the primary plan's, else another plan's
    (an active one first), else what a plan was before it started over (`plans.Plan.earlier`), else a finished
    season."""
    current = store.settings()
    found = store.plans()
    others: list[Settings] = []
    if len(found) > 1 or any(p.earlier or not p.active for p in found):
        mine = store.settings_plan(found)
        sized = plans.all_settings(found, current)
        ranked = sorted(found, key=lambda p: (not p.active, not p.primary))
        others = [sized[p.id] for p in ranked if mine is None or p.id != mine.id]
        for p in ranked:
            for own in reversed(p.earlier):
                others.append(plans.settings_of(p.model_copy(update={"own": own}), current))
    for settings in [current, *others, *reversed(store.past_seasons())]:
        weeks = season(settings)
        if weeks[0].start <= monday <= weeks[-1].start:
            return settings, weeks
    return None


def _one_plan(found: list[plans.Plan]) -> bool:
    """An instance with one plan, active: every week is that plan's, exactly as before plans were stored."""
    return len(found) <= 1 and all(p.active for p in found)


def all_weeks(store: Store, settings: Settings | None = None) -> list[Week]:
    """Every week an active plan has, in order: the primary plan's week where it has one, else that of the plan that
    comes next. With one plan, its season. ``settings``: the settings as they are about to be stored."""
    found, settings = store.plans(), settings or store.settings()
    if _one_plan(found):
        return season(settings)
    sized = plans.all_settings(found, settings)
    out: dict[date, Week] = {}
    for p in plans.active(found):
        for w in season(sized[p.id]):
            out.setdefault(w.start, w)
    return [out[m] for m in sorted(out)]


def week_at(store: Store, monday: date) -> Week | None:
    """The week starting ``monday`` of the plans' weeks (`all_weeks`), or None when no active plan has one."""
    return next((w for w in all_weeks(store) if w.start == monday), None)


def week_plans(store: Store, week: Week, own: str | None = None) -> tuple[list[PlanPart], str]:
    """The plans ``week`` is solved over, the week's own plan first, and which of them comes first
    (`plans.in_week`). ``own`` is the plan the stored week belongs to. With one plan, that plan and ``week`` as
    given. None at all for a week of a plan that stopped before it (paused or ended) with no other plan training
    then: nothing is planned in it, whatever is edited (`plan`)."""
    found, settings = store.plans(), store.settings()
    # A plan that was resumed has what it had before in its weeks (`plans.in_week`), also when it is the only one.
    if _one_plan(found) and not any(plans.STOPPED_ON in was for p in found for was in p.earlier):
        plan_id, name = (found[0].id, found[0].label) if found else (FIRST_PLAN, settings.race_name)
        return [PlanPart(plan_id, name, settings, week)], ""
    sized = plans.all_settings(found, settings)
    week_plans = plans.in_week(found, sized, week.start, own)
    if week_plans.parts:
        return week_plans.parts, week_plans.primary
    if any(plans.week_of(sized[p.id], week.start) is not None for p in found):
        return [], ""
    # No plan ever had this week (a finished season's, `season_with`): it is solved as the settings' own, as it
    # always was.
    mine = store.settings_plan(found)
    return [PlanPart(mine.id if mine else FIRST_PLAN, mine.label if mine else "", settings, week)], ""


def unmeasured_reason(store: Store, settings: Settings, today: date) -> str:
    """Why Settings shows no measured starting figure, in a sentence."""
    since = first_synced_week(store, settings)
    if since is None:
        return "No synced training measured."
    first = monday_of(settings.plan_start)
    if today >= first + timedelta(days=7) and since >= first:
        return "Your synced training starts after the plan did, so the plan builds from its finished weeks."
    return f"Your synced training covers fewer than {MIN_RECENT_WEEKS} weeks: not enough to measure."


def solve_week(
    store: Store,
    week: Week,
    today: date,
    open_through: int | None = None,
    now: datetime | None = None,
    previous: dict[str, tuple[int, str]] | None = None,
    hold: dict[str, Pin] | None = None,
    afresh: bool = False,
    steady: bool = False,
) -> Schedule:
    """Solve the week with the latest forecast and store it. ``steady`` moves as little as possible (`plan`).
    With ``open_through``, only sessions up to that day
    may move. With ``now``, nothing new goes in the part of today that is over (`planner.plan_week`). ``previous``
    overrides where the week is kept stable around, and ``afresh`` keeps it around nothing (`planner.plan_week`)."""
    with _solving:
        schedule = plan(
            store,
            week,
            today,
            open_through=open_through,
            now=now,
            previous=previous,
            hold=hold,
            afresh=afresh,
            steady=steady,
        )
        if schedule.solved is None and not (schedule.placements or schedule.fixed or schedule.dropped):
            return schedule  # no plan trains in it (`week_plans`): there is nothing to store
        if not schedule.optimal:
            # Planner details says so for the week (`planner_details.status_words`).
            log.warning("The week of %s was planned at the solver's time limit: valid, not proven the best", week.start)
        store.save_schedule(schedule)
    return schedule


# One solve and save at a time: the rest of the season re-solving in the background after a settings save
# (`after_settings_change`) and a week edit or sync re-solving the same week never overwrite each other with a solve
# made from older edits. Each solve reads the settings and edits as they are when it starts.
_solving = threading.RLock()


# What moving a session costs in a steady re-plan: above the small preferences (indoors, a third session, strength on
# an easy day), below tired legs and a hard session on a hard activity's day, which a new event can bring.
STEADY = 5


def plan(
    store: Store,
    week: Week,
    today: date,
    *,
    open_through: int | None = None,
    edits: WeekEdits | None = None,
    pinned: dict[str, Pin] | None = None,
    now: datetime | None = None,
    last_solve: Schedule | None = None,
    movable: set[str] | None = None,
    stay: bool = False,
    previous: dict[str, tuple[int, str]] | None = None,
    hold: dict[str, Pin] | None = None,
    afresh: bool = False,
    steady: bool = False,
) -> Schedule:
    """The week solved from its stored state, without storing it. A draft week passes its own ``edits`` and the
    sessions the athlete put somewhere (``pinned``). ``now`` closes the part of today that is over. ``movable`` and
    ``stay`` are the evening re-plan's (`weather_replan`), with the solve it starts from as ``last_solve``.
    ``steady`` moves a session
    only when a rule needs it or it saves more than `STEADY`: a change in the athlete's calendar (`calendar_sync`)."""
    settings = store.settings()
    last_solve = last_solve or store.schedule(week.start)
    parts, primary = week_plans(store, week, last_solve.plan if last_solve is not None else None)
    if not parts:
        return unplanned(week)
    weather = hour_weather(settings, current_forecast(store, settings, now), week.start, today)
    return plan_weeks(
        parts,
        edits if edits is not None else store.edits(week.start),
        # What the plans' shared load budget goes by; a week of one plan has none.
        recent=recent_load(store, settings, week.start, today) if len(parts) > 1 else None,
        primary=primary,
        last_solve=last_solve,
        previous_week=store.schedule(week.start - timedelta(days=7)),
        today=today,
        actuals=actuals_for(store, last_solve, today) if last_solve is not None else None,
        weather=penalties(weather),
        weather_reasons=reasons(weather),
        water_shut=shut_hours(settings, current_forecast(store, settings, now), week.start, today),
        open_through=open_through,
        pinned=pinned,
        recover_days=(recover := recover_days(store, week, today)),
        now=now,
        red_days=red_days(store, week, today),
        movable=movable,
        stay=stay,
        no_hard_days=recover,
        previous=previous,
        hold=hold,
        afresh=afresh,
        move_cost=STEADY if steady else 0,
        leg_sets=leg_sets_done(store, week.start - timedelta(days=1), min(today, week.start + timedelta(days=6))),
    )


def forced_by_weather(
    schedule: Schedule, weather: dict, first_day: int, last_day: int, keep: set[str], shut: dict | None = None
) -> set[str]:
    """The sessions from ``first_day`` to ``last_day`` with an outdoor part the forecast now puts over a limit,
    leaving out those the athlete put back with Undo of a weather move (``keep``). Commute legs are outdoors, the
    rest in a window only when it is, and an indoor brick's run off the bike when that is (`Placement.outdoor_spans`).
    A swim in open water goes by the hours the forecast shuts it (``shut``, `open_water.shut_hours`), kept or not.
    """
    out = set()
    for p in schedule.placements:
        if not first_day <= p.day <= last_day:
            continue
        if water_shut(p, shut or {}):
            out.add(p.session.id)
        if p.session.id in keep:
            continue
        if _bad_weather(weather, p) is not None:
            out.add(p.session.id)
    return out


def water_shut(p: Placement, shut: dict) -> bool:
    """Whether the forecast now shuts the open water a swim is in."""
    start = minute_of(p.start)
    return p.in_open_water and shut_reason(shut, p.day, start, start + p.minutes) is not None


def _bad_weather(weather: dict, p: Placement):
    """The forecast of the first of a placement's outdoor hours over a limit (`conditions.SpanWeather`), or None."""
    for start, end in p.outdoor_spans:
        found = span_weather(weather, p.day, start, end)
        if found is not None and found.penalty > 0:
            return found
    return None


def weather_replan(store: Store, week: Week, today: date, first_day: int, last_day: int, now: datetime | None) -> bool:
    """The evening re-plan of one week (`forecast_replan.evening_replan`): only what the forecast forces changes.

    The sessions from ``first_day`` to ``last_day`` that are outdoors in hours over a weather limit move; nothing
    else does. Each first stays on its day (indoors, or at a better time); only one its day can't take moves to
    another day, and a hard one not onto the day after red readiness. Every session that changes says so in
    "Changes the app made", with Undo. Returns whether the week was re-solved."""
    with _solving:
        return _weather_replan(store, week, today, first_day, last_day, now)


def _weather_replan(store: Store, week: Week, today: date, first_day: int, last_day: int, now: datetime | None) -> bool:
    settings = store.settings()
    last = store.schedule(week.start)
    if last is None:
        return False
    weather = hour_weather(settings, current_forecast(store, settings, now), week.start, today)
    edits = store.edits(week.start)
    # A session put back with Undo of a weather move stays; any other kept session (a draft move applied) meets the
    # forecast too, indoors at its day and time when it can (`planner.Keep.weather_ok`).
    shut = shut_hours(settings, current_forecast(store, settings, now), week.start, today)
    kept = {k.session for k in edits.keep if k.weather_ok}
    forced = forced_by_weather(last, weather, first_day, last_day, kept, shut)
    if not forced:
        return False
    same_day = plan(store, week, today, now=now, last_solve=last, movable=forced, stay=True)
    placed = {p.session.id: p for p in same_day.placements}
    settled = {sid for sid in forced if sid in placed and placed[sid].weather_penalty == 0}
    schedule = same_day
    if settled != forced:
        # What its own day can't take moves: from the last solve, with the sessions settled on their day kept there.
        start = replace(
            last, placements=[placed[p.session.id] if p.session.id in settled else p for p in last.placements]
        )
        schedule = plan(store, week, today, now=now, last_solve=start, movable=forced - settled)
    schedule.placements = [_said(week, p, last, weather, shut) for p in schedule.placements]
    # A kept session the weather moved stays where it went through later re-solves, until Undo puts it back.
    moved = [p for p in schedule.placements if p.weather_change and edits.kept(p.session.id) is not None]
    for p in moved:
        if p.session.id in forced:
            edits.keep_session(Keep.of(p))
    if moved:
        store.save_edits(week.start, edits)
    store.save_schedule(schedule)
    return True


def _said(week: Week, p: Placement, last: Schedule, weather: dict, shut: dict | None = None) -> Placement:
    """The placement, with a row in "Changes the app made" if the re-plan moved it and nothing says so yet: what
    happened, the forecast it moved for, and, when it is still outdoors in bad weather, that forecast too."""
    was = next((q for q in last.placements if q.session.id == p.session.id), None)
    p = water_move(week, p, was, shut or {})
    if (
        was is None
        or p.weather_change
        or (was.day, was.window, was.start, was.indoor, was.legs)
        == (
            p.day,
            p.window,
            p.start,
            p.indoor,
            p.legs,
        )
    ):
        return p
    before, after = _bad_weather(weather, was), _bad_weather(weather, p)
    reason = before.reason if before is not None else None
    if after is not None and after.reason:
        still = f"Still outdoors: {after.reason[:1].lower()}{after.reason[1:]}"
        reason = f"{reason} {still}" if reason else still
    return replace(
        p,
        weather_change=describe_move(
            week.start,
            p.session.name,
            (was.day, was.window, was.start),
            (p.day, p.window, p.start),
            p.indoor,
            run_outdoors=p.run_outdoors,
        ),
        weather_reason=reason,
        was_day=was.day,
        was_window=was.window,
        was_start=was.start,
        was_indoor=was.indoor,
        was_legs=was.legs,
    )


def recover_days(store: Store, week: Week, today: date) -> set[int]:
    """The week's days that follow red readiness: each red day up to today, and the day after it (the readiness
    rule treats red as "recover"). A missed hard session isn't made up on them (`planner.plan_week`)."""
    red = [d for d, r in stored(store, week.start - timedelta(days=1), today).items() if r.level is Level.RED]
    return {i for d in red for i in ((d - week.start).days, (d - week.start).days + 1) if 0 <= i <= 6}


def red_days(store: Store, week: Week, today: date) -> set[int]:
    """Today, if its readiness is red and it is in the week: a re-plan adds no training to it (`planner.plan_week`)."""
    day = (today - week.start).days
    found = stored(store, today, today).get(today)
    return {day} if 0 <= day <= 6 and found is not None and found.level is Level.RED else set()


def unplanned(week: Week) -> Schedule:
    """What a past week that was never planned shows: nothing."""
    return Schedule(week_start=week.start, placements=[], fixed=[], dropped=[], tradeoffs=[], cost=0, optimal=True)


def week_schedule(store: Store, week: Week, today: date, now: datetime | None = None) -> Schedule:
    """The stored week, solving it (and any unsolved weeks before it, in order) if needed.

    A past week that was never planned is not solved: it comes back empty.
    """
    ensure_solved(store, today, through=week.start, now=now)
    return store.schedule(week.start) or unplanned(week)


def ensure_solved(store: Store, today: date, through: date | None = None, now: datetime | None = None) -> None:
    replan_cleaned(store, today, now)
    roll_open_plans(store, today, now)
    for week in all_weeks(store):
        if through is not None and week.start > through:
            break
        if not is_past(week, today) and store.schedule(week.start) is None:
            solve_week(store, week, today, now=now)


# Plans (`planning/plans.py`): the changes themselves are `plan_changes.py`'s


def keep_plans_finished(store: Store, today: date) -> None:
    """With several plans, every active plan keeps its finished weeks as they were (`plan.keep_finished_weeks`), as
    one plan does when its settings are saved: a change to the athlete's settings, to the plans before it or to
    which comes first then changes only the weeks it still has to plan."""
    found = store.plans()
    if _one_plan(found):
        return
    mine, planned = store.settings_plan(found), store.schedules().keys()
    current = store.settings()
    sized = plans.all_settings(found, current)
    changed = []
    for p in found:
        if p.active and (mine is None or p.id != mine.id):
            kept = keep_finished_weeks(sized[p.id], sized[p.id], today, planned)
            p = p.model_copy(update={"own": {**p.own, **plans.own_of(kept)}})
        changed.append(p)
    if changed != found:
        store.save_plans(changed)
    if mine is not None and mine.active:
        kept = keep_finished_weeks(current, current, today, planned)
        if kept != current:
            store.save_settings(kept)


def change_plans(
    store: Store,
    changed: list[plans.Plan],
    today: date,
    now: datetime | None = None,
    later=None,
    settings: Settings | None = None,
) -> int:
    """Store the plans as ``changed`` (and ``settings``, the athlete's with the primary plan's own fields, when the
    change needs them stored too: a first plan's are the athlete's own) and re-plan every week that isn't over:
    each stored one and each an active plan
    has, in order, the first `REPLAN_NOW_WEEKS` now and the rest in the background with ``later``. A stored week no
    plan trains in any more loses its plan and its draft; its edits stay. All of it or nothing: if a week fails to
    solve, the plans, the settings, the weeks and the drafts go back to how they were and `NotApplied` is raised.
    Returns how many weeks it re-solves."""
    with _solving:
        keep_plans_finished(store, today)
        plans_were, settings_were = store.plans(), store.settings() if store.has_settings() else None
        mine_was = store.state(SETTINGS_PLAN)
        schedules = store.schedules()
        drafts = {m: row for m in schedules if (row := store.draft(m)) is not None}
        state = _replans.setdefault(store, _Replan())
        latest, pending = state.latest, set(state.pending)
        try:
            store.save_plans(changed)
            if settings is not None:
                store.save_settings(settings)
            state.latest = generation = next(_generation)
            ahead = {w.start: w for w in all_weeks(store) if not is_past(w, today)}
            found = store.plans()
            sized = plans.all_settings(found, store.settings())
            for monday, stored in schedules.items():
                if monday + timedelta(days=7) <= today or monday in ahead:
                    continue
                # A stored week no active plan has any more. One a plan stopped in is solved once more for what
                # that plan leaves; one every plan left before it began holds no plan's sessions and goes. A week
                # no plan ever had (the dates moved) is left alone, as ever.
                left = plans.in_week(found, sized, monday, stored.plan)
                if left.trains:
                    ahead[monday] = left.parts[0].week
                elif left.parts:
                    store.delete_schedule(monday)
                    store.delete_draft(monday)
            todo = [ahead[m] for m in sorted(ahead)]
            first, rest = (todo[:REPLAN_NOW_WEEKS], todo[REPLAN_NOW_WEEKS:]) if later is not None else (todo, [])
            state.pending = {w.start for w in rest}
            for week in first:
                solve_week(store, week, today, now=now)
            if rest:
                later(replan_rest, store, [w.start for w in rest], today, now, generation)
            return len(todo)
        except Exception as e:
            log.exception("Re-planning after a change to the plans failed: the change is undone")
            store.restore_plans(plans_were, settings_were, mine_was)
            for monday in store.schedules():
                if monday not in schedules:
                    store.delete_schedule(monday)
            for monday, schedule in schedules.items():
                if store.schedule(monday) != schedule:
                    store.save_schedule(schedule)
            for monday, row in drafts.items():
                store.save_draft(monday, *row)
            state.latest, state.pending = latest, pending
            raise NotApplied(str(e)) from e


def restart_settings(store: Store, plan: plans.Plan, today: date, start: date) -> Settings | None:
    """The plan's settings with its weeks started over from ``start``: counted back from its last day again (an
    open-ended plan, planned ahead again from there), no finished weeks, and the athlete's recent training measured
    again as where it starts from (`with_starting_volume`). None when what is left is no plan its type takes (too
    few weeks before its day): it then goes on as it was."""
    athlete = store.settings()
    old = plans.settings_of(plan, athlete)
    try:
        if old.run_plan is not None:
            new = running.settings_for(
                athlete,
                old.run_plan,
                start,
                None if plan.open_ended else old.race_date,
                name=old.race_name,
                goal_seconds=old.goal_seconds,
                curve=old.training_curve,
            )
        else:
            update = {
                "plan_start": start,
                "finished_weeks": [],
                "run_resumes": [],
                "priorities": [],
                "post_race": None,
                "starting_hours_override": None,
                "tune_ups": [r for r in old.tune_ups if r.day >= start],
            }
            new = Settings.model_validate({**old.model_dump(), **update})
        season(new)
    except ValueError:
        return None
    return with_starting_volume(store, None, new, today)


# An open-ended plan (a habit, base building) is planned `catalogue.OPEN_WEEKS` ahead; with fewer weeks than
# `OPEN_AHEAD_WEEKS` left it is planned that far again, from `OPEN_KEPT_WEEKS` before this week: the finished weeks
# the new weeks ramp on from.
OPEN_AHEAD_WEEKS = 12
OPEN_KEPT_WEEKS = 8
OPEN_JOIN_WEEKS = 4


def roll_open_plans(store: Store, today: date, now: datetime | None = None) -> bool:
    """An active open-ended plan that is running out of planned weeks is planned `OPEN_WEEKS` ahead again. Its
    weeks start over from a few weeks back (a plan type takes only so many weeks), its finished weeks stay as they
    were (`plan.keep_finished_weeks`) and the new weeks ramp on from them; what it was before stays readable
    (`plans.Plan.earlier`). The stored weeks that aren't over are solved again; one that fails keeps its plan.
    Whether any plan was."""
    rolled = False
    for plan_id in [p.id for p in store.plans() if p.active and p.open_ended]:
        with _solving:
            found, athlete = store.plans(), store.settings()
            plan = plans.find(found, plan_id)
            if (today + timedelta(weeks=OPEN_AHEAD_WEEKS) - plan.last_day).days <= 0 or plan.start > today:
                continue
            mine = store.settings_plan(found)
            mirrored = mine is not None and mine.id == plan.id
            old = athlete if mirrored else plans.settings_of(plan, athlete)
            try:
                kept = _planned_ahead_again(store, plan, old, today)
            except ValueError:
                log.exception("An open-ended plan can't be planned further ahead")
                continue
            if kept is None:
                continue
            changed = [plans.restarted(p, kept) if p.id == plan.id else p for p in found]
            if not fits(
                store, changed, kept if mirrored else athlete, f"{plan.label}, due to be planned further ahead,"
            ):
                continue
            stored = [m for m in store.schedules() if m + timedelta(days=7) > today]
            before = {m: _built_from(store, m) for m in stored}
            store.save_plans(changed)
            if mirrored:
                store.save_settings(kept)
            rolled = True
            for monday in stored:
                week = week_at(store, monday)
                if week is None or _built_from(store, monday) == before[monday]:
                    continue
                try:
                    solve_week(store, week, today, now=now)
                except Exception:
                    log.exception("Re-planning a week of an open-ended plan failed: it keeps its plan")
    return rolled


def _planned_ahead_again(store: Store, plan: plans.Plan, old: Settings, today: date) -> Settings | None:
    """An open-ended plan's settings planned `OPEN_WEEKS` ahead again, its finished weeks kept: its weeks start over
    `OPEN_KEPT_WEEKS` before this week, or up to `OPEN_JOIN_WEEKS` earlier (or, for a plan too young for that, later),
    at the first start that leaves this week and the lighter weeks still to come where they were, so the join puts
    no more loading weeks in a row than the plan had. Where no start does, the one that moves the fewest of those
    weeks. None when the plan started too recently to start over."""
    first, this = monday_of(plan.start), monday_of(today)
    ahead = {w.start: w.recovery for w in season(old) if w.start >= this}
    best = None
    # `OPEN_JOIN_WEEKS` + 1 starts in a row give every place a lighter week can have in its four weeks.
    backs = [*range(OPEN_KEPT_WEEKS, OPEN_KEPT_WEEKS + OPEN_JOIN_WEEKS + 1), *range(OPEN_KEPT_WEEKS - 1, 4, -1)]
    for back in backs:
        start = this - timedelta(weeks=back)
        if start <= first:
            if back == OPEN_KEPT_WEEKS:
                return None
            continue
        new = old.model_copy(update={"plan_start": start, "race_date": start + timedelta(weeks=OPEN_WEEKS, days=-1)})
        kept = keep_finished_weeks(old, new, today, store.schedules().keys())
        moved = sum(w.recovery != ahead[w.start] for w in season(kept) if w.start in ahead)
        if moved == 0:
            return kept
        if best is None or moved < best[0]:
            best = (moved, kept)
    return best[1] if best else None


def _built_from(store: Store, monday: date) -> list[tuple] | None:
    """What a stored week is built from, to tell whether a change to a plan's dates changed it: each plan in it, its
    week and its share of the hours."""
    week, stored = week_at(store, monday), store.schedule(monday)
    if week is None:
        return None
    parts, primary = week_plans(store, week, stored.plan if stored else None)
    return [(p.plan_id, p.week, p.until, p.settings.hours_left, primary) for p in parts]


def replan_cleaned(store: Store, today: date, now: datetime | None = None) -> None:
    """The weeks the one-time clean-up of old keeps changed (`Store._clean_keeps`, MAZ-474), re-planned once: those
    not over that were planned. A week that fails to solve keeps its last plan."""
    weeks = set(store.keeps_cleaned())
    if not weeks:
        return
    store.set_state(KEEPS_CLEANED, None)
    for week in all_weeks(store):
        if week.start in weeks and not is_past(week, today) and store.schedule(week.start) is not None:
            try:
                solve_week(store, week, today, now=now)
            except RuntimeError:
                log.exception("Re-planning a week after its old keeps came off failed")


def rearrange(store: Store, week: Week, today: date, now: datetime | None = None) -> Schedule:
    """Week ⋯ → Let the planner rearrange this week (MAZ-474): every keep on a day still open comes off, with Undo
    under Changes the app made (`undo_choice`), and the week is re-planned."""
    edits = store.edits(week.start)
    first_open = max(0, (today - week.start).days)
    if not edits.can_rearrange(first_open):
        raise ValueError("nothing kept")
    edits.rearrange(first_open)
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)


def reset_edits(store: Store, week: Week, today: date, now: datetime | None) -> tuple[WeekEdits, WeekEdits]:
    """The week's edits, and what Reset this week would leave of them (`WeekEdits.reset`)."""
    settings, edits, schedule = store.settings(), store.edits(week.start), store.schedule(week.start)
    first_open = max(week.first_day, min(7, (today - week.start).days))
    opens = opens_at(week, today, now.astimezone(athlete_zone(store, now)) if now is not None and now.tzinfo else now)
    if first_open != (today - week.start).days:
        opens = 0
    done, over = set(), set()
    if schedule is not None:
        actuals = actuals_for(store, schedule, today)
        done = {p.session.id for p in schedule.placements if actuals.session(p).done}
        over = done | {p.session.id for p in schedule.placements if (p.day, first_minute(p)) < (first_open, opens)}
    return edits, edits.reset(settings, first_open, opens, over, done)


def resettable(store: Store, week: Week, today: date, now: datetime | None = None) -> bool:
    """Whether Reset this week has anything to clear: a draft, or anything the athlete changed that is still ahead."""
    if is_past(week, today) or store.schedule(week.start) is None:
        return False
    if store.draft(week.start) is not None:
        return True
    edits, after = reset_edits(store, week, today, now)
    edits.choices = [c for c in edits.choices if c.action != "reset"]
    return edits != after


def reset_week(store: Store, week: Week, today: date, now: datetime | None = None) -> Schedule:
    """Week ⋯ → Reset this week: everything the athlete changed this week that is still ahead comes off, an open draft
    too, and the week is planned afresh, as the app would on its own. What the rules changed stays, with the days that
    are over and the sessions done. One row under Changes the app made, with Undo (`undo_choice`)."""
    if not resettable(store, week, today, now):
        raise ValueError("nothing to reset")
    before, after = reset_edits(store, week, today, now)
    row, schedule = store.draft(week.start), store.schedule(week.start)
    # An earlier reset's row goes: this one's Undo brings it back with the rest.
    after.choices.append(
        Choice(
            session="",
            action="reset",
            before=before.model_dump(mode="json"),
            draft=row[0] if row else None,
            placed_before=[Keep.of(p) for p in schedule.placements] if schedule else [],
        )
    )
    store.save_edits(week.start, after)
    store.delete_draft(week.start)
    return after_week_edit(store, week, today, now, afresh=True)


def _undo_reset(store: Store, week: Week, c: Choice, today: date, now: datetime | None) -> Schedule:
    """Undo of Reset this week: the athlete's changes and draft as they were, with what the rules changed since."""
    if resettable(store, week, today, now):
        raise ValueError("The week has changed since the reset, so it can't be undone.")
    edits = WeekEdits.model_validate(c.before or {})
    since = [x for x in store.edits(week.start).changes if edits.change(x.key) is None]
    edits.changes.extend(since)
    store.save_edits(week.start, edits)
    first_open = max(0, (today - week.start).days)
    places = {k.session: k.pin for k in c.placed_before if k.weekday >= first_open}
    schedule = after_week_edit(store, week, today, now, previous=places_of(places), hold=places)
    if c.draft is not None:
        store.save_draft(week.start, c.draft, None, None)
    return schedule


def places_of(pins: dict[str, Pin]) -> dict[str, tuple[int, str]]:
    """The day and window of each place an Undo puts sessions back at, to keep the week stable around."""
    return {sid: pin.place for sid, pin in pins.items()}


def after_week_edit(
    store: Store,
    week: Week,
    today: date,
    now: datetime | None = None,
    previous: dict[str, tuple[int, str]] | None = None,
    hold: dict[str, Pin] | None = None,
    afresh: bool = False,
) -> Schedule:
    """Re-solve the edited week, then the next one, whose Monday depends on this Sunday. ``previous`` overrides
    where the week is kept stable around (Undo of days away: where sessions were before the trip) and ``hold`` puts
    them back at those exact places whenever they can (`planner.plan_week`); ``afresh`` keeps it around nothing (Reset
    this week).

    A past week that was never planned keeps its edits but is not solved.
    """
    if is_past(week, today) and store.schedule(week.start) is None:
        return unplanned(week)
    schedule = solve_week(store, week, today, now=now, previous=previous, hold=hold, afresh=afresh)
    following = week_at(store, week.start + timedelta(days=7))
    if following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today, now=now)
    return schedule


# Settings that change how the plan reads (targets, units, the race's name), never where a session goes. A change to
# them alone re-solves nothing, unless the week's sessions change (thresholds can move the split toward the leg
# furthest behind a goal time, `races.RaceType.weaker`). The race's name is on race day: only the race week re-solves.
SHOWN_ONLY = frozenset(
    {
        "race_name",
        "distance_unit",
        "temperature_unit",
        "ftp_w",
        "threshold_hr",
        "run_threshold_s_per_km",
        "swim_css_s_per_100m",
        "thresholds_updated",
        "threshold_dates",
        "threshold_history",
        "course",  # the race estimate; like the thresholds, it can move the split toward a leg
        "body_fat_percent",
        "pool",
        "saved_places",
        "route_streets",
        "sweat_test",
        "readiness",
        "adaptation",
    }
)
# A settings save re-solves this many weeks from the current one before the page comes back; the rest follow in the
# background (`replan_rest`), so a save takes a few seconds whatever the season's length.
REPLAN_NOW_WEEKS = 2
_generation = itertools.count(1)
# What the workouts' targets are worked out from. Changing them re-solves nothing, so the watch is told apart
# (`TARGETS_CHANGED`, read by `send_workouts`).
TARGET_FIELDS = ("ftp_w", "threshold_hr", "run_threshold_s_per_km", "swim_css_s_per_100m", "pool")
TARGETS_CHANGED = "targets_changed_at"


@dataclass
class _Replan:
    """A store's background re-plan: the latest save's number, and the weeks it hasn't reached yet (a later save
    takes them over)."""

    latest: int = 0
    pending: set[date] = field(default_factory=set)


_replans: weakref.WeakKeyDictionary[Store, _Replan] = weakref.WeakKeyDictionary()


def weeks_to_replan(store: Store, old: Settings | None, new: Settings, today: date) -> list[Week]:
    """The weeks not over yet that a settings change from ``old`` to ``new`` can change, in order: every one, unless
    only `SHOWN_ONLY` settings changed and no week's sessions did. The races on the way to the main one change only
    the weeks they reach (`_raced_weeks`)."""
    if old is not None and old.tune_ups != new.tune_ups:
        raced = _raced_weeks(store, old, new, today)
        same = old.model_copy(update={"tune_ups": new.tune_ups})
        kept = same.model_copy(update={"finished_weeks": new.finished_weeks})
        # A week that finished since the last save is kept as it was: that alone changes no week ahead.
        ahead = [w for w in season(new) if not is_past(w, today)]
        same = kept if [w for w in season(same) if not is_past(w, today)] == ahead else same
        rest = weeks_to_replan(store, same, new, today)
        return sorted({w.start: w for w in [*raced, *rest]}.values(), key=lambda w: w.start)
    weeks = [w for w in season(new) if not is_past(w, today)]
    if old is not None and (old.run_resumes, old.priorities) != (new.run_resumes, new.priorities):
        same = {k: getattr(new, k) for k in ("run_resumes", "priorities", "finished_weeks")}
        if old.model_copy(update=same) == new:
            # Only the weeks with another split or other running, and the week after each, whose Monday follows on
            # from its Sunday.
            before = {w.start: w for w in season(old)}
            changed = [w != before.get(w.start) for w in weeks]
            return [w for i, w in enumerate(weeks) if changed[i] or (i and changed[i - 1])]
    if old is None or old.model_dump(exclude=SHOWN_ONLY) != new.model_dump(exclude=SHOWN_ONLY):
        # With several plans the athlete's settings are every plan's: each one's weeks.
        return [w for w in all_weeks(store, new) if not is_past(w, today)]
    if [(w.start, w.hours, w.phase) for w in season(old)] != [(w.start, w.hours, w.phase) for w in season(new)]:
        return weeks
    for i, w in enumerate(weeks):
        edits = store.edits(w.start)
        if week_sessions(old, w, edits) != week_sessions(new, w, edits):
            return weeks[i:]
    return (
        [w for w in weeks if w.race_week and store.schedule(w.start) is not None]
        if old.race_name != new.race_name
        else []
    )


def _raced_weeks(store: Store, old: Settings, new: Settings, today: date) -> list[Week]:
    """The weeks not over yet that a change to the races on the way changes: those whose hours, sessions, events or
    lighter days it does, and the week after each, whose Monday follows on from its Sunday."""
    old = new.model_copy(update={"tune_ups": old.tune_ups})
    before, weeks = {w.start: w for w in season(old)}, [w for w in season(new) if not is_past(w, today)]

    def held(settings: Settings, week: Week):
        edits = store.edits(week.start)
        return (
            week,
            week_sessions(settings, week, edits),
            fixed_events(settings, week, edits),
            light_days(settings, week.start),
        )

    changed = [i for i, w in enumerate(weeks) if held(old, before[w.start]) != held(new, w)]
    return [w for i, w in enumerate(weeks) if i in changed or i - 1 in changed]


def after_settings_change(
    store: Store,
    today: date,
    now: datetime | None = None,
    old: Settings | None = None,
    later=None,
    through: date | None = None,
) -> int:
    """Re-plan after a settings change from ``old`` (None: any change): re-solve the weeks it can change, in order.

    With ``later`` (a function that runs a callable after the response, like FastAPI's background tasks), only the
    first REPLAN_NOW_WEEKS re-solve now, and those up to the week of ``through``, and the rest in the background
    (`replan_rest`). Returns how many weeks it re-solves in all.
    """
    state = _replans.setdefault(store, _Replan())
    state.latest = generation = next(_generation)
    settings = store.settings()
    if old is not None and any(getattr(old, k) != getattr(settings, k) for k in TARGET_FIELDS):
        store.set_state(TARGETS_CHANGED, (now or datetime.now(UTC)).isoformat())
    weeks = weeks_to_replan(store, old, settings, today)
    # Weeks an earlier save's background re-plan hadn't reached yet, which this one takes over.
    left = [w for w in all_weeks(store) if w.start in state.pending and not is_past(w, today)]
    weeks = sorted({w.start: w for w in [*weeks, *left]}.values(), key=lambda w: w.start)
    count = max(REPLAN_NOW_WEEKS, sum(through is not None and w.start <= through for w in weeks))
    first, rest = (weeks[:count], weeks[count:]) if later is not None else (weeks, [])
    state.pending = {w.start for w in rest}
    for week in first:
        solve_week(store, week, today, now=now)
    if rest:
        later(replan_rest, store, [w.start for w in rest], today, now, generation)
    return len(weeks)


class NotApplied(Exception):
    """A settings save whose re-plan failed: the settings and the weeks went back to how they were."""


class DoesNotFit(NotApplied):
    """A save whose weeks the caller didn't want as they came out: all went back to how it was."""


def finish_pending(store: Store, until: date, today: date, now: datetime | None = None) -> None:
    """Re-solve now the weeks before ``until`` that an earlier save's background re-plan hasn't reached yet."""
    with _solving:
        state = _replans.setdefault(store, _Replan())
        for monday in sorted(m for m in state.pending if m < until):
            week = week_at(store, monday)
            try:
                if week is not None and not is_past(week, today):
                    solve_week(store, week, today, now=now)
            except Exception as e:
                raise NotApplied(str(e)) from e
            state.pending.discard(monday)


def settings_refusal(store: Store, new: Settings) -> str | None:
    """Why the settings can't be saved as ``new``, or None: with several plans, they would leave a plan after the
    primary without room in the athlete's weekly hours (`plans.room_refusal`: the top of the hours range lowered,
    the primary plan's dates or size changed). Where a plan already has no room, only a save that leaves it fewer
    hours than it had is refused (`plans.room`): one that changes nothing about that, or gives it more, never is."""
    found = store.plans()
    mine = store.settings_plan(found)
    if len(plans.active(found)) < 2 or mine is None or not mine.active:
        return None
    changed = [plans.with_settings(p, new) if p.id == mine.id else p for p in found]
    return plans.room_refusal(changed, new, was=plans.room(found, store.settings()))


def fits(store: Store, changed: list[plans.Plan], athlete: Settings, what: str) -> bool:
    """Whether a change nobody asked for (``what``: a figure measured again after a sync, an open-ended plan planned
    ahead again) leaves every plan room in the athlete's hours (`plans.room_refusal`), or, where one already has
    none, at least the hours it had. One that doesn't is left out, and the log says why, in the words a refused
    change of the athlete's own gets."""
    why = plans.room_refusal(changed, athlete, was=plans.room(store.plans(), store.settings()))
    if why is None:
        return True
    log.warning("%s is left as it was: %s", what, why)
    return False


def save_and_replan(
    store: Store,
    old: Settings,
    new: Settings,
    today: date,
    now: datetime | None = None,
    later=None,
    over: Collection[Week] = (),
    fits: Callable[[], bool] | None = None,
    through: date | None = None,
) -> int:
    """Store ``new`` and re-plan the weeks it changes (`after_settings_change`), after those of ``over``, or nothing
    at all: if a week fails to solve, the settings, every week already re-solved and the background re-plan go back to
    how they were, and `NotApplied` is raised. A save never leaves settings stored with weeks solved for the old ones.
    The plans go back with them, so a failed save never leaves a plan changed. A save that would leave a plan
    without room in the athlete's hours is refused before anything is stored (`plans.Refused`, `settings_refusal`).
    ``fits`` looks at the weeks re-solved now, those up to ``through`` at least: when it says no, all goes back the
    same way and `DoesNotFit` is raised. Returns how many weeks it re-solves."""
    with _solving:
        keep_plans_finished(store, today)
        if (why := settings_refusal(store, new)) is not None:
            raise plans.Refused(why)
        schedules = store.schedules()
        state = _replans.setdefault(store, _Replan())
        latest, pending = state.latest, set(state.pending)
        plans_were, settings_were, mine_was = store.plans(), store.settings(), store.state(SETTINGS_PLAN)
        store.save_settings(new)
        try:
            for week in over:  # days off ill or injured on weeks that are over: they weren't missed
                solve_week(store, week, today, now=now)
            count = after_settings_change(store, today, now, old=old, later=later, through=through)
            if fits is not None and not fits():
                raise DoesNotFit("the weeks can't fit it")
            return count
        except Exception as e:
            if not isinstance(e, DoesNotFit):
                log.exception("Re-planning after a settings change failed: the change is undone")
            store.restore_plans(plans_were, settings_were, mine_was)
            for monday, schedule in store.schedules().items():
                if monday not in schedules:
                    store.delete_schedule(monday)
                elif schedule != schedules[monday]:
                    store.save_schedule(schedules[monday])
            state.latest, state.pending = latest, pending
            if pending and later is not None:
                # The earlier save's background re-plan stopped when this one started: it picks up again.
                state.latest = generation = next(_generation)
                later(replan_rest, store, sorted(pending), today, now, generation)
            if isinstance(e, DoesNotFit):
                raise
            raise NotApplied(str(e)) from e


def replan_rest(store: Store, mondays: list[date], today: date, now: datetime | None, generation: int) -> None:
    """Re-solve the rest of the season after a settings save, in order. A later save takes over: this one stops, and
    the later one re-solves from its own first week on. Each week is looked up and solved under one lock, so a change
    made meanwhile (a priority) is never overwritten with the week as it was, and one solved since is left alone."""
    state = _replans.setdefault(store, _Replan())
    try:
        for monday in mondays:
            with _solving:
                if generation != state.latest:
                    return
                if monday not in state.pending:  # solved since (`finish_pending`)
                    continue
                week = week_at(store, monday)
                if week is not None and not is_past(week, today):
                    solve_week(store, week, today, now=now)
                state.pending.discard(monday)
    except Exception:
        log.exception("Re-planning the rest of the season after a settings change failed")


def replan_later(
    store: Store, mondays: Collection[date], solved: Collection[date], today: date, now: datetime | None, later
) -> None:
    """Re-solve ``mondays`` in the background (``later``), with what an earlier save's re-plan has left, but for the
    weeks just ``solved``: for a change whose first weeks are stored already (`proposals.apply`)."""
    with _solving:
        state = _replans.setdefault(store, _Replan())
        state.pending = (state.pending | set(mondays)) - set(solved)
        state.latest = generation = next(_generation)
        later(replan_rest, store, sorted(state.pending), today, now, generation)


# Days off ill or injured (`breaks.py`): started, ended and undone from Today and the Week page


def start_break(
    store: Store,
    kind: BreakKind,
    start: date,
    sports: list[str],
    today: date,
    now: datetime | None = None,
    later=None,
) -> TrainingBreak:
    """The athlete is ill or injured from ``start`` (today, or a day in the last weeks): what is planned on the days
    off comes off through next week (`breaks.horizon`), and the plan after it eases back in. A ValueError says what is
    wrong with it, in words for the form."""
    settings = store.settings()
    latest = max(settings.breaks, key=lambda b: b.start, default=None)
    if latest is not None and latest.end is None:
        raise ValueError("You're already marked as ill or injured.")
    if not today - timedelta(days=breaks.MAX_BACK_DAYS) <= start <= today:
        raise ValueError("Pick today or a day in the last four weeks.")
    if start < settings.plan_start:
        raise ValueError("Your plan hadn't started yet that day.")
    if start > settings.race_date:
        over = "The race is over" if has_race(settings) else "Your plan is over"
        raise ValueError(f"{over}, so there is no training to take off.")
    if latest is not None and start < breaks.back(latest):
        raise ValueError(f"You were already off until {breaks.back(latest):%B} {breaks.back(latest).day}.")
    b = TrainingBreak(kind=kind, start=start, through=breaks.horizon(today), sports=sports)
    _change_breaks(store, [*settings.breaks, b], today, now, later, opened=b, since=start)
    return b


def end_break(store: Store, back: date, today: date, now: datetime | None = None, later=None) -> None:
    """The athlete is back from ``back``: the first day with training again, eased in (`breaks.full_from`)."""
    settings = store.settings()
    b = breaks.current(settings, today)
    if b is None or b.end is not None:
        raise ValueError("You're not marked as ill or injured any more.")
    if back <= b.start:
        raise ValueError(f"Pick a day after {b.start:%B} {b.start.day}, your first day off, or use Undo.")
    if back > b.through + timedelta(days=1):
        raise ValueError(f"Pick a day up to {b.through:%B} {b.through.day}.")
    ended = b.model_copy(update={"end": back, "said": today})
    _change_breaks(store, [ended if x.id == b.id else x for x in settings.breaks], today, now, later, since=back)


def undo_break(store: Store, today: date, now: datetime | None = None, later=None) -> None:
    """Undo of the latest step: while the break is on, it never happened, and its weeks go back to how they were;
    once it ended, the end comes off and it is on again."""
    settings = store.settings()
    b = breaks.current(settings, today)
    if b is None:
        raise ValueError("There is nothing to undo any more.")
    if b.end is not None:
        since = b.end
        again = b.model_copy(update={"end": None, "said": None, "through": breaks.horizon(today)})
        kept = [again if x.id == b.id else x for x in settings.breaks]
        _change_breaks(store, kept, today, now, later, opened=again, since=since)
        return
    _change_breaks(store, [x for x in settings.breaks if x.id != b.id], today, now, later, undone=b, since=b.start)


def extend_break(store: Store, today: date, now: datetime | None = None, later=None) -> bool:
    """A break still on takes off next week too once a new week starts (`breaks.horizon`). Whether it did: not where
    that would leave a plan without room in the weekly hours (`settings_refusal`), which the log says."""
    settings = store.settings()
    b = breaks.current(settings, today) if store.is_set_up() else None
    if b is None or b.end is not None or b.through >= breaks.horizon(today):
        return False
    longer = b.model_copy(update={"through": breaks.horizon(today)})
    since = b.through + timedelta(days=1)
    kept = [longer if x.id == b.id else x for x in settings.breaks]
    try:
        _change_breaks(store, kept, today, now, later, opened=longer, since=since)
    except plans.Refused as e:
        # Nobody asked for this change, and it runs as a page opens: one the plans' rules don't take is left out.
        log.warning("The days off aren't taken through next week yet: %s", e)
        return False
    return True


def _change_breaks(
    store: Store,
    changed: list[TrainingBreak],
    today: date,
    now: datetime | None,
    later,
    *,
    since: date,
    opened: TrainingBreak | None = None,
    undone: TrainingBreak | None = None,
) -> None:
    """Store the breaks and re-plan every week from the one of ``since``: the weeks ``opened`` covers first keep how
    they were (`Paused`), and ``undone``'s go back to that. The weeks that are over too, since what was on their days
    off wasn't missed. All of it or nothing (`save_and_replan`)."""
    with _solving:
        old = store.settings()
        edits_were = {}
        drafts_were = {}
        over: list[Week] = []
        weeks = [w for w in all_weeks(store) if w.start >= monday_of(since)]
        for w in weeks:
            # A week never opened yet is planned first, as it would have been without the break.
            if opened is not None and w.start <= opened.through and not is_past(w, today):
                if store.schedule(w.start) is None:
                    solve_week(store, w, today, now=now)
        schedules = {w.start: s for w in weeks if (s := store.schedule(w.start)) is not None}
        try:
            for w in weeks:
                schedule, edits = schedules.get(w.start), store.edits(w.start)
                if schedule is None:
                    continue
                if opened is not None and w.start <= opened.through and edits.paused_for(opened.id) is None:
                    edits_were[w.start] = edits.model_copy(deep=True)
                    draft = drafts_were[w.start] = store.draft(w.start)
                    actuals = actuals_for(store, schedule, today)
                    done = [p.session.id for p in schedule.placements if actuals.session(p).done]
                    week = json.loads(_schedule_to_json(schedule))
                    edits.paused.append(
                        Paused(break_id=opened.id, week=week, done=done, draft=draft[0] if draft else None)
                    )
                    store.save_edits(w.start, edits)
                    store.delete_draft(w.start)
                elif undone is not None and (was := edits.paused_for(undone.id)) is not None:
                    edits_were[w.start] = edits.model_copy(deep=True)
                    edits.paused = [p for p in edits.paused if p.break_id != undone.id]
                    store.save_edits(w.start, edits)
                    # The re-plan starts from the week as it was, with the days since then as they went. An event from
                    # the athlete's calendar that they hid in the meantime stays out of it.
                    hidden = {i.key for i in edits.calendar_hidden} - {f.calendar for f in schedule.fixed}
                    before = _schedule_from_json(json.dumps(was.week))
                    fixed = [f for f in before.fixed if f.calendar not in hidden]
                    store.save_schedule(replace(before, fixed=fixed))
                    if was.draft is not None and not is_past(w, today):
                        drafts_were[w.start] = store.draft(w.start)
                        store.save_draft(w.start, was.draft, None, None)
            new = keep_finished_weeks(old, old, today, store.schedules().keys())
            finished = [
                f.model_copy(update={"hours": f.sized, "sized": None}) if f.sized else f
                for f in new.finished_weeks
                # Without the break, the weeks it covered after its first are planned as if it never was.
                if undone is None or f.start <= undone.start
            ]
            new = new.model_copy(update={"breaks": changed, "finished_weeks": finished})
            new = _finished_with_breaks(new)
            over = [w for w in all_weeks(store, new) if w.start in schedules and is_past(w, today)]
            save_and_replan(store, old, new, today, now, later, over=over)
        except Exception:
            for monday, edits in edits_were.items():
                store.save_edits(monday, edits)
                if monday in schedules:
                    store.save_schedule(schedules[monday])
            for monday, row in drafts_were.items():
                if row is None:
                    store.delete_draft(monday)
                else:
                    store.save_draft(monday, *row)
            raise


def _finished_with_breaks(settings: Settings) -> Settings:
    """The finished weeks' hours with the days off that fall in them now: ``sized`` keeps what they were planned at."""
    race = race_type(settings)
    out = []
    for f in settings.finished_weeks:
        if breaks.touching(settings, f.start):
            sport = Sport(f.priority) if f.priority else None
            shares = race.shares(settings, Phase(f.phase), sport, f.priority_points)
            left = sum(x * breaks.share(settings, f.start, s.value) for s, x in shares.items())
            f = f.model_copy(update={"hours": round(f.hours * left * 2) / 2, "sized": f.hours})
        out.append(f)
    return settings.model_copy(update={"finished_weeks": out})


# Rules that change the plan (`adaptation.py`)


def adapt(store: Store, today: date, now: datetime | None = None) -> list[date]:
    """Run the rules on this week and the next, and re-plan the weeks they change. Returns those Mondays.

    Runs after every sync and import. Each rule acts at most once per week and session.
    """
    settings = store.settings()
    week = week_at(store, monday_of(today))
    schedule = store.schedule(week.start) if week is not None else None
    if week is None or schedule is None:
        return []
    edits = store.edits(week.start)
    following = week_at(store, week.start + timedelta(days=7))
    next_edits = store.edits(following.start) if following is not None else None
    actions = adaptation.evaluate(
        settings,
        week,
        schedule,
        actuals_for(store, schedule, today),
        edits,
        following,
        next_edits,
        adaptation.signals(store, today),
    )
    if not actions:
        return []
    by_week = defaultdict(list)
    for a in actions:
        by_week[a.week_start].append(a.change)
    for monday, changes in by_week.items():
        changed = edits if monday == week.start else next_edits
        assert changed is not None
        changed.changes.extend(changes)
        store.save_edits(monday, changed)
        log.info("Plan adapted for the week of %s: %s", monday, ", ".join(c.key for c in changes))
    if week.start in by_week:
        schedule = after_week_edit(store, week, today, now)
        # A test this re-plan postponed with no later day left in the week goes into next week.
        carried = adaptation.carried_tests(week, schedule, edits, following, next_edits)
        if carried and following is not None and next_edits is not None:
            next_edits.changes.extend(a.change for a in carried)
            store.save_edits(following.start, next_edits)
            log.info("Tests postponed into the week of %s: %s", following.start, [a.change.key for a in carried])
            by_week[following.start] += [a.change for a in carried]
            if store.schedule(following.start) is not None:
                solve_week(store, following, today, now=now)
    elif following is not None and store.schedule(following.start) is not None:
        solve_week(store, following, today, now=now)
    return sorted(by_week)


def remeasure_after_sync(store: Store, today: date, now: datetime | None = None) -> bool:
    """Measure the athlete's recent training again after a sync or import, while the plan hasn't started or is in
    its first week, or once when the plan has started without a figure (as a settings save does,
    `with_starting_volume`), and re-plan if the weeks change. Finished weeks stay as they were; the weeks still to
    plan start from the figure. After that the plan keeps it. An override in Settings always wins: the new figure is
    stored, for Settings to show, but the weeks don't change. Returns whether the figure changed."""
    if not store.is_set_up():
        return False
    current = store.settings()
    found = store.plans()
    mine = store.settings_plan(found)
    if mine is not None and not mine.active:
        # The settings hold a plan that is paused or ended: there is nothing of it to measure for.
        return _remeasure_other_plans(store, today, now)
    measured = with_starting_volume(store, current, current, today)
    if measured.starting_volume == current.starting_volume:
        return _remeasure_other_plans(store, today, now)
    replan = season(measured) != season(current)
    if replan:
        measured = keep_finished_weeks(current, measured, today, store.schedules().keys())
        # The settings' plan, when active, is the primary one, which is sized from the settings: the measured ones.
        if not fits(store, found, measured, "The recent training measured again after a sync"):
            return _remeasure_other_plans(store, today, now)
    store.save_settings(measured)
    log.info("Recent training measured again after a sync: %s", measured.starting_volume)
    if replan:
        after_settings_change(store, today, now)
    _remeasure_other_plans(store, today, now)
    return True


def _remeasure_other_plans(store: Store, today: date, now: datetime | None = None) -> bool:
    """`remeasure_after_sync` for the active plans other than the one the settings hold. Whether a figure changed."""
    found = store.plans()
    if _one_plan(found):
        return False
    mine = store.settings_plan(found)
    sized = plans.all_settings(found, store.settings())
    changed = []
    for p in found:
        if p.active and (mine is None or p.id != mine.id):
            measured = with_starting_volume(store, sized[p.id], sized[p.id], today)
            if measured.starting_volume != sized[p.id].starting_volume:
                kept = keep_finished_weeks(sized[p.id], measured, today, store.schedules().keys())
                p = p.model_copy(update={"own": {**p.own, **plans.own_of(kept)}})
        changed.append(p)
    if changed == found or not fits(store, changed, store.settings(), "A plan's recent training measured again"):
        return False
    store.save_plans(changed)
    after_settings_change(store, today, now)
    return True


def adapt_after_sync(store: Store, today: date, now: datetime | None = None) -> None:
    """After every sync and import: the starting fitness measured again while the plan is new
    (`remeasure_after_sync`), then `adapt`, logging instead of failing the sync or import that ran it."""
    try:
        extend_break(store, today, now)
    except Exception:
        log.exception("Taking next week off for a break still on failed")
    try:
        remeasure_after_sync(store, today, now)
    except Exception:
        log.exception("Measuring recent training after a sync failed")
    try:
        resume_running(store, today, now)
    except Exception:
        log.exception("Going on from the running done failed")
    try:
        adapt(store, today, now)
    except Exception:
        log.exception("The rules that adapt the plan failed")
    try:
        gather(store, store.settings(), today)  # reads the new recordings now rather than on the next visit to Today
    except Exception:
        log.exception("Reading the last key sessions failed")


def recent_leg_sets(store: Store, today: date) -> dict[date, float]:
    """The imported leg sets that can still tire a session to come: yesterday's and today's."""
    return leg_sets_done(store, today - timedelta(days=1), today)


def replan_leg_sets(store: Store, was: dict[date, float], today: date, now: datetime | None = None) -> None:
    """After a strength import: re-plan this week when it changed yesterday's or today's leg sets (``was`` before it),
    so tired legs are weighed and asked about (`solver._tired_legs`). Logs instead of failing the import."""
    if recent_leg_sets(store, today) == was:
        return
    week = week_at(store, monday_of(today))
    if week is None or store.schedule(week.start) is None:
        return
    try:
        after_week_edit(store, week, today, now)
    except Exception:
        log.exception("Re-planning after a strength import failed")


def adapt_after_log(store: Store, today: date, now: datetime | None = None) -> None:
    """After a session is logged by hand: the rules that change the plan, as after a sync (`adapt`), logging instead
    of failing the log."""
    try:
        resume_running(store, today, now)
    except Exception:
        log.exception("Going on from the running done failed after a log")
    try:
        adapt(store, today, now)
    except Exception:
        log.exception("The rules that adapt the plan failed after a log")


def _changed_for_test(schedule: Schedule, session: str) -> bool:
    """Whether the plan switched or dropped strength ``session`` for a threshold test."""
    placed = any(p.session.id == session and p.session.switched_from for p in schedule.placements)
    return placed or session in schedule.test_drops


def undo(store: Store, week: Week, key: str, today: date, now: datetime | None = None) -> Schedule:
    """Undo one change the app made to the week (a row of "Changes the app made"), then re-plan.

    A weather move or a missed session moved elsewhere goes back where it was, and stays there through later
    re-solves. A rule's change is marked undone, so the rule doesn't act again on that week.
    """
    if key.startswith("priority-"):
        try:
            start = date.fromisoformat(key.removeprefix("priority-"))
        except ValueError:
            raise ValueError("no such change") from None
        end_priority(store, today, start, now)
        return week_schedule(store, week_at(store, week.start) or week, today, now)
    if key.startswith("running-"):
        try:
            start = date.fromisoformat(key.removeprefix("running-"))
        except ValueError:
            raise ValueError("no such change") from None
        undo_run_resume(store, today, start, now)
        return week_schedule(store, week_at(store, week.start) or week, today, now)
    edits = store.edits(week.start)
    schedule = store.schedule(week.start)
    if key.startswith("commute-"):
        day = key.removeprefix("commute-")
        if not day.isdigit() or int(day) not in edits.commute_off:
            raise ValueError("no such change")
        edits.commute_off = [d for d in edits.commute_off if d != int(day)]
        edits.commute_skipped.pop(int(day), None)
    elif key.startswith("muscles-"):
        # Strength switched or dropped for a threshold test: it stays as planned (`planner.strength_versions`).
        session = key.removeprefix("muscles-")
        if schedule is None or not _changed_for_test(schedule, session) or session in edits.as_planned:
            raise ValueError("no such change")
        edits.as_planned = [*edits.as_planned, session]
    elif key.startswith("weather-") and schedule is not None:
        session = key.removeprefix("weather-")
        p = next((p for p in schedule.placements if p.session.id == session and p.weather_change), None)
        if p is None or p.was_day is None or p.was_window is None or p.was_start is None or p.was_indoor is None:
            raise ValueError("no such change")
        edits.keep_session(
            Keep(
                session=session,
                weekday=p.was_day,
                window=p.was_window,
                start=p.was_start,
                indoor=p.was_indoor,
                legs=list(p.was_legs),
                weather_ok=True,
                version=version_of(p.session) if p.day == p.was_day else "",
            )
        )
    else:
        change = edits.change(key)
        if change is None or change.undone:
            raise ValueError("no such change")
        change.undone = True
        if change.kind is ChangeKind.POSTPONE:
            # The test stays where it was when last postponed, as planned: every postponement of it is undone.
            for c in edits.active(ChangeKind.POSTPONE):
                if c.session == change.session:
                    c.undone = True
        if change.kind in (ChangeKind.RETRY, ChangeKind.POSTPONE) and change.session and change.pin is not None:
            edits.keep_session(
                Keep(
                    session=change.session,
                    weekday=change.weekday,
                    window=change.window,
                    start=change.start,
                    indoor=bool(change.indoor),
                )
            )
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)


# Your call (`decisions.py`): the athlete's answers to the week's decisions, as week edits (`planner.Choice`).


def decision_of(schedule: Schedule | None, session: str) -> Decision | None:
    """The week's open decision about a session, or None (answered, or the week changed since)."""
    for d in schedule.decisions if schedule is not None else []:
        if d.get("session") == session:
            return from_dict(d)
    return None


def _placed(schedule: Schedule, session: str) -> Placement | None:
    return next((p for p in schedule.placements if p.session.id == session), None)


def _answer(
    edits: WeekEdits,
    schedule: Schedule,
    d: Decision,
    kind: str,
    index: int | None = None,
    settings: Settings | None = None,
) -> None:
    """Record one answer: keep it where it is, move it to the decision's option at ``index``, free the sessions kept
    in place that leave it no room, or skip it this week. A skip at ``index`` other than the session's own skips what
    tired its legs instead (MAZ-476): the leg strength, or the other activity this week."""
    sid = d.session
    earlier = edits.kept(sid)
    if kind == "skip" and index is not None:
        skips = [o for o in d.options if o.kind == "skip"]
        if not 0 <= index < len(skips):
            raise ValueError("no such choice")
        o = skips[index]
        if o.activity and settings is not None:
            _skip_activity(edits, settings, d.session, o.activity, o.weekday, o.start, o.name, o.cost)
            return
        if o.session:
            edits.skip(o.session, _placed(schedule, o.session), o.name, o.cost)
            return
    if kind == "keep" and not d.dropped:
        p = next((p for p in schedule.placements if p.session.id == sid), None)
        if p is None:
            raise ValueError("no such decision")
        edits.keep_session(Keep.of(p))
        edits.choices.append(
            Choice(session=sid, action="keep", name=d.name, rules=d.rules, weekday=p.day, start=p.start,
                   keep_before=earlier, cost=d.cost)
        )  # fmt: skip
        return
    if kind == "skip" or (kind == "keep" and d.dropped):
        edits.skip(sid, _placed(schedule, sid), d.name, d.cost)
        return
    options = [o for o in d.options if o.kind == kind]
    if index is None or not 0 <= index < len(options):
        raise ValueError("no such choice")
    o = options[index]
    if kind == "move" and o.weekday is not None and o.window and o.start:
        start = parse_clock(o.start)
        # The other session of a cost between two moves instead (MAZ-474: the legs, not the brick).
        moving, name = (o.session, o.name) if o.session else (sid, d.name)
        earlier = edits.kept(moving)
        edits.keep_session(
            Keep(session=moving, weekday=o.weekday, window=o.window, start=start, indoor=o.indoor, version=o.version)
        )
        edits.choices.append(
            Choice(session=moving, action="move", name=name, rules=o.rules, weekday=o.weekday, start=start,
                   keep_before=earlier, cost=o.cost)
        )  # fmt: skip
        return
    if kind == "free" and o.free:
        freed = [k for k in edits.keep if k.session in o.free]
        edits.keep = [k for k in edits.keep if k.session not in o.free]
        edits.choices.append(Choice(session=sid, action="free", name=d.name, freed=freed, cost=o.label))
        return
    raise ValueError("no such choice")


def _skip_activity(
    edits: WeekEdits, settings: Settings, session: str, activity: str, weekday: int, start: str, name: str, cost: str
) -> None:
    """Skip an other activity this week only: its time comes off the week's activities. ``session`` is the one whose
    legs it tired, if that is why."""
    current = occurrences_for(settings, edits)
    gone = next(
        (x for x in current if x.activity == activity and x.weekday == weekday and format_clock(x.start) == start),
        None,
    )
    if gone is None:
        raise ValueError("no such choice")
    usual = edits.activities is None
    edits.activities = [x for x in current if x is not gone]
    edits.choices.append(
        Choice(session=session, action="skip_activity", name=name, weekday=gone.weekday, start=gone.start,
               activity=gone, usual_activities=usual, cost=cost)
    )  # fmt: skip


def _unskip_activity(edits: WeekEdits, settings: Settings, c: Choice) -> None:
    """Undo of a skipped activity: its time back in the week (the usual week again if nothing else changed it)."""
    if c.activity is None:
        return
    current = occurrences_for(settings, edits)
    if not any(c.activity.same_time(x) for x in current):
        current.append(c.activity)
    current.sort(key=lambda x: (x.weekday, x.start))
    usual = occurrences_for(settings, None)
    edits.activities = None if c.usual_activities and current == usual else current


def choose(
    store: Store,
    week: Week,
    session: str,
    kind: str,
    today: date,
    now: datetime | None = None,
    index: int | None = None,
) -> Schedule:
    """The athlete's answer to a decision (Your call), then the week re-planned around it."""
    schedule = store.schedule(week.start)
    # As the page offered them: the moves numbered without those to days now over.
    first_open = max(0, (today - week.start).days)
    d = next((x for x in open_decisions(schedule, first_open) if x.session == session), None)
    if d is None or schedule is None:
        raise ValueError("no such decision")
    edits = store.edits(week.start)
    _answer(edits, schedule, d, kind, index, store.settings())
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)


def accept_all(store: Store, week: Week, today: date, now: datetime | None = None) -> Schedule:
    """Accept all as planned: every open decision kept where it is (a session with no place, skipped), in one
    re-plan."""
    schedule = store.schedule(week.start)
    if schedule is None or not schedule.decisions:
        raise ValueError("no such decision")
    edits = store.edits(week.start)
    for raw in schedule.decisions:
        _answer(edits, schedule, from_dict(raw), "keep")
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)


def skip_while_easing(
    store: Store, week: Week, activity: str, weekday: int, start: str, today: date, now: datetime | None = None
) -> Schedule:
    """Skip an other activity that isn't easy on an easy day of the return from days off (the card on Today and the
    Week page), this week only. The same answer as Your call's skip of an activity: its row on the Week page has
    Undo."""
    edits, settings = store.edits(week.start), store.settings()
    f = next(
        (
            f
            for f in not_easy_ahead(store, week, today, now)
            if not f.calendar and (f.activity, f.day, format_clock(f.start)) == (activity, weekday, start)
        ),
        None,
    )
    if f is None:
        raise ValueError("That activity is over, or isn't in your week any more.")
    _skip_activity(edits, settings, "", activity, weekday, start, f.label, "")
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)


def not_easy_ahead(store: Store, week: Week, today: date, now: datetime | None = None) -> list[FixedEvent]:
    """A week's `planner.not_easy_while_easing` that haven't started, once the athlete has said when they are back."""
    settings, edits = store.settings(), store.edits(week.start)
    b = breaks.current(settings, today)
    if b is None or b.end is None:
        return []
    day = (today - week.start).days
    local = now.astimezone(athlete_zone(store, now)) if now is not None else None
    minute = minute_of(local.time()) if local is not None and local.date() == today else -1
    return [
        f
        for f in not_easy_while_easing(settings, week, edits)
        if f.day > day or (f.day == day and minute_of(f.start) > minute)
    ]


def undo_choice(store: Store, week: Week, index: int, today: date, now: datetime | None = None) -> Schedule:
    """Undo an answer: the session goes back to the planner, asked about again if it still costs the same."""
    edits = store.edits(week.start)
    if not 0 <= index < len(edits.choices):
        raise ValueError("no such change")
    if edits.choices[index].action == "reset":
        return _undo_reset(store, week, edits.choices[index], today, now)
    c = edits.choices.pop(index)
    if c.action in ("keep", "move", "skip"):
        edits.keep = [k for k in edits.keep if k.session != c.session]
        if c.keep_before is not None:
            edits.keep_session(c.keep_before)
    elif c.action == "free":
        for k in c.freed:
            edits.keep_session(k)
    elif c.action == "rearrange":
        for k in c.freed:
            edits.keep_session(k)
        edits.choices[index:index] = c.restored
    elif c.action == "skip_activity":
        _unskip_activity(edits, store.settings(), c)
    store.save_edits(week.start, edits)
    return after_week_edit(store, week, today, now)


# Sessions the athlete adds on top of the plan (`planning/added.py`)


def added_sessions(store: Store, monday: date, settings: Settings | None = None) -> list[Placement]:
    """A week's sessions the athlete added, as placements with their workouts (`added.placements`): what their page,
    Today and the watch read. ``settings``: the week's, when the caller has them."""
    edits = store.edits(monday)
    if not edits.added:
        return []
    settings = settings or week_settings(store.settings(), edits)
    return added_placements(edits.added, week_windows(settings, edits), settings.swim_css_s_per_100m, settings.pool)


def add_session(store: Store, week: Week, added: Added) -> None:
    """Put a session of the athlete's own on the week, at the day and time they chose. Nothing is re-planned: it
    goes into the week's edits and, as something already in the day, into the stored week as it stands. The next
    re-plan, whatever asks for it, goes around it (`planner.fixed_events`)."""
    edits = store.edits(week.start)
    edits.added.append(added)
    store.save_edits(week.start, edits)
    schedule = store.schedule(week.start)
    if schedule is not None:
        fixed = sorted([*schedule.fixed, added_event(added)], key=lambda e: (e.day, e.start))
        store.save_fixed(week.start, fixed)


def remove_added(store: Store, week: Week, added_id: str) -> Added | None:
    """Take a session the athlete added off the week again: the one removed, or None when the week has none by that
    id. Nothing is re-planned."""
    edits = store.edits(week.start)
    found = next((a for a in edits.added if a.id == added_id), None)
    if found is None:
        return None
    edits.added = [a for a in edits.added if a.id != added_id]
    store.save_edits(week.start, edits)
    asked.forget(store, asked.added_name(week.start, added_id))
    schedule = store.schedule(week.start)
    if schedule is not None:
        store.save_fixed(week.start, [f for f in schedule.fixed if f.added != added_id])
    return found
