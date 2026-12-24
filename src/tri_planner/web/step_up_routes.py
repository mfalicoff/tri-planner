"""The athlete's answers to a bigger hard set next week on Today (`step_up_answers`): do it, or keep the week."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

from ..planning.sessions import Sport
from ..replanning import step_up_answers
from .site import Site
from .step_up_view import SESSION, suggestion_view


def install(app: FastAPI, site: Site) -> None:
    @app.post("/today/step-up/{sport}")
    async def answer_step_up(request: Request, sport: str):
        """``answer`` is use or keep; ``value`` names the step up the page asked about. A page left open since it
        changed or was answered changes nothing: Today shows what stands now."""
        form = await request.form()
        answer = str(form.get("answer") or "")
        if sport not in {s.value for s in SESSION} or answer not in ("use", "keep"):
            raise HTTPException(400, "Say what to do with the suggestion.")
        today = site.today()
        found = step_up_answers.suggestion(site.store, today)
        asked = str(form.get("value") or "")
        if (
            found is None
            or found.sport is not Sport(sport)
            or suggestion_view(site.store.settings(), found)["value"] != asked
        ):
            return RedirectResponse("/today", status_code=303)
        if answer == "keep":
            step_up_answers.decline(site.store, found.sport, today)
            how = "kept"
        else:
            how = "used" if step_up_answers.accept(site.store, found, today, site.now()) else "no-fit"
        return RedirectResponse(f"/today?step={how}-{sport}", status_code=303)
