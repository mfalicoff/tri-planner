"""The review of a finished week (docs/design/screens/week-review.html): hours planned and done by sport, the key
sessions, what the app changed, fitness, fatigue and form, what stood out in sleep, readiness and fuelling, and one
thing to watch next week.

`build` puts it together from `Facts`, the same figures the Week, Season and Health pages show (`web/review_view.py`
gathers them). It is worked out each time it is shown and never stored, so an activity synced late counts. It informs
only: nothing in the plan reads it. Pure.

What a week is by design (a recovery week, a short first week) is said in `week_notes`, the one place that explains why
a week holds less than others. `watch` picks the one thing for next week, the first that applies of its list; the order
and the figures are in docs/training-science.md ("The weekly review").

A key session a club ride took the place of counts too, and so does a re-plan the athlete's calendars asked for. The
laps it needs are read in the background (`workout_stats.kept_laps`, `read_laps_job`), and Today links to it from
Monday to Wednesday until it is opened (`review_view.to_read`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from ..core.settings import DAY_FULL, DAY_NAMES, AdaptationThresholds
from ..core.wording import format_clock
from ..planning.activity import counts_as_training
from ..planning.actuals import Status, WeekActuals
from ..planning.planner import ChangeKind, Rule, WeekEdits
from ..planning.sessions import Phase, Session, Sport, Week
from ..planning.week_types import FixedKind, Placement, Schedule
from ..replanning.adaptation import SKIPPED_WHY, Row, hours_rows
from ..training.load import LoadDay
from ..training.nutrition import LowIntake
from ..training.readiness import Level
from .hours_chart import WeekHours, hm, hours_row
from .load_chart import signed

# Nights short or poor, and days yellow or red, from which they stood out; one red day does alone.
BAD_NIGHTS = 2
LOW_DAYS = 3
CHANGES_SHOWN = 3
EXTRAS_SHOWN = 2
NOT_LOGGED = "Not logged"


@dataclass(frozen=True)
class OnTarget:
    """A done key session's main set against its targets, in the session page's words."""

    words: str  # "5 of 6 reps on pace"
    met: bool
    too_hard: bool = False  # most of what was off was faster, or more watts, than asked


@dataclass(frozen=True)
class DaysOff:
    """Days off ill or injured, or the return after them, in one week (`breaks.py`)."""

    ill: bool
    days: tuple[int, ...]  # the weekdays off; none in a week that only eases back in
    sports: tuple[str, ...] = ()  # "running"; none when everything was off


@dataclass(frozen=True)
class Facts:
    week: Week
    schedule: Schedule
    actuals: WeekActuals
    edits: WeekEdits
    thresholds: AdaptationThresholds
    planned: dict[str, float]  # minutes by sport, as the Season page counts them
    done: dict[str, float] | None = None  # None: nothing synced or logged yet
    on_target: dict[str, OnTarget] = field(default_factory=dict)  # by session id
    skipped: Sequence[Session] = ()  # key sessions the athlete took out of the week
    # The names of the week's key sessions, to tell when an other activity (a club ride) took the place of one.
    key_names: frozenset[str] = frozenset()
    changes: Sequence[Row] = ()  # the Week page's rows
    # Fitness, fatigue and form at the end of the Sunday before the week and of the week's last day.
    before: LoadDay | None = None
    after: LoadDay | None = None
    settled: bool = False  # enough history for form and the ramp to mean something, as `adaptation.signals` asks
    from_logs: bool = False
    load_waiting: bool = False  # recordings the background job hasn't read yet: no load until it has
    readiness: dict[date, Level] = field(default_factory=dict)
    bad_nights: Sequence[date] = ()  # the mornings after a short or poor night
    fuelling: LowIntake | None = None
    # The week after, of this season or the next. None: the plan ends here.
    next_week: Week | None = None
    next_schedule: Schedule | None = None
    next_edits: WeekEdits | None = None
    off: Sequence[DaysOff] = ()  # this week's days off ill or injured
    next_off: Sequence[DaysOff] = ()


@dataclass(frozen=True)
class KeySession:
    name: str
    when: str  # "Tue", or "" for one that never had a day
    status: str  # done, partial, missed or "" (nothing known, or not in the week)
    words: str
    session: str | None = None  # the id of a session still in the week, for its link


@dataclass(frozen=True)
class SportHours:
    sport: str
    done: str | None  # hours, as the Season page's table writes them
    planned: str


@dataclass(frozen=True)
class LoadChange:
    name: str
    before: str | None
    after: str


@dataclass(frozen=True)
class Watch:
    title: str
    text: str


@dataclass(frozen=True)
class Review:
    notes: list[str]
    known: bool  # what was done is known
    hours: list[SportHours]
    extra: str
    keys: list[KeySession]
    changes: list[Row]
    more_changes: int
    load: list[LoadChange]
    load_note: str
    stood_out: list[str]
    watch: Watch
    next_number: int | None  # the week the watch is for


def build(f: Facts) -> Review:
    keys = key_sessions(f)
    return Review(
        notes=week_notes(f),
        known=f.done is not None,
        hours=_hours(f),
        extra=_extra(f) if f.done is not None else "",
        keys=keys,
        changes=list(f.changes[:CHANGES_SHOWN]),
        more_changes=max(len(f.changes) - CHANGES_SHOWN, 0),
        load=_load(f),
        load_note=_load_note(f),
        stood_out=stood_out(f),
        watch=watch(f, keys),
        next_number=f.next_week.number if f.next_week is not None else None,
    )


# What the week was meant to be


def week_notes(f: Facts) -> list[str]:
    """Why the week holds less than others by design, so its figures don't read as a bad week."""
    w = f.week
    out = [_off_note(b) for b in f.off]
    if w.days < 7:
        out.append(f"The plan started on {DAY_FULL[w.first_day]}, so the week had {_count(w.days, 'day')}.")
    if w.race_week:
        out.append("Race week: little training, on purpose.")
        if _raced(f):
            out.append("The hours done include the race.")
    elif w.after_race:
        out.append("An easy week after the race, on purpose.")
    elif w.phase is Phase.TAPER:
        out.append("A taper week: fewer hours, on purpose, to arrive fresh.")
    elif w.recovery:
        kind = "recovery and test week" if w.test else "recovery week"
        out.append(f"A {kind}: fewer hours, on purpose. Fitness can dip a little while form rises.")
    elif w.test:
        out.append("A test week.")
    return out


def _off_note(b: DaysOff) -> str:
    was = "ill" if b.ill else "injured"
    what = _join(list(b.sports)) if b.sports else "training"
    if not b.days:
        return f"A week of easing back in after being {was}: less {what}, on purpose."
    if len(b.days) == 7:
        when = "all week"
    elif len(b.days) == 1:
        when = f"on {DAY_FULL[b.days[0]]}"
    else:
        when = f"from {DAY_FULL[b.days[0]]} to {DAY_FULL[b.days[-1]]}"
    return f"You were {was} {when}, so no {what} was planned then. None of it counts as missed."


def _raced(f: Facts) -> bool:
    return any(e.kind is FixedKind.RACE and f.actuals.event(e).done for e in f.schedule.fixed)


# Hours


def _hours(f: Facts) -> list[SportHours]:
    cells = hours_row(WeekHours(f.week, f.planned, f.done))["cells"]
    by_sport = dict(zip(("swim", "bike", "run", "weekly", "strength"), cells, strict=True))
    out = []
    for sport in ("swim", "bike", "run", "strength"):
        if round(f.planned.get(sport, 0)) or round((f.done or {}).get(sport, 0)):
            done, planned = by_sport[sport]
            out.append(SportHours(sport, done, planned))
    return out


def _extra(f: Facts) -> str:
    """The swims, rides and runs done that weren't in the plan: they are in the hours done."""
    extras = [u for u in f.actuals.unplanned if counts_as_training(u.activity)]
    if not extras:
        return ""
    named = [f"{u.activity.name or u.activity.sport.capitalize()} ({DAY_NAMES[u.day]})" for u in extras[:EXTRAS_SHOWN]]
    if len(extras) > EXTRAS_SHOWN:
        named.append(f"{len(extras) - EXTRAS_SHOWN} more")
    return f"Includes {hm(sum(u.minutes for u in extras))} that wasn't in the plan: {_join(named)}."


# Key sessions


def key_sessions(f: Facts) -> list[KeySession]:
    """Every key session of the week by day, the race among them and one an other activity took the place of, then
    those that left the week."""
    rows: list[tuple[int, KeySession]] = []
    for p in f.schedule.placements:
        if p.session.key:
            status, words = _how(f, p)
            rows.append((p.day, KeySession(p.session.name, DAY_NAMES[p.day], status, words, p.session.id)))
    for e in f.schedule.fixed:
        if e.kind is FixedKind.RACE or e.race:
            result = f.actuals.event(e)
            words = f"Done, {hm(result.minutes)}" if result.done else NOT_LOGGED
            rows.append((e.day, KeySession(e.label, DAY_NAMES[e.day], "done" if result.done else "", words)))
        elif e.kind is FixedKind.ACTIVITY and e.counts_as in f.key_names:
            result = f.actuals.event(e)
            partly = result.status is Status.PARTIAL
            words = f"{'Partly done' if partly else 'Done'}, as {e.label}" if result.done else NOT_LOGGED
            status = ("partial" if partly else "done") if result.done else ""
            rows.append((e.day, KeySession(e.counts_as, DAY_NAMES[e.day], status, words)))
    out = [row for _, row in sorted(rows, key=lambda r: r[0])]
    changes = {(c.kind, c.session): c for c in f.edits.active()}
    for s in f.schedule.dropped:
        if not s.key:
            continue
        if (c := changes.get((ChangeKind.RETRY, s.id))) is not None:
            when = DAY_NAMES[c.weekday] if c.weekday is not None else ""
            words = "Skipped" if c.reason == SKIPPED_WHY else "Missed"
            out.append(KeySession(s.name, when, "missed", words))
        elif (ChangeKind.POSTPONE, s.id) in changes:
            out.append(KeySession(s.name, "", "", "Postponed"))
        else:
            out.append(KeySession(s.name, "", "", "Didn't fit the week"))
    return out + [KeySession(s.name, "", "missed", "Skipped") for s in f.skipped]


def _how(f: Facts, p: Placement) -> tuple[str, str]:
    result = f.actuals.session(p)
    if result.status is Status.MISSED:
        return "missed", "Skipped" if result.log is not None else "Missed"
    if result.status is None:
        return "", NOT_LOGGED
    found = f.on_target.get(p.session.id)
    against = "" if found is None else ", on target" if found.met else f", {found.words}"
    if result.status is Status.PARTIAL:
        return "partial", f"Partly done, {result.minutes} of {p.total_minutes} min{against}"
    return "done", f"Done{against}"


# Fitness, fatigue and form


def _load(f: Facts) -> list[LoadChange]:
    if f.after is None:
        return []

    def row(name: str, value) -> LoadChange:
        return LoadChange(name, value(f.before) if f.before is not None else None, value(f.after))

    return [
        row("Fitness", lambda d: str(round(d.fitness))),
        row("Fatigue", lambda d: str(round(d.fatigue))),
        row("Form", lambda d: signed(d.form)),
    ]


def _load_note(f: Facts) -> str:
    if f.load_waiting:
        return "Still reading your recordings. Look again in a few minutes."
    if f.after is None:
        return ""
    out = "From the start of the week to its end." if f.before is not None else "At the end of the week."
    if f.from_logs:
        return f"{out} From the sessions you logged and the plan for the rest."
    return out if f.settled else f"{out} They count from your first synced workout, so they say little yet."


# Sleep, readiness and fuelling


def _low_readiness(f: Facts) -> tuple[list[date], list[date]]:
    """The red days and the yellow ones, when they stood out; else none."""
    red = sorted(d for d, level in f.readiness.items() if level is Level.RED)
    yellow = sorted(d for d, level in f.readiness.items() if level is Level.YELLOW)
    return (red, yellow) if red or len(yellow) >= LOW_DAYS else ([], [])


def stood_out(f: Facts) -> list[str]:
    out = []
    if len(f.bad_nights) >= BAD_NIGHTS:
        out.append(f"Sleep was short or poor on {len(f.bad_nights)} nights, before {_days(f.bad_nights)}.")
    red, yellow = _low_readiness(f)
    if red or yellow:
        said = [f"{level} on {_days(days)}" for level, days in (("red", red), ("yellow", yellow)) if days]
        out.append(f"Readiness was {' and '.join(said)}.")
    if f.fuelling is not None:
        out.append(f"You ate well under what you burned on {f.fuelling.dated()}.")
    return out


# The one thing to watch


def watch(f: Facts, keys: Sequence[KeySession]) -> Watch:
    """The first that applies, in the order of the calls below: recovery and health before training, then what the next
    week is for, then the key sessions. Nothing is made up when none does."""
    for found in (
        _race(f),
        _coming_back(f),
        _race_week(f),
        _fuelling(f),
        _fatigue(f),
        _rest(f),
        _ramp(f),
        _next_kind(f),
        _not_done(f, keys),
        _off_target(f),
    ):
        if found is not None:
            return found
    unknown = f.done is None or any(k.words == NOT_LOGGED for k in keys)
    text = "Nothing stood out in what is known of the week" if unknown else "Nothing stood out"
    return Watch("Nothing in particular", f"{text}. Carry on as planned.")


def _race(f: Facts) -> Watch | None:
    if f.week.race_week and (_raced(f) or f.done is None or f.from_logs):
        text = "Give the race time to leave your legs: keep the week after it easy, even if you feel good."
        return Watch("Recovering from the race", text)
    return None


def _coming_back(f: Facts) -> Watch | None:
    """The next week still has days off ill or injured, or eases back in after them."""
    if not f.next_off or f.next_week is None:
        return None
    b, week = f.next_off[0], f"Week {f.next_week.number}"
    what = _join(list(b.sports)) if b.sports else "training"
    if len(b.days) == 7:
        return Watch("Getting better first", f"{week} holds no {what}, and nothing has to be made up.")
    text = f"{week} eases back into {what}. Keep to it even if you feel good: nothing has to be made up."
    return Watch("Coming back gradually", text)


def _race_week(f: Facts) -> Watch | None:
    if f.next_week is not None and f.next_week.race_week:
        text = f"Week {f.next_week.number} is race week. The training is done: sleep and easy days are what still help."
        return Watch("Arriving fresh", text)
    return None


def _fuelling(f: Facts) -> Watch | None:
    if f.fuelling is None:
        return None
    text = "Eat more around your training: the Nutrition page has each day's targets."
    return Watch("Eating enough", text + _acted(f, Rule.FUELLING))


def _fatigue(f: Facts) -> Watch | None:
    floor = f.thresholds.form_floor
    if not f.settled or f.after is None or f.after.form >= floor:
        return None
    text = f"Form ended the week at {signed(f.after.form)}, under {signed(floor)}. Keep the easy sessions easy."
    return Watch("Fatigue", text + _acted(f, Rule.FATIGUE))


def _rest(f: Facts) -> Watch | None:
    hard = next((p for p in _next(f) if p.session.endurance and p.session.hard), None)
    if len(f.bad_nights) >= BAD_NIGHTS:
        start = f" Start with the night before {DAY_FULL[hard.day]}'s {_lower(hard.session.name)}." if hard else ""
        return Watch("Sleep", f"It was short or poor on {len(f.bad_nights)} nights.{start}")
    if any(_low_readiness(f)):
        text = "It was low. Look at it on Today before a hard session, and go easier when it is low again."
        return Watch("Readiness", text)
    return None


def _ramp(f: Facts) -> Watch | None:
    if not f.settled or f.before is None or f.after is None:
        return None
    rise, most = f.after.fitness - f.before.fitness, f.thresholds.ramp_per_week
    if rise <= most:
        return None
    text = f"Fitness rose {rise:.1f} in 7 days, more than {most:g}. Add nothing to the next week's plan."
    return Watch("Building too fast", text + _acted(f, Rule.RAMP))


def _next_kind(f: Facts) -> Watch | None:
    w = f.next_week
    if w is None:
        return None
    if w.after_race:
        return Watch(
            "Keeping it easy", f"Week {w.number} is still an easy one after the race. Leave extra training out."
        )
    tests = [p.session.sport.value for p in _next(f) if p.session.test]
    if tests:
        what, them = _join(list(dict.fromkeys(tests))), "it" if len(tests) == 1 else "them"
        text = f"Week {w.number} tests your {what}. Go in rested: your training paces come from {them}."
        return Watch("The tests", text)
    if w.phase is Phase.TAPER:
        return Watch(
            "Arriving fresh", f"Week {w.number} is a taper week: fewer hours, on purpose. Leave extra training out."
        )
    if w.recovery:
        text = (
            f"Week {w.number} is a recovery week: fewer hours, so this training can sink in. Leave extra training out."
        )
        return Watch("Keeping it easy", text)
    return None


def _not_done(f: Facts, keys: Sequence[KeySession]) -> Watch | None:
    """A key session that didn't happen, when next week has it again: the longest first."""
    missed = [k.name for k in keys if k.status == "missed"]
    again = [p for p in _next(f) if p.session.key and p.session.name in missed]
    if not again:
        return None
    p = max(again, key=lambda p: p.total_minutes)
    when = f"{DAY_FULL[p.day]} at {format_clock(p.start)}"
    text = f"It didn't happen this time. It is next on {when}: keep that time free first."
    return Watch(f"The {_lower(p.session.name)}", text)


def _off_target(f: Facts) -> Watch | None:
    for p in f.schedule.placements:
        found = f.on_target.get(p.session.id)
        if not p.session.key or found is None or found.met:
            continue
        again = next((q for q in _next(f) if q.session.key and q.session.sport is p.session.sport), None)
        if again is None or p.session.sport is Sport.BRICK:
            continue
        title = f"Pacing {DAY_FULL[again.day]}'s {_lower(again.session.name)}"
        said = f"{DAY_FULL[p.day]}'s {_lower(p.session.name)} had {found.words}"
        if found.too_hard:
            return Watch(title, f"{said}, mostly harder than asked. Start at the easy end of the target.")
        return Watch(title, f"{said}. One session says little: see how this one goes.")
    return None


def _acted(f: Facts, rule: Rule) -> str:
    """What the app already changed next week for the same reason, unless the athlete undid it."""
    if f.next_week is None or f.next_edits is None:
        return ""
    keys = {c.key for c in f.next_edits.active(ChangeKind.HOURS) if c.rule is rule}
    row = next((r for r in hours_rows(f.next_week, f.next_edits) if r.undo in keys), None)
    return f" The app already changed week {f.next_week.number}: {_lower(row.what)}." if row is not None else ""


def _next(f: Facts) -> list[Placement]:
    if f.next_schedule is None:
        return []
    return sorted(f.next_schedule.placements, key=lambda p: (p.day, p.start))


# Words


def _count(n: int, one: str) -> str:
    return f"{n} {one}{'' if n == 1 else 's'}"


def _days(days: Sequence[date]) -> str:
    return _join([DAY_FULL[d.weekday()] for d in days])


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _lower(name: str) -> str:
    return name[0].lower() + name[1:] if name[:1].isupper() and not name[1:2].isupper() else name
