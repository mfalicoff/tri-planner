"""Garmin's heart rate zones, as its sync saves them (`garmin.py`), for the training load and the pages that show heart
rate.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

from ..storage.store import Store

HR_THRESHOLD_OF_MAX = 0.9  # threshold heart rate when only the maximum is known


@dataclass(frozen=True)
class HeartRateZones:
    """Garmin's heart rate settings for one sport (or the default), as the sync saves them."""

    threshold_hr: float | None = None
    max_hr: float | None = None
    resting_hr: float | None = None
    zone5_floor: float | None = None

    def threshold(self) -> float | None:
        """The lactate threshold heart rate, else the floor of zone 5, else 90% of the maximum."""
        if self.threshold_hr:
            return self.threshold_hr
        if self.zone5_floor:
            return self.zone5_floor
        return self.max_hr * HR_THRESHOLD_OF_MAX if self.max_hr else None


HR_ZONES_STATE = "garmin_heart_rate_zones"
ZONE_SPORTS = {"DEFAULT": "default", "RUNNING": "run", "CYCLING": "bike", "SWIMMING": "swim"}


def parse_heart_rate_zones(payload: object) -> dict[str, HeartRateZones]:
    """Garmin's ``get_heart_rate_zones`` answer, by sport (default, run, bike, swim). Unknown fields stay None."""
    rows = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    zones: dict[str, HeartRateZones] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        sport = ZONE_SPORTS.get(str(row.get("sport") or "DEFAULT").upper())
        if sport is None:
            continue
        found = HeartRateZones(
            threshold_hr=_positive(row.get("lactateThresholdHeartRateUsed")),
            max_hr=_positive(row.get("maxHeartRateUsed")),
            resting_hr=_positive(row.get("restingHeartRateUsed")),
            zone5_floor=_positive(row.get("zone5Floor")),
        )
        if found != HeartRateZones():
            zones[sport] = found
    return zones


def save_heart_rate_zones(store: Store, zones: dict[str, HeartRateZones]) -> None:
    store.set_state(HR_ZONES_STATE, json.dumps({k: vars(v) for k, v in zones.items()}))


def heart_rate_zones(store: Store) -> dict[str, HeartRateZones]:
    text = store.state(HR_ZONES_STATE)
    if not text:
        return {}
    try:
        return {k: HeartRateZones(**v) for k, v in json.loads(text).items()}
    except (ValueError, TypeError):
        return {}


def _number(value: object) -> float | None:
    if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _positive(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None
