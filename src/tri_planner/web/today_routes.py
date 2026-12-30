"""Today (the home page) and a session's details: logging it by hand, linking it to an activity, another version."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..core.settings import STRENGTH_MINUTES, FieldError
from ..planning.activity import Activity, SessionLog
from ..planning.planner import (
    first_minute,
)
from ..planning.week_types import clock
from ..replanning import asked
from ..replanning.service import (
    adapt_after_log,
    after_week_edit,
    athlete_zone,
    extend_break,
    week_schedule,
)
from ..sending import (
    garmin_connect,
    send_workouts,
    session_path,  # noqa: F401  (registers the `sid` path convertor these routes use)
)
from ..training import links
from ..training.feel import picked, read_note
from . import behind_view, break_view, pace_check_view, step_up_view
from . import today as today_page
from .feel_form import read_feel, save_feel
from .review_view import to_read
from .site import Site, to_week


def install(app: FastAPI, site: Site):
    """The routes. Returns what draws Today, for a break ill or injured that was refused (`break_routes`)."""

    def render_today(request: Request, breaking: dict | None = None, **more):
        view = today_page.today_view(site.store, site.today(), site.now(), open_log=more.pop("open_log", None))
        settings = site.store.settings()
        return site.templates.TemplateResponse(
            request,
            "today.html",
            {
                "log_error": None,
                "pace_answered": None,
                "step_answered": None,
                "behind_answered": None,
                **view,
                **more,
                "breaking": {
                    "status": break_view.status(settings, site.today(), view["trained_off"], asked.names(site.store)),
                    "can_start": break_view.can_start(settings, site.today()),
                    "form": None,
                    "activities": break_view.activities(site.store, site.today(), site.now()),
                    **(breaking or {}),
                },
                "break_back": "today",
                "break_page": "/today",
                "review_week": to_read(site.store, site.today()),
            },
            status_code=400 if breaking and (breaking.get("message") or (breaking["form"] or {}).get("error")) else 200,
        )

    @app.get("/")
    def home() -> RedirectResponse:
        if redirect := site.to_setup():
            return redirect
        return RedirectResponse("/today", status_code=303)

    @app.get("/today", response_class=HTMLResponse)
    def today_view(
        request: Request,
        background: BackgroundTasks,
        log: str | None = None,
        error: str | None = None,
        pace: str | None = None,
        step: str | None = None,
        behind: str | None = None,
        opened: str | None = Query(None, alias="break"),
    ):
        """Today. ``log`` opens a session's "Done, but different" form; ``error`` names its field that was refused;
        ``pace`` is the answer just given to a suggested threshold, ``step`` to a bigger set next week,
        ``behind`` to a priority for a sport behind its plan;
        ``break`` opens the form that starts days off ill or injured, or ends them (`break_view.form`)."""
        if redirect := site.to_setup():
            return redirect
        extend_break(site.store, site.today(), site.now(), later=background.add_task)
        shown = break_view.form(site.store.settings(), site.today(), opened)
        refused = site.store.state(pace_check_view.REFUSED_STATE)
        answered = pace_check_view.answered_view(site.store.settings(), pace, site.today(), refused)
        more = {"open_log": log, "log_error": error, "pace_answered": answered}
        more["step_answered"] = step_up_view.answered_view(site.store, site.store.settings(), step, site.today())
        more["behind_answered"] = behind_view.answered_view(site.store, behind, site.today())
        return render_today(request, {"form": shown} if shown else None, **more)

    @app.post("/today/sources-hint/dismiss")
    def dismiss_sources_hint():
        """ "Not now" on Today's "Your plan is ready" banner: it stays hidden."""
        site.store.set_state(today_page.SOURCES_HINT_DISMISSED, site.today().isoformat())
        return RedirectResponse("/today", status_code=303)

    @app.get("/session/{monday}/{session_id:sid}", response_class=HTMLResponse)
    def session_page(
        request: Request,
        monday: date,
        session_id: str,
        back: str | None = Query(None, alias="from"),
        change: bool = False,
        error: str | None = None,
        link: bool = False,
        edit: bool = False,
        feel: bool = False,
    ):
        if redirect := site.to_setup():
            return redirect
        view = today_page.session_view(
            site.store, site.today(), monday, session_id, site.now(), edit_log=change, link_open=link, back=back
        )
        if view is None:
            raise HTTPException(404, "That session is not in the plan.")
        c = view["card"]
        watch = send_workouts.session_card(
            site.store, monday, c.placement, site.today(), site.now(), c.result.status is not None
        )
        key = send_workouts.key_of(monday, session_id)
        day = monday + timedelta(days=c.placement.day)
        connect = garmin_connect.session_button(site.store, key, day, site.now())
        context = {**view, "back": back, "watch": watch, "connect": connect, "log_error": error, "editing": edit}
        context["feel_open"] = feel
        return site.templates.TemplateResponse(request, "session.html", context)

    def log_back(back: str, monday: date, session_id: str) -> str:
        """Where a log goes back to: Today, or the session's own page (with its "from")."""
        page = f"/session/{monday.isoformat()}/{session_id}"
        if back == "today":
            return "/today"
        return back if back in (page, f"{page}?from=today") else page

    @app.post("/session/{monday}/{session_id:sid}/log")
    async def log_session(request: Request, monday: date, session_id: str):
        """Log a session by hand: done as planned, done with its minutes and effort, or skipped. It counts like a
        synced activity, and the rules that change the plan run again (a skipped key session is made up)."""
        form = await request.form()
        back = log_back(str(form.get("back") or ""), monday, session_id)
        now = site.now()
        view = today_page.session_view(site.store, site.today(), monday, session_id, now)
        if view is None:
            raise HTTPException(404, "That session is not in the plan.")
        c = view["card"]
        settings = site.store.settings()
        if not today_page.can_log(
            c, site.today(), today_page.minute_now(settings, site.today(), now, athlete_zone(site.store, now))
        ):
            raise HTTPException(409, "That session can't be logged: it isn't over, or it was synced.")
        how = str(form.get("how") or "")
        minutes, effort, chose = c.minutes, c.planned_effort, False
        # Today's log form has no note: one already written stays.
        note = c.result.log.note if c.result.log is not None else None
        if how == "done":

            def refused(field: str) -> RedirectResponse:
                if back == "/today":
                    return RedirectResponse(f"/today?log={session_id}&error={field}#log-{session_id}", status_code=303)
                joiner = "&" if "?" in back else "?"
                return RedirectResponse(f"{back}{joiner}change=1&error={field}#log", status_code=303)

            text = str(form.get("minutes") or "").strip()
            if not text.isdigit() or not 1 <= int(text) <= 720:
                return refused("minutes")
            minutes = int(text)
            chosen = str(form.get("effort") or "").strip()
            if not chosen.isdigit() or not 1 <= int(chosen) <= 10:
                return refused("effort")
            effort = int(chosen)
            chose = picked(effort, c.result.log, c.planned_effort)
            if "note" in form:
                try:
                    note = read_note(str(form["note"]))
                except ValueError:
                    return refused("note")
        elif how not in ("planned", "skipped"):
            raise HTTPException(400, "Say whether the session was done or skipped.")
        p = c.placement
        start = datetime.combine(c.day, clock(first_minute(p)), tzinfo=settings.zone())
        site.store.save_log(
            SessionLog(
                monday,
                session_id,
                p.session.sport.value,
                p.session.name,
                start,
                "skipped" if how == "skipped" else "done",
                0 if how == "skipped" else minutes,
                None if how == "skipped" else effort,
                now,
                None if how == "skipped" else note,
                chose,
            )
        )
        adapt_after_log(site.store, site.today(), now)
        return RedirectResponse(back, status_code=303)

    @app.post("/session/{monday}/{session_id:sid}/log/remove")
    async def remove_log(request: Request, monday: date, session_id: str):
        """Remove a log by hand (Undo on Today's "You skipped" banner, Remove log on the session's page)."""
        form = await request.form()
        site.store.delete_log(monday, session_id)
        return RedirectResponse(log_back(str(form.get("back") or ""), monday, session_id), status_code=303)

    @app.post("/session/{monday}/{session_id:sid}/feel")
    async def session_felt(request: Request, monday: date, session_id: str):
        """How it felt: the effort and note of a session done with synced activities, saved with each of them (a
        brick's ride and run). A session logged by hand has its own in its log."""
        form = await request.form()
        back = log_back(str(form.get("back") or f"/session/{monday.isoformat()}/{session_id}"), monday, session_id)
        view = today_page.session_view(site.store, site.today(), monday, session_id, site.now())
        if view is None:
            raise HTTPException(404, "That session is not in the plan.")
        result = view["card"].result
        if not result.done or result.log is not None:
            raise HTTPException(409, "Say how it felt once the session is done and synced, or in its log.")
        try:
            feel = read_feel(form)
        except FieldError as e:
            joiner = "&" if "?" in back else "?"
            return RedirectResponse(f"{back}{joiner}feel=1&error={e.field}#feel", status_code=303)
        save_feel(site, result.activities, feel, view["feel"]["shown"])
        return RedirectResponse(f"{back}#feel", status_code=303)

    def linked_activity(value: str, monday: date) -> Activity:
        """The activity a link form names, done in the week of ``monday``."""
        key = links.parse_key(value)
        activity = site.store.activity(*key) if key else None
        if activity is None or not links.in_week(activity, monday, site.store.settings().zone()):
            raise HTTPException(400, "Pick an activity done this week.")
        return activity

    def link_to(monday: date, session_id: str, activity: Activity) -> None:
        week = site.plan_week_of(monday)
        schedule = week_schedule(site.store, week, site.today(), site.now())
        try:
            links.link(site.store, schedule, session_id, activity, site.now())
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        # The rules that change the plan run again: a linked key session is no longer made up.
        adapt_after_log(site.store, site.today(), site.now())

    @app.post("/session/{monday}/{session_id:sid}/link")
    async def link_activity(request: Request, monday: date, session_id: str):
        """Link an activity…: the session counts as done with the activity picked, whatever automatic matching
        would give it (`links`)."""
        form = await request.form()
        back = log_back(str(form.get("back") or ""), monday, session_id)
        link_to(monday, session_id, linked_activity(str(form.get("activity") or ""), monday))
        return RedirectResponse(back, status_code=303)

    @app.post("/session/{monday}/{session_id:sid}/unlink")
    async def unlink_activity(request: Request, monday: date, session_id: str):
        """Unlink: automatic matching takes the session and its activities again."""
        form = await request.form()
        back = str(form.get("back") or "")
        site.store.unlink_session(monday, session_id)
        adapt_after_log(site.store, site.today(), site.now())
        if back == "week":
            return to_week(monday)
        return RedirectResponse(log_back(back, monday, session_id), status_code=303)

    @app.post("/week/{monday}/link")
    async def link_from_week(request: Request, monday: date):
        """Link to a planned session…: an activity that wasn't planned counts for the session picked."""
        form = await request.form()
        session_id = str(form.get("session") or "")
        link_to(monday, session_id, linked_activity(str(form.get("activity") or ""), monday))
        if form.get("back") == "today":
            return RedirectResponse("/today", status_code=303)
        return to_week(monday)

    @app.post("/session/{monday}/{session_id:sid}/change")
    async def change_session(
        request: Request, monday: date, session_id: str, back: str | None = Query(None, alias="from")
    ):
        """Change length or place: a strength session's length and any session's saved place, this week only, kept as
        week edits. A length that leaves the session no room in the week is refused and nothing changes."""
        view = today_page.session_view(site.store, site.today(), monday, session_id, site.now())
        if view is None:
            raise HTTPException(404, "That session is not in the plan.")
        now_form = view["change_form"]
        if now_form is None:
            raise HTTPException(409, "That session can't be changed: it has started, is over, or is away from home.")
        form = await request.form()
        page = f"/session/{monday.isoformat()}/{session_id}"
        query = "?from=today" if back == "today" else ""

        def refused(why: str) -> RedirectResponse:
            joiner = "&" if query else "?"
            return RedirectResponse(f"{page}{query}{joiner}edit=1&error={why}#change", status_code=303)

        before = site.store.edits(monday)
        edits = before.model_copy(deep=True)
        if now_form["strength"] and "minutes" in form:
            text = str(form["minutes"]).strip()
            low, high = STRENGTH_MINUTES
            if not text:
                edits.lengths.pop(session_id, None)
            elif text.isascii() and text.isdigit() and low <= int(text) <= high:
                edits.lengths[session_id] = int(text)
            else:
                return refused("minutes")
        if "place" in form:
            place = str(form["place"])
            if not place:
                edits.places.pop(session_id, None)
            elif any(x.id == place for x in now_form["places"]):
                edits.places[session_id] = place
            else:
                raise HTTPException(400, "Pick one of your saved places.")
        if edits != before:
            site.store.save_edits(monday, edits)
            schedule = after_week_edit(site.store, view["week"], site.today(), site.now())
            if all(p.session.id != session_id for p in schedule.placements):
                site.store.save_edits(monday, before)
                after_week_edit(site.store, view["week"], site.today(), site.now())
                return refused("room")
        return RedirectResponse(f"{page}{query}", status_code=303)

    @app.post("/session/{monday}/{session_id:sid}/version")
    def another_version(monday: date, session_id: str, back: str | None = Query(None, alias="from")):
        """Try another version: the session's next workout version, kept as a week edit; the re-solve that follows
        updates the watch."""
        view = today_page.session_view(site.store, site.today(), monday, session_id, site.now())
        if view is None or view["versions"] is None:
            raise HTTPException(404, "That session has no other version.")
        session = view["card"].placement.session
        edits = site.store.edits(monday)
        edits.variants[session.id] = (session.variant + 1) % view["versions"][1]
        site.store.save_edits(monday, edits)
        after_week_edit(site.store, view["week"], site.today(), site.now())
        query = "?from=today" if back == "today" else ""
        return RedirectResponse(f"/session/{monday.isoformat()}/{session_id}{query}", status_code=303)

    return render_today
