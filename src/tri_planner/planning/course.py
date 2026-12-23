"""The race's course and weather, as the race estimate uses them (docs/training-science.md, "Course and weather").

The bike keeps its power and changes speed: the road cycling power model over the course's slopes, with the wind half
against and half with the rider and the air's density at the day's temperature. The run keeps its energy cost: the pace
changes with the cost of running on each slope. Heat takes a share off what either can hold. Pure.

A flat course with no weather gives exactly the flat, windless figures (`flat_speed_mps`, a run factor of 1).

Everything about the course is optional (`Settings.course`). The rest of the app uses this through
`races.leg_conditions`; the inverses, from a time back to the power or pace it takes, are for the goal.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from ..core.settings import LegCourse, RaceCourse

# The bike leg's speed from power: power at the wheel = rolling resistance + climbing + air drag (Martin et al. 1998).
# Figures for an age-group triathlete on aero bars; see docs/training-science.md.
CDA_M2 = 0.32
CRR = 0.005
AIR_DENSITY = 1.2  # kg/m³, about 20 °C near sea level
DRIVETRAIN = 0.976
GRAVITY = 9.81
# Nobody rides a long descent as fast as the power model allows: bends, traffic and nerves. Judgment.
DESCENT_MPS = 60 / 3.6

# Running on a slope: the cost held within the grades Minetti measured, 3.6 J/kg/m on the flat.
MAX_GRADE = 0.45
FLAT_COST = 3.6
# Downhill, runners gain less than the energy saved: 13.8% faster than on the level (Townshend et al. 2010).
DOWNHILL_GAIN = 1.138

# A climbing figure says nothing about the slopes: it is taken as climbs and descents of this grade, the rest flat.
# Judgment: the steeper the guess, the more the same climbing costs, and a GPX file has the real slopes.
CLIMB_GRADE = {"bike": 0.02, "run": 0.03}

# Heat: this share of speed (run) or power (bike) lost per °C of wet-bulb globe temperature over the limit.
HEAT_FROM_WBGT = 15.0
HEAT_LOSS_PER_C = 0.004
HUMIDITY = 60  # when the athlete gave a temperature and no humidity
# Forecast and typical winds are for 10 m up; at 2 m they are three quarters of that (FAO 56, eq. 47). Over a course
# going every way, a wind blows on average 2/π of its speed along the road, as much against as with the rider.
WIND_AT_RIDER = 0.75
WIND_ALONG = 2 / math.pi

Slopes = tuple[tuple[float, float], ...]  # (grade, share of the distance)
FLAT: Slopes = ((0.0, 1.0),)


@dataclass(frozen=True)
class Conditions:
    """Race day's weather; None for what isn't known, which then changes nothing."""

    temperature_c: float | None = None
    humidity_percent: float | None = None
    wind_kmh: float | None = None

    @property
    def heat_loss(self) -> float:
        """The share of power or running speed lost to the heat."""
        if self.temperature_c is None:
            return 0.0
        humidity = HUMIDITY if self.humidity_percent is None else self.humidity_percent
        return max(0.0, wbgt(self.temperature_c, humidity) - HEAT_FROM_WBGT) * HEAT_LOSS_PER_C

    @property
    def air_density(self) -> float:
        if self.temperature_c is None:
            return AIR_DENSITY
        return AIR_DENSITY * 293.15 / (273.15 + self.temperature_c)


CALM = Conditions()


def conditions(course: RaceCourse | None) -> Conditions:
    """The typical conditions the athlete entered for the race."""
    if course is None:
        return CALM
    return Conditions(course.temperature_c, course.humidity_percent, course.wind_kmh)


def wbgt(temperature_c: float, humidity_percent: float) -> float:
    """Wet-bulb globe temperature from the air's temperature and humidity, in moderately strong sun and light wind
    (the approximation Australia's Bureau of Meteorology publishes)."""
    vapour = humidity_percent / 100 * 6.105 * math.exp(17.27 * temperature_c / (237.7 + temperature_c))
    return 0.567 * temperature_c + 0.393 * vapour + 3.94


def slopes(leg: LegCourse | None, km: float, sport: str) -> Slopes:
    """The leg's slopes: from its GPX file, or its climbing on slopes of `CLIMB_GRADE` (steeper when they wouldn't
    fit), as much down as up."""
    if leg is None or not km:
        return FLAT
    if leg.slopes:
        return tuple(leg.slopes)
    if not leg.climb_m:
        return FLAT
    up = min(leg.climb_m / (km * 1000) / CLIMB_GRADE[sport], 0.5)
    grade = min(leg.climb_m / (km * 1000) / up, MAX_GRADE)
    return ((grade, up), (-grade, up), (0.0, 1 - 2 * up))


def climb_m(leg: LegCourse | None, km: float) -> float:
    """The leg's climbing over its whole distance: a GPX file of one lap counts for every lap."""
    if leg is None:
        return 0.0
    if leg.slopes:
        return sum(grade * share for grade, share in leg.slopes if grade > 0) * km * 1000
    return leg.climb_m


# Bike


def flat_speed_mps(watts: float, total_kg: float) -> float:
    """Steady speed on flat ground with no wind that `watts` at the pedals hold."""
    return _speed(watts, total_kg, 0.0, 0.0, AIR_DENSITY)


def bike_watts(speed_mps: float, total_kg: float) -> float:
    """The power at the pedals that holds `speed_mps` on flat ground with no wind (the inverse of `flat_speed_mps`)."""
    return (CRR * total_kg * GRAVITY * speed_mps + 0.5 * AIR_DENSITY * CDA_M2 * speed_mps**3) / DRIVETRAIN


def _speed(watts: float, total_kg: float, grade: float, headwind: float, density: float) -> float:
    wheel = watts * DRIVETRAIN
    road = CRR * total_kg * GRAVITY + total_kg * GRAVITY * math.sin(math.atan(grade))
    lo, hi = 0.0, 30.0
    for _ in range(60):
        v = (lo + hi) / 2
        air = v + headwind
        need = road * v + 0.5 * density * CDA_M2 * air * abs(air) * v
        lo, hi = (v, hi) if need < wheel else (lo, v)
    v = (lo + hi) / 2
    return min(v, DESCENT_MPS) if grade < 0 else v


@lru_cache(maxsize=4096)
def bike_speed_mps(watts: float, total_kg: float, course: Slopes = FLAT, weather: Conditions = CALM) -> float:
    """The leg's average speed for a rider whose power on a cool day is `watts`, held on every slope; heat takes its
    share off it."""
    held = watts * (1 - weather.heat_loss)
    along = (weather.wind_kmh or 0.0) / 3.6 * WIND_AT_RIDER * WIND_ALONG
    winds = (along, -along) if along else (0.0,)
    seconds_per_m = sum(
        share / len(winds) / _speed(held, total_kg, grade, wind, weather.air_density)
        for grade, share in course
        if share
        for wind in winds
    )
    return 1 / seconds_per_m


@lru_cache(maxsize=1024)
def course_watts(speed_mps: float, total_kg: float, course: Slopes = FLAT, weather: Conditions = CALM) -> float:
    """The cool-day power that averages `speed_mps` over the course in that weather (the inverse of
    `bike_speed_mps`)."""
    if course == FLAT and weather == CALM:
        return bike_watts(speed_mps, total_kg)
    lo, hi = 1.0, 2000.0
    for _ in range(30):
        w = (lo + hi) / 2
        lo, hi = (w, hi) if bike_speed_mps(w, total_kg, course, weather) < speed_mps else (lo, w)
    return (lo + hi) / 2


# Run


def running_cost(grade: float) -> float:
    """Energy cost of running at a grade (rise over distance), in J/kg/m (Minetti et al. 2002)."""
    i = min(max(grade, -MAX_GRADE), MAX_GRADE)
    return 155.4 * i**5 - 30.4 * i**4 - 43.3 * i**3 + 46.3 * i**2 + 19.5 * i + FLAT_COST


def run_factor(course: Slopes = FLAT, weather: Conditions = CALM) -> float:
    """How much slower than on a flat, cool course the same effort runs: the pace times this. 1 on the flat."""
    hills = sum(share * max(running_cost(grade) / FLAT_COST, 1 / DOWNHILL_GAIN) for grade, share in course)
    return hills / (1 - weather.heat_loss)


def from_profile(points: Sequence[tuple[float, float]], step_m: float) -> list[tuple[float, float]]:
    """(grade, share) from a course's (distance m, altitude m) points, `step_m` apart after smoothing: the slopes a
    percent wide, each at its own average, so the climbing is kept and the course itself isn't."""
    length = points[-1][0]
    n = max(2, round(length / step_m))
    step = length / n
    heights, i = [], 0
    for k in range(n + 1):
        at = min(k * step, length)
        while i < len(points) - 2 and points[i + 1][0] < at:
            i += 1
        (d0, h0), (d1, h1) = points[i], points[i + 1]
        heights.append(h0 + (h1 - h0) * ((at - d0) / (d1 - d0) if d1 > d0 else 0.0))
    # Each height is the average of itself and its neighbours: a watch's altitude jumps by a few metres.
    smooth = [heights[0], *(sum(heights[k - 1 : k + 2]) / 3 for k in range(1, n)), heights[-1]]
    bins: dict[int, list[float]] = {}
    for a, b in zip(smooth, smooth[1:], strict=False):
        grade = min(max((b - a) / step, -MAX_GRADE), MAX_GRADE)
        bins.setdefault(round(grade * 100), []).append(grade)
    return [(round(sum(g) / len(g), 5), round(len(g) / n, 6)) for _, g in sorted(bins.items())]
