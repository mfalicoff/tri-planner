"""The Today page and the session details page: what the templates `today.html` and `session.html` show.

Both read the solved weeks, the matched activities and readiness, and describe each session with the workout library
(`workouts.py`). The forecast shows for outdoor runs and rides when there is one (`weather.py`); fuelling targets for
the day and during sessions come from `nutrition.py` (the day's targets need a body weight).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, tzinfo

from ..core import breaks
from ..core.pool import DEFAULT_POOL, Pool
from ..core.settings import DAY_FULL as DAY_NAMES_FULL
from ..core.settings import DAY_NAMES, STRENGTH_MINUTES, Direction, Facility, Settings, TimeRange, Window, window_at
from ..core.wording import duration, format_clock
from ..core.zones import format_pace, run_pace_shown, run_pace_unit
from ..planning import (
    added,
    commute_view,
    conditions,
    open_water,
    places,
)
from ..planning.activity import LOG_SOURCE, PLANNED_EFFORT, Activity, is_multisport, is_open_water
from ..planning.actuals import Result, Status
from ..planning.conditions import Forecast, SessionForecast, session_forecast
from ..planning.decisions import open_decisions
from ..planning.options import day_light
from ..planning.places import place, run_in_the_dark
from ..planning.plan import is_past, race_pace, season, week_for
from ..planning.planner import ChangeKind, Rule, first_minute, fixed_week, week_settings, week_windows
from ..planning.races import has_race
from ..planning.sessions import Intensity, Sport, Week, monday_of
from ..planning.trade_offs import explain, times_of
from ..planning.venues import at_home, brick_run_outdoors, indoor_place, session_ranges
from ..planning.week_types import COMMUTE, FixedEvent, FixedKind, Placement, Schedule, clock, minute_of
from ..planning.workouts import (
    RED_DAY_STRENGTH,
    Described,
    describe,
    duration_text,
    fast_running,
    for_session,
    purpose,
    swim_metres,
    variant_count,
)
from ..replanning import behind_answers, forecast_replan, step_up_answers
from ..replanning.service import added_sessions, athlete_zone, season_with, week_schedule
from ..sending import send_workouts
from ..sources import (
    garmin,
    health_import,
    hr_zones,
    macrofactor,
    race_forecast,
    weather,
)
from ..storage import race_plan_saved
from ..storage.store import Feel, Store
from ..training import (
    intervals,
    links,
    load,
    nutrition,
    pace_check,
    race_plan,
    readiness,
    session_weather,
    workout_stats,
)
from ..training.feel import NO_FEEL, NOTE_LENGTH, feels, session_feel
from ..training.intervals import Interval, Reason, SetResult, Verdict
from ..training.matching import STEP_DONE, actuals_for, step_completion, week_activities
from ..training.nutrition import body_weight
from . import behind_view, pace_check_view, step_up_view
from .decisions_view import for_days

SPORT_ICONS = {
    Sport.SWIM: "swim",
    Sport.BIKE: "bike",
    Sport.RUN: "run",
    Sport.BRICK: "brick",
    Sport.STRENGTH: "strength",
}
LONG_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DURING_WHAT = {"bike": "ride", "run": "run", "swim": "swim"}  # "Includes the 180–270 g during the ride."
SOURCE_LABELS = {
    "garmin": "From Garmin",
    "health": "From Apple Health",
    "macrofactor": "From MacroFactor",
    LOG_SOURCE: "Logged by you",
}
LINKED = "Linked by you"


def day_label(day: date) -> str:
    """Wednesday, Feb 17."""
    return f"{LONG_DAY_NAMES[day.weekday()]}, {day.strftime('%b')} {day.day}"


def long_date(day: date) -> str:
    """Tuesday, February 16."""
    return f"{LONG_DAY_NAMES[day.weekday()]}, {day.strftime('%B')} {day.day}"


def session_href(monday: date, p: Placement, back: str | None = None) -> str:
    href = f"/session/{monday.isoformat()}/{p.session.id}"
    return f"{href}?from={back}" if back else href


@dataclass
class Card:
    """One session as a card on Today, Tomorrow or the session page's heading."""

    placement: Placement
    day: date
    href: str
    sport: str  # css class suffix: swim, bike, run, brick, strength
    icon: str
    name: str
    minutes: int
    duration: str
    place: str
    place_icon: str
    window: str
    # "6:00–7:00", and the start alone ("6:00") for compact cards.
    times: str
    start: str
    hard: bool
    moderate: bool
    key: bool
    shortened: bool
    result: Result
    workout: Described
    is_next: bool = False
    # The minute of the day this card's part ends: a session over with nothing synced isn't "Next".
    ends: int = 24 * 60
    forecast: SessionForecast | None = None
    fuel: nutrition.SessionFuelling | None = None
    # A rule's change to this session ("Was sweet-spot intervals (75 min, hard). Readiness is red.") and where to
    # post its Undo (`adaptation.py`).
    rule_change: str | None = None
    undo: str | None = None
    # A swim's planned distance ("2,400 m", "2,600 yd"), when the swim CSS gives one, and the pool it is written for.
    distance: str | None = None
    pool: Pool = DEFAULT_POOL
    # A session on the commute: which part this card is ("Part 1 of 2"), the whole on the first part ("40 min: 15 to
    # work · 25 at 17:30"), and where Skip commute today posts (on the first leg).
    part: commute_view.PartView | None = None
    whole: str | None = None
    skip: str | None = None
    # Logging by hand (docs/design/screens/today.html, log): where the log posts, and the effort "Done as planned"
    # logs; whether Today asks "Did you do it?" on this card, and whether "Done, but different" is open.
    log_url: str = ""
    link_url: str = ""
    planned_effort: int = 3
    asks: bool = False
    log_open: bool = False

    @property
    def place_short(self) -> str:
        """Where, as the compact cards (Tomorrow) say it: "Trainer" for the indoor trainer."""
        return self.place.replace("Indoor trainer", "Trainer", 1)

    @property
    def done_distance(self) -> str | None:
        """The distance a done swim covered, from its synced activities."""
        if self.placement.session.sport is not Sport.SWIM:
            return None
        metres = sum(a.distance_m or 0 for a in self.result.activities)
        return self.pool.distance_text(metres) if round(metres) else None

    @property
    def change(self) -> str | None:
        """What the app changed, and why: "Moved indoors: freezing rain forecast 6:00–9:00."."""
        if self.rule_change:
            return self.rule_change
        p = self.placement
        if not p.weather_change:
            return None
        return f"{p.weather_change}. {p.weather_reason}" if p.weather_reason else f"{p.weather_change}."

    @property
    def status(self) -> str | None:
        return self.result.status.value if self.result.status else None

    @property
    def feel(self) -> str:
        """What the session should feel like, for the log's effort hint: "an easy run", "a hard ride"."""
        word = {"swim": "swim", "bike": "ride", "run": "run", "brick": "brick", "strength": "strength session"}
        intensity = self.placement.session.intensity.value
        return f"{'an' if intensity[0] in 'aeiou' else 'a'} {intensity} {word[self.sport]}"

    @property
    def logged_line(self) -> str | None:
        """What a log by hand says beside a done card: "60 min · as planned" or "35 min · effort 6"."""
        log = self.result.log
        if log is None or not log.done:
            return None
        if log.minutes == self.minutes and log.effort == self.planned_effort:
            return f"{duration(log.minutes)} · as planned"
        return f"{duration(log.minutes)} · effort {log.effort}" if log.effort else duration(log.minutes)


OUTDOOR_SPORTS = (Sport.BIKE, Sport.RUN, Sport.BRICK)


def card(
    settings: Settings,
    monday: date,
    p: Placement,
    result: Result,
    back: str | None = None,
    forecast: Forecast | None = None,
    today: date | None = None,
    weight: float | None = None,
) -> Card:
    s = p.session
    label, icon = place(settings, p, monday)
    sport_of_targets = Sport.BIKE if s.sport is Sport.BRICK else s.sport
    # A session on the commute: the part in a window (its legs have their own cards), or its whole time.
    minutes = p.minutes or p.total_minutes
    workout = for_session(s, minutes, settings.swim_css_s_per_100m, settings.pool)
    effort = race_pace(settings, monday + timedelta(days=p.day))
    return Card(
        placement=p,
        day=monday + timedelta(days=p.day),
        href=session_href(monday, p, back),
        sport=s.sport.value,
        icon=SPORT_ICONS[s.sport],
        name=s.name,
        minutes=minutes,
        duration=duration(minutes),
        place=places.named(settings, p, label),
        place_icon=icon,
        window=p.window,
        times=times_of(p),
        start=format_clock(p.start),
        ends=last_minute(p),
        hard=s.endurance and s.intensity is Intensity.HARD,
        moderate=s.intensity is Intensity.MODERATE,
        key=s.key,
        shortened=p.shortened,
        result=result,
        workout=describe(workout, sport_of_targets, settings, effort),
        distance=_swim_distance(workout, settings, effort) if s.sport is Sport.SWIM and not s.open_water else None,
        pool=settings.pool,
        forecast=(f := _forecast(settings, forecast, p, monday + timedelta(days=p.day), today)),
        fuel=nutrition.session_fuelling(
            p.total_minutes,
            weight,
            settings,
            (f is not None and f.hot) or _hot_at_home(settings, forecast, p, monday, today),
        )
        if s.endurance
        else None,
        part=(part := commute_view.part_at(p, None)),
        whole=commute_view.whole_line(p) if part is not None and part.n == 1 else None,
        log_url=f"/session/{monday.isoformat()}/{s.id}/log",
        link_url=f"/session/{monday.isoformat()}/{s.id}/link",
        planned_effort=PLANNED_EFFORT[s.intensity.value],
    )


def _swim_distance(workout, settings: Settings, effort) -> str | None:
    """A swim's planned distance: its steps', to the nearest 100 m (or yd). None without a swim CSS (the metres
    then come from a reference pace)."""
    if not settings.swim_css_s_per_100m:
        return None
    total = 0
    for step in workout.steps:
        one = step.distance_m or swim_metres(step.seconds, step.target, settings, effort)
        if one is None:
            return None
        total += one * step.repeats
    pool = settings.pool
    hundreds = round(pool.shown(total), -2)
    return pool.distance_text(pool.metres(hundreds)) if hundreds else None


@dataclass
class Event:
    """An other activity or the race, at its time."""

    label: str
    minutes: int
    race: str  # "Race", "B race" or "C race"; empty for an other activity
    hard: bool
    moderate: bool
    legs: bool
    result: Result
    # Its clock time: "19:30–21:00".
    times: str | None = None
    start: str = ""
    # The race on its day: fuelling during it (hot when its hours feel as hot as the heat limit), the pre-race
    # meal's carbohydrate, and the forecast for its hours.
    fuel: nutrition.SessionFuelling | None = None
    pre_race_g: tuple[int, int] | None = None
    forecast: SessionForecast | None = None

    @property
    def fuel_line(self) -> str:
        """The race card's fuel box after its headline: the pre-race meal, drinking and sodium."""
        f = self.fuel
        if f is None:
            return ""
        meal = ""
        if self.pre_race_g:
            meal = f"Eat {nutrition.span(self.pre_race_g)} g carbohydrate 1–4 h before the start. "
        return f"{meal}{f.advice}{f.sodium}{f.heat}"


def race_event(
    e: FixedEvent,
    result: Result,
    settings: Settings,
    day: date,
    forecast: Forecast | None,
    today: date,
    weight: float | None,
) -> Event:
    """The race on its day: fuelling during it, the pre-race meal and the forecast for its hours."""
    out = event(e, result, settings)
    out.forecast = session_forecast(settings, forecast, day, e.span, today)
    hot = out.forecast is not None and out.forecast.hot
    out.fuel = nutrition.session_fuelling(e.minutes, weight, settings, hot)
    out.pre_race_g = nutrition.pre_race_g(weight) if weight is not None else None
    return out


def event(e: FixedEvent, result: Result, settings: Settings | None = None) -> Event:
    return Event(
        label=e.label,
        minutes=e.minutes,
        race=e.race_words,
        hard=e.hard,
        moderate=e.intensity is not None and e.intensity.value == "moderate",
        legs=e.legs,
        result=result,
        times=times_of(e) if e.minutes else None,
        start=format_clock(e.start),
    )


@dataclass
class Slot:
    """A training window on Today: its sessions and the other activities in it, in time order. Or a commute leg
    (``icon`` set): the session on it, or the transit there is instead (``transit``, with ``why``)."""

    name: str
    times: str
    cards: list[Card]
    events: list[Event]
    # An empty window shows ("Free. Nothing planned.") only when nothing comes after it that day.
    shown: bool = True
    at: int = 0
    icon: str | None = None
    transit: str | None = None
    why: str | None = None


def _week_of(store: Store, settings: Settings, day: date, today: date) -> tuple[Week, Schedule] | None:
    week = week_for(settings, monday_of(day))
    if week is None:
        return None
    return week, week_schedule(store, week, today)


def _first_ahead(cards: list[Card], now: int | None = None) -> Card | None:
    """The card Today marks Next: the first with nothing synced or logged for it that hasn't ended by ``now`` (the
    minute of the day, when the clock is on today)."""
    return next((c for c in cards if c.result.status is None and (now is None or c.ends > now)), None)


def last_minute(p: Placement) -> int:
    """When a session's last part ends: its time in a window, or its last commute leg."""
    ends = [minute_of(leg.end) for leg in p.legs]
    if p.minutes or not ends:
        ends.append(minute_of(p.end))
    return max(ends)


def is_over(p: Placement, day: date, today: date, now: int | None) -> bool:
    """Whether a session's time is over: a past day, or today once its last part has ended (``now`` is the minute of
    the day, None when the clock isn't on today)."""
    return day < today or (day == today and now is not None and last_minute(p) <= now)


def can_log(c: Card, today: date, now: int | None) -> bool:
    """Whether Session details offers Log this session: the session is over and nothing synced shows it done."""
    return is_over(c.placement, c.day, today, now) and not (c.result.done and c.result.log is None)


def minute_now(settings: Settings, today: date, now: datetime | None, zone: tzinfo | None = None) -> int | None:
    """The minute of the day it is now on the athlete's clock (``zone``, a trip's while there: `service.athlete_zone`;
    else Settings'), or None when the clock isn't on ``today``."""
    if now is None:
        return None
    local = now.astimezone(zone or settings.zone())
    return local.hour * 60 + local.minute if local.date() == today else None


def _forecast(settings: Settings, forecast: Forecast | None, p: Placement, day: date, today: date | None):
    """The forecast for an outdoor run or ride still ahead, for its own hours: an indoor brick's for its run off the
    bike when that is outdoors (`Placement.run_outdoors`)."""
    if p.in_open_water and today is not None and day >= today:
        return _water_forecast(settings, forecast, p, day, today)
    if p.session.sport not in OUTDOOR_SPORTS or today is None or day < today:
        return None
    if p.run_outdoors:
        start, end = p.outdoor_spans[-1]
        return session_forecast(settings, forecast, day, TimeRange(start=clock(start), end=clock(end)), today)
    if p.indoor:
        return None
    return session_forecast(settings, forecast, day, p.span, today)


def _water_forecast(settings: Settings, forecast: Forecast | None, p: Placement, day: date, today: date):
    """The forecast for an open-water swim, judged by the open-water limits instead of the outdoor ones."""
    f = session_forecast(settings, forecast, day, p.span, today)
    if f is None:
        return None
    shut = open_water.warning(settings, forecast, day, minute_of(p.start), minute_of(p.end))
    line = f.line
    if shut and f.condition is None:
        line = f"{shut.removesuffix('.')} · {line}"
    return replace(
        f, line=line, condition=shut, warning=shut.removesuffix(".") if shut else None, replan_on=None, hot=False
    )


def _hot_at_home(settings: Settings, forecast: Forecast | None, p: Placement, monday: date, today: date | None) -> bool:
    """Whether an indoor run or ride at home (the trainer or treadmill) is in hours that feel as hot as the heat limit
    outside: a home is rarely kept cooler than that, and a trainer or treadmill has no airflow to cool the athlete,
    so its fuelling takes the heat figures (docs/training-science.md, Fluids and sodium in heat). A gym is taken to be
    cooled."""
    day = monday + timedelta(days=p.day)
    if not p.indoor or p.away or p.session.sport not in OUTDOOR_SPORTS or today is None or day < today:
        return False
    if not at_home(settings, p.day, p.session.sport, True) or indoor_place(settings, p) is not None:
        return False  # no home equipment, or outside the home training hours: at a gym or track
    f = session_forecast(settings, forecast, day, p.span, today)
    return f is not None and f.hot


def day_windows(store: Store, settings: Settings, monday: date, weekday: int) -> list[Window]:
    """A day's windows that week: the usual routine, or the week's own change."""
    return week_windows(settings, store.edits(monday))[weekday]


def by_window(windows: list[Window], items: list) -> list[tuple[Window, list]]:
    """Placements and events grouped by window, in time order. A placement goes in its own window; an event in the
    window it starts in, or the nearest. A placement whose window isn't there any more gets a row of its own."""
    rows: list[tuple[Window, list]] = [(w, []) for w in windows]
    for item in sorted(items, key=lambda i: minute_of(i.start)):
        name = item.window if isinstance(item, Placement) else None
        if name is None:
            w = window_at(windows, item.start)
            name = w.name if w is not None else ""
        row = next((r for r in rows if r[0].name == name), None)
        if row is None:
            span = item.span
            row = (Window(name=name or "Other", start=span.start, end=span.end), [])
            rows.append(row)
        row[1].append(item)
    return sorted(rows, key=lambda r: r[0].start)


# "Not now" on Today's "Your plan is ready" banner (docs/design/screens/states.html, no-sources).
SOURCES_HINT_DISMISSED = "today.sources_hint_dismissed"


def no_sources(store: Store) -> bool:
    """No data source connected yet: no Garmin key, no Health Auto Export token, no MacroFactor import."""
    health_import.ensure_tables(store)
    return (
        store.saved_secret(garmin.KEY_NAME) is None
        and health_import.token_status(store) is None
        and macrofactor.last_import(store) is None
    )


def pace_views(store: Store, settings: Settings, weeks: list[Week], today: date, now: datetime | None) -> list[dict]:
    """The thresholds the last key sessions suggest changing, or why their misses don't count (`pace_check`)."""
    out = []
    for found in pace_check.review(store, settings, today):
        if isinstance(found, pace_check.Explained):
            out.append(pace_check_view.explained_view(settings, found))
            continue
        fits = pace_check.test_week(store, settings, weeks, found.sport, today) is not None
        watch = send_workouts.connected(store)
        # The estimate in race day's forecast once there is one, as the Season page shows it.
        race_day = race_forecast.current(store, settings, today, now or datetime.now(tz=settings.zone()))
        shown = race_day.on(settings) if race_day else settings
        out.append(pace_check_view.suggestion_view(shown, found, today, weeks, fits, watch))
    return out


def today_view(store: Store, today: date, now: datetime | None = None, open_log: str | None = None) -> dict:
    """Everything the Today page shows. ``open_log`` is the session whose "Done, but different" form is open."""
    settings = store.settings()
    forecast = weather.current_forecast(store, settings, now)
    weeks = season(settings)
    found = _week_of(store, settings, today, today)
    view: dict = {
        "today": today,
        "date": long_date(today),
        "week": None,
        "total_weeks": len(weeks),
        "slots": [],
        "rest": False,
        "missed": [],
        "readiness": (ready := readiness.for_day(store, today)),
        # Information only (`readiness.sleep_warnings`, `plan_note`, `nutrition.fuelling_warning`): no plan changes.
        "sleep_warnings": (
            readiness.sleep_warnings(ready, readiness.sleep_score(store, today), settings.readiness) if ready else []
        ),
        "plan_note": None,
        "fuelling_warning": nutrition.fuelling_warning(store, today),
        "fuel": None,
        "fuel_note": "",
        "tomorrow": [],
        "tomorrow_events": [],
        "tomorrow_commute": None,
        "tomorrow_monday": monday_of(today + timedelta(days=1)),
        "first_day": weeks[0].first_date,
        "race_date": settings.race_date,
        # Whether the plan ends with a race: one for a habit or a time only ends that day (`races.has_race`).
        "has_race": has_race(settings),
        "race_plan": has_race(settings) and race_plan.is_open(settings.race_date, today),
        "made_easy": False,
        "during_what": "training",
        "sources_hint": no_sources(store) and store.state(SOURCES_HINT_DISMISSED) is None,
        # Readiness stored from synced data counts even without a saved key: the card reads it, not the key.
        "needs_garmin": store.saved_secret(garmin.KEY_NAME) is None and (ready is None or ready.level is None),
        "weight_from_settings": False,
        "skipped": [],
        "week_log": None,
        "efforts": EFFORT_WORDS,
        "unplanned": [],
        "trained_off": False,
        "decisions": [],
        "paces": [],
        "step_up": None,
        "behind": None,
        "behind_run": None,
    }
    if found is None:
        return view
    week, schedule = found
    view["week"] = week
    # With this week's own opening hours, where a place has some (`WeekEdits.hours`).
    settings = week_settings(settings, store.edits(week.start))
    targets = store.session_settings()  # each session's targets at its own plan's goal
    # Your call about today's or tomorrow's sessions (docs/design/screens/decisions.html, today).

    view["decisions"] = for_days(open_decisions(schedule, today.weekday()), {today.weekday(), today.weekday() + 1})
    view["paces"] = pace_views(store, settings, weeks, today, now)
    view["behind_run"] = behind_view.running_view(store, today)
    # One question at a time: a new pace first, then a sport behind its plan, then a bigger set.
    pace = any(p["kind"] == "suggestion" for p in view["paces"])
    if not pace:
        view["behind"] = behind_view.suggestion_view(behind_answers.suggestion(store, today), today)
    if not pace and view["behind"] is None and (bigger := step_up_answers.suggestion(store, today)) is not None:
        view["step_up"] = step_up_view.suggestion_view(settings, bigger)
    weight = body_weight(store, settings, today)
    actuals = actuals_for(store, schedule, today)
    weekday = today.weekday()
    race_start = race_plan_saved.load(store, settings.race_date).start
    slots = []
    # A session wholly on the commute has no part in a window: its legs are slots of their own.
    items: list = [p for p in schedule.placements if p.day == weekday and p.minutes]
    # A session the athlete added on top of the plan is a session here too, with its workout (`added.py`).
    items += [p for p in added_sessions(store, week.start, settings) if p.day == weekday]
    items += [f for f in schedule.fixed if f.day == weekday and f.kind is not FixedKind.BLOCKED and not f.added]
    for window, inside in by_window(day_windows(store, settings, week.start, weekday), items):
        cards = [
            card(
                targets.of(p.session, schedule.plan, settings),
                week.start,
                p,
                actuals.session(p),
                "today",
                forecast,
                today,
                weight,
            )
            for p in inside
            if isinstance(p, Placement)
        ]
        events = [
            race_event(
                replace(f, start=f.start if f.race else race_start or f.start),
                actuals.event(f),
                settings,
                today,
                forecast,
                today,
                weight,
            )
            if f.race_words
            else event(f, actuals.event(f), settings)
            for f in inside
            if isinstance(f, FixedEvent)
        ]
        slots.append(Slot(f"{window.name} window", str(window), cards, events, at=minute_of(window.start)))
    slots += leg_slots(settings, week.start, schedule, weekday, actuals, forecast, today, weight)
    slots.sort(key=lambda s: s.at)
    # Today's sessions a readiness rule made easy say what they were, with Undo.
    easier = {c.session: c for c in store.edits(week.start).active(ChangeKind.EASIER)}
    for c in (c for s in slots for c in s.cards):
        change = easier.get(c.placement.session.id)
        if c.part is not None and c.part.n > 1:
            continue  # said on the session's first part
        if change is not None and change.weekday == weekday:
            c.rule_change = f"Was {change.was}. {change.reason}"
            c.undo = f"/week/{week.start.isoformat()}/changes/{change.key}/undo"
            view["made_easy"] = True
    # On a red day the endurance sessions are made easy (`adaptation.py`); strength keeps its loads, lighter.
    level = view["readiness"].level if view["readiness"] is not None else None
    if level is readiness.Level.RED:
        for c in (c for s in slots for c in s.cards if c.placement.session.sport is Sport.STRENGTH):
            c.workout = replace(c.workout, summary=RED_DAY_STRENGTH)
    todays = [c for s in slots for c in s.cards if c.part is None or c.part.n == 1]
    if ready is not None and any(c.result.status is None for c in todays):
        eased = any(
            c.rule is Rule.READINESS and c.kind in (ChangeKind.EASIER, ChangeKind.POSTPONE) and c.weekday == weekday
            for c in store.edits(week.start).active()
        )
        hard = [
            readiness.HardSession(c.name, bool(c.placement.session.test))
            for c in todays
            if c.result.status is None and c.placement.session.endurance and c.placement.session.hard
        ]
        bad_night = any(w.last_night for w in view["sleep_warnings"])
        view["plan_note"] = readiness.plan_note(ready.level, bad_night, eased, hard)
    now_minute = minute_now(settings, today, now, athlete_zone(store, now) if now else None)
    if (ahead := _first_ahead([c for s in slots for c in s.cards], now_minute)) is not None:
        ahead.is_next = True
    # Without a data source, a session that is over with nothing logged asks whether it was done, on its last part.
    asking = no_sources(store)
    for c in (c for s in slots for c in s.cards):
        last = c.ends == last_minute(c.placement)
        if asking and last and c.result.status is None and is_over(c.placement, today, today, now_minute):
            c.asks = True
            c.log_open = open_log == c.placement.session.id
    if asking:
        view["week_log"] = week_log(schedule, actuals, week.start, today, now_minute)
    for i, slot in enumerate(slots):
        slot.shown = (
            bool(slot.cards or slot.events or slot.transit)
            or not any(s.cards or s.events for s in slots[i + 1 :])
            and slot.icon is None
        )
    view["slots"] = slots
    view["rest"] = not any(s.cards or s.events for s in slots)
    # Done today but not planned: each can be linked to a planned session (docs/design/screens/today.html: unplanned).
    view["unplanned"] = [
        {
            "name": links.activity_name(u.activity),
            "start": f"{u.start.hour}:{u.start.minute:02d}",
            "sport": u.activity.sport,
            "icon": u.activity.sport if u.activity.sport in ("swim", "bike", "run", "strength") else "other",
            "word": links.sport_word(u.activity),
            "minutes": u.minutes,
            "href": workout_stats.activity_href(u.activity),
            "link": f"/week/{week.start.isoformat()}?link={links.activity_key(u.activity)}&from=today#link",
        }
        for u in actuals.unplanned
        if week.start + timedelta(days=u.day) == today
    ]
    done = [(u.day, u.activity.sport) for u in actuals.unplanned]
    view["trained_off"] = breaks.trained(settings, week.start, done, today)
    view["fuel"] = nutrition.fuelling_today(store, today)
    trend = nutrition.weight_trend(health_import.daily(store))
    unweighed = settings.model_copy(update={"body_weight_kg": None})
    view["weight_from_settings"] = nutrition.current_weight(trend, unweighed, today) is None
    fuelled = [c for s in slots for c in s.cards if c.fuel and c.fuel.carbs_total_g]
    view["during_what"] = DURING_WHAT.get(fuelled[0].sport, "training") if len(fuelled) == 1 else "training"
    if view["fuel"] is not None and view["fuel"].race_day:
        view["during_what"] = "race"
    if view["fuel"] is not None and not view["fuel"].long_day:
        view["fuel_note"] = nutrition.next_long_note(nutrition.training_by_day(store.schedules().values()), today)

    # Yesterday's missed sessions, when yesterday is in this plan.
    yesterday = today - timedelta(days=1)
    before = _week_of(store, settings, yesterday, today) if yesterday >= weeks[0].start else None
    if before is not None:
        past_week, past_schedule = before
        past = actuals if past_week.start == week.start else actuals_for(store, past_schedule, today)
        yesterdays = [
            p
            for p in past_schedule.placements
            if p.day == yesterday.weekday() and past.session(p).status is Status.MISSED
        ]
        view["missed"] = [p.session.name for p in yesterdays if past.session(p).log is None]
        # Skipped by the athlete: said as theirs, with Undo (which removes the log).
        view["skipped"] = [
            (
                p.session.name,
                p.session.key,
                p.session.intensity is Intensity.EASY,
                f"/session/{past_week.start.isoformat()}/{p.session.id}/log/remove",
            )
            for p in yesterdays
            if past.session(p).log is not None
        ]

    tomorrow = today + timedelta(days=1)
    after = _week_of(store, settings, tomorrow, today)
    if after is not None:
        next_week, next_schedule = after
        placements = sorted(
            (p for p in next_schedule.placements if p.day == tomorrow.weekday()), key=lambda p: minute_of(p.start)
        )
        view["tomorrow"] = [
            card(targets.of(p.session, next_schedule.plan, settings), next_week.start, p, Result(None))
            for p in placements
        ]
        commute = settings.commute
        if (
            commute is not None
            and tomorrow.weekday() in commute.days
            and not commute_view.legs_on(next_schedule, tomorrow.weekday())
        ):
            view["tomorrow_commute"] = "No commute tomorrow: transit both ways."
        view["tomorrow_events"] = [
            (format_clock(f.start), event(f, Result(None)))
            for f in sorted(next_schedule.fixed, key=lambda f: minute_of(f.start))
            if f.day == tomorrow.weekday() and f.kind is not FixedKind.BLOCKED
        ]
    return view


@dataclass(frozen=True)
class WeekLog:
    """Today's "This week" card without a data source: what was logged done and skipped, and what is over and not
    logged yet."""

    done: int
    sessions: int
    minutes: int
    skipped: list[str]
    not_logged: list[str]


def week_log(schedule: Schedule, actuals, monday: date, today: date, now: int | None) -> WeekLog | None:
    """The week's sessions as logged by hand, or None while none of them is over."""
    placements = sorted(schedule.placements, key=lambda p: (p.day, minute_of(p.start)))

    def named(p: Placement) -> str:
        day = monday + timedelta(days=p.day)
        return p.session.name if day == today else f"{DAY_NAMES_FULL[p.day]}'s {lower_first(p.session.name)}"

    over = [p for p in placements if is_over(p, monday + timedelta(days=p.day), today, now)]
    if not over:
        return None
    done = [p for p in placements if actuals.session(p).done]
    return WeekLog(
        done=len(done),
        sessions=len(placements),
        minutes=sum(actuals.session(p).minutes for p in done),
        skipped=[named(p) for p in over if actuals.session(p).status is Status.MISSED],
        not_logged=[named(p) for p in over if actuals.session(p).status is None],
    )


def lower_first(name: str) -> str:
    """'Technique and drills' → 'technique and drills'; 'CSS swim' stays."""
    return name[0].lower() + name[1:] if name[:1].isupper() and not name[1:2].isupper() else name


def leg_slots(
    settings: Settings,
    monday: date,
    schedule: Schedule,
    weekday: int,
    actuals,
    forecast: Forecast | None,
    today: date,
    weight: float | None,
) -> list[Slot]:
    """A commute day's legs on Today: "Commute to work" with the session on it (what to do on the leg, its forecast,
    Skip commute today), or the transit instead ("Transit home", and why). None on a day without a leg."""
    commute = settings.commute
    here = commute_view.legs_on(schedule, weekday)
    if commute is None or not here:
        return []
    out = []
    for direction in (Direction.TO_WORK, Direction.HOME):
        title = commute_view.LEG_TITLES[direction]
        icon = commute_view.LEG_ICONS[direction]
        at = minute_of(commute.leaves(direction))
        p = here.get(direction)
        if p is None:
            other = next(iter(here.values()))
            word = "Transit home" if direction is Direction.HOME else "Transit to work"
            why = commute_view.transit_reason(commute, other)
            slot = Slot(title, format_clock(commute.leaves(direction)), [], [], at=at, icon=icon, transit=word)
            slot.why = f"{why[:1].upper()}{why[1:]}." if why else None
            out.append(slot)
            continue
        leg = next(leg for leg in p.legs if leg.direction is direction)
        part = commute_view.part_at(p, leg)
        # A session on the commute is easy: its card has no goal pace, so the stored settings do for any plan's.
        c = card(settings, monday, p, actuals.session(p), "today", forecast, today, weight)
        day = monday + timedelta(days=weekday)
        leg_forecast = (
            session_forecast(settings, forecast, day, TimeRange(start=leg.start, end=leg.end), today)
            if day >= today
            else None
        )
        icy = leg_forecast is not None and leg_forecast.icy
        c = replace(
            c,
            minutes=leg.minutes,
            duration=duration(leg.minutes),
            times=f"{format_clock(leg.start)}–{format_clock(leg.end)}",
            start=format_clock(leg.start),
            ends=minute_of(leg.end),
            place=commute_view.route(commute, direction, settings),
            place_icon="outdoor",
            workout=replace(c.workout, summary=commute_view.leg_target(p, leg, commute, icy)),
            # The forecast once, on the first part.
            forecast=leg_forecast if part is not None and part.n == 1 else None,
            fuel=None,
            distance=None,
            part=part,
            whole=commute_view.whole_line(p) if part is not None and part.n == 1 else None,
            skip=f"/week/{monday.isoformat()}/commute/{weekday}/skip"
            if part is not None and part.n == 1 and day >= today
            else None,
        )
        out.append(Slot(title, c.times, [c], [], at=at, icon=icon))
    return out


def _why(settings: Settings, schedule: Schedule, p: Placement) -> list[str]:
    """The week's trade-offs that are about this session."""
    day = DAY_NAMES[p.day]
    notes = [n for n in explain(settings, schedule) if p.session.name in n and (day in n or "Dropped" in n)]
    before = next((f for f in schedule.fixed if p.day > 0 and f.day == p.day - 1 and f.hard_activity), None)
    after = f"{p.session.name} on {day} comes the day after"
    if before is not None:
        # "Wednesday evening was the best window left after Tuesday's hockey game, so ..."
        what = before.label.lower()
        said = (
            f"{LONG_DAY_NAMES[p.day]} {p.window.lower()} was the best window left after "
            f"{LONG_DAY_NAMES[before.day]}'s {what}, so this key session sits the day after a hard "
            f"{what.split()[-1]}. It's a trade-off the solver accepted rather than dropping the session."
        )
        notes = [said if n.startswith(after) else n for n in notes]
    if settings.easy_runs_after_dark and not fast_running(p.session) and p.window != COMMUTE:
        if (dark := run_in_the_dark(settings, p, schedule.week_start)) is not None and not p.indoor:
            rise, set_ = day_light(settings, schedule.week_start, p.day)
            alone = not [q for q in schedule.placements if q is not p and q.day == p.day and q.window == p.window]
            when = f"{LONG_DAY_NAMES[p.day]} {p.window.lower()} {'is free' if alone else 'has room for it'}"
            sun = {
                "after sunset": f" Sunset is {format_clock(clock(set_))}.",
                "before sunrise": f" Sunrise is {format_clock(clock(rise))}.",
            }
            notes.append(
                f"{when}, and easy runs can be outdoors after dark (Settings, Location and units).{sun.get(dark, '')}"
                " Tempo, intervals, race pace, tests and strides stay in daylight or indoors."
            )
    return notes


def _planned_metres(c: Card, settings: Settings) -> float | None:
    """A swim's planned distance: every step's metres at its target pace (rest at the wall swims none)."""
    if c.placement.session.sport is not Sport.SWIM or not settings.swim_css_s_per_100m or c.placement.in_open_water:
        return None
    effort = race_pace(settings, c.day)
    total = 0
    for step in for_session(c.placement.session, c.minutes, settings.swim_css_s_per_100m, settings.pool).steps:
        one = step.distance_m or swim_metres(step.seconds, step.target, settings, effort)
        if one is None:
            return None
        total += step.repeats * one
    return total


def _main_sets(store: Store, settings: Settings, c: Card) -> list[SetResult]:
    """Each work interval of a done session against its target (`intervals.compare`), by sport: a brick has two."""
    return main_sets(
        settings, c.placement, c.day, c.result, lambda activity: workout_stats.recorded_laps(store, activity)
    )


def main_sets(
    settings: Settings,
    p: Placement,
    day: date,
    result: Result,
    laps_of: Callable[[Activity], list[workout_stats.Lap] | None],
) -> list[SetResult]:
    """`_main_sets` for a session of any page, its laps from ``laps_of`` (None: not read yet, so no verdict)."""
    if not result.done or result.log is not None:
        return []
    if p.session.open_water or any(is_open_water(a) for a in result.activities):
        return []  # open water isn't judged against pool paces
    steps = for_session(p.session, p.minutes or p.total_minutes, settings.swim_css_s_per_100m, settings.pool).steps
    effort = race_pace(settings, day)
    out = []
    for sport in dict.fromkeys(s.sport for s in steps):
        its = [s for s in steps if s.sport is sport]
        acts = [a for a in result.activities if a.sport == sport.value and not is_multisport(a)]
        laps = (laps_of(acts[0]) or []) if len(acts) == 1 else []
        found = intervals.compare(sport, its, laps, settings, effort)
        if found.reason is not Reason.NO_TARGET and len(acts) != 1:
            found = SetResult(sport, reason=Reason.NOT_ONE)
        out.append(found)
    return [r for r in out if r.reason is not Reason.NO_TARGET]


@dataclass(frozen=True)
class RepRow:
    """One work interval under Planned and done: "1 · 500 m", "2:00–2:10", "2:14 /100 m", "too slow"."""

    what: str
    target: str
    done: str
    note: str
    on_target: bool


SET_SPORTS = {Sport.SWIM: "swim", Sport.BIKE: "ride", Sport.RUN: "run"}


def _measure(sport: Sport) -> str:
    return "power" if sport is Sport.BIKE else "pace"


def _done_at(i: Interval) -> str:
    if i.done is None:
        return ""
    return f"{round(i.done)} {i.unit}" if i.unit == "W" else f"{format_pace(i.done)} {i.unit}"


def _off(sport: Sport, i: Interval) -> str:
    """What was off about an interval, in words; empty when it was on target."""
    slow, fast = ("too low", "too high") if sport is Sport.BIKE else ("too slow", "too fast")
    return {Verdict.ON_TARGET: "", Verdict.TOO_EASY: slow, Verdict.TOO_HARD: fast}.get(i.verdict, i.verdict.value)


def _set_words(r: SetResult) -> str:
    """ "5 of 6 reps on pace"; for a main set of one block, "pace on target"."""
    if len(r.intervals) == 1:
        return f"{_measure(r.sport)} {'on' if r.met else 'off'} target"
    what = "reps" if len({i.step for i in r.intervals}) == 1 else "parts"
    on = "on target" if r.sport is Sport.BIKE else "on pace"
    return f"{r.on_target} of {len(r.intervals)} {what} {on}"


def verdict_words(sets: list[SetResult]) -> str:
    """The sets with a verdict, as How it went ends its sentence: ", 5 of 6 reps on pace"."""
    several = len(sets) > 1
    return "".join(
        f", {SET_SPORTS[r.sport] + ': ' if several else ''}{_set_words(r)}" for r in sets if r.reason is None
    )


def _set_row(r: SetResult, several: bool) -> tuple[str, str, str, str]:
    """A main set's row in Planned and done."""
    targets = {i.target for i in r.intervals}
    what = f"{SET_SPORTS[r.sport].capitalize()} {_measure(r.sport)}" if several else f"Main set {_measure(r.sport)}"
    if len(r.intervals) == 1:
        i = r.intervals[0]
        done = ", ".join(x for x in (_done_at(i), _off(r.sport, i)) if x)
    else:
        done = _set_words(r)
    return (what, targets.pop() if len(targets) == 1 else "", done, "better" if r.met else "under")


def _rep_rows(sets: list[SetResult]) -> list[RepRow]:
    """Every interval of the main sets that have more than one, with what it is when they aren't repeats of one step."""
    rows = []
    for r in sets:
        if len(r.intervals) < 2:
            continue
        several = len({i.step for i in r.intervals}) > 1
        for n, i in enumerate(r.intervals, 1):
            what = f"{n} · {i.amount} {i.label}" if several else f"{n} · {i.amount}"
            # The unit is beside it, on what was done.
            target = i.target.removesuffix(f" {i.unit}") if i.done is not None else i.target
            rows.append(RepRow(what, target, _done_at(i), _off(r.sport, i), i.verdict is Verdict.ON_TARGET))
    return rows


def _no_verdicts(sets: list[SetResult]) -> list[str]:
    """Why a main set has no verdict, one line each."""
    out = []
    for r in sets:
        if r.reason is None:
            continue
        sport, measure = SET_SPORTS[r.sport], _measure(r.sport)
        why = {
            Reason.NOT_ONE: f"the {sport} isn't one activity of its own, so its laps can't be matched to the workout",
            Reason.NO_LAPS: f"the {sport} has no laps to match to the workout's steps",
            Reason.UNMATCHED: f"the {sport}'s laps don't match the workout's steps",
            Reason.NO_VALUE: f"the {sport}'s laps have no {'power' if r.sport is Sport.BIKE else 'distance'}",
        }[r.reason]
        out.append(f"No {measure} verdict: {why}.")
    return out


def _whole_pace(c: Card, settings: Settings) -> tuple[str, str, str, str] | None:
    """The whole session's pace, compared with nothing: for a swim or run without a verdict or stats of its own."""
    sport = c.placement.session.sport
    metres = sum(a.distance_m or 0 for a in c.result.activities)
    if sport not in (Sport.SWIM, Sport.RUN) or not metres or not c.result.minutes:
        return None
    seconds = c.result.minutes * 60
    rests = "" if any(is_open_water(a) for a in c.result.activities) else " with rests"
    if sport is Sport.SWIM:
        pool = settings.pool
        return ("Pace", "", f"{format_pace(pool.pace_shown(seconds / metres * 100))} {pool.pace_unit}{rests}", "")
    return (
        "Pace",
        "",
        f"{format_pace(run_pace_shown(settings, seconds / metres * 1000))} {run_pace_unit(settings)}",
        "",
    )


def _done_tss(store: Store, settings: Settings, c: Card, today: date) -> float:
    zones = hr_zones.heart_rate_zones(store)
    resting = load.recent_resting_hr(store, today)
    total = 0.0
    felt = _felt(store, settings, c)
    for a in c.result.activities:
        fit = load.fit_summary(store, a) if a.sport in ("bike", "run", "swim") else None
        th = load.thresholds_for(a.sport, zones, resting, settings)
        total += load.activity_stress(
            a, th, fit, load.activity_effort(a, settings), felt.get(_activity_key(a), NO_FEEL).effort
        ).tss
    return total


def _activity_key(a: Activity) -> tuple[str, str]:
    return a.source, a.source_id


def _felt(store: Store, settings: Settings, c: Card) -> dict[tuple[str, str], Feel]:
    load.read_fits(store, c.result.activities)  # the watch's effort, before the job got to these files
    return feels(store, week_activities(store, monday_of(c.day)), settings.zone())


def feel_view(feel: Feel, page: str, action: str | None, above: str = "") -> dict:
    """The How it felt card (`templates/_feel.html`): the effort and note, what they are well ``above`` ("what an easy
    run should feel like"), and where the form posts (None for a log by hand, changed in its own form)."""
    return {
        "shown": feel,
        "effort": feel.effort,
        "note": feel.note,
        "said": bool(feel),
        # The effort the watch gave: shown as its own until another is typed, then what it was.
        "watch": feel.watch,
        "from_watch": feel.from_watch,
        "typed": bool(feel.note) or (feel.effort is not None and not feel.from_watch),
        "above": above,
        "words": EFFORT_WORDS,
        "note_length": NOTE_LENGTH,
        "action": action,
        "page": page,
        "change": f"{page}{'&' if '?' in page else '?'}feel=1#feel",
    }


def _session_feel_view(store: Store, settings: Settings, c: Card, back: str | None) -> dict | None:
    """How it felt, for a done session: a synced one's form, or what a log by hand says when it has a note or its effort
    is well above the session's intent (How it went has the rest)."""
    if not c.result.done:
        return None
    log, session = c.result.log, c.placement.session
    feel = session_feel(c.result, {} if log is not None else _felt(store, settings, c))
    above = load.effort_felt(feel.effort, session.intensity, all_out=session.test) is load.EffortFelt.ABOVE
    if log is not None and not feel.note and not above:
        return None
    page = f"/session/{monday_of(c.day).isoformat()}/{session.id}"
    return feel_view(
        feel,
        page + ("?from=today" if back == "today" else ""),
        None if log is not None else f"{page}/feel",
        f"what {c.feel} should feel like" if above else "",
    )


def _comparison(
    c: Card, settings: Settings, paces: list[tuple[str, str, str, str]], planned_tss: int, done_tss: float
) -> list[tuple[str, str, str, str]]:
    """Planned against done, row by row: (what, planned, done, css class of done). ``paces``: the main sets' rows."""
    acts = c.result.activities
    rows = [("Time", duration(c.minutes), duration(c.result.minutes), "")]
    distance = sum(a.distance_m or 0 for a in acts)
    if distance:
        planned = _planned_metres(c, settings)
        rows.append(
            (
                "Distance",
                settings.pool.distance_text(planned) if planned else "",
                _distance(distance, c.placement.session.sport, settings),
                "",
            )
        )
    rows += paces
    main = next((s for s in c.workout.steps if s.main), None)
    heart = [a.avg_hr for a in acts if a.avg_hr]
    if heart:
        rows.append(
            (
                "Heart rate",
                main.zone.replace("Z", "zone ") if main and main.zone else "",
                f"{round(sum(heart) / len(heart))} bpm avg",
                "",
            )
        )
    power = [a.avg_power for a in acts if a.avg_power]
    if power:
        rows.append(("Power", "", f"{round(sum(power) / len(power))} W avg", ""))
    rows.append(("Load", f"{planned_tss} TSS", f"{round(done_tss)} TSS", ""))
    return rows


def _distance(metres: float, sport: Sport, settings: Settings) -> str:
    if sport is Sport.SWIM:
        return settings.pool.distance_text(metres)
    if settings.distance_unit.value == "miles":
        return f"{metres / 1609.344:.1f} mi"
    return f"{metres / 1000:.1f} km"


def _minutes_word(n: int) -> str:
    return f"{n} minute{'s' if n != 1 else ''}"


# The session RPE scale's words (docs/design/README.md, "The effort scale"), for the chosen effort under the chips.
EFFORT_WORDS = {
    1: "Very easy",
    2: "Easy",
    3: "Moderate",
    4: "Somewhat hard",
    5: "Hard",
    6: "Hard",
    7: "Very hard",
    8: "Very hard",
    9: "Very, very hard",
    10: "All out",
}


def _logged_comparison(c: Card, planned_tss: int) -> list[tuple[str, str, str, str]]:
    """Planned against a log by hand: time, effort and load."""
    log = c.result.log
    assert log is not None
    intensity = c.placement.session.intensity.value
    short = "under" if log.minutes < c.minutes else ""
    off = "under" if log.effort and log.effort != c.planned_effort else ""
    return [
        ("Time", duration(c.minutes), duration(log.minutes), short),
        ("Effort", f"{c.planned_effort} of 10, {intensity}", f"{log.effort} of 10" if log.effort else "", off),
        ("Load", f"{planned_tss} TSS", f"{round(load.logged_tss(log))} TSS", ""),
    ]


def _how_it_went(c: Card, on_pace: str = "", tz=None) -> str:
    r = c.result
    if r.log is not None:
        return _how_logged(c, tz)
    if r.linked:
        return _how_linked(c, on_pace)
    if r.status is Status.DONE:
        short = c.minutes - r.minutes
        if short > 0:
            lead = "Close to plan" if r.minutes >= c.minutes * 0.9 else "Shorter than planned"
            return f"{lead}: {_minutes_word(short)} short{on_pace}. It counts as done (over 70% of the planned time)."
        return f"As planned: {r.minutes} minutes against {c.minutes} planned{on_pace}."
    if r.status is Status.PARTIAL:
        return f"Partly done: {r.minutes} of {c.minutes} minutes, under 70% of the planned time."
    return "Nothing was synced for this session on its day, so it counts as missed."


def _how_linked(c: Card, on_pace: str) -> str:
    """How it went, for a session the athlete linked to an activity."""
    r = c.result
    what = " and ".join(links.activity_name(a) for a in r.activities)
    if r.status is Status.PARTIAL:
        counts = f"It counts as partly done: {r.minutes} of {c.minutes} minutes, under 70% of the planned time."
    elif r.minutes < c.minutes:
        counts = f"It counts as done: {r.minutes} of {c.minutes} minutes{on_pace}."
    else:
        counts = f"It counts as done: {r.minutes} minutes against {c.minutes} planned{on_pace}."
    return f"You linked {what} to this session. {counts}"


SESSION_SPORT_WORDS = {"swim": "Swim", "bike": "Ride", "run": "Run", "brick": "Brick", "strength": "Strength"}


def _session_sports(p: Placement) -> set[str]:
    return {"bike", "run"} if p.session.sport is Sport.BRICK else {p.session.sport.value}


def _sport_of(activity) -> Sport | None:
    return next((s for s in Sport if s.value == activity.sport), None)


def activity_when(settings: Settings, activity) -> str:
    """When an activity started, where it was done: "Mon 12:15"."""
    local = activity.local_start(settings.zone())
    return f"{DAY_NAMES[local.weekday()]} {local.hour}:{local.minute:02d}"


def linked_line(settings: Settings, activity) -> dict:
    """A linked activity as the session page lists it."""
    return {
        "name": links.activity_name(activity),
        "detail": " · ".join(activity_facts(settings, activity)),
        "unlink": None,
    }


def activity_facts(settings: Settings, activity) -> list[str]:
    word = links.sport_word(activity)
    facts = [activity_when(settings, activity), duration(round(activity.duration_s / 60))]
    if word != links.activity_name(activity):
        facts.insert(0, word)
    sport = _sport_of(activity)
    if activity.distance_m and sport is not None:
        facts.append(_distance(activity.distance_m, sport, settings))
    return facts


def activity_row(settings: Settings, choice: links.ActivityChoice) -> dict:
    """One row of Link an activity…: the activity's name, sport, start, length and distance, and what it counts for."""
    if choice.linked_to:
        note = f"Linked to {choice.linked_to}"
    elif choice.counts_for:
        note = f"Counts for {choice.counts_for}"
    else:
        note = "Not planned"
    return {
        "key": choice.key,
        "name": links.activity_name(choice.activity),
        "detail": " · ".join(activity_facts(settings, choice.activity)),
        "note": note,
        "taken": bool(choice.linked_to or choice.counts_for),
    }


def _how_logged(c: Card, tz) -> str:
    """How it went, for a session logged by hand."""
    log = c.result.log
    assert log is not None
    at = log.logged_at.astimezone(tz) if tz is not None else log.logged_at
    when = f"Logged by you at {at.hour}:{at.minute:02d}"
    if not log.done:
        return f"{when}: skipped. It counts as missed."
    effort = f" at effort {log.effort}" if log.effort else ""
    if c.result.status is Status.PARTIAL:
        counts = "It counts as partly done (under 70% of the planned time)."
    elif log.minutes < c.minutes:
        counts = "It counts as done (over 70% of the planned time)."
    else:
        counts = "It counts as done."
    line = f"{when}: {log.minutes} of {c.minutes} minutes{effort}. {counts}"
    if log.effort and log.effort > c.planned_effort + 1:
        line += " Harder than planned, so the load uses your effort, not the plan's."
    elif log.effort and log.effort < c.planned_effort - 1:
        line += " Easier than planned, so the load uses your effort, not the plan's."
    return line


def _where(settings: Settings, c: Card) -> str:
    """The When and where card's place: "Indoor trainer at home", "Pool"."""
    if c.place in ("Indoor trainer", "Treadmill"):
        return f"{c.place} at home"
    sport = c.placement.session.sport
    if c.place == "Gym" and sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return f"Gym ({'treadmill' if sport is Sport.RUN else 'spin bike'})"
    return c.place


def _window_line(settings: Settings, windows: list[Window], schedule: Schedule, p: Placement) -> str:
    """The window and its hours, and where the session sits in it: "Evening, 17:30–21:00. The only session in it.",
    or with the pool's or gym's opening hours inside it ("Morning, 5:45–8:30, pool open 6:00–8:30. After the run.")."""
    window = next((w for w in windows if w.name == p.window), None)
    if window is None:
        return p.window
    line = f"{window.name}, {window}"
    place = {Sport.SWIM: Facility.POOL, Sport.STRENGTH: Facility.GYM}.get(p.session.sport)
    open_ = settings.open_ranges(p.day, window.span, place) if place and not p.in_open_water else []
    inside = next((r for r in open_ if r.start <= p.start and p.end <= r.end), None)
    if inside is not None and (inside.start, inside.end) != (window.start, window.end):
        line += f", {place.value} open {inside}"
    together = [q for q in schedule.placements if q.day == p.day and q.window == p.window]
    if len(together) == 1:
        return f"{line}. The only session in it."
    i = together.index(p)
    if i == 0:
        return f"{line}. First, then {_lower_name(together[1].session.name)}."
    return f"{line}. After {_lower_name(together[i - 1].session.name)}."


def _lower_name(name: str) -> str:
    return name[:1].lower() + name[1:]


def _indoors(settings: Settings, p: Placement) -> str:
    """Where a weather move takes an outdoor session: "to the treadmill", "to the trainer", "indoors"."""
    if p.session.sport is Sport.RUN and settings.home_treadmill:
        return "to the treadmill"
    if p.session.sport in (Sport.BIKE, Sport.BRICK) and settings.home_trainer:
        return "to the trainer"
    return "indoors"


def _weather_promise(store: Store, settings: Settings, monday: date, p: Placement) -> str:
    """What the evening re-plan does with an outdoor session if its forecast crosses a limit, as the Forecast card
    says it: what `service.weather_replan` does for it."""
    at = format_clock(forecast_replan.REPLAN_AT)
    check = f"checks again each evening at {at} in the last {conditions.SURE_DAYS} days"
    if p.in_open_water:
        return (
            "The app takes it out of open water, to the pool when that is open, if the forecast has a thunderstorm or "
            f"crosses your wind or cold limit, and {check}."
        )
    edits = store.edits(monday)
    keep = edits.kept(p.session.id)
    if keep is not None and keep.weather_ok:
        return "You put it back here, so the app leaves it here whatever the forecast."
    if p.run_outdoors:
        return (
            "There's no treadmill, gym or track for the run off the bike then. The app moves the brick to better "
            f"hours if the forecast crosses a limit, and {check}."
        )
    if keep is not None and not p.legs:
        away = edits.away_map()
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        inside = any(
            minute_of(r.start) <= start and end <= minute_of(r.end)
            for r in session_ranges(settings, away, p.session, p.day, p.span, True)
        ) and not brick_run_outdoors(settings, away, p.session, p.day, start, p.minutes, True)
        if not inside:
            what = "run" if p.session.sport is Sport.RUN else "ride"
            return (
                f"There's nowhere indoors to {what} then, so it stays where you put it; Trade-offs says so if the "
                "forecast crosses a limit."
            )
        where = _indoors(settings, p)
        return f"The app keeps your day and time: it moves it {where} if the forecast crosses a limit, and {check}."
    return f"The app moves it {_indoors(settings, p)} if the forecast crosses a limit, and {check}."


@dataclass(frozen=True)
class StepMark:
    """A done session's step: complete (a tick), or what was done ("150 m", "6 min")."""

    complete: bool
    done: str = ""


def _step_marks(store: Store, settings: Settings, c: Card) -> list[StepMark | None] | None:
    """One mark per workout line, from the laps of the activity that followed the workout; None when there is no
    single activity with laps that match the steps (the steps then show without marks)."""
    s = c.placement.session
    if not c.result.done or len(c.result.activities) != 1 or s.sport in (Sport.BRICK, Sport.STRENGTH):
        return None
    if s.open_water or is_open_water(c.result.activities[0]):
        return None  # swum by feel, or without a pool's laps
    fit = load.fit_summary(store, c.result.activities[0])
    if fit is None or not fit.laps:
        return None
    completion = step_completion(for_session(s, c.minutes, settings.swim_css_s_per_100m, settings.pool).steps, fit.laps)
    if completion is None:
        return None
    marks: list[StepMark | None] = []
    for line in c.workout.steps:
        parts = [completion[i] for i in line.steps]
        if not any(d.reached for d in parts):
            marks.append(None)
            continue
        planned, done = sum(d.planned for d in parts), sum(d.done for d in parts)
        if done >= planned * STEP_DONE:
            marks.append(StepMark(True))
        elif all(d.metres for d in parts):
            marks.append(StepMark(False, settings.pool.distance_text(settings.pool.lengths(done))))
        else:
            marks.append(StepMark(False, duration_text(round(done))))
    return marks


def _stats(store: Store, settings: Settings, c: Card) -> list[workout_stats.Stats]:
    """The stats of each activity a done session was done with (docs/design/screens/workout.html), one that has a
    recording or imported sets: without either, Planned and done has said it all."""
    if not c.result.done or c.result.log is not None:
        return []
    several = len(c.result.activities) > 1
    found = [workout_stats.stats(store, a, settings, whole=several) for a in c.result.activities]
    return [s for s in found if s.recorded]


def session_view(
    store: Store,
    today: date,
    monday: date,
    session_id: str,
    now: datetime | None = None,
    edit_log: bool = False,
    link_open: bool = False,
    back: str | None = None,
) -> dict | None:
    """Everything the session details page shows, or None when the week has no such session. ``edit_log``: Change
    opened the log form on a logged session; ``link_open``: Link an activity… opened its list."""
    settings = store.settings()
    found = season_with(store, monday)  # this season's week, or a finished season's
    week = next((w for w in found[1] if w.start == monday), None) if found else None
    if week is None:
        return None
    # With this week's own opening hours, where a place has some (`WeekEdits.hours`).
    settings = week_settings(settings, store.edits(monday))
    schedule = week_schedule(store, week, today, now)
    p = next((p for p in schedule.placements if p.session.id == session_id), None)
    mine = p is None  # a session the athlete added on top of the plan (`added.py`)
    if p is None:
        p = next((p for p in added_sessions(store, monday, settings) if p.session.id == session_id), None)
    if p is None:
        return None
    # The session's own plan's goal: its race pace, its targets and its planned load (`plans.SessionSettings`).
    settings = store.session_settings().of(p.session, schedule.plan, settings)
    actuals = actuals_for(store, schedule, today)
    weight = body_weight(store, settings, today)
    forecast = weather.current_forecast(store, settings, now)
    c = card(settings, monday, p, actuals.session(p), None, forecast, today, weight)
    day_targets = None
    if weight is not None and c.fuel is not None and c.fuel.card:
        training = nutrition.training_by_day(store.schedules().values())
        day_targets = nutrition.day_targets(training, c.day, weight, settings)
    sources = {a.source for a in c.result.activities}
    if c.result.log is not None:
        sources = {LOG_SOURCE}
    source_labels = [SOURCE_LABELS.get(s, f"From {s.title()}") for s in sorted(sources)]
    if c.result.linked:
        source_labels = [LINKED]
    # Link an activity… (docs/design/screens/session.html: link, linked): once its day has come, with a data source.
    can_link = store.tracked_from() is not None and c.day <= today
    link_rows = None
    if link_open and can_link:
        choices = links.activity_choices(schedule, p, week_activities(store, monday), actuals, settings.zone(), today)
        link_rows = [activity_row(settings, ch) for ch in choices]
    # On the clock where it was done, the same as the planned times of that day (`matching`).
    first = min(c.result.activities, key=lambda a: a.start, default=None)
    done_at = first.local_start(settings.zone()) if first is not None else None
    # Against a log by hand, on the scale the log is scored on.
    by_hand = c.result.log is not None and c.result.log.done
    synced = frozenset() if by_hand else load.synced_sports(store)
    planned_tss = round(load.planned_tss(p, c.day, settings, synced))
    # Linked to another sport's activity: its pace and distance don't compare with the plan's.
    other_sport = c.result.linked and any(
        a.sport not in _session_sports(p) and not is_multisport(a) for a in c.result.activities
    )
    sets = [] if other_sport else _main_sets(store, settings, c)
    stats = _stats(store, settings, c)
    compare = []
    log = c.result.log
    if log is not None and log.done:
        done_at = None  # the planned start, not when it was done
        compare = _logged_comparison(c, planned_tss)
    elif c.result.done:
        paces = [_set_row(r, len(sets) > 1) for r in sets if r.reason is None]
        # Without a verdict the stats have the whole session's pace; without stats it is a row, compared with nothing.
        if sets and not paces and not stats and (whole := _whole_pace(c, settings)):
            paces = [whole]
        compare = _comparison(c, settings, paces, planned_tss, _done_tss(store, settings, c, today))
        if other_sport:
            done_sports = ", ".join(dict.fromkeys(links.sport_word(a) for a in c.result.activities))
            planned_sport = SESSION_SPORT_WORDS.get(p.session.sport.value, p.session.sport.value.capitalize())
            compare = [("Sport", planned_sport, done_sports, "under")] + [
                row for row in compare if row[0] not in ("Distance", "Pace")
            ]
        compare += session_weather.compare_rows(store, settings, c.result.activities)
    now_minute = minute_now(settings, today, now, athlete_zone(store, now) if now else None)
    loggable = can_log(c, today, now_minute)
    why = purpose(p.session.name, p.session.sport, p.session.intensity)
    # The versions distinct at the session's placed length (a short session may have fewer).
    css = settings.swim_css_s_per_100m
    count = variant_count(p.session.name, p.session.sport, p.session.intensity, c.minutes, css)
    # "Try another version": an upcoming session whose workout has other versions, in a week that varies.
    # Change length or place: a session still ahead, at home. One already started stays as long as it was.
    ahead = c.day > today or (c.day == today and (now_minute is None or first_minute(p) > now_minute))
    can_change = ahead and not c.result.status and not p.away and bool(p.minutes)
    edits = store.edits(monday)
    usual = places.usual_place(settings, p)
    change_form = {
        "strength": p.session.sport is Sport.STRENGTH,
        "minutes": edits.lengths.get(p.session.id, ""),
        "planned": p.minutes,
        "range": STRENGTH_MINUTES,
        "places": settings.saved_places,
        "place": picked.id if (picked := places.picked_place(settings, p)) else "",
        "usual": usual.name if usual else None,
    }
    varies = count > 1 and not fixed_week(week) and not c.result.status and c.day >= today and not loggable
    varies, can_change = varies and not mine, can_change and not mine
    return {
        # A session the athlete added on top of the plan: theirs to remove, while it is still ahead.
        "added": added.added_id(session_id) if mine else None,
        "can_remove": mine and not c.result.status and not is_past(week, today),
        "versions": (p.session.variant % count + 1, count) if varies else None,
        "change_form": change_form if can_change else None,
        "week": week,
        "card": c,
        "purpose": f"{week.phase.value} · {why}" if why else "",
        "marks": _step_marks(store, settings, c),
        "day": day_label(c.day),
        "starts": f"{format_clock(p.start)}, ends {format_clock(p.end)}",
        "window_line": "You added it on top of the plan."
        if mine
        else _window_line(settings, day_windows(store, settings, monday, p.day), schedule, p),
        "where": _where(settings, c),
        "indoors": _indoors(settings, p),
        "weather_promise": _weather_promise(store, settings, monday, p),
        "past": c.day < today or is_past(week, today),
        "done_at": f"{done_at.hour}:{done_at.minute:02d}" if done_at else None,
        "sources": source_labels,
        "can_link": can_link,
        "link_rows": link_rows,
        "linked": [linked_line(settings, a) for a in c.result.activities] if c.result.linked else [],
        "compare": compare,
        "reps": _rep_rows(sets),
        "no_verdicts": _no_verdicts(sets),
        "stats": stats,
        "feel": _session_feel_view(store, settings, c, back),
        "note_length": NOTE_LENGTH,
        "how": _how_it_went(c, verdict_words(sets), settings.zone()) if c.result.status else None,
        # Log this session (docs/design/screens/session.html, log and logged): the form, shown while nothing is
        # logged or synced or when Change opens it, filled with the log or the plan.
        "log_form": loggable and (log is None or edit_log) and link_rows is None,
        "log_values": {
            "skipped": log is not None and not log.done,
            "minutes": log.minutes if log is not None and log.done else c.minutes,
            "effort": log.effort if log is not None and log.done and log.effort else c.planned_effort,
            "note": log.note if log is not None and log.done else None,
        },
        "logged": log,
        "not_logged": loggable and c.result.status is None,
        "needs_source": no_sources(store),
        "efforts": EFFORT_WORDS,
        "why": _why(settings, schedule, p),
        "replan_at": format_clock(forecast_replan.REPLAN_AT),
        "sure_days": conditions.SURE_DAYS,
        "planned_tss": planned_tss,
        "day_targets": day_targets,
        "commute": commute_details(settings, schedule, p, c, today, forecast) if p.legs else None,
        "is_today": c.day == today,
        "terms": [] if c.result.status or loggable else terms(c, settings.pool),
        # Over with nothing synced or logged: no profile, watch or other version, only the log (session.html log).
        "over": loggable and c.result.status is None or c.result.log is not None,
    }


# The words a session's page uses that a beginner may not know, in plain words (docs/design/README.md: a small
# addition inside Session details). Each shows only when the page uses it.
TERMS = (
    ("Key", "A session that matters most this week: the plan keeps it first and makes it up if it's missed."),
    ("Brick", "A ride with a run straight after it, to get used to running on tired legs."),
    ("CSS", "Critical swim speed: the pace per 100 m you could hold for about 30 minutes of hard, steady swimming."),
    ("FTP", "Functional threshold power: the power you could hold for about an hour on the bike."),
    ("Z1–Z5", "Your training zones, from easy (zone 1) to very hard (zone 5), set from your thresholds."),
    ("RPE", "Perceived effort: how hard it feels, from 1 (very easy) to 10 (all out)."),
    ("TSS", "Training stress score: a session's load from how long and how hard it is. An hour at threshold is 100."),
)


def terms(c: Card, pool: Pool = DEFAULT_POOL) -> list[tuple[str, str]]:
    """The terms Session details uses for this session, with what they mean."""
    w = c.workout
    text = " ".join([w.basis, w.note, *(f"{s.what} {s.target} {s.zone}" for s in w.steps)])
    found = {
        "Key": c.key,
        "Brick": c.sport == Sport.BRICK.value,
        "CSS": "CSS" in text,
        "FTP": "FTP" in text,
        "Z1–Z5": re.search(r"\bZ[1-5]\b|\bzone [1-5]\b", text) is not None,
        "RPE": "RPE" in text,
        "TSS": True,  # When and where's planned load
    }
    return [
        (term, meaning.replace("per 100 m ", f"per 100 {pool.unit.value} ")) for term, meaning in TERMS if found[term]
    ]


def commute_details(
    settings: Settings, schedule: Schedule, p: Placement, c: Card, today: date, forecast: Forecast | None
) -> dict:
    """Session details for a session on the commute: its parts with their times and what to do, what happens between
    them, why it is in parts, and Skip commute today."""
    commute = settings.commute
    views = commute_view.parts(p)
    day = c.day
    # Each leg's forecast for its own hours, while the day is still ahead.
    forecasts = {
        v.leg.direction: session_forecast(settings, forecast, day, TimeRange(start=v.start, end=v.end), today)
        for v in views
        if v.leg is not None and day >= today
    }

    def icy(leg) -> bool:
        f = forecasts.get(leg.direction)
        return f is not None and f.icy

    rows = []
    for a, b in zip(views, [*views[1:], None], strict=True):
        if a.leg is not None:
            target = (
                commute_view.leg_target(p, a.leg, commute, icy(a.leg))
                if commute_view.whole_commute(p)
                else f"{commute_view.route(commute, a.leg.direction, settings)}, outdoors. Fixed length: the route "
                f"takes {a.minutes} minutes."
            )
            rows.append({"when": a.times, "part": a, "target": target, "minutes": a.minutes})
        else:
            rows.append({"when": a.times, "part": a, "target": f"{_where(settings, c)}.", "minutes": a.minutes})
        between = commute_view.transit_reason(commute, p) if b is not None and b.leg is None and a.leg else None
        missing = commute_view.missing_leg(p)
        if b is not None and missing is not None and a.leg is not None and b.leg is None and commute is not None:
            rows.append(
                {
                    "between": True,
                    "when": format_clock(commute.leaves(missing)),
                    "icon": commute_view.LEG_ICONS[missing],
                    "what": "Transit home" if missing is Direction.HOME else "Transit to work",
                    "target": f"{between[:1].upper()}{between[1:]}." if between else "",
                }
            )
    leg = next(iter(p.legs))
    word = commute_view.sport_word(p.session)
    name = p.session.name[:1].lower() + p.session.name[1:]
    legs = " and ".join(f"the leg {v.leg.label.lower()}" for v in views if v.leg)
    if commute_view.whole_commute(p):
        each = "each way" if len(p.legs) > 1 else leg.label.lower()
        if p.total_minutes > p.session.minutes:
            # The legs are longer than the session: it grows to their length rather than being cut short.
            why = (
                f"The {name} is {p.session.minutes} minutes and goes on the commute: {leg.minutes} minutes {each}. "
                f"A leg always takes its usual time, so it is {p.total_minutes} minutes, "
                f"{p.total_minutes - p.session.minutes} more than planned: keep the extra easy. Another "
                f"{word} this week is that much shorter."
            )
        elif p.total_minutes < p.session.minutes:
            # Legs a little short of the session carry it alone, rather than leaving minutes too few for a window.
            why = (
                f"The {name} is {p.session.minutes} minutes and goes on the commute: {leg.minutes} minutes {each}. "
                f"A leg always takes its usual time, so it is {p.total_minutes} minutes, "
                f"{p.session.minutes - p.total_minutes} less than planned: too few to be worth a session of their own."
            )
        else:
            why = (
                f"The {name} fits on the commute: {leg.minutes} minutes {each}. The legs are fixed length: the "
                "plan never stretches them."
            )
    else:
        why = (
            f"Your commute is a fixed {leg.minutes}-minute {word} each way. Today's {name} is {p.session.minutes} "
            f"minutes, so {legs} {'covers' if len(p.legs) == 1 else 'cover'} "
            f"{sum(v.minutes for v in views if v.leg)} and the rest goes in the {p.window.lower()} window. The legs "
            "never stretch: if you arrive early, walk the rest."
        )
    when_parts = ", ".join(f"{v.times} {v.leg.label.lower() if v.leg else 'in the ' + v.window.lower()}" for v in views)
    # "0 °C at 8:10, freezing rain forecast 8:00–9:00; 2 °C at 17:00, dry. Re-planned Tuesday evening if it holds."
    legs_ahead = [(v, f) for v in views if v.leg is not None and (f := forecasts.get(v.leg.direction)) is not None]
    leg_forecast = "; ".join(f.at(v.start) for v, f in legs_ahead) or None
    note = next((f.replan_note for _, f in legs_ahead if f.replan_note), None)
    if leg_forecast and note:
        leg_forecast = f"{leg_forecast}. {note}"
    return {
        "parts": rows,
        "count": len(views),
        "head": commute_view.whole_line(p).split(": ", 1)[1],
        "starts": " and ".join(format_clock(v.start) for v in views),
        "total": p.total_minutes,
        "whole": commute_view.whole_commute(p),
        "why": why,
        "when_parts": when_parts,
        "route": commute_view.route(commute, Direction.TO_WORK, settings) + ", outdoors",
        "forecast": leg_forecast,
        # "15 minutes to work and 15 minutes home. Nothing else to run today."
        "banner": f"{' and '.join(f'{v.minutes} minutes {v.leg.label.lower()}' for v in views if v.leg)}. Nothing "
        f"else to {word} {'today' if c.day == today else 'that day'}.",
        "word": word,
        "skip": f"/week/{monday_of(day).isoformat()}/commute/{day.weekday()}/skip" if day >= today else None,
        "window_part": next((f"Part {v.n} in the" for v in views if v.leg is None), ""),
        "leg_steps": [
            {
                "part": v.leg.label,
                "what": f"{v.minutes} min easy, conversational",
                "target": commute_view.leg_step_target(p, v.leg, icy(v.leg)),
            }
            for v in views
            if v.leg is not None
        ],
    }
