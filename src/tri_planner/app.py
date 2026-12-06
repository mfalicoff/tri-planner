"""Web interface: season, week (with hockey edits) and settings."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from .jobs import Job, JobRunner, default_jobs
from .jobs import add_routes as add_job_routes
from .plan import Phase, Sport, monday_of, season, week_for
from .planner import BlockedSlot, WeekEdits, hockey_for
from .scheduler import SLOTS, FixedEvent, Placement
from .service import after_settings_change, after_week_edit, ensure_solved, week_schedule
from .settings import (
    DAY_NAMES,
    SLOT_LABELS,
    HockeyEvent,
    HockeyKind,
    Penalties,
    Settings,
    SlotName,
    SlotSettings,
    StrengthStyle,
    WeatherThresholds,
)
from .store import Store

HERE = Path(__file__).parent


def create_app(
    db_path: str | Path | None = None,
    today: Callable[[], date] = date.today,
    jobs: Sequence[Job] | None = None,
    run_jobs: bool | None = None,
) -> FastAPI:
    """``run_jobs`` starts the background job schedule; by default it follows ``TRI_PLANNER_JOBS``."""
    store = Store(db_path or os.environ.get("TRI_PLANNER_DB", "data/tri-planner.db"))
    runner = JobRunner(store, default_jobs() if jobs is None else jobs, tz=lambda: store.settings().zone())
    app = FastAPI(title="Tri Planner", lifespan=runner.lifespan(run_jobs))
    app.state.store = store
    app.state.jobs = runner
    add_job_routes(app, runner)
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(DAY_NAMES=DAY_NAMES, SLOT_LABELS=SLOT_LABELS, SLOTS=SLOTS)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    def find_week(monday: date):
        week = week_for(store.settings(), monday)
        if week is None:
            raise HTTPException(404, "That week is not in the plan.")
        return week

    def to_week(monday: date) -> RedirectResponse:
        return RedirectResponse(f"/week/{monday.isoformat()}", status_code=303)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        # Used by the container HEALTHCHECK: the app is up and its database answers.
        store.db.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    @app.get("/")
    def home() -> RedirectResponse:
        weeks = season(store.settings())
        current = monday_of(today())
        current = min(max(current, weeks[0].start), weeks[-1].start)
        return to_week(current)

    @app.get("/season", response_class=HTMLResponse)
    def season_page(request: Request):
        settings = store.settings()
        weeks = season(settings)
        ensure_solved(store, today())
        solved = store.schedules()
        rows = []
        for w in weeks:
            s = solved.get(w.start)
            rows.append(
                {
                    "week": w,
                    "planned": s.planned_minutes / 60 if s else None,
                    "dropped": len(s.dropped) if s else 0,
                    "current": w.start <= today() < w.start + timedelta(days=7),
                }
            )
        phases = []
        for phase in Phase:
            ws = [w for w in weeks if w.phase is phase]
            if ws:
                phases.append(
                    {"phase": phase, "first": ws[0].start, "last": ws[-1].start + timedelta(days=6), "count": len(ws)}
                )
        return templates.TemplateResponse(
            request,
            "season.html",
            {"settings": settings, "rows": rows, "phases": phases, "max_hours": settings.max_hours, "today": today()},
        )

    @app.get("/week/{monday}", response_class=HTMLResponse)
    def week_page(request: Request, monday: date):
        if monday.weekday() != 0:
            return to_week(monday_of(monday))
        settings = store.settings()
        week = find_week(monday)
        schedule = week_schedule(store, week, today())
        edits = store.edits(monday)
        grid = {(d, slot): schedule.at(d, slot) for d in range(7) for slot in SLOTS}
        weeks = season(settings)
        return templates.TemplateResponse(
            request,
            "week.html",
            {
                "week": week,
                "schedule": schedule,
                "grid": grid,
                "dates": [monday + timedelta(days=d) for d in range(7)],
                "hockey": hockey_for(settings, edits),
                "hockey_is_default": edits.hockey is None,
                "blocked": edits.blocked,
                "prev": monday - timedelta(days=7) if monday > weeks[0].start else None,
                "next": monday + timedelta(days=7) if monday < weeks[-1].start else None,
                "today": today(),
                "moved_indoors": lambda p: moved_indoors(settings, schedule, p),
                "is_placement": lambda x: isinstance(x, Placement),
                "is_fixed": lambda x: isinstance(x, FixedEvent),
            },
        )

    async def edit_week(monday: date, change: Callable[[WeekEdits, Settings, dict], None], request: Request):
        week = find_week(monday)
        form = dict(await request.form())
        settings = store.settings()
        edits = store.edits(monday)
        try:
            change(edits, settings, form)
        except (ValueError, ValidationError) as e:
            raise HTTPException(400, f"Invalid change: {e}") from e
        store.save_edits(monday, edits)
        after_week_edit(store, week, today())
        return to_week(monday)

    @app.post("/week/{monday}/hockey/add")
    async def add_hockey(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            current = list(hockey_for(settings, edits))
            current.append(
                HockeyEvent(
                    weekday=int(form["weekday"]),
                    slot=SlotName(form["slot"]),
                    kind=HockeyKind(form["kind"]),
                    minutes=int(form.get("minutes") or 75),
                )
            )
            edits.hockey = current

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/hockey/{index}/remove")
    async def remove_hockey(request: Request, monday: date, index: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            current = list(hockey_for(settings, edits))
            if not 0 <= index < len(current):
                raise ValueError("no such hockey event")
            del current[index]
            edits.hockey = current

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/hockey/reset")
    async def reset_hockey(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            edits.hockey = None

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/blocked/add")
    async def add_blocked(request: Request, monday: date):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            edits.blocked.append(BlockedSlot(weekday=int(form["weekday"]), slot=SlotName(form["slot"])))

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/blocked/{index}/remove")
    async def remove_blocked(request: Request, monday: date, index: int):
        def change(edits: WeekEdits, settings: Settings, form: dict) -> None:
            if not 0 <= index < len(edits.blocked):
                raise ValueError("no such blocked slot")
            del edits.blocked[index]

        return await edit_week(monday, change, request)

    @app.post("/week/{monday}/resolve")
    async def resolve(request: Request, monday: date):
        return await edit_week(monday, lambda edits, settings, form: None, request)

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: bool = False, error: str | None = None):
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "s": store.settings(),
                "saved": saved,
                "error": error,
                "penalty_fields": PENALTY_LABELS,
                "weather_fields": WEATHER_LABELS,
                "styles": STRENGTH_LABELS,
                "months": MONTHS,
            },
        )

    @app.post("/settings")
    async def save_settings(request: Request):
        form = await request.form()
        try:
            settings = settings_from_form(store.settings(), form)
        except (ValueError, ValidationError, KeyError) as e:
            return RedirectResponse(f"/settings?error={_short(e)}", status_code=303)
        store.save_settings(settings)
        after_settings_change(store, today())
        return RedirectResponse("/settings?saved=true", status_code=303)

    return app


def moved_indoors(settings: Settings, schedule, placement: Placement) -> bool:
    """Indoors when it could have been outdoors: any indoor run, or an indoor ride in riding months."""
    if not placement.indoor or placement.session.sport not in (Sport.RUN, Sport.BIKE, Sport.BRICK):
        return False
    if placement.session.sport is Sport.RUN:
        return True
    return settings.ride_outdoors((schedule.week_start + timedelta(days=placement.day)).month)


PENALTY_LABELS = {
    "hard_back_to_back": "Hard days back to back",
    "hard_with_long": "A hard session on the same day as a long one",
    "key_after_game": "A key session the day after a hockey game",
    "long_on_weekday": "A long session on a weekday",
    "strength_on_easy_day": "Strength on an easy day",
    "third_session": "A third session in one day",
    "shortened": "A long session shortened to 80%",
    "indoor": "A run or ride moved indoors",
    "long_run_indoor": "A long run moved indoors",
    "moved": "A session moved from where the last solve put it",
}

WEATHER_LABELS = {
    "rain_probability": "Rain likely from (%)",
    "rain_mm_per_hour": "Or rain over (mm per hour)",
    "wind_kmh": "Wind over (km/h)",
    "snow_cm_per_hour": "Snowfall over (cm per hour)",
    "wind_chill_c": "Wind chill below (°C)",
    "rain_penalty": "Penalty: rain",
    "storm_penalty": "Penalty: thunderstorm or strong wind",
    "snow_penalty": "Penalty: heavy snow or extreme cold",
    "freezing_rain_penalty": "Penalty: freezing rain",
}

STRENGTH_LABELS = {
    StrengthStyle.FULL_BODY: "All sessions full body",
    StrengthStyle.ONE_UPPER: "One session upper body and core",
}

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


def _short(e: Exception) -> str:
    from urllib.parse import quote

    return quote(str(e).splitlines()[0][:200])


def settings_from_form(current: Settings, form) -> Settings:
    def pct(name: str) -> float:
        return float(form[name]) / 100

    splits = {}
    for group in ("base", "build", "peak"):
        values = (pct(f"split_{group}_swim"), pct(f"split_{group}_bike"), pct(f"split_{group}_run"))
        if abs(sum(values) - 1) > 0.011:
            raise ValueError(f"The {group} split must add up to 100%.")
        splits[f"split_{group}"] = values

    slots = []
    for d in range(7):
        day = {}
        for slot in SlotName:
            prefix = f"slot_{d}_{slot.value}"
            day[slot] = SlotSettings(
                minutes=int(form.get(f"{prefix}_minutes") or 0),
                pool=f"{prefix}_pool" in form,
                gym=f"{prefix}_gym" in form,
                track=f"{prefix}_track" in form,
            )
        slots.append(day)

    hockey = []
    i = 0
    while f"hockey_{i}_weekday" in form:
        if f"hockey_{i}_remove" not in form:
            hockey.append(
                HockeyEvent(
                    weekday=int(form[f"hockey_{i}_weekday"]),
                    slot=SlotName(form[f"hockey_{i}_slot"]),
                    kind=HockeyKind(form[f"hockey_{i}_kind"]),
                    minutes=int(form[f"hockey_{i}_minutes"]),
                )
            )
        i += 1
    if form.get("hockey_new_weekday"):
        hockey.append(
            HockeyEvent(
                weekday=int(form["hockey_new_weekday"]),
                slot=SlotName(form["hockey_new_slot"]),
                kind=HockeyKind(form["hockey_new_kind"]),
                minutes=int(form.get("hockey_new_minutes") or 75),
            )
        )

    penalties = Penalties(**{k: int(form[f"pen_{k}"]) for k in PENALTY_LABELS})
    weather = WeatherThresholds(**{k: form[f"wx_{k}"] for k in WEATHER_LABELS})

    settings = current.model_copy(
        update={
            "race_name": form["race_name"].strip() or current.race_name,
            "race_date": date.fromisoformat(form["race_date"]),
            "plan_start": date.fromisoformat(form["plan_start"]),
            "min_hours": float(form["min_hours"]),
            "max_hours": float(form["max_hours"]),
            "strength_style": StrengthStyle(form["strength_style"]),
            "outdoor_ride_months": (int(form["outdoor_from"]), int(form["outdoor_to"])),
            "max_sessions_per_day": int(form["max_sessions_per_day"]),
            "slots": slots,
            "hockey": hockey,
            "penalties": penalties,
            "weather": weather,
            **splits,
        }
    )
    # Re-validate the whole model, since model_copy does not.
    settings = Settings.model_validate(settings.model_dump())
    if settings.min_hours > settings.max_hours:
        raise ValueError("Minimum hours must not be above maximum hours.")
    if settings.race_date <= settings.plan_start:
        raise ValueError("The race must be after the plan start.")
    season(settings)  # raises if the plan is too short
    return settings


def main() -> None:
    import uvicorn

    uvicorn.run(
        "tri_planner.app:create_app",
        factory=True,
        host=os.environ.get("TRI_PLANNER_HOST", "127.0.0.1"),
        port=int(os.environ.get("TRI_PLANNER_PORT", "8000")),
    )
