"""Planner details: why a solved week is the way it is, choice by choice (Week page → week menu → Planner details).

The solver weighs every way each session could happen (`options._options`) against the hard rules (constraints) and
the soft rules (penalties). This module explains the week it picked from the same options and penalties: each
placed session with what it costs and which rules shaped it; every other option it had, priced against the final
week with everything else held where it is (the cost difference, or the hard rule it would break); each dropped
session; every commute day and leg; the week's inputs; the solver's status; and every soft-rule weight.

Pricing an option against the rest of the week held still is an estimate: the solver could have moved other sessions
too, so a real re-plan with that option forced could cost less. The view says so.

The evaluator (`_Evaluator`) mirrors `solver.solve`'s constraints and penalties;
`tests/planning/test_planner_details.py` checks it against the solver itself (the final week's cost equals the
objective, and forcing an alternative in a solve gives the same verdict and cost). The weights table reads
`settings.Penalties` and the scheduler's constants, so a new weight shows up without a change here.

`solver.solve` builds it when `Settings.show_planner_details` is on, and it is stored with the week
(`Store.planner_details`). The Week page's week menu shows it, copies it as text or downloads it as JSON. The
`Explainer` is also what prices the moves of `decisions.py`.
"""

from __future__ import annotations

import inspect
import re
from calendar import month_name
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import time
from time import perf_counter

from ..core.settings import (
    COUNTS_AS,
    DAY_FULL,
    DAY_NAMES,
    DIRECTION_LABELS,
    FACILITY_LABELS,
    Facility,
    Penalties,
    Settings,
    WeatherThresholds,
    format_ranges,
)
from ..core.wording import format_clock
from . import dropped, trade_offs, tune_ups, venues, week_rules, week_types
from . import options as option_rules
from .dropped import _union
from .options import _Option, _Span, _spans, commute_eligible, commute_misfit, day_light
from .races import BODY_WEIGHT
from .sessions import ALL_MUSCLES, Session, Sport
from .venues import closed
from .week_rules import (
    SPORT_WORDS,
    leg_lift,
    leg_test,
    race_closes,
    several_plans,
    swim_test,
    tired_target,
    tires_for,
    tires_legs,
    tiring,
    wants_rested_legs,
)
from .week_types import COMMUTE, FixedEvent, FixedKind, Schedule, ScheduleRequest, _uses, busy_spans, clock, minute_of

# Bump when the stored explanation's shape changes: an older one is shown as missing until the week is re-planned.
VERSION = 1

ESTIMATE = (
    "Each alternative is priced with everything else in the week held where it is: the planner could have moved other"
    " sessions too, so a re-plan with that choice could cost less. Lower is better; the planner picks the lowest total."
)

# Soft rules in plain words, by their name in `Penalties` (or the scheduler's constants in lower case). A rule not
# here reads as its name.
RULE_WORDS = {
    "drop": "dropped from the week (above any place, by its priority; a key session above all the others together)",
    "key_after_game": "a key session the day after a hard activity",
    "hard_back_to_back": "hard days back to back",
    "hard_with_long": "a hard session on the long-session day",
    "strength_on_easy_day": "strength on an easy day",
    "long_on_weekday": "a long session on a weekday",
    "long_off_day": "the long run off its day",
    "third_session": "a third thing in one day",
    "shortened": "a session shortened",
    "indoor": "indoors rather than outdoors",
    "long_run_indoor": "the long run indoors",
    "moved": "moved from where the last plan had it",
    "commute_bonus": "on the commute (frees a window)",
    "test_not_fresh": "a test not on fresh legs",
    "test_day_full": "a test on a full day",
    "test_day_switch": "strength switched to other muscles for a test",
    "key_after_strength": "a key session after leg strength the same day",
    "outdoors_after_dark": "outdoors in the dark",
    "fast_run_after_dark": "fast running outdoors in the dark",
    "long_late": "a long session starting at noon or later",
    "long_after_strength": "a long session after upper-body strength the same day",
    "tired_legs": "tired legs: leg strength or a leg-loading activity earlier the same day or the day before",
    "weather": "outdoors in the forecast's bad weather",
    "commute_weather": "commute legs in the forecast's bad weather",
    "away_from_home": "at the gym or track rather than at home",
    "open_water_bonus": "a swim in open water while it is open",
    "swap_cost": "its version for a day away",
    "drag_pin": "not where you put it in the draft",
    "race_week_cost": "race week: race pace too close to the race, or the openers not the day before",
    "trim": "shortened to make room for a commute leg's extra minutes",
    "hard_on_activity_day": "a hard session on a hard other activity's day",
    "commute_over": "commute legs longer than the session (per 10 minutes over)",
}

# Hard rules in plain words, by the name this module gives them.
HARD_WORDS = {
    "past": "the day or time is already over",
    "race_day": "race day and the days after it take no training",
    "plan_over": "the plan ends before this day",
    "readiness": "low readiness: no hard session",
    "race_on_the_way": "the days around a B race: easy and short, no leg strength; nothing else on its day",
    "training_break": "days off ill or injured: nothing, then easy sessions only",
    "recovery": "a made-up hard session stays off recovery days",
    "red_day": "red readiness: nothing new that day",
    "kept": "you kept it where it is: other places are priced as if the keep were lifted",
    "done": "done or under way: it stays where it happened",
    "no_window": "no training window that day",
    "closed": "the place is closed then, or there is none",
    "no_room": "no start in the window fits it",
    "overlap": "nothing at the same time",
    "travel": "the trips to and from a place need clear time",
    "one_per_sport": "one session of each sport a day",
    "counted_activity": "an other activity that counts as the sport is that day's session",
    "one_hard": "one hard session a day",
    "one_long": "one long session a day",
    "activity_long": "an other activity is the day's long session",
    "max_sessions": "the most sessions in a day",
    "retried_long": "a made-up hard session never goes on the long-session day",
    "strength_apart": "no muscle group strength two days running",
    "runs_apart": "while running is limited, a rest day between runs",
    "rehearsal": "nothing hard or long the day before the race rehearsal",
    "long_run_longest": "the long run is the week's longest run",
    "test_first": "a test goes before a long session the same day, and a swim test before leg strength",
    "test_day_strength": "strength on a test's day spares the muscles the test needs",
    "switch_needs_test": "a switched strength session only goes next to a test",
    "commute_days": "the most commute days a week",
    "commute_extra": "sessions shortened for commute legs give no more than the legs run over",
    "dropped_trim": "another session was shortened for this one's commute legs",
}

# The scheduler's own fixed weights, with what each is for (read from its constants).
CONSTANTS = (
    ("drop", "DROP"),
    ("drag_pin", "DRAG_PIN"),
    ("swap_cost", "SWAP_COST"),
    ("open_water_bonus", "OPEN_WATER_BONUS"),
    ("race_week_cost", "RACE_WEEK_COST"),
    ("away_from_home", "AWAY_FROM_HOME"),
    ("test_weather", "TEST_WEATHER"),
    ("commute_slack", "COMMUTE_SLACK"),
)


def rule_words(name: str) -> str:
    return RULE_WORDS.get(name) or HARD_WORDS.get(name) or name.replace("_", " ")


def _comments(cls) -> dict[str, str]:
    """The comment above each field of a settings model, joined into one line (the weights table's "what")."""
    try:
        lines = inspect.getsource(cls).splitlines()
    except (OSError, TypeError):
        return {}
    out: dict[str, str] = {}
    note: list[str] = []
    for line in lines:
        text = line.strip()
        if text.startswith("#"):
            note.append(text.lstrip("# ").strip())
        elif m := re.match(r"(\w+)\s*:", text):
            if note:
                out[m.group(1)] = " ".join(note)
            note = []
        else:
            note = []
    return out


def _module_comment(name: str) -> str:
    """The comment above one of the scheduler's constants."""
    lines = inspect.getsource(option_rules).splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"{name} ="):
            note = []
            j = i - 1
            while j >= 0 and lines[j].startswith("#"):
                note.insert(0, lines[j].lstrip("# ").strip())
                j -= 1
            return " ".join(note)
    return ""


def weights(settings: Settings, move_cost: int = 0) -> list[dict]:
    """Every soft-rule weight: the athlete's `Penalties`, the weather's, and the scheduler's constants. ``move_cost``:
    what a move cost this solve when more (`ScheduleRequest.move_cost`)."""
    out = []
    notes = _comments(Penalties)
    for name in Penalties.model_fields:
        out.append(
            {
                "group": "Soft rules",
                "name": name,
                "value": max(getattr(settings.penalties, name), move_cost if name == "moved" else 0),
                "words": rule_words(name),
                "note": notes.get(name, ""),
            }
        )
    for name in WeatherThresholds.model_fields:
        if name.endswith("_penalty"):
            out.append(
                {
                    "group": "Weather",
                    "name": name,
                    "value": getattr(settings.weather, name),
                    "words": name.removesuffix("_penalty").replace("_", " ") + " in an hour outdoors",
                    "note": "",
                }
            )
    for name, const in CONSTANTS:
        if name == "open_water_bonus" and not settings.has_open_water:
            continue
        if hasattr(option_rules, const):
            out.append(
                {
                    "group": "Scheduler",
                    "name": name,
                    "value": getattr(option_rules, const),
                    "words": rule_words(name),
                    "note": _module_comment(const),
                }
            )
    return out


# CP-SAT's status for a solve that stopped at its time limit with a week in hand: the week holds every hard rule,
# but the solver hadn't proven that no better one exists, so planning the same week again can give another.
AT_LIMIT = "FEASIBLE"


def status_words(status: str, limit: float | None = None) -> str:
    """How the solve ended, as Planner details says it: CP-SAT's status, and for a solve that stopped at its time
    limit what that means for the week. Nothing else tells the athlete: the week is valid, and is the week they
    have (`Schedule.optimal` records it on the week; the log names the week)."""
    if status != AT_LIMIT:
        return status
    within = f"its {limit:g} s limit" if limit else "its time limit"
    return f"Stopped at {within}: a valid week, not proven the best one (planning it again can give another)"


@dataclass(frozen=True)
class Solved:
    """How the solve went: CP-SAT's status, the objective, the seconds it took (all of `solve`, and CP-SAT's), and
    the time limit it had."""

    status: str
    objective: int
    seconds: float
    solver_seconds: float
    limit: float | None = None


@dataclass
class Term:
    """A soft-rule cost in a week: the rule, its cost, the sessions it is about, and a sentence."""

    rule: str
    cost: int
    sessions: tuple[str, ...]
    words: str
    day: int | None = None
    # The other activity this week that causes it, when one does (tired legs: hockey the day before the long ride),
    # so Your call can offer to skip it this week (`decisions.find`).
    event: FixedEvent | None = None


@dataclass
class Breach:
    """A hard rule a week would break, with the sessions it is about and why, in a sentence."""

    rule: str
    words: str
    sessions: tuple[str, ...] = ()


@dataclass
class Verdict:
    terms: list[Term] = field(default_factory=list)
    breaches: list[Breach] = field(default_factory=list)

    @property
    def cost(self) -> int:
        return sum(t.cost for t in self.terms)


def _times(start: int, minutes: int) -> str:
    return f"{format_clock(clock(start))}–{format_clock(clock(start + minutes))}"


def _event_words(f) -> str:
    return f"{f.label or 'blocked time'} {format_clock(f.start)}–{format_clock(f.end)}"


class _Evaluator:
    """`solver.solve`'s rules over a week of chosen options (option index → start), in Python: the hard rules it
    breaks and the soft-rule costs it carries. ``days`` limits it to the rules about those days (and the days next to
    them), so pricing one move doesn't re-read the whole week."""

    def __init__(self, settings: Settings, req: ScheduleRequest, options: list[_Option]) -> None:
        self.settings = settings
        self.req = req
        self.options = options
        self.p = settings.penalties
        self.gap = req.changeover
        self.fixed_spans = busy_spans(req.fixed, self.gap, req.before)
        self.fixed_by_day: dict[int, list] = defaultdict(list)
        for f in req.fixed:
            self.fixed_by_day[f.day].append(f)
        self.taken = {day: _union(self.fixed_spans[day]) for day in range(7)}
        self.fixed_place = set(req.locked) | option_rules.held_in_place(req, options)
        # Sessions already done: soft costs between two of them are fixed, and not counted. A kept session pays.
        self.done = set(req.locked)
        self.sessions = {s.id: s for s in req.sessions}
        self.commute = req.the_commute(settings)
        self.locked_legs = sum(1 for o in options if o.legs and o.session.id in req.locked)
        self.over_sports = {o.session.sport for o in options if o.over}
        self.before = req.before or week_types.DayBefore()
        self.labels = labels(req.sessions)

    def name(self, session: Session) -> str:
        """A session's name in a sentence, told apart from another of the same name ("Easy run (2)")."""
        base = self.sessions.get(session.id)
        if base is not None and base.name != session.name:
            return session.name  # its version for a test day or a day away
        return self.labels.get(session.id, session.name)

    # The week's events that overlap or are near a span, in words.
    def _event_at(self, day: int, a: int, b: int) -> str:
        for f in self.fixed_by_day[day]:
            fa = minute_of(f.start)
            if fa - self.gap < b and a < fa + max(f.minutes, 1) + self.gap:
                return _event_words(f)
        if day == 0 and self.before.busy_until and a < self.before.busy_until:
            return f"last night's activity until {format_clock(clock(self.before.busy_until))}"
        night = week_types.night_after(self.req.fixed, self.req.before, self.gap)
        if day in night and a < night[day]:
            return f"the night's rest after a late activity, until {format_clock(clock(night[day]))}"
        return "something else"

    def evaluate(self, chosen: dict[int, int], days: set[int] | None = None) -> Verdict:
        v = Verdict()
        opts = self.options
        by_day: dict[int, list[int]] = defaultdict(list)
        for i in chosen:
            by_day[opts[i].day].append(i)
        all_days = set(range(7))
        days = all_days if days is None else days
        near = {d for d in days for d in (d - 1, d, d + 1) if 0 <= d < 7}

        def on(day: int, pred) -> list[int]:
            return [i for i in by_day.get(day, []) if pred(opts[i])]

        def names(idx) -> tuple[str, ...]:
            return tuple(opts[i].session.id for i in idx)

        def label(i: int) -> str:
            return self.name(opts[i].session)

        # Dropping: each session not placed costs its priority (more when the athlete put it somewhere).
        placed = {opts[i].session.id for i in chosen}
        for s in self.req.sessions:
            if s.id not in placed:
                weight = option_rules.drop_cost(self.req, s)
                v.terms.append(Term("drop", weight, (s.id,), f"{self.labels[s.id]} is dropped"))
        for i in chosen:
            o = opts[i]
            for rule, cost in o.parts:
                v.terms.append(Term(rule, cost, (o.session.id,), rule_words(rule), o.day))
            rest = o.cost - sum(c for _, c in o.parts)
            if rest:
                v.terms.append(Term("unnamed", rest, (o.session.id,), "a cost the planner details can't name", o.day))

        for day in sorted(days):
            self._day(v, chosen, by_day, day, on, names, label)
        for day in sorted(near):
            if day < 6 and (day in days or day + 1 in days):
                self._pair(v, by_day, day, on, names, label)
        for day in sorted(near):
            if day in days or day - 1 in days:
                self._tired(v, chosen, by_day, day, label)
        self._week(v, chosen, by_day, on, names, label, days)
        # What is done stays as it was: a cap that only done sessions go over breaks nothing (`solver.solve`).
        v.breaches = [b for b in v.breaches if not b.sessions or not set(b.sessions) <= self.done]
        return v

    def _day(self, v: Verdict, chosen, by_day, day, on, names, label) -> None:
        opts, p, req = self.options, self.p, self.req
        idx = by_day.get(day, [])
        name = DAY_FULL[day]
        fixed = self.fixed_by_day[day]

        # No two things at once, with the changeover; the trips to and from a place clear of everything elsewhere.
        taken = list(self.taken[day])
        items: list[tuple[_Span, int | None]] = [(_Span(a, b), None) for a, b in taken]
        trips: list[tuple[_Span, int, str]] = []
        for i in sorted(idx, key=lambda i: chosen[i]):
            o = opts[i]
            st = chosen[i]
            locked = o.session.id in req.locked
            legs = [(minute_of(leg.start), minute_of(leg.start) + leg.minutes + self.gap) for leg in o.legs]
            if locked:
                spans = legs + ([(st, st + o.minutes + self.gap)] if o.minutes else [])
                if any(week_types._overlaps(h, t) for h in spans for t in taken):
                    continue
                taken.extend(spans)
            building = self.settings.building(o.place)
            if o.minutes:
                items.append((_Span(st, st + o.minutes + self.gap, building), i))
                trip = self.settings.travel_to(o.place)
                if trip and not locked:
                    trips.append((_Span(st - trip, st, building, True), i, "there"))
                    trips.append((_Span(st + o.minutes, st + o.minutes + self.gap + trip, building, True), i, "back"))
            for a, b in legs:
                items.append((_Span(a, b), i))
        for n, (a, ia) in enumerate(items):
            for b, ib in items[n + 1 :]:
                if week_types._overlaps((a.start, a.end), (b.start, b.end)) and not (ia is None and ib is None):
                    who = [x for x in (ia, ib) if x is not None]
                    if ia is None or ib is None:
                        what = self._event_at(day, a.start if ia is None else b.start, a.end if ia is None else b.end)
                        v.breaches.append(Breach("overlap", f"{label(who[0])} overlaps {what} on {name}", names(who)))
                    elif ia == ib:
                        v.breaches.append(
                            Breach("overlap", f"{label(ia)}'s commute leg and the rest overlap", names(who))
                        )
                    else:
                        v.breaches.append(
                            Breach("overlap", f"{label(ia)} and {label(ib)} overlap on {name}", names(who))
                        )
        for t, i, way in trips:
            for s, j in items:
                if s.building != t.building and week_types._overlaps((t.start, t.end), (s.start, s.end)):
                    own = opts[i].place
                    place = FACILITY_LABELS[own].lower() if own is not None else "place"
                    what = label(j) if j is not None else self._event_at(day, s.start, s.end)
                    trip = "trip to" if way == "there" else "trip home from"
                    v.breaches.append(
                        Breach(
                            "travel",
                            f"the {trip} the {place} for {label(i)} runs into {what}",
                            names([x for x in (i, j) if x is not None]),
                        )
                    )
                    break
        backs = [(t, i) for t, i, w in trips if w == "back"]
        theres = [(t, i) for t, i, w in trips if w == "there"]
        for t, i in backs:
            for u, j in theres:
                if t.building != u.building and week_types._overlaps((t.start, t.end), (u.start, u.end)):
                    v.breaches.append(
                        Breach(
                            "travel",
                            f"no time to get from {label(i)} to {label(j)}: the trip home and the trip there overlap",
                            names((i, j)),
                        )
                    )

        # One session per sport a day, one hard, one long; the most in a day.
        counted = {sport for f in fixed for sport in f.by_sport}
        for sport in (Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH):
            these = on(day, lambda o, sp=sport: sp in _uses(o.session))
            if len(these) > 1:
                v.breaches.append(
                    Breach(
                        "one_per_sport",
                        f"{name} would have two {SPORT_WORDS[sport]}s: {' and '.join(label(i) for i in these)}",
                        names(these),
                    )
                )
            if sport.value in counted:
                open_ = [i for i in these if opts[i].session.id not in req.locked]
                if open_:
                    f = next(f for f in fixed if sport.value in f.by_sport)
                    v.breaches.append(
                        Breach(
                            "counted_activity",
                            f"{f.label} on {name} counts as {COUNTS_AS[sport.value]}",
                            names(open_),
                        )
                    )
        hard = on(day, lambda o: o.session.endurance and o.session.hard)
        if len(hard) > 1:
            v.breaches.append(
                Breach(
                    "one_hard", f"{name} would have two hard sessions: {' and '.join(map(label, hard))}", names(hard)
                )
            )
        longs = on(day, lambda o: o.session.long)
        if len(longs) > 1:
            v.breaches.append(
                Breach(
                    "one_long", f"{name} would have two long sessions: {' and '.join(map(label, longs))}", names(longs)
                )
            )
        if any(f.long for f in fixed):
            open_long = [i for i in longs if opts[i].session.id not in req.locked]
            if open_long:
                f = next(f for f in fixed if f.long)
                v.breaches.append(
                    Breach("activity_long", f"{f.label} on {name} is the week's long session", names(open_long))
                )
        fixed_count = sum(1 for f in fixed if f.counts_as_session)
        count = len(idx) + fixed_count
        done_count = sum(1 for i in idx if opts[i].session.id in req.locked)
        most = max(self.settings.max_sessions_per_day, fixed_count + done_count)
        if count > most:
            v.breaches.append(
                Breach("max_sessions", f"{name} would have {count} things, the most is {most}", names(idx))
            )
        if count > 2:
            v.terms.append(
                Term(
                    "third_session",
                    p.third_session * (count - 2),
                    names(idx),
                    f"{name} has {count} things (sessions and other activities)",
                    day,
                )
            )
        for i in idx:
            o = opts[i]
            if option_rules._retried_hard(req, o.session):
                others = [j for j in longs if opts[j].session.id != o.session.id]
                if others:
                    v.breaches.append(
                        Breach("retried_long", f"{label(others[0])} is the long session on {name}", names([i, *others]))
                    )

        # Hard and long the same day; strength on an easy day.
        if len(hard) + len(longs) >= 2:
            v.terms.append(
                Term(
                    "hard_with_long",
                    p.hard_with_long,
                    names(list(dict.fromkeys(hard + longs))),
                    f"hard and long on {name}",
                    day,
                )
            )
        activity = next((f for f in fixed if f.hard_activity), None)
        if activity is not None:
            efforts = [i for i in idx if _hard_effort(opts[i].session) and opts[i].session.id not in req.locked]
            for i in efforts:
                v.terms.append(
                    Term(
                        "hard_on_activity_day",
                        p.hard_on_activity_day,
                        names([i]),
                        f"{label(i)} shares {name} with {activity.label}, a hard activity",
                        day,
                    )
                )
        lifts = on(day, lambda o: o.session.sport is Sport.STRENGTH)
        if lifts and not (self._hard_day(by_day, day) or longs):
            v.terms.append(
                Term("strength_on_easy_day", p.strength_on_easy_day, names(lifts), f"{name} is otherwise easy", day)
            )

        # Fresh legs (`solver._fresh_legs`).
        fresh = [i for i in idx if opts[i].session.fresh and opts[i].minutes]
        tired = [i for i in idx if tires_legs(opts[i].session) and opts[i].minutes]
        key_after = None
        for j in fresh:
            sj = opts[j].session
            for i in tired:
                si = opts[i].session
                if si.id == sj.id or chosen[j] < chosen[i]:
                    continue
                if sj.test:
                    if leg_test(sj) and leg_lift(si):
                        continue  # tired legs (`_tired`)
                    if si.id in self.fixed_place and sj.id in self.fixed_place:
                        continue
                    v.breaches.append(Breach("test_first", f"{label(i)} would come before {label(j)}", names((i, j))))
                elif si.sport is Sport.STRENGTH and key_after is None and not {si.id, sj.id} <= self.done:
                    key_after = (i, j)
        if key_after is not None:
            i, j = key_after
            v.terms.append(
                Term("key_after_strength", p.key_after_strength, names((i, j)), f"{label(j)} after {label(i)}", day)
            )
        second = None
        for j in idx:
            oj = opts[j]
            if not (leg_test(oj.session) and oj.minutes):
                continue
            for i in idx:
                oi = opts[i]
                si = oi.session
                if si.id == oj.session.id or not week_rules.before_test(si):
                    continue
                if si.id in self.done and oj.session.id in self.done:
                    continue
                if tires_legs(si) and oi.minutes:
                    continue
                begins = [minute_of(leg.start) for leg in oi.legs] + ([chosen[i]] if oi.minutes else [])
                if any(chosen[j] >= b for b in begins) and second is None:
                    second = (i, j)
        if second is not None:
            i, j = second
            v.terms.append(Term("test_not_fresh", p.test_not_fresh, names((i, j)), f"{label(j)} after {label(i)}", day))
        for i in idx:
            o = opts[i]
            if not (o.session.test and o.minutes):
                continue
            reason = week_rules._activity_reason(o.session, day, req.fixed, req.before, after=None)
            if reason is None:
                tiring = [f for f in fixed if week_rules._tires_test(o.session, f)]
                earliest = min(tiring, key=lambda f: minute_of(f.start), default=None)
                if earliest is not None and chosen[i] >= minute_of(earliest.start):
                    reason = f"{earliest.label} is earlier the same day"
            if reason is not None:
                v.terms.append(Term("test_not_fresh", p.test_not_fresh, (o.session.id,), reason, day))
        if any(opts[i].session.test and opts[i].minutes for i in idx) and count > 2:
            tests = [i for i in idx if opts[i].session.test]
            v.terms.append(
                Term("test_day_full", p.test_day_full, names(tests), f"{name} has {count} things with the test", day)
            )
        # A long session after upper-body strength the same day (`solver._long_first`).
        late = None
        for j in [i for i in longs if opts[i].minutes]:
            for i in [i for i in lifts if opts[i].minutes and not opts[i].session.legs]:
                if opts[i].session.id in self.done and opts[j].session.id in self.done:
                    continue
                if chosen[j] >= chosen[i] and late is None:
                    late = (i, j)
        if late is not None:
            i, j = late
            v.terms.append(
                Term("long_after_strength", p.long_after_strength, names((i, j)), f"{label(j)} after {label(i)}", day)
            )

        # Strength on a test's day (`solver._test_day_strength`).
        for i in lifts:
            s = opts[i].session
            if s.switched_from and s.id not in self.fixed_place:
                kind = leg_test if not s.legs else swim_test
                near = on(day, lambda o, k=kind: k(o.session)) + (
                    on(day + 1, lambda o, k=kind: k(o.session)) if day < 6 else []
                )
                if not near:
                    v.breaches.append(
                        Breach(
                            "switch_needs_test", f"{label(i)} only goes on a test's day or the day before", names([i])
                        )
                    )
            if s.id in req.as_planned:
                continue
            fixed_too = s.id not in self.fixed_place
            for kind, loads in ((leg_test, s.legs), (swim_test, s.upper)):
                if not loads:
                    continue
                tests = on(
                    day,
                    lambda o, k=kind, ft=fixed_too: k(o.session) and (ft or o.session.id not in self.fixed_place),
                )
                if tests:
                    v.breaches.append(
                        Breach(
                            "test_day_strength",
                            f"{label(i)} would load the muscles {label(tests[0])} needs fresh on {name}",
                            names([i, *tests]),
                        )
                    )

        # Day 0 against last Sunday.
        if day == 0:
            same = [i for i in idx if opts[i].session.muscles & self.before.muscles]
            if self.before.strength and req.first_open_day == 0 and same:
                v.breaches.append(Breach("strength_apart", "strength on Sunday worked the same muscles", names(same)))
            if self.before.hard and self._hard_day(by_day, 0):
                v.terms.append(
                    Term("hard_back_to_back", p.hard_back_to_back, names(hard), "last Sunday was hard too", 0)
                )
            if self.before.hard_activity:
                for i in on(0, lambda o: o.session.key):
                    v.terms.append(
                        Term("key_after_game", p.key_after_game, names([i]), "a hard activity last Sunday", 0)
                    )
            rehearsal = [i for i in idx if opts[i].session.rehearsal and opts[i].session.id not in req.locked]
            if (self.before.hard or self.before.long) and rehearsal:
                v.breaches.append(Breach("rehearsal", "last Sunday was hard or long", names(rehearsal)))

    def _hard_day(self, by_day, day: int) -> bool:
        if any(f.hard for f in self.fixed_by_day[day]):
            return True
        # A hard session, or the race rehearsal (race effort), as the back-to-back rule counts them.
        return any(
            (self.options[i].session.endurance and self.options[i].session.hard) or self.options[i].session.rehearsal
            for i in by_day.get(day, [])
        )

    def _hard_run(self, by_day, day: int) -> str:
        """Hard days back to back in words: "Monday and Tuesday both hard", or the whole run when it is longer
        (MAZ-474): "Monday to Thursday, 4 hard days in a row"."""
        first, last = day, day + 1
        while first > 0 and self._hard_day(by_day, first - 1):
            first -= 1
        while last < 6 and self._hard_day(by_day, last + 1):
            last += 1
        if last - first < 2:
            return f"{DAY_FULL[day]} and {DAY_FULL[day + 1]} both hard"
        return f"{DAY_FULL[first]} to {DAY_FULL[last]}, {last - first + 1} hard days in a row"

    def _pair(self, v: Verdict, by_day, day: int, on, names, label) -> None:
        """The rules between ``day`` and the next."""
        opts, p, req = self.options, self.p, self.req
        a, b = DAY_FULL[day], DAY_FULL[day + 1]
        # No muscle group two days running (`solver.solve`).
        for group in sorted(ALL_MUSCLES):
            lift_a = on(day, lambda o, g=group: g in o.session.muscles)
            lift_b = on(day + 1, lambda o, g=group: g in o.session.muscles)
            if len(lift_a) + len(lift_b) > 1:
                v.breaches.append(
                    Breach(
                        "strength_apart",
                        f"{label((lift_a + lift_b)[0])} and {label((lift_a + lift_b)[-1])} both work the"
                        f" {group} muscles, on {a} and {b}",
                        names(lift_a + lift_b),
                    )
                )
                break
        if req.runs_apart:
            runs_a = on(day, lambda o: Sport.RUN in _uses(o.session))
            runs_b = on(day + 1, lambda o: Sport.RUN in _uses(o.session))
            for i in runs_a + runs_b:
                if opts[i].session.id in req.locked:
                    continue
                others = runs_b if i in runs_a else runs_a
                if others:
                    v.breaches.append(
                        Breach(
                            "runs_apart", f"runs on {a} and {b}: {label(i)}, {label(others[0])}", names([i, others[0]])
                        )
                    )
                    break
        if self._hard_day(by_day, day) and self._hard_day(by_day, day + 1):
            hard = on(day, lambda o: o.session.endurance and o.session.hard)
            hard += on(day + 1, lambda o: o.session.endurance and o.session.hard)
            v.terms.append(
                Term("hard_back_to_back", p.hard_back_to_back, names(hard), self._hard_run(by_day, day), day)
            )
        fixed_a = self.fixed_by_day[day]
        if any(f.hard_activity for f in fixed_a):
            f = next(f for f in fixed_a if f.hard_activity)
            for i in on(day + 1, lambda o: o.session.key):
                v.terms.append(Term("key_after_game", p.key_after_game, names([i]), f"{f.label} on {a}", day + 1))
        # The rehearsal on fresh legs.
        tiring = on(
            day,
            lambda o: o.session.id not in req.locked and (o.session.long or (o.session.endurance and o.session.hard)),
        )
        rehearsal = on(day + 1, lambda o: o.session.rehearsal and o.session.id not in req.locked)
        if rehearsal and tiring:
            v.breaches.append(
                Breach("rehearsal", f"{label(tiring[0])} on {a} is hard or long", names(tiring + rehearsal))
            )
        # Tests the day after what tires their muscles.
        tests_b = on(day + 1, lambda o: leg_test(o.session))
        if tests_b:
            for pred, what in ((lambda o: o.session.long, "a long session"),):
                if before := on(day, pred):
                    v.terms.append(
                        Term(
                            "test_not_fresh",
                            p.test_not_fresh,
                            names(tests_b + before),
                            f"{label(before[0])} ({what}) is the day before {label(tests_b[0])}",
                            day + 1,
                        )
                    )
        swim_b = on(day + 1, lambda o: swim_test(o.session))
        upper_a = on(day, lambda o: o.session.sport is Sport.STRENGTH and o.session.upper)
        if swim_b and upper_a:
            v.terms.append(
                Term(
                    "test_not_fresh",
                    p.test_not_fresh,
                    names(swim_b + upper_a),
                    f"{label(upper_a[0])} is the day before {label(swim_b[0])}",
                    day + 1,
                )
            )

    def _tired(self, v: Verdict, chosen, by_day, day: int, label) -> None:
        """Tired legs (`solver._tired_legs`): one cost on ``day`` when its long session or bike or run test follows
        leg strength, imported leg sets or a leg-loading activity, earlier the same day or the day before, said the
        same either way. Imported leg sets are named first: they are what was really done. In a
        week of several plans, a hard ride, run or brick of one plan before a key one of another is the same cost
        (`week_rules.across_plans`)."""
        opts, done, name = self.options, self.done, DAY_FULL[day]
        several = several_plans(self.req.sessions)
        idx = by_day.get(day, [])
        prev = by_day.get(day - 1, []) if day else []
        lifts = [i for i in idx if tiring(opts[i].session, several)]
        lifts_before = [i for i in prev if tiring(opts[i].session, several)]
        loads = [f for f in self.fixed_by_day[day] if f.legs]
        loads_before = [f for f in self.fixed_by_day[day - 1] if f.legs] if day else []
        found: tuple[tuple[str, ...], str] | None = None
        # The other activity that tired them, when it is what ``found`` names.
        event: FixedEvent | None = None
        for j in [i for i in idx if wants_rested_legs(opts[i].session, several)]:
            sj = opts[j].session
            for d in (day, day - 1) if tired_target(sj) else ():
                if (sets := self.req.leg_sets.get(d)) and sj.id not in done:
                    when = f"earlier on {name}, before" if d == day else f"on {DAY_FULL[d]}, the day before"
                    found = found or ((sj.id,), f"{sets:g} leg sets done {when} {label(j)}")
            for i in lifts_before:
                if tires_for(opts[i].session, sj) and not {sj.id, opts[i].session.id} <= done:
                    found = found or (
                        (opts[i].session.id, sj.id),
                        f"{label(i)} on {DAY_FULL[day - 1]}, the day before {label(j)}",
                    )
            for i in lifts:
                if not tires_for(opts[i].session, sj) or opts[i].session.id == sj.id:
                    continue
                if {sj.id, opts[i].session.id} <= done or not (opts[i].minutes and opts[j].minutes):
                    continue
                if chosen[i] < chosen[j]:
                    found = found or ((opts[i].session.id, sj.id), f"{label(i)} earlier on {name}, before {label(j)}")
            if not sj.long or sj.id in done:
                continue
            if loads_before:
                f = loads_before[0]
                event = f if found is None else event
                found = found or (
                    (sj.id,),
                    f"{f.label} on {DAY_FULL[day - 1]} loads the legs, the day before {label(j)}",
                )
            elif day == 0 and self.before.leg_sets:
                found = found or (
                    (sj.id,),
                    f"{self.before.leg_sets:g} leg sets done last Sunday, the day before {label(j)}",
                )
            elif day == 0 and self.before.legs:
                found = found or ((sj.id,), f"last Sunday loaded the legs, the day before {label(j)}")
            for f in loads:
                if opts[j].minutes and chosen[j] > minute_of(f.start):
                    event = f if found is None else event
                    found = found or ((sj.id,), f"{f.label} earlier on {name} loads the legs, before {label(j)}")
        for f in (f for f in self.fixed_by_day[day] if f.long):
            for i in lifts_before:
                if leg_lift(opts[i].session) and opts[i].session.id not in done:
                    found = found or (
                        (opts[i].session.id,),
                        f"{label(i)} on {DAY_FULL[day - 1]}, the day before {f.label}, the long session",
                    )
            for i in lifts:
                if (
                    leg_lift(opts[i].session)
                    and opts[i].session.id not in done
                    and opts[i].minutes
                    and chosen[i] < minute_of(f.start)
                ):
                    found = found or (
                        (opts[i].session.id,),
                        f"{label(i)} earlier on {name}, before {f.label}, the long session",
                    )
        if found is not None:
            v.terms.append(Term("tired_legs", self.p.tired_legs, found[0], found[1], day, event))

    def _week(self, v: Verdict, chosen, by_day, on, names, label, days) -> None:
        opts = self.options
        # The long run is the week's longest run.
        runs = [i for i in chosen if opts[i].session.sport is Sport.RUN]
        for li in runs:
            if not opts[li].session.long:
                continue
            length = option_rules._placed_minutes(opts[li])
            for i in runs:
                if i == li or (opts[i].session.id in self.fixed_place and opts[li].session.id in self.fixed_place):
                    continue
                if option_rules._placed_minutes(opts[i]) > length:
                    v.breaches.append(
                        Breach(
                            "long_run_longest",
                            f"{label(i)} ({option_rules._placed_minutes(opts[i])} min) would be longer than {label(li)}"
                            f" ({length} min)",
                            names((i, li)),
                        )
                    )
        # The most commute days.
        if self.commute is not None:
            legs = [i for i in chosen if opts[i].legs]
            most = max(self.commute.max_days, self.locked_legs)
            if len(legs) > most:
                v.breaches.append(
                    Breach(
                        "commute_days",
                        f"{len(legs)} commute days, the most is {most}: {', '.join(label(i) for i in legs)}",
                        names(legs),
                    )
                )
        # Legs over a session take their extra from another easy session of the sport, nothing beyond it; what no
        # session gives grows the week's easy minutes, at the cost of a move.
        for sport in sorted(self.over_sports, key=lambda sp: sp.value):
            extra = sum(opts[i].over for i in chosen if opts[i].over and opts[i].session.sport is sport)
            given = sum(opts[i].trim for i in chosen if opts[i].trim and opts[i].session.sport is sport)
            who = names([i for i in chosen if opts[i].session.sport is sport and (opts[i].over or opts[i].trim)])
            word = SPORT_WORDS[sport]
            if given > extra:
                v.breaches.append(
                    Breach(
                        "commute_extra",
                        f"other {word}s would give {given} min to commute legs that run only {extra} min over",
                        who,
                    )
                )
            elif extra > given:
                v.terms.append(
                    Term(
                        "moved",
                        self.p.moved,
                        who,
                        f"the commute legs run {extra} min over and other {word}s give {given}: the week's easy"
                        f" {trade_offs.SPORT_NOUNS.get(sport.value, word)} grows",
                    )
                )


def _hard_effort(session: Session) -> bool:
    """`week_rules.hard_effort`: a hard swim, ride or run, or the race rehearsal."""
    return (session.endurance and session.hard) or session.rehearsal


# Building the explanation.


def labels(sessions: list[Session]) -> dict[str, str]:
    """Each session's name, numbered when the week has more than one of that name: "Easy run (1)", "Easy run (2)"."""
    count: dict[str, int] = defaultdict(int)
    for s in sessions:
        count[s.name] += 1
    seen: dict[str, int] = defaultdict(int)
    out = {}
    for s in sessions:
        seen[s.name] += 1
        out[s.id] = f"{s.name} ({seen[s.name]})" if count[s.name] > 1 else s.name
    return out


def _where_words(settings: Settings, o: _Option, start: int | None = None) -> str:
    """ "outdoors", "indoors at home", "at the gym", "on the commute, to work and home", with its length."""
    bits = []
    s = o.session
    if o.legs:
        legs = " and ".join(DIRECTION_LABELS[leg.direction].lower() for leg in o.legs)
        bits.append(f"on the commute ({legs})" + (f", {o.minutes} min in the window" if o.minutes else ""))
    if o.minutes:
        if s.sport in (Sport.SWIM, Sport.STRENGTH):
            if o.place is not None and o.place is not Facility.OPEN_WATER:
                bits.append(f"at the {FACILITY_LABELS[o.place].lower()}")
            elif s.sport is Sport.STRENGTH:
                bits.append("at home" if not settings.has_gym or s.swapped_from else "at the gym")
            else:
                bits.append("at the pool" if o.indoor else "in open water")
        elif o.indoor:
            place = o.place
            if place is None and start is not None and s.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
                place = venues._indoor_facility(settings, s.sport, o.day, start, start + o.minutes)
            bits.append(f"indoors at the {FACILITY_LABELS[place].lower()}" if place else "indoors")
        else:
            bits.append("outdoors")
    if o.shortened:
        bits.append(f"shortened to {o.minutes} min")
    if o.trim:
        bits.append(f"{o.trim} min shorter for a commute leg")
    if s.switched_from:
        bits.append(f"as {s.name.lower()}")
    if s.swapped_from:
        bits.append(f"as {s.name.lower()} (day away)")
    return ", ".join(bits)


def _key(o: _Option) -> tuple:
    """Options that read the same in the view: same day, window, way, length and version."""
    return (o.day, o.window, o.indoor, o.place, o.legs, o.shortened, o.trim, o.session.name)


def _candidates(ev: _Evaluator, base: dict[int, int], o: _Option, without: int | None) -> list[int]:
    """The starts worth trying for option ``o`` in the week ``base`` (without option ``without``): the first and last
    start of each stretch clear of everything else that day, or the first start when none is clear."""
    if len(o.starts) <= 2 or not o.minutes:
        return list(o.starts)
    settings, gap = ev.settings, ev.gap
    taken = [_Span(a, b) for a, b in ev.taken[o.day]]
    for i, st in base.items():
        q = ev.options[i]
        if i == without or q.day != o.day:
            continue
        for leg in q.legs:
            taken.append(_Span(minute_of(leg.start), minute_of(leg.start) + leg.minutes + gap))
        if q.minutes:
            taken += _spans(settings, q, st, gap)
    for leg in o.legs:
        taken.append(_Span(minute_of(leg.start), minute_of(leg.start) + leg.minutes + gap))
    out: list[int] = []
    run: list[int] = []
    for st in o.starts:
        clear = not any(a.clashes(b) for a in _spans(settings, o, st, gap) for b in taken)
        if clear and run and st - run[-1] == option_rules.GRID:
            run.append(st)
            continue
        if run:
            out += [run[0], run[-1]] if len(run) > 1 else run
        run = [st] if clear else []
    if run:
        out += [run[0], run[-1]] if len(run) > 1 else run
    return out or [o.starts[0]]


def _diff(base: Verdict, alt: Verdict) -> list[Change]:
    """The soft-rule costs that change from ``base`` to ``alt``, by rule."""
    totals: dict[str, int] = defaultdict(int)
    why: dict[str, str] = {}
    for t in base.terms:
        totals[t.rule] -= t.cost
    for t in alt.terms:
        totals[t.rule] += t.cost
        why.setdefault(t.rule, t.words)
    return [Change(r, c, why.get(r, "")) for r, c in sorted(totals.items(), key=lambda rc: -abs(rc[1])) if c]


def _when(day: int, start: int | None, window: str) -> str:
    at = f" {format_clock(clock(start))}" if start is not None else ""
    return f"{DAY_NAMES[day]}{at}" + (f", {window.lower()}" if window and window != COMMUTE else "")


def _no_option(settings: Settings, req: ScheduleRequest, s: Session, day: int, window) -> tuple[str, str]:
    """Why a session has no way into a day's window at all (no option was made), as (rule, words)."""
    name = DAY_FULL[day]
    if day < req.first_open_day:
        return "past", f"{name} is over"
    if closes := race_closes(req.fixed, day):
        return "race_day", f"{name} is {closes}"
    if over := week_rules.plan_over(s, day):
        return "plan_over", f"{name} is after the plan's last day: {over}"
    if day in req.easy_days and s.endurance and s.hard:
        return "readiness", f"{name} takes no hard session: readiness is low"
    if reason := week_rules.break_refusal(req.off, req.gentle, s, day):
        return "training_break", reason
    if reason := tune_ups.refusal(req.light, s, day):
        return "race_on_the_way", reason
    if day in req.recover_days and option_rules._retried_hard(req, s):
        return "recovery", f"{name} is a recovery day after red readiness"
    if day in req.red_days and option_rules._new_on(req, s, day):
        return "red_day", f"{name} has red readiness: nothing new goes there"
    if window is None:
        return "no_window", f"{name} has no training window this week"
    if reason := closed(settings, s, day, window, req.away):
        return "closed", reason
    if day == req.first_open_day and req.opens and minute_of(window.end) <= req.opens:
        return "past", f"the {window.name.lower()} window on {name} is already over"
    trip = settings.travel_to(_own_place(settings, req, s, day))
    extra = f", with the trips there and back ({trip} min each way)" if trip else ""
    return "no_room", f"the {window.name.lower()} window ({window}) has no start for {s.minutes} min{extra}"


def _own_place(settings: Settings, req: ScheduleRequest, s: Session, day: int) -> Facility | None:
    """The place a session always goes to, for the trips around it: the pool for a swim, the gym for gym strength.
    None for a run, ride or brick (outdoors or at home is possible), body-weight strength and a day away."""
    if day in req.away:
        return None
    if s.sport is Sport.SWIM:
        return Facility.OPEN_WATER if s.open_water else Facility.POOL
    if s.sport is Sport.STRENGTH and settings.has_gym and not (s.swapped_from or s.name == BODY_WEIGHT):
        return Facility.GYM
    return None


def _keep_words(pin) -> str:
    """ "you kept it on Thursday 18:00", "you kept it on the commute on Tuesday"."""
    if pin.legs and not pin.minutes:
        return f"you kept it on the commute on {DAY_FULL[pin.day]}"
    return f"you kept it on {DAY_FULL[pin.day]} {format_clock(pin.start)}"


@dataclass(frozen=True)
class Change:
    """A soft rule whose cost changes with an alternative: its name, the change, and why (in words)."""

    rule: str
    cost: int
    why: str = ""

    @property
    def words(self) -> str:
        return rule_words(self.rule)


@dataclass(frozen=True)
class Alternative:
    """One other way a session could have gone, priced against the final week with everything else held still.

    ``option`` is its index in the solve's options (None: no option was made for that day and window, and ``rules``
    says why). ``delta`` is the change in the week's total cost when allowed; ``rules`` the hard rules it breaks.

    For a session the athlete kept somewhere (``kept``), every other place is off by their keep (the first of
    ``rules``), and ``delta`` (with ``changes`` and the rest of ``rules``) prices it as if the keep were lifted: what
    the keep costs or saves."""

    session_id: str
    day: int
    window: str
    option: int | None
    start: int | None
    where: str
    allowed: bool
    delta: int | None
    changes: tuple[Change, ...] = ()
    rules: tuple[Breach, ...] = ()
    kept: bool = False

    def as_dict(self) -> dict:
        return {
            "day": self.day,
            "start": format_clock(clock(self.start)) if self.start is not None else None,
            "window": self.window,
            "where": self.where,
            "allowed": self.allowed,
            "delta": self.delta,
            "changes": [{"rule": c.rule, "cost": c.cost, "words": c.words, "why": c.why} for c in self.changes],
            "rules": [{"rule": b.rule, "words": b.words} for b in self.rules],
            "kept": self.kept,
        }


class Explainer:
    """Why a solved week is as it is, for any use (the Planner details view, a decision offered to the athlete):
    each session's cost terms, its alternatives with their cost differences or the hard rules that forbid them, and
    what dropping it would cost. Built from the solve's own options (`options._options`) and the chosen ones
    (option index → start). Pure: no solve per alternative."""

    def __init__(self, settings: Settings, req: ScheduleRequest, options: list[_Option], chosen: dict[int, int]):
        self.settings = settings
        self.req = req
        # A copy: the places a keep holds a session off are added to it (`alternatives`).
        self.options = options = list(options)
        self.chosen = dict(chosen)
        self.evaluator = _Evaluator(settings, req, options)
        self.base = self.evaluator.evaluate(self.chosen)
        self.by_session: dict[str, list[int]] = defaultdict(list)
        for i, o in enumerate(options):
            self.by_session[o.session.id].append(i)
        self.at = {options[i].session.id: i for i in self.chosen}
        self._cache: dict[frozenset, Verdict] = {}
        self._prices: dict[tuple[str, int | None], tuple[Verdict, Verdict, int | None]] = {}
        self._alternatives: dict[str, list[Alternative]] = {}
        self._unkept_cache: dict[str, list[int]] = {}

    @classmethod
    def for_schedule(cls, settings: Settings, req: ScheduleRequest, schedule: Schedule) -> Explainer:
        """The explainer of a week solved from ``req`` (the options are made again and each placement matched to its
        own): for a caller that kept the schedule but not the solve."""
        # The solve's own options when the schedule came from a solve of this very request (`Schedule.solved`).
        solved = getattr(schedule, "solved", None)
        options = solved[1] if solved is not None and solved[0] is req else option_rules._options(settings, req)
        chosen: dict[int, int] = {}
        for p in schedule.placements:
            st = minute_of(p.start)
            for i, o in enumerate(options):
                if (
                    o.session.id == p.session.id
                    and o.session.name == p.session.name
                    and (o.day, o.window, o.indoor, o.legs, o.minutes) == (p.day, p.window, p.indoor, p.legs, p.minutes)
                    and (st in o.starts or not o.minutes)
                ):
                    chosen[i] = st
                    break
        return cls(settings, req, options, chosen)

    @property
    def cost(self) -> int:
        """The week's total cost, as the solver counts it."""
        return self.base.cost

    def terms(self, session_id: str) -> list[Term]:
        """The soft-rule costs the final week carries that concern a session."""
        return [t for t in self.base.terms if session_id in t.sessions]

    def _base_on(self, days: frozenset) -> Verdict:
        if days not in self._cache:
            self._cache[days] = self.evaluator.evaluate(self.chosen, set(days))
        return self._cache[days]

    def price(self, session_id: str, option: int | None) -> tuple[Verdict, Verdict, int | None]:
        """The session moved to ``option`` (None: dropped), everything else held: the verdicts on the days it touches
        before and after, and the best start."""
        key = (session_id, option)
        if key not in self._prices:
            self._prices[key] = self._price(session_id, option)
        return self._prices[key]

    def _price(self, session_id: str, option: int | None) -> tuple[Verdict, Verdict, int | None]:
        i0 = self.at.get(session_id)
        week = {k: v for k, v in self.chosen.items() if k != i0}
        touched = {self.options[i].day for i in (i0, option) if i is not None}
        days = frozenset(touched or {0})
        before = self._base_on(days)
        if option is None:
            return before, self.evaluator.evaluate(week, set(days)), None
        best: tuple[Verdict, int] | None = None
        for st in _candidates(self.evaluator, self.chosen, self.options[option], i0):
            week[option] = st
            v = self.evaluator.evaluate(week, set(days))
            if best is None or (len(v.breaches), v.cost) < (len(best[0].breaches), best[0].cost):
                best = (v, st)
        assert best is not None
        return before, best[0], best[1]

    def drop_delta(self, session_id: str) -> int:
        """What dropping a placed session would change in the week's cost (its priority less what it costs where
        it is); 0 for a session already dropped."""
        if session_id not in self.at:
            return 0
        before, after, _ = self.price(session_id, None)
        return after.cost - before.cost

    def alternatives(self, session_id: str) -> list[Alternative]:
        """Every other day, window and way a session could take, best first: each priced (allowed, with the change in
        cost) or forbidden (with the hard rules). Options that read the same keep the best of them. Days and windows
        with no option at all come last, with why. Empty for a session done or under way."""
        if session_id not in self._alternatives:
            self._alternatives[session_id] = self._alternatives_of(session_id)
        return self._alternatives[session_id]

    def _alternatives_of(self, session_id: str) -> list[Alternative]:
        req = self.req
        session = next((s for s in req.sessions if s.id == session_id), None)
        if session is None or session_id in req.locked:
            return []
        i0 = self.at.get(session_id)
        rows: dict[tuple, Alternative] = {}
        unkept = self._unkept(session)
        for j in unkept:
            o = self.options[j]
            here = self.options[i0] if i0 is not None else None
            if here is not None and _key(o) == _key(here) and self.chosen[i0] in o.starts:
                continue  # where it is kept
            before, after, st = self.price(session_id, j)
            ok = not after.breaches
            delta = after.cost - before.cost
            k = _key(o)
            row = rows.get(k)
            if row is not None and (row.delta is not None, -(row.delta or 0)) >= (ok, -delta if ok else 0):
                continue
            keep = Breach("kept", _keep_words(req.kept[session_id]), (session_id,))
            rows[k] = Alternative(
                session_id,
                o.day,
                o.window,
                j,
                st,
                _where_words(self.settings, o, st),
                False,
                delta if ok else None,
                tuple(_diff(before, after)) if ok else (),
                (keep, *_distinct(after.breaches)),
                kept=True,
            )
        for j in self.by_session.get(session_id, []):
            if j == i0 or unkept:
                continue
            before, after, st = self.price(session_id, j)
            o = self.options[j]
            ok = not after.breaches
            delta = after.cost - before.cost
            k = _key(o)
            row = rows.get(k)
            if row is not None and (row.allowed, -(row.delta or 0)) >= (ok, -delta if ok else 0):
                continue
            rows[k] = Alternative(
                session_id,
                o.day,
                o.window,
                j,
                st,
                _where_words(self.settings, o, st),
                ok,
                delta if ok else None,
                tuple(_diff(before, after)) if ok else (),
                tuple(_distinct(after.breaches)),
            )
        windows = req.windows or self.settings.routine.week()
        seen = {(self.options[j].day, self.options[j].window) for j in [*self.by_session.get(session_id, []), *unkept]}
        for day in range(7):
            for w in (windows[day] if day < len(windows) else []) or [None]:
                if (day, w.name if w else "") in seen:
                    continue
                rule, words = _no_option(self.settings, req, session, day, w)
                rows[(day, w.name if w else "", "none")] = Alternative(
                    session_id, day, w.name if w else "", None, None, "", False, None, (), (Breach(rule, words),)
                )
        return sorted(
            rows.values(),
            key=lambda r: (
                not r.allowed,
                r.delta is None,
                r.delta if r.delta is not None else 0,
                r.option is None,
                r.day,
                r.start or 0,
            ),
        )

    def _unkept(self, session: Session) -> list[int]:
        """For a session a keep holds at one place, its options as if the keep were lifted (added to `options`, by
        index); empty for any other session, or one whose keep the solve couldn't hold (it was placed as usual)."""
        pin = self.req.kept.get(session.id)
        if pin is None or session.id in self.req.locked:
            return []
        own = self.by_session.get(session.id, [])
        if any((self.options[j].day, self.options[j].window) != pin.place for j in own):
            return []
        if session.id not in self._unkept_cache:
            free = replace(self.req, kept={k: v for k, v in self.req.kept.items() if k != session.id})
            extra = [o for o in option_rules._options(self.settings, free) if o.session.id == session.id]
            first = len(self.options)
            self.options.extend(extra)
            self._unkept_cache[session.id] = list(range(first, len(self.options)))
        return self._unkept_cache[session.id]


def build(
    settings: Settings,
    req: ScheduleRequest,
    options: list[_Option],
    chosen: dict[int, int],
    schedule: Schedule,
    solved: Solved,
) -> dict:
    """The planner details of a solved week, as JSON-ready data (stored with the week, `Store.save_schedule`)."""
    began = perf_counter()
    ex = Explainer(settings, req, options, chosen)
    base = ex.base
    sessions_out = []
    for s in req.sessions:
        i0 = ex.at.get(s.id)
        entry: dict = {
            "id": s.id,
            "name": ex.evaluator.labels[s.id],
            "sport": s.sport.value,
            "minutes": s.minutes,
            "intensity": s.intensity.value,
            "key": s.key,
            "long": s.long,
            "priority": s.priority,
        }
        if i0 is not None:
            o = options[i0]
            st = chosen[i0]
            entry["status"] = "done" if s.id in req.locked else "placed"
            entry["day"] = o.day
            entry["start"] = format_clock(clock(st))
            entry["end"] = format_clock(clock(st + o.minutes)) if o.minutes else None
            entry["window"] = o.window
            entry["where"] = _where_words(settings, o, st)
            entry["placed_minutes"] = option_rules._placed_minutes(o)
            entry["legs"] = [
                {"leg": DIRECTION_LABELS[leg.direction], "start": format_clock(leg.start), "minutes": leg.minutes}
                for leg in o.legs
            ]
            terms = ex.terms(s.id)
            entry["terms"] = [
                {"rule": t.rule, "cost": t.cost, "words": rule_words(t.rule), "why": t.words} for t in terms
            ]
            entry["cost"] = sum(t.cost for t in terms)
        else:
            entry["status"] = "dropped"
            entry["cost"] = option_rules.drop_cost(req, s)
            entry["terms"] = [{"rule": "drop", "cost": entry["cost"], "words": rule_words("drop"), "why": ""}]
            if s.id in schedule.blocked_by and (f := dropped.blocking_event(schedule, s.id)) is not None:
                entry["blocked_by"] = trade_offs.blocked_words(f)
            if reason := getattr(schedule, "drop_reasons", {}).get(s.id):
                entry["blocked_by"] = reason
            if s.id in schedule.test_drops:
                entry["blocked_by"] = f"a test on {DAY_FULL[schedule.test_drops[s.id]]} needs the muscles it loads"
        if s.id in schedule.not_kept:
            entry["not_kept"] = schedule.not_kept[s.id]
        if s.id in req.locked:
            entry["fixed_reason"] = HARD_WORDS["done"]
        elif s.id in req.kept:
            entry["fixed_reason"] = "you kept it where it was (Undo of a change the app made): it goes only there"
            entry["kept"] = True
        if i0 is not None and s.id not in req.locked:
            entry["drop_delta"] = ex.drop_delta(s.id)
        rows = _merged([a.as_dict() for a in ex.alternatives(s.id)])
        entry["alternatives"] = rows
        # The hard rules that ruled out places, most first.
        counts: dict[str, int] = defaultdict(int)
        for r in rows:
            for rule in dict.fromkeys(x["rule"] for x in r["rules"]):
                counts[rule] += 1
        entry["shaped_by"] = [
            {"rule": r, "words": rule_words(r), "count": c} for r, c in sorted(counts.items(), key=lambda rc: -rc[1])
        ]
        entry["summary"] = _summary(entry)
        sessions_out.append(entry)

    out = {
        "version": VERSION,
        "week_start": req.week_start.isoformat(),
        "estimate": ESTIMATE,
        "solver": {
            "status": status_words(solved.status, solved.limit),
            "at_limit": solved.status == AT_LIMIT,
            "objective": solved.objective,
            "evaluated": base.cost,
            "seconds": round(solved.seconds, 3),
            "solver_seconds": round(solved.solver_seconds, 3),
            "options": len(options),
        },
        "totals": _totals(base),
        "sessions": sessions_out,
        "commute": _commute(settings, req, options, chosen, schedule, sessions_out),
        "inputs": _inputs(settings, req, schedule),
        "weights": weights(settings, req.move_cost),
        "tradeoffs": list(schedule.tradeoffs),
    }
    out["solver"]["explain_seconds"] = round(perf_counter() - began, 3)
    return out


def _merged(rows: list[dict]) -> list[dict]:
    """Forbidden alternatives that differ only in the way (indoors or out, shortened...) and break the same rules on
    the same day and window, as one row: "outdoors; indoors"."""
    out: list[dict] = []
    same: dict[tuple, dict] = {}
    for r in rows:
        if r["allowed"] or r.get("kept"):
            out.append(r)
            continue
        k = (r["day"], r["window"], tuple(x["words"] for x in r["rules"]))
        if k in same:
            if r["where"] and r["where"] not in same[k]["where"]:
                same[k]["where"] += f"; {r['where']}"
            continue
        same[k] = dict(r)
        out.append(same[k])
    return out


def _distinct(breaches: list[Breach]) -> list[Breach]:
    seen = set()
    out = []
    for b in breaches:
        if (b.rule, b.words) not in seen:
            seen.add((b.rule, b.words))
            out.append(b)
    return out


def _totals(v: Verdict) -> list[dict]:
    totals: dict[str, int] = defaultdict(int)
    for t in v.terms:
        totals[t.rule] += t.cost
    return [
        {"rule": r, "cost": c, "words": rule_words(r)} for r, c in sorted(totals.items(), key=lambda rc: -rc[1]) if c
    ]


def _summary(entry: dict) -> str:
    """One sentence on a session: where it went and why there."""
    name = entry["name"]
    if entry["status"] == "dropped":
        best = next((r for r in entry["alternatives"] if r["allowed"]), None)
        why = entry.get("blocked_by")
        if why:
            return f"{name} was dropped: {why}."
        if best is None:
            return f"{name} was dropped: no place in the week was allowed."
        cheaper = entry["cost"] - (best["delta"] or 0)
        return (
            f"{name} was dropped: its best place, {_when(best['day'], None, best['window'])}, would cost"
            f" {best['delta']:+d} against dropping it, which costs {entry['cost']}."
            if cheaper <= 0
            else f"{name} was dropped."
        )
    when = f"{DAY_FULL[entry['day']]} {entry['start']}" if entry.get("start") else DAY_FULL[entry["day"]]
    head = f"{name}: {when}, {entry['where']}" if entry.get("where") else f"{name}: {when}"
    if entry["status"] == "done":
        return f"{head}. Done or under way, so it stays."
    if entry.get("kept"):
        free = [r for r in entry["alternatives"] if r.get("kept") and r["delta"] is not None]
        if not free:
            return f"{head}. Where you kept it."
        best = free[0]
        other = _when(best["day"], minute_of(_t(best["start"])) if best["start"] else None, best["window"])
        return f"{head}. Where you kept it. Without your keep, the best other place, {other}, costs {best['delta']:+d}."
    allowed = [r for r in entry["alternatives"] if r["allowed"]]
    if not allowed:
        return f"{head}. The only place the hard rules allow."
    best = allowed[0]
    other = _when(best["day"], minute_of(_t(best["start"])) if best["start"] else None, best["window"])
    if best["where"]:
        other += f", {best['where']}"
    if best["delta"] > 0:
        return f"{head}. The next best, {other}, costs {best['delta']:+d} more."
    if best["delta"] == 0:
        return f"{head}. {other} costs the same: a tie."
    return f"{head}. {other} would cost {best['delta']:+d} holding the rest still."


def _commute(
    settings: Settings,
    req: ScheduleRequest,
    options: list[_Option],
    chosen: dict[int, int],
    schedule: Schedule,
    sessions: list[dict],
) -> dict:
    """Every commute day and leg: used by which session, or every reason it wasn't."""
    commute = req.the_commute(settings)
    if commute is None:
        return {"set": False, "days": []}
    names = labels(req.sessions)
    used: dict[tuple[int, str], str] = {}
    for i in chosen:
        o = options[i]
        for leg in o.legs:
            used[(o.day, leg.direction.value)] = names[o.session.id]
    eligible = [s for s in req.sessions if commute_eligible(s) and commute.minutes(s.sport.value) is not None]
    not_eligible = [
        s for s in req.sessions if s.sport in (Sport.RUN, Sport.BIKE) and commute.minutes(s.sport.value) is not None
    ]
    busy = busy_spans(req.fixed, 0, req.before)
    by_id = {e["id"]: e for e in sessions}
    days_used = len({options[i].day for i in chosen if options[i].legs})
    directions = []
    for legs in commute.leg_sets():
        for d in legs:
            if d not in directions:
                directions.append(d)
    out_days = []
    for day in range(7):
        if day not in commute.days:
            continue
        rows = []
        for d in directions:
            leg_start = minute_of(commute.leaves(d))
            row: dict = {"leg": DIRECTION_LABELS[d], "start": format_clock(commute.leaves(d)), "used_by": None}
            if (day, d.value) in used:
                row["used_by"] = used[(day, d.value)]
                rows.append(row)
                continue
            reasons: list[dict] = []

            def why(rule: str, words: str, reasons: list[dict] = reasons) -> None:
                reasons.append({"rule": rule, "words": words})

            if day in req.commute_off:
                why("commute_off", "no commute this day this week (skipped, away, or its windows changed)")
            if day < req.first_open_day or (day == req.first_open_day and leg_start < req.opens):
                why("past", "already over")
            if not eligible:
                kinds = ", ".join(names[s.id] for s in not_eligible) or "none"
                why(
                    "no_easy_session",
                    f"no easy run or ride this week to do on it (runs and rides this week: {kinds}; hard, key, long"
                    " sessions and bricks never go on the commute)",
                )
            for s in eligible:
                leg = commute.minutes(s.sport.value)
                span = (leg_start, leg_start + (leg or 0))
                prefix = f"{names[s.id]}: "
                if s.id in req.window_only:
                    why("window_only", prefix + "taken off a commute you skipped, it goes in a window")
                    continue
                fits = [n for n in (1, 2) if commute_misfit(commute, s, n) is None]
                if not fits:
                    misfit = commute_misfit(commute, s, 1)
                    why("slack", prefix + f"one leg {misfit}" if misfit else prefix + "the legs don't fit its length")
                    continue
                if any(week_types._overlaps(span, b) for b in busy[day]):
                    f = next(
                        (
                            f
                            for f in req.fixed
                            if f.day == day
                            and week_types._overlaps(span, (minute_of(f.start), minute_of(f.start) + f.minutes))
                        ),
                        None,
                    )
                    why("busy", prefix + f"the leg overlaps {_event_words(f) if f else 'something else that day'}")
                    continue
                pen = option_rules.leg_penalty(req.weather, day, (week_types.Leg(d, commute.leaves(d), leg or 0),))
                if pen and not commute.bad_weather:
                    why(
                        "weather",
                        prefix + f"the forecast crosses a weather limit then (penalty {pen}),"
                        " and bad-weather commutes are off",
                    )
                    continue
                with_leg = [
                    r
                    for r in by_id.get(s.id, {}).get("alternatives", [])
                    if r["day"] == day
                    and r["window"] == COMMUTE
                    or (r["day"] == day and "commute" in r["where"] and DIRECTION_LABELS[d].lower() in r["where"])
                ]
                if not with_leg:
                    why(
                        "no_option",
                        prefix + "no way onto this leg (its other legs or the day's windows don't fit the rest)",
                    )
                    continue
                best = min(with_leg, key=lambda r: (not r["allowed"], r["delta"] if r["allowed"] else 0))
                if best["allowed"]:
                    changes = ", ".join(f"{c['words']} {c['cost']:+d}" for c in best["changes"]) or "no change"
                    tags = ", ".join(c["rule"] for c in best["changes"]) or "cost"
                    why(tags, prefix + f"allowed, but {best['delta']:+d} against the week as planned ({changes})")
                else:
                    tags = ", ".join(dict.fromkeys(r["rule"] for r in best["rules"]))
                    why(tags, prefix + "; ".join(r["words"] for r in best["rules"]))
            if days_used >= commute.max_days and not any(r["rule"] == "commute_off" for r in reasons):
                why("commute_days", f"The week already has {days_used} commute days, the most ({commute.max_days})")
            row["reasons"] = reasons
            rows.append(row)
        out_days.append({"day": day, "legs": rows})
    return {
        "set": True,
        "route": commute.route,
        "run": commute.run_minutes if commute.run else None,
        "bike": commute.bike_minutes if commute.bike else None,
        "max_days": commute.max_days,
        "bad_weather": commute.bad_weather,
        "min_remainder": commute.min_remainder,
        "days": out_days,
    }


def _inputs(settings: Settings, req: ScheduleRequest, schedule: Schedule) -> dict:
    """What the solve was given."""
    windows = req.windows or settings.routine.week()
    days = []
    for day in range(7):
        light = None if day in req.elsewhere else day_light(settings, req.week_start, day)
        hours = sorted({h for (d, h), v in req.weather.items() if d == day and v})
        worst = max((v for (d, h), v in req.weather.items() if d == day), default=0)
        notes = []
        if day < req.first_open_day:
            notes.append("over")
        if day in req.easy_days:
            notes.append("no hard session (low readiness)")
        if day in req.red_days:
            notes.append("red readiness")
        if day in req.off:
            notes.append(f"off ill or injured ({', '.join(sorted(req.off[day]))})")
        if day in req.gentle:
            notes.append(f"easing back in: easy only ({', '.join(sorted(req.gentle[day]))})")
        if day in req.light:
            d = req.light[day]
            notes.append(f"{d.race}, a B race" if d.when == "race" else f"lighter day {d.when} {d.race}")
        if day in req.recover_days:
            notes.append("recovery day")
        if day in req.away:
            there = ", ".join(sorted(req.away[day])) or "nothing to train with"
            notes.append(f"away from home ({there})")
        if day in req.commute_off:
            notes.append("no commute")
        if day in req.leg_sets:
            notes.append(f"{req.leg_sets[day]:g} leg sets done")
        days.append(
            {
                "day": day,
                "windows": [
                    str(w) if not w.name else f"{w.name} {w}" for w in (windows[day] if day < len(windows) else [])
                ],
                "events": [
                    {
                        "label": f.label or ("race" if f.kind is FixedKind.RACE else "blocked time"),
                        "kind": f.kind.value,
                        "times": f"{format_clock(f.start)}–{format_clock(f.real_end)}",
                        "flags": ", ".join(
                            x
                            for x, on in (
                                ("hard", f.hard),
                                ("loads the legs", f.legs),
                                (f"counts as {COUNTS_AS.get(f.sport or '', '')}", bool(f.sport)),
                                ("the long session", f.long),
                                (f"a {f.race} race", bool(f.race)),
                            )
                            if on
                        ),
                    }
                    for f in sorted(req.fixed, key=lambda f: minute_of(f.start))
                    if f.day == day
                ],
                "daylight": f"{format_clock(clock(light[0]))}–{format_clock(clock(light[1]))}" if light else None,
                "weather_hours": [f"{h:02d}:00" for h in hours],
                "weather_worst": worst,
                "notes": notes,
            }
        )
    facilities = []
    for place, hours in settings.facilities.items():
        wd = format_ranges(hours.weekdays) if hours.weekdays else "closed"
        we = format_ranges(hours.weekends) if hours.weekends else "closed"
        own = "; ".join(f"{DAY_NAMES[d]} {format_ranges(r) if r else 'closed'}" for d, r in hours.days.items())
        facilities.append(
            {
                "place": FACILITY_LABELS[place],
                "hours": f"weekdays {wd}, weekends {we}" + (f"; {own}" if own else "") if hours.used else "not used",
                "travel": settings.travel_to(place),
            }
        )
    home = settings.home_hours
    names = labels(req.sessions)
    sessions = [
        {
            "name": names[s.id],
            "sport": s.sport.value,
            "minutes": s.minutes,
            "intensity": s.intensity.value,
            "flags": ", ".join(
                x
                for x, on in (
                    ("key", s.key),
                    ("long", s.long),
                    ("test", s.test),
                    ("commute", s.commute),
                    ("rehearsal", s.rehearsal),
                    ("legs", s.legs),
                )
                if on
            ),
            "priority": s.priority,
        }
        for s in req.sessions
    ]
    first, last = settings.outdoor_ride_months
    before = req.before
    return {
        "planned_minutes": sum(s.minutes for s in req.sessions if s.endurance),
        "sessions": sessions,
        "days": days,
        "facilities": facilities,
        "equipment": {
            "home trainer": settings.home_trainer,
            "home treadmill": settings.home_treadmill,
            "gym bikes": settings.gym_bikes,
            "gym treadmills": settings.gym_treadmills,
        },
        "home_hours": (
            f"weekdays {format_ranges(home.weekdays) if home.weekdays else 'any time'},"
            f" weekends {format_ranges(home.weekends) if home.weekends else 'any time'}"
        ),
        "settings": {
            "easy runs after dark": settings.easy_runs_after_dark,
            "outdoor riding months": f"{month_name[first]} to {month_name[last]}",
            "most sessions in a day": settings.max_sessions_per_day,
            "changeover": f"{req.changeover} min",
            "running limited": req.runs_apart,
            "location": settings.location.name if settings.location else None,
        },
        "first_open_day": req.first_open_day,
        "opens": format_clock(clock(req.opens)) if req.opens else None,
        "last_sunday": ", ".join(
            x
            for x, on in (
                ("hard", before and before.hard),
                ("strength", before and before.strength),
                ("a hard activity", before and before.hard_activity),
                ("loaded the legs", before and before.legs and not before.leg_sets),
                (f"{before.leg_sets:g} leg sets done" if before else "", before and before.leg_sets),
                ("long", before and before.long),
            )
            if on
        )
        or "nothing that binds Monday",
        "pinned": sorted(req.pinned),
        "kept": sorted(req.kept),
        "locked": sorted(req.locked),
        "retried": sorted(req.retried),
    }


# Text export.


def _row_text(r: dict) -> str:
    when = _when(r["day"], minute_of(_t(r["start"])) if r["start"] else None, r["window"])
    where = f", {r['where']}" if r["where"] else ""
    if r.get("kept"):
        keep, *rules = r["rules"]
        head = f"{when}{where}: {keep['words']} [kept]; without your keep: "
        if r["delta"] is None:
            return head + "not allowed, " + "; ".join(f"{x['words']} [{x['rule']}]" for x in rules)
        changes = "; ".join(f"{c['words']} {c['cost']:+d}" for c in r["changes"])
        return head + f"{r['delta']:+d}" + (f" ({changes})" if changes else " (no change)")
    if r["allowed"]:
        changes = "; ".join(f"{c['words']} {c['cost']:+d}" for c in r["changes"])
        return f"{when}{where}: {r['delta']:+d}" + (f" ({changes})" if changes else " (no change)")
    rules = "; ".join(f"{x['words']} [{x['rule']}]" for x in r["rules"])
    return f"{when}{where}: not allowed, {rules}"


def _yes(v) -> str:
    return "yes" if v is True else "no" if v is False else "not set" if v is None else str(v)


def _t(text: str):
    h, m = text.split(":")
    return time(int(h), int(m))


def text(details: dict, title: str = "") -> str:
    """The whole explanation as plain text, for pasting into an issue."""
    lines: list[str] = []
    add = lines.append
    add(f"# Planner details{': ' + title if title else ''} (week of {details['week_start']})")
    s = details["solver"]
    add("")
    add(
        f"Solver: {s['status'].lower()}, total cost {s['objective']} (re-counted {s['evaluated']}), {s['options']}"
        f" options, solved in {s['seconds']:.2f} s (CP-SAT {s['solver_seconds']:.2f} s), explained in"
        f" {s.get('explain_seconds', 0):.2f} s."
    )
    add(details["estimate"])
    if details.get("totals"):
        add("")
        add("## Where the cost comes from")
        for t in details["totals"]:
            add(f"- {t['words']}: {t['cost']} [{t['rule']}]")
    for status, head in (("placed", "Placed sessions"), ("done", "Done or under way"), ("dropped", "Dropped sessions")):
        entries = [e for e in details["sessions"] if e["status"] == status]
        if not entries:
            continue
        add("")
        add(f"## {head}")
        for e in entries:
            add("")
            add(f"### {e['name']}")
            add(e["summary"])
            if e.get("legs"):
                add("Legs: " + ", ".join(f"{leg['leg']} {leg['start']} ({leg['minutes']} min)" for leg in e["legs"]))
            if e.get("not_kept"):
                add(f"Not kept where you put it: {e['not_kept']}.")
            if e.get("fixed_reason"):
                add(f"Fixed: {e['fixed_reason']}.")
            if e.get("terms"):
                add(
                    f"Costs ({e['cost']}): "
                    + "; ".join(f"{t['words']} {t['cost']:+d} [{t['rule']}]" for t in e["terms"])
                )
            if e.get("drop_delta") is not None:
                add(f"Dropping it instead: {e['drop_delta']:+d}.")
            if e.get("shaped_by"):
                add(
                    "Hard rules that ruled out places: "
                    + "; ".join(f"{r['words']} ×{r['count']} [{r['rule']}]" for r in e["shaped_by"])
                )
            if e.get("alternatives"):
                add("Alternatives:")
                for r in e["alternatives"]:
                    add(f"- {_row_text(r)}")
    c = details["commute"]
    add("")
    add("## Commute")
    if not c["set"]:
        add("No commute set.")
    else:
        sports = ", ".join(
            x for x in (f"run {c['run']} min" if c["run"] else "", f"ride {c['bike']} min" if c["bike"] else "") if x
        )
        add(f"{c['route']}: {sports} a leg, at most {c['max_days']} days a week.")
        for d in c["days"]:
            for leg in d["legs"]:
                head = f"- {DAY_NAMES[d['day']]} {leg['leg'].lower()} {leg['start']}: "
                if leg["used_by"]:
                    add(head + f"used by {leg['used_by']}")
                else:
                    add(head + "not used. " + " ".join(f"{r['words']} [{r['rule']}]." for r in leg.get("reasons", [])))
    i = details["inputs"]
    add("")
    add("## Inputs")
    if details.get("week"):
        w = details["week"]
        add(f"Week {w['number']}, {w['phase']}: {w['hours']} h target. {w['how']}")
    add(f"Sessions ({i['planned_minutes']} min of swim, bike and run):")
    for s in i["sessions"]:
        if s.get("skipped"):
            add(f"- {s['name']}: skipped by you")
            continue
        flags = f", {s['flags']}" if s["flags"] else ""
        add(f"- {s['name']}: {s['sport']}, {s['minutes']} min, {s['intensity']}{flags}, priority {s['priority']}")
    add("Days:")
    for d in i["days"]:
        bits = [f"windows {', '.join(d['windows']) or 'none'}"]
        if d["events"]:
            bits.append(
                "; ".join(
                    f"{e['label']} {e['times']}" + (f" ({e['flags']})" if e["flags"] else "") for e in d["events"]
                )
            )
        if d["daylight"]:
            bits.append(f"daylight {d['daylight']}")
        if d["weather_hours"]:
            bits.append(f"bad weather at {', '.join(d['weather_hours'])} (worst {d['weather_worst']})")
        bits += d["notes"]
        add(f"- {DAY_NAMES[d['day']]}: " + "; ".join(bits))
    add(
        "Facilities: "
        + "; ".join(
            f"{f['place']} {f['hours']}" + (f", {f['travel']} min away" if f["travel"] else "") for f in i["facilities"]
        )
    )
    add("Equipment: " + ", ".join(f"{k} {'yes' if v else 'no'}" for k, v in i["equipment"].items()))
    add(f"Home training hours: {i['home_hours']}")
    add("Settings: " + ", ".join(f"{k} {_yes(v)}" for k, v in i["settings"].items()))
    add(f"Last Sunday: {i['last_sunday']}")
    add("")
    add("## Soft-rule weights")
    for w in details["weights"]:
        add(f"- {w['words']}: {w['value']} [{w['name']}]")
    return "\n".join(lines) + "\n"


def mark_linked(details: dict, linked: dict[str, str]) -> None:
    """The sessions the athlete linked by hand to what they did (``linked``: session id to the activities' names):
    "done, linked by you", whatever the solve that stored the details knew."""
    for e in details.get("sessions", []):
        if e["id"] in linked:
            e["linked"] = linked[e["id"]]
            e["summary"] = f"{e['summary']} Done, linked by you: {linked[e['id']]}."


def mark_skipped(details: dict, choices) -> None:
    """What the athlete skipped this week answering Your call (``choices``, `planner.Choice`), in the inputs: an other
    activity on its day and a session in the sessions, each "skipped by you", whatever the solve that stored the
    details knew (MAZ-476)."""
    inputs = details.get("inputs", {})
    days = {d["day"]: d for d in inputs.get("days", [])}
    for c in choices:
        if c.action == "skip_activity" and c.activity is not None and c.activity.weekday in days:
            days[c.activity.weekday]["notes"].append(f"{c.name} {format_clock(c.activity.start)} skipped by you")
        elif c.action == "skip":
            inputs.setdefault("sessions", []).append({"name": c.name or c.session, "skipped": True})


def week_words(settings: Settings, week, target: float, weeks: int) -> dict:
    """The week's place in the season and how its hours target was reached, for the inputs (the plan isn't stored
    with the solve: it comes from the settings, `plan.season`)."""
    how = [f"The season ramps between {settings.min_hours:g} and {settings.max_hours:g} h a week."]
    if settings.starting_hours_override is not None:
        how.append(f"It starts from your own {settings.starting_hours_override:g} h a week.")
    elif settings.starting_volume is not None:
        v = settings.starting_volume
        how.append(f"It starts from your last {v.weeks} weeks' {v.hours:g} h a week.")
    if week.recovery:
        how.append("A recovery week.")
    if week.test:
        how.append("A test week.")
    if week.race_week:
        how.append("Race week.")
    if week.after_race:
        how.append("A recovery week after the race.")
    if week.lower_why:
        how.append(f"Lower than the week before ({week.lower_from:g} h): {week.lower_why}.")
    if week.run_hours is not None:
        how.append(f"Running ramps more slowly: at most {week.run_hours:g} h.")
    if week.days < 7:
        how.append(f"The plan starts on {DAY_FULL[week.first_day]}: sized to {week.days} days.")
    if target < week.hours:
        how.append(f"Cut to {target:g} h this week by a change the app made ({week.hours:g} h planned).")
    return {
        "number": week.number,
        "of": weeks,
        "phase": week.phase.value,
        "hours": target,
        "how": " ".join(how),
    }
