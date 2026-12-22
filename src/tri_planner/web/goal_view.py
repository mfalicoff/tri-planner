"""The Season page's race estimate and goal: times per leg, against the goal, and how the thresholds moved."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Protocol

from ..plan import (
    Phase,
    Sport,
    Week,
)
from ..races import (
    IMPROVEMENT,
    GoalCheck,
    LegGoal,
    RaceType,
    bike_watts,
    estimate,
    format_goal,
    format_km,
    goal_check,
    leg_targets,
    total_kg,
)
from ..settings import (
    DistanceUnit,
    Settings,
    threshold_records,
)
from ..zones import format_pace, run_pace_shown, run_pace_unit, swim_pace_text
from .thresholds_form import RECORDED_FIELDS, thresholds_test
from .words import join_words


class _LegPace(Protocol):
    """A leg's pace as an estimate (`races.LegEstimate`) or a goal target (`races.LegTarget`) holds it."""

    swim_pace_s_per_100m: float | None
    watts: float | None
    speed_kmh: float | None
    run_pace_s_per_km: float | None


def _leg_pace(settings: Settings, leg: _LegPace) -> str:
    """A leg's pace as the Season page writes it: /100 m, watts and speed (or speed alone), or the run pace."""
    if leg.swim_pace_s_per_100m is not None:
        return swim_pace_text(settings, leg.swim_pace_s_per_100m)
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
        known.append(f"swim CSS {swim_pace_text(settings, settings.swim_css_s_per_100m)}")
    if settings.ftp_w:
        known.append(f"bike FTP {settings.ftp_w} W")
    if settings.run_threshold_s_per_km:
        run = run_pace_shown(settings, settings.run_threshold_s_per_km)
        known.append(f"run threshold {format_pace(run)} {run_pace_unit(settings)}")
    effort = race.effort
    assumes = []
    if settings.swim_css_s_per_100m:
        assumes.append(f"the swim at CSS + {round(settings.pool.pace_shown(effort.swim_css_plus_s), 1):g} s")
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
        "goal_detail": any(r["behind"] for r in rows) or bool(goal["short_legs"]),
        "rows": rows,
        "total": format_goal(total),
        "km": format_km(race.km, settings.miles),
        "goal": format_goal(settings.goal_seconds, short=True) if settings.goal_seconds else "",
        "badge": badge,
        "known": ", ".join(known),
        "source": f" after week {tested.number}'s tests" if tested else "",
        "assumes": join_words(assumes),
        "missing": join_words(missing),
        "missing_count": len(missing),
        **goal,
    }


def goal_view(settings: Settings, race: RaceType, weeks: list[Week], today: date, check: GoalCheck | None) -> dict:
    """What the race estimate says about the goal: the race-pace targets, the sport the split moves toward, the
    legs that fall short of their share, a realistic goal when the whole race does too or else the legs that make up
    for it, the assumptions behind that, and the estimate at each test week."""
    if check is None:
        return {
            "targets": "",
            "emphasis": "",
            "short_legs": [],
            "made_up": "",
            "realistic": "",
            "improvement": "",
            "trend": [],
        }
    targets = [
        f"{t.leg.name.lower()} {pace}" for t in leg_targets(race, settings, check) if (pace := _leg_pace(settings, t))
    ]
    sport = check.emphasis
    emphasis = ""
    if sport is not None and sport.value not in settings.weaker_sports and race.own_split(settings) is None:
        emphasis = f"The {sport.value} is furthest behind its goal, so it gets more of the week."
    short = [_short_leg(settings, race, g, check) for g in check.short_legs]
    return {
        "targets": join_words(targets),
        "emphasis": emphasis,
        "short_legs": short,
        "made_up": _made_up(check) if short and not check.out_of_reach else "",
        "realistic": format_goal(check.realistic_seconds, short=True) if check.out_of_reach else "",
        "improvement": _improvement_words(),
        "trend": goal_trend(settings, race, weeks, today),
    }


def _made_up(check: GoalCheck) -> str:
    """Which legs fall short and which make up for them, when the whole race can still meet the goal."""
    spare = join_words([g.leg.name.lower() for g in check.spare_legs])
    short = join_words([g.leg.name.lower() for g in check.short_legs])
    if len(check.short_legs) == 1:
        return f"The {short} falls short of its share of the goal, but the {spare} can make up for it."
    return f"The {short} fall short of their share of the goal, but the {spare} can make up for them."


def _short_leg(settings: Settings, race: RaceType, g: LegGoal, check: GoalCheck) -> str:
    """Why one leg falls short of its share of the goal: the threshold it needs by race day and the one it can reach."""
    effort, km, reached = race.effort, g.leg.km, check.reached
    weeks = f"{check.weeks_left} {'week' if check.weeks_left == 1 else 'weeks'}"
    start = f"The {g.leg.name.lower()} goal of {format_goal(g.goal_seconds)} needs"
    if g.leg.sport is Sport.SWIM:
        need = g.goal_seconds / (km * 10) - effort.swim_css_plus_s
        now, best = settings.swim_css_s_per_100m or 0, reached.swim_css_s_per_100m or 0
        shown = settings.pool.pace_shown
        return (
            f"{start} a CSS of {swim_pace_text(settings, need)} by race day; "
            f"{format_pace(shown(now))} can reasonably reach about {format_pace(shown(best))} in the {weeks} left."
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
