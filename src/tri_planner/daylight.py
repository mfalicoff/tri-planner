"""Sunrise and sunset at the athlete's location, computed locally (no network), for outdoor sessions after dark.

The NOAA solar equations (fractional year, equation of time, solar declination), accurate to a minute or two away
from the poles: enough to tell a run at 16:00 from one at 17:30 in December. Pure.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

DAY_MINUTES = 24 * 60
# The sun's centre this far below the horizon is sunrise or sunset (refraction and the sun's radius).
ZENITH = math.radians(90.833)


@lru_cache(maxsize=4096)
def sun_times(day: date, latitude: float, longitude: float, tz: ZoneInfo) -> tuple[int, int]:
    """Sunrise and sunset on ``day`` in minutes after local midnight. A day without darkness is (0, 1440), a day
    without sun (polar night) (0, 0): every hour of it is dark."""
    doy = day.timetuple().tm_yday
    g = 2 * math.pi / 365 * (doy - 1)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(g)
        - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g)
        - 0.040849 * math.sin(2 * g)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.00148 * math.sin(3 * g)
    )
    lat = math.radians(latitude)
    cos_ha = math.cos(ZENITH) / (math.cos(lat) * math.cos(decl)) - math.tan(lat) * math.tan(decl)
    if cos_ha > 1:
        return (0, 0)
    if cos_ha < -1:
        return (0, DAY_MINUTES)
    ha = math.degrees(math.acos(cos_ha))
    midnight = datetime.combine(day, time(), UTC)
    local_midnight = datetime.combine(day, time(), tz)

    def local(utc_minutes: float) -> int:
        at = (midnight + timedelta(minutes=utc_minutes)).astimezone(tz)
        minutes = round((at - local_midnight).total_seconds() / 60)
        return max(0, min(minutes, DAY_MINUTES))

    return (local(720 - 4 * (longitude + ha) - eqtime), local(720 - 4 * (longitude - ha) - eqtime))


def dark(light: tuple[int, int], start: int, end: int) -> bool:
    """Whether any of ``start``–``end`` (minutes after midnight) is before sunrise or after sunset."""
    rise, set_ = light
    return start < rise or end > set_
