"""Builds a week's solver request from settings, the week's own edits and the week before."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field

from .plan import Sport, Week, sessions_for
from .scheduler import DayBefore, FixedEvent, FixedKind, Schedule, ScheduleRequest, solve
from .settings import HockeyEvent, HockeyKind, Settings, SlotName


class BlockedSlot(BaseModel):
    weekday: int = Field(ge=0, le=6)
    slot: SlotName


class WeekEdits(BaseModel):
    """Changes to one week. `hockey` replaces the default hockey week when set."""

    hockey: list[HockeyEvent] | None = None
    blocked: list[BlockedSlot] = Field(default_factory=list)


def hockey_for(settings: Settings, edits: WeekEdits | None) -> list[HockeyEvent]:
    if edits is not None and edits.hockey is not None:
        return edits.hockey
    return settings.hockey


def fixed_events(settings: Settings, week: Week, edits: WeekEdits | None) -> list[FixedEvent]:
    events: list[FixedEvent] = []
    for h in hockey_for(settings, edits):
        kind = FixedKind.GAME if h.kind is HockeyKind.GAME else FixedKind.PRACTICE
        events.append(FixedEvent(h.weekday, h.slot, kind, f"Hockey {h.kind.value}", h.minutes))
    for b in edits.blocked if edits else []:
        events.append(FixedEvent(b.weekday, b.slot, FixedKind.BLOCKED, "Blocked"))
    if week.race_week:
        race_day = settings.race_date.weekday()
        events = [e for e in events if e.day != race_day]
        events.append(FixedEvent(race_day, SlotName.AM, FixedKind.RACE, settings.race_name, 330))
        for slot in (SlotName.MID, SlotName.PM):
            events.append(FixedEvent(race_day, slot, FixedKind.BLOCKED, "Race day"))
    # One event per slot: the last one entered wins.
    by_slot = {(e.day, e.slot): e for e in events}
    return list(by_slot.values())


def day_before(previous_week: Schedule | None) -> DayBefore | None:
    if previous_week is None:
        return None
    sunday = [p for p in previous_week.placements if p.day == 6]
    fixed = [f for f in previous_week.fixed if f.day == 6]
    return DayBefore(
        hard=any(p.session.endurance and p.session.hard for p in sunday) or any(f.hard for f in fixed),
        strength=any(p.session.sport is Sport.STRENGTH for p in sunday),
        game=any(f.kind is FixedKind.GAME for f in fixed),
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
) -> Schedule:
    """Solve one week. Days before `today` keep where the last solve put them."""
    sessions = sessions_for(settings, week)
    first_open = 0
    locked: dict = {}
    if today is not None and last_solve is not None:
        first_open = max(0, min(7, (today - week.start).days))
        ids = {s.id for s in sessions}
        locked = {
            p.session.id: (p.day, p.slot) for p in last_solve.placements if p.day < first_open and p.session.id in ids
        }
    previous = {p.session.id: (p.day, p.slot) for p in last_solve.placements} if last_solve else {}
    request = ScheduleRequest(
        week_start=week.start,
        sessions=sessions,
        fixed=fixed_events(settings, week, edits),
        weather=weather or {},
        previous=previous,
        locked=locked,
        first_open_day=first_open,
        before=day_before(previous_week),
    )
    return solve(settings, request)
