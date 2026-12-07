"""Builds a week's solver request from settings, the week's own edits and the week before."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, model_validator

from .plan import Sport, Week, race_type, sessions_for
from .scheduler import DayBefore, FixedEvent, FixedKind, Schedule, ScheduleRequest, solve
from .settings import LEGACY_HOCKEY, Settings, SlotName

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


class WeekEdits(BaseModel):
    """Changes to one week. `activities` replaces the usual week's other activities when set."""

    activities: list[Occurrence] | None = None
    blocked: list[BlockedSlot] = Field(default_factory=list)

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
    actuals: WeekActuals | None = None,
) -> Schedule:
    """Solve one week. Days before `today` are locked to what happened; so is a session already done today.

    `actuals` is the last solve matched against synced activities (`matching.match_week`). Days that are over
    keep their sessions where they were, done, partly done or missed, and nothing new is placed there.
    A session done today stays where it was done, so a re-solve later in the day doesn't move it.
    """
    sessions = sessions_for(settings, week)
    first_open = 0
    locked: dict = {}
    if today is not None and last_solve is not None:
        first_open = max(0, min(7, (today - week.start).days))
        ids = {s.id for s in sessions}
        locked = {
            p.session.id: (p.day, p.slot)
            for p in last_solve.placements
            if p.session.id in ids and (p.day < first_open or (actuals is not None and actuals.session(p).done))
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
