"""Days off ill or injured on Today and the Week page: what the card says while they are on and while easing back in,
its forms to start and end them, and what came off the week. The rules are in `breaks.py` and `service.start_break`."""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, datetime, timedelta

from ..core import breaks
from ..core.settings import BREAK_SPORTS, DAY_FULL, DAY_NAMES, ActivityIntensity, BreakKind, Settings, TrainingBreak
from ..core.wording import format_clock
from ..planning.plan import week_for
from ..planning.planner import WeekEdits
from ..planning.races import detrained
from ..planning.sessions import monday_of
from ..planning.week_types import FixedKind, Schedule
from ..replanning import asked
from ..replanning.service import not_easy_ahead
from ..storage.store import Store
from .words import join_words, lower_first

# Information, not medical advice: the signs a consensus statement on infections in athletes says to stop and see a
# doctor for (docs/training-science.md, "Days off ill or injured").
SEE_A_DOCTOR = {
    BreakKind.ILL: (
        "See a doctor about a fever, chest pain, a racing heart or trouble breathing, or if you aren't better after "
        "about a week."
    ),
    BreakKind.INJURED: "See a doctor or a physiotherapist if it hurts at rest, is swollen or isn't getting better.",
}
STOP_AGAIN = {
    BreakKind.ILL: "Stop if symptoms come back during a session or in the day after it, and see a doctor.",
    BreakKind.INJURED: "Stop if the pain comes back, and have it looked at.",
}
SPORT_WORDS = {"swim": "swimming", "bike": "cycling", "run": "running", "strength": "strength"}
# How near the race a break or its return has to be for the card to say so.
RACE_NEAR_DAYS = 14


def _day(day: date) -> str:
    return f"{day:%A}, {day:%B} {day.day}"


def can_start(settings: Settings, today: date) -> bool:
    b = breaks.current(settings, today)
    return settings.plan_start <= today <= settings.race_date and (b is None or b.end is not None and b.end <= today)


def status(settings: Settings, today: date, trained: bool = False, through_agent: Collection[str] = ()) -> dict | None:
    """The card while days off are on, or while easing back in after them. ``trained``: something synced on a day
    off. ``through_agent``: the breaks asked for through an agent (`asked.names`)."""
    b = breaks.current(settings, today)
    if b is None:
        return None
    back, full, easy = breaks.back(b), breaks.full_from(settings, b), breaks.easy_until(settings, b)
    kind = "ill" if b.kind is BreakKind.ILL else "injured"
    whole = set(b.sports) == set(BREAK_SPORTS)
    what = "Training" if whole else join_words([SPORT_WORDS[s] for s in b.sports])
    what = what[0].upper() + what[1:]
    lines = []
    if today < back:
        title = f"Off {kind} since {b.start:%B} {b.start.day}"
        tag = f"Day {(today - b.start).days + 1}"
        rest = "" if whole else " The rest of your training goes on."
        lines.append(f"{what} {'is' if len(b.sports) == 1 or whole else 'are'} off.{rest}")
        lines.append("Nothing is made up later, and these days don't count as missed.")
        if b.end is None:
            lines.append(
                f"The plan takes you as back on {_day(back)} until you say otherwise, and eases in from there."
            )
        else:
            lines.append(f"You're back on {_day(back)}, easing in until {_day(full)}.")
        if trained:
            lines.append("You trained on a day off. If you're back, say so and the plan starts again.")
        doctor = SEE_A_DOCTOR[b.kind]
    else:
        last = full - timedelta(days=1)
        title = f"Easing back in until {last:%B} {last.day}"
        tag = f"Day {(today - back).days + 1} back"
        share = round(breaks.level(settings, b, today) * 100)
        after = f" {what} only: the rest of your plan is as usual." if not whole else ""
        if today < easy:
            lines.append(
                f"Easy sessions until {_day(easy - timedelta(days=1))}, about {share}% of your usual training."
            )
        else:
            lines.append(f"About {share}% of your usual training now, with harder sessions back in small doses.")
        lines[-1] += after
        lines.append(f"The full plan is on again from {_day(full)}. Nothing from the days off is made up.")
        doctor = STOP_AGAIN[b.kind]
    if (left := (settings.race_date - today).days) >= 0 and (settings.race_date - full).days < RACE_NEAR_DAYS:
        days = {0: "today", 1: "tomorrow"}.get(left, f"in {left} days")
        lines.append(f"Your race is {days}. Whether to start is your call; talk to a doctor if you aren't sure.")
    return {
        "open": b.end is None,
        "off": today < back,
        "whole": whole,
        "title": title,
        "tag": tag,
        "text": asked.say(" ".join(lines), b.end is None and b.id in through_agent),
        "doctor": doctor,
        "undo": "Undo" if b.end is None else "Undo: I'm still off",
        "can_start": can_start(settings, today),
    }


def activities(store: Store, today: date, now: datetime, week: date | None = None) -> list[dict]:
    """The card's lines on other activities that aren't easy on the return's easy days, each with what skips it, or
    hides one from the athlete's calendar (``event``): a week's own on the Week page (``week``), every one ahead on
    Today. They stay in the plan until the athlete skips or hides them."""
    settings = store.settings()
    b = breaks.current(settings, today)
    if b is None:
        return []
    last = breaks.easy_until(settings, b) - timedelta(days=1)
    mondays = [week] if week is not None else []
    if week is None:
        monday = monday_of(today)
        while monday <= last:
            mondays.append(monday)
            monday += timedelta(days=7)
    rows = []
    for monday in mondays:
        planned = week_for(settings, monday)
        for f in not_easy_ahead(store, planned, today, now) if planned is not None else []:
            day = monday + timedelta(days=f.day)
            if day == today:
                when, still = "tonight" if f.start.hour >= 17 else "today", "you're still"
            else:
                when = "tomorrow" if (day - today).days == 1 else f"on {_day(day)}"
                still = "you'll still be"
            theirs = bool(f.calendar)  # from the athlete's own calendar: it is hidden, not skipped
            how = "is hard" if f.intensity is ActivityIntensity.HARD else "isn't easy"
            rows.append(
                {
                    "text": f"{f.label} {when} {how}, and {still} easing back in. "
                    f"{'Hide' if theirs else 'Skip'} it, or play it easy.",
                    "label": f"Hide {f.label} on {DAY_FULL[f.day]}"
                    if theirs
                    else f"Skip the {lower_first(f.label)} on {DAY_FULL[f.day]}",
                    "event": f.calendar,
                    "week": monday.isoformat(),
                    "activity": f.activity,
                    "weekday": f.day,
                    "start": format_clock(f.start),
                }
            )
    return rows


def form(
    settings: Settings, today: date, which: str | None, posted: dict | None = None, error: str = ""
) -> dict | None:
    """The open form: ``start`` ("Ill or injured") or ``end`` ("I'm back"), with what was posted when refused."""
    posted = posted or {}
    b = breaks.current(settings, today)
    if which == "start" and can_start(settings, today):
        first = max(today - timedelta(days=breaks.MAX_BACK_DAYS), settings.plan_start)
        if b is not None:
            first = max(first, breaks.back(b))
        return {
            "which": "start",
            "kind": posted.get("kind", "ill"),
            "day": posted.get("day", today.isoformat()),
            "first": first.isoformat(),
            "last": today.isoformat(),
            "sports": [(s, SPORT_WORDS[s].capitalize(), s in posted.get("sports", [])) for s in BREAK_SPORTS],
            "error": error,
            "again": b is not None,
        }
    if which == "end" and b is not None and b.end is None:
        return {
            "which": "end",
            "day": posted.get("day", max(today, b.start + timedelta(days=1)).isoformat()),
            "first": (b.start + timedelta(days=1)).isoformat(),
            "last": (b.through + timedelta(days=1)).isoformat(),
            "error": error,
        }
    return None


def came_off(settings: Settings, monday: date, edits: WeekEdits, schedule: Schedule) -> list[str]:
    """The sessions and other activities days off took from the week as it was, by day ("Tue: Tempo or hills")."""
    stay = {p.session.id for p in schedule.placements}
    on = {(f.day, f.label) for f in schedule.fixed}
    # Skipped or hidden by the athlete, with its own row and Undo.
    skipped = {(c.weekday, c.name) for c in edits.choices if c.action == "skip_activity"}
    hidden = {i.key for i in edits.calendar_hidden}
    rows: dict[str, tuple[int, str]] = {}
    for paused in edits.paused:
        if not any(b.id == paused.break_id for b in settings.breaks):
            continue
        for p in paused.week.get("placements", []):
            if p["session"]["id"] not in stay:
                rows.setdefault(p["session"]["id"], (p["day"], p["session"]["name"]))
        for f in paused.week.get("fixed", []):
            if (f["day"], f["label"]) in skipped or f.get("calendar") in hidden:
                continue
            if f.get("kind") == FixedKind.ACTIVITY.value and (f["day"], f["label"]) not in on:
                rows.setdefault(f"{f['day']} {f['label']}", (f["day"], f["label"]))
    return [f"{DAY_NAMES[day]}: {name}" for day, name in sorted(rows.values())]


def estimate_note(settings: Settings, today: date) -> str:
    """The Season page's line on what the time off costs in the race estimate for now."""
    day = breaks.estimate_day(settings, today)
    lost = {s: breaks.deficit(settings, s, day) for s in ("swim", "bike", "run")}
    if detrained(settings, day) is settings or not any(lost.values()):
        return ""
    latest: TrainingBreak = max(settings.breaks, key=lambda b: b.start)
    n = breaks.days_off(settings, latest)
    return (
        f"Counts about {round(max(lost.values()) * 100) or 1}% of fitness lost to your time off, coming back by "
        f"{_day(breaks.back(latest) + timedelta(days=n))}. It is a guess from how long you were off: "
        "new test results replace it."
    )


def race_notes(settings: Settings, today: date) -> list[str]:
    """The race-day page's lines on days off ill or injured: that they are on, and what they cost its targets."""
    b = breaks.current(settings, today)
    notes = []
    if b is not None and today < breaks.back(b) and today <= settings.race_date:
        kind = "ill" if b.kind is BreakKind.ILL else "injured"
        notes.append(
            f"You're off {kind} since {b.start:%B} {b.start.day}. These targets are for if you start: whether to is "
            "your call, and talk to a doctor if you aren't sure."
        )
    return notes + [n for n in (estimate_note(settings, today),) if n]
