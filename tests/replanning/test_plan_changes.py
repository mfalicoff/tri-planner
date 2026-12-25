"""The stored plans kept solved (`replanning/plan_changes.py`, `service.change_plans`): a running plan alone, a
second plan beside it, an edit, a sync and a missed session with two plans, pausing, resuming and ending mid-week,
which plan comes first, and a change that fails. Only triathlon and running plans can be made, so the second plan
is synthetic: a sprint triathlon's settings under a cycling plan's name. Every hard rule keeps passing. Synthetic
data only."""

import json
import logging
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from rules import assert_hard_rules, assert_plan_rules
from two_plans import ATHLETE, MONDAY, RIDE_ENDS, RUN_ENDS, START, TODAY, build, half, ride

from tri_planner.core.settings import RunPlan, Settings, TrainingCurve
from tri_planner.planning import planner_details, plans, running, solver
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.plan import is_past, keep_finished_weeks, season
from tri_planner.planning.planner import BlockedTime
from tri_planner.planning.plans import PlanKind, Refused, Status
from tri_planner.planning.sessions import PLAN_SEP, Sport, monday_of
from tri_planner.replanning import calendar_sync, plan_changes, service
from tri_planner.replanning import draft as drafts
from tri_planner.storage.store import Store, _schedule_to_json
from tri_planner.training.load import recent_load
from tri_planner.training.matching import actuals_for


@pytest.fixture(autouse=True)
def _cycling_too(monkeypatch, one_worker):
    one_worker(0)
    monkeypatch.setattr(plans, "BUILT", (*plans.BUILT, PlanKind.CYCLING))


@pytest.fixture(scope="module")
def _built(tmp_path_factory, worker_id):
    return build(tmp_path_factory, worker_id)


@pytest.fixture
def alone(_built, tmp_path) -> Store:
    shutil.copy(_built / "alone.db", tmp_path / "alone.db")
    return Store(tmp_path / "alone.db")


@pytest.fixture
def two(_built, tmp_path) -> Store:
    shutil.copy(_built / "two.db", tmp_path / "two.db")
    return Store(tmp_path / "two.db")


def ids(schedule) -> set[str]:
    return {p.session.id for p in schedule.placements} | {s.id for s in schedule.dropped}


def of_plan(schedule, plan: str) -> set[str]:
    return {i for i in ids(schedule) if (i.split(PLAN_SEP)[0] if PLAN_SEP in i else "") == plan}


def check_rules(store: Store, today: date = TODAY) -> None:
    """Every stored week that isn't over, solved again as the store would: the hard rules hold, and with several
    plans the rules between them."""
    for monday, stored in store.schedules().items():
        week = service.week_at(store, monday)
        if week is None or is_past(week, today):
            continue
        parts, _ = service.week_plans(store, week, stored.plan)
        schedule = service.plan(store, week, today)
        assert schedule.plan == stored.plan == parts[0].plan_id
        assert_hard_rules(parts[0].settings, schedule)
        others = {p.plan_id for p in parts[1:]}
        assert {s.split(PLAN_SEP)[0] for s in ids(schedule) if PLAN_SEP in s} <= others
        if others and any(p.until is None for p in parts[1:]) and parts[0].until is None:
            assert_plan_rules(parts[0].settings, schedule, others)


# --- A running plan alone ------------------------------------------------------------------------------------------


def test_a_running_plan_can_be_the_only_plan(alone):
    (plan,) = alone.plans()
    assert (plan.id, plan.kind, plan.primary, plan.active) == ("plan-1", PlanKind.RUNNING, True, True)
    assert plan.label == "Invented Half" and plan.end == RUN_ENDS
    # Its settings are the instance's settings, and its weeks are stored as any one plan's.
    assert alone.settings().run_plan is not None and plans.settings_of(plan, alone.settings()) == alone.settings()
    assert [w.start for w in service.all_weeks(alone)] == [w.start for w in season(alone.settings())]
    for schedule in alone.schedules().values():
        text = json.loads(_schedule_to_json(schedule))
        assert "plan" not in text and "plans_raced" not in text
        assert all(PLAN_SEP not in i for i in ids(schedule))
    check_rules(alone)


def test_a_second_plan_of_its_sport_is_refused_and_nothing_changes(alone):
    before = (alone.plans(), alone.settings(), alone.schedules())
    with pytest.raises(Refused, match="Invented Half already plans your running"):
        plan_changes.start_plan(alone, half(alone.settings(), MONDAY, MONDAY + timedelta(weeks=12, days=-1)), TODAY)
    with pytest.raises(Refused, match="a triathlon plan covers swimming, cycling and running"):
        plan_changes.start_plan(alone, ride(alone.settings()), TODAY)  # as the triathlon its settings describe
    assert (alone.plans(), alone.settings(), alone.schedules()) == before


# --- A second plan -------------------------------------------------------------------------------------------------


def test_a_second_plan_starts_beside_the_first(alone, two):
    first, second = two.plans()
    assert (first.id, first.primary, second.id, second.kind, second.primary) == (
        "plan-1",
        True,
        "plan-2",
        PlanKind.CYCLING,
        False,
    )
    # The settings stay the primary plan's, and the athlete's part is one.
    assert two.settings() == alone.settings()
    sized = plans.all_settings(two.plans(), two.settings())
    assert sized["plan-1"] == alone.settings()
    most = max(w.hours for w in season(alone.settings()))
    assert sized["plan-2"].hours_left == pytest.approx(ATHLETE.max_hours - most, abs=0.01)
    assert max(w.hours for w in season(sized["plan-2"])) <= ATHLETE.max_hours - most + 0.01
    # The weeks that are over are as they were, row for row.
    was, now = alone.schedules(), two.schedules()
    for monday in was:
        if monday < MONDAY:
            assert _schedule_to_json(now[monday]) == _schedule_to_json(was[monday])
    # Every week either plan has is solved: the running plan's own while it runs, with the second plan's sessions
    # under its id; then the second plan's own.
    assert sorted(now) == [w.start for w in service.all_weeks(two)]
    assert max(now) == date(2027, 4, 26)
    for monday, schedule in now.items():
        if monday < MONDAY:
            assert schedule.plan == "plan-1" and not of_plan(schedule, "plan-2")
        elif monday <= date(2027, 4, 5):
            assert schedule.plan == "plan-1" and of_plan(schedule, "") and of_plan(schedule, "plan-2"), monday
        else:
            assert schedule.plan == "plan-2" and of_plan(schedule, "") == ids(schedule), monday
            assert json.loads(_schedule_to_json(schedule))["plan"] == "plan-2"
    # This week keeps what the running plan had before today, where it was.
    before = {p.session.id: (p.day, p.start) for p in was[MONDAY].placements if p.day < TODAY.weekday()}
    after = {p.session.id: (p.day, p.start) for p in now[MONDAY].placements}
    assert before and before.items() <= after.items()
    assert all(p.day >= TODAY.weekday() for p in now[MONDAY].placements if p.session.plan == "plan-2")
    check_rules(two)


def test_an_edit_a_sync_and_a_missed_session_keep_both_plans_solved(two):
    week = service.week_at(two, MONDAY)
    following = service.week_at(two, MONDAY + timedelta(days=7))
    # An edit: Saturday morning blocked next week.
    edits = two.edits(following.start)
    edits.blocked.append(BlockedTime(weekday=5, start=time(5), end=time(12), label="Away"))
    two.save_edits(following.start, edits)
    edited = service.after_week_edit(two, following, TODAY)
    assert of_plan(edited, "") and of_plan(edited, "plan-2")
    assert not [p for p in edited.placements if p.day == 5 and p.minutes and p.start < time(12)]
    # A sync: one day's sessions of the second plan done as planned, the first plan's runs since Wednesday missed.
    stored = two.schedule(MONDAY)
    theirs = [p for p in stored.placements if p.session.plan == "plan-2" and p.session.sport in (Sport.BIKE, Sport.RUN)]
    day = min(p.day for p in theirs)
    did = [p for p in theirs if p.day == day]
    assert TODAY.weekday() <= day < 5
    for n, p in enumerate(did):
        when = datetime.combine(MONDAY + timedelta(days=day), p.start, UTC)
        sport = p.session.sport.value
        two.save_activity(Activity("garmin", f"70{n}", sport, sport, p.session.name, when, p.minutes * 60.0))
    saturday = MONDAY + timedelta(days=day + 1)
    service.adapt_after_sync(two, saturday)
    service.solve_week(two, week, saturday)
    after = two.schedule(MONDAY)
    done = service.actuals_for(two, after, saturday)
    for p in did:
        assert done.sessions[p.session.id].status.value == "done", p.session.id
        again = next(q for q in after.placements if q.session.id == p.session.id)
        assert (again.day, again.start) == (p.day, p.start)
    # Nothing was lost: every session of both plans is still in the week, placed or left out.
    assert ids(after) >= ids(stored)
    check_rules(two, saturday)


def test_a_draft_moves_a_session_of_the_second_plan(two):
    week = service.week_at(two, MONDAY)
    stored = two.schedule(MONDAY)
    moved = None
    for p in stored.placements:
        if p.session.plan != "plan-2" or p.day <= TODAY.weekday():
            continue
        key = drafts.session_key(p)
        _, found = drafts.target_list(two, week, TODAY, key)
        target = next((t for t in found if t.ok and t.day != p.day and t.day > TODAY.weekday() and t.slots), None)
        if target is not None:
            drafts.move(two, week, TODAY, key, target.day, target.window.name, target.slots[0].position)
            moved = (p.session.id, target.day)
            break
    assert moved is not None and key == f"s:{moved[0]}"
    draft, shown, _ = two.draft(MONDAY)
    assert key in [m.key for m in draft.moves]  # a move onto a day with a session of its kind swaps the two
    assert next(q.day for q in shown.placements if q.session.id == moved[0]) == moved[1]
    # The stored week changes only on Apply, and then holds the session where the athlete put it.
    assert two.schedule(MONDAY) == stored
    applied = drafts.apply(two, week, TODAY)
    assert next(q.day for q in applied.placements if q.session.id == moved[0]) == moved[1]
    assert ids(applied) >= ids(stored) and applied.plan == "plan-1"
    check_rules(two)


def test_a_sync_measures_recent_training_again_for_a_plan_in_its_first_week(two, monkeypatch):
    solved = []
    monkeypatch.setattr(service, "solve_week", lambda store, week, *a, **k: solved.append(week.start))
    assert plans.find(two.plans(), "plan-2").own["starting_volume"] is None
    # Six weeks of rides arrive: the second plan, in its first week, starts from them.
    for n in range(1, 8):
        when = datetime.combine(MONDAY - timedelta(weeks=n, days=-2), time(7), UTC)
        two.save_activity(Activity("garmin", f"h{n}", "bike", "cycling", "Ride", when, 3 * 3600.0, 80000.0))
    assert service.remeasure_after_sync(two, TODAY)
    volume = plans.find(two.plans(), "plan-2").own["starting_volume"]
    assert volume is not None and volume["hours"] >= 3.0
    assert MONDAY in solved and min(solved) >= MONDAY
    assert not service.remeasure_after_sync(two, TODAY)


def test_the_athletes_settings_change_every_plans_weeks(two):
    old = two.settings()
    before = two.schedules()
    new = old.model_copy(update={"strength_sessions": 1})
    service.save_and_replan(two, old, new, TODAY)
    assert two.settings().strength_sessions == 1 and [p.own for p in two.plans()][1]["race_name"] == "Invented Ride"
    after = two.schedules()
    for monday, schedule in after.items():
        if monday < MONDAY:
            assert schedule == before[monday]
        elif monday > MONDAY:
            strength = [i for i in ids(schedule) if i.startswith("strength")]
            assert len(strength) <= 1, monday
    assert of_plan(after[MONDAY + timedelta(days=7)], "plan-2")
    check_rules(two)


def test_the_load_before_a_week_counts_what_was_done_and_the_plan_for_the_days_ahead(two):
    following = MONDAY + timedelta(days=7)
    two.save_activity(
        Activity("garmin", "1", "run", "run", "Run", datetime(2027, 2, 2, 7, tzinfo=UTC), 3600.0, 10000.0)
    )
    load = recent_load(two, two.settings(), following, TODAY)
    # A figure for every day from the first one synced to the eve of the week.
    assert sorted(load) == [date(2027, 2, 2) + timedelta(days=n) for n in range(13)]
    # The days over count what was done, the days ahead the plan of both plans.
    assert load[date(2027, 2, 2)] > 0 and load[date(2027, 2, 3)] == 0 and load[MONDAY] == 0
    planned = {p.day for p in two.schedule(MONDAY).placements if p.day > TODAY.weekday() and p.session.endurance}
    assert planned and all(load[MONDAY + timedelta(days=d)] > 0 for d in planned)


# --- Pausing, resuming, ending -------------------------------------------------------------------------------------


def test_pausing_the_second_plan_mid_week_takes_its_sessions_off_the_days_ahead(two):
    friday = MONDAY + timedelta(days=4)
    before = two.schedules()
    had = {p.session.id: p.day for p in before[MONDAY].placements if p.session.plan == "plan-2"}
    assert any(d < 4 for d in had.values()) and any(d >= 4 for d in had.values())
    plan_changes.pause_plan(two, "plan-2", friday)
    paused = plans.find(two.plans(), "plan-2")
    assert (paused.status, paused.paused_on) == (Status.PAUSED, friday)
    after = two.schedules()
    # What it had before Friday stays where it was; nothing of it from Friday on, placed or left out.
    kept = {p.session.id: p.day for p in after[MONDAY].placements if p.session.plan == "plan-2"}
    assert kept == {i: d for i, d in had.items() if d < 4}
    assert not [s for s in after[MONDAY].dropped if s.plan == "plan-2"]
    # The running plan's week is whole.
    assert of_plan(after[MONDAY], "") >= {i for i in of_plan(before[MONDAY], "") if not i.startswith("strength")}
    # The weeks after hold the running plan alone; the weeks only the second plan had are gone.
    for monday, schedule in after.items():
        if monday > MONDAY:
            assert schedule.plan == "plan-1" and not of_plan(schedule, "plan-2"), monday
    assert max(after) == date(2027, 4, 5)
    check_rules(two, friday)
    # A paused plan still holds its sport.
    with pytest.raises(Refused, match="still plans your cycling while it is paused"):
        plan_changes.start_plan(two, ride(two.settings()), friday, kind=PlanKind.CYCLING)


def test_resuming_starts_the_plans_weeks_over_from_the_day_it_resumes(two):
    friday = MONDAY + timedelta(days=4)
    plan_changes.pause_plan(two, "plan-2", friday)
    was = plans.find(two.plans(), "plan-2")
    back = friday + timedelta(days=11)  # the Tuesday after next
    plan_changes.resume_plan(two, "plan-2", back)
    plan = plans.find(two.plans(), "plan-2")
    assert plan.active and not plan.primary and plan.paused_on is None
    # It counts back from its day again, from the week it resumes; the weeks it planned before are kept to read.
    assert (plan.start, plan.end) == (back, RIDE_ENDS)
    assert plan.earlier == [{**was.own, plans.STOPPED_ON: friday.isoformat()}]
    assert plan.own["finished_weeks"] == []
    resumed = two.schedule(date(2027, 2, 22))
    assert all(p.day >= 1 for p in resumed.placements if p.session.plan == "plan-2") and of_plan(resumed, "plan-2")
    assert max(two.schedules()) == date(2027, 4, 26)
    check_rules(two, back)


def test_pausing_the_primary_plan_makes_the_other_the_primary_without_renaming_a_session(two):
    friday = MONDAY + timedelta(days=4)
    before = two.schedules()
    plan_changes.pause_plan(two, "plan-1", friday)
    first, second = two.plans()
    assert (first.status, first.primary, second.primary) == (Status.PAUSED, False, True)
    # The settings are now the second plan's, over the same athlete.
    settings = two.settings()
    assert (settings.race_name, settings.run_plan, settings.plan_start) == ("Invented Ride", None, MONDAY)
    assert settings.max_hours == ATHLETE.max_hours and settings.hours_left is None
    assert plans.settings_of(first, settings).race_name == "Invented Half"
    after = two.schedules()
    # The week it paused in is still the running plan's own: its runs before Friday stand under the ids they had,
    # and the second plan's sessions keep theirs.
    week = after[MONDAY]
    assert week.plan == "plan-1"
    stood = {p.session.id: p.day for p in before[MONDAY].placements if not p.session.plan and p.day < 4}
    assert {p.session.id: p.day for p in week.placements if not p.session.plan and p.day < 4} == stood
    assert not [p for p in week.placements if p.session.sport is Sport.RUN and not p.session.plan and p.day >= 4]
    assert of_plan(week, "plan-2") >= of_plan(before[MONDAY], "plan-2")
    # The stored weeks after it keep their own plan too: nothing of the running plan but the athlete's strength.
    following = after[MONDAY + timedelta(days=7)]
    assert following.plan == "plan-1" and of_plan(following, "plan-2")
    assert all(i.startswith("strength") for i in of_plan(following, "")), of_plan(following, "")
    check_rules(two, friday)


def test_ending_is_final_and_gives_the_sport_back(two):
    friday = MONDAY + timedelta(days=4)
    plan_changes.end_plan(two, "plan-2", friday)
    ended = plans.find(two.plans(), "plan-2")
    assert (ended.status, ended.ended_on) == (Status.ENDED, friday)
    for change in (plan_changes.resume_plan, plan_changes.pause_plan, plan_changes.end_plan):
        with pytest.raises(Refused, match="ended"):
            change(two, "plan-2", friday)
    plan_changes.rename_plan(two, "plan-2", "Spring rides")
    assert plans.find(two.plans(), "plan-2").label == "Spring rides"
    # What it did before it ended stays in the week; a new plan of its sport can start.
    assert {p.day for p in two.schedule(MONDAY).placements if p.session.plan == "plan-2"} <= {2, 3}
    new = plan_changes.start_plan(two, ride(two.settings()), friday, kind=PlanKind.CYCLING)
    assert (new.id, new.primary) == ("plan-3", False)
    week = two.schedule(MONDAY)
    assert of_plan(week, "plan-3") and all(p.day >= 4 for p in week.placements if p.session.plan == "plan-3")
    check_rules(two, friday)


def test_ending_the_only_plan_keeps_what_was_done_and_drops_the_weeks_ahead(alone):
    following = service.week_at(alone, MONDAY + timedelta(days=7))
    service.solve_week(alone, following, TODAY)
    edits = alone.edits(following.start)
    edits.blocked.append(BlockedTime(weekday=2, start=time(6), end=time(9), label="Dentist"))
    alone.save_edits(following.start, edits)
    before = alone.schedules()
    plan_changes.end_plan(alone, "plan-1", TODAY)
    after = alone.schedules()
    assert sorted(after) == [m for m in sorted(before) if m <= MONDAY]
    assert {m: s for m, s in after.items() if m < MONDAY} == {m: s for m, s in before.items() if m < MONDAY}
    stood = {p.session.id for p in before[MONDAY].placements if p.day < TODAY.weekday()}
    assert stood and {p.session.id for p in after[MONDAY].placements} == stood
    # The athlete's edits to a week that lost its plan stay.
    assert alone.edits(following.start).blocked
    assert plans.primary_of(alone.plans()) is None and service.all_weeks(alone) == []
    # The pages' reads still work with no active plan.
    service.ensure_solved(alone, TODAY)
    assert service.adapt(alone, TODAY) == []


# --- Which plan comes first ----------------------------------------------------------------------------------------


def test_swapping_which_plan_comes_first_renames_no_session(two):
    # The athlete's hours hold the two either way round: the second plan is sized by the range and takes all of it
    # first, so the swap is refused, naming what is left.
    with pytest.raises(Refused, match="for Invented Half, less than half"):
        plan_changes.make_primary(two, "plan-2", TODAY)
    # With a second plan that leaves room, it goes through.
    plan_changes.end_plan(two, "plan-2", TODAY)
    small = running.settings_for(
        two.settings(),
        RunPlan(template="5k-10k"),
        MONDAY,
        MONDAY + timedelta(weeks=8, days=-1),
        name="Invented Ride",
    )
    plan_changes.start_plan(two, small, TODAY, kind=PlanKind.CYCLING)
    before = two.schedules()
    plan_changes.make_primary(two, "plan-3", TODAY)
    assert [p.id for p in two.plans() if p.primary] == ["plan-3"]
    assert two.settings().race_name == "Invented Ride"
    after = two.schedules()
    assert sorted(after) == sorted(before)
    for monday, schedule in after.items():
        assert schedule.plan == before[monday].plan == "plan-1", monday
        if monday >= MONDAY:
            # The same sessions under the same ids: only which plan gives way changed.
            assert {i for i in ids(schedule) if not i.startswith("strength")} == {
                i for i in ids(before[monday]) if not i.startswith("strength")
            }, monday
        else:
            assert schedule == before[monday]
    week = service.week_at(two, MONDAY + timedelta(days=7))
    solved = service.plan(two, week, TODAY)
    assert solved.solved[0].primary == "plan-3"
    check_rules(two)
    # And back.
    plan_changes.make_secondary(two, "plan-3", TODAY)
    assert [p.id for p in two.plans() if p.primary] == ["plan-1"] and two.settings().race_name == "Invented Half"
    assert {m: s.plan for m, s in two.schedules().items()} == {m: s.plan for m, s in before.items()}


# --- A change that fails -------------------------------------------------------------------------------------------


def test_a_change_whose_replan_fails_changes_nothing(two, monkeypatch):
    week = service.week_at(two, MONDAY)
    stored = two.schedule(MONDAY)
    two.save_draft(MONDAY, drafts.Draft(), stored, drafts.basis(two, week, TODAY))
    before = (two.plans(), two.settings(), two.schedules(), two.draft(MONDAY))
    real, calls = service.solve_week, []

    def fails_on_the_third(store, week, *args, **kwargs):
        calls.append(week.start)
        if len(calls) == 3:
            raise RuntimeError("no week fits")
        return real(store, week, *args, **kwargs)

    monkeypatch.setattr(service, "solve_week", fails_on_the_third)
    for change in (plan_changes.pause_plan, plan_changes.end_plan, plan_changes.make_primary):
        calls.clear()
        if change is plan_changes.make_primary:
            monkeypatch.setattr(plans, "check_room", lambda *a, **k: None)
        with pytest.raises(service.NotApplied):
            change(two, "plan-1" if change is not plan_changes.make_primary else "plan-2", TODAY)
        assert len(calls) == 3
        assert (two.plans(), two.settings(), two.schedules(), two.draft(MONDAY)) == before


# --- The training curve --------------------------------------------------------------------------------------------


def test_fast_needs_twelve_weeks_of_synced_history_in_the_plans_sport(alone):
    plan_changes.end_plan(alone, "plan-1", TODAY)
    base = alone.settings()
    start, last = MONDAY, MONDAY + timedelta(weeks=12, days=-1)
    fast = running.settings_for(
        base, RunPlan(template="half-marathon"), start, last, name="Fast Half", curve=TrainingCurve.FAST
    )
    with pytest.raises(Refused, match="fewer than 12 weeks of your running are synced"):
        plan_changes.start_plan(alone, fast, TODAY)
    # Rides synced for a year don't make it a runner's history.
    for n in range(20):
        when = datetime.combine(TODAY - timedelta(weeks=n + 1), time(7), UTC)
        alone.save_activity(Activity("garmin", f"b{n}", "bike", "cycling", "Ride", when, 3600.0, 30000.0))
    with pytest.raises(Refused, match="fewer than 12 weeks of your running"):
        plan_changes.start_plan(alone, fast, TODAY)
    when = datetime.combine(TODAY - timedelta(weeks=13), time(7), UTC)
    alone.save_activity(Activity("garmin", "r1", "run", "running", "Run", when, 3600.0, 10000.0))
    started = plan_changes.start_plan(alone, fast, TODAY)
    assert started.curve is TrainingCurve.FAST and started.primary


def test_a_plans_curve_changes_for_the_weeks_it_still_has_to_plan(two, monkeypatch):
    # Which weeks are planned again, not their solves: one of this pair's weeks takes a minute on one worker.
    solved = []
    monkeypatch.setattr(service, "solve_week", lambda store, week, *a, **k: solved.append(week.start))
    ahead = [m for m in sorted(two.schedules()) if m >= MONDAY]
    plan_changes.set_curve(two, "plan-1", TrainingCurve.GENTLE, TODAY)
    first = plans.find(two.plans(), "plan-1")
    assert first.curve is TrainingCurve.GENTLE and two.settings().training_curve is TrainingCurve.GENTLE
    assert [f["start"] for f in first.own["finished_weeks"]] == ["2027-01-18", "2027-01-25", "2027-02-01"]
    assert solved == ahead
    solved.clear()
    plan_changes.set_curve(two, "plan-2", TrainingCurve.GENTLE, TODAY)
    assert plans.find(two.plans(), "plan-2").curve is TrainingCurve.GENTLE
    assert plans.all_settings(two.plans(), two.settings())["plan-2"].training_curve is TrainingCurve.GENTLE
    assert solved == ahead
    with pytest.raises(Refused, match="fewer than 12 weeks"):
        plan_changes.set_curve(two, "plan-2", TrainingCurve.FAST, TODAY)
    plan_changes.end_plan(two, "plan-2", TODAY)
    with pytest.raises(Refused, match="is ended"):
        plan_changes.set_curve(two, "plan-2", TrainingCurve.STANDARD, TODAY)


# --- An open-ended plan --------------------------------------------------------------------------------------------


def test_an_open_ended_plan_is_planned_ahead_again_before_it_runs_out(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path / "open.db")
    base = running.settings_for(ATHLETE, RunPlan(template="base-building"), START, name="Invented Base")
    plan = plan_changes.start_plan(store, base, START, open_ended=True)
    assert plan.end is None and plan.last_day == START + timedelta(weeks=52, days=-1)
    # With a year ahead nothing moves.
    assert not service.roll_open_plans(store, TODAY)
    late = START + timedelta(weeks=41, days=2)
    before = store.schedules()
    was = store.plans()[0]
    # Planned ahead again, it would leave a plan without room: it is left as it was, and the log says why.
    with monkeypatch.context() as m, caplog.at_level(logging.WARNING):
        m.setattr(plans, "room_refusal", lambda *args, **kwargs: "no room")
        assert not service.roll_open_plans(store, late)
    assert store.plans() == [was] and store.schedules() == before
    assert "Invented Base, due to be planned further ahead, is left as it was: no room" in caplog.text
    assert service.roll_open_plans(store, late)
    (plan,) = store.plans()
    # A year ahead again, from eight weeks back or a few more; what it was before is kept to read.
    this = late - timedelta(days=2)
    assert this - timedelta(weeks=12) <= plan.start <= this - timedelta(weeks=8)
    assert plan.last_day == store.settings().race_date == plan.start + timedelta(weeks=52, days=-1)
    assert plan.earlier == [was.own] and plan.end is None
    # The finished week stays as it was, the new weeks go on from it, and this week is still a week of the plan.
    done = late - timedelta(days=9)
    assert plan.own["finished_weeks"][-1]["start"] == done.isoformat()
    assert store.schedule(done) == before[done]
    weeks = {w.start: w for w in service.all_weeks(store)}
    old = {w.start: w for w in season(plans.settings_of(was, store.settings()))}
    assert weeks[done].hours == old[done].hours
    assert weeks[done + timedelta(days=7)].hours >= 0.8 * old[done + timedelta(days=7)].hours
    assert ids(store.schedule(late - timedelta(days=2)))
    assert service.season_with(store, START)[0].plan_start == START
    # The lighter weeks still to come are where they were: the join never adds a loading week to a run of them.
    lighter = {m for m, w in old.items() if w.recovery and m > this}
    assert lighter and {m for m, w in weeks.items() if w.recovery and this < m <= max(old)} == lighter
    in_a_row = "".join("r" if weeks[m].recovery else "L" for m in sorted(weeks) if m >= this - timedelta(weeks=6))
    assert "LLLL" not in in_a_row[:20]
    assert not service.roll_open_plans(store, late)
    check_rules(store, late)


# --- The rules hold: ending is final, all or nothing, done sessions kept ---------------------------------------------


def log_done(store: Store, monday: date, p) -> None:
    start = datetime.combine(monday + timedelta(days=p.day), p.start, UTC)
    log = SessionLog(monday, p.session.id, p.session.sport.value, p.session.name, start, "done", p.minutes, 4, start)
    store.save_log(log)


def test_resuming_in_the_week_of_the_pause_keeps_what_was_done_and_placed_before(two):
    friday = MONDAY + timedelta(days=4)
    stored = two.schedule(MONDAY)
    early = [p for p in stored.placements if p.session.plan == "plan-2" and p.day < 4]
    assert early
    for p in early:
        log_done(two, MONDAY, p)
    service.solve_week(two, service.week_at(two, MONDAY), friday)
    had = {p.session.id: p.day for p in two.schedule(MONDAY).placements if p.session.plan == "plan-2" and p.day < 4}
    assert set(had) == {p.session.id for p in early}
    plan_changes.pause_plan(two, "plan-2", friday)
    plan_changes.resume_plan(two, "plan-2", friday)
    plan = plans.find(two.plans(), "plan-2")
    assert plan.active and plan.start == friday and plan.earlier[0][plans.STOPPED_ON] == friday.isoformat()
    week = two.schedule(MONDAY)
    # What it had before Friday is where it was, under the ids its logs name: still done, still in the load.
    assert {p.session.id: p.day for p in week.placements if p.session.plan == "plan-2"} == had
    actuals = actuals_for(two, week, friday)
    done = {p.session.id for p in week.placements if actuals.session(p).done}
    assert done >= set(had)
    assert {log.session_id for log in two.logs(MONDAY)} <= {p.session.id for p in week.placements}
    # Its weeks started over on Friday: those sessions have ids no earlier one can have, from Friday on.
    again = [p for p in week.placements if p.session.plan == "plan-2~1"]
    assert again and all(p.day >= 4 for p in again)
    everything = [p.session.id for p in week.placements] + [s.id for s in week.dropped]
    assert len(everything) == len(set(everything))
    # The next week is the plan's as ever, and solving this week again changes none of it.
    assert of_plan(two.schedule(MONDAY + timedelta(days=7)), "plan-2")
    assert not of_plan(two.schedule(MONDAY + timedelta(days=7)), "plan-2~1")
    once_more = service.solve_week(two, service.week_at(two, MONDAY), friday)
    assert {p.session.id: p.day for p in once_more.placements if p.session.plan == "plan-2"} == had
    assert ids(once_more) == ids(week)
    check_rules(two, friday)


def test_an_edit_to_a_week_after_the_only_plan_stopped_plans_nothing(alone):
    following = MONDAY + timedelta(days=7)
    for stop in (plan_changes.pause_plan, plan_changes.end_plan):
        stop(alone, "plan-1", TODAY)
        assert alone.schedule(following) is None
        # The page still finds the week (`season_with`), and the athlete blocks a morning in it.
        week = next(w for w in service.season_with(alone, following)[1] if w.start == following)
        edits = alone.edits(following)
        edits.blocked.append(BlockedTime(weekday=1, start=time(6), end=time(8), label="Dentist"))
        alone.save_edits(following, edits)
        service.after_week_edit(alone, week, TODAY)
        # The plan's sessions don't come back: nothing is planned, and nothing is stored.
        assert alone.schedule(following) is None
        assert service.plan(alone, week, TODAY).placements == []
        assert service.week_schedule(alone, week, TODAY).placements == []
        assert service.week_plans(alone, week) == ([], "")
    assert [p.status for p in alone.plans()] == [Status.ENDED]


def test_a_sync_after_a_plan_ended_starts_no_plan(tmp_path):
    store = Store(tmp_path / "ended.db")
    day = date(2027, 1, 13)  # before the plan's first week is over: a sync would measure for it
    plan_changes.start_plan(store, half(), day, later=lambda *call: None)
    store.mark_set_up()
    plan_changes.end_plan(store, "plan-1", day)
    ended, settings = store.plans(), store.settings()
    for n in range(1, 25):
        when = datetime.combine(day - timedelta(days=n), time(7), UTC)
        store.save_activity(Activity("garmin", f"r{n}", "run", "running", "Synthetic", when, 3600.0, 10000.0))
    assert service.with_starting_volume(store, settings, settings, day).starting_volume != settings.starting_volume
    assert not service.remeasure_after_sync(store, day + timedelta(days=1))
    service.adapt_after_sync(store, day + timedelta(days=1))
    assert store.plans() == ended and store.settings() == settings
    assert service.all_weeks(store) == []


def test_a_settings_save_after_a_plan_ended_starts_no_plan_and_a_failed_one_changes_nothing(alone, monkeypatch):
    plan_changes.end_plan(alone, "plan-1", TODAY)
    ended, old, weeks = alone.plans(), alone.settings(), alone.schedules()
    # Another goal saved as a setting: the ended plan is as it ended and none is started.
    service.save_and_replan(alone, old, old.model_copy(update={"goal_seconds": 7000, "ftp_w": 255}), TODAY)
    assert alone.plans() == ended and alone.settings() == old.model_copy(update={"ftp_w": 255})
    assert alone.schedules() == weeks
    # A save whose re-plan fails puts the plans back with the settings.
    monkeypatch.setattr(service, "after_settings_change", lambda *a, **k: 1 / 0)
    now = alone.settings()
    with pytest.raises(service.NotApplied):
        service.save_and_replan(alone, now, now.model_copy(update={"race_name": "Another Half"}), TODAY)
    assert alone.plans() == ended and alone.settings() == now and alone.schedules() == weeks


def test_a_failed_settings_save_puts_the_plans_back_too(two, monkeypatch):
    before = (two.plans(), two.settings(), two.schedules(), two.state("settings_plan"))
    old = two.settings()
    real, calls = service.solve_week, []

    def fails_on_the_second(store, week, *args, **kwargs):
        calls.append(week.start)
        if len(calls) == 2:
            raise RuntimeError("no week fits")
        return real(store, week, *args, **kwargs)

    monkeypatch.setattr(service, "solve_week", fails_on_the_second)
    # The primary plan's goal changes: its plan is written with the settings, and both go back.
    with pytest.raises(service.NotApplied):
        service.save_and_replan(two, old, old.model_copy(update={"goal_seconds": 6400, "strength_sessions": 1}), TODAY)
    assert len(calls) == 2
    assert (two.plans(), two.settings(), two.schedules(), two.state("settings_plan")) == before


def test_the_next_plan_after_an_ended_one_is_started_by_the_athlete(alone, monkeypatch):
    plan_changes.end_plan(alone, "plan-1", TODAY)
    (ended,) = alone.plans()
    old = alone.settings()
    # Only what says what the plan is for starts one: the athlete's own settings never do.
    assert not plan_changes.starts_next(alone, old, old.model_copy(update={"ftp_w": 250, "strength_sessions": 1}))
    assert not plan_changes.starts_next(alone, old, old.model_copy(update={"finished_weeks": []}))
    last = date(2027, 5, 9)
    form = running.settings_for(old, old.run_plan, old.plan_start, last, name="Another Half").model_copy(
        update={"finished_weeks": old.finished_weeks, "ftp_w": 250}
    )
    assert plan_changes.starts_next(alone, old, form)
    new = plan_changes.next_settings(old, form, TODAY)
    # It starts today, with nothing of the plan before.
    assert (new.plan_start, new.race_date, new.finished_weeks, new.post_race) == (TODAY, last, [], None)
    before = (alone.plans(), alone.settings(), alone.schedules())
    with monkeypatch.context() as m:
        m.setattr(service, "solve_week", lambda *a, **k: 1 / 0)
        with pytest.raises(service.NotApplied):
            plan_changes.start_next(alone, new, TODAY, later=lambda *call: None)
    assert (alone.plans(), alone.settings(), alone.schedules()) == before
    started = plan_changes.start_next(alone, new, TODAY, later=lambda *call: None)
    was, now = alone.plans()
    assert was == ended and now == started
    assert (now.id, now.status, now.primary, now.label, now.start) == (
        "plan-2",
        Status.ACTIVE,
        True,
        "Another Half",
        TODAY,
    )
    assert alone.settings().race_name == "Another Half" and alone.settings().ftp_w == 250
    assert alone.settings_plan().id == "plan-2"
    # This week keeps what the ended plan had before today, and holds the new plan's sessions from today.
    week = alone.schedule(MONDAY)
    mine = [p for p in week.placements if not p.session.plan and p.session.sport is not Sport.STRENGTH]
    assert week.plan == "plan-1" and mine and {p.day for p in mine} <= {0, 1}
    assert of_plan(week, "plan-2") and all(p.day >= 2 for p in week.placements if p.session.plan == "plan-2")
    # While a plan is active, a save changes that plan and starts none.
    assert not plan_changes.starts_next(alone, alone.settings(), alone.settings().model_copy(update={"race_name": "X"}))
    check_rules(alone)


def test_a_first_plan_that_fails_to_start_leaves_the_instance_as_new(tmp_path, monkeypatch):
    store = Store(tmp_path / "first.db")
    monkeypatch.setattr(service, "solve_week", lambda *a, **k: 1 / 0)
    with pytest.raises(service.NotApplied):
        plan_changes.start_plan(store, half(), START)
    assert not store.has_settings() and store.plans() == [] and store.schedules() == {}
    assert store.state("settings_plan") is None


def test_a_settings_save_that_leaves_a_plan_no_room_is_refused_with_the_reason(two):
    before = (two.plans(), two.settings(), two.schedules())
    old = two.settings()
    lower = old.model_copy(update={"max_hours": 6.0, "min_hours": 4.0})
    said = service.settings_refusal(two, lower)
    assert said.startswith("Your weeks hold up to 6 h, and beside Invented Half that leaves ")
    assert "for Invented Ride, less than half of the" in said
    with pytest.raises(Refused) as refused:
        service.save_and_replan(two, old, lower, TODAY)
    assert str(refused.value) == said
    assert (two.plans(), two.settings(), two.schedules()) == before
    # A save that changes nothing about the hours is never refused for them, even where the plans don't fit.
    assert service.settings_refusal(two, old.model_copy(update={"ftp_w": 260})) is None
    two.db.execute("update settings set json = ? where id = 1", (lower.model_dump_json(exclude={"hours_left"}),))
    two.db.commit()
    assert plans.room_refusal(two.plans(), two.settings()) is not None
    unfit = two.settings()
    assert service.settings_refusal(two, unfit.model_copy(update={"ftp_w": 260})) is None
    # Nor is one that leaves the plan what it had (a rename) or more, still short of half (6 h to 7).
    assert service.settings_refusal(two, unfit.model_copy(update={"race_name": "Renamed Half"})) is None
    more = unfit.model_copy(update={"max_hours": 7.0})
    assert plans.room_refusal(two.plans(), more) is not None and service.settings_refusal(two, more) is None
    # One that leaves it less is refused, and raising the hours to where it fits is taken.
    less = service.settings_refusal(two, unfit.model_copy(update={"max_hours": 5.0}))
    assert less is not None and less.startswith("Your weeks hold up to 5 h")
    assert service.settings_refusal(two, old) is None


def test_a_change_nobody_asked_for_that_leaves_a_plan_no_room_is_left_out(two, caplog):
    found, athlete = two.plans(), two.settings()
    assert service.fits(two, found, athlete, "Nothing")
    tight = athlete.model_copy(update={"max_hours": 6.0, "min_hours": 4.0})
    with caplog.at_level(logging.WARNING):
        assert not service.fits(two, found, tight, "The recent training measured again after a sync")
    assert "is left as it was: Your weeks hold up to 6 h" in caplog.text
    # Where the plans already don't fit, a change that leaves each what it had is taken; one that leaves less isn't.
    two.db.execute("update settings set json = ? where id = 1", (tight.model_dump_json(exclude={"hours_left"}),))
    two.db.commit()
    assert plans.room_refusal(two.plans(), two.settings()) is not None
    assert service.fits(two, two.plans(), two.settings(), "Nothing")
    assert not service.fits(two, two.plans(), two.settings().model_copy(update={"max_hours": 5.0}), "Less")


def test_raising_the_hours_is_never_refused_for_the_last_bits_of_a_sum(tmp_path):
    """Three plans that don't fit at 6.7 h: the third is left 6.7 less 4.67 less 2.03, which is 8.9e-16 and not 0.
    Raised to 6.8 h the second is left 2.13 and takes it, so the third is left 0 again: no less, to the 2 decimals
    the hours are stored at."""
    store = Store(tmp_path / "three.db")
    store.save_settings(half(Settings(timezone="UTC", max_hours=6.7, min_hours=3.0)))
    swim = ride(store.settings()).model_copy(
        update={"race_name": "Invented Swim", "race_date": RIDE_ENDS + timedelta(weeks=2)}
    )
    for plan_id, own, kind in (
        ("plan-2", ride(store.settings()), PlanKind.CYCLING),
        ("plan-3", swim, PlanKind.SWIMMING),
    ):
        # Stored as an instance whose hours were lowered since holds them: `plans.add` wouldn't take them.
        new = plans.from_settings(plan_id, own, kind=kind).model_copy(update={"priority": plans.Priority.SECONDARY})
        store.save_plans([*store.plans(), new])
    now = store.settings()
    was = plans.room(store.plans(), now)
    assert was["plan-2"] == (pytest.approx(2.03), 6.5) and 0 < was["plan-3"][0] < 1e-9
    assert plans.room_refusal(store.plans(), now) is not None
    for top in (6.7, 6.8, 7.0, 8.2):
        raised = now.model_copy(update={"max_hours": top})
        assert plans.room(store.plans(), raised)["plan-3"][0] <= was["plan-3"][0]
        assert service.settings_refusal(store, raised) is None, top
    # Left a hundredth less, it is refused.
    lower = service.settings_refusal(store, now.model_copy(update={"max_hours": 6.69}))
    assert lower is not None and "for Invented Ride" in lower
    assert plans.room_refusal(store.plans(), now, was={**was, "plan-3": (0.01, 6.7)}) is not None


def run_plan_10k(base: Settings) -> Settings:
    return running.settings_for(
        base, RunPlan(template="5k-10k"), MONDAY, MONDAY + timedelta(weeks=8, days=-1), name="Invented Run"
    )


def sprint(base: Settings, name: str, weeks: int, start: date = MONDAY) -> Settings:
    own = {**ride(base).model_dump(), "race_name": name, "plan_start": start}
    return Settings.model_validate({**own, "race_date": start + timedelta(weeks=weeks, days=-1)})


def hours_arrive(store: Store, hours: float, source: str, weekday: int = 2) -> None:
    """A ride of that many hours in each of the seven weeks before this one."""
    for n in range(1, 8):
        when = datetime.combine(MONDAY - timedelta(weeks=n, days=-weekday), time(7), UTC)
        store.save_activity(Activity(source, f"{source}{n}", "bike", "cycling", "Synthetic", when, hours * 3600, 3e4))


def test_a_sync_that_measures_more_for_the_primary_plan_and_leaves_the_second_too_little_changes_nothing(
    tmp_path, monkeypatch, caplog
):
    """A sprint plan in its first week, measured at 2.9 h a week: its first eight weeks reach 5.5 h, which leaves a
    10 km plan beside it 9.5 of the 15 h. Then 9 h a week more arrive: measured at 11.9 h, those weeks would reach
    15 h and leave the 10 km plan nothing."""
    replanned = []
    monkeypatch.setattr(service, "after_settings_change", lambda *args, **kwargs: replanned.append(args[1]))
    store = Store(tmp_path / "mine.db")
    day = MONDAY + timedelta(days=1)
    store.save_settings(sprint(ATHLETE, "Invented Ride", 12))
    store.save_plans([p.model_copy(update={"kind": PlanKind.CYCLING}) for p in store.plans()])
    hours_arrive(store, 2, "garmin")
    assert service.remeasure_after_sync(store, day) and store.settings().starting_volume.hours == 2.9
    store.save_plans(plans.add(store.plans(), plans.from_settings("plan-2", run_plan_10k(store.settings()))))
    store.mark_set_up()
    assert plans.room(store.plans(), store.settings()) == {"plan-2": (9.5, 1.82)}
    hours_arrive(store, 9, "import", weekday=4)
    measured = service.with_starting_volume(store, store.settings(), store.settings(), day)
    assert measured.starting_volume.hours == 11.9
    assert plans.room(store.plans(), measured)["plan-2"][0] == 0
    before = (store.settings(), plans.find(store.plans(), "plan-1"))
    replanned.clear()
    with caplog.at_level(logging.WARNING):
        service.remeasure_after_sync(store, day)
    assert (store.settings(), plans.find(store.plans(), "plan-1")) == before
    assert (
        "The recent training measured again after a sync is left as it was: Your weeks hold up to 15 h, and beside "
        "Invented Ride that leaves 0.0 h a week for Invented Run" in caplog.text
    )


def test_a_sync_that_measures_more_for_a_second_plan_and_leaves_the_third_too_little_changes_nothing(
    tmp_path, monkeypatch, caplog
):
    """A 10 km plan first, a sprint plan second, measured at 2.9 h a week, and a third plan over the same eight
    weeks, left 7.68 of the 15 h. Then 6 h a week more arrive: measured at 8.9 h the second plan's weeks would grow,
    and leave the third nothing."""
    monkeypatch.setattr(service, "after_settings_change", lambda *args, **kwargs: None)
    monkeypatch.setattr(plans, "BUILT", (*plans.BUILT, PlanKind.SWIMMING))
    store = Store(tmp_path / "others.db")
    day = MONDAY + timedelta(days=1)
    store.save_settings(run_plan_10k(ATHLETE))
    second = plans.from_settings("plan-2", sprint(store.settings(), "Invented Ride", 12), kind=PlanKind.CYCLING)
    store.save_plans(plans.add(store.plans(), second))
    store.mark_set_up()
    hours_arrive(store, 2, "garmin")
    assert service.remeasure_after_sync(store, day)
    assert plans.find(store.plans(), "plan-2").own["starting_volume"]["hours"] == 2.9
    third = plans.from_settings("plan-3", sprint(store.settings(), "Invented Swim", 8), kind=PlanKind.SWIMMING)
    store.save_plans(plans.add(store.plans(), third))
    assert plans.room(store.plans(), store.settings())["plan-3"] == (pytest.approx(7.68), 15.0)
    hours_arrive(store, 6, "import", weekday=4)
    before = store.plans()[1:]
    with caplog.at_level(logging.WARNING):
        service.remeasure_after_sync(store, day)
    assert store.plans()[1:] == before
    assert (
        "A plan's recent training measured again is left as it was: Your weeks hold up to 15 h, and beside "
        "Invented Run that leaves 0.0 h a week for Invented Swim" in caplog.text
    )
    # Measured a little more, the third plan keeps its room: taken.
    store.db.execute("delete from activities where source = 'import'")
    store.db.commit()
    hours_arrive(store, 2, "import", weekday=4)
    assert service.remeasure_after_sync(store, day)
    assert plans.find(store.plans(), "plan-2").own["starting_volume"]["hours"] == 4.9
    assert plans.room_refusal(store.plans(), store.settings()) is None


def test_an_open_ended_plan_isnt_planned_ahead_into_a_plan_that_leaves_it_nothing(tmp_path, caplog):
    """A base-building plan with no last day, 2.5 h a week, and a sprint plan made the primary for when its year is
    up, in weeks of up to 4.5 h. Planned a year ahead again, the base plan would run beside the sprint plan and be
    left nothing."""
    store = Store(tmp_path / "roll.db")
    athlete = ATHLETE.model_copy(update={"max_hours": 4.5, "min_hours": 3.0})
    next_year = START + timedelta(weeks=52)
    store.save_settings(sprint(athlete, "Invented Ride", 12, next_year))
    store.save_plans([p.model_copy(update={"kind": PlanKind.CYCLING}) for p in store.plans()])
    base = running.settings_for(athlete, RunPlan(template="base-building"), START, name="Invented Base")
    store.save_plans(plans.add(store.plans(), plans.from_settings("plan-2", base, open_ended=True)))
    assert plans.room(store.plans(), store.settings()) == {"plan-2": (4.5, 2.5)}
    before = store.plans()
    late = START + timedelta(weeks=41, days=2)
    kept = service._planned_ahead_again(store, before[1], plans.settings_of(before[1], store.settings()), late)
    ahead = [plans.restarted(p, kept) if p.id == "plan-2" else p for p in before]
    assert plans.room(ahead, store.settings()) == {"plan-2": (0.0, 2.5)}
    with caplog.at_level(logging.WARNING):
        assert not service.roll_open_plans(store, late)
    assert store.plans() == before
    assert (
        "Invented Base, due to be planned further ahead, is left as it was: Your weeks hold up to 4.5 h, and beside "
        "Invented Ride that leaves 0.0 h a week for Invented Base" in caplog.text
    )


def rides_arrive(store: Store, sport: str = "bike") -> None:
    for n in range(1, 8):
        when = datetime.combine(MONDAY - timedelta(weeks=n, days=-2), time(7), UTC)
        kind = "cycling" if sport == "bike" else "running"
        store.save_activity(Activity("garmin", f"h{n}", sport, kind, "Synthetic", when, 3 * 3600.0, 30000.0))


def test_a_sync_that_would_leave_a_plan_without_room_measures_nothing_for_the_second_plan(two, monkeypatch, caplog):
    rides_arrive(two)
    before = (plans.find(two.plans(), "plan-2"), two.schedules())
    with monkeypatch.context() as m, caplog.at_level(logging.WARNING):
        m.setattr(plans, "room_refusal", lambda *args, **kwargs: "no room")
        service.remeasure_after_sync(two, TODAY)
    assert (plans.find(two.plans(), "plan-2"), two.schedules()) == before
    assert "A plan's recent training measured again is left as it was: no room" in caplog.text
    # With room it is measured, as ever.
    assert service.remeasure_after_sync(two, TODAY)
    assert plans.find(two.plans(), "plan-2").own["starting_volume"] is not None


def test_a_sync_that_would_leave_a_plan_without_room_measures_nothing_for_the_primary_plan(
    tmp_path, monkeypatch, caplog
):
    store = Store(tmp_path / "new.db")
    day = MONDAY + timedelta(days=1)
    first = half(start=MONDAY, last=MONDAY + timedelta(weeks=12, days=-1))
    # Two plans in their first week, stored as starting them does; no week needs to be solved for this.
    store.save_settings(first)
    second = plans.from_settings("plan-2", ride(store.settings()), kind=PlanKind.CYCLING)
    store.save_plans(plans.add(store.plans(), second))
    assert [p.id for p in plans.active(store.plans())] == ["plan-1", "plan-2"]
    store.mark_set_up()
    rides_arrive(store, "run")
    before = (store.plans(), store.settings(), store.schedules())
    with monkeypatch.context() as m, caplog.at_level(logging.WARNING):
        m.setattr(plans, "room_refusal", lambda *args, **kwargs: "no room")
        assert not service.remeasure_after_sync(store, day)
    assert (store.plans(), store.settings(), store.schedules()) == before
    assert "The recent training measured again after a sync is left as it was: no room" in caplog.text
    # With room it is measured, and the weeks are planned again.
    replanned = []
    monkeypatch.setattr(service, "after_settings_change", lambda *args, **kwargs: replanned.append(args[1]))
    assert service.remeasure_after_sync(store, day) and replanned
    assert store.settings().starting_volume != before[1].starting_volume
    assert season(store.settings()) != season(before[1])


def pattern(weeks, first: date, last: date) -> str:
    return "".join("r" if w.recovery else "L" for w in weeks if first <= w.start <= last)


@pytest.mark.parametrize("weekday", [0, 3, 6])
def test_an_open_ended_plan_planned_ahead_again_late_keeps_its_lighter_weeks(tmp_path, weekday):
    """Planned ahead again in any of its last weeks, also its last one and after it: never more loading weeks in a
    row than it had, and this week stays what it was."""
    store = Store(tmp_path / "late.db")
    base = running.settings_for(ATHLETE, RunPlan(template="base-building"), START, name="Invented Base")
    store.save_settings(base)
    (plan,) = store.plans()
    old = season(base)
    most = max(len(run) for run in pattern(old, START, date.max).split("r"))
    for k in range(40, 54):
        today = START + timedelta(weeks=k, days=weekday)
        this = today - timedelta(days=weekday)
        mondays = [START + timedelta(weeks=n) for n in range(k + 1)]
        kept = keep_finished_weeks(base, base, today, mondays)
        new = service._planned_ahead_again(store_with(store, mondays), plan, kept, today)
        weeks = season(new)
        join = pattern(weeks, this - timedelta(weeks=8), this + timedelta(weeks=16))
        assert max(len(run) for run in join.split("r")) <= most, (k, join)
        was = {w.start: w.recovery for w in old}
        assert all(w.recovery == was[w.start] for w in weeks if w.start in was and w.start >= this), (k, join)
        assert monday_of(new.plan_start) <= this - timedelta(weeks=service.OPEN_KEPT_WEEKS)


def store_with(store: Store, mondays: list[date]):
    """The store, as if those weeks were planned."""

    class Planned:
        def schedules(self):
            return dict.fromkeys(mondays)

    return Planned()


@pytest.mark.parametrize("age", [9, 10, 11])
def test_a_young_open_ended_plan_planned_ahead_again_keeps_its_lighter_weeks(tmp_path, age):
    """With too few weeks behind it to start over further back, it starts over later instead: the lighter weeks
    still stay where they were."""
    store = Store(tmp_path / "young.db")
    today = START + timedelta(weeks=age, days=2)
    base = running.settings_for(ATHLETE, RunPlan(template="base-building"), START, name="Invented Base")
    short = base.model_copy(update={"race_date": today + timedelta(weeks=10)})
    store.save_settings(short)
    (plan,) = store.plans()
    this = monday_of(today)
    mondays = [START + timedelta(weeks=n) for n in range(age + 1)]
    kept = keep_finished_weeks(short, short, today, mondays)
    new = service._planned_ahead_again(store_with(store, mondays), plan, kept, today)
    was = {w.start: w.recovery for w in season(short)}
    weeks = season(new)
    assert all(w.recovery == was[w.start] for w in weeks if w.start in was and w.start >= this)
    assert "LLLL" not in pattern(weeks, this - timedelta(weeks=4), this + timedelta(weeks=16))
    # Under nine weeks old it isn't planned ahead again yet.
    early = START + timedelta(weeks=8, days=2)
    assert service._planned_ahead_again(store_with(store, mondays[:9]), plan, short, early) is None


def test_the_training_curve_is_checked_for_room_too(two, monkeypatch):
    before = two.plans()

    def no_room(found, athlete, only=None):
        raise Refused("no room")

    monkeypatch.setattr(plans, "check_room", no_room)
    with pytest.raises(Refused, match="no room"):
        plan_changes.set_curve(two, "plan-2", TrainingCurve.GENTLE, TODAY)
    assert two.plans() == before


def test_a_week_keeps_its_own_plan_when_the_primary_plans_last_day_moves_earlier(two):
    late = date(2027, 4, 5)  # the running plan's last week
    stored = two.schedule(late)
    theirs = of_plan(stored, "plan-2")
    assert stored.plan == "plan-1" and theirs
    old = two.settings()
    new = running.settings_for(old, old.run_plan, START, date(2027, 3, 28), name="Invented Half").model_copy(
        update={"finished_weeks": old.finished_weeks, "starting_volume": old.starting_volume}
    )
    service.save_and_replan(two, old, new, TODAY)
    assert plans.find(two.plans(), "plan-1").last_day == date(2027, 3, 28)
    after = two.schedule(late)
    # Still the running plan's week, though it has nothing but strength there: no session of the other changed id.
    assert after.plan == "plan-1" and of_plan(after, "plan-2") == theirs
    assert {s.split("-")[0] for s in of_plan(after, "")} <= {"strength"}
    assert service.week_plans(two, service.week_at(two, late), "plan-1")[1] == "plan-2"
    check_rules(two)


class _AtTheLimit(solver.cp_model.CpSolver):
    """A solve that stops at its time limit with a week in hand: CP-SAT's FEASIBLE."""

    def solve(self, model, *args, **kwargs):
        self.parameters.num_workers = 1
        status = super().solve(model, *args, **kwargs)
        return solver.cp_model.FEASIBLE if status == solver.cp_model.OPTIMAL else status

    def status_name(self, status=None):
        return "FEASIBLE"


def test_a_week_planned_at_the_solvers_limit_says_so(alone, monkeypatch, caplog):
    alone.save_settings(alone.settings().model_copy(update={"show_planner_details": True}))
    week = service.week_at(alone, MONDAY)
    proven = service.solve_week(alone, week, TODAY)
    assert proven.optimal and alone.planner_details(MONDAY)["solver"]["status"] == "OPTIMAL"
    assert alone.planner_details(MONDAY)["solver"]["at_limit"] is False
    monkeypatch.setattr(solver.cp_model, "CpSolver", _AtTheLimit)
    with caplog.at_level(logging.WARNING):
        schedule = service.solve_week(alone, week, TODAY)
    # It is the week (every hard rule holds), recorded as not proven the best on the week and in its details.
    assert not schedule.optimal and not alone.schedule(MONDAY).optimal
    assert_hard_rules(alone.settings(), schedule)
    said = alone.planner_details(MONDAY)["solver"]
    assert said["at_limit"] is True
    assert said["status"] == (
        "Stopped at its 10 s limit: a valid week, not proven the best one (planning it again can give another)"
    )
    assert "stopped at its 10 s limit" in planner_details.text(alone.planner_details(MONDAY)).lower()
    assert f"The week of {MONDAY} was planned at the solver's time limit" in caplog.text
    assert planner_details.status_words("OPTIMAL", 10) == "OPTIMAL"


def test_trade_offs_made_again_from_a_stored_week_keep_the_lines_between_plans(two):
    weeks = two.schedules()
    # A week of two plans keeps the lines between them on their own, first under Trade-offs.
    noted = [s for s in weeks.values() if s.plan_notes]
    assert noted and all(s.tradeoffs[: len(s.plan_notes)] == s.plan_notes for s in noted)
    last = noted[0]
    event = next(f for f in last.fixed)
    named = replace(event, calendar="cal-1", label="Old name")
    last = replace(last, fixed=[named if f is event else f for f in last.fixed])
    renamed = [replace(f, label="New name") if f is named else f for f in last.fixed]
    again = calendar_sync._relabelled(two.settings(), two.edits(last.week_start), last, renamed)
    assert again.tradeoffs[: len(last.plan_notes)] == last.plan_notes
    assert [f.label for f in again.fixed if f.calendar] == ["New name"]
    # A week nothing was renamed in is as it was.
    assert calendar_sync._relabelled(two.settings(), two.edits(last.week_start), last, last.fixed) == last


def test_a_failed_change_puts_back_the_draft_of_a_week_it_had_dropped(two, monkeypatch):
    late = date(2027, 4, 19)  # a week only the second plan has: pausing that plan drops it, and its draft
    stored = two.schedule(late)
    assert stored.plan == "plan-2"
    two.save_draft(late, drafts.Draft(), stored, drafts.basis(two, service.week_at(two, late), TODAY))
    before = (two.plans(), two.schedules(), two.draft(late), two.edits(late))
    real, calls = service.solve_week, []

    def fails_on_the_second(store, week, *args, **kwargs):
        calls.append(week.start)
        if len(calls) == 2:
            raise RuntimeError("no week fits")
        return real(store, week, *args, **kwargs)

    monkeypatch.setattr(service, "solve_week", fails_on_the_second)
    with pytest.raises(service.NotApplied):
        plan_changes.pause_plan(two, "plan-2", TODAY)
    assert before[2] is not None
    assert (two.plans(), two.schedules(), two.draft(late), two.edits(late)) == before
    # The same change going through drops the week and its draft.
    monkeypatch.setattr(service, "solve_week", real)
    plan_changes.pause_plan(two, "plan-2", TODAY)
    assert two.schedule(late) is None and two.draft(late) is None


def test_a_failed_change_removes_the_weeks_it_solved_for_the_first_time(alone, monkeypatch):
    before = (alone.plans(), alone.settings(), alone.schedules())
    last = date(2027, 4, 5)
    assert max(before[2]) == last  # the weeks after the running plan's last were never solved
    real, calls = service.solve_week, []

    def fails_after_a_new_week(store, week, *args, **kwargs):
        calls.append(week.start)
        if week.start > last + timedelta(days=7):
            raise RuntimeError("no week fits")
        return real(store, week, *args, **kwargs)

    monkeypatch.setattr(service, "solve_week", fails_after_a_new_week)
    with pytest.raises(service.NotApplied):
        plan_changes.start_plan(alone, ride(alone.settings()), TODAY, kind=PlanKind.CYCLING)
    # The first week after the running plan's last was solved, for the first time, before it failed: it is gone.
    assert last + timedelta(days=7) in calls[:-1]
    assert (alone.plans(), alone.settings(), alone.schedules()) == before


def test_every_change_that_can_change_a_plans_size_checks_for_room(two, monkeypatch):
    plan_changes.pause_plan(two, "plan-2", TODAY)
    # With one plan active the hours can be lowered; resuming the other then finds no room for it.
    old = two.settings()
    service.save_and_replan(two, old, old.model_copy(update={"max_hours": 6.0, "min_hours": 4.0}), TODAY)
    before = two.plans()
    with pytest.raises(Refused, match="less than half of the"):
        plan_changes.resume_plan(two, "plan-2", TODAY)
    assert two.plans() == before and plans.find(before, "plan-2").status is Status.PAUSED
    # Which comes first, and a plan started, ask the same question.
    service.save_and_replan(two, two.settings(), old, TODAY)
    plan_changes.resume_plan(two, "plan-2", TODAY)
    before = two.plans()
    asked = []

    def no_room(found, athlete, only=None):
        asked.append([(p.id, p.priority.value) for p in found if p.active])
        raise Refused("no room")

    monkeypatch.setattr(plans, "check_room", no_room)
    for change in (plan_changes.make_primary, plan_changes.make_secondary):
        with pytest.raises(Refused, match="no room"):
            change(two, "plan-2" if change is plan_changes.make_primary else "plan-1", TODAY)
    assert asked == [[("plan-1", "secondary"), ("plan-2", "primary")]] * 2
    assert two.plans() == before


def test_the_only_plan_resumed_in_the_week_it_paused_in_keeps_what_was_done(tmp_path):
    store = Store(tmp_path / "only.db")
    last = START + timedelta(weeks=16, days=-1)
    plan_changes.start_plan(store, half(last=last), START, later=lambda *call: None)
    friday = MONDAY + timedelta(days=4)
    stored = service.solve_week(store, service.week_at(store, MONDAY), MONDAY)
    early = [p for p in stored.placements if p.day < 3 and p.session.sport is not Sport.STRENGTH]
    assert early
    for p in early:
        log_done(store, MONDAY, p)
    service.solve_week(store, service.week_at(store, MONDAY), friday)
    had = {p.session.id: p.day for p in store.schedule(MONDAY).placements if p.day < 4}
    plan_changes.pause_plan(store, "plan-1", friday)
    assert {p.session.id: p.day for p in store.schedule(MONDAY).placements} == had
    plan_changes.resume_plan(store, "plan-1", friday)
    (plan,) = store.plans()
    assert plan.active and plan.primary and plan.start == friday and len(plan.earlier) == 1
    week = store.schedule(MONDAY)
    # Still the plan's own week: what it had before Friday under the ids it had, done and logged as before.
    assert week.plan == "plan-1"
    own = [p for p in week.placements if not p.session.plan]
    assert {p.session.id: p.day for p in own if p.day < 4} == had
    # From Friday on, only strength, the athlete's routine, is still the week's own.
    assert {p.session.sport for p in own if p.day >= 4} <= {Sport.STRENGTH}
    actuals = actuals_for(store, week, friday)
    assert {p.session.id for p in week.placements if actuals.session(p).done} >= {p.session.id for p in early}
    again = [p for p in week.placements if p.session.plan == "plan-1~1"]
    assert again and all(p.day >= 4 for p in again)
    # The weeks after are the plan's, with plain ids, and the weeks before are found as they were.
    following = store.schedule(MONDAY + timedelta(days=7))
    assert following.plan == "plan-1" and not of_plan(following, "plan-1~1") and of_plan(following, "")
    assert service.season_with(store, START)[0].plan_start == START
    check_rules(store, friday)


def test_pausing_and_resuming_on_the_monday_keeps_what_was_done_that_day(two):
    stored = two.schedule(MONDAY)
    first = min((p for p in stored.placements if p.session.plan == "plan-2"), key=lambda p: (p.day, p.start))
    moved = [replace(p, day=0) if p is first else p for p in stored.placements]
    two.save_schedule(replace(stored, placements=moved))
    log_done(two, MONDAY, replace(first, day=0))
    plan_changes.pause_plan(two, "plan-2", MONDAY)
    paused = two.schedule(MONDAY)
    assert first.session.id in ids(paused)
    plan_changes.resume_plan(two, "plan-2", MONDAY)
    week = two.schedule(MONDAY)
    kept = next(p for p in week.placements if p.session.id == first.session.id)
    # The session done on Monday is the one that was planned, on its day, still done; nothing else has its id.
    assert (kept.day, kept.session.name, kept.minutes) == (0, first.session.name, first.minutes)
    assert actuals_for(two, week, MONDAY).session(kept).done
    everything = [p.session.id for p in week.placements] + [s.id for s in week.dropped]
    assert len(everything) == len(set(everything))
    assert {log.session_id for log in two.logs(MONDAY)} <= set(everything)
    # The plan's weeks started over that Monday: the whole week is the plan's as it is now, under its plain ids.
    assert plans.find(two.plans(), "plan-2").start == MONDAY
    assert not [x for x in everything if plans.RESTART_SEP in x]
    parts, _ = service.week_plans(two, service.week_at(two, MONDAY), week.plan)
    assert [(part.plan_id, part.until) for part in parts] == [("plan-1", None), ("plan-2", None)]
    assert [p for p in week.placements if plans.plan_of(p.session.plan) == "plan-2" and p.day > 0]
    check_rules(two, MONDAY)


def test_a_plan_resumed_before_the_pause_day_was_kept_has_its_week_as_it_was_stored(two):
    """A resume made by the release that stored no day for it (`plans.STOPPED_ON`): the week it resumed in is
    stored under the plan's plain ids, and stays so."""
    friday = MONDAY + timedelta(days=4)
    plan_changes.pause_plan(two, "plan-2", friday)
    found = two.plans()
    plan = plans.find(found, "plan-2")
    new = plan_changes.restart_settings(two, plan, friday, friday)
    then = [plans.restarted(p, new) if p.id == "plan-2" else p for p in plans.resume(found, "plan-2")]
    assert plans.STOPPED_ON not in plans.find(then, "plan-2").earlier[0]
    service.change_plans(two, then, friday)
    week = service.week_at(two, MONDAY)
    stored = two.schedule(MONDAY)
    parts, _ = service.week_plans(two, week, stored.plan)
    assert [(p.plan_id, p.until) for p in parts] == [("plan-1", None), ("plan-2", None)]
    assert not [p for p in stored.placements if plans.RESTART_SEP in p.session.id]
    assert of_plan(stored, "plan-2")
    # Solving the week again renames nothing.
    again = service.solve_week(two, week, friday)
    assert not [p for p in again.placements if plans.RESTART_SEP in p.session.id]


@pytest.mark.parametrize(
    "field, value",
    [
        ("race_name", "Another Half"),
        ("race_date", date(2027, 5, 9)),
        ("race_type", "marathon"),
        ("run_plan", RunPlan(template="5k-10k")),
        ("custom_legs_km", {"run": 15.0}),
        ("goal_seconds", 2 * 3600),
        ("plan_start", date(2027, 3, 1)),
    ],
)
def test_each_thing_that_says_what_comes_next_starts_the_next_plan(alone, field, value):
    old = alone.settings()
    new = old.model_copy(update={field: value})
    assert getattr(old, field) != value
    # While the plan is active, nothing starts another; once it has ended, this alone does.
    assert not plan_changes.starts_next(alone, old, new) and plan_changes.not_kept(alone, old, new) is None
    plan_changes.end_plan(alone, "plan-1", TODAY)
    assert plan_changes.starts_next(alone, old, new) and plan_changes.not_kept(alone, old, new) is None


@pytest.mark.parametrize(
    "field, value",
    [
        ("training_curve", TrainingCurve.GENTLE),
        ("weaker_sports", ["run"]),
        ("starting_hours_override", 4.0),
        ("split_base", (0.2, 0.4, 0.4)),
    ],
)
def test_a_change_to_an_ended_plan_that_says_nothing_of_the_next_is_refused(alone, field, value):
    old = alone.settings()
    new = old.model_copy(update={field: value})
    assert getattr(old, field) != value
    assert plan_changes.not_kept(alone, old, new) is None  # an active plan takes it
    plan_changes.end_plan(alone, "plan-1", TODAY)
    said = plan_changes.not_kept(alone, old, new)
    assert not plan_changes.starts_next(alone, old, new)
    assert said.startswith("Invented Half has ended, so this change to it can't be saved.")
    # The athlete's own settings, and what the app keeps of a plan itself, are never refused.
    assert plan_changes.not_kept(alone, old, old.model_copy(update={"ftp_w": 250, "max_hours": 12.0})) is None
    assert plan_changes.not_kept(alone, old, old.model_copy(update={"finished_weeks": []})) is None
    # With what comes next said too, it goes with the next plan.
    assert plan_changes.not_kept(alone, old, new.model_copy(update={"race_name": "Another"})) is None


def test_the_next_plan_starts_clean_of_the_one_before():
    from tri_planner.core.settings import LegCourse, PostRace, RaceCourse, StartingVolume, TuneUpRace

    after = PostRace(race_name="Invented Sprint", race_date=START - timedelta(days=7), weeks=1)
    early, late = TODAY - timedelta(days=3), TODAY + timedelta(days=30)
    races = [TuneUpRace(name="Before", day=early), TuneUpRace(name="After", day=late)]
    volume = StartingVolume(hours=5, weeks=6, before=START)
    was = {"post_race": after, "tune_ups": races, "course": RaceCourse(run=LegCourse(climb_m=120))}
    old = half().model_copy(update={**was, "starting_volume": volume, "starting_hours_override": 4.0})
    new = old.model_copy(update={"race_name": "Another Half", "race_date": date(2027, 5, 9)})
    made = plan_changes.next_settings(old, new, TODAY)
    # From today, without the recovery after the race before, its finished weeks, its figure, its course, or the
    # races on the way that are over.
    assert (made.plan_start, made.post_race, made.finished_weeks, made.starting_volume) == (TODAY, None, [], None)
    assert made.course is None and [r.name for r in made.tune_ups] == ["After"]
    # Nor the hours the athlete typed for the plan before, unless they type them now.
    assert made.starting_hours_override is None
    typed = plan_changes.next_settings(old, new.model_copy(update={"starting_hours_override": 5.0}), TODAY)
    assert typed.starting_hours_override == 5.0
    # A course the athlete set for the next race is kept, and so is a start date they set, if it is still to come.
    hilly = new.model_copy(
        update={"course": RaceCourse(run=LegCourse(climb_m=300)), "plan_start": TODAY + timedelta(days=12)}
    )
    made = plan_changes.next_settings(old, hilly, TODAY)
    assert made.course == RaceCourse(run=LegCourse(climb_m=300)) and made.plan_start == TODAY + timedelta(days=12)
    over = new.model_copy(update={"plan_start": TODAY - timedelta(days=12)})
    assert plan_changes.next_settings(old, over, TODAY).plan_start == TODAY


def test_the_plan_after_an_open_ended_one_is_open_ended_too(tmp_path):
    store = Store(tmp_path / "open.db")
    base = running.settings_for(ATHLETE, RunPlan(template="base-building"), START, name="Invented Base")
    plan_changes.start_plan(store, base, START, open_ended=True, later=lambda *call: None)
    plan_changes.end_plan(store, "plan-1", TODAY)
    old = store.settings()
    form = old.model_copy(update={"race_name": "Invented Base Again"})
    assert plan_changes.starts_next(store, old, form)
    started = plan_changes.start_next(store, plan_changes.next_settings(old, form, TODAY), TODAY, later=lambda *c: None)
    assert started.open_ended and started.end is None and started.start == TODAY
    assert not store.plans()[0].active


def test_where_no_start_keeps_every_lighter_week_the_one_that_moves_the_fewest_is_taken(tmp_path, monkeypatch):
    """No plan there is has such a rhythm: an invented one, a lighter week every ninth, that none of the starts
    tried can keep in its fortieth week."""
    real = service.season

    def every_ninth(settings):
        return [replace(w, recovery=w.index % 9 == 8) for w in real(settings)]

    monkeypatch.setattr(service, "season", every_ninth)
    store = Store(tmp_path / "ninth.db")
    base = running.settings_for(ATHLETE, RunPlan(template="base-building"), START, name="Invented Base")
    store.save_settings(base)
    (plan,) = store.plans()
    today = START + timedelta(weeks=40, days=2)
    this = monday_of(today)
    mondays = [START + timedelta(weeks=n) for n in range(41)]
    new = service._planned_ahead_again(store_with(store, mondays), plan, base, today)
    was = {w.start: w.recovery for w in every_ninth(base) if w.start >= this}

    def moved(settings) -> int:
        return sum(w.recovery != was[w.start] for w in every_ninth(settings) if w.start in was)

    eight_back = base.model_copy(update={"plan_start": this - timedelta(weeks=8)})
    # Eight weeks back moves three of them; nine weeks back, the next start tried, moves two, and none moves fewer.
    assert (moved(eight_back), moved(new)) == (3, 2) and new.plan_start == this - timedelta(weeks=9)
