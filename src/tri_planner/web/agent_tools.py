"""What an agent can read and change over MCP (`agent_routes.py`): the tools of its two servers.

**Reading**: the season, a week with what was done, why a week is as it is, each sport against its plan, and training
load and readiness. It says the least that answers: no heart rate, sleep, weight, food, place or route, no name of a
recorded activity, and an event from the athlete's own calendar only as busy time (`_unnamed`), as those may be about
other people. A change the app made for low readiness or too little food says only that it was to recover (`_changes`).

**Changing** takes two calls. A ``propose_…`` tool works the change out on a copy (`replanning/proposals.py`) and
answers with each week before and after; nothing is stored. ``apply_change`` then stores exactly that, or says that
the plan has changed since. The rules of the plan hold in both, and a refusal says why in words for the athlete. The
Week page shows the change with its Undo and who asked (`replanning/asked.py`).

Never here: keys and tokens, signing in, who may connect, the settings the athlete makes, and deleting anything. A
test holds the list of tools (`tests/web/test_agents.py`).
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from ..core.settings import BREAK_SPORTS, DAY_FULL, DAY_NAMES, PRIORITY_WEEKS_MOST, BreakKind, Settings
from ..core.wording import format_clock
from ..planning import added
from ..planning.plan import is_past, season
from ..planning.planner import Rule, WeekEdits, week_settings, week_windows
from ..planning.races import has_race
from ..planning.sessions import Sport, Week, monday_of
from ..planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from ..planning.workouts import LIBRARY
from ..replanning import asked, proposals, service
from ..replanning.adaptation import Row
from ..storage.store import Store
from ..training import readiness
from ..training.load import season_load
from ..training.matching import actuals_for
from ..training.sport_progress import WEEKS
from . import add_session
from .agent_access import Scope, changed
from .site import Site
from .week_page import app_changes, opens_at
from .words import sport_minutes

ABOUT = (
    "Tri Planner plans one athlete's triathlon training, counted back from race day. Each week is solved as a "
    "constraint problem, so a session's day and time have reasons: read them before suggesting a change. Times are "
    "the athlete's local time and lengths are in minutes. This is training information, not medical advice."
)
CHANGES = (
    " To change the plan, call a propose tool, show the athlete the week before and after, and call apply_change only "
    "once they agree."
)
CALENDAR_EVENT = "Busy (calendar)"
# The words the plan's own sentences are made of: its sports, its workouts, the days and a few more.
PLAN_WORDS = frozenset(
    re.findall(
        r"\w+",
        " ".join([*LIBRARY, *DAY_FULL, *DAY_NAMES, *(s.value for s in Sport)]).lower()
        + " a and at before after day days hard in long on or race rest ride session swimming cycling running the to"
        + " training week weekend with workout",
    )
)
Day = Annotated[date, Field(description="A date, YYYY-MM-DD")]
AnyDay = Annotated[date | None, Field(description="Any date in the week, YYYY-MM-DD. This week when left out")]
Clock = Annotated[str, Field(description="Local time on a quarter hour, such as 17:30")]


def server(site: Site, scope: Scope, kept: proposals.Proposals, later: Callable) -> MCPServer:
    """The server a token of ``scope`` reaches. ``later`` runs a callable in the background."""
    about = ABOUT + (CHANGES if scope is Scope.CHANGE else "")
    out = MCPServer("tri-planner", title="Tri Planner", instructions=about, log_level=None)
    _reading(out, site)
    if scope is Scope.CHANGE:
        _changing(out, site, kept, later)
    return out


def _tool(server: MCPServer, site: Site, title: str, *, reads: bool = True) -> Callable:
    """A tool whose refusals (a ValueError, in words for the athlete) reach the agent as they are."""

    def wrap(run: Callable) -> Callable:
        @functools.wraps(run)
        def tool(*args: Any, **kwargs: Any) -> dict[str, Any]:
            if not site.store.is_set_up():
                raise ToolError("Tri Planner isn't set up yet. The athlete does that in the app.")
            try:
                return run(*args, **kwargs)
            except ValidationError as e:
                raise ToolError("That isn't something the plan can hold.") from e
            except ValueError as e:
                raise ToolError(str(e)) from e

        hints = ToolAnnotations(read_only_hint=reads, destructive_hint=False, open_world_hint=False)
        return server.tool(title=title, annotations=hints)(tool)

    return wrap


def _reading(server: MCPServer, site: Site) -> None:
    store = site.store

    @_tool(server, site, "The season")
    def get_season() -> dict[str, Any]:
        """The season: the race and when it is, each week with its phase and hours, and the minutes of each sport
        planned and done. Start here."""
        settings, today = store.settings(), site.today()
        planned, done = store.schedules(), service.done_by_sport_by_week(store)
        weeks = []
        for w in season(settings):
            weeks.append(
                {
                    **_about(w, today),
                    "planned_minutes": _round(service.planned_by_sport(planned[w.start])) if w.start in planned else {},
                    "done_minutes": _round(done.get(w.start, {})) if w.start <= today else {},
                }
            )
        ahead = [p for p in settings.priorities if p.until > today]
        return {
            "today": today.isoformat(),
            "plan_starts": settings.plan_start.isoformat(),
            "race": {
                "name": settings.race_name,
                "distance": settings.race_type,
                "date": settings.race_date.isoformat(),
            }
            if has_race(settings)
            else None,
            "priorities": [
                {"sport": p.sport, "from": p.start.isoformat(), "until": (p.until - timedelta(days=1)).isoformat()}
                for p in ahead
            ],
            "weeks": weeks,
        }

    @_tool(server, site, "A week")
    def get_week(day: AnyDay = None) -> dict[str, Any]:
        """One week: every session with its id, day, time and length, what was done of it, the athlete's other
        activities, and anything done that wasn't planned."""
        week = _week(site, day)
        schedule = service.week_schedule(store, week, site.today(), site.now())
        actuals = actuals_for(store, schedule, site.today())
        out = _shown(week, schedule, site.today())
        found = {p.session.id: actuals.session(p) for p in [*schedule.placements, *schedule.added]}
        for s in out["sessions"]:
            r = found[s["id"]]
            s["status"] = r.status.value if r.status else "ahead"
            if r.done:
                s["done_minutes"] = r.minutes
        out["not_planned_but_done"] = [
            {"day": _date(week.start, u.day), "sport": u.activity.sport, "minutes": u.minutes}
            for u in actuals.unplanned
        ]
        out["draft_open"] = store.draft(week.start) is not None
        return out

    @_tool(server, site, "Why a week is as it is")
    def explain_week(day: AnyDay = None) -> dict[str, Any]:
        """Why a week is as it is: the trade-offs, the sessions left out and what kept each off, what waits for the
        athlete's decision, and what changed since it was first planned."""
        week, settings = _week(site, day), store.settings()
        schedule = service.week_schedule(store, week, site.today(), site.now())
        edits = store.edits(week.start)
        say = _unnamed(schedule)
        return {
            **_about(week, site.today()),
            "fewer_hours_because": week.lower_why,
            "trade_offs": [say(t) for t in schedule.tradeoffs],
            "left_out": [_left_out(schedule, s, say) for s in schedule.dropped],
            "your_call": [say(str(d.get("question") or d.get("title") or "")) for d in schedule.decisions],
            "changes": [
                {"what": say(r.what), "why": say(r.why or "")} for r in _changes(store, settings, week, schedule, edits)
            ],
        }

    @_tool(server, site, "Each sport against its plan")
    def get_progress(
        weeks: Annotated[int, Field(ge=1, le=26, description="How many finished weeks to look at")] = WEEKS,
    ) -> dict[str, Any]:
        """Whether swimming, cycling and running are keeping up with the plan: minutes planned and done in each of the
        last finished weeks, and any sport well behind."""
        today = site.today()
        return {
            "weeks": [
                {"week_of": w.monday.isoformat(), "planned_minutes": _round(w.planned), "done_minutes": _round(w.done)}
                for w in service.sport_weeks(store, today, weeks)
            ],
            "behind": [
                {
                    "sport": b.sport.value,
                    "planned_minutes": round(b.planned),
                    "done_minutes": round(b.done),
                    "weeks_short": [d.isoformat() for d in b.short],
                }
                for b in service.sports_behind(store, today)
            ],
            "note": "A sport's planned minutes are left out of a week whose training isn't known.",
        }

    @_tool(server, site, "Training load and readiness")
    def get_load_and_readiness() -> dict[str, Any]:
        """Fitness, fatigue and form for the last four weeks, today and into the race, and this week's readiness each
        morning."""
        settings, today = store.settings(), site.today()
        load = season_load(store, settings, season(settings), today)

        def one(d) -> dict[str, Any]:
            return {
                "day": d.day.isoformat(),
                "load": round(d.tss),
                "fitness": round(d.fitness),
                "fatigue": round(d.fatigue),
                "form": round(d.form),
            }

        recent = [d for d in load.days if today - timedelta(days=28) <= d.day < today and not d.projected]
        return {
            "today": one(load.today) if load.today else None,
            "last_four_weeks": [one(d) for d in recent],
            "into_the_race": one(load.race),
            "says_little_yet": not load.settled,
            "readiness": [
                {
                    "day": day.isoformat(),
                    "level": r.level.value,
                    "summary": r.title,
                }
                for day, r in sorted(readiness.stored(store, today - timedelta(days=6), today).items())
            ],
        }


def _changing(server: MCPServer, site: Site, kept: proposals.Proposals, later: Callable) -> None:
    store = site.store

    def shown(change: proposals.Change, until: date) -> dict[str, Any]:
        try:
            p = proposals.propose(store, change, site.today(), site.now(), until)
        except ValueError as e:
            raise ValueError(_unnamed(*store.schedules().values())(str(e))) from e
        kept.add(p)
        by_start = {w.start: w for w in service.all_weeks(store)}
        weeks = [
            {
                "week_of": w.monday.isoformat(),
                "before": _shown(by_start[w.monday], w.before, site.today(), about=False) if w.before else None,
                "after": _shown(by_start[w.monday], w.after, site.today(), about=False),
            }
            for w in p.weeks
            if w.monday in by_start
        ]
        return {
            "proposal": p.id,
            "change": p.made.what,
            "stored": False,
            "weeks": weeks,
            "also_replanned_once_applied": [d.isoformat() for d in p.later],
            "next": "Show the athlete what changes. Call apply_change with this proposal once they agree.",
        }

    @_tool(server, site, "Propose moving a session")
    def propose_move(
        session: Annotated[str, Field(description="The session's id, from get_week")],
        day: Annotated[date, Field(description="The day to move it to, in the session's own week, YYYY-MM-DD")],
        time: Clock | None = None,
    ) -> dict[str, Any]:
        """Work out moving a session to another day or time of its week, and what else would move. Nothing changes
        until apply_change."""
        today, now = site.today(), site.now()
        return shown(lambda s, _: proposals.move(s, session, day, time, today, now), monday_of(day) + _TWO_WEEKS)

    @_tool(server, site, "Propose adding a session")
    def propose_session(
        day: Day,
        time: Clock,
        sport: Literal["swim", "bike", "run", "strength"],
        minutes: Annotated[int, Field(ge=added.SHORTEST, le=added.LONGEST, multiple_of=add_session.STEP_MINUTES)],
        workout: Annotated[str, Field(description="Its name. Left out, the answer to a wrong one lists them")] = "",
    ) -> dict[str, Any]:
        """Work out adding a session on top of the plan, in time that is free that day. The planned sessions stay as
        they are. Nothing changes until apply_change."""
        week = _week(site, day)

        def add(copy: Store, _: Callable) -> proposals.Made:
            return _add(site, copy, week, day, time, Sport(sport), minutes, workout)

        return shown(add, monday_of(day) + _TWO_WEEKS)

    @_tool(server, site, "Propose priority for one sport")
    def propose_priority(
        sport: Literal["swim", "bike", "run"],
        weeks: Annotated[int, Field(ge=1, le=PRIORITY_WEEKS_MOST)],
        start: Annotated[date | None, Field(description="A date in its first week. Next week when left out")] = None,
    ) -> dict[str, Any]:
        """Work out giving one sport more of the week's time for a few weeks, such as one that has fallen behind. The
        time comes from the other sports; the weeks get no longer. Nothing changes until apply_change."""
        today, now = site.today(), site.now()
        first = monday_of(start or today + timedelta(days=7))
        return shown(
            lambda s, wait: proposals.priority(s, Sport(sport), weeks, start, today, now, wait),
            first + timedelta(weeks=weeks + 1),
        )

    @_tool(server, site, "Propose days off ill or injured")
    def propose_days_off(
        reason: Literal["ill", "injured"],
        first_day: Annotated[date, Field(description="The first day off: today or a day in the last four weeks")],
        sports: Annotated[
            list[Literal["swim", "bike", "run", "strength"]] | None,
            Field(description="For an injury, the sports it rules out. Illness takes every sport off"),
        ] = None,
    ) -> dict[str, Any]:
        """Work out taking training off while the athlete is ill or injured, until they say in the app that they are
        back; the plan then eases in again. Nothing changes until apply_change."""
        if reason == "injured" and not sports:
            raise ValueError("Say which sports the injury rules out.")
        off = [s for s in BREAK_SPORTS if s in (sports or [])] if reason == "injured" else []
        today, now = site.today(), site.now()
        return shown(
            lambda s, wait: proposals.days_off(s, BreakKind(reason), first_day, off, today, now, wait),
            monday_of(today) + _TWO_WEEKS,
        )

    @_tool(server, site, "Apply a proposed change", reads=False)
    def apply_change(
        proposal: Annotated[str, Field(description="The proposal's id, from a propose tool")],
    ) -> dict[str, Any]:
        """Make a proposed change, exactly as it was shown. Only once the athlete has seen it and agreed. Refused when
        the plan has changed since; propose it again then."""
        p = kept.take(proposal)
        proposals.apply(store, p, site.today(), site.now(), later)
        changed(store, p.made.what, site.now())
        return {
            "applied": p.made.what,
            "weeks_changed": [w.monday.isoformat() for w in p.weeks],
            "undo": "The athlete can undo it on the Week page.",
        }


_TWO_WEEKS = timedelta(weeks=2)


def _add(
    site: Site, copy: Store, week: Week, day: date, at: str, sport: Sport, minutes: int, workout: str
) -> proposals.Made:
    """Add a session on the copy, read as the Week page's dialog is (`add_session.read`)."""
    today = site.today()
    if is_past(week, today):
        raise ValueError("That week is over.")
    names = [n for n, _ in added.offered(sport, minutes)]
    if workout not in names:
        raise ValueError(f"Pick a workout for {minutes} min: {', '.join(names)}.")
    schedule = service.week_schedule(copy, week, today, site.now())
    if copy.draft(week.start) is not None:
        raise ValueError("The athlete has a draft open for that week. It has to be applied or discarded first.")
    edits = copy.edits(week.start)
    settings = week_settings(copy.settings(), edits)
    form = {"add": f"{day.weekday()}@{at}", "sport": sport.value, "minutes": str(minutes), "workout": workout}
    new = add_session.read(
        settings,
        week,
        schedule,
        week_windows(settings, edits),
        max(0, (today - week.start).days),
        opens_at(site, settings, week),
        form,
        edits.added,
    )
    service.add_session(copy, week, new)
    return proposals.Made(
        f"{new.name}, {new.minutes} min, added on {day:%A} {format_clock(new.start)}",
        asked.added_name(week.start, new),
    )


# What a week looks like to an agent


def _week(site: Site, day: date | None) -> Week:
    week = service.week_at(site.store, monday_of(day or site.today()))
    if week is None:
        raise ValueError("That day isn't in the plan. Read the season for its weeks.")
    return week


def _date(monday: date, day: int) -> str:
    return (monday + timedelta(days=day)).isoformat()


def _round(minutes) -> dict[str, int]:
    return {sport: round(m) for sport, m in minutes.items()}


def _about(week: Week, today: date) -> dict[str, Any]:
    marks = {
        "recovery": week.recovery,
        "test": week.test,
        "race": week.race_week,
        "days_off": week.paused,
    }
    return {
        "week_of": week.start.isoformat(),
        "when": "over" if is_past(week, today) else "now" if week.start == monday_of(today) else "ahead",
        "phase": week.phase.value,
        "hours": round(week.hours, 1),
        "kind": [k for k, on in marks.items() if on],
    }


def _shown(week: Week, schedule: Schedule, today: date, about: bool = True) -> dict[str, Any]:
    say = _unnamed(schedule)
    placed = [(p, False) for p in schedule.placements] + [(p, True) for p in schedule.added]
    placed.sort(key=lambda x: (x[0].day, x[0].start))
    return {
        **(_about(week, today) if about else {}),
        "minutes_by_sport": {sport: m for sport, _, m in sport_minutes(schedule)},
        "sessions": [_session(week.start, p, extra) for p, extra in placed],
        "other_activities": [_event(week.start, f) for f in schedule.fixed if not f.added],
        "left_out": [_left_out(schedule, s, say) for s in schedule.dropped],
    }


def _session(monday: date, p: Placement, extra: bool) -> dict[str, Any]:
    out = {
        "id": p.session.id,
        "name": p.session.name,
        "sport": p.session.sport.value,
        "day": _date(monday, p.day),
        "start": format_clock(p.start),
        "minutes": p.total_minutes,
        "intensity": p.session.intensity.value,
        "indoors": p.indoor,
    }
    if extra:
        out["added_on_top_of_the_plan"] = True
    if p.legs:
        out["on_the_commute"] = True
    return out


def _event(monday: date, f: FixedEvent) -> dict[str, Any]:
    kind = "race" if f.kind is FixedKind.RACE or f.race else "activity" if f.kind is FixedKind.ACTIVITY else "busy"
    return {
        "name": CALENDAR_EVENT if f.calendar else f.label,
        "kind": "busy" if f.calendar else kind,
        "day": _date(monday, f.day),
        "start": format_clock(f.start),
        "minutes": f.minutes,
    }


def _left_out(schedule: Schedule, session, say: Callable[[str], str]) -> dict[str, str]:
    return {"name": session.name, "why": say(schedule.drop_reasons.get(session.id, ""))}


RECOVER = "To recover."


def _changes(store: Store, settings: Settings, week: Week, schedule: Schedule, edits: WeekEdits) -> list[Row]:
    """The changes the app made (`app_changes`), without what the athlete slept, ate or measured in their reasons."""
    edits = edits.model_copy(deep=True)
    for c in edits.changes:
        if c.rule in (Rule.READINESS, Rule.FUELLING):
            c.reason = RECOVER
    weeks = season(settings)
    rows = app_changes(store, settings, week, schedule, edits, weeks)
    if any(c.rule is Rule.FUELLING for c in edits.changes):
        food = [r for r in rows if r.icon == "nutrition" and "; hours held" in r.what]
        edits.changes = [c for c in edits.changes if c.rule is not Rule.FUELLING]
        if food:  # it sets the week's hours: only the hours are said
            held = [replace(r, what=f"Hours held{r.what.split('; hours held')[1]}", why=RECOVER) for r in food]
            other = {r.what for r in rows} - {r.what for r in food}
            rest = app_changes(store, settings, week, schedule, edits, weeks)
            return [r for r in rest if r.what in other] + held
        rows = app_changes(store, settings, week, schedule, edits, weeks)
    return rows


def _unnamed(*schedules: Schedule) -> Callable[[str], str]:
    """Words about the week without the titles of the events on the athlete's own calendars. A title made only of the
    plan's own words ("Run", "Long ride") says nothing of anyone and stays, as the plan's sentences use them too."""
    labels = {f.label.strip() for s in schedules for f in s.fixed if f.calendar}
    words = {x: set(re.findall(r"\w+", x.lower())) for x in labels if x}
    titles = {x for x, said in words.items() if not said or not said <= PLAN_WORDS}

    def say(text: str) -> str:
        for title in sorted(titles, key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(title)}(?!\w)", CALENDAR_EVENT, text, flags=re.IGNORECASE)
        return text

    return say
