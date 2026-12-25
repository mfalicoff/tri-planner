"""The Season page's "How easy was your training?" (docs/design/screens/season.html, `intensity`): the time done easy,
moderate and hard against the plan's own split, by week and by sport, and easy sessions regularly done too hard.

The done side comes from the readings `aerobic_page.read_job` keeps, never from a FIT file; the rules are
`intensity.py`'s. Weeks are judged with the zones in Settings now.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..core.settings import RacePriority, Settings
from ..planning import plans, workouts
from ..planning.activity import Activity, is_open_water, local_day
from ..planning.plan import is_past, race_pace
from ..planning.planner import stand_ins
from ..planning.races import RaceEffort, has_race
from ..planning.sessions import Intensity, Phase, Session, Week, monday_of
from ..planning.tune_ups import planned
from ..planning.week_types import Schedule
from ..replanning.service import done_by_sport_by_week
from ..sources import hr_zones
from ..sources.macrofactor import without_duplicates
from ..storage.store import Store
from ..training import (
    aerobic,
    intensity,
    load,
    session_weather,
)
from ..training.intensity import SPORTS, EasySession, Split, TooHard, together
from ..training.matching import actuals_for
from ..training.workout_stats import Basis

# The figures and their backing are in docs/training-science.md; keep the two in step.
RECENT_WEEKS = 4  # finished weeks compared at the top
SHOWN_WEEKS = 8  # drawn one by one; every week is in the table
CLEAR = 5  # percentage points from the plan before the page says there is a difference
MIN_COVERED = 0.5  # of the time done, measured
MIN_HOURS = 3  # measured
NAMED = 4  # too hard sessions listed for a sport
NOUNS = {"swim": "swims", "bike": "rides", "run": "runs"}
NAMES = {"swim": "Swim", "bike": "Bike", "run": "Run"}


@dataclass(frozen=True)
class WeekSplit:
    """A week's splits per sport. ``done`` is None for a week still ahead; ``minutes`` is everything swum, ridden and
    run (by sport, a multisport activity's shared out), ``measured`` the part ``done`` comes from."""

    week: Week
    plan: dict[str, Split]
    done: dict[str, Split] | None = None
    minutes: dict[str, float] = field(default_factory=dict)
    measured: dict[str, float] = field(default_factory=dict)
    current: bool = False

    def compared(self, sport: str) -> Split:
        """The plan's split to hold against what was done: none for a sport done without anything to measure it by."""
        if self.done is not None and self.minutes.get(sport) and not self.measured.get(sport):
            return Split()
        return self.plan.get(sport, Split())


class _Measure:
    """Each activity's split from its kept reading."""

    def __init__(self, store: Store, settings: Settings, today: date) -> None:
        self.settings = settings
        self.open_water = False  # whether a swim in open water was left out
        self.readings = store.aerobic_readings(aerobic.VERSION)
        zones, resting = hr_zones.heart_rate_zones(store), load.recent_resting_hr(store, today)
        self.threshold = {s: load.thresholds_for(s, zones, resting, settings).threshold_hr for s in SPORTS}

    def reading(self, a: Activity) -> dict:
        return self.readings.get((a.source, a.source_id)) or {}

    def hilly(self, a: Activity) -> bool:
        return (self.reading(a).get("hills") or 0) > aerobic.HILLY_M_PER_KM

    def __call__(self, a: Activity) -> tuple[Basis, Split] | None:
        if is_open_water(a):  # its pace says little about the effort
            self.open_water = True
            return None
        if a.sport not in SPORTS:
            return None
        return intensity.measure(
            self.reading(a).get("effort"),
            a.sport,
            self.settings,
            self.threshold[a.sport],
            indoors=session_weather.type_says(a) is False,
            hilly=self.hilly(a),
        )


def _planned(session: Session, minutes: int, settings: Settings, effort: RaceEffort) -> dict[str, Split]:
    w = workouts.for_session(session, minutes, settings.swim_css_s_per_100m, settings.pool)
    return intensity.planned(w.steps, effort)


class _Efforts:
    """The race effort each session's planned steps are scored against: its own plan's (`plans.SessionSettings`),
    not the primary plan's. ``effort`` is the stored settings' own."""

    def __init__(self, targets: plans.SessionSettings, settings: Settings, today: date, effort: RaceEffort) -> None:
        self.targets, self.settings, self.today, self.effort = targets, settings, today, effort
        self._made: dict[int, RaceEffort] = {}

    def of(self, session: Session, own: str) -> RaceEffort:
        mine = self.targets.of(session, own, self.settings)
        if mine is self.settings:
            return self.effort
        if id(mine) not in self._made:
            self._made[id(mine)] = race_pace(mine, self.today)
        return self._made[id(mine)]


def _planned_week(
    store: Store,
    week: Week,
    schedule: Schedule | None,
    settings: Settings,
    effort: RaceEffort,
    efforts: _Efforts | None = None,
) -> dict[str, Split]:
    """The week's sessions, and each other activity that counts as a sport (a club ride) as the session it took the
    place of: its recording is in what was done."""
    if schedule is None:
        return {}
    parts = [(p.session, p.total_minutes) for p in schedule.placements]
    if counted := [f for f in schedule.fixed if f.counts_as]:
        edits = store.edits(week.start)
        parts += [part for f in counted for part in stand_ins(settings, week, edits, f)]
    out: dict[str, Split] = {}
    for session, minutes in parts:
        mine = efforts.of(session, schedule.plan) if efforts is not None else effort
        for sport, split in _planned(session, minutes, settings, mine).items():
            out[sport] = out.get(sport, Split()) + split
    return out


def week_splits(
    store: Store,
    settings: Settings,
    weeks: Sequence[Week],
    today: date,
    measure: _Measure,
    effort: RaceEffort,
    efforts: _Efforts | None = None,
) -> list[WeekSplit]:
    """Every week that has started, in order. The race itself isn't training, so its day is left out, and so is a B
    race's, which holds nothing else."""
    # A plan that only ends on its last day raced nothing then (`races.has_race`).
    main = [settings.race_date] if has_race(settings) else []
    raced = {*main, *(r.day for r in planned(settings) if r.priority is RacePriority.B)}
    tz = settings.zone()
    minutes = done_by_sport_by_week(store, leave_out=raced)
    done: dict[date, dict[str, Split]] = defaultdict(dict)
    measured: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for a in without_duplicates(store.activities(), tz):
        day = local_day(a, tz)
        if day in raced or (found := measure(a)) is None:
            continue
        monday = monday_of(day)
        done[monday][a.sport] = done[monday].get(a.sport, Split()) + found[1]
        measured[monday][a.sport] += a.duration_s / 60
    schedules = store.schedules()
    return [
        WeekSplit(
            week=w,
            plan=_planned_week(store, w, schedules.get(w.start), settings, effort, efforts),
            done=done.get(w.start, {}),
            minutes={s: m for s, m in minutes.get(w.start, {}).items() if s in SPORTS},
            measured=dict(measured.get(w.start, {})),
            current=not is_past(w, today),
        )
        for w in weeks
        if w.start <= today
    ]


def easy_sessions(
    store: Store,
    settings: Settings,
    today: date,
    measure: _Measure,
    effort: RaceEffort,
    efforts: _Efforts | None = None,
) -> list[EasySession]:
    """The easy swims, rides and runs done in the last four weeks: planned easy, and matched or linked to a recording
    of the same sport."""
    first = today - timedelta(days=intensity.WINDOW_DAYS - 1)
    found = []
    monday = monday_of(first)
    while monday <= today:
        schedule = store.schedule(monday)
        actuals = actuals_for(store, schedule, today) if schedule else None
        for p in schedule.placements if schedule else ():
            sport, day = p.session.sport.value, monday + timedelta(days=p.day)
            acts = actuals.session(p).activities
            if not acts or sport not in SPORTS or p.session.intensity is not Intensity.EASY or p.session.test:
                continue
            # An easy session can hold efforts at race pace (an easy swim with race-pace efforts): how easy the plan
            # means it to be is read at its own plan's goal.
            mine = efforts.of(p.session, schedule.plan) if efforts is not None else effort
            plan = _planned(p.session, p.total_minutes, settings, mine).get(sport, Split())
            if not first <= day <= today or plan.easy_share < intensity.EASY_SESSION:
                continue
            if any(a.sport != sport for a in acts):
                continue
            parts = [measure(a) for a in acts]
            if any(part is None or _slipped(part[0], measure.reading(a)) for part, a in zip(parts, acts, strict=True)):
                continue
            found.append(
                EasySession(
                    day=day,
                    sport=sport,
                    name=p.session.name,
                    href=f"/session/{monday.isoformat()}/{p.session.id}",
                    plan=plan,
                    done=together(split for _, split in parts),
                    basis=parts[0][0],
                    explained=any(
                        measure.hilly(a) or session_weather.felt_hot(settings, session_weather.hours_of(store, a))
                        for a in acts
                    ),
                )
            )
        monday += timedelta(weeks=1)
    return found


def _slipped(basis: Basis, reading: dict) -> bool:
    """A heart rate that jumped during an easy session is more likely the sensor than the effort."""
    return basis is Basis.HEART_RATE and reading.get("hr_jump", 0) > aerobic.HR_JUMP_BPM


# What the page shows


@dataclass(frozen=True)
class Row:
    """A done split and the plan's, as two bars and their words; None for the one there isn't."""

    name: str
    done: tuple[int, int, int] | None
    plan: tuple[int, int, int] | None
    sport: str = ""
    tag: str = ""
    href: str = ""
    partly: str = ""  # how much of its time was measured, when that isn't nearly all of it


@dataclass(frozen=True)
class Note:
    title: str
    detail: str
    sessions: list[tuple[str, str, str]]  # what and when, the share above easy, the page
    more: str = ""


@dataclass(frozen=True)
class Panel:
    title: str
    detail: str
    span: str
    sports: list[Row]
    weeks: list[Row]
    table: list[dict]
    notes: list[Note]
    left_out: list[str]
    reading: bool
    open_water: bool = False  # a swim in open water was left out


def panel(store: Store, settings: Settings, weeks: Sequence[Week], today: date, over: bool = False) -> Panel | None:
    """The section, or None before any recording has been read. ``over``: a finished season, compared as a whole and
    without what to do now."""
    measure = _Measure(store, settings, today)
    if not any(r.get("effort") for r in measure.readings.values()):
        return None
    effort = race_pace(settings, today)
    # Each plan's sessions against its own goal's effort, not the primary plan's.
    efforts = _Efforts(store.session_settings(), settings, today, effort)
    every = week_splits(store, settings, weeks, today, measure, effort, efforts)
    if not every:
        return None
    finished = [w for w in every if not w.current and w.plan]
    recent = finished if over else finished[-RECENT_WEEKS:]
    title, detail = _headline(recent)
    easy = [] if over else easy_sessions(store, settings, today, measure, effort, efforts)
    notes = [_note(t) for t in intensity.easy_too_hard(easy)]
    return Panel(
        title=title,
        detail=detail,
        span=_span(recent),
        sports=_sport_rows(recent),
        weeks=[_week_row(w) for w in reversed(every[-SHOWN_WEEKS:])],
        table=[_table_row(w) for w in every],
        notes=notes,
        left_out=_left_out(recent),
        reading=bool(store.aerobic_unread(aerobic.VERSION)),
        open_water=measure.open_water,
    )


def _day(d: date) -> str:
    return f"{d:%b} {d.day}"


def _hours(minutes: float) -> str:
    return f"{minutes / 60:.1f}".removesuffix(".0") + " h"


def _span(weeks: Sequence[WeekSplit]) -> str:
    if not weeks:
        return ""
    return f"{_day(weeks[0].week.first_date)} – {_day(weeks[-1].week.start + timedelta(days=6))}"


def _sums(weeks: Sequence[WeekSplit], sports: Sequence[str] = SPORTS) -> tuple[Split, Split]:
    """Done and planned over the weeks, for the sports."""
    done = together((w.done or {}).get(s, Split()) for w in weeks for s in sports)
    return done, together(w.compared(s) for w in weeks for s in sports)


def _covered(weeks: Sequence[WeekSplit], sports: Sequence[str] = SPORTS) -> tuple[float, float]:
    """Minutes measured, and all the minutes done."""
    measured = sum(w.measured.get(s, 0) for w in weeks for s in sports)
    return measured, sum(w.minutes.get(s, 0) for w in weeks for s in sports)


def _headline(weeks: Sequence[WeekSplit]) -> tuple[str, str]:
    """What the weeks say in one sentence, and how much of them it is from."""
    measured, minutes = _covered(weeks)
    if not minutes:
        return "Nothing to compare yet", "It takes a finished week of the plan with swims, rides or runs."
    part = "all" if measured >= minutes else f"{_hours(measured)} of the"
    basis = f"Measured in {part} {_hours(minutes)} you swam, rode and ran."
    done, plan = _sums(weeks)
    if measured < MIN_HOURS * 60 or measured < MIN_COVERED * minutes or not plan.total:
        return "Too little measured to compare yet", basis
    was, asked = done.percents[0], plan.percents[0]
    if abs(was - asked) < CLEAR:
        return f"{was}% of your training was easy, close to the plan’s {asked}%", basis
    if was < asked:
        return f"{was}% of your training was easy; the plan had {asked}%", basis
    return (
        f"{was}% of your training was easy, more than the plan’s {asked}%",
        f"{basis} Hard sessions missed, cut short or done easier do this.",
    )


def _bar(split: Split | None) -> tuple[int, int, int] | None:
    return split.percents if split and split.total else None


def _partly(weeks: Sequence[WeekSplit], sports: Sequence[str] = SPORTS) -> str:
    measured, minutes = _covered(weeks, sports)
    if not measured or measured >= 0.95 * minutes:
        return ""
    return f"from {_hours(measured)} of {_hours(minutes)}"


def _sport_rows(weeks: Sequence[WeekSplit]) -> list[Row]:
    rows = []
    for sport in SPORTS:
        done, plan = _sums(weeks, (sport,))
        if done.total:
            rows.append(Row(NAMES[sport], _bar(done), _bar(plan), sport, partly=_partly(weeks, (sport,))))
    return rows


def _tag(w: WeekSplit) -> str:
    """What makes a week's split its own."""
    week = w.week
    words = [
        word
        for word, on in (
            ("so far", w.current),
            ("race week", week.race_week),
            ("days off", week.paused),
            ("test", week.test),
            ("recovery", (week.recovery or week.after_race) and not week.race_week),
            ("taper", week.phase is Phase.TAPER and not week.race_week),
        )
        if on
    ]
    return ", ".join(words)


def _week_row(w: WeekSplit) -> Row:
    done, plan = _sums([w])
    href = f"/week/{w.week.start.isoformat()}"
    return Row(f"Week {w.week.number}", _bar(done), _bar(plan), tag=_tag(w), href=href, partly=_partly([w]))


def _table_row(w: WeekSplit) -> dict:
    measured, minutes = _covered([w])
    return {
        "week": w.week,
        "current": w.current,
        "cells": [*(_cell(w, (s,)) for s in SPORTS), _cell(w, SPORTS)],
        "covered": round(100 * measured / minutes) if minutes else None,
    }


def _cell(w: WeekSplit, sports: Sequence[str]) -> tuple[int | None, int | None]:
    """The easy share done and planned, in percent."""
    done = together((w.done or {}).get(s, Split()) for s in sports)
    plan = together((w.plan.get(s, Split()) if len(sports) == 1 else w.compared(s)) for s in sports)
    return (_bar(done) or (None,))[0], (_bar(plan) or (None,))[0]


THRESHOLD = {"swim": "CSS", "bike": "FTP", "run": "threshold pace"}


def _note(t: TooHard) -> Note:
    noun = NOUNS[t.sport]
    threshold = "threshold heart rate" if t.basis is Basis.HEART_RATE else THRESHOLD[t.sport]
    more = ""
    if (extra := len(t.sessions) - NAMED) > 0:
        more = f"And {extra} more. "
    if t.explained:
        more += f"{t.explained} on hills or in heat {'isn’t' if t.explained == 1 else 'aren’t'} counted."
    return Note(
        title=f"{len(t.sessions)} of your last {t.judged} easy {noun} were harder than easy",
        detail=f"More than half of each was above zone 2. If they felt easy, your {threshold} may be out of date.",
        sessions=[
            (f"{s.name}, {_day(s.day)}", f"{round(100 * s.above)}% above easy", s.href) for s in t.sessions[:NAMED]
        ],
        more=more.strip(),
    )


def _left_out(weeks: Sequence[WeekSplit]) -> list[str]:
    """The sports done with nothing to measure them by, which the totals leave out on both sides."""
    needs = {
        "swim": "a recording with laps and your CSS",
        "bike": "power and your FTP, or heart rate and your threshold heart rate",
        "run": "pace and your threshold pace, or heart rate and your threshold heart rate",
    }
    return [
        f"{NOUNS[s].capitalize()} aren’t in it: they need {needs[s]}."
        for s in SPORTS
        if (cover := _covered(weeks, (s,)))[1] and not cover[0]
    ]
