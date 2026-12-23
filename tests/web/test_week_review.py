"""The weekly review: `week_review.py` on facts built by hand, and on the pages of an app with synthetic training."""

import re
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_pace_check import Season

from tri_planner.core.settings import BREAK_SPORTS, AdaptationThresholds, BreakKind
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Result, Status, Unplanned, WeekActuals
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import Change, ChangeKind, Rule, WeekEdits
from tri_planner.planning.sessions import Intensity, Phase, Session, Sport, Week
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.replanning import adaptation
from tri_planner.replanning.service import (
    done_by_sport_by_week,
    end_break,
    planned_by_sport,
    start_break,
    week_schedule,
)
from tri_planner.storage.store import HealthDay
from tri_planner.training import load, workout_stats
from tri_planner.training.load import LoadDay
from tri_planner.training.matching import actuals_for
from tri_planner.training.nutrition import LowIntake
from tri_planner.training.readiness import Level
from tri_planner.web.app import create_app
from tri_planner.web.review_view import to_read
from tri_planner.web.week_review import DaysOff, Facts, OnTarget, build

MONDAY = date(2027, 2, 1)
NEXT = MONDAY + timedelta(days=7)


# The review, from facts


def week(start=MONDAY, phase=Phase.BASE, recovery=False, race_week=False, **kw) -> Week:
    return Week((start - date(2027, 1, 4)).days // 7, start, phase, 8.0, recovery, race_week, **kw)


def placed(sid: str, sport: Sport, name: str, day: int, minutes: int = 60, **kw) -> Placement:
    session = Session(sid, sport, name, minutes, kw.pop("intensity", Intensity.HARD), key=kw.pop("key", True), **kw)
    return Placement(session, day, "Morning", time(6, 30), minutes, True, False)


def schedule(*placements, start=MONDAY, fixed=(), dropped=()) -> Schedule:
    return Schedule(start, list(placements), list(fixed), list(dropped), [], 0, True)


RIDE = placed("bike-1", Sport.BIKE, "Long ride", 5, 150, intensity=Intensity.EASY, long=True)
SWIM = placed("swim-3", Sport.SWIM, "Threshold swim (CSS)", 3)
RUN = placed("run-2", Sport.RUN, "Tempo or hills", 1, 50)
DONE = WeekActuals({p.session.id: Result(Status.DONE, p.minutes) for p in (RIDE, SWIM, RUN)}, done_minutes=260)


def facts(**kw) -> Facts:
    """A full base week, all done, with another like it next."""
    now = kw.pop("schedule", schedule(RUN, SWIM, RIDE))
    base = {
        "week": week(),
        "actuals": DONE,
        "edits": WeekEdits(),
        "thresholds": AdaptationThresholds(),
        "planned": planned_by_sport(now),
        "done": {"swim": 60, "bike": 150, "run": 50},
        "before": LoadDay(MONDAY - timedelta(days=1), 0, 50, 52, False),
        "after": LoadDay(NEXT - timedelta(days=1), 0, 53, 60, False),
        "settled": True,
        "next_week": week(NEXT),
        "next_schedule": schedule(RUN, SWIM, RIDE, start=NEXT),
        "next_edits": WeekEdits(),
    }
    return Facts(schedule=now, **{**base, **kw})


def words(review) -> dict[str, str]:
    return {k.name: k.words for k in review.keys}


def test_a_full_week():
    met = {"swim-3": OnTarget("6 of 6 reps on pace", True), "run-2": OnTarget("2 of 6 reps on pace", False, True)}
    r = build(facts(on_target=met))
    assert r.notes == [] and r.stood_out == [] and r.extra == ""
    assert [(k.name, k.when, k.status, k.words) for k in r.keys] == [
        ("Tempo or hills", "Tue", "done", "Done, 2 of 6 reps on pace"),
        ("Threshold swim (CSS)", "Thu", "done", "Done, on target"),
        ("Long ride", "Sat", "done", "Done"),
    ]
    assert [(h.sport, h.done, h.planned) for h in r.hours] == [
        ("swim", "1", "1"),
        ("bike", "2.5", "2.5"),
        ("run", "0.8", "0.8"),
    ]
    assert [(x.name, x.before, x.after) for x in r.load] == [
        ("Fitness", "50", "53"),
        ("Fatigue", "52", "60"),
        ("Form", "−2", "−7"),
    ]


def test_nothing_synced_or_logged_leaves_out_what_it_doesnt_know():
    r = build(facts(actuals=WeekActuals(), done=None, before=None, after=None))
    assert not r.known and r.load == [] and r.stood_out == [] and r.extra == ""
    assert {k.words for k in r.keys} == {"Not logged"} and {k.status for k in r.keys} == {""}
    assert [h.done for h in r.hours] == [None] * 3
    assert r.watch.text == "Nothing stood out in what is known of the week. Carry on as planned."


def test_partly_done_missed_and_skipped_sessions():
    result = {"bike-1": Result(Status.PARTIAL, 70), "swim-3": Result(Status.MISSED), "run-2": Result(Status.DONE, 50)}
    r = build(facts(actuals=WeekActuals(result), skipped=[Session("bike-2", Sport.BIKE, "Sweet spot", 60)]))
    assert words(r) == {
        "Tempo or hills": "Done",
        "Threshold swim (CSS)": "Missed",
        "Long ride": "Partly done, 70 of 150 min",
        "Sweet spot": "Skipped",
    }


def test_key_sessions_that_left_the_week():
    gone = [replace(p.session, id=i) for p, i in ((RUN, "a"), (SWIM, "b"), (RIDE, "c"))]
    edits = WeekEdits(
        changes=[
            Change(rule=Rule.MISSED, kind=ChangeKind.RETRY, reason="Missed.", session="a", weekday=1),
            Change(rule=Rule.READINESS, kind=ChangeKind.POSTPONE, reason="Low.", session="b"),
        ]
    )
    r = build(facts(schedule=schedule(dropped=gone), edits=edits))
    assert [(k.name, k.when, k.words) for k in r.keys] == [
        ("Tempo or hills", "Tue", "Missed"),
        ("Threshold swim (CSS)", "", "Postponed"),
        ("Long ride", "", "Didn't fit the week"),
    ]


def test_extra_training_is_named_and_counted():
    def extra(name, day, sport="bike", minutes=45):
        start = datetime.combine(MONDAY + timedelta(days=day), time(18), UTC)
        return Unplanned(Activity("garmin", name, sport, "x", name, start, minutes * 60.0), day, time(18))

    found = [extra("Evening ride", 2), extra("Parkrun", 5, "run", 30), extra("Jog", 6, "run", 20)]
    r = build(facts(actuals=replace(DONE, unplanned=[*found, extra("Yoga", 1, "other")])))
    assert r.extra == "Includes 1 h 35 that wasn't in the plan: Evening ride (Wed), Parkrun (Sat) and 1 more."


def test_strength_has_its_own_row():
    lift = placed("strength-1", Sport.STRENGTH, "Strength", 0, key=False)
    r = build(facts(schedule=schedule(lift, RIDE), done={"bike": 150, "strength": 60}))
    assert [(h.sport, h.done) for h in r.hours] == [("bike", "2.5"), ("strength", "1")]


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ({"recovery": True}, "A recovery week: fewer hours, on purpose. Fitness can dip a little while form rises."),
        ({"recovery": True, "test": True}, "A recovery and test week: fewer hours, on purpose."),
        ({"test": True}, "A test week."),
        ({"phase": Phase.TAPER}, "A taper week: fewer hours, on purpose, to arrive fresh."),
        ({"race_week": True}, "Race week: little training, on purpose."),
        ({"after_race": True}, "An easy week after the race, on purpose."),
        ({"days": 5}, "The plan started on Wednesday, so the week had 5 days."),
        ({"days": 1}, "The plan started on Sunday, so the week had 1 day."),
    ],
)
def test_a_week_that_holds_less_says_why(kind, said):
    assert build(facts(week=week(**kind))).notes[0].startswith(said)


def test_a_key_session_an_other_activity_took_the_place_of_is_in_the_list():
    club = FixedEvent(5, time(8), 180, FixedKind.ACTIVITY, "Club ride", sport="bike", counts_as="Long ride", long=True)
    key = (5, time(8), "Club ride")
    kw = {"schedule": schedule(RUN, SWIM, fixed=[club]), "key_names": frozenset({"Long ride", "Tempo or hills"})}
    for result, said in (
        (Result(Status.DONE, 175), "Done, as Club ride"),
        (Result(Status.PARTIAL, 60), "Partly done, as Club ride"),
        (Result(None), "Not logged"),
    ):
        r = build(facts(actuals=replace(DONE, fixed={key: result}), **kw))
        assert words(r)["Long ride"] == said
    # One that took the place of an easy session isn't a key session.
    easy = replace(club, counts_as="Easy spin")
    r = build(facts(schedule=schedule(RUN, SWIM, fixed=[easy]), key_names=frozenset({"Long ride"})))
    assert "Easy spin" not in words(r) and "Long ride" not in words(r)


def test_the_race_is_a_key_session_and_its_hours_are_said():
    race = FixedEvent(6, time(8), 300, FixedKind.RACE, "Synthetic 70.3")
    done = WeekActuals(fixed={(6, time(8), "Synthetic 70.3"): Result(Status.DONE, 312)})
    r = build(facts(week=week(race_week=True), schedule=schedule(fixed=[race]), actuals=done))
    assert words(r) == {"Synthetic 70.3": "Done, 5 h 12"}
    assert "The hours done include the race." in r.notes
    assert r.watch.title == "Recovering from the race"
    # Not raced, as far as the watch knows: nothing to recover from.
    r = build(facts(week=week(race_week=True), schedule=schedule(fixed=[race]), actuals=WeekActuals()))
    assert words(r) == {"Synthetic 70.3": "Not logged"} and r.watch.title != "Recovering from the race"


def test_only_what_stood_out_is_said():
    days = [MONDAY + timedelta(days=i) for i in range(7)]
    quiet = facts(bad_nights=days[:1], readiness={days[0]: Level.YELLOW, days[1]: Level.YELLOW, days[2]: Level.GREEN})
    assert build(quiet).stood_out == []
    loud = facts(
        bad_nights=days[1:3],
        readiness={days[0]: Level.RED, days[3]: Level.YELLOW},
        fuelling=LowIntake(days[6], tuple(days), tuple(days[i] for i in (1, 3, 5))),
    )
    assert build(loud).stood_out == [
        "Sleep was short or poor on 2 nights, before Tuesday and Wednesday.",
        "Readiness was red on Monday and yellow on Thursday.",
        "You ate well under what you burned on 3 of the 7 days to Feb 7 (Feb 2, 4 and 6).",
    ]


@pytest.mark.parametrize(
    ("off", "said"),
    [
        (DaysOff(True, (1, 2, 3)), "You were ill from Tuesday to Thursday, so no training was planned then."),
        (DaysOff(True, tuple(range(7))), "You were ill all week, so no training was planned then."),
        (DaysOff(False, (6,), ("running",)), "You were injured on Sunday, so no running was planned then."),
        (DaysOff(True, ()), "A week of easing back in after being ill: less training, on purpose."),
    ],
)
def test_days_off_ill_or_injured_dont_read_as_a_bad_week(off, said):
    assert build(facts(off=[off])).notes[0].startswith(said)


def test_a_week_with_days_off_on_the_page(tmp_path, one_worker):
    one_worker(0)
    store = make(tmp_path, MONDAY).state.store
    store.mark_set_up()
    ill = MONDAY + timedelta(days=2)
    for monday in (MONDAY, NEXT):
        solved(store, monday, MONDAY)
    noon = datetime.combine(ill, time(5), UTC)
    start_break(store, BreakKind.ILL, ill, list(BREAK_SPORTS), ill, noon, later=lambda *a: None)
    for p in store.schedule(MONDAY).placements:
        do(store, p, MONDAY)
    end_break(
        store, NEXT + timedelta(days=1), NEXT + timedelta(days=1), noon + timedelta(days=6), later=lambda *a: None
    )
    with sign_in(TestClient(make(tmp_path, NEXT + timedelta(days=1)))) as c:
        said = section(c.get(f"/week/{MONDAY}").text)
    assert (
        "You were ill from Wednesday to Sunday, so no training was planned then. None of it counts as missed." in said
    )
    assert "Coming back gradually." in said
    assert "Missed" not in said and "Didn't fit" not in said


def off_and_back(tmp_path, kind, sports, first: date, back: date):
    """The app on the Monday after the return week, everything left in the plan done: days off from ``first`` until
    ``back``, both solved as they were said."""
    store = make(tmp_path, MONDAY).state.store
    store.mark_set_up()
    for monday in (MONDAY, NEXT):
        solved(store, monday, MONDAY)
    start_break(store, kind, first, sports, first, datetime.combine(first, time(5), UTC), later=lambda *a: None)
    end_break(store, back, back, datetime.combine(back, time(5), UTC), later=lambda *a: None)
    for monday in (MONDAY, NEXT):
        for p in store.schedule(monday).placements:
            do(store, p, monday)
    return make(tmp_path, NEXT + timedelta(days=7)), store


def test_an_injury_of_one_sport_leaves_the_others_in_the_review(tmp_path, one_worker):
    one_worker(0)
    app, store = off_and_back(tmp_path, BreakKind.INJURED, ["run"], MONDAY, NEXT)
    with sign_in(TestClient(app)) as c:
        said = section(c.get(f"/week/{MONDAY}").text)
    assert "You were injured all week, so no running was planned then. None of it counts as missed." in said
    assert "Bike" in said and "Swim" in said and "Run " not in said
    assert "Coming back gradually." in said and "eases back into running." in said
    assert "Missed" not in said and "Didn't fit" not in said
    left = store.schedule(MONDAY).planned_minutes / 60
    assert f"{left:.1f} of {left:.1f} h done" in said


def test_a_week_of_easing_back_in(tmp_path, one_worker):
    one_worker(0)
    app, store = off_and_back(tmp_path, BreakKind.ILL, list(BREAK_SPORTS), MONDAY, NEXT)
    with sign_in(TestClient(app)) as c:
        said = section(c.get(f"/week/{NEXT}").text)
    assert "A week of easing back in after being ill: less training, on purpose." in said
    assert "Missed" not in said and "Didn't fit" not in said
    left = store.schedule(NEXT).planned_minutes / 60
    assert 0 < left and f"{left:.1f} of {left:.1f} h done" in said


# The one thing to watch: each cause alone, then all at once, taken away one by one in the order that decides.

MISSED = WeekActuals({**DONE.sessions, "bike-1": Result(Status.MISSED)})
NIGHTS = [MONDAY, MONDAY + timedelta(days=3)]
LOW = LowIntake(NEXT - timedelta(days=1), (MONDAY,) * 7, (MONDAY,) * 3)
TIRED = LoadDay(NEXT - timedelta(days=1), 0, 60, 95, False)  # up 10 in the week, form −35
CAUSES = [
    ({"next_week": week(NEXT, race_week=True), "next_off": [DaysOff(True, (0,))]}, "Coming back gradually", "Week 6"),
    ({"next_week": week(NEXT, race_week=True)}, "Arriving fresh", "Week 6 is race week."),
    ({"fuelling": LOW}, "Eating enough", "the Nutrition page has each day's targets."),
    ({"after": TIRED}, "Fatigue", "Form ended the week at −35, under −30."),
    ({"bad_nights": NIGHTS}, "Sleep", "on 2 nights. Start with the night before Tuesday's tempo or hills."),
    ({"readiness": {MONDAY: Level.RED}}, "Readiness", "It was low."),
    ({"after": replace(TIRED, fatigue=60)}, "Building too fast", "Fitness rose 10.0 in 7 days, more than 7."),
    ({"next_week": week(NEXT, recovery=True)}, "Keeping it easy", "Week 6 is a recovery week"),
    ({"actuals": MISSED}, "The long ride", "It is next on Saturday at 6:30: keep that time free first."),
    (
        {"on_target": {"swim-3": OnTarget("2 of 6 reps on pace", False)}},
        "Pacing Thursday's threshold swim (CSS)",
        "One session says little",
    ),
]


@pytest.mark.parametrize(("cause", "title", "text"), CAUSES, ids=[c[1] for c in CAUSES])
def test_each_thing_to_watch(cause, title, text):
    found = build(facts(**cause)).watch
    assert found.title == title and text in found.text


def test_the_most_important_thing_wins():
    for i, (_, title, _) in enumerate(CAUSES):
        together = {}
        for cause, _, _ in reversed(CAUSES[i:]):
            together |= cause
        assert build(facts(**together)).watch.title == title


def test_nothing_is_made_up_when_nothing_stands_out():
    found = build(facts()).watch
    assert (found.title, found.text) == ("Nothing in particular", "Nothing stood out. Carry on as planned.")
    # The plan ends here.
    end = build(facts(next_week=None, next_schedule=None, next_edits=None, actuals=MISSED))
    assert end.watch.title == "Nothing in particular" and end.next_number is None


def test_form_and_fitness_from_a_short_history_are_not_judged():
    r = build(facts(after=TIRED, settled=False))
    assert r.watch.title == "Nothing in particular"
    assert r.load_note.endswith("They count from your first synced workout, so they say little yet.")


def test_a_missed_session_next_week_doesnt_have_isnt_the_thing_to_watch():
    assert build(facts(actuals=MISSED, next_schedule=schedule(RUN))).watch.title == "Nothing in particular"


def test_too_hard_says_to_start_easier():
    off = {"run-2": OnTarget("2 of 6 reps on pace", False, too_hard=True)}
    assert build(facts(on_target=off)).watch.text == (
        "Tuesday's tempo or hills had 2 of 6 reps on pace, mostly harder than asked. "
        "Start at the easy end of the target."
    )


def test_next_weeks_tests():
    test = placed("bike-t", Sport.BIKE, "Bike test", 3, test=True)
    found = build(facts(next_schedule=schedule(test, start=NEXT))).watch
    assert found.title == "The tests"
    assert found.text == "Week 6 tests your bike. Go in rested: your training paces come from it."


def test_what_the_app_already_changed_is_said_unless_undone():
    change = Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="Form is low.", hours=6.0)
    acted = facts(after=TIRED, next_edits=WeekEdits(changes=[change]))
    assert "The app already changed week 6: " in build(acted).watch.text
    undone = WeekEdits(changes=[change.model_copy(update={"undone": True})])
    assert "already changed" not in build(replace(acted, next_edits=undone)).watch.text


# On the pages


def make(tmp_path, today: date):
    moment = datetime.combine(today, time(12), UTC)
    return create_app(tmp_path / "r.db", today=lambda: today, now=lambda: moment, run_jobs=False)


def solved(store, monday: date, today: date) -> Schedule:
    return week_schedule(store, week_for(store.settings(), monday), today)


def do(store, p: Placement, monday: date, minutes: int | None = None, name=None, shift=0) -> None:
    start = datetime.combine(monday + timedelta(days=p.day), p.start, store.settings().zone()) + timedelta(hours=shift)
    sport = Sport.BIKE if p.session.sport is Sport.BRICK else p.session.sport
    a = Activity("garmin", f"{monday}-{p.session.id}-{shift}", sport.value, "x", name or p.session.name, start, 0)
    store.save_activity(replace(a, duration_s=(minutes or p.total_minutes) * 60.0))


@pytest.fixture
def finished(tmp_path, one_worker):
    """The app on the Monday after an ordinary week, both weeks solved on their Mondays and the first all done."""
    one_worker(0)
    store = make(tmp_path, MONDAY).state.store
    monday = next(w.start for w in season(store.settings()) if w.index >= 5 and not (w.recovery or w.test))
    for p in solved(store, monday, monday).placements:
        do(store, p, monday)
    today = monday + timedelta(days=7)
    solved(store, today, today)
    store.mark_set_up()
    app = make(tmp_path, today)
    with sign_in(TestClient(app)) as c:
        yield c, app.state.store, monday


def section(html: str) -> str:
    """The review's text; empty without one."""
    found = re.search(r'<section class="card week-review".*?</section>\s*</div>\s*</section>', html, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", found.group(0))) if found else ""


def test_the_review_is_on_the_finished_week_with_the_apps_figures(finished):
    c, store, monday = finished
    said = section(c.get(f"/week/{monday}").text)
    now = store.schedule(monday)
    actuals = actuals_for(store, now, monday + timedelta(days=7))
    assert f"{actuals.done_minutes / 60:.1f} of {now.planned_minutes / 60:.1f} h done" in said
    done = done_by_sport_by_week(store)[monday]
    season_page = c.get("/season").text
    for sport in ("swim", "bike", "run"):
        hours = f"{done[sport] / 60:.1f}".removesuffix(".0")
        assert f"{sport.capitalize()} {hours} of" in said and hours in season_page
    for p in now.placements:
        assert (p.session.name in said) or not p.session.key
    assert "Fitness" in said and "To watch in week" in said
    assert section(c.get(f"/week/{monday + timedelta(days=7)}").text) == ""  # not over


def test_an_activity_synced_late_counts(finished):
    c, store, monday = finished
    before = section(c.get(f"/week/{monday}").text)
    placements = store.schedule(monday).placements
    p = next(p for p in placements if p.session.sport is Sport.BIKE)
    free = min(set(range(7)) - {q.day for q in placements if q.session.sport in (Sport.BIKE, Sport.BRICK)})
    do(store, replace(p, day=free, start=time(14)), monday, 40, "Late ride", shift=1)
    after = section(c.get(f"/week/{monday}").text)
    assert "Late ride" in after and "Late ride" not in before


def test_today_links_to_it_until_it_is_opened(finished, tmp_path):
    c, store, monday = finished
    link = f'href="/week/{monday}#review"'
    assert link in c.get("/today").text
    c.get(f"/week/{monday - timedelta(days=7)}")  # another week isn't it
    assert link in c.get("/today").text
    c.get(f"/week/{monday}")
    assert link not in c.get("/today").text


def test_todays_link_ends_on_thursday(finished):
    _, store, monday = finished
    assert [i for i in range(7) if to_read(store, monday + timedelta(days=7 + i)) is not None] == [0, 1, 2]


def test_it_changes_nothing_in_the_plan(finished):
    c, store, monday = finished
    weeks = [monday, monday + timedelta(days=7)]
    before = [(store.schedule(m), store.edits(m)) for m in weeks]
    c.get(f"/week/{monday}")
    assert [(store.schedule(m), store.edits(m)) for m in weeks] == before


def test_a_week_without_a_data_source(tmp_path, one_worker):
    one_worker(0)
    store = make(tmp_path, MONDAY).state.store
    now = solved(store, MONDAY, MONDAY)
    store.mark_set_up()
    key = next(p for p in now.placements if p.session.key)
    with sign_in(TestClient(make(tmp_path, NEXT))) as c:
        said = section(c.get(f"/week/{MONDAY}").text)
        assert "h planned" in said and "Nothing synced or logged" in said and "Not logged" in said
        assert "Fitness" not in said and "What stood out" not in said
        r = c.post(f"/session/{MONDAY}/{key.session.id}/log", data={"how": "planned"})
        assert r.status_code == 200
        said = section(c.get(f"/week/{MONDAY}").text)
    assert f"{key.total_minutes / 60:.1f} of {now.planned_minutes / 60:.1f} h done" in said
    assert "From the sessions you logged and the plan for the rest." in said


def test_a_recovery_week_and_a_first_partial_week(tmp_path, one_worker):
    one_worker(0)
    store = make(tmp_path, MONDAY).state.store
    start = date(2027, 1, 6)  # a Wednesday
    store.save_settings(store.settings().model_copy(update={"plan_start": start}))
    weeks = season(store.settings())
    rest = next(w for w in weeks if w.recovery)
    for w in (weeks[0], rest):
        for p in solved(store, w.start, w.start).placements:
            do(store, p, w.start)
    store.mark_set_up()
    with sign_in(TestClient(make(tmp_path, rest.start + timedelta(days=7)))) as c:
        first = section(c.get(f"/week/{weeks[0].start}").text)
        assert "The plan started on Wednesday, so the week had 5 days." in first
        assert "At the end of the week" in first  # nothing before it to compare with
        assert "fewer hours, on purpose" in section(c.get(f"/week/{rest.start}").text)


def test_poor_nights_and_low_readiness_come_from_the_stored_days(finished):
    from tri_planner.training import readiness

    c, store, monday = finished
    for i in range(60):
        day = monday + timedelta(days=6 - i)
        short = i in (1, 2, 3)
        hours = 3 if short else 7.5
        store.save_health(HealthDay("garmin", day, (58.0, 66.0)[i % 2], int(hours * 3600), 80, 50, 80, 20))
    readiness.refresh(store, monday, monday + timedelta(days=6))
    said = section(c.get(f"/week/{monday}").text)
    assert "Sleep was short or poor on 3 nights, before Thursday, Friday and Saturday." in said
    assert "Sleep. It was short or poor on 3 nights." in said


# On target, without reading a recording for the page


def test_the_page_never_opens_a_recording(tmp_path, monkeypatch):
    plan = Season(tmp_path)
    monday, day = date(2027, 1, 18), date(2027, 1, 19)
    plan.add(day, Sport.SWIM, 0)
    plan.store.mark_set_up()

    def page() -> str:
        with monkeypatch.context() as m, plan.client() as c:
            m.setattr(type(plan.store), "activity_fit", lambda *a: pytest.fail("read a file for a page"))
            return section(c.get(f"/week/{monday}").text)

    said = page()
    assert "Done" in said and "on target" not in said
    assert "Still reading your recordings." in said and "Fatigue" not in said
    # Once the background jobs have read it.
    workout_stats.read_laps_job(plan.store).run()
    load.read_fits_job(plan.store).run()
    said = page()
    assert "Done, on target" in said and "Still reading" not in said and "Fatigue" in said


def test_the_laps_job_goes_past_a_recording_it_cannot_read(tmp_path, monkeypatch):
    plan = Season(tmp_path)
    for day in (date(2027, 1, 12), date(2027, 1, 19)):
        plan.add(day, Sport.SWIM, 0)
    real = workout_stats.recorded_laps

    def odd(store, activity):
        if activity.source_id.endswith("19"):
            raise ValueError("odd")
        return real(store, activity)

    monkeypatch.setattr(workout_stats, "recorded_laps", odd)
    job = workout_stats.read_laps_job(plan.store)
    assert job.active()
    job.run()
    assert not job.active()
    assert plan.store.activity_laps("garmin", "swim-2027-01-19") == []
    assert plan.store.activity_laps("garmin", "swim-2027-01-12")


def test_the_reviews_changes_are_the_week_pages():
    rows = [adaptation.Row("i-x", f"Change {i}", "Why.", None) for i in range(5)]
    r = build(facts(changes=rows))
    assert r.changes == rows[:3] and r.more_changes == 2
