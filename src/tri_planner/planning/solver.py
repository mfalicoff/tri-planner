"""The week's solve: the options `options.py` makes of each session as a CP-SAT model, its hard rules as constraints
and its soft rules as costs (`solve`), the start times packed as early as each window allows, and why a session
couldn't stay where the athlete put it (`not_kept`).

`planner_details.py` prices the same options without a solve: a rule changed here changes there too
(`tests/planning/test_planner_details.py` holds them together).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from time import perf_counter

from ortools.sat.python import cp_model

from ..core.settings import DAY_FULL, Facility, Settings
from ..core.wording import format_clock
from .dropped import UNSAID, _room, _union, blocked_by, drop_reasons
from .options import (
    DRAG_PIN,
    DROP,
    _Option,
    _options,
    _placed_minutes,
    _retried_hard,
    _Span,
    _spans,
    drop_cost,
    held_in_place,
)
from .planner_details import Explainer, Solved, build
from .sessions import ALL_MUSCLES, Session, Sport
from .trade_offs import MUSCLE_WORDS, explain
from .venues import brick_run_outdoors
from .week_rules import (
    _activity_reason,
    _tires_test,
    across_days,
    before_test,
    break_refusal,
    day_conflict,
    hard_effort,
    leg_lift,
    leg_test,
    loads_test,
    plan_over,
    race_closes,
    several_plans,
    swim_test,
    test_first,
    tired_target,
    tires_for,
    tires_legs,
    tiring,
    wants_rested_legs,
)
from .week_types import (
    DayBefore,
    FixedEvent,
    Pin,
    Placement,
    Schedule,
    ScheduleRequest,
    _overlaps,
    _uses,
    busy_spans,
    clock,
    minute_of,
    version_of,
)


def solve(
    settings: Settings,
    req: ScheduleRequest,
    time_limit: float = 10.0,
    *,
    force: dict[int, int] | None = None,
    hold: dict[str, Pin] | None = None,
) -> Schedule:
    """The week: the options the solver picks (`_options`), with each hard rule a constraint and each soft rule a
    penalty. With "Show planner details" on (`Settings.show_planner_details`), the schedule carries why each choice
    was made (`planner_details.build`).

    The solver has ``time_limit`` seconds. A week it found without proving it the best by then is still the week
    (every hard rule holds): `Schedule.optimal` is False on it, Planner details says so
    (`planner_details.status_words`) and `service.solve_week` logs it; another run can find another such week.

    ``force`` (for tests of the planner details) holds the options to place, by index in `_options`, each at its
    start: every other option is left out, so the solve only checks that week and prices it.

    ``hold`` (Undo) has places to put sessions back at, each at its exact start: only a hard rule, or something else
    there, keeps one from it. It is this solve's own preference, never a pin or a keep: no option carries its cost,
    so the week's cost, its reasons and Your call read as if the planner had chosen those places.

    Between weeks that cost the same, `_nothing_moves` takes the one closest to the last solve's
    (`ScheduleRequest.stood`).
    """
    began = perf_counter()
    pen = settings.penalties
    model = cp_model.CpModel()
    options = _options(settings, req)
    x = [model.new_bool_var(f"x{i}") for i in range(len(options))]
    start = [
        model.new_int_var_from_domain(cp_model.Domain.from_values(list(o.starts)), f"s{i}")
        for i, o in enumerate(options)
    ]

    by_session: dict[str, list[int]] = defaultdict(list)
    by_day: dict[int, list[int]] = defaultdict(list)
    for i, o in enumerate(options):
        by_session[o.session.id].append(i)
        by_day[o.day].append(i)

    objective: list = []
    placed: dict[str, cp_model.LinearExpr] = {}
    for s in req.sessions:
        idx = by_session.get(s.id, [])
        model.add(sum(x[i] for i in idx) <= 1)
        placed[s.id] = sum(x[i] for i in idx)
        if s.id in req.locked and idx:
            model.add(placed[s.id] == 1)
        # Dropping a session the athlete put somewhere costs as much as not keeping it there.
        objective.append(drop_cost(req, s) * (1 - placed[s.id]))

    # No two things at once in a day, with the changeover after each. Sessions already done stay where they
    # happened even if that overlaps something.
    gap = req.changeover
    fixed_spans = busy_spans(req.fixed, gap, req.before)
    for day in range(7):
        intervals = []
        # Each interval with the building it is in (None: home, the door, a leg, an activity or blocked time).
        placed_at: list[tuple[cp_model.IntervalVar, Facility | None]] = []
        # Fixed events can overlap each other (blocked time over an activity): they count as one stretch.
        taken = _union(fixed_spans[day])
        for a, b in taken:
            intervals.append(model.new_fixed_size_interval_var(a, b - a, f"f{day}_{a}"))
            placed_at.append((intervals[-1], None))
        # The trips to (there) and from (back) each building's sessions.
        there: dict[Facility, list[cp_model.IntervalVar]] = defaultdict(list)
        back: dict[Facility, list[cp_model.IntervalVar]] = defaultdict(list)
        for i in by_day.get(day, []):
            o = options[i]
            size = o.minutes + gap
            legs = [(minute_of(leg.start), minute_of(leg.start) + leg.minutes + gap) for leg in o.legs]
            locked = o.session.id in req.locked
            if locked:
                spans = legs + ([(o.starts[0], o.starts[0] + size)] if o.minutes else [])
                if any(_overlaps(here, t) for here in spans for t in taken):
                    continue
                taken.extend(spans)
            building = settings.building(o.place)
            if o.minutes:
                intervals.append(model.new_optional_fixed_size_interval_var(start[i], size, x[i], f"i{i}"))
                placed_at.append((intervals[-1], building))
                trip = settings.travel_to(o.place)
                if trip and not locked:
                    # The trip there before it, and the changeover and the trip home after it.
                    there[building].append(
                        model.new_optional_fixed_size_interval_var(start[i] - trip, trip, x[i], f"t{i}")
                    )
                    back[building].append(
                        model.new_optional_fixed_size_interval_var(start[i] + o.minutes, gap + trip, x[i], f"b{i}")
                    )
            for a, b in legs:
                intervals.append(model.new_optional_fixed_size_interval_var(a, b - a, x[i], f"l{i}_{a}"))
                placed_at.append((intervals[-1], None))
        if len(intervals) > 1:
            model.add_no_overlap(intervals)
        # Travel (`Settings.travel_minutes`): the trips to and from a building take time nothing elsewhere can use,
        # and the trip home from one building doesn't overlap the trip to another, so going from one place to
        # another takes both trips (via home) and the changeover. Within one building only the changeover counts:
        # its own trips may overlap its sessions and each other (a cumulative where each trip takes one unit and
        # anything elsewhere the whole capacity).
        buildings = sorted(set(there) | set(back), key=list(Facility).index)
        for building in buildings:
            own = there[building] + back[building]
            elsewhere = [iv for iv, b in placed_at if b != building]
            model.add_cumulative(own + elsewhere, [1] * len(own) + [len(own)] * len(elsewhere), len(own))
        for b1 in buildings:
            for b2 in buildings:
                if b1 != b2 and back[b1] and there[b2]:
                    model.add_no_overlap(back[b1] + there[b2])

    fixed_by_day: dict[int, list[FixedEvent]] = defaultdict(list)
    for f in req.fixed:
        fixed_by_day[f.day].append(f)

    def on_day(day: int, pred) -> cp_model.LinearExpr:
        return sum(x[i] for i in by_day.get(day, []) if pred(options[i]))

    # What is done stays as it was, whatever the rules say of it now (the most sessions a day lowered, the week's
    # sessions changed under it): a cap never asks less than what is done, and then the day takes nothing more.
    locked = [o for o in options if o.session.id in req.locked]

    def at_most_one(days: tuple[int, ...], pred) -> None:
        done = sum(1 for o in locked if o.day in days and pred(o))
        model.add(sum(on_day(day, pred) for day in days) <= max(1, done))

    hard_day = []
    strength = []
    for day in range(7):
        # One session per sport per day; a brick counts as a ride and a run, and an other activity that counts as a
        # sport (a club ride) as a session of it (sessions already done stay).
        counted = {sport for f in fixed_by_day[day] for sport in f.by_sport}
        for sport in (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH):
            at_most_one((day,), lambda o, sp=sport: sp in _uses(o.session))
            if sport.value in counted:
                model.add(
                    on_day(day, lambda o, sp=sport: sp in _uses(o.session) and o.session.id not in req.locked) == 0
                )
        at_most_one((day,), lambda o: o.session.endurance and o.session.hard)
        at_most_one((day,), lambda o: o.session.long)
        if any(f.long for f in fixed_by_day[day]):
            # An activity that is the week's long session (a club ride): no other long session that day.
            model.add(on_day(day, lambda o: o.session.long and o.session.id not in req.locked) == 0)

        fixed_count = sum(1 for f in fixed_by_day[day] if f.counts_as_session)
        count = on_day(day, lambda o: True) + fixed_count
        done_count = sum(1 for o in locked if o.day == day)
        model.add(count <= max(settings.max_sessions_per_day, fixed_count + done_count))
        third = model.new_int_var(0, 8, f"third{day}")
        model.add(third >= count - 2)
        objective.append(pen.third_session * third)

        h = model.new_bool_var(f"hard{day}")
        hard_sessions = [x[i] for i in by_day.get(day, []) if options[i].session.endurance and options[i].session.hard]
        # A hard day for the back-to-back rule: a hard session, a hard activity, or the race rehearsal (race effort).
        rehearsals = [x[i] for i in by_day.get(day, []) if options[i].session.rehearsal]
        if any(f.hard_activity for f in fixed_by_day[day]):
            # Hard session on a hard activity's day (`Penalties.hard_on_activity_day`); ones already done stay.
            objective.append(
                pen.hard_on_activity_day
                * sum(
                    x[i]
                    for i in by_day.get(day, [])
                    if hard_effort(options[i].session) and options[i].session.id not in req.locked
                )
            )
        if any(f.hard for f in fixed_by_day[day]):
            model.add(h == 1)
        else:
            for v in hard_sessions + rehearsals:
                model.add(h >= v)
            model.add(h <= sum(hard_sessions) + sum(rehearsals))
        hard_day.append(h)
        strength.append(on_day(day, lambda o: o.session.sport is Sport.STRENGTH))

        # A missed hard session made up never lands on the long-session day.
        for i in by_day.get(day, []):
            o = options[i]
            if _retried_hard(req, o.session):
                others = on_day(day, lambda q, sid=o.session.id: q.session.long and q.session.id != sid)
                model.add(x[i] + others <= 1)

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
        # No strength on Monday that works a muscle group Sunday's did. Once Monday is past, what happened there
        # stays, whatever last Sunday became.
        model.add(on_day(0, lambda o: bool(o.session.muscles & before.muscles) and o.session.id not in req.locked) == 0)
    if before.hard:
        objective.append(pen.hard_back_to_back * hard_day[0])
    if before.hard_activity:
        objective.append(pen.key_after_game * on_day(0, lambda o: o.session.key))

    for day in range(6):
        # Strength on two days running works different muscles (upper body one day, the legs the other): no muscle
        # group two days running (MAZ-471, docs/training-science.md).
        for group in ALL_MUSCLES:
            at_most_one((day, day + 1), lambda o, g=group: g in o.session.muscles)
        if req.runs_apart:
            # A run that can still move never comes the day before or after another run.
            for i in by_day.get(day, []) + by_day.get(day + 1, []):
                o = options[i]
                if Sport.RUN in _uses(o.session) and o.session.id not in req.locked:
                    other = day + 1 if o.day == day else day
                    model.add(x[i] + on_day(other, lambda q: Sport.RUN in _uses(q.session)) <= 1)

        both = model.new_bool_var(f"bb{day}")
        model.add(both >= hard_day[day] + hard_day[day + 1] - 1)
        objective.append(pen.hard_back_to_back * both)

        if any(f.hard_activity for f in fixed_by_day[day]):
            objective.append(pen.key_after_game * on_day(day + 1, lambda o: o.session.key))

    # The race rehearsal goes on fresh legs: no hard session and no long one the day before it (done sessions stay).
    def open_rehearsal(day: int) -> cp_model.LinearExpr:
        return on_day(day, lambda o: o.session.rehearsal and o.session.id not in req.locked)

    if before.hard or before.long:
        model.add(open_rehearsal(0) == 0)
    for day in range(6):
        # A day holds at most one long and one hard session: two at most, none with the rehearsal the next day.
        tiring = on_day(
            day,
            lambda o: o.session.id not in req.locked and (o.session.long or (o.session.endurance and o.session.hard)),
        )
        model.add(tiring + 2 * open_rehearsal(day + 1) <= 2)

    _long_run_longest(req, model, options, x)
    _fresh_legs(settings, req, model, options, x, start, by_day, fixed_by_day, on_day, objective)
    _test_day_strength(req, model, options, x, by_day)
    _long_first(settings, req, model, options, x, start, by_day, objective)
    _tired_legs(settings, req, model, options, x, start, by_day, fixed_by_day, objective)

    commute = req.the_commute(settings)
    if commute is not None:
        # The most commute days a week (more only when sessions already done on the commute have them).
        on_commute = [x[i] for i, o in enumerate(options) if o.legs]
        done = sum(1 for o in options if o.legs and o.session.id in req.locked)
        if on_commute:
            model.add(sum(on_commute) <= max(commute.max_days, done))
    # Legs over a session take their extra from another easy session of the sport when one can give it; otherwise
    # the week's easy running or riding grows by it (`COMMUTE_OVER`), at the cost of a move (as a trim costs). Nothing
    # is taken off beyond what the legs run over.
    for sport in {o.session.sport for o in options if o.over}:
        extra = sum(o.over * x[i] for i, o in enumerate(options) if o.over and o.session.sport is sport)
        given = sum(o.trim * x[i] for i, o in enumerate(options) if o.trim and o.session.sport is sport)
        most = sum(o.over for o in options if o.over and o.session.sport is sport)
        grew = model.new_bool_var(f"grew_{sport.value}")
        model.add(extra <= given + most * grew)
        model.add(given <= extra)
        objective.append(pen.moved * grew)

    objective.extend(o.cost * x[i] for i, o in enumerate(options) if o.cost)
    at_hold = [
        (i, minute_of(pin.start), model.new_bool_var(f"h{i}"))
        for i, o in enumerate(options)
        if (pin := (hold or {}).get(o.session.id)) is not None
        and (o.day, o.window, o.legs) == (pin.day, pin.window, tuple(pin.legs))
        and minute_of(pin.start) in o.starts
    ]
    # As the version it was there (a swim in the pool or in open water), when the week still has that one there.
    same = {i for i, _, _ in at_hold if version_of(options[i].session) == hold[options[i].session.id].version}
    kept_as = {options[i].session.id for i in same}
    at_hold = [h for h in at_hold if h[0] in same or options[h[0]].session.id not in kept_as]
    # Above what soft rules cost a place, and all of them together below dropping a session.
    hold_cost = min(DRAG_PIN, DROP // (len(at_hold) + 1))
    for i, at, here in at_hold:
        model.add_implication(here, x[i])
        model.add(start[i] == at).only_enforce_if(here)
        objective.append(-hold_cost * here)
    total = sum(objective)
    model.minimize(total)
    if force is not None:
        for i in range(len(options)):
            model.add(x[i] == (1 if i in force else 0))
            if i in force:
                model.add(start[i] == force[i])

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"Scheduler found no week: {solver.status_name(status)}")

    status_name, wall_time = solver.status_name(status), solver.wall_time
    stood = _nothing_moves(req, model, options, x, start, total, solver, time_limit) if force is None else None
    if stood is not None:
        solver, wall_time = stood, wall_time + stood.wall_time
    chosen = [(i, solver.value(start[i])) for i, _ in enumerate(options) if solver.boolean_value(x[i])]
    held = [i for i, _, here in at_hold if solver.boolean_value(here)]
    starts = _pack(
        settings, req, options, chosen, {*held, *(i for i, at in chosen if at == _stood_at(req, options[i]))}
    )
    placements = [
        Placement(
            o.session,
            o.day,
            o.window,
            clock(starts[i]),
            o.minutes,
            o.indoor,
            o.shortened,
            o.weather,
            legs=o.legs,
            trimmed=o.trim,
            run_outdoors=brick_run_outdoors(settings, req.away, o.session, o.day, starts[i], o.minutes, o.indoor),
        )
        for i, _ in chosen
        for o in [options[i]]
    ]
    placements.sort(key=lambda p: (p.day, minute_of(p.start)))
    done = {p.session.id for p in placements}
    dropped = [s for s in req.sessions if s.id not in done]
    schedule = Schedule(
        week_start=req.week_start,
        placements=placements,
        fixed=list(req.fixed),
        dropped=dropped,
        tradeoffs=[],
        cost=solver.value(total) + hold_cost * len(held),
        optimal=status == cp_model.OPTIMAL,
        before=req.before,
        raced=req.raced,
    )
    schedule.solved = (req, options)
    schedule.test_drops = _test_drops(req, options, schedule)
    schedule.blocked_by = blocked_by(req, schedule)
    schedule.drop_reasons = drop_reasons(settings, req, schedule)
    schedule.tradeoffs = explain(settings, schedule, elsewhere=req.elsewhere, kept=set(req.kept))
    schedule.not_kept = not_kept(settings, req, schedule)
    if settings.show_planner_details and force is None:
        solved = Solved(status_name, schedule.cost, perf_counter() - began, wall_time, time_limit)
        schedule.details = build(settings, req, options, {i: starts[i] for i, _ in chosen}, schedule, solved)
    return schedule


def _stood(req: ScheduleRequest, o: _Option) -> Pin | None:
    """Where the session of ``o`` stays as it was, when ``o`` is that place: where the athlete put it in a draft, else
    where the last solve had it. None for an option somewhere else."""
    pin = req.pinned.get(o.session.id) or req.stood.get(o.session.id)
    return pin if pin is not None and (o.day, o.window) == pin.place else None


def _stood_at(req: ScheduleRequest, o: _Option) -> int | None:
    """The start option ``o`` has when its session stays as it was; None when it can't start then, or is elsewhere."""
    pin = _stood(req, o)
    return at if pin is not None and (at := minute_of(pin.start)) in o.starts else None


def _as_it_was(o: _Option, pin: Pin) -> bool:
    """Whether ``o`` is the session as ``pin`` had it: its commute legs, length, indoors or out, and version."""
    return (
        o.legs == tuple(pin.legs)
        and pin.minutes in (None, o.minutes)
        and pin.indoor in (None, o.indoor)
        and version_of(o.session) == pin.version
    )


def _nothing_moves(req, model, options, x, start, total, solved, time_limit) -> cp_model.CpSolver | None:
    """The solved week again with the sessions as they were (`_stood`) wherever that costs the same: at their place,
    then at their start, then with the same legs, length and version. Sessions sharing a window can trade order at no
    cost, for example, and a re-plan with nothing changed would move them.

    Every session is where the solve put it or where it was, and the week costs no more (``total``), so an old place
    or start never wins over a rule, a better place or a time that has become worse: those are constraints and costs.
    It is a solve of its own rather than a cost in the first one, so no cost, reason or Planner details figure holds
    it. None when there is nothing to put back."""
    if not (req.stood or req.pinned):
        return None
    chosen = [i for i in range(len(options)) if solved.boolean_value(x[i])]
    if all(
        (pin := _stood(req, options[i])) is not None
        and _as_it_was(options[i], pin)
        and solved.value(start[i]) == minute_of(pin.start)
        for i in chosen
    ):
        return None
    best = solved.value(total)
    places = {(options[i].session.id, options[i].day, options[i].window) for i in chosen}
    same = []
    for i, o in enumerate(options):
        pin = _stood(req, o)
        if pin is None:
            if (o.session.id, o.day, o.window) not in places:
                model.add(x[i] == 0)
            continue
        same.append((4 + _as_it_was(o, pin)) * x[i])
        if (at := _stood_at(req, o)) is not None:
            here = model.new_bool_var(f"stay{i}")
            model.add_implication(here, x[i])
            model.add(start[i] == at).only_enforce_if(here)
            same.append(2 * here)
    if not same:
        return None
    model.add(total <= best)
    model.maximize(sum(same))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 1  # a few options a session: nothing to share out
    return solver if solver.solve(model) in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None


def _test_day_strength(req, model, options, x, by_day) -> None:
    """Strength on a threshold test's day (hard): none that loads the test's muscles (`loads_test`). The session
    switches to muscles the test doesn't use (`ScheduleRequest.switches`), goes on another day, or is dropped. A
    switched version only goes on a test's day or the day before one that needs it: with no test near, the session
    is as planned. Not for sessions the athlete kept as planned (`as_planned`), nor between two sessions already done
    or kept where they were, nor for a switched version already done, started or kept."""
    fixed_place = set(req.locked) | held_in_place(req, options)

    def tests_on(day: int, kind, fixed_too: bool = True) -> cp_model.LinearExpr:
        if not 0 <= day <= 6:
            return 0
        return sum(
            x[i]
            for i in by_day.get(day, [])
            if kind(options[i].session) and (fixed_too or options[i].session.id not in fixed_place)
        )

    for day in range(7):
        for i in by_day.get(day, []):
            s = options[i].session
            if s.sport is not Sport.STRENGTH:
                continue
            if s.switched_from and s.id not in fixed_place:
                # A switched version already done, started or kept there stays, even once the week holds no test near
                # it (the race moved and the week is no longer a test week).
                kind = leg_test if not s.legs else swim_test
                model.add(x[i] <= tests_on(day, kind) + tests_on(day + 1, kind))
            if s.id in req.as_planned:
                continue
            fixed_too = s.id not in fixed_place
            for kind, loads in ((leg_test, s.legs), (swim_test, s.upper)):
                if loads:
                    model.add(x[i] + tests_on(day, kind, fixed_too) <= 1)


def _test_drops(req: ScheduleRequest, options: list[_Option], schedule: Schedule) -> dict[str, int]:
    """The strength sessions dropped because of a test's day (`_test_day_strength`): it had a place on that day,
    loads the test's muscles, and no other strength session that day, or next to it working the same muscles, kept it
    off (one a day, no muscle group two days running). The test's day, by session id."""
    out: dict[str, int] = {}
    tests = [p for p in schedule.placements if p.session.test]
    lifts = [p for p in schedule.placements if p.session.sport is Sport.STRENGTH]
    for s in schedule.dropped:
        if s.sport is not Sport.STRENGTH or s.id in req.as_planned:
            continue
        days = {o.day for o in options if o.session.id == s.id and not o.session.switched_from}
        days = {
            d
            for d in days
            if not any(p.day == d or (abs(p.day - d) == 1 and p.session.muscles & s.muscles) for p in lifts)
        }
        test = next((p for p in tests if p.day in days and loads_test(s, p.session)), None)
        if test is not None:
            out[s.id] = test.day
    return out


def _fresh_legs(settings, req, model, options, x, start, by_day, fixed_by_day, on_day, objective) -> None:
    """Tests and key interval sessions on fresh legs (`Session.fresh`, docs/training-science.md).

    Hard: a threshold test never comes after leg strength or a long session the same day; it goes first, or on
    another day. Soft (`test_not_fresh`): a test after a hard activity earlier the same day; a bike or run test the
    day after leg strength (hard too: `solve`), a long session or a hard or leg-loading activity, or after a
    leg-loading one earlier the same day (the swim test needs the arms more than the legs); a swim test the day after
    strength that loads the arms, shoulders and back. What comes later the same day doesn't tire the legs the test
    uses. Soft (`test_day_full`): a test on a full day, with two other things (sessions or activities). Soft
    (`key_after_strength`): a key interval session after leg strength the same day. A bike or run test after leg
    strength, earlier the same day or the day before, is `_tired_legs`. Sessions already done, or kept where they
    were, don't bind each other by the hard rule; a kept session still pays the soft costs (MAZ-474).
    """
    pen = settings.penalties
    fixed_place = set(req.locked) | held_in_place(req, options)
    done = set(req.locked)

    for day in range(7):
        idx = by_day.get(day, [])
        tired = [i for i in idx if tires_legs(options[i].session) and options[i].minutes]
        fresh = [i for i in idx if options[i].session.fresh and options[i].minutes]
        # Whether a key session follows leg strength today (there is at most one of each in a day).
        after_strength = None
        for j in fresh:
            sj = options[j].session
            for i in tired:
                si = options[i].session
                if si.id == sj.id:
                    continue
                if sj.test:
                    if leg_test(sj) and leg_lift(si):
                        continue  # tired legs (`_tired_legs`)
                    if si.id in fixed_place and sj.id in fixed_place:
                        continue
                    # The test starts before the other one does (they never overlap).
                    model.add(start[j] < start[i]).only_enforce_if([x[i], x[j]])
                elif si.sport is Sport.STRENGTH and not (si.id in done and sj.id in done):
                    if after_strength is None:
                        after_strength = model.new_bool_var(f"keyafterstr{day}")
                        objective.append(pen.key_after_strength * after_strength)
                    model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], after_strength.Not()])

        # A bike or run test before any other run, ride or strength session the same day (soft, `test_not_fresh`; a
        # swim is fine): it goes first, or Trade-offs says why not (`week_rules.test_after`).
        second = None
        for j in idx:
            sj = options[j].session
            if not (leg_test(sj) and options[j].minutes):
                continue
            for i in idx:
                si = options[i].session
                if si.id == sj.id or not before_test(si) or (si.id in done and sj.id in done):
                    continue
                if tires_legs(si) and options[i].minutes:
                    continue  # already hard above, or tired legs
                if second is None:
                    second = model.new_bool_var(f"testsecond{day}")
                    objective.append(pen.test_not_fresh * second)
                begins = [minute_of(leg.start) for leg in options[i].legs]
                if options[i].minutes:
                    model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], second.Not()])
                for b in begins:
                    if min(options[j].starts) >= b:
                        model.add(x[i] + x[j] <= 1 + second)
                    elif max(options[j].starts) >= b:
                        model.add(start[j] < b).only_enforce_if([x[i], x[j], second.Not()])

        # A test after a hard activity earlier the same day; a bike or run test after a leg-loading one earlier
        # the same day or the day before. An activity later the same day doesn't count.
        for i in idx:
            o = options[i]
            if not (o.session.test and o.minutes):
                continue
            if _activity_reason(o.session, day, req.fixed, req.before, after=None) is not None:
                objective.append(pen.test_not_fresh * x[i])
                continue
            earliest = min((minute_of(f.start) for f in fixed_by_day[day] if _tires_test(o.session, f)), default=None)
            if earliest is None or max(o.starts) < earliest:
                continue
            if min(o.starts) >= earliest:
                objective.append(pen.test_not_fresh * x[i])
                continue
            late = model.new_bool_var(f"testlate{i}")
            model.add(start[i] < earliest).only_enforce_if([x[i], late.Not()])
            objective.append(pen.test_not_fresh * late)

        # A test on a full day: two other things that day (sessions or activities).
        if any(options[i].session.test and options[i].minutes for i in idx):
            tests = on_day(day, lambda o: o.session.test and bool(o.minutes))
            count = on_day(day, lambda o: True) + sum(1 for f in fixed_by_day[day] if f.counts_as_session)
            full = model.new_bool_var(f"testfull{day}")
            # A day holds at most one test (one hard session), and fewer than ten things.
            model.add(count <= 2 + 10 * full + 10 * (1 - tests))
            objective.append(pen.test_day_full * full)
        if day > 0:
            # A long session the day before (leg strength the day before is tired legs).
            both = model.new_bool_var(f"testafter{day}")
            model.add(
                both >= on_day(day, lambda o: leg_test(o.session)) + on_day(day - 1, lambda o: o.session.long) - 1
            )
            objective.append(pen.test_not_fresh * both)
            # A swim test the day after strength that loads the arms, shoulders and back.
            arms = model.new_bool_var(f"swimafter{day}")
            upper = on_day(day - 1, lambda o: o.session.sport is Sport.STRENGTH and o.session.upper)
            model.add(arms >= on_day(day, lambda o: swim_test(o.session)) + upper - 1)
            objective.append(pen.test_not_fresh * arms)


def _long_run_longest(req, model, options, x) -> None:
    """The long run is the week's longest run (hard, docs/training-science.md): no other run is placed longer than
    it, so a shortened long run never ends up shorter than the race-pace or easy run the week kept. Sessions already
    done, or kept where they were, don't bind each other."""
    fixed_place = set(req.locked) | held_in_place(req, options)
    runs: dict[str, list[int]] = defaultdict(list)
    for i, o in enumerate(options):
        if o.session.sport is Sport.RUN:
            runs[o.session.id].append(i)
    for long in {o.session.id for o in options if o.session.sport is Sport.RUN and o.session.long}:
        for length in {_placed_minutes(options[i]) for i in runs[long]}:
            these = [x[i] for i in runs[long] if _placed_minutes(options[i]) == length]
            for other, idx in runs.items():
                if other == long or (other in fixed_place and long in fixed_place):
                    continue
                longer = [x[i] for i in idx if _placed_minutes(options[i]) > length]
                if longer:
                    model.add(sum(these) + sum(longer) <= 1)


def _long_first(settings, req, model, options, x, start, by_day, objective) -> None:
    """A long session before upper-body strength the same day (soft, `long_after_strength`): strength after it, or on
    another day (docs/training-science.md); leg strength before it is tired legs (`_tired_legs`). A day holds at most
    one of each. Sessions already done don't bind each other; a kept session pays it (MAZ-474)."""
    done = set(req.locked)
    for day in range(7):
        idx = by_day.get(day, [])
        longs = [i for i in idx if options[i].session.long and options[i].minutes]
        lifts = [i for i in idx if options[i].session.sport is Sport.STRENGTH and not options[i].session.legs]
        lifts = [i for i in lifts if options[i].minutes]
        after = None
        for j in longs:
            for i in lifts:
                if options[i].session.id in done and options[j].session.id in done:
                    continue
                if after is None:
                    after = model.new_bool_var(f"longafterstr{day}")
                    objective.append(settings.penalties.long_after_strength * after)
                model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], after.Not()])


def _tired_legs(settings, req, model, options, x, start, by_day, fixed_by_day, objective) -> None:
    """Tired legs (soft, `Penalties.tired_legs`, MAZ-474): one rule for leg fatigue before a long session or a bike or
    run test. Leg strength earlier the same day or the day before costs the same, once a day; so does a leg-loading
    other activity before a long session (earlier the same day, the day before, or last Sunday), and leg strength
    before an activity that is the long session (a club ride). A leg-loading activity before a test is
    `test_not_fresh`. Leg sets done and imported (`ScheduleRequest.leg_sets`) count like leg strength, planned or
    not, on the day of a session still to do or the day before it. Sessions already done don't bind each other; a
    kept one pays it, and it asks (Your call). In a week of several plans, a hard ride, run or brick of one plan
    before a key one of another costs the same (`week_rules.across_plans`)."""
    done = set(req.locked)
    before = req.before or DayBefore()
    several = several_plans(req.sessions)
    for day in range(7):
        idx = by_day.get(day, [])
        targets = [i for i in idx if wants_rested_legs(options[i].session, several)]
        long_events = [f for f in fixed_by_day[day] if f.long]
        if not targets and not long_events:
            continue
        lifts = [i for i in idx if tiring(options[i].session, several)]
        lifts_before = [i for i in by_day.get(day - 1, []) if tiring(options[i].session, several)] if day else []
        loads = [f for f in fixed_by_day[day] if f.legs]
        loaded_before = (day > 0 and any(f.legs for f in fixed_by_day[day - 1])) or (day == 0 and before.legs)
        leg_sets_done = day in req.leg_sets or day - 1 in req.leg_sets
        # Once a day, whatever tired them (the solve leaves it 0 when nothing does).
        tired = model.new_bool_var(f"tiredlegs{day}")
        objective.append(settings.penalties.tired_legs * tired)
        for j in targets:
            oj = options[j]
            rested = tired_target(oj.session)  # else only another plan's hard session tires it
            if rested and leg_sets_done and oj.session.id not in done:
                model.add(tired >= x[j])
            for i in lifts_before:
                if not tires_for(options[i].session, oj.session):
                    continue
                if not (oj.session.id in done and options[i].session.id in done):
                    model.add(tired >= x[i] + x[j] - 1)
            for i in lifts:
                if not tires_for(options[i].session, oj.session) or options[i].session.id == oj.session.id:
                    continue
                if (oj.session.id in done and options[i].session.id in done) or not (oj.minutes and options[i].minutes):
                    continue
                # The long session or test goes first, or its legs are tired.
                model.add(start[j] < start[i]).only_enforce_if([x[i], x[j], tired.Not()])
            if not oj.session.long or oj.session.id in done:
                continue
            if loaded_before:
                model.add(tired >= x[j])
            for f in loads:
                at = minute_of(f.start)
                if not oj.minutes or max(oj.starts) < at:
                    continue
                if min(oj.starts) > at:
                    model.add(tired >= x[j])
                else:
                    model.add(start[j] < at).only_enforce_if([x[j], tired.Not()])
        for f in long_events:
            at = minute_of(f.start)
            for i in lifts_before:
                if leg_lift(options[i].session) and options[i].session.id not in done:
                    model.add(tired >= x[i])
            for i in lifts:
                o = options[i]
                if not leg_lift(o.session) or o.session.id in done or not o.minutes or min(o.starts) > at:
                    continue
                if max(o.starts) < at:
                    model.add(tired >= x[i])
                else:
                    model.add(start[i] > at).only_enforce_if([x[i], tired.Not()])


def why_not(settings: Settings, req: ScheduleRequest, schedule: Schedule, session: Session, pin: Pin) -> str:
    """Which hard rule keeps a session from where the athlete put it, given the rest of the solved week."""
    day = pin.day
    name = DAY_FULL[day]
    if day < req.first_open_day:
        return f"{name} is over"
    if day == req.first_open_day and minute_of(pin.start) < req.opens:
        return f"{format_clock(pin.start)} on {name} is already over"
    if closes := race_closes(req.fixed, day):
        return f"{name} is {closes}"
    if over := plan_over(session, day):
        return f"{name} is after the plan's last day: {over}"
    if day in req.easy_days and session.endurance and session.hard:
        return f"{name} takes no hard session: readiness is low"
    if reason := break_refusal(req.off, req.gentle, session, day, req.light):
        return reason
    others = [p for p in schedule.placements if p.session.id != session.id]
    on_day = [p for p in others if p.day == day]
    if reason := day_conflict(settings, session, day, on_day, [f for f in req.fixed if f.day == day]):
        return reason
    # A rule across days before room: the window's other sessions could have moved to make room, but no
    # rearrangement of that day keeps strength off the day after strength.
    if reason := across_days(session, day, others, req.fixed, req.before):
        return reason
    if reason := _room(settings, req, session, pin, on_day):
        return reason
    at = minute_of(pin.start)
    if session.test and (
        tired := next((p for p in on_day if test_first(session, p.session) and minute_of(p.start) < at), None)
    ):
        return f"{tired.session.name} is earlier on {name}, and {_TEST_FIRST}"
    if test := next((p for p in on_day if test_first(p.session, session) and minute_of(p.start) > at), None):
        return f"{test.session.name} is later on {name}, and {_TEST_FIRST}"
    # Strength on a test's day doesn't load the test's muscles (`_test_day_strength`).
    clash = None
    if session.id not in req.as_planned:
        clash = next(((p, p.session) for p in on_day if loads_test(session, p.session)), None)
    if clash is None:
        clash = next(
            ((p, session) for p in on_day if p.session.id not in req.as_planned and loads_test(p.session, session)),
            None,
        )
    if clash is not None:
        there, test = clash
        return f"{there.session.name} is on {name}, and strength on a test's day spares {MUSCLE_WORDS[test.sport]}"
    if reason := _explained(settings, req, schedule, session, pin):
        return reason
    return UNSAID


_TEST_FIRST = "a test goes before a long session the same day, and a swim test before leg strength"


def _explained(settings: Settings, req: ScheduleRequest, schedule: Schedule, session: Session, pin: Pin) -> str | None:
    """The hard rule the Planner details' explainer finds against a pin, with the rest of the week where it is, or the
    soft costs keeping it there would add, when the quick checks above name none (MAZ-470: a move not kept always
    says why)."""
    ex = Explainer.for_schedule(settings, req, schedule)
    at = [a for a in ex.alternatives(session.id) if (a.day, a.window) == pin.place]
    forbidden = next((a for a in at if not a.allowed and a.rules), None)
    if at and all(not a.allowed for a in at) and forbidden is not None:
        return forbidden.rules[0].words
    allowed = next((a for a in at if a.allowed), None)
    if allowed is not None and (up := [c for c in allowed.changes if c.cost > 0]):
        return "keeping it there costs more than the place it went: " + "; ".join(dict.fromkeys(c.words for c in up))
    return None


def not_kept(settings: Settings, req: ScheduleRequest, schedule: Schedule) -> dict[str, str]:
    """The pinned sessions the solve didn't keep where the athlete put them, each with the reason."""
    where = {p.session.id: (p.day, p.window) for p in schedule.placements}
    out: dict[str, str] = {}
    starts = {p.session.id: p.start for p in schedule.placements}
    for s in req.sessions:
        pin = req.pinned.get(s.id)
        if pin is not None and where.get(s.id) != pin.place:
            out[s.id] = why_not(settings, req, schedule, s, pin)
        elif pin is not None and pin.exact and starts.get(s.id) != pin.start:
            reason = why_not(settings, req, schedule, s, pin)
            if reason == UNSAID:
                reason = f"{format_clock(pin.start)} isn't free once the rest of the week is planned"
            out[s.id] = f"at {format_clock(starts[s.id])} instead of {format_clock(pin.start)}: {reason}"
    return out


def _pack(
    settings: Settings,
    req: ScheduleRequest,
    options: list[_Option],
    chosen: list[tuple[int, int]],
    held: Collection[int] = (),
) -> dict[int, int]:
    """Start times as early as each window allows, in the order the solver put the sessions. Those of ``held`` stay
    at the solver's (`solve`'s ``hold``).

    Taking the earliest start that fits, session by session in the solver's order, never ends one later than the
    solver had it, so every session still fits. Nothing moves in front of a session the solver put before it that
    day: the order rules (a test before leg strength, a long or key session before strength) hold as solved. The
    trips to and from a place stay clear as in the solve (`_spans`).
    """
    gap = req.changeover
    out: dict[int, int] = {}
    taken: dict[int, list[_Span]] = defaultdict(list)
    for day, spans in busy_spans(req.fixed, gap, req.before).items():
        taken[day] += [_Span(a, b) for a, b in spans]
    for i, at in chosen:
        o = options[i]
        for leg in o.legs:
            taken[o.day].append(_Span(minute_of(leg.start), minute_of(leg.start) + leg.minutes + gap))
        if o.session.id in req.locked or not o.minutes:
            out[i] = at
            if o.minutes:
                taken[o.day].append(_Span(at, at + o.minutes + gap))
    floor: dict[int, int] = defaultdict(int)
    for i, at in sorted(chosen, key=lambda c: (options[c[0]].day, c[1])):
        o = options[i]
        if o.session.id in req.locked or not o.minutes:
            continue
        best = next(
            (
                st
                for st in o.starts
                if floor[o.day] <= st <= at
                and i not in held
                and not any(a.clashes(b) for a in _spans(settings, o, st, gap) for b in taken[o.day])
            ),
            at,
        )
        out[i] = best
        floor[o.day] = best + 1
        taken[o.day] += _spans(settings, o, best, gap)
    return out
