"""What the race-day plan page shows (docs/design/screens/race-day.html): each leg's target and time, the weather and
what it changes, the fuelling timeline, the transitions and the checklist.

Nothing is worked out anew here: the targets are the race estimate's and the goal's (`races.py`), the food and drink
`nutrition.py`'s for the race as the day's session, the same as Today's race card. What isn't known is said, with
where to set it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ..core.breaks import estimate_day
from ..core.settings import Settings
from ..planning.course import conditions
from ..planning.races import (
    RIDER_KG,
    LegEstimate,
    RaceType,
    detrained,
    estimate,
    format_goal,
    format_km,
    goal_check,
    leg_conditions,
    total_kg,
)
from ..planning.sessions import Intensity, Sport, Week, monday_of
from ..sources import race_forecast
from ..sources.race_forecast import RaceForecast
from ..storage import race_plan_saved
from ..storage.race_plan_saved import Saved
from ..storage.store import Store
from ..training import nutrition, race_plan
from ..training.nutrition import body_weight
from .break_view import race_notes
from .goal_view import _against_goal as against_goal
from .goal_view import _leg_pace as leg_pace
from .today import long_date
from .units import course_measures
from .words import join_words

THRESHOLD_NAMES = {Sport.SWIM: "swim CSS", Sport.BIKE: "FTP", Sport.RUN: "run threshold"}


@dataclass(frozen=True)
class Step:
    """One row of the fuelling timeline."""

    when: str  # "Friday, June 11", "7:38–10:20", or "2 days before"
    title: str
    icon: str
    headline: str
    detail: str = ""
    sport: str = ""


@dataclass(frozen=True)
class Missing:
    """Something not set that changes the page, and where to set it."""

    text: str
    href: str
    link: str


def leg_targets(race: RaceType, settings: Settings, weeks: list[Week], today: date) -> list[LegEstimate]:
    """Each leg's time and the pace or power that gives it on the race's course and in its weather. ``settings`` hold
    that weather.

    Without a goal, the race estimate. With one, the same times as the race-pace targets (`races.LegGoal`): the goal's
    share, the estimate when the thresholds are already faster, and never faster than they can reach."""
    legs = estimate(race, detrained(settings, estimate_day(settings, today))).legs
    check = goal_check(race, settings, weeks, today)
    if check is None:
        return legs
    return [
        now if g.target_seconds == now.seconds and now.from_threshold else _at_goal(g.leg, g.target_seconds, settings)
        for g, now in zip(check.legs, legs, strict=True)
    ]


def _at_goal(leg, seconds: int, settings: Settings) -> LegEstimate:
    if leg.sport is Sport.SWIM:
        return LegEstimate(leg, seconds, swim_pace_s_per_100m=seconds / (leg.km * 10))
    if leg.sport is Sport.BIKE:
        speed = leg.km * 1000 / seconds
        watts = None
        if settings.ftp_w:
            on = leg_conditions(leg, settings)
            watts = on.bike_watts(speed, total_kg(settings)) * (1 - on.weather.heat_loss)
        return LegEstimate(leg, seconds, watts=watts, speed_kmh=speed * 3.6)
    if leg.sport is Sport.RUN:
        return LegEstimate(leg, seconds, run_pace_s_per_km=seconds / leg.km)
    return LegEstimate(leg, seconds)


def _targets(race: RaceType, settings: Settings, weeks: list[Week], today: date, start: time | None) -> dict:
    legs = leg_targets(race, settings, weeks, today)
    check = goal_check(race, settings, weeks, today)
    goals = [g.goal_seconds for g in check.legs] if check else [None] * len(legs)
    clocks = race_plan.leg_clocks([(t.leg, t.seconds) for t in legs], start)
    rows = [
        {
            "name": t.leg.name,
            "sport": t.leg.sport.value if t.leg.sport else None,
            "distance": format_km(t.leg.km, settings.miles) if t.leg.sport else "",
            "pace": leg_pace(settings, t) or ("Typical" if t.leg.sport else ""),
            "time": format_goal(t.seconds),
            "goal": format_goal(goal),
            "clock": f"{a}–{b}" if a else "",
        }
        for t, goal, (a, b) in zip(legs, goals, clocks, strict=True)
    ]
    total = sum(t.seconds for t in legs)
    missing = [
        THRESHOLD_NAMES[t.leg.sport] for t in estimate(race, settings).legs if t.leg.sport and not t.from_threshold
    ]
    goal = settings.goal_seconds
    if not goal:
        note = "No goal time set, so these come from the race estimate."
    elif len(missing) == len(race.sports):
        note = "These are your goal's share for each leg."
    elif total > goal:
        note = (
            f"Your thresholds point to {format_goal(total)}, slower than your goal of {format_goal(goal, short=True)}. "
            "The targets are what they can hold."
        )
    else:
        note = "These are what your thresholds can hold, at the effort of your race-pace sessions."
    return {
        "legs": legs,
        "rows": rows,
        "total": format_goal(total),
        "goal": format_goal(goal, short=True) if goal else "",
        "badge": against_goal(total, goal) if goal else None,
        "finish": clocks[-1][1] if start else "",
        "note": note,
        "missing_thresholds": missing,
    }


def _weather(store: Store, settings: Settings, today: date, now: datetime, forecast: RaceForecast | None) -> dict:
    """The forecast, or the typical weather from Settings, or why there is neither; ``hot`` for the fluids."""
    measures = course_measures(settings)
    heat, wind = measures["temperature"], measures["wind"]
    expected = conditions((forecast.on(settings) if forecast else settings).course)
    parts = []
    if expected.temperature_c is not None:
        parts.append(f"{heat.show(expected.temperature_c)} {heat.unit}")
    if forecast and forecast.feels_c is not None:
        parts.append(f"feels like up to {heat.show(forecast.feels_c)} {heat.unit}")
    if expected.humidity_percent is not None:
        parts.append(f"{measures['humidity'].show(expected.humidity_percent)}% humidity")
    if expected.wind_kmh is not None:
        parts.append(f"wind {wind.show(expected.wind_kmh)} {wind.unit}")
    limit = settings.weather.heat_feels_c
    hot = forecast.hot(settings) if forecast else expected.temperature_c is not None and expected.temperature_c >= limit
    place = settings.course.place if settings.course else None
    link = False
    if forecast:
        source = f"Forecast, averaged over {forecast.hours}"
        start = race_plan_saved.load(store, settings.race_date).start
        why = ""
        if start and start.hour != forecast.first_hour:
            why = "The next forecast, within 3 hours, follows your start time."
    else:
        source = "Typical for the day, from Settings" if parts else "No forecast yet"
        opens = settings.race_date - timedelta(days=race_forecast.DAYS)
        if place is None:
            why, link = "Set where the race is to get its forecast from 7 days before.", True
        elif today > settings.race_date:
            why = "The race is over."
        elif today < opens:
            why = f"The forecast comes from {long_date(opens)}."
        else:
            why = "The forecast updates every 3 hours and hasn't come in yet."
    return {
        "line": " · ".join(parts),
        "source": source,
        "why": why,
        "set_place": link,
        "known": expected.temperature_c is not None,
        "hot": hot,
        "limit": f"{heat.show(limit)} {heat.unit}",
    }


def _drink_effect(weather: dict, fuel: nutrition.SessionFuelling, usual: nutrition.SessionFuelling) -> str:
    """What the weather changes in what to drink."""
    range_, before = (f"{nutrition.span(f.fluid_ml_per_hour)} ml an hour" for f in (fuel, usual))
    if not weather["known"]:
        return f"Without a temperature the plan is for a cool day: {before}. In heat you need more."
    if not weather["hot"]:
        return f"Under your heat limit of {weather['limit']}, so drink the usual {before}."
    salt = f", with {nutrition.span(fuel.sodium_mg_per_hour)} mg of sodium an hour" if fuel.sodium_mg_per_hour else ""
    if fuel.personal_fluid:
        return f"Over your heat limit of {weather['limit']}. Your sweat test still sets the range: {range_}{salt}."
    return f"Over your heat limit of {weather['limit']}: drink {range_} instead of {before}{salt}."


def _amount(per_hour: tuple[int, int], seconds: int, step: int) -> tuple[int, int]:
    low, high = (int(round(x * seconds / 3600 / step) * step) for x in per_hour)
    return low, high


def _litres(ml: tuple[int, int]) -> str:
    return nutrition.span((ml[0] / 1000, ml[1] / 1000), "%.1f")


def _leg_step(leg: LegEstimate, fuel: nutrition.SessionFuelling, when: str, first: bool) -> Step:
    """What to eat and drink on one leg: the race's figures per hour, and what they come to over the leg."""
    sport = leg.leg.sport
    where = f"on the {leg.leg.name.lower()}"
    if sport is Sport.SWIM:
        return Step(when, leg.leg.name, "swim", "Nothing to take", "Eating and drinking start after it.", sport.value)
    drink = _amount(fuel.fluid_ml_per_hour, leg.seconds, 50)
    details = [f"Drink {nutrition.span(fuel.fluid_ml_per_hour)} ml an hour, {_litres(drink)} L in all."]
    if fuel.sodium_mg_per_hour:
        salt = _amount(fuel.sodium_mg_per_hour, leg.seconds, 50)
        details.append(
            f"Sodium {nutrition.span(fuel.sodium_mg_per_hour)} mg an hour, {nutrition.span(salt)} mg in all, from "
            "drinks or salt tabs."
        )
    if fuel.carbs_per_hour_g is None:
        headline = "Water is enough"
    else:
        carbs = _amount(fuel.carbs_per_hour_g, leg.seconds, 5)
        headline = f"{nutrition.span(carbs)} g carbohydrate {where}"
        eat = f"{nutrition.span(fuel.carbs_per_hour_g)} g an hour"
        eat += f", from the first {nutrition.START_FUELLING_BY_MINUTES} minutes." if first else "."
        details.insert(0, eat)
    return Step(when, leg.leg.name, sport.value, headline, " ".join(details), sport.value)


def _training(store: Store, settings: Settings, minutes: int) -> dict[date, list[nutrition.Training]]:
    """Each planned day's training with the race of ``minutes`` on its day, solved into its week or not yet."""
    race = nutrition.Training(settings.race_name, "race", minutes, Intensity.HARD, long=True, race=True)
    return {**nutrition.training_by_day(store.schedules().values()), settings.race_date: [race]}


def _day_step(
    training: dict[date, list[nutrition.Training]],
    raised_weeks: set[date],
    settings: Settings,
    day: date,
    weight: float | None,
    before: int,
) -> Step:
    """One of the days before the race: its carbohydrate, as Nutrition and Today have it."""
    raised = monday_of(day) in raised_weeks
    # Without a weight only the grams per kg are used.
    t = nutrition.day_targets(training, day, weight or RIDER_KG, settings, raised)
    title = "The day before" if before == 1 else f"{before} days before"
    amount = f"{nutrition.span(t.carbs_g)} g carbohydrate" if weight else f"{t.carbs_per_kg} of carbohydrate"
    loading = t.band is nutrition.LOADING
    what = "Carbohydrate loading" if loading else "No loading needed: the race is short enough. Eat as usual"
    return Step(long_date(day), title, "nutrition", amount, f"{what}{f', {t.carbs_per_kg}' if weight else ''}.")


def _morning(settings: Settings, weight: float | None, start: time | None) -> Step:
    per_kg = f"{nutrition.span(nutrition.PRE_RACE_G_PER_KG, '%g')} g per kg"
    amount = f"{nutrition.span(nutrition.pre_race_g(weight))} g carbohydrate" if weight else f"{per_kg} of carbohydrate"
    when = "1–4 h before the start"
    if start:
        when = f"{race_plan.clock(start, -4 * 3600)} to {race_plan.clock(start, -3600)}"
    detail = f"{f'{per_kg}, ' if weight else ''}1–4 h before the start: less the closer you eat to it. "
    detail = detail[0].upper() + detail[1:] + "Eat what you have practised before long sessions."
    return Step(when, "Race morning", "clock", amount, detail)


def _missing(settings: Settings, thresholds: list[str], weight: float | None) -> list[Missing]:
    found = []
    if thresholds:
        one = len(thresholds) == 1
        verb, those = ("isn't", "that leg is") if one else ("aren't", "those legs are")
        who = f"Your {join_words(thresholds)} {verb} set, so {those}"
        what = "at the goal's share, with no test to back it" if settings.goal_seconds else "at a typical time"
        found.append(Missing(f"{who} {what}.", "/settings/thresholds", "Set your thresholds"))
    if weight is None:
        text = "Your body weight isn't set, so food is per kg of body weight"
        if settings.ftp_w:
            text += f", and the bike's speed assumes {settings.weight_shown(RIDER_KG):.0f} {settings.weight_unit}"
        found.append(Missing(f"{text}.", "/settings/location", "Set your weight"))
    return found


def page(store: Store, race: RaceType, weeks: list[Week], today: date, now: datetime) -> dict:
    """Everything the page shows, but the lists being edited."""
    planned = store.settings()
    saved: Saved = race_plan_saved.load(store, planned.race_date)
    forecast = race_forecast.current(store, planned, today, now)
    settings = forecast.on(planned) if forecast else planned
    weight = body_weight(store, planned, today)
    targets = _targets(race, settings, weeks, today, saved.start)
    weather = _weather(store, planned, today, now, forecast)

    # The race's length as the rest of the app counts it: loading and the figures per hour are then the same as on
    # Today and Nutrition. What a leg comes to follows the leg's own time.
    minutes = race.race_minutes(planned.goal_seconds)
    fuel = nutrition.session_fuelling(minutes, weight, planned, weather["hot"])
    usual = nutrition.session_fuelling(minutes, weight, planned)
    weather["drink"] = _drink_effect(weather, fuel, usual)

    training, raised = _training(store, planned, minutes), nutrition.raised_weeks(store)
    long = minutes > nutrition.LOADING_FROM_MINUTES
    steps = [
        _day_step(training, raised, planned, planned.race_date - timedelta(days=n), weight, n)
        for n in range(nutrition.LOADING_DAYS if long else 1, 0, -1)
    ]
    steps.append(_morning(planned, weight, saved.start))
    first = True
    for leg, row in zip(targets["legs"], targets["rows"], strict=True):
        if leg.leg.sport is None:
            continue
        steps.append(_leg_step(leg, fuel, row["clock"] or f"About {row['time']}", first))
        first = first and leg.leg.sport is Sport.SWIM

    missing = _missing(planned, targets["missing_thresholds"], weight)

    return {
        "settings": planned,
        "saved": saved,
        "start": f"{saved.start:%H:%M}" if saved.start else "",
        "date": f"{long_date(planned.race_date)}, {planned.race_date.year}",
        "km": format_km(race.km, planned.miles),
        "targets": targets,
        "time_off": race_notes(planned, today),
        "weather": weather,
        "steps": steps,
        "mix": bool(fuel.carbs_per_hour_g and fuel.carbs_per_hour_g[1] > 60),
        "sweat_test": fuel.personal_fluid,
        "missing": missing,
        "transitions": race_plan.transitions(race, saved),
        "checklist": race_plan.checklist(race, saved),
        "ticked": set(saved.ticked),
        "tick_key": race_plan.tick_key,
    }
