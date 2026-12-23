"""Your call: the trade-offs the athlete decides instead of the planner (docs/training-science.md, "Your call").

After a week is solved, each session whose place carries the cost of a rule set to ask (`settings.AskRules`) becomes a
decision, and so does each session the week dropped: the planner drops one only when no place is left for it
(`options.drop_cost`). A decision offers to keep the session where it is, with that cost; up to `MOVES` other
places, each with what it costs, priced by the Planner details' explainer (`planner_details.Explainer`); to free the
sessions the athlete kept in place when they are what leaves no room; or to skip it this week. Tired legs also offers
to skip what tired them this week instead: the leg strength, or the other activity (MAZ-476). The athlete's answer is
a `planner.Choice` week edit, applied by `service.choose`; a re-plan keeps it, and the session isn't asked about again
that week for what was accepted.

Pure, apart from the one extra solve that checks whether freeing kept sessions makes room (`_freeing`).

A kept session's moves are priced without its keep. A cost between two sessions also offers up to `OTHER_MOVES` of the
other one. Skipping what tired the legs is `_leg_skips` (from `planner_details.Term.event`); Undo puts it back, and
Planner details says "skipped by you" (`mark_skipped`). Answers are given and taken back by `service.choose`,
`accept_all` and `undo_choice`. Let the planner rearrange this week, in the Week page's menu, frees every keep, with
Undo (`service.rearrange`, `WeekEdits.rearrange`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import time

from ..core.settings import ASK_LABELS, DAY_FULL, DAY_NAMES, Settings
from ..core.wording import format_clock
from .planner_details import Explainer, labels, rule_words
from .sessions import Session, Sport
from .solver import solve
from .week_rules import leg_lift
from .week_types import Schedule, ScheduleRequest, clock, minute_of, version_of

# The most other places a decision offers.
MOVES = 3
# The most places it offers for the other session of a cost between two (legs in the morning, the brick that evening:
# move the legs, or the brick), MAZ-474.
OTHER_MOVES = 2
# Costs that come from the forecast or the dark: an indoor session they keep inside isn't the athlete's call.
_OUTDOOR_COSTS = {"weather", "commute_weather", "fast_run_after_dark", "outdoors_after_dark"}
# How long the solve that checks whether freeing kept sessions makes room may take, in seconds.
FREE_SECONDS = 5.0


@dataclass
class Option:
    """One answer to a decision: ``kind`` is keep, move, free or skip. ``level`` says how its cost reads: none, small
    (an automatic rule's), ask (a rule set to ask) or skip."""

    kind: str
    label: str
    note: str
    cost: str
    level: str
    weekday: int | None = None
    window: str | None = None
    start: str | None = None
    indoor: bool = False
    rules: list[str] = field(default_factory=list)
    # free: the sessions whose keeps come off, by id.
    free: list[str] = field(default_factory=list)
    # move: the session that moves, when it isn't the decision's own (the other one of a cost between two).
    session: str | None = None
    name: str = ""
    # skip: the other activity skipped this week (its id; ``weekday`` and ``start`` say which time), for tired legs.
    activity: str | None = None
    # move: the version of the session that goes there (`week_types.version_of`), when it isn't as planned.
    version: str = ""


@dataclass
class Decision:
    """A session the athlete decides about: where it is (None when dropped), why it asks, and the answers."""

    session: str
    name: str
    sport: str
    hard: bool
    minutes: int
    weekday: int | None
    start: str | None
    window: str | None
    indoor: bool
    # The `ASK_RULES` names that ask about it.
    rules: list[str]
    question: str
    cost: str
    dropped: bool
    options: list[Option]

    def as_dict(self) -> dict:
        return asdict(self)


def from_dict(d: dict) -> Decision:
    return Decision(**{**d, "options": [Option(**o) for o in d.get("options", [])]})


def _when(day: int, start: int | None) -> str:
    return f"{DAY_FULL[day]} {format_clock(clock(start))}" if start is not None else DAY_FULL[day]


def _span(day: int, start: int, minutes: int) -> str:
    return f"{DAY_FULL[day]} {format_clock(clock(start))}–{format_clock(clock(start + minutes))}"


def _place(p_indoor: bool, where: str) -> str:
    return where[:1].upper() + where[1:] + "." if where else ("Indoors." if p_indoor else "Outdoors.")


def _rule_words(term: str) -> str:
    return rule_words(term)


def _term_words(t) -> str:
    """A cost in words: the rule, and what it is about here when that says more ("hard days back to back: Monday and
    Tuesday both hard")."""
    rule = _rule_words(t.rule)
    return f"{rule}: {t.words}" if t.words and t.words != rule else rule


def _sentence(words: list[str]) -> str:
    text = "; ".join(dict.fromkeys(w for w in words if w))
    return text[:1].upper() + text[1:] if text else ""


def _owner(ex, term, session_ids: set[str]) -> str | None:
    """The session a cost between several is asked about: the latest in the week of those still open."""
    placed = {sid: ex.options[i] for sid, i in ex.at.items()}
    open_ = [sid for sid in term.sessions if sid in session_ids and sid in placed]
    if not open_:
        return None
    return max(open_, key=lambda sid: (placed[sid].day, ex.chosen[ex.at[sid]]))


def _indoor_is_choice(ex, session_id: str) -> bool:
    """Whether the session could have been outdoors on its day without the forecast or the dark against it: only then
    is indoors the athlete's call (a move indoors for the weather stays automatic)."""
    o = ex.options[ex.at[session_id]]
    for alt in ex.alternatives(session_id):
        if not alt.allowed or alt.day != o.day or alt.option is None or ex.options[alt.option].indoor:
            continue
        if not any(c.cost > 0 and c.rule in _OUTDOOR_COSTS for c in alt.changes):
            return True
    return False


def skip_words(session: Session) -> str:
    sport = {Sport.SWIM: "swimming", Sport.BIKE: "riding", Sport.RUN: "running", Sport.BRICK: "riding and running"}
    what = sport.get(session.sport, "strength")
    return f"The week loses {session.minutes} min of {what}."


def _lower_first(name: str) -> str:
    """ "Hockey" → "hockey"; "BJJ" stays."""
    return name[0].lower() + name[1:] if name[:1].isupper() and not name[1:2].isupper() else name


def _leg_skips(req: ScheduleRequest, schedule: Schedule, terms, sid: str, open_ids: set[str], names) -> list[Option]:
    """Tired legs (MAZ-476): skip what tired them this week instead, the session staying as it is. The leg strength
    when it is another open session; the other activity when one did it, on a day and at a time still to come (it
    stays in Settings for the weeks after)."""
    by_id = {p.session.id: p for p in schedule.placements}
    out: list[Option] = []
    for t in terms:
        if t.rule != "tired_legs":
            continue
        for other in t.sessions:
            p = by_id.get(other)
            if other == sid or other not in open_ids or p is None or not leg_lift(p.session):
                continue
            name = names.get(other, p.session.name)
            out.append(
                Option(
                    "skip",
                    f"Skip {_lower_first(name)} this week",
                    f"{_when(p.day, minute_of(p.start))}.",
                    skip_words(p.session),
                    "skip",
                    p.day,
                    p.window,
                    format_clock(p.start),
                    session=other,
                    name=name,
                )
            )
        f = t.event
        # One from the athlete's calendar isn't in Settings: it is hidden on the Week page instead. A race on the way
        # isn't skipped for a week: it is changed in Settings.
        if (
            f is not None
            and f.activity
            and not f.calendar
            and not f.race
            and (f.day, minute_of(f.start)) >= (req.first_open_day, req.opens)
        ):
            out.append(
                Option(
                    "skip",
                    f"Skip {_lower_first(f.label)} this week",
                    f"{_span(f.day, minute_of(f.start), f.minutes)}. It stays in Settings for the weeks after.",
                    f"{names.get(sid, sid)} stays where it is.",
                    "skip",
                    f.day,
                    None,
                    format_clock(f.start),
                    name=f.label,
                    activity=f.activity,
                )
            )
    return list({(o.session, o.activity, o.weekday, o.start): o for o in out}.values())


def _moves(
    settings: Settings, ex, session_id: str, now: set[str] | None = None, most: int = MOVES, other: str | None = None
) -> list[Option]:
    """Up to ``most`` other places, one per day and window: those with no cost that asks first, then the cheapest.
    Each says the costs the session would carry there (not only what changes). A place that keeps every asking cost
    ``now`` has is left out: it doesn't answer the question. ``other`` names the session when it isn't the
    decision's own: the move is of the other session of a cost between two."""
    rows = []
    seen: set[tuple[int, str]] = set()
    for alt in ex.alternatives(session_id):
        # A kept session's places are priced without its keep (MAZ-474: kept sessions are asked about too).
        movable = alt.allowed or (alt.kept and alt.delta is not None)
        if not movable or alt.option is None or (alt.day, alt.window) in seen:
            continue
        seen.add((alt.day, alt.window))
        _, after, _ = ex.price(session_id, alt.option)
        mine = [t for t in after.terms if session_id in t.sessions and t.cost > 0 and t.rule != "drop"]
        asks = [t for t in mine if settings.ask.asks(t.rule)]
        if now and asks and {settings.ask.rule_of(t.rule) for t in asks} >= now:
            continue  # every cost it has where it is, and maybe more: no answer to the question
        level = "ask" if asks else "small" if mine else "none"
        rows.append(({"none": 0, "small": 1, "ask": 2}[level], alt.delta or 0, alt, mine, asks, level))
    out: list[Option] = []
    for _, _, alt, mine, asks, level in sorted(rows, key=lambda r: (r[0], r[1]))[:most]:
        o = ex.options[alt.option]
        if level == "ask":
            cost = _sentence([_term_words(t) for t in asks])
        elif level == "small":
            cost = "Small: " + "; ".join(dict.fromkeys(_rule_words(t.rule) for t in mine))
        else:
            cost = "No trade-off"
        start = alt.start if alt.start is not None else 0
        where = _span(alt.day, start, o.minutes) if o.minutes else _when(alt.day, None)
        out.append(
            Option(
                "move",
                f"{other} to {where}" if other else where,
                _place(o.indoor, alt.where),
                cost,
                level,
                alt.day,
                alt.window,
                format_clock(clock(start)),
                o.indoor,
                sorted({r for t in asks if (r := settings.ask.rule_of(t.rule))}),
                session=session_id if other else None,
                name=other or "",
                version=version_of(o.session),
            )
        )
    return sorted(out, key=lambda x: (x.weekday or 0, x.start or ""))


def _others(terms, sid: str, open_ids: set[str]) -> list[str]:
    """The other open sessions of the costs a decision is about, each once, in order: moving one answers it too."""
    return list(dict.fromkeys(x for t in terms for x in t.sessions if x != sid and x in open_ids))


def _freeing(settings: Settings, req: ScheduleRequest, schedule: Schedule) -> dict[str, list[str]]:
    """For each dropped session, the kept sessions (`ScheduleRequest.kept`) that would have to move to make room for
    it: the week solved again with those keeps as soft pins, so a kept session moves only to place a dropped one."""
    if not req.kept or not schedule.dropped:
        return {}
    quiet = settings.model_copy(update={"show_planner_details": False})
    trial = solve(quiet, replace(req, kept={}, pinned={**req.kept, **req.pinned}), time_limit=FREE_SECONDS)
    placed = {p.session.id: p for p in trial.placements}
    moved = [
        sid for sid, pin in req.kept.items() if sid in placed and (placed[sid].day, placed[sid].window) != pin.place
    ]
    return {s.id: moved for s in schedule.dropped if s.id in placed and moved}


def find(
    settings: Settings,
    req: ScheduleRequest,
    schedule: Schedule,
    accepted: dict[str, set[str]] | None = None,
    skipped: set[str] | None = None,
) -> list[Decision]:
    """The week's decisions, in the week's order (dropped sessions last). ``accepted`` holds, by session, the rules
    the athlete already accepted this week (`planner.Choice`); ``skipped`` the sessions they skipped."""
    accepted = accepted or {}
    skipped = skipped or set()
    names = labels(req.sessions)
    ex = Explainer.for_schedule(settings, req, schedule)
    open_ids = {
        p.session.id
        for p in schedule.placements
        if p.session.id not in req.locked
        and p.session.id in ex.at
        and (p.day > req.first_open_day or (p.day == req.first_open_day and minute_of(p.start) >= req.opens))
    }
    # Each asking cost, on the session it is asked about.
    asked: dict[str, list] = {}
    for t in ex.base.terms:
        if t.rule == "drop" or t.cost <= 0 or not settings.ask.asks(t.rule):
            continue
        sid = _owner(ex, t, open_ids)
        if sid is None or settings.ask.rule_of(t.rule) in accepted.get(sid, set()):
            continue
        if t.rule in ("indoor", "long_run_indoor") and not _indoor_is_choice(ex, sid):
            continue
        asked.setdefault(sid, []).append(t)
    out: list[Decision] = []
    by_id = {p.session.id: p for p in schedule.placements}
    for sid in sorted(asked, key=lambda s: (by_id[s].day, minute_of(by_id[s].start))):
        p, terms = by_id[sid], asked[sid]
        st = minute_of(p.start)
        rules = sorted({r for t in terms if (r := settings.ask.rule_of(t.rule))})
        cost = _sentence([_term_words(t) for t in terms])
        keep = Option(
            "keep",
            _span(p.day, st, p.minutes) if p.minutes else _when(p.day, None),
            "Where it is now.",
            cost,
            "ask",
            p.day,
            p.window,
            format_clock(p.start),
            p.indoor,
            rules,
        )
        skip = Option("skip", "Skip it this week", "", skip_words(p.session), "skip")
        out.append(
            Decision(
                sid,
                names.get(sid, p.session.name),
                p.session.sport.value,
                p.session.hard,
                p.minutes,
                p.day,
                format_clock(p.start),
                p.window,
                p.indoor,
                rules,
                f"{names.get(sid, p.session.name)}, {DAY_FULL[p.day]} {format_clock(p.start)}",
                cost,
                False,
                [
                    keep,
                    *_moves(settings, ex, sid, set(rules)),
                    *(
                        o
                        for other in _others(terms, sid, open_ids)
                        for o in _moves(settings, ex, other, set(rules), OTHER_MOVES, names.get(other, other))
                    ),
                    *_leg_skips(req, schedule, terms, sid, open_ids, names),
                    skip,
                ],
            )
        )
    freeing = _freeing(settings, req, schedule)
    for s in schedule.dropped:
        if s.id in skipped or s.id not in {x.id for x in req.sessions}:
            continue
        why = schedule.drop_reasons.get(s.id) or schedule.not_kept.get(s.id) or ""
        if s.id in schedule.test_drops:
            why = f"a test on {DAY_FULL[schedule.test_drops[s.id]]} needs the muscles it loads"
        name = names.get(s.id, s.name)
        options: list[Option] = []
        if free := freeing.get(s.id):
            kept_names = ", ".join(names.get(k, k) for k in free)
            options.append(
                Option(
                    "free",
                    f"Free {kept_names}",
                    "You kept them where they are; the week re-plans around them to make room.",
                    "They may move to another place, said under Changes the app made.",
                    "small",
                    free=free,
                )
            )
        options.append(Option("skip", "Skip it this week", "", skip_words(s), "skip"))
        out.append(
            Decision(
                s.id,
                name,
                s.sport.value,
                s.hard,
                s.minutes,
                None,
                None,
                None,
                False,
                [],
                f"No place for {name} this week",
                f"No place fits it: {why}." if why else "No place in the week fits it.",
                True,
                options,
            )
        )
    return out


def rule_label(rule: str) -> str:
    return ASK_LABELS.get(rule, (rule, ""))[0]


def kept_words(choice_rules: list[str]) -> str:
    """What the athlete accepted, in words: "hard days back to back; a long session on a weekday"."""
    return "; ".join(rule_label(r).lower() for r in choice_rules)


def short_day(day: int, start: time | None) -> str:
    return f"{DAY_NAMES[day]} {format_clock(start)}" if start is not None else DAY_NAMES[day]


def open_decisions(schedule: Schedule | None, first_open: int) -> list[Decision]:
    """The decisions still to make: about a session on a day that isn't over, or one with no place this week, each
    without the moves to days now over."""
    out = []
    for raw in schedule.decisions if schedule is not None else []:
        d = from_dict(raw)
        if d.dropped or (d.weekday is not None and d.weekday >= first_open):
            # A move to a day that is over since the week was planned isn't offered.
            d.options = [o for o in d.options if o.kind != "move" or (o.weekday or 0) >= first_open]
            out.append(d)
    return out
