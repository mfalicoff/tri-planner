"""A GPX file of a bike or run course, read for its distance and slopes only.

The file is untrusted: a document type, and with it any entity, is refused, its size is limited, and the points are
dropped once the slopes are known. Where the course goes is never stored.
"""

from __future__ import annotations

import math
from xml.parsers import expat

from ..core.settings import LegCourse
from ..planning.course import from_profile

MAX_BYTES = 20 * 1024 * 1024
MIN_KM = 0.4  # shorter isn't a lap of anything
# Slopes are measured over this much road, to ride out altitude noise.
STEP_M = 100.0
# A file this much longer than the leg is of something else (the whole race, both legs).
TOO_LONG = 1.25
EARTH_M = 6_371_000.0


class GpxRejected(ValueError):
    """The file can't be used, and why, in words for the athlete."""


class _Refused(Exception):
    pass


Point = tuple[float, float, float | None]


def _read(data: bytes) -> list[list[Point]]:
    """The points (latitude, longitude, altitude) of each track segment, or of the routes without a track."""
    tracks: list[list[Point]] = []
    routes: list[list[Point]] = []
    here: list[float] | None = None
    height: list[str] | None = None
    root = ""

    def refuse(*_) -> None:
        raise _Refused

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal here, height, root
        name = tag.rpartition(":")[2]
        root = root or name
        if name == "trkseg":
            tracks.append([])
        elif name == "rte":
            routes.append([])
        elif name in ("trkpt", "rtept"):
            here, height = [float(attrs["lat"]), float(attrs["lon"])], None
            if not (abs(here[0]) <= 90 and abs(here[1]) <= 180):
                raise ValueError("off the map")
        elif name == "ele" and here is not None:
            height = []

    def text(value: str) -> None:
        if height is not None and len(height) < 100:
            height.append(value)

    altitude: float | None = None

    def end(tag: str) -> None:
        nonlocal here, height, altitude
        name = tag.rpartition(":")[2]
        if name == "ele" and height is not None:
            altitude, height = float("".join(height)), None
            if not -500 <= altitude <= 9000:
                raise ValueError("no such altitude")
        elif name in ("trkpt", "rtept") and here is not None:
            into = tracks if name == "trkpt" else routes
            if not into:
                into.append([])
            into[-1].append((here[0], here[1], altitude))
            here = altitude = None

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.Parse(data, True)
    if root != "gpx":
        raise ValueError("not GPX")
    return tracks if any(tracks) else routes


def _metres(a: Point, b: Point) -> float:
    lat = math.radians((a[0] + b[0]) / 2)
    dlon = (b[1] - a[1] + 180) % 360 - 180
    return EARTH_M * math.hypot(math.radians(b[0] - a[0]), math.radians(dlon) * math.cos(lat))


def leg_from_gpx(data: bytes, km: float, leg: str) -> LegCourse:
    """The slopes of the course in a GPX file, for the ``leg`` ("bike", "run") of ``km``. A shorter file is a lap."""
    if len(data) > MAX_BYTES:
        raise GpxRejected(f"The file is too large (over {MAX_BYTES // 1024**2} MB).")
    try:
        parts = _read(data)
    except _Refused as e:
        raise GpxRejected("This file can't be used: it holds a document type, which a GPX course doesn't need.") from e
    except (expat.ExpatError, ValueError, KeyError, LookupError) as e:
        raise GpxRejected("This isn't a GPX file the app can read. Export the course again as GPX.") from e
    points: list[tuple[float, float]] = []
    distance = 0.0
    seen = 0
    for part in parts:
        seen += len(part)
        before: Point | None = None  # a gap between segments isn't ridden
        for p in part:
            if p[2] is None:
                continue
            if before is not None:
                distance += _metres(before, p)
            if not points or distance > points[-1][0]:
                points.append((distance, p[2]))
            before = p
    if not seen:
        raise GpxRejected("The file has no track or route in it.")
    if not points:
        raise GpxRejected("The file has no elevation, so its climbing can't be read. Type the climbing instead.")
    file_km = distance / 1000
    if file_km < MIN_KM:
        raise GpxRejected("The course in the file is too short to use.")
    if file_km > km * TOO_LONG:
        raise GpxRejected(f"The file is much longer than the {leg} leg. Use a file of the {leg} course alone.")
    return LegCourse(file_km=round(file_km, 2), slopes=from_profile(points, STEP_M))
