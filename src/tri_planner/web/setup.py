"""First-run setup: seven steps and a summary, before the first plan (docs/design/screens/setup.html).

Each step is its own page with Back and Next. Answers are kept as a draft (the ``setup_draft`` state)
holding only the settings the steps changed, and nothing is saved until the summary's Create my plan.
So running the setup again from Settings changes only what was submitted. On a new instance the
summary also sets the password, and until one exists the setup needs no session (``Auth.open_until_password``),
unless the server has an identity provider to sign in with first (``Auth.setup_open``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import date, time, timedelta
from pathlib import Path
from zoneinfo import available_timezones

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from ..core.routine import (
    DAY_FULL,
    building_choices,
    facilities_from_form,
    facility_rows,
    home_hours_from_form,
    home_hours_text,
    pattern_routine,
    pattern_switched,
    routine_from_form,
    routine_rows,
    routine_summary,
    travel_from_form,
)
from ..core.settings import (
    ActivityIntensity,
    ActivityTime,
    FieldError,
    OtherActivity,
    RunLimit,
    Settings,
    StrengthSplit,
    parse_clock,
)
from ..core.wording import format_clock
from ..planning.plan import MAX_WEEKS, MIN_WEEKS, check_length, keep_finished_weeks, next_monday, season, sessions_for
from ..planning.races import (
    CUSTOM,
    SPLIT_LABELS,
    TRIATHLON_SPORTS,
    SplitGroup,
    all_types,
    format_goal,
    format_km,
    home_versions,
    parse_goal,
    race_type,
    split_group,
    whole_percent,
)
from ..planning.sessions import monday_of
from ..planning.workouts import Part, run_walk
from ..replanning.service import after_settings_change, with_starting_volume
from ..sources.geocoding import Geocoder, GeocodingError
from ..storage.store import Store
from . import form_refill
from .auth import MIN_PASSWORD_LENGTH, Auth
from .settings_form import (
    SETTING_FIELDS,
    STRENGTH_LABELS,
    equipment_from_form,
    location_from_form,
    run_limit_from_form,
    timezone_choices,
    weaker_from_form,
)
from .words import error_message, phase_rows

DRAFT = "setup_draft"
STEPS = {
    1: "Race",
    2: "Start and hours",
    3: "Sports and strength",
    4: "Weekly routine",
    5: "Facilities",
    6: "Other activities",
    7: "Location and units",
}
SUMMARY = len(STEPS) + 1
# The fields each step sets, so the draft holds only what was submitted.
STEP_FIELDS = {
    1: ("race_type", "custom_legs_km", "race_name", "race_date", "goal_seconds", "min_hours", "max_hours"),
    2: ("plan_start", "min_hours", "max_hours"),
    3: ("weaker_sports", "run_limit", "strength_sessions", "strength_split"),
    4: ("routine", "max_sessions_per_day"),
    5: (
        "facilities",
        "home_trainer",
        "home_treadmill",
        "gym_bikes",
        "gym_treadmills",
        "home_hours",
        "travel_minutes",
        "same_building",
    ),
    6: ("activities",),
    7: (
        "location",
        "timezone",
        "distance_unit",
        "temperature_unit",
        "week_start",
        "body_weight_kg",
        "outdoor_ride_months",
    ),
}
PASSWORDS_DIFFER = "The two passwords are not the same."


def first_split(s: Settings) -> tuple[SplitGroup, str]:
    """The split the plan starts with, which setup and Settings show, and its name: "Base" (Prep shares Base's
    split), or the phase a plan too short for a Base starts in ("Build")."""
    try:
        group = split_group(season(s)[0].phase)
    except ValueError:
        group = SplitGroup.BASE
    return group, "Base" if group is SplitGroup.BASE else SPLIT_LABELS[group]


def shown_split(s: Settings, today: date) -> tuple[int, ...] | None:
    """The split bar of setup step 3 and Settings, in the phase `first_split` names: the plan's split, or, while
    running is limited (`Settings.run_limit`), what the first week of that phase from today plans, since running's
    share then follows the longest run and the rest goes to the bike. None for a race without the three sports."""
    race = race_type(s)
    if race.sports != TRIATHLON_SPORTS:
        return None
    group = first_split(s)[0]
    split = race.sport_split(s)[group]
    if s.run_limit is None:
        return split
    try:
        weeks = [w for w in season(s) if split_group(w.phase) is group]
    except ValueError:
        return split
    week = next((w for w in weeks if w.start >= monday_of(today)), weeks[0] if weeks else None)
    if week is None:
        return split
    minutes = dict.fromkeys(TRIATHLON_SPORTS, 0)
    for session in home_versions(s, sessions_for(s, week), week.start):
        if session.sport in minutes:
            minutes[session.sport] += session.minutes
    if not sum(minutes.values()):
        return split
    return whole_percent([m * 100 / sum(minutes.values()) for m in minutes.values()])


def run_limit_hints(s: Settings, today: date) -> dict[str, str]:
    """The Running fields' hints in Settings: how the longest run grows ("Grows about 10% a week from here: 29 min
    by week 17.") and the run-walk each run repeats ("Repeated through each run: 4 × (4 min run, 1 min walk) in 20
    minutes."). Without a limit, those of a limit set today with the usual values."""
    limit = s.run_limit or RunLimit(since=today)
    try:
        weeks = season(s)
    except ValueError:
        weeks = []
    grows = "Grows about 10% a week from here."
    # Four weeks on from the day it was set (or today, if later), in the week that day falls in.
    later = max(limit.since, today) + timedelta(weeks=4)
    week = next((i for i, w in enumerate(weeks) if w.start <= later < w.start + timedelta(days=7)), None)
    if week is not None:
        grows = f"Grows about 10% a week from here: {limit.longest(later)} min by week {week + 1}."
    if not limit.walk_minutes:
        return {"longest": grows, "run_walk": f"No walk breaks: easy running, {limit.longest_minutes} minutes at most."}
    main = next(
        step
        for step in run_walk(limit.longest_minutes, limit.run_minutes, limit.walk_minutes).steps
        if step.part is Part.MAIN
    )
    repeats = (
        f"{main.repeats} × ({limit.run_minutes} min run, {limit.walk_minutes} min walk)"
        if main.repeats > 1
        else f"{limit.run_minutes} min run"
    )
    return {"run_walk": f"Repeated through each run: {repeats} in {limit.longest_minutes} minutes.", "longest": grows}


def fresh_draft(today: date) -> dict:
    """Where a new athlete starts: training from next Monday towards a race about half a year out, the
    suggested hours for the default distance, and no other activities."""
    start = next_monday(today)
    hours = race_type(Settings()).hours
    return {
        "race_name": "",
        "plan_start": start.isoformat(),
        "race_date": (start + timedelta(weeks=25, days=6)).isoformat(),
        "min_hours": hours[0],
        "max_hours": hours[1],
        "activities": [],
        # Step 4 starts from the first pattern, "Before and after work".
        "routine": pattern_routine("work").model_dump(mode="json"),
    }


def load_draft(store: Store) -> dict | None:
    text = store.state(DRAFT)
    return json.loads(text) if text else None


def save_draft(store: Store, draft: dict) -> None:
    store.set_state(DRAFT, json.dumps(draft))


def setup_timezone(store: Store) -> str | None:
    """The time zone a new instance's setup has so far (the browser's, sent with step 1), before it is saved: until
    the plan is created, "today" is the athlete's today in it, not UTC's."""
    if store.is_set_up():
        return None
    found = load_draft(store) or {}
    zone = found.get("timezone")
    return zone if isinstance(zone, str) and zone in available_timezones() else None


def with_browser_timezone(store: Store, found: dict, form, today: Callable[[], date]) -> dict:
    """The draft with the browser's time zone (``browser_timezone``, from setup.js) on a new instance whose zone
    nobody chose yet. The default start and race dates, if untouched, move to that zone's today."""
    zone = str(form.get("browser_timezone") or "").strip()
    stored = store.settings()
    if (
        store.is_set_up()
        or "timezone" in found
        or zone not in available_timezones()
        or stored.timezone != "UTC"
        or stored.location is not None
    ):
        return found
    was = fresh_draft(today())
    found = {**found, "timezone": zone}
    save_draft(store, found)  # from here today() is the zone's (`setup_timezone`)
    now = fresh_draft(today())
    for key in ("plan_start", "race_date"):
        if found.get(key) == was[key]:
            found[key] = now[key]
    save_draft(store, found)
    return found


def apply(current: Settings, draft: dict) -> Settings:
    """The current settings with the draft's answers."""
    return Settings.model_validate({**current.model_dump(mode="json"), **draft})


def changes(settings: Settings, step: int) -> dict:
    """The fields a step sets, as the draft stores them."""
    dumped = settings.model_dump(mode="json")
    return {name: dumped[name] for name in STEP_FIELDS[step]}


def race_line(s: Settings) -> str:
    race = race_type(s)
    parts = [race.label]
    if s.race_name and s.race_name != race.label:
        parts.append(s.race_name)
    line = ", ".join(parts) + f", {s.race_date:%A %B} {s.race_date.day}, {s.race_date.year}"
    if s.goal_seconds:
        line += f" · goal {format_goal(s.goal_seconds, short=True)}"
    return line


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def activity_time(times: list[ActivityTime]) -> str:
    """An activity's usual times: "Tue 19:30", "Tue, Thu 5:30" when they start at the same time, else "Tue 5:30, Sat
    6:00"."""
    if len({t.start for t in times}) == 1:
        return f"{', '.join(DAY_FULL[t.weekday][:3] for t in times)} {format_clock(times[0].start)}"
    return ", ".join(f"{DAY_FULL[t.weekday][:3]} {format_clock(t.start)}" for t in times)


def start_word(start: date, today: date) -> str | None:
    """The start date's hint: "Today" when the plan starts today, "Next Monday" when on the coming Monday."""
    if start == today:
        return "Today"
    if start == next_monday(today):
        return "Next Monday"
    return None


def summary_lines(s: Settings, today: date) -> list[tuple[int, str, str]]:
    weeks = len(season(s))
    weaker = _and(list(s.weaker_sports)) if s.weaker_sports else "none"
    split = STRENGTH_LABELS[s.strength_split].lower().replace(" / ", "/").replace(" ", "-")
    strength = (
        f"{s.strength_sessions} {split} strength session{'s' if s.strength_sessions != 1 else ''}"
        if s.strength_sessions
        else "no strength sessions"
    )
    running = ""
    if s.run_limit is not None:
        running = f"running limited, longest run {s.run_limit.longest_minutes} min · "
    places = [r["name"] for r in facility_rows(s) if r["used"]]
    home = [n for n, on in (("trainer", s.home_trainer), ("treadmill", s.home_treadmill)) if on]
    facilities = ", ".join(places) if places else "No pool, gym or track"
    facilities = facilities[0].upper() + facilities[1:].lower()
    if home:
        facilities += f" · {_and(home)} at home"
        wd, we = home_hours_text(s)
        if wd or we:
            hours = [f"{t} {g}" for t, g in ((wd, "weekdays"), (we, "weekends")) if t]
            facilities += f" ({', '.join(hours)})"
    others = []
    for a in s.activities:
        # "Hockey (hard, Tue 20:30) · Hockey (second game) (hard)": names as typed, each usual time.
        days = ", ".join(f"{DAY_FULL[t.weekday][:3]} {format_clock(t.start)}" for t in a.times)
        others.append(f"{a.name} ({a.intensity.value}{', ' + days if days else ''})")
    others_line = " · ".join(others) if others else "None"
    units = f"{'km' if s.distance_unit.value == 'km' else 'miles'}, °{s.temperature_unit.value.upper()}"
    where = [
        s.location.name if s.location else f"No place set · {s.timezone} time",
        units,
    ]
    if s.body_weight_kg:
        where.append(f"{s.weight_shown(s.body_weight_kg):g} {s.weight_unit}")
    return [
        (1, "Race", race_line(s)),
        (
            2,
            "Start and hours",
            f"{s.plan_start:%A %B} {s.plan_start.day} · {s.min_hours:g}–{s.max_hours:g} h a week · {weeks} weeks",
        ),
        (3, "Sports and strength", f"Weaker: {weaker} · {running}{strength}"),
        (4, "Weekly routine", routine_summary(s)),
        (5, "Facilities", facilities),
        (6, "Other activities", others_line),
        (7, "Location and units", " · ".join(where)),
    ]


def install(
    app: FastAPI,
    store: Store,
    auth: Auth,
    templates: Jinja2Templates,
    today: Callable[[], date],
    geocode: Geocoder,
) -> None:
    def draft() -> dict:
        found = load_draft(store)
        if found is None:
            found = {} if store.is_set_up() else fresh_draft(today())
            save_draft(store, found)
        return found

    def current_draft() -> Settings:
        return apply(store.settings(), draft())

    def preview(s: Settings) -> dict:
        try:
            weeks = season(s)
            check_length(s)
        except ValueError as e:
            return {"weeks": None, "phases": [], "error": error_message(e)}
        return {"weeks": len(weeks), "phases": phase_rows(weeks, today()), "error": None}

    def page(request: Request, step: int, error: str | None = None, status: int = 200, **extra):
        s = current_draft()
        zone_unknown = not store.is_set_up() and "timezone" not in draft() and s.timezone == "UTC" and not s.location
        # Until step 7 is answered, a time zone left at UTC is only the default: the browser's replaces it
        # (setup.js), and without the script the server's own zone does, so it never stays at UTC unseen.
        guess_timezone = "timezone" not in draft() and s.timezone == "UTC" and s.location is None
        if guess_timezone and step == 7:
            s = s.model_copy(update={"timezone": server_timezone() or s.timezone})
        race = race_type(s)
        context = {
            "step": step,
            "steps": STEPS,
            "summary_step": SUMMARY,
            "s": s,
            "race": race,
            "race_types": all_types(s),
            "error": error,
            "format_goal": format_goal,
            "format_km": format_km,
            "custom": CUSTOM,
            "limits": (MIN_WEEKS, MAX_WEEKS),
            # "Today." when today is the Monday the plan starts, "Next Monday." when it starts on the coming one.
            "start_word": start_word(s.plan_start, today()),
            "preview": preview(s),
            "base_split": shown_split(s, today()),
            "split_phase": first_split(s)[1],
            "strength_splits": STRENGTH_LABELS,
            "routine": routine_rows(s),
            "facilities": facility_rows(s),
            "building_choices": building_choices(s),
            "home_hours": home_hours_text(s),
            "has_gym": s.has_gym,
            "intensities": list(ActivityIntensity),
            "day_full": DAY_FULL,
            "activity_time": activity_time,
            "format_clock": format_clock,
            "needs_password": auth.needs_password(),
            "rerun": store.is_set_up(),
            "min_password": MIN_PASSWORD_LENGTH,
            "timezones": timezone_choices(s.timezone),
            "guess_timezone": guess_timezone,
            # setup.js sends the browser's time zone with each step until one is set (`with_browser_timezone`).
            "zone_unknown": zone_unknown,
            **extra,
        }
        if step == SUMMARY:
            context["lines"] = summary_lines(s, today())
        response = templates.TemplateResponse(request, "setup.html", context, status_code=status)
        response.headers["Cache-Control"] = "no-store"
        return response

    def rejected(request: Request, step: int, form, e: Exception):
        """The step as it was posted, with the error next to its field (at the top when no field is known)."""
        field = e.field if isinstance(e, FieldError) else field_of(e, form)
        extra = {"routine": posted_routine(routine_rows(current_draft()), form)} if step == 4 else {}
        problem = form_refill.Problem(error_message(e), field) if field else None
        html = page(request, step, status=400, **extra).body.decode()
        html = form_refill.refill(html, "setup-form", form, problem)
        if form_refill.ERROR_ID not in html:  # no field on the page shows it: at the top
            html = page(request, step, error=error_message(e), status=400, **extra).body.decode()
            html = form_refill.refill(html, "setup-form", form)
        return HTMLResponse(html, status_code=400, headers={"Cache-Control": "no-store"})

    def to_step(step: int, at: str = "") -> RedirectResponse:
        """The step, or the summary after the last; `at` is the part of the page to come back to."""
        to = f"/setup/{step}" if step <= len(STEPS) else "/setup/summary"
        return RedirectResponse(f"{to}#{at}" if at else to, status_code=303)

    @app.get("/setup")
    def setup_start() -> RedirectResponse:
        draft()
        return to_step(1)

    @app.post("/setup/restart")
    def setup_restart() -> RedirectResponse:
        """Run the setup again from Settings: start from the saved settings."""
        save_draft(store, {} if store.is_set_up() else fresh_draft(today()))
        return to_step(1)

    @app.get("/setup/summary")
    def setup_summary(request: Request):
        return page(request, SUMMARY)

    @app.get("/setup/preview")
    def setup_preview(request: Request) -> JSONResponse:
        """Step 2's phases and step 3's split for the values on the page, before Next."""
        s = current_draft()
        q = request.query_params
        try:
            update: dict = {}
            if q.get("plan_start"):
                update["plan_start"] = date.fromisoformat(q["plan_start"])
            if "weaker" in q:
                update["weaker_sports"] = weaker_from_form(q)
            if "run_limited" in q:
                update["run_limit"] = run_limit_from_form(s, q, today())
            s = Settings.model_validate({**s.model_dump(), **update})
        except (ValueError, ValidationError) as e:
            return JSONResponse({"error": error_message(e)}, status_code=422)
        shown = preview(s)
        split = shown_split(s, today())
        return JSONResponse(
            {
                "weeks": shown["weeks"],
                "error": shown["error"],
                "start_word": start_word(s.plan_start, today()),
                "phases": [{"phase": p["phase"].value, "weeks": p["count"]} for p in shown["phases"]],
                "split": list(split) if split else None,
            }
        )

    @app.get("/setup/{step}")
    def setup_step(request: Request, step: int):
        if step not in STEPS:
            raise HTTPException(404, "No such step.")
        return page(request, step)

    @app.post("/setup/summary")
    async def finish(request: Request):
        form = await request.form()
        if str(form.get("go")) == "back":
            return to_step(len(STEPS))
        new_password = None
        if auth.needs_password():
            new_password = str(form.get("password") or "")
            if len(new_password) < MIN_PASSWORD_LENGTH:
                return page(request, SUMMARY, error=f"The password needs at least {MIN_PASSWORD_LENGTH} characters.")
            if new_password != str(form.get("password_again") or ""):
                return page(request, SUMMARY, error=PASSWORDS_DIFFER)
        current = store.settings()
        try:
            settings = apply(current, draft())
            if not settings.race_name.strip():
                settings = settings.model_copy(update={"race_name": race_type(settings).label})
            settings = keep_finished_weeks(current, settings, today(), store.schedules().keys())
            settings = with_starting_volume(store, None, settings, today())
            check_length(settings)
            season(settings)
        except (ValueError, ValidationError) as e:
            return page(request, SUMMARY, error=error_message(e), status=400)
        store.save_settings(settings)
        store.mark_set_up()
        store.set_state(DRAFT, None)
        response = RedirectResponse("/", status_code=303)
        if new_password is not None:
            auth.set_password(new_password)
            auth.start_session(request, response)
        after_settings_change(store, today(), request.app.state.jobs.now())
        return response

    @app.post("/setup/{step}")
    async def save_step(request: Request, step: int):
        if step not in STEPS:
            raise HTTPException(404, "No such step.")
        form = await request.form()
        go = str(form.get("go") or "next")
        if form.get("remove") or form.get("rt_remove"):
            go = "stay"
        if step == 4 and go == "next" and pattern_switched(form):
            go = "stay"  # without the script, a pattern picked shows its times before the setup moves on
        with_browser_timezone(store, draft(), form, today)
        current = current_draft()
        try:
            updated = READERS[step](current, form, today(), geocode)
        except (ValueError, ValidationError, KeyError, GeocodingError) as e:
            if go == "back":
                return to_step(step - 1)
            return rejected(request, step, form, e)
        save_draft(store, {**draft(), **changes(updated, step)})
        if go == "back":
            return to_step(step - 1)
        if go == "stay":
            return to_step(step, stay_at(step, form, updated))
        return to_step(step + 1)

    READERS: dict[int, Callable[[Settings, object, date, Geocoder], Settings]] = {
        1: read_race,
        2: read_start,
        3: read_sports,
        4: read_routine,
        5: read_facilities,
        6: read_activities,
        7: read_location,
    }


def server_timezone() -> str | None:
    """The server's own IANA time zone (``TZ``, or what ``/etc/localtime`` links to), when it names one."""
    names = available_timezones()
    zone = os.environ.get("TZ", "").removeprefix(":").strip()
    if zone not in names:
        try:
            zone = str(Path("/etc/localtime").resolve()).partition("/zoneinfo/")[2]
        except OSError:
            return None
    return zone if zone in names else None


def read_location(s: Settings, form, today: date, geocode: Geocoder) -> Settings:
    """Step 7. The time zone field is the athlete's (or their browser's) choice when no town is set; a newly
    found town sets its own time zone over it."""
    chosen = str(form.get("timezone") or "").strip()
    if chosen:
        s = _valid(s, {"timezone": chosen})
    fields = {k: v for k, v in form.items() if k != "timezone"}
    return _valid(s, location_from_form(s, fields, geocode))


def stay_at(step: int, form, updated: Settings) -> str:
    """Where a step that stays (Add, Remove) comes back to, so focus isn't lost at the top: in step 6 the activity
    just added, or the next one after a removal (else Add an activity)."""
    if step != 6:
        return ""
    if form.get("remove"):
        index = int(str(form.get("remove"))) if str(form.get("remove")).isdigit() else 0
        return f"act-{min(index, len(updated.activities) - 1)}" if updated.activities else "act-new"
    if str(form.get("act_new_name") or "").strip():
        return f"act-{len(updated.activities) - 1}"
    return ""


def field_of(e: Exception, form) -> str | None:
    """The field on the step a refused setting came from (``strength_sessions``, ``act_0_minutes``), if any."""
    if not isinstance(e, ValidationError) or not e.errors() or not e.errors()[0]["loc"]:
        return None
    loc = e.errors()[0]["loc"]
    name = str(loc[0])
    if e.title == "OtherActivity":  # the new activity, checked on its own
        names = [f"act_new_{name}"]
    elif name == "activities" and len(loc) >= 3:
        names = [f"act_{loc[1]}_{loc[2]}", f"act_new_{loc[2]}"]
    else:
        names = [SETTING_FIELDS.get(name, name)]
    return next((n for n in names if n in form), None)


def _valid(current: Settings, update: dict) -> Settings:
    return Settings.model_validate({**current.model_dump(), **update})


def _iso_date(text: str, name: str, label: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as e:
        raise FieldError(f"{label}: write a date, for example 2027-06-13.", name) from e


def read_race(s: Settings, form, today: date, geocode: Geocoder) -> Settings:
    kind = str(form.get("race_type") or s.race_type)
    legs = dict(s.custom_legs_km)
    if kind == CUSTOM:
        for leg in ("swim", "bike", "run"):
            value = str(form.get(f"custom_{leg}_km") or "").strip()
            if value:
                try:
                    legs[leg] = float(value.replace(",", "."))
                except ValueError as e:
                    raise FieldError(f"{leg.capitalize()} distance: a number of km.", f"custom_{leg}_km") from e
                if legs[leg] <= 0:
                    raise FieldError(f"{leg.capitalize()} distance: more than 0 km.", f"custom_{leg}_km")
    race_day = str(form.get("race_date") or "").strip()
    if not race_day:
        raise ValueError("Pick the race date.")
    update: dict = {
        "race_type": kind,
        "custom_legs_km": legs,
        "race_name": str(form.get("race_name") or "").strip(),
        "race_date": _iso_date(race_day, "race_date", "Race date"),
        "goal_seconds": parse_goal(str(form.get("goal_time") or "")),
    }
    new = _valid(s, update)
    if new.race_date <= today:
        raise ValueError("The race must be after today.")
    # Hours left at the old distance's suggestion follow the new distance.
    if (s.min_hours, s.max_hours) == race_type(s).hours:
        new = _valid(new, {"min_hours": race_type(new).hours[0], "max_hours": race_type(new).hours[1]})
    return new


def read_start(s: Settings, form, today: date, geocode: Geocoder) -> Settings:
    start = str(form.get("plan_start") or "").strip()
    hours = []
    for name in ("min_hours", "max_hours"):
        try:
            hours.append(float(str(form.get(name) or "").replace(",", ".")))
        except ValueError as e:
            raise FieldError(form_refill.not_a_number(f"Settings.{name}"), name) from e
    low, high = hours
    plan_start = _iso_date(start, "plan_start", "Training start") if start else next_monday(today)
    new = _valid(s, {"plan_start": plan_start, "min_hours": low, "max_hours": high})
    if new.min_hours > new.max_hours:
        raise ValueError("The fewest hours must not be more than the most.")
    if new.race_date <= new.plan_start:
        raise ValueError("The race must be after the training start.")
    check_length(new)
    season(new)
    return new


def read_sports(s: Settings, form, today: date, geocode: Geocoder) -> Settings:
    return _valid(
        s,
        {
            "weaker_sports": weaker_from_form(form),
            "run_limit": run_limit_from_form(s, form, today),
            "strength_sessions": str(form.get("strength_sessions") or 0),
            "strength_split": StrengthSplit(form.get("strength_split") or s.strength_split),
        },
    )


# A window row's fields in step 4: rt_wd_0_name, rt_wd_0_start, rt_wd_0_end.
PARTS = ("name", "start", "end")


def posted_routine(rows: dict, form) -> dict:
    """Step 4's rows as posted, typed times and all, for a rejected step: the pattern on screen and each group's
    windows, however many the page held when it was sent."""
    groups = []
    for g in rows["groups"]:
        windows = []
        while f"rt_{g['key']}_{len(windows)}_start" in form:
            prefix = f"rt_{g['key']}_{len(windows)}"
            windows.append({"prefix": prefix, **{part: str(form.get(f"{prefix}_{part}") or "") for part in PARTS}})
        groups.append({**g, "windows": windows})
    return {**rows, "groups": groups, "pattern": str(form.get("rt_pattern_was") or rows["pattern"])}


def without_emptied_windows(form) -> tuple[dict, dict[str, str]]:
    """The form without the window rows removed (``rt_remove``) or emptied (both times blank), the rows after them
    numbered on; and each renumbered row's prefix as posted, so an error names the field on the page."""
    form = {k: form.get(k) for k in form}  # one value per field is all step 4 posts
    removed = str(form.pop("rt_remove", "") or "")
    posted_as = {}
    for group in ("wd", "we"):
        kept = []
        i = 0
        while f"rt_{group}_{i}_start" in form:
            prefix = f"rt_{group}_{i}"
            row = {part: str(form.pop(f"{prefix}_{part}", "") or "") for part in PARTS}
            if prefix != removed and (row["start"].strip() or row["end"].strip()):
                kept.append((prefix, row))
            i += 1
        for i, (was, row) in enumerate(kept):
            form.update({f"rt_{group}_{i}_{part}": value for part, value in row.items()})
            posted_as[f"rt_{group}_{i}"] = was
    return form, posted_as


def read_routine(s: Settings, form, today: date, geocode: Geocoder) -> Settings:
    """Step 4. A window can be removed, or emptied, which is the same."""
    rows, posted_as = without_emptied_windows(form)
    try:
        routine = routine_from_form(s.routine, rows)
    except FieldError as e:
        prefix, _, part = e.field.rpartition("_")
        raise FieldError(str(e), f"{posted_as.get(prefix, prefix)}_{part}") from e
    if routine is None:
        return s
    update: dict = {"routine": routine}
    if form.get("max_sessions_per_day"):
        update["max_sessions_per_day"] = str(form["max_sessions_per_day"])
    return _valid(s, update)


def read_facilities(s: Settings, form, today: date, geocode: Geocoder) -> Settings:
    return _valid(
        s,
        {
            "facilities": facilities_from_form(s, form),
            **equipment_from_form(s, form),
            "home_hours": home_hours_from_form(s, form),
            **travel_from_form(s, form),
        },
    )


def read_activities(s: Settings, form, today: date, geocode: Geocoder) -> Settings:
    """Each activity's intensity, first usual time and length, and a new one if named. ``remove`` drops one."""

    def first_time(prefix: str, kept: list[ActivityTime]) -> list[ActivityTime]:
        day = str(form.get(f"{prefix}_day") or "").strip()
        if not day:
            return kept
        start_text = str(form.get(f"{prefix}_start") or "").strip()
        if start_text:
            start = parse_clock(start_text)
        else:
            # No time given: the day's last window, else the evening.
            windows = s.windows(int(day))
            start = windows[-1].start if windows else time(18)
        return [ActivityTime(weekday=int(day), start=start), *kept]

    removed = str(form.get("remove") or "")
    activities = []
    for i, a in enumerate(s.activities):
        p = f"act_{i}"
        if removed == str(i) or f"{p}_intensity" not in form:
            if removed != str(i):
                activities.append(a)
            continue
        activities.append(
            a.model_copy(
                update={
                    "intensity": ActivityIntensity(form[f"{p}_intensity"]),
                    "legs": f"{p}_legs" in form,
                    "sport": (form.get(f"{p}_sport") or None) if f"{p}_sport" in form else a.sport,
                    "minutes": str(form.get(f"{p}_minutes") or a.minutes),
                    # Setup edits the first usual time; any others stay as they are.
                    "times": first_time(p, a.times[1:]),
                }
            )
        )
    name = str(form.get("act_new_name") or "").strip()
    if name:
        activities.append(
            OtherActivity(
                name=name,
                intensity=ActivityIntensity(form.get("act_new_intensity") or "moderate"),
                legs="act_new_legs" in form,
                sport=form.get("act_new_sport") or None,
                minutes=str(form.get("act_new_minutes") or 60),
                times=first_time("act_new", []),
            )
        )
    return _valid(s, {"activities": [a.model_dump() for a in activities]})
