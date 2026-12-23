"""A race changed mid-season: the save never half-applies, a session already started survives the re-plan, the weeks
still to plan get the new race's phases, running ramps from the athlete's own running and strength cuts are said."""

import html
from dataclasses import replace
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules, assert_phase_rules
from signin import sign_in
from test_app import _settings_form

from tri_planner.core.settings import FinishedWeek, Settings, StartingVolume
from tri_planner.planning import planner
from tri_planner.planning.plan import (
    keep_finished_weeks,
    phase_lengths,
    phase_notes,
    season,
    sessions_for,
    strength_note,
)
from tri_planner.planning.planner import plan_week
from tri_planner.planning.sessions import Phase, Sport
from tri_planner.replanning.service import NotApplied, ensure_solved, save_and_replan
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app
from tri_planner.web.setup import pattern_routine
from tri_planner.web.starting_view import starting_note

TZ = "America/Toronto"
MONDAY = date(2027, 1, 4)


def at(hour: int, minute: int) -> datetime:
    return datetime(2027, 1, 4, hour, minute, tzinfo=ZoneInfo(TZ))


def olympic() -> Settings:
    """An Olympic on May 30 from January 4: Base from week 1, which is a test week. Weekdays 5:45–8:30 and
    17:30–21:00."""
    return Settings(
        race_type="olympic",
        plan_start=MONDAY,
        race_date=date(2027, 5, 30),
        min_hours=4,
        max_hours=6,
        timezone=TZ,
        routine=pattern_routine("work"),
    )


def started_strength(store: Store) -> None:
    """This morning's 5:45 session is the test-day version of strength ("upper body and core"), already under way."""
    schedule = store.schedule(MONDAY)
    strength = next(p for p in schedule.placements if p.session.switched_from)
    others = [p for p in schedule.placements if p is not strength]
    # Whatever else was in this morning's window goes to the evening, so the strength session starts at 5:45.
    others = [
        replace(p, window="Evening", start=time(19, 30)) if p.day == 0 and p.window == "Morning" else p for p in others
    ]
    moved = replace(strength, day=0, window="Morning", start=time(5, 45), indoor=True, legs=())
    schedule.placements = [moved, *others]
    store.save_schedule(schedule)


@pytest.fixture
def started(tmp_path):
    store = Store(tmp_path / "db")
    settings = olympic()
    store.save_settings(settings)
    ensure_solved(store, MONDAY, now=at(5, 0))
    assert season(settings)[0].test and season(settings)[0].phase is Phase.BASE
    started_strength(store)
    return store, settings


def test_moving_the_race_at_810_after_a_545_session_started_re_plans_around_it(started):
    store, old = started
    new = keep_finished_weeks(old, old.model_copy(update={"race_date": date(2027, 11, 7)}), MONDAY, [])
    assert season(new)[0].phase is Phase.PREP and not season(new)[0].test
    save_and_replan(store, old, new, MONDAY, at(8, 10), later=lambda *a: None)
    assert store.settings().race_date == date(2027, 11, 7)
    week = season(new)[0]
    schedule = store.schedule(MONDAY)
    kept = next(p for p in schedule.placements if p.day == 0 and p.start == time(5, 45))
    assert kept.session.switched_from, "the started session stays as it was"
    assert_hard_rules(new, schedule, locked={kept.session.id})
    # The rest of the week is the Prep week's: no tests.
    assert not any(p.session.test for p in schedule.placements)
    assert {s.id for s in sessions_for(new, week)} >= {p.session.id for p in schedule.placements}


def test_a_save_whose_re_plan_fails_leaves_settings_and_weeks_as_they_were(started, monkeypatch):
    store, old = started
    before = store.schedules()

    def fails(*a, **k):
        raise RuntimeError("Scheduler found no week: INFEASIBLE")

    monkeypatch.setattr(planner, "solve", fails)
    new = keep_finished_weeks(old, old.model_copy(update={"race_date": date(2027, 11, 7)}), MONDAY, [])
    later = []
    with pytest.raises(NotApplied):
        save_and_replan(store, old, new, MONDAY, at(8, 10), later=lambda *a: later.append(a))
    assert store.settings() == old
    assert store.schedules() == before
    assert later == []


def test_the_settings_page_says_a_failed_save_was_not_saved(tmp_path, monkeypatch):
    app = create_app(tmp_path / "app.db", today=lambda: date(2026, 12, 8), run_jobs=False)
    with TestClient(app) as client:
        sign_in(client)
        form = _settings_form(client)
        client.post("/settings", data=form)
        stored = client.app.state.store.settings()

        def fails(*a, **k):
            raise RuntimeError("Scheduler found no week: INFEASIBLE")

        monkeypatch.setattr(planner, "solve", fails)
        form["max_sessions_per_day"] = "2"
        r = client.post("/settings", data=form, follow_redirects=False)
        assert r.status_code == 400
        assert "the plan couldn't be re-made with this change" in html.unescape(r.text)
        assert client.app.state.store.settings() == stored
        # The next save works as before.
        monkeypatch.undo()
        r = client.post("/settings", data=form, follow_redirects=False)
        assert r.status_code == 303


def test_sessions_held_where_they_happened_that_break_a_rule_stay_and_the_week_is_solved_around_them():
    """Two strength sessions done on Monday and Tuesday (the week's sessions changed under them): holding them in the
    model would leave no week, so they stay as they were and the rest is placed around them."""
    settings = olympic()
    week = season(settings)[2]
    first = plan_week(settings, week, today=week.start)
    strength = sorted((p for p in first.placements if p.session.sport is Sport.STRENGTH), key=lambda p: p.day)
    assert len(strength) >= 2
    a, b = strength[0], strength[1]
    others = [p for p in first.placements if p not in (a, b) and p.day > 1]
    done = [
        replace(a, day=0, window="Evening", start=time(17, 30), indoor=True, legs=()),
        replace(b, day=1, window="Evening", start=time(17, 30), indoor=True, legs=()),
    ]
    last = replace(first, placements=done + others)
    schedule = plan_week(settings, week, last_solve=last, today=date(2027, 1, 20))
    assert [p for p in schedule.placements if p.day < 2 and p.session.sport is Sport.STRENGTH] == done
    assert_hard_rules(settings, replace(schedule, placements=[p for p in schedule.placements if p.day >= 2]))


def sprint_then_olympic() -> Settings:
    """A Sprint on February 21 from December 14 (Build 7, Peak 2, Taper 1); after three weeks of Build, the race
    becomes an Olympic on May 30."""
    sprint = Settings(
        race_type="sprint", plan_start=date(2026, 12, 14), race_date=date(2027, 2, 21), min_hours=4, max_hours=6
    )
    assert [(p, n) for p, n, *_ in phase_lengths(season(sprint))] == [
        (Phase.BUILD, 7),
        (Phase.PEAK, 2),
        (Phase.TAPER, 1),
    ]
    done = [
        FinishedWeek(start=w.start, phase=w.phase.value, hours=w.hours, recovery=w.recovery) for w in season(sprint)[:3]
    ]
    return sprint.model_copy(update={"race_type": "olympic", "race_date": date(2027, 5, 30), "finished_weeks": done})


def test_a_longer_race_after_three_build_weeks_starts_again_from_base():
    settings = sprint_then_olympic()
    weeks = season(settings)
    fresh = settings.model_copy(update={"plan_start": MONDAY, "finished_weeks": []})
    fresh_phases = [(p, n) for p, n, *_ in phase_lengths(season(fresh))]
    assert [(p, n) for p, n, *_ in phase_lengths(weeks)] == [(Phase.BUILD, 3), *fresh_phases]
    assert fresh_phases[0] == (Phase.BASE, 10) and fresh_phases[1] == (Phase.BUILD, 8)
    assert_phase_rules(settings, weeks)
    assert phase_notes(settings, weeks) == [
        "Build stopped after 3 weeks when your race changed: the weeks still to plan start again from Base, then 8 "
        "weeks of Build for the Olympic."
    ]
    # The new Build starts its own blocks: its fourth week is the recovery week.
    build = [w for w in weeks if w.phase is Phase.BUILD and w.index > 3]
    assert [w.recovery for w in build[:4]] == [False, False, False, True]


def test_a_race_moved_two_weeks_later_mid_build_keeps_build_within_the_races_longest():
    settings = Settings(race_type="olympic", plan_start=MONDAY, race_date=date(2027, 3, 28), min_hours=4, max_hours=6)
    weeks = season(settings)
    first_build = next(w.index for w in weeks if w.phase is Phase.BUILD)
    done = [
        FinishedWeek(start=w.start, phase=w.phase.value, hours=w.hours, recovery=w.recovery)
        for w in weeks[: first_build + 3]
    ]
    later = settings.model_copy(update={"race_date": date(2027, 4, 11), "finished_weeks": done})
    phases = [(p, n) for p, n, *_ in phase_lengths(season(later))]
    assert phases[-5:] == [(Phase.BUILD, 3), (Phase.BASE, 2), (Phase.BUILD, 5), (Phase.PEAK, 2), (Phase.TAPER, 1)]
    assert_phase_rules(later, season(later))
    assert phase_notes(later, season(later)) == [
        "Build pauses for 2 Base weeks after the 3 Build weeks done for your earlier race: the whole Build stays "
        "within the Olympic's longest, 8 weeks."
    ]
    # Nothing changed: the plan goes on as it was, with no note.
    same = settings.model_copy(update={"finished_weeks": done})
    assert [w.phase for w in season(same)] == [w.phase for w in weeks]
    assert phase_notes(same, season(same)) == []


def test_once_base_has_started_prep_does_not_come_back():
    settings = olympic()
    weeks = season(settings)
    done = [FinishedWeek(start=w.start, phase=w.phase.value, hours=w.hours, recovery=w.recovery) for w in weeks[:2]]
    later = settings.model_copy(update={"race_date": date(2027, 11, 7), "finished_weeks": done})
    assert Phase.PREP not in [w.phase for w in season(later)]
    assert_phase_rules(later, season(later))


def swimmer() -> Settings:
    """About 6 h a week of recent training, 45 min of it running, and a Sprint at 4–6 h."""
    return Settings(
        race_type="sprint",
        plan_start=MONDAY,
        race_date=date(2027, 3, 14),
        min_hours=4,
        max_hours=6,
        starting_volume=StartingVolume(hours=6.1, weeks=6, before=MONDAY, other_hours=0, run_hours=0.75),
    )


def test_running_ramps_from_the_athletes_own_running_at_the_top_of_the_hours_range():
    settings = swimmer()
    weeks = season(settings)
    assert weeks[0].hours >= settings.min_hours
    assert weeks[0].run_hours == 0.75
    loading = [w for w in weeks if w.run_hours is not None and not w.recovery]
    for a, b in zip(loading, loading[1:], strict=False):
        assert b.run_hours <= round(max(a.run_hours * 1.1, a.run_hours + 0.25), 2)
    assert starting_note(settings, weeks) == (
        "The plan starts from your recent training: 6.1 h a week over the last 6 weeks. Running builds from your "
        "45 min a week by up to 10% a week, reaching its share of the week in week 8."
    )
    # An own figure in Settings stands in for the measured one: no measured running to ramp from.
    own = settings.model_copy(update={"starting_hours_override": 6.0})
    assert all(w.run_hours is None for w in season(own))


def test_a_week_with_fewer_strength_sessions_than_settings_says_why():
    settings = Settings(
        min_hours=4,
        max_hours=6,
        strength_sessions=2,
        plan_start=MONDAY,
        race_date=date(2027, 3, 14),
        race_type="sprint",
        starting_volume=StartingVolume(hours=6.1, weeks=6, before=MONDAY),
    )
    weeks = season(settings)
    top = next(w for w in weeks if w.phase is Phase.BUILD and w.hours >= settings.max_hours and not w.recovery)
    assert strength_note(settings, top) == (
        "This week holds 1 strength session of the 2 in Settings: a Build week at your most hours (6 h) holds one "
        "fewer, to leave room to absorb it."
    )
    schedule = plan_week(settings, top)
    assert strength_note(settings, top) in schedule.tradeoffs
    below = replace(top, hours=settings.max_hours - 1)
    assert strength_note(settings, below) == ""
    assert strength_note(settings, weeks[-1]) == "", "race week holds none, and says nothing"


def test_the_default_season_keeps_the_phase_rules():
    settings = Settings()
    assert_phase_rules(settings, season(settings))


def test_the_season_page_shows_the_phases_as_they_run(tmp_path):
    store_path = tmp_path / "app.db"
    app = create_app(store_path, today=lambda: date(2027, 1, 5), run_jobs=False)
    with TestClient(app) as client:
        sign_in(client)
        store = client.app.state.store
        store.save_settings(sprint_then_olympic())
        store.mark_set_up()
        page = client.get("/season").text
    assert "Build stopped after 3 weeks when your race changed" in page
    assert page.count("<strong>Build</strong>") == 4  # two runs, on the desktop timeline and the phone list
