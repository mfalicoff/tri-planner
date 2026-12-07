"""Builds a week's solver request from settings, the week's own edits and the week before."""

from __future__ import annotations

import zlib
from dataclasses import replace
from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, model_validator

from .plan import Intensity, Phase, Session, Sport, Week, race_type, season, sessions_for
from .scheduler import (
    SLOTS,
    DayBefore,
    FixedEvent,
    FixedKind,
    Placement,
    Schedule,
    ScheduleRequest,
    explain,
    solve,
)
from .settings import LEGACY_HOCKEY, Settings, SlotName
from .workouts import variant_count

if TYPE_CHECKING:
    from .matching import WeekActuals


class BlockedSlot(BaseModel):
    weekday: int = Field(ge=0, le=6)
    slot: SlotName


class Occurrence(BaseModel):
    """One time an other activity happens in a week."""

    activity: str
    weekday: int = Field(ge=0, le=6)
    slot: SlotName
    # The activity's usual length when not set.
    minutes: int | None = Field(default=None, ge=15, le=600)

    def same_time(self, other: Occurrence) -> bool:
        return (self.activity, self.weekday, self.slot) == (other.activity, other.weekday, other.slot)


class Rule(StrEnum):
    """The rules that change the plan (`adaptation.py`)."""

    MISSED = "missed"
    READINESS = "readiness"
    FATIGUE = "fatigue"
    RAMP = "ramp"
    FUELLING = "fuelling"


class ChangeKind(StrEnum):
    EASIER = "easier"  # a hard session became its easy version
    RETRY = "retry"  # a missed session goes back into the open days
    HOURS = "hours"  # the week's hours are capped


class Change(BaseModel):
    """A change a rule made to one week, with its reason. Undone changes stay, so the rule doesn't act again."""

    rule: Rule
    kind: ChangeKind
    reason: str
    # EASIER and RETRY: the session, and where it was (day, slot, indoors) when the rule acted.
    session: str | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    slot: SlotName | None = None
    indoor: bool | None = None
    # What the session was: "sweet-spot intervals (75 min, hard)".
    was: str | None = None
    # HOURS: the most hours the week may hold. With `carbs`, the week's carbohydrate targets go to the top of
    # each day's range.
    hours: float | None = None
    carbs: bool = False
    undone: bool = False

    @property
    def key(self) -> str:
        return f"{self.rule.value}-{self.session}" if self.session else self.rule.value


class Keep(BaseModel):
    """Undo of a change the app made: the session stays in this slot, as it was, through every re-solve."""

    session: str
    weekday: int = Field(ge=0, le=6)
    slot: SlotName
    indoor: bool


class WeekEdits(BaseModel):
    """Changes to one week. `activities` replaces the usual week's other activities when set.

    `changes` are what the rules did (`adaptation.py`); `keep` holds sessions the athlete put back with Undo.
    """

    activities: list[Occurrence] | None = None
    blocked: list[BlockedSlot] = Field(default_factory=list)
    changes: list[Change] = Field(default_factory=list)
    keep: list[Keep] = Field(default_factory=list)
    # "Try another version": the workout version the athlete picked for a session, by session id.
    variants: dict[str, int] = Field(default_factory=dict)

    def active(self, kind: ChangeKind | None = None) -> list[Change]:
        return [c for c in self.changes if not c.undone and (kind is None or c.kind is kind)]

    def change(self, key: str) -> Change | None:
        return next((c for c in self.changes if c.key == key), None)

    def kept(self, session: str) -> Keep | None:
        return next((k for k in self.keep if k.session == session), None)

    def keep_session(self, keep: Keep) -> None:
        self.keep = [k for k in self.keep if k.session != keep.session] + [keep]

    @model_validator(mode="before")
    @classmethod
    def _migrate_hockey(cls, data):
        # Week edits saved before other activities held hockey games and practices.
        if isinstance(data, dict) and "hockey" in data:
            data = dict(data)
            hockey = data.pop("hockey")
            if "activities" not in data and hockey is not None:
                data["activities"] = [
                    {
                        "activity": LEGACY_HOCKEY.get(h.get("kind"), LEGACY_HOCKEY["game"]),
                        "weekday": h["weekday"],
                        "slot": h["slot"],
                        "minutes": h.get("minutes"),
                    }
                    for h in hockey
                ]
        return data


def usual_occurrences(settings: Settings) -> list[Occurrence]:
    return [Occurrence(activity=a.id, weekday=t.weekday, slot=t.slot) for a in settings.activities for t in a.times]


def occurrences_for(settings: Settings, edits: WeekEdits | None) -> list[Occurrence]:
    """This week's other activities by day and slot. Ones whose activity was deleted in settings are left out."""
    chosen = edits.activities if edits is not None and edits.activities is not None else usual_occurrences(settings)
    known = {a.id for a in settings.activities}
    order = list(SlotName)
    return sorted((o for o in chosen if o.activity in known), key=lambda o: (o.weekday, order.index(o.slot)))


def fixed_events(settings: Settings, week: Week, edits: WeekEdits | None) -> list[FixedEvent]:
    events: list[FixedEvent] = []
    for o in occurrences_for(settings, edits):
        a = settings.activity(o.activity)
        assert a is not None
        events.append(
            FixedEvent(
                o.weekday,
                o.slot,
                FixedKind.ACTIVITY,
                a.name,
                o.minutes or a.minutes,
                intensity=a.intensity,
                legs=a.legs,
            )
        )
    for b in edits.blocked if edits else []:
        events.append(FixedEvent(b.weekday, b.slot, FixedKind.BLOCKED, "Blocked"))
    if week.race_week:
        race_day = settings.race_date.weekday()
        race_minutes = race_type(settings).race_minutes(settings.goal_seconds)
        events = [e for e in events if e.day != race_day]
        events.append(FixedEvent(race_day, SlotName.AM, FixedKind.RACE, settings.race_name, race_minutes))
        for slot in (SlotName.MID, SlotName.PM):
            events.append(FixedEvent(race_day, slot, FixedKind.BLOCKED, "Race day"))
    # One event per slot: the last one entered wins.
    by_slot = {(e.day, e.slot): e for e in events}
    return list(by_slot.values())


# The easy version of a hard session, by sport.
EASY_NAMES = {
    Sport.SWIM: "Easy swim",
    Sport.BIKE: "Easy spin",
    Sport.RUN: "Easy run",
    Sport.BRICK: "Easy brick",
}


def easy_version(session: Session) -> Session:
    """The same session at easy intensity: same sport, length and slot rules, no longer a key session."""
    return replace(session, name=EASY_NAMES.get(session.sport, session.name), intensity=Intensity.EASY, key=False)


def adjusted_week(week: Week, edits: WeekEdits | None) -> Week:
    """The week with its hours capped by the rules' changes."""
    caps = [c.hours for c in edits.active(ChangeKind.HOURS) if c.hours is not None] if edits else []
    return replace(week, hours=min([week.hours, *caps])) if caps else week


def week_sessions(settings: Settings, week: Week, edits: WeekEdits | None) -> list[Session]:
    """The week's sessions after the rules' changes: hours capped, hard sessions made easy, each with the version of
    its workout this week."""
    sessions = sessions_for(settings, adjusted_week(week, edits))
    weeks = season(settings)
    sessions = [replace(s, variant=variant_of(weeks, week, s, edits)) for s in sessions]
    easier = {c.session for c in edits.active(ChangeKind.EASIER)} if edits else set()
    return [easy_version(s) if s.id in easier and s.hard else s for s in sessions]


def fixed_week(week: Week) -> bool:
    """A week whose sessions keep their base version: recovery, test, race and taper weeks stay simple."""
    return week.recovery or week.test or week.race_week or week.phase is Phase.TAPER


def variant_of(weeks: list[Week], week: Week, s: Session, edits: WeekEdits | None = None) -> int:
    """The version of a session's workout in ``week``: the athlete's pick, else the season's rotation."""
    n = variant_count(s.name, s.sport)
    if n < 2:
        return 0
    if edits is not None and s.id in edits.variants:
        return edits.variants[s.id] % n
    return rotation(weeks, f"{s.name}/{s.id}", n).get(week.index, 0)


def rotation(weeks: list[Week], key: str, n: int) -> dict[int, int]:
    """Week index → version, for ``n`` versions over the season. Deterministic (a re-solve never reshuffles it):
    fixed weeks take the base version 0, and other weeks step through the versions from a start set by ``key``,
    never repeating the previous week's and leaving the base for a week next to a fixed one."""
    out: dict[int, int] = {}
    turn = zlib.crc32(key.encode()) % n
    previous = None
    for i, w in enumerate(weeks):
        if fixed_week(w):
            out[w.index] = previous = 0
            continue
        next_fixed = i + 1 < len(weeks) and fixed_week(weeks[i + 1])
        for step in range(n):
            choice = (turn + step) % n
            if choice != previous and not (choice == 0 and next_fixed):
                break
        out[w.index] = previous = choice
        turn = choice + 1
    return out


def day_before(previous_week: Schedule | None) -> DayBefore | None:
    if previous_week is None:
        return None
    sunday = [p for p in previous_week.placements if p.day == 6]
    fixed = [f for f in previous_week.fixed if f.day == 6]
    return DayBefore(
        hard=any(p.session.endurance and p.session.hard for p in sunday) or any(f.hard for f in fixed),
        strength=any(p.session.sport is Sport.STRENGTH for p in sunday),
        hard_activity=any(f.hard_activity for f in fixed),
        legs=any(p.session.sport is Sport.STRENGTH and p.session.legs for p in sunday) or any(f.legs for f in fixed),
    )


def plan_week(
    settings: Settings,
    week: Week,
    edits: WeekEdits | None = None,
    *,
    last_solve: Schedule | None = None,
    previous_week: Schedule | None = None,
    today: date | None = None,
    weather: dict | None = None,
    weather_reasons: dict | None = None,
    actuals: WeekActuals | None = None,
    open_through: int | None = None,
) -> Schedule:
    """Solve one week. Days before `today` are locked to what happened; so is a session already done today.

    `actuals` is the last solve matched against synced activities (`matching.match_week`). Days that are over
    keep their sessions where they were, done, partly done or missed, and nothing new is placed there.
    A session done today stays where it was done, so a re-solve later in the day doesn't move it.

    `weather` is the penalty for being outdoors in each (day, slot) and `weather_reasons` says why
    (`weather.slot_weather`). A session the weather moves from where the last solve put it, or takes indoors,
    says so. With `open_through`, sessions the last solve put after that day stay where they are: the evening
    re-plan only reconsiders the next few days.
    """
    sessions = week_sessions(settings, week, edits)
    first_open = 0
    locked: dict = {}
    # Missed sessions a rule sends back into the open days, while still where they were missed.
    retry = {(c.session, c.weekday, c.slot) for c in edits.active(ChangeKind.RETRY)} if edits else set()
    retried: dict[str, Placement] = {}
    if today is not None and last_solve is not None:
        first_open = max(0, min(7, (today - week.start).days))
        ids = {s.id for s in sessions}
        for p in last_solve.placements:
            if p.session.id not in ids:
                continue
            done = actuals is not None and actuals.session(p).done
            if p.day < first_open and not done and (p.session.id, p.day, p.slot) in retry:
                retried[p.session.id] = p
            elif p.day < first_open or done or (open_through is not None and p.day > open_through):
                locked[p.session.id] = (p.day, p.slot)
    # A session made easy for low readiness stays where the hard one was, and its day takes no other hard session.
    easier = [c for c in edits.active(ChangeKind.EASIER) if c.weekday is not None] if edits else []
    pinned = {c.session: (c.weekday, c.slot, bool(c.indoor)) for c in easier if c.slot is not None}
    pinned.update({k.session: (k.weekday, k.slot, k.indoor) for k in (edits.keep if edits else [])})
    kept = {sid: place for sid, place in pinned.items() if sid not in locked and sid not in retried}
    previous = {p.session.id: (p.day, p.slot) for p in last_solve.placements} if last_solve else {}
    weather = weather or {}
    request = ScheduleRequest(
        week_start=week.start,
        sessions=sessions,
        fixed=fixed_events(settings, week, edits),
        weather=weather,
        previous=previous,
        locked=locked,
        locked_indoor={p.session.id: p.indoor for p in last_solve.placements if p.session.id in locked}
        if last_solve
        else {},
        first_open_day=first_open,
        before=day_before(previous_week),
        kept=kept,
        easy_days={c.weekday for c in easier if c.weekday is not None and c.weekday >= first_open},
    )
    schedule = solve(settings, request)
    if last_solve is not None:
        before = {p.session.id: p for p in last_solve.placements}
        schedule.placements = [
            p
            if p.session.id in kept
            else _weather_move(week, p, before.get(p.session.id), weather, weather_reasons or {})
            for p in schedule.placements
        ]
    # A retried session that no open slot fits stays where it was missed.
    back = [retried[s.id] for s in schedule.dropped if s.id in retried]
    if back:
        ids = {p.session.id for p in back}
        schedule.placements = sorted(schedule.placements + back, key=lambda p: (p.day, SLOTS.index(p.slot)))
        schedule.dropped = [s for s in schedule.dropped if s.id not in ids]
        schedule.tradeoffs = explain(settings, schedule)
    return schedule


def _weather_move(week: Week, p: Placement, last: Placement | None, weather: dict, reasons: dict) -> Placement:
    """The placement, saying so if bad weather moved it from where the last solve put it or took it indoors."""
    from .weather import describe_move

    if last is None:
        return p
    was, now = (last.day, last.slot), (p.day, p.slot)
    if was == now and last.indoor == p.indoor:
        # Unchanged: a move the weather made earlier still shows.
        return replace(
            p,
            weather_change=last.weather_change,
            weather_reason=last.weather_reason,
            was_day=last.was_day,
            was_slot=last.was_slot,
            was_indoor=last.was_indoor,
        )
    if not last.indoor and weather.get(was, 0) > 0 and (p.indoor or weather.get(now, 0) < weather[was]):
        return replace(
            p,
            weather_change=describe_move(week.start, p.session.name, was, now, p.indoor),
            weather_reason=reasons.get(was),
            was_day=last.day,
            was_slot=last.slot.value,
            was_indoor=last.indoor,
        )
    return p
