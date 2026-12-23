"""Re-plans never place anything in the part of today that is over, nor add training to a red readiness day."""

import json
from datetime import UTC, date, datetime, time, timedelta

from forecasts import HEAVY_SNOW, forecast_json
from rules import assert_hard_rules, assert_replan_rules

from tri_planner.core.settings import Commute, Facility, Location, Settings
from tri_planner.planning import conditions
from tri_planner.planning.plan import week_for
from tri_planner.planning.planner import first_minute, opens_at
from tri_planner.replanning import forecast_replan
from tri_planner.replanning.service import solve_week
from tri_planner.sources import weather
from tri_planner.storage.store import Store
from tri_planner.training.readiness import Level, Readiness, Signal, SignalName

MONDAY = date(2027, 2, 15)
PLACE = Location(name="Testville", latitude=10.0, longitude=20.0)
SIX_PM = datetime.combine(MONDAY, time(18), tzinfo=UTC)  # the athlete's time zone is UTC
SIX_AM = datetime.combine(MONDAY, time(6), tzinfo=UTC)


def commuter() -> Settings:
    """The QA persona's commute: Monday, Wednesday and Friday, to work at 8:15 and home at 17:00, 40 minutes a leg.
    A pool but no gym, track or treadmill: runs are outdoors. A 15-minute rest, so a 55-minute easy run takes a leg
    and 15 minutes in a window (both legs, 80 minutes, would run too far over it). No strength: without a gym it would
    be body weight at home, which this re-plan doesn't need."""
    commute = Commute(
        run_minutes=40, leave_home=time(8, 15), leave_work=time(17), days=[0, 2, 4], max_days=3, min_remainder=15
    )
    pool = Settings().facilities[Facility.POOL]
    return Settings(location=PLACE, commute=commute, facilities={Facility.POOL: pool}, strength_sessions=0)


def red(store: Store, day: date) -> None:
    off = (Signal(SignalName.HRV, 40.0, 60.0, 52.0, 68.0, judged=True, off=True),)
    store.save_readiness(day, "red", json.dumps(Readiness(day, Level.RED, off).as_dict()))


def snow_on(store: Store, *days: date) -> None:
    bad = dict.fromkeys(days, HEAVY_SNOW)
    weather.refresh(store, lambda lat, lon: forecast_json(MONDAY, bad=bad), now=SIX_PM)


def commuted(schedule, day: int):
    return [p for p in schedule.placements if p.day == day and p.legs]


def setup(tmp_path) -> tuple[Store, Settings]:
    store = Store(tmp_path / "db")
    settings = commuter()
    store.save_settings(settings)
    return store, settings


def test_the_evening_replan_on_a_red_monday_keeps_wednesdays_commute_run_off_monday(tmp_path):
    store, settings = setup(tmp_path)
    # Commutes on Monday and Wednesday only: with Friday too, the second commute run goes on Wednesday or Friday in
    # two equally good weeks, and the solver's workers return either.
    settings = settings.model_copy(update={"commute": settings.commute.model_copy(update={"days": [0, 2]})})
    store.save_settings(settings)
    week = week_for(settings, MONDAY)
    first = solve_week(store, week, MONDAY, now=SIX_AM)
    wednesday = commuted(first, 2)
    assert wednesday, "the plan puts an easy run on Wednesday's commute"
    monday_before = {p.session.id: p for p in first.placements if p.day == 0}

    red(store, MONDAY)
    # Snow from Tuesday to Thursday, the days the re-plan reconsiders: only Monday is calm, and its commute legs were
    # over by 18:00. The re-plan used to put the run there.
    snow_on(store, *(MONDAY + timedelta(days=d) for d in (1, 2, 3)))
    assert forecast_replan.evening_replan(store, MONDAY, SIX_PM) == [MONDAY]
    after = store.schedule(MONDAY)
    assert_hard_rules(settings, after)
    assert_replan_rules(after, first, first_open=0, opens=18 * 60, red_days={0})

    # Nothing new on Monday: it's red, and its commute legs were over by 18:00.
    for p in after.placements:
        if p.day == 0:
            was = monday_before.get(p.session.id)
            assert was is not None, f"{p.session.name} was added to a red Monday"
            assert (was.window, was.start, was.legs) == (p.window, p.start, p.legs)
    # The run left Wednesday's snowy commute for a later day (or was dropped), saying why with a real time range.
    for was in wednesday:
        moved = next((p for p in after.placements if p.session.id == was.session.id), None)
        if moved is None:
            assert was.session in after.dropped
            continue
        assert moved.day > 0
        if (moved.day, moved.legs) != (was.day, was.legs):
            assert moved.weather_change and moved.weather_change.startswith("Wednesday: commute run moved")
            # The reason names the hours of the leg it was on, or both legs.
            spans = {conditions.format_span(leg.start, leg.end) for leg in was.legs}
            assert moved.weather_reason in {f"Heavy snow forecast {span}." for span in spans} or (
                "both legs" in moved.weather_reason
            )


def test_a_resolve_puts_nothing_new_before_now_and_keeps_what_already_started(tmp_path):
    store, settings = setup(tmp_path)
    week = week_for(settings, MONDAY)
    noon = datetime.combine(MONDAY, time(12, 2), tzinfo=UTC)
    first = solve_week(store, week, MONDAY, now=SIX_AM)
    started = {p.session.id: p for p in first.placements if p.day == 0 and first_minute(p) < 12 * 60 + 5}
    # A week edit at noon re-solves the week.
    after = solve_week(store, week, MONDAY, now=noon)
    assert_hard_rules(settings, after)
    assert_replan_rules(after, first, first_open=0, opens=12 * 60 + 5)
    for p in after.placements:
        if p.day != 0:
            continue
        if p.session.id in started:
            was = started[p.session.id]
            assert (p.window, p.start, p.legs) == (was.window, was.start, was.legs)
        else:
            assert first_minute(p) >= 12 * 60 + 5, f"{p.session.name} placed before now"


def test_now_closes_today_only_in_the_week_under_way():
    week = week_for(commuter(), MONDAY)
    assert opens_at(week, MONDAY, SIX_PM) == 18 * 60
    assert opens_at(week, MONDAY, datetime.combine(MONDAY, time(18, 1), tzinfo=UTC)) == 18 * 60 + 15
    # Without a clock, a clock on another day, or a week that hasn't started: the whole of today is open.
    assert opens_at(week, MONDAY, None) == 0
    assert opens_at(week, MONDAY + timedelta(days=1), SIX_PM) == 0
    assert opens_at(week, MONDAY - timedelta(days=1), SIX_PM - timedelta(days=1)) == 0


def test_the_change_text_of_a_commute_run_moved_to_another_days_commute_gives_the_legs_hours():
    from tri_planner.core.settings import Direction
    from tri_planner.planning.planner import _weather_move
    from tri_planner.planning.sessions import Intensity, Session, Sport
    from tri_planner.planning.week_types import Leg, Placement

    settings = commuter()
    week = week_for(settings, MONDAY)
    run = Session("run-1", Sport.RUN, "Easy run with strides", 80, Intensity.EASY, commute=True)
    legs = (Leg(Direction.TO_WORK, time(8, 15), 40), Leg(Direction.HOME, time(17), 40))
    was = Placement(run, 2, "Commute", time(8, 15), 0, False, False, legs=legs)
    now = Placement(run, 4, "Commute", time(8, 15), 0, False, False, legs=legs)
    w = conditions.hour_weather(
        settings,
        weather.parse_open_meteo(
            forecast_json(MONDAY, bad={(MONDAY + timedelta(days=2), 8): HEAVY_SNOW}), SIX_PM, 10, 20
        ),
        MONDAY,
        MONDAY,
    )
    moved = _weather_move(week, now, was, conditions.penalties(w), conditions.reasons(w))
    assert moved.weather_change == "Wednesday: commute run moved to Friday's commute"
    assert moved.weather_reason == "Heavy snow forecast 8:15–8:55."


def test_every_week_of_the_default_season_resolved_midweek_keeps_the_rules():
    """Each week, re-solved on its Wednesday at 13:00 with Wednesday red, keeps every hard rule and the re-plan's."""
    from tri_planner.planning.plan import season
    from tri_planner.planning.planner import plan_week

    settings = Settings()
    for week in season(settings):
        wednesday = week.start + timedelta(days=2)
        first = plan_week(settings, week, today=week.start)
        at = datetime.combine(wednesday, time(13), tzinfo=UTC)
        after = plan_week(settings, week, today=wednesday, last_solve=first, now=at, red_days={2})
        assert_hard_rules(settings, after)
        assert_replan_rules(after, first, first_open=2, opens=13 * 60, red_days={2})
