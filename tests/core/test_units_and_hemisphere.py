"""The outdoor riding months follow the hemisphere, and race distances and body weight follow the unit choice (made-up
places and figures only)."""

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_app import _settings_form

from tri_planner.core.settings import (
    NORTH_RIDE_MONTHS,
    SOUTH_RIDE_MONTHS,
    DistanceUnit,
    Location,
    Settings,
    SweatTest,
    outdoor_months_for,
)
from tri_planner.planning.races import HALF, OLYMPIC, format_km
from tri_planner.sources.geocoding import Place
from tri_planner.web.app import create_app
from tri_planner.web.settings_form import settings_from_form

PLACES = {
    "Northtown": Place(latitude=44.6, longitude=-79.4, timezone="America/Toronto"),
    "Southtown": Place(latitude=-33.9, longitude=151.2, timezone="Australia/Sydney"),
}


def geocode(name: str) -> Place:
    return PLACES[name]


def form_for(settings: Settings, **kw) -> dict:
    """The Settings form as the page posts it for ``settings``, with ``kw`` changed."""
    months = settings.outdoor_ride_months
    return {"outdoor_from": str(months[0]), "outdoor_to": str(months[1]), **kw}


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db", today=lambda: date(2027, 1, 6), geocode=geocode, run_jobs=False)
    with TestClient(app) as c:
        yield sign_in(c)


# The outdoor riding months


def test_the_default_months_follow_the_hemisphere():
    assert outdoor_months_for(None) == NORTH_RIDE_MONTHS == (5, 10)
    assert outdoor_months_for(Location(name="Southtown", latitude=-33.9, longitude=151.2)) == SOUTH_RIDE_MONTHS
    south = Settings(outdoor_ride_months=SOUTH_RIDE_MONTHS)
    assert [m for m in range(1, 13) if south.ride_outdoors(m)] == [1, 2, 3, 4, 10, 11, 12]


def test_a_southern_place_moves_the_months_the_athlete_never_changed(client):
    form = _settings_form(client) | {"place": "Southtown", "timezone": "UTC"}
    r = client.post("/settings", data=form)
    assert "Saved." in r.text
    s = client.app.state.store.settings()
    assert s.outdoor_ride_months == SOUTH_RIDE_MONTHS and s.timezone == "Australia/Sydney"
    # Back north: the months follow again, since they are still the default for where the athlete was.
    form = _settings_form(client) | {"place": "Northtown", "outdoor_from": "10", "outdoor_to": "4"}
    client.post("/settings", data=form)
    assert client.app.state.store.settings().outdoor_ride_months == NORTH_RIDE_MONTHS


def test_months_the_athlete_changed_stay_when_the_place_does():
    own = Settings(outdoor_ride_months=(4, 11))
    moved = settings_from_form(own, _form(own, place="Southtown"), geocode, date(2027, 1, 6))
    assert moved.location is not None and moved.outdoor_ride_months == (4, 11)
    # Changed by hand in the same save as the place: the athlete's months win.
    fresh = Settings()
    both = settings_from_form(fresh, _form(fresh, place="Southtown", outdoor_from="9", outdoor_to="3"), geocode)
    assert both.outdoor_ride_months == (9, 3)


def _form(settings: Settings, **kw) -> dict:
    """The full Settings form (`test_app._settings_form`) for ``settings``, its months as they are, with ``kw``."""
    store = SimpleNamespace(settings=lambda: settings)
    client = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(store=store)))
    return {**_settings_form(client), **form_for(settings), "timezone": settings.timezone, **kw}


def test_setup_step_7_sets_the_months_from_the_place(tmp_path):
    from tri_planner.web.setup import read_location

    s = read_location(Settings(), {"place": "Southtown"}, date(2027, 1, 6), geocode)
    assert s.outdoor_ride_months == SOUTH_RIDE_MONTHS


# Race distances and body weight in the athlete's units


def test_race_distances_follow_miles():
    assert format_km(HALF.km) == "113 km" and format_km(HALF.km, miles=True) == "70 mi"
    assert HALF.summary_in(True) == "1.2 mi swim, 56 mi bike, 13.1 mi run."
    assert OLYMPIC.summary_in(False) == OLYMPIC.summary == "1.5 km swim, 40 km bike, 10 km run."


def test_with_miles_the_pages_show_miles_and_pounds(client):
    store = client.app.state.store
    store.save_settings(
        Settings(
            race_name="Synthetic 70.3",
            distance_unit=DistanceUnit.MILES,
            body_weight_kg=68.0,
            sweat_test=SweatTest(before_kg=68.0, after_kg=67.2, drunk_ml=500, minutes=60),
        )
    )
    season = client.get("/season").text
    assert "· 70 mi" in season and "113 km" not in season
    assert "1.2 mi swim, 56 mi bike, 13.1 mi run." in client.get("/settings/race").text
    settings = client.get("/settings/location").text
    assert 'name="body_weight" type="number" min="44" max="660" step="0.1" value="149.9"' in settings
    assert '<span class="unit">lb, used when no source sends it</span>' in settings
    assert 'name="sweat_before" type="number" min="44" max="660" step="0.1" value="149.9"' in settings


def test_pounds_typed_are_stored_as_kilograms_and_unchanged_ones_dont_drift():
    miles = Settings(distance_unit=DistanceUnit.MILES, body_weight_kg=68.0)
    same = settings_from_form(miles, _form(miles, body_weight="149.9"), geocode)
    assert same.body_weight_kg == 68.0
    typed = settings_from_form(miles, _form(miles, body_weight="150"), geocode)
    assert typed.body_weight_kg == pytest.approx(68.04, abs=0.01)
    sweat = settings_from_form(
        miles, _form(miles, sweat_before="150", sweat_after="148", sweat_drunk="500", sweat_minutes="60"), geocode
    )
    assert sweat.sweat_test is not None
    assert sweat.sweat_test.before_kg == pytest.approx(68.04, abs=0.01)
    # In km the weight is kilograms, as before.
    km = settings_from_form(Settings(), _form(Settings(), body_weight="70.5"), geocode)
    assert km.body_weight_kg == 70.5


def test_custom_legs_are_typed_in_the_athletes_unit():
    miles = Settings(
        distance_unit=DistanceUnit.MILES, race_type="custom", custom_legs_km={"swim": 1.9, "bike": 90.0, "run": 21.1}
    )
    legs = {"race_type": "custom", "custom_swim_km": "1.181", "custom_bike_km": "60", "custom_run_km": "13.11"}
    s = settings_from_form(miles, _form(miles, **legs), geocode)
    assert s.custom_legs_km["swim"] == 1.9, "left as shown: unchanged"
    assert s.custom_legs_km["bike"] == pytest.approx(96.56, abs=0.01)
    assert s.custom_legs_km["run"] == pytest.approx(21.098, abs=0.01)


def test_the_setup_summary_says_pounds(tmp_path):
    from tri_planner.web.setup import summary_lines

    rows = summary_lines(Settings(distance_unit=DistanceUnit.MILES, body_weight_kg=68.0), date(2026, 12, 1))
    assert any("149.9 lb" in line for _, _, line in rows)
