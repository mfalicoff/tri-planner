"""Weekly scheduler: places a week's sessions into day and time slots with OR-Tools CP-SAT.

Hard rules are constraints. Soft rules are penalties in the objective. Every session may be
dropped at a cost equal to its priority, so the solver always returns a week, and says what
it gave up.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum

from ortools.sat.python import cp_model

from .plan import Session, Sport
from .settings import DAY_NAMES, SLOT_LABELS, ActivityIntensity, Facility, Settings, SlotName

SLOTS = [SlotName.AM, SlotName.MID, SlotName.PM]
SHORT_FACTOR = 0.8


class FixedKind(StrEnum):
    ACTIVITY = "activity"
    RACE = "race"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class FixedEvent:
    """Something already in a slot: an other activity, the race, or blocked time."""

    day: int
    slot: SlotName
    kind: FixedKind
    label: str
    minutes: int = 0
    intensity: ActivityIntensity | None = None
    legs: bool = False

    @property
    def hard(self) -> bool:
        return self.kind is FixedKind.RACE or (
            self.kind is FixedKind.ACTIVITY and self.intensity is ActivityIntensity.HARD
        )

    @property
    def hard_activity(self) -> bool:
        return self.kind is FixedKind.ACTIVITY and self.hard

    @property
    def counts_as_session(self) -> bool:
        return self.kind is not FixedKind.BLOCKED

    @classmethod
    def from_dict(cls, d: dict) -> FixedEvent:
        """Read a stored event, including ones saved as hockey games and practices."""
        d = dict(d)
        kind = d.pop("kind")
        intensity = d.pop("intensity", None)
        if kind in ("game", "practice"):
            kind = FixedKind.ACTIVITY
            intensity = ActivityIntensity.HARD if d.get("label", "").endswith("game") else ActivityIntensity.MODERATE
            d["legs"] = True
        return cls(
            **{**d, "slot": SlotName(d["slot"])},
            kind=FixedKind(kind),
            intensity=ActivityIntensity(intensity) if intensity else None,
        )


@dataclass(frozen=True)
class DayBefore:
    """The last day of the previous week, for the rules that cross into Monday."""

    hard: bool = False
    strength: bool = False
    # A hard other activity: a key session on Monday costs a penalty.
    hard_activity: bool = False
    # Leg strength or a leg-loading activity: no long session on Monday.
    legs: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> DayBefore:
        d = dict(d)
        if "game" in d:  # saved before other activities
            d["hard_activity"] = d.pop("game")
        return cls(**d)


@dataclass(frozen=True)
class Placement:
    session: Session
    day: int
    slot: SlotName
    minutes: int
    indoor: bool
    shortened: bool
    weather_penalty: int = 0
    # Set when bad weather moved the session from where the last solve put it, or took it indoors:
    # what changed ("Friday: Hill repeats moved indoors") and why ("Freezing rain forecast 6:00–9:00.").
    weather_change: str | None = None
    weather_reason: str | None = None
    # Where the session was before the weather moved it, so Undo can put it back.
    was_day: int | None = None
    was_slot: str | None = None
    was_indoor: bool | None = None


@dataclass
class Schedule:
    week_start: date
    placements: list[Placement]
    fixed: list[FixedEvent]
    dropped: list[Session]
    tradeoffs: list[str]
    cost: int
    optimal: bool
    before: DayBefore | None = None

    def at(self, day: int, slot: SlotName) -> Placement | FixedEvent | None:
        for p in self.placements:
            if p.day == day and p.slot == slot:
                return p
        for f in self.fixed:
            if f.day == day and f.slot == slot:
                return f
        return None

    @property
    def planned_minutes(self) -> int:
        return sum(p.minutes for p in self.placements if p.session.endurance)


@dataclass(frozen=True)
class _Option:
    session: Session
    day: int
    slot: SlotName
    minutes: int
    indoor: bool
    shortened: bool
    weather: int
    cost: int


@dataclass
class ScheduleRequest:
    week_start: date
    sessions: list[Session]
    fixed: list[FixedEvent] = field(default_factory=list)
    # Penalty for being outdoors in each (day, slot), already scaled for forecast distance.
    weather: dict[tuple[int, SlotName], int] = field(default_factory=dict)
    # Where the last solve put each session, to keep the week stable.
    previous: dict[str, tuple[int, SlotName]] = field(default_factory=dict)
    # Sessions already done, pinned to where they happened.
    locked: dict[str, tuple[int, SlotName]] = field(default_factory=dict)
    # Whether a locked session was indoors, so it stays where it was (missing: either).
    locked_indoor: dict[str, bool] = field(default_factory=dict)
    # Sessions the athlete kept where they were by undoing a change the app made: (day, slot, indoor). A kept
    # session goes only there, with no weather or move penalty, even on a day that is over (a missed session put
    # back). A place now taken by a fixed event is ignored.
    kept: dict[str, tuple[int, SlotName, bool]] = field(default_factory=dict)
    # Days that take no hard session (low readiness), unless one is already done there.
    easy_days: set[int] = field(default_factory=set)
    # Days before this one are in the past: nothing new is placed there.
    first_open_day: int = 0
    # The last day of the previous week, so rules hold across the boundary.
    before: DayBefore | None = None


def _uses(session: Session) -> set[Sport]:
    if session.sport is Sport.BRICK:
        return {Sport.BIKE, Sport.RUN}
    return {session.sport}


def indoor_run_ok(settings: Settings, day: int, slot: SlotName) -> bool:
    """A run can go indoors: a treadmill at home, or a track or gym open in the slot."""
    cfg = settings.slots[day][slot]
    return settings.home_treadmill or cfg.track or cfg.gym


def indoor_ride_ok(settings: Settings, day: int, slot: SlotName) -> bool:
    """A ride can go indoors: a trainer at home, or a gym (spin bike) open in the slot."""
    return settings.home_trainer or settings.slots[day][slot].gym


def indoor_run_minutes(settings: Settings, day: int, slot: SlotName) -> int | None:
    """How long an indoor run can be in the slot: no limit on a home treadmill, else while a track or gym is open."""
    if settings.home_treadmill:
        return None
    cfg = settings.slots[day][slot]
    return max(
        settings.open_minutes(day, slot, Facility.TRACK) if cfg.track else 0,
        settings.open_minutes(day, slot, Facility.GYM) if cfg.gym else 0,
    )


def indoor_ride_minutes(settings: Settings, day: int, slot: SlotName) -> int | None:
    """How long an indoor ride can be in the slot: no limit on a home trainer, else while the gym is open."""
    if settings.home_trainer:
        return None
    return settings.open_minutes(day, slot, Facility.GYM) if settings.slots[day][slot].gym else 0


def _options(settings: Settings, req: ScheduleRequest) -> list[_Option]:
    p = settings.penalties
    taken = {(f.day, f.slot) for f in req.fixed}
    options: list[_Option] = []
    for s in req.sessions:
        kept = req.kept.get(s.id) if s.id not in req.locked else None
        if kept is not None and (kept[0], kept[1]) in taken:
            kept = None
        first = len(options)
        lengths = [(s.minutes, False)]
        if s.long:
            lengths.append((int(round(s.minutes * SHORT_FACTOR / 5) * 5), True))
        for day in range(7):
            month = (req.week_start + timedelta(days=day)).month
            for slot in SLOTS:
                if s.id in req.locked:
                    if req.locked[s.id] != (day, slot):
                        continue
                elif kept is not None and (day, slot) == kept[:2]:
                    pass
                elif day < req.first_open_day or (day, slot) in taken:
                    continue
                elif day in req.easy_days and s.endurance and s.hard:
                    continue
                cfg = settings.slots[day][slot]
                weather = req.weather.get((day, slot), 0)
                # (indoor, extra cost, longest it can be there) for each way the session can happen in this slot.
                # Pool, gym and track sessions fit inside the opening hours; outdoors and at home, only the slot.
                places: list[tuple[bool, int, int | None]] = []
                if s.sport is Sport.SWIM:
                    if cfg.pool:
                        places.append((True, 0, settings.open_minutes(day, slot, Facility.POOL)))
                elif s.sport is Sport.STRENGTH:
                    if cfg.gym:
                        places.append((True, 0, settings.open_minutes(day, slot, Facility.GYM)))
                elif s.sport is Sport.RUN:
                    places.append((False, weather, None))
                    if indoor_run_ok(settings, day, slot):
                        indoor_cost = p.long_run_indoor if s.long else p.indoor
                        places.append((True, indoor_cost, indoor_run_minutes(settings, day, slot)))
                else:  # bike and brick: the home trainer, or a spin bike at the gym
                    indoor = indoor_ride_ok(settings, day, slot)
                    cap = indoor_ride_minutes(settings, day, slot)
                    if settings.ride_outdoors(month):
                        places.append((False, weather, None))
                        if indoor:
                            places.append((True, p.indoor, cap))
                    elif indoor:
                        places.append((True, 0, cap))
                    else:  # no trainer and no gym: outdoors, under the weather rules
                        places.append((False, weather, None))
                for minutes, shortened in lengths:
                    if minutes > cfg.minutes and s.id not in req.locked:
                        continue
                    for indoor, extra, cap in places:
                        if cap is not None and minutes > cap and s.id not in req.locked:
                            continue
                        if req.locked_indoor.get(s.id, indoor) != indoor:
                            continue
                        cost = extra
                        if shortened:
                            cost += p.shortened
                        if s.long and day < 5:
                            cost += p.long_on_weekday
                        prev = req.previous.get(s.id)
                        if prev is not None and prev != (day, slot):
                            cost += p.moved
                        if s.id in req.locked:
                            cost = 0
                        options.append(
                            _Option(s, day, slot, minutes, indoor, shortened, 0 if indoor else weather, cost)
                        )
        if kept is not None:
            # Only the kept place, as it was, at no cost. If it can't hold the session any more (a closed
            # facility, a shorter slot) the session is placed as usual; on a day that is over it stays regardless.
            day, slot, indoor = kept
            there = [o for o in options[first:] if (o.day, o.slot, o.indoor) == kept and not o.shortened]
            if there or day < req.first_open_day:
                del options[first:]
                options.append(_Option(s, day, slot, s.minutes, indoor, False, 0, 0))
    return options


def solve(settings: Settings, req: ScheduleRequest, time_limit: float = 10.0) -> Schedule:
    pen = settings.penalties
    model = cp_model.CpModel()
    options = _options(settings, req)
    x = [model.new_bool_var(f"x{i}") for i in range(len(options))]

    by_session: dict[str, list[int]] = defaultdict(list)
    by_slot: dict[tuple[int, SlotName], list[int]] = defaultdict(list)
    by_day: dict[int, list[int]] = defaultdict(list)
    for i, o in enumerate(options):
        by_session[o.session.id].append(i)
        by_slot[(o.day, o.slot)].append(i)
        by_day[o.day].append(i)

    objective: list = []
    placed: dict[str, cp_model.LinearExpr] = {}
    for s in req.sessions:
        idx = by_session.get(s.id, [])
        model.add(sum(x[i] for i in idx) <= 1)
        placed[s.id] = sum(x[i] for i in idx)
        if s.id in req.locked and idx:
            model.add(placed[s.id] == 1)
        objective.append(s.priority * (1 - placed[s.id]))

    for idx in by_slot.values():
        model.add(sum(x[i] for i in idx) <= 1)

    fixed_by_day: dict[int, list[FixedEvent]] = defaultdict(list)
    for f in req.fixed:
        fixed_by_day[f.day].append(f)

    def on_day(day: int, pred) -> cp_model.LinearExpr:
        return sum(x[i] for i in by_day.get(day, []) if pred(options[i]))

    hard_day = []
    strength = []
    for day in range(7):
        # One session per sport per day; a brick counts as a ride and a run.
        for sport in (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH):
            model.add(on_day(day, lambda o, sp=sport: sp in _uses(o.session)) <= 1)
        model.add(on_day(day, lambda o: o.session.endurance and o.session.hard) <= 1)
        model.add(on_day(day, lambda o: o.session.long) <= 1)

        fixed_count = sum(1 for f in fixed_by_day[day] if f.counts_as_session)
        count = on_day(day, lambda o: True) + fixed_count
        model.add(count <= settings.max_sessions_per_day)
        third = model.new_int_var(0, 4, f"third{day}")
        model.add(third >= count - 2)
        objective.append(pen.third_session * third)

        h = model.new_bool_var(f"hard{day}")
        hard_sessions = [x[i] for i in by_day.get(day, []) if options[i].session.endurance and options[i].session.hard]
        if any(f.hard for f in fixed_by_day[day]):
            model.add(h == 1)
        else:
            for v in hard_sessions:
                model.add(h >= v)
            model.add(h <= sum(hard_sessions))
        hard_day.append(h)
        strength.append(on_day(day, lambda o: o.session.sport is Sport.STRENGTH))

        hard_and_long = model.new_bool_var(f"hardlong{day}")
        model.add(hard_and_long >= sum(hard_sessions) + on_day(day, lambda o: o.session.long) - 1)
        objective.append(pen.hard_with_long * hard_and_long)

        # Strength pairs with a hard day or a long day ("keep hard days hard").
        big = model.new_bool_var(f"big{day}")
        model.add(big >= h)
        for i in by_day.get(day, []):
            if options[i].session.long:
                model.add(big >= x[i])
        model.add(big <= h + on_day(day, lambda o: o.session.long))
        easy_strength = model.new_bool_var(f"easystr{day}")
        model.add(easy_strength >= strength[day] - big)
        objective.append(pen.strength_on_easy_day * easy_strength)

    before = req.before or DayBefore()
    if before.strength and req.first_open_day == 0:
        # Once Monday is past, what happened there stays, whatever last Sunday became.
        model.add(strength[0] == 0)
    if before.hard:
        objective.append(pen.hard_back_to_back * hard_day[0])
    if before.hard_activity:
        objective.append(pen.key_after_game * on_day(0, lambda o: o.session.key))

    # Sessions already done stay where they happened, even where a rule would not put them now.
    def open_long(day: int) -> cp_model.LinearExpr:
        return on_day(day, lambda o: o.session.long and o.session.id not in req.locked)

    if before.legs:
        model.add(open_long(0) == 0)

    for day in range(6):
        model.add(strength[day] + strength[day + 1] <= 1)
        legs_today = on_day(day, lambda o: o.session.sport is Sport.STRENGTH and o.session.legs)
        long_tomorrow = on_day(day + 1, lambda o: o.session.long)
        model.add(legs_today + long_tomorrow <= 1)

        both = model.new_bool_var(f"bb{day}")
        model.add(both >= hard_day[day] + hard_day[day + 1] - 1)
        objective.append(pen.hard_back_to_back * both)

        # A leg-loading activity follows the leg-strength rule.
        if any(f.legs for f in fixed_by_day[day]):
            model.add(open_long(day + 1) == 0)

        if any(f.hard_activity for f in fixed_by_day[day]):
            objective.append(pen.key_after_game * on_day(day + 1, lambda o: o.session.key))

    objective.extend(o.cost * x[i] for i, o in enumerate(options) if o.cost)
    model.minimize(sum(objective))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"Scheduler found no week: {solver.status_name(status)}")

    placements = [
        Placement(o.session, o.day, o.slot, o.minutes, o.indoor, o.shortened, o.weather)
        for i, o in enumerate(options)
        if solver.boolean_value(x[i])
    ]
    placements.sort(key=lambda p: (p.day, SLOTS.index(p.slot)))
    done = {p.session.id for p in placements}
    dropped = [s for s in req.sessions if s.id not in done]
    schedule = Schedule(
        week_start=req.week_start,
        placements=placements,
        fixed=list(req.fixed),
        dropped=dropped,
        tradeoffs=[],
        cost=int(solver.objective_value),
        optimal=status == cp_model.OPTIMAL,
        before=req.before,
    )
    schedule.tradeoffs = explain(settings, schedule)
    return schedule


def explain(settings: Settings, schedule: Schedule) -> list[str]:
    """Plain-language list of every soft rule the week breaks."""
    notes: list[str] = []
    hard = [False] * 7
    hard_activity: list[str | None] = [None] * 7
    count = [0] * 7
    for f in schedule.fixed:
        hard[f.day] |= f.hard
        if f.hard_activity:
            hard_activity[f.day] = f.label
        count[f.day] += f.counts_as_session
    for p in schedule.placements:
        hard[p.day] |= p.session.endurance and p.session.hard
        count[p.day] += 1

    for s in schedule.dropped:
        notes.append(f"Dropped: {s.name} ({s.minutes} min). No slot fit it without breaking a rule.")
    for p in schedule.placements:
        day = DAY_NAMES[p.day]
        if p.shortened:
            notes.append(f"Shortened: {p.session.name} on {day} to {p.minutes} min to fit the slot.")
        if p.session.long and p.day < 5:
            notes.append(f"{p.session.name} is on a weekday ({day}).")
        if p.weather_penalty:
            notes.append(f"{p.session.name} on {day} is outdoors despite a poor forecast.")
        if p.indoor and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            month = (schedule.week_start + timedelta(days=p.day)).month
            if p.session.sport is Sport.RUN or settings.ride_outdoors(month):
                notes.append(f"{p.session.name} on {day} moved indoors.")
        long_day = any(q.session.long for q in schedule.placements if q.day == p.day)
        if p.session.sport is Sport.STRENGTH and not hard[p.day] and not long_day:
            notes.append(f"Strength on {day} falls on an easy day.")
        if p.day > 0 and hard_activity[p.day - 1] and p.session.key:
            notes.append(f"{p.session.name} on {day} comes the day after {hard_activity[p.day - 1]}, a hard activity.")
    before = schedule.before or DayBefore()
    if before.hard and hard[0]:
        notes.append("Hard days back to back: last Sunday and Monday.")
    for p in schedule.placements:
        if p.day == 0 and before.hard_activity and p.session.key:
            notes.append(f"{p.session.name} on Mon comes the day after a hard activity.")
    for day in range(7):
        todays = [p.session for p in schedule.placements if p.day == day]
        if any(s.long for s in todays) and any(s.endurance and s.hard for s in todays):
            notes.append(f"{DAY_NAMES[day]} has a hard session on the same day as a long one.")
    for day in range(6):
        if hard[day] and hard[day + 1]:
            notes.append(f"Hard days back to back: {DAY_NAMES[day]} and {DAY_NAMES[day + 1]}.")
    for day in range(7):
        if count[day] >= 3:
            notes.append(f"{DAY_NAMES[day]} has {count[day]} sessions.")
    return notes


def slot_label(slot: SlotName) -> str:
    return SLOT_LABELS[slot]
