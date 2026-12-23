"""A week with a commute, a late hard activity midweek and the race rehearsal (MAZ-468): the commute carries the easy
run and ride (bike legs in winter too), no hard session shares the hard activity's day, the long run is on the
weekend, and Trade-offs and the commute rows say why when something can't be so. Synthetic data only."""

import time as clock
from datetime import date, time

import pytest
from rules import assert_hard_rules

from tri_planner.core.settings import (
    DAY_NAMES,
    ActivityIntensity,
    ActivityTime,
    Commute,
    CommuteLegs,
    Direction,
    Facility,
    FacilityHours,
    Location,
    OtherActivity,
    Penalties,
    Routine,
    Settings,
    StrengthSplit,
    Window,
    parse_clock,
)
from tri_planner.planning.commute_view import leg_cells, unused_reason
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import plan_week
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_rules import hard_effort
from tri_planner.planning.week_types import ScheduleRequest

WEEK = date(2027, 1, 25)  # late January: rides default to the trainer
TODAY = date(2027, 1, 20)
TOWN = Location(name="Test town", latitude=45.0, longitude=-74.0)


def w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


def athlete(race_type: str = "70.3", race_date: date = date(2027, 4, 4), **commute) -> Settings:
    """Commute Tuesday to Thursday (run and bike, both legs), a hard game Wednesday 21:30–23:00, windows 5:45–8:30 and
    17:30–21:00 on weekdays and 7:00–12:00 and 16:00–20:00 at weekends, a gym open only in the day and 30 minutes
    away, the trainer at home from 8:00, easy runs allowed after dark."""
    s = Settings(
        race_type=race_type,
        race_date=race_date,
        plan_start=date(2026, 12, 14),
        min_hours=6,
        max_hours=10,
        starting_hours_override=5,
        strength_sessions=5,
        strength_split=StrengthSplit.PUSH_PULL_LEGS,
        max_sessions_per_day=4,
        activities=[
            OtherActivity(
                name="Game",
                intensity=ActivityIntensity.HARD,
                legs=True,
                minutes=90,
                times=[ActivityTime(weekday=2, start=time(21, 30))],
            )
        ],
        facilities={
            Facility.POOL: FacilityHours.from_text("6:30–23:00", "15:30–20:00"),
            Facility.GYM: FacilityHours.from_text("6:30–14:00", "8:30–14:00"),
            Facility.TRACK: FacilityHours.from_text("6:30–23:00", "8:30–20:00"),
        },
        travel_minutes={Facility.POOL: 30, Facility.GYM: 30, Facility.TRACK: 30},
        same_building=[(Facility.POOL, Facility.GYM), (Facility.POOL, Facility.TRACK), (Facility.GYM, Facility.TRACK)],
        home_hours=FacilityHours.from_text("8:00–21:00", "9:00–21:00"),
        location=TOWN,
        timezone="America/Toronto",
        easy_runs_after_dark=True,
    )
    s.routine = Routine(
        weekdays=[w("Morning", "5:45", "8:30"), w("Evening", "17:30", "21:00")],
        weekends=[w("Morning", "7:00", "12:00"), w("Evening", "16:00", "20:00")],
    )
    s.commute = Commute(
        **{
            "run_minutes": 20,
            "bike": True,
            "bike_minutes": 15,
            "leave_home": time(8, 30),
            "leave_work": time(17),
            "days": [1, 2, 3],
            "max_days": 3,
            "legs": CommuteLegs.BOTH,
            "bad_weather": True,
            **commute,
        }
    )
    return s


def the_week(settings: Settings):
    week = next(x for x in season(settings) if x.start == WEEK)
    started = clock.perf_counter()
    schedule = plan_week(settings, week, today=TODAY)
    return week, schedule, clock.perf_counter() - started


@pytest.mark.parametrize(
    ("race_type", "race_date", "phase"), [("70.3", date(2027, 4, 4), "Build"), ("olympic", date(2027, 2, 6), "Peak")]
)
def test_the_commute_carries_the_easy_sessions_and_nothing_hard_shares_the_game_day(race_type, race_date, phase):
    settings = athlete(race_type, race_date)
    week, schedule, took = the_week(settings)
    assert week.phase.value == phase
    assert_hard_rules(settings, schedule)
    assert not schedule.dropped or all(s.sport is Sport.STRENGTH for s in schedule.dropped)
    # The commute carries the week's easy run and ride, the ride in January too.
    on_legs = {p.session.sport for p in schedule.placements if p.legs}
    assert on_legs == {Sport.RUN, Sport.BIKE}
    assert all(p.day in settings.commute.days for p in schedule.placements if p.legs)
    # Nothing hard (nor the race rehearsal) on the game's day.
    assert not [p.session.name for p in schedule.placements if p.day == 2 and hard_effort(p.session)]
    # The long run is on the weekend. The rehearsal counts as a hard day for the back-to-back rule: a hard session the
    # day after it is a pair of hard days, and Trade-offs says so. The rule is soft, and the week may have to pay it
    # once somewhere: after the rehearsal or between two other days, in equally good weeks the solver returns either.
    long_run = next(p for p in schedule.placements if p.session.long and p.session.sport is Sport.RUN)
    assert long_run.day >= 5
    rehearsal = next((p for p in schedule.placements if p.session.rehearsal), None)
    if rehearsal is not None and rehearsal.day < 6:
        if any(p.day == rehearsal.day + 1 and p.session.hard for p in schedule.placements):
            pair = f"{DAY_NAMES[rehearsal.day]} and {DAY_NAMES[rehearsal.day + 1]}"
            assert any(t.startswith("Hard days back to back") and pair in t for t in schedule.tradeoffs)
    assert took < 5


def test_a_hard_session_shares_the_game_day_only_when_no_other_day_has_room():
    # Only Wednesday has a window: the intervals go there, and Trade-offs says why.
    settings = athlete()
    settings.routine = Routine(weekdays=[], weekends=[], days={2: [w("Evening", "17:30", "21:00")]})
    settings.commute = None
    intervals = Session("bike-1", Sport.BIKE, "Race-pace intervals", 60, Intensity.HARD, key=True, priority=30)
    fixed = plan_week(settings, next(x for x in season(settings) if x.start == WEEK)).fixed
    schedule = solve(settings, ScheduleRequest(WEEK, [intervals], windows=settings.routine.week(), fixed=fixed))
    (p,) = schedule.placements
    assert p.day == 2
    assert_hard_rules(settings, schedule)
    assert any(
        t.startswith("Race-pace intervals on Wed shares the day with Game, a hard activity") for t in schedule.tradeoffs
    )


def test_the_rule_has_a_name_and_a_weight_above_the_spacing_rules():
    p = Penalties()
    assert p.hard_on_activity_day > p.hard_back_to_back + p.key_after_game
    assert p.long_on_weekday > p.hard_back_to_back + p.key_after_game
    assert p.hard_on_activity_day < p.test_not_fresh < p.fast_run_after_dark


def test_settings_saved_with_the_old_defaults_take_the_new_ones():
    old = Penalties().model_dump()
    old.pop("hard_on_activity_day")
    old.update(long_on_weekday=6, commute_bonus=2)
    upgraded = Penalties.model_validate(old)
    assert (upgraded.long_on_weekday, upgraded.commute_bonus) == (10, 3)
    # Once saved with the new rule, a 6 the athlete chose stays.
    chosen = Penalties.model_validate({**Penalties().model_dump(), "long_on_weekday": 6, "commute_bonus": 2})
    assert (chosen.long_on_weekday, chosen.commute_bonus) == (6, 2)


def test_a_bike_commute_home_in_the_dark_says_to_use_lights():
    settings = athlete(run=False)
    _, schedule, _ = the_week(settings)
    ride = next(p for p in schedule.placements if p.legs)
    assert ride.session.sport is Sport.BIKE
    assert any(t.endswith("the ride home is in the dark. Use lights.") for t in schedule.tradeoffs)
    assert not any("No bike commutes" in t for t in schedule.tradeoffs)


def test_an_unused_commute_leg_says_why():
    # One commute day a week at most: the other days' legs say so while an easy session is in a window.
    settings = athlete(max_days=1)
    _, schedule, _ = the_week(settings)
    used = {p.day for p in schedule.placements if p.legs}
    assert len(used) == 1
    idle = next(d for d in settings.commute.days if d not in used)
    cells = leg_cells(settings, schedule, set(), Direction.TO_WORK, 0)
    assert cells[idle]["transit"] == "Transit"
    assert cells[idle]["why"] == "1 commute day a week at most"


def test_legs_more_than_double_an_easy_run_say_so():
    # 40-minute legs both ways for a week whose easy run is far shorter: the leg says why it carries nothing.
    settings = athlete(run_minutes=40, bike=False)
    _, schedule, _ = the_week(settings)
    week = next(x for x in season(settings) if x.start == WEEK)
    easy = next(s for s in sessions_for(settings, week) if s.commute and s.sport is Sport.RUN)
    assert 80 > 2 * easy.minutes
    assert not any(p.legs for p in schedule.placements)
    day = settings.commute.days[0]
    assert unused_reason(settings, schedule, day, Direction.TO_WORK) == (
        f"{easy.name} would make it 80 min, more than double the {easy.minutes} planned"
    )
