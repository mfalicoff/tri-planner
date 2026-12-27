"""Runs after dark: easy and long runs outdoors in the dark when the athlete allows it, fast running in daylight or
indoors either way (`workouts.fast_running`, `options.dark_cost`, `Settings.easy_runs_after_dark`)."""

import time as clock
from dataclasses import replace
from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from rules import assert_daylight_rules, assert_hard_rules
from signin import sign_in
from test_daylight import NORTH, placed, qa, session
from test_fresh_legs import persona

from tri_planner.core.settings import Facility, Location, Routine, Settings, Window
from tri_planner.planning.daylight import dark
from tri_planner.planning.easier import easy_version
from tri_planner.planning.options import dark_cost, day_light, run_in_dark
from tri_planner.planning.places import place
from tri_planner.planning.plan import season
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.races import RUN_TEST
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.trade_offs import explain
from tri_planner.planning.week_types import Schedule, minute_of
from tri_planner.planning.workouts import brick_run, fast_running
from tri_planner.web.app import create_app
from tri_planner.web.settings_form import location_from_form
from tri_planner.web.today import _why

# Invented coordinates far north (no one's address): about six hours of daylight in December.
FAR_NORTH = Location(name="Test fjord", latitude=62.0, longitude=10.0)

# Every run and brick the plan makes, easy or fast (docs/training-science.md, "Running in the dark").
FAST = {
    "Tempo or hills": True,
    "Race-pace run": True,
    "Race-pace repeats": True,
    "Hill repeats": True,
    "Tempo run": True,
    "Threshold intervals": True,
    "VO2max intervals": True,
    RUN_TEST: True,
    "Easy run with strides": True,
    "Run with strides": True,
    "Race rehearsal brick": True,
    "Long run": False,
    "Easy run": False,
    "Short shakeout run": False,
    "Brick: long ride then run": False,
    "Easy brick": False,
}
_HARD = {"Tempo or hills": Intensity.HARD, RUN_TEST: Intensity.HARD, "Race-pace run": Intensity.MODERATE}
_HARD |= dict.fromkeys(
    ("Race-pace repeats", "Hill repeats", "Tempo run", "Threshold intervals", "VO2max intervals"), Intensity.HARD
)


def run(name: str, minutes: int = 50, **kw) -> Session:
    sport = Sport.BRICK if "brick" in name.lower() else Sport.RUN
    kw.setdefault("intensity", _HARD.get(name, Intensity.MODERATE if sport is Sport.BRICK else Intensity.EASY))
    kw.setdefault("test", name == RUN_TEST)
    kw.setdefault("rehearsal", name == "Race rehearsal brick")
    return Session(id=name, sport=sport, name=name, minutes=minutes, **kw)


@pytest.mark.parametrize(("name", "fast"), FAST.items())
def test_each_run_is_easy_or_fast(name, fast):
    minutes = 150 if "brick" in name.lower() else 50
    for variant in range(3):
        assert fast_running(run(name, minutes, variant=variant)) is fast, (name, variant)


def test_easy_versions_and_run_walk_are_easy_and_rides_are_never_fast():
    # A recovery week keeps a hard session's name at easy intensity; a red day swaps in the easy version.
    assert not fast_running(replace(run("Tempo or hills"), intensity=Intensity.EASY))
    assert not fast_running(easy_version(run("Race-pace run")))
    assert not fast_running(easy_version(run("Race rehearsal brick", 150)))
    assert not fast_running(run("Run-walk: 4 min run, 1 min walk"))
    assert not fast_running(Session("r", Sport.BIKE, "Race-pace intervals", 60, intensity=Intensity.HARD))


def test_every_run_the_season_makes_is_classified():
    s = qa()
    names = set()
    for week in season(s):
        names |= {x.session.name for x in plan_week(s, week).placements if x.session.sport in (Sport.RUN, Sport.BRICK)}
    assert names <= set(FAST), names - set(FAST)


def dark_evening(s) -> tuple[int, int, int]:
    """A Tuesday 60 minutes from an hour after sunset, and the light that day."""
    light = day_light(s, date(2026, 12, 7), 1)
    return light[1] + 60, 60, light


def test_the_dark_costs():
    s = qa()
    p = s.penalties
    start, minutes, light = dark_evening(s)
    ride = Session("r", Sport.BIKE, "Endurance ride", minutes)
    easy, long_run, strides = run("Easy run"), run("Long run", long=True), run("Easy run with strides", priority=15)
    tempo = run("Tempo or hills", priority=50)
    # Off: every outdoor run and ride in the dark as today; fast running far above it.
    for x in (easy, long_run, ride):
        assert dark_cost(s, x, light, start, minutes, True) == p.outdoors_after_dark
    assert dark_cost(s, tempo, light, start, minutes, True) == p.fast_run_after_dark
    # .. but always one below dropping the run: a last resort, never a reason to drop it.
    assert dark_cost(s, strides, light, start, minutes, True) == 14
    # On: easy running in the dark is free; rides and fast running don't change.
    s.easy_runs_after_dark = True
    assert dark_cost(s, easy, light, start, minutes, True) == dark_cost(s, long_run, light, start, minutes, True) == 0
    assert dark_cost(s, ride, light, start, minutes, True) == p.outdoors_after_dark
    assert dark_cost(s, tempo, light, start, minutes, True) == p.fast_run_after_dark
    # In daylight nothing costs.
    noon = 12 * 60
    assert not any(dark_cost(s, x, light, noon, minutes, True) for x in (easy, ride, tempo))


def test_a_bricks_run_off_the_bike_is_fast_only_at_race_pace():
    s = qa()
    s.easy_runs_after_dark = True
    p = s.penalties
    _, set_ = day_light(s, date(2026, 12, 7), 5)
    minutes = 150
    # The ride in daylight, the run off the bike after sunset.
    start = set_ - minutes + brick_run(minutes) // 2
    rehearsal = run("Race rehearsal brick", minutes, priority=100)
    endurance = run("Brick: long ride then run", minutes, priority=100)
    light = day_light(s, date(2026, 12, 7), 5)
    assert dark_cost(s, rehearsal, light, start, minutes, True) == p.fast_run_after_dark
    assert dark_cost(s, endurance, light, start, minutes, True) == 0
    # An indoor ride with the run outdoors: only the run counts.
    assert dark_cost(s, rehearsal, light, start, minutes, False) == p.fast_run_after_dark
    # A ride in the dark counts as any ride does, whatever the run.
    early = light[0] - 30
    assert dark_cost(s, endurance, light, early, minutes, True) == p.outdoors_after_dark
    s.easy_runs_after_dark = False
    assert dark_cost(s, endurance, light, start, minutes, True) == p.outdoors_after_dark


def test_the_trade_offs_say_it_plainly():
    s = qa()
    week = date(2026, 12, 7)
    sunset = day_light(s, week, 1)[1]
    after = f"{(sunset + 60) // 60}:{(sunset + 60) % 60:02d}"
    easy = session("Easy run", Sport.RUN, 45)
    tempo = run("Tempo or hills", priority=50)
    schedule = Schedule(
        week_start=week,
        placements=[placed(easy, 1, after), placed(tempo, 3, after)],
        fixed=[],
        dropped=[],
        tradeoffs=[],
        cost=0,
        optimal=True,
    )
    words = f"{sunset // 60}:{sunset % 60:02d}"
    notes = explain(s, schedule)
    assert f"Easy run on Tue is outdoors after dark (sunset {words})." in notes
    thursday = day_light(s, week, 3)[1]
    fast = f"Tempo or hills on Thu is outdoors after dark (sunset {thursday // 60}:{thursday % 60:02d})"
    assert f"{fast}: no daylight or treadmill time this week." in notes
    # On: the easy run isn't flagged, the tempo run still is.
    s.easy_runs_after_dark = True
    notes = explain(s, schedule)
    assert not [n for n in notes if n.startswith("Easy run")]
    assert f"{fast}: no daylight or treadmill time this week." in notes


def far_north(*, treadmill: bool = True) -> Settings:
    s = persona()
    s.timezone = "Europe/Oslo"
    s.location = FAR_NORTH
    s.easy_runs_after_dark = True
    if not treadmill:
        # No treadmill at home, no gym, no indoor track: a run is outdoors or not at all.
        s.home_treadmill = False
        s.facilities = {Facility.POOL: s.facilities[Facility.POOL]}
    return s


def assert_season(s, weeks) -> tuple[int, int]:
    """Every week keeps the rules, solves fast and drops nothing. Returns the easy and fast runs in the dark."""
    previous = None
    easy = fast = 0
    for week in weeks:
        started = clock.perf_counter()
        schedule = plan_week(s, week, previous_week=previous)
        assert clock.perf_counter() - started < 5, week.number
        assert_hard_rules(s, schedule, day_before(previous))
        assert not schedule.dropped, (week.number, [x.name for x in schedule.dropped])
        for p in schedule.placements:
            light = day_light(s, schedule.week_start, p.day)
            if run_in_dark(s, p, light):
                fast += 1
            elif p.session.sport is Sport.RUN and not p.indoor and p.minutes:
                easy += dark(light, minute_of(p.start), minute_of(p.start) + p.minutes)
        previous = schedule
    return easy, fast


def test_a_season_of_short_winter_days_runs_easy_in_the_dark_and_fast_in_daylight():
    s = far_north()
    easy, fast = assert_season(s, season(s))
    assert easy and not fast


def test_without_a_treadmill_fast_running_takes_the_weekend_daylight():
    # Weekday windows are all in the dark in a northern December, with nowhere indoors to run.
    s = far_north(treadmill=False)
    weeks = [w for w in season(s) if w.start.month in (12, 1)]
    easy, fast = assert_season(s, weeks)
    assert easy


def test_with_no_daylight_and_nowhere_indoors_a_fast_run_goes_out_in_the_dark_rather_than_drop():
    s = far_north(treadmill=False)
    evening = [Window(name="Evening", start=time(18, 0), end=time(21, 30))]
    s.routine = Routine(weekdays=evening, weekends=evening)
    week = next(w for w in season(s) if w.start.month == 12 and not w.recovery and not w.test)
    schedule = plan_week(s, week)
    assert_daylight_rules(s, schedule)
    runs = [p for p in schedule.placements if fast_running(p.session)]
    assert runs and not [x for x in schedule.dropped if fast_running(x)]
    for p in runs:
        assert run_in_dark(s, p, day_light(s, schedule.week_start, p.day))
        assert [n for n in schedule.tradeoffs if n.startswith(p.session.name) and "no daylight or treadmill" in n]
    # The easy runs in the dark aren't flagged: the athlete allowed them.
    assert not [n for n in schedule.tradeoffs if n.startswith(("Easy run on ", "Long run on ")) and "dark" in n]


def test_off_keeps_easy_runs_in_daylight_as_before():
    s = qa()
    s.location = NORTH
    assert not s.easy_runs_after_dark
    week = season(s)[5]
    schedule = plan_week(s, week)
    assert_hard_rules(s, schedule)
    for p in schedule.placements:
        if p.session.sport is Sport.RUN and not p.indoor and p.minutes:
            light = day_light(s, schedule.week_start, p.day)
            assert not dark(light, minute_of(p.start), minute_of(p.start) + p.minutes), p.session.name


def test_the_settings_switch_saves_and_a_form_without_it_keeps_the_setting(tmp_path):
    def nowhere(name: str):
        raise AssertionError(name)

    current = Settings()
    on = location_from_form(current, {"easy_runs_after_dark_shown": "1", "easy_runs_after_dark": "on"}, nowhere)
    assert on["easy_runs_after_dark"] is True
    assert location_from_form(current, {"easy_runs_after_dark_shown": "1"}, nowhere)["easy_runs_after_dark"] is False
    assert "easy_runs_after_dark" not in location_from_form(current, {}, nowhere)
    with TestClient(create_app(tmp_path / "t.db", today=lambda: date(2026, 12, 7), run_jobs=False)) as c:
        html = sign_in(c).get("/settings/location").text
        assert 'name="easy_runs_after_dark"' in html and "Easy and long runs can be outdoors after dark" in html
        assert "Off: every run keeps to daylight when it can." in html
        store = c.app.state.store
        store.save_settings(store.settings().model_copy(update={"easy_runs_after_dark": True}))
        html = c.get("/settings/location").text
        assert 'name="easy_runs_after_dark" checked' in html and "Wear lights." in html


def test_the_place_line_says_wear_lights_for_a_run_in_the_dark():
    s = qa()
    week = date(2026, 12, 7)
    sunset = day_light(s, week, 3)[1]
    late = f"{(sunset + 30) // 60}:{(sunset + 30) % 60:02d}"
    easy = session("Easy run", Sport.RUN, 45)
    assert place(s, placed(easy, 3, late), week) == ("Outdoors, after sunset: wear lights", "outdoor")
    assert place(s, placed(easy, 3, "6:00", window="Morning"), week)[0] == "Outdoors, before sunrise: wear lights"
    assert place(s, placed(easy, 3, "12:00", window="Morning"), week)[0] == "Outdoors"
    assert place(s, placed(easy, 3, late))[0] == "Outdoors"  # the Week's cards keep it short
    assert place(s, placed(easy, 3, late, indoor=True), week)[0] != "Outdoors"
    # A brick whose run off the bike is after sunset.
    brick = run("Brick: long ride then run", 150)
    start = sunset - 150 + brick_run(150) // 2
    p = placed(brick, 3, f"{start // 60}:{start % 60:02d}")
    assert place(s, p, week)[0] == "Outdoors, after sunset: wear lights"
    # Without a town there is no sunset to speak of.
    s.location = None
    assert place(s, placed(easy, 3, late), week)[0] == "Outdoors"


def test_why_its_here_says_the_athlete_allowed_it():
    s = qa()
    s.easy_runs_after_dark = True
    week = date(2026, 12, 7)
    sunset = day_light(s, week, 3)[1]
    late = f"{(sunset + 30) // 60}:{(sunset + 30) % 60:02d}"
    easy = placed(session("Easy run", Sport.RUN, 45), 3, late)
    tempo = placed(run("Tempo or hills", priority=50), 3, late)
    schedule = Schedule(week_start=week, placements=[easy], fixed=[], dropped=[], tradeoffs=[], cost=0, optimal=True)
    clock_ = f"{sunset // 60}:{sunset % 60:02d}"
    assert _why(s, schedule, easy) == [
        f"Thursday evening is free, and easy runs can be outdoors after dark (Settings, Location and units). Sunset"
        f" is {clock_}. Tempo, intervals, race pace, tests and strides stay in daylight or indoors."
    ]
    assert not [n for n in _why(s, replace(schedule, placements=[tempo]), tempo) if "can be outdoors" in n]
    s.easy_runs_after_dark = False
    assert not [n for n in _why(s, schedule, easy) if "can be outdoors" in n]
