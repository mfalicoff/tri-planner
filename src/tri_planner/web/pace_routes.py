"""The athlete's answers to a suggested threshold on Today (`pace_check`): use it, keep the current one, or test."""

from __future__ import annotations

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

from ..planning import plans
from ..planning.sessions import Sport
from ..replanning import pace_answers
from ..replanning.service import NotApplied
from ..training import pace_check
from . import pace_check_view
from .site import Site


def install(app: FastAPI, site: Site) -> None:
    @app.post("/today/pace/{sport}")
    async def answer_pace(request: Request, sport: str, background: BackgroundTasks):
        """``answer`` is use, keep, test or seen; ``value`` the threshold the page suggested. A page left open since
        the suggestion changed or was answered changes nothing: Today shows what stands now."""
        form = await request.form()
        answer = str(form.get("answer") or "")
        if sport not in {s.value for s in pace_check.FIELDS} or answer not in ("use", "keep", "test", "seen"):
            raise HTTPException(400, "Say what to do with the suggestion.")
        today, now, which = site.today(), site.now(), Sport(sport)
        if answer == "seen":
            pace_answers.seen(site.store, which, today)
            return RedirectResponse("/today", status_code=303)
        found = pace_check.suggestion(site.store, which, today)
        if found is None or str(form.get("value") or "") != str(found.value):
            return RedirectResponse("/today", status_code=303)
        if answer == "use":
            try:
                pace_answers.use(site.store, found, today, now, later=background.add_task)
                how = "used"
            except NotApplied:
                how = "failed"
            except plans.Refused as e:
                # With several plans, a threshold that leaves one without room in the weekly hours: Today says why.
                site.store.set_state(pace_check_view.REFUSED_STATE, str(e))
                how = "refused"
        elif answer == "keep":
            pace_answers.keep(site.store, which, today)
            how = "kept"
        else:
            how = "test" if pace_answers.ask_for_test(site.store, which, today, now) else "no-test"
        return RedirectResponse(f"/today?pace={how}-{sport}", status_code=303)
