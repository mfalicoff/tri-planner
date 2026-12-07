"""Checks every hard rule on a solved week. Shared by the tests."""

from tri_planner.plan import Sport
from tri_planner.scheduler import DayBefore, FixedKind, Schedule, minute_of, place_ranges
from tri_planner.settings import Settings, Window


def assert_hard_rules(
    settings: Settings,
    schedule: Schedule,
    before: DayBefore | None = None,
    windows: list[list[Window]] | None = None,
    locked: set[str] = frozenset(),
) -> None:
    """``windows`` are the week's windows (the usual routine when not given); sessions in ``locked`` were done
    where they happened, so the placement rules don't apply to them."""
    windows = windows or settings.routine.week()
    gap = settings.changeover_minutes
    for p in schedule.placements:
        if p.session.id in locked:
            continue
        name = f"{p.session.name} on day {p.day}"
        window = next((w for w in windows[p.day] if w.name == p.window), None)
        assert window is not None, f"{name} is in {p.window}, which isn't a window that day"
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        # Inside its window.
        assert minute_of(window.start) <= start and end <= minute_of(window.end), f"{name} is outside {window.name}"
        # Pool, gym and track sessions fit inside the place's opening hours; indoors needs a trainer, treadmill,
        # gym or track.
        ranges = place_ranges(settings, p.day, window.span, p.session.sport, p.indoor)
        assert ranges, f"{name} placed {'indoors' if p.indoor else 'outdoors'} where it can't happen"
        assert any(minute_of(r.start) <= start and end <= minute_of(r.end) for r in ranges), (
            f"{name} ({p.start}–{p.end}) is not inside the opening hours"
        )
        if p.session.sport in (Sport.SWIM, Sport.STRENGTH):
            assert p.indoor
    # No session overlaps anything else that day, and each is at least the changeover away from the next thing.
    for day in range(7):
        sessions = [
            (minute_of(p.start), minute_of(p.start) + p.minutes, p.session.name, p.session.id)
            for p in schedule.placements
            if p.day == day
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
                if bid == aid and b == a or bid in locked:
                    continue
                assert b0 >= a1 + gap or a0 >= b1 + gap, f"{a} and {b} on day {day} are closer than the changeover"
    race_days = {f.day for f in schedule.fixed if f.kind is FixedKind.RACE}
    for p in schedule.placements:
        assert p.day not in race_days or p.session.id in locked, f"{p.session.name} on race day"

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
        assert len(todays) + len(fixed) <= max(settings.max_sessions_per_day, len(fixed))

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
