"""The Today page and the session details page: what the templates `today.html` and `session.html` show.

Both read the solved weeks, the matched activities and readiness, and describe each session with the workout library
(`workouts.py`). The forecast shows for outdoor runs and rides when there is one (`weather.py`); fuelling targets for
the day and during sessions come from `nutrition.py` (the day's targets need a body weight).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import garmin, health_import, macrofactor, nutrition, readiness, weather
from .load import placement_tss
from .matching import Result, Status
from .plan import Intensity, Sport, Week, is_past, monday_of, season, week_for
from .planner import ChangeKind
from .races import race_pace
from .scheduler import SLOTS, FixedEvent, FixedKind, Placement, Schedule, explain
from .service import actuals_for, week_schedule
from .settings import DAY_NAMES, SLOT_LABELS, Settings, format_clock
from .store import Store
from .weather import Forecast, SlotForecast, slot_forecast
from .workouts import Described, describe, for_session, swim_metres

SPORT_ICONS = {
    Sport.SWIM: "swim",
    Sport.BIKE: "bike",
    Sport.RUN: "run",
    Sport.BRICK: "brick",
    Sport.STRENGTH: "strength",
}
LONG_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DURING_WHAT = {"bike": "ride", "run": "run", "swim": "swim"}  # "Includes the 180–270 g during the ride."
SOURCE_LABELS = {"garmin": "From Garmin", "health": "From Apple Health", "macrofactor": "From MacroFactor"}


def duration(minutes: int) -> str:
    """As the cards show it: 40 min, 3 h, 2 h 15."""
    if minutes < 120:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d}" if m else f"{h} h"


def place(settings: Settings, p: Placement) -> tuple[str, str]:
    """Where a session happens, and its icon."""
    sport = p.session.sport
    if sport is Sport.SWIM:
        return "Pool", "pool"
    if sport is Sport.STRENGTH:
        return "Gym", "indoor"
    if not p.indoor:
        return "Outdoors", "outdoor"
    if sport is Sport.RUN:
        return ("Treadmill" if settings.home_treadmill else "Indoors"), "indoor"
    return ("Indoor trainer" if settings.home_trainer else "Gym"), "indoor"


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
    slot: str
    hard: bool
    moderate: bool
    key: bool
    shortened: bool
    result: Result
    workout: Described
    is_next: bool = False
    forecast: SlotForecast | None = None
    fuel: nutrition.SessionFuelling | None = None
    # A rule's change to this session ("Was sweet-spot intervals (75 min, hard). Readiness is red.") and where to
    # post its Undo (`adaptation.py`).
    rule_change: str | None = None
    undo: str | None = None
    # A swim's planned distance in metres, when the swim CSS gives one.
    metres: int | None = None

    @property
    def place_short(self) -> str:
        """Where, as the compact cards (Tomorrow) say it: "Trainer" for the indoor trainer."""
        return "Trainer" if self.place == "Indoor trainer" else self.place

    @property
    def done_metres(self) -> int | None:
        """The distance a done swim covered, from its synced activities."""
        if self.placement.session.sport is not Sport.SWIM:
            return None
        metres = sum(a.distance_m or 0 for a in self.result.activities)
        return round(metres) or None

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
    label, icon = place(settings, p)
    sport_of_targets = Sport.BIKE if s.sport is Sport.BRICK else s.sport
    workout = for_session(s, p.minutes)
    effort = race_pace(settings, monday + timedelta(days=p.day))
    return Card(
        placement=p,
        day=monday + timedelta(days=p.day),
        href=session_href(monday, p, back),
        sport=s.sport.value,
        icon=SPORT_ICONS[s.sport],
        name=s.name,
        minutes=p.minutes,
        duration=duration(p.minutes),
        place=label,
        place_icon=icon,
        slot=SLOT_LABELS[p.slot],
        hard=s.endurance and s.intensity is Intensity.HARD,
        moderate=s.intensity is Intensity.MODERATE,
        key=s.key,
        shortened=p.shortened,
        result=result,
        workout=describe(workout, sport_of_targets, settings, effort),
        metres=_swim_metres(workout, settings, effort) if s.sport is Sport.SWIM else None,
        forecast=_forecast(settings, forecast, p, monday + timedelta(days=p.day), today),
        fuel=nutrition.session_fuelling(p.minutes, weight, settings) if s.endurance else None,
    )


def _swim_metres(workout, settings: Settings, effort) -> int | None:
    """A swim's planned distance: its steps' metres, to the nearest 100 m. None without a swim CSS."""
    total = 0
    for step in workout.steps:
        one = step.distance_m or swim_metres(step.seconds, step.target, settings, effort)
        if one is None:
            return None
        total += one * step.repeats
    return round(total, -2) or None


@dataclass
class Event:
    """An other activity or the race, in its slot."""

    label: str
    minutes: int
    race: bool
    hard: bool
    moderate: bool
    legs: bool
    result: Result
    # Its clock time when the athlete gave a start time in Settings: "19:30–21:00".
    times: str | None = None


def _event_times(settings: Settings | None, e: FixedEvent) -> str | None:
    """The other activity's clock time on that day and slot, from its usual times in Settings."""
    if settings is None or e.kind is not FixedKind.ACTIVITY or not e.minutes:
        return None
    for a in settings.activities:
        if a.name != e.label:
            continue
        for t in a.times:
            if t.weekday == e.day and t.slot is e.slot and t.start is not None:
                start = datetime.combine(date.min, t.start)
                end = start + timedelta(minutes=e.minutes)
                return f"{format_clock(start.time())}–{format_clock(end.time())}"
    return None


def event(e: FixedEvent, result: Result, settings: Settings | None = None) -> Event:
    return Event(
        label=e.label,
        minutes=e.minutes,
        race=e.kind is FixedKind.RACE,
        hard=e.hard,
        moderate=e.intensity is not None and e.intensity.value == "moderate",
        legs=e.legs,
        result=result,
        times=_event_times(settings, e),
    )


@dataclass
class Slot:
    name: str
    times: str
    cards: list[Card]
    events: list[Event]
    # An empty slot shows ("Nothing planned.") only when nothing comes after it that day.
    shown: bool = True


def _week_of(store: Store, settings: Settings, day: date, today: date) -> tuple[Week, Schedule] | None:
    week = week_for(settings, monday_of(day))
    if week is None:
        return None
    return week, week_schedule(store, week, today)


def _first_ahead(cards: list[Card]) -> Card | None:
    return next((c for c in cards if c.result.status is None), None)


def _forecast(settings: Settings, forecast: Forecast | None, p: Placement, day: date, today: date | None):
    """The slot's forecast for an outdoor run or ride still ahead."""
    if p.indoor or p.session.sport not in OUTDOOR_SPORTS or today is None or day < today:
        return None
    return slot_forecast(settings, forecast, day, p.slot, today)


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


def body_weight(store: Store, settings: Settings, day: date) -> float | None:
    """The athlete's weight for fuelling: the 7-day trend, else the weight in Settings."""
    return nutrition.current_weight(nutrition.weight_trend(health_import.daily(store)), settings, day)


def today_view(store: Store, today: date, now: datetime | None = None) -> dict:
    """Everything the Today page shows."""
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
        "readiness": readiness.for_day(store, today),
        "fuel": None,
        "fuel_note": "",
        "tomorrow": [],
        "tomorrow_events": [],
        "tomorrow_monday": monday_of(today + timedelta(days=1)),
        "first_day": weeks[0].start,
        "race_date": settings.race_date,
        "made_easy": False,
        "during_what": "training",
        "sources_hint": no_sources(store) and store.state(SOURCES_HINT_DISMISSED) is None,
        "needs_garmin": store.saved_secret(garmin.KEY_NAME) is None,
        "weight_from_settings": False,
    }
    if found is None:
        return view
    week, schedule = found
    view["week"] = week
    weight = body_weight(store, settings, today)
    actuals = actuals_for(store, schedule, today)
    weekday = today.weekday()
    slots = []
    for slot in SLOTS:
        cards = [
            card(settings, week.start, p, actuals.session(p), "today", forecast, today, weight)
            for p in schedule.placements
            if p.day == weekday and p.slot is slot
        ]
        events = [
            event(f, actuals.event(f), settings)
            for f in schedule.fixed
            if f.day == weekday and f.slot is slot and f.kind is not FixedKind.BLOCKED
        ]
        slots.append(Slot(SLOT_LABELS[slot], str(settings.slot_times[slot]), cards, events))
    # Today's sessions a readiness rule made easy say what they were, with Undo.
    easier = {c.session: c for c in store.edits(week.start).active(ChangeKind.EASIER)}
    for c in (c for s in slots for c in s.cards):
        change = easier.get(c.placement.session.id)
        if change is not None and change.weekday == weekday:
            c.rule_change = f"Was {change.was}. {change.reason}"
            c.undo = f"/week/{week.start.isoformat()}/changes/{change.key}/undo"
            view["made_easy"] = True
    if (ahead := _first_ahead([c for s in slots for c in s.cards])) is not None:
        ahead.is_next = True
    for i, slot in enumerate(slots):
        slot.shown = bool(slot.cards or slot.events) or not any(s.cards or s.events for s in slots[i + 1 :])
    view["slots"] = slots
    view["rest"] = not any(s.cards or s.events for s in slots)
    view["fuel"] = nutrition.fuelling_today(store, today)
    trend = nutrition.weight_trend(health_import.daily(store))
    unweighed = settings.model_copy(update={"body_weight_kg": None})
    view["weight_from_settings"] = nutrition.current_weight(trend, unweighed, today) is None
    fuelled = [c for s in slots for c in s.cards if c.fuel and c.fuel.carbs_total_g]
    view["during_what"] = DURING_WHAT.get(fuelled[0].sport, "training") if len(fuelled) == 1 else "training"
    if view["fuel"] is not None and not view["fuel"].long_day:
        view["fuel_note"] = nutrition.next_long_note(nutrition.training_by_day(store.schedules().values()), today)

    # Yesterday's missed sessions, when yesterday is in this plan.
    yesterday = today - timedelta(days=1)
    before = _week_of(store, settings, yesterday, today) if yesterday >= weeks[0].start else None
    if before is not None:
        past_week, past_schedule = before
        past = actuals if past_week.start == week.start else actuals_for(store, past_schedule, today)
        view["missed"] = [
            p.session.name
            for p in past_schedule.placements
            if p.day == yesterday.weekday() and past.session(p).status is Status.MISSED
        ]

    tomorrow = today + timedelta(days=1)
    after = _week_of(store, settings, tomorrow, today)
    if after is not None:
        next_week, next_schedule = after
        order = {s: i for i, s in enumerate(SLOTS)}
        placements = sorted(
            (p for p in next_schedule.placements if p.day == tomorrow.weekday()), key=lambda p: order[p.slot]
        )
        view["tomorrow"] = [card(settings, next_week.start, p, Result(None)) for p in placements]
        view["tomorrow_events"] = [
            (SLOT_LABELS[f.slot], event(f, Result(None)))
            for f in sorted(next_schedule.fixed, key=lambda f: order[f.slot])
            if f.day == tomorrow.weekday() and f.kind is not FixedKind.BLOCKED
        ]
    return view


def _why(settings: Settings, schedule: Schedule, p: Placement) -> list[str]:
    """The week's trade-offs that are about this session."""
    day = DAY_NAMES[p.day]
    return [n for n in explain(settings, schedule) if p.session.name in n and (day in n or "Dropped" in n)]


def _comparison(c: Card, settings: Settings) -> list[tuple[str, str, str]]:
    """Planned against done, row by row: (what, planned, done)."""
    acts = c.result.activities
    rows = [("Time", duration(c.minutes), duration(c.result.minutes))]
    distance = sum(a.distance_m or 0 for a in acts)
    if distance:
        rows.append(("Distance", "", _distance(distance, c.placement.session.sport, settings)))
    main = next((s for s in c.workout.steps if s.main), None)
    heart = [a.avg_hr for a in acts if a.avg_hr]
    if heart:
        rows.append(
            (
                "Heart rate",
                main.zone.replace("Z", "zone ") if main and main.zone else "",
                f"{round(sum(heart) / len(heart))} bpm avg",
            )
        )
    power = [a.avg_power for a in acts if a.avg_power]
    if power:
        rows.append(("Power", "", f"{round(sum(power) / len(power))} W avg"))
    return rows


def _distance(metres: float, sport: Sport, settings: Settings) -> str:
    if sport is Sport.SWIM:
        return f"{round(metres):,} m"
    if settings.distance_unit.value == "miles":
        return f"{metres / 1609.344:.1f} mi"
    return f"{metres / 1000:.1f} km"


def _how_it_went(c: Card) -> str:
    r = c.result
    if r.status is Status.DONE:
        short = c.minutes - r.minutes
        if short > 0:
            close = (
                "Close to plan." if r.minutes >= c.minutes * 0.9 else "It counts as done from 70% of the planned time."
            )
            return f"Done: {r.minutes} of {c.minutes} minutes. {close}"
        return f"Done: {r.minutes} minutes against {c.minutes} planned."
    if r.status is Status.PARTIAL:
        return f"Partly done: {r.minutes} of {c.minutes} minutes, under 70% of the planned time."
    return "Nothing was synced for this session on its day, so it counts as missed."


def session_view(
    store: Store,
    today: date,
    monday: date,
    session_id: str,
    now: datetime | None = None,
) -> dict | None:
    """Everything the session details page shows, or None when the week has no such session."""
    settings = store.settings()
    week = week_for(settings, monday)
    if week is None:
        return None
    schedule = week_schedule(store, week, today)
    p = next((p for p in schedule.placements if p.session.id == session_id), None)
    if p is None:
        return None
    actuals = actuals_for(store, schedule, today)
    weight = body_weight(store, settings, today)
    forecast = weather.current_forecast(store, settings, now)
    c = card(settings, monday, p, actuals.session(p), None, forecast, today, weight)
    day_targets = None
    if weight is not None and c.fuel is not None and c.fuel.card:
        training = nutrition.training_by_day(store.schedules().values())
        day_targets = nutrition.day_targets(training, c.day, weight, settings)
    sources = {a.source for a in c.result.activities}
    done_at = min((a.start for a in c.result.activities), default=None)
    if done_at is not None:
        done_at = done_at.astimezone(settings.zone())
    return {
        "week": week,
        "card": c,
        "day": day_label(c.day),
        "slot_times": str(settings.slot_times[p.slot]),
        "past": c.day < today or is_past(week, today),
        "done_at": f"{done_at.hour}:{done_at.minute:02d}" if done_at else None,
        "sources": [SOURCE_LABELS.get(s, f"From {s.title()}") for s in sorted(sources)],
        "compare": _comparison(c, settings) if c.result.done else [],
        "how": _how_it_went(c) if c.result.status else None,
        "why": _why(settings, schedule, p),
        "replan_at": format_clock(weather.REPLAN_AT),
        "sure_days": weather.SURE_DAYS,
        "planned_tss": round(placement_tss(p.minutes, p.session.intensity)),
        "day_targets": day_targets,
    }
