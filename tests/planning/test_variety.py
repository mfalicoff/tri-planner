"""Workout variety: versions of a session at the same load, chosen per week without repeats. All data synthetic."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import WeekEdits, fixed_week, plan_week, week_sessions
from tri_planner.planning.sessions import Intensity, Phase, Sport
from tri_planner.planning.workouts import (
    LIBRARY,
    VARIANT_TOLERANCE,
    VARIANT_TOLERANCE_MINUTES,
    VARIANT_TOLERANCE_TSS,
    describe,
    stress,
    structure,
    variant_count,
    workout,
)
from tri_planner.replanning.service import week_schedule
from tri_planner.web.app import create_app

SETTINGS = Settings(race_date=date(2027, 6, 13), plan_start=date(2026, 11, 30))
VARYING = sorted(name for name, e in LIBRARY.items() if e.variants)


def _sport(name: str) -> Sport:
    return LIBRARY[name].build(60, 112).steps[0].sport if LIBRARY[name].swim else LIBRARY[name].build(60).steps[0].sport


def test_sessions_that_vary_and_those_that_dont():
    assert {"Sweet-spot intervals", "Threshold swim (CSS)", "Tempo or hills", "Easy run with strides"} <= set(VARYING)
    for name in LIBRARY:
        if name.startswith(("Swim test", "Bike test", "Run test", "Race rehearsal")):
            assert variant_count(name, _sport(name)) == 1
    assert variant_count("Sweet-spot intervals", Sport.BIKE, Intensity.EASY) == 1  # made easy: held steady


@pytest.mark.parametrize("name", VARYING)
@pytest.mark.parametrize("minutes", [25, 30, 35, 40, 45, 50, 60, 75, 90, 120, 150])
def test_every_version_keeps_the_load_of_the_base(name, minutes):
    sport = _sport(name)
    base_tss, base_hard = stress(workout(name, sport, Intensity.HARD, minutes, 112))
    for v in range(1, variant_count(name, sport, Intensity.HARD, minutes, 112)):
        w = workout(name, sport, Intensity.HARD, minutes, 112, v)
        assert w.total_seconds == minutes * 60
        tss, hard = stress(w)
        assert abs(tss - base_tss) <= max(VARIANT_TOLERANCE * base_tss, VARIANT_TOLERANCE_TSS), (v, tss, base_tss)
        assert abs(hard - base_hard) <= max(VARIANT_TOLERANCE * base_hard, VARIANT_TOLERANCE_MINUTES), (v, hard)


def _planned_lengths() -> dict[tuple[str, Sport], set[int]]:
    """Every length the default season plans each varying session at, in the weeks that vary (a taper's or race
    week's short race-pace run is one block, and its week keeps the base version anyway)."""
    settings = Settings()
    out: dict[tuple[str, Sport], set[int]] = {}
    for week in season(settings):
        if fixed_week(week):
            continue
        for s in week_sessions(settings, week, None):
            if variant_count(s.name, s.sport, s.intensity) > 1:
                out.setdefault((s.name, s.sport), set()).add(s.minutes)
    return out


def test_every_version_is_a_different_workout_at_every_planned_length():
    """Not the same set with other rests (2 × 11 min with 3 or 4 minutes easy): each version offered at a length
    has its own structure, and every version the rotation picks is one of them."""
    planned = _planned_lengths()
    assert {"Sweet-spot intervals", "Tempo or hills", "Endurance swim"} <= {name for name, _ in planned}
    for (name, sport), lengths in planned.items():
        # The planned lengths, and the shorter and longer ones a placed or edited session can take.
        for minutes in sorted(lengths | set(range(25, 155, 5))):
            for css in (None, 85, 112, 150):
                n = variant_count(name, sport, Intensity.HARD, minutes, css)
                offered = [workout(name, sport, Intensity.HARD, minutes, css, v) for v in range(n)]
                shapes = [structure(w) for w in offered]
                assert len(set(shapes)) == n, (name, minutes, css, shapes)
                if minutes in lengths and css in (None, 112):
                    assert n == variant_count(name, sport), (name, minutes, css, shapes)  # all of them fit
                for v in range(variant_count(name, sport)):
                    assert structure(workout(name, sport, Intensity.HARD, minutes, css, v)) in shapes


def test_a_short_sweet_spot_session_offers_different_sets():
    """45 minutes: 2 × 11, 3 × 7 and 22 minutes straight, at the same work."""
    shapes = [structure(workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 45, None, v)) for v in range(3)]
    assert shapes == [(("sweet spot", 2),), (("sweet spot", 3),), (("sweet spot", 1),)]


def test_versions_read_differently():
    settings = Settings(ftp_w=245, swim_css_s_per_100m=112, run_threshold_s_per_km=285)
    lines = {
        describe(workout("Sweet-spot intervals", Sport.BIKE, Intensity.HARD, 75, None, v), Sport.BIKE, settings).summary
        for v in range(3)
    }
    assert len(lines) == 3 and any(line.startswith("4 × 9 min") for line in lines)
    swims = [workout("Threshold swim (CSS)", Sport.SWIM, Intensity.HARD, 60, 112, v) for v in range(3)]
    sets = [next(s.repeats for s in w.steps if s.part.value == "Main set") for w in swims]
    assert sets == [6, 12, 3]  # 6 × 200 m, 12 × 100 m, 3 × 400 m: the same 1,200 m at CSS


def _season_sessions():
    weeks = season(SETTINGS)
    return weeks, [{s.id: s for s in week_sessions(SETTINGS, w, None)} for w in weeks]


def test_no_version_repeats_in_consecutive_weeks():
    weeks, by_week = _season_sessions()
    for i in range(1, len(weeks)):
        if fixed_week(weeks[i]) and fixed_week(weeks[i - 1]):
            continue
        for sid, s in by_week[i].items():
            before = by_week[i - 1].get(sid)
            if before is not None and before.name == s.name and variant_count(s.name, s.sport) > 2:
                assert s.variant != before.variant, (weeks[i].number, s.name)
    # And the versions do vary over the season.
    seen = {s.variant for sessions in by_week for s in sessions.values() if s.name == "Sweet-spot intervals"}
    assert seen == {0, 1, 2, 3}


def test_tests_taper_and_recovery_weeks_keep_the_base_version():
    weeks, by_week = _season_sessions()
    for w, sessions in zip(weeks, by_week, strict=True):
        if w.test or w.recovery or w.race_week or w.phase is Phase.TAPER:
            assert {s.variant for s in sessions.values()} == {0}, w.number


def test_re_solving_keeps_the_version():
    week = next(w for w in season(SETTINGS) if not fixed_week(w) and w.index > 4)
    first = plan_week(SETTINGS, week)
    again = plan_week(SETTINGS, week, WeekEdits(), last_solve=first)
    assert {p.session.id: p.session.variant for p in first.placements} == {
        p.session.id: p.session.variant for p in again.placements
    }
    assert any(p.session.variant for p in first.placements)


def _upcoming_varying_session(c, today: date):
    store = c.app.state.store
    for monday in (today - timedelta(days=today.weekday()) + timedelta(days=7 * k) for k in range(8)):
        week = week_for(store.settings(), monday)
        if week is None or fixed_week(week):
            continue
        for p in week_schedule(store, week, today).placements:
            if variant_count(p.session.name, p.session.sport, p.session.intensity) > 1 and week.start >= today:
                return week, p
    raise AssertionError("no varying session ahead")


def test_try_another_version_changes_only_that_session(tmp_path):
    today = date(2027, 1, 4)
    app = create_app(tmp_path / "v.db", today=lambda: today)
    with sign_in(TestClient(app)) as c:
        store = c.app.state.store
        week, p = _upcoming_varying_session(c, today)
        before = {q.session.id: q.session.variant for q in week_schedule(store, week, today).placements}
        page = c.get(f"/session/{week.start.isoformat()}/{p.session.id}").text
        n = variant_count(p.session.name, p.session.sport)
        assert "Try another version" in page and f"Version {p.session.variant + 1} of {n}, same load" in page
        solved = store.last_solved_at()
        r = c.post(f"/session/{week.start.isoformat()}/{p.session.id}/version", follow_redirects=False)
        assert r.status_code == 303
        # The week was solved again, which is what sends the changed workout to the watch (`send_workouts.due`).
        assert store.last_solved_at() > solved
        after = {q.session.id: q.session.variant for q in store.schedule(week.start).placements}
        assert after[p.session.id] == (before[p.session.id] + 1) % n
        assert {k: v for k, v in after.items() if k != p.session.id} == {
            k: v for k, v in before.items() if k != p.session.id
        }
        assert store.edits(week.start).variants == {p.session.id: after[p.session.id]}
        # A session that isn't in the week has no other version.
        assert c.post(f"/session/{week.start.isoformat()}/strength-99/version").status_code == 404


def test_too_short_for_the_base_a_version_that_fits_is_the_only_one():
    """10 minutes leaves no room for the strides, but the progression finish fits: that is the one version."""
    assert variant_count("Easy run with strides", Sport.RUN, Intensity.EASY, 10) == 1
    for v in range(3):
        w = workout("Easy run with strides", Sport.RUN, Intensity.EASY, 10, None, v)
        assert w.total_seconds == 600 and structure(w) == (("easy", 1), ("progressing to steady", 1))
