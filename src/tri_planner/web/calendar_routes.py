"""Settings → Connections → Your calendars: adding the athlete's own calendars by link, what their events mean, and
removing them (`calendar_sync.py`)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from ..core.secret_box import SecretBox, SecretError
from ..core.settings import Settings
from ..planning.calendars import MOST_RULES, CalendarSource, Meaning
from ..replanning import calendar_sync
from ..sources.calendar_fetch import CalendarError
from ..storage.sync_status import when
from . import calendar_view
from .site import Site
from .words import error_message

PATH = "/settings/connections/calendars"

SAVED = {
    "added": "Calendar added. The weeks it touches are planned around it.",
    "changed": "Saved. The weeks it touches are planned again.",
    "removed": "Calendar removed. Its link, its events and what you hid are forgotten.",
}


def meaning_from_form(form, prefix: str) -> dict:
    what = str(form.get(f"{prefix}_what") or "busy")
    same = what.removeprefix("same:") if what.startswith("same:") else ""
    return {
        "what": "activity" if same else what,
        "same": same,
        "intensity": form.get(f"{prefix}_intensity") or "moderate",
        "legs": f"{prefix}_legs" in form,
        "sport": form.get(f"{prefix}_sport") or None,
    }


def source_from_form(form, source_id: str | None = None) -> CalendarSource:
    rules = [
        {"contains": contains, **meaning_from_form(form, f"rule_{i}")}
        for i in range(MOST_RULES + 1)
        if (contains := str(form.get(f"rule_{i}_contains") or "").strip())
    ]
    name = " ".join(str(form.get("cal_name") or "").split())
    if not name:
        raise ValueError("Give the calendar a name.")
    if len(rules) > MOST_RULES:
        raise ValueError(f"A calendar has at most {MOST_RULES} exceptions.")
    data = {
        "name": name,
        "meaning": meaning_from_form(form, "cal"),
        "rules": rules,
        "all_day": "cal_all_day" in form,
        "free": "cal_free" in form,
    }
    return CalendarSource.model_validate({**data, "id": source_id} if source_id else data)


def view(site: Site, settings: Settings, saved: str | None = None) -> dict:
    """What the page shows: each calendar, never its link, and the form to add one."""
    now, tz = site.now(), settings.zone()
    out = []
    for c in site.store.calendars():
        status, link = site.store.calendar_status(c.id), calendar_sync.saved_link(site.store, c.id)
        blank = [] if len(c.rules) >= MOST_RULES else [None]
        out.append(
            {
                "id": c.id,
                "name": c.name,
                "last4": link.last4 if link else None,
                "read": calendar_view.status_words(status, now, tz),
                "error": status.error,
                "failing_since": when(status.failing_since, now, tz) if status.failing_since else None,
                "left_out": calendar_view.left_out(status),
                "meaning": c.meaning,
                "words": calendar_view.meaning_words(c.meaning, settings.activities),
                "value": calendar_view.meaning_value(c.meaning, settings.activities),
                "rules": [
                    {
                        "contains": r.contains if r else "",
                        "meaning": r or Meaning(),
                        "words": calendar_view.meaning_words(r or Meaning(), settings.activities),
                        "value": calendar_view.meaning_value(r or Meaning(), settings.activities),
                    }
                    for r in [*c.rules, *blank]
                ],
                "all_day": c.all_day,
                "free": c.free,
                "open": False,
                "problem": None,
            }
        )
    return {
        "list": out,
        "saved": SAVED.get(saved or ""),
        "add_error": None,
        "add_name": "",
        "add_meaning": Meaning(),
        "add_value": "busy",
    }


def install(
    app: FastAPI,
    site: Site,
    box: Callable[[], tuple[SecretBox | None, str | None]],
    fetch: calendar_sync.Fetch,
    page: Callable[..., object],
) -> None:
    """``page`` renders the connection's page with what it shows changed (a refused form)."""

    def refused(request: Request, change: Callable[[dict], None]):
        shown = view(site, site.store.settings())
        change(shown)
        return page(request, shown)

    @app.post("/settings/calendars/add")
    async def add_calendar(request: Request, background: BackgroundTasks):
        form = await request.form()

        def work() -> None:
            source = source_from_form(form)
            calendar_sync.add(
                site.store, box()[0], source, str(form.get("link") or ""), site.today(), site.now(), fetch
            )
            lead = f"{source.name} was added to your calendars."
            calendar_sync.replan(site.store, site.today(), site.now(), later=background.add_task, lead=lead)

        try:
            await run_in_threadpool(work)
        except (CalendarError, SecretError, ValueError) as e:
            why = error_message(e) if isinstance(e, ValidationError) else str(e)

            def said(shown: dict) -> None:
                what = str(form.get("cal_what") or "busy")
                shown |= {"add_error": why, "add_name": str(form.get("cal_name") or "")[:60], "add_value": what}
                try:
                    shown["add_meaning"] = Meaning.model_validate(meaning_from_form(form, "cal"))
                except ValidationError:
                    pass

            return refused(request, said)
        return RedirectResponse(f"{PATH}?calendars=added", status_code=303)

    @app.post("/settings/calendars/{calendar}")
    async def change_calendar(request: Request, calendar: str, background: BackgroundTasks):
        form = await request.form()
        if not any(c.id == calendar for c in site.store.calendars()):
            return RedirectResponse(PATH, status_code=303)

        def work() -> None:
            source = source_from_form(form, calendar)
            site.store.save_calendar(source)
            lead = f"You changed what the events of {source.name} mean."
            calendar_sync.replan(site.store, site.today(), site.now(), later=background.add_task, lead=lead)

        try:
            await run_in_threadpool(work)
        except ValueError as e:
            why = error_message(e) if isinstance(e, ValidationError) else str(e)

            def said(shown: dict) -> None:
                for c in shown["list"]:
                    if c["id"] == calendar:
                        c |= {"open": True, "problem": why}

            return refused(request, said)
        return RedirectResponse(f"{PATH}?calendars=changed", status_code=303)

    @app.post("/settings/calendars/{calendar}/remove")
    async def remove_calendar(calendar: str, background: BackgroundTasks):
        def work() -> None:
            calendar_sync.remove(site.store, calendar)
            lead = "You removed a calendar, so its events no longer count."
            calendar_sync.replan(site.store, site.today(), site.now(), later=background.add_task, lead=lead)

        await run_in_threadpool(work)
        return RedirectResponse(f"{PATH}?calendars=removed", status_code=303)
