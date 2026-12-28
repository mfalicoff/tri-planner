"""The Week page's routes: the page, its planner details, and every edit, decision and draft posted from it."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import ValidationError

from ..core.settings import (
    DAY_NAMES,
    Settings,
    parse_clock,
)
from ..planning import planner_details
from ..planning.plan import is_past, season
from ..planning.planner import (
    BlockedTime,
    Occurrence,
    WeekEdits,
    adjusted_week,
    occurrences_for,
    week_settings,
    week_windows,
)
from ..planning.sessions import Week, monday_of
from ..planning.week_types import Schedule
from ..replanning import calendar_sync
from ..replanning import draft as drafts
from ..replanning.draft import skip_session
from ..replanning.service import (
    accept_all,
    after_week_edit,
    choose,
    extend_break,
    places_of,
    rearrange,
    remove_added,
    reset_week,
    undo,
    undo_choice,
    week_schedule,
)
from ..replanning.service import (
    add_session as add_added,
)
from ..sending import session_path  # noqa: F401  (registers the `sid` path convertor these routes use)
from ..training import links
from ..training.matching import actuals_for
from . import add_session
from .away_form import remove_away, set_away
from .hours_form import HOURS_FORM, set_week_hours, undo_place
from .site import Site, to_week
from .week_page import WEEK_VIEW, opens_at, render_week
from .windows_form import EDITOR_FORMS, WeekRejected, _undo_day_windows, field_named, same_days, set_day_windows
from .words import DAY_FULL_NAMES, week_dates


def install(app: FastAPI, site: Site) -> None:
    @app.get("/week")
    def this_week() -> RedirectResponse:
        if redirect := site.to_setup():
            return redirect
        weeks = season(site.store.settings())
        current = monday_of(site.today())
        current = min(max(current, weeks[0].start), weeks[-1].start)
        return to_week(current)

    @app.get("/week/{monday}", response_class=HTMLResponse)
    def week_page(request: Request, monday: date, background: BackgroundTasks):
        if redirect := site.to_setup():
            return redirect
        if monday.weekday() != 0:
            return to_week(monday_of(monday))
        extend_break(site.store, site.today(), site.now(), later=background.add_task)
        response = render_week(site, request, monday, request.query_params)
        if (view := request.query_params.get("view")) in ("list", "calendar"):
            response.set_cookie(WEEK_VIEW, view, max_age=365 * 24 * 3600, path="/week", samesite="lax", httponly=True)
        return response

    def details_of(monday: date) -> tuple[Week, Schedule, dict | None]:
        """A week's stored planner details with the week's place in the season (`planner_details.week_words`)."""
        settings = site.store.settings()
        week = site.plan_week_of(monday)
        schedule = week_schedule(site.store, week, site.today(), site.now())
        details = site.store.planner_details(monday)
        if details is not None and details.get("version") != planner_details.VERSION:
            details = None
        if details is not None:
            weeks = season(settings)
            target = adjusted_week(week, site.store.edits(monday)).hours
            details["week"] = planner_details.week_words(settings, week, target, len(weeks))
            actuals = actuals_for(site.store, schedule, site.today())
            linked = {
                p.session.id: " and ".join(links.activity_name(a) for a in actuals.session(p).activities)
                for p in schedule.placements
                if actuals.session(p).linked
            }
            planner_details.mark_linked(details, linked)
            planner_details.mark_skipped(details, site.store.edits(monday).choices)
        return week, schedule, details

    @app.get("/week/{monday}/details", response_class=HTMLResponse)
    def planner_details_page(request: Request, monday: date):
        """Planner details: why the week is as it is (`planner_details.py`), with "Show planner details" on."""
        if redirect := site.to_setup():
            return redirect
        if monday.weekday() != 0:
            return RedirectResponse(f"/week/{monday_of(monday).isoformat()}/details", status_code=303)
        if not site.store.settings().show_planner_details:
            return to_week(monday)
        week, schedule, details = details_of(monday)
        dates = [monday + timedelta(days=i) for i in range(7)]
        context = {
            "week": week,
            "details": details,
            "text": planner_details.text(details, f"Week {week.number}") if details else "",
            "week_dates": week_dates(dates[0], dates[6], site.today().year),
            "over": is_past(week, site.today()),
            "day_names": DAY_NAMES,
            "day_full": DAY_FULL_NAMES,
        }
        return site.templates.TemplateResponse(request, "planner_details.html", context)

    @app.get("/week/{monday}/details.txt")
    def planner_details_text(monday: date):
        if not site.store.settings().show_planner_details:
            raise HTTPException(404)
        week, _, details = details_of(monday_of(monday))
        if details is None:
            raise HTTPException(404)
        name = f"planner-details-week-{week.number}.txt"
        return PlainTextResponse(
            planner_details.text(details, f"Week {week.number}"),
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/week/{monday}/details.json")
    def planner_details_json(monday: date):
        if not site.store.settings().show_planner_details:
            raise HTTPException(404)
        week, _, details = details_of(monday_of(monday))
        if details is None:
            raise HTTPException(404)
        name = f"planner-details-week-{week.number}.json"
        return JSONResponse(details, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def edit_week(
        monday: date,
        change: Callable[[WeekEdits, Settings, dict], None],
        request: Request,
        forms: tuple[str, ...] = (),
        params: dict | None = None,
    ):
        """Applies `change` to the week's edits and re-plans. A change that is refused saves nothing: the Week page
        comes back (with `params` as its query) and the `forms` it came from hold what was posted, the error next to
        its field."""
        week = site.open_week_of(monday)
        posted = await request.form()
        settings = site.store.settings()
        edits = site.store.edits(monday)
        try:
            change(edits, settings, dict(posted))
        except (ValueError, ValidationError, KeyError) as e:
            return render_week(site, request, monday, params or {}, WeekRejected.of(e, forms), posted)
        site.store.save_edits(monday, edits)
        after_week_edit(site.store, week, site.today(), site.now())
        return to_week(monday)

    @app.post("/week/{monday}/decide/accept-all")
    async def decide_accept_all(request: Request, monday: date):
        """Accept all as planned: every open decision kept where it is (`service.accept_all`)."""
        week = site.open_week_of(monday)
        try:
            accept_all(site.store, week, site.today(), site.now())
        except ValueError as e:
            if str(e) == "no such decision":
                return to_week(monday, "decided")
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/decide/{session_id:sid}")
    async def decide(request: Request, monday: date, session_id: str):
        """The athlete's answer to a decision (Your call): keep, move:<n>, free:<n> or skip (`service.choose`)."""
        week = site.open_week_of(monday)
        form = await request.form()
        kind, _, index = str(form.get("choice") or "").partition(":")
        if kind not in ("keep", "move", "free", "skip") or (index and not index.isdigit()):
            return refused(request, monday, ValueError("Pick what happens to the session."), {"decide": session_id})
        try:
            choose(site.store, week, session_id, kind, site.today(), site.now(), int(index) if index else None)
        except ValueError as e:
            if str(e) in ("no such decision", "no such choice"):
                return to_week(monday, "decided")
            return refused(request, monday, e)
        if form.get("back") == "today":
            return RedirectResponse("/today", status_code=303)
        return to_week(monday)

    @app.post("/week/{monday}/rearrange")
    async def rearrange_week(request: Request, monday: date):
        """Let the planner rearrange this week: every keep comes off, with Undo (`service.rearrange`)."""
        week = site.open_week_of(monday)
        try:
            rearrange(site.store, week, site.today(), site.now())
        except ValueError as e:
            if str(e) == "nothing kept":
                return to_week(monday, "rearranged")
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/reset")
    async def reset_whole_week(request: Request, monday: date):
        """Reset this week: everything the athlete changed comes off, with Undo (`service.reset_week`)."""
        week = site.open_week_of(monday)
        try:
            reset_week(site.store, week, site.today(), site.now())
        except ValueError as e:
            if str(e) == "nothing to reset":
                return to_week(monday, "reset")
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/sessions/{session_id:sid}/skip")
    async def skip_week_session(request: Request, monday: date, session_id: str):
        """Skip a session this week from its "…" (`draft.skip_session`); Undo is its row under Changes."""
        week = site.open_week_of(monday)
        try:
            skip_session(site.store, week, session_id, site.today(), site.now())
        except ValueError as e:
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/choices/{index}/undo")
    async def undo_decision(request: Request, monday: date, index: int):
        """Undo an answer to a decision: the session goes back to the planner (`service.undo_choice`)."""
        week = site.open_week_of(monday)
        try:
            undo_choice(site.store, week, index, site.today(), site.now())
        except ValueError as e:
            if str(e) == "no such change":
                return to_week(monday, "undone")
            return refused(request, monday, e)
        return to_week(monday)

    def refused(request: Request, monday: date, e: Exception, params: dict | None = None):
        """The Week page again, the reason the action was refused at its top."""
        site.plan_week_of(monday)
        return render_week(site, request, monday, params or {}, WeekRejected.of(e))

    def known_activity(settings: Settings, activity_id: str) -> str:
        if settings.activity(activity_id) is None:
            raise ValueError("no such activity")
        return activity_id

    @app.post("/week/{monday}/activities/add")
    async def add_activity(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            current = occurrences_for(settings, edits)
            with field_named("activity"):
                activity = known_activity(settings, str(form.get("activity") or ""))
            with field_named("weekday"):
                weekday = int(str(form.get("weekday")))
            with field_named("start"):
                start = parse_clock(str(form.get("start") or ""))
            with field_named("minutes"):
                minutes = int(str(form["minutes"])) if form.get("minutes") else None
                current.append(Occurrence(activity=activity, weekday=weekday, start=start, minutes=minutes))
            edits.activities = current

        return await edit_week(monday, change, request, forms=("add-activity",))

    @app.post("/week/{monday}/activities/{index}/remove")
    async def remove_activity(request: Request, monday: date, index: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            current = occurrences_for(settings, edits)
            if not 0 <= index < len(current):
                raise ValueError("no such activity this week")
            del current[index]
            edits.activities = current

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/activities/restore")
    async def restore_activity(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            wanted = Occurrence(
                activity=known_activity(settings, str(form["activity"])),
                weekday=int(form["weekday"]),
                start=parse_clock(str(form["start"])),
            )
            current = occurrences_for(settings, edits)
            if not any(wanted.same_time(o) for o in current):
                current.append(wanted)
            edits.activities = current

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/activities/reset")
    async def reset_activities(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            edits.activities = None

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/blocked/add")
    async def add_blocked(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            with field_named("weekday"):
                weekday = int(str(form.get("weekday")))
            with field_named("start"):
                start = parse_clock(str(form.get("start") or ""))
            with field_named("end"):
                end = parse_clock(str(form.get("end") or ""))
                edits.blocked.append(BlockedTime(weekday=weekday, start=start, end=end))

        return await edit_week(monday, change, request, forms=("add-blocked",))

    @app.post("/week/{monday}/blocked/{index}/remove")
    async def remove_blocked(request: Request, monday: date, index: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if not 0 <= index < len(edits.blocked):
                raise ValueError("no such blocked time")
            del edits.blocked[index]

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/added")
    async def add_session_route(request: Request, monday: date):
        """Add a session on top of the plan (the dialog `add_session.py` draws). Nothing is re-planned."""
        week = site.open_week_of(monday)
        form = await request.form()
        settings = week_settings(site.store.settings(), site.store.edits(monday))
        edits = site.store.edits(monday)
        schedule = week_schedule(site.store, week, site.today(), site.now())
        first_open = max(0, (site.today() - monday).days)
        try:
            if site.store.draft(monday) is not None:
                raise ValueError("Apply or discard the draft first: a session is added to the week itself.")
            session = add_session.read(
                settings,
                week,
                schedule,
                week_windows(settings, edits),
                first_open,
                opens_at(site, settings, week),
                form,
                edits.added,
            )
        except (ValueError, ValidationError) as e:
            message = (
                str(e) if isinstance(e, ValueError) and not isinstance(e, ValidationError) else "Check the workout."
            )
            return render_week(site, request, monday, form, add_error=message)
        add_added(site.store, week, session)
        return RedirectResponse(f"/week/{monday.isoformat()}?on={session.weekday}", status_code=303)

    @app.post("/week/{monday}/added/{added_id}/remove")
    async def remove_added_route(request: Request, monday: date, added_id: str):
        week = site.open_week_of(monday)
        remove_added(site.store, week, added_id)
        return to_week(monday)

    @app.post("/week/{monday}/windows/{day}")
    async def change_windows(request: Request, monday: date, day: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if not 0 <= day <= 6:
                raise ValueError("no such day")
            also = same_days(edits, day, form, max(0, (site.today() - monday).days))
            set_day_windows(settings, edits, day, form, also)

        return await edit_week(monday, change, request, forms=EDITOR_FORMS, params={"edit": str(day)})

    @app.post("/week/{monday}/windows/{day}/undo")
    async def undo_windows(request: Request, monday: date, day: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if day not in edits.windows:
                raise ValueError("no change to undo")
            group = edits.window_group(day)  # one change on several days: Undo restores every day it touched
            for d in group:
                _undo_day_windows(edits, d)
            edits.ungroup(set(group))

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/hours")
    async def change_hours(request: Request, monday: date):
        """A place's opening hours on single days of this week, any number of days and places in one save
        (`hours_form.set_week_hours`); the week is planned again around them."""

        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            first_open = max(0, (site.today() - monday).days)
            set_week_hours(settings, edits, form, first_open, site.store.schedule(monday))

        return await edit_week(monday, change, request, forms=(HOURS_FORM,), params={"hours": "1"})

    @app.post("/week/{monday}/hours/{place}/undo")
    async def undo_hours(request: Request, monday: date, place: str):
        """A place's usual hours back. With no place's hours changed any more, the week is solved around where each
        session was before the first change, so what it moved goes back."""
        week = site.open_week_of(monday)
        edits = site.store.edits(monday)
        first_open = max(0, (site.today() - monday).days)
        try:
            was = undo_place(edits, place, first_open)
        except ValueError:  # undone already, in another tab
            return to_week(monday, "undone")
        site.store.save_edits(monday, edits)
        before = {k.session: k.pin for k in was or [] if k.weekday >= first_open}
        after_week_edit(site.store, week, site.today(), site.now(), previous=places_of(before), hold=before)
        return to_week(monday)

    @app.post("/week/{monday}/commute/{day}/keep")
    async def keep_commute(request: Request, monday: date, day: int):
        """Undo "no commute" on a day whose usual windows were all changed: the commute stays that day."""

        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if day not in edits.windows_off_commute(settings):
                raise ValueError("no change to undo")
            edits.commute_kept = sorted([*edits.commute_kept, day])

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/away/{day}")
    async def change_away(request: Request, monday: date, day: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            set_away(settings, edits, day, form, max(0, (site.today() - monday).days), site.store.schedule(monday))

        params = {"edit": str(day), "away": "1"}
        return await edit_week(monday, change, request, forms=EDITOR_FORMS, params=params)

    @app.post("/week/{monday}/away/{day}/undo")
    async def undo_away(request: Request, monday: date, day: int):
        """No longer away: the days as they were before the trip, and the week solved around where each session
        was before it, so sessions the trip didn't need to move (tests especially) don't trade days."""
        week = site.open_week_of(monday)
        edits = site.store.edits(monday)
        away = remove_away(edits, day)
        if away is None:  # undone already, in another tab
            return to_week(monday, "undone")
        site.store.save_edits(monday, edits)
        first_open = max(0, (site.today() - monday).days)
        before = {k.session: k.pin for k in away.placed_before if k.weekday >= first_open}
        after_week_edit(site.store, week, site.today(), site.now(), previous=places_of(before), hold=before)
        return to_week(monday)

    @app.post("/week/{monday}/away/swap/{session_id:sid}/undo")
    async def undo_swap(request: Request, monday: date, session_id: str):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if not edits.away:
                raise ValueError("not away this week")
            if session_id not in edits.unswapped:
                edits.unswapped = [*edits.unswapped, session_id]

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/changes/{key:path}/undo")
    async def undo_change(request: Request, monday: date, key: str):
        week = site.open_week_of(monday)
        form = await request.form()
        try:
            undo(site.store, week, key, site.today(), site.now())
        except ValueError as e:
            if str(e) == "no such change":  # undone already, in another tab
                return to_week(monday, "undone")
            return refused(request, monday, e)
        if form.get("back") == "today":
            return RedirectResponse("/today", status_code=303)
        return to_week(monday)

    @app.post("/week/{monday}/calendar/{key}/hide")
    async def hide_event(request: Request, monday: date, key: str):
        """Hide an event from the athlete's calendar, or with ``series`` every occurrence of a repeating one: the
        weeks it was in are planned without it (`calendar_sync.hide`)."""
        week = site.open_week_of(monday)
        series = (await request.form()).get("series") == "1"
        try:
            calendar_sync.hide(site.store, week, key, series, site.today(), site.now())
        except calendar_sync.CantHide as e:
            return refused(request, monday, e)
        return to_week(monday, "hidden")

    @app.post("/week/{monday}/calendar/{key}/show")
    async def show_event(request: Request, monday: date, key: str):
        """Show again, and Undo of Hide."""
        week = site.open_week_of(monday)
        try:
            calendar_sync.show(site.store, week, key, site.today(), site.now())
        except calendar_sync.CantHide as e:
            return refused(request, monday, e)
        return to_week(monday, "shown")

    @app.post("/week/{monday}/commute/{day}/skip")
    async def skip_commute(request: Request, monday: date, day: int):
        """Skip commute today: the day's session goes whole into a window. Undo is a row under Changes."""
        week = site.open_week_of(monday)
        form = await request.form()
        if not 0 <= day <= 6 or site.store.settings().commute is None:
            return refused(request, monday, ValueError("There is no commute that day."))
        edits = site.store.edits(monday)
        if day not in edits.commute_off:
            edits.commute_off = sorted([*edits.commute_off, day])
            # The sessions on that day's commute: they go into a window, and the change names them.
            schedule = site.store.schedule(monday)
            on_legs = [p.session.id for p in (schedule.placements if schedule else []) if p.day == day and p.legs]
            if on_legs:
                edits.commute_skipped[day] = on_legs
            site.store.save_edits(monday, edits)
            after_week_edit(site.store, week, site.today(), site.now())
        back = form.get("back")
        if back == "today":
            return RedirectResponse("/today", status_code=303)
        if isinstance(back, str) and back.startswith("/session/"):
            return RedirectResponse(back, status_code=303)
        return to_week(monday)

    def to_draft(monday: date) -> RedirectResponse:
        return RedirectResponse(f"/week/{monday.isoformat()}#draft", status_code=303)

    async def draft_action(
        request: Request, monday: date, action: Callable[[Week], object], params: dict | None = None
    ):
        """Changes the draft; refused, the Week page comes back (Move… open, with `params`) with the reason."""
        week = site.open_week_of(monday)
        try:
            action(week)
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        except ValueError as e:
            return refused(request, monday, e, params)
        return to_draft(monday)

    def posted_id(form, name: str = "draft") -> str | None:
        """The draft a form was posted from (`Draft.id`), or None from a form that doesn't say."""
        value = str(form.get(name) or "")
        return value or None

    @app.post("/week/{monday}/draft/move")
    async def draft_move(request: Request, monday: date):
        form = await request.form()
        where = str(form.get("where", ""))
        key = str(form.get("key", ""))
        try:
            # A time ("Evening@17:15", or a drop's window and start) or a place before or after what is there.
            at = str(form.get("start", ""))
            if "@" in where:
                window, at = where.rsplit("@", 1)
                position = "0"
            else:
                window, position = (
                    where.rsplit("|", 1) if where else (str(form["window"]), str(form.get("position", 0)))
                )
            day, pos = int(str(form["day"])), int(position)
            start = parse_clock(at) if at else None
        except (KeyError, ValueError):
            chosen = str(form.get("day", ""))
            params = {"move": key, **({"day": chosen} if chosen else {})}
            return refused(request, monday, ValueError("Choose a day and a time."), params)

        def move(week: Week) -> object:
            opens = opens_at(site, site.store.settings(), week)
            return drafts.move(site.store, week, site.today(), key, day, window, pos, opens, site.now(), start)

        return await draft_action(request, monday, move, {"move": key, "day": str(day)})

    @app.post("/week/{monday}/draft/moves/{index}/undo")
    async def draft_undo_move(request: Request, monday: date, index: int):
        form = await request.form()
        draft_id, key = posted_id(form), posted_id(form, "key")
        return await draft_action(
            request,
            monday,
            lambda week: drafts.undo_move(site.store, week, site.today(), index, site.now(), draft_id, key),
        )

    @app.post("/week/{monday}/draft/reset")
    async def draft_reset(request: Request, monday: date):
        draft_id = posted_id(await request.form())
        return await draft_action(
            request, monday, lambda week: drafts.reset(site.store, week, site.today(), site.now(), draft_id)
        )

    @app.post("/week/{monday}/draft/apply")
    async def draft_apply(request: Request, monday: date):
        week = site.open_week_of(monday)
        draft_id = posted_id(await request.form())
        try:
            drafts.apply(site.store, week, site.today(), site.now(), draft_id)
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        except ValueError as e:
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/draft/discard")
    async def draft_discard(request: Request, monday: date):
        week = site.open_week_of(monday)
        try:
            drafts.discard(site.store, week, posted_id(await request.form()))
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        return to_week(monday)

    @app.post("/week/{monday}/applied/{index}/undo")
    async def undo_applied(request: Request, monday: date, index: int):
        week = site.open_week_of(monday)
        draft_id = posted_id(await request.form())
        try:
            drafts.undo_apply(site.store, week, site.today(), index, site.now(), draft_id)
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        except ValueError as e:
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/resolve")
    async def resolve(request: Request, monday: date):
        return await edit_week(monday, lambda edits, settings, form: None, request)
