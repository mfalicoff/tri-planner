"""A late start begins from the athlete's recent training (plan.season, service.recent_volume)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.core.settings import FinishedWeek, Settings, StartingVolume
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import RAMP_MIN_STEP, RAMP_PER_WEEK, season
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.sessions import Phase
from tri_planner.replanning.service import recent_volume, with_starting_volume
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app

START = date(2027, 4, 26)  # 8 weeks before a race on June 20, 2027
RACE = date(2027, 6, 20)


def short(hours: float | None) -> Settings:
    volume = StartingVolume(hours=hours, weeks=6, before=START) if hours is not None else None
    # No other activities: the default ones (hockey) would count toward recent training.
    return Settings(plan_start=START, race_date=RACE, min_hours=12, max_hours=15, starting_volume=volume, activities=[])


def loading(weeks):
    return [w for w in weeks if not w.recovery and w.phase is not Phase.TAPER and not w.race_week]


def assert_ramps_safely(weeks, start):
    """No loading week more than the ramp above the one before it (and at least half an hour)."""
    previous = start
    for w in loading(weeks):
        assert w.hours <= max(previous * (1 + RAMP_PER_WEEK), previous + 0.5) + 1e-9, (w.number, w.hours, previous)
        previous = w.hours


def test_an_8_week_plan_far_below_the_range_starts_low_with_a_short_base_block():
    weeks = season(short(4))
    assert len(weeks) == 8
    assert weeks[0].hours == 4 and weeks[0].phase is Phase.BASE
    phases = [w.phase for w in weeks]
    assert phases.count(Phase.BASE) == 2 and phases.count(Phase.BUILD) == 3  # Base taken from Build, which keeps 3
    assert_ramps_safely(weeks, 4)
    # The taper cuts from the athlete's own peak, not the top of the range.
    peak = max(w.hours for w in loading(weeks))
    assert peak < 12 and weeks[-1].hours < peak * 0.6


def test_an_8_week_plan_near_the_range_starts_near_it():
    weeks = season(short(11))
    assert weeks[0].hours == 11 and weeks[0].phase is Phase.BUILD
    assert Phase.BASE not in {w.phase for w in weeks}  # 11 h isn't well below 12
    assert_ramps_safely(weeks, 11)
    assert max(w.hours for w in weeks) == 15  # still reaches the top of the range


def test_an_8_week_plan_above_the_range_keeps_the_plan():
    weeks = season(short(18))
    assert [w.hours for w in weeks] == [w.hours for w in season(short(15))]
    assert weeks[0].hours == 14 and max(w.hours for w in weeks) == 15  # never above the range


def test_no_history_starts_at_the_low_end_of_the_range():
    weeks = season(short(None))
    assert weeks[0].hours == 12
    assert_ramps_safely(weeks, 12)


def test_a_long_plan_stays_unchanged_after_prep_when_recent_training_is_in_range():
    plain = season(Settings())
    for hours in (12, 13.5, 15):
        settings = Settings(starting_volume=StartingVolume(hours=hours, weeks=6, before=Settings().plan_start))
        weeks = season(settings)
        assert [w.hours for w in weeks if w.phase is not Phase.PREP] == [
            w.hours for w in plain if w.phase is not Phase.PREP
        ]
        # Prep eases in from the figure, an hour under the low end, not two (no figure: 10, 11, 11).
        assert [w.hours for w in weeks[:3]] == [11, 12, 12]


def test_every_week_of_a_low_start_keeps_the_hard_rules():
    settings = short(4)
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        previous = schedule


def test_a_mid_season_change_starts_the_rest_from_recent_training():
    finished = [
        FinishedWeek(start=START, phase="Build", hours=14),
        FinishedWeek(start=START + timedelta(7), phase="Build", hours=14.5),
    ]
    settings = short(5).model_copy(update={"finished_weeks": finished})
    settings = settings.model_copy(
        update={"starting_volume": StartingVolume(hours=5, weeks=6, before=START + timedelta(14))}
    )
    weeks = season(settings)
    assert [w.hours for w in weeks[:2]] == [14, 14.5]  # finished weeks are kept
    assert weeks[2].hours == 5
    # Without history, the rest ramps on from the last finished week: no higher than the ramp allows, no dip.
    weeks = season(settings.model_copy(update={"starting_volume": None}))
    assert 14.5 <= weeks[2].hours <= max(14.5 * (1 + RAMP_PER_WEEK), 14.5 + RAMP_MIN_STEP)


# Recent volume from synced activities


def _ride(store: Store, day: date, minutes: int, sport: str = "bike") -> None:
    start = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
    store.save_activity(Activity("garmin", f"{sport}-{day}", sport, sport, "Ride", start, minutes * 60.0))


def test_recent_volume_averages_the_last_six_weeks(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(short(None))
    for w in range(1, 9):
        _ride(store, START - timedelta(weeks=w), 300 if w <= 6 else 30)  # 5 h a week in the last 6
    _ride(store, START - timedelta(weeks=1) + timedelta(days=2), 60, "strength")  # strength doesn't count
    volume = recent_volume(store, START)
    assert volume == StartingVolume(hours=5.0, weeks=6, before=START)


def test_recent_volume_needs_four_weeks_of_history(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(short(None))
    assert recent_volume(store, START) is None
    for w in range(1, 4):
        _ride(store, START - timedelta(weeks=w), 300)
    assert recent_volume(store, START) is None  # 3 weeks only
    _ride(store, START - timedelta(weeks=4), 180)
    assert recent_volume(store, START) == StartingVolume(hours=4.5, weeks=4, before=START)


def test_the_figure_is_measured_when_dates_change_and_kept_otherwise(tmp_path):
    store = Store(tmp_path / "t.db")
    for w in range(1, 7):
        _ride(store, START - timedelta(weeks=w), 240)
    old = short(None).model_copy(update={"plan_start": START - timedelta(weeks=4)})
    today = START + timedelta(days=1)
    moved = with_starting_volume(store, old, short(None), today)
    assert moved.starting_volume == StartingVolume(hours=4.0, weeks=6, before=START)
    # The same dates later: the figure the plan was made from stays.
    store.save_activity(Activity("garmin", "late", "bike", "bike", "Ride", datetime(2027, 4, 30, tzinfo=UTC), 36000.0))
    assert with_starting_volume(store, moved, moved, today + timedelta(days=7)).starting_volume == moved.starting_volume


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: START + timedelta(days=2))
    with TestClient(app) as c:
        yield sign_in(c)


def test_the_season_page_says_where_the_plan_starts(client):
    store = client.app.state.store
    store.save_settings(short(4))
    r = client.get("/season")
    assert "The plan starts from your recent training: 4 h a week over the last 6 weeks." in r.text
    assert "builds by up to 10% a week" in r.text
    store.save_settings(short(None))
    assert "recent training" not in client.get("/season").text


# The plan's length depends only on its start and race dates


@pytest.mark.parametrize("hours", [0, 3, 8, 12, 20])
@pytest.mark.parametrize("before_weeks", [0, 3])
def test_a_starting_volume_keeps_the_weeks_and_the_first_monday(hours, before_weeks):
    start = date(2027, 1, 4)  # 24 weeks before the default race on June 20, 2027
    plain = Settings(plan_start=start)
    volume = StartingVolume(hours=hours, weeks=6, before=start + timedelta(weeks=before_weeks))
    for settings in (
        plain.model_copy(update={"starting_volume": volume}),
        Settings(plan_start=start, starting_volume=volume),
    ):
        weeks = season(Settings.model_validate(settings.model_dump(mode="json")))
        assert len(weeks) == len(season(plain)) == 24
        assert [w.start for w in weeks] == [w.start for w in season(plain)]
        assert weeks[0].start == start
        assert weeks[-1].race_week and weeks[-1].start == date(2027, 6, 14)


def test_measuring_recent_training_keeps_the_plan_dates(tmp_path):
    store = Store(tmp_path / "t.db")
    start = date(2027, 1, 4)
    for w in range(1, 7):
        _ride(store, start - timedelta(weeks=w), 180)  # 3 h a week
    settings = with_starting_volume(store, None, Settings(plan_start=start, activities=[]), start - timedelta(days=10))
    # Measured on the Friday two weeks before the start: the finished weeks before that week count.
    assert settings.starting_volume == StartingVolume(hours=3.0, weeks=4, before=start)
    assert settings.plan_start == start
    weeks = season(settings)
    assert len(weeks) == 24 and weeks[0].start == start
