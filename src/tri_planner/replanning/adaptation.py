"""Rules that change the plan: missed sessions, low readiness, deep fatigue, a fast ramp and under-fuelling.

After each sync the service (`service.adapt`) reads the signals (`signals`), runs the rules (`evaluate`) and
re-plans the weeks they change. Each rule is a pure function returning actions; an action adds one `Change` to a
week's edits, with its reason. The planner applies the changes on every re-solve (`planner.plan_week`), and the
week page lists them under "Changes the app made" with Undo (`rows`). An undone change stays in the edits, so its
rule doesn't act again for that week.

- **Missed session**: a key session with no matching activity by the end of its day moves to the first open window
  that fits; a hard one never onto the long-session day, a red readiness day or the day after one. If none fits,
  it stays missed (dropped).
- **Low readiness**: red today, or yellow or red ``yellow_days`` days running, makes today's hard sessions easy. A
  threshold test is postponed instead: to a later open day of its week, never after red readiness, or, when none
  fits, into next week in place of its sport's hard session (`carried_tests`).
- **Deep fatigue**: form under ``form_floor`` cuts next week's hours by ``fatigue_cut_percent``.
- **Fast ramp**: fitness up more than ``ramp_per_week`` in 7 days holds next week at this week's hours.
- **Under-fuelling**: more than ``low_balance_kcal`` under expenditure on ``low_days`` of the days logged in the last 7
  holds next week at this week's hours and raises its carbohydrate targets a little
  (``nutrition.raised_carbs``). Days with
  nothing logged don't count, and intake not logged for ``nutrition.STALE_INTAKE_DAYS`` days doesn't act.

Days off ill or injured, and the return after them (`breaks.py`), have their own plan: in a week they touch no missed
session is made up and no hours rule acts.

Running that fell behind its plan is the season's, not one week's: `service.resume_running` changes the weeks ahead, and
the row here (`running_row`) says so in each of them.

Weight dropping only warns (the Nutrition page). Thresholds are `Settings.adaptation`. Rules never touch a day that
is over: a missed session only moves into open days, readiness only changes today, and the hours rules change
next week. The science and evidence for each is in docs/training-science.md (Adapting the plan).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time, timedelta

from ..core.settings import AdaptationThresholds, RunResume, Settings, SportPriority
from ..core.wording import format_clock, hours_minutes
from ..planning.actuals import Status, WeekActuals
from ..planning.plan import RUN_RAMP_MIN_STEP, RUN_RAMP_PER_WEEK
from ..planning.planner import Change, ChangeKind, Rule, WeekEdits, adjusted_week
from ..planning.sessions import Sport, Week
from ..planning.trade_offs import MUSCLE_WORDS
from ..planning.week_rules import leg_test, swim_test
from ..planning.week_types import Placement, Schedule
from ..storage.store import Store
from ..training.load import FITNESS_DAYS, load_series, past_load
from ..training.nutrition import LowIntake, under_fuelled
from ..training.readiness import Level, stored

# Why a missed session stays missed.
DROPPED = "It was missed and no other window fits."
DROPPED_HARD = (
    "It was missed, and no open day fits a hard session: it isn't made up on the long-session day or after red "
    "readiness."
)
# Why a key session goes back into the week: missed (nothing synced), or skipped (logged by the athlete).
MISSED_WHY = "It was missed."
SKIPPED_WHY = "You skipped it."
COUNT_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven"}


@dataclass(frozen=True)
class Signals:
    """What the rules read, as of the morning of ``today``."""

    today: date
    # Readiness level per day, for today and the days before it that have one.
    readiness: dict[date, Level]
    # Form at the end of yesterday, and how much fitness rose over the 7 days to yesterday. None until there are
    # enough days of synced training for them to mean something.
    form: float | None = None
    ramp: float | None = None
    # The last 7 days' intake (the days logged, and those well under expenditure) when enough of them were well
    # under for the warning, and the intake is recent (`nutrition.under_fuelled`).
    fuelling: LowIntake | None = None


@dataclass(frozen=True)
class Action:
    """Add ``change`` to the edits of the week starting ``week_start``."""

    week_start: date
    change: Change


# --- The rules -------------------------------------------------------------------------------------------------


def _was(p: Placement) -> str:
    s = p.session
    effort = "" if s.intensity.value == "easy" else f", {s.intensity.value}"
    return f"{_lower(s.name)} ({p.minutes} min{effort})"


def _session_change(rule: Rule, kind: ChangeKind, p: Placement, reason: str) -> Change:
    return Change(
        rule=rule,
        kind=kind,
        reason=reason,
        session=p.session.id,
        weekday=p.day,
        window=p.window,
        start=p.start,
        indoor=p.indoor,
        was=_was(p),
    )


def missed_sessions(week: Week, schedule: Schedule, actuals: WeekActuals, edits: WeekEdits) -> list[Action]:
    """A missed key session goes back into the open days of its week. Other missed sessions stay missed. Nothing is
    made up in a week with days off ill or injured, or while easing back in."""
    if week.paused:
        return []
    actions = []
    for p in schedule.placements:
        if not p.session.key or actuals.session(p).status is not Status.MISSED:
            continue
        why = SKIPPED_WHY if actuals.session(p).log is not None else MISSED_WHY
        change = _session_change(Rule.MISSED, ChangeKind.RETRY, p, why)
        if edits.change(change.key) is None and edits.kept(p.session.id) is None:
            actions.append(Action(week.start, change))
    return actions


def low_reason(readiness: dict[date, Level], today: date, t: AdaptationThresholds) -> str | None:
    """Why today counts as low readiness: red, or yellow or worse ``yellow_days`` days running. None when it doesn't."""
    if readiness.get(today) is Level.RED:
        return "Readiness is red."
    if all(readiness.get(today - timedelta(days=i)) in (Level.YELLOW, Level.RED) for i in range(t.yellow_days)):
        if t.yellow_days == 1:
            return "Readiness is yellow."
        return f"Readiness was yellow {COUNT_WORDS.get(t.yellow_days, t.yellow_days)} days running."
    return None


def low_readiness(
    week: Week, schedule: Schedule, actuals: WeekActuals, edits: WeekEdits, signals: Signals, t: AdaptationThresholds
) -> list[Action]:
    """Red today, or yellow or worse ``yellow_days`` days running: today's hard sessions become easy."""
    day = (signals.today - week.start).days
    if not 0 <= day <= 6:
        return []
    reason = low_reason(signals.readiness, signals.today, t)
    if reason is None:
        return []
    actions = []
    for p in schedule.placements:
        if p.day != day or not (p.session.endurance and p.session.hard) or actuals.session(p).done:
            continue
        # Easing a test off would lose it: it waits for a better day instead.
        kind = ChangeKind.POSTPONE if p.session.test else ChangeKind.EASIER
        change = _session_change(Rule.READINESS, kind, p, reason)
        if edits.change(change.key) is None:
            actions.append(Action(week.start, change))
    return actions


# Phases a test postponed past the end of its week can go into: not Peak, the taper or race week, which keep fresh
# for the race.
CARRY_PHASES = ("Prep", "Base", "Build")


def carried_tests(
    week: Week, schedule: Schedule, edits: WeekEdits, next_week: Week | None, next_edits: WeekEdits | None
) -> list[Action]:
    """A test postponed for low readiness that no later day of its week fits (dropped) goes into next week, in place
    of its sport's hard session, unless next week tests anyway or keeps fresh for the race (`CARRY_PHASES`) or for a
    B race."""
    if next_week is None or next_edits is None or next_week.test or next_week.race_week or next_week.paused:
        return []
    if next_week.phase.value not in CARRY_PHASES or next_week.lighter is not None:  # lighter for a B race
        return []
    dropped = {s.id: s for s in schedule.dropped if s.test}
    actions = []
    for c in edits.active(ChangeKind.POSTPONE):
        s = dropped.get(c.session or "")
        if s is None:
            continue
        change = Change(
            rule=Rule.READINESS,
            kind=ChangeKind.TEST,
            reason=f"Readiness was low on {_day(week.start, c.weekday or 0)}, and no later day last week fit it.",
            sport=s.sport.value,
            was=_lower(s.name),
        )
        if next_edits.change(change.key) is None and all(a.change.key != change.key for a in actions):
            actions.append(Action(next_week.start, change))
    return actions


def _hours_action(
    rule: Rule, next_week: Week | None, next_edits: WeekEdits | None, hours: float, reason: str, carbs: bool = False
) -> list[Action]:
    if (
        next_week is None
        or next_week.race_week
        or next_week.paused
        or next_edits is None
        or next_edits.change(rule.value) is not None
    ):
        return []
    planned = adjusted_week(next_week, next_edits).whole_hours
    if hours >= planned and not carbs:
        return []
    change = Change(rule=rule, kind=ChangeKind.HOURS, reason=reason, hours=round(min(hours, planned), 1), carbs=carbs)
    return [Action(next_week.start, change)]


def _held_at(this_week: Week, next_week: Week | None, next_edits: WeekEdits | None) -> float:
    """The cap that holds next week at this week's hours: none lower than it is when it has no more hours than this
    one already, with the running it holds back left out (`Week.run_held`)."""
    if next_week is None:
        return this_week.whole_hours
    following = adjusted_week(next_week, next_edits)
    if not following.run_held or not following.hours:
        return this_week.whole_hours if this_week.run_held else this_week.hours
    # The two weeks may hold back different amounts: the share next week gives up is of the hours it has.
    return following.whole_hours * min(1.0, this_week.hours / following.hours)


def deep_fatigue(
    next_week: Week | None, next_edits: WeekEdits | None, signals: Signals, t: AdaptationThresholds
) -> list[Action]:
    """Form below the floor: next week's hours are cut."""
    if signals.form is None or signals.form >= t.form_floor or next_week is None or next_edits is None:
        return []
    planned = adjusted_week(next_week, next_edits).whole_hours
    reason = f"Form is {_signed(signals.form)}, under {_signed(t.form_floor)}: fatigue is deep."
    return _hours_action(Rule.FATIGUE, next_week, next_edits, planned * (1 - t.fatigue_cut_percent / 100), reason)


def fast_ramp(
    this_week: Week, next_week: Week | None, next_edits: WeekEdits | None, signals: Signals, t: AdaptationThresholds
) -> list[Action]:
    """Fitness rising too fast: next week holds at this week's hours."""
    if signals.ramp is None or signals.ramp <= t.ramp_per_week or this_week.paused:
        return []
    reason = f"Fitness rose {signals.ramp:.1f} in 7 days, more than {t.ramp_per_week:g}."
    return _hours_action(Rule.RAMP, next_week, next_edits, _held_at(this_week, next_week, next_edits), reason)


def under_fuelling(
    this_week: Week, next_week: Week | None, next_edits: WeekEdits | None, signals: Signals
) -> list[Action]:
    """Well under expenditure on enough of the days logged in the last 7: next week's hours don't go up, its
    carbohydrate does. The reason names the days, as it stays on next week."""
    if signals.fuelling is None or this_week.paused:
        return []
    reason = f"You ate well under what you burned on {signals.fuelling.dated()}."
    return _hours_action(
        Rule.FUELLING, next_week, next_edits, _held_at(this_week, next_week, next_edits), reason, carbs=True
    )


def evaluate(
    settings: Settings,
    week: Week,
    schedule: Schedule,
    actuals: WeekActuals,
    edits: WeekEdits,
    next_week: Week | None,
    next_edits: WeekEdits | None,
    signals: Signals,
) -> list[Action]:
    """Every rule's actions for this week (``week``, as solved in ``schedule``) and the next."""
    t = settings.adaptation
    this_week = adjusted_week(week, edits)
    return [
        *missed_sessions(week, schedule, actuals, edits),
        *low_readiness(week, schedule, actuals, edits, signals, t),
        *carried_tests(week, schedule, edits, next_week, next_edits),
        *deep_fatigue(next_week, next_edits, signals, t),
        *fast_ramp(this_week, next_week, next_edits, signals, t),
        *under_fuelling(this_week, next_week, next_edits, signals),
    ]


# --- Signals ---------------------------------------------------------------------------------------------------


def signals(store: Store, today: date) -> Signals:
    """Readiness, form, the fitness ramp and under-fuelling as of ``today`` (data up to yesterday for load)."""
    settings = store.settings()
    t = settings.adaptation
    days = max(t.yellow_days, 1)
    readiness = {d: r.level for d, r in stored(store, today - timedelta(days=days - 1), today).items() if r.level}
    form = ramp = None
    daily, start, seed = past_load(store, settings, today)
    yesterday = today - timedelta(days=1)
    past = {d: v for d, v in daily.items() if d <= yesterday}
    if start is not None and start <= yesterday and (past or seed):
        series = load_series(past, start, yesterday, projected_after=yesterday, seed=seed)
        # From zero, fitness and fatigue mean something only after the fitness time constant; from the training
        # before the plan (no data source: logged sessions and the plan), straight away.
        if len(series) >= FITNESS_DAYS or seed:
            form = series[-1].form
            ramp = series[-1].fitness - series[-8].fitness if len(series) >= 8 else None
    return Signals(today, readiness, form, ramp, under_fuelled(store, today))


# --- The week page's "Changes the app made" --------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    icon: str
    what: str
    why: str | None
    # The change to undo (`service.undo`), or None when there is nothing to undo.
    undo: str | None


SPORT_NAMES = {Sport.SWIM: "Swimming", Sport.BIKE: "Cycling", Sport.RUN: "Running"}
HOLD_NAMES = {
    Rule.RAMP: "the fast-ramp hold",
    Rule.FUELLING: "the under-fuelling hold",
    Rule.FATIGUE: "the fatigue cut",
}


def hours_rows(week: Week, edits: WeekEdits) -> list[Row]:
    """The week's hours: one row for the outcome of the hours rules acting on it (the change that sets its hours,
    naming any other that no longer matters), a raise in carbohydrate on its own when under-fuelling doesn't set the
    hours, and why the season has the week below the week before. A rule that wouldn't lower the week isn't a cut."""
    out: list[Row] = []
    changes = [c for c in edits.active(ChangeKind.HOURS) if c.hours is not None]
    # A cap is kept to 0.1 h: one that only rounds a held week's hours doesn't lower it (`planner.adjusted_week`).
    own = round(week.whole_hours, 1) if week.run_held else week.hours
    lowering = sorted((c for c in changes if c.hours < own), key=lambda c: c.hours)
    sets = lowering[0] if lowering else None
    if sets is not None:
        hours = round(adjusted_week(week, WeekEdits(changes=[sets])).hours, 1)
        others = [HOLD_NAMES[c.rule] for c in changes if c is not sets and c.rule in HOLD_NAMES]
        why = sets.reason
        if others:
            why += f" {_join(others).capitalize()} no longer {'matters' if len(others) == 1 else 'matter'}."
        if sets.rule is Rule.FATIGUE:
            out.append(Row("heart", f"Hours cut to {hours:g} from {week.hours:g}", why, sets.key))
        elif sets.rule is Rule.FUELLING:
            what = f"Carbohydrate targets raised a little; hours held at {hours:g} instead of {week.hours:g}"
            out.append(Row("nutrition", what, why, sets.key))
        else:
            out.append(Row("season", f"Hours held at {hours:g} instead of {week.hours:g}", why, sets.key))
    for c in changes:
        if c.rule is Rule.FUELLING and c.carbs and c is not sets:
            out.append(Row("nutrition", "Carbohydrate targets raised a little", c.reason, c.key))
    if week.lower_from is not None:
        what = f"Hours down to {week.hours:g} from {week.lower_from:g} last week"
        out.append(Row("season", what, week.lower_why, None))
    return out


def running_row(week: Week, resume: RunResume | None) -> Row | None:
    """The week's running held because it fell behind its plan (`service.resume_running`), or None."""
    if resume is None or not week.run_held or week.run_hours is None or week.paused:
        return None
    now = hours_minutes(round(week.run_hours * 60))
    planned = hours_minutes(round((week.run_hours + week.run_held) * 60))
    ran, weeks = round(resume.ran * 60), COUNT_WORDS.get(resume.weeks, resume.weeks)
    why = f"You ran {hours_minutes(ran)} a week over the last {weeks} weeks" if ran else f"No runs in {weeks} weeks"
    why += (
        f" when this changed, well under the plan. Running builds again by up to {round(RUN_RAMP_PER_WEEK * 100)}% or"
    )
    why += f" {round(RUN_RAMP_MIN_STEP * 60)} min a week. The swim and the bike stay as planned."
    return Row("season", f"Running held at {now} instead of {planned}", why, f"running-{resume.start.isoformat()}")


def priority_row(week: Week, priority: SportPriority | None) -> Row | None:
    """The sport with priority this week (`service.set_priority`), or None."""
    if priority is None or week.priority is None:
        return None
    last = priority.until - timedelta(days=1)
    others = "The time comes from the other sports, and the week is no longer for it."
    what = f"{SPORT_NAMES[week.priority]} has priority until {last:%B} {last.day}"
    return Row("season", what, others, f"priority-{priority.start.isoformat()}")


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def rows(
    week: Week,
    schedule: Schedule,
    edits: WeekEdits,
    weather_icon,
    strength_fixed: bool = False,
    later: dict[str, str] | None = None,
    resume: RunResume | None = None,
    priority: SportPriority | None = None,
) -> list[Row]:
    """Every change the app made to the week that still stands, each with its reason: sessions made easier, then
    weather moves, then the rest (as the Week design lists them, strength changed for a threshold test among them),
    the week's hours last (`hours_rows`). ``later`` says where each test postponed past the end of the week went, by
    session ("to next week", `postponed_later`). ``resume`` is where the week's running goes on from (`running_row`),
    ``priority`` the one that holds this week (`priority_row`)."""
    week_start = week.start
    easier: list[Row] = []
    # The commute days the athlete skipped, and the sessions the weather took off the commute, come first.
    skipped = [
        skip_row(week_start, schedule, day, edits.commute_skipped.get(day, [])) for day in sorted(edits.commute_off)
    ]
    moved = [p for p in schedule.placements if p.weather_change]

    def weather_row(p: Placement) -> Row:
        # The weather moves a swim only out of open water. No Undo: the water stays shut (`planner.water_move`).
        undo = None if p.session.sport is Sport.SWIM else f"weather-{p.session.id}"
        return Row(weather_icon(p.weather_reason), p.weather_change, p.weather_reason, undo)

    first = [weather_row(p) for p in moved if p.was_legs]
    out = [weather_row(p) for p in moved if not p.was_legs]
    placed = {p.session.id: p for p in schedule.placements}
    dropped = {s.id: s for s in schedule.dropped}
    postponed = _postponed(edits)
    for c in edits.active():
        p = placed.get(c.session) if c.session else None
        if c.kind is ChangeKind.POSTPONE and c.session in postponed:
            began, last = postponed.pop(c.session)
            day = _day(week_start, began.weekday or 0)
            if p is not None:
                where = f"{_day(week_start, p.day)} {format_clock(p.start)}"
                what = f"{day}: {_lower(p.session.name)} postponed to {where}"
                out.append(Row("refresh", what, last.reason, last.key))
            elif (s := dropped.get(c.session or "")) is not None:
                where = (later or {}).get(s.id, "")
                what = f"{day}: {_lower(s.name)} postponed{' ' + where if where else ''}"
                out.append(Row("refresh", what, f"{last.reason} {POSTPONED_OUT}", None))
        elif c.kind is ChangeKind.TEST:
            p = next((q for q in schedule.placements if q.session.test and q.session.sport.value == c.sport), None)
            if p is not None:
                why = "as you asked" if c.rule is Rule.PACES else "postponed from last week"
                what = f"{_day(week_start, p.day)}: {_lower(p.session.name)}, {why}"
                out.append(Row("refresh", what, c.reason, c.key))
        elif c.kind is ChangeKind.HARDER and p is not None and p.session.hard and not edits.active(ChangeKind.HOURS):
            what = f"{_day(week_start, p.day)}: {_lower(p.session.name)} {c.extra} min longer, as you asked"
            out.append(Row("refresh", what, c.reason, c.key))
        elif c.kind is ChangeKind.EASIER and p is not None and c.weekday is not None:
            was = (c.was or "").split(" (")[0]
            now = _lower(p.session.name)
            what = f"{_day(week_start, c.weekday)}: {was} became {'an' if now[:1] in 'aeiou' else 'a'} {now}"
            easier.append(Row("heart", what, c.reason, c.key))
        elif c.kind is ChangeKind.RETRY and p is not None and c.weekday is not None:
            name = _lower(p.session.name)
            if p.day == c.weekday:
                what = f"{_day(week_start, c.weekday)}: {name} dropped"
                why = DROPPED_HARD if p.session.endurance and p.session.hard else DROPPED
                if c.reason == SKIPPED_WHY:
                    why = why.replace("It was missed", "You skipped it", 1)
                out.append(Row("x", what, why, None))
            else:
                where = f"{_day(week_start, p.day)} {format_clock(p.start)}"
                out.append(Row("refresh", f"{_day(week_start, c.weekday)}: {name} moved to {where}", c.reason, c.key))
    out += muscle_rows(week_start, schedule, strength_fixed)
    sized = [row for row in (running_row(week, resume), priority_row(week, priority)) if row]
    return skipped + first + easier + out + sized + hours_rows(week, edits)


# Why a postponed test left its week.
POSTPONED_OUT = "No later day this week fits it on fresh legs."


def _postponed(edits: WeekEdits) -> dict[str, tuple[Change, Change]]:
    """Each test postponed for low readiness: the first postponement (its planned day) and the latest (its reason,
    and the one Undo takes back), by session."""
    out: dict[str, tuple[Change, Change]] = {}
    for c in edits.active(ChangeKind.POSTPONE):
        if c.session is None:
            continue
        first = out[c.session][0] if c.session in out else c
        out[c.session] = (first, c)
    return out


def postponed_later(
    week: Week, schedule: Schedule, edits: WeekEdits, weeks: list[Week], next_edits: WeekEdits | None
) -> dict[str, str]:
    """Where each test postponed past the end of ``week`` went, by session, for its row: "to next week" (carried,
    `carried_tests`), "to next week's tests", "to the test week, week 8", or "with no test week left before the
    race"."""
    out: dict[str, str] = {}
    later = [w for w in weeks if w.index > week.index]
    following = later[0] if later else None
    test_week = next((w for w in later if w.test), None)
    for s in schedule.dropped:
        if not s.test or s.id not in {c.session for c in edits.active(ChangeKind.POSTPONE)}:
            continue
        carried = next_edits is not None and any(c.sport == s.sport.value for c in next_edits.active(ChangeKind.TEST))
        if carried:
            out[s.id] = "to next week"
        elif test_week is not None and test_week is following:
            out[s.id] = "to next week's tests"
        elif test_week is not None:
            out[s.id] = f"to the test week, week {test_week.number}"
        else:
            out[s.id] = "with no test week left before the race"
    return out


def muscle_rows(week_start: date, schedule: Schedule, strength_fixed: bool = False) -> list[Row]:
    """Strength the plan changed for a threshold test (`planner.strength_versions`), each with Undo (it then stays
    as planned): switched to muscles the test doesn't use on the test's day or the day before, or dropped when a
    switch didn't fit. "Thursday: strength switched to upper body and core", "The run test is that morning, and
    full-body strength would tire the legs it needs fresh." """
    out: list[Row] = []
    tests = {p.day: p for p in schedule.placements if p.session.test}
    for p in schedule.placements:
        if not p.session.switched_from:
            continue
        # Upper body and core spares a bike or run test's legs, lower body and core a swim test's arms.
        kind = swim_test if p.session.legs else leg_test
        test, when = tests.get(p.day), "that"
        if test is None or not kind(test.session):
            test, when = tests.get(p.day + 1), "the next"
        if test is None or not kind(test.session):
            continue
        when = f"{when} {_part_of_day(test.start)}"
        what = f"{_day(week_start, p.day)}: strength switched to {p.session.part}"
        why = f"The {test.session.sport.value} test is {when}, and {_strength_words(p.session.switched_from)} would "
        why += f"tire {MUSCLE_WORDS[test.session.sport]} it needs fresh."
        out.append(Row("refresh", what, why, f"muscles-{p.session.id}"))
    for s in schedule.dropped:
        day = schedule.test_drops.get(s.id)
        if day is None or day not in tests:
            continue
        test = tests[day].session
        what = f"{_day(week_start, day)}: strength dropped"
        why = f"The {test.sport.value} test is that day, and {_strength_words(s.part)} would tire "
        why += f"{MUSCLE_WORDS[test.sport]} it needs fresh. No other day this week fits it"
        why += ", and your strength program is fixed (Settings)." if strength_fixed else "."
        out.append(Row("x", what, why, f"muscles-{s.id}"))
    return out


def _strength_words(part: str) -> str:
    """ "full-body strength", "lower-body strength", "strength on the legs"."""
    return {
        "full body": "full-body strength",
        "lower": "lower-body strength",
        "upper": "upper-body strength",
        "legs": "leg strength",
        "body weight": "body-weight strength",
    }.get(part, f"{part} strength")


def _part_of_day(at: time) -> str:
    return "morning" if at.hour < 12 else "afternoon" if at.hour < 17 else "evening"


def skip_row(week_start: date, schedule: Schedule, day: int, sessions: list[str]) -> Row:
    """ "Tuesday: you skipped the commute", and where the ``sessions`` that were on it went whole ("The easy run is
    whole on Wednesday at 6:00, outdoors.")."""
    placed = {p.session.id: p for p in schedule.placements}
    said = []
    for p in (placed[sid] for sid in sessions if sid in placed):
        place = "outdoors" if not p.indoor else ("on the treadmill" if p.session.sport.value == "run" else "indoors")
        when = format_clock(p.start) if p.day == day else f"{_day(week_start, p.day)} at {format_clock(p.start)}"
        said.append(f"The {_lower(p.session.name)} is whole {'at ' if p.day == day else 'on '}{when}, {place}.")
    return Row("commute", f"{_day(week_start, day)}: you skipped the commute", " ".join(said), f"commute-{day}")


def _day(week_start: date, day: int) -> str:
    return (week_start + timedelta(days=day)).strftime("%A")


def _lower(name: str) -> str:
    return name[0].lower() + name[1:] if name[:1].isupper() and not name[1:2].isupper() else name


def _signed(x: float) -> str:
    return f"{x:.0f}".replace("-", "−")
