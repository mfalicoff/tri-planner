"""The stored plans kept solved (`replanning/plan_changes.py`, `service.change_plans`): a running plan alone, a
second plan beside it, an edit, a sync and a missed session with two plans, pausing, resuming and ending mid-week,
which plan comes first, and a change that fails. Only triathlon and running plans can be made, so the second plan
is synthetic: a sprint triathlon's settings under a cycling plan's name. Every hard rule keeps passing. Synthetic
data only."""

import json
import shutil
from datetime import UTC, date, datetime, time, timedelta

import pytest
from rules import assert_hard_rules, assert_plan_rules
from two_plans import ATHLETE, MONDAY, RIDE_ENDS, RUN_ENDS, START, TODAY, build, half, ride

from tri_planner.core.settings import RunPlan, TrainingCurve
from tri_planner.planning import plans, running
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import is_past, season
from tri_planner.planning.planner import BlockedTime
from tri_planner.planning.plans import PlanKind, Refused, Status
from tri_planner.planning.sessions import PLAN_SEP, Sport
from tri_planner.replanning import draft as drafts
from tri_planner.replanning import plan_changes, service
from tri_planner.storage.store import Store, _schedule_to_json
from tri_planner.training.load import recent_load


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
    assert (plan.start, plan.end) == (back, RIDE_ENDS) and plan.earlier == [was.own]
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


def test_an_open_ended_plan_is_planned_ahead_again_before_it_runs_out(tmp_path):
    store = Store(tmp_path / "open.db")
    base = running.settings_for(ATHLETE, RunPlan(template="base-building"), START, name="Invented Base")
    plan = plan_changes.start_plan(store, base, START, open_ended=True)
    assert plan.end is None and plan.last_day == START + timedelta(weeks=52, days=-1)
    # With a year ahead nothing moves.
    assert not service.roll_open_plans(store, TODAY)
    late = START + timedelta(weeks=41, days=2)
    before = store.schedules()
    was = store.plans()[0]
    assert service.roll_open_plans(store, late)
    (plan,) = store.plans()
    # A year ahead again, from eight weeks back; what it was before is kept to read.
    assert plan.start == late - timedelta(days=2) - timedelta(weeks=8)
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
    assert not service.roll_open_plans(store, late)
    check_rules(store, late)
