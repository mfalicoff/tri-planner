"""Checks every hard rule on a solved week. Shared by the tests."""

from tri_planner.plan import Sport
from tri_planner.scheduler import DayBefore, FixedKind, Schedule, indoor_ride_minutes, indoor_run_minutes
from tri_planner.settings import Facility, Settings


def assert_hard_rules(settings: Settings, schedule: Schedule, before: DayBefore | None = None) -> None:
    slots_used = {}
    for f in schedule.fixed:
        slots_used[(f.day, f.slot)] = f.label
    for p in schedule.placements:
        key = (p.day, p.slot)
        assert key not in slots_used, f"two things in {key}: {slots_used[key]} and {p.session.name}"
        slots_used[key] = p.session.name
        cfg = settings.slots[p.day][p.slot]
        assert p.minutes <= cfg.minutes, f"{p.session.name} does not fit {key}"
        if p.session.sport is Sport.SWIM:
            assert cfg.pool, f"{p.session.name} placed when the pool is closed"
        if p.session.sport is Sport.STRENGTH:
            assert cfg.gym, f"{p.session.name} placed when the gym is closed"
        if p.session.sport is Sport.RUN and p.indoor:
            assert cfg.track or cfg.gym or settings.home_treadmill, (
                f"indoor {p.session.name} with no track or treadmill"
            )
        if p.session.sport in (Sport.BIKE, Sport.BRICK) and p.indoor:
            assert cfg.gym or settings.home_trainer, f"indoor {p.session.name} with no trainer or gym"
        # Pool, gym and track sessions fit inside the place's opening hours, not just its slot.
        open_for = None
        if p.session.sport is Sport.SWIM:
            open_for = settings.open_minutes(p.day, p.slot, Facility.POOL)
        elif p.session.sport is Sport.STRENGTH:
            open_for = settings.open_minutes(p.day, p.slot, Facility.GYM)
        elif p.session.sport is Sport.RUN and p.indoor:
            open_for = indoor_run_minutes(settings, p.day, p.slot)
        elif p.session.sport in (Sport.BIKE, Sport.BRICK) and p.indoor:
            open_for = indoor_ride_minutes(settings, p.day, p.slot)
        if open_for is not None:
            assert p.minutes <= open_for, f"{p.session.name} ({p.minutes} min) is longer than {key} is open"

    for day in range(7):
        todays = [p.session for p in schedule.placements if p.day == day]
        fixed = [f for f in schedule.fixed if f.day == day and f.counts_as_session]
        for sport in (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH):
            uses = [
                s for s in todays if s.sport is sport or (s.sport is Sport.BRICK and sport in (Sport.BIKE, Sport.RUN))
            ]
            assert len(uses) <= 1, f"{sport} twice on day {day}"
        assert sum(s.endurance and s.hard for s in todays) <= 1, f"two hard sessions on day {day}"
        assert sum(s.long for s in todays) <= 1, f"two long sessions on day {day}"
        assert len(todays) + len(fixed) <= settings.max_sessions_per_day

    strength_days = sorted({p.day for p in schedule.placements if p.session.sport is Sport.STRENGTH})
    for a, b in zip(strength_days, strength_days[1:], strict=False):
        assert b - a > 1, f"strength on consecutive days {a} and {b}"
    if before is not None and before.strength:
        assert 0 not in strength_days, "strength on Monday after strength on Sunday"
    # Leg strength and leg-loading other activities never come the day before a long session.
    legs_days = {p.day for p in schedule.placements if p.session.sport is Sport.STRENGTH and p.session.legs}
    legs_days |= {f.day for f in schedule.fixed if f.kind is FixedKind.ACTIVITY and f.legs}
    long_days = {p.day for p in schedule.placements if p.session.long}
    for d in legs_days:
        assert d + 1 not in long_days, f"legs loaded on day {d}, the day before a long session"
    if before is not None and before.legs:
        assert 0 not in long_days, "long session on Monday after loading the legs on Sunday"
