"""The race-day plan page: the race in one place, from race week (`race_view.py`), and its edits: the start time, the
transition steps, the checklist and its ticks (`race_plan.py`)."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from ..core.settings import parse_clock
from ..planning.plan import season
from ..planning.races import has_race, race_type
from ..replanning.service import ensure_solved
from ..storage import race_plan_saved
from ..training import race_plan
from .race_view import page
from .site import Site
from .today import long_date


def install(app: FastAPI, site: Site) -> None:
    def show(
        request: Request,
        edit: str | None = None,
        error: str | None = None,
        typed: dict[str, str] | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        """The page; ``edit`` is the part whose lists are open, and ``typed`` what a refused form held."""
        settings, today = site.store.settings(), site.today()
        if not has_race(settings):
            # A plan for a habit or a time ends on its last day without a race: there is no race day to plan.
            raise HTTPException(status_code=404)
        opens = race_plan.opens_on(settings.race_date)
        if today < opens:
            context = {"settings": settings, "opens": long_date(opens), "race_day": long_date(settings.race_date)}
            return site.templates.TemplateResponse(request, "race.html", context, status_code=status)
        ensure_solved(site.store, today, now=site.now())
        view = page(site.store, race_type(settings), season(settings), today, site.now())
        context = {**view, "opens": None, "edit": edit, "error": error, "typed": typed or {}}
        return site.templates.TemplateResponse(request, "race.html", context, status_code=status)

    @app.get("/race", response_class=HTMLResponse)
    def race_page(request: Request, edit: str | None = None):
        if redirect := site.to_setup():
            return redirect
        return show(request, edit if edit in race_plan.PARTS else None)

    @app.post("/race/start")
    async def save_start(request: Request):
        """The race's start time; empty clears it."""
        text = str((await request.form()).get("start") or "").strip()
        try:
            start = parse_clock(text) if text else None
        except ValueError as e:
            return show(request, error=str(e), typed={"start": text}, status=400)
        saved = race_plan_saved.load(site.store, site.store.settings().race_date)
        race_plan_saved.save(site.store, saved.model_copy(update={"start": start}))
        return RedirectResponse("/race", status_code=303)

    @app.post("/race/lists/{part}")
    async def save_lists(request: Request, part: str):
        """The transition steps or the checklist as typed, a line each; ``suggested`` puts the suggested ones back."""
        if part not in race_plan.PARTS:
            raise HTTPException(404, "The race-day plan has no such list.")
        form = await request.form()
        settings = site.store.settings()
        saved = race_plan_saved.load(site.store, settings.race_date)
        shown = race_plan.sections(part, race_type(settings), saved)
        if form.get("suggested"):
            typed = {s.key: list(s.suggested) for s in shown}
        else:
            text = {s.key: str(form[s.key]) for s in shown if s.key in form}
            try:
                typed = {key: race_plan.items_of(value) for key, value in text.items()}
            except race_plan.ListError as e:
                return show(request, part, str(e), text, 400)
        race_plan_saved.save(site.store, race_plan.with_lists(saved, shown, typed))
        return RedirectResponse(f"/race#{part}", status_code=303)

    @app.post("/race/ticks")
    async def save_ticks(request: Request):
        """What is ticked on the checklist, all of it. ``static/race.js`` posts it at each tick and stays there."""
        form = await request.form()
        settings = site.store.settings()
        saved = race_plan_saved.load(site.store, settings.race_date)
        listed = [
            race_plan.tick_key(s.key, item) for s in race_plan.checklist(race_type(settings), saved) for item in s.items
        ]
        ticked = set(form.getlist("tick"))
        race_plan_saved.save(site.store, saved.model_copy(update={"ticked": [k for k in listed if k in ticked]}))
        if form.get("quiet"):
            return Response(status_code=204)
        return RedirectResponse("/race#checklist", status_code=303)
