"""Ill or injured: started, ended and undone from Today and the Week page (`service.start_break`)."""

from __future__ import annotations

from datetime import date

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import RedirectResponse

from .. import service
from ..settings import BREAK_SPORTS, BreakKind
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

    @app.post("/break/undo")
    async def undo(request: Request, background: BackgroundTasks):
        def act(form, later):
            service.undo_break(site.store, site.today(), site.now(), later=later)

        return await change(request, background, "", act)
