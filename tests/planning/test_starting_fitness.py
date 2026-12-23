"""A plan's start reflects the athlete's fitness: other cardio counts, an override, separate run and total ramps, and a
minimum long run (plan.season, races.triathlon_sessions, service.recent_volume)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in
from test_app import _settings_form

from tri_planner.core.settings import ActivityIntensity, ActivityTime, OtherActivity, Settings, StartingVolume
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import RAMP_MIN_STEP, RAMP_PER_WEEK, RUN_RAMP_MIN_STEP, RUN_RAMP_PER_WEEK, season
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.races import REGISTRY, triathlon_sessions
from tri_planner.planning.races import race_type as race_of
from tri_planner.planning.sessions import Phase, Sport
from tri_planner.replanning.service import recent_volume, with_starting_volume
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app
from tri_planner.web.starting_view import starting_hint, starting_note

START = date(2027, 1, 4)  # 24 weeks before a 70.3 on June 20, 2027
RACE = date(2027, 6, 20)
HOCKEY = [
    OtherActivity(
        name=f"Hockey {day}",
        intensity=ActivityIntensity.HARD,
        legs=True,
        minutes=60,
        times=[ActivityTime(weekday=day, start="20:00")],
    )
    for day in (1, 3)
]


def plan(hours: float | None = None, run: float | None = None, **update) -> Settings:
    volume = StartingVolume(hours=hours, weeks=6, before=START, run_hours=run) if hours is not None else None
    settings = Settings(plan_start=START, race_date=RACE, min_hours=12, max_hours=15, activities=[])
    return settings.model_copy(update={"starting_volume": volume, **update})


def loading(weeks):
    return [w for w in weeks if not w.recovery and w.phase is not Phase.TAPER and not w.race_week]


def runs(settings, week):
    return [s for s in triathlon_sessions(race_of(settings), settings, week) if s.sport is Sport.RUN]


def long_run(settings, week) -> int:
    return next(s.minutes for s in runs(settings, week) if s.long)


def _activity(store: Store, day: date, sport: str, minutes: int, type_key: str | None = None) -> None:
    start = datetime(day.year, day.month, day.day, 7, tzinfo=UTC)
    key = type_key or sport
    store.save_activity(Activity("garmin", f"{key}-{day}", sport, key, key, start, minutes * 60.0))


def _weeks_of(store: Store, **minutes_by_type) -> None:
    """Six weeks before START of the same activities: type key (or sport) to minutes."""
    for w in range(1, 7):
        monday = START - timedelta(weeks=w)
        for i, (key, minutes) in enumerate(minutes_by_type.items()):
            sport = key if key in ("swim", "bike", "run", "strength") else "other"
            _activity(store, monday + timedelta(days=i), sport, minutes, key)


# The issue's table, recomputed


def test_no_history_is_unchanged():
    weeks = season(plan())
    assert weeks[0].hours == 12 and all(w.run_hours is None for w in weeks)
    assert long_run(plan(), weeks[0]) == 100


def test_3_hours_starts_low_with_a_real_long_run_and_reaches_the_range():
    settings = plan(3, run=1)
    weeks = season(settings)
    assert weeks[0].hours == 3
    for i in (0, 4, 10, 16):
        assert long_run(settings, weeks[i]) >= 60  # the 70.3's floor, was 25 min in week 1
    reach = next(w for w in weeks if w.hours >= 12)
    assert reach.phase in (Phase.BUILD, Phase.PEAK)  # reaches the range before the taper (it never did at 10%)


def test_8_hours_reaches_the_range_sooner_than_at_10_percent():
    weeks = season(plan(8, run=2.5))
    assert weeks[0].hours == 8
    assert next(w.number for w in weeks if w.hours >= 12) <= 7  # week 9 at 10% a week


def test_3_hours_with_hockey_twice_a_week_starts_higher(tmp_path):
    store = Store(tmp_path / "t.db")
    settings = plan(activities=HOCKEY)
    store.save_settings(settings)
    _weeks_of(store, swim=45, bike=75, run=60)
    volume = recent_volume(store, START)
    assert volume == StartingVolume(hours=4.0, weeks=6, before=START, other_hours=1.0, run_hours=1.0)
    hockey = season(settings.model_copy(update={"starting_volume": volume}))
    alone = season(plan(3, run=1))
    assert hockey[0].hours == 4
    assert next(w.number for w in hockey if w.hours >= 12) < next(w.number for w in alone if w.hours >= 12)


def test_every_week_of_a_3_hour_start_with_hockey_keeps_the_hard_rules():
    settings = plan(4, run=1, activities=HOCKEY)
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        previous = schedule


# What counts toward recent training


def test_synced_cardio_counts_at_its_weight_and_strength_and_walking_dont(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(plan())
    _weeks_of(store, bike=120, indoor_rowing=60, ice_hockey=60, walking=120, strength=60, yoga=60)
    volume = recent_volume(store, START)
    assert volume.other_hours == 1.2  # rowing 0.75 h + hockey 0.5 h, to a tenth
    assert volume.hours == 3.2  # 2 h of riding + 1.25, to a tenth
    assert volume.run_hours is None  # no runs synced: the run starts from its share


def test_a_synced_game_the_settings_also_hold_counts_once(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(plan(activities=HOCKEY))
    _weeks_of(store, bike=180, ice_hockey=120)  # the two games, synced
    assert recent_volume(store, START).other_hours == 1.0


def test_easy_other_activities_dont_count(tmp_path):
    store = Store(tmp_path / "t.db")
    family = [a.model_copy(update={"intensity": ActivityIntensity.EASY}) for a in HOCKEY]
    store.save_settings(plan(activities=family))
    _weeks_of(store, bike=180)
    assert recent_volume(store, START).other_hours == 0


def test_cardio_alone_is_history(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(plan())
    _weeks_of(store, indoor_rowing=240)
    assert recent_volume(store, START) == StartingVolume(hours=3.0, weeks=6, before=START, other_hours=3.0)


def test_only_finished_weeks_count(tmp_path):
    # The same 3 h every week for 8 weeks up to the Monday of the week before the plan; set up on that Tuesday, with
    # only Monday's hour of the week in progress synced. That week isn't finished: the 6 weeks before it count.
    store = Store(tmp_path / "t.db")
    store.save_settings(plan())
    for w in range(1, 9):
        monday = START - timedelta(weeks=w + 1)
        for i in range(3):
            _activity(store, monday + timedelta(days=i), "bike", 60)
    tuesday = START - timedelta(days=6)
    _activity(store, START - timedelta(days=7), "bike", 60)
    volume = with_starting_volume(store, None, plan(), tuesday).starting_volume
    assert volume == StartingVolume(hours=3.0, weeks=6, before=START)
    # Once that week is over (here with its 3 h), it counts.
    for i in (1, 2):
        _activity(store, START - timedelta(days=7 - i), "bike", 60)
    assert with_starting_volume(store, None, plan(), START).starting_volume.hours == 3.0
    assert recent_volume(store, START, today=START - timedelta(days=1)).hours == 3.0


def test_the_figure_follows_new_activities_until_the_plan_starts(tmp_path):
    store = Store(tmp_path / "t.db")
    _weeks_of(store, bike=180)
    old = plan()
    store.save_settings(old)
    new = plan(activities=HOCKEY)
    assert with_starting_volume(store, old, new, START - timedelta(days=3)).starting_volume.hours == 4.0
    started = new.model_copy(update={"starting_volume": StartingVolume(hours=3, weeks=6, before=START)})
    assert with_starting_volume(store, started, started, START + timedelta(days=8)).starting_volume.hours == 3


# The override


def test_the_override_replaces_the_measured_figure():
    settings = plan(3, run=1, starting_hours_override=9)
    weeks = season(settings)
    assert weeks[0].hours == 9
    assert season(plan(starting_hours_override=9))[0].hours == 9  # with no history too
    note = starting_note(settings, weeks)
    assert note.startswith(
        "The plan starts from the 9 h a week you set in Settings; your synced training measured 3 h."
    )


def test_a_fit_athletes_own_figure_starts_prep_near_it(tmp_path):
    # 8–12 h with Prep weeks; the sync measured 6.1 h, the athlete knows they do 8.
    measured = StartingVolume(hours=6.1, weeks=6, before=date(2026, 11, 2))
    settings = Settings(
        plan_start=date(2026, 11, 2), race_date=date(2027, 5, 23), min_hours=8, max_hours=12, activities=[]
    ).model_copy(update={"starting_volume": measured})
    before = season(settings)
    assert before[0].phase is Phase.PREP and [w.hours for w in before[:3]] == [6, 6.5, 7]
    own = settings.model_copy(update={"starting_hours_override": 8.0})
    weeks = season(own)
    # Prep eases in an hour under it, then holds it.
    assert [w.hours for w in weeks[:3]] == [7, 8, 8]
    assert starting_note(own, weeks) == (
        "The plan starts from the 8 h a week you set in Settings; your synced training measured 6.1 h."
        " Prep eases in at 7 h in week 1 and builds to 8 h."
    )
    # Fitter than the range: Prep still stays at its low end.
    assert [w.hours for w in season(own.model_copy(update={"starting_hours_override": 12.0}))[:3]] == [7, 8, 8]
    store = Store(tmp_path / "t.db")
    store.save_settings(own)
    assert starting_hint(store, own, date(2026, 11, 1)).startswith(
        "The plan starts from your own figure, 8 h a week. Measured from your synced training: 6.1 h a week."
    )
    assert "Fitter than that" in starting_hint(store, settings, date(2026, 11, 1))


def test_an_override_in_range_keeps_the_plan():
    assert [w.hours for w in season(plan(3, starting_hours_override=12))] == [w.hours for w in season(plan())]


# Separate ramps


def test_running_ramps_more_slowly_than_the_week():
    settings = plan(3, run=0.5)
    weeks = season(settings)
    capped = [w for w in loading(weeks) if w.run_hours is not None]
    assert len(capped) >= 3
    for before, after in zip(capped, capped[1:], strict=False):
        assert after.run_hours <= max(before.run_hours * (1 + RUN_RAMP_PER_WEEK), before.run_hours + RUN_RAMP_MIN_STEP)
        assert after.run_hours + 1e-9 >= before.run_hours
    # The week itself climbs faster than running may.
    hours = [w.hours for w in loading(weeks)]
    assert any(b > a * (1 + RUN_RAMP_PER_WEEK) + 1e-9 for a, b in zip(hours, hours[1:], strict=False))
    for a, b in zip(hours, hours[1:], strict=False):
        assert b <= max(a * (1 + RAMP_PER_WEEK), a + RAMP_MIN_STEP) + 1e-9
    # Below its cap, the run holds only the cap (plus the long-run floor's top-up); the swim and bike take the rest.
    week = capped[-1]
    total = sum(s.minutes for s in triathlon_sessions(race_of(settings), settings, week))
    assert total == pytest.approx(week.hours * 60, rel=0.1)


def test_running_stops_ramping_once_it_reaches_its_share():
    weeks = season(plan(3, run=1))
    first_free = next(i for i, w in enumerate(weeks) if w.run_hours is None and not w.recovery)
    assert all(w.run_hours is None for w in weeks[first_free:])


# The long-run floor


@pytest.mark.parametrize("key", list(REGISTRY))
def test_the_long_run_is_at_least_the_races_floor_or_the_ramps_and_the_longest_run(key):
    race = REGISTRY[key]
    lo = race.hours[0]
    settings = plan(lo / 4, run=0.3, race_type=key, min_hours=lo, max_hours=race.hours[1])
    floor = min(race.caps.min_long_run, race.caps.long_run)
    for week in season(settings):
        if week.phase is Phase.TAPER or week.race_week:
            continue
        sessions = runs(settings, week)
        long = next(s for s in sessions if s.long)
        if week.run_hours is None:
            assert long.minutes >= floor, (week.number, sessions)
        else:
            # While running builds up from the athlete's own, the floor gives way to it (at most half the week's
            # running, at least 20 minutes) and Trade-offs says so.
            assert long.minutes >= min(floor, max(week.run_hours * 60 * 0.5 // 5 * 5, 20)), (week.number, sessions)
            if long.minutes < floor:
                assert f"Long run shorter than the race's usual {floor} min" in long.trade_off
        assert long.minutes == max(s.minutes for s in sessions)


def test_floors_rise_with_the_distance():
    floors = [REGISTRY[k].caps.min_long_run for k in ("sprint", "olympic", "70.3", "ironman")]
    assert floors == sorted(floors) and floors[2] == 60


# Settings and the Season page


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: START - timedelta(days=10))
    with TestClient(app) as c:
        yield sign_in(c)


def test_settings_show_the_measured_figure_and_save_the_override(client):
    store = client.app.state.store
    store.save_settings(plan(3, run=1))
    page = client.get("/settings/hours").text
    assert "Measured from your synced training: 3 h a week." in page
    assert 'name="starting_hours_override" value=""' in page
    form = _settings_form(client)
    form.update(plan_start=START.isoformat(), race_date=RACE.isoformat(), min_hours="12", max_hours="15")
    form["starting_hours_override"] = "9"
    assert client.post("/settings", data=form, follow_redirects=False).status_code == 303
    assert store.settings().starting_hours_override == 9
    assert "9 h a week you set in Settings" in client.get("/season").text
    form["starting_hours_override"] = ""
    client.post("/settings", data=form, follow_redirects=False)
    assert store.settings().starting_hours_override is None


def test_the_season_page_says_why_the_range_is_out_of_reach(client):
    store = client.app.state.store
    short = plan(3, run=1).model_copy(update={"plan_start": date(2027, 4, 26)})
    short = short.model_copy(update={"starting_volume": StartingVolume(hours=3, weeks=6, before=date(2027, 4, 26))})
    store.save_settings(short)
    text = client.get("/season").text
    assert "too few weeks before the taper to reach 12 h" in text
