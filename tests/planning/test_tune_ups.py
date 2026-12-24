"""Races on the way to the main one (docs/training-science.md, "Races on the way"; synthetic data only): a B race's
lighter days, a C race trained through, the warnings, and everything that counts a race's own time."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in
from test_settings_rejected import page_form

from tri_planner.core.settings import (
    ActivityIntensity,
    ActivityTime,
    OtherActivity,
    Settings,
    TrainingBreak,
    TuneUpRace,
)
from tri_planner.planning import tune_ups
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Status
from tri_planner.planning.plan import season
from tri_planner.planning.planned_load import race_tss
from tri_planner.planning.planner import WeekEdits, day_before, plan_week, stand_ins, week_sessions
from tri_planner.planning.sessions import Intensity, Phase, Sport, monday_of
from tri_planner.planning.week_types import FixedKind
from tri_planner.replanning.adaptation import carried_tests
from tri_planner.replanning.service import next_season, solve_week, weeks_to_replan
from tri_planner.storage.store import Store
from tri_planner.training import load, nutrition, threshold_tests
from tri_planner.training.matching import actuals_for, match_week
from tri_planner.web import week_phone
from tri_planner.web.app import create_app

BASE = Settings()
WEEKS = season(BASE)
SPRINT, OLYMPIC, HALF = {"type": "sprint"}, {"type": "olympic"}, {"type": "70.3"}


def km(sport: str, far: float) -> dict:
    return {"type": sport, "legs_km": {sport: far}}


TEN_K = km("run", 10)


def race(day: date, priority: str = "B", kind: dict = SPRINT, name: str = "Spring race", **more) -> TuneUpRace:
    return TuneUpRace(id=f"race-{day}", name=name, day=day, priority=priority, **kind, **more)


def with_races(*races: TuneUpRace, base: Settings = BASE, **update) -> Settings:
    return Settings.model_validate(base.model_dump() | {"tune_ups": [r.model_dump() for r in races]} | update)


def week_of(settings: Settings, day: date):
    return next(w for w in season(settings) if w.start == monday_of(day))


def planned_sessions(settings: Settings, week):
    return week_sessions(settings, week, WeekEdits())


def build_week():
    """A plain Build week: no test, no recovery, with plain weeks on both sides."""
    for a, w, b in zip(WEEKS, WEEKS[1:], WEEKS[2:], strict=False):
        if all(x.phase is Phase.BUILD and not x.test and not x.recovery for x in (a, w, b)):
            return w
    raise AssertionError("no plain Build week")


def solve_around(settings: Settings, day: date, weeks: int = 1):
    """The race's week and those beside it, solved in order and checked against every hard rule."""
    out, previous = {}, None
    for w in season(settings):
        if abs((w.start - monday_of(day)).days) > 7 * weeks or w.race_week:
            continue
        s = plan_week(settings, w, previous_week=previous)
        assert_hard_rules(settings, s, day_before(previous, settings.changeover_minutes))
        out[w.start] = previous = s
    return out


# The season stays


def test_the_main_races_phases_and_test_weeks_never_move():
    kinds = [("B", SPRINT), ("B", HALF), ("C", OLYMPIC), ("B", km("run", 10)), ("C", km("bike", 130))]
    for i, w in enumerate(WEEKS[1:-1]):
        priority, kind = kinds[i % len(kinds)]
        s = with_races(race(w.start + timedelta(days=5 + i % 2), priority, kind))
        for old, new in zip(WEEKS, season(s), strict=True):
            assert (new.start, new.phase, new.test, new.recovery) == (old.start, old.phase, old.test, old.recovery)
            assert (new.longest_ride, new.longest_run) == (old.longest_ride, old.longest_run)
            reached = abs((new.start - w.start).days) <= 7 and priority == "B"
            assert new.hours == old.hours or reached, f"{kind} in week {w.number} changes week {old.number}'s hours"


def test_a_c_race_changes_no_weeks_hours():
    s = with_races(race(build_week().start + timedelta(days=6), "C", OLYMPIC))
    assert season(s) == WEEKS


def test_settings_saved_before_have_no_races_and_plan_the_same():
    old = BASE.model_dump(mode="json")
    del old["tune_ups"]
    s = Settings.model_validate(old)
    assert s.tune_ups == [] and season(s) == WEEKS
    w = build_week()
    assert planned_sessions(s, w) == planned_sessions(BASE, w)
    assert tune_ups.light_days(s, w.start) == {} and planned_sessions(s, w)


# A B race


def test_a_b_race_in_build_has_lighter_days_before_and_after():
    w = build_week()
    sunday = w.start + timedelta(days=6)
    s = with_races(race(sunday, "B", OLYMPIC))
    assert tune_ups.around(s, s.tune_ups[0]) == (3, 3)
    solved = solve_around(s, sunday)
    schedule = solved[w.start]
    (event,) = [f for f in schedule.fixed if f.race]
    assert (event.day, event.kind, event.race_words) == (6, FixedKind.ACTIVITY, "B race")
    assert not [p for p in schedule.placements if p.day == 6]
    light = [p for p in schedule.placements if p.day in (3, 4, 5) and p.session.endurance]
    assert all(p.session.intensity is Intensity.EASY and p.total_minutes <= 60 for p in light)
    # The days after it reach into the next week, and its hours with them.
    after = tune_ups.light_days(s, w.start + timedelta(days=7))
    assert sorted(after) == [0, 1, 2] and {d.when for d in after.values()} == {"after"}
    assert week_of(s, sunday + timedelta(days=1)).hours < week_of(BASE, sunday + timedelta(days=1)).hours
    said = " ".join(schedule.tradeoffs)
    assert "Spring race on Sun is a B race: nothing else goes on its day." in said
    assert "Lighter days before Spring race: Thursday, Friday and Saturday" in said


@pytest.mark.parametrize("which", ["test", "recovery", "rehearsal"])
def test_a_b_race_on_a_special_week_keeps_the_rules_and_says_what_went(which):
    def special(w):
        if which == "rehearsal":
            return any(x.rehearsal for x in planned_sessions(BASE, w))
        return w.phase is Phase.BUILD and (w.test if which == "test" else w.recovery)

    w = next(w for w in WEEKS if special(w))
    day = w.start + timedelta(days=5)
    schedule = solve_around(with_races(race(day, "B", SPRINT)), day)[w.start]
    if which == "test":
        assert (
            "test this week: the days around Spring race are lighter. The next test week is"
            in " ".join(schedule.tradeoffs)
            or sum(1 for p in schedule.placements if p.session.test) == 3
        )


@pytest.mark.parametrize(
    ("case", "kind", "priority"),
    [
        ({}, HALF, "B"),
        ({}, km("swim", 3), "C"),
        ({"race_type": "sprint", "min_hours": 4, "max_hours": 6, "race_date": date(2027, 4, 11)}, SPRINT, "B"),
        ({"race_type": "sprint", "min_hours": 4, "max_hours": 6, "race_date": date(2027, 4, 11)}, OLYMPIC, "C"),
        ({"race_type": "ironman", "min_hours": 10, "max_hours": 16, "race_date": date(2027, 8, 15)}, HALF, "B"),
        (
            {"race_type": "ironman", "min_hours": 10, "max_hours": 16, "race_date": date(2027, 8, 15)},
            km("run", 10),
            "B",
        ),
    ],
)
def test_every_affected_week_keeps_the_hard_rules(case, kind, priority):
    base = Settings(**case)
    weeks = season(base)
    for i, w in list(enumerate(weeks))[2:-1:5]:
        day = w.start + timedelta(days=(5, 6, 2)[i % 3])
        solve_around(with_races(race(day, priority, kind), base=base), day)


# A C race


def test_a_c_race_takes_the_long_sessions_place():
    w = build_week()
    sunday = w.start + timedelta(days=6)
    long = next(x for x in planned_sessions(BASE, w) if x.long and x.sport in (Sport.BIKE, Sport.BRICK))
    s = with_races(race(sunday, "C", km("bike", 130)))
    sessions = planned_sessions(s, w)
    assert long.id not in {x.id for x in sessions}
    schedule = solve_around(s, sunday)[w.start]
    (event,) = [f for f in schedule.fixed if f.race]
    assert event.counts_as == long.name and event.long
    said = " ".join(schedule.tradeoffs)
    assert "Spring race on Sun is a C race, trained through: it takes the place of the week's" in said
    assert week_of(s, sunday).hours == w.hours


def test_a_single_sport_race_takes_that_sports_hard_session():
    w = build_week()
    before, s = planned_sessions(BASE, w), with_races(race(w.start + timedelta(days=5), "C", km("run", 10)))
    gone = {x.id for x in before} - {x.id for x in planned_sessions(s, w)}
    lost = [x for x in before if x.id in gone]
    assert [x.sport for x in lost if x.hard] == [Sport.RUN]
    assert all(x.sport is Sport.RUN for x in lost) and not any(x.long for x in lost)


def test_a_triathlon_stands_for_a_session_of_each_leg():
    w = build_week()
    s = with_races(race(w.start + timedelta(days=5), "C", OLYMPIC))
    event = next(f for f in plan_week(s, w).fixed if f.race)
    assert set(event.by_sport) == {"swim", "bike", "run"} and sum(event.by_sport.values()) == event.minutes
    assert {x.sport for x, _ in stand_ins(s, w, WeekEdits(), event)} >= {Sport.SWIM}


# Its date


def test_a_race_near_the_taper_gets_a_warning_with_the_reason_and_the_date():
    taper = tune_ups.taper_start(WEEKS)
    close = race(taper - timedelta(days=2), "B", OLYMPIC)
    s = with_races(close)
    (warning,) = tune_ups.warnings(s, close, WEEKS)
    assert warning.startswith("Too close to the taper for Half Ironman, which starts on")
    assert "a race this long needs about 3 easier days after it" in warning
    fine = race(taper - timedelta(days=4), "B", OLYMPIC)
    assert tune_ups.warnings(with_races(fine), fine, WEEKS) == []
    # It stays in the plan, and the taper's sessions are no longer than they were.
    solve_around(s, close.day)


def test_two_races_close_together_say_so_and_both_hold():
    saturday = build_week().start + timedelta(days=5)
    first, second = race(saturday, "B", name="First"), race(saturday + timedelta(days=3), "B", name="Second")
    s = with_races(first, second)
    assert tune_ups.warnings(s, second, WEEKS) == [
        "3 days after First, which needs about 2 easier days after it: you may start this one tired."
    ]
    solve_around(s, saturday)


def test_a_date_the_plan_cannot_hold():
    today = BASE.plan_start + timedelta(days=30)

    def why(day: date) -> str | None:
        return tune_ups.check_new(BASE, race(day), today)

    assert why(today - timedelta(days=1)) == "This race is in the past. Pick a day still to come."
    assert why(BASE.race_date - timedelta(days=2)).startswith("It's in the week of Half Ironman")
    assert why(BASE.race_date) == "It's on Half Ironman's day."
    assert why(BASE.race_date + timedelta(days=20)).startswith("It's after Half Ironman")
    assert why(today + timedelta(days=30)) is None


def test_a_race_the_main_race_moved_past_changes_nothing():
    s = with_races(race(BASE.race_date - timedelta(days=2)), race(BASE.race_date + timedelta(days=9), "C"))
    assert tune_ups.planned(s) == [] and season(s) == WEEKS
    last = WEEKS[-1]
    schedule = plan_week(s, last)
    assert not [f for f in schedule.fixed if f.race] and [f for f in schedule.fixed if f.kind is FixedKind.RACE]


def test_a_race_while_ill_is_not_planned():
    w = build_week()
    day = w.start + timedelta(days=5)
    s = with_races(
        race(day),
        breaks=[
            TrainingBreak(
                kind="ill", start=w.start, end=w.start + timedelta(days=7), through=w.start + timedelta(days=6)
            ).model_dump()
        ],
    )
    assert "ill or injured" in tune_ups.left_out(s, s.tune_ups[0])
    assert tune_ups.light_days(s, w.start) == {}


def test_a_hard_activity_the_day_before_a_b_race_is_named():
    day = build_week().start + timedelta(days=5)
    game = OtherActivity(
        name="Club game", minutes=90, intensity=ActivityIntensity.HARD, times=[ActivityTime(weekday=4, start=time(19))]
    )
    s = with_races(race(day), activities=[game.model_dump()])
    said = " ".join(plan_week(s, week_of(s, day)).tradeoffs)
    assert "Club game on Fri is the day before Spring race, and hard" in said


def test_a_postponed_test_does_not_go_into_a_b_races_week():
    s = with_races(race(build_week().start + timedelta(days=5)))
    lighter = week_of(s, s.tune_ups[0].day)
    assert lighter.lighter is not None
    assert carried_tests(WEEKS[0], plan_week(s, WEEKS[0]), WeekEdits(), lighter, WeekEdits()) == []


# Changing a race


def midweek_week(which: str):
    """A plain Build week, or a Build test week."""
    if which == "plain":
        return build_week()
    return next(w for w in WEEKS if w.phase is Phase.BUILD and w.test)


def do(store: Store, schedule, days) -> None:
    """Record the week's swims, rides and runs on ``days`` as done as planned."""
    for p in schedule.placements:
        if p.day in days and p.session.sport in (Sport.SWIM, Sport.BIKE, Sport.RUN):
            day = schedule.week_start + timedelta(days=p.day)
            start = datetime.combine(day, p.start, UTC).replace(tzinfo=None)
            done = recorded(day, p.session.sport.value, p.start.hour, p.minutes)
            local = start.replace(tzinfo=BASE.zone()).astimezone(UTC)
            store.save_activity(replace(done, start=local))


def done_in(store: Store, schedule, today: date) -> dict[str, tuple]:
    actuals = actuals_for(store, schedule, today)
    return {p.session.id: (p.session.name, p.day, p.start) for p in schedule.placements if actuals.session(p).done}


@pytest.mark.parametrize("change", ["added", "moved", "removed"])
@pytest.mark.parametrize("which", ["plain", "test"])
@pytest.mark.parametrize("priority", ["B", "C"])
def test_a_race_changed_midweek_keeps_what_is_done(tmp_path, priority, which, change):
    monday = midweek_week(which).start
    saturday, sunday = monday + timedelta(days=5), monday + timedelta(days=6)
    first = with_races() if change == "added" else with_races(race(saturday, priority))
    moved = race(sunday, priority).model_copy(update={"id": f"race-{saturday}"})
    then = {"added": with_races(race(saturday, priority)), "moved": with_races(moved), "removed": with_races()}[change]
    store = Store(tmp_path / "db.sqlite")
    store.save_settings(first)
    before = solve_week(store, week_of(first, monday), monday)
    do(store, before, range(3))
    thursday = monday + timedelta(days=3)
    was = done_in(store, before, thursday)
    assert len(was) >= 2

    store.save_settings(then)
    week = week_of(then, monday)

    def again(day: date, hour: int):
        s = solve_week(store, week, day, now=datetime.combine(day, time(hour), UTC))
        over = {p.session.id for p in s.placements if p.day < (day - monday).days}
        assert_hard_rules(then, s, day_before(None, then.changeover_minutes), locked=over)
        # The done ones are where they were, and nothing recorded turns up as unplanned.
        assert was.items() <= done_in(store, s, day).items()
        assert not actuals_for(store, s, day).unplanned
        # What the pages read is the week as it was solved.
        assert store.schedule(monday).fixed == s.fixed
        edits = store.edits(monday)
        solved = [*(p.session for p in s.placements), *s.dropped]
        # (A test day can switch a strength session's muscles as it is solved.)
        assert {(x.id, x.name) for x in week_sessions(then, week, edits) if x.endurance} == {
            (x.id, x.name) for x in solved if x.endurance
        }
        assert {x.id for x in week_sessions(then, week, edits)} == {x.id for x in solved}
        for f in s.fixed:
            if f.race == "C" and f.counts_as:
                assert all(x.name in f.counts_as for x, _ in stand_ins(then, week, edits, f))
        return s

    s = again(thursday, 5)
    assert bool([f for f in s.fixed if f.race]) == (change != "removed")
    chosen = sorted((p.session.id, p.session.name, p.minutes) for p in s.placements)
    stands = [(f.counts_as, f.alone) for f in s.fixed if f.race]
    # The evening re-plan, and one after another session is done: the same choice.
    evening = again(thursday, 20)
    do(store, evening, [3])
    for later in (evening, again(thursday + timedelta(days=1), 5)):
        assert sorted((p.session.id, p.session.name, p.minutes) for p in later.placements) == chosen
        assert [(f.counts_as, f.alone) for f in later.fixed if f.race] == stands


def test_a_c_race_with_nothing_left_to_replace_says_so(tmp_path):
    """Added on Saturday when every planned run is over: it takes the place of none."""
    monday = build_week().start
    store = Store(tmp_path / "db.sqlite")
    store.save_settings(BASE)
    before = solve_week(store, week_of(BASE, monday), monday)
    runs = [p for p in before.placements if p.session.sport is Sport.RUN]
    sunday = monday + timedelta(days=6)
    if any(p.day == 6 for p in runs):
        pytest.skip("this week runs on Sunday")
    settings = with_races(race(sunday, "C", TEN_K))
    store.save_settings(settings)
    s = solve_week(store, week_of(settings, monday), sunday, now=datetime.combine(sunday, time(5), UTC))
    assert {p.session.id for p in runs} <= {p.session.id for p in s.placements}
    event = next(f for f in s.fixed if f.race)
    assert event.alone == ("run",) and not event.counts_as
    assert any("no planned session was left" in n.lower() for n in s.tradeoffs), s.tradeoffs


def test_only_the_weeks_a_race_reaches_are_planned_again(tmp_path):
    store = Store(tmp_path / "app.db")
    w = build_week()
    today = WEEKS[2].start
    sunday = race(w.start + timedelta(days=6), "B", OLYMPIC)
    added = with_races(sunday)
    hit = {x.start for x in weeks_to_replan(store, BASE, added, today)}
    assert hit == {w.start + timedelta(days=7 * k) for k in (0, 1, 2)}
    assert {x.start for x in weeks_to_replan(store, added, BASE, today)} == hit  # removed again
    moved = with_races(sunday.model_copy(update={"day": sunday.day + timedelta(days=14)}))
    assert {x.start for x in weeks_to_replan(store, added, moved, today)} == {
        w.start + timedelta(days=7 * k) for k in range(5)
    }
    # A finished week never is.
    late = w.start + timedelta(days=7)
    assert all(x.start >= late for x in weeks_to_replan(store, added, BASE, late))


def test_the_next_season_keeps_only_the_races_still_ahead(tmp_path):
    store = Store(tmp_path / "app.db")
    old = with_races(race(build_week().start + timedelta(days=5)))
    today = old.race_date + timedelta(days=3)
    ahead = race(date(2027, 9, 12), "C")
    new = with_races(*old.tune_ups, ahead, race_date=date(2027, 11, 14))
    started, finished = next_season(store, old, new, today)
    assert [r.id for r in started.tune_ups] == [ahead.id]
    assert finished.tune_ups == old.tune_ups


# Its load, food and result


def test_its_load_and_carbohydrate_count_as_the_main_races():
    w = build_week()
    day = w.start + timedelta(days=5)
    for kind, loads in ((HALF, True), (SPRINT, False)):
        s = with_races(race(day, "B", kind))
        schedule = plan_week(s, w)
        event = next(f for f in schedule.fixed if f.race)
        assert load.fixed_tss(event) == race_tss(event.minutes) > 0
        training = nutrition.training_by_day([schedule])
        assert nutrition.day_targets(training, day, 70).race_day
        assert (nutrition.day_targets(training, day - timedelta(days=1), 70).band is nutrition.LOADING) is loads


def recorded(day: date, sport: str, hour: int, minutes: float, metres: float | None = None, name="Workout") -> Activity:
    at = datetime.combine(day, time(hour), tzinfo=UTC)
    return Activity("test", f"{sport}-{at.isoformat()}", sport, sport, name, at, minutes * 60, metres)


def test_what_was_recorded_around_its_start_is_the_race():
    w = build_week()
    day = w.start + timedelta(days=5)
    s = with_races(race(day, "B", SPRINT), timezone="UTC")
    schedule = plan_week(s, w)
    event = next(f for f in schedule.fixed if f.race)
    acts = [recorded(day, "swim", 8, 15), recorded(day, "bike", 8, 40), recorded(day, "run", 9, 12)]
    actuals = match_week(schedule, acts, UTC, day + timedelta(days=7), w.start)
    result = actuals.event(event)
    # Done, however much faster than expected.
    assert result.status is Status.DONE and result.minutes == 67 and not actuals.unplanned
    assert week_phone._sport(event) == "race"


@pytest.fixture
def raced(tmp_path):
    """A store with a 10 km race run on a Saturday."""

    def make(minutes: float, kind: dict = TEN_K, sport: str = "run", threshold: int = 300):
        w = build_week()
        day = w.start + timedelta(days=5)
        s = with_races(race(day, "B", kind, name="City 10k"), timezone="UTC", run_threshold_s_per_km=threshold)
        store = Store(tmp_path / f"{minutes}-{sport}-{threshold}-{kind['type']}.db")
        store.save_settings(s)
        store.save_schedule(plan_week(s, week_of(s, day)))
        store.save_activity(recorded(day, sport, 8, minutes, 10_000))
        return store, season(s), day + timedelta(days=2)

    return make


def test_a_faster_race_offers_a_run_threshold_and_never_a_slower_one(raced):
    # 10 km in 45:00 is 4:30 a km; over an hour, a little slower.
    assert threshold_tests.race_threshold(45 * 60, 10_000) == 274
    assert threshold_tests.race_threshold(60 * 60, 13_000) == round(3600 / 13)
    assert threshold_tests.race_threshold(20 * 60, 5_000) is None  # too short to say
    store, weeks, today = raced(45)
    offer = threshold_tests.offered(store, weeks, today)
    assert (offer.race, offer.run_threshold_s_per_km) == ("City 10k", 274)
    assert store.settings().run_threshold_s_per_km == 300  # offered, not used
    store, weeks, today = raced(45, threshold=250)
    assert threshold_tests.offered(store, weeks, today) is None


def test_a_triathlons_legs_offer_nothing(raced):
    store, weeks, today = raced(45, SPRINT)
    assert threshold_tests.offered(store, weeks, today) is None


# The pages


TODAY = date(2027, 1, 5)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "app.db", today=lambda: TODAY)
    with TestClient(app) as c:
        yield sign_in(c)


def _save(client, **values):
    form: dict[str, list[str]] = {}
    for k, v in page_form(client, "/settings/race"):
        form.setdefault(k, []).append(v)
    form |= {k: [v] for k, v in values.items()}
    return client.post("/settings", data=form, follow_redirects=False)


def _new(day: date, **values) -> dict:
    return {
        "tune_new_name": "River sprint",
        "tune_new_date": day.isoformat(),
        "tune_new_start": "09:30",
        "tune_new_type": "sprint",
        "tune_new_priority": "B",
    } | {f"tune_new_{k}": v for k, v in values.items()}


def test_a_race_is_added_changed_and_removed_in_settings(client):
    day = build_week().start + timedelta(days=5)
    store = client.app.state.store
    assert _save(client, **_new(day, time="1:20")).status_code == 303
    (added,) = store.settings().tune_ups
    assert (added.name, added.day, added.start, added.priority, added.minutes) == (
        "River sprint",
        day,
        time(9, 30),
        "B",
        80,
    )
    page = client.get("/settings/race").text
    assert "River sprint" in page and "Lighter days from" in page
    season_page = client.get("/season").text
    assert "River sprint" in season_page and "B race" in season_page
    week_page = client.get(f"/week/{monday_of(day).isoformat()}").text
    assert "River sprint" in week_page and "B race" in week_page
    # Saved again as it is: nothing changes.
    assert _save(client).status_code == 303
    assert store.settings().tune_ups == [added]
    values = {"tune_0_type": "run", "tune_0_run_km": "10", "tune_0_priority": "C"}
    assert _save(client, **values).status_code == 303
    (changed,) = store.settings().tune_ups
    assert (changed.id, changed.type, changed.legs_km, changed.priority) == (added.id, "run", {"run": 10}, "C")
    assert _save(client, tune_0_delete="on").status_code == 303
    assert store.settings().tune_ups == []


@pytest.mark.parametrize(
    ("values", "words"),
    [
        (_new(TODAY - timedelta(days=1)), "in the past"),
        (_new(BASE.race_date), "Half Ironman's day"),
        (_new(date(2027, 3, 6), type="run"), "Write how far it is."),
        (_new(date(2027, 3, 6), time="soon"), "Write the expected time as h:mm"),
    ],
)
def test_a_race_that_cannot_be_saved_says_why_next_to_its_field(client, values, words):
    r = _save(client, **values)
    assert r.status_code == 400 and words in unescape(r.text) and "River sprint" in r.text
    assert client.app.state.store.settings().tune_ups == []


def test_distances_are_in_the_athletes_units(client):
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"distance_unit": "mi"}))
    assert _save(client, **_new(date(2027, 3, 6), type="run", run_km="6.2")).status_code == 303
    assert store.settings().tune_ups[0].legs_km["run"] == pytest.approx(9.98, abs=0.01)
    assert 'value="6.2"' in client.get("/settings/race").text


def test_settings_offers_a_races_threshold_by_its_name(client):
    store = client.app.state.store
    day = TODAY - timedelta(days=3)
    s = store.settings().model_copy(update={"run_threshold_s_per_km": 300, "timezone": "UTC"})
    s = with_races(race(day, "C", TEN_K, name="City 10k"), base=s)
    store.save_settings(s)
    store.save_schedule(plan_week(s, week_of(s, day)))
    store.save_activity(recorded(day, "run", 8, 45, 10_000))
    page = client.get("/settings/thresholds").text
    assert "<strong>City 10k</strong>, read from your synced activity" in page and "4:34" in page
    client.post("/settings/thresholds/tests")
    assert store.settings().run_threshold_s_per_km == 274
