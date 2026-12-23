"""Watch workouts and their FIT files: built per session type from the workout library. All data is synthetic."""

import io
from datetime import UTC, datetime

import fitdecode
import pytest

from tri_planner.core.settings import DistanceUnit, Settings
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.workouts import EASY, LIBRARY, SWEET_SPOT, THRESHOLD, Target, workout
from tri_planner.sending.fit_workout import file_name, fit_file
from tri_planner.sending.watch_workouts import (
    Goal,
    Kind,
    Repeat,
    StepKind,
    WatchStep,
    for_session,
    from_workout,
    goal,
    intervals_text,
)
from tri_planner.training.nutrition import session_fuelling

ALL = Settings(ftp_w=250, threshold_hr=170, run_threshold_s_per_km=300, swim_css_s_per_100m=100)
NONE = Settings()
CREATED = datetime(2027, 2, 16, 6, 0, tzinfo=UTC)


SPORTS = {name: entry.build(90).steps[0].sport for name, entry in LIBRARY.items()}
BRICKS = {name for name in LIBRARY if name.lower().startswith(("brick", "race rehearsal"))}


def flat(w):
    for s in w.steps:
        yield from (s.steps if isinstance(s, Repeat) else (s,))


@pytest.mark.parametrize("name", sorted(LIBRARY))
@pytest.mark.parametrize("minutes", [45, 75, 150])
def test_every_session_in_the_library_becomes_a_watch_workout_of_its_planned_length(name, minutes):
    sport = Sport.BRICK if name in BRICKS else SPORTS[name]
    built = from_workout(name, workout(name, sport, Intensity.HARD, minutes), ALL)
    assert [w.sport for w in built] == ([Sport.BIKE, Sport.RUN] if name in BRICKS else [sport])
    # Steps add up to the planned minutes. A swim's last rest at the wall stays: the step after it is in metres.
    extra = sum(s.steps[-1].seconds for w in built for s in w.steps if isinstance(s, Repeat) and len(s.steps) > 1)
    total = sum(w.seconds for w in built)
    assert total == minutes * 60 or (sport is Sport.SWIM and minutes * 60 <= total <= minutes * 60 + extra)
    for w in built:
        for s in flat(w):
            assert s.seconds > 0
            if w.sport is Sport.SWIM:
                assert s.goal.kind in (Kind.PACE, Kind.OPEN)
            else:
                assert s.goal.kind in (Kind.POWER, Kind.PACE)
            if s.goal.kind is not Kind.OPEN:
                assert s.goal.easier > 0 and s.goal.harder > 0


def test_strength_is_not_sent():
    session = Session(id="strength-1", sport=Sport.STRENGTH, name="Strength: full body", minutes=45)
    assert for_session(session, 45, ALL) == []


def test_a_brick_is_a_ride_then_a_run_with_fuelling_on_the_ride():
    session = Session(id="brick-1", sport=Sport.BRICK, name="Brick: long ride then run", minutes=150)
    ride, run = for_session(session, 150, ALL, fuelling=session_fuelling(150, 70.0, ALL))
    assert (ride.name, ride.part, run.name, run.part) == (
        "Brick: long ride then run (ride)",
        "bike",
        "Brick: long ride then run (run)",
        "run",
    )
    assert "Fuelling:" in ride.notes and "g carbohydrate an hour" in ride.notes
    assert "Fuelling" not in run.notes


def test_short_sessions_carry_no_fuelling_note():
    session = Session(id="run-1", sport=Sport.RUN, name="Easy run", minutes=40)
    (w,) = for_session(session, 40, ALL, fuelling=session_fuelling(40, 70.0, ALL))
    assert w.notes == ""


def test_sweet_spot_targets_are_watts_from_ftp():
    assert goal(Sport.BIKE, SWEET_SPOT, ALL, _effort()) == Goal(Kind.POWER, 220, 232, "RPE 5–8")
    # Zone 1 has no lower edge in Settings; the watch gets one.
    assert goal(Sport.BIKE, EASY, ALL, _effort()) == Goal(Kind.POWER, 100, 137, "RPE 1–2")


def test_without_ftp_the_bike_follows_heart_rate_and_without_thresholds_effort():
    hr_only = Settings(threshold_hr=170)
    assert goal(Sport.BIKE, THRESHOLD, hr_only, _effort()) == Goal(Kind.HEART_RATE, 160, 178, "RPE 7–8")
    assert goal(Sport.RUN, THRESHOLD, NONE, _effort()) == Goal(Kind.OPEN, rpe="RPE 7–8")
    assert goal(Sport.SWIM, THRESHOLD, hr_only, _effort()) == Goal(Kind.OPEN, rpe="RPE 7–8")


def test_run_and_swim_targets_are_paces_slow_to_fast():
    run = goal(Sport.RUN, THRESHOLD, ALL, _effort())
    assert run.kind is Kind.PACE and run.easier > run.harder
    assert (run.easier, run.harder) == (318, 297)
    swim = goal(Sport.SWIM, Target(2, 2), ALL, _effort())
    assert (swim.easier, swim.harder) == (118, 108)


def test_the_last_rest_of_a_repeat_comes_off_the_step_after_it():
    (w,) = from_workout("Sweet-spot intervals", workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75), ALL)
    easy, building, block, cool, spin = w.steps
    assert isinstance(block, Repeat) and block.count == 3
    work, rest = block.steps
    assert (work.seconds, rest.seconds, rest.kind) == (720, 240, StepKind.REST)
    # The cool-down's first 8 minutes in zone 2 lose the last 4-minute rest; its last 8 minutes stay.
    assert (cool.seconds, spin.seconds) == (4 * 60, 8 * 60)
    assert w.seconds == 75 * 60
    # A part shorter than the rest goes, and the rest comes off the part after it.
    (short,) = from_workout("Race-pace intervals", workout("Race-pace intervals", Sport.BIKE, Intensity.HARD, 45), ALL)
    assert short.seconds == 45 * 60


def test_intervals_text_in_its_workout_builder_format():
    (w,) = from_workout("Sweet-spot intervals", workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75), ALL)
    assert intervals_text(w, ALL) == (
        "Warmup\n- 5m 100-137w easy\n- 10m 138-187w building\n\n"
        "3x\n- 12m 220-232w sweet spot. Cadence 85–95.\n- 4m 100-137w easy\n\n"
        "Cooldown\n- 4m 138-187w easy\n- 8m 100-137w spinning\n"
    )


def test_intervals_text_for_swims_runs_heart_rate_and_effort():
    (swim,) = from_workout("Endurance swim", workout("Endurance swim", Sport.SWIM, Intensity.EASY, 45), ALL)
    text = intervals_text(swim, ALL)
    assert "mtr " in text and "/100m Pace" in text and "- 30s intensity=rest" in text
    (run,) = from_workout("Easy run", workout("Easy run", Sport.RUN, Intensity.EASY, 40), ALL)
    assert "/km-" in intervals_text(run, ALL)
    miles = ALL.model_copy(update={"distance_unit": DistanceUnit.MILES})
    assert "/mi-" in intervals_text(run, miles) and "/km" not in intervals_text(run, miles)
    hr = Settings(threshold_hr=170)
    (ride,) = from_workout("Easy ride", workout("Easy ride", Sport.BIKE, Intensity.EASY, 60), hr)
    assert "% LTHR" in intervals_text(ride, hr)
    (feel,) = from_workout("Easy ride", workout("Easy ride", Sport.BIKE, Intensity.EASY, 60), NONE)
    assert "- 6m building" not in intervals_text(feel, NONE)
    assert "RPE 1–4" in intervals_text(feel, NONE)


def _effort():
    from tri_planner.planning.races import RaceEffort

    return RaceEffort()


# FIT workout files


def decode(data: bytes) -> list[tuple[str, dict]]:
    out = []
    with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.ENABLED) as reader:
        for frame in reader:
            if isinstance(frame, fitdecode.FitDataMessage):
                out.append((frame.name, {f.name: f.value for f in frame.fields}))
    return out


def test_a_fit_workout_file_holds_the_steps_with_repeats_and_power_targets():
    (w,) = from_workout("Sweet-spot intervals", workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75), ALL)
    messages = decode(fit_file(w, ALL, CREATED))
    names = [n for n, _ in messages]
    assert names[:2] == ["file_id", "workout"]
    file_id, wk = messages[0][1], messages[1][1]
    assert file_id["type"] == "workout" and file_id["time_created"] == CREATED
    assert (wk["wkt_name"], wk["sport"], wk["num_valid_steps"]) == ("Sweet-spot intervals", "cycling", 7)
    steps = [m for n, m in messages if n == "workout_step"]
    assert [s.get("intensity") for s in steps] == ["warmup", "warmup", "active", "rest", None, "cooldown", "cooldown"]
    assert steps[2]["duration_time"] == 720 and steps[2]["target_type"] == "power"
    assert (steps[2]["custom_target_power_low"], steps[2]["custom_target_power_high"]) == (1220, 1232)
    assert steps[2]["notes"] == "Cadence 85–95."
    assert steps[4]["duration_type"] == "repeat_until_steps_cmplt"
    assert (steps[4]["duration_step"], steps[4]["repeat_steps"]) == (2, 3)


def test_fit_files_for_runs_hold_speed_and_for_swims_metres_with_the_pace_in_the_notes():
    (run,) = from_workout("Easy run", workout("Easy run", Sport.RUN, Intensity.EASY, 40), ALL)
    step = [m for n, m in decode(fit_file(run, ALL, CREATED)) if n == "workout_step"][1]
    assert step["target_type"] == "speed"
    assert step["custom_target_speed_low"] < step["custom_target_speed_high"]
    (swim,) = from_workout("Endurance swim", workout("Endurance swim", Sport.SWIM, Intensity.EASY, 45), ALL)
    messages = decode(fit_file(swim, ALL, CREATED))
    assert messages[1][1]["sport"] == "swimming" and messages[1][1]["sub_sport"] == "lap_swimming"
    first = [m for n, m in messages if n == "workout_step"][0]
    assert first["duration_type"] == "distance" and first["target_type"] == "open"
    assert first["notes"].endswith("/100m")


def test_fit_files_for_heart_rate_and_effort_and_long_names():
    hr = Settings(threshold_hr=170)
    (ride,) = from_workout("Easy ride", workout("Easy ride", Sport.BIKE, Intensity.EASY, 60), hr)
    step = [m for n, m in decode(fit_file(ride, hr, CREATED)) if n == "workout_step"][0]
    assert step["target_type"] == "heart_rate" and step["custom_target_heart_rate_low"] == 194
    (feel,) = from_workout("Easy ride", workout("Easy ride", Sport.BIKE, Intensity.EASY, 60), NONE)
    step = [m for n, m in decode(fit_file(feel, NONE, CREATED)) if n == "workout_step"][0]
    assert step["target_type"] == "open" and step["notes"].startswith("RPE")
    long = WatchStep(StepKind.ACTIVE, 60, Goal(Kind.OPEN), "é" * 200, note="ü" * 200)
    w = type(ride)(Sport.BIKE, "ñ" * 300, (long,), "")
    messages = decode(fit_file(w, NONE, CREATED))
    assert messages[1][1]["wkt_name"].startswith("ñ")


def test_the_same_workout_gives_the_same_file_and_a_safe_name():
    (w,) = from_workout("Long run", workout("Long run", Sport.RUN, Intensity.EASY, 100), ALL)
    assert fit_file(w, ALL, CREATED) == fit_file(w, ALL, CREATED)
    assert file_name(w, "2027-02-28") == "2027-02-28-long-run.fit"


def test_a_swim_carries_the_same_metres_on_the_watch_as_in_the_details():
    settings = Settings(swim_css_s_per_100m=112)
    w = workout("Threshold swim (CSS)", Sport.SWIM, Intensity.HARD, 60, 112)
    (watch,) = for_session(Session("s", Sport.SWIM, "Threshold swim (CSS)", 60, Intensity.HARD), 60, settings)
    planned = [(s.repeats, s.distance_m) for s in w.steps]
    sent = [(s.count, s.steps[0].metres) if isinstance(s, Repeat) else (1, s.metres) for s in watch.steps]
    assert sent == planned
    assert [s.distance_m for s in w.steps] == [700, 50, 200, 500, 200]
