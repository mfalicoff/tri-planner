"""Running that fell behind goes on from what was done (`service.resume_running`, `Settings.run_resumes`), and its row
and Undo on the week page. Synthetic data only."""

import threading
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules, assert_resumed_running
from signin import sign_in

from tri_planner.core.settings import (
    BreakKind,
    RacePriority,
    RunLimit,
    RunResume,
    Settings,
    StartingVolume,
    TrainingBreak,
    TuneUpRace,
)
from tri_planner.planning import plans
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import keep_finished_weeks, season, sessions_for
from tri_planner.planning.planner import Change, ChangeKind, Rule, WeekEdits, adjusted_week, day_before, plan_week
from tri_planner.planning.sessions import Phase, Sport
from tri_planner.replanning import adaptation, plan_changes, service
from tri_planner.replanning.adaptation import running_row
from tri_planner.replanning.service import resume_running, undo
from tri_planner.storage.store import Store
from tri_planner.web.app import create_app

START = date(2027, 1, 4)  # a Monday, the plan's first day
MONDAYS = [START + timedelta(weeks=i) for i in range(20)]
TODAY = MONDAYS[4] + timedelta(days=1)
NEXT = MONDAYS[5]


def settings(**changes) -> Settings:
    return Settings(plan_start=START, race_date=START + timedelta(weeks=20), timezone="UTC", **changes)


def resumed(hours: float, at: date = NEXT, **changes) -> Settings:
    return settings(run_resumes=[RunResume(start=at, hours=hours, ran=hours, weeks=4)], **changes)


def minutes(s: Settings, week, sport: Sport) -> int:
    return sum(x.minutes for x in sessions_for(s, week) if x.sport is sport)


# The season


@pytest.mark.parametrize("hours", [0.33, 1.0, 2.0])
def test_running_goes_on_from_what_was_done_and_ramps_back_to_the_plan(hours):
    s = resumed(hours)
    weeks, plain = season(s), season(settings())
    assert_resumed_running(s, weeks)
    assert weeks[:5] == plain[:5]
    assert weeks[5].run_hours == hours and weeks[5].run_held > 0


def test_running_back_at_its_share_leaves_the_plan_as_it_was():
    weeks, plain = season(resumed(3.0)), season(settings())
    held = [w.index for w in weeks if w.run_held]
    assert held and held[-1] < 16
    assert [(w.hours, w.run_hours) for w in weeks[held[-1] + 1 :]] == [
        (w.hours, w.run_hours) for w in plain[held[-1] + 1 :]
    ]


def test_the_swim_and_the_bike_keep_what_the_plan_had():
    s, plain = resumed(1.0), settings()
    a, b = season(s)[5], season(plain)[5]
    for sport in (Sport.SWIM, Sport.BIKE):
        assert minutes(s, a, sport) == pytest.approx(minutes(plain, b, sport), abs=15)
    assert minutes(s, a, Sport.RUN) < minutes(plain, b, Sport.RUN)


def test_doing_more_than_the_plan_asks_changes_nothing():
    assert season(resumed(30.0)) == season(settings())


def test_finished_weeks_carry_the_ramp_on():
    s = resumed(1.0)
    whole = season(s)
    kept = keep_finished_weeks(s, s, MONDAYS[8], MONDAYS)
    assert len(kept.finished_weeks) == 8
    assert [(w.hours, w.run_hours, w.run_held) for w in season(kept)[8:]] == [
        (w.hours, w.run_hours, w.run_held) for w in whole[8:]
    ]


def test_every_week_of_a_resumed_season_keeps_the_hard_rules():
    s, previous = resumed(0.33), None
    for week in season(s)[4:12]:
        schedule = plan_week(s, week, previous_week=previous)
        assert_hard_rules(s, schedule, day_before(previous))
        previous = schedule


# The rule


@pytest.fixture
def store(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    store.save_settings(settings())
    for week in season(store.settings())[:6]:
        service.solve_week(store, week, week.start)
    return store


def train(store: Store, mondays: list[date], run: float) -> None:
    """Every week as planned but the running, at ``run`` of it, and a swim in the week after them."""
    after = datetime.combine(mondays[-1] + timedelta(weeks=1), time(5), tzinfo=UTC)
    store.save_activity(Activity("watch", "after", "swim", "swim", None, after, 1800, utc_offset_min=0))
    for monday in mondays:
        for sport, m in service.planned_by_sport(store.schedule(monday)).items():
            if sport in ("swim", "bike", "run"):
                start = datetime.combine(monday, time(5), tzinfo=UTC)
                m = m * run if sport == "run" else m
                store.save_activity(
                    Activity("watch", f"{monday}-{sport}", sport, sport, None, start, m * 60, utc_offset_min=0)
                )


def test_running_behind_holds_next_week_and_leaves_this_one(store):
    train(store, MONDAYS[:4], 0.4)
    this = store.schedule(MONDAYS[4])
    assert resume_running(store, TODAY)
    (r,) = store.settings().run_resumes
    done = sum(service.done_by_sport_by_week(store)[m]["run"] for m in MONDAYS[:4]) / 4 / 60
    assert r.start == NEXT and r.weeks == 4
    assert r.ran == r.hours == pytest.approx(done, abs=0.01)
    assert store.schedule(MONDAYS[4]) == this
    assert not resume_running(store, TODAY + timedelta(days=1))  # once


def test_on_track_nothing_changes(store):
    train(store, MONDAYS[:4], 0.95)
    before = store.settings()
    assert not resume_running(store, TODAY)
    assert store.settings() == before


def test_without_a_data_source_nothing_changes(store):
    assert not resume_running(store, TODAY)


def test_no_runs_at_all_goes_on_from_one_short_run(store):
    train(store, MONDAYS[:4], 0)
    assert resume_running(store, TODAY)
    (r,) = store.settings().run_resumes
    assert (r.ran, r.hours) == (0, 0.33)
    week = season(store.settings())[5]
    assert minutes(store.settings(), week, Sport.RUN) <= 35  # one run
    assert "No runs in four weeks" in running_row(week, r).why


def test_it_never_acts_into_the_taper(store):
    weeks = season(store.settings())
    taper = next(w for w in weeks if w.phase is Phase.TAPER)
    today = taper.start - timedelta(days=6)
    for week in weeks[taper.index - 4 : taper.index]:
        service.solve_week(store, week, week.start)
    train(store, [w.start for w in weeks[taper.index - 4 : taper.index - 1]], 0.3)
    assert not resume_running(store, today)


def test_it_never_acts_around_days_off(store):
    train(store, MONDAYS[:4], 0.4)
    off = TrainingBreak(id="b", kind=BreakKind.ILL, start=TODAY, through=NEXT + timedelta(days=6))
    store.save_settings(settings(breaks=[off]))
    assert not resume_running(store, TODAY)


def test_undo_puts_the_plans_running_back_and_it_stays_undone(store):
    train(store, MONDAYS[:4], 0.4)
    before = [(w.start, w.hours, w.run_hours) for w in season(store.settings())]
    assert resume_running(store, TODAY)
    week = season(store.settings())[5]
    row = running_row(week, store.settings().run_resumes[0])
    assert row.what.startswith("Running held at ") and row.undo == f"running-{NEXT.isoformat()}"
    undo(store, week, row.undo, TODAY)
    assert [(w.start, w.hours, w.run_hours) for w in season(store.settings())] == before
    assert not resume_running(store, TODAY)
    with pytest.raises(ValueError, match="no such change"):
        undo(store, week, row.undo, TODAY)


def test_the_sync_runs_it_and_the_week_page_says_so_with_undo(store, tmp_path):
    train(store, MONDAYS[:4], 0.4)
    service.adapt_after_sync(store, TODAY)
    assert store.settings().run_resumes
    noon = datetime.combine(TODAY, time(12), tzinfo=UTC)
    app = create_app(
        tmp_path / "t.db", run_jobs=False, today=lambda: TODAY, now=lambda: noon, geocode=lambda name: None
    )
    with TestClient(app) as c:
        sign_in(c)
        html = c.get(f"/week/{NEXT}").text
        assert "Running held at" in html and "The swim and the bike stay as planned." in html
        assert "Running held at" not in c.get(f"/week/{MONDAYS[4]}").text
        assert c.post(f"/week/{NEXT}/changes/running-{NEXT}/undo").status_code == 200
        assert "Running held at" not in c.get(f"/week/{NEXT}").text


def test_a_failed_replan_leaves_everything_as_it_was(store, monkeypatch):
    train(store, MONDAYS[:4], 0.4)
    before = store.settings(), store.schedules()

    def fail(*a, **k):
        raise RuntimeError("no solution")

    monkeypatch.setattr(service, "solve_week", fail)
    with pytest.raises(service.NotApplied):
        resume_running(store, TODAY)
    assert (store.settings(), store.schedules()) == before


def test_after_acting_only_the_weeks_since_count_toward_acting_again(store):
    train(store, MONDAYS[:4], 0.4)
    assert resume_running(store, TODAY)
    assert not resume_running(store, TODAY + timedelta(weeks=1))
    assert not resume_running(store, TODAY + timedelta(weeks=2))
    assert len(store.settings().run_resumes) == 1


def test_a_plan_without_one_never_takes_the_primary_plans():
    athlete = resumed(1.0)
    other = plans.Plan(id="plan-2", kind=plans.PlanKind.TRIATHLON, own=plans.own_of(settings()))
    assert "run_resumes" not in other.own
    assert plans.settings_of(other, athlete).run_resumes == []
    mine = plans.Plan(id="plan-1", kind=plans.PlanKind.TRIATHLON, own=plans.own_of(athlete))
    assert plans.settings_of(mine, settings()).run_resumes == athlete.run_resumes


def test_the_easier_weeks_keep_the_share_the_loading_weeks_kept():
    for hours, at in ((1.0, MONDAYS[11]), (0.33, MONDAYS[16])):
        sunday = {"race_date": START + timedelta(weeks=20, days=6)}  # so race week has days to train on
        s, plain = (x.model_copy(update=sunday) for x in (resumed(hours, at), settings()))
        weeks = season(s)
        assert_resumed_running(s, weeks)
        last = [w for w in weeks if w.phase is Phase.PEAK][-1]
        for w in weeks[last.index + 1 :]:
            assert w.run_held and w.run_hours < max(last.run_hours, 0.68 if w.race_week else 0)
        assert minutes(s, weeks[-1], Sport.RUN) < minutes(plain, season(plain)[-1], Sport.RUN)


def test_held_weeks_hold_no_more_strength():
    s, plain = resumed(1.0), settings()
    for a, b in zip(season(s), season(plain), strict=True):
        assert minutes(s, a, Sport.STRENGTH) == minutes(plain, b, Sport.STRENGTH)


def test_a_hold_outlives_a_new_race_date_that_measures_running_again():
    s = resumed(1.0)
    kept = keep_finished_weeks(s, s, MONDAYS[8], MONDAYS)
    small = StartingVolume(hours=8, weeks=6, before=MONDAYS[8], run_hours=2.5)
    moved = kept.model_copy(update={"starting_volume": small, "race_date": kept.race_date + timedelta(weeks=2)})
    assert season(moved)[8].run_held and season(moved)[8].run_hours <= season(s)[8].run_hours + 0.01


def test_a_long_break_takes_the_running_down_too():
    off = TrainingBreak(
        id="b", kind=BreakKind.ILL, start=MONDAYS[8], end=MONDAYS[10] + timedelta(days=4), through=MONDAYS[10]
    )
    plain, broken = season(resumed(1.0)), season(resumed(1.0, breaks=[off]))
    first = next(w for w in broken[11:] if not w.paused and not w.recovery)
    before = plain[8].run_hours  # the week it started in was planned as usual
    assert first.run_hours < max(before * 1.1, before + 0.25)
    assert first.run_hours < plain[first.index].run_hours


def test_not_while_running_is_limited(store):
    train(store, MONDAYS[:4], 0.4)
    limit = RunLimit(longest_minutes=30, since=START)
    store.save_settings(settings(run_limit=limit))
    assert not resume_running(store, TODAY)
    assert season(resumed(1.0, run_limit=limit)) == season(settings(run_limit=limit))


@pytest.mark.parametrize("cap", [12.5, 11.0, 7.5])
@pytest.mark.parametrize("raced", [False, True])
def test_an_hours_cap_takes_the_same_share_off_the_held_week(cap, raced):
    """Never more off the swim and the bike than without the hold; either undone leaves the other as it was."""
    changes = (
        {"tune_ups": [TuneUpRace(name="B", day=MONDAYS[12] + timedelta(days=5), priority=RacePriority.B)]}
        if raced
        else {}
    )
    s, plain = resumed(1.0, MONDAYS[10], **changes), settings(**changes)
    held, usual = season(s)[12], season(plain)[12]
    edits = WeekEdits(changes=[Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="", hours=cap)])
    assert held.run_held and held.whole_hours == pytest.approx(usual.hours, abs=0.5)
    capped, alone = adjusted_week(held, edits), adjusted_week(usual, edits)
    assert capped.hours / held.hours == pytest.approx(alone.hours / usual.hours, abs=0.04)
    for sport in (Sport.SWIM, Sport.BIKE):
        assert minutes(s, capped, sport) >= minutes(plain, alone, sport) - 20


def test_the_hours_rules_with_a_hold(store):
    train(store, MONDAYS[:4], 0.4)
    assert resume_running(store, TODAY)
    this, after = (service.week_at(store, m) for m in MONDAYS[4:6])
    assert after.run_held and after.hours < this.hours
    signals = adaptation.Signals(TODAY, {}, form=-90.0, ramp=99.0)
    t = store.settings().adaptation
    assert adaptation.fast_ramp(this, after, WeekEdits(), signals, t) == []  # it has fewer hours already
    (cut,) = adaptation.deep_fatigue(after, WeekEdits(), signals, t)
    now = adjusted_week(after, WeekEdits(changes=[cut.change]))
    assert now.hours == pytest.approx(after.hours * (1 - t.fatigue_cut_percent / 100), abs=0.1)
    # With the hold undone the same cap takes the same share off the plan's own week.
    whole = season(settings())[5]
    share = adjusted_week(whole, WeekEdits(changes=[cut.change])).hours / whole.hours
    assert share == pytest.approx(1 - t.fatigue_cut_percent / 100, abs=0.01)
    # After a recovery week it holds at that week's own hours.
    weeks = season(resumed(1.0))
    recovery, loading = weeks[7], weeks[8]
    (hold,) = adaptation.fast_ramp(recovery, loading, WeekEdits(), signals, t)
    now = adjusted_week(loading, WeekEdits(changes=[hold.change]))
    assert now.hours == pytest.approx(recovery.hours, abs=0.1)


def test_race_week_holds_no_less_than_the_runs_it_always_has():
    for day in (2, 6):
        race_day = {"race_date": START + timedelta(weeks=20, days=day)}
        s, plain = (x.model_copy(update=race_day) for x in (resumed(0.33, MONDAYS[16]), settings()))
        week, usual = season(s)[-1], season(plain)[-1]
        assert week.run_hours is None or week.run_hours * 60 >= 40 - 1
        assert minutes(s, week, Sport.BIKE) >= minutes(plain, usual, Sport.BIKE) - 10


def test_a_limit_on_running_set_and_lifted_leaves_the_hold_where_it_was():
    s = resumed(0.5)
    limited = s.model_copy(update={"run_limit": RunLimit(longest_minutes=30, since=MONDAYS[8])})
    kept = keep_finished_weeks(s, s, MONDAYS[8], MONDAYS)
    during = kept.model_copy(update={"run_limit": limited.run_limit})
    after = keep_finished_weeks(during, during, MONDAYS[9], MONDAYS).model_copy(update={"run_limit": None})
    assert season(after)[9].run_held and season(after)[9].run_hours <= season(s)[9].run_hours


def test_a_lower_week_is_compared_with_the_hours_the_week_before_had():
    weeks = season(resumed(1.0, MONDAYS[11]))
    for before, w in zip(weeks, weeks[1:], strict=False):
        assert w.lower_from is None or w.hours < w.lower_from == pytest.approx(before.hours, abs=0.02)


def test_a_settings_save_during_a_sync_is_not_lost(store, monkeypatch):
    train(store, MONDAYS[:4], 0.4)
    saver, real = [], service.season

    def save():
        with service._solving:
            now = store.settings()
            service.save_and_replan(store, now, now.model_copy(update={"race_name": "Renamed"}), TODAY)

    def saving(*args, **kwargs):
        if not saver:  # another thread saves while the rule is at work
            saver.append(threading.Thread(target=save))
            saver[0].start()
            saver[0].join(0.3)
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "season", saving)
    assert resume_running(store, TODAY)
    saver[0].join()
    assert store.settings().race_name == "Renamed" and store.settings().run_resumes


def test_after_an_undo_weeks_later_only_whole_weeks_since_count(store):
    train(store, MONDAYS[:4], 0.4)
    assert resume_running(store, TODAY)
    for week in season(store.settings())[6:9]:
        service.solve_week(store, week, week.start)
    past = [(w.hours, w.run_held) for w in season(store.settings())[:7]]
    service.undo_run_resume(store, MONDAYS[7] + timedelta(days=2), NEXT)
    weeks = season(store.settings())
    assert [(w.hours, w.run_held) for w in weeks[:7]] == past and not any(w.run_held for w in weeks[7:])
    train(store, MONDAYS[5:8], 0.3)
    assert not resume_running(store, MONDAYS[8] + timedelta(days=1))


def test_weeks_from_before_the_plan_started_over_do_not_count(store):
    train(store, MONDAYS[:4], 0.4)
    assert resume_running(store, TODAY)
    service.undo_run_resume(store, TODAY, NEXT)
    plan_changes.pause_plan(store, store.plans()[0].id, TODAY)
    back = TODAY + timedelta(days=2)
    plan_changes.resume_plan(store, store.plans()[0].id, back)
    assert store.settings().plan_start > MONDAYS[3] and not store.settings().run_resumes
    assert not resume_running(store, back)


def test_a_failure_after_a_log_leaves_the_other_rules_to_run(store, monkeypatch):
    ran = []
    monkeypatch.setattr(service, "resume_running", lambda *a: 1 / 0)
    monkeypatch.setattr(service, "adapt", lambda *a: ran.append(a))
    service.adapt_after_log(store, TODAY)
    assert ran


def test_no_break_beside_a_b_race_stops_the_season():
    """With and without a hold, for every day a break can start on and a B race near it, a cap on the week too."""
    capped = WeekEdits(changes=[Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="", hours=8)])
    for start in range(28, 42):
        for length in (3, 13):
            for race in range(35, 56, 2):
                first = START + timedelta(days=start)
                off = TrainingBreak(
                    id="b",
                    kind=BreakKind.ILL,
                    start=first,
                    end=first + timedelta(days=length),
                    through=first + timedelta(days=length),
                )
                b_race = TuneUpRace(name="B", day=START + timedelta(days=race), priority=RacePriority.B)
                for s in (settings, lambda **x: resumed(1.0, **x)):
                    for w in season(s(breaks=[off], tune_ups=[b_race]))[4:9]:
                        now = adjusted_week(w, capped)
                        assert 0 <= now.hours <= w.hours


def test_ill_when_next_week_has_a_hold_and_a_cap(store):
    train(store, MONDAYS[:4], 0.4)
    assert resume_running(store, TODAY)
    edits = store.edits(NEXT)
    edits.changes = [Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="", hours=8)]
    store.save_edits(NEXT, edits)
    service.start_break(store, BreakKind.ILL, TODAY, ["swim", "bike", "run", "strength"], TODAY)
    off = service.week_at(store, NEXT)
    assert store.settings().breaks and off.paused
    signals = adaptation.Signals(TODAY, {}, form=-90.0, ramp=99.0)
    t = store.settings().adaptation
    assert adaptation.deep_fatigue(off, WeekEdits(), signals, t) == []
    assert adaptation.fast_ramp(season(settings())[4], off, WeekEdits(), signals, t) == []


def test_a_cap_still_cuts_a_held_week_the_athlete_falls_ill_in():
    end = MONDAYS[8] + timedelta(days=4)
    off = TrainingBreak(id="b", kind=BreakKind.ILL, start=end - timedelta(days=1), end=end, through=end)
    edits = WeekEdits(changes=[Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="", hours=9)])
    for s in (settings(breaks=[off]), resumed(1.0, breaks=[off])):
        week = season(s)[8]
        whole = week.sized + week.run_held
        assert week.paused and adjusted_week(week, edits).sized == pytest.approx(week.sized * 9 / whole)


@pytest.mark.parametrize("saved", [13, 16, 18])
def test_a_hold_that_ended_never_comes_back_with_a_later_save(saved):
    s = resumed(1.58)
    kept = keep_finished_weeks(s, s, MONDAYS[8], MONDAYS)
    small = StartingVolume(hours=8, weeks=6, before=MONDAYS[8], run_hours=1.0)
    moved = kept.model_copy(update={"starting_volume": small, "race_date": kept.race_date + timedelta(weeks=4)})
    before = season(moved)
    assert not any(w.run_held for w in before[8:])
    later = keep_finished_weeks(moved, moved, MONDAYS[saved], MONDAYS)
    again = season(later)
    assert not any(w.run_held for w in again[8:])
    assert again[saved:] == season(later.model_copy(update={"run_resumes": []}))[saved:]


def test_a_cap_that_only_rounds_the_hours_says_nothing():
    week = replace(season(resumed(1.0))[8], hours=9.54, run_held=1.584)
    edits = WeekEdits(changes=[Change(rule=Rule.FUELLING, kind=ChangeKind.HOURS, reason="", hours=11.1, carbs=True)])
    assert adjusted_week(week, edits).hours == week.hours
    assert [r.what for r in adaptation.hours_rows(week, edits) if "held at" in r.what] == []
