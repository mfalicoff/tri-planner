"""Nutrition: daily targets from the planned training, fuelling during sessions, energy balance and weight.

Every number is in the tables below, with its source in ``docs/training-science.md`` (Nutrition). The figures are
general sports-nutrition guidance, shown as information: never a diet, never medical advice. MacroFactor (or
whatever the athlete uses) stays in charge of calorie and weight goals; this module only checks that intake meets
the training's demands.

- **Daily targets**: carbohydrate in g per kg of body weight from the day's planned training, in the IOC and ACSM
  bands (``carb_band``: under 1 h, about 1 h, 1–4 h, over 4 h), with loading only before a race; a day holding a
  long session or a brick of 2.5 h or more is a long-session day (``LONG_DAY_MIN_MINUTES``), whose card says what
  the session takes during it; protein 1.6–2.0 g/kg.
  ``day_targets`` and ``fuelling_today`` are what the Today screen's Fuelling card shows.
- **During sessions**: ``session_fuelling`` gives carbohydrate per hour and in all, fluids per hour (personal
  when the athlete entered a sweat test), and sodium per hour in sessions over 2 h.
  ``workout_note`` is the same as one line, sent with the workout.
- **Energy balance**: intake against expenditure. MacroFactor's daily expenditure when the export has it,
  otherwise a resting estimate (with daily living) plus the training calories of synced activities.
- **Energy availability**, only with a body-fat percentage: (intake − training energy) per kg of fat-free mass.
  Under about 30 kcal/kg is a note, never a hard limit.
- **Weight**: MacroFactor's trend weight when present, otherwise a 7-day average of the weigh-ins, leaving out
  any more than 10% from their median (``OUTLIER_SHARE``). Never outside the body weights Settings accepts.

``page`` builds the Nutrition page (``docs/design/screens/nutrition.html``) and ``install`` adds its route.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from . import health_import
from .health_import import NutritionDay
from .plan import Intensity, Sport, monday_of
from .planner import ChangeKind, Rule
from .scheduler import FixedKind, Schedule
from .settings import AdaptationThresholds, FieldError, Settings, SweatTest
from .store import Activity, Store

# --- The table: every figure in one place (docs/training-science.md, Nutrition) -------------------------------


@dataclass(frozen=True)
class CarbBand:
    key: str
    low: float  # g per kg of body weight
    high: float
    label: str  # what kind of day it is


# The daily bands by the day's training (IOC consensus 2011, Burke et al.; ACSM, Academy and Dietitians of Canada
# position stand 2016, Thomas et al.): light, about 1 h, 1–3 h of moderate to high intensity, over 4 h.
REST = CarbBand("rest", 3, 5, "Rest or under 1 h of training")
MODERATE = CarbBand("moderate", 5, 7, "About 1 h of training")
HIGH = CarbBand("high", 6, 10, "1–4 h of training")
VERY_HIGH = CarbBand("very-high", 8, 12, "Over 4 h of training")
LOADING = CarbBand("loading", 10, 12, "Carbohydrate loading, the 2 days before a race over 90 min")

# A day with less training than this is a light day, whatever its intensity; up to MODERATE_MAX_MINUTES it is
# "about 1 h"; over VERY_HIGH_MIN_MINUTES it is the top band. Between, 1–3 h (and up to 4) is the high band.
REST_MAX_MINUTES = 60
MODERATE_MAX_MINUTES = 90
VERY_HIGH_MIN_MINUTES = 240
# A long session or brick of this length or more makes its day a long-session day: Today's card says so and what the
# session takes during it. Its band is still the day's minutes: the bands are per day of training, and loading up the
# day before is for races over 90 minutes (LOADING), not training sessions.
LONG_DAY_MIN_MINUTES = 150
# The race counts as the day's session, by its expected duration (the goal time, or the estimate). One over
# LOADING_FROM_MINUTES has carbohydrate loading the LOADING_DAYS days before it (10–12 g/kg for 36–48 h), and a
# pre-race meal of PRE_RACE_G_PER_KG 1–4 h before the start.
LOADING_FROM_MINUTES = 90
LOADING_DAYS = 2
PRE_RACE_G_PER_KG = (1, 4)

# The under-fuelling rule raises the bottom of the day's band by this much, never past its top: a little more, not a
# jump to the band's ceiling. About 300 kcal a day at 75 kg, within the 300–600 kcal the IOC REDs consensus suggests.
RAISED_CARBS_G_PER_KG = 1

PROTEIN_G_PER_KG = (1.6, 2.0)
PROTEIN_MEALS = (3, 5)

# During sessions: water only under WATER_ONLY_MINUTES; then carbohydrate per hour by the session's length.
WATER_ONLY_MINUTES = 60
CARBS_PER_HOUR = (30, 60)
LONG_CARBS_FROM_MINUTES = 150  # beyond 2.5 h: up to 90 g an hour, from glucose and fructose together
LONG_CARBS_PER_HOUR = (60, 90)
START_FUELLING_BY_MINUTES = 20
# Session details shows its Fuelling card on sessions over this long (docs/design/screens/session.html).
FUELLING_CARD_MINUTES = 90

# Fluids: a starting range, replaced by a personal one after a sweat test. The personal range keeps the
# session's loss under MAX_LOSS_SHARE of body weight and never goes above the sweat rate (overdrinking risks low
# blood sodium).
FLUID_ML_PER_HOUR = (400, 800)
MAX_LOSS_SHARE = 0.02
# Sodium: in sessions over SODIUM_FROM_MINUTES, from sports drinks or salt tabs, more for a salty sweater. It replaces
# what sweat loses over hours; it doesn't make overdrinking safe, so the fluid range stays the limit.
SODIUM_FROM_MINUTES = 120
SODIUM_MG_PER_HOUR = (300, 600)
# Heat (an hour of the session feels as hot as the heat limit in Settings): sweat runs 1.0–1.5 L an hour, so the
# starting range rises, still under the sweat rate; sodium from an hour, at 0.5–0.7 g per litre drunk. A personal
# range from a sweat test stays the limit.
HOT_FLUID_ML_PER_HOUR = (600, 1000)
HOT_SODIUM_FROM_MINUTES = 60
HOT_SODIUM_MG_PER_HOUR = (300, 700)

# Energy: a resting estimate when no source sends expenditure. With a body-fat percentage, Cunningham's equation
# (500 + 22 kcal per kg of fat-free mass); without, about 24 kcal per kg of body weight. Times DAILY_LIVING for
# the day outside training.
CUNNINGHAM = (500, 22)
RESTING_KCAL_PER_KG = 24
DAILY_LIVING = 1.3
# A day this far under expenditure is "well under"; this many of the last 7 days shows the warning. Defaults: the
# athlete's own are `Settings.adaptation` (the under-fuelling rule acts on the same days).
LOW_BALANCE_KCAL = -500
LOW_DAYS_IN_WEEK = 3
# Weeks in a row with the warning before it suggests a sports dietitian more firmly.
LOW_WEEKS_FOR_PROFESSIONAL = 3
# Intake is stale when the newest day logged is more than this many days before today: the under-fuelling warning
# and rule wait for an import instead of acting on old days, and the page asks for one.
STALE_INTAKE_DAYS = 3
# "About even" when the daily average is within this of zero.
EVEN_KCAL = 150

# Energy availability, kcal per kg of fat-free mass a day: a guide from the IOC consensus, not a cut-off.
LOW_ENERGY_AVAILABILITY = 30

# Weight: a 7-day average; a warning when the trend falls more than this share a week, two weeks running.
TREND_DAYS = 7
# A weigh-in further than this share from the median of its 7 days is left out of the average: a unit mix-up (pounds
# entered as kilograms) or another person on the scale, not a change in the athlete. Day-to-day swings, water after a
# long session included, stay within a few percent.
OUTLIER_SHARE = 0.10
FAST_LOSS_SHARE_PER_WEEK = 0.01
FAST_LOSS_WEEKS = 2

WINDOW_DAYS = 28
# A weigh-in this recent sets the targets; older ones fall back to the weight in Settings.
RECENT_WEIGHT_DAYS = 14


# --- Daily targets ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Training:
    """One planned session or other activity on a day."""

    name: str
    sport: str
    minutes: int
    intensity: Intensity
    long: bool = False
    race: bool = False


@dataclass(frozen=True)
class DayTargets:
    day: date
    band: CarbBand
    weight_kg: float
    carbs_g: tuple[int, int]
    protein_g: tuple[int, int]
    long_day: bool  # the day of a long session or brick of LONG_DAY_MIN_MINUTES or more, a race or its loading
    reason: str  # why the band is what it is, for a note under the targets
    during_g: tuple[int, int] | None  # carbohydrate during today's sessions, part of carbs_g
    # The under-fuelling rule raised the bottom of the day's carbohydrate range (``raised_carbs``).
    raised: bool = False
    race_day: bool = False  # the race is today
    # The weight as the athlete reads it: "75 kg", or "165 lb" with miles (`Settings.weight_shown`).
    weight_words: str = ""

    @property
    def carbs_g_per_kg(self) -> tuple[float, float]:
        return raised_carbs(self.band) if self.raised else (self.band.low, self.band.high)

    @property
    def carbs_per_kg(self) -> str:
        return f"{span(self.carbs_g_per_kg, '%g')} g per kg"

    @property
    def badge(self) -> str:
        """Today's Fuelling card badge on a long day: "Race day", "Carbohydrate loading" or "Long-session day"."""
        if self.race_day:
            return "Race day"
        return "Carbohydrate loading" if self.band is LOADING else "Long-session day"

    @property
    def protein_per_kg(self) -> str:
        return f"{PROTEIN_G_PER_KG[0]:.1f}–{PROTEIN_G_PER_KG[1]:.1f} g per kg"


def span(r: tuple[float, float], fmt: str = "%s", sep: str = "–") -> str:
    """A range as the pages print it: "700–740", or one number when both ends are the same ("740")."""
    lo, hi = fmt % r[0], fmt % r[1]
    return lo if lo == hi else f"{lo}{sep}{hi}"


def raised_carbs(band: CarbBand) -> tuple[float, float]:
    """A band as the under-fuelling rule raises it: the bottom up by ``RAISED_CARBS_G_PER_KG``, capped at the top."""
    return min(band.low + RAISED_CARBS_G_PER_KG, band.high), band.high


def _round(x: float, step: int = 10) -> int:
    return int(round(x / step) * step)


def grams(per_kg: tuple[float, float], weight_kg: float) -> tuple[int, int]:
    return _round(per_kg[0] * weight_kg), _round(per_kg[1] * weight_kg)


def training_by_day(schedules: Iterable[Schedule]) -> dict[date, list[Training]]:
    """Each day's planned sessions and other activities (with a duration), from the solved weeks."""
    days: dict[date, list[Training]] = defaultdict(list)
    for s in schedules:
        for p in s.placements:
            session = p.session
            days[s.week_start + timedelta(days=p.day)].append(
                Training(
                    session.name,
                    session.sport.value,
                    p.total_minutes,
                    session.intensity,
                    long=session.long or session.sport is Sport.BRICK,
                )
            )
        for f in s.fixed:
            on = s.week_start + timedelta(days=f.day)
            if (f.kind is FixedKind.RACE or f.race) and f.minutes:
                # A race is the day's session, by its expected duration: a long, hard one.
                days[on].append(Training(f.label, "race", f.minutes, Intensity.HARD, long=True, race=True))
            elif f.kind is FixedKind.ACTIVITY and f.minutes:
                intensity = Intensity(f.intensity.value) if f.intensity else Intensity.MODERATE
                days[on].append(Training(f.label, "other", f.minutes, intensity))
    return days


def raises_carbs(t: Training) -> bool:
    """A long session or brick long enough to make its day a long-session day."""
    return t.long and t.minutes >= LONG_DAY_MIN_MINUTES


def loads_for(t: Training) -> bool:
    """A race long enough for carbohydrate loading the days before it."""
    return t.race and t.minutes > LOADING_FROM_MINUTES


def _loading_race(training: Mapping[date, list[Training]], day: date) -> tuple[date, Training] | None:
    """The race in the next ``LOADING_DAYS`` days that ``day`` loads for."""
    for ahead in range(1, LOADING_DAYS + 1):
        on = day + timedelta(days=ahead)
        race = next((t for t in training.get(on, []) if loads_for(t)), None)
        if race is not None:
            return on, race
    return None


def carb_band(today: list[Training]) -> CarbBand:
    """The day's band from its minutes of training: under 1 h, about 1 h (to 90 min), 1–4 h, over 4 h."""
    minutes = sum(t.minutes for t in today)
    if minutes > VERY_HIGH_MIN_MINUTES:
        return VERY_HIGH
    if minutes < REST_MAX_MINUTES:
        return REST
    if minutes <= MODERATE_MAX_MINUTES:
        return MODERATE
    return HIGH


def _long_name(t: Training) -> str:
    return t.name[0].lower() + t.name[1:] if t.name[:1].isupper() and not t.name[1:2].isupper() else t.name


RAISED_NOTE = "Raised a little this week, since intake was well under what you burned."


def day_targets(
    training: Mapping[date, list[Training]],
    day: date,
    weight_kg: float,
    settings: Settings | None = None,
    raised: bool = False,
) -> DayTargets:
    """The day's targets. ``raised`` (the under-fuelling rule) raises the bottom of the day's carbohydrate range a
    little (``raised_carbs``)."""
    today = training.get(day, [])
    band = carb_band(today)
    long_today = next((t for t in today if raises_carbs(t)), None)
    long_day = long_today is not None
    race_today = next((t for t in today if t.race), None)
    loading = _loading_race(training, day) if race_today is None else None
    if loading is not None:
        band, long_day = LOADING, True
        on, _ = loading
        when = "tomorrow" if on == day + timedelta(days=1) else on.strftime("%A")
        reason = (
            f"Carbohydrate loading for {when}'s race: {band.low:g}–{band.high:g} g per kg "
            f"in the {LOADING_DAYS} days before it."
        )
    elif race_today is not None:
        long_day = long_day or race_today.minutes > LOADING_FROM_MINUTES
        reason = (
            f"Race day: {span(PRE_RACE_G_PER_KG, '%g')} g per kg 1–4 h before the start, then fuel during the race."
        )
    elif long_today:
        reason = f"Today's {_long_name(long_today)} raises carbohydrate to {band.low:g}–{band.high:g} g per kg."
    else:
        reason = ""
    if raised:
        note = RAISED_NOTE
        reason = f"{reason} {note}" if reason else note
    during = [session_fuelling(t.minutes, weight_kg, settings) for t in today if t.sport != "other"]
    during_g = [f.carbs_total_g for f in during if f.carbs_total_g]
    return DayTargets(
        day=day,
        band=band,
        weight_kg=weight_kg,
        carbs_g=grams(raised_carbs(band) if raised else (band.low, band.high), weight_kg),
        protein_g=grams(PROTEIN_G_PER_KG, weight_kg),
        long_day=long_day,
        reason=reason,
        during_g=(sum(g[0] for g in during_g), sum(g[1] for g in during_g)) if during_g else None,
        raised=raised,
        race_day=race_today is not None,
        weight_words=weight_words(weight_kg, settings),
    )


def weight_words(weight_kg: float, settings: Settings | None, fmt: str = "%.0f") -> str:
    """A body weight in the athlete's unit: "75 kg", or "165 lb" with miles."""
    if settings is None:
        return f"{fmt % weight_kg} kg"
    return f"{fmt % settings.weight_shown(weight_kg)} {settings.weight_unit}"


def pre_race_g(weight_kg: float) -> tuple[int, int]:
    """The pre-race meal's carbohydrate, 1–4 h before the start."""
    return grams(PRE_RACE_G_PER_KG, weight_kg)


def raised_weeks(store: Store) -> set[date]:
    """Mondays of the weeks whose carbohydrate targets the under-fuelling rule raised (and that wasn't undone)."""
    return {
        monday
        for monday in store.schedules()
        if any(c.carbs for c in store.edits(monday).active(ChangeKind.HOURS) if c.rule is Rule.FUELLING)
    }


def next_long_note(training: Mapping[date, list[Training]], day: date, days_ahead: int = 7) -> str:
    """A note for an ordinary day about the next long session this week, as Today shows it, when its day's band is
    above today's: "Saturday's long ride raises carbohydrate to 6–10 g per kg"."""
    today = carb_band(training.get(day, []))
    for ahead in range(1, days_ahead + 1):
        on = day + timedelta(days=ahead)
        t = next((t for t in training.get(on, []) if raises_carbs(t)), None)
        if t is None:
            continue
        band = carb_band(training[on])
        if band.low <= today.low and band.high <= today.high:
            return ""
        when = "Tomorrow" if ahead == 1 else on.strftime("%A")
        return f"{when}'s {_long_name(t)} raises carbohydrate to {band.low:g}–{band.high:g} g per kg."
    return ""


# --- During sessions -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionFuelling:
    minutes: int
    carbs_per_hour_g: tuple[int, int] | None  # None: water is enough
    carbs_total_g: tuple[int, int] | None
    fluid_ml_per_hour: tuple[int, int]
    personal_fluid: bool  # from the athlete's sweat test
    sodium_mg_per_hour: tuple[int, int] | None = None  # None: the session is too short to need it
    hot: bool = False  # an hour of it feels as hot as the heat limit: more to drink, sodium from an hour

    @property
    def sodium(self) -> str:
        """ " Take about 300–600 mg of sodium an hour, from drinks or salt tabs; more if you're a salty sweater." """
        if self.sodium_mg_per_hour is None:
            return ""
        return (
            f" Take about {span(self.sodium_mg_per_hour)} mg of sodium an hour, from drinks or salt tabs;"
            " more if you're a salty sweater."
        )

    @property
    def card(self) -> bool:
        """Whether Session details shows its Fuelling card: sessions over 90 minutes, and in heat from an hour."""
        return self.minutes > FUELLING_CARD_MINUTES or (self.hot and self.minutes >= HOT_SODIUM_FROM_MINUTES)

    @property
    def heat(self) -> str:
        """ " It's hot: drink from the start, and expect to go slower at the same effort." """
        if not self.hot:
            return ""
        return " It's hot: drink from the start, and expect to go slower at the same effort."

    @property
    def summary(self) -> str:
        if self.carbs_per_hour_g is None:
            return "Under 1 h: water is enough"
        return f"{span(self.carbs_per_hour_g)} g carbohydrate an hour"

    @property
    def detail(self) -> str:
        """The sentence under a session's fuelling: when to start and how much to drink."""
        sweat = ", from your sweat test" if self.personal_fluid else ""
        drink = f"drink about {span(self.fluid_ml_per_hour)} ml an hour{sweat}"
        if self.carbs_per_hour_g is None:
            return f"Water is enough; {drink}.{self.sodium}{self.heat}"
        mix = " Above 60 g an hour, use a glucose and fructose mix." if self.carbs_per_hour_g[1] > 60 else ""
        return (
            f"{self.summary}, {span(self.carbs_total_g or (0, 0))} g in all. "
            f"Start in the first {START_FUELLING_BY_MINUTES} minutes "
            f"and {drink}.{mix}{self.sodium}{self.heat}"
        )

    @property
    def headline(self) -> str:
        """Today's fuel box, in bold: "60–90 g carbohydrate an hour, 180–270 g in all." """
        if self.carbs_per_hour_g is None:
            return "Water is enough."
        return f"{self.summary}, {span(self.carbs_total_g or (0, 0))} g in all."

    @property
    def advice(self) -> str:
        """Today's fuel box, after the headline: when to start and how much to drink."""
        sweat = ", from your sweat test" if self.personal_fluid else ""
        drink = f"about {span(self.fluid_ml_per_hour)} ml an hour{sweat}"
        if self.carbs_per_hour_g is None:
            return f"Drink {drink}."
        return f"Start in the first {START_FUELLING_BY_MINUTES} minutes and keep drinking, {drink}."


def fluid_range(
    minutes: int, weight_kg: float | None, settings: Settings | None, hot: bool = False
) -> tuple[tuple[int, int], bool]:
    test = settings.sweat_test if settings else None
    if test is None or weight_kg is None or minutes <= 0:
        return (HOT_FLUID_ML_PER_HOUR if hot else FLUID_ML_PER_HOUR), False
    sweat = test.litres_per_hour * 1000
    hours = minutes / 60
    # Drink enough that the session's loss stays under 2% of body weight, and no more than is sweated.
    low = max(sweat - MAX_LOSS_SHARE * weight_kg * 1000 / hours, 0)
    high = sweat
    low, high = _round(low, 50), max(_round(high, 50), 50)
    return (min(low, high), high), True


def session_fuelling(
    minutes: int, weight_kg: float | None = None, settings: Settings | None = None, hot: bool = False
) -> SessionFuelling:
    """Fuelling during a session of ``minutes``; ``hot`` when an hour of it feels as hot as the heat limit."""
    fluid, personal = fluid_range(minutes, weight_kg, settings, hot)
    if hot and minutes >= HOT_SODIUM_FROM_MINUTES:
        sodium = HOT_SODIUM_MG_PER_HOUR
    else:
        sodium = SODIUM_MG_PER_HOUR if minutes > SODIUM_FROM_MINUTES else None
    if minutes < WATER_ONLY_MINUTES:
        return SessionFuelling(minutes, None, None, fluid, personal, sodium, hot)
    per_hour = LONG_CARBS_PER_HOUR if minutes > LONG_CARBS_FROM_MINUTES else CARBS_PER_HOUR
    hours = minutes / 60
    total = (_round(per_hour[0] * hours), _round(per_hour[1] * hours))
    return SessionFuelling(minutes, per_hour, total, fluid, personal, sodium, hot)


def workout_note(minutes: int, weight_kg: float | None = None, settings: Settings | None = None) -> str:
    """The fuelling line sent with a workout to the watch."""
    f = session_fuelling(minutes, weight_kg, settings)
    drink = span(f.fluid_ml_per_hour, sep="-")
    if f.carbs_per_hour_g is None:
        return f"Fuel: water is enough. Drink about {drink} ml an hour."
    carbs, total = span(f.carbs_per_hour_g, sep="-"), span(f.carbs_total_g or (0, 0), sep="-")
    salt = f" Sodium about {span(f.sodium_mg_per_hour, sep='-')} mg an hour." if f.sodium_mg_per_hour else ""
    return (
        f"Fuel: {carbs} g carbs an hour ({total} g in all), from {START_FUELLING_BY_MINUTES} min in. "
        f"Drink about {drink} ml an hour.{salt}"
    )


# --- Weight ----------------------------------------------------------------------------------------------------


def weight_trend(days: Iterable[NutritionDay]) -> dict[date, float]:
    """The trend weight per day: MacroFactor's where it sent one, otherwise the average of the last 7 days' weigh-ins.

    A day gets a trend only when there is a weigh-in in the 7 days up to it. A weigh-in more than ``OUTLIER_SHARE``
    from the median of those days is left out (`_without_outliers`); weights no person can have never reach here
    (`health_import.daily`).
    """
    rows = sorted(days, key=lambda d: d.day)
    weighed = {d.day: d.weight_kg for d in rows if d.weight_kg is not None}
    given = {d.day: d.trend_weight_kg for d in rows if d.trend_weight_kg is not None}
    if not weighed and not given:
        return {}
    first = min([*weighed, *given])
    last = max([*weighed, *given])
    trend: dict[date, float] = {}
    day = first
    while day <= last:
        if day in given:
            trend[day] = given[day]
        else:
            recent = _without_outliers(
                [weighed[d] for d in (day - timedelta(days=i) for i in range(TREND_DAYS)) if d in weighed]
            )
            if recent:
                trend[day] = sum(recent) / len(recent)
        day += timedelta(days=1)
    return trend


def _without_outliers(weights: list[float]) -> list[float]:
    """The weigh-ins within ``OUTLIER_SHARE`` of their median."""
    if len(weights) < 3:
        return weights
    middle = statistics.median(weights)
    return [w for w in weights if abs(w - middle) <= OUTLIER_SHARE * middle]


def current_weight(trend: Mapping[date, float], settings: Settings, today: date) -> float | None:
    """The weight targets use: the latest trend weight from the last 2 weeks, otherwise the one in Settings."""
    recent = [
        d
        for d in trend
        if today - timedelta(days=RECENT_WEIGHT_DAYS) <= d <= today and health_import.plausible("weight_kg", trend[d])
    ]
    if recent:
        return round(trend[max(recent)], 1)
    return settings.body_weight_kg


def fast_loss(
    trend: Mapping[date, float],
    today: date,
    share: float = FAST_LOSS_SHARE_PER_WEEK,
    weeks: int = FAST_LOSS_WEEKS,
) -> tuple[float, float] | None:
    """(from, to) kg when the trend fell more than ``share`` a week in each of the last ``weeks`` weeks, else None."""
    known = sorted(d for d in trend if d <= today)
    if not known:
        return None
    end = known[-1]
    points = [end - timedelta(days=7 * i) for i in range(weeks, -1, -1)]
    if any(p not in trend for p in points):
        return None
    for a, b in zip(points, points[1:], strict=False):
        if trend[b] > trend[a] * (1 - share):
            return None
    return trend[points[0]], trend[points[-1]]


# --- Energy ----------------------------------------------------------------------------------------------------


def resting_estimate(weight_kg: float, body_fat_percent: float | None) -> float:
    """Resting energy a day, with daily living, when no source sends expenditure."""
    if body_fat_percent is not None:
        lean = weight_kg * (1 - body_fat_percent / 100)
        resting = CUNNINGHAM[0] + CUNNINGHAM[1] * lean
    else:
        resting = RESTING_KCAL_PER_KG * weight_kg
    return resting * DAILY_LIVING


def training_kcal_by_day(activities: Iterable[Activity], settings: Settings) -> dict[date, float]:
    tz = settings.zone()
    by_day: dict[date, float] = defaultdict(float)
    for a in activities:
        if a.calories:
            by_day[a.local_start(tz).date()] += a.calories
    return by_day


@dataclass(frozen=True)
class EnergyDay:
    day: date
    intake: float
    expenditure: float
    from_source: bool  # MacroFactor's expenditure, not the estimate
    training: float  # calories of synced activities
    limit: float = LOW_BALANCE_KCAL  # a balance under this is "well under"

    @property
    def balance(self) -> float:
        return self.intake - self.expenditure

    @property
    def low(self) -> bool:
        return self.balance < self.limit


def energy_days(
    days: Iterable[NutritionDay],
    training_kcal: Mapping[date, float],
    trend: Mapping[date, float],
    settings: Settings,
) -> dict[date, EnergyDay]:
    out: dict[date, EnergyDay] = {}
    limit = -settings.adaptation.low_balance_kcal
    for d in days:
        if d.calories_kcal is None:
            continue
        training = training_kcal.get(d.day, 0.0)
        if d.expenditure_kcal is not None:
            out[d.day] = EnergyDay(d.day, d.calories_kcal, d.expenditure_kcal, True, training, limit)
            continue
        weight = trend.get(d.day) or current_weight(trend, settings, d.day)
        if weight is None:
            continue
        estimate = resting_estimate(weight, settings.body_fat_percent) + training
        out[d.day] = EnergyDay(d.day, d.calories_kcal, estimate, False, training, limit)
    return out


def low_days(energy: Mapping[date, EnergyDay], last: date) -> list[date]:
    """The days of the 7 ending ``last`` when intake was well under expenditure."""
    return list(low_intake(energy, last).low)


@dataclass(frozen=True)
class LowIntake:
    """The 7 days ending ``last``: the days with intake logged, and those of them well under expenditure."""

    last: date
    logged: tuple[date, ...]
    low: tuple[date, ...]

    def share(self) -> str:
        """ "3 of the last 7 days", or with days missing "3 of the 5 days logged in the last 7"."""
        n, m = len(self.low), len(self.logged)
        return f"{n} of the last 7 days" if m == 7 else f"{n} of the {m} days logged in the last 7"

    def dated(self) -> str:
        """For the rule's reason, which stays on a later week, so it names its days: "3 of the 7 days to Feb 15
        (Feb 10, 12 and 14)", or with days missing "3 of the 5 days logged in the 7 to Feb 15 (…)"."""
        to = _day(self.last)
        m = len(self.logged)
        days = f"7 days to {to}" if m == 7 else f"{m} days logged in the 7 to {to}"
        low = list(self.low)
        if len(low) > 2 and (low[-1] - low[0]).days == len(low) - 1:
            which = f"{_day(low[0])} – {_day(low[-1])}"
        else:
            which = _join_days(low)
        return f"{len(low)} of the {days} ({which})"


def low_intake(energy: Mapping[date, EnergyDay], last: date) -> LowIntake:
    """Only days with intake logged count: a day with nothing logged is neither low nor fine."""
    week = [last - timedelta(days=i) for i in range(6, -1, -1)]
    logged = tuple(d for d in week if d in energy)
    return LowIntake(last, logged, tuple(d for d in logged if energy[d].low))


def stale_since(rows: Iterable[NutritionDay], today: date) -> date | None:
    """The newest day with intake logged, when it is more than ``STALE_INTAKE_DAYS`` before today; else None."""
    newest = max((r.day for r in rows if r.calories_kcal is not None and r.day <= today), default=None)
    if newest is not None and newest < today - timedelta(days=STALE_INTAKE_DAYS):
        return newest
    return None


def under_fuelled(store: Store, today: date) -> LowIntake | None:
    """The 7 days up to yesterday when enough of the days logged were well under expenditure, else None.

    None too when the intake is stale (`stale_since`): the rule doesn't act on days a week old.
    """
    settings = store.settings()
    health_import.ensure_tables(store)
    rows = health_import.daily(store)
    if not rows or stale_since(rows, today) is not None:
        return None
    low = low_intake(_week_energy(store, settings, rows, weight_trend(rows), today), today - timedelta(days=1))
    return low if len(low.low) >= settings.adaptation.low_days else None


def _week_energy(
    store: Store, settings: Settings, rows: Iterable[NutritionDay], trend: Mapping[date, float], today: date
) -> dict[date, EnergyDay]:
    """Intake and expenditure on the days logged of the 7 up to yesterday."""
    last = today - timedelta(days=1)
    first = last - timedelta(days=6)
    training = training_kcal_by_day(store.activities_done(first, today, settings.zone()), settings)
    return energy_days([r for r in rows if first <= r.day <= last], training, trend, settings)


def energy_availability(
    energy: Mapping[date, EnergyDay], weight_kg: float | None, settings: Settings, last: date
) -> float | None:
    """Average (intake − training energy) per kg of fat-free mass over the 7 days to ``last``."""
    if settings.body_fat_percent is None or weight_kg is None:
        return None
    week = [energy[d] for d in (last - timedelta(days=i) for i in range(7)) if d in energy]
    if not week:
        return None
    lean = weight_kg * (1 - settings.body_fat_percent / 100)
    return sum(e.intake - e.training for e in week) / len(week) / lean


def fuelling_warning(store: Store, today: date) -> str | None:
    """Today's one line when the Nutrition page's warnings are active: intake well under what was burned, weight
    falling fast, low energy availability. None when none is, or when their data is missing or old: intake nobody
    logged for days (`stale_since`), a weight not measured in the last week, or fewer days logged than the
    under-fuelling check needs."""
    settings = store.settings()
    health_import.ensure_tables(store)
    rows = health_import.daily(store)
    if not rows:
        return None
    rules, last = settings.adaptation, today - timedelta(days=1)
    trend = weight_trend(rows)
    found = []
    if (low := under_fuelled(store, today)) is not None:
        found.append(f"You ate well under what you burned on {low.share()}.")
    if any(last - timedelta(days=TREND_DAYS) < d <= last for d in trend) and fast_loss(
        trend, last, rules.fast_loss_percent / 100, rules.fast_loss_weeks
    ):
        found.append(f"Your weight dropped {_weight_rule(rules)}.")
    if stale_since(rows, today) is None:
        energy = _week_energy(store, settings, rows, trend, today)
        ea = energy_availability(energy, current_weight(trend, settings, today), settings, last)
        if ea is not None and len(energy) >= rules.low_days and ea < LOW_ENERGY_AVAILABILITY:
            found.append(f"Energy availability is low, at about {ea:.0f} kcal per kg of fat-free mass a day.")
    return " ".join(found) or None


# --- The page --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Frame:
    """One size of a chart, in SVG units (docs/design/screens/nutrition.html)."""

    width: int
    height: int
    left: float
    right: float
    top: float
    bottom: float
    label_x: float
    labels_y: float
    bar_width: float = 0
    dot: float = 3


BALANCE = {
    "desktop": Frame(1100, 220, 44, 1092, 10, 198, 38, 214, bar_width=26.2),
    "phone": Frame(358, 200, 34, 350, 10, 178, 28, 194, bar_width=7.9),
}
CARBS = {
    "desktop": Frame(540, 220, 44, 532, 10, 198, 38, 214, bar_width=17.9, dot=4),
    "phone": Frame(358, 200, 34, 350, 10, 178, 28, 194, bar_width=11.8, dot=3),
}
WEIGHT = {
    "desktop": Frame(540, 220, 44, 532, 10, 198, 38, 214, dot=3),
    "phone": Frame(358, 180, 34, 350, 10, 158, 28, 174, dot=2.5),
}
BALANCE_LIMIT = 1000


def _r(x: float) -> str:
    return f"{round(x, 1):g}"


def _minus(x: float) -> str:
    return f"{x:,.0f}".replace("-", "−")


def signed(x: float) -> str:
    return ("+" if round(x) > 0 else "") + _minus(x)


def _day_labels(f: Frame, days: list[date], centre: Callable[[int], float]) -> list[dict]:
    out = []
    for i in range(0, len(days), 7):
        out.append(
            {
                "x": _r(centre(i)),
                "anchor": "start" if i == 0 else "middle",
                "text": f"{days[i].strftime('%b')} {days[i].day}",
            }
        )
    return out


def balance_chart(
    days: list[date], energy: Mapping[date, EnergyDay], f: Frame, limit: float = LOW_BALANCE_KCAL
) -> dict:
    slot = (f.right - f.left) / len(days)
    zero = (f.top + f.bottom) / 2
    scale = (f.bottom - f.top) / 2 / BALANCE_LIMIT
    grid = [
        {"y": _r(zero - v * scale), "label": f"{v:+d}".replace("-", "−") if v else "0", "limit": v == limit}
        for v in (-1000, -500, 0, 500, 1000)
    ]
    bars = []
    for i, d in enumerate(days):
        e = energy.get(d)
        if e is None:
            continue
        v = max(-BALANCE_LIMIT, min(BALANCE_LIMIT, e.balance))
        h = max(abs(v) * scale, 1)
        y = zero - h if v > 0 else zero
        bars.append({"x": _r(f.left + i * slot + (slot - f.bar_width) / 2), "y": _r(y), "h": _r(h), "low": e.low})
    labels = _day_labels(f, days, lambda i: f.left + i * slot + slot / 2)
    return {"f": f, "grid": grid, "bars": bars, "labels": labels}


def carbs_chart(days: list[date], eaten: Mapping[date, float], targets: Mapping[date, DayTargets], f: Frame) -> dict:
    slot = (f.right - f.left) / len(days)
    top_value = max([800, *eaten.values(), *(t.carbs_g[1] for t in targets.values())])
    top_value = math.ceil(top_value / 200) * 200
    scale = (f.bottom - f.top) / top_value

    def y(v: float) -> float:
        return f.bottom - v * scale

    step = 200
    grid = [{"y": _r(y(v)), "label": f"{v} g" if v == top_value else str(v)} for v in range(0, top_value + 1, step)]
    bands, dots = [], []
    for i, d in enumerate(days):
        t = targets.get(d)
        if t is not None:
            lo, hi = t.carbs_g
            bands.append({"x": _r(f.left + i * slot), "y": _r(y(hi)), "h": _r((hi - lo) * scale)})
        if d in eaten:
            low = t is not None and eaten[d] < t.carbs_g[0]
            dots.append({"cx": _r(f.left + i * slot + slot / 2), "cy": _r(y(eaten[d])), "low": low})
    labels = _day_labels(f, days, lambda i: f.left + i * slot + slot / 2)
    return {"f": f, "grid": grid, "bands": bands, "dots": dots, "labels": labels}


def weight_chart(
    days: list[date], weighed: Mapping[date, float], trend: Mapping[date, float], f: Frame, unit: str = "kg"
) -> dict:
    """The weight chart, in ``unit`` (the values already in it)."""
    values = [weighed[d] for d in days if d in weighed] + [trend[d] for d in days if d in trend]
    lo, hi = math.floor(min(values)) - 0.5, math.ceil(max(values)) + 0.5
    span = hi - lo
    step = 1 if span <= 6 else 2 if span <= 12 else 5
    scale = (f.bottom - f.top) / span
    step_x = (f.right - f.left) / (len(days) - 1)

    def y(v: float) -> float:
        return f.bottom - (v - lo) * scale

    ticks = list(range(math.ceil(lo / step) * step, math.floor(hi) + 1, step))
    grid = [{"y": _r(y(v)), "label": f"{v} {unit}" if v == ticks[-1] else str(v)} for v in ticks]
    dots = [{"cx": _r(f.left + i * step_x), "cy": _r(y(weighed[d]))} for i, d in enumerate(days) if d in weighed]
    path, pen = [], "M"
    for i, d in enumerate(days):
        if d in trend:
            path.append(f"{pen}{_r(f.left + i * step_x)} {_r(y(trend[d]))}")
            pen = "L"
        else:
            pen = "M"
    labels = _day_labels(f, days, lambda i: f.left + i * step_x)
    return {"f": f, "grid": grid, "dots": dots, "trend": " ".join(path), "labels": labels}


def _day(d: date) -> str:
    """ "Nov 1"."""
    return f"{d.strftime('%b')} {d.day}"


def _join_days(days: list[date]) -> str:
    """ "Feb 10, 12 and 14", or across months "Jan 30, Feb 2 and 4"."""
    parts, month = [], None
    for d in days:
        parts.append(f"{d.strftime('%b')} {d.day}" if d.month != month else str(d.day))
        month = d.month
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _kg(x: float) -> str:
    return f"{x:.1f}".replace("-", "−")


@dataclass
class Page:
    empty: bool
    first: date
    last: date
    weight_kg: float | None
    today: DayTargets | None
    sources: str = ""
    # The weight in the athlete's unit, for the page's lines: "75 kg", "74.5 kg", or "165 lb" with miles.
    weight_words: str = ""
    weight_exact: str = ""
    updated: str = ""
    warning: dict | None = None
    stale: dict | None = None  # no intake logged for days: what to do
    weight_warning: dict | None = None
    weight_rule: str = ""  # when the weight warning shows
    stats: list[dict] = field(default_factory=list)
    balance_note: str = ""
    carbs_note: str = ""
    weight_note: str = ""
    charts: dict = field(default_factory=dict)
    macros: list[dict] = field(default_factory=list)
    availability: dict | None = None


SOURCE_NAMES = {health_import.SOURCE: "Health Auto Export", "macrofactor": "MacroFactor"}


def _updated(store: Store, now: datetime, settings: Settings) -> str:
    row = store.db.execute("select max(updated_at) from nutrition_days").fetchone()
    if not row or not row[0]:
        return ""
    at = datetime.fromisoformat(row[0]).astimezone(settings.zone())
    if at.date() == now.date():
        return f"updated {at.hour}:{at.minute:02d}"
    return f"updated {at.strftime('%b')} {at.day}"


def _meter(value: float, target: tuple[int, int] | None) -> dict:
    """A meter's widths in %: it runs to the next 200 g above 1.3 times the value or the target, as the design draws
    carbohydrate to 800 g and protein and fat to 200 g."""
    scale = math.ceil(max(value, target[1] if target else 0) * 1.3 / 200) * 200 or 1
    return {
        "value": round(value / scale * 100),
        "range": (round(target[0] / scale * 100), round((target[1] - target[0]) / scale * 100)) if target else None,
    }


def page(store: Store, today: date, now: datetime | None = None) -> Page:
    settings = store.settings()
    now = now or datetime.now(settings.zone())
    last = today - timedelta(days=1)
    first = today - timedelta(days=WINDOW_DAYS)
    days = [first + timedelta(days=i) for i in range(WINDOW_DAYS)]
    rows = health_import.daily(store)
    trend = weight_trend(rows)
    weight = current_weight(trend, settings, today)
    training = training_by_day(store.schedules().values())
    raised = raised_weeks(store)
    targets_today = day_targets(training, today, weight, settings, monday_of(today) in raised) if weight else None
    window = [r for r in rows if first <= r.day <= last]
    words = {
        "weight_words": weight_words(weight, settings) if weight else "",
        "weight_exact": weight_words(weight, settings, "%g") if weight else "",
    }
    if not rows:
        return Page(True, first, last, weight, targets_today, **words)

    used = {name for r in rows for name in r.source.split("+")}
    sources = " and ".join(SOURCE_NAMES.get(s, s) for s in sorted(used, key=lambda s: s != health_import.SOURCE))
    energy = energy_days(
        window, training_kcal_by_day(store.activities_done(first, today, settings.zone()), settings), trend, settings
    )
    # Targets for every day of a planned week (a day with nothing planned is a rest day).
    planned = {s.week_start + timedelta(days=i) for s in store.schedules().values() for i in range(7)}
    targets = {}
    for d in days:
        w = trend.get(d) or weight
        if w and d in planned:
            targets[d] = day_targets(training, d, w, settings, monday_of(d) in raised)

    rules = settings.adaptation
    p = Page(False, first, last, weight, targets_today, **words)
    p.weight_rule = _weight_rule(rules)
    p.sources = f"From {sources}"
    p.updated = _updated(store, now, settings)

    # Intake not logged for days: the warning and the rule wait for new data instead of judging old days.
    stale = stale_since(rows, today)
    if stale is not None:
        macrofactor_only = used == {"macrofactor"}
        p.stale = {
            "title": f"No intake logged since {_day(stale)}",
            "body": "The under-fuelling check reads the last 7 days, so it waits for newer data. "
            + (
                "Upload a new MacroFactor export to bring it up to date."
                if macrofactor_only
                else "Check that Health Auto Export is still sending, or upload a new MacroFactor export."
            ),
            "action": "Upload" if macrofactor_only else "Sources",
            "href": "/settings/connections/macrofactor" if macrofactor_only else "/settings/connections",
        }

    # Under-fuelling: well under expenditure on 3 or more of the days logged in the last 7.
    week = low_intake(energy, last)
    low = list(week.low)
    if stale is None and len(low) >= rules.low_days:
        low_weeks = 0
        for k in range(1, 4):
            if len(low_days(energy, last - timedelta(days=7 * k))) >= rules.low_days:
                low_weeks += 1
            else:
                break
        weeks_low = low_weeks + 1 >= LOW_WEEKS_FOR_PROFESSIONAL
        p.warning = {
            "title": f"You ate well under what you burned on {week.share()}",
            "body": f"More than {rules.low_balance_kcal} kcal under on {_join_days(low)}. "
            + fuelling_plan_change(store, today)
            + (
                f"It has been like this for {low_weeks + 1} weeks: a sports dietitian or your doctor can help "
                "you fuel the training."
                if weeks_low
                else "If intake stays low for weeks, a sports dietitian can help."
            ),
        }

    # Stats over the 4 weeks.
    e_days = list(energy.values())
    if e_days:
        intake = sum(e.intake for e in e_days) / len(e_days)
        burned = sum(e.expenditure for e in e_days) / len(e_days)
        balance = intake - burned
        p.stats.append(
            {"label": "Intake, daily", "value": f"{intake:,.0f}", "unit": "kcal", "note": f"Burned {burned:,.0f}"}
        )
        if abs(balance) <= EVEN_KCAL:
            how = "About even"
        else:
            how = f"{abs(balance):,.0f} kcal a day {'under' if balance < 0 else 'over'}"
        p.stats.append({"label": "Balance, daily", "value": signed(balance), "unit": "kcal", "note": how})
    carbs = {r.day: r.carbohydrate_g for r in window if r.carbohydrate_g is not None}
    if carbs:
        per_kg = [carbs[d] / (trend.get(d) or weight) for d in carbs if trend.get(d) or weight]
        if per_kg:
            # The days logged that have a target, as in the daily table below: the two agree on whether there is one.
            logged = [targets[d] for d in carbs if d in targets]
            # Long-session days and the race's loading days are said apart from the usual target.
            usual = [t.band for t in logged if not t.long_day]
            long = [t.band for t in logged if t.long_day]
            note = "No target on the days logged"
            if usual:
                common = max(set(usual), key=usual.count)
                note = f"Target {common.low:g}–{common.high:g}"
                top = max(set(long), key=long.count) if long else None
                if top is not None and top != common:
                    note += f", {top.low:g}–{top.high:g} long days"
            elif long:
                top = max(set(long), key=long.count)
                note = f"Target {top.low:g}–{top.high:g}"
            p.stats.append(
                {"label": "Carbohydrate", "value": f"{sum(per_kg) / len(per_kg):.1f}", "unit": "g/kg", "note": note}
            )
    # Weights shown in the athlete's unit: kilograms, or pounds with miles (`Settings.weight_shown`).
    unit, shown = settings.weight_unit, settings.weight_shown
    in_window = {d: shown(trend[d]) for d in days if d in trend}
    if in_window:
        latest = max(in_window)
        week_ago = latest - timedelta(days=7)
        change = (
            f"{signed_kg(shown(trend[latest]) - shown(trend[week_ago]))} {unit} a week" if week_ago in trend else ""
        )
        p.stats.append({"label": "Weight, 7-day", "value": f"{in_window[latest]:.1f}", "unit": unit, "note": change})

    # Charts.
    sources_of_expenditure = {e.from_source for e in e_days}
    if sources_of_expenditure == {True}:
        p.balance_note = "Intake minus MacroFactor's expenditure"
    elif sources_of_expenditure == {False}:
        p.balance_note = "Intake minus resting estimate and training"
    else:
        p.balance_note = "Intake minus expenditure (MacroFactor's, or an estimate)"
    in_range = sum(1 for d in carbs if d in targets and targets[d].carbs_g[0] <= carbs[d] <= targets[d].carbs_g[1])
    judged = sum(1 for d in carbs if d in targets)
    p.carbs_note = f"In range on {in_range} of {judged} days" if judged else ""
    weighed = {r.day: shown(r.weight_kg) for r in window if r.weight_kg is not None}
    if in_window:
        first_t, last_t = min(in_window), max(in_window)
        weeks = (last_t - first_t).days // 7
        if weeks:
            p.weight_note = (
                f"{signed_kg(in_window[last_t] - in_window[first_t])} {unit} in {weeks} week{'s' if weeks != 1 else ''}"
            )
    for size in ("desktop", "phone"):
        if energy:
            p.charts[f"balance_{size}"] = balance_chart(days, energy, BALANCE[size], -rules.low_balance_kcal)
        if carbs:
            p.charts[f"carbs_{size}"] = carbs_chart(days, carbs, targets, CARBS[size])
        if weighed or in_window:
            p.charts[f"weight_{size}"] = weight_chart(days, weighed, in_window, WEIGHT[size], unit)

    loss = fast_loss(trend, last, rules.fast_loss_percent / 100, rules.fast_loss_weeks)
    if loss:
        p.weight_warning = {
            "title": f"Your weight dropped {p.weight_rule}",
            "body": f"The 7-day average went from {_kg(shown(loss[0]))} to {_kg(shown(loss[1]))} {unit}. Losing weight "
            "fast during "
            "heavy training can cost recovery. If it isn't intended, eat more around training; a sports dietitian "
            "can help.",
        }

    # Daily average against targets.
    def average(field_name: str) -> float | None:
        values = [getattr(r, field_name) for r in window if getattr(r, field_name) is not None]
        return sum(values) / len(values) if values else None

    judged_targets = [targets[d] for d in carbs if d in targets]
    carb_target = (
        (
            _round(sum(t.carbs_g[0] for t in judged_targets) / len(judged_targets)),
            _round(sum(t.carbs_g[1] for t in judged_targets) / len(judged_targets)),
        )
        if judged_targets
        else None
    )
    protein_target = grams(PROTEIN_G_PER_KG, weight) if weight else None
    for name, key, target in (
        ("Carbohydrate", "carbohydrate_g", carb_target),
        ("Protein", "protein_g", protein_target),
        ("Fat", "fat_g", None),
    ):
        value = average(key)
        if value is None:
            continue
        text = f"{value:,.0f} g · " + (f"target {span(target)}" if target else "no target")
        p.macros.append({"name": name, "text": text, "target": target is not None, **_meter(value, target)})

    ea = energy_availability(energy, weight, settings, last)
    if ea is not None:
        p.availability = {"value": f"{ea:.0f}", "low": ea < LOW_ENERGY_AVAILABILITY}
    return p


def _weight_rule(rules: AdaptationThresholds) -> str:
    """When the weight warning shows: "more than 1% a week for two weeks"."""
    share = f"more than {rules.fast_loss_percent:g}%"
    if rules.fast_loss_weeks == 1:
        return f"{share} in a week"
    count = {2: "two", 3: "three", 4: "four"}.get(rules.fast_loss_weeks, str(rules.fast_loss_weeks))
    return f"{share} a week for {count} weeks"


def fuelling_plan_change(store: Store, today: date) -> str:
    """The banner's sentence on what the plan did about under-fuelling, when the rule's change stands."""
    monday = monday_of(today)
    for week in (monday + timedelta(days=7), monday):
        change = store.edits(week).change(Rule.FUELLING.value)
        if change is not None and not change.undone:
            return "Carbohydrate targets are raised a little, and next week's hours won't go up. "
    return ""


def signed_kg(x: float) -> str:
    return ("+" if round(x, 1) > 0 else "") + _kg(x)


def fuelling_today(store: Store, today: date) -> DayTargets | None:
    """Today's targets for the Today screen's Fuelling card; None without a body weight."""
    settings = store.settings()
    weight = current_weight(weight_trend(health_import.daily(store)), settings, today)
    if weight is None:
        return None
    raised = monday_of(today) in raised_weeks(store)
    return day_targets(training_by_day(store.schedules().values()), today, weight, settings, raised)


def install(app: FastAPI, store: Store, templates: Jinja2Templates, today: Callable[[], date]) -> None:
    """Add ``GET /nutrition``, and the ``span`` filter the fuelling templates print ranges with."""
    templates.env.filters["span"] = span
    health_import.ensure_tables(store)

    @app.get("/nutrition", response_class=HTMLResponse)
    def nutrition_page(request: Request):
        if not store.is_set_up():
            return RedirectResponse("/setup", status_code=303)
        day = today()
        p = page(store, day)
        training = training_by_day(store.schedules().values())
        return templates.TemplateResponse(
            request,
            "nutrition.html",
            {
                "p": p,
                "settings": store.settings(),
                "long_note": next_long_note(training, day) if p.today and not p.today.long_day else "",
            },
        )


def settings_from_form(form) -> dict:
    """Body fat and the sweat test, from Settings' Location and units section. Missing fields keep their values."""
    update: dict = {}
    if "body_fat" in form:
        fat = form["body_fat"].strip()
        update["body_fat_percent"] = _number(fat, "body_fat") if fat else None
    names = ("sweat_before", "sweat_after", "sweat_drunk", "sweat_minutes")
    if any(n in form for n in names):
        values = {n: (form.get(n) or "").strip() for n in names}
        needed = ("sweat_before", "sweat_after", "sweat_minutes")
        if not any(values.values()):
            update["sweat_test"] = None
        elif missing := [n for n in needed if not values[n]]:
            raise FieldError(
                "For the sweat test, enter your weight before and after, and how long the session was.", missing[0]
            )
        else:
            numbers = {n: _number(values[n] or "0", n) for n in names}
            try:
                update["sweat_test"] = SweatTest(
                    before_kg=numbers["sweat_before"],
                    after_kg=numbers["sweat_after"],
                    drunk_ml=int(numbers["sweat_drunk"]),
                    minutes=int(numbers["sweat_minutes"]),
                )
            except ValidationError as e:
                field = {"before_kg": "sweat_before", "after_kg": "sweat_after", "drunk_ml": "sweat_drunk"}
                loc = e.errors()[0]["loc"]
                raise FieldError(
                    e.errors()[0]["msg"].removeprefix("Value error, "),
                    field.get(str(loc[0]), "sweat_minutes") if loc else "sweat_after",
                ) from e
    return update


def _number(text: str, field: str) -> float:
    try:
        return float(text)
    except ValueError as e:
        raise FieldError(f"{text} is not a number.", field) from e
