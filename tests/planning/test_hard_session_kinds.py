"""The kind of hard session changes from one loading week to the next (docs/training-science.md, "Variety"): a
triathlon's hard ride and run, and a running plan's hard sessions, take turns through their phase's; a short race
holds its race pace in repeats; the bike's tempo, threshold and VO2max sessions; the race-pace run in blocks. Synthetic
data only."""

from datetime import date, timedelta

import pytest

from tri_planner.core.settings import CUSTOM, RunPlan, Settings, TrainingBreak
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.races import BIKE_HARD, RUN_HARD, SWIM_HARD, race_type, short_leg
from tri_planner.planning.running import BEST, FIRST, HALF, HARD, MARATHON, settings_for
from tri_planner.planning.sessions import BIKE_THRESHOLD, BIKE_VO2MAX, Intensity, Phase, Session, Sport, rotated
from tri_planner.planning.workouts import LIBRARY, Part, describe, structure, variant_count, workout

START = date(2027, 1, 4)
RACE = date(2027, 6, 13)
TRIATHLONS = ["sprint", "olympic", "70.3", "ironman", CUSTOM]
LOADING = (Phase.BASE, Phase.BUILD, Phase.PEAK)


def triathlon(race: str, **kw) -> Settings:
    return Settings(race_type=race, race_date=RACE, plan_start=START, **kw)


def hard(settings: Settings, week, sport: Sport) -> Session | None:
    """The week's hard ride or run: key, not the long session, not a test."""
    found = [s for s in sessions_for(settings, week) if s.sport is sport and s.key and not s.long and not s.test]
    return found[0] if found else None


def kinds(settings: Settings, sport: Sport, phase: Phase) -> list[str]:
    """The hard session of each loading week of ``phase``, in order."""
    weeks = [w for w in season(settings) if w.phase is phase and not w.recovery and not w.test]
    return [s.name for w in weeks if (s := hard(settings, w, sport)) is not None]


def test_a_phase_takes_its_sessions_in_turn():
    assert rotated(("a", "b", "c"), 0) == ("a", "b", "c")
    assert rotated(("a", "b", "c"), 4) == ("b", "c", "a")
    assert rotated((), 3) == ()


def test_every_session_a_phase_can_hold_is_in_the_library():
    names = {n for by in (BIKE_HARD, RUN_HARD) for lists in by.values() for phase in lists.values() for n in phase}
    names |= {n for phase in SWIM_HARD.values() for n in phase}
    names |= {n for lists in HARD.values() for phase in lists.values() for n in phase}
    assert names <= set(LIBRARY)
    assert {BIKE_THRESHOLD, BIKE_VO2MAX, "Tempo ride"} <= names


@pytest.mark.parametrize("race", TRIATHLONS)
@pytest.mark.parametrize("sport", [Sport.SWIM, Sport.BIKE, Sport.RUN])
def test_no_two_loading_weeks_running_hold_the_same_hard_session(race, sport):
    settings = triathlon(race)
    for phase in LOADING:
        names = kinds(settings, sport, phase)
        assert all(a != b for a, b in zip(names, names[1:], strict=False)), (phase, names)
        by_leg = {Sport.BIKE: BIKE_HARD, Sport.RUN: RUN_HARD}
        lists = SWIM_HARD if sport is Sport.SWIM else by_leg[sport][short_leg(race_type(settings), sport)]
        assert set(names) <= set(lists[phase])
        # A phase long enough holds every one of its sessions.
        if len(names) >= len(lists[phase]):
            assert set(names) == set(lists[phase]), (phase, names)


@pytest.mark.parametrize("race", ["sprint", "olympic"])
def test_a_short_race_never_holds_race_pace_in_one_block(race):
    settings = triathlon(race)
    weeks = season(settings)
    names = {s.name for w in weeks for s in sessions_for(settings, w)}
    assert "Race-pace run" not in names
    assert {"Threshold intervals", "VO2max intervals", "Tempo run", "Race-pace repeats"} <= names
    assert {BIKE_THRESHOLD, BIKE_VO2MAX, "Race-pace intervals", "Tempo ride", "Sweet-spot intervals"} <= names
    for w in weeks:
        if w.phase is Phase.TAPER or w.race_week:
            runs = {s.name for s in sessions_for(settings, w) if s.sport is Sport.RUN and s.key}
            assert runs == {"Race-pace repeats"}, (w.number, runs)


@pytest.mark.parametrize("race", ["70.3", "ironman"])
def test_a_long_race_holds_race_pace_steadily_among_other_sessions(race):
    settings = triathlon(race)
    build = kinds(settings, Sport.RUN, Phase.BUILD)
    assert {"Race-pace run", "Threshold intervals", "Tempo run"} == set(build)
    assert build.count("Race-pace run") <= len(build) // 3 + 1
    assert BIKE_VO2MAX not in {s.name for w in season(settings) for s in sessions_for(settings, w)}


@pytest.mark.parametrize("race", TRIATHLONS)
def test_no_week_holds_vo2max_work_on_the_bike_and_on_the_run(race):
    settings = triathlon(race)
    for w in season(settings):
        names = {s.name for s in sessions_for(settings, w)}
        assert not {BIKE_VO2MAX, "VO2max intervals"} <= names, w.number


def test_a_custom_race_goes_by_its_own_legs():
    short_run = triathlon(CUSTOM, custom_legs_km={"swim": 1.9, "bike": 90.0, "run": 10.0})
    race = race_type(short_run)
    assert short_leg(race, Sport.RUN) and not short_leg(race, Sport.BIKE)
    assert "Race-pace repeats" in kinds(short_run, Sport.RUN, Phase.PEAK)
    assert BIKE_THRESHOLD in kinds(short_run, Sport.BIKE, Phase.PEAK) + kinds(short_run, Sport.BIKE, Phase.BUILD)


def test_prep_keeps_the_first_session_of_base():
    settings = Settings(race_date=date(2027, 6, 13), plan_start=date(2026, 11, 30))
    prep = [w for w in season(settings) if w.phase is Phase.PREP and not w.recovery and not w.test]
    assert prep
    for w in prep:
        assert hard(settings, w, Sport.SWIM).name == "Threshold intervals (CSS)"
        assert hard(settings, w, Sport.BIKE).name == "Sweet-spot intervals"
        assert hard(settings, w, Sport.RUN).name == "Tempo or hills"


def test_days_off_change_no_weeks_hard_session():
    """A week's turn counts the loading weeks before it, whatever happened in them: a re-plan never reshuffles."""
    settings = triathlon("olympic")
    start = START + timedelta(weeks=5)
    ill = settings.model_copy(
        update={"breaks": [TrainingBreak(kind="ill", start=start, end=start + timedelta(days=9), through=start)]}
    )
    before = {w.start: (w.phase, w.turn) for w in season(settings)}
    after = {w.start: (w.phase, w.turn) for w in season(ill)}
    assert before == after


def test_a_hard_session_is_as_long_as_its_repeats_fill():
    """A hard ride or run past its kind's most would be a long cool-down: the rest of the week's riding is endurance."""
    settings = triathlon("olympic", min_hours=10, max_hours=14)
    for w in season(settings):
        if w.recovery or w.test or w.phase not in LOADING:
            continue
        for sport in (Sport.BIKE, Sport.RUN):
            s = hard(settings, w, sport)
            steps = workout(s.name, s.sport, s.intensity, s.minutes).steps
            cool = sum(st.seconds for st in steps if st.part is Part.COOL_DOWN)
            assert cool <= 25 * 60, (w.number, s.name, s.minutes, cool)


# The swim's sessions


def test_the_taper_keeps_css_and_every_week_its_technique_and_endurance_swims():
    settings = triathlon("70.3")
    for w in season(settings):
        swims = [s.name for s in sessions_for(settings, w) if s.sport is Sport.SWIM]
        if w.race_week:
            continue
        assert {"Technique and drills", "Endurance swim"} <= set(swims), (w.number, swims)
        if w.phase is Phase.TAPER:
            assert "Threshold intervals (CSS)" in swims


def test_a_speed_set_is_short_fast_repeats_and_a_race_pace_swim_long_ones_at_race_pace():
    settings = Settings(swim_css_s_per_100m=112)
    fast = workout("Speed set", Sport.SWIM, Intensity.HARD, 60, 112)
    main = next(s for s in fast.steps if s.part is Part.MAIN)
    assert (main.distance_m, main.repeats, main.rest_seconds, main.target.low) == (50, 9, 25, 5)
    assert describe(fast, Sport.SWIM, settings).summary.startswith("9 × 50 m fast")
    paced = workout("Race-pace swim", Sport.SWIM, Intensity.HARD, 60, 112)
    main = next(s for s in paced.steps if s.part is Part.MAIN)
    assert (main.distance_m, main.repeats, main.rest_seconds, main.target.race) == (400, 4, 30, True)
    assert [variant_count(n, Sport.SWIM, Intensity.HARD, 60, 112) for n in ("Speed set", "Race-pace swim")] == [2, 3]
    for name in ("Speed set", "Race-pace swim"):
        for minutes in (30, 45, 60, 75, 90):
            assert workout(name, Sport.SWIM, Intensity.HARD, minutes, 112).total_seconds == minutes * 60


# The bike's sessions


def test_the_bikes_threshold_and_vo2max_repeats_are_in_watts_of_ftp():
    settings = Settings(ftp_w=250)
    threshold = describe(workout(BIKE_THRESHOLD, Sport.BIKE, Intensity.HARD, 75), Sport.BIKE, settings)
    assert threshold.summary.startswith("5 × 8 min") and "238–250 W (95–100% FTP)" in threshold.summary
    vo2max = describe(workout(BIKE_VO2MAX, Sport.BIKE, Intensity.HARD, 70), Sport.BIKE, settings)
    assert vo2max.summary.startswith("6 × 4 min") and "265–300 W (106–120% FTP)" in vo2max.summary
    tempo = workout("Tempo ride", Sport.BIKE, Intensity.HARD, 90)
    assert structure(tempo) == (("tempo", 3),)
    main = next(s for s in tempo.steps if s.part is Part.MAIN)
    assert (main.seconds, main.rest_seconds, main.target.low, main.target.high) == (15 * 60, 5 * 60, 3, 3)


@pytest.mark.parametrize("name", ["Tempo ride", BIKE_THRESHOLD, BIKE_VO2MAX])
def test_the_bikes_new_sessions_have_four_versions_and_an_easy_one(name):
    assert variant_count(name, Sport.BIKE) == 4
    assert variant_count(name, Sport.BIKE, Intensity.HARD, 75) == 4
    easy = workout(name, Sport.BIKE, Intensity.EASY, 75)  # a recovery week's
    assert all(s.target.high <= 2 for s in easy.steps)


# The race-pace run in blocks


def test_the_race_pace_run_comes_in_one_two_or_three_blocks():
    shapes = [structure(workout("Race-pace run", Sport.RUN, Intensity.HARD, 55, None, v)) for v in range(3)]
    assert shapes == [(("at race pace", 1),), (("at race pace", 2),), (("at race pace", 3),)]
    for v in range(3):
        w = workout("Race-pace run", Sport.RUN, Intensity.HARD, 55, None, v)
        assert w.total_seconds == 55 * 60
        main = next(s for s in w.steps if s.part is Part.MAIN)
        assert main.seconds >= 8 * 60 and main.rest_seconds == {1: 0, 2: 120, 3: 60}[main.repeats]
    # The jogs come out of the block: no more race-pace running than in one block.
    work = [
        sum(
            s.repeats * s.seconds
            for s in workout("Race-pace run", Sport.RUN, Intensity.HARD, 55, None, v).steps
            if s.part is Part.MAIN
        )
        for v in range(3)
    ]
    assert work[0] > work[1] > work[2] >= work[0] * 0.9


def test_a_race_pace_run_too_short_for_blocks_is_one_block():
    assert variant_count("Race-pace run", Sport.RUN, Intensity.HARD, 25) == 1
    assert variant_count("Race-pace run", Sport.RUN, Intensity.HARD, 30) == 2


# Running plans


def run_plan(template: str, weeks: int, **plan) -> Settings:
    last = START + timedelta(weeks=weeks - 1, days=6)
    base = Settings(strength_sessions=0, activities=[])
    return settings_for(base, RunPlan(template=template, goal="event", **plan), START, last, name="Invented Run")


@pytest.mark.parametrize(
    ("template", "km", "weeks"),
    [(FIRST.key, 5, 10), (BEST.key, 5, 12), (BEST.key, 10, 12), (HALF.key, None, 16), (MARATHON.key, None, 20)],
)
def test_a_running_plan_with_one_hard_session_a_week_changes_it_each_loading_week(template, km, weeks):
    plan = {"distance_km": km} if km else {}
    settings = run_plan(template, weeks, days=3, **plan)
    held: dict[Phase, list[str]] = {}
    for w in season(settings):
        if w.recovery or w.test or w.race_week or w.phase is Phase.TAPER:
            continue
        names = [s.name for s in sessions_for(settings, w) if s.key and not s.long and not s.test]
        assert len(names) <= 1
        held.setdefault(w.phase, []).extend(names)
    assert any(len(set(names)) > 1 for names in held.values()), held
    for phase, names in held.items():
        assert all(a != b for a, b in zip(names, names[1:], strict=False)), (phase, names)


def test_a_running_plan_with_two_hard_sessions_holds_a_different_pair_each_week():
    settings = run_plan(BEST.key, 12, distance_km=10, days=5)
    pairs = []
    for w in season(settings):
        if w.phase is Phase.BUILD and not w.recovery and not w.test:
            names = frozenset(s.name for s in sessions_for(settings, w) if s.key and not s.long)
            if len(names) == 2:
                pairs.append(names)
    assert len(pairs) >= 2 and all(a != b for a, b in zip(pairs, pairs[1:], strict=False)), pairs


# Several formats of each kind


def _main(name: str, sport: Sport, minutes: int, version: int):
    w = workout(name, sport, Intensity.HARD, minutes, None, version)
    return [s for s in w.steps if s.part is Part.MAIN]


def test_an_interval_session_comes_as_a_pyramid_with_the_same_work_and_rests():
    base = _main("Threshold intervals", Sport.RUN, 60, 0)[0]
    assert (base.repeats, base.seconds, base.rest_seconds) == (5, 360, 60)
    count = variant_count("Threshold intervals", Sport.RUN, Intensity.HARD, 60)
    pyramid = _main("Threshold intervals", Sport.RUN, 60, count - 1)
    work, easy = pyramid[::2], pyramid[1::2]
    assert [s.seconds // 60 for s in work] == [5, 6, 8, 6, 5]
    assert all(s.target == base.target for s in work)
    assert [s.seconds for s in easy] == [60] * 4 and all(s.target.high == 1 for s in easy)
    settings = Settings(run_threshold_s_per_km=285)
    line = describe(workout("Threshold intervals", Sport.RUN, Intensity.HARD, 60, None, count - 1), Sport.RUN, settings)
    assert line.summary.startswith("5, 6, 8, 6 and 5 min threshold at 4:42–5:02 /km (zone 4), with 1 min easy between.")


def test_two_repeats_step_up():
    shapes = [[s.seconds // 60 for s in _main("Tempo or hills", Sport.RUN, 40, v)[::2]] for v in range(3)]
    assert [7, 13] in shapes


@pytest.mark.parametrize(
    ("name", "sport"),
    [
        ("Sweet-spot intervals", Sport.BIKE),
        ("Tempo ride", Sport.BIKE),
        (BIKE_THRESHOLD, Sport.BIKE),
        (BIKE_VO2MAX, Sport.BIKE),
        ("Race-pace intervals", Sport.BIKE),
        ("Tempo or hills", Sport.RUN),
        ("Threshold intervals", Sport.RUN),
        ("VO2max intervals", Sport.RUN),
        ("Race-pace repeats", Sport.RUN),
    ],
)
def test_every_kind_of_interval_session_has_four_formats(name, sport):
    """Its usual repeats, longer ones, shorter ones and a pyramid."""
    assert variant_count(name, sport) == 4
    shapes = {structure(workout(name, sport, Intensity.HARD, 75, None, v)) for v in range(4)}
    assert len(shapes) >= 3  # at a length where two come out alike, one of them is left out


def test_the_tempo_run_comes_in_one_two_or_three_blocks():
    shapes = [structure(workout("Tempo run", Sport.RUN, Intensity.HARD, 55, None, v)) for v in range(3)]
    assert shapes == [(("tempo", 1),), (("tempo", 2),), (("tempo", 3),)]
