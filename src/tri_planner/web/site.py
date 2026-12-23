"""What the page routes share: the store, the clock, the templates and finding the week a request names."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from ..planning.plan import is_past
from ..planning.sessions import Week
from ..replanning.service import season_with
from ..storage.jobs import JobRunner
from ..storage.store import Store


class NotInPlan(Exception):
    """A week page or edit for a week the plan no longer has (an old link, or the season changed)."""


class WeekOver(Exception):
    """An edit to a week that is over (a page left open): finished weeks are a record and stay as they were."""

    def __init__(self, monday: date):
        self.monday = monday


def to_week(monday: date, notice: str | None = None) -> RedirectResponse:
    """The week's own address, with a `WEEK_NOTICES` line at the top of the page when a form came too late."""
    query = f"?notice={notice}" if notice else ""
    return RedirectResponse(f"/week/{monday.isoformat()}{query}", status_code=303)


@dataclass(frozen=True)
class Site:
    """One running app, passed to each page module's ``install``. ``today`` is today where the athlete is."""

    store: Store
    runner: JobRunner
    templates: Jinja2Templates
    today: Callable[[], date]

    def now(self) -> datetime:
        """The moment on the jobs' clock (UTC unless a test passes its own)."""
        return self.runner.now()

    def to_setup(self) -> RedirectResponse | None:
        # A new instance asks a few questions before showing anyone else's plan.
        return None if self.store.is_set_up() else RedirectResponse("/setup", status_code=303)

    def plan_week_of(self, monday: date) -> Week:
        """The week starting ``monday``, of this season or a finished one (`service.season_with`)."""
        found = season_with(self.store, monday)
        week = next((w for w in found[1] if w.start == monday), None) if found else None
        if week is None:
            raise NotInPlan
        return week

    def open_week_of(self, monday: date) -> Week:
        """The week an edit changes, if it isn't over yet (`WeekOver`)."""
        week = self.plan_week_of(monday)
        if is_past(week, self.today()):
            raise WeekOver(monday)
        return week


def install(app: FastAPI) -> None:
    """The answers to a request for a week the plan doesn't have, or an edit to one that is over."""

    @app.exception_handler(NotInPlan)
    async def not_in_plan(request: Request, e: NotInPlan) -> RedirectResponse:
        # The nearest week of the plan, rather than an error page.
        return RedirectResponse("/week", status_code=303)

    @app.exception_handler(WeekOver)
    async def week_over(request: Request, e: WeekOver) -> RedirectResponse:
        return to_week(e.monday, "over")
