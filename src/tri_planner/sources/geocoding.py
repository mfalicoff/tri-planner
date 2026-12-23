"""Place names to coordinates, through Open-Meteo's geocoding service (no key needed).

A place is looked up once, when the athlete saves it in Settings. Only the coordinates are kept for the
forecast. Never log the place name or the coordinates.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"


@dataclass(frozen=True)
class Place:
    latitude: float
    longitude: float
    timezone: str | None = None


class GeocodingError(Exception):
    """The place could not be looked up (no match, or the service did not answer)."""


Geocoder = Callable[[str], Place]


def open_meteo_geocode(name: str, timeout: float = 10.0) -> Place:
    """The best match for ``name``. Raises ``GeocodingError`` when there is none or the service fails."""
    query = urlencode({"name": name, "count": 1, "language": "en", "format": "json"})
    request = Request(f"{GEOCODING_URL}?{query}", headers={"User-Agent": "tri-planner"})
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 (fixed https URL)
            data = json.load(response)
    except (URLError, TimeoutError, ValueError) as e:
        # The exception text can hold the URL, and so the place name: don't pass it on.
        raise GeocodingError(
            f"The place lookup service did not answer ({type(e).__name__}). Try again later."
        ) from None
    results = data.get("results") or []
    if not results:
        raise GeocodingError("No place found with that name. Try adding the region or country.")
    best = results[0]
    return Place(latitude=float(best["latitude"]), longitude=float(best["longitude"]), timezone=best.get("timezone"))
