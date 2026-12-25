"""The rules between the week's sessions, its days and what else is in them: why a session can't go on a day, or isn't
on fresh legs there. Each is a plain question about a day or a solved week; `solver.py` has them as constraints and
costs of the model, and `draft.py` asks them while a session is dragged. A reason is in the words the athlete reads.

- **Within a day** (`day_conflict`): one session of a sport, one hard and one long session, the most sessions in a
  day. An other activity that counts as a sport is that day's session of it.
- **Across days** (`across_days`): strength on two days running only when it works different muscles.
- **Fresh legs**: tests and key intervals, a bike or run test before any other run, ride or strength that day
  (`solver._fresh_legs`, `not_fresh`, `test_after`, `test_first`). No strength that loads a test's muscles on its
  day: it is switched to other muscles or dropped (`solver._test_day_strength`, `loads_test`,
  `Schedule.test_drops`). Tired legs is one soft rule the athlete decides: leg strength or a leg-loading activity
  earlier the same day or the day before a long session or a bike or run test, the leg sets an import says were done
  included, planned or not (`solver._tired_legs`, `leg_lift`, `tired_target`, `Penalties.tired_legs`,
  `week_types.LEG_SETS`). In a week of several plans a hard ride, run or brick of one plan before a key one of
  another is tired legs too (`across_plans`, `tires_for`, `several_plans`).
- **Long sessions**: in the morning and before upper-body strength (`solver._long_first`); the long run is the
  week's longest run (`solver._long_run_longest`); nothing hard or long the day before the race rehearsal brick.
- **Hard days**: no hard session or race rehearsal on a hard other activity's day unless no other day has room
  (`hard_effort`, `Penalties.hard_on_activity_day`). A missed hard session made up (`ScheduleRequest.retried`) is
  never on the long-session day or after red readiness (`recover_days`), and nothing is added to a red readiness day
  (`red_days`). Runs have a rest day between them while running is limited (`runs_apart`).
- **Days off and the race**: no sport that is off, and only easy sessions on the return's easy days
  (`break_refusal`); no training on race day or after it that week (`race_closes`), and nothing of a plan without a
  race after its last day (`plan_over`, `Session.until`); an activity that is hard the day before the race is named,
  with how to skip it this week (`race_eve_events`).

Pure.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

from ..core.settings import COUNTS_AS, DAY_FULL, RacePriority, Settings
from . import tune_ups
from .races import has_race
from .sessions import Session, Sport
from .week_types import DayBefore, FixedEvent, FixedKind, Placement, Schedule, _uses, minute_of


def break_refusal(off: dict, gentle: dict, s: Session, day: int, light: dict | None = None) -> str | None:
    """Why a session can't go on a day off ill or injured, on an easy day of the return after it, or on a lighter day
    around a B race (`tune_ups.refusal`); None when it can."""
    sports = {"bike", "run"} if s.sport is Sport.BRICK else {s.sport.value}
    if sports & off.get(day, frozenset()):
        return f"{DAY_FULL[day]} is a day off: {_SPORT_OFF.get(s.sport, s.sport.value)} is off while you're out"
    easy = s.intensity.value == "easy" and not s.long
    if s.endurance and not easy and sports & gentle.get(day, frozenset()):
        return f"{DAY_FULL[day]} takes only easy, shorter sessions: you're easing back in"
    return tune_ups.refusal(light, s, day) if light else None


_SPORT_OFF = {Sport.SWIM: "swimming", Sport.BIKE: "cycling", Sport.RUN: "running", Sport.BRICK: "a brick"}


def race_closes(fixed: list[FixedEvent], day: int) -> str | None:
    """Why the race leaves a day without training: it is race day, or comes after the race in race week (the week is
    built to lead up to it; docs/training-science.md, "Taper"). None when the day is open."""
    race = min((f.day for f in fixed if f.kind is FixedKind.RACE), default=None)
    if race is None or day < race:
        return None
    return "race day" if day == race else "after the race"


def plan_over(s: Session, day: int) -> str | None:
    """Why a session can't go on a day after its plan's last day (`Session.until`): a plan without a race ends on
    that day, and nothing of it goes after. None when it can."""
    if s.until is None or day <= s.until:
        return None
    return f"the plan ends on {DAY_FULL[s.until]}"


def hard_effort(session: Session) -> bool:
    """A hard swim, ride or run, or the race rehearsal brick (at race effort): never on a hard activity's day when
    another day has room (`Penalties.hard_on_activity_day`)."""
    return (session.endurance and session.hard) or session.rehearsal


def tires_legs(session: Session) -> bool:
    """Leg strength or a long session: what a session that needs fresh legs doesn't follow."""
    return session.long or (session.sport is Sport.STRENGTH and session.legs)


def swim_test(session: Session) -> bool:
    return session.test and session.sport is Sport.SWIM


def loads_test(strength: Session, test: Session) -> bool:
    """Whether a strength session loads the muscles a threshold test needs fresh: the legs for a bike or run test,
    the arms, shoulders and back for a swim test."""
    if strength.sport is not Sport.STRENGTH:
        return False
    return (leg_test(test) and strength.legs) or (swim_test(test) and strength.upper)


def leg_lift(session: Session) -> bool:
    """Leg strength: what tires the legs a long session or a bike or run test needs (`solver._tired_legs`)."""
    return session.sport is Sport.STRENGTH and session.legs


def tired_target(session: Session) -> bool:
    """A session that wants rested legs: a long one, or a bike or run test (`solver._tired_legs`)."""
    return session.long or leg_test(session)


LEG_SPORTS = frozenset({Sport.BIKE, Sport.RUN})


def leg_session(session: Session) -> bool:
    """A ride, a run or a brick: what loads the legs that plans share."""
    return bool(_uses(session) & LEG_SPORTS)


def across_plans(lift: Session, target: Session) -> bool:
    """Legs shared between plans (docs/training-science.md, "Several plans"): a hard ride, run or brick of one plan
    tires the legs a key ride, run or brick of another needs, exactly as leg strength tires a long session."""
    return lift.plan != target.plan and lift.hard and target.key and leg_session(lift) and leg_session(target)


def tires_for(lift: Session, target: Session) -> bool:
    """Whether ``lift``, earlier the same day or the day before, tires the legs ``target`` needs rested
    (`solver._tired_legs`): leg strength before a long session or a bike or run test, or a hard ride or run of another
    plan before a key one (`across_plans`)."""
    return (leg_lift(lift) and tired_target(target)) or across_plans(lift, target)


def several_plans(sessions: Iterable[Session]) -> bool:
    """A week solved over several plans (`several_plans.combine`): only then do the rules between plans apply."""
    return len({s.plan for s in sessions}) > 1


def tiring(session: Session, several: bool) -> bool:
    """What can tire the legs another session needs (`tires_for`): leg strength, and in a week of several plans a
    hard ride, run or brick."""
    return leg_lift(session) or (several and session.hard and leg_session(session))


def wants_rested_legs(session: Session, several: bool) -> bool:
    """What tired legs can cost (`tires_for`): a long session or a bike or run test, and in a week of several plans a
    key ride, run or brick."""
    return tired_target(session) or (several and session.key and leg_session(session))


def before_test(session: Session) -> bool:
    """A session that shouldn't come before a bike or run test the same day: a run, a ride, a brick or strength (a
    swim is fine)."""
    return session.sport is not Sport.SWIM


def test_after(schedule: Schedule, p: Placement) -> Placement | None:
    """The run, ride or strength session before bike or run test ``p`` the same day (`before_test`), or None."""
    if not leg_test(p.session) or not p.minutes:
        return None
    at = minute_of(p.start)
    earlier = [
        q
        for q in schedule.placements
        if q.day == p.day
        and q is not p
        and before_test(q.session)
        and min([minute_of(t.start) for t in q.parts], default=at) < at
    ]
    return min(earlier, key=lambda q: min(minute_of(t.start) for t in q.parts), default=None)


def leg_test(session: Session) -> bool:
    """A bike or run test: the legs it needs fresh are the ones strength, long sessions and activities tire."""
    return session.test and session.sport in (Sport.BIKE, Sport.RUN)


def _loads_legs(f: FixedEvent) -> bool:
    return f.kind is FixedKind.ACTIVITY and (f.hard or f.legs)


def _tires_test(session: Session, f: FixedEvent) -> bool:
    """Whether activity ``f``, earlier the same day, keeps ``session`` (a test) from fresh legs: a hard activity for
    any test, a leg-loading one for a bike or run test."""
    return session.test and (f.hard_activity or (leg_test(session) and _loads_legs(f)))


def _activity_reason(
    session: Session, day: int, fixed: list[FixedEvent], before: DayBefore | None, *, after: int | None
) -> str | None:
    """What other activity keeps a test from fresh legs on ``day``: one earlier the same day that tires it
    (`_tires_test`; only those that start before minute ``after``, the test's start, and none with ``after`` None),
    a leg-loading one the day before or last Sunday (a bike or run test). An activity later the same day doesn't
    count: the test is done by then."""
    if not session.test:
        return None
    if after is not None:
        for f in fixed:
            if f.day == day and minute_of(f.start) < after and _tires_test(session, f):
                return f"{f.label} is earlier the same day"
    if not leg_test(session):
        return None
    for f in fixed:
        if _loads_legs(f) and f.day == day - 1:
            return f"{f.label} is the day before"
    before = before or DayBefore()
    if day == 0 and before.leg_sets:
        return f"{before.leg_sets:g} leg sets last Sunday tired the legs"
    if day == 0 and (before.legs or before.hard_activity or before.long):
        return "last Sunday tired the legs"
    return None


def not_fresh(schedule: Schedule, p: Placement) -> str | None:
    """Why a test isn't on fresh legs (what tired them, and when), or None."""
    if reason := _activity_reason(p.session, p.day, schedule.fixed, schedule.before, after=minute_of(p.start)):
        return reason
    if leg_test(p.session):
        for q in schedule.placements:
            if q.day == p.day - 1 and tires_legs(q.session):
                return f"{q.session.name} is the day before"
    if swim_test(p.session):
        for q in schedule.placements:
            if q.day == p.day - 1 and q.session.sport is Sport.STRENGTH and q.session.upper:
                return f"{q.session.name} is the day before"
    return None


def _and(parts: list[str]) -> str:
    """ "a, b and c"."""
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def full_day(schedule: Schedule, p: Placement) -> list[str] | None:
    """What fills a test's day (`test_day_full`): two other things, sessions or activities. None otherwise."""
    if not p.session.test:
        return None
    others = [q.session.name for q in schedule.placements if q.day == p.day and q is not p]
    others += [f.label for f in schedule.fixed if f.day == p.day and f.counts_as_session]
    return others if len(others) >= 2 else None


# What a session is called in a sentence: "the swim is already on Sunday".
SPORT_WORDS = {
    Sport.SWIM: "swim",
    Sport.BIKE: "ride",
    Sport.RUN: "run",
    Sport.STRENGTH: "strength",
    Sport.BRICK: "brick",
}


def the(session: Session) -> str:
    """ "the swim", "strength"."""
    return "strength" if session.sport is Sport.STRENGTH else f"the {SPORT_WORDS[session.sport]}"


def day_conflict(
    settings: Settings,
    session: Session,
    day: int,
    others: list[Placement],
    fixed: list[FixedEvent],
    *,
    long: bool = True,
) -> str | None:
    """The hard rule a session would break on ``day`` next to what is already there (``others``, without the
    session itself, and the day's fixed events), from that day alone: one session per sport, one hard session, one
    long session (unless ``long`` is False: while dragging, the re-plan moves the other long session), the most
    sessions in a day. None when it fits."""
    name = DAY_FULL[day]
    for o in others:
        if _uses(o.session) & _uses(session):
            word = SPORT_WORDS[session.sport] if session.sport is not Sport.BRICK else "ride or run"
            return (
                f"{name} already has a {word}"
                if session.sport is not Sport.STRENGTH
                else (f"strength is already on {name}")
            )
    for f in fixed:
        # An other activity that counts as a sport (a club ride, a swim squad) is the day's session of it.
        if same := next((s for s in f.by_sport if Sport(s) in _uses(session)), None):
            return f"{f.label} on {name} counts as {COUNTS_AS[same]}"
        if f.long and session.long and long:
            return f"{f.label} on {name} is the week's long session"
    if session.endurance and session.hard:
        hard = next((o for o in others if o.session.endurance and o.session.hard), None)
        if hard is not None:
            return f"{hard.session.name} is already a hard session on {name}"
    if session.long and long:
        other = next((o for o in others if o.session.long), None)
        if other is not None:
            return f"{other.session.name} is on {name}, and a day holds one long session"
    count = len(others) + sum(1 for f in fixed if f.counts_as_session)
    if count >= settings.max_sessions_per_day:
        return f"{name} already has {count} sessions, the most in a day"
    return None


def test_first(test: Session, other: Session) -> bool:
    """Whether ``test`` goes before ``other`` the same day by the hard rule (`solver._fresh_legs`): a long session, or
    leg strength before a swim test. Leg strength before a bike or run test is tired legs
    (`solver._tired_legs`), soft."""
    return test.test and test.endurance and tires_legs(other) and not (leg_test(test) and leg_lift(other))


def across_days(
    session: Session, day: int, others: list[Placement], fixed: list[FixedEvent], before: DayBefore | None
) -> str | None:
    """The hard rule across days a session would break on ``day`` next to ``others`` (the week's other placements),
    the week's ``fixed`` events and the last day of the week ``before``: strength doesn't go next to strength that
    works the same muscles. Leg strength the day before a long session or a test is tired legs, a soft cost the
    athlete decides (`solver._tired_legs`, MAZ-474). None when it fits."""
    before = before or DayBefore()

    def placed(d: int, pred) -> Placement | None:
        return next((p for p in others if p.day == d and pred(p.session)), None)

    if session.sport is Sport.STRENGTH:
        for d in (day - 1, day + 1):
            if 0 <= d < 7 and (other := placed(d, lambda s: bool(s.muscles & session.muscles))):
                return (
                    f"{other.session.name} on {DAY_FULL[d]} works the same muscles, and strength doesn't go on the"
                    " day next to strength that works the same muscles"
                )
        if day == 0 and session.muscles & before.muscles:
            return (
                "strength on Sunday worked the same muscles, and strength doesn't go on the day next to strength that"
                " works the same muscles"
            )
    return None


def race_eve_events(settings: Settings, schedule: Schedule) -> list[FixedEvent]:
    """Other activities the day before the race, or a B race on the way to it, that are hard or tire the legs
    (MAZ-433): the week says so and offers to skip them, so the race starts on fresh legs (docs/training-science.md,
    "Taper")."""
    races = [r.day for r in tune_ups.planned(settings) if r.priority is RacePriority.B]
    if has_race(settings):  # a running plan for a time or a habit ends without one
        races.append(settings.race_date)
    eves = {(day - timedelta(days=1) - schedule.week_start).days for day in races}
    return [
        f
        for f in schedule.fixed
        if f.kind is FixedKind.ACTIVITY and f.day in eves and (f.hard or f.legs) and not f.race
    ]
