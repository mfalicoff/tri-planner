"""The Settings pages: the index, each section's page and its save, connections, and the form's previews."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import date
from urllib.parse import urlencode, urlsplit

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import ValidationError

from .. import version
from ..core.routine import (
    PLACES,
    building_choices,
    facility_rows,
    home_hours_text,
    open_water_view,
    routine_rows,
)
from ..core.secret_box import SecretBox, SecretError
from ..core.settings import (
    ASK_LABELS,
    PLACE_USE_LABELS,
    TUNE_UP_TYPES,
    ActivityIntensity,
    Facility,
    PlaceUse,
    RaceCourse,
    Settings,
    threshold_update,
)
from ..core.wording import format_clock
from ..core.zones import zones
from ..planning import open_water, plans
from ..planning.course import climb_m
from ..planning.plan import (
    MAX_WEEKS,
    MIN_WEEKS,
    keep_finished_weeks,
    season,
)
from ..planning.races import (
    SPLIT_LABELS,
    all_types,
    format_goal,
    format_km,
    goal_emphasis,
    race_type,
)
from ..replanning import calendar_sync, plan_changes
from ..replanning.service import (
    NotApplied,
    next_season,
    save_and_replan,
    with_starting_volume,
)
from ..sending import (
    calendar_feed,
    notifications,
    notify_ntfy,
    send_workouts,
)
from ..sources import (
    calendar_fetch,
    garmin,
    health_import,
    macrofactor,
    race_forecast,
    weather,
)
from ..sources.geocoding import Geocoder, GeocodingError
from ..sources.gpx import MAX_BYTES as MAX_GPX_BYTES
from ..storage.jobs import AlreadyRunning, JobRunner, UnknownJob
from ..storage.sync_status import job_rows
from ..training import threshold_tests
from . import calendar_routes, form_refill, notify_routes, settings_view
from . import setup as first_run
from .form_fields import Rejected
from .settings_form import (
    ADAPT_LABELS,
    PENALTY_LABELS,
    STRENGTH_LABELS,
    rule_values,
    settings_from_form,
    settings_with_dates,
    timezone_choices,
    weaker_from_form,
)
from .site import Site
from .starting_view import new_season_text, starting_hint
from .thresholds_form import test_results_view, threshold_fields, thresholds_note
from .tune_up_view import PRIORITIES, tune_up_rows
from .units import course_measures, open_water_measures, weather_display, weather_labels
from .words import error_message, phase_rows, short_error

# The buttons inside a Settings row that opens, and the row to come back to with it open.
ROW_BUTTONS = ((("rt_new_day", "rt_use_group"), "#days-differ"), (("cm_remove",), "#commute"))

# A settings save whose re-plan failed (`service.save_and_replan`): nothing was saved.
NOT_APPLIED = (
    "the plan couldn't be re-made with this change, so your settings and weeks stay as they were. "
    "Try again in a minute, or change something else first."
)


async def _run_quietly(runner: JobRunner, name: str) -> None:
    try:
        await runner.run(name)
    except AlreadyRunning:
        pass


MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def course_view(settings: Settings) -> dict:
    """Course and weather as Settings → Race shows it: each field's value and unit, and the GPX file a leg's climbing
    came from."""
    c, measures = settings.course or RaceCourse(), course_measures(settings)
    km = {leg.sport: leg.km for leg in race_type(settings).legs}
    values = {
        "bike_climb": climb_m(c.bike, km["bike"]) if c.bike else None,
        "run_climb": climb_m(c.run, km["run"]) if c.run else None,
        "temperature": c.temperature_c,
        "humidity": c.humidity_percent,
        "wind": c.wind_kmh,
    }
    return {
        "place": c.place.name if c.place else "",
        "files": {
            sport: format_km(leg.file_km, settings.miles)
            for sport, leg in (("bike", c.bike), ("run", c.run))
            if leg and leg.file_km
        },
        "forecast_days": race_forecast.DAYS,
        **{k: {"value": measures[k].show(v), "unit": measures[k].unit} for k, v in values.items()},
    }


def _back_in_settings(request: Request, default: str) -> str:
    """The Settings page a form was posted from (its Referer, when it is one of this app's Settings pages)."""
    referer = request.headers.get("referer") or ""
    path = urlsplit(referer).path
    if path.startswith("/settings/") and urlsplit(referer).netloc == request.url.netloc:
        return path
    return default


def install(
    app: FastAPI,
    site: Site,
    secret_box: Callable[[], SecretBox | None],
    geocode: Geocoder,
    read_calendar: calendar_sync.Fetch = calendar_fetch.fetch,
    open_channel: notifications.Open = notify_ntfy.Ntfy,
) -> None:
    # Health Auto Export tokens just created, for the page each Create token form redirects to.
    health_tokens = health_import.TokenRequests()

    def box() -> tuple[SecretBox | None, str | None]:
        try:
            return secret_box(), None
        except SecretError as e:
            return None, str(e)

    def sources_context(
        request: Request, garmin_saved: bool, garmin_error: str | None, health_token: str | None = None
    ) -> dict:
        now = site.now()
        tz = site.store.settings().zone()
        rows = job_rows(site.runner, now, tz)
        box_now, box_error = box()
        return {
            "garmin_key": garmin.key_status(site.store, site.today()),
            "garmin_job": next((r for r in rows if r.name == garmin.JOB), None),
            "garmin_weeks": garmin.history_weeks(site.store, site.today()),
            "garmin_saved": garmin_saved,
            "garmin_error": garmin_error,
            "secret_ready": box_now is not None,
            "secret_error": box_error,
            # The calendars' job is only there once a calendar is.
            "job_rows": [r for r in rows if r.name != calendar_sync.JOB or not r.stopped],
            "calendars": calendar_routes.view(site, site.store.settings(), request.query_params.get("calendars")),
            "notify": notify_routes.view(site, request.query_params.get("notify")),
            "health": health_import.status(site.store, now, health_token),
            "health_request": health_import.request_id(),
            "health_url": health_import.endpoint_url(request),
            "health_last": health_import.last_data_text(health_import.last_received(site.store), now, tz),
            "macrofactor": macrofactor.status(site.store, request),
            "weather_job": next((r for r in rows if r.name == weather.FORECAST_JOB), None),
            "watch": send_workouts.settings_view(site.store, now),
            "watch_job": next((r for r in rows if r.name == send_workouts.JOB), None),
            "watch_saved": request.query_params.get("watch_saved") == "true",
            "watch_error": request.query_params.get("watch_error"),
            "watch_disconnected": request.query_params.get("watch_disconnected") == "true",
            "watch_withdrawn": request.query_params.get("watch_withdrawn"),
            "watch_left": request.query_params.get("watch_left") == "true",
            "connect": request.app.state.garmin_connect_view(),
            "connect_error": request.query_params.get("connect_error"),
            "connect_saved": request.query_params.get("connect_saved") == "true",
            "connect_removed": request.query_params.get("connect_removed") == "true",
            "garmin_disconnected": request.query_params.get("garmin_disconnected") == "true",
            "weather_place": site.store.settings().location.name if site.store.settings().location else None,
            "calendar": calendar_feed.settings_view(site.store, box_now, request, now),
            "calendar_off": request.query_params.get("calendar_off") == "true",
            "calendar_error": request.query_params.get("calendar_error"),
            "agents": request.app.state.agents_view(request),
        }

    def saved_text(request: Request) -> str | None:
        """What a page says after its save: re-planned, nothing moved, or a new season."""
        q = request.query_params
        if q.get("saved") != "true":
            return None
        if q.get("season") == "new":
            return new_season_text(site.store.settings())
        if q.get("replanned") == "0":
            return "Saved. Nothing you changed moves a session, so the weeks stay as they were."
        return "Saved. The remaining weeks were re-solved."

    def legacy_settings_url(request: Request) -> str | None:
        """Where a link to the one-page Settings goes now: its query named a section, a place or activity to edit,
        or a connection's result. None for the index itself."""
        q = request.query_params
        rest = urlencode([(k, v) for k, v in q.multi_items() if k != "section"])
        rest = f"?{rest}" if rest else ""
        if "edit" in q:
            edit = q["edit"]
            slug = "facilities" if edit in {f.value for f in Facility} else "activities"
            return f"/settings/{slug}{rest}"
        section = q.get("section")
        if section in settings_view.PAGE_OF_SECTION:
            return f"{settings_view.PAGE_OF_SECTION[section].path}{rest}"
        for keys, path in (
            (("garmin_saved", "garmin_error", "garmin_disconnected"), "/settings/connections/garmin"),
            (("health_token",), "/settings/connections/apple-health"),
            (("calendar_off", "calendar_error"), "/settings/connections/calendar"),
            (("watch_saved", "watch_error", "watch_disconnected"), "/settings/connections/watch"),
            (("macrofactor", "macrofactor_error"), "/settings/connections/macrofactor"),
            (("deleted",), "/settings/app"),
        ):
            if any(k in q for k in keys):
                return f"{path}{rest}"
        return None

    build = version.running()

    @app.get("/settings", response_class=HTMLResponse)
    def settings_index(request: Request):
        """Settings: an index of groups, each row with its current value (settings_view)."""
        moved = legacy_settings_url(request)
        if moved:
            return RedirectResponse(moved, status_code=303)
        settings = site.store.settings()
        weeks = season(settings)
        src = sources_context(request, False, None)
        new_tests = test_results_view(settings, threshold_tests.offered(site.store, weeks, site.today())) is not None
        return site.templates.TemplateResponse(
            request,
            "settings/index.html",
            {
                **src,
                "nav": settings_view.nav(None),
                "groups": settings_view.index_groups(settings, src, STRENGTH_LABELS, new_tests),
                "saved": saved_text(request),
                "anchors": settings_view.ANCHORS,
                "build": build,
            },
        )

    @app.get("/settings/connections", response_class=HTMLResponse)
    def settings_connections(request: Request):
        src = sources_context(request, False, None)
        return site.templates.TemplateResponse(
            request,
            "settings/connections.html",
            {
                **src,
                "nav": settings_view.nav("connections"),
                "page": settings_view.PAGES["connections"],
                "rows": settings_view.connection_rows(src),
            },
        )

    def calendars_page(request: Request, shown: dict):
        """Your calendars with a refused form as it was posted."""
        return site.templates.TemplateResponse(
            request,
            "settings/service.html",
            {
                **sources_context(request, False, None),
                "calendars": shown,
                **service_context("calendars"),
            },
            status_code=400,
        )

    calendar_routes.install(app, site, box, read_calendar, calendars_page)

    def notifications_page(request: Request, shown: dict):
        """Notifications with a refused form as it was posted. It holds the topic typed, so nothing keeps it."""
        response = site.templates.TemplateResponse(
            request,
            "settings/service.html",
            {
                **sources_context(request, False, None),
                "notify": shown,
                **service_context("notifications"),
            },
            status_code=400,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    notify_routes.install(app, site, box, open_channel, notifications_page)

    def service_context(slug: str) -> dict:
        return {
            "nav": settings_view.nav("connections"),
            "service": settings_view.SERVICES[slug],
            "s": site.store.settings(),
            "intensities": list(ActivityIntensity),
        }

    @app.get("/settings/connections/{slug}", response_class=HTMLResponse)
    def settings_service(
        request: Request,
        slug: str,
        garmin_saved: bool = False,
        garmin_error: str | None = None,
        health_token: str | None = None,
    ):
        service = settings_view.SERVICES.get(slug)
        if service is None:
            raise HTTPException(404, "No such connection.")
        token = health_tokens.shown(site.store, health_token, site.now()) if health_token else None
        response = site.templates.TemplateResponse(
            request,
            "settings/service.html",
            {
                **sources_context(request, garmin_saved, garmin_error, token),
                **service_context(slug),
            },
        )
        # The page shows a secret: a token (Apple Health's, an agent's), the calendar's link, or the topic offered for
        # notifications.
        shown = slug == "agents" and response.context["agents"].secret
        if token or shown or slug == "notifications" or (slug == "calendar" and calendar_feed.is_on(site.store)):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/settings/{slug}", response_class=HTMLResponse)
    def settings_page(request: Request, slug: str, edit: str | None = None, deleted: bool = False):
        page = settings_view.PAGES.get(slug)
        if page is None or page.section is None:
            raise HTTPException(404, "No such page in Settings.")
        return render_settings(request, page, edit=edit, deleted=deleted)

    # The scripts each page needs beyond the save's progress.
    PAGE_SCRIPTS = {
        "hours": ("phases.js", "split.js"),
        "strength": ("stepper.js",),
        "routine": ("stepper.js", "add-commute.js"),
    }

    def render_settings(
        request: Request,
        page: settings_view.Page,
        error: str | None = None,
        edit: str | None = None,
        deleted: bool = False,
        posted=None,
        problem: form_refill.Problem | None = None,
        status: int = 200,
    ):
        """One Settings page with its section of the settings form. With `posted` (a rejected save), the page shows
        what was posted, nothing saved, with the error next to its field (`form_refill`)."""
        settings = site.store.settings()
        if posted is not None:
            # A facility whose hours were being edited stays in its edit row.
            edit = next((f.value for f in PLACES if f"fac_{f.value}_weekdays" in posted), edit)
        saved = saved_text(request) if posted is None else None
        response = site.templates.TemplateResponse(
            request,
            "settings/page.html",
            {
                "s": settings,
                "page": page,
                "nav": settings_view.nav(page.slug),
                "bar": page.slug != "app",
                "scripts": PAGE_SCRIPTS.get(page.slug, ()),
                "race": race_type(settings),
                "race_types": all_types(settings),
                "weeks": len(weeks := season(settings)),
                "phases": phase_rows(weeks, site.today()),
                "limits": (MIN_WEEKS, MAX_WEEKS),
                "format_goal": format_goal,
                "course": course_view(settings),
                "tune_ups": tune_up_rows(settings, weeks),
                "tune_up_types": TUNE_UP_TYPES,
                "tune_up_priorities": PRIORITIES,
                "saved": saved is not None,
                "new_season": saved if request.query_params.get("season") == "new" else None,
                "replanned": request.query_params.get("replanned") != "0",
                "error": error,
                "penalty_fields": PENALTY_LABELS,
                "ask_rules": ASK_LABELS,
                "adapt_fields": ADAPT_LABELS,
                "weather_fields": weather_labels(settings),
                "weather_value": lambda key: weather_display(settings, key),
                "rule_values": rule_values(settings),
                "timezones": timezone_choices(settings.timezone),
                "strength_splits": STRENGTH_LABELS,
                "split": race_type(settings).sport_split(settings),
                "own_split": race_type(settings).own_split(settings) is not None,
                "goal_emphasis": goal_emphasis(race_type(settings), settings),
                "split_labels": SPLIT_LABELS,
                "first_split": first_run.first_split(settings),
                "bar_split": first_run.shown_split(settings, site.today())
                or race_type(settings).sport_split(settings)[first_run.first_split(settings)[0]],
                "run_hints": first_run.run_limit_hints(settings, site.today()),
                "home_hours": home_hours_text(settings),
                "intensities": list(ActivityIntensity),
                "months": MONTHS,
                "facilities": facility_rows(settings),
                "building_choices": building_choices(settings),
                "place_uses": {
                    u: label
                    for u, label in PLACE_USE_LABELS.items()
                    if u is not PlaceUse.OPEN_WATER or settings.has_open_water
                },
                "open_water": open_water_view(settings, open_water.why_none(settings, weeks, site.today())),
                "ow_limits": {
                    k: (m.show(getattr(settings.open_water, k)), m.unit)
                    for k, m in open_water_measures(settings).items()
                },
                "editing_facility": edit,
                # ?edit=<activity id> opens that other activity's form, as ?edit=pool opens a facility's.
                "editing_activity": edit,
                "routine": routine_rows(settings),
                "format_clock": format_clock,
                "thresholds": threshold_fields(settings),
                "thresholds_note": thresholds_note(settings, weeks),
                "starting_hint": starting_hint(site.store, settings, site.today()),
                "test_results": test_results_view(settings, threshold_tests.offered(site.store, weeks, site.today())),
                "zones": zones(settings),
                "deleted": deleted,
            },
            status_code=status,
        )
        if posted is None:
            return response
        html = form_refill.refill(response.body.decode(), "settings-form", posted, problem)
        if problem is not None and form_refill.ERROR_ID in html:
            # Shown once, where it is about; the top of the page only says so and links to it.
            pointer = f'Not saved. <a href="#{form_refill.ERROR_ID}">See what to change</a>.'
            html = re.sub(
                r'(<p class="notice bad" role="alert" id="not-saved">).*?(</p>)', rf"\1{pointer}\2", html, count=1
            )
        return HTMLResponse(html, status_code=400)

    @app.post("/settings/garmin/key")
    async def save_garmin_key(request: Request):
        form = await request.form()
        try:
            expires = str(form.get("expires_on") or "").strip()
            garmin.save_key(
                site.store, box()[0], str(form.get("key") or ""), date.fromisoformat(expires) if expires else None
            )
        except garmin.KeyRejected as e:
            return RedirectResponse(f"/settings/connections/garmin?garmin_error={short_error(e)}", status_code=303)
        except ValueError:
            return RedirectResponse(
                f"/settings/connections/garmin?garmin_error={short_error(ValueError('Check the expiry date.'))}",
                status_code=303,
            )
        if site.runner.started:
            # Sync straight away with the new key (the first sync loads 8 weeks of history).
            asyncio.get_running_loop().create_task(_run_quietly(site.runner, garmin.JOB))
        return RedirectResponse("/settings/connections/garmin?garmin_saved=true", status_code=303)

    @app.post("/settings/garmin/disconnect")
    def disconnect_garmin():
        garmin.disconnect(site.store)
        return RedirectResponse("/settings/connections/garmin?garmin_disconnected=true", status_code=303)

    @app.post("/settings/health/token")
    async def new_health_token(request: Request):
        # One token per form however often it is posted (a double-click, a resubmit), then a GET that shows it
        # (`TokenRequests`): the URL carries the form's id, never the token.
        form = await request.form()
        shown_as = health_tokens.create(site.store, str(form.get("request") or ""), site.now())
        return RedirectResponse(f"/settings/connections/apple-health?health_token={shown_as}", status_code=303)

    @app.post("/settings/calendar/on")
    def calendar_on():
        # Turn on and Regenerate link: a new token, the old one (if any) refused from now on.
        try:
            calendar_feed.turn_on(site.store, box()[0])
        except calendar_feed.CalendarError as e:
            return RedirectResponse(f"/settings/connections/calendar?calendar_error={short_error(e)}", status_code=303)
        return RedirectResponse("/settings/connections/calendar", status_code=303)

    @app.get("/settings/calendar/regenerate", response_class=HTMLResponse)
    def confirm_calendar_regenerate(request: Request):
        if not calendar_feed.is_on(site.store):
            return RedirectResponse("/settings/connections/calendar", status_code=303)
        return site.templates.TemplateResponse(request, "confirm_calendar.html", {})

    @app.post("/settings/calendar/regenerate")
    def calendar_regenerate():
        return calendar_on()

    @app.post("/settings/calendar/off")
    def calendar_off():
        calendar_feed.turn_off(site.store)
        return RedirectResponse("/settings/connections/calendar?calendar_off=true", status_code=303)

    @app.post("/settings/calendar/private")
    async def calendar_private(request: Request):
        form = await request.form()
        calendar_feed.set_private_only(site.store, form.get("private_only") == "on")
        return RedirectResponse("/settings/connections/calendar", status_code=303)

    @app.post("/settings/jobs/{name}/run")
    async def run_job_now(request: Request, name: str):
        try:
            await site.runner.run(name)
        except UnknownJob as e:
            raise HTTPException(404, "No such job.") from e
        except AlreadyRunning:
            pass
        # Back where Run now or Try now was pressed: Connections, or the service's own page.
        return RedirectResponse(_back_in_settings(request, "/settings/connections#sync"), status_code=303)

    @app.post("/garmin/remind-later")
    def garmin_remind_later():
        garmin.remind_later(site.store, site.today())
        return RedirectResponse("/", status_code=303)

    @app.post("/settings/thresholds/tests")
    def use_test_results(request: Request, background: BackgroundTasks):
        """Use the thresholds read from the latest test week's synced tests (`threshold_tests`)."""
        current = site.store.settings()
        results = threshold_tests.offered(site.store, season(current), site.today())
        values = results.new_for(current) if results else {}
        if values:
            update = values | threshold_update(current, values, site.today())
            try:
                n = save_and_replan(
                    site.store,
                    current,
                    current.model_copy(update=update),
                    site.today(),
                    site.now(),
                    later=background.add_task,
                )
            except NotApplied:
                return render_settings(request, settings_view.PAGES["thresholds"], error=NOT_APPLIED)
            except plans.Refused as e:
                # With several plans, thresholds that leave one without room in the weekly hours: the reason.
                return render_settings(request, settings_view.PAGES["thresholds"], error=str(e))
            return RedirectResponse(
                f"/settings/thresholds?saved=true{'' if n else '&replanned=0'}#saved", status_code=303
            )
        return RedirectResponse("/settings/thresholds?saved=true#saved", status_code=303)

    @app.post("/settings/thresholds/tests/keep")
    def keep_thresholds():
        """Decline the test results offered: the thresholds stay as they are."""
        results = threshold_tests.offered(site.store, season(site.store.settings()), site.today())
        if results:
            threshold_tests.decline(site.store, results)
        return RedirectResponse("/settings/thresholds?saved=true&replanned=0#saved", status_code=303)

    @app.post("/settings")
    async def save_settings(request: Request, background: BackgroundTasks):
        length = request.headers.get("content-length") or ""
        if length.isdigit() and int(length) > 2 * MAX_GPX_BYTES + 1024 * 1024:  # both GPX files at their largest
            too_large = f"The files are too large (over {MAX_GPX_BYTES // 1024**2} MB each)."
            return render_settings(request, settings_view.PAGES["race"], error=too_large, status=413)
        form = await request.form()
        current = site.store.settings()
        # Each page posts its own section; the rest of the settings stay as they are. A form naming no page (the
        # setup's, an old tab) is read whole.
        page = settings_view.PAGES.get(str(form.get("page") or ""))
        sections = {page.section} if page and page.section else None

        # A rejected save is shown again on the page it came from, or the page of the section it is about.
        def shown_on(section: str | None) -> settings_view.Page:
            return page or settings_view.PAGE_OF_SECTION.get(section or "", settings_view.PAGES["hours"])

        try:
            settings = settings_from_form(current, form, geocode, site.today(), sections=sections)
            # The plan Settings shows has ended, and this says what comes next: it starts the next plan
            # (`plan_changes.starts_next`). Ending is final, so nothing else changes an ended plan.
            starts = plan_changes.starts_next(site.store, current, settings)
            finished_season = None
            if (why := plan_changes.not_kept(site.store, current, settings)) is not None:
                raise plans.Refused(why)
            if starts:
                settings = plan_changes.next_settings(current, settings, site.today())
            else:
                # A race after the one that is over starts a new season; the finished one stays readable.
                settings, finished_season = next_season(site.store, current, settings, site.today())
                if finished_season is None:
                    # Finished weeks stay as they were; the plan changes from the current week on.
                    settings = keep_finished_weeks(current, settings, site.today(), site.store.schedules().keys())
                settings = with_starting_volume(site.store, current, settings, site.today())
            season(settings)
        except Rejected as e:
            # Shown again as it was posted, with the error next to its field; nothing is saved.
            return render_settings(request, shown_on(e.section), error=str(e), posted=form, problem=e.problem())
        except (ValueError, ValidationError, KeyError, GeocodingError) as e:
            to = shown_on(None)
            problem = form_refill.Problem(error_message(e), section=to.section)
            return render_settings(request, to, error=error_message(e), posted=form, problem=problem)
        # The next weeks re-plan now; the rest of the season after the page is back (`service.replan_rest`). If they
        # can't, nothing is saved.
        section = str(form.get("section") or "")
        try:
            if starts:
                plan_changes.start_next(site.store, settings, site.today(), site.now(), later=background.add_task)
                n = 1
            else:
                n = save_and_replan(site.store, current, settings, site.today(), site.now(), later=background.add_task)
        except NotApplied:
            to = page or settings_view.PAGE_OF_SECTION.get(section, settings_view.PAGES["hours"])
            problem = form_refill.Problem(NOT_APPLIED, section=to.section)
            return render_settings(request, to, error=NOT_APPLIED, posted=form, problem=problem)
        except plans.Refused as e:
            # With several plans, a change that leaves one without room in the weekly hours is refused before
            # anything is stored, saying why (`service.settings_refusal`); so is a next plan that can't start.
            to = shown_on(None)
            problem = form_refill.Problem(error_message(e), section=to.section)
            return render_settings(request, to, error=error_message(e), posted=form, problem=problem)
        # Back to the page whose Save was pressed, its Saved message beside that Save.
        back = page or settings_view.PAGE_OF_SECTION.get(section)
        path = back.path if back else "/settings"
        # A button inside a row that opens (Adjust a single day, Use weekdays, Remove the commute) comes back with
        # that row open (settings-nav.js opens the row an anchor names).
        # Otherwise to the Saved note beside the Save, so it is on screen and the next Tab goes on from there.
        row = next((anchor for names, anchor in ROW_BUTTONS if any(form.get(n) for n in names)), "")
        row = row or ("#saved" if back and back.slug != "app" else "")
        if finished_season is not None:
            site.store.save_past_season(finished_season)
            return RedirectResponse(f"{path}?saved=true&season=new", status_code=303)
        return RedirectResponse(f"{path}?saved=true{'' if n else '&replanned=0'}{row}", status_code=303)

    @app.get("/api/split")
    def split_preview(request: Request) -> JSONResponse:
        """The split the Settings page would suggest for a distance and weaker sports, before saving."""
        current = site.store.settings()
        try:
            draft = settings_with_dates(current, request.query_params, site.today())
        except (ValueError, ValidationError) as e:
            return JSONResponse({"error": error_message(e)}, status_code=422)
        draft = draft.model_copy(update={"weaker_sports": weaker_from_form(request.query_params)})
        race = race_type(draft)
        suggested = race.suggested_split(race.weaker(draft))
        return JSONResponse({group.value: list(percents) for group, percents in suggested.items()})

    @app.get("/api/phases")
    def phases_preview(request: Request) -> JSONResponse:
        """The phases the Settings page would give, before saving: start and race date, distance."""
        current = site.store.settings()
        try:
            draft = settings_with_dates(current, request.query_params, site.today())
            draft = keep_finished_weeks(current, draft, site.today(), site.store.schedules().keys())
            weeks = season(draft)
        except (ValueError, ValidationError) as e:
            return JSONResponse({"error": error_message(e)}, status_code=422)
        return JSONResponse(
            {
                "weeks": len(weeks),
                "phases": [{"phase": p["phase"].value, "weeks": p["count"]} for p in phase_rows(weeks, site.today())],
            }
        )
