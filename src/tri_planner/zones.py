"""Training zones from the athlete's thresholds, and the formatting of paces.

Five zones per sport, as Settings shows them: bike power zones from FTP (Coggan), or heart rate zones from the
threshold heart rate when there is no FTP; run pace zones from threshold pace (Friel); swim pace zones from CSS. A
finished run's time in zones can also go by heart rate, in running's own zones (Friel, `heart_rate_bounds`). The
backing and evidence level of each model is in docs/training-science.md ("Zones and tests"); keep the two in step.
"""

from __future__ import annotations

from dataclasses import dataclass

from .settings import DistanceUnit, Settings

ZONE_NAMES = ("Recovery", "Endurance", "Tempo", "Threshold", "VO2 max")

# Boundaries between the five zones, from easiest to hardest.
# Bike power as a share of FTP (Coggan: 55, 75, 90 and 105%).
POWER_BOUNDS = (0.55, 0.75, 0.90, 1.05)
# Bike heart rate as a share of threshold heart rate (Coggan: 68, 83, 94 and 105%).
HEART_RATE_BOUNDS = (0.68, 0.83, 0.94, 1.05)
# Run heart rate as a share of threshold heart rate, where zones 2, 3 and 4 start (Friel: 85, 90 and 95%). Zone 5
# starts at the threshold itself, his 5a to 5c folded into it. Only a finished run's time in zones uses them: planned
# targets by heart rate still use `HEART_RATE_BOUNDS`.
RUN_HEART_RATE_BOUNDS = (0.85, 0.90, 0.95)
# Run pace (time per km) as a share of threshold pace (Friel: 129, 114, 106 and 99%).
RUN_PACE_BOUNDS = (1.29, 1.14, 1.06, 0.99)
# Swim pace as seconds per 100 m added to CSS.
SWIM_OFFSETS_S = (18, 7, 3, -2)

KM_PER_MILE = 1.609344


@dataclass(frozen=True)
class Zone:
    number: int
    name: str
    bike: str
    run: str
    swim: str


def _ranges(values: list[int], step: int, fmt, below: str, above: str) -> list[str]:
    """Five zone ranges from four boundary values, easiest first.

    `step` is +1 when a higher value is harder (watts, heart rate) and -1 when a lower one is (pace). A boundary
    starts the harder zone, except the last, which ends zone 4.
    """
    out = [f"{below} {fmt(values[0])}"]
    for i in range(1, 4):
        end = values[i] if i == 3 else values[i] - step
        lo, hi = sorted((values[i - 1], end))
        out.append(f"{fmt(lo)}–{fmt(hi)}")
    out.append(f"{above} {fmt(values[3])}")
    return out


def format_pace(seconds: float) -> str:
    """4:45 from 285 seconds."""
    whole = int(round(seconds))
    return f"{whole // 60}:{whole % 60:02d}"


def parse_pace(text: str) -> int | None:
    """Seconds from "m:ss"; empty means unknown."""
    text = text.strip()
    if not text:
        return None
    minutes, sep, seconds = text.partition(":")
    if not sep or not minutes.isdigit() or not seconds.isdigit() or len(seconds) != 2 or int(seconds) >= 60:
        raise ValueError("Write paces as m:ss, for example 4:45.")
    return int(minutes) * 60 + int(seconds)


def run_pace_unit(settings: Settings) -> str:
    return "/mi" if settings.distance_unit is DistanceUnit.MILES else "/km"


def run_pace_shown(settings: Settings, s_per_km: float) -> float:
    """Seconds per km in the athlete's distance unit."""
    return s_per_km * KM_PER_MILE if settings.distance_unit is DistanceUnit.MILES else s_per_km


def run_pace_stored(settings: Settings, shown: int) -> int:
    """Seconds per km from a pace in the athlete's distance unit."""
    return round(shown / KM_PER_MILE) if settings.distance_unit is DistanceUnit.MILES else shown


def swim_pace_text(settings: Settings, s_per_100m: float) -> str:
    """A swim pace as the athlete reads it: "1:52 /100 m", or per 100 yd in a yard pool."""
    pool = settings.pool
    return f"{format_pace(pool.pace_shown(s_per_100m))} {pool.pace_unit}"


def swim_bounds(settings: Settings) -> list[int]:
    """The four paces between the swim zones, slowest first, per 100 m or yd of the pool. Needs a CSS."""
    css = settings.swim_css_s_per_100m or 0
    return [round(settings.pool.pace_shown(css + o)) for o in SWIM_OFFSETS_S]


def heart_rate_bounds(sport: str, threshold_hr: float) -> list[int]:
    """The four heart rates between a run's or a ride's zones, easiest first; the last ends zone 4."""
    threshold_hr = round(threshold_hr)
    if sport == "run":
        return [*(round(threshold_hr * b) for b in RUN_HEART_RATE_BOUNDS), threshold_hr - 1]
    return [round(threshold_hr * b) for b in HEART_RATE_BOUNDS]


def heart_rate_ranges(sport: str, threshold_hr: float) -> list[str]:
    return [f"{r} bpm" for r in _ranges(heart_rate_bounds(sport, threshold_hr), 1, str, "under", "over")]


def zones(settings: Settings) -> list[Zone] | None:
    """The five zones for each sport with a threshold; None when no threshold is set."""
    columns: dict[str, list[str]] = {}
    if settings.ftp_w:
        watts = [round(settings.ftp_w * b) for b in POWER_BOUNDS]
        columns["bike"] = [f"{r} W" for r in _ranges(watts, 1, str, "under", "over")]
    elif settings.threshold_hr:
        columns["bike"] = heart_rate_ranges("bike", settings.threshold_hr)
    if settings.run_threshold_s_per_km:
        threshold = run_pace_shown(settings, settings.run_threshold_s_per_km)
        paces = [round(threshold * b) for b in RUN_PACE_BOUNDS]
        columns["run"] = _ranges(paces, -1, format_pace, "slower than", "faster than")
    if settings.swim_css_s_per_100m:
        columns["swim"] = _ranges(swim_bounds(settings), -1, format_pace, "slower than", "faster than")
    if not columns:
        return None
    return [
        Zone(i + 1, name, *(columns.get(sport, ["–"] * 5)[i] for sport in ("bike", "run", "swim")))
        for i, name in enumerate(ZONE_NAMES)
    ]
