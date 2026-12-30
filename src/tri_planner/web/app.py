"""The web app put together: the store, the background jobs, sign-in and the pages (`web/`), and the command line."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..core.secret_box import SecretBox, secret_box_from_env
from ..core.settings import ACTIVITY_SPORTS, COUNTS_AS, COUNTS_AS_HINT, DAY_FULL, DAY_NAMES
from ..core.wording import duration, format_clock
from ..replanning import after_sync, calendar_sync, forecast_replan
from ..replanning.service import (
    athlete_zone,
)
from ..sending import (
    calendar_feed,
    notifications,
    notify_ntfy,
    send_workouts,
)
from ..sending import garmin_connect as garmin_connect_send
from ..sources import (
    calendar_fetch,
    garmin,
    race_forecast,
    weather,
)
from ..sources.geocoding import Geocoder, open_meteo_geocode
from ..storage.jobs import Job, JobRunner
from ..storage.jobs import add_routes as add_job_routes
from ..storage.store import Store, default_db_path
from ..training import (
    load,
    nutrition,
    route,
    session_weather,
    workout_stats,
)
from . import (
    activity_routes,
    aerobic_page,
    agent_routes,
    behind_routes,
    break_routes,
    health,
    import_routes,
    pace_routes,
    personal_data,
    race_routes,
    season_routes,
    settings_routes,
    site,
    step_up_routes,
    today_routes,
    week_routes,
)
from . import auth as signin
from . import setup as first_run
from .units import leg_shown
from .words import days_name

HERE = Path(__file__).parents[1]  # where templates/ and static/ are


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
    race_forecast_fetch: race_forecast.Fetch = race_forecast.open_meteo_fetch,
    watch_connect: send_workouts.Connect | None = None,
    connect_account: garmin_connect_send.Connector | None = None,
    read_calendar: calendar_sync.Fetch = calendar_fetch.fetch,
    now: Callable[[], datetime] | None = None,
    open_channel: notifications.Open = notify_ntfy.Ntfy,
) -> FastAPI:
    """``run_jobs`` starts the background job schedule; by default it follows ``TRI_PLANNER_JOBS``.

    ``trusted_user_header`` signs in any request carrying that header (set by an identity proxy);
    by default it follows ``TRI_PLANNER_TRUSTED_USER_HEADER``. ``secret_box`` encrypts secrets entered in
    Settings (from ``TRI_PLANNER_SECRET_KEY``); ``garmin_connect`` turns a Garmin key into a client;
    ``forecast_fetch`` gets the hourly forecast for coordinates (Open-Meteo by default), ``race_forecast_fetch``
    race day's where the race is; ``watch_connect`` turns an intervals.icu key into the calendar workouts are sent
    to; ``connect_account`` signs in to Garmin Connect for the optional Send to Garmin Connect button;
    ``read_calendar`` gets the file behind a calendar's link; ``open_channel`` sends notifications (ntfy).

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
            after_sync.garmin_job(store, secret_box, garmin_connect or garmin.GarminConnector(), today, now_utc),
            race_forecast.with_race_day(
                weather.forecast_job(store, forecast_fetch, now_utc, then=session_weather.keep_after),
                store,
                race_forecast_fetch,
                today,
            ),
            calendar_sync.job(store, secret_box, today, now_utc, read_calendar),
            forecast_replan.replan_job(store, today, now_utc),
            send_workouts.send_job(store, secret_box, watch_connect, today, now_utc),
            load.read_fits_job(store),
            workout_stats.read_laps_job(store),
            aerobic_page.read_job(store),
            notifications.job(store, secret_box, open_channel, now_utc, lambda: list(runner.jobs.values())),
        ]
    runner = JobRunner(store, jobs, tz=lambda: store.settings().zone(), now=now_utc)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with runner.lifespan(run_jobs)(app), app.state.agents.running():
            yield

    app = FastAPI(title="Tri Planner", lifespan=lifespan)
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
    templates.env.globals["activity_href"] = workout_stats.activity_href
    templates.env.globals["map_host"] = tiles.host if (tiles := route.tiles_from_env()) else None
    templates.env.globals["duration"] = duration
    # Days named together (Same windows on, a trip): "Wed to Fri", and "Thursday's and Friday's".
    templates.env.globals["days_name"] = days_name
    templates.env.globals["possessive_days"] = [f"{d}'s" for d in DAY_FULL]
    app.mount("/static", FreshStatic(directory=HERE / "static"), name="static")
    if trusted_user_header is None:
        trusted_user_header = os.environ.get("TRI_PLANNER_TRUSTED_USER_HEADER")
    auth = signin.Auth(store, signin.session_key(db_path), trusted_user_header, *signin.sso_from_env())
    signin.install(app, auth, templates)
    import_routes.install_health(app, store, today)
    import_routes.install_macrofactor(app, store, today)
    nutrition.install(app, store, templates, today)
    health.install(app, store, templates, today)
    personal_data.install(app, store, templates, today)
    first_run.install(app, store, auth, templates, today, geocode)
    send_workouts.install(app, store, runner, today, secret_box, watch_connect)
    garmin_connect_send.install(
        app, store, runner, today, secret_box, connect_account or garmin_connect_send.GarminConnect()
    )
    calendar_feed.install(app, store, today, runner.now, secret_box)
    # The on-watch marker on Today's and the Week's session cards.
    templates.env.globals["watch_markers"] = lambda: send_workouts.markers(store, today())

    pages = site.Site(store, runner, templates, today)
    site.install(app)
    agent_routes.install(app, pages)
    render_today = today_routes.install(app, pages)
    break_routes.install(app, pages, render_today)
    pace_routes.install(app, pages)
    step_up_routes.install(app, pages)
    behind_routes.install(app, pages)
    activity_routes.install(app, pages)
    season_routes.install(app, pages)
    race_routes.install(app, pages)
    week_routes.install(app, pages)
    settings_routes.install(app, pages, secret_box, geocode, read_calendar, open_channel)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        # Used by the container HEALTHCHECK: the app is up and its database answers.
        store.db.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    return app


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


def main() -> None:
    # What starts the app from the command line needs these, and the app itself doesn't.
    import sys

    from dotenv import load_dotenv

    # Local runs read settings from ./.env (see .env.example); variables already set win.
    load_dotenv(".env", override=False)

    if sys.argv[1:2] == ["set-password"]:
        raise SystemExit(signin.set_password_command(sys.argv[2:]))

    import uvicorn

    uvicorn.run(
        "tri_planner.web.app:create_app",
        factory=True,
        host=os.environ.get("TRI_PLANNER_HOST", "127.0.0.1"),
        port=int(os.environ.get("TRI_PLANNER_PORT", "8000")),
    )
