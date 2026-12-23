"""A ride or run the plan puts at the gym or track because the home training hours haven't started says so, on the
card, the session page and under Trade-offs; and the long run's line gives the week's running, the same figure as
every other line (synthetic data only)."""

from datetime import date, time

from tri_planner.core.settings import Facility, FacilityHours, RunLimit, Settings
from tri_planner.planning import places
from tri_planner.planning.plan import sessions_for
from tri_planner.planning.sessions import Intensity, Phase, Session, Sport, Week
from tri_planner.planning.trade_offs import explain
from tri_planner.planning.venues import indoor_place
from tri_planner.planning.week_types import Placement, Schedule

MONDAY = date(2027, 1, 4)


def apartment() -> Settings:
    """A trainer and a treadmill at home usable 7:00–21:00 on weekdays, a gym with bikes and treadmills open Mon,
    Wed, Fri early and late."""
    s = Settings(home_trainer=True, home_treadmill=True, gym_bikes=True, gym_treadmills=True)
    gym = FacilityHours.from_text("Mon, Wed, Fri 6:00–8:00, 17:00–20:00", "8:00–12:00")
    return s.model_copy(
        update={
            "home_hours": FacilityHours.from_text("7:00–21:00", ""),
            "facilities": {**s.facilities, Facility.GYM: gym, Facility.TRACK: FacilityHours()},
        }
    )


def ride(start: time, sport: Sport = Sport.BIKE) -> Placement:
    session = Session("bike-1", sport, "Sweet-spot intervals", 45, Intensity.HARD, key=True)
    return Placement(session, 0, "Morning", start, 45, indoor=True, shortened=False)


def week(*placements: Placement) -> Schedule:
    return Schedule(MONDAY, list(placements), [], [], [], 0, True)


def test_a_ride_before_home_training_starts_is_at_the_gym():
    s = apartment()
    early = ride(time(6, 0))
    assert indoor_place(s, early) is Facility.GYM
    assert places.place(s, early) == ("Gym", "indoor")
    note = "Sweet-spot intervals on Mon is at the gym: home training hours are 7:00–21:00."
    assert note in explain(s, week(early))


def test_a_ride_inside_home_training_hours_is_on_the_trainer():
    s = apartment()
    later = ride(time(7, 0))
    assert indoor_place(s, later) is None
    assert places.place(s, later)[0] == "Indoor trainer"
    assert not any("at the gym" in n for n in explain(s, week(later)))


def test_without_home_hours_nothing_changes():
    s = Settings(home_trainer=True)
    assert indoor_place(s, ride(time(5, 30))) is None
    assert places.place(s, ride(time(5, 30)))[0] == "Indoor trainer"


def test_a_run_before_home_training_starts_is_on_the_gym_treadmill():
    s = apartment()
    run = Placement(
        Session("run-1", Sport.RUN, "Easy run", 30, Intensity.EASY), 0, "Morning", time(6, 0), 30, True, False
    )
    assert indoor_place(s, run) is Facility.GYM
    assert places.place(s, run)[0] == "Gym"


def test_the_long_runs_line_gives_the_weeks_running():
    """A 70.3 Build week with a brick: the long run's line names the week's running, not what's left after the
    brick's run."""
    s = Settings()
    w = Week(14, date(2027, 3, 1), Phase.BUILD, 8, recovery=False, race_week=False, run_hours=0.75)
    long = next(x for x in sessions_for(s, w) if x.sport is Sport.RUN and x.long)
    assert "your running is still building up: 45 min this week." in long.trade_off


def test_with_running_limited_the_long_run_line_goes():
    s = Settings(run_limit=RunLimit(since=date(2027, 3, 1)))
    w = Week(14, date(2027, 3, 1), Phase.BUILD, 8, recovery=False, race_week=False, run_hours=0.75)
    from tri_planner.planning.races import home_versions

    notes = " ".join(x.trade_off for x in home_versions(s, sessions_for(s, w), w.start))
    assert "Running is limited" in notes
    assert "race's usual" not in notes


def test_without_the_gyms_bikes_a_ride_before_home_training_starts_has_no_place():
    """The gym's equipment is never assumed (MAZ-465): with nothing ticked, a ride before the home hours isn't at the
    gym."""
    s = apartment().model_copy(update={"gym_bikes": False, "gym_treadmills": False})
    early = ride(time(6, 0))
    assert indoor_place(s, early) is None and places.place(s, early)[0] == "Indoor trainer"
    assert not any("at the gym" in n for n in explain(s, week(early)))
