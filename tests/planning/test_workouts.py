from datetime import date, timedelta

import pytest

from tri_planner.core.settings import DistanceUnit, RunPlan, Settings, StrengthSplit
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.races import CUSTOM, REGISTRY, RaceEffort
from tri_planner.planning.running import TEMPLATES, settings_for
from tri_planner.planning.sessions import Intensity, Sport
from tri_planner.planning.workouts import (
    LIBRARY,
    RECOVERY_NOTE,
    RUN_WALK,
    Part,
    Target,
    describe,
    for_session,
    target_text,
    ticks,
    workout,
)

# The design's invented athlete: FTP 245 W, run threshold 4:45 /km, CSS 1:52 /100 m.
ATHLETE = {"ftp_w": 245, "run_threshold_s_per_km": 285, "swim_css_s_per_100m": 112}
HALF = RaceEffort(swim_css_plus_s=9, bike_ftp=0.77, run_threshold=0.90)


def _all_sessions():
    """Every session every race type's season holds, with every strength split."""
    seen = {}
    for key in [*REGISTRY, CUSTOM]:
        for split in StrengthSplit:
            settings = Settings(
                race_type=key,
                race_date=date(2027, 6, 13),
                plan_start=date(2026, 6, 15),
                strength_split=split,
            )
            for week in season(settings):
                for s in sessions_for(settings, week):
                    seen[(s.name, s.sport, s.intensity, s.minutes)] = s
    # Every running plan's runs, at every number of runs a week (`running.py`).
    for settings in running_settings():
        for week in season(settings):
            for s in sessions_for(settings, week):
                seen[(s.name, s.sport, s.intensity, s.minutes)] = s
    return list(seen.values())


def running_settings():
    start = date(2027, 2, 1)
    runner = Settings(strength_sessions=0)
    for key, template in TEMPLATES.items():
        # A race on the Sunday of the template's longest plan.
        race = start + timedelta(weeks=template.weeks[1] - 1, days=6) if template.needs_race else None
        for days in range(template.days_range[0], template.days_range[1] + 1):
            for km in template.distances or (None,):
                plan = RunPlan(template=key, days=days, distance_km=km, weeks_off=10, weekly_km=50)
                yield settings_for(runner, plan, start, race)


SESSIONS = _all_sessions()


def test_every_session_in_the_plan_has_a_structure():
    # Run-walk is built from its name's minutes (`RUN_WALK`).
    names = {s.name for s in SESSIONS if s.sport is not Sport.STRENGTH and not RUN_WALK.match(s.name)}
    assert names <= set(LIBRARY), names - set(LIBRARY)


@pytest.mark.parametrize("session", SESSIONS, ids=lambda s: f"{s.name}-{s.minutes}-{s.intensity.value}")
def test_every_workout_fills_its_session_exactly(session):
    w = for_session(session)
    assert w.total_seconds == session.minutes * 60
    assert all(s.seconds > 0 and s.repeats >= 1 for s in w.steps)
    assert [s.part for s in w.steps if s.part is not Part.MAIN] in (
        [Part.WARM_UP, Part.COOL_DOWN],
        [Part.COOL_DOWN],
        [],
    ) or w.steps[0].part is Part.WARM_UP
    assert any(s.part is Part.MAIN for s in w.steps)


@pytest.mark.parametrize("name", sorted(LIBRARY))
@pytest.mark.parametrize("minutes", [15, 20, 30, 45, 60, 75, 90, 120, 180, 240, 300])
def test_structures_scale_to_any_length(name, minutes):
    """A shortened session, or a custom race's odd length, still adds up."""
    sport = Sport.BRICK if "brick" in name.lower() else Sport.SWIM
    w = workout(name, sport, Intensity.HARD, minutes)
    assert w.total_seconds == minutes * 60
    assert all(s.seconds > 0 for s in w.steps)
    assert all(s.rest_seconds >= 0 for s in w.steps)


def test_sweet_spot_in_watts_from_ftp():
    d = describe(workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75), Sport.BIKE, Settings(**ATHLETE))
    main = next(s for s in d.steps if s.main)
    assert main.what == "3 × 12 min sweet spot"
    assert main.target == "216–228 W (88–93% FTP), cadence 85–95, with 4 min easy at under 135 W between"
    assert main.zone == "Z3–Z4"
    assert d.basis == "FTP 245 W"
    assert d.summary == "3 × 12 min sweet spot at 216–228 W (88–93% FTP), with 4 min easy between. Cadence 85–95."
    assert d.ticks == ("0", "15", "30", "45", "60", "75 min")
    # The warm-up builds from zone 1 to zone 2 and the cool-down spins down, each as one line, as drawn.
    warm, _, cool = d.steps
    assert (warm.what, warm.target, warm.zone) == (
        "15 min building",
        "5 min under 135 W, then 10 min at 135–183 W",
        "Z1–Z2",
    )
    assert (cool.what, cool.target, cool.zone) == (
        "16 min easy",
        "8 min at 135–183 W, then 8 min spinning under 135 W",
        "Z1–Z2",
    )
    # Work blocks (the repeats) between the warm-up and cool-down, with the rest between them.
    assert [(b.seconds // 60, b.zone, b.work) for b in d.profile] == [
        (5, 1, False), (10, 2, False), (12, 4, True), (4, 1, False), (12, 4, True), (4, 1, False), (12, 4, True),
        (8, 2, False), (8, 1, False),
    ]  # fmt: skip


def test_targets_match_the_settings_zone_table():
    settings = Settings(**ATHLETE)
    # Zone 2 as Settings shows it: 135–183 W, 5:26–6:08 /km, 2:00–2:10 /100 m.
    assert target_text(Sport.BIKE, Target(2, 2), settings, HALF) == "135–183 W"
    assert target_text(Sport.RUN, Target(2, 2), settings, HALF) == "5:26–6:08 /km"
    assert target_text(Sport.SWIM, Target(2, 2), settings, HALF) == "2:00–2:10 /100 m"
    assert target_text(Sport.SWIM, Target(4, 4), settings, HALF) == "1:50–1:55 /100 m"
    assert target_text(Sport.BIKE, Target(4, 4), settings, HALF) == "220–257 W"
    assert target_text(Sport.BIKE, Target(5, 5), settings, HALF) == "over 257 W"
    assert target_text(Sport.RUN, Target(5, 5), settings, HALF) == "faster than 4:42 /km"
    assert target_text(Sport.RUN, Target(1, 2), settings, HALF) == "5:26 /km or easier"


def test_race_pace_follows_the_race_type():
    settings = Settings(**ATHLETE)
    race = Target(3, 3, race=True)
    assert target_text(Sport.BIKE, race, settings, HALF) == "184–194 W (75–79% FTP)"
    assert target_text(Sport.RUN, race, settings, HALF) == "5:10–5:24 /km"
    assert target_text(Sport.SWIM, race, settings, HALF) == "1:59–2:03 /100 m"
    sprint = RaceEffort(swim_css_plus_s=2, bike_ftp=0.92, run_threshold=1.0)
    assert target_text(Sport.BIKE, race, settings, sprint) == "220–230 W (90–94% FTP)"
    # The zone pill follows the race's pace too: a sprint is held near threshold.
    d = describe(workout("Race-pace intervals", Sport.BIKE, Intensity.HARD, 75), Sport.BIKE, settings, sprint)
    assert next(s for s in d.steps if s.main).zone == "Z4"


def test_run_paces_in_miles():
    settings = Settings(**ATHLETE, distance_unit=DistanceUnit.MILES)
    assert target_text(Sport.RUN, Target(2, 2), settings, HALF) == "8:44–9:52 /mi"
    d = describe(workout("Long run", Sport.RUN, Intensity.EASY, 100), Sport.RUN, settings)
    assert d.basis == "Threshold 7:39 /mi"


def test_without_thresholds_heart_rate_then_perceived_effort():
    hr = Settings(threshold_hr=170)
    assert target_text(Sport.BIKE, Target(2, 2), hr, HALF) == "116–140 bpm"
    assert target_text(Sport.RUN, Target(1, 1), hr, HALF) == "under 116 bpm"
    # Swim heart rate isn't a useful target: by feel.
    assert target_text(Sport.SWIM, Target(4, 4), hr, HALF) == "RPE 7–8"
    bare = Settings()
    assert target_text(Sport.BIKE, Target(3, 4), bare, HALF) == "RPE 5–8"
    d = describe(workout("Endurance swim", Sport.SWIM, Intensity.EASY, 60), Sport.SWIM, bare)
    assert d.basis == "By feel (RPE 1–10)"
    # Swims are in metres even without a CSS (from a reference one).
    assert next(s for s in d.steps if s.main).what == "4 × 500 m steady, 30 s rest"


def test_swim_distances_from_css():
    settings = Settings(**ATHLETE)
    d = describe(workout("Threshold intervals (CSS)", Sport.SWIM, Intensity.HARD, 60, 112), Sport.SWIM, settings)
    warm, main, cool = d.steps
    assert (warm.what, warm.target, warm.zone) == ("700 m easy, 4 × 50 m build", "2:00 /100 m or easier", "Z1–Z2")
    # Each repeat's time from the CSS pace.
    assert (main.what, main.target) == ("6 × 200 m at CSS, 20 s rest", "1:50–1:55 /100 m, 3:40–3:50 per 200 m")
    assert (cool.what, cool.target, cool.zone) == ("500 m easy, 200 m kick", "Relaxed", "Z1")
    assert d.summary == "6 × 200 m at CSS: 1:50–1:55 /100 m, 3:40–3:50 per 200 m, 20 s rest."
    endurance = describe(workout("Endurance swim", Sport.SWIM, Intensity.EASY, 60, 112), Sport.SWIM, settings)
    assert [(s.what, s.target) for s in endurance.steps] == [
        ("400 m easy, 4 × 50 m drill", "2:00 /100 m or easier"),
        ("4 × 500 m steady, 30 s rest", "2:00–2:10 /100 m (CSS + 8–18 s)"),
        ("200 m easy choice", "Relaxed"),
    ]
    # A faster swimmer swims further in the same minutes.
    fast = workout("Endurance swim", Sport.SWIM, Intensity.EASY, 60, 90)
    assert sum(s.distance_m * s.repeats for s in fast.steps) > 2800
    test = describe(
        workout("Swim test: 400 m and 200 m time trials (CSS)", Sport.SWIM, Intensity.HARD, 45),
        Sport.SWIM,
        Settings(),
    )
    assert [s.what for s in test.steps if s.main] == ["400 m time trial", "10 min easy", "200 m time trial"]


def test_one_line_summaries():
    settings = Settings(**ATHLETE)
    long_ride = describe(workout("Long ride", Sport.BIKE, Intensity.EASY, 180), Sport.BIKE, settings)
    assert long_ride.summary == (
        "Steady at 135–183 W (zone 2, 55–75% FTP). Cadence 85–95. Last 20 min may drift to the top of zone 2."
    )
    spin = describe(workout("Easy spin", Sport.BIKE, Intensity.EASY, 60), Sport.BIKE, settings)
    assert spin.summary == "Easy under 184 W (zone 1–2). Stop early if your legs feel heavy."
    long_run = describe(workout("Long run", Sport.RUN, Intensity.EASY, 100), Sport.RUN, settings)
    assert [(s.what, s.target) for s in long_run.steps][::2] == [
        ("10 min easy", "6:09 /km or easier"),
        ("10 min easy", "Relaxed, then stretch"),
    ]
    feel = describe(workout("Long run", Sport.RUN, Intensity.EASY, 100), Sport.RUN, Settings())
    assert feel.summary.startswith("Steady at RPE 3–4. ")


def test_strides_and_strength():
    d = describe(workout("Easy run with strides", Sport.RUN, Intensity.EASY, 40), Sport.RUN, Settings(**ATHLETE))
    assert [s.what for s in d.steps] == ["30 min easy", "6 × 20 s strides", "3 min easy"]
    assert d.summary == "30 min easy at 5:26–6:08 /km (zone 2), then 6 × 20 s strides with 1 min walk."
    assert d.steps[-1].target == "Relaxed"
    s = describe(workout("Strength: legs", Sport.STRENGTH, Intensity.EASY, 60), Sport.STRENGTH, Settings())
    assert [t.what for t in s.steps] == [
        "10 min mobility and activation",
        "Squat, Romanian deadlift, split squat, calf raise, side plank",
        "5 min stretch",
    ]
    assert s.profile == ()
    assert s.basis == ""


def test_a_recovery_weeks_hard_session_is_steady():
    settings = Settings(race_date=date(2027, 6, 13), plan_start=date(2026, 6, 15))
    recovery = next(w for w in season(settings) if w.recovery and not w.test)
    sweet = next(s for s in sessions_for(settings, recovery) if s.name == "Sweet-spot intervals")
    assert sweet.intensity is Intensity.EASY
    w = for_session(sweet)
    assert w.note == RECOVERY_NOTE
    assert {s.target.high for s in w.steps} <= {1, 2}


def test_a_brick_rides_then_runs():
    w = workout("Brick: long ride then run", Sport.BRICK, Intensity.MODERATE, 150)
    assert [s.sport for s in w.steps] == [Sport.BIKE, Sport.BIKE, Sport.BIKE, Sport.RUN, Sport.RUN]
    assert sum(s.total_seconds for s in w.steps if s.sport is Sport.RUN) == 30 * 60


def test_unknown_names_hold_their_intensity():
    w = workout("Something new", Sport.RUN, Intensity.MODERATE, 50)
    assert next(s for s in w.steps if s.part is Part.MAIN).target.high == 3
    assert w.total_seconds == 50 * 60


def test_ticks():
    assert ticks(60) == ("0", "15", "30", "45", "60 min")
    assert ticks(100) == ("0", "20", "40", "60", "80", "100 min")
    assert ticks(180) == ("0", "60", "120", "180 min")
    assert ticks(45) == ("0", "10", "20", "30", "40", "45 min") or ticks(45)[-1] == "45 min"


def test_a_shortened_session_scales():
    settings = Settings(race_date=date(2027, 6, 13), plan_start=date(2026, 12, 7))
    week = season(settings)[8]
    long_ride = next(s for s in sessions_for(settings, week) if s.long)
    short = round(long_ride.minutes * 0.8 / 5) * 5
    assert for_session(long_ride, short).total_seconds == short * 60
    assert timedelta(seconds=for_session(long_ride).total_seconds) == timedelta(minutes=long_ride.minutes)


@pytest.mark.parametrize(
    ("name", "minutes"),
    [("Endurance swim", 8), ("Threshold swim (CSS)", 8), ("Technique and drills", 8), ("Short swim", 3)],
)
def test_a_swim_too_short_for_its_set_holds_its_intensity(name, minutes):
    """Under the set's fixed pieces, the metres layout gives up and the swim is held steady instead."""
    w = workout(name, Sport.SWIM, Intensity.HARD, minutes, 112)
    assert w.total_seconds == minutes * 60
    assert all(s.distance_m is None for s in w.steps)
    assert [s.part for s in w.steps] == [Part.MAIN]


def test_a_short_swim_still_fits_in_metres():
    w = workout("Short swim", Sport.SWIM, Intensity.EASY, 8, 112)
    assert [s.distance_m for s in w.steps] == [100, 200, 50] and w.total_seconds == 8 * 60


def test_a_100_m_repeat_gives_its_pace_once():
    # On 100 m repeats the repeat's time is the pace: "1:50–1:55 /100 m", not that twice over.
    from dataclasses import replace

    from tri_planner.planning.workouts import Workout

    settings = Settings(**ATHLETE)
    base = workout("Threshold intervals (CSS)", Sport.SWIM, Intensity.HARD, 60, 112)
    steps = tuple(replace(s, distance_m=100, repeats=6) if s.part is Part.MAIN else s for s in base.steps)
    d = describe(Workout(steps), Sport.SWIM, settings)
    main = next(s for s in d.steps if s.main)
    assert main.target == "1:50–1:55 /100 m"
    assert "per 100 m" not in d.summary and d.summary.startswith("6 × 100 m at CSS: 1:50–1:55 /100 m,")
