"""The route of a finished outdoor workout, drawn by the app from the positions in its FIT file
(docs/design/screens/workout.html): a line with a start, a finish and a scale, in the Web Mercator projection street
maps use, so shapes aren't stretched and streets fit under it.

The page gets the line in the picture's own pixels, thinned, never the coordinates. Streets behind it are a setting,
off by default (`Settings.route_streets`): only then does the page name map pictures (tiles) for the browser to load
from a map service (`Tiles`). Nothing here asks anyone for anything, and nothing here is logged. Pure.

`cleaned` leaves out wild positions, `thinned` thins the line, with gaps for pauses and lost GPS, and `Picture.spots`
is where each point of the charts was, so `static/workout.js` can move the marker. The map service is
``TRI_PLANNER_MAP_TILES``, OpenStreetMap's by default.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

# Positions

# Faster than any swim, ride or run: a jump past this (and past what GPS noise makes of standing still) isn't one.
MAX_SPEED = 45.0  # m/s
NOISE_M = 30.0
# A stretch cut off by jumps on both sides needs this many positions to count.
FEWEST = 5
# Missing positions for up to this long are bridged; longer is a gap in the line.
BRIDGED_S = 10
# Under this from end to end it is a watch standing still (a trainer in a garage), not a route.
SMALLEST_M = 50.0
EARTH_M = 40_075_016.7  # around the equator
MAX_LATITUDE = 85.05  # where the projection ends

SEMICIRCLES = 180 / 2**31

Position = tuple[float, float]  # latitude and longitude, in degrees


def position(lat: float | None, long: float | None) -> Position | None:
    """A FIT record's position in degrees; None when it is missing, impossible or 0, 0 (no fix yet)."""
    if lat is None or long is None:
        return None
    lat, long = lat * SEMICIRCLES, long * SEMICIRCLES
    if abs(lat) > 90 or abs(long) > 180 or (abs(lat) < 1e-4 and abs(long) < 1e-4):
        return None
    return lat, long


def metres(a: Position, b: Position) -> float:
    """Between two positions, the short way around."""
    east = (b[1] - a[1] + 180) % 360 - 180
    across = east * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(b[0] - a[0], across) * EARTH_M / 360


def cleaned(times: Sequence[datetime], found: Sequence[Position | None]) -> list[Position | None]:
    """The positions without the wild ones: those no athlete could have reached from the rest in the time between.
    The longest stretch without a jump is trusted, and the others count when they can be reached from it. Longitudes
    run on past 180° when a route crosses that meridian, so neighbours stay neighbours."""
    pieces: list[list[int]] = []
    for i, p in enumerate(found):
        if p is None:
            continue
        if pieces and _reachable(times, found, pieces[-1][-1], i):
            pieces[-1].append(i)
        else:
            pieces.append([i])
    if not pieces:
        return [None] * len(found)
    trusted = max(range(len(pieces)), key=lambda n: len(pieces[n]))
    kept = {trusted}
    for order in (range(trusted + 1, len(pieces)), range(trusted - 1, -1, -1)):
        last = pieces[trusted]
        for n in order:
            piece = pieces[n]
            ends = (last[-1], piece[0]) if n > trusted else (piece[-1], last[0])
            if len(piece) >= FEWEST and _reachable(times, found, *ends):
                kept.add(n)
                last = piece
    out: list[Position | None] = [None] * len(found)
    before = None
    for n in sorted(kept):
        for i in pieces[n]:
            lat, long = found[i]
            if before is not None:
                long += 360 * round((before - long) / 360)
            before = long
            out[i] = (lat, long)
    return out


def _reachable(times, found, i: int, j: int) -> bool:
    return metres(found[i], found[j]) <= NOISE_M + MAX_SPEED * (times[j] - times[i]).total_seconds()


# Streets

TILES_ENV = "TRI_PLANNER_MAP_TILES"
CREDIT_ENV = "TRI_PLANNER_MAP_CREDIT"
# https://operations.osmfoundation.org/policies/tiles/: its exact address, the credit always in view, the site's
# address as the Referer (`_workout_stats.html` asks for the origin only), only the tiles in view.
OSM_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_CREDIT = "© OpenStreetMap contributors"
OSM_COPYRIGHT = "https://www.openstreetmap.org/copyright"
TILE_PX = 256
MAX_ZOOM = 19


@dataclass(frozen=True)
class Tiles:
    """The map service behind the routes: its tiles' address and the credit it asks for."""

    address: str = OSM_TILES
    credit: str = OSM_CREDIT

    @property
    def credit_href(self) -> str | None:
        return OSM_COPYRIGHT if "OpenStreetMap" in self.credit else None

    @property
    def host(self) -> str:
        return self.address.split("//", 1)[1].split("/", 1)[0].rsplit("@", 1)[-1]

    def url(self, z: int, x: int, y: int) -> str:
        return self.address.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))


def tiles_from_env(env: Mapping[str, str] | None = None) -> Tiles | None:
    """The map service this server names, OpenStreetMap's by default; None when what it names isn't a tile address."""
    env = os.environ if env is None else env
    address = env.get(TILES_ENV, "").strip() or OSM_TILES
    if not address.startswith(("https://", "http://")) or any(k not in address for k in ("{z}", "{x}", "{y}")):
        return None
    return Tiles(address, env.get(CREDIT_ENV, "").strip() or OSM_CREDIT)


# The picture


@dataclass(frozen=True)
class Frame:
    size: str
    width: int
    height: int
    pad: int


# As wide as the charts of the same size (`workout_stats.DESKTOP`, `PHONE`), so a pixel is about a pixel on screen.
FRAMES = (Frame("desktop-only", 760, 320, 32), Frame("phone-only", 326, 240, 28))
THINNED_PX = 0.4
# The closest look, in pixels around the equator: a lap of a track fills the picture, GPS noise doesn't.
CLOSEST = TILE_PX * 2**18
# A break in the line worth a word.
SEEN_GAP_PX = 8


@dataclass(frozen=True)
class Tile:
    href: str
    left: str
    top: str
    width: str
    height: str


@dataclass(frozen=True)
class Picture:
    """The route in one frame; every place in it is in the frame's pixels."""

    frame: Frame
    path: str
    start: tuple[float, float]
    finish: tuple[float, float]
    scale_px: float
    scale: str
    # Where each point of the charts was; None without a position there.
    spots: list[tuple[float, float] | None]
    gaps: bool
    tiles: list[Tile] = field(default_factory=list)


@dataclass(frozen=True)
class Route:
    label: str
    pictures: list[Picture]
    streets: Tiles | None = None

    @property
    def gaps(self) -> bool:
        return any(p.gaps for p in self.pictures)


def _world(lat: float, long: float) -> tuple[float, float]:
    """Web Mercator: 0 to 1 from west to east and from north to south."""
    lat = math.radians(min(max(lat, -MAX_LATITUDE), MAX_LATITUDE))
    return (long + 180) / 360, (1 - math.asinh(math.tan(lat)) / math.pi) / 2


def _lines(lat, long, breaks: Sequence[int]) -> list[list[tuple[int, float, float]]]:
    """The route's unbroken stretches: (the second, x, y). A pause or lost GPS starts another."""
    lines: list[list[tuple[int, float, float]]] = []
    cuts, last = set(breaks), None
    paused = False
    for i, (a, b) in enumerate(zip(lat, long, strict=True)):
        paused = paused or i in cuts
        if a is None or b is None:
            continue
        if last is None or paused or i - last > BRIDGED_S:
            lines.append([])
        lines[-1].append((i, *_world(a, b)))
        last, paused = i, False
    return lines


def route(
    lat: Sequence[float | None] | None,
    long: Sequence[float | None] | None,
    breaks: Sequence[int],
    points: int,
    distance: str,
    miles: bool,
    tiles: Tiles | None = None,
) -> Route | None:
    """The route to draw, from a position a second (`workout_stats.Recording`); None without one. ``breaks``: the
    seconds training started again after a pause. ``points``: how many the charts have (`spots`). ``distance``: the
    workout's, in words."""
    if lat is None or long is None:
        return None
    lines = _lines(lat, long, breaks)
    known = [p for line in lines for p in line]
    if len(known) < 2:
        return None
    xs, ys = [p[1] for p in known], [p[2] for p in known]
    box = (min(xs), min(ys), max(xs), max(ys))
    middle = math.atan(math.sinh(math.pi * (1 - box[1] - box[3])))
    around = EARTH_M * math.cos(middle)  # metres in the whole width of the map, here
    east, south = (box[2] - box[0]) * around, (box[3] - box[1]) * around
    if math.hypot(east, south) < SMALLEST_M:
        return None
    return Route(
        _label(distance, known, around, east, south, miles),
        [_picture(f, lines, box, around, len(lat), points, miles, tiles) for f in FRAMES],
        tiles,
    )


def _picture(f: Frame, lines, box, around: float, seconds: int, points: int, miles: bool, tiles) -> Picture:
    wide, high = box[2] - box[0], box[3] - box[1]
    scale = min(
        (f.width - 2 * f.pad) / wide if wide else math.inf, (f.height - 2 * f.pad) / high if high else math.inf, CLOSEST
    )
    west = (box[0] + box[2]) / 2 - f.width / 2 / scale
    north = (box[1] + box[3]) / 2 - f.height / 2 / scale

    def at(p) -> tuple[float, float]:
        return round((p[1] - west) * scale, 1), round((p[2] - north) * scale, 1)

    drawn = [[at(p) for p in line] for line in lines]
    path = " ".join(
        "M" + "L".join(f"{x:g} {y:g}" for x, y in thinned(line, THINNED_PX)) for line in drawn if len(line) > 1
    )
    second = {p[0]: xy for line, places in zip(lines, drawn, strict=True) for p, xy in zip(line, places, strict=True)}
    length, words = _scale(around / scale, f.width / 4, miles)
    return Picture(
        frame=f,
        path=path,
        start=drawn[0][0],
        finish=drawn[-1][-1],
        scale_px=round(length, 1),
        scale=words,
        spots=[_spot(second, i * seconds // points, (i + 1) * seconds // points) for i in range(points)],
        gaps=any(math.dist(a[-1], b[0]) >= SEEN_GAP_PX for a, b in zip(drawn, drawn[1:], strict=False)),
        tiles=_tiles(f, west, north, scale, tiles) if tiles else [],
    )


def _spot(second: Mapping[int, tuple[float, float]], start: int, end: int) -> tuple[float, float] | None:
    """Where the athlete was in the middle of a chart point's seconds, or as near to it as is known."""
    middle = (start + end - 1) / 2
    known = [i for i in range(start, end) if i in second]
    return second[min(known, key=lambda i: abs(i - middle))] if known else None


def thinned(line: Sequence[tuple[float, float]], off: float) -> list[tuple[float, float]]:
    """The line with only the points it needs to stay within ``off`` of itself (Douglas and Peucker's way)."""
    points = [line[0]]
    for p in line[1:-1]:
        if math.dist(p, points[-1]) >= off:
            points.append(p)
    points.append(line[-1])
    keep = {0, len(points) - 1}
    left = [(0, len(points) - 1)]
    while left:
        a, b = left.pop()
        far, at = off, None
        for i in range(a + 1, b):
            away = _off_line(points[i], points[a], points[b])
            if away > far:
                far, at = away, i
        if at is not None:
            keep.add(at)
            left += [(a, at), (at, b)]
    return [points[i] for i in sorted(keep)]


def _off_line(p, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    long = dx * dx + dy * dy
    t = min(max(((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / long, 0), 1) if long else 0
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _tiles(f: Frame, west: float, north: float, scale: float, tiles: Tiles) -> list[Tile]:
    """The map's tiles behind the picture and no more, at the zoom whose own size is nearest."""
    zoom = min(max(round(math.log2(scale / TILE_PX)), 0), MAX_ZOOM)
    across = 2**zoom
    px = scale / across
    out = []
    for row in range(math.floor(north * across), math.ceil((north + f.height / scale) * across)):
        if not 0 <= row < across:
            continue
        for column in range(math.floor(west * across), math.ceil((west + f.width / scale) * across)):
            left, top = (column / across - west) * scale, (row / across - north) * scale
            out.append(
                Tile(
                    tiles.url(zoom, column % across, row),
                    f"{left / f.width * 100:.3f}%",
                    f"{top / f.height * 100:.3f}%",
                    f"{px / f.width * 100:.3f}%",
                    f"{px / f.height * 100:.3f}%",
                )
            )
    return out


# In words

M_PER_MILE = 1609.344
M_PER_FOOT = 0.3048
NICE = (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000)
POINTS = ("north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west")


def _scale(m_per_px: float, most_px: float, miles: bool) -> tuple[float, str]:
    """The scale bar: its length and what that is on the ground."""
    small, big = (M_PER_FOOT, M_PER_MILE) if miles else (1.0, 1000.0)
    options = [(n * small, f"{n:,} {'ft' if miles else 'm'}") for n in NICE if n * small < big]
    options += [(n * big, f"{n:,} {'mi' if miles else 'km'}") for n in NICE]
    length, words = max((o for o in options if o[0] / m_per_px <= most_px), default=options[0])
    return length / m_per_px, words


def _far(m: float, miles: bool) -> str:
    unit, small, name = (M_PER_MILE, M_PER_FOOT, "ft") if miles else (1000.0, 1.0, "m")
    if m < unit / 2:
        return f"{max(round(m / small, -1), 10):.0f} {name}"
    return f"{m / unit:.1f} {'mi' if miles else 'km'}"


def _label(distance: str, known, around: float, east: float, south: float, miles: bool) -> str:
    """The route in words, for who can't see it: how far, where it ends from its start, and how much ground."""
    dx = (known[-1][1] - known[0][1]) * around
    dy = (known[0][2] - known[-1][2]) * around
    apart = math.hypot(dx, dy)
    if apart <= max(100.0, 0.02 * math.hypot(east, south)):
        end = "It finishes where it started"
    else:
        way = POINTS[round(math.degrees(math.atan2(dx, dy)) / 45) % 8]
        end = f"It finishes {_far(apart, miles)} {way} of the start"
    return (
        f"The route{', ' + distance if distance else ''}. {end}, and covers {_far(east, miles)} from west to east "
        f"and {_far(south, miles)} from south to north."
    )
