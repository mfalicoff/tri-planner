"""The athlete's plans (`planning/plans.py`, docs/training-science.md, "Several plans"): which comes first, what a
plan may stand beside, pausing and ending, the settings each plan's weeks are built from and how plans share the
weekly hours. Only triathlon and running plans can be made, so pairs here are synthetic: a running plan's settings
under another type's name. Synthetic data only."""

import random
from datetime import date, timedelta

import pytest

from tri_planner.core.settings import RunPlan, Settings, TrainingCurve
from tri_planner.planning import plans
from tri_planner.planning.plan import season
from tri_planner.planning.plans import Plan, PlanKind, Priority, Refused, Status
from tri_planner.planning.running import settings_for
from tri_planner.planning.sessions import FIRST_PLAN

ATHLETE = Settings(max_hours=10, min_hours=6)
START = date(2027, 2, 1)
TODAY = date(2027, 3, 10)  # a Wednesday


def sunday(weeks: int) -> date:
    return START + timedelta(weeks=weeks - 1, days=6)


def running(template: str = "half-marathon", weeks: int = 14, name: str = "Invented Half", **inputs) -> Settings:
    return settings_for(ATHLETE, RunPlan(template=template, **inputs), START, sunday(weeks), name=name)


def plan(plan_id: str, kind: PlanKind, settings: Settings | None = None, **more) -> Plan:
    return plans.from_settings(plan_id, settings or running(), kind=kind, **more)


@pytest.fixture
def every_kind(monkeypatch):
    """Cycling and swimming plans can be added, as they will be once their catalogues exist."""
    monkeypatch.setattr(plans, "BUILT", tuple(PlanKind))


def trio() -> list[Plan]:
    """A running plan first, then a "cycling" and a "swimming" plan with later goals."""
    found = plans.add([], plan("plan-1", PlanKind.RUNNING))
    found = plans.add(found, plan("plan-2", PlanKind.CYCLING, running("half-marathon", 16, "Invented Ride")))
    return plans.add(found, plan("plan-3", PlanKind.SWIMMING, running("half-marathon", 12, "Invented Swim")))


def priorities(found: list[Plan]) -> dict[str, tuple[str, str]]:
    return {p.id: (p.status.value, p.priority.value) for p in found}


# --- Priorities ----------------------------------------------------------------------------------------------------


def test_the_first_plan_is_the_primary_and_the_next_secondary(every_kind):
    one = plans.add([], plan(plans.next_id([]), PlanKind.RUNNING))
    assert [(p.id, p.priority, p.status) for p in one] == [(FIRST_PLAN, Priority.PRIMARY, Status.ACTIVE)]
    two = plans.add(one, plan(plans.next_id(one), PlanKind.CYCLING))
    assert priorities(two) == {"plan-1": ("active", "primary"), "plan-2": ("active", "secondary")}
    assert plans.primary_of(two).id == "plan-1" and [p.id for p in plans.active(two)] == ["plan-1", "plan-2"]


def test_a_new_plan_is_primary_when_it_asks_to_be(every_kind):
    one = plans.add([], plan("plan-1", PlanKind.RUNNING))
    two = plans.add(one, plan("plan-2", PlanKind.CYCLING), primary=True)
    assert priorities(two) == {"plan-1": ("active", "secondary"), "plan-2": ("active", "primary")}
    assert [p.id for p in plans.active(two)] == ["plan-2", "plan-1"]


def test_a_new_plan_is_primary_when_no_other_is_active(every_kind):
    paused = plans.pause(plans.add([], plan("plan-1", PlanKind.RUNNING)), "plan-1", TODAY)
    assert plans.primary_of(paused) is None
    two = plans.add(paused, plan("plan-2", PlanKind.CYCLING))
    assert priorities(two) == {"plan-1": ("paused", "secondary"), "plan-2": ("active", "primary")}


def test_ids_are_never_used_twice(every_kind):
    found = plans.end(trio(), "plan-3", TODAY)
    assert plans.next_id(found) == "plan-4"
    with pytest.raises(Refused, match="already there"):
        plans.add(found, plan("plan-2", PlanKind.SWIMMING))
    with pytest.raises(ValueError):
        Plan(id="plan/2", kind=PlanKind.RUNNING)  # a session's id names its plan before a "/"


def test_pausing_or_ending_the_primary_makes_the_plan_whose_goal_comes_first_the_primary(every_kind):
    found = trio()
    # The swimming plan's day comes before the cycling plan's.
    for change in (plans.pause, plans.end):
        after = change(found, "plan-1", TODAY)
        assert priorities(after)["plan-3"] == ("active", "primary")
        assert priorities(after)["plan-2"] == ("active", "secondary")
        assert priorities(after)["plan-1"][1] == "secondary"


def test_an_open_ended_plan_comes_after_every_plan_with_a_day(every_kind):
    habit = plan("plan-2", PlanKind.CYCLING, running("base-building", 6, "Invented Base"), open_ended=True)
    found = plans.add(plans.add([], plan("plan-1", PlanKind.RUNNING)), habit)
    found = plans.add(found, plan("plan-3", PlanKind.SWIMMING, running("marathon", 20, "Invented Swim")))
    # Its planned weeks end first, but it has no day of its own.
    assert habit.last_day < plans.find(found, "plan-3").last_day and habit.end is None
    assert plans.primary_of(plans.pause(found, "plan-1", TODAY)).id == "plan-3"


def test_the_only_active_plan_cannot_be_secondary(every_kind):
    one = plans.add([], plan("plan-1", PlanKind.RUNNING))
    with pytest.raises(Refused, match="only active plan"):
        plans.make_secondary(one, "plan-1")
    found = plans.pause(trio(), "plan-2", TODAY)
    found = plans.pause(found, "plan-3", TODAY)
    with pytest.raises(Refused, match="only active plan"):
        plans.make_secondary(found, "plan-1")


def test_making_a_plan_primary_or_secondary(every_kind):
    found = plans.make_primary(trio(), "plan-2")
    assert [p.id for p in found if p.primary] == ["plan-2"]
    # Made secondary, the other plan whose goal comes first is the primary; a secondary plan made secondary stays.
    assert [p.id for p in plans.make_secondary(found, "plan-2") if p.primary] == ["plan-3"]
    assert plans.make_secondary(found, "plan-1") == found
    with pytest.raises(Refused, match="only an active plan"):
        plans.make_primary(plans.pause(found, "plan-1", TODAY), "plan-1")


def test_a_resumed_plan_is_secondary_beside_an_active_one_and_primary_alone(every_kind):
    found = plans.pause(trio(), "plan-1", TODAY)
    again = plans.resume(found, "plan-1")
    assert priorities(again)["plan-1"] == ("active", "secondary") and plans.find(again, "plan-1").paused_on is None
    assert plans.primary_of(again).id == "plan-3"
    alone = plans.pause(plans.add([], plan("plan-1", PlanKind.RUNNING)), "plan-1", TODAY)
    assert priorities(plans.resume(alone, "plan-1")) == {"plan-1": ("active", "primary")}
    with pytest.raises(Refused, match="isn't paused"):
        plans.resume(trio(), "plan-2")


def test_exactly_one_active_plan_is_primary_whatever_is_done(every_kind):
    rng = random.Random(7)
    found = trio()
    for _ in range(300):
        target = rng.choice(found).id
        step = rng.choice(["pause", "resume", "end", "primary", "secondary", "add"])
        try:
            if step == "pause":
                found = plans.pause(found, target, TODAY)
            elif step == "resume":
                found = plans.resume(found, target)
            elif step == "end":
                found = plans.end(found, target, TODAY)
            elif step == "primary":
                found = plans.make_primary(found, target)
            elif step == "secondary":
                found = plans.make_secondary(found, target)
            else:
                kind = rng.choice([PlanKind.RUNNING, PlanKind.CYCLING, PlanKind.SWIMMING])
                found = plans.add(found, plan(plans.next_id(found), kind), primary=rng.random() < 0.3)
        except Refused:
            pass
        live = [p for p in found if p.active]
        assert sum(p.primary for p in live) == (1 if live else 0), step
        assert not any(p.primary for p in found if not p.active), step
        # No sport is planned twice.
        held = [s for p in found if p.status is not Status.ENDED for s in p.sports]
        assert len(held) == len(set(held)), step


# --- One plan for each sport ---------------------------------------------------------------------------------------


def test_two_plans_of_one_sport_are_refused_never_merged(every_kind):
    one = plans.add([], plan("plan-1", PlanKind.RUNNING, name="Harbour 10K"))
    with pytest.raises(Refused) as refused:
        plans.add(one, plan("plan-2", PlanKind.RUNNING))
    assert str(refused.value) == "Harbour 10K already plans your running. Change that plan, or end it first."
    assert plans.refusal(one, plan("plan-2", PlanKind.CYCLING)) is None


def test_a_paused_plan_still_holds_its_sport_and_an_ended_one_gives_it_back(every_kind):
    one = plans.add([], plan("plan-1", PlanKind.RUNNING, name="Harbour 10K"))
    paused = plans.pause(one, "plan-1", TODAY)
    with pytest.raises(Refused) as refused:
        plans.add(paused, plan("plan-2", PlanKind.RUNNING))
    assert str(refused.value) == (
        "Harbour 10K still plans your running while it is paused: resume or end it before adding another running plan."
    )
    ended = plans.end(paused, "plan-1", TODAY)
    two = plans.add(ended, plan("plan-2", PlanKind.RUNNING))
    assert priorities(two) == {"plan-1": ("ended", "secondary"), "plan-2": ("active", "primary")}


def test_a_triathlon_stands_alone(every_kind):
    triathlon = plans.add([], plans.from_settings("plan-1", ATHLETE))
    assert triathlon[0].kind is PlanKind.TRIATHLON and triathlon[0].sports == ("swim", "bike", "run")
    for kind in (PlanKind.RUNNING, PlanKind.CYCLING, PlanKind.SWIMMING):
        with pytest.raises(Refused) as refused:
            plans.add(triathlon, plan("plan-2", kind))
        said = str(refused.value)
        assert said.startswith("Half Ironman already plans your swimming, cycling and running.")
        # Its event goes into the triathlon as a race on the way.
        assert "Add it as a race on the way" in said
    with pytest.raises(Refused, match="a triathlon plan covers swimming, cycling and running"):
        plans.add(plans.add([], plan("plan-1", PlanKind.SWIMMING)), plans.from_settings("plan-2", ATHLETE))
    # A single-sport plan may be the only plan.
    assert priorities(plans.add([], plan("plan-1", PlanKind.RUNNING))) == {"plan-1": ("active", "primary")}


def test_only_triathlon_and_running_plans_can_be_made_today():
    assert plans.BUILT == (PlanKind.TRIATHLON, PlanKind.RUNNING)
    with pytest.raises(Refused, match="Cycling plans aren't here yet"):
        plans.add([], plan("plan-1", PlanKind.CYCLING))
    # A stored plan of a type built later needs no migration: it loads, and names its sport.
    stored = plan("plan-1", PlanKind.SWIMMING).model_dump_json()
    assert Plan.model_validate_json(stored).sports == ("swim",)


# --- Ending is final -----------------------------------------------------------------------------------------------


def test_ending_is_final(every_kind):
    found = plans.end(trio(), "plan-2", TODAY)
    ended = plans.find(found, "plan-2")
    assert (ended.status, ended.ended_on, ended.stopped_on) == (Status.ENDED, TODAY, TODAY)
    for change in (
        lambda: plans.resume(found, "plan-2"),
        lambda: plans.pause(found, "plan-2", TODAY),
        lambda: plans.end(found, "plan-2", TODAY),
        lambda: plans.make_primary(found, "plan-2"),
    ):
        with pytest.raises(Refused, match="ended"):
            change()
    # Its name is the one thing that still changes; what it planned stays.
    renamed = plans.find(plans.rename(found, "plan-2", "  Spring rides "), "plan-2")
    assert renamed.label == "Spring rides" and renamed.own == ended.own
    with pytest.raises(Refused, match="isn't there"):
        plans.end(found, "plan-9", TODAY)


def test_a_paused_plan_ends_from_the_day_it_was_paused(every_kind):
    paused = plans.pause(trio(), "plan-2", TODAY)
    assert plans.find(paused, "plan-2").stopped_on == TODAY
    ended = plans.end(paused, "plan-2", TODAY + timedelta(days=20))
    assert plans.find(ended, "plan-2").ended_on == TODAY and plans.find(ended, "plan-2").paused_on is None


# --- A plan's settings ---------------------------------------------------------------------------------------------


def test_a_plan_gives_the_settings_its_weeks_are_built_from():
    settings = running(name="Harbour Half").model_copy(update={"training_curve": TrainingCurve.GENTLE})
    made = plans.from_settings("plan-1", settings)
    assert (made.kind, made.label, made.start, made.end, made.curve) == (
        PlanKind.RUNNING,
        "Harbour Half",
        START,
        sunday(14),
        TrainingCurve.GENTLE,
    )
    # Its own fields over any plan's settings give its settings back: the athlete's part is the same in all.
    other = Settings(max_hours=10, min_hours=6, race_name="Another race", race_date=date(2028, 6, 1))
    built = plans.settings_of(made, other)
    assert built == settings.model_copy(update={"run_threshold_s_per_km": other.run_threshold_s_per_km})
    assert plans.own_of(built) == made.own
    # The athlete's own settings stay the athlete's.
    lighter = other.model_copy(update={"strength_sessions": 1, "ftp_w": 250})
    assert plans.settings_of(made, lighter).strength_sessions == 1 and plans.settings_of(made, lighter).ftp_w == 250
    assert plans.settings_of(made, lighter).race_name == "Harbour Half"


def test_every_plan_field_is_a_setting_and_the_default_curve_is_standard():
    assert set(plans.PLAN_FIELDS) <= set(Settings.model_fields)
    # A plan stored before a field existed reads it at its default.
    made = plans.from_settings("plan-1", ATHLETE)
    old = made.model_copy(update={"own": {k: v for k, v in made.own.items() if k != "training_curve"}})
    assert old.curve is TrainingCurve.STANDARD
    assert plans.settings_of(old, ATHLETE).training_curve is TrainingCurve.STANDARD


def test_a_plan_follows_its_settings():
    made = plans.from_settings("plan-1", ATHLETE)
    later = plans.with_settings(made, running(name="Harbour Half"))
    assert (later.kind, later.label, later.id) == (PlanKind.RUNNING, "Harbour Half", "plan-1")
    # A type the settings don't tell apart keeps its name.
    ride = plan("plan-2", PlanKind.CYCLING)
    assert plans.with_settings(ride, running(name="Other")).kind is PlanKind.CYCLING


# --- The weekly hours, shared --------------------------------------------------------------------------------------


def pair(second: Settings, athlete: Settings = ATHLETE, first: Settings | None = None) -> list[Plan]:
    """A "cycling" plan first (a running plan's settings under that name) and a running plan after it."""
    return [
        plan("plan-1", PlanKind.CYCLING, first or running("half-marathon", 16, "Invented Ride")),
        plan("plan-2", PlanKind.RUNNING, second).model_copy(update={"priority": Priority.SECONDARY}),
    ]


def test_the_primary_plan_is_sized_alone_and_the_secondary_in_what_is_left():
    athlete = plans.settings_of(pair(running())[0], ATHLETE.model_copy(update={"max_hours": 7.0, "min_hours": 3.0}))
    found = pair(running("marathon", 16, "Invented Marathon"), athlete)
    sized = plans.all_settings(found, athlete)
    # The primary plan's settings are the stored ones, untouched.
    assert sized["plan-1"] is athlete and athlete.hours_left is None
    first = max(w.hours for w in season(athlete))
    alone = plans.settings_of(found[1], athlete)
    assert sized["plan-2"].hours_left == pytest.approx(7.0 - first, abs=0.01)
    # The marathon plan alone would peak above what is left; beside the first plan it peaks at what is left.
    most_alone = max(w.hours for w in season(alone))
    most = max(w.hours for w in season(sized["plan-2"]))
    assert most_alone > 7.0 - first >= most > 0.8 * (7.0 - first)
    # Together they stay inside the athlete's hours in every week, and the secondary still builds week on week.
    ours = {w.start: w.hours for w in season(athlete)}
    for week in season(sized["plan-2"]):
        assert week.hours + ours.get(week.start, 0.0) <= 7.0 + 0.01, week.start
    hours = [w.hours for w in season(sized["plan-2"])]
    assert hours[0] < max(hours) and hours.index(max(hours)) >= len(hours) // 2
    # Only its hours differ from the plan alone.
    hours_only = {"hours_left", "max_hours", "min_hours"}
    assert sized["plan-2"].model_dump(exclude=hours_only) == alone.model_dump(exclude=hours_only)


def test_a_plan_with_room_is_as_it_would_be_alone():
    athlete = plans.settings_of(pair(running())[0], ATHLETE.model_copy(update={"max_hours": 14.0}))
    found = pair(running(), athlete)
    sized = plans.all_settings(found, athlete)
    alone = plans.settings_of(found[1], athlete)
    assert [w.hours for w in season(sized["plan-2"])] == [w.hours for w in season(alone)]
    plans.check_room(found, athlete)


def test_only_the_weeks_two_plans_share_count():
    athlete = plans.settings_of(pair(running())[0], ATHLETE.model_copy(update={"max_hours": 7.0, "min_hours": 3.0}))
    # The second plan starts after the first one's last week.
    begins = sunday(16) + timedelta(days=1)
    after = settings_for(athlete, RunPlan(template="marathon"), begins, begins + timedelta(weeks=16, days=-1))
    sized = plans.all_settings(pair(after, athlete), athlete)
    assert sized["plan-2"].hours_left == 7.0


def test_a_plan_sized_by_the_hours_range_gets_a_range_that_ends_at_what_is_left():
    first = running("half-marathon", 16, "Invented Run")
    athlete = plans.settings_of(plans.from_settings("plan-1", first), ATHLETE)
    # A "cycling" plan with a triathlon's settings: sized by the athlete's hours range.
    tri = Settings.model_validate(
        {
            **ATHLETE.model_dump(),
            "race_type": "sprint",
            "race_name": "Invented Ride",
            "race_date": sunday(16),
            "plan_start": START,
        }
    )
    found = [
        plans.from_settings("plan-1", first),
        plan("plan-2", PlanKind.CYCLING, tri).model_copy(update={"priority": Priority.SECONDARY}),
    ]
    sized = plans.all_settings(found, athlete)["plan-2"]
    taken = max(w.hours for w in season(athlete))
    assert sized.max_hours == pytest.approx(10 - taken, abs=0.01) and sized.min_hours <= sized.max_hours
    assert max(w.hours for w in season(sized)) <= 10 - taken + 0.01


def test_a_plan_left_under_half_of_what_it_needs_is_refused():
    athlete = plans.settings_of(pair(running())[0], ATHLETE.model_copy(update={"max_hours": 5.0, "min_hours": 3.0}))
    found = pair(running("marathon", 16, "Invented Marathon"), athlete)
    with pytest.raises(Refused) as refused:
        plans.check_room(found, athlete)
    said = str(refused.value)
    assert said.startswith("Your weeks hold up to 5 h, and beside Invented Ride that leaves ")
    assert "for Invented Marathon, less than half of the" in said and "raise your weekly hours" in said
    # It is never sized under an hour a week, whatever is left.
    assert plans.all_settings(found, athlete)["plan-2"].hours_left >= plans.LEAST_HOURS
    # The primary plan is never refused for room, nor a plan that isn't active.
    plans.check_room(found[:1], athlete)
    plans.check_room([found[0], found[1].model_copy(update={"status": Status.PAUSED})], athlete)


# --- The plans of a week -------------------------------------------------------------------------------------------


def test_the_plans_a_week_is_solved_over(every_kind):
    found = trio()
    sized = plans.all_settings(found, plans.settings_of(found[0], ATHLETE))
    monday = START + timedelta(weeks=5)
    week = plans.in_week(found, sized, monday)
    # A week never solved is the primary plan's own; the others follow in the order they were made.
    assert [p.plan_id for p in week.parts] == ["plan-1", "plan-2", "plan-3"] and week.primary == "" and week.trains
    assert all(p.week.start == monday and p.until is None for p in week.parts)
    # A stored week keeps its own plan when another becomes the primary: only who comes first changes.
    swapped = plans.make_primary(found, "plan-3")
    sized = plans.all_settings(swapped, plans.settings_of(swapped[2], ATHLETE))
    week = plans.in_week(swapped, sized, monday, own="plan-1")
    assert [p.plan_id for p in week.parts] == ["plan-1", "plan-3", "plan-2"] and week.primary == "plan-3"
    # After the swimming plan's last week, the week holds the other two.
    late = plans.in_week(swapped, sized, START + timedelta(weeks=13))
    assert [p.plan_id for p in late.parts] == ["plan-1", "plan-2"]
    assert plans.in_week(swapped, sized, START + timedelta(weeks=40)).parts == []


def test_a_plan_that_stopped_stays_in_the_week_it_stopped_in(every_kind):
    monday = START + timedelta(weeks=5)
    found = plans.pause(trio(), "plan-2", monday + timedelta(days=3))
    sized = plans.all_settings(found, plans.settings_of(found[0], ATHLETE))
    week = plans.in_week(found, sized, monday, own="plan-1")
    assert {p.plan_id: p.until for p in week.parts} == {"plan-1": None, "plan-3": None, "plan-2": 3}
    # The week after, it is in no week; the one before is as it was.
    following = plans.in_week(found, sized, monday + timedelta(days=7), own="plan-1")
    assert [p.plan_id for p in following.parts] == ["plan-1", "plan-3"]
    # A week that is the stopped plan's own keeps it, for its strength, while another plan trains.
    mine = plans.in_week(found, sized, monday + timedelta(days=7), own="plan-2")
    assert [(p.plan_id, p.until) for p in mine.parts] == [("plan-2", 0), ("plan-1", None), ("plan-3", None)]
    assert mine.primary == "plan-1" and mine.trains


def test_a_week_every_plan_left_holds_no_plan(every_kind):
    monday = START + timedelta(weeks=5)
    alone = plans.pause(plans.add([], plan("plan-1", PlanKind.RUNNING)), "plan-1", monday + timedelta(days=2))
    sized = plans.all_settings(alone, ATHLETE)
    stopped_in = plans.in_week(alone, sized, monday, own="plan-1")
    assert [(p.plan_id, p.until) for p in stopped_in.parts] == [("plan-1", 2)] and stopped_in.trains
    after = plans.in_week(alone, sized, monday + timedelta(days=7), own="plan-1")
    assert not after.trains
    # Paused on a Monday, the week it paused in holds none of its sessions, but is still its week.
    on_monday = plans.pause(plans.add([], plan("plan-1", PlanKind.RUNNING)), "plan-1", monday)
    assert plans.in_week(on_monday, sized, monday, own="plan-1").trains


def test_a_stored_week_keeps_its_own_plan_when_that_plan_has_no_week_there_any_more(every_kind):
    found = trio()
    monday = START + timedelta(weeks=13)  # the running plan's last week, and its own once solved
    # The running plan's last day moves two weeks earlier: it has no week here now.
    shorter = [plans.with_settings(p, running("half-marathon", 12)) if p.id == "plan-1" else p for p in found]
    sized = plans.all_settings(shorter, plans.settings_of(shorter[0], ATHLETE))
    assert plans.week_of(sized["plan-1"], monday) is None
    week = plans.in_week(shorter, sized, monday, own="plan-1")
    # It stays the week's own, with nothing in it from Monday on, so the other plan's sessions keep their ids.
    assert [(p.plan_id, p.until) for p in week.parts] == [("plan-1", 0), ("plan-2", None)]
    assert week.primary == "plan-2" and week.trains and week.parts[0].week == week.parts[1].week
    # A week never solved there is the other plan's own.
    assert [p.plan_id for p in plans.in_week(shorter, sized, monday).parts] == ["plan-2"]


def resumed(found: list[Plan], plan_id: str, paused: date, back: date) -> list[Plan]:
    """The plan paused on ``paused`` and resumed on ``back``, its weeks started over from that day."""
    was = plans.find(found, plan_id)
    again = settings_for(ATHLETE, RunPlan(template="half-marathon"), back, was.last_day, name=was.label)
    stopped = plans.find(plans.pause(found, plan_id, paused), plan_id)
    return [
        plans.restarted(p, again, stopped.paused_on) if p.id == plan_id else p
        for p in plans.resume(plans.pause(found, plan_id, paused), plan_id)
    ]


def test_a_plan_resumed_in_the_week_it_paused_in_keeps_what_it_had_under_its_own_ids(every_kind):
    monday = START + timedelta(weeks=2)
    friday = monday + timedelta(days=4)
    found = resumed(trio(), "plan-2", friday, friday)
    again = plans.find(found, "plan-2")
    assert again.start == friday and again.earlier[0][plans.STOPPED_ON] == friday.isoformat()
    sized = plans.all_settings(found, plans.settings_of(found[0], ATHLETE))
    week = plans.in_week(found, sized, monday, own="plan-1")
    # What it had before Friday stands under the plan's id; its sessions from Friday on can't collide with them.
    assert {p.plan_id: p.until for p in week.parts} == {"plan-1": None, "plan-2": 4, "plan-2~1": None, "plan-3": None}
    assert plans.plan_of("plan-2~1") == "plan-2" == plans.plan_of("plan-2")
    old, new = (next(p for p in week.parts if p.plan_id == key) for key in ("plan-2", "plan-2~1"))
    assert old.settings.plan_start == START and new.settings.plan_start == friday and new.week.days == 3
    # The weeks before are as it had them, as they stood; the weeks after are the plan's, under its id alone.
    before = plans.in_week(found, sized, monday - timedelta(days=7), own="plan-1")
    assert {p.plan_id: p.until for p in before.parts} == {"plan-1": None, "plan-2": 7, "plan-3": None}
    after = plans.in_week(found, sized, monday + timedelta(days=7), own="plan-1")
    assert {p.plan_id: p.until for p in after.parts} == {"plan-1": None, "plan-2": None, "plan-3": None}
    # Paused again the same week, both stand; resumed in a later week, that week is the plan's under its id.
    twice = plans.pause(found, "plan-2", friday + timedelta(days=1))
    assert {p.plan_id: p.until for p in plans.in_week(twice, sized, monday, own="plan-1").parts}["plan-2~1"] == 5
    later = resumed(trio(), "plan-2", friday, friday + timedelta(days=11))
    sized = plans.all_settings(later, plans.settings_of(later[0], ATHLETE))
    assert {p.plan_id: p.until for p in plans.in_week(later, sized, monday, own="plan-1").parts}["plan-2"] == 4
    week = plans.in_week(later, sized, monday + timedelta(days=14), own="plan-1")
    assert {p.plan_id: p.until for p in week.parts} == {"plan-1": None, "plan-2": None, "plan-3": None}
    # The week it resumed in is the plan's own when it is the only plan: never a key that isn't a plan's id.
    only = resumed(plans.add([], plan("plan-1", PlanKind.RUNNING, running(weeks=16))), "plan-1", friday, friday)
    alone = plans.in_week(only, plans.all_settings(only, plans.settings_of(only[0], ATHLETE)), monday)
    assert [(p.plan_id, p.until) for p in alone.parts] == [("plan-1", 4), ("plan-1~1", None)]
    assert alone.primary == "plan-1~1"


def test_a_plans_id_never_holds_what_marks_a_plan_started_over():
    for bad in ("plan-2~1", "plan-2/1", "plan-", "race-1"):
        with pytest.raises(ValueError):
            Plan(id=bad, kind=PlanKind.RUNNING)


def test_a_plan_planned_ahead_again_takes_over_from_the_monday_it_starts_over_on(every_kind):
    was = plan("plan-1", PlanKind.RUNNING, running("base-building", 20), open_ended=True)
    again = START + timedelta(weeks=8)
    rolled = [plans.restarted(was, running("base-building", 20).model_copy(update={"plan_start": again}))]
    assert plans.STOPPED_ON not in rolled[0].earlier[0]
    sized = plans.all_settings(rolled, plans.settings_of(rolled[0], ATHLETE))
    assert [(p.plan_id, p.until) for p in plans.in_week(rolled, sized, again, own="plan-1").parts] == [("plan-1", None)]
    before = plans.in_week(rolled, sized, again - timedelta(days=7), own="plan-1")
    assert [(p.plan_id, p.until) for p in before.parts] == [("plan-1", 7)]


def test_a_plan_left_under_an_hour_is_refused_though_it_is_half_of_what_it_needs():
    small = ATHLETE.model_copy(update={"max_hours": 3.1, "min_hours": 3.0})
    first = settings_for(small, RunPlan(template="base-building"), START, sunday(8), name="Invented Base")
    athlete = plans.settings_of(plans.from_settings("plan-1", first), small)
    second = settings_for(small, RunPlan(template="start-running"), START, sunday(8), name="Invented Start")
    found = pair(second, athlete, first)
    left = plans.hours_left(athlete, [athlete], found[1])
    alone = plans.biggest_week(plans.settings_of(found[1], athlete), START, sunday(8))
    assert plans.LEAST_SHARE * alone <= left < plans.LEAST_HOURS < alone
    with pytest.raises(Refused, match="no plan is planned under 1 h a week"):
        plans.check_room(found, athlete)
    assert plans.room_refusal(found, athlete, only="plan-1") is None


def test_a_plan_sized_by_the_hours_range_has_no_week_over_what_is_left_under_three_hours():
    small = ATHLETE.model_copy(update={"max_hours": 4.5, "min_hours": 3.0})
    first = settings_for(small, RunPlan(template="5k-10k"), START, sunday(8), name="Invented 10K")
    athlete = plans.settings_of(plans.from_settings("plan-1", first), small)
    tri = Settings.model_validate(
        {
            **small.model_dump(),
            "race_type": "sprint",
            "race_name": "Invented Ride",
            "race_date": sunday(8),
            "plan_start": START,
        }
    )
    found = [
        plans.from_settings("plan-1", first),
        plan("plan-2", PlanKind.CYCLING, tri).model_copy(update={"priority": Priority.SECONDARY}),
    ]
    plans.check_room(found, athlete)  # over half of what it holds alone
    sized = plans.all_settings(found, athlete)["plan-2"]
    left = sized.hours_left
    assert 2.0 < left < 3.0 and sized.max_hours == 3.0  # the range itself can't end under 3 h
    ours = {w.start: w.hours for w in season(athlete)}
    theirs = season(sized)
    assert max(w.hours for w in theirs) == left
    for week in theirs:
        assert week.hours + ours.get(week.start, 0.0) <= 4.5 + 0.01, week.start
    # Alone it is as ever: nothing is held.
    assert max(w.hours for w in season(plans.settings_of(found[1], athlete))) > left


def test_a_sessions_targets_are_read_from_its_own_plans_settings(every_kind):
    from tri_planner.planning.sessions import Intensity, Session, Sport

    def session(sid: str) -> Session:
        return Session(sid, Sport.RUN, "Race-pace repeats", 40, Intensity.HARD)

    first = running().model_copy(update={"goal_seconds": 7200})
    second = running("5k-10k", 8, "Invented 10K").model_copy(update={"goal_seconds": 2520})
    found = plans.add(plans.add([], plan("plan-1", PlanKind.RUNNING, first)), plan("plan-2", PlanKind.CYCLING, second))
    athlete = plans.settings_of(found[0], ATHLETE)
    asked = []
    targets = plans.SessionSettings(found, athlete, "plan-1", lambda monday: asked.append(monday) or "plan-2")
    # A session that names its plan reads that plan's goal; one that names none, the week's own plan's.
    assert targets.of(session("plan-2/run-2")).goal_seconds == 2520
    assert targets.of(session("plan-2~1/run-2")).goal_seconds == 2520
    assert targets.of(session("run-2")) is athlete and targets.of(session("run-2"), "plan-2").goal_seconds == 2520
    assert targets.of(session("run-2"), "plan-2").race_name == "Invented 10K"
    # A stored week is asked for its own plan once.
    assert targets.on(START, session("run-2")).goal_seconds == 2520 and targets.on(START, session("run-3"))
    assert asked == [START]
    # On top of a week's own settings, only the plan's fields differ.
    base = athlete.model_copy(update={"changeover_minutes": 25})
    mine = targets.of(session("plan-2/run-2"), base=base)
    assert (mine.changeover_minutes, mine.goal_seconds, mine.hours_left) == (25, 2520, None)
    assert targets.of(session("run-2"), base=base) is base
    # After a swap the stored settings are the other plan's: the first plan's sessions still read their own.
    swapped = plans.make_primary(found, "plan-2")
    theirs = plans.settings_of(swapped[1], ATHLETE)
    targets = plans.SessionSettings(swapped, theirs, "plan-2")
    assert targets.of(session("run-2")).goal_seconds == 7200 and targets.of(session("plan-2/run-2")) is theirs
    # With one plan they are the stored settings themselves, whatever the session.
    one = plans.SessionSettings(found[:1], athlete, "plan-1")
    assert one.of(session("plan-2/run-2")) is athlete and one.on(START, session("run-1")) is athlete


def test_the_next_id_is_past_every_id_used_whatever_plans_are_left():
    found = [plan("plan-1", PlanKind.RUNNING), plan("plan-3", PlanKind.RUNNING)]
    assert plans.next_id(found) == "plan-4" and plans.next_id(found[:1]) == "plan-2" and plans.next_id([]) == "plan-1"
    assert plans.next_id([*found, plan("plan-x", PlanKind.RUNNING)]) == "plan-4"


def small_pair() -> tuple[Settings, list[Plan]]:
    """A 5K plan first and a range-sized plan beside it, in hours that leave the second between 2 and 3 a week."""
    small = ATHLETE.model_copy(update={"max_hours": 4.5, "min_hours": 3.0})
    first = settings_for(small, RunPlan(template="5k-10k"), START, sunday(8), name="Invented 10K")
    athlete = plans.settings_of(plans.from_settings("plan-1", first), small)
    tri = Settings.model_validate(
        {
            **small.model_dump(),
            "race_type": "sprint",
            "race_name": "Invented Ride",
            "race_date": sunday(8),
            "plan_start": START,
        }
    )
    found = [
        plans.from_settings("plan-1", first),
        plan("plan-2", PlanKind.CYCLING, tri).model_copy(update={"priority": Priority.SECONDARY}),
    ]
    return athlete, found


def test_a_held_plan_keeps_its_finished_weeks_and_holds_the_hours_a_week_is_sized_from():
    from tri_planner.core.settings import RacePriority, TuneUpRace
    from tri_planner.planning.plan import keep_finished_weeks

    athlete, found = small_pair()
    alone = plans.settings_of(found[1], athlete)
    left = plans.all_settings(found, athlete)["plan-2"].hours_left
    # Its first two weeks are over, planned while it had the hours to itself: they stay as they were.
    today = START + timedelta(weeks=2, days=1)
    done = [START, START + timedelta(weeks=1)]
    kept = keep_finished_weeks(alone, alone, today, done)
    was = {w.start: w.hours for w in season(alone)}
    assert was[done[1]] > left
    held = plans.settings_of(found[1].model_copy(update={"own": plans.own_of(kept)}), athlete, left)
    weeks = {w.start: w for w in season(held)}
    assert [weeks[m].hours for m in done] == [was[m] for m in done]
    assert max(w.hours for m, w in weeks.items() if m not in done) == left
    # A week with a race on the way is made from its hours without the race (`Week.sized`): those are held too.
    race = TuneUpRace(name="Invented Sprint", day=START + timedelta(weeks=4, days=6), priority=RacePriority.B)
    with_race = found[1].model_copy(update={"own": {**found[1].own, "tune_ups": [race.model_dump(mode="json")]}})
    raced = plans.settings_of(with_race, athlete, left)
    week = next(w for w in season(raced) if w.start == START + timedelta(weeks=4))
    assert week.sized is not None and week.sized <= left and week.hours <= left
    unheld = next(w for w in season(plans.settings_of(with_race, athlete)) if w.start == week.start)
    assert unheld.sized > left


def test_a_plan_already_without_room_is_refused_only_when_it_is_left_with_less():
    athlete, found = small_pair()
    tight = athlete.model_copy(update={"max_hours": 3.5})
    was = plans.room(found, tight)
    left, alone = was["plan-2"]
    assert not plans.has_room(left, alone) and plans.room_refusal(found, tight) is not None
    # Nothing about its room changes (a rename), or it gets more, still short: not refused.
    renamed = [p.model_copy(update={"name": "Another name"}) if p.id == "plan-1" else p for p in found]
    assert plans.room_refusal(renamed, tight, was=was) is None
    more = athlete.model_copy(update={"max_hours": 3.6})
    assert plans.room(found, more)["plan-2"][0] > left and plans.room_refusal(found, more) is not None
    assert plans.room_refusal(found, more, was=was) is None
    # Left with less, it is refused, in the words it always is.
    less = athlete.model_copy(update={"max_hours": 3.2})
    said = plans.room_refusal(found, less, was=was)
    assert said == plans.room_refusal(found, less) and said.startswith("Your weeks hold up to 3.2 h")
    # A plan that had room, or wasn't there to measure, is refused as ever.
    assert plans.room_refusal(found, tight, was=plans.room(found, athlete)) is not None
    assert plans.room_refusal(found, tight, was={}) is not None
    assert plans.has_room(left, left) and plans.room_refusal(found, tight, was={"plan-2": (left, left)}) is not None
    with pytest.raises(Refused):
        plans.check_room(found, tight)


def test_a_plans_room_is_what_the_plans_before_it_leave_not_those_after(every_kind):
    first, second, third = running(), running("5k-10k", 8, "Invented 10K"), running("5k-10k", 8, "Invented 5K")
    found = [
        plans.from_settings("plan-1", first),
        plan("plan-2", PlanKind.CYCLING, second).model_copy(update={"priority": Priority.SECONDARY}),
        plan("plan-3", PlanKind.SWIMMING, third).model_copy(update={"priority": Priority.SECONDARY}),
    ]
    athlete = plans.settings_of(found[0], ATHLETE)
    sized = plans.all_settings(found, athlete)
    measured = plans.room(found, athlete)
    top = max(w.hours for w in season(athlete) if START <= w.start <= sunday(8))
    assert set(measured) == {"plan-2", "plan-3"}
    assert measured["plan-2"][0] == pytest.approx(10 - top) and measured["plan-3"][0] < measured["plan-2"][0]
    assert measured["plan-2"][1] == max(w.hours for w in season(plans.settings_of(found[1], athlete)))
    assert sized["plan-2"].hours_left == pytest.approx(max(measured["plan-2"][0], plans.LEAST_HOURS), abs=0.01)
