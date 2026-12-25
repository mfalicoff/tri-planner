"""The Season page."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..planning.plan import (
    is_past,
    next_test_week,
    phase_notes,
    season,
)
from ..planning.races import (
    format_goal,
    format_km,
    has_race,
    race_type,
)
from ..replanning.service import (
    done_by_sport_by_week,
    done_known_from,
    ensure_solved,
    extend_break,
    planned_by_sport,
)
from ..sources import race_forecast
from ..training import race_plan
from ..training.load import season_load
from . import intensity_page
from .goal_view import race_estimate
from .hours_chart import DESKTOP as HOURS_DESKTOP
from .hours_chart import PHONE as HOURS_PHONE
from .hours_chart import WeekHours, counted, hours_row
from .hours_chart import chart as hours_chart
from .load_chart import DESKTOP, PHONE, chart, signed
from .score_cards import score_cards
from .site import Site
from .starting_view import starting_note
from .tune_up_view import tune_up_rows
from .words import phase_rows, tick


def install(app: FastAPI, site: Site) -> None:
    @app.get("/season", response_class=HTMLResponse)
    def season_page(request: Request, background: BackgroundTasks, race: date | None = None):
        """This season, or with ``race`` the finished season that ended with that race (`service.next_season`)."""
        if redirect := site.to_setup():
            return redirect
        extend_break(site.store, site.today(), site.now(), later=background.add_task)
        current = site.store.settings()
        past = site.store.past_seasons()
        settings = next((p for p in past if p.race_date == race), current) if race is not None else current
        if race is not None and settings is current:
            return RedirectResponse("/season", status_code=303)
        weeks = season(settings)
        ensure_solved(site.store, site.today(), now=site.now())
        solved = site.store.schedules()
        tracked_from = done_known_from(site.store)
        tracked = tracked_from is not None
        done = done_by_sport_by_week(site.store) if tracked else {}
        rows = []
        for w in weeks:
            s = solved.get(w.start)
            # Done for weeks that have started and end after the first synced activity, per sport.
            done_sports = (
                done.get(w.start, {})
                if tracked and w.start <= site.today() and w.start + timedelta(days=7) > tracked_from
                else None
            )
            rows.append(
                {
                    "week": w,
                    "planned": s.planned_minutes / 60 if s else None,
                    "planned_sports": planned_by_sport(s) if s else None,
                    "done": counted(done_sports) / 60 if done_sports is not None else None,
                    "done_sports": done_sports,
                    "dropped": len(s.dropped) if s else 0,
                    "current": w.start <= site.today() < w.start + timedelta(days=7),
                    "past": is_past(w, site.today()),
                }
            )
        phases = phase_rows(weeks, site.today())
        past_rows = [r for r in rows if r["past"] and r["done"] is not None]
        done_past = sum(r["done"] for r in past_rows)
        planned_past = sum(r["planned"] or 0 for r in past_rows)
        now = site.today()
        in_plan = weeks[0].start <= now < weeks[-1].start + timedelta(days=7)
        load = season_load(site.store, settings, weeks, now)
        hours = [WeekHours(r["week"], r["planned_sports"], r["done_sports"], r["dropped"]) for r in rows]
        today_index = (now - weeks[0].start).days // 7 if in_plan else None
        return site.templates.TemplateResponse(
            request,
            "season.html",
            {
                "settings": settings,
                "rows": rows,
                "phases": phases,
                # Where Today and Race sit under the timeline: the middle of their week, in %.
                "today_at": tick(today_index, len(weeks)) if today_index is not None else None,
                "race_at": tick(len(weeks) - 1, len(weeks)),
                # A plan for a habit or a time ends on its last day without a race (`races.has_race`).
                "ends_with_race": has_race(settings),
                "tracked": tracked,
                "done_past": done_past,
                "planned_past": planned_past,
                "today": site.today(),
                "race": race_type(settings),
                # The race-day plan, from the day it opens to race day.
                "race_plan": settings is current and has_race(settings) and race_plan.is_open(settings.race_date, now),
                "days_to_race": (settings.race_date - site.today()).days,
                "current": next((r["week"] for r in rows if r["current"]), None),
                "format_goal": format_goal,
                "format_km": format_km,
                "load": load,
                "load_desktop": chart(load.days, now, DESKTOP),
                "load_phone": chart(load.days, now, PHONE),
                "signed": signed,
                "scores": score_cards(load, now, settings.adaptation.form_floor),
                # A test week's tick; this week's says "Test · Today" in place of a separate Today tick.
                "tests": [(tick(w.index, len(weeks)), w.index == today_index) for w in weeks if w.test],
                "today_tested": today_index is not None and weeks[today_index].test,
                "hours_desktop": hours_chart(hours, now, HOURS_DESKTOP),
                "hours_phone": hours_chart(hours, now, HOURS_PHONE),
                "hours_rows": [hours_row(h, r["current"]) for h, r in zip(hours, rows, strict=True)],
                "easy": intensity_page.panel(site.store, settings, weeks, now, over=settings is not current),
                "next_test": next_test_week(weeks, now),
                "estimate": race_estimate(
                    settings,
                    race_type(settings),
                    weeks,
                    now,
                    race_forecast.current(site.store, settings, now, site.now()),
                ),
                "start_note": starting_note(settings, weeks),
                "phase_notes": phase_notes(settings, weeks),
                "tune_ups": tune_up_rows(settings, weeks),
                # The other seasons, newest first: this one from a finished one, and every finished one.
                "this_season": current if settings is not current else None,
                "past_seasons": [p for p in reversed(past) if p is not settings],
            },
        )
