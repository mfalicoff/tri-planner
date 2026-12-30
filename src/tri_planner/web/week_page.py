"""The Week page put together: the week, its open editor, Edit times (`times_form.py`) or Move… panel, and the draft
beside it."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from fastapi import Request
from fastapi.responses import HTMLResponse

from ..core import breaks
from ..core.settings import DAY_FULL, DAY_NAMES, FieldError, Settings
from ..core.wording import format_clock, hours_minutes
from ..planning import commute_view, conditions, decisions
from ..planning.decisions import skip_words
from ..planning.options import day_light
from ..planning.plan import is_past, run_resume, season
from ..planning.planner import (
    ChangeKind,
    adjusted_week,
    week_settings,
    week_windows,
)
from ..planning.sessions import Sport, Week, monday_of
from ..planning.week_types import FixedEvent, Placement, Schedule, minute_of
from ..replanning import adaptation, asked
from ..replanning import draft as drafts
from ..replanning.service import added_sessions, athlete_zone, reset_edits, resettable, season_with, week_schedule
from ..sending import send_workouts
from ..sources import weather
from ..storage.store import Store
from ..training import links, readiness
from ..training.matching import actuals_for
from . import (
    add_session,
    break_view,
    calendar_view,
    decisions_view,
    form_refill,
    hours_form,
    time_grid,
    times_form,
    week_phone,
)
from . import today as today_page
from .away_form import AWAY_ICONS, away_editor, away_line, away_there, no_window_days, trip_clocks
from .review_view import review, seen
from .site import Site
from .week_changes import activity_rows, window_changes
from .week_view import (
    activity_skips,
    move_panel,
    moved_indoors,
    next_session,
    overfull,
    time_runs,
    week_card,
    week_grid,
)
from .windows_form import WeekRejected, usual_window_names, window_editor
from .words import DAY_FULL_NAMES, SPORT_LABELS, activity_name, duration, sport_minutes, week_dates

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
    "hidden": "Hidden: the week is planned without it. Undo is under Changes the app made.",
    "shown": "Shown again: the week is planned around it.",
    "rearranged": "Nothing is kept in place this week any more: the planner already arranges all of it.",
    "draft-times": "Times can't change while a draft is open. Apply or discard the draft, then edit times.",
}


def hour_grid(site: Site, settings, edits, windows, schedule, actuals, first_open: int, **more) -> time_grid.Grid:
    """The week (or a draft of it) by the hour, for the desktop's days and the phone's Calendar."""
    away = {d: away_there(a) for d in edits.away_days() if (a := edits.away_on(d)) is not None}
    now = None
    if schedule.week_start == monday_of(site.today()):
        now = today_page.minute_now(settings, site.today(), site.now(), athlete_zone(site.store, site.now()))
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


def render_week(
    site: Site,
    request: Request,
    monday: date,
    params,
    rejected: WeekRejected | None = None,
    posted=None,
    breaking=None,
    add_error: str | None = None,
):
    """The Week page, with `params` as its query (which editor or Move… is open). With `rejected` (an edit that
    was refused, nothing saved), the forms it names show what was `posted`, with the error next to its field, or
    the error at the top of the page when no field is known (`form_refill`). ``breaking`` is a break ill or injured
    that was refused (`break_routes`), ``add_error`` why the session the Add a session dialog posted wasn't added."""
    usual = site.store.settings()
    week = site.plan_week_of(monday)
    schedule = week_schedule(site.store, week, site.today(), site.now())
    edits = site.store.edits(monday)
    # The settings with this week's own opening hours: what the cards, the checks while dragging and Move… read.
    settings = week_settings(usual, edits)
    actuals = actuals_for(site.store, schedule, site.today())
    windows = week_windows(settings, edits)
    first_open = max(0, (site.today() - monday).days)
    away_days = edits.away_days()
    legs = commute_view.commute_rows(
        settings, schedule, set(edits.commute_off), first_open, away_days, edits.windows_off_commute(settings)
    )
    grid, unplanned_list = week_grid(
        windows, schedule, actuals.unplanned, site.today() - monday, legs, away_days, usual_window_names(settings)
    )
    by_hour = hour_grid(site, settings, edits, windows, schedule, actuals, first_open)
    open_now = (first_open, opens_at(site, settings, week))
    editing = params.get("edit")
    editor = None
    if editing is not None and editing.isdigit() and first_open <= int(editing) <= 6:
        # The editor is the trip's: Away from home… from a day's menu, or a day away. A day at home changes its
        # windows in Edit times (`times_form.py`), where an address of the day editor that went now leads.
        away = away_editor(settings, edits, int(editing), first_open, params.get("away") == "1", monday)
        if away is None:
            params = {**params, "times": params.get("times") or "windows", "day": editing}
        else:
            editor = window_editor(settings, edits, windows, int(editing))
            editor["away"] = away
            if edits.away_on(int(editing)) is None:
                # A trip rarely keeps the home routine: a new away starts with the usual windows removed.
                for r in editor["rows"]:
                    r["removed"] = r["removed"] or r["usual"] is not None
    if params.get("hours") == "1":  # the Opening hours card that went
        params = {**params, "times": params.get("times") or "hours"}
    found = season_with(site.store, monday)
    weeks = found[1] if found else season(settings)
    dates = [monday + timedelta(days=d) for d in range(7)]
    forecast = weather.current_forecast(site.store, settings, site.now())
    planned = not (is_past(week, site.today()) and site.store.schedule(monday) is None)

    draft_context = draft_page(site, settings, week, schedule, edits, windows, actuals, params) if planned else {}
    if draft_context.get("draft"):
        # Draft and This week are one grid with a switch: both show the same hours.
        shown = [(b.start, b.end) for b in draft_context["draft"]["hours_grid"].bands if not b.folded]
        by_hour = hour_grid(site, settings, edits, windows, schedule, actuals, first_open, also=shown)
    # Edit times (docs/design/screens/hours-drag.html): the bar of fields and the whole day by the hour, with no
    # draft open. Posted back (to show another day, or refused), the bar holds what was posted.
    timing = None
    if (
        (params.get("times") or (posted is not None and "times_form" in posted))
        and planned
        and not is_past(week, site.today())
    ):
        if draft_context.get("draft"):
            params = {**params, "notice": "draft-times"}
        else:
            problem = FieldError(rejected.message, rejected.field or "") if rejected else None
            folded = [b.text for b in by_hour.bands if b.folded]
            timing = times_form.context(usual, edits, schedule, monday, first_open, params, posted, problem, folded)
            whole = [(by_hour.bands[0].start, by_hour.bands[-1].end)]
            by_hour = hour_grid(site, settings, edits, windows, schedule, actuals, first_open, also=whole)
            editor = None
    # On a phone the week is a list, or a calendar of one day at a time: the choice is kept (`week_page`).
    calendar = (params.get("view") or request.cookies.get(WEEK_VIEW)) == "calendar" or timing is not None
    on = params.get("on", "")
    linking = link_panel(site, settings, schedule, actuals, params) if planned else None
    changes = app_changes(site.store, settings, week, schedule, edits, weeks)
    through_agent = asked.names(site.store)
    reviewed = review(site.store, week, schedule, actuals, edits, changes, site.today())
    if reviewed is not None:
        seen(site.store, monday, site.today())
    response = site.templates.TemplateResponse(
        request,
        "week.html",
        {
            "week": week,
            "schedule": schedule,
            "unplanned": is_past(week, site.today()) and site.store.schedule(monday) is None,
            "grid": grid,
            "hours_grid": by_hour,
            "clock_text": time_grid.clock_text,
            "calendar": calendar,
            "on_day": timing["day"]
            if timing
            else int(on)
            if on in ("0", "1", "2", "3", "4", "5", "6")
            else first_open % 7,
            "times": timing,
            "dates": dates,
            # A dot under each past day and today; future days have no readiness.
            "readiness": readiness.stored(site.store, monday, min(monday + timedelta(days=6), site.today())),
            "forecasts": [
                conditions.day_forecast(settings, forecast, d, windows[i]) if d >= site.today() else None
                for i, d in enumerate(dates)
            ],
            "changes": changes,
            # A finished week's review (docs/design/screens/week-review.html).
            "review": reviewed,
            # The week's target after the hours rules' changes, for the header.
            "target_hours": None if week.paused else adjusted_week(week, edits).hours,
            "show_planner_details": settings.show_planner_details,
            # Week ⋯ → Let the planner rearrange this week: only with a keep on a day still open (MAZ-474).
            "can_rearrange": not is_past(week, site.today()) and edits.can_rearrange(first_open),
            # Week ⋯ → Reset this week…, and its confirmation (?confirm=reset): what it clears.
            "can_reset": (can_reset := resettable(site.store, week, site.today(), site.now())),
            "resetting": reset_confirmation(site, week) if can_reset and params.get("confirm") == "reset" else None,
            # The athlete's own calendars: the events that can be hidden, the hidden ones, and what changed.
            "hideable": (hideable := {} if is_past(week, site.today()) else calendar_view.hideable(edits, *open_now)),
            "hidden_events": calendar_view.hidden_rows(edits, *open_now),
            "calendar_rows": calendar_view.change_rows(edits, *open_now),
            "calendar_events": calendar_view.event_rows(settings, edits, monday, hideable),
            "folded_events": lambda start, end: calendar_view.outside(schedule, start, end),
            "breaking": break_card(site, settings, week, edits, schedule, actuals, params, breaking),
            "break_back": monday.isoformat(),
            "break_page": f"/week/{monday.isoformat()}",
            "window_changes": [
                *window_changes(settings, monday, edits, schedule),
                *hours_form.change_rows(usual, edits, schedule),
            ],
            # Opening hours for this week (docs/design/screens/week-hours.html): whether the week's ⋯ offers them
            # (in Edit times), what each changed day says, and the rows under Other activities this week.
            "can_hours": planned and not is_past(week, site.today()) and bool(hours_form.places(usual)),
            "hours_tags": hours_form.day_tags(usual, edits),
            "hours_rows": hours_form.other_rows(usual, edits),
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
            "activity_rows": activity_rows(settings, edits, monday),
            "activities_changed": edits.activities is not None,
            "activities": settings.activities,
            "blocked": edits.blocked,
            # Across seasons: the first week of one follows the last of the season before.
            "prev": monday - timedelta(days=7) if season_with(site.store, monday - timedelta(days=7)) else None,
            "next": monday + timedelta(days=7) if season_with(site.store, monday + timedelta(days=7)) else None,
            "today": site.today(),
            "moved_indoors": lambda p: moved_indoors(settings, schedule, p),
            "is_placement": lambda x: isinstance(x, Placement),
            "is_fixed": lambda x: isinstance(x, FixedEvent),
            "actuals": actuals,
            "tracked": site.store.tracked_from() is not None,
            # Workouts go to the watch only through intervals.icu: Apply says they're updated only then.
            "sends_workouts": send_workouts.connected(site.store),
            "unplanned_list": unplanned_list,
            "sport_minutes": sport_minutes(schedule),
            "card_info": lambda p: week_card(settings, p),
            "commute": settings.commute,
            "commute_skipped": edits.skipped_sessions(),
            "cv": commute_view,
            "no_commute": lambda d: commute_view.no_commute(settings, d),
            # Sessions a rule made easier carry the outline every change by the app has.
            "overfull": None
            if is_past(week, site.today()) or week.paused
            else overfull(schedule, adjusted_week(week, edits)),
            # An other activity that left no day for a long session, or is hard the day before the race: Skip.
            "skips": [] if is_past(week, site.today()) else activity_skips(settings, edits, schedule),
            # A trip that leaves days with no window: the banner points at its Change, where Restore is.
            "trip_without_windows": next((a.days[0] for a in edits.away if no_window_days(settings, edits, a)), None),
            "made_easier": {c.session for c in edits.active(ChangeKind.EASIER) if c.session},
            "next_session": next_session(
                schedule,
                actuals,
                (site.today() - monday).days,
                today_page.minute_now(settings, site.today(), site.now(), athlete_zone(site.store, site.now())),
            ),
            "day_title": today_page.day_label,
            "week_dates": week_dates(dates[0], dates[6], site.today().year),
            "week_dates_short": week_dates(dates[0], dates[6], site.today().year, "%b"),
            "this_week": monday_of(site.today()),
            "hm": hours_minutes,
            "activity_name": activity_name,
            "link_key": links.activity_key,
            "applied_rows": [
                {**r, "why": asked.say(r["why"], r["draft"] in through_agent)}
                for r in drafts.applied_rows(settings, edits, schedule)
            ],
            # A session the athlete adds is on the calendar with Remove; one an agent added is a row here too.
            "added_rows": [
                {"id": a.id, "what": f"{a.name} added on {DAY_FULL[a.weekday]}", "why": asked.say(None, True)}
                for a in edits.added
                if asked.added_name(monday, a.id) in through_agent
            ],
            # Your call (docs/design/screens/decisions.html): the decisions waiting, the sessions they are about,
            # the athlete's answers with Undo, and the one open in its sheet (?decide=).
            **decision_context(schedule, edits, first_open, params, is_past(week, site.today()), can_reset),
            # Add a session on top of the plan (docs/design/screens/week-add-session.html): each open day's free
            # time, for the calendar's targets, and the dialog (?add=).
            **adding_context(site, settings, week, schedule, windows, first_open, params, planned, add_error),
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
            "strip": week_phone.strip(schedule, actuals, dates, site.today(), first_open),
            "hours_bar": week_phone.hours_bar(schedule, actuals, sport_minutes(schedule)),
            "fold": lambda d: week_phone.fold(schedule, actuals, d),
            "day_ids": week_phone.DAY_IDS,
            "draft_free": lambda d, name: False,
            "not_saved": rejected.message if rejected and not (rejected.field and rejected.forms) else None,
            "notice": WEEK_NOTICES.get(params.get("notice", "")),
            # A finished week is a record: no Undo, Remove or day edits on it (`open_week_of`).
            "finished": is_past(week, site.today()),
            **draft_context,
        },
    )
    if timing is not None and posted is not None:
        response.status_code = 400 if rejected else 200
        return response
    if rejected is None:
        if breaking is not None or add_error is not None:
            response.status_code = 400
        return response
    page = response.body.decode()
    if rejected.forms and f'id="{rejected.forms[0]}"' not in page:
        # The form isn't on the page (a day that is over has no editor): the error goes at the top.
        return render_week(site, request, monday, params, WeekRejected(rejected.message), posted)
    problem = form_refill.Problem(rejected.message, rejected.field) if rejected.field else None
    for i, form_id in enumerate(rejected.forms):
        # The editor is on the page twice (desktop and phone): each copy has its own error.
        error_id = form_refill.ERROR_ID if i == 0 else f"{form_id}-error"
        page = form_refill.refill(page, form_id, posted or {}, problem, error_id=error_id)
    return HTMLResponse(page, status_code=400)


def app_changes(
    store: Store, settings: Settings, week: Week, schedule: Schedule, edits, weeks: list[Week]
) -> list[adaptation.Row]:
    """The changes the app made to the week (`adaptation.rows`), each saying so when it was asked for through an
    agent."""
    rows = adaptation.rows(
        week,
        schedule,
        edits,
        conditions.reason_icon,
        settings.strength_fixed,
        adaptation.postponed_later(week, schedule, edits, weeks, store.edits(week.start + timedelta(days=7))),
        run_resume(settings, week.start),
        next((p for p in settings.priorities if p.holds(week.start)), None),
    )
    names = asked.names(store)
    return [replace(r, why=asked.say(r.why, r.undo in names)) if r.undo in names else r for r in rows]


def break_card(site: Site, settings, week: Week, edits, schedule: Schedule, actuals, params, refused) -> dict:
    """Days off ill or injured on this week and the next: their card and forms, and whether the ⋯ menu offers them."""
    today = site.today()
    near = monday_of(today) <= week.start <= monday_of(today) + timedelta(days=7) or week.paused
    now = week.start == monday_of(today)
    off = breaks.trained(settings, week.start, [(u.day, u.activity.sport) for u in actuals.unplanned], today)
    status = (
        break_view.status(settings, today, off, asked.names(site.store)) if near and not is_past(week, today) else None
    )
    return {
        "status": status,
        "can_start": now and break_view.can_start(settings, today),
        "form": break_view.form(settings, today, params.get("break")) if near else None,
        "activities": break_view.activities(site.store, today, site.now(), week.start) if status else [],
        "came_off": break_view.came_off(settings, week.start, edits, schedule) if status else [],
        **(refused or {}),
    }


def link_panel(site: Site, settings: Settings, schedule: Schedule, actuals, params) -> dict | None:
    """Link to a planned session… for the activity ``?link=`` names (docs/design/screens/week.html: link): the
    week's sessions, the ones not done first."""
    key = links.parse_key(params.get("link") or "")
    activity = site.store.activity(*key) if key else None
    if activity is None or not links.in_week(activity, schedule.week_start, settings.zone()):
        return None
    current = site.store.links(schedule.week_start).get(key)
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


def opens_at(site: Site, settings: Settings, week: Week) -> int:
    """The first minute a move can start on today (0 on a week that hasn't started)."""
    return drafts.opens_at(week, site.today(), site.now().astimezone(athlete_zone(site.store, site.now())))


def draft_page(site: Site, settings, week, schedule, edits, windows, actuals, params) -> dict:
    """The draft week under the grid (if one is open), what can be dragged where, and Move…"""
    now = site.today()
    found = drafts.current(site.store, week, now, site.now())
    first_open = drafts.first_open_day(week, now)
    opens = opens_at(site, settings, week)
    out: dict = {}
    active = schedule
    active_edits = edits
    if found is not None:
        draft, draft_schedule = found
        active, active_edits = draft_schedule, drafts.draft_edits(settings, edits, draft)
        stays = drafts.done_sessions(site.store, draft_schedule, now) | {k.session for k in edits.keep}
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
        week_hours = hour_grid(site, settings, edits, windows, schedule, actuals, first_open).bands
        view["hours_grid"] = hour_grid(
            site,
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
    done = drafts.done_sessions(site.store, active, now)
    things = drafts.movables(settings, active, active_edits, found[0] if found else None, first_open, done)
    gap = settings.changeover_minutes
    held = drafts.holds(site.store, week, now, active, found[0] if found else None)
    drag = {}
    for key, thing in things.items():
        found_targets = drafts.targets(settings, active, windows, thing, first_open, gap, opens, edits.away_map(), held)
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
                        {"p": sl.position, "label": sl.label, "times": sl.times, "light": sl.light} for sl in t.slots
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
            # Not this week (`draft.skip_session`): in the week, not a draft.
            out["acting"]["skip"] = f"/week/{week.start.isoformat()}/sessions/{p.session.id}/skip"
            out["acting"]["skip_words"] = skip_words(p.session)
        if p is not None and site.store.tracked_from() is not None and week.start + timedelta(days=p.day) <= now:
            # Done another way: link it to what was done (`links`), or unlink it.
            base = f"/session/{week.start.isoformat()}/{p.session.id}"
            out["acting"]["link"] = f"{base}?link=1&from=week#link"
            if actuals.session(p).linked:
                out["acting"]["unlink"] = f"{base}/unlink"
    elif acting and acting.startswith("c:") and found is None:
        # An event from the athlete's calendar: Hide, here only (`calendar_sync.hide`).
        event = calendar_view.hideable(edits, first_open, opens).get(acting[2:])
        if event is not None:
            i = event["item"]
            out["acting"] = {
                "key": acting,
                "name": i.title,
                "day": i.weekday,
                "sport": "other",
                "icon": "other" if i.activity else "blocked",
                "hard": i.hard,
                "line": f"{i.when} · from {i.source}",
                "href": None,
                "hide": event,
            }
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


def adding_context(site: Site, settings, week: Week, schedule, windows, first_open: int, params, planned, error):
    """Add a session: where the calendar takes one (`add_session.free_by_day`), and the dialog ``?add=`` opens, with
    why the last one posted was refused."""
    mine = added_sessions(site.store, week.start, settings)
    by_sport: dict[str, int] = {}
    for p in mine:
        by_sport[p.session.sport.value] = by_sport.get(p.session.sport.value, 0) + p.minutes
    shown = {
        "added_placements": {p.session.id: p for p in mine},
        "added_sports": [(s, SPORT_LABELS[s], m) for s, m in by_sport.items()],
    }
    if not planned or is_past(week, site.today()) or week.paused:
        return {**shown, "free_time": {}, "adding": None}
    opens = opens_at(site, settings, week)
    out = {
        **shown,
        "free_time": add_session.free_by_day(schedule, windows, first_open, opens),
        "adding": add_session.context(settings, week, schedule, windows, first_open, opens, params),
    }
    if out["adding"] is not None:
        out["adding"]["error"] = error
    return out


def reset_confirmation(site: Site, week: Week) -> list[str]:
    """What Reset this week clears, a line each."""
    edits, after = reset_edits(site.store, week, site.today(), site.now())
    row = site.store.draft(week.start)
    return decisions_view.reset_lines(edits, after, len(row[0].moves) if row else 0)


def decision_context(schedule, edits, first_open: int, params, finished: bool, can_reset: bool) -> dict:
    waiting = [] if finished else decisions.open_decisions(schedule, first_open)
    sid = params.get("decide")
    return {
        "decisions": waiting,
        "asking": {d.session for d in waiting if not d.dropped},
        "chose": decisions_view.chosen(edits),
        "choice_rows": decisions_view.choice_rows(edits, changed_since_reset=can_reset),
        "deciding": next((d for d in waiting if d.session == sid), None),
    }
