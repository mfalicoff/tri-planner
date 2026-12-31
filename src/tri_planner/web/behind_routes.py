"""The athlete's answers on Today when a sport is behind its plan (`behind_answers`): give it priority for a few weeks,
or keep the plan."""

from __future__ import annotations

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

from ..replanning import behind_answers
from ..replanning.service import NotApplied
from .behind_view import suggestion_view
from .site import Site


def install(app: FastAPI, site: Site) -> None:
    @app.post("/today/behind/{sport}")
    async def answer_behind(request: Request, background: BackgroundTasks, sport: str):
        """``answer`` is use or keep; ``value`` names the priority the page asked about. A page left open since it
        changed or was answered changes nothing: Today shows what stands now."""
        form = await request.form()
        answer = str(form.get("answer") or "")
        if sport not in ("swim", "bike") or answer not in ("use", "keep"):
            raise HTTPException(400, "Say what to do with the suggestion.")
        today = site.today()
        found = behind_answers.suggestion(site.store, today)
        view = suggestion_view(found, today)
        if found is None or view["sport"] != sport or view["value"] != str(form.get("value") or ""):
            return RedirectResponse("/today", status_code=303)
        if answer == "keep":
            behind_answers.decline(site.store, today)
            how = "kept"
        else:
            try:
                fits = behind_answers.accept(site.store, found, today, site.now(), later=background.add_task)
                how = "used" if fits else "no-fit"
            except (ValueError, NotApplied):  # changed since it was asked, or a week can't be solved: nothing changed
                how = "no-fit"
        return RedirectResponse(f"/today?behind={how}-{sport}", status_code=303)
