"""The edges of a season (synthetic data only): a plan that starts mid-week, a starting figure set once weeks are
finished, a test postponed for low readiness, and the season after a race."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules, assert_phase_rules, assert_retry_rules, assert_season_start
from signin import sign_in
from test_app import _settings_form

from tri_planner.core.settings import FinishedWeek, PostRace, Settings
from tri_planner.planning import conditions, plan
from tri_planner.planning.plan import MIN_TEST_DAYS, keep_finished_weeks, own_starting_hours, phase_lengths, season
from tri_planner.planning.planner import ChangeKind, WeekEdits, plan_week, week_sessions
from tri_planner.planning.sessions import Phase
from tri_planner.replanning import adaptation
from tri_planner.replanning.adaptation import Signals, carried_tests, evaluate, postponed_later
from tri_planner.replanning.service import ensure_solved, next_season, season_with
from tri_planner.storage.store import Store
from tri_planner.training.matching import match_week
from tri_planner.training.readiness import Level
from tri_planner.web.app import create_app
from tri_planner.web.starting_view import starting_hint, starting_note

SYDNEY = "Australia/Sydney"


def olympic(start: date) -> Settings:
    return Settings(
        race_type="olympic",
        race_name="Synthetic Olympic",
        plan_start=start,
        race_date=date(2027, 4, 18),
        min_hours=6,
        max_hours=9,
        timezone=SYDNEY,
    )


# A plan that starts mid-week


def test_a_tuesday_start_sizes_week_1_to_its_days():
    monday = olympic(date(2026, 12, 7))
    tuesday = olympic(date(2026, 12, 8))
    full, short = season(monday)[0], season(tuesday)[0]
    assert short.start == full.start == date(2026, 12, 7)
    assert (short.days, short.first_day, short.first_date) == (6, 1, date(2026, 12, 8))
    assert short.hours == round(full.hours * 6 / 7 * 2) / 2
    # The ramp counts week 1 as a whole week: the weeks after it are the same.
    assert [w.hours for w in season(tuesday)[1:]] == [w.hours for w in season(monday)[1:]]
    # Season's phase dates start on the plan's start.
    assert phase_lengths(season(tuesday))[0][2] == date(2026, 12, 8)


def test_nothing_is_planned_before_the_start_or_earlier_today_than_now():
    settings = olympic(date(2026, 12, 8))
    week = season(settings)[0]
    now = datetime(2026, 12, 8, 21, 30, tzinfo=ZoneInfo(SYDNEY))
    schedule = plan_week(settings, week, today=date(2026, 12, 8), now=now)
    assert schedule.placements
    assert all(p.day >= 1 for p in schedule.placements), "Monday is before the plan starts"
    assert_season_start(week, schedule)
    assert_phase_rules(settings, season(settings))
    assert all(p.day > 1 or p.start.hour * 60 + p.start.minute >= 21 * 60 + 30 for p in schedule.placements)
    assert_hard_rules(settings, schedule)
    # Solved ahead of the start, the week still leaves Monday empty.
    early = plan_week(settings, week, today=date(2026, 12, 1))
    assert early.placements and all(p.day >= 1 for p in early.placements)


def test_a_late_start_moves_the_first_tests_to_the_next_week():
    for start, days in ((date(2026, 12, 10), 4), (date(2026, 12, 13), 1)):
        settings = olympic(start)
        weeks = season(settings)
        assert weeks[0].days == days < MIN_TEST_DAYS
        assert not weeks[0].test
        first_test = min(plan.tested_weeks(weeks))
        assert first_test >= 1
        assert weeks[0].hours >= 1.0
        schedule = plan_week(settings, weeks[0], today=start)
        assert_season_start(weeks[0], schedule)
        assert_phase_rules(settings, weeks)
        assert_hard_rules(settings, schedule)


def test_a_short_first_week_finished_keeps_the_ramp_whole():
    settings = olympic(date(2026, 12, 8))
    weeks = season(settings)
    later = keep_finished_weeks(settings, settings, date(2026, 12, 15), {weeks[0].start})
    assert later.finished_weeks[0].days == 6
    assert [w.hours for w in season(later)] == [w.hours for w in weeks]


# A starting figure set once weeks are finished


def finished_mid_season() -> Settings:
    settings = Settings(
        race_type="olympic",
        plan_start=date(2027, 1, 4),
        race_date=date(2027, 5, 16),
        min_hours=20,
        max_hours=24,
    )
    starts = [date(2027, 1, 4) + timedelta(weeks=i) for i in range(17)]
    return settings.model_copy(
        update={"finished_weeks": [FinishedWeek(start=m, phase="Base", hours=4.0) for m in starts]}
    )


def test_a_starting_figure_set_mid_season_changes_nothing_and_says_so(tmp_path):
    without = finished_mid_season()
    with_figure = without.model_copy(update={"starting_hours_override": 20})
    assert own_starting_hours(with_figure) is None
    assert season(with_figure) == season(without)
    note = starting_note(with_figure, season(with_figure))
    assert note is not None
    assert "you set in Settings" not in note.split(":")[0]
    assert "only counts before the plan's first week is over" in note
    assert "too few weeks before the taper to reach 20 h" in note
    hint = starting_hint(Store(tmp_path / "db"), with_figure, date(2027, 5, 3))
    assert "only counts before the plan's first week is over" in hint
    # Before any week is finished, the figure is where the plan starts.
    fresh = with_figure.model_copy(update={"finished_weeks": []})
    assert own_starting_hours(fresh) == 20
    assert "The plan starts from the 20 h a week you set in Settings" in (starting_note(fresh, season(fresh)) or "")


# A test postponed for low readiness


def a_test_week(settings: Settings):
    return next(w for w in season(settings) if w.test and w.index > 2)


def solved_test_week(settings: Settings):
    week = a_test_week(settings)
    return week, plan_week(settings, week)


def test_a_test_on_a_red_day_is_postponed_to_a_later_day_not_made_easy():
    settings = Settings()
    week, first = solved_test_week(settings)
    tests = sorted((p for p in first.placements if p.session.test), key=lambda p: p.day)
    test = next(p for p in tests if p.day < 4)
    today = week.start + timedelta(days=test.day)
    actuals = match_week(first, [], UTC, today, None)
    signals = Signals(today, {today: Level.RED})
    actions = evaluate(settings, week, first, actuals, WeekEdits(), None, None, signals)
    changes = [a.change for a in actions if a.change.session == test.session.id]
    assert [c.kind for c in changes] == [ChangeKind.POSTPONE]
    assert not [a for a in actions if a.change.kind is ChangeKind.EASIER and a.change.session == test.session.id]

    edits = WeekEdits(changes=[a.change for a in actions])
    # As the service passes them (`service.recover_days`): the red day and the day after it.
    recover = {test.day, test.day + 1}
    second = plan_week(
        settings,
        week,
        edits,
        last_solve=first,
        today=today,
        actuals=actuals,
        recover_days=recover,
        no_hard_days=recover,
    )
    assert_hard_rules(settings, second)
    assert_retry_rules(second, {test.session.id}, recover, test.day)
    moved = next(p for p in second.placements if p.session.id == test.session.id)
    assert moved.session.test and moved.session.hard
    assert moved.day > test.day + 1, "not on the red day, nor the day after it"
    row = next(r for r in adaptation.rows(week, second, edits, conditions.reason_icon) if "postponed" in r.what)
    assert row.what.startswith(f"{today:%A}: ") and f"postponed to {weekday(week, moved.day)}" in row.what
    assert row.why == "Readiness is red." and row.undo == f"readiness-{test.session.id}-{test.day}"


def weekday(week, day: int) -> str:
    return f"{week.start + timedelta(days=day):%A}"


def test_a_test_no_later_day_fits_goes_into_next_week():
    settings = Settings()
    weeks = season(settings)
    week, first = solved_test_week(settings)
    following = weeks[week.index + 1]
    assert following.phase in (Phase.BASE, Phase.BUILD) and not following.test
    last = max((p for p in first.placements if p.session.test), key=lambda p: p.day)
    today = week.start + timedelta(days=6)
    # The last test was on Sunday, red: nothing later in the week.
    first.placements = [p if p is not last else replace(p, day=6) for p in first.placements]
    edits = WeekEdits()
    signals = Signals(today, {today: Level.RED})
    actuals = match_week(first, [], UTC, today, None)
    edits.changes += [a.change for a in evaluate(settings, week, first, actuals, edits, None, None, signals)]
    second = plan_week(settings, week, edits, last_solve=first, today=today, actuals=actuals)
    assert last.session.id in {s.id for s in second.dropped}
    next_edits = WeekEdits()
    carried = carried_tests(week, second, edits, following, next_edits)
    assert [a.week_start for a in carried] == [following.start]
    next_edits.changes += [a.change for a in carried]
    assert carried_tests(week, second, edits, following, next_edits) == [], "once"
    sessions = week_sessions(settings, following, next_edits)
    sport = last.session.sport
    assert [s for s in sessions if s.test and s.sport is sport]
    assert not [s for s in week_sessions(settings, following, None) if s.test]
    solved = plan_week(settings, following, next_edits)
    assert_hard_rules(settings, solved)
    later = postponed_later(week, second, edits, weeks, next_edits)
    assert later == {last.session.id: "to next week"}
    row = next(
        r for r in adaptation.rows(week, second, edits, conditions.reason_icon, later=later) if "postponed" in r.what
    )
    assert row.what.endswith("postponed to next week") and row.undo is None
    next_rows = adaptation.rows(following, solved, next_edits, conditions.reason_icon)
    assert any("postponed from last week" in r.what for r in next_rows)
    # Undo gives the week its own hard session back.
    next_edits.changes[-1].undone = True
    assert not [s for s in week_sessions(settings, following, next_edits) if s.test]


def test_a_test_is_not_carried_into_a_week_that_keeps_fresh_for_the_race():
    settings = Settings()
    weeks = season(settings)
    week, first = solved_test_week(settings)
    for following in (weeks[-1], next(w for w in weeks if w.phase is Phase.TAPER)):
        edits = WeekEdits()
        assert carried_tests(week, first, edits, following, WeekEdits()) == []


# The season after a race


def finished_70_3() -> Settings:
    return Settings(
        race_name="Synthetic 70.3",
        race_date=date(2027, 6, 13),
        plan_start=date(2026, 12, 14),
        timezone="America/Toronto",
    )


def test_a_race_after_the_one_that_is_over_starts_a_new_season(tmp_path):
    store = Store(tmp_path / "db")
    old = finished_70_3()
    store.save_settings(old)
    today = date(2027, 6, 14)
    ensure_solved(store, date(2027, 6, 7), through=date(2027, 6, 7))
    new = old.model_copy(
        update={"race_type": "olympic", "race_name": "Synthetic Olympic", "race_date": date(2027, 10, 17)}
    )
    settings, finished = next_season(store, old, new, today)
    assert finished is not None and finished.race_date == old.race_date
    assert {f.start for f in finished.finished_weeks} == set(store.schedules())
    assert settings.plan_start == today and settings.finished_weeks == []
    assert settings.post_race == PostRace(race_name="Synthetic 70.3", race_date=old.race_date, weeks=2)
    weeks = season(settings)
    assert [w.after_race for w in weeks[:3]] == [True, True, False]
    assert all(w.recovery and not w.test and w.phase is Phase.PREP for w in weeks[:2])
    assert weeks[0].hours < weeks[1].hours <= settings.min_hours
    assert weeks[2].test, "tests after the recovery weeks"
    assert [w.phase for w in weeks].count(Phase.TAPER) == 1
    assert_phase_rules(settings, weeks)
    # A race moved within a season that isn't over starts nothing.
    assert next_season(store, old, new, date(2027, 6, 13)) == (new, None)


def test_an_olympic_leaves_one_recovery_week():
    old = Settings(race_type="olympic", race_date=date(2027, 6, 13), plan_start=date(2027, 1, 4))
    new = old.model_copy(update={"race_date": date(2027, 9, 19)})
    settings, _ = next_season(Store(":memory:"), old, new, date(2027, 6, 16))
    weeks = season(settings)
    assert settings.plan_start == date(2027, 6, 16) and weeks[0].days == 5
    assert [w.after_race for w in weeks[:2]] == [True, False]


def test_long_after_the_race_the_season_starts_without_recovery_weeks():
    old = finished_70_3()
    new = old.model_copy(update={"race_date": date(2028, 5, 14)})
    settings, finished = next_season(Store(":memory:"), old, new, date(2027, 9, 6))
    assert finished is not None
    assert not any(w.after_race for w in season(settings))


@pytest.fixture
def client(tmp_path):
    state = {"today": date(2027, 6, 14)}
    app = create_app(tmp_path / "t.db", today=lambda: state["today"], run_jobs=False)
    with TestClient(app) as c:
        sign_in(c)
        c.state = state
        yield c


def test_entering_the_next_race_keeps_the_finished_season_readable(client):
    store = client.app.state.store
    old = finished_70_3()
    store.save_settings(old)
    ensure_solved(store, date(2027, 6, 7), through=date(2027, 6, 7))
    form = _settings_form(client) | {
        "race_name": "Synthetic Olympic",
        "race_type": "olympic",
        "race_date": "2027-10-17",
        "plan_start": old.plan_start.isoformat(),
        "min_hours": "6",
        "max_hours": "9",
    }
    r = client.post("/settings", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/settings?saved=true&season=new"
    page = client.get(r.headers["location"]).text
    assert "Saved. A new season starts Monday, June 14: 2 recovery weeks after Synthetic 70.3" in page
    assert "Nothing you changed moves a session" not in page
    settings = store.settings()
    assert settings.plan_start == date(2027, 6, 14) and store.schedule(date(2027, 6, 14)) is not None
    assert [p.race_date for p in store.past_seasons()] == [old.race_date]
    # The finished season's weeks still open, and link across into the new season.
    race_week = client.get("/week/2027-06-07", follow_redirects=False)
    assert race_week.status_code == 200
    assert 'href="/week/2027-06-14"' in race_week.text
    assert client.get("/week/2027-01-04", follow_redirects=False).status_code == 200
    assert 'href="/week/2027-06-07"' in client.get("/week/2027-06-14").text
    assert season_with(store, date(2027, 1, 4))[0].race_date == old.race_date
    # Season links to it, and shows it.
    current = client.get("/season").text
    assert 'href="/season?race=2027-06-13"' in current and "Synthetic Olympic" in current
    past = client.get("/season?race=2027-06-13").text
    assert "Synthetic 70.3" in past and 'href="/season">This season: Synthetic Olympic' in past
    assert client.get("/season?race=2026-01-01", follow_redirects=False).status_code == 303
