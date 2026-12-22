"""An activity's own page: the stats of a finished workout, planned or not."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from .. import links, workout_stats
from ..matching import activity_time, local_day
from ..service import season_with, week_schedule
from ..time_grid import clock_text
from ..today import SOURCE_LABELS, actuals_for, day_label, session_href
from .site import Site


def install(app: FastAPI, site: Site) -> None:
    @app.get("/activity/{source}/{source_id:path}", response_class=HTMLResponse)
    def activity_page(request: Request, source: str, source_id: str):
        if redirect := site.to_setup():
            return redirect
        activity = site.store.activity(source, source_id)
        if activity is None:
            raise HTTPException(404, "That activity isn't here: it may have been deleted.")
        settings, today = site.store.settings(), site.today()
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
                "unplanned": unplanned,
                "back": {"href": week_url, "label": f"Week {week.number}"}
                if week is not None
                else {"href": "/week", "label": "Week"},
                "link": f"{week_url}?link={links.activity_key(activity)}#link" if unplanned else None,
            },
        )
