"""An activity's own page: the stats of a finished workout, planned or not."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..core.settings import FieldError
from ..planning.activity import activity_time, local_day
from ..replanning.service import season_with, week_schedule
from ..training import links, load, workout_stats
from ..training.feel import feel_of
from .feel_form import read_feel, save_feel
from .site import Site
from .time_grid import clock_text
from .today import SOURCE_LABELS, actuals_for, day_label, feel_view, session_href


def activity_url(source: str, source_id: str) -> str:
    return f"/activity/{quote(source, safe='')}/{quote(source_id)}"


def install(app: FastAPI, site: Site) -> None:
    @app.get("/activity/{source}/{source_id:path}", response_class=HTMLResponse)
    def activity_page(request: Request, source: str, source_id: str, feel: bool = False, error: str | None = None):
        if redirect := site.to_setup():
            return redirect
        activity = site.store.activity(source, source_id)
        if activity is None:
            raise HTTPException(404, "That activity isn't here: it may have been deleted.")
        settings, today = site.store.settings(), site.today()
        load.read_fits(site.store, [activity])  # the watch's effort, before the job got to this file
        tz = settings.zone()
        day, start = local_day(activity, tz), activity_time(activity, tz)
        monday = day - timedelta(days=day.weekday())
        begin = start.hour * 60 + start.minute
        end = (begin + round(activity.duration_s / 60)) % (24 * 60)
        found = season_with(site.store, monday)
        week = next((w for w in found[1] if w.start == monday), None) if found else None
        session, unplanned = None, False
        if week is not None:
            schedule = week_schedule(site.store, week, today, site.now())
            actuals = actuals_for(site.store, schedule, today)
            key = links.activity_key(activity)
            unplanned = any(links.activity_key(u.activity) == key for u in actuals.unplanned)
            for p in schedule.placements:
                if any(links.activity_key(a) == key for a in actuals.session(p).activities):
                    session = {"href": session_href(monday, p), "name": p.session.name}
        # Done for a session, how it felt is on the session's page: a brick's ride and run have one effort.
        page = activity_url(source, source_id)
        felt = None if session else feel_view(feel_of(site.store, activity, tz), page, f"{page}/feel")
        week_url = f"/week/{monday.isoformat()}"
        return site.templates.TemplateResponse(
            request,
            "activity.html",
            {
                "name": links.activity_name(activity),
                "word": links.sport_word(activity),
                "day": day_label(day),
                "times": f"{clock_text(begin)}–{clock_text(end)}",
                "source": SOURCE_LABELS.get(source, f"From {source.title()}"),
                "stats": workout_stats.stats(site.store, activity, settings),
                "session": session,
                "feel": felt,
                "feel_open": feel,
                "error": error,
                "unplanned": unplanned,
                "back": {"href": week_url, "label": f"Week {week.number}"}
                if week is not None
                else {"href": "/week", "label": "Week"},
                "link": f"{week_url}?link={links.activity_key(activity)}#link" if unplanned else None,
            },
        )

    @app.post("/activity/{source}/{source_id:path}/feel")
    async def activity_felt(request: Request, source: str, source_id: str):
        """How it felt: the effort and note of an activity on a page of its own."""
        activity = site.store.activity(source, source_id)
        if activity is None:
            raise HTTPException(404, "That activity isn't here: it may have been deleted.")
        page = activity_url(source, source_id)
        try:
            feel = read_feel(await request.form())
        except FieldError as e:
            return RedirectResponse(f"{page}?feel=1&error={e.field}#feel", status_code=303)
        load.read_fits(site.store, [activity])
        shown = feel_of(site.store, activity, site.store.settings().zone())
        save_feel(site, [activity], feel, shown)
        return RedirectResponse(f"{page}#feel", status_code=303)
