"""The pool's length: swims in whole lengths of it, yards for a yard pool, the swim test, and what each watch format
carries. Synthetic athlete only."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from signin import sign_in
from test_settings_rejected import page_form
from test_variety import stress
from test_watch_workouts import decode

from tri_planner.core.pool import DEFAULT_POOL, Pool, PoolUnit
from tri_planner.core.settings import Settings
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.races import SWIM_TEST, SWIM_TEST_YARDS
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.workouts import (
    LIBRARY,
    VARIANT_TOLERANCE,
    VARIANT_TOLERANCE_MINUTES,
    VARIANT_TOLERANCE_TSS,
    Part,
    describe,
    variant_count,
    workout,
)
from tri_planner.replanning.service import week_schedule, weeks_to_replan
from tri_planner.sending.fit_workout import fit_file
from tri_planner.sending.watch_workouts import Repeat, for_session, intervals_text
from tri_planner.training.matching import step_completion
from tri_planner.training.threshold_tests import FitTest, css_from
from tri_planner.web.app import create_app
from tri_planner.web.today import session_view

CREATED = datetime(2027, 1, 5, 7, 0, tzinfo=UTC)
LONG = Pool(length=50)
YARDS = Pool(unit=PoolUnit.YARDS)
ODD = Pool(length=33.33)
POOLS = [DEFAULT_POOL, LONG, YARDS, ODD, Pool(length=20), Pool(length=17), Pool(length=33.33, unit=PoolUnit.YARDS)]
SWIMS = [name for name, entry in LIBRARY.items() if entry.swim]
CSS = 112


def swim(name="Endurance swim", minutes=60, pool=DEFAULT_POOL, variant=0, work=0):
    return workout(name, Sport.SWIM, Intensity.HARD, minutes, CSS, variant, work, pool)


def laid_out(w) -> list[tuple[int, float | None]]:
    return [(s.repeats, s.distance_m) for s in w.steps]


# Whole lengths


@pytest.mark.parametrize("pool", POOLS, ids=str)
@pytest.mark.parametrize("name", SWIMS)
@pytest.mark.parametrize("minutes", [30, 45, 60, 90])
def test_every_swim_is_whole_lengths_and_fills_its_minutes(pool, name, minutes):
    for variant in range(variant_count(name, Sport.SWIM, Intensity.HARD, minutes, CSS, pool)):
        for work in (0, minutes - 10):
            w = swim(name, minutes, pool, variant, work)
            assert w.total_seconds == minutes * 60
            for metres in (s.distance_m for s in w.steps if s.distance_m):
                lengths = metres / pool.length_m
                assert lengths == pytest.approx(round(lengths), abs=0.01) and round(lengths) >= 1


@pytest.mark.parametrize("pool", POOLS, ids=str)
@pytest.mark.parametrize("name", ["Endurance swim", "Threshold intervals (CSS)"])
@pytest.mark.parametrize("minutes", [30, 45, 60, 90])
def test_every_version_keeps_the_load_in_every_pool(pool, name, minutes):
    base_tss, base_hard = stress(swim(name, minutes, pool))
    for variant in range(1, variant_count(name, Sport.SWIM, Intensity.HARD, minutes, CSS, pool)):
        tss, hard = stress(swim(name, minutes, pool, variant))
        assert abs(tss - base_tss) <= max(VARIANT_TOLERANCE * base_tss, VARIANT_TOLERANCE_TSS)
        assert abs(hard - base_hard) <= max(VARIANT_TOLERANCE * base_hard, VARIANT_TOLERANCE_MINUTES)


def test_a_25_m_pool_gives_the_swims_there_were_before_the_setting():
    assert Settings().pool == Pool() == DEFAULT_POOL
    assert laid_out(swim()) == [(1, 400), (4, 50), (4, 500), (1, 200)]
    assert laid_out(swim("Threshold intervals (CSS)")) == [(1, 700), (4, 50), (6, 200), (1, 500), (1, 200)]
    assert laid_out(swim("Threshold intervals (CSS)", variant=1))[2] == (12, 100)
    assert all(isinstance(s.distance_m, int) for s in swim().steps)


def test_a_50_m_pool_has_no_half_lengths_and_keeps_its_50s():
    w = swim("Technique and drills", pool=LONG)
    assert [s.distance_m for s in w.steps if s.part is Part.MAIN] == [50, 100]
    assert (LONG.fit(150), LONG.fit(200), LONG.fit(500)) == (150, 200, 500)
    # The easy swims finish where they started.
    assert all(LONG.rounded(d, 300) % 100 == 0 for d in range(30, 900, 10))


def test_an_unusual_pool_rounds_to_an_even_number_of_lengths_when_one_is_near():
    assert ODD.fit(200) == pytest.approx(6 * 33.33)
    assert ODD.fit(500) == pytest.approx(16 * 33.33)
    assert ODD.fit(100) == pytest.approx(3 * 33.33)  # two and four lengths are both a third off
    settings = Settings(swim_css_s_per_100m=CSS, pool=ODD)
    shown = describe(swim("Threshold intervals (CSS)", pool=ODD), Sport.SWIM, settings)
    assert next(s for s in shown.steps if s.main).what == "6 × 200 m at CSS, 20 s rest"


@pytest.mark.parametrize("length", [0, 9, 101])
def test_a_pool_that_cant_be_is_refused(length):
    with pytest.raises(ValidationError):
        Pool(length=length)


# Yards


def test_a_yard_pool_shows_yards_and_paces_per_100_yards():
    settings = Settings(swim_css_s_per_100m=CSS, pool=YARDS)
    w = swim("Threshold intervals (CSS)", pool=YARDS)
    assert next(s for s in w.steps if s.repeats == 6).distance_m == 182.88  # 200 yd, kept in metres
    d = describe(w, Sport.SWIM, settings)
    main = next(s for s in d.steps if s.main)
    assert main.what == "6 × 200 yd at CSS, 20 s rest"
    assert main.target == "1:41–1:45 /100 yd, 3:22–3:30 per 200 yd"
    assert d.basis == "CSS 1:42 /100 yd"
    words = " ".join([d.summary, d.basis, *(f"{s.what} {s.target}" for s in d.steps)])
    assert " m " not in f"{words} " and "/100 m" not in words


def test_a_css_typed_per_100_yards_reads_back_the_same():
    for typed in range(60, 200):
        stored = round(YARDS.pace_stored(typed))
        assert round(YARDS.pace_shown(stored)) == typed


# The swim test


def _test_laps(pool: Pool, css: float) -> FitTest:
    """Both time trials swum with 20 s in hand and the rest at ``css`` per 100 m."""
    return FitTest([], [], [(d, 20 + d * css / 100) for d in pool.test_distances])


@pytest.mark.parametrize("pool", [*POOLS, Pool(length=30)], ids=str)
def test_the_swim_test_gives_the_css_in_every_pool(pool):
    trials = [
        s.distance_m for s in swim("Swim test: 400 m and 200 m time trials (CSS)", 45, pool).steps if s.distance_m
    ]
    assert tuple(trials) == pool.test_distances
    assert css_from(_test_laps(pool, 105), pool) == 105
    # A test swum in a 25 m pool still counts after the setting changed.
    assert css_from(_test_laps(DEFAULT_POOL, 105), pool) == 105


def test_the_swim_test_is_named_in_the_pools_unit():
    def names(settings):
        return {s.name for w in season(settings) for s in sessions_for(settings, w) if s.test and s.sport is Sport.SWIM}

    assert names(Settings()) == names(Settings(pool=LONG)) == {SWIM_TEST}
    assert names(Settings(pool=YARDS)) == {SWIM_TEST_YARDS}
    step = next(s for s in swim(SWIM_TEST_YARDS, 45, YARDS).steps if s.distance_m)
    assert "CSS per 100 yd is (400 yd time − 200 yd time) ÷ 2" in step.note


# The watch


def watch(pool: Pool, name="Endurance swim"):
    settings = Settings(swim_css_s_per_100m=CSS, pool=pool)
    (w,) = for_session(Session("s", Sport.SWIM, name, 60, Intensity.EASY), 60, settings)
    return w, settings


def test_intervals_text_ends_with_the_pool_length_and_is_unchanged_at_25_m():
    text = {str(p): intervals_text(*watch(p)) for p in (DEFAULT_POOL, LONG, YARDS, ODD)}
    assert "pool" not in text["25 m"] and "- 500mtr 2:00/100m-2:10/100m Pace steady" in text["25 m"]
    assert text["50 m"].endswith("\n\npool length: 50m\n")
    assert text["25 yd"].endswith("\n\npool length: 25y\n")
    assert "- 500y 1:50/100y-1:59/100y Pace steady" in text["25 yd"] and "mtr" not in text["25 yd"]
    assert text["33.33 m"].endswith("\n\npool length: 33.33m\n") and "- 533.28mtr " in text["33.33 m"]
    ride = Session("b", Sport.BIKE, "Easy ride", 60, Intensity.EASY)
    settings = Settings(pool=YARDS)
    assert "pool" not in intervals_text(for_session(ride, 60, settings)[0], settings)


@pytest.mark.parametrize(
    ("pool", "metres", "unit"),
    [(DEFAULT_POOL, 25, "metric"), (LONG, 50, "metric"), (YARDS, 22.86, "statute"), (ODD, 33.33, "metric")],
    ids=str,
)
def test_a_fit_file_holds_the_pool_length_and_whole_lengths(pool, metres, unit):
    w, settings = watch(pool)
    messages = decode(fit_file(w, settings, CREATED))
    head = messages[1][1]
    assert (head["pool_length"], head["pool_length_unit"]) == (metres, unit)
    planned = [s.steps[0].metres if isinstance(s, Repeat) else s.metres for s in w.steps]
    sent = [m["duration_distance"] for n, m in messages if n == "workout_step" and m["duration_type"] == "distance"]
    assert sent == pytest.approx(planned)
    ride = Session("b", Sport.BIKE, "Easy ride", 60, Intensity.EASY)
    head = decode(fit_file(for_session(ride, 60, settings)[0], settings, CREATED))[1][1]
    assert "pool_length" not in head


def test_a_followed_yard_swims_laps_match_its_steps():
    w = swim(pool=YARDS)
    laps = []
    for s in w.steps:
        laps += [
            (float(s.seconds), s.distance_m),
            *([(float(s.rest_seconds), 0.0)] if s.repeats > 1 else []),
        ] * s.repeats
    done = step_completion(w.steps, tuple(laps))
    assert done is not None and all(d.complete for d in done)


# Settings and the pages

TODAY = date(2027, 1, 6)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db", today=lambda: TODAY, run_jobs=False)
    with TestClient(app) as c:
        yield sign_in(c)


def save(client, path, **values):
    form = {k: v for k, v in page_form(client, path)} | values
    return client.post("/settings", data=form, follow_redirects=False)


def test_the_pool_is_saved_and_an_impossible_one_refused(client):
    store = client.app.state.store
    page = client.get("/settings/facilities").text
    assert 'name="pool_length" inputmode="decimal" value="25"' in page
    assert save(client, "/settings/facilities", pool_length="33,33", pool_unit="yd").status_code == 303
    assert store.settings().pool == Pool(length=33.33, unit=PoolUnit.YARDS)
    for wrong in ("5", "", "long"):
        r = save(client, "/settings/facilities", pool_length=wrong)
        assert r.status_code == 400 and 'id="form-error"' in r.text
    # A place's hours being edited: that form has no pool, and keeps it.
    assert "pool_length" not in dict(page_form(client, "/settings/facilities?edit=gym"))
    assert save(client, "/settings/facilities?edit=gym").status_code == 303
    assert store.settings().pool == Pool(length=33.33, unit=PoolUnit.YARDS)


def test_thresholds_in_a_yard_pool(client):
    store = client.app.state.store
    store.save_settings(Settings(swim_css_s_per_100m=CSS, pool=YARDS))
    page = client.get("/settings/thresholds").text
    assert 'value="1:42"' in page and "/100 yd" in page and "(400 yd − 200 yd) ÷ 2" in page and "/100 m" not in page
    assert save(client, "/settings/thresholds").status_code == 303
    assert store.settings().swim_css_s_per_100m == CSS  # left as shown: not converted twice
    save(client, "/settings/thresholds", css="1:36")
    assert store.settings().swim_css_s_per_100m == 105
    # 96 s per 100 yd from the two times.
    save(client, "/settings/thresholds", swim_400="6:32", swim_200="3:20")
    assert store.settings().swim_css_s_per_100m == 105
    assert "CSS 1:36 /100 yd" in client.get("/settings").text


def test_the_pages_show_a_yard_pools_swims_in_yards(client):
    store = client.app.state.store
    store.save_settings(Settings(swim_css_s_per_100m=CSS, pool=YARDS))
    settings = store.settings()
    week = next(w for w in season(settings) if w.start <= TODAY < w.start + timedelta(days=7))
    schedule = week_schedule(store, week, TODAY)
    p = next(p for p in schedule.placements if p.session.sport is Sport.SWIM)
    view = session_view(store, TODAY, week.start, p.session.id)
    assert view is not None and view["card"].distance.endswith("00 yd")
    page = client.get(f"/session/{week.start}/{p.session.id}").text
    assert " yd " in page and "/100 yd" in page and "/100 m" not in page and "per 100 m " not in page


def test_a_new_pool_length_moves_no_session(client):
    store = client.app.state.store
    assert weeks_to_replan(store, Settings(), Settings(pool=LONG), TODAY) == []
