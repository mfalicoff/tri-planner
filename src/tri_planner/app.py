"""Web interface: today, session details, season, week (with its other activities and blocked time) and settings."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Protocol
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo, available_timezones

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from . import (
    adaptation,
    calendar_feed,
    commute_view,
    decisions_view,
    form_refill,
    garmin,
    health,
    health_import,
    links,
    macrofactor,
    nutrition,
    personal_data,
    planner_details,
    readiness,
    send_workouts,
    settings_view,
    threshold_tests,
    time_grid,
    weather,
    week_phone,
)
from . import auth as signin
from . import draft as drafts
from . import setup as first_run
from . import today as today_page
from .decisions import skip_words
from .geocoding import Geocoder, GeocodingError, open_meteo_geocode
from .hours_chart import DESKTOP as HOURS_DESKTOP
from .hours_chart import PHONE as HOURS_PHONE
from .hours_chart import WeekHours, counted, hours_row
from .hours_chart import chart as hours_chart
from .jobs import AlreadyRunning, Job, JobRunner, UnknownJob
from .jobs import add_routes as add_job_routes
from .load import season_load
from .load_chart import DESKTOP, PHONE, chart, signed
from .matching import log_day
from .plan import (
    MAX_WEEKS,
    MIN_WEEKS,
    RAMP_PER_WEEK,
    RUN_RAMP_PER_WEEK,
    Intensity,
    Phase,
    Sport,
    Week,
    check_length,
    is_past,
    keep_finished_weeks,
    last_test_week,
    measured_running,
    monday_of,
    next_monday,
    next_test_week,
    own_starting_hours,
    phase_lengths,
    phase_notes,
    season,
    started_weeks,
    starting_hours,
)
from .planner import (
    AWAY_LABELS,
    Away,
    AwayThing,
    BlockedTime,
    ChangeKind,
    Keep,
    Occurrence,
    PreTripDay,
    WeekEdits,
    adjusted_week,
    describe_windows,
    first_minute,
    occurrences_for,
    usual_occurrences,
    week_windows,
)
from .races import (
    CUSTOM,
    IMPROVEMENT,
    SPLIT_LABELS,
    TRIATHLON_SPORTS,
    GoalCheck,
    LegGoal,
    RaceType,
    SplitGroup,
    all_types,
    bike_watts,
    estimate,
    format_goal,
    format_km,
    goal_check,
    goal_emphasis,
    leg_targets,
    parse_goal,
    race_type,
    total_kg,
)
from .routine import (
    building_choices,
    commute_from_form,
    facilities_from_form,
    facility_rows,
    home_hours_from_form,
    home_hours_text,
    routine_from_form,
    routine_rows,
    travel_from_form,
)
from .scheduler import (
    AWAY_NEEDS,
    FixedEvent,
    FixedKind,
    Placement,
    Schedule,
    blocking_event,
    clock,
    day_light,
    minute_of,
    race_eve_events,
)
from .secret_box import SecretBox, SecretError, secret_box_from_env
from .service import (
    NotApplied,
    accept_all,
    actuals_for,
    adapt_after_log,
    after_week_edit,
    athlete_zone,
    choose,
    done_by_sport_by_week,
    ensure_solved,
    next_season,
    planned_by_sport,
    rearrange,
    reset_edits,
    reset_week,
    resettable,
    save_and_replan,
    season_with,
    skip_session,
    undo,
    undo_choice,
    unmeasured_reason,
    week_schedule,
    with_starting_volume,
)
from .settings import (
    ACTIVITY_SPORTS,
    ASK_LABELS,
    ASK_RULES,
    COUNTS_AS,
    COUNTS_AS_HINT,
    DAY_FULL,
    DAY_NAMES,
    ActivityIntensity,
    ActivityTime,
    AdaptationThresholds,
    AskRules,
    DistanceUnit,
    Facility,
    FieldError,
    Location,
    OtherActivity,
    Penalties,
    RunLimit,
    Settings,
    StrengthSplit,
    TemperatureUnit,
    WeatherThresholds,
    WeekStart,
    Window,
    check_windows,
    current_record,
    format_clock,
    outdoor_months_for,
    parse_clock,
    threshold_records,
    window_at,
)
from .store import Activity, SessionLog, Store
from .sync_status import job_rows
from .zones import format_pace, parse_pace, run_pace_shown, run_pace_stored, run_pace_unit, zones

HERE = Path(__file__).parent


class FreshStatic(StaticFiles):
    """The stylesheets, scripts and fonts, checked with the server on every load (`no-cache`, with the ETag: an
    unchanged file is a 304). Without it a browser keeps a file by its own guess for days after an upgrade: a page
    from the new version then used an icon the old `app.css` didn't have, drawn as a blank box (MAZ-474)."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(
    db_path: str | Path | None = None,
    today: Callable[[], date] | None = None,
    jobs: Sequence[Job] | None = None,
    run_jobs: bool | None = None,
    trusted_user_header: str | None = None,
    geocode: Geocoder = open_meteo_geocode,
    secret_box: Callable[[], SecretBox | None] = secret_box_from_env,
    garmin_connect: garmin.Connect | None = None,
    forecast_fetch: weather.Fetch = weather.open_meteo_fetch,
    watch_connect: send_workouts.Connect | None = None,
    now: Callable[[], datetime] | None = None,
) -> FastAPI:
    """``run_jobs`` starts the background job schedule; by default it follows ``TRI_PLANNER_JOBS``.

    ``trusted_user_header`` signs in any request carrying that header (set by an identity proxy);
    by default it follows ``TRI_PLANNER_TRUSTED_USER_HEADER``. ``secret_box`` encrypts secrets entered in
    Settings (from ``TRI_PLANNER_SECRET_KEY``); ``garmin_connect`` turns a Garmin key into a client;
    ``forecast_fetch`` gets the hourly forecast for coordinates (Open-Meteo by default); ``watch_connect`` turns an
    intervals.icu key into the calendar workouts are sent to.

    ``today`` is today in the athlete's time zone (``Settings.timezone``) unless a test passes its own; ``now`` is
    the clock (UTC, the jobs' too) unless a test passes its own.
    """
    db_path = db_path or default_db_path()
    store = Store(db_path)
    now_utc: Callable[[], datetime] = now or (lambda: datetime.now(UTC))
    if today is None:

        def today() -> date:
            settings = store.settings()
            # During a new instance's setup, the browser's time zone (sent with step 1) before it is saved.
            zone = first_run.setup_timezone(store)
            if zone:
                return settings.model_copy(update={"timezone": zone}).today()
            # Where the athlete is: a trip's clock on its days there (`planner.zone_now`).
            return now_utc().astimezone(athlete_zone(store, now_utc())).date()

    watch_connect = watch_connect or send_workouts.connector()
    if jobs is None:
        jobs = [
            garmin.sync_job(store, secret_box, garmin_connect or garmin.GarminConnector(), today, now_utc),
            weather.forecast_job(store, forecast_fetch),
            weather.replan_job(store, today, now_utc),
            send_workouts.send_job(store, secret_box, watch_connect, today, now_utc),
        ]
    runner = JobRunner(store, jobs, tz=lambda: store.settings().zone(), now=now_utc)
    # Health Auto Export tokens just created, for the page each Create token form redirects to.
    health_tokens = health_import.TokenRequests()
    app = FastAPI(title="Tri Planner", lifespan=runner.lifespan(run_jobs))
    app.state.store = store
    app.state.jobs = runner
    add_job_routes(app, runner)
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(DAY_NAMES=DAY_NAMES, format_clock=format_clock, leg_shown=leg_shown)
    # Counts as on an other activity (Settings, setup, Week): the choices, each sport's hint and the badge's words.
    templates.env.globals.update(activity_sports=ACTIVITY_SPORTS, counts_as_hint=COUNTS_AS_HINT, COUNTS_AS=COUNTS_AS)
    # The key-expiring banner, on every page with the main navigation.
    templates.env.globals["garmin_expiry"] = lambda: garmin.show_expiry_banner(store, today())
    templates.env.globals["main_tabs"] = main_tabs
    templates.env.globals["duration"] = today_page.duration
    # Same windows on (the day editor): "Wed to Fri", and the banner's "Thursday's and Friday's".
    templates.env.globals["days_name"] = days_name
    templates.env.globals["possessive_days"] = [f"{d}'s" for d in DAY_FULL]
    app.mount("/static", FreshStatic(directory=HERE / "static"), name="static")
    if trusted_user_header is None:
        trusted_user_header = os.environ.get("TRI_PLANNER_TRUSTED_USER_HEADER")
    auth = signin.Auth(store, signin.session_key(db_path), trusted_user_header)
    signin.install(app, auth, templates)
    health_import.install(app, store, today)
    macrofactor.install(app, store, today)
    nutrition.install(app, store, templates, today)
    health.install(app, store, templates, today)
    personal_data.install(app, store, templates, today)
    first_run.install(app, store, auth, templates, today, geocode)
    send_workouts.install(app, store, runner, today, secret_box, watch_connect)
    calendar_feed.install(app, store, today, runner.now, secret_box)
    # The on-watch marker on Today's and the Week's session cards.
    templates.env.globals["watch_markers"] = lambda: send_workouts.markers(store, today())

    def to_setup() -> RedirectResponse | None:
        # A new instance asks a few questions before showing anyone else's plan.
        return None if store.is_set_up() else RedirectResponse("/setup", status_code=303)

    def to_week(monday: date, notice: str | None = None) -> RedirectResponse:
        """The week's own address, with a `WEEK_NOTICES` line at the top of the page when a form came too late."""
        query = f"?notice={notice}" if notice else ""
        return RedirectResponse(f"/week/{monday.isoformat()}{query}", status_code=303)

    class NotInPlan(Exception):
        """A week page or edit for a week the plan no longer has (an old link, or the season changed)."""

    @app.exception_handler(NotInPlan)
    async def not_in_plan(request: Request, e: NotInPlan) -> RedirectResponse:
        # The nearest week of the plan, rather than an error page.
        return RedirectResponse("/week", status_code=303)

    def plan_week_of(monday: date) -> Week:
        """The week starting ``monday``, of this season or a finished one (`service.season_with`)."""
        found = season_with(store, monday)
        week = next((w for w in found[1] if w.start == monday), None) if found else None
        if week is None:
            raise NotInPlan
        return week

    class WeekOver(Exception):
        """An edit to a week that is over (a page left open): finished weeks are a record and stay as they were."""

        def __init__(self, monday: date):
            self.monday = monday

    @app.exception_handler(WeekOver)
    async def week_over(request: Request, e: WeekOver) -> RedirectResponse:
        return to_week(e.monday, "over")

    def open_week_of(monday: date) -> Week:
        """The week an edit changes, if it isn't over yet (`WeekOver`)."""
        week = plan_week_of(monday)
        if is_past(week, today()):
            raise WeekOver(monday)
        return week

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        # Used by the container HEALTHCHECK: the app is up and its database answers.
        store.db.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    @app.get("/")
    def home() -> RedirectResponse:
        if redirect := to_setup():
            return redirect
        return RedirectResponse("/today", status_code=303)

    @app.get("/week")
    def this_week() -> RedirectResponse:
        if redirect := to_setup():
            return redirect
        weeks = season(store.settings())
        current = monday_of(today())
        current = min(max(current, weeks[0].start), weeks[-1].start)
        return to_week(current)

    @app.get("/today", response_class=HTMLResponse)
    def today_view(request: Request, log: str | None = None, error: str | None = None):
        """Today. ``log`` opens a session's "Done, but different" form; ``error`` names its field that was refused."""
        if redirect := to_setup():
            return redirect
        view = today_page.today_view(store, today(), runner.now(), open_log=log)
        return templates.TemplateResponse(request, "today.html", {**view, "log_error": error})

    @app.post("/today/sources-hint/dismiss")
    def dismiss_sources_hint():
        """ "Not now" on Today's "Your plan is ready" banner: it stays hidden."""
        store.set_state(today_page.SOURCES_HINT_DISMISSED, today().isoformat())
        return RedirectResponse("/today", status_code=303)

    @app.get("/session/{monday}/{session_id}", response_class=HTMLResponse)
    def session_page(
        request: Request,
        monday: date,
        session_id: str,
        back: str | None = Query(None, alias="from"),
        change: bool = False,
        error: str | None = None,
        link: bool = False,
    ):
        if redirect := to_setup():
            return redirect
        view = today_page.session_view(
            store, today(), monday, session_id, runner.now(), edit_log=change, link_open=link
        )
        if view is None:
            raise HTTPException(404, "That session is not in the plan.")
        c = view["card"]
        watch = send_workouts.session_card(
            store, monday, c.placement, today(), runner.now(), c.result.status is not None
        )
        context = {**view, "back": back, "watch": watch, "log_error": error}
        return templates.TemplateResponse(request, "session.html", context)

    def log_back(back: str, monday: date, session_id: str) -> str:
        """Where a log goes back to: Today, or the session's own page (with its "from")."""
        page = f"/session/{monday.isoformat()}/{session_id}"
        if back == "today":
            return "/today"
        return back if back in (page, f"{page}?from=today") else page

    @app.post("/session/{monday}/{session_id}/log")
    async def log_session(request: Request, monday: date, session_id: str):
        """Log a session by hand: done as planned, done with its minutes and effort, or skipped. It counts like a
        synced activity, and the rules that change the plan run again (a skipped key session is made up)."""
        form = await request.form()
        back = log_back(str(form.get("back") or ""), monday, session_id)
        now = runner.now()
        view = today_page.session_view(store, today(), monday, session_id, now)
        if view is None:
            raise HTTPException(404, "That session is not in the plan.")
        c = view["card"]
        settings = store.settings()
        if not today_page.can_log(c, today(), today_page.minute_now(settings, today(), now, athlete_zone(store, now))):
            raise HTTPException(409, "That session can't be logged: it isn't over, or it was synced.")
        how = str(form.get("how") or "")
        minutes, effort = c.minutes, c.planned_effort
        if how == "done":

            def refused(field: str) -> RedirectResponse:
                if back == "/today":
                    return RedirectResponse(f"/today?log={session_id}&error={field}#log-{session_id}", status_code=303)
                joiner = "&" if "?" in back else "?"
                return RedirectResponse(f"{back}{joiner}change=1&error={field}#log", status_code=303)

            text = str(form.get("minutes") or "").strip()
            if not text.isdigit() or not 1 <= int(text) <= 720:
                return refused("minutes")
            minutes = int(text)
            chosen = str(form.get("effort") or "").strip()
            if not chosen.isdigit() or not 1 <= int(chosen) <= 10:
                return refused("effort")
            effort = int(chosen)
        elif how not in ("planned", "skipped"):
            raise HTTPException(400, "Say whether the session was done or skipped.")
        p = c.placement
        start = datetime.combine(c.day, clock(first_minute(p)), tzinfo=settings.zone())
        store.save_log(
            SessionLog(
                monday,
                session_id,
                p.session.sport.value,
                p.session.name,
                start,
                "skipped" if how == "skipped" else "done",
                0 if how == "skipped" else minutes,
                None if how == "skipped" else effort,
                now,
            )
        )
        adapt_after_log(store, today(), now)
        return RedirectResponse(back, status_code=303)

    @app.post("/session/{monday}/{session_id}/log/remove")
    async def remove_log(request: Request, monday: date, session_id: str):
        """Remove a log by hand (Undo on Today's "You skipped" banner, Remove log on the session's page)."""
        form = await request.form()
        store.delete_log(monday, session_id)
        return RedirectResponse(log_back(str(form.get("back") or ""), monday, session_id), status_code=303)

    def linked_activity(value: str, monday: date) -> Activity:
        """The activity a link form names, done in the week of ``monday``."""
        key = links.parse_key(value)
        activity = store.activity(*key) if key else None
        if activity is None or not links.in_week(activity, monday, store.settings().zone()):
            raise HTTPException(400, "Pick an activity done this week.")
        return activity

    def link_to(monday: date, session_id: str, activity: Activity) -> None:
        week = plan_week_of(monday)
        schedule = week_schedule(store, week, today(), runner.now())
        try:
            links.link(store, schedule, session_id, activity, runner.now())
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        # The rules that change the plan run again: a linked key session is no longer made up.
        adapt_after_log(store, today(), runner.now())

    @app.post("/session/{monday}/{session_id}/link")
    async def link_activity(request: Request, monday: date, session_id: str):
        """Link an activity…: the session counts as done with the activity picked, whatever automatic matching
        would give it (`links`)."""
        form = await request.form()
        back = log_back(str(form.get("back") or ""), monday, session_id)
        link_to(monday, session_id, linked_activity(str(form.get("activity") or ""), monday))
        return RedirectResponse(back, status_code=303)

    @app.post("/session/{monday}/{session_id}/unlink")
    async def unlink_activity(request: Request, monday: date, session_id: str):
        """Unlink: automatic matching takes the session and its activities again."""
        form = await request.form()
        back = str(form.get("back") or "")
        store.unlink_session(monday, session_id)
        adapt_after_log(store, today(), runner.now())
        if back == "week":
            return to_week(monday)
        return RedirectResponse(log_back(back, monday, session_id), status_code=303)

    @app.post("/week/{monday}/link")
    async def link_from_week(request: Request, monday: date):
        """Link to a planned session…: an activity that wasn't planned counts for the session picked."""
        form = await request.form()
        session_id = str(form.get("session") or "")
        link_to(monday, session_id, linked_activity(str(form.get("activity") or ""), monday))
        if form.get("back") == "today":
            return RedirectResponse("/today", status_code=303)
        return to_week(monday)

    @app.post("/session/{monday}/{session_id}/version")
    def another_version(monday: date, session_id: str, back: str | None = Query(None, alias="from")):
        """Try another version: the session's next workout version, kept as a week edit; the re-solve that follows
        updates the watch."""
        view = today_page.session_view(store, today(), monday, session_id, runner.now())
        if view is None or view["versions"] is None:
            raise HTTPException(404, "That session has no other version.")
        session = view["card"].placement.session
        edits = store.edits(monday)
        edits.variants[session.id] = (session.variant + 1) % view["versions"][1]
        store.save_edits(monday, edits)
        after_week_edit(store, view["week"], today(), runner.now())
        query = "?from=today" if back == "today" else ""
        return RedirectResponse(f"/session/{monday.isoformat()}/{session_id}{query}", status_code=303)

    @app.get("/season", response_class=HTMLResponse)
    def season_page(request: Request, race: date | None = None):
        """This season, or with ``race`` the finished season that ended with that race (`service.next_season`)."""
        if redirect := to_setup():
            return redirect
        current = store.settings()
        past = store.past_seasons()
        settings = next((p for p in past if p.race_date == race), current) if race is not None else current
        if race is not None and settings is current:
            return RedirectResponse("/season", status_code=303)
        weeks = season(settings)
        ensure_solved(store, today(), now=runner.now())
        solved = store.schedules()
        tracked_from = store.tracked_from()
        if tracked_from is None and (logs := store.logs()):
            # No data source: done is what was logged, from the week of the first log.
            tracked_from = monday_of(min(log_day(log, settings.zone()) for log in logs))
        tracked = tracked_from is not None
        done = done_by_sport_by_week(store) if tracked else {}
        rows = []
        for w in weeks:
            s = solved.get(w.start)
            # Done for weeks that have started and end after the first synced activity, per sport.
            done_sports = (
                done.get(w.start, {})
                if tracked and w.start <= today() and w.start + timedelta(days=7) > tracked_from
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
                    "current": w.start <= today() < w.start + timedelta(days=7),
                    "past": is_past(w, today()),
                }
            )
        phases = phase_rows(weeks, today())
        past_rows = [r for r in rows if r["past"] and r["done"] is not None]
        done_past = sum(r["done"] for r in past_rows)
        planned_past = sum(r["planned"] or 0 for r in past_rows)
        now = today()
        in_plan = weeks[0].start <= now < weeks[-1].start + timedelta(days=7)
        load = season_load(store, settings, weeks, now)
        hours = [WeekHours(r["week"], r["planned_sports"], r["done_sports"], r["dropped"]) for r in rows]
        today_index = (now - weeks[0].start).days // 7 if in_plan else None
        return templates.TemplateResponse(
            request,
            "season.html",
            {
                "settings": settings,
                "rows": rows,
                "phases": phases,
                # Where Today and Race sit under the timeline: the middle of their week, in %.
                "today_at": tick(today_index, len(weeks)) if today_index is not None else None,
                "race_at": tick(len(weeks) - 1, len(weeks)),
                "tracked": tracked,
                "done_past": done_past,
                "planned_past": planned_past,
                "today": today(),
                "race": race_type(settings),
                "days_to_race": (settings.race_date - today()).days,
                "current": next((r["week"] for r in rows if r["current"]), None),
                "format_goal": format_goal,
                "format_km": format_km,
                "load": load,
                "load_desktop": chart(load.days, now, DESKTOP),
                "load_phone": chart(load.days, now, PHONE),
                "signed": signed,
                # A test week's tick; this week's says "Test · Today" in place of a separate Today tick.
                "tests": [(tick(w.index, len(weeks)), w.index == today_index) for w in weeks if w.test],
                "today_tested": today_index is not None and weeks[today_index].test,
                "hours_desktop": hours_chart(hours, now, HOURS_DESKTOP),
                "hours_phone": hours_chart(hours, now, HOURS_PHONE),
                "hours_rows": [hours_row(h, r["current"]) for h, r in zip(hours, rows, strict=True)],
                "next_test": next_test_week(weeks, now),
                "estimate": race_estimate(settings, race_type(settings), weeks, now),
                "start_note": starting_note(settings, weeks),
                "phase_notes": phase_notes(settings, weeks),
                # The other seasons, newest first: this one from a finished one, and every finished one.
                "this_season": current if settings is not current else None,
                "past_seasons": [p for p in reversed(past) if p is not settings],
            },
        )

    @app.get("/week/{monday}", response_class=HTMLResponse)
    def week_page(request: Request, monday: date):
        if redirect := to_setup():
            return redirect
        if monday.weekday() != 0:
            return to_week(monday_of(monday))
        response = render_week(request, monday, request.query_params)
        if (view := request.query_params.get("view")) in ("list", "calendar"):
            response.set_cookie(WEEK_VIEW, view, max_age=365 * 24 * 3600, path="/week", samesite="lax", httponly=True)
        return response

    def details_of(monday: date) -> tuple[Week, Schedule, dict | None]:
        """A week's stored planner details with the week's place in the season (`planner_details.week_words`)."""
        settings = store.settings()
        week = plan_week_of(monday)
        schedule = week_schedule(store, week, today(), runner.now())
        details = store.planner_details(monday)
        if details is not None and details.get("version") != planner_details.VERSION:
            details = None
        if details is not None:
            weeks = season(settings)
            target = adjusted_week(week, store.edits(monday)).hours
            details["week"] = planner_details.week_words(settings, week, target, len(weeks))
            actuals = actuals_for(store, schedule, today())
            linked = {
                p.session.id: " and ".join(links.activity_name(a) for a in actuals.session(p).activities)
                for p in schedule.placements
                if actuals.session(p).linked
            }
            planner_details.mark_linked(details, linked)
            planner_details.mark_skipped(details, store.edits(monday).choices)
        return week, schedule, details

    @app.get("/week/{monday}/details", response_class=HTMLResponse)
    def planner_details_page(request: Request, monday: date):
        """Planner details: why the week is as it is (`planner_details.py`), with "Show planner details" on."""
        if redirect := to_setup():
            return redirect
        if monday.weekday() != 0:
            return RedirectResponse(f"/week/{monday_of(monday).isoformat()}/details", status_code=303)
        if not store.settings().show_planner_details:
            return to_week(monday)
        week, schedule, details = details_of(monday)
        dates = [monday + timedelta(days=i) for i in range(7)]
        context = {
            "week": week,
            "details": details,
            "text": planner_details.text(details, f"Week {week.number}") if details else "",
            "week_dates": week_dates(dates[0], dates[6], today().year),
            "over": is_past(week, today()),
            "day_names": DAY_NAMES,
            "day_full": DAY_FULL_NAMES,
        }
        return templates.TemplateResponse(request, "planner_details.html", context)

    @app.get("/week/{monday}/details.txt")
    def planner_details_text(monday: date):
        if not store.settings().show_planner_details:
            raise HTTPException(404)
        week, _, details = details_of(monday_of(monday))
        if details is None:
            raise HTTPException(404)
        name = f"planner-details-week-{week.number}.txt"
        return PlainTextResponse(
            planner_details.text(details, f"Week {week.number}"),
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/week/{monday}/details.json")
    def planner_details_json(monday: date):
        if not store.settings().show_planner_details:
            raise HTTPException(404)
        week, _, details = details_of(monday_of(monday))
        if details is None:
            raise HTTPException(404)
        name = f"planner-details-week-{week.number}.json"
        return JSONResponse(details, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def hour_grid(settings, edits, windows, schedule, actuals, first_open: int, **more) -> time_grid.Grid:
        """The week (or a draft of it) by the hour, for the desktop's days and the phone's Calendar."""
        away = {d: away_there(a) for d in edits.away_days() if (a := edits.away_on(d)) is not None}
        now = None
        if schedule.week_start == monday_of(today()):
            now = today_page.minute_now(settings, today(), runner.now(), athlete_zone(store, runner.now()))
        return time_grid.build(
            windows,
            schedule,
            unplanned=actuals.unplanned,
            legs=commute_view.commute_rows(
                settings, schedule, set(edits.commute_off), first_open, set(away), edits.windows_off_commute(settings)
            ),
            leg_minutes=commute_view.leg_minutes(settings),
            usual=usual_window_names(settings),
            first_open=first_open,
            changed=set(edits.windows) - set(away),
            away=away,
            light=[day_light(settings, schedule.week_start, d) for d in range(7)],
            now=now,
            **more,
        )

    def render_week(request: Request, monday: date, params, rejected: WeekRejected | None = None, posted=None):
        """The Week page, with `params` as its query (which editor or Move… is open). With `rejected` (an edit that
        was refused, nothing saved), the forms it names show what was `posted`, with the error next to its field, or
        the error at the top of the page when no field is known (`form_refill`)."""
        settings = store.settings()
        week = plan_week_of(monday)
        schedule = week_schedule(store, week, today(), runner.now())
        edits = store.edits(monday)
        actuals = actuals_for(store, schedule, today())
        windows = week_windows(settings, edits)
        first_open = max(0, (today() - monday).days)
        away_days = edits.away_days()
        legs = commute_view.commute_rows(
            settings, schedule, set(edits.commute_off), first_open, away_days, edits.windows_off_commute(settings)
        )
        grid, unplanned_list = week_grid(
            windows, schedule, actuals.unplanned, today() - monday, legs, away_days, usual_window_names(settings)
        )
        by_hour = hour_grid(settings, edits, windows, schedule, actuals, first_open)
        editing = params.get("edit")
        editor = None
        if editing is not None and editing.isdigit() and first_open <= int(editing) <= 6:
            editor = window_editor(settings, edits, windows, int(editing), first_open, schedule)
            editor["block"] = params.get("block") == "1"
            editor["away"] = away_editor(settings, edits, int(editing), first_open, params.get("away") == "1", monday)
            if editor["away"] is not None and edits.away_on(int(editing)) is None:
                # A trip rarely keeps the home routine: a new away starts with the usual windows removed.
                for r in editor["rows"]:
                    r["removed"] = r["removed"] or r["usual"] is not None
        found = season_with(store, monday)
        weeks = found[1] if found else season(settings)
        dates = [monday + timedelta(days=d) for d in range(7)]
        forecast = weather.current_forecast(store, settings, runner.now())
        planned = not (is_past(week, today()) and store.schedule(monday) is None)

        draft_context = draft_page(settings, week, schedule, edits, windows, actuals, params) if planned else {}
        if draft_context.get("draft"):
            # Draft and This week are one grid with a switch: both show the same hours.
            shown = [(b.start, b.end) for b in draft_context["draft"]["hours_grid"].bands if not b.folded]
            by_hour = hour_grid(settings, edits, windows, schedule, actuals, first_open, also=shown)
        # On a phone the week is a list, or a calendar of one day at a time: the choice is kept (`week_page`).
        calendar = (params.get("view") or request.cookies.get(WEEK_VIEW)) == "calendar"
        on = params.get("on", "")
        linking = link_panel(settings, schedule, actuals, params) if planned else None
        response = templates.TemplateResponse(
            request,
            "week.html",
            {
                "week": week,
                "schedule": schedule,
                "unplanned": is_past(week, today()) and store.schedule(monday) is None,
                "grid": grid,
                "hours_grid": by_hour,
                "clock_text": time_grid.clock_text,
                "calendar": calendar,
                "on_day": int(on) if on in ("0", "1", "2", "3", "4", "5", "6") else first_open % 7,
                "dates": dates,
                # A dot under each past day and today; future days have no readiness.
                "readiness": readiness.stored(store, monday, min(monday + timedelta(days=6), today())),
                "forecasts": [
                    weather.day_forecast(settings, forecast, d, windows[i]) if d >= today() else None
                    for i, d in enumerate(dates)
                ],
                "changes": adaptation.rows(
                    week,
                    schedule,
                    edits,
                    weather.reason_icon,
                    settings.strength_fixed,
                    adaptation.postponed_later(week, schedule, edits, weeks, store.edits(monday + timedelta(days=7))),
                ),
                # The week's target after the hours rules' changes, for the header.
                "target_hours": adjusted_week(week, edits).hours,
                "show_planner_details": settings.show_planner_details,
                # Week ⋯ → Let the planner rearrange this week: only with a keep on a day still open (MAZ-474).
                "can_rearrange": not is_past(week, today()) and edits.can_rearrange(first_open),
                # Week ⋯ → Reset this week…, and its confirmation (?confirm=reset): what it clears.
                "can_reset": (can_reset := resettable(store, week, today(), runner.now())),
                "resetting": reset_confirmation(week) if can_reset and params.get("confirm") == "reset" else None,
                "window_changes": window_changes(settings, monday, edits, schedule),
                "editor": editor,
                "changed_days": set(edits.windows) - away_days,
                "away_days": away_days,
                "away_line": lambda d: away_line(edits, windows, d),
                "trip_clocks": trip_clocks(settings, edits, monday),
                "away_icons": AWAY_ICONS,
                "day_option": lambda d, phone: (
                    (monday + timedelta(days=d)).strftime("%a, %b %-d")
                    if phone
                    else f"{DAY_NAMES[d]} {(monday + timedelta(days=d)).day}"
                ),
                "day_full": DAY_FULL_NAMES,
                "first_open": first_open,
                "activity_rows": activity_rows(settings, edits),
                "activities_changed": edits.activities is not None,
                "activities": settings.activities,
                "blocked": edits.blocked,
                # Across seasons: the first week of one follows the last of the season before.
                "prev": monday - timedelta(days=7) if season_with(store, monday - timedelta(days=7)) else None,
                "next": monday + timedelta(days=7) if season_with(store, monday + timedelta(days=7)) else None,
                "today": today(),
                "moved_indoors": lambda p: moved_indoors(settings, schedule, p),
                "is_placement": lambda x: isinstance(x, Placement),
                "is_fixed": lambda x: isinstance(x, FixedEvent),
                "actuals": actuals,
                "tracked": store.tracked_from() is not None,
                # Workouts go to the watch only through intervals.icu: Apply says they're updated only then.
                "sends_workouts": send_workouts.connected(store),
                "unplanned_list": unplanned_list,
                "sport_minutes": sport_minutes(schedule),
                "card_info": lambda p: week_card(settings, p),
                "commute": settings.commute,
                "commute_skipped": edits.skipped_sessions(),
                "cv": commute_view,
                "no_commute": lambda d: commute_view.no_commute(settings, d),
                # Sessions a rule made easier carry the outline every change by the app has.
                "overfull": None if is_past(week, today()) else overfull(schedule, adjusted_week(week, edits)),
                # An other activity that left no day for a long session, or is hard the day before the race: Skip.
                "skips": [] if is_past(week, today()) else activity_skips(settings, edits, schedule),
                # A trip that leaves days with no window: the banner points at its Change, where Restore is.
                "trip_without_windows": next(
                    (a.days[0] for a in edits.away if no_window_days(settings, edits, a)), None
                ),
                "made_easier": {c.session for c in edits.active(ChangeKind.EASIER) if c.session},
                "next_session": next_session(
                    schedule,
                    actuals,
                    (today() - monday).days,
                    today_page.minute_now(settings, today(), runner.now(), athlete_zone(store, runner.now())),
                ),
                "day_title": today_page.day_label,
                "week_dates": week_dates(dates[0], dates[6], today().year),
                "week_dates_short": week_dates(dates[0], dates[6], today().year, "%b"),
                "this_week": monday_of(today()),
                "hm": hours_minutes,
                "activity_name": activity_name,
                "link_key": links.activity_key,
                "applied_rows": drafts.applied_rows(settings, edits, schedule),
                # Your call (docs/design/screens/decisions.html): the decisions waiting, the sessions they are about,
                # the athlete's answers with Undo, and the one open in its sheet (?decide=).
                **decision_context(schedule, edits, first_open, params, is_past(week, today()), can_reset),
                "draft": None,
                "drag": None,
                "light": None,
                "moving": None,
                "linking": linking,
                "movable": set(),
                "activity_keys": {},
                "confirm": None,
                "acting": None,
                "reviewing": False,
                "draft_days": None,
                "draft_calendar_strip": None,
                # The phone's head and day strip (docs/design/screens/week-phone.html).
                "strip": week_phone.strip(schedule, actuals, dates, today(), first_open),
                "hours_bar": week_phone.hours_bar(schedule, actuals, sport_minutes(schedule)),
                "fold": lambda d: week_phone.fold(schedule, actuals, d),
                "day_ids": week_phone.DAY_IDS,
                "draft_free": lambda d, name: False,
                "not_saved": rejected.message if rejected and not (rejected.field and rejected.forms) else None,
                "notice": WEEK_NOTICES.get(params.get("notice", "")),
                # A finished week is a record: no Undo, Remove or day edits on it (`open_week_of`).
                "finished": is_past(week, today()),
                **draft_context,
            },
        )
        if rejected is None:
            return response
        page = response.body.decode()
        if rejected.forms and f'id="{rejected.forms[0]}"' not in page:
            # The form isn't on the page (a day that is over has no editor): the error goes at the top.
            return render_week(request, monday, params, WeekRejected(rejected.message), posted)
        problem = form_refill.Problem(rejected.message, rejected.field) if rejected.field else None
        for i, form_id in enumerate(rejected.forms):
            # The editor is on the page twice (desktop and phone): each copy has its own error.
            error_id = form_refill.ERROR_ID if i == 0 else f"{form_id}-error"
            page = form_refill.refill(page, form_id, posted or {}, problem, error_id=error_id)
        return HTMLResponse(page, status_code=400)

    def link_panel(settings: Settings, schedule: Schedule, actuals, params) -> dict | None:
        """Link to a planned session… for the activity ``?link=`` names (docs/design/screens/week.html: link): the
        week's sessions, the ones not done first."""
        key = links.parse_key(params.get("link") or "")
        activity = store.activity(*key) if key else None
        if activity is None or not links.in_week(activity, schedule.week_start, settings.zone()):
            return None
        current = store.links(schedule.week_start).get(key)
        rows = []
        for ch in links.session_choices(schedule, activity, actuals, settings.zone()):
            p = ch.placement
            if ch.linked and ch.done_with:
                note = f"Linked to {ch.done_with}"
            elif ch.done_with:
                note = f"Done with {ch.done_with}"
            elif ch.missed:
                note = "Missed"
            else:
                note = "Not done yet"
            rows.append(
                {
                    "value": p.session.id,
                    "what": p.session.name,
                    "sport": p.session.sport.value,
                    "detail": f"{DAY_NAMES[p.day]} {format_clock(p.start)} · {duration(p.total_minutes)}",
                    "note": note,
                    "done": ch.done,
                    "checked": current is not None and current[1] == p.session.id,
                }
            )
        return {
            "key": links.activity_key(activity),
            "name": activity_name(activity),
            "sport": activity.sport,
            "icon": activity.sport if activity.sport in ("swim", "bike", "run", "strength") else "other",
            "detail": " · ".join(today_page.activity_facts(settings, activity)),
            "rows": rows,
            "back": "today" if params.get("from") == "today" else "week",
        }

    def opens_at(settings: Settings, week: Week) -> int:
        """The first minute a move can start on today (0 on a week that hasn't started)."""
        return drafts.opens_at(week, today(), runner.now().astimezone(athlete_zone(store, runner.now())))

    def draft_page(settings, week, schedule, edits, windows, actuals, params) -> dict:
        """The draft week under the grid (if one is open), what can be dragged where, and Move…"""
        now = today()
        found = drafts.current(store, week, now, runner.now())
        first_open = drafts.first_open_day(week, now)
        opens = opens_at(settings, week)
        out: dict = {}
        active = schedule
        active_edits = edits
        if found is not None:
            draft, draft_schedule = found
            active, active_edits = draft_schedule, drafts.draft_edits(settings, edits, draft)
            stays = drafts.done_sessions(store, draft_schedule, now) | {k.session for k in edits.keep}
            view = drafts.view(settings, week, schedule, draft, draft_schedule, stays, first_open)
            draft_legs = commute_view.commute_rows(
                settings,
                draft_schedule,
                set(active_edits.commute_off),
                drafts.first_open_day(week, now),
                active_edits.away_days(),
                active_edits.windows_off_commute(settings),
            )
            grid, _ = week_grid(windows, draft_schedule, [], now - week.start, draft_legs)
            for g in view["ghosts"]:
                row = next((r for r in grid if r["name"] == g["window"]), None)
                if row is not None:
                    cell = row["cells"][g["day"]]
                    cell["items"].append({"kind": "ghost", **g})
                    cell.pop("none", None)
            view["grid"] = grid
            week_hours = hour_grid(settings, edits, windows, schedule, actuals, first_open).bands
            view["hours_grid"] = hour_grid(
                settings,
                active_edits,
                windows,
                draft_schedule,
                actuals,
                first_open,
                was=schedule,
                dropped=view["ghosts"],
                also=[(b.start, b.end) for b in week_hours if not b.folded],
            )
            out["draft"] = view
            confirm = params.get("confirm")
            out["confirm"] = confirm if confirm in ("apply", "discard") else None
            # The phone lists the days the draft changes (all those still to come while it changes none), with its
            # day strip, and Review opens what it changes in a sheet.
            shown = week_phone.changed_days(
                schedule, draft_schedule, view["ghosts"], first_open, draft.moves, set(view["marks"])
            )
            out["draft_days"] = shown or list(range(first_open, 7))
            out["reviewing"] = params.get("review") == "1"
            # A window the move emptied: "Evening · free in the draft".
            out["draft_free"] = lambda d, name: any(p.day == d and p.window == name for p in schedule.placements)
            dates = [week.start + timedelta(days=d) for d in range(7)]
            out["draft_strip"] = week_phone.strip(
                draft_schedule, actuals, dates, now, first_open, out["draft_days"], prefix="draft-"
            )
            out["draft_calendar_strip"] = week_phone.strip(draft_schedule, actuals, dates, now, first_open)
        done = drafts.done_sessions(store, active, now)
        things = drafts.movables(settings, active, active_edits, found[0] if found else None, first_open, done)
        gap = settings.changeover_minutes
        held = drafts.holds(store, week, now, active, found[0] if found else None)
        drag = {}
        for key, thing in things.items():
            found_targets = drafts.targets(
                settings, active, windows, thing, first_open, gap, opens, edits.away_map(), held
            )
            p = thing.placement
            drag[key] = {
                "name": thing.name,
                "minutes": thing.minutes,
                "from": drafts.where(thing.day, thing.start),
                "days": time_grid.verdicts(found_targets, first_open),
                # Outdoors: while it is dragged, the dark hours are shaded.
                "outdoors": p is not None and not p.indoor and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK),
                "targets": {
                    f"{t.day}|{t.window.name}": {
                        "ok": t.ok,
                        "reason": t.reason,
                        "from": minute_of(t.window.start),
                        "to": minute_of(t.window.end),
                        "times": time_runs(t.times),
                        "open": time_grid.open_ranges(
                            t.times, minute_of(t.window.start), minute_of(t.window.end), thing.minutes
                        ),
                        "short": time_grid.short_reason(t.reason),
                        "slots": [
                            {"p": sl.position, "label": sl.label, "times": sl.times, "light": sl.light}
                            for sl in t.slots
                        ],
                    }
                    | ({"swap": t.swap.text} if t.swap else {})
                    | ({"cost": "; ".join(t.cost)} if t.cost else {})
                    for t in found_targets
                },
            }
        out["drag"] = drag
        out["light"] = [day_light(settings, week.start, d) for d in range(7)]
        out["movable"] = set(things)
        out["activity_keys"] = {
            (t.event.day, t.event.start, t.event.label): k for k, t in things.items() if t.event is not None
        }
        acting = params.get("act")
        if acting in things:
            # A session's actions on a phone (its "…"): Move… and Open session, in a sheet.
            thing = things[acting]
            p = thing.placement
            card = week_card(settings, p) if p is not None else None
            out["acting"] = {
                "key": acting,
                "name": thing.name,
                "day": thing.day,
                "sport": p.session.sport.value if p is not None else "other",
                "icon": card["sport_icon"] if card else "other",
                "hard": bool(card and card["hard"]) or bool(thing.event is not None and thing.event.hard),
                "line": week_phone.actions_line(thing, card),
                "href": f"/session/{week.start.isoformat()}/{p.session.id}" if p is not None else None,
            }
            if p is not None and found is None:
                # Not this week (`service.skip_session`): in the week, not a draft.
                out["acting"]["skip"] = f"/week/{week.start.isoformat()}/sessions/{p.session.id}/skip"
                out["acting"]["skip_words"] = skip_words(p.session)
            if p is not None and store.tracked_from() is not None and week.start + timedelta(days=p.day) <= now:
                # Done another way: link it to what was done (`links`), or unlink it.
                base = f"/session/{week.start.isoformat()}/{p.session.id}"
                out["acting"]["link"] = f"{base}?link=1&from=week#link"
                if actuals.session(p).linked:
                    out["acting"]["unlink"] = f"{base}/unlink"
        key = params.get("move")
        if key in things:
            out["moving"] = move_panel(
                settings,
                week,
                things[key],
                drafts.targets(settings, active, windows, things[key], first_open, gap, opens, edits.away_map(), held),
                params.get("day"),
                first_open,
                active,
            )
        return out

    async def edit_week(
        monday: date,
        change: Callable[[WeekEdits, Settings, dict], None],
        request: Request,
        forms: tuple[str, ...] = (),
        params: dict | None = None,
    ):
        """Applies `change` to the week's edits and re-plans. A change that is refused saves nothing: the Week page
        comes back (with `params` as its query) and the `forms` it came from hold what was posted, the error next to
        its field."""
        week = open_week_of(monday)
        posted = await request.form()
        settings = store.settings()
        edits = store.edits(monday)
        try:
            change(edits, settings, dict(posted))
        except (ValueError, ValidationError, KeyError) as e:
            return render_week(request, monday, params or {}, WeekRejected.of(e, forms), posted)
        store.save_edits(monday, edits)
        after_week_edit(store, week, today(), runner.now())
        return to_week(monday)

    def reset_confirmation(week: Week) -> list[str]:
        """What Reset this week clears, a line each."""
        edits, after = reset_edits(store, week, today(), runner.now())
        row = store.draft(week.start)
        return decisions_view.reset_lines(edits, after, len(row[0].moves) if row else 0)

    def decision_context(schedule, edits, first_open: int, params, finished: bool, can_reset: bool) -> dict:
        waiting = [] if finished else decisions_view.open_decisions(schedule, first_open)
        sid = params.get("decide")
        return {
            "decisions": waiting,
            "asking": {d.session for d in waiting if not d.dropped},
            "chose": decisions_view.chosen(edits),
            "choice_rows": decisions_view.choice_rows(edits, changed_since_reset=can_reset),
            "deciding": next((d for d in waiting if d.session == sid), None),
        }

    @app.post("/week/{monday}/decide/accept-all")
    async def decide_accept_all(request: Request, monday: date):
        """Accept all as planned: every open decision kept where it is (`service.accept_all`)."""
        week = open_week_of(monday)
        try:
            accept_all(store, week, today(), runner.now())
        except ValueError as e:
            if str(e) == "no such decision":
                return to_week(monday, "decided")
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/decide/{session_id}")
    async def decide(request: Request, monday: date, session_id: str):
        """The athlete's answer to a decision (Your call): keep, move:<n>, free:<n> or skip (`service.choose`)."""
        week = open_week_of(monday)
        form = await request.form()
        kind, _, index = str(form.get("choice") or "").partition(":")
        if kind not in ("keep", "move", "free", "skip") or (index and not index.isdigit()):
            return refused(request, monday, ValueError("Pick what happens to the session."), {"decide": session_id})
        try:
            choose(store, week, session_id, kind, today(), runner.now(), int(index) if index else None)
        except ValueError as e:
            if str(e) in ("no such decision", "no such choice"):
                return to_week(monday, "decided")
            return refused(request, monday, e)
        if form.get("back") == "today":
            return RedirectResponse("/today", status_code=303)
        return to_week(monday)

    @app.post("/week/{monday}/rearrange")
    async def rearrange_week(request: Request, monday: date):
        """Let the planner rearrange this week: every keep comes off, with Undo (`service.rearrange`)."""
        week = open_week_of(monday)
        try:
            rearrange(store, week, today(), runner.now())
        except ValueError as e:
            if str(e) == "nothing kept":
                return to_week(monday, "rearranged")
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/reset")
    async def reset_whole_week(request: Request, monday: date):
        """Reset this week: everything the athlete changed comes off, with Undo (`service.reset_week`)."""
        week = open_week_of(monday)
        try:
            reset_week(store, week, today(), runner.now())
        except ValueError as e:
            if str(e) == "nothing to reset":
                return to_week(monday, "reset")
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/sessions/{session_id}/skip")
    async def skip_week_session(request: Request, monday: date, session_id: str):
        """Skip a session this week from its "…" (`service.skip_session`); Undo is its row under Changes."""
        week = open_week_of(monday)
        try:
            skip_session(store, week, session_id, today(), runner.now())
        except ValueError as e:
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/choices/{index}/undo")
    async def undo_decision(request: Request, monday: date, index: int):
        """Undo an answer to a decision: the session goes back to the planner (`service.undo_choice`)."""
        week = open_week_of(monday)
        try:
            undo_choice(store, week, index, today(), runner.now())
        except ValueError as e:
            if str(e) == "no such change":
                return to_week(monday, "undone")
            return refused(request, monday, e)
        return to_week(monday)

    def refused(request: Request, monday: date, e: Exception, params: dict | None = None):
        """The Week page again, the reason the action was refused at its top."""
        plan_week_of(monday)
        return render_week(request, monday, params or {}, WeekRejected.of(e))

    def known_activity(settings: Settings, activity_id: str) -> str:
        if settings.activity(activity_id) is None:
            raise ValueError("no such activity")
        return activity_id

    @app.post("/week/{monday}/activities/add")
    async def add_activity(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            current = occurrences_for(settings, edits)
            with field_named("activity"):
                activity = known_activity(settings, str(form.get("activity") or ""))
            with field_named("weekday"):
                weekday = int(str(form.get("weekday")))
            with field_named("start"):
                start = parse_clock(str(form.get("start") or ""))
            with field_named("minutes"):
                minutes = int(str(form["minutes"])) if form.get("minutes") else None
                current.append(Occurrence(activity=activity, weekday=weekday, start=start, minutes=minutes))
            edits.activities = current

        return await edit_week(monday, change, request, forms=("add-activity",))

    @app.post("/week/{monday}/activities/{index}/remove")
    async def remove_activity(request: Request, monday: date, index: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            current = occurrences_for(settings, edits)
            if not 0 <= index < len(current):
                raise ValueError("no such activity this week")
            del current[index]
            edits.activities = current

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/activities/restore")
    async def restore_activity(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            wanted = Occurrence(
                activity=known_activity(settings, str(form["activity"])),
                weekday=int(form["weekday"]),
                start=parse_clock(str(form["start"])),
            )
            current = occurrences_for(settings, edits)
            if not any(wanted.same_time(o) for o in current):
                current.append(wanted)
            edits.activities = current

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/activities/reset")
    async def reset_activities(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            edits.activities = None

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/blocked/add")
    async def add_blocked(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            with field_named("weekday"):
                weekday = int(str(form.get("weekday")))
            with field_named("start"):
                start = parse_clock(str(form.get("start") or ""))
            with field_named("end"):
                end = parse_clock(str(form.get("end") or ""))
                edits.blocked.append(BlockedTime(weekday=weekday, start=start, end=end))

        return await edit_week(monday, change, request, forms=("add-blocked",))

    @app.post("/week/{monday}/blocked/{index}/remove")
    async def remove_blocked(request: Request, monday: date, index: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if not 0 <= index < len(edits.blocked):
                raise ValueError("no such blocked time")
            del edits.blocked[index]

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/windows/{day}")
    async def change_windows(request: Request, monday: date, day: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if not 0 <= day <= 6:
                raise ValueError("no such day")
            also = same_days(edits, day, form, max(0, (today() - monday).days))
            set_day_windows(settings, edits, day, form, also)

        return await edit_week(monday, change, request, forms=EDITOR_FORMS, params={"edit": str(day)})

    @app.post("/week/{monday}/windows/{day}/undo")
    async def undo_windows(request: Request, monday: date, day: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if day not in edits.windows:
                raise ValueError("no change to undo")
            group = edits.window_group(day)  # one change on several days: Undo restores every day it touched
            for d in group:
                _undo_day_windows(edits, d)
            edits.ungroup(set(group))

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/commute/{day}/keep")
    async def keep_commute(request: Request, monday: date, day: int):
        """Undo "no commute" on a day whose usual windows were all changed: the commute stays that day."""

        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if day not in edits.windows_off_commute(settings):
                raise ValueError("no change to undo")
            edits.commute_kept = sorted([*edits.commute_kept, day])

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/away/{day}")
    async def change_away(request: Request, monday: date, day: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            set_away(settings, edits, day, form, max(0, (today() - monday).days), store.schedule(monday))

        params = {"edit": str(day), "away": "1"}
        return await edit_week(monday, change, request, forms=EDITOR_FORMS, params=params)

    @app.post("/week/{monday}/away/{day}/undo")
    async def undo_away(request: Request, monday: date, day: int):
        """No longer away: the days as they were before the trip, and the week solved around where each session
        was before it, so sessions the trip didn't need to move (tests especially) don't trade days."""
        week = open_week_of(monday)
        edits = store.edits(monday)
        away = remove_away(edits, day)
        if away is None:  # undone already, in another tab
            return to_week(monday, "undone")
        store.save_edits(monday, edits)
        first_open = max(0, (today() - monday).days)
        before = {k.session: (k.weekday, k.window) for k in away.placed_before if k.weekday >= first_open}
        after_week_edit(store, week, today(), runner.now(), previous=before)
        return to_week(monday)

    @app.post("/week/{monday}/away/swap/{session_id}/undo")
    async def undo_swap(request: Request, monday: date, session_id: str):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if not edits.away:
                raise ValueError("not away this week")
            if session_id not in edits.unswapped:
                edits.unswapped = [*edits.unswapped, session_id]

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/changes/{key}/undo")
    async def undo_change(request: Request, monday: date, key: str):
        week = open_week_of(monday)
        form = await request.form()
        try:
            undo(store, week, key, today(), runner.now())
        except ValueError as e:
            if str(e) == "no such change":  # undone already, in another tab
                return to_week(monday, "undone")
            return refused(request, monday, e)
        if form.get("back") == "today":
            return RedirectResponse("/today", status_code=303)
        return to_week(monday)

    @app.post("/week/{monday}/commute/{day}/skip")
    async def skip_commute(request: Request, monday: date, day: int):
        """Skip commute today: the day's session goes whole into a window. Undo is a row under Changes."""
        week = open_week_of(monday)
        form = await request.form()
        if not 0 <= day <= 6 or store.settings().commute is None:
            return refused(request, monday, ValueError("There is no commute that day."))
        edits = store.edits(monday)
        if day not in edits.commute_off:
            edits.commute_off = sorted([*edits.commute_off, day])
            # The sessions on that day's commute: they go into a window, and the change names them.
            schedule = store.schedule(monday)
            on_legs = [p.session.id for p in (schedule.placements if schedule else []) if p.day == day and p.legs]
            if on_legs:
                edits.commute_skipped[day] = on_legs
            store.save_edits(monday, edits)
            after_week_edit(store, week, today(), runner.now())
        back = form.get("back")
        if back == "today":
            return RedirectResponse("/today", status_code=303)
        if isinstance(back, str) and back.startswith("/session/"):
            return RedirectResponse(back, status_code=303)
        return to_week(monday)

    def to_draft(monday: date) -> RedirectResponse:
        return RedirectResponse(f"/week/{monday.isoformat()}#draft", status_code=303)

    async def draft_action(
        request: Request, monday: date, action: Callable[[Week], object], params: dict | None = None
    ):
        """Changes the draft; refused, the Week page comes back (Move… open, with `params`) with the reason."""
        week = open_week_of(monday)
        try:
            action(week)
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        except ValueError as e:
            return refused(request, monday, e, params)
        return to_draft(monday)

    def posted_id(form, name: str = "draft") -> str | None:
        """The draft a form was posted from (`Draft.id`), or None from a form that doesn't say."""
        value = str(form.get(name) or "")
        return value or None

    @app.post("/week/{monday}/draft/move")
    async def draft_move(request: Request, monday: date):
        form = await request.form()
        where = str(form.get("where", ""))
        key = str(form.get("key", ""))
        try:
            # A time ("Evening@17:15", or a drop's window and start) or a place before or after what is there.
            at = str(form.get("start", ""))
            if "@" in where:
                window, at = where.rsplit("@", 1)
                position = "0"
            else:
                window, position = (
                    where.rsplit("|", 1) if where else (str(form["window"]), str(form.get("position", 0)))
                )
            day, pos = int(str(form["day"])), int(position)
            start = parse_clock(at) if at else None
        except (KeyError, ValueError):
            chosen = str(form.get("day", ""))
            params = {"move": key, **({"day": chosen} if chosen else {})}
            return refused(request, monday, ValueError("Choose a day and a time."), params)

        def move(week: Week) -> object:
            opens = opens_at(store.settings(), week)
            return drafts.move(store, week, today(), key, day, window, pos, opens, runner.now(), start)

        return await draft_action(request, monday, move, {"move": key, "day": str(day)})

    @app.post("/week/{monday}/draft/moves/{index}/undo")
    async def draft_undo_move(request: Request, monday: date, index: int):
        form = await request.form()
        draft_id, key = posted_id(form), posted_id(form, "key")
        return await draft_action(
            request,
            monday,
            lambda week: drafts.undo_move(store, week, today(), index, runner.now(), draft_id, key),
        )

    @app.post("/week/{monday}/draft/reset")
    async def draft_reset(request: Request, monday: date):
        draft_id = posted_id(await request.form())
        return await draft_action(
            request, monday, lambda week: drafts.reset(store, week, today(), runner.now(), draft_id)
        )

    @app.post("/week/{monday}/draft/apply")
    async def draft_apply(request: Request, monday: date):
        week = open_week_of(monday)
        draft_id = posted_id(await request.form())
        try:
            drafts.apply(store, week, today(), runner.now(), draft_id)
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        except ValueError as e:
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/draft/discard")
    async def draft_discard(request: Request, monday: date):
        week = open_week_of(monday)
        try:
            drafts.discard(store, week, posted_id(await request.form()))
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        return to_week(monday)

    @app.post("/week/{monday}/applied/{index}/undo")
    async def undo_applied(request: Request, monday: date, index: int):
        week = open_week_of(monday)
        draft_id = posted_id(await request.form())
        try:
            drafts.undo_apply(store, week, today(), index, runner.now(), draft_id)
        except drafts.Stale as e:
            return to_week(monday, e.notice)
        except ValueError as e:
            return refused(request, monday, e)
        return to_week(monday)

    @app.post("/week/{monday}/resolve")
    async def resolve(request: Request, monday: date):
        return await edit_week(monday, lambda edits, settings, form: None, request)

    def box() -> tuple[SecretBox | None, str | None]:
        try:
            return secret_box(), None
        except SecretError as e:
            return None, str(e)

    def sources_context(
        request: Request, garmin_saved: bool, garmin_error: str | None, health_token: str | None = None
    ) -> dict:
        now = runner.now()
        tz = store.settings().zone()
        rows = job_rows(runner, now, tz)
        box_now, box_error = box()
        return {
            "garmin_key": garmin.key_status(store, today()),
            "garmin_job": next((r for r in rows if r.name == garmin.JOB), None),
            "garmin_weeks": garmin.history_weeks(store, today()),
            "garmin_saved": garmin_saved,
            "garmin_error": garmin_error,
            "secret_ready": box_now is not None,
            "secret_error": box_error,
            "job_rows": rows,
            "health": health_import.status(store, now, health_token),
            "health_request": health_import.request_id(),
            "health_url": health_import.endpoint_url(request),
            "health_last": health_import.last_data_text(health_import.last_received(store), now, tz),
            "macrofactor": macrofactor.status(store, request),
            "weather_job": next((r for r in rows if r.name == weather.FORECAST_JOB), None),
            "watch": send_workouts.settings_view(store, now),
            "watch_job": next((r for r in rows if r.name == send_workouts.JOB), None),
            "watch_saved": request.query_params.get("watch_saved") == "true",
            "watch_error": request.query_params.get("watch_error"),
            "watch_disconnected": request.query_params.get("watch_disconnected") == "true",
            "watch_withdrawn": request.query_params.get("watch_withdrawn"),
            "watch_left": request.query_params.get("watch_left") == "true",
            "garmin_disconnected": request.query_params.get("garmin_disconnected") == "true",
            "weather_place": store.settings().location.name if store.settings().location else None,
            "calendar": calendar_feed.settings_view(store, box_now, request, now),
            "calendar_off": request.query_params.get("calendar_off") == "true",
            "calendar_error": request.query_params.get("calendar_error"),
        }

    def saved_text(request: Request) -> str | None:
        """What a page says after its save: re-planned, nothing moved, or a new season."""
        q = request.query_params
        if q.get("saved") != "true":
            return None
        if q.get("season") == "new":
            return new_season_text(store.settings())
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

    @app.get("/settings", response_class=HTMLResponse)
    def settings_index(request: Request):
        """Settings: an index of groups, each row with its current value (settings_view)."""
        moved = legacy_settings_url(request)
        if moved:
            return RedirectResponse(moved, status_code=303)
        settings = store.settings()
        weeks = season(settings)
        src = sources_context(request, False, None)
        new_tests = test_results_view(settings, threshold_tests.latest(store, weeks, today())) is not None
        return templates.TemplateResponse(
            request,
            "settings/index.html",
            {
                **src,
                "nav": settings_view.nav(None),
                "groups": settings_view.index_groups(settings, src, STRENGTH_LABELS, new_tests),
                "saved": saved_text(request),
                "anchors": settings_view.ANCHORS,
            },
        )

    @app.get("/settings/connections", response_class=HTMLResponse)
    def settings_connections(request: Request):
        src = sources_context(request, False, None)
        return templates.TemplateResponse(
            request,
            "settings/connections.html",
            {
                **src,
                "nav": settings_view.nav("connections"),
                "page": settings_view.PAGES["connections"],
                "rows": settings_view.connection_rows(src),
            },
        )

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
        token = health_tokens.shown(store, health_token, runner.now()) if health_token else None
        response = templates.TemplateResponse(
            request,
            "settings/service.html",
            {
                **sources_context(request, garmin_saved, garmin_error, token),
                "nav": settings_view.nav("connections"),
                "service": service,
            },
        )
        if token or (slug == "calendar" and calendar_feed.is_on(store)):  # the page shows a secret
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
    ):
        """One Settings page with its section of the settings form. With `posted` (a rejected save), the page shows
        what was posted, nothing saved, with the error next to its field (`form_refill`)."""
        settings = store.settings()
        if posted is not None:
            # A facility whose hours were being edited stays in its edit row.
            edit = next((f.value for f in Facility if f"fac_{f.value}_weekdays" in posted), edit)
        saved = saved_text(request) if posted is None else None
        response = templates.TemplateResponse(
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
                "phases": phase_rows(weeks, today()),
                "limits": (MIN_WEEKS, MAX_WEEKS),
                "format_goal": format_goal,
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
                "bar_split": first_run.shown_split(settings, today())
                or race_type(settings).sport_split(settings)[first_run.first_split(settings)[0]],
                "run_hints": first_run.run_limit_hints(settings, today()),
                "home_hours": home_hours_text(settings),
                "intensities": list(ActivityIntensity),
                "months": MONTHS,
                "facilities": facility_rows(settings),
                "building_choices": building_choices(settings),
                "editing_facility": edit,
                # ?edit=<activity id> opens that other activity's form, as ?edit=pool opens a facility's.
                "editing_activity": edit,
                "routine": routine_rows(settings),
                "format_clock": format_clock,
                "thresholds": threshold_fields(settings),
                "thresholds_note": thresholds_note(settings, weeks),
                "starting_hint": starting_hint(store, settings, today()),
                "test_results": test_results_view(settings, threshold_tests.latest(store, weeks, today())),
                "zones": zones(settings),
                "deleted": deleted,
            },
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
                store, box()[0], str(form.get("key") or ""), date.fromisoformat(expires) if expires else None
            )
        except garmin.KeyRejected as e:
            return RedirectResponse(f"/settings/connections/garmin?garmin_error={_short(e)}", status_code=303)
        except ValueError:
            return RedirectResponse(
                f"/settings/connections/garmin?garmin_error={_short(ValueError('Check the expiry date.'))}",
                status_code=303,
            )
        if runner.started:
            # Sync straight away with the new key (the first sync loads 8 weeks of history).
            asyncio.get_running_loop().create_task(_run_quietly(runner, garmin.JOB))
        return RedirectResponse("/settings/connections/garmin?garmin_saved=true", status_code=303)

    @app.post("/settings/garmin/disconnect")
    def disconnect_garmin():
        garmin.disconnect(store)
        return RedirectResponse("/settings/connections/garmin?garmin_disconnected=true", status_code=303)

    @app.post("/settings/health/token")
    async def new_health_token(request: Request):
        # One token per form however often it is posted (a double-click, a resubmit), then a GET that shows it
        # (`TokenRequests`): the URL carries the form's id, never the token.
        form = await request.form()
        shown_as = health_tokens.create(store, str(form.get("request") or ""), runner.now())
        return RedirectResponse(f"/settings/connections/apple-health?health_token={shown_as}", status_code=303)

    @app.post("/settings/calendar/on")
    def calendar_on():
        # Turn on and Regenerate link: a new token, the old one (if any) refused from now on.
        try:
            calendar_feed.turn_on(store, box()[0])
        except calendar_feed.CalendarError as e:
            return RedirectResponse(f"/settings/connections/calendar?calendar_error={_short(e)}", status_code=303)
        return RedirectResponse("/settings/connections/calendar", status_code=303)

    @app.get("/settings/calendar/regenerate", response_class=HTMLResponse)
    def confirm_calendar_regenerate(request: Request):
        if not calendar_feed.is_on(store):
            return RedirectResponse("/settings/connections/calendar", status_code=303)
        return templates.TemplateResponse(request, "confirm_calendar.html", {})

    @app.post("/settings/calendar/regenerate")
    def calendar_regenerate():
        return calendar_on()

    @app.post("/settings/calendar/off")
    def calendar_off():
        calendar_feed.turn_off(store)
        return RedirectResponse("/settings/connections/calendar?calendar_off=true", status_code=303)

    @app.post("/settings/calendar/private")
    async def calendar_private(request: Request):
        form = await request.form()
        calendar_feed.set_private_only(store, form.get("private_only") == "on")
        return RedirectResponse("/settings/connections/calendar", status_code=303)

    @app.post("/settings/jobs/{name}/run")
    async def run_job_now(request: Request, name: str):
        try:
            await runner.run(name)
        except UnknownJob as e:
            raise HTTPException(404, "No such job.") from e
        except AlreadyRunning:
            pass
        # Back where Run now or Try now was pressed: Connections, or the service's own page.
        return RedirectResponse(_back_in_settings(request, "/settings/connections#sync"), status_code=303)

    @app.post("/garmin/remind-later")
    def garmin_remind_later():
        garmin.remind_later(store, today())
        return RedirectResponse("/", status_code=303)

    @app.post("/settings/thresholds/tests")
    def use_test_results(request: Request, background: BackgroundTasks):
        """Use the thresholds read from the latest test week's synced tests (`threshold_tests`)."""
        current = store.settings()
        results = threshold_tests.latest(store, season(current), today())
        values = results.new_for(current) if results else {}
        if values:
            update = {**values, "thresholds_updated": today(), **history_update(current, values, today())}
            try:
                n = save_and_replan(
                    store, current, current.model_copy(update=update), today(), runner.now(), later=background.add_task
                )
            except NotApplied:
                return render_settings(request, settings_view.PAGES["thresholds"], error=NOT_APPLIED)
            return RedirectResponse(
                f"/settings/thresholds?saved=true{'' if n else '&replanned=0'}#saved", status_code=303
            )
        return RedirectResponse("/settings/thresholds?saved=true#saved", status_code=303)

    @app.post("/settings")
    async def save_settings(request: Request, background: BackgroundTasks):
        form = await request.form()
        current = store.settings()
        # Each page posts its own section; the rest of the settings stay as they are. A form naming no page (the
        # setup's, an old tab) is read whole.
        page = settings_view.PAGES.get(str(form.get("page") or ""))
        sections = {page.section} if page and page.section else None

        # A rejected save is shown again on the page it came from, or the page of the section it is about.
        def shown_on(section: str | None) -> settings_view.Page:
            return page or settings_view.PAGE_OF_SECTION.get(section or "", settings_view.PAGES["hours"])

        try:
            settings = settings_from_form(current, form, geocode, today(), sections=sections)
            # A race after the one that is over starts a new season; the finished one stays readable.
            settings, finished_season = next_season(store, current, settings, today())
            if finished_season is None:
                # Finished weeks stay as they were; the plan changes from the current week on.
                settings = keep_finished_weeks(current, settings, today(), store.schedules().keys())
            settings = with_starting_volume(store, current, settings, today())
            season(settings)
        except Rejected as e:
            # Shown again as it was posted, with the error next to its field; nothing is saved.
            return render_settings(request, shown_on(e.section), error=str(e), posted=form, problem=e.problem())
        except (ValueError, ValidationError, KeyError, GeocodingError) as e:
            to = shown_on(None)
            problem = form_refill.Problem(_message(e), section=to.section)
            return render_settings(request, to, error=_message(e), posted=form, problem=problem)
        # The next weeks re-plan now; the rest of the season after the page is back (`service.replan_rest`). If they
        # can't, nothing is saved.
        section = str(form.get("section") or "")
        try:
            n = save_and_replan(store, current, settings, today(), runner.now(), later=background.add_task)
        except NotApplied:
            to = page or settings_view.PAGE_OF_SECTION.get(section, settings_view.PAGES["hours"])
            problem = form_refill.Problem(NOT_APPLIED, section=to.section)
            return render_settings(request, to, error=NOT_APPLIED, posted=form, problem=problem)
        # Back to the page whose Save was pressed, its Saved message beside that Save.
        back = page or settings_view.PAGE_OF_SECTION.get(section)
        path = back.path if back else "/settings"
        # A button inside a row that opens (Adjust a single day, Use weekdays, Remove the commute) comes back with
        # that row open (settings-nav.js opens the row an anchor names).
        # Otherwise to the Saved note beside the Save, so it is on screen and the next Tab goes on from there.
        row = next((anchor for names, anchor in ROW_BUTTONS if any(form.get(n) for n in names)), "")
        row = row or ("#saved" if back and back.slug != "app" else "")
        if finished_season is not None:
            store.save_past_season(finished_season)
            return RedirectResponse(f"{path}?saved=true&season=new", status_code=303)
        return RedirectResponse(f"{path}?saved=true{'' if n else '&replanned=0'}{row}", status_code=303)

    @app.get("/api/split")
    def split_preview(request: Request) -> JSONResponse:
        """The split the Settings page would suggest for a distance and weaker sports, before saving."""
        current = store.settings()
        try:
            draft = settings_with_dates(current, request.query_params, today())
        except (ValueError, ValidationError) as e:
            return JSONResponse({"error": _message(e)}, status_code=422)
        draft = draft.model_copy(update={"weaker_sports": weaker_from_form(request.query_params)})
        race = race_type(draft)
        suggested = race.suggested_split(race.weaker(draft))
        return JSONResponse({group.value: list(percents) for group, percents in suggested.items()})

    @app.get("/api/phases")
    def phases_preview(request: Request) -> JSONResponse:
        """The phases the Settings page would give, before saving: start and race date, distance."""
        current = store.settings()
        try:
            draft = settings_with_dates(current, request.query_params, today())
            draft = keep_finished_weeks(current, draft, today(), store.schedules().keys())
            weeks = season(draft)
        except (ValueError, ValidationError) as e:
            return JSONResponse({"error": _message(e)}, status_code=422)
        return JSONResponse(
            {
                "weeks": len(weeks),
                "phases": [{"phase": p["phase"].value, "weeks": p["count"]} for p in phase_rows(weeks, today())],
            }
        )

    return app


# The buttons inside a Settings row that opens, and the row to come back to with it open.
ROW_BUTTONS = ((("rt_new_day", "rt_use_group"), "#days-differ"), (("cm_remove",), "#commute"))

# A settings save whose re-plan failed (`service.save_and_replan`): nothing was saved.
NOT_APPLIED = (
    "the plan couldn't be re-made with this change, so your settings and weeks stay as they were. "
    "Try again in a minute, or change something else first."
)

MAIN_TABS = (
    ("today", "Today", "/today", "today"),
    ("week", "Week", "/week", "week"),
    ("season", "Season", "/season", "season"),
    ("nutrition", "Nutrition", "/nutrition", "nutrition"),
    ("health", "Health", "/health", "heart"),
)


def main_tabs() -> list[tuple[str, str, str, str]]:
    """The main tabs (key, label, link, icon), as the design's bottom tabs and desktop top bar show them."""
    return list(MAIN_TABS)


def date_span(first: date, last: date) -> str:
    """Dec 21 – Mar 21, or May 17 – 30 within one month."""
    if (first.year, first.month) == (last.year, last.month):
        return f"{first:%b} {first.day} – {last.day}"
    return f"{first:%b} {first.day} – {last:%b} {last.day}"


def phase_rows(weeks: list[Week], today: date) -> list[dict]:
    """Each phase of the season, for the Season timeline and the Settings preview."""
    return [
        {
            "phase": phase,
            "count": count,
            "first": first,
            "last": last,
            "span": date_span(first, last),
            "current": first <= today <= last,
        }
        for phase, count, first, last in phase_lengths(weeks)
    ]


def tick(index: int, total: int) -> float:
    """The middle of week `index` along a `total`-week timeline, in %."""
    return round((index + 0.5) / total * 100, 1)


async def _run_quietly(runner: JobRunner, name: str) -> None:
    try:
        await runner.run(name)
    except AlreadyRunning:
        pass


SPORT_LABELS = {
    "swim": "Swim",
    "bike": "Bike",
    "run": "Run",
    "brick": "Brick",
    "strength": "Strength",
    "other": "Activity",
}


def sport_minutes(schedule) -> list[tuple[str, str, int]]:
    """Planned minutes per sport for the week's summary. A brick is its own entry."""
    totals = {"swim": 0, "bike": 0, "run": 0, "brick": 0, "strength": 0}
    for p in schedule.placements:
        totals[p.session.sport.value] += p.total_minutes
    # An other activity that counts as a sport (a club ride) is part of that sport's week.
    for f in schedule.fixed:
        if f.kind is FixedKind.ACTIVITY and f.sport in totals:
            totals[f.sport] += f.minutes
    return [(sport, SPORT_LABELS[sport], m) for sport, m in totals.items() if m]


def hours_minutes(minutes: int) -> str:
    """As in the design: 2 h 45, 3 h, 40 min."""
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} min"
    return f"{h} h {m:02d}" if m else f"{h} h"


def activity_name(activity) -> str:
    return activity.name or SPORT_LABELS.get(activity.sport, "Activity")


def duration(minutes: int) -> str:
    """90 → "90 min", 180 → "3 h", 135 → "2 h 15"."""
    if minutes < 120:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h" if not rest else f"{hours} h {rest:02d}"


def week_card(settings: Settings, p: Placement) -> dict:
    """What a Week card shows of a session besides its name: its length, where it happens (with its icon), and the
    carbohydrate an hour for a long endurance session (the Fuel pill)."""
    s = p.session
    place, icon = today_page.place(settings, p)
    fuel = None
    if s.endurance:
        f = nutrition.session_fuelling(p.minutes, None, settings)
        if f.card and f.carbs_per_hour_g:
            fuel = f"{f.carbs_per_hour_g[0]}–{f.carbs_per_hour_g[1]} g/h"
    return {
        "duration": duration(p.minutes),
        "place": "Trainer" if place == "Indoor trainer" else place,
        "icon": icon,
        "sport_icon": today_page.SPORT_ICONS[s.sport],
        "hard": s.endurance and s.intensity is Intensity.HARD,
        "moderate": s.intensity is Intensity.MODERATE,
        "fuel": fuel,
        "needs": away_need(p),
    }


def away_need(p: Placement) -> str:
    """What a session needs on a day away (an `AwayThing` value), or "" when nothing: body-weight strength."""
    sport = p.session.sport
    if sport is Sport.SWIM:
        return "pool"
    if sport is Sport.STRENGTH:
        return "" if p.session.swapped_from else "gym"
    if sport is Sport.RUN:
        return "treadmill" if p.indoor else "run_outdoors"
    return "indoor_bike" if p.indoor else "bike"


def overfull(schedule, week: Week) -> dict | None:
    """The banner of a week that can't fit everything: what was dropped and what got shorter. None when it fits."""
    lines = [("Dropped", f"{lower_first(s.name)}, {duration(s.minutes)}") for s in schedule.dropped]
    for p in schedule.placements:
        # A session made shorter by a change the week shows elsewhere (its mark, a row under Changes) isn't news.
        if p.shortened and p.minutes < p.session.minutes and not p.mark:
            share = round(100 * p.minutes / p.session.minutes)
            what = f"{lower_first(p.session.name)}, {duration(p.session.minutes)} to {duration(p.minutes)} ({share}%)"
            lines.append(("Shortened", what))
    if not lines:
        return None
    planned = f"{schedule.planned_minutes / 60:.1f}"
    return {"lines": lines, "text": f"What else is on this week leaves {planned} h of the {week.hours:g} h planned."}


def activity_skips(settings: Settings, edits: WeekEdits | None, schedule) -> list[dict]:
    """Other activities the week offers to skip this week (MAZ-433): one that left no day for a long session
    (``blocks``, in the overfull banner) and a hard or leg-loading one the day before the race (``eve``, under
    Trade-offs). Each with its index among the week's activities, for the remove route."""
    current = occurrences_for(settings, edits)

    def index(f: FixedEvent) -> int | None:
        return next(
            (
                i
                for i, o in enumerate(current)
                if o.activity == f.activity and o.weekday == f.day and o.start == f.start
            ),
            None,
        )

    out: list[dict] = []
    seen: set[int] = set()
    blocking = [blocking_event(schedule, s.id) for s in schedule.dropped]
    for kind, events in (("blocks", blocking), ("eve", race_eve_events(settings, schedule))):
        for f in events:
            if f is None or (i := index(f)) is None or i in seen:
                continue
            seen.add(i)
            out.append({"kind": kind, "index": i, "label": f"Skip the {lower_first(f.label)} on {DAY_FULL[f.day]}"})
    return out


def lower_first(name: str) -> str:
    """ "Technique and drills" → "technique and drills"; "CSS swim" stays."""
    return name[0].lower() + name[1:] if name[:1].isupper() and not name[1:2].isupper() else name


def next_session(schedule, actuals, day: int, now: int | None = None) -> str | None:
    """Today's next session (as Today marks it): the first of the day's sessions with nothing synced for it yet
    that hasn't ended by ``now`` (the minute of the day, when the clock is on today)."""
    if not 0 <= day < 7:
        return None
    todays = sorted((p for p in schedule.placements if p.day == day), key=lambda p: minute_of(p.start))
    return next(
        (
            p.session.id
            for p in todays
            if actuals.session(p).status is None and (now is None or today_page.last_minute(p) > now)
        ),
        None,
    )


def week_dates(first: date, last: date, this_year: int | None = None, month: str = "%B") -> str:
    """The Week heading's dates: "February 22–28", "March 29 – April 4", with the year when it isn't `this_year`
    ("December 14–20, 2026"), and each end's year when the week crosses New Year ("December 28, 2026 – January 3,
    2027"). ``month`` is how months are written ("%b" for "Feb 22–28")."""
    a, b = first.strftime(month), last.strftime(month)
    if first.year != last.year:
        return f"{a} {first.day}, {first.year} – {b} {last.day}, {last.year}"
    year = f", {first.year}" if this_year is not None and first.year != this_year else ""
    if first.month == last.month:
        return f"{a} {first.day}–{last.day}{year}"
    return f"{a} {first.day} – {b} {last.day}{year}"


# The day editor's form, on desktop and in the phone's sheet.
EDITOR_FORMS = ("editor", "sheet-editor")


@dataclass(frozen=True)
class WeekRejected:
    """A Week page edit that was refused: the message, the field it is about (when known) and the forms on the page
    that show what was posted."""

    message: str
    field: str | None = None
    forms: tuple[str, ...] = ()

    @classmethod
    def of(cls, e: Exception, forms: tuple[str, ...] = ()) -> WeekRejected:
        if isinstance(e, KeyError):
            return cls(f"Fill in {e.args[0] if e.args else 'every field'}.", None, forms)
        return cls(_message(e), e.field if isinstance(e, FieldError) else None, forms)


@contextmanager
def field_named(name: str):
    """Errors inside are about the form field `name`."""
    try:
        yield
    except FieldError:
        raise
    except (ValueError, ValidationError) as e:
        raise FieldError(_message(e), name) from e


def same_days(edits: WeekEdits, day: int, form: dict, first_open: int) -> list[int]:
    """The other days picked under Same windows on (``same_{d}``): days of this week still to come, not away."""
    picked = sorted(d for d in range(7) if f"same_{d}" in form and d != day)
    if any(d < first_open for d in picked):
        raise ValueError("Days that are over can't change.")
    away = edits.away_days()
    if any(d in away for d in picked):
        raise ValueError("A day away has the trip's windows: change it with the trip.")
    return picked


def set_day_windows(settings: Settings, edits: WeekEdits, day: int, form: dict, also: list[int] = ()) -> None:
    """A day's windows for one week, from the Week page's editor.

    Each row ``w_{i}_name|start|end`` is a window unless ``w_{i}_removed``; ``w_{i}_block_start|end`` blocks part of
    it. Blocking a window's start or end changes its times; a block in the middle stays blocked time. The day's
    blocked time ``b_{j}`` stays unless ``b_{j}_remove``, or it now falls outside every window. ``new_*`` adds a
    window. The same windows as usual drop the change; the blocked time the day had is kept for Undo.

    ``also`` are other days of the week that get the same windows (Same windows on), replacing their own change this
    week: one change with the edited day, with one Undo (`WeekEdits.window_groups`).
    """
    where = DAY_FULL_NAMES[day]
    windows: list[Window] = []
    blocks: list[tuple[int, int]] = []
    old = [b for b in edits.blocked if b.weekday == day]
    for j, b in enumerate(old):
        if f"b_{j}_remove" not in form:
            blocks.append((minute_of(b.start), minute_of(b.end)))
    i = 0
    rows: list[tuple[Window, str]] = []  # each window and its row in the editor
    while f"w_{i}_start" in form:
        if f"w_{i}_removed" not in form:
            rows.append((_editor_window(form, f"w_{i}", where), f"w_{i}"))
            bs, be = str(form.get(f"w_{i}_block_start") or "").strip(), str(form.get(f"w_{i}_block_end") or "").strip()
            if bs and be:
                start = _editor_clock(form, f"w_{i}_block_start", where)
                end = _editor_clock(form, f"w_{i}_block_end", where)
                if end <= start:
                    raise FieldError(f"{where}: blocked time has to end after it starts.", f"w_{i}_block_end")
                blocks.append((start, end))
        i += 1
    if str(form.get("new_start") or "").strip() or str(form.get("new_end") or "").strip():
        rows.append((_editor_window(form, "new", where), "new"))
    _check_editor_windows(rows, where)
    kept_blocks: list[tuple[int, int]] = []
    for w, _ in rows:
        a, b = minute_of(w.start), minute_of(w.end)
        for bs, be in blocks:
            if bs <= a < be:
                a = max(a, be)
            elif bs < b <= be:
                b = min(b, bs)
        for bs, be in blocks:
            if a < bs and be < b:
                kept_blocks.append((bs, be))
        if b > a:
            windows.append(w.model_copy(update={"start": clock(a), "end": clock(b)}))
    windows = check_windows(windows, where)
    blocked = [BlockedTime(weekday=day, start=clock(a), end=clock(b)) for a, b in sorted(set(kept_blocks))]
    if day not in edits.replaced_blocked and day not in edits.windows:
        edits.replaced_blocked[day] = old
    edits.commute_kept = [d for d in edits.commute_kept if d != day]  # new windows, the rule decides again
    edits.blocked = [b for b in edits.blocked if b.weekday != day] + blocked
    if windows == settings.windows(day):  # the usual windows: any block in the middle stays as blocked time
        edits.windows.pop(day, None)
        edits.replaced_blocked.pop(day, None)
    else:
        edits.windows[day] = windows
    edits.ungroup({day, *also})
    for d in also:
        _same_windows(settings, edits, d, windows)
    changed = [d for d in sorted({day, *also}) if d in edits.windows]
    if len(changed) > 1:
        edits.window_groups.append(changed)


def _same_windows(settings: Settings, edits: WeekEdits, day: int, windows: list[Window]) -> None:
    """Another day of the week with these windows: its blocked time inside them stays, the rest goes (kept for Undo,
    as the day had it before its windows changed)."""
    old = [b for b in edits.blocked if b.weekday == day]
    if day not in edits.replaced_blocked and day not in edits.windows:
        edits.replaced_blocked[day] = old
    edits.commute_kept = [d for d in edits.commute_kept if d != day]
    inside = [b for b in old if any(w.start <= b.start and b.end <= w.end for w in windows)]
    edits.blocked = [b for b in edits.blocked if b.weekday != day] + inside
    if windows == settings.windows(day):
        edits.windows.pop(day, None)
        edits.replaced_blocked.pop(day, None)
    else:
        edits.windows[day] = list(windows)


def days_name(days: list[int], names: list[str] = DAY_FULL, *, ranges: bool = True) -> str:
    """ "Wednesday to Friday" for days in a row (three or more, unless not ``ranges``), else "Monday, Wednesday and
    Friday"."""
    if ranges and len(days) > 2 and days == list(range(days[0], days[-1] + 1)):
        return f"{names[days[0]]} to {names[days[-1]]}"
    words = [names[d] for d in days]
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def describe_same(settings: Settings, day: int, windows: list[Window], sep: str = ", ") -> str:
    """The windows a change gives, against ``day``'s usual ones: "no morning or evening, after shift 14:45–20:00"."""
    usual = settings.windows(day)
    now = {w.name: w for w in windows}
    gone = [w.name.lower() for w in usual if w.name not in now]
    parts = ["no " + (f"{', '.join(gone[:-1])} or {gone[-1]}" if len(gone) > 1 else gone[0])] if gone else []
    for w in usual:
        if w.name in now and (now[w.name].start, now[w.name].end) != (w.start, w.end):
            parts.append(f"{w.name.lower()} {now[w.name]}")
    names = {w.name for w in usual}
    parts += [f"{w.name.lower()} {w}" for w in windows if w.name not in names]
    return sep.join(parts) or "the usual windows"


def _editor_clock(form: dict, name: str, where: str) -> int:
    """The minute of the day in the editor's field `name`; a time that can't be read is an error about that field."""
    try:
        return minute_of(parse_clock(str(form.get(name) or "")))
    except ValueError as e:
        raise FieldError(f"{where}: {e}", name) from e


def _check_editor_windows(rows: list[tuple[Window, str]], where: str) -> None:
    """Two of the editor's windows that overlap or share a name: the error is about the one added (or the later)."""
    ordered = sorted(rows, key=lambda r: r[0].start)
    for (earlier, a), (later, b) in zip(ordered, ordered[1:], strict=False):
        if later.start < earlier.end:
            row = "new" if "new" in (a, b) else b
            raise FieldError(f"{where}: {earlier.name} and {later.name} overlap.", f"{row}_start")
    names: dict[str, str] = {}
    for w, row in rows:
        if w.name.lower() in names:
            raise FieldError(f"{where}: two windows are called {w.name}.", "new_name")
        names[w.name.lower()] = row


def _editor_window(form: dict, row: str, where: str) -> Window:
    start = clock(_editor_clock(form, f"{row}_start", where))
    end = clock(_editor_clock(form, f"{row}_end", where))
    if end <= start:
        raise FieldError(f"{where}: a window has to end after it starts.", f"{row}_end")
    name = str(form.get(f"{row}_name") or "").strip() or (
        "Morning" if start.hour < 11 else "Midday" if start.hour < 15 else "Evening"
    )
    return Window(name=name[:30], start=start, end=end)


def _undo_day_windows(edits: WeekEdits, day: int) -> None:
    """A day's usual windows back, with the blocked time it had before they changed."""
    edits.windows.pop(day, None)
    edits.commute_kept = [d for d in edits.commute_kept if d != day]
    if day in edits.replaced_blocked:
        edits.blocked = [b for b in edits.blocked if b.weekday != day] + edits.replaced_blocked.pop(day)


def _pre_trip_day(edits: WeekEdits, day: int) -> PreTripDay:
    """The day as it is now this week, to put back when a trip that takes it over ends."""
    windows = edits.windows.get(day)
    return PreTripDay(
        windows=list(windows) if windows is not None else None,
        blocked=[b for b in edits.blocked if b.weekday == day],
        replaced_blocked=edits.replaced_blocked.get(day),
        commute_kept=day in edits.commute_kept,
    )


def _restore_day(edits: WeekEdits, day: int) -> None:
    """The day as it was just before the trip (`WeekEdits.before_away`): its windows for the week, blocked time and
    kept commute. A trip saved before days were kept gives the usual day back."""
    before = edits.before_away.pop(day, None)
    if before is None:
        _undo_day_windows(edits, day)
        return
    edits.blocked = [b for b in edits.blocked if b.weekday != day] + before.blocked
    if before.windows is None:
        edits.windows.pop(day, None)
    else:
        edits.windows[day] = before.windows
    if before.replaced_blocked is None:
        edits.replaced_blocked.pop(day, None)
    else:
        edits.replaced_blocked[day] = before.replaced_blocked
    edits.commute_kept = sorted({d for d in edits.commute_kept if d != day} | ({day} if before.commute_kept else set()))


def remove_away(edits: WeekEdits, day: int) -> Away | None:
    """No longer away on the days of the away that holds ``day``: each comes back as it was just before the trip,
    with a change to its windows made for this week. The away removed, or None."""
    away = edits.away_on(day)
    if away is None:
        return None
    edits.away = [a for a in edits.away if a is not away]
    for d in away.days:
        _restore_day(edits, d)
    if away.dropped and edits.activities is not None:
        # The other activities the trip took off come back (unless the athlete put them back already).
        back = [o for o in away.dropped if not any(o.same_time(c) for c in edits.activities)]
        edits.activities = [*edits.activities, *back]
    if not edits.away:
        edits.unswapped = []
    return away


def set_away(
    settings: Settings, edits: WeekEdits, day: int, form: dict, first_open: int, schedule: Schedule | None = None
) -> None:
    """Days away from home this week, from the day editor's Away section.

    ``away`` on: the days ``from`` to ``to`` (a range that holds ``day``), what's there (``there_<thing>``) and the
    editor's windows (as `set_day_windows` reads them), which every away day gets; blocked time is kept per day,
    except the editor's own day's. Off: the away holding ``day`` ends. Either way, an away that overlaps the new
    days ends first, and its days go back to their usual windows.

    The trip keeps where each session of ``schedule`` (the week as stored) was before it, for Undo; a trip that
    replaces one keeps the earlier trip's record, from before either.
    """
    if not first_open <= day <= 6:
        raise ValueError("no such day")
    replaced = [remove_away(edits, day)]
    if not form.get("away"):
        return
    start, end = int(str(form.get("from", day))), int(str(form.get("to", day)))
    if not first_open <= start <= day <= end <= 6:
        raise ValueError("the days away hold the day and are not over yet")
    for d in range(start, end + 1):
        replaced.append(remove_away(edits, d))
    there = [t for t in AwayThing if form.get(f"there_{t.value}")]
    earlier = next((a.placed_before for a in replaced if a is not None and a.placed_before), None)
    if earlier is None and schedule is not None:
        earlier = [Keep.of(p) for p in schedule.placements]
    zone = str(form.get("timezone") or "").strip() or None
    if zone is not None and zone not in available_timezones():
        raise FieldError("Pick a time zone from the list, or Same as home.", "timezone")
    away = Away(days=list(range(start, end + 1)), there=there, placed_before=earlier or [], timezone=zone)
    # Other activities happen at home: those on the days away are off this week unless the athlete keeps them.
    current = occurrences_for(settings, edits)
    away.dropped = [o for o in current if o.weekday in away.days and not form.get(keep_name(o))]
    if away.dropped:
        edits.activities = [o for o in current if not any(o.same_time(d) for d in away.dropped)]
    own = {k: v for k, v in form.items() if not k.startswith("b_")}
    for d in away.days:
        edits.before_away[d] = _pre_trip_day(edits, d)
        set_day_windows(settings, edits, d, form if d == day else own)
    edits.away.append(away)
    edits.away.sort(key=lambda a: a.days[0])


def keep_name(o: Occurrence) -> str:
    """The Away section's field that keeps an other activity on the trip: "keep_climbing_1_1830"."""
    return f"keep_{o.activity}_{o.weekday}_{o.start.strftime('%H%M')}"


def away_editor(
    settings: Settings, edits: WeekEdits, day: int, first_open: int, asked: bool, week_start: date | None = None
) -> dict | None:
    """The day editor's Away section: shown on a day away, or when the day's menu asked for it (Away from home…).
    Its other activities are the week's from ``first_open`` on, each kept on the trip or not (a new trip keeps
    none); only those on the days chosen show."""
    away = edits.away_on(day)
    if away is None and not asked:
        return None
    days = away.days if away is not None else [day]
    dropped = away.dropped if away is not None else []
    current = occurrences_for(settings, edits)
    activities = []
    for o in sorted([*current, *dropped], key=lambda o: (o.weekday, o.start)):
        a = settings.activity(o.activity)
        if a is None or o.weekday < first_open:
            continue
        kept = away is not None and o.weekday in away.days and not any(o.same_time(d) for d in dropped)
        activities.append(
            {
                "name": a.name,
                "when": f"{DAY_NAMES[o.weekday]} {format_clock(o.start)}",
                "day": o.weekday,
                "field": keep_name(o),
                "kept": kept,
                "shown": days[0] <= o.weekday <= days[-1],
            }
        )
    return {
        "activities": activities,
        "from": days[0],
        "to": days[-1],
        "starts": list(range(first_open, day + 1)),
        "ends": list(range(day, 7)),
        "there": set(away.there) if away is not None else set(),
        "things": list(AWAY_LABELS.items()),
        "group": away_days_name(days, short=True),
        "days_name": away_days_name(days),
        "timezone": away.timezone if away is not None and away.timezone else "",
        "zones": trip_zones(settings.zone(), monday_noon(week_start, days[0])),
    }


def monday_noon(week_start: date | None, day: int) -> datetime | None:
    return datetime.combine(week_start + timedelta(days=day), time(12)) if week_start is not None else None


def zone_words(name: str, at: datetime | None) -> str:
    """A time zone for the trip editor and the Week page: "New York (UTC−5)", from its IANA name and its offset at
    ``at`` (noon on the trip's first day, naive: read in each zone)."""
    city = name.rsplit("/", 1)[-1].replace("_", " ")
    zone = ZoneInfo(name)
    offset = (at or datetime.now()).replace(tzinfo=zone).utcoffset() or timedelta(0)
    return f"{city} ({_utc_words(offset)})"


def _utc_words(offset: timedelta) -> str:
    minutes = int(offset.total_seconds() // 60)
    if not minutes:
        return "UTC"
    sign = "+" if minutes > 0 else "−"
    h, m = divmod(abs(minutes), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def _apart_words(minutes: int) -> str:
    """ "1 h ahead of home", "5 h 30 behind home", "home's time"."""
    if not minutes:
        return "home's time"
    h, m = divmod(abs(minutes), 60)
    size = f"{h} h" + (f" {m:02d}" if m else "") if h else f"{m} min"
    return f"{size} {'ahead of' if minutes > 0 else 'behind'} home"


def trip_zones(home: tzinfo, at: datetime | None) -> list[tuple[str, str]]:
    """The trip editor's time zones, (value, words), by city: "New York (UTC−5), 1 h ahead of home". Home's clock
    first, as ""."""
    when = at or datetime.now()
    home_offset = when.replace(tzinfo=home).utcoffset() or timedelta(0)
    out = []
    for name in sorted(available_timezones(), key=lambda n: n.rsplit("/", 1)[-1]):
        if "/" not in name or name.startswith(("Etc/", "SystemV/", "US/", "Canada/", "Brazil/", "Chile/", "Mexico/")):
            continue
        offset = when.replace(tzinfo=ZoneInfo(name)).utcoffset() or timedelta(0)
        apart = int((offset - home_offset).total_seconds() // 60)
        out.append((name, f"{zone_words(name, when)}, {_apart_words(apart)}"))
    return [("", "Same as home"), *out]


AWAY_ICONS = {
    "run_outdoors": "outdoor",
    "treadmill": "indoor",
    "gym": "indoor",
    "pool": "pool",
    "indoor_bike": "indoor",
    "bike": "bike",
}


def away_days_name(days: list[int], *, short: bool = False) -> str:
    """ "Wednesday to Friday", "Wednesday", or with ``short`` "Wed to Fri"."""
    names = DAY_NAMES if short else DAY_FULL_NAMES
    first, last = names[days[0]], names[days[-1]]
    return first if first == last else f"{first} to {last}"


def away_there(away: Away) -> str:
    """ "Running outdoors, treadmill", or "Nothing" when nothing is there."""
    words = [AWAY_LABELS[t] for t in away.there]
    if not words:
        return "Nothing to train with"
    return ", ".join(words[:1] + [w.lower() for w in words[1:]])


def _windows_text(windows: list[Window]) -> str:
    return ", ".join(f"{w.name} {w}" for w in windows) or "no windows"


def away_line(edits: WeekEdits, windows: list[list[Window]], day: int) -> str:
    """The phone day's line on a day away: "Away: running outdoors, treadmill. Hotel is 6:00–7:00 this week.", with
    the trip's clock when it has one ("Hotel is 6:00–7:00 New York time this week.")."""
    away = edits.away_on(day)
    if away is None:
        return ""
    there = away_there(away)
    there = there[:1].lower() + there[1:]
    ws = windows[day]
    if not ws:
        return f"Away: {there}. No window this week."
    clock = f" {zone_city(away.timezone)} time" if away.timezone else ""
    times = ", ".join(f"{w.name} is {w}{clock}" for w in ws)
    return f"Away: {there}. {times} this week."


def zone_city(name: str) -> str:
    """ "New York" for "America/New_York"."""
    return name.rsplit("/", 1)[-1].replace("_", " ")


def trip_clocks(settings: Settings, edits: WeekEdits, week_start: date) -> str:
    """The Week page's line for days away in another time zone: "Wed to Fri in New York time (UTC−5)", "" without
    one."""
    parts = []
    home = settings.zone()
    for a in edits.away:
        if a.timezone and set(a.days) & edits.elsewhere(home, week_start):
            noon = monday_noon(week_start, a.days[0])
            words = zone_words(a.timezone, noon)
            city, utc = words.split(" (", 1)
            parts.append(f"{away_days_name(a.days, short=True)} in {city} time ({utc}")
    return "; ".join(parts)


def _away_undo_words(edits: WeekEdits, away: Away) -> str:
    """What Undo of a trip brings back: the usual days, or the days as they were before it when the athlete had
    changed a day's windows for this week ("with the windows you changed for Thursday")."""
    changed = [DAY_FULL_NAMES[d] for d in away.days if (b := edits.before_away.get(d)) and b.windows is not None]
    if not changed:
        return "Undo brings back your usual days and what they changed."
    names = changed[0] if len(changed) == 1 else f"{', '.join(changed[:-1])} and {changed[-1]}"
    return f"Undo brings back the days as they were before, with the windows you changed for {names}."


def usual_window_names(settings: Settings) -> set[str]:
    """The names of the usual windows of any day: a row of the Week grid that isn't one is this week's only."""
    return {w.name for d in range(7) for w in settings.windows(d)}


def window_editor(
    settings: Settings,
    edits: WeekEdits,
    windows: list[list[Window]],
    day: int,
    first_open: int = 0,
    schedule: Schedule | None = None,
) -> dict:
    """What the day's window editor shows: the day's windows this week, the usual ones it removed (to restore), and
    the blocked time in each."""
    current = windows[day]
    usual = settings.windows(day)
    rows = [{"window": w, "removed": False} for w in current]
    rows += [{"window": w, "removed": True} for w in usual if w.name not in {c.name for c in current}]
    rows.sort(key=lambda r: r["window"].start)
    blocked = [b for b in edits.blocked if b.weekday == day]
    for r in rows:
        w = r["window"]
        r["usual"] = next((u for u in usual if u.name == w.name), None)
        r["blocked"] = [(j, b) for j, b in enumerate(blocked) if w.start <= b.start < w.end]
    inside = {j for r in rows for j, _ in r["blocked"]}
    group = edits.window_group(day)
    away = edits.away_days()
    same = [
        {
            "day": d,
            "short": DAY_NAMES[d],
            "full": DAY_FULL_NAMES[d],
            "fixed": d == day,
            "off": "over" if d < first_open else "away" if d in away and d != day else "",
            "picked": d in group,
        }
        for d in range(7)
    ]
    return {
        "day": day,
        "name": DAY_FULL_NAMES[day],
        "rows": rows,
        "outside": [(j, b) for j, b in enumerate(blocked) if j not in inside],
        # Same windows on: each day of the week, the edited day fixed, those over or away off.
        "same": same,
        "also": [d for d in group if d != day],
        "describe": describe_same(settings, day, current) if day in edits.windows else "",
        # The sessions in a window on each day still to come: the note names those the windows being saved leave
        # without a place ("Thursday's threshold swim … need new times").
        "sessions": [
            {
                "day": p.day,
                "window": p.window,
                "from": minute_of(p.start),
                "to": minute_of(p.start) + p.minutes,
                "name": short_name(p.session.name),
            }
            for p in (schedule.placements if schedule else [])
            if p.day >= first_open and p.minutes and p.day not in away
        ],
    }


def short_name(name: str) -> str:
    """A session as a note names it: "Strength: full body" is "strength", "Sweet-spot intervals" "sweet-spot
    intervals", "Threshold swim (CSS)" "threshold swim"."""
    name = name.split(":")[0].split(" (")[0]
    return name[:1].lower() + name[1:]


def window_changes(settings: Settings, monday: date, edits: WeekEdits, schedule) -> list[dict]:
    """Changes the app made: one row per day whose windows changed this week, with what it moved or shortened."""
    rows = []
    away_days = edits.away_days()
    for away in edits.away:
        ws = edits.windows.get(away.days[0], settings.windows(away.days[0]))
        why = f"{away_there(away)} there; {_windows_text(ws)}. {_away_undo_words(edits, away)}"
        what = f"You're away {away_days_name(away.days)}"
        rows.append({"icon": "away", "what": what, "why": why, "day": away.days[0], "away": True})
        for p in schedule.placements:
            if p.mark == "Swapped" and p.day in away.days:
                strength = p.session.sport is Sport.STRENGTH
                was = "gym strength" if strength else p.session.swapped_from.split(",")[0]
                now = "body-weight strength" if strength else f"an {lower_first(p.session.name)}"
                what = f"{DAY_FULL_NAMES[p.day]}: {was} became {now}, {p.minutes} min"
                need = "gym" if strength else "bike"
                why = f"No {need} where you are."
                rows.append({"icon": "refresh", "what": what, "why": why, "swap": p.session.id})
            elif p.mark in ("Moved", "Shorter") and _moved_by(p, away.days) and p.day not in away.days:
                words = _moved_words(p, away.days)
                why = _away_move_why(settings, edits, away, p)
                rows.append({"icon": "move", "what": words[:1].upper() + words[1:], "why": why})
    off_commute = edits.windows_off_commute(settings)
    shown: set[int] = set()
    for day, windows in sorted(edits.windows.items()):
        if day in away_days:
            continue
        if day not in shown:
            # One row for the days changed together (Same windows on), with one Undo.
            group = edits.window_group(day)
            shown |= set(group)
            name = days_name(group)
            moved = []
            for p in schedule.placements:
                if p.mark in (None, "Switched"):
                    continue
                if not any(p.day == d or (p.mark_from or "").startswith(f"was {DAY_NAMES[d]} ") for d in group):
                    continue
                what = p.session.name[:1].lower() + p.session.name[1:]
                if p.mark == "Shorter":
                    moved.append(f"{what} shortened to {p.minutes} min")
                else:
                    on = "" if group == [p.day] else DAY_NAMES[p.day] + " "
                    moved.append(f"{what} moved to {on}{format_clock(p.start)}")
            what = f"{name}: {', '.join(moved)}" if moved else f"{name}'s windows changed"
            how = describe_windows(settings, day, windows) if len(group) == 1 else describe_same(settings, day, windows)
            why = f"You changed {name}'s windows for this week: {how}."
            rows.append({"icon": "edit", "what": what, "why": why, "day": day})
        name = DAY_FULL_NAMES[day]
        if day in off_commute:
            why = f"None of your usual {name} windows is left, so you're not commuting. Undo keeps the commute."
            rows.append({"icon": "commute", "what": f"{name}: no commute", "why": why, "keep_commute": day})
    return rows


def no_window_days(settings: Settings, edits: WeekEdits, away: Away) -> list[int]:
    """The trip's days left with no window: no time to train on them, whatever is there."""
    return [d for d in away.days if not edits.windows.get(d, settings.windows(d))]


def _away_move_why(settings: Settings, edits: WeekEdits, away: Away, p: Placement) -> str:
    """Why a trip moved a session home: no time on the day it was on (the trip left it no window), or nothing
    there for it."""
    empty = no_window_days(settings, edits, away)
    was = next((d for d in away.days if (p.mark_from or "").startswith(f"was {DAY_NAMES[d]} ")), None)
    if empty and (was in empty or (was is None and empty == away.days)):
        if empty == away.days:
            return f"No time to train {away_days_name(away.days)}: the trip has no windows."
        return f"No time to train {DAY_FULL_NAMES[was]}: the trip has no window that day."
    return f"No {AWAY_NEEDS.get(p.session.sport, 'bike')} where you are."


def _moved_by(p: Placement, days: list[int]) -> bool:
    return p.mark is not None and (
        p.day in days or any((p.mark_from or "").startswith(f"was {DAY_NAMES[d]} ") for d in days)
    )


def _moved_words(p: Placement, days: list[int]) -> str:
    what = p.session.name[:1].lower() + p.session.name[1:]
    if p.mark == "Shorter":
        return f"{what} shortened to {p.minutes} min"
    return f"{what} moved to {DAY_NAMES[p.day]} {format_clock(p.start)}"


def _busy(event: FixedEvent, window) -> str:
    """Blocked time inside a window, by its name: "Busy until 19:00", "Away from 9:45", "Busy 12:00–13:00", or the
    name alone when it covers the whole window."""
    start, end = minute_of(event.start), minute_of(event.start) + event.minutes
    name = "Busy" if event.label == "Blocked" else event.label
    if _covers(event, window):
        return name
    if start <= minute_of(window.start):
        return f"{name} until {format_clock(event.end)}"
    if end >= minute_of(window.end):
        return f"{name} from {format_clock(event.start)}"
    return f"{name} {format_clock(event.start)}–{format_clock(event.end)}"


def _covers(event: FixedEvent, window) -> bool:
    start = minute_of(event.start)
    return start <= minute_of(window.start) and start + event.minutes >= minute_of(window.end)


def week_grid(
    windows: list[list],
    schedule,
    unplanned: list,
    today_offset: timedelta,
    legs: list[dict] | None = None,
    away: set[int] = frozenset(),
    usual: set[str] | None = None,
) -> tuple[list[dict], list]:
    """The Week grid: one row per window name (in time order), a cell per day with the window's own times and what
    is in it, in time order. A day without that window says so. Unplanned activities go in the window they started
    in, else in the row whose window holds their time on other days, else the nearest window; those on a day without
    windows are listed under the grid. ``legs`` are the commute's rows
    (`commute_view.commute_rows`), placed among the windows at their times. A day ``away`` from home reads "Away" in
    the rows it has no window in; a row that is no ``usual`` window (one added for some days of this week) is empty
    on the other days."""
    names: list[str] = []
    first: dict[str, int] = {}
    for day in windows:
        for w in day:
            first[w.name] = min(first.get(w.name, 24 * 60), minute_of(w.start))
    # A session wholly on the commute has no part in a window: the commute rows show it.
    in_windows = [p for p in schedule.placements if p.minutes]
    for p in in_windows:
        first.setdefault(p.window, minute_of(p.start))
    names = sorted(first, key=lambda n: first[n])
    cells: dict[tuple[str, int], list] = {(n, d): [] for n in names for d in range(7)}
    left = []

    def window_for(day: int, t) -> str | None:
        w = window_at(windows[day], t)
        return w.name if w is not None else None

    def row_for(day: int, t) -> str | None:
        """An activity's row: the window it is in that day, else the row whose window holds its time on another
        day (a run at 8:00 on a day without a morning goes in the Morning row; an evening game kept on a day away
        with only a hotel morning goes in the Evening row), else the row of the nearest window any day (a game at
        23:30 goes in the last row, not a morning one that day)."""
        if not windows[day]:
            return None
        m = minute_of(t)
        inside = [w for w in windows[day] if minute_of(w.start) <= m < minute_of(w.end)]
        if inside:
            return inside[0].name
        elsewhere = [w.name for ws in windows for w in ws if minute_of(w.start) <= m < minute_of(w.end)]
        if elsewhere:
            return elsewhere[0]
        nearest = window_at([w for ws in windows for w in ws], t)
        return nearest.name if nearest is not None else None

    for p in in_windows:
        cells[(p.window, p.day)].append(p)
    for f in schedule.fixed:
        # Blocked time belongs to the window it blocks; an other activity to the row its time is in.
        name = window_for(f.day, f.start) if f.kind is FixedKind.BLOCKED else row_for(f.day, f.start)
        if name is not None:
            cells[(name, f.day)].append(f)

    for u in unplanned:
        name = row_for(u.day, u.start)
        if name is None:
            left.append(u)
        else:
            cells[(name, u.day)].append(u)
    past = today_offset.days
    rows = []
    for name in names:
        row = {"name": name, "cells": [], "this_week": usual is not None and name not in usual}
        for d in range(7):
            window = next((w for w in windows[d] if w.name == name), None)
            items = sorted(cells[(name, d)], key=lambda i: minute_of(i.start))
            cell = {"window": window, "items": [], "past": d < past}
            # A window holding part of a session on the commute is tinted in its sport, like its legs.
            parted = next((i for i in items if isinstance(i, Placement) and i.legs), None)
            if parted is not None:
                cell["linked"] = parted.session.sport.value
            for i in items:
                if isinstance(i, FixedEvent) and i.kind is FixedKind.BLOCKED:
                    cell["items"].append(
                        {
                            "kind": "blocked",
                            "text": _busy(i, window) if window else i.label,
                            "times": f"{format_clock(i.start)}–{format_clock(i.end)}",
                            "label": "Busy" if i.label == "Blocked" else i.label,
                            "whole": window is not None and _covers(i, window),
                            "at": minute_of(i.start),
                            "to": minute_of(i.start) + i.minutes,
                        }
                    )
                else:
                    cell["items"].append({"kind": "item", "item": i})
            if window is None and not items:
                if d in away:
                    cell["none"] = "Away"
                    cell["away"] = True
                elif usual is not None and name not in usual:
                    cell["blank"] = True
                else:
                    cell["none"] = f"No {name.lower()} window on {DAY_FULL_NAMES[d]}s"
            row["cells"].append(cell)
        rows.append(row)
    if legs:
        # Among the windows of the commute's days, where the legs happen.
        days = legs[0]["days"]
        at = {
            r["name"]: min(
                (minute_of(w.start) for d in days for w in windows[d] if w.name == r["name"]), default=first[r["name"]]
            )
            for r in rows
        }
        rows = sorted([*rows, *legs], key=lambda r: r["at"] if "leg" in r else at[r["name"]])
    return rows, left


DAY_FULL_NAMES = DAY_FULL


def _sentence(text: str) -> str:
    """ "The pool is open 6:00–8:30.": a reason as a sentence."""
    text = text.strip()
    if not text:
        return ""
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


def clock_span(first: int, last: int) -> str:
    """ "8:00–9:15", or "8:00" for one start: the starts of a run of quarter hours, in minutes after midnight."""
    a, b = format_clock(time(first // 60, first % 60)), format_clock(time(last // 60, last % 60))
    return a if first == last else f"{a}–{b}"


def time_runs(choices: list) -> list[list]:
    """A window's quarter hours (`draft.times`) for the drag guide, as runs of starts that read the same:
    ``[first start, last start, ok, why not or what it means]``, in minutes after midnight."""
    runs: list[list] = []
    for c in choices:
        st, text = minute_of(c.start), c.note if c.ok else c.reason
        if runs and runs[-1][2] == c.ok and runs[-1][3] == text and runs[-1][1] == st - 15:
            runs[-1][1] = st
        else:
            runs.append([st, st, c.ok, text])
    return runs


# The cookie that keeps a phone's choice of List or Calendar.
WEEK_VIEW = "week_view"

# What the Week page says after a form that came too late (`to_week`): from a page left open in another tab or
# window, or on a week that is over.
WEEK_NOTICES = {
    "over": "This week is over, so nothing changed: finished weeks stay as they were.",
    "applied": (
        "This draft was already applied, in another tab or window. The week below has its moves; "
        "to take them back, use Undo on the draft under Changes the app made."
    ),
    "discarded": "That draft is gone: it was discarded in another tab or window, so the week is as it was.",
    "gone": "That draft is gone: it was applied or discarded in another tab or window.",
    "undone": "That was already undone, in another tab or window.",
    "decided": "That was already decided, or the week changed since: the week below is up to date.",
    "reset": "Nothing of yours is left to reset this week: it is already the app's own plan.",
    "rearranged": "Nothing is kept in place this week any more: the planner already arranges all of it.",
}


def move_panel(
    settings: Settings, week: Week, thing, targets: list, chosen: str | None, first_open: int, schedule=None
) -> dict:
    """Move…: the days the thing can go to, why the others can't, and the times in the chosen day's windows."""
    days = []
    notes = []
    passed = [DAY_FULL_NAMES[d] for d in range(min(first_open, 7))]
    if passed:
        notes.append({"icon": "info", "text": f"{_join(passed)} {'has' if len(passed) == 1 else 'have'} passed."})
    for d in range(first_open, 7):
        mine = [t for t in targets if t.day == d]
        if not mine:
            continue
        ok = any(t.ok for t in mine)
        swap = next((t.swap for t in mine if t.ok and t.swap), None)
        days.append({"day": d, "ok": ok, "now": d == thing.day, "swap": swap.short if swap else None})
        if not ok:
            reasons = list(dict.fromkeys(t.long_reason for t in mine if t.long_reason))
            notes.append({"icon": "blocked", "day": DAY_FULL_NAMES[d], "text": _join(reasons) + "."})
        elif swap is not None:
            notes.append({"icon": "refresh", "day": DAY_FULL_NAMES[d], "text": swap.text + "."})
        elif cost := next((t.cost for t in mine if t.ok and t.cost), None):
            # What going there costs: a session the re-plan moves for a rule across days.
            notes.append({"icon": "info", "day": DAY_FULL_NAMES[d], "text": "; ".join(cost) + "."})
    open_days = [x["day"] for x in days if x["ok"]]
    day = int(chosen) if chosen and chosen.isdigit() and int(chosen) in open_days else None
    if day is None:
        day = thing.day if thing.day in open_days else (open_days[0] if open_days else None)
    windows = []
    for t in targets:
        if t.day != day:
            continue
        span = f"{format_clock(t.window.start)}–{format_clock(t.window.end)}"
        if not t.ok:
            text = t.long_reason or t.reason or ""
            windows.append({"name": t.window.name, "span": span, "ok": False, "reason": _sentence(text)})
            continue
        more = [x for x in (t.swap.text if t.swap else "", "; ".join(t.cost)) if x]
        times = [
            {
                "label": format_clock(c.start),
                "value": f"{t.window.name}@{format_clock(c.start)}",
                "ok": c.ok,
                "now": thing.day == t.day and thing.start == c.start,
                "why": c.reason,
                "title": f"{c.times}: {c.note}"
                if c.ok and c.note
                else c.times
                if c.ok
                else f"Not at {format_clock(c.start)}: {c.reason}",
            }
            for c in t.times
        ]
        notes = [
            {
                "icon": "info" if ok else "blocked",
                "span": clock_span(first, last),
                "text": _sentence(text),
            }
            for first, last, ok, text in time_runs(t.times)
            if text
        ]
        windows.append(
            {
                "name": t.window.name,
                "span": span,
                "ok": any(c["ok"] for c in times),
                "reason": "" if times else _sentence(f"the {t.window} window has no room for {thing.minutes} minutes"),
                "more": ". ".join(_sentence(m) for m in more),
                "times": times,
                "notes": notes,
            }
        )
    choices = [c for w in windows for c in w.get("times", []) if c["ok"]]
    # Where it is now, if that is still to come; otherwise the first time open.
    first = next((c for c in choices if c["now"]), choices[0] if choices else None)
    if first is not None:
        first["checked"] = True
    where = ""
    if thing.placement is not None:
        p = thing.placement
        place = (
            "Outdoors"
            if not p.indoor
            else (
                "Pool" if p.session.sport is Sport.SWIM else "Gym" if p.session.sport is Sport.STRENGTH else "Indoors"
            )
        )
        where = f" · {place}"
    return {
        "key": thing.key,
        "name": thing.name,
        "from": f"{DAY_FULL_NAMES[thing.day]} {format_clock(thing.start)} · {duration(thing.minutes)}{where}",
        "days": days,
        "day": day,
        "day_name": DAY_FULL_NAMES[day] if day is not None else None,
        "notes": notes,
        "windows": windows,
        "can_move": bool(choices),
        # The phone's sheet: its sport, the time step only once a day was picked.
        "sport": thing.placement.session.sport.value if thing.placement is not None else "other",
        "icon": week_card(settings, thing.placement)["sport_icon"] if thing.placement is not None else "other",
        "hard": week_card(settings, thing.placement)["hard"] if thing.placement is not None else False,
        "to_line": f"To {today_page.day_label(week.start + timedelta(days=day))}" if day is not None else "",
        "picked": chosen is not None and day is not None and str(day) == chosen,
        "now_line": f"Now {DAY_FULL_NAMES[thing.day]} {format_clock(thing.start)} · {duration(thing.minutes)}"
        + (f" · {week_card(settings, thing.placement)['place']}" if thing.placement is not None else ""),
        "phone_days": week_phone.move_days(schedule, thing, targets, first_open) if schedule is not None else [],
        "passed": week_phone.passed_line(first_open),
    }


def new_season_text(settings: Settings) -> str:
    """What a save that started a new season did: "Saved. A new season starts Monday, June 14: 2 recovery weeks after
    Lakeshore 70.3, then 17 weeks counted back from Monsoon Olympic. The finished season stays on the Season page."
    """
    weeks = season(settings)
    after = sum(1 for w in weeks if w.after_race)
    text = f"Saved. A new season starts {settings.plan_start:%A, %B %-d}"
    if after and settings.post_race is not None:
        name = settings.post_race.race_name or "your race"
        text += f": {after} recovery {'week' if after == 1 else 'weeks'} after {name}, then"
    else:
        text += ":"
    rest = len(weeks) - after
    text += f" {rest} {'week' if rest == 1 else 'weeks'} counted back from {settings.race_name or 'your race'}."
    return text + " The finished season stays on the Season page."


def starting_hint(store: Store, settings: Settings, today: date) -> str:
    """Settings' line under Starting fitness: which figure the plan uses, the athlete's own or the measured one (with
    the week it applies from, if the plan had already started), the measured figure or why there is none
    (`service.unmeasured_reason`), and what to do."""
    volume, override = settings.starting_volume, settings.starting_hours_override
    if volume is None:
        measured = unmeasured_reason(store, settings, today)
    else:
        measured = f"Measured from your synced training: {volume.hours:g} h a week"
        measured += f", {volume.other_hours:g} h of it other cardio at a reduced weight." if volume.other_hours else "."
    if override is not None and own_starting_hours(settings) is None:
        # Set once weeks are finished: they, not the figure, are where the plan goes on from (`plan.season`).
        return (
            f"Your own figure, {override:g} h a week, only counts before the plan's first week is over: your finished "
            f"weeks set where it goes from here. {measured}"
        )
    if override is not None:
        return (
            f"The plan starts from your own figure, {override:g} h a week. {measured} "
            "Leave it empty to use the measured one."
        )
    if volume is not None and volume.before > monday_of(settings.plan_start):
        measured += f" The weeks from {volume.before:%b %-d} on start from it."
    return (
        f"{measured} Fitter than that? Set your own figure and the plan starts from it; "
        "leave it empty to use the measured one."
    )


def starting_note(settings: Settings, weeks: list) -> str | None:
    """The Season page's line on where the plan starts: "The plan starts from your recent training: 6.5 h a week over
    the last 6 weeks. Running builds by up to 10% a week and the whole week by up to 15%, reaching 12 h in week 7."
    None without synced history or the athlete's own figure."""
    volume, override = settings.starting_volume, settings.starting_hours_override
    if volume is None and override is None:
        return None
    finished = {f.start for f in settings.finished_weeks}
    open_from = volume.before if volume is not None else None
    first = next((w for w in weeks if w.start not in finished and (open_from is None or w.start >= open_from)), None)
    if first is None:
        return None
    ignored = override is not None and own_starting_hours(settings) is None
    if ignored:
        # Set once weeks were finished: the plan goes on from them (or from a figure measured after it started).
        override = None
        note = (
            f"Your own starting figure in Settings ({settings.starting_hours_override:g} h a week) only counts before "
            "the plan's first week is over: your finished weeks set where it goes from here."
        )
        if volume is None:
            start = starting_hours(settings, started_weeks(settings))
        else:
            note += f" Your synced training measured {volume.hours:g} h a week."
            start = volume.hours
    elif override is not None:
        note = f"The plan starts from the {override:g} h a week you set in Settings"
        note += f"; your synced training measured {volume.hours:g} h." if volume is not None else "."
        start = override
    else:
        assert volume is not None
        note = (
            f"The plan starts from your recent training: {volume.hours:g} h a week over the last {volume.weeks} weeks"
        )
        note += f", {volume.other_hours:g} h of it other cardio at a reduced weight." if volume.other_hours else "."
        start = volume.hours
    lo = settings.min_hours
    if first.phase is Phase.PREP and first.hours < min(round(start * 2) / 2, lo):
        # Prep eases in below the figure: say so, so no week seems to ignore it.
        note += f" Prep eases in at {first.hours:g} h in week {first.number}"
        note += f" and builds to {lo:g} h." if start >= lo else "."
    run = measured_running(settings)
    ramped = [w for w in weeks if w.run_hours is not None]
    if start >= lo and run is not None and ramped:
        # Running ramps from the athlete's own running even when the week starts in the hours range.
        note += f" Running builds from your {hours_minutes(round(run * 60))} a week by up to"
        note += f" {round(RUN_RAMP_PER_WEEK * 100)}% a week"
        loading = [w for w in weeks if not (w.recovery or w.race_week or w.phase is Phase.TAPER)]
        caught = next((w for w in loading if w.index > ramped[-1].index), None)
        note += f", reaching its share of the week in week {caught.number}." if caught else "."
    if start < lo:
        note += " Running builds"
        if run is not None:
            note += f" from your {hours_minutes(round(run * 60))} a week"
        note += f" by up to {round(RUN_RAMP_PER_WEEK * 100)}% a week"
        note += f" and the whole week by up to {round(RAMP_PER_WEEK * 100)}%"
        # The ramp runs from the plan's first week through its finished weeks, unless the figure was measured after
        # the plan started: then it runs from the week it was measured for.
        fresh = override is None and volume is not None and volume.before > monday_of(settings.plan_start)
        since = next((w.index for w in weeks if w.start >= volume.before), 0) if fresh and volume else 0
        reach = next((w for w in weeks if w.index >= since and w.hours >= lo), None)
        if reach is not None:
            note += f", reaching {lo:g} h in week {reach.number}."
        else:
            top = max((w for w in weeks if w.index >= since), key=lambda w: w.hours)
            note += (
                f". At that rate the plan reaches {top.hours:g} h in week {top.number}: too few weeks before the"
                f" taper to reach {lo:g} h."
            )
    return note


def activity_rows(settings: Settings, edits: WeekEdits) -> list[dict]:
    """The week's other activities and blocked time, as the week page lists them."""
    usual = usual_occurrences(settings)
    current = occurrences_for(settings, edits)
    rows: list[dict] = []
    for index, o in enumerate(current):
        a = settings.activity(o.activity)
        assert a is not None
        added = not any(o.same_time(u) for u in usual)
        meta = [f"{DAY_NAMES[o.weekday]} {format_clock(o.start)}", duration(o.minutes or a.minutes)]
        meta.append(a.intensity.value)
        if added:
            meta.append("added this week")
        rows.append({"kind": "activity", "name": a.name, "meta": " · ".join(meta), "index": index, "o": o})
    for u in usual:
        if not any(u.same_time(o) for o in current):
            a = settings.activity(u.activity)
            assert a is not None
            off = any(u.same_time(d) for trip in edits.away for d in trip.dropped)
            why = "off: you are away" if off else "removed this week"
            meta = f"{DAY_NAMES[u.weekday]} {format_clock(u.start)} · {why}"
            rows.append({"kind": "removed", "name": a.name, "meta": meta, "o": u})
    rows.sort(key=lambda r: (r["o"].weekday, r["o"].start))
    away_days = edits.away_days()
    for away in edits.away:
        ws = edits.windows.get(away.days[0], settings.windows(away.days[0]))
        rows.append(
            {
                "kind": "away",
                "name": f"Away {away_days_name(away.days)}",
                "meta": f"{away_there(away)} · {_windows_text(ws)}",
                "day": away.days[0],
            }
        )
    shown: set[int] = set()
    for day, windows in sorted(edits.windows.items()):
        if day in away_days or day in shown:
            continue
        group = edits.window_group(day)
        shown |= set(group)
        if len(group) > 1:
            # Days changed together: one row, whose Change opens the editor on the first with the same days picked.
            name = f"{days_name(group, DAY_NAMES)} windows"
            meta = describe_same(settings, day, windows, " · ")
        else:
            name = f"{DAY_FULL_NAMES[day]}'s windows"
            meta = describe_windows(settings, day, windows)
        rows.append({"kind": "windows", "name": name, "meta": meta[:1].upper() + meta[1:], "day": day})
    for index, b in enumerate(edits.blocked):
        meta = f"{DAY_NAMES[b.weekday]} {format_clock(b.start)}–{format_clock(b.end)} · blocked time"
        rows.append({"kind": "blocked", "name": "Busy", "meta": meta, "index": index})
    return rows


def moved_indoors(settings: Settings, schedule, placement: Placement) -> bool:
    """Indoors when it could have been outdoors: any indoor run, or an indoor ride in riding months."""
    if not placement.indoor or placement.session.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return False
    if placement.session.sport is Sport.RUN:
        return True
    return settings.ride_outdoors((schedule.week_start + timedelta(days=placement.day)).month)


# "When the plan adapts" (`adaptation.py`): each threshold and its label.
ADAPT_LABELS = {
    "yellow_days": "Yellow readiness days in a row that make today's hard session easy",
    "form_floor": "Form under which next week's hours are cut",
    "fatigue_cut_percent": "How much they are cut (%)",
    "ramp_per_week": "Fitness rise in 7 days that holds next week's hours",
    "low_balance_kcal": "Kcal under expenditure that counts as a low day",
    "low_days": "Low days of the last 7 that hold next week's hours and raise carbohydrate",
    "fast_loss_percent": "Weight loss a week that warns (%)",
    "fast_loss_weeks": "Weeks of that loss in a row",
}


def adaptation_from_form(current: Settings, form) -> AdaptationThresholds:
    """The "When the plan adapts" section. A form without it keeps the current thresholds."""
    values = current.adaptation.model_dump()
    for key in ADAPT_LABELS:
        raw = (form.get(f"ad_{key}") or "").strip()
        if raw:
            values[key] = _number(form, f"ad_{key}")
    return AdaptationThresholds.model_validate(
        {k: int(v) if isinstance(getattr(current.adaptation, k), int) else v for k, v in values.items()}
    )


PENALTY_LABELS = {
    "key_after_game": "Key session the day after a hard other activity",
    "hard_back_to_back": "Hard days back to back",
    "strength_on_easy_day": "Strength on an easy day",
    "long_on_weekday": "Long session on a weekday",
    "third_session": "Third session in a day",
    "indoor": "Session moved indoors",
    "long_run_indoor": "Long run moved indoors",
    "moved": "Session moved from the last plan",
    "hard_with_long": "Hard session on the same day as a long one",
    "shortened": "Long session shortened to 80%",
    "commute_bonus": "Session on a commute (taken off: it frees a window)",
    "test_not_fresh": "Threshold test on tired legs (after leg strength, a long session or a hard activity)",
    "test_day_full": "Threshold test on a full day (two other sessions or activities)",
    "key_after_strength": "Key session after leg strength the same day",
    "outdoors_after_dark": "Outdoor session before sunrise or after sunset",
    "long_late": "Long session starting at noon or later",
    "long_after_strength": "Long session after upper-body strength the same day",
    "tired_legs": "Long session or bike or run test after leg strength or a leg-loading activity",
    "hard_on_activity_day": "Hard session (or the race rehearsal) on the day of a hard other activity",
}

WEATHER_LABELS = {
    "rain_probability": "Rain likely from (%)",
    "rain_mm_per_hour": "Or rain over (mm per hour)",
    "wind_kmh": "Wind over (km/h)",
    "snow_cm_per_hour": "Snowfall over (cm per hour)",
    "wind_chill_c": "Wind chill below (°C)",
    "heat_feels_c": "Heat: feels like over (°C)",
    "rain_penalty": "Penalty: rain",
    "storm_penalty": "Penalty: thunderstorm or strong wind",
    "snow_penalty": "Penalty: heavy snow or extreme cold",
    "freezing_rain_penalty": "Penalty: freezing rain",
    "heat_penalty": "Penalty: heat",
}

# Weather thresholds are stored in metric. In miles they show in mph and inches, in °F as °F.
IMPERIAL_WEATHER_LABELS = {
    "rain_mm_per_hour": "Or rain over (inches per hour)",
    "wind_kmh": "Wind over (mph)",
    "snow_cm_per_hour": "Snowfall over (inches per hour)",
}
FAHRENHEIT_WEATHER_LABELS = {"wind_chill_c": "Wind chill below (°F)", "heat_feels_c": "Heat: feels like over (°F)"}
KM_PER_MILE = 1.609344
MM_PER_INCH = 25.4


def weather_labels(settings: Settings) -> dict[str, str]:
    labels = dict(WEATHER_LABELS)
    if settings.distance_unit is DistanceUnit.MILES:
        labels.update(IMPERIAL_WEATHER_LABELS)
    if settings.temperature_unit is TemperatureUnit.FAHRENHEIT:
        labels.update(FAHRENHEIT_WEATHER_LABELS)
    return labels


def _weather_converters(settings: Settings, key: str) -> tuple[Callable[[float], float], Callable[[float], float]]:
    """(metric to display, display to metric) for one threshold in the athlete's units."""
    miles = settings.distance_unit is DistanceUnit.MILES
    if key == "wind_kmh" and miles:
        return (lambda v: v / KM_PER_MILE), (lambda v: v * KM_PER_MILE)
    if key == "rain_mm_per_hour" and miles:
        return (lambda v: v / MM_PER_INCH), (lambda v: v * MM_PER_INCH)
    if key == "snow_cm_per_hour" and miles:
        return (lambda v: v * 10 / MM_PER_INCH), (lambda v: v * MM_PER_INCH / 10)
    if key in ("wind_chill_c", "heat_feels_c") and settings.temperature_unit is TemperatureUnit.FAHRENHEIT:
        return (lambda v: v * 9 / 5 + 32), (lambda v: (v - 32) * 5 / 9)
    return (lambda v: v), (lambda v: v)


def weather_display(settings: Settings, key: str) -> str:
    """A threshold as the Settings form shows it, in the athlete's units."""
    value = getattr(settings.weather, key)
    to_display, _ = _weather_converters(settings, key)
    shown = to_display(value)
    if shown == value:
        return str(value)
    return f"{round(shown, 2):g}"


def weather_from_form(current: Settings, form) -> WeatherThresholds:
    """The Weather section, read in the units it was shown in. An unchanged field keeps its exact stored value."""
    values = {}
    for key in WEATHER_LABELS:
        name = f"wx_{key}"
        if name not in form or form[name].strip() == weather_display(current, key):
            values[key] = getattr(current.weather, key)
        else:
            _, to_metric = _weather_converters(current, key)
            values[key] = to_metric(_number(form, name))
    return WeatherThresholds(**values)


def timezone_choices(current: str) -> list[str]:
    """Every IANA zone name the server knows, with the current one included."""
    return sorted(available_timezones() | {current, "UTC"})


def location_from_form(current: Settings, form, geocode: Geocoder) -> dict:
    """The Location and units section. A new place name is looked up once, and sets the time zone unless the
    athlete also picked one. Missing fields keep their current values."""
    update: dict = {}
    timezone = (form.get("timezone") or current.timezone).strip()
    if "place" in form:
        place = form["place"].strip()
        if not place:
            update["location"] = None
        elif current.location is None or place != current.location.name:
            try:
                found = geocode(place)
            except GeocodingError as e:
                raise FieldError(_message(e), "place") from e
            update["location"] = Location(name=place, latitude=found.latitude, longitude=found.longitude)
            if timezone == current.timezone and found.timezone in available_timezones():
                timezone = found.timezone
            if current.outdoor_ride_months == outdoor_months_for(current.location):
                # Months the athlete never changed follow the new place's hemisphere.
                update["outdoor_ride_months"] = outdoor_months_for(update["location"])
    update["timezone"] = timezone
    if "easy_runs_after_dark_shown" in form:
        update["easy_runs_after_dark"] = "easy_runs_after_dark" in form
    for name, kind in (
        ("distance_unit", DistanceUnit),
        ("temperature_unit", TemperatureUnit),
        ("week_start", WeekStart),
    ):
        if form.get(name):
            update[name] = kind(form[name])
    if "body_weight" in form:
        weight = form["body_weight"].strip()
        # Typed in the unit the page showed (pounds with miles), stored in kilograms.
        shown = _number(form, "body_weight") if weight else None
        update["body_weight_kg"] = kg_of(current, shown, current.body_weight_kg)
    return update


STRENGTH_LABELS = {
    StrengthSplit.FULL_BODY: "Full body",
    StrengthSplit.UPPER_LOWER: "Upper / lower",
    StrengthSplit.PUSH_PULL_LEGS: "Push / pull / legs",
}


def weaker_from_form(form) -> list[str]:
    """The Weaker sports chips: any of swim, bike and run, or None."""
    if hasattr(form, "getlist"):
        chosen = form.getlist("weaker")
    else:  # a plain dict
        value = form.get("weaker", [])
        chosen = [value] if isinstance(value, str) else list(value)
    if "none" in chosen:
        return []
    return [sport.value for sport in TRIATHLON_SPORTS if sport.value in chosen]


def splits_from_form(current: Settings, draft: Settings, form) -> dict:
    """The Advanced split by phase, for `draft` (the new distance and weaker sports).

    A row left as the page showed it, or showing the new suggestion (the page updates it when
    the weaker sports change), follows the suggestion, or stays the athlete's own if it was. Any
    other row becomes the athlete's own. Reset to suggested clears them all.
    """
    if "split_reset" in form:
        return {f"split_{group.value}": None for group in SplitGroup}
    race = race_type(draft)
    if race.sports != TRIATHLON_SPORTS or f"split_{SplitGroup.BASE.value}_swim" not in form:
        return {}
    shown = race_type(current).sport_split(current)
    suggested = race.suggested_split(race.weaker(draft))
    update = {}
    for group in SplitGroup:
        names = [f"split_{group.value}_{sport.value}" for sport in TRIATHLON_SPORTS]
        values = []
        for name in names:
            try:
                values.append(int(form[name]))
            except (KeyError, ValueError) as e:
                raise FieldError("Write each sport's share as a whole percent.", name) from e
        values = tuple(values)
        if min(values) < 0 or sum(values) != 100:
            raise FieldError(f"The {SPLIT_LABELS[group]} split must add up to 100%.", names[0])
        if values == suggested[group] and values != shown[group]:
            update[f"split_{group.value}"] = None
        elif values != shown[group]:
            update[f"split_{group.value}"] = tuple(v / 100 for v in values)
    return update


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


def _message(e: Exception) -> str:
    """One line for the athlete, in the app's words: the field and what it takes (`form_refill.in_words`)."""
    return form_refill.in_words(e)


def _back_in_settings(request: Request, default: str) -> str:
    """The Settings page a form was posted from (its Referer, when it is one of this app's Settings pages)."""
    referer = request.headers.get("referer") or ""
    path = urlsplit(referer).path
    if path.startswith("/settings/") and urlsplit(referer).netloc == request.url.netloc:
        return path
    return default


def rule_values(s: Settings) -> dict[str, str]:
    """What each Rules row says while closed (Settings → Rules, export, setup)."""
    asks = sum(1 for key in ASK_RULES if getattr(s.ask, key))
    penalties = "As suggested" if s.penalties == Penalties() else "Your own"
    chill, heat = (f"{float(weather_display(s, key)):g}".replace("-", "−") for key in ("wind_chill_c", "heat_feels_c"))
    degrees = "°F" if s.temperature_unit is TemperatureUnit.FAHRENHEIT else "°C"
    return {
        "ask": f"Ask me for {asks} of {len(ASK_RULES)} · dropping a session always asks",
        "penalties": f"{penalties} · {len(PENALTY_LABELS)} rules",
        "weather": f"Rain from {s.weather.rain_probability}%, wind chill below {chill} {degrees}, "
        f"feels like over {heat} {degrees}",
    }


def _short(e: Exception) -> str:
    from urllib.parse import quote

    return quote(_message(e)[:200])


def settings_with_dates(current: Settings, form, today: date) -> Settings:
    """`current` with the form's distance, race date and training start (empty: the next Monday). A form without a
    field keeps its current value."""
    kind = form.get("race_type") or current.race_type
    custom_legs = dict(current.custom_legs_km)
    if kind == CUSTOM:
        # Typed in the unit the page showed (miles or km), stored in km.
        custom_legs = {
            leg: leg_stored(current, leg, _number(form, f"custom_{leg}_km", leg_shown(current, leg), "a distance"))
            for leg in ("swim", "bike", "run")
        }
        for leg, km in custom_legs.items():
            if km <= 0:
                raise FieldError(
                    f"The {leg} distance must be more than 0 {current.distance_unit_word()}.", f"custom_{leg}_km"
                )
    draft = current.model_copy(
        update={
            "race_type": kind,
            "custom_legs_km": custom_legs,
            "race_date": _date(form, "race_date") or current.race_date,
            "plan_start": (_date(form, "plan_start") or next_monday(today))
            if "plan_start" in form
            else current.plan_start,
        }
    )
    draft = Settings.model_validate(draft.model_dump())
    if draft.race_date <= draft.plan_start:
        raise FieldError("The race must be after the training start.", "race_date")
    return draft


SWEAT_WEIGHTS = ("sweat_before", "sweat_after")


def in_kg(current: Settings, form) -> dict:
    """The body fat and sweat test fields for `nutrition.settings_from_form`, the sweat test's weights in kg (typed in
    pounds with miles)."""
    names = ("body_fat", "sweat_before", "sweat_after", "sweat_drunk", "sweat_minutes")
    out = {n: str(form.get(n) or "") for n in names if n in form}
    test = current.sweat_test
    for n, kept in zip(SWEAT_WEIGHTS, (test.before_kg, test.after_kg) if test else (None, None), strict=True):
        if current.miles and out.get(n, "").strip():
            try:
                out[n] = f"{kg_of(current, float(out[n].replace(',', '.')), kept):g}"
            except ValueError:
                pass  # refused there, with its field
    return out


def kg_of(current: Settings, shown: float | None, kept: float | None) -> float | None:
    """A weight typed in the athlete's unit, in kg: ``kept`` (the stored one) when it was left as the page showed it,
    so pounds don't drift on every save."""
    if shown is None:
        return None
    if kept is not None and shown == current.weight_shown(kept):
        return kept
    return current.weight_stored(shown)


def leg_shown(settings: Settings, leg: str) -> float:
    """A custom leg's distance in the athlete's unit, as the race form shows it (3 decimals in miles)."""
    km = settings.custom_legs_km[leg]
    return round(km / KM_PER_MILE, 3) if settings.miles else km


def leg_stored(settings: Settings, leg: str, shown: float) -> float:
    """A custom leg typed in the athlete's unit, in km; the stored distance when it was left as shown."""
    if not settings.miles:
        return shown
    return settings.custom_legs_km[leg] if shown == leg_shown(settings, leg) else round(shown * KM_PER_MILE, 3)


def _date(form, name: str) -> date | None:
    text = str(form.get(name) or "").strip()
    try:
        return date.fromisoformat(text) if text else None
    except ValueError as e:
        raise FieldError(f"{text} is not a date.", name) from e


def _number(form, name: str, default: float | None = None, what: str = "a number", setting: str | None = None) -> float:
    """The field `name` as a number; empty gives `default`, or is refused without one. With `setting`
    ("Settings.body_weight_kg"), the refusal names it and its range."""
    text = str(form.get(name) or "").strip()
    if not text and default is not None:
        return default
    try:
        return float(text.replace(",", "."))
    except ValueError as e:
        if setting:
            raise FieldError(form_refill.not_a_number(setting), name) from e
        raise FieldError(f"{text} is not {what}." if text else f"Give {what} here.", name) from e


def _whole(form, name: str, default: int | None = None, setting: str | None = None) -> int:
    """The field `name` as a whole number; empty gives `default`, or is refused without one. With `setting`, the
    refusal names it and its range."""
    text = str(form.get(name) or "").strip()
    if not text and default is not None:
        return default
    try:
        return int(text)
    except ValueError as e:
        if setting:
            raise FieldError(form_refill.not_a_number(setting, whole=True), name) from e
        raise FieldError(f"{text} is not a whole number." if text else "Give a whole number here.", name) from e


class Rejected(ValueError):
    """A Settings save that was refused: the message, the section of the page it concerns and, when known, the
    field (Settings shows the message next to it)."""

    def __init__(self, message: str, section: str | None, field: str | None) -> None:
        super().__init__(message)
        self.section = section
        self.field = field

    def problem(self) -> form_refill.Problem:
        return form_refill.Problem(str(self), self.field, self.section)


class _ReadForm:
    """The posted form, noting the fields read in each section of the page, to tell which one an error is about."""

    def __init__(self, form) -> None:
        self.form = form
        self.read: list[str] = []

    def _note(self, name: str) -> None:
        if name in self.form:
            self.read.append(name)

    def get(self, name: str, default=None):
        self._note(name)
        return self.form.get(name, default)

    def __getitem__(self, name: str):
        self._note(name)
        return self.form[name]

    def getlist(self, name: str) -> list:
        self._note(name)
        return _values(self.form, name)

    def __contains__(self, name: object) -> bool:
        return name in self.form

    def __iter__(self):
        return iter(self.form)

    def __len__(self) -> int:
        return len(self.form)

    def keys(self):
        return self.form.keys()

    def items(self):
        return self.form.items()

    @contextmanager
    def section(self, section: str | None, field: str | None = None, loc: Callable[[tuple], str] | None = None):
        """Errors inside become `Rejected` in `section`: about `field`, the field the error names (`FieldError`, or
        through `loc` a Pydantic error's location), or the field read here whose value the message quotes."""
        self.read = []
        try:
            yield
        except Rejected:
            raise
        except (ValueError, ValidationError, KeyError, GeocodingError) as e:
            raise Rejected(_message(e), section, field or self._field_of(e, loc)) from e

    def _field_of(self, e: Exception, loc: Callable[[tuple], str] | None) -> str | None:
        if isinstance(e, FieldError):
            return e.field
        if isinstance(e, ValidationError) and loc and e.errors() and e.errors()[0]["loc"]:
            return loc(e.errors()[0]["loc"])
        if isinstance(e, KeyError) and e.args:
            return str(e.args[0])
        return form_refill.quoted_field(_message(e), _Values(self.form), list(reversed(self.read)))


class _Values:
    """A form, plain or posted, as `form_refill` reads it."""

    def __init__(self, form) -> None:
        self.form = form

    def __contains__(self, name: object) -> bool:
        return name in self.form

    def getlist(self, name: str) -> list:
        return _values(self.form, name)


def _values(form, name: str) -> list:
    if hasattr(form, "getlist"):
        return form.getlist(name)
    value = form.get(name, [])
    return [value] if isinstance(value, str) else list(value)


# The Settings sections with a Save, by id, and the name each Save button carries ("Save Race").
SAVE_SECTIONS = {
    "race": "Race",
    "training": "Hours and sports",
    "thresholds": "Thresholds and zones",
    "strength": "Strength",
    "routine": "Weekly routine",
    "facilities": "Facilities and equipment",
    "location": "Location and units",
    "rules": "Rules",
}

# The section of the Settings page and the form field of each setting, for an error about a whole setting.
SETTING_SECTIONS = {
    "race": ("race_name", "race_type", "race_date", "custom_legs_km", "goal_seconds"),
    "training": ("plan_start", "min_hours", "max_hours", "starting_hours_override", "weaker_sports", "run_limit"),
    "thresholds": ("ftp_w", "threshold_hr", "run_threshold_s_per_km", "swim_css_s_per_100m"),
    "strength": ("strength_sessions", "strength_split", "strength_fixed"),
    "routine": ("routine", "commute", "max_sessions_per_day", "changeover_minutes"),
    "facilities": (
        "facilities",
        "home_trainer",
        "home_treadmill",
        "gym_bikes",
        "gym_treadmills",
        "home_hours",
        "outdoor_ride_months",
        "travel_minutes",
        "same_building",
    ),
    "other": ("activities",),
    "location": (
        "location",
        "timezone",
        "easy_runs_after_dark",
        "distance_unit",
        "temperature_unit",
        "week_start",
        "body_weight_kg",
    ),
    "rules": ("penalties", "weather", "adaptation", "ask", "show_planner_details"),
}
SETTING_FIELDS = {
    "goal_seconds": "goal_time",
    "ftp_w": "ftp",
    "run_threshold_s_per_km": "run_pace",
    "swim_css_s_per_100m": "css",
    "location": "place",
    "body_weight_kg": "body_weight",
    "body_fat_percent": "body_fat",
    "outdoor_ride_months": "outdoor_from",
}


def settings_from_form(
    current: Settings,
    form,
    geocode: Geocoder = open_meteo_geocode,
    today: date | None = None,
    sections: set[str] | None = None,
) -> Settings:
    """The settings as submitted. A form that can't be saved raises `Rejected`, naming the section of the page
    and, when it can tell, the field. With `sections` (a page's, `settings_view.Page.section`), only those sections
    are read and the rest stay as they are."""
    today = today or date.today()
    form = _ReadForm(form)

    def read(section: str) -> bool:
        return sections is None or section in sections

    race: dict = {}
    kind, custom_legs = current.race_type, current.custom_legs_km
    if read("race") or read("training"):
        with form.section("race" if read("race") else "training"):
            dated = settings_with_dates(current, form, today)
            kind, custom_legs = dated.race_type, dated.custom_legs_km
            race = {"race_type": kind, "custom_legs_km": custom_legs, "race_date": dated.race_date}
            if read("training"):
                race["plan_start"] = dated.plan_start
            if read("race"):
                race["race_name"] = str(form.get("race_name") or "").strip() or current.race_name
    if read("race"):
        with form.section("race", field="goal_time"):
            race["goal_seconds"] = parse_goal(form.get("goal_time", ""))

    training: dict = {}
    if read("training") or kind != current.race_type:
        with form.section("training"):
            if read("training"):
                min_hours = _number(form, "min_hours", setting="Settings.min_hours")
                max_hours = _number(form, "max_hours", setting="Settings.max_hours")
            else:
                min_hours, max_hours = current.min_hours, current.max_hours
            if kind != current.race_type:
                # Hours the athlete left at the old distance's suggestion follow the new distance.
                old = race_type(current).hours
                if (min_hours, max_hours) == old:
                    draft = current.model_copy(update={"race_type": kind, "custom_legs_km": custom_legs})
                    min_hours, max_hours = race_type(Settings.model_validate(draft.model_dump())).hours
            training = {"min_hours": min_hours, "max_hours": max_hours}
            if read("training"):
                training.update(
                    {
                        "starting_hours_override": starting_override_from_form(current, form),
                        "weaker_sports": weaker_from_form(form) if "weaker_shown" in form else current.weaker_sports,
                        "run_limit": run_limit_from_form(current, form, today),
                    }
                )

    thresholds: dict = {}
    if read("thresholds"):
        with form.section("thresholds"):
            thresholds = thresholds_from_form(current, form, today)

    strength: dict = {}
    if read("strength"):
        with form.section("strength"):
            strength = {
                "strength_sessions": _whole(
                    form, "strength_sessions", current.strength_sessions, "Settings.strength_sessions"
                ),
                "strength_split": StrengthSplit(form.get("strength_split") or current.strength_split),
                "strength_fixed": "strength_fixed" in form
                if "strength_fixed_shown" in form
                else current.strength_fixed,
            }

    routine: dict = {}
    if read("routine"):
        with form.section("routine"):
            routine = {
                "routine": routine_from_form(current.routine, form) or current.routine,
                "commute": commute_from_form(current, form),
                "max_sessions_per_day": _whole(
                    form, "max_sessions_per_day", current.max_sessions_per_day, "Settings.max_sessions_per_day"
                ),
                "changeover_minutes": _whole(
                    form, "changeover_minutes", current.changeover_minutes, "Settings.changeover_minutes"
                ),
            }

    facilities: dict = {}
    if read("facilities"):
        with form.section("facilities"):
            facilities = {
                "outdoor_ride_months": (_whole(form, "outdoor_from"), _whole(form, "outdoor_to")),
                **equipment_from_form(current, form),
                "facilities": facilities_from_form(current, form),
                "home_hours": home_hours_from_form(current, form),
                **travel_from_form(current, form),
            }

    activities: dict = {}
    if read("other"):
        with form.section("other", loc=lambda loc: _activity_field(form, loc)):
            activities = {"activities": activities_from_form(current, form)}

    location: dict = {}
    if read("location"):
        with form.section("location"):
            location = {
                **location_from_form(current, form, geocode),
                **nutrition.settings_from_form(in_kg(current, form)),
            }
        if facilities and facilities["outdoor_ride_months"] != current.outdoor_ride_months:
            location.pop("outdoor_ride_months", None)  # changed by hand in this save: the athlete's months stay

    rules: dict = {}
    if read("rules"):
        if "rules_reset" in form:  # Rules' Reset to defaults: the penalties, weather limits and adaptation thresholds
            rules = {
                "penalties": Penalties(),
                "weather": WeatherThresholds(),
                "adaptation": AdaptationThresholds(),
                "ask": AskRules(),
            }
        else:
            with form.section("rules", loc=lambda loc: f"pen_{loc[0]}"):
                penalties = Penalties(
                    **{
                        # A form without the field keeps it; an emptied one is refused.
                        k: _whole(form, f"pen_{k}", None if f"pen_{k}" in form else getattr(current.penalties, k))
                        for k in PENALTY_LABELS
                    }
                )
            with form.section("rules", loc=lambda loc: f"wx_{loc[0]}"):
                weather = weather_from_form(current, form)
            with form.section("rules", loc=lambda loc: f"ad_{loc[0]}"):
                adapt = adaptation_from_form(current, form)
            rules = {"penalties": penalties, "weather": weather, "adaptation": adapt}
            if "ask_shown" in form:
                # Your call: each rule Ask me or Automatic (`settings.AskRules`).
                rules["ask"] = AskRules(**{r: form.get(f"ask_{r}") == "ask" for r in ASK_RULES})
        if "show_planner_details_shown" in form:
            rules["show_planner_details"] = "show_planner_details" in form

    settings = current.model_copy(
        update={
            **race,
            **training,
            **strength,
            **routine,
            **facilities,
            **activities,
            **rules,
            **location,
            **thresholds,
        }
    )
    # Re-validate the whole model, since model_copy does not.
    try:
        settings = Settings.model_validate(settings.model_dump())
    except ValidationError as e:
        loc = e.errors()[0]["loc"] if e.errors() else ()
        name = str(loc[0]) if loc else ""
        section = next((k for k, names in SETTING_SECTIONS.items() if name in names), None)
        if name in ("penalties", "weather", "adaptation") and len(loc) > 1:
            field = f"{dict(penalties='pen', weather='wx', adaptation='ad')[name]}_{loc[1]}"
        else:
            field = SETTING_FIELDS.get(name, name if name in form else None)
        raise Rejected(_message(e), section, field) from e
    with form.section("training"):
        settings = settings.model_copy(update=splits_from_form(current, settings, form))
    if settings.min_hours > settings.max_hours:
        raise Rejected("Minimum hours must not be above maximum hours.", "training", "min_hours")
    with form.section("training", field="plan_start"):
        check_length(settings)
    return settings


def _activity_field(form: _ReadForm, loc: tuple) -> str | None:
    """The field of the activity being read when its check failed (``act_0_name``, ``act_new_minutes``)."""
    prefix = next((m.group(1) for n in reversed(form.read) if (m := re.match(r"(act_(?:\d+|new))_", n))), None)
    return f"{prefix}_{loc[0]}" if prefix and loc[0] in ("name", "intensity", "minutes") else None


def starting_override_from_form(current: Settings, form) -> float | None:
    """The athlete's own starting figure: empty uses the measured one. A form without the field keeps it."""
    if "starting_hours_override" not in form:
        return current.starting_hours_override
    value = form["starting_hours_override"].strip()
    return _number(form, "starting_hours_override", setting="Settings.starting_hours_override") if value else None


THRESHOLD_FIELDS = ("ftp_w", "threshold_hr", "run_threshold_s_per_km", "swim_css_s_per_100m")
# The thresholds the race estimate reads, kept in `Settings.threshold_history`.
RECORDED_FIELDS = ("ftp_w", "run_threshold_s_per_km", "swim_css_s_per_100m")


def threshold_fields(settings: Settings) -> dict[str, str]:
    """The Thresholds section's values as shown: watts, beats per minute, and paces as m:ss."""
    run = settings.run_threshold_s_per_km
    return {
        "ftp": str(settings.ftp_w or ""),
        "threshold_hr": str(settings.threshold_hr or ""),
        "run_pace": format_pace(run_pace_shown(settings, run)) if run else "",
        "run_unit": run_pace_unit(settings),
        "css": format_pace(settings.swim_css_s_per_100m) if settings.swim_css_s_per_100m else "",
    }


def thresholds_from_form(current: Settings, form, today: date) -> dict:
    """The Thresholds section. A form without it keeps the current thresholds; a changed threshold dates them today.

    A pace left as it was shown keeps its exact stored value (the run pace may be shown in miles).
    """
    if "thresholds_shown" not in form:
        return {}
    shown = threshold_fields(current)

    def number(name: str) -> int | None:
        text = str(form.get(name) or "").strip()
        if not text:
            return None
        if not text.isdigit():
            raise FieldError("Write FTP and threshold heart rate as whole numbers.", name)
        return int(text)

    def pace(name: str) -> int | None:
        try:
            return parse_pace(str(form.get(name) or "").strip())
        except ValueError as e:
            raise FieldError(str(e), name) from e

    run_text = str(form.get("run_pace") or "").strip()
    if run_text == shown["run_pace"]:
        run = current.run_threshold_s_per_km
    else:
        run = pace("run_pace")
        run = run_pace_stored(current, run) if run else None
    css_text = str(form.get("css") or "").strip()
    values = {
        "ftp_w": number("ftp"),
        "threshold_hr": number("threshold_hr"),
        "run_threshold_s_per_km": run,
        "swim_css_s_per_100m": swim_test_css(form)
        or (current.swim_css_s_per_100m if css_text == shown["css"] else pace("css")),
    }
    if any(values[k] != getattr(current, k) for k in THRESHOLD_FIELDS):
        values["thresholds_updated"] = today
    return values | history_update(current, values, today)


def swim_test_css(form) -> int | None:
    """The CSS from the swim test's 400 m and 200 m times typed under Swim CSS, or None when neither is."""
    texts = {name: str(form.get(name) or "").strip() for name in ("swim_400", "swim_200")}
    if not any(texts.values()):
        return None
    times = {}
    for name, text in texts.items():
        if not text:
            raise FieldError("Type both swim test times, the 400 m and the 200 m.", name)
        try:
            times[name] = parse_pace(text)
        except ValueError:
            raise FieldError("Write the swim test times as m:ss, for example 7:05.", name) from None
    css = threshold_tests.css_from_times(times["swim_400"], times["swim_200"])
    if css is None:
        raise FieldError("The 400 m time should be slower than the 200 m time.", "swim_400")
    return css


def history_update(current: Settings, values: dict, today: date) -> dict:
    """The threshold history with today's swim, bike and run thresholds, when `values` changes any of them."""
    if all(values.get(k, getattr(current, k)) == getattr(current, k) for k in RECORDED_FIELDS):
        return {}
    record = current_record(current.model_copy(update={k: values[k] for k in RECORDED_FIELDS if k in values}), today)
    kept = [r for r in threshold_records(current) if r.day != today]
    return {"threshold_history": kept + ([record] if record is not None else [])}


def test_results_view(settings: Settings, results: threshold_tests.ThresholdResults | None) -> dict | None:
    """The test results Settings offers to use: the week and the results in words ("FTP 252 W and run threshold
    4:41 /km"); None when there are none, or none that differ from the thresholds."""
    values = results.new_for(settings) if results else {}
    words = []
    if (ftp := values.get("ftp_w")) is not None:
        words.append(f"FTP {ftp} W")
    if (run := values.get("run_threshold_s_per_km")) is not None:
        words.append(f"run threshold {format_pace(run_pace_shown(settings, run))} {run_pace_unit(settings)}")
    if (css := values.get("swim_css_s_per_100m")) is not None:
        words.append(f"CSS {format_pace(css)} /100 m")
    return {"week": results.week.number, "words": _join(words)} if results and words else None


def thresholds_test(settings: Settings, weeks: list[Week]) -> Week | None:
    """The test week the thresholds were last set in, if they were set in one."""
    updated = settings.thresholds_updated
    if updated is None:
        return None
    week = last_test_week(weeks, updated)
    return week if week is not None and updated < week.start + timedelta(days=7) else None


def thresholds_note(settings: Settings, weeks: list[Week]) -> str:
    """Where the thresholds came from: "From week 11's tests", or the day they were set outside a test week."""
    updated = settings.thresholds_updated
    if updated is None or not any(getattr(settings, k) for k in THRESHOLD_FIELDS):
        return ""
    week = thresholds_test(settings, weeks)
    return f"From week {week.number}'s tests" if week else f"Set {updated:%b} {updated.day}"


class _LegPace(Protocol):
    """A leg's pace as an estimate (`races.LegEstimate`) or a goal target (`races.LegTarget`) holds it."""

    swim_pace_s_per_100m: float | None
    watts: float | None
    speed_kmh: float | None
    run_pace_s_per_km: float | None


def _leg_pace(settings: Settings, leg: _LegPace) -> str:
    """A leg's pace as the Season page writes it: /100 m, watts and speed (or speed alone), or the run pace."""
    if leg.swim_pace_s_per_100m is not None:
        return f"{format_pace(leg.swim_pace_s_per_100m)} /100 m"
    if leg.speed_kmh is not None:
        miles = settings.distance_unit is DistanceUnit.MILES
        speed = f"{leg.speed_kmh / 1.609344:.1f} mph" if miles else f"{leg.speed_kmh:.1f} km/h"
        return f"{round(leg.watts / 5) * 5} W · {speed}" if leg.watts is not None else speed
    if leg.run_pace_s_per_km is not None:
        return f"{format_pace(run_pace_shown(settings, leg.run_pace_s_per_km))} {run_pace_unit(settings)}"
    return ""


def _against_goal(seconds: int, goal: int) -> tuple[str, str]:
    """The badge for a total against the goal: ("good", "16 min under goal")."""
    minutes = round((seconds - goal) / 60)
    if minutes == 0:
        return ("good", "On goal")
    if minutes < 0:
        return ("good", f"{-minutes} min under goal")
    return ("warn", f"{minutes} min over goal")


def race_estimate(settings: Settings, race: RaceType, weeks: list[Week], today: date) -> dict:
    """The Season page's race estimate: a row per leg, the total against the goal, and what it assumes."""
    result = estimate(race, settings)
    check = goal_check(race, settings, weeks, today)
    goals = {id(g.leg): g for g in check.legs} if check else {}
    rows = []
    for leg in result.legs:
        pace = _leg_pace(settings, leg) or ("Typical" if leg.leg.sport is not None else "")
        g = goals.get(id(leg.leg))
        rows.append(
            {
                "name": leg.leg.name,
                "sport": leg.leg.sport.value if leg.leg.sport else None,
                "distance": format_km(leg.leg.km, settings.miles) if leg.leg.sport else "",
                "pace": pace,
                "time": format_goal(leg.seconds),
                "goal": format_goal(g.goal_seconds) if g else "",
                "behind": bool(g and g.from_threshold and g.gap_seconds > 0),
            }
        )
    total = result.seconds
    badge = _against_goal(total, settings.goal_seconds) if settings.goal_seconds else None
    known = []
    if settings.swim_css_s_per_100m:
        known.append(f"swim CSS {format_pace(settings.swim_css_s_per_100m)} /100 m")
    if settings.ftp_w:
        known.append(f"bike FTP {settings.ftp_w} W")
    if settings.run_threshold_s_per_km:
        run = run_pace_shown(settings, settings.run_threshold_s_per_km)
        known.append(f"run threshold {format_pace(run)} {run_pace_unit(settings)}")
    effort = race.effort
    assumes = []
    if settings.swim_css_s_per_100m:
        assumes.append(f"the swim at CSS + {effort.swim_css_plus_s:g} s")
    if settings.ftp_w:
        assumes.append(f"the bike at {round(effort.bike_ftp * 100)}% of FTP on a flat course")
    if settings.run_threshold_s_per_km:
        assumes.append(f"the run at {round(effort.run_threshold * 100)}% of threshold pace")
    missing = [sport.value for sport in result.missing()]
    tested = thresholds_test(settings, weeks)
    goal = goal_view(settings, race, weeks, today, check)
    return {
        # Each leg's goal, the race-pace targets and the improvement the realism check allows show only when a leg
        # is behind its goal: on track, the race-pace targets are the paces in the table and the total's goal says
        # the rest, as the design draws it.
        "goal_detail": any(r["behind"] for r in rows) or bool(goal["out_of_reach"]),
        "rows": rows,
        "total": format_goal(total),
        "km": format_km(race.km, settings.miles),
        "goal": format_goal(settings.goal_seconds, short=True) if settings.goal_seconds else "",
        "badge": badge,
        "known": ", ".join(known),
        "source": f" after week {tested.number}'s tests" if tested else "",
        "assumes": _join(assumes),
        "missing": _join(missing),
        "missing_count": len(missing),
        **goal,
    }


def goal_view(settings: Settings, race: RaceType, weeks: list[Week], today: date, check: GoalCheck | None) -> dict:
    """What the race estimate says about the goal: the race-pace targets, the sport the split moves toward, the
    legs out of reach with a realistic goal, the assumptions behind that, and the estimate at each test week."""
    if check is None:
        return {"targets": "", "emphasis": "", "out_of_reach": [], "realistic": "", "improvement": "", "trend": []}
    targets = [
        f"{t.leg.name.lower()} {pace}" for t in leg_targets(race, settings, check) if (pace := _leg_pace(settings, t))
    ]
    sport = check.emphasis
    emphasis = ""
    if sport is not None and sport.value not in settings.weaker_sports and race.own_split(settings) is None:
        emphasis = f"The {sport.value} is furthest behind its goal, so it gets more of the week."
    out = [_out_of_reach(settings, race, g, check) for g in check.out_of_reach()]
    return {
        "targets": _join(targets),
        "emphasis": emphasis,
        "out_of_reach": out,
        "realistic": format_goal(check.realistic_seconds, short=True) if out else "",
        "improvement": _improvement_words(),
        "trend": goal_trend(settings, race, weeks, today),
    }


def _out_of_reach(settings: Settings, race: RaceType, g: LegGoal, check: GoalCheck) -> str:
    """Why one leg's goal is out of reach: the threshold it needs by race day against the one it can reach."""
    effort, km, reached = race.effort, g.leg.km, check.reached
    weeks = f"{check.weeks_left} {'week' if check.weeks_left == 1 else 'weeks'}"
    start = f"The {g.leg.name.lower()} goal of {format_goal(g.goal_seconds)} needs"
    if g.leg.sport is Sport.SWIM:
        need = g.goal_seconds / (km * 10) - effort.swim_css_plus_s
        now, best = settings.swim_css_s_per_100m or 0, reached.swim_css_s_per_100m or 0
        return (
            f"{start} a CSS of {format_pace(need)} /100 m by race day; "
            f"{format_pace(now)} can reasonably reach about {format_pace(best)} in the {weeks} left."
        )
    if g.leg.sport is Sport.BIKE:
        need = bike_watts(km * 1000 / g.goal_seconds, total_kg(settings)) / effort.bike_ftp
        return (
            f"{start} an FTP of about {round(need / 5) * 5} W by race day; "
            f"{settings.ftp_w} W can reasonably reach about {reached.ftp_w} W in the {weeks} left."
        )
    unit = run_pace_unit(settings)
    need = g.goal_seconds / km * effort.run_threshold
    now, best = settings.run_threshold_s_per_km or 0, reached.run_threshold_s_per_km or 0
    return (
        f"{start} a threshold of {format_pace(run_pace_shown(settings, need))} {unit} by race day; "
        f"{format_pace(run_pace_shown(settings, now))} can reasonably reach about "
        f"{format_pace(run_pace_shown(settings, best))} in the {weeks} left."
    )


def _improvement_words() -> str:
    """The improvement the realism check allows, in words, from `races.IMPROVEMENT`."""

    def per(sport: Sport, phase: Phase) -> str:
        return f"{IMPROVEMENT[sport][phase] * 100:g}%"

    base, build = Phase.BASE, Phase.BUILD
    return (
        f"Reachable assumes thresholds improve by up to {per(Sport.BIKE, base)} a week for FTP, "
        f"{per(Sport.RUN, base)} for run threshold and {per(Sport.SWIM, base)} for CSS in Prep and Base, "
        f"{per(Sport.BIKE, build)}, {per(Sport.RUN, build)} and {per(Sport.SWIM, build)} in Build, "
        "and hold in Peak and Taper."
    )


def goal_trend(settings: Settings, race: RaceType, weeks: list[Week], today: date) -> list[dict]:
    """The estimate against the goal at each test week that has started, from the thresholds as they were at the
    end of that week (`Settings.threshold_history`). Thresholds set before the first test week count as the start."""
    records = threshold_records(settings)
    if not settings.goal_seconds or not records:
        return []
    goal = settings.goal_seconds
    points: list[tuple[str, date]] = []
    tests = [w for w in weeks if w.test and w.start <= today]
    if tests and records[0].day < tests[0].start:
        points.append(("Start", tests[0].start - timedelta(days=1)))
    points += [(f"Week {w.number}", min(w.start + timedelta(days=6), today)) for w in tests]
    out = []
    for label, until in points:
        before = [r for r in records if r.day <= until]
        if not before:
            continue
        r = before[-1]
        values = {k: getattr(r, k) for k in RECORDED_FIELDS}
        seconds = estimate(race, settings.model_copy(update=values)).seconds
        tone, words = _against_goal(seconds, goal)
        out.append({"label": label, "time": format_goal(seconds), "tone": tone, "words": words})
    return out


def _join(parts: list[str]) -> str:
    """a; a and b; a, b, and c."""
    if len(parts) <= 2:
        return " and ".join(parts)
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


# The Running fields (Hours and sports, setup step 3): Normal or Limited, the longest run now and the run-walk.
RUN_LIMIT_FIELDS = {"longest_minutes": "run_longest", "run_minutes": "run_run", "walk_minutes": "run_walk"}


def run_limit_from_form(current: Settings, form, today: date) -> RunLimit | None:
    """Running limited after an injury, as submitted (``run_limited`` 1 or 0), or None. A form without the Running
    field keeps the current limit. The longest run grows from the day it was set (`RunLimit.since`): today when the
    limit is new or its longest run changed, else when it was set."""
    if "run_limited" not in form:
        return current.run_limit
    if str(form.get("run_limited")) != "1":
        return None
    was = current.run_limit
    values = {}
    for key, name in RUN_LIMIT_FIELDS.items():
        default = getattr(was, key) if was else RunLimit.model_fields[key].default
        values[key] = _whole(form, name, default, f"RunLimit.{key}")
    since = was.since if was and was.longest_minutes == values["longest_minutes"] else today
    try:
        return RunLimit(**values, since=since)
    except ValidationError as e:
        loc = e.errors()[0]["loc"] if e.errors() else ()
        raise FieldError(_message(e), RUN_LIMIT_FIELDS.get(str(loc[0]) if loc else "", "run_longest")) from e


def equipment_from_form(current: Settings, form) -> dict:
    """The "At home" switches and what the gym has ("At the gym"). A form without them keeps the current equipment."""
    out = {"home_trainer": current.home_trainer, "home_treadmill": current.home_treadmill}
    if "equipment" in form:
        out = {"home_trainer": "home_trainer" in form, "home_treadmill": "home_treadmill" in form}
    if "gym_kit" in form:
        return {**out, "gym_bikes": "gym_bikes" in form, "gym_treadmills": "gym_treadmills" in form}
    return {**out, "gym_bikes": current.gym_bikes, "gym_treadmills": current.gym_treadmills}


def activities_from_form(current: Settings, form) -> list[OtherActivity]:
    """The Other activities section: each activity with its usual times, then a new one if named."""

    def times(prefix: str) -> list[ActivityTime]:
        result = []
        j = 0
        while f"{prefix}_time_{j}_weekday" in form:
            if f"{prefix}_time_{j}_remove" not in form:
                start = _clock(form, f"{prefix}_time_{j}_start")
                result.append(ActivityTime(weekday=int(form[f"{prefix}_time_{j}_weekday"]), start=start))
            j += 1
        if form.get(f"{prefix}_newtime_weekday"):
            start = _clock(form, f"{prefix}_newtime_start")
            result.append(ActivityTime(weekday=int(form[f"{prefix}_newtime_weekday"]), start=start))
        return result

    activities = []
    i = 0
    while f"act_{i}_id" in form:
        prefix = f"act_{i}"
        if f"{prefix}_delete" not in form:
            activities.append(
                OtherActivity(
                    id=form[f"{prefix}_id"],
                    name=form[f"{prefix}_name"],
                    intensity=ActivityIntensity(form[f"{prefix}_intensity"]),
                    legs=f"{prefix}_legs" in form,
                    sport=_sport(current, form, prefix),
                    minutes=_whole(form, f"{prefix}_minutes", setting="OtherActivity.minutes"),
                    times=times(prefix),
                )
            )
        i += 1
    if (form.get("act_new_name") or "").strip():
        activities.append(
            OtherActivity(
                name=form["act_new_name"],
                intensity=ActivityIntensity(form.get("act_new_intensity") or "moderate"),
                legs="act_new_legs" in form,
                sport=form.get("act_new_sport") or None,
                minutes=_whole(form, "act_new_minutes", 60, "OtherActivity.minutes"),
                times=times("act_new"),
            )
        )
    return activities


def _sport(current: Settings, form, prefix: str) -> str | None:
    """What an activity counts as: the form's choice, or what it counted as before when the form has no such field."""
    if f"{prefix}_sport" in form:
        return form.get(f"{prefix}_sport") or None
    before = current.activity(str(form.get(f"{prefix}_id")))
    return before.sport.value if before is not None and before.sport is not None else None


def _clock(form, name: str) -> time:
    """An activity's usual start time; empty is 18:00."""
    try:
        return parse_clock(str(form.get(name) or "18:00"))
    except ValueError as e:
        raise FieldError(str(e), name) from e


def default_db_path() -> str:
    return os.environ.get("TRI_PLANNER_DB", "data/tri-planner.db")


def main() -> None:
    import sys

    from dotenv import load_dotenv

    # Local runs read settings from ./.env (see .env.example); variables already set win.
    load_dotenv(".env", override=False)

    if sys.argv[1:2] == ["set-password"]:
        raise SystemExit(signin.set_password_command(sys.argv[2:]))

    import uvicorn

    uvicorn.run(
        "tri_planner.app:create_app",
        factory=True,
        host=os.environ.get("TRI_PLANNER_HOST", "127.0.0.1"),
        port=int(os.environ.get("TRI_PLANNER_PORT", "8000")),
    )
