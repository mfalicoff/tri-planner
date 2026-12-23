"""A finished workout's route (`route`) and the pages that show it. Every route here is invented, in the open sea."""

import json
import math
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in

from tri_planner.core.settings import DistanceUnit, Settings
from tri_planner.planning.activity import Activity
from tri_planner.replanning.service import weeks_to_replan
from tri_planner.sources import macrofactor
from tri_planner.storage.store import Store
from tri_planner.training import route, workout_stats
from tri_planner.web.app import create_app
from tri_planner.web.settings_form import location_from_form

START = datetime(2027, 1, 11, 7, tzinfo=UTC)
LAT, LONG = 30.0, -40.0  # open sea
DEGREE = route.EARTH_M / 360


def square(i: int, side: int = 300, lat: float = LAT, long: float = LONG) -> tuple[float, float]:
    """A square ridden at 5 m/s, ``side`` seconds a side: north, east, south, west."""
    leg, k = divmod(i % (4 * side), side)
    north = (k, side, side - k, 0)[leg]
    east = (0, k, side, side - k)[leg]
    return lat + north * 5 / DEGREE, long + east * 5 / DEGREE / math.cos(math.radians(lat))


def ride(seconds: int = 1200, where=square) -> list[dict]:
    out = []
    for i in range(seconds):
        lat, long = where(i) or (None, None)
        out.append(
            {
                "timestamp": START + timedelta(seconds=i),
                "heart_rate": 140,
                "distance": i * 5.0,
                "power": 180,
                "position_lat": lat,
                "position_long": long,
            }
        )
    return out


def drawn(rows, timer=None, tiles=None, miles=False, points=240) -> route.Route | None:
    r = workout_stats.read(fit_file(rows, timer=timer))
    return route.route(r.lat, r.long, r.breaks, min(points, r.seconds), "6.00 km", miles, tiles)


def lines(path: str) -> list[list[tuple[float, float]]]:
    return [[tuple(map(float, p.split())) for p in part.split("L")] for part in path.split("M") if part.strip()]


def test_a_square_is_square_and_thinned_to_its_corners():
    for picture in drawn(ride()).pictures:
        (line,) = lines(picture.path)
        assert len(line) <= 7
        xs, ys = [x for x, _ in line], [y for _, y in line]
        assert max(xs) - min(xs) == pytest.approx(max(ys) - min(ys), abs=1)  # not stretched at 30° north
        f = picture.frame
        assert min(xs) >= f.pad and max(ys) <= f.height - f.pad + 0.1
        assert ys[1] < ys[0]  # north is up
        assert math.dist(picture.start, picture.finish) < 2 and not picture.gaps


def test_the_line_stays_close_to_every_position():
    def bends(i):
        return LAT + i * 4 / DEGREE, LONG + 300 * math.sin(i / 90) / DEGREE

    r = workout_stats.read(fit_file(ride(3600, bends)))
    picture = drawn(ride(3600, bends)).pictures[0]
    (line,) = lines(picture.path)
    assert len(line) < 400
    for spot in picture.spots:
        assert min(route._off_line(spot, a, b) for a, b in zip(line, line[1:], strict=False)) < 1
    assert len(r.lat) == 3600


def test_chart_points_and_route_points_are_the_same_moments():
    picture = drawn(ride()).pictures[0]
    assert len(picture.spots) == 240
    # Point 60 of 240 is a quarter of the way: the square's second corner.
    ys, xs = [s[1] for s in picture.spots], [s[0] for s in picture.spots]
    assert ys[60] == pytest.approx(min(ys), abs=2) and xs[60] == pytest.approx(min(xs), abs=4)
    assert xs[120] == pytest.approx(max(xs), abs=4) and ys[120] == pytest.approx(min(ys), abs=4)


def test_lost_gps_leaves_a_gap_and_no_marker():
    picture = drawn(ride(where=lambda i: None if 400 <= i < 500 else square(i))).pictures[0]
    assert len(lines(picture.path)) == 2 and picture.gaps
    assert picture.spots[90] is None and picture.spots[79] is not None and picture.spots[101] is not None


def test_a_few_missing_positions_are_bridged():
    every_third = drawn(ride(where=lambda i: square(i) if i % 3 == 0 else None)).pictures[0]
    assert len(lines(every_third.path)) == 1 and not every_third.gaps


def test_moving_while_paused_leaves_a_gap():
    timer = [(START + timedelta(seconds=400), True), (START + timedelta(seconds=500), False)]
    whole = drawn(ride(), timer=timer).pictures[0]
    assert len(lines(whole.path)) == 2 and whole.gaps
    rows = ride()
    del rows[400:500]  # no records at all
    assert drawn(rows).pictures[0].gaps


def test_wild_and_empty_positions_do_not_touch_the_picture():
    plain = drawn(ride()).pictures[0]
    wild = {300: (-20.0, 100.0), 301: (0.0, 0.0), 700: (LAT + 0.5, LONG), 0: (LAT + 3, LONG)}
    odd = drawn(ride(where=lambda i: wild.get(i) or square(i))).pictures[0]
    assert odd.scale == plain.scale and odd.scale_px == pytest.approx(plain.scale_px, abs=0.5)
    assert len(lines(odd.path)) == 1


def test_a_first_fix_somewhere_else_is_left_out():
    odd = drawn(ride(where=lambda i: (LAT + 2, LONG + 2) if i < 60 else square(i))).pictures[0]
    assert odd.scale == drawn(ride()).pictures[0].scale and odd.spots[0] is None


def test_a_route_across_the_180th_meridian_stays_in_one_piece():
    def where(i):
        lat, long = square(i, long=179.995)
        return lat, (long + 180) % 360 - 180

    here, there = drawn(ride()).pictures[0], drawn(ride(where=where), tiles=route.Tiles()).pictures[0]
    assert len(lines(there.path)) == 1 and there.scale == here.scale
    columns = {int(re.search(r"/(\d+)/\d+\.png", t.href)[1]) for t in there.tiles}
    zoom = int(re.search(r"org/(\d+)/", there.tiles[0].href)[1])
    assert 0 in columns and 2**zoom - 1 in columns  # both edges of the map


def test_nothing_to_draw():
    assert drawn(ride(where=lambda i: None)) is None
    assert drawn(ride(where=lambda i: (0.0, 0.0))) is None
    still = drawn(ride(where=lambda i: (LAT + math.sin(i) * 5 / DEGREE, LONG)))
    assert still is None  # a trainer by the window
    assert route.route(None, None, (), 240, "", False) is None


def test_the_words_say_distance_and_shape_without_coordinates():
    label = drawn(ride()).label
    assert label == (
        "The route, 6.00 km. It finishes where it started, and covers 1.5 km from west to east and 1.5 km from south "
        "to north."
    )
    half = drawn(ride(600), miles=True)
    assert "It finishes 1.3 mi north-east of the start" in half.label
    assert half.pictures[0].scale.endswith(("mi", "ft"))


def test_tiles_cover_the_picture_and_no_more():
    tiles = route.Tiles("https://tiles.example/{z}/{x}/{y}.png", "© Someone")
    for picture in drawn(ride(), tiles=tiles).pictures:
        f = picture.frame
        size = float(picture.tiles[0].width[:-1]) * f.width / 100
        assert 180 <= size <= 363
        lefts = {float(t.left[:-1]) * f.width / 100 for t in picture.tiles}
        tops = {float(t.top[:-1]) * f.height / 100 for t in picture.tiles}
        assert min(lefts) <= 0 < min(lefts) + size and max(lefts) < f.width <= max(lefts) + size + 0.1
        assert min(tops) <= 0 < min(tops) + size and max(tops) < f.height <= max(tops) + size + 0.1
        assert len(picture.tiles) == len(lefts) * len(tops) <= 18


def test_a_tile_lies_where_its_place_is_drawn():
    """The tile that holds the start, by the usual formula, is the one drawn under the start."""
    picture = drawn(ride(), tiles=route.Tiles()).pictures[0]
    z = int(re.search(r"org/(\d+)/", picture.tiles[0].href)[1])
    lat = math.radians(LAT)
    x = int((LONG + 180) / 360 * 2**z)
    y = int((1 - math.log(math.tan(lat) + 1 / math.cos(lat)) / math.pi) / 2 * 2**z)
    tile = next(t for t in picture.tiles if t.href == f"https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    f = picture.frame
    left, top, wide, high = (float(v[:-1]) / 100 for v in (tile.left, tile.top, tile.width, tile.height))
    assert left * f.width - 1 <= picture.start[0] <= (left + wide) * f.width + 1
    assert top * f.height - 1 <= picture.start[1] <= (top + high) * f.height + 1


def test_the_server_names_the_map_service():
    assert route.tiles_from_env({}) == route.Tiles()
    own = {route.TILES_ENV: "https://maps.example/t/{z}/{x}/{y}.png?key=1", route.CREDIT_ENV: "© Example"}
    tiles = route.tiles_from_env(own)
    assert tiles.url(3, 2, 1) == "https://maps.example/t/3/2/1.png?key=1"
    assert (tiles.host, tiles.credit, tiles.credit_href) == ("maps.example", "© Example", None)
    assert route.tiles_from_env({route.TILES_ENV: "https://maps.example/{x}/{y}.png"}) is None
    assert route.tiles_from_env({route.TILES_ENV: "javascript:{z}{x}{y}"}) is None


# The pages


def saved(store: Store, sid: str = "1", type_key: str = "road_biking", sport: str = "bike", rows=None) -> str:
    a = Activity("garmin", sid, sport, type_key, None, START, 1200.0, 6000.0, utc_offset_min=0)
    store.save_activity(a, fit_file(rows or ride()))
    return f"/activity/garmin/{sid}"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv(route.TILES_ENV, raising=False)
    app = create_app(tmp_path / "t.db", today=lambda: START.date(), run_jobs=False, geocode=lambda name: None)
    app.state.store.save_settings(Settings(plan_start=START.date(), race_date=START.date() + timedelta(weeks=20)))
    with TestClient(app) as c:
        sign_in(c)
        yield c


def test_the_page_draws_the_route_without_naming_a_place_or_another_site(client):
    html = client.get(saved(client.app.state.store)).text
    assert "Route</h3>" in html and html.count('class="way"') == 2 and 'data-route="map-1"' in html
    assert "<img" not in html and "openstreetmap" not in html
    for text in (f"{LAT:.2f}", f"{LONG:.2f}", str(round(LAT / route.SEMICIRCLES))[:5]):
        assert text not in html
    spots = json.loads(re.search(r'data-spots="([^"]*)"', html)[1])
    points = json.loads(re.search(r'data-points="([^"]*)"', html)[1].replace("&#34;", '"'))
    assert len(spots) == len(points["at"])


def test_streets_are_tiles_with_their_credit_and_only_the_sites_address(client):
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"route_streets": True}))
    html = client.get(saved(store, "secret-id")).text
    images = re.findall(r"<img [^>]*>", html)
    assert images and all('loading="lazy"' in i for i in images)
    assert all('referrerpolicy="strict-origin-when-cross-origin"' in i for i in images)
    assert all(re.search(r'src="https://tile\.openstreetmap\.org/\d+/\d+/\d+\.png"', i) for i in images)
    assert html.count("© OpenStreetMap contributors</a>") == 2


@pytest.mark.parametrize(
    ("type_key", "sport", "shown"),
    [
        ("open_water_swimming", "swim", True),
        ("lap_swimming", "swim", False),
        ("virtual_ride", "bike", False),  # an invented place's positions
        ("indoor_cycling", "bike", False),
        ("hiking", "other", True),
    ],
)
def test_which_workouts_have_a_route(client, type_key, sport, shown):
    html = client.get(saved(client.app.state.store, "1", type_key, sport)).text
    assert ("Route</h3>" in html) is shown


def test_no_positions_say_nothing(client):
    rows = [{k: v for k, v in r.items() if not k.startswith("position")} for r in ride()]
    html = client.get(saved(client.app.state.store, rows=rows)).text
    assert "Over the workout" in html and "Route" not in html and "GPS" not in html


def test_the_setting_is_off_by_default_and_changes_no_plan(client):
    page = client.get("/settings/location").text
    assert 'name="route_streets">' in page and "tile.openstreetmap.org" in page
    old = client.app.state.store.settings()
    nowhere = lambda name: None  # noqa: E731
    assert not old.route_streets and "route_streets" not in location_from_form(old, {}, nowhere)
    on = location_from_form(old, {"route_streets_shown": "1", "route_streets": "on"}, nowhere)
    assert on["route_streets"] is True
    assert location_from_form(old, {"route_streets_shown": "1"}, nowhere)["route_streets"] is False
    assert weeks_to_replan(client.app.state.store, old, old.model_copy(update=on), START.date()) == []


def test_miles(client):
    store = client.app.state.store
    macrofactor.ensure_tables(store)
    store.save_settings(store.settings().model_copy(update={"distance_unit": DistanceUnit.MILES}))
    assert "The route, 3.73 mi." in client.get(saved(store)).text


def test_no_coordinates_in_the_logs(client, caplog):
    with caplog.at_level(0):
        client.get(saved(client.app.state.store))
    assert not any(text in caplog.text for text in ("30.0", "-40.0", "position"))
