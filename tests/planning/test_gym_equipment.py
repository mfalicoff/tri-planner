"""Indoor rides and runs at home or at a gym with the equipment for them (MAZ-465): the trainer at home is the place
for an indoor ride whatever home training hours the athlete types into Settings or setup, a gym's bikes and
treadmills are never assumed, a ride the home hours keep from the start of its window moves into them, home is
preferred over the gym inside them, and Today, the session page and the calendar feed name the right place.
Synthetic data only."""

from datetime import date, time
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in
from test_settings_rejected import changed, page_form

from tri_planner.core.settings import Facility, FacilityHours, Settings, Window
from tri_planner.planning import places
from tri_planner.planning.plan import season
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.trade_offs import explain
from tri_planner.planning.venues import indoor_place, placement_place
from tri_planner.planning.week_types import ScheduleRequest, minute_of
from tri_planner.replanning.service import week_schedule
from tri_planner.sending import calendar_feed
from tri_planner.web import setup
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 6)  # winter: rides default to indoors
MONDAY = date(2027, 1, 4)
INDOOR_SPORTS = (Sport.RUN, Sport.BIKE, Sport.BRICK)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: TODAY)
    with TestClient(app) as c:
        yield sign_in(c)


@pytest.fixture
def fresh(tmp_path):
    """A first run: no settings saved yet, so the setup runs."""
    app = create_app(tmp_path / "test.db", today=lambda: TODAY)
    with TestClient(app) as c:
        yield sign_in(c)


def post_settings(client, unticked: tuple[str, ...] = (), path: str = "/settings/facilities", **values) -> Settings:
    """Save the Settings page as the athlete would: its form as shown, these fields typed, these boxes unticked."""
    form = [(k, v) for k, v in page_form(client, path) if k not in unticked]
    data: dict[str, list[str]] = {}
    for k, v in changed(form, **values):
        data.setdefault(k, []).append(v)
    r = client.post("/settings", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text[:500]
    return client.app.state.store.settings()


def indoor_sessions(client, weeks: int = 3):
    store = client.app.state.store
    s = store.settings()
    out = []
    for week in [w for w in season(s) if w.start >= MONDAY][:weeks]:
        schedule = week_schedule(store, week, TODAY)
        assert_hard_rules(s, schedule)
        out += [(week.start, p) for p in schedule.placements if p.indoor and p.session.sport in INDOOR_SPORTS]
    return s, out


HOME_HOURS = [("", ""), ("7:00–21:00", ""), ("", "9:00–21:00"), ("8:00–21:00", "9:00–21:00")]


@pytest.mark.parametrize(("weekdays", "weekends"), HOME_HOURS)
def test_every_indoor_ride_is_on_the_trainer_whatever_home_hours_are_typed(client, weekdays, weekends):
    """The trainer on, the gym open from 5:30 with 30 minutes to get there and nothing ticked for it: home hours left
    empty, set for weekdays only, weekends only or both, every indoor ride is on the trainer at home, with no trip to
    the gym, on Today, the session page and in the calendar feed."""
    s = post_settings(client, home_weekdays=weekdays, home_weekends=weekends, travel_gym="30")
    assert s.home_trainer and not s.gym_bikes and s.travel_to(Facility.GYM) == 30
    for d in range(7):
        assert s.home_on(d) != [], "an empty field never closes home training"
    s, sessions = indoor_sessions(client)
    rides = [(m, p) for m, p in sessions if p.session.sport in (Sport.BIKE, Sport.BRICK)]
    assert rides, "a winter week has indoor rides"
    for monday, p in rides:
        name = f"{p.session.name} on day {p.day} at {p.start}"
        assert indoor_place(s, p) is None and placement_place(s, p) is None, f"{name} is at the gym"
        assert places.place(s, p)[0].startswith("Indoor trainer"), name
        events = calendar_feed.placement_events(s, monday, p, ZoneInfo(s.timezone))
        assert all("Indoor trainer at home" in e.description for e in events), name
        assert not any("Gym" in e.description for e in events), name


def test_a_ride_before_the_home_hours_moves_into_them_and_says_so(client):
    """Weekend home hours from 9:00 and a 7:00–12:00 window: without bikes at the gym the ride starts at 9:00 or
    later, and Trade-offs says why when the hours set its start."""
    post_settings(client, home_weekdays="8:00–21:00", home_weekends="9:00–21:00")
    s, sessions = indoor_sessions(client)
    weekend = [p for _, p in sessions if p.day >= 5 and p.session.sport in (Sport.BIKE, Sport.BRICK)]
    assert weekend
    assert all(minute_of(p.start) >= 9 * 60 for p in weekend)
    store = client.app.state.store
    week = next(w for w in season(s) if w.start >= MONDAY)
    schedule = week_schedule(store, week, TODAY)
    notes = explain(s, schedule)
    for p in schedule.placements:
        if p.indoor and p.day >= 5 and p.session.sport is Sport.BIKE and p.start == time(9):
            assert any("home training starts at 9:00" in n for n in notes)


def test_indoor_runs_go_to_the_gym_only_with_its_treadmills(client):
    """The treadmill goes through the same path: with no treadmill at home or at the gym, and the indoor track
    closed, no indoor run is at the gym."""
    store = client.app.state.store
    track_closed = {**store.settings().facilities, Facility.TRACK: FacilityHours()}
    store.save_settings(store.settings().model_copy(update={"facilities": track_closed}))
    post_settings(client, unticked=("home_treadmill", "gym_treadmills"), home_weekdays="", home_weekends="")
    s, sessions = indoor_sessions(client)
    assert not s.home_treadmill and not s.gym_treadmills
    assert not [p for _, p in sessions if p.session.sport is Sport.RUN]


# The rule itself, on one window


def athlete(**update) -> Settings:
    """Weekend home hours from 9:00, a gym open from 6:30 30 minutes away (the shapes the forms produce)."""
    values = {
        "home_trainer": True,
        "home_treadmill": True,
        "home_hours": FacilityHours.from_text("8:00–21:00", "9:00–21:00"),
        "facilities": {
            Facility.POOL: FacilityHours.from_text("6:30–23:00", "15:00–20:00"),
            Facility.GYM: FacilityHours.from_text("6:30–14:00", "6:30–14:00"),
            Facility.TRACK: FacilityHours(),
        },
        "travel_minutes": {Facility.POOL: 30, Facility.GYM: 30},
        "same_building": [(Facility.POOL, Facility.GYM)],
    }
    return Settings(**{**values, **update})


def saturday(*sessions: Session, start=time(7), end=time(12)):
    windows = [[] for _ in range(5)] + [[Window(name="Morning", start=start, end=end)], []]
    return ScheduleRequest(week_start=MONDAY, sessions=list(sessions), windows=windows)


RIDE = Session("bike-1", Sport.BIKE, "Sweet-spot intervals", 45, Intensity.HARD, key=True)


@pytest.mark.parametrize("bikes", [False, True])
@pytest.mark.parametrize("travel", [30, 0])
def test_home_is_preferred_over_the_gym_inside_the_home_hours(bikes, travel):
    """A ride in a 7:00–12:00 window with the home hours from 9:00: at home from 9:00, with bikes at the gym or
    without, and with a trip to the gym or none."""
    s = athlete(gym_bikes=bikes, travel_minutes={Facility.GYM: travel} if travel else {})
    schedule = solve(s, saturday(RIDE), time_limit=5)
    (p,) = schedule.placements
    assert p.indoor and p.start >= time(9)
    assert indoor_place(s, p) is None and places.place(s, p)[0] == "Indoor trainer"
    assert "Sweet-spot intervals on Sat starts at 9:00: home training starts at 9:00." in explain(s, schedule)


def test_a_gym_with_bikes_takes_a_ride_only_the_gym_hours_fit():
    """A window that ends before the home hours start: the ride is at the gym only when it has bikes."""
    early = saturday(RIDE, start=time(6, 30), end=time(9))
    without = solve(athlete(travel_minutes={}), early, time_limit=5)
    assert not [p for p in without.placements if p.indoor], "no bike at the gym: no indoor ride there"
    s = athlete(gym_bikes=True, travel_minutes={})
    (p,) = solve(s, early, time_limit=5).placements
    if p.indoor:
        assert indoor_place(s, p) is Facility.GYM and places.place(s, p)[0] == "Gym"


def test_the_trip_home_from_the_gym_fits_the_window():
    """A swim then strength in one building 30 minutes from home, in a 5:45–8:30 window: the trip home after the
    strength session is inside the window, so the strength session doesn't run to 8:25. The window's end is when the
    athlete is home (or leaves home for the day); a gym near work is a window that ends later."""
    s = athlete()
    swim = Session("swim-1", Sport.SWIM, "Threshold intervals (CSS)", 45, Intensity.HARD)
    strength = Session("strength-1", Sport.STRENGTH, "Strength: full body", 60, legs=True)
    windows = [[Window(name="Morning", start=time(5, 45), end=time(8, 30))]] + [[] for _ in range(6)]
    schedule = solve(s, ScheduleRequest(week_start=MONDAY, sessions=[swim, strength], windows=windows), time_limit=5)
    for p in schedule.placements:
        place = placement_place(s, p)
        assert minute_of(p.start) + p.minutes + s.travel_to(place) <= 8 * 60 + 30, p.session.name
        assert minute_of(p.start) - s.travel_to(place) >= 5 * 60 + 45, p.session.name


# The forms


def test_the_gym_equipment_is_saved_from_settings_and_never_assumed(client):
    s = client.app.state.store.settings()
    assert not s.gym_bikes and not s.gym_treadmills
    html = client.get("/settings/facilities").text
    assert 'name="gym_bikes"' in html and 'name="gym_treadmills"' in html
    s = post_settings(client, gym_bikes="on")
    assert s.gym_bikes and not s.gym_treadmills
    assert 'name="gym_bikes" checked' in client.get("/settings/facilities").text
    s = post_settings(client, unticked=("gym_bikes",), gym_treadmills="on")
    assert not s.gym_bikes and s.gym_treadmills


def test_the_same_building_chips_show_a_check_when_ticked(client):
    s = post_settings(client, travel_pool="15", travel_gym="15", same="pool-gym")
    assert (Facility.POOL, Facility.GYM) in s.same_building
    html = client.get("/settings/facilities").text
    assert '<label class="chip toggle"><input type="checkbox" name="same" value="pool-gym" checked>' in html


def test_setup_step_5_asks_what_the_gym_has(fresh):
    page = fresh.get("/setup/5").text
    assert 'name="gym_bikes"' in page and 'name="gym_treadmills"' in page
    data = {
        "fac_switches": "1",
        "fac_gym_on": "on",
        "fac_gym_all": "5:30–22:00",
        "gym_kit": "1",
        "gym_treadmills": "on",
        "equipment": "1",
        "home_trainer": "on",
        "home_weekdays": "",
        "home_weekends": "9:00–21:00",
    }
    assert fresh.post("/setup/5", data=data, follow_redirects=False).status_code == 303
    s = setup.apply(fresh.app.state.store.settings(), setup.load_draft(fresh.app.state.store))
    assert s.gym_treadmills and not s.gym_bikes and s.home_trainer
    assert s.home_on(0) is None and s.home_on(5) is not None


# Stored settings


def test_stored_home_hours_with_every_day_empty_mean_any_time():
    """Home training hours stored with each day of a group listed and no hours: not set, so any time."""
    empty = Settings.model_validate({"home_hours": {"days": {str(d): [] for d in range(7)}}})
    assert all(empty.home_on(d) is None for d in range(7))
    weekend = Settings.model_validate(
        {"home_hours": {"weekdays": [{"start": "07:00", "end": "21:00"}], "days": {"5": [], "6": []}}}
    )
    assert weekend.home_on(5) is None and weekend.home_on(0)[0].start == time(7)
    # A group with some days named keeps the others closed, as the athlete wrote it.
    named = Settings(home_hours=FacilityHours.from_text("Mon–Thu 7:00–21:00", ""))
    again = Settings.model_validate(named.model_dump(mode="json"))
    assert again.home_on(4) == [] and again.home_on(0)[0].start == time(7)
