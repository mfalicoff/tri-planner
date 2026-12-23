"""Ill or injured: started, ended and undone from Today and the Week page (`service.start_break`), and an other
activity that isn't easy skipped while easing back in (`service.skip_while_easing`), or hidden when it comes from the
athlete's own calendar (`calendar_sync.hide`)."""

from __future__ import annotations

from datetime import date

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import RedirectResponse

from ..core.settings import BREAK_SPORTS, BreakKind
from ..planning.plan import week_for
from ..replanning import calendar_sync, service
from .break_view import form as break_form
from .site import Site, to_week
from .week_page import render_week


def install(app: FastAPI, site: Site, render_today) -> None:
    def week_of(form) -> date | None:
        """The week the card was on, None for Today."""
        try:
            return date.fromisoformat(str(form.get("back") or ""))
        except ValueError:
            return None

    async def change(request: Request, background: BackgroundTasks, which: str, act) -> object:
        form = await request.form()
        monday = week_of(form)
        try:
            act(form, background.add_task)
        except (ValueError, service.NotApplied) as e:
            message = "That didn't work, so nothing changed. Try again." if not isinstance(e, ValueError) else str(e)
            posted = {
                "kind": str(form.get("kind") or "ill"),
                "day": str(form.get("day") or ""),
                "sports": [s for s in BREAK_SPORTS if form.get(f"sport_{s}")],
            }
            settings = site.store.settings()
            shown = break_form(settings, site.today(), which, posted, message)
            refused = {"form": shown, "message": "" if shown else message}
            if monday is not None:
                return render_week(site, request, monday, {}, breaking=refused)
            return render_today(request, breaking=refused)
        return to_week(monday) if monday is not None else RedirectResponse("/today", status_code=303)

    def day_of(form) -> date:
        try:
            return date.fromisoformat(str(form.get("day") or ""))
        except ValueError:
            raise ValueError("Pick a day.") from None

    @app.post("/break/start")
    async def start(request: Request, background: BackgroundTasks):
        def act(form, later):
            kind = str(form.get("kind") or "")
            if kind not in set(BreakKind):
                raise ValueError("Say whether you're ill or injured.")
            sports = [s for s in BREAK_SPORTS if form.get(f"sport_{s}")]
            if kind == BreakKind.INJURED and not sports:
                raise ValueError("Pick at least one sport the injury keeps you from.")
            service.start_break(
                site.store, BreakKind(kind), day_of(form), sports, site.today(), site.now(), later=later
            )

        return await change(request, background, "start", act)

    @app.post("/break/end")
    async def end(request: Request, background: BackgroundTasks):
        def act(form, later):
            service.end_break(site.store, day_of(form), site.today(), site.now(), later=later)

        return await change(request, background, "end", act)

    @app.post("/break/skip-activity")
    async def skip_activity(request: Request, background: BackgroundTasks):
        """Skip an other activity that isn't easy while easing back in (`service.skip_while_easing`)."""

        def act(form, later):
            gone = ValueError("That activity is over, or isn't in your week any more.")
            try:
                week = week_for(site.store.settings(), date.fromisoformat(str(form.get("week") or "")))
                weekday = int(str(form.get("weekday") or ""))
            except ValueError:
                raise gone from None
            if week is None:
                raise gone
            activity, start = str(form.get("activity") or ""), str(form.get("start") or "")
            service.skip_while_easing(site.store, week, activity, weekday, start, site.today(), site.now())

        return await change(request, background, "", act)

    @app.post("/break/hide-event")
    async def hide_event(request: Request, background: BackgroundTasks):
        """Hide an activity from the athlete's calendar that isn't easy while easing back in: that day's only, with
        Undo under Changes the app made (`calendar_sync.hide`)."""

        def act(form, later):
            gone = ValueError("That event is over, or isn't in your week any more.")
            try:
                week = week_for(site.store.settings(), date.fromisoformat(str(form.get("week") or "")))
            except ValueError:
                raise gone from None
            key, today, now = str(form.get("event") or ""), site.today(), site.now()
            if week is None or not key:
                raise gone
            if all(f.calendar != key for f in service.not_easy_ahead(site.store, week, today, now)):
                raise gone
            calendar_sync.hide(site.store, week, key, False, today, now)

        return await change(request, background, "", act)

    @app.post("/break/undo")
    async def undo(request: Request, background: BackgroundTasks):
        def act(form, later):
            service.undo_break(site.store, site.today(), site.now(), later=later)

        return await change(request, background, "", act)
