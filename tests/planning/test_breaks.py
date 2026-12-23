"""Days off ill or injured, and the gradual return (synthetic data only)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from rules import assert_hard_rules, assert_phase_rules

from tri_planner.core import breaks
from tri_planner.core.settings import BreakKind, Settings, TrainingBreak
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Status
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import Draft, Keep
from tri_planner.planning.races import detrained, goal_check, race_type
from tri_planner.planning.sessions import Intensity, Phase, Sport
from tri_planner.planning.week_types import FixedKind
from tri_planner.planning.workouts import brick_run
from tri_planner.replanning import service
from tri_planner.replanning.adaptation import Signals, evaluate
from tri_planner.storage.store import Store
from tri_planner.training import matching

MONDAY = date(2027, 2, 1)
ALL = ["swim", "bike", "run", "strength"]


def at(day: date, hour: int = 5) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)


def planned(tmp_path, weeks: int = 4, monday: date = MONDAY, **changes) -> Store:
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(**changes))
    store.mark_set_up()
    for i in range(-1, weeks):
        w = week_for(store.settings(), monday + timedelta(weeks=i))
        if w is not None:
            service.solve_week(store, w, monday)
    return store


def start(store: Store, day: date, today: date | None = None, kind=BreakKind.ILL, sports=ALL) -> TrainingBreak:
    # The rest of the season re-plans later: the tests solve the weeks they look at.
    return service.start_break(store, kind, day, sports, today or day, at(today or day), later=lambda *a: None)


def end(store: Store, back: date, today: date | None = None) -> None:
    service.end_break(store, back, today or back, at(today or back), later=lambda *a: None)


def undo(store: Store, today: date) -> None:
    service.undo_break(store, today, at(today), later=lambda *a: None)


def solved(store: Store, monday: date, today: date):
    week = week_for(store.settings(), monday)
    return week, service.solve_week(store, week, today, now=at(today))


def check(store: Store, monday: date, today: date):
    """The week solved again, every hard rule holding on it."""
    week, schedule = solved(store, monday, today)
    actuals = matching.actuals_for(store, schedule, today)
    first = max(0, (today - monday).days)
    locked = {p.session.id for p in schedule.placements if p.day < first or actuals.session(p).done}
    assert_hard_rules(store.settings(), schedule, locked=locked)
    return week, schedule


def places(schedule):
    return {(p.session.id, p.session.name, p.day, p.window, p.start, p.minutes) for p in schedule.placements}


def minutes(schedule, sport=None) -> int:
    return sum(p.total_minutes for p in schedule.placements if p.session.endurance and sport in (None, p.session.sport))


def activity(key: str, day: date, sport: str = "run", mins: int = 45) -> Activity:
    kind = {"run": "running", "bike": "cycling", "swim": "lap_swimming"}[sport]
    return Activity("garmin", key, sport, kind, None, at(day, 12), mins * 60)


# The return's days


def test_the_return_is_as_long_as_the_break_between_two_days_and_four_weeks():
    def full(n: int) -> int:
        b = TrainingBreak(kind="ill", start=MONDAY, end=MONDAY + timedelta(days=n), through=MONDAY)
        return (breaks.full_from(Settings(breaks=[b]), b) - b.end).days

    assert [full(n) for n in (1, 2, 5, 14, 28, 60)] == [2, 2, 5, 14, 28, 28]


def test_a_long_return_goes_up_week_by_week_easy_first():
    b = TrainingBreak(kind="ill", start=MONDAY, end=MONDAY + timedelta(days=28), through=MONDAY)
    s = Settings(breaks=[b])
    days = [b.end + timedelta(days=i) for i in range(30)]
    assert [breaks.level(s, b, d) for d in days[::7]] == [0.5, 0.7, 0.8, 0.9, 1.0]
    assert [breaks.is_easy(s, b, d) for d in days].count(True) == 14 and breaks.is_easy(s, b, days[13])


def test_ill_again_during_the_return_counts_both_breaks():
    a = TrainingBreak(kind="ill", start=MONDAY, end=MONDAY + timedelta(days=6), through=MONDAY)
    b = TrainingBreak(kind="ill", start=MONDAY + timedelta(days=8), end=MONDAY + timedelta(days=11), through=MONDAY)
    s = Settings(breaks=[a, b])
    assert breaks.days_off(s, a) == 6 and breaks.days_off(s, b) == 9


# Starting


def test_being_ill_takes_everything_off_through_next_week_and_nothing_is_made_up(tmp_path):
    store = planned(tmp_path)
    before = store.schedule(MONDAY)
    wednesday = MONDAY + timedelta(days=2)
    start(store, wednesday)
    week, schedule = check(store, MONDAY, wednesday)
    assert places(schedule) == {x for x in places(before) if x[2] < 2}
    assert not schedule.dropped and not schedule.decisions
    _, following = check(store, MONDAY + timedelta(days=7), wednesday)
    assert not following.placements and not following.dropped
    assert not [f for f in following.fixed if f.kind is FixedKind.ACTIVITY and f.hard]
    # The rules make nothing up, though Monday's and Tuesday's sessions were missed.
    actuals = matching.actuals_for(store, schedule, wednesday)
    nxt = week_for(store.settings(), MONDAY + timedelta(days=7))
    signals = Signals(wednesday, {}, ramp=99, form=-99)
    assert (
        evaluate(store.settings(), week, schedule, actuals, store.edits(MONDAY), nxt, store.edits(nxt.start), signals)
        == []
    )


def test_days_already_missed_stop_counting_as_missed(tmp_path):
    store = planned(tmp_path)
    today = MONDAY + timedelta(days=9)
    schedule = store.schedule(MONDAY)
    store.save_activity(activity("1", MONDAY - timedelta(days=7)))
    missed = {
        p.day
        for p in schedule.placements
        if matching.actuals_for(store, schedule, today).session(p).status is Status.MISSED
    }
    assert max(missed) >= 3
    start(store, MONDAY + timedelta(days=3), today)
    schedule = store.schedule(MONDAY)
    actuals = matching.actuals_for(store, schedule, today)
    assert {p.day for p in schedule.placements if actuals.session(p).status is Status.MISSED} <= {0, 1, 2}


def test_a_session_already_done_that_day_stays(tmp_path):
    store = planned(tmp_path)
    schedule = store.schedule(MONDAY)
    p = next(p for p in schedule.placements if p.session.sport is Sport.SWIM)
    day = MONDAY + timedelta(days=p.day)
    store.save_activity(activity("1", day, "swim", p.minutes))
    start(store, day, day)
    assert p.session.id in {q.session.id for q in store.schedule(MONDAY).placements}


def test_training_synced_during_the_break_is_kept_as_not_planned(tmp_path):
    store = planned(tmp_path)
    start(store, MONDAY)
    today = MONDAY + timedelta(days=3)
    store.save_activity(activity("1", MONDAY + timedelta(days=2)))
    service.adapt_after_sync(store, today, at(today))
    actuals = matching.actuals_for(store, store.schedule(MONDAY), today)
    assert [u.day for u in actuals.unplanned] == [2] and actuals.done_minutes == 45
    assert not store.schedule(MONDAY).placements


def test_kept_sessions_and_an_open_draft_come_off_and_undo_brings_them_back(tmp_path):
    store = planned(tmp_path)
    p = next(p for p in store.schedule(MONDAY).placements if p.day == 5)
    edits = store.edits(MONDAY)
    edits.keep_session(Keep.of(p))
    store.save_edits(MONDAY, edits)
    draft = Draft()
    store.save_draft(MONDAY, draft, None, None)
    before = store.schedule(MONDAY)
    start(store, MONDAY + timedelta(days=1))
    assert store.draft(MONDAY) is None
    assert all(q.day == 0 for q in store.schedule(MONDAY).placements)
    undo(store, MONDAY + timedelta(days=1))
    assert not store.settings().breaks and not store.edits(MONDAY).paused
    assert store.draft(MONDAY)[0].id == draft.id
    # The days and the kept session's place: a re-solve may swap two sessions of one window at the same cost.
    days = [{(q.session.id, q.day) for q in s.placements} for s in (store.schedule(MONDAY), before)]
    assert days[0] == days[1]
    assert [q for q in store.schedule(MONDAY).placements if q.session.id == p.session.id][0].start == p.start


def test_a_start_that_makes_no_sense_is_refused(tmp_path):
    store = planned(tmp_path)
    with pytest.raises(ValueError, match="last four weeks"):
        start(store, MONDAY + timedelta(days=1), MONDAY)
    with pytest.raises(ValueError, match="at least one sport"):
        start(store, MONDAY, kind=BreakKind.INJURED, sports=[])
    start(store, MONDAY)
    with pytest.raises(ValueError, match="already"):
        start(store, MONDAY)
    with pytest.raises(ValueError, match="Pick a day after"):
        end(store, MONDAY)


def test_a_failed_replan_changes_nothing(tmp_path, monkeypatch):
    store = planned(tmp_path)
    before, settings = places(store.schedule(MONDAY)), store.settings()

    def fails(*a, **kw):
        raise RuntimeError("no solution")

    monkeypatch.setattr(service, "solve_week", fails)
    with pytest.raises(service.NotApplied):
        start(store, MONDAY)
    assert store.settings() == settings and places(store.schedule(MONDAY)) == before
    assert not store.edits(MONDAY).paused


# Back again: the acceptance cases


def test_a_short_illness_within_a_week(tmp_path):
    store = planned(tmp_path)
    before = store.schedule(MONDAY)
    tuesday, thursday = MONDAY + timedelta(days=1), MONDAY + timedelta(days=3)
    start(store, tuesday)
    end(store, thursday)
    _, schedule = check(store, MONDAY, thursday)
    # Nothing that was on the days off is back; the rest is, easy for the first two days.
    gone = {p.session.id for p in before.placements if p.day in (1, 2)}
    assert gone and not gone & {p.session.id for p in schedule.placements}
    assert {p.session.id for p in schedule.placements} <= {p.session.id for p in before.placements} - gone
    assert [p for p in schedule.placements if p.day >= 3]
    # The week after is the plan as it was.
    assert not week_for(store.settings(), MONDAY + timedelta(days=7)).paused


def test_a_long_illness_eases_back_and_builds_from_less(tmp_path):
    store = planned(tmp_path, weeks=8)
    usual = {w.start: w for w in season(store.settings())}
    start(store, MONDAY)
    for i in (1, 2):
        monday = MONDAY + timedelta(weeks=i)
        assert service.extend_break(store, monday, at(monday), later=lambda *a: None)
        assert not service.extend_break(store, monday, at(monday))
    back = MONDAY + timedelta(weeks=3)
    end(store, back)
    weeks = {w.start: w for w in season(store.settings())}
    assert_phase_rules(store.settings(), list(weeks.values()))
    hours = [weeks[MONDAY + timedelta(weeks=i)].hours for i in range(8)]
    assert hours[:3] == [0, 0, 0] and 0 < hours[3] < hours[4] < hours[5] < hours[6]
    last_before = weeks[MONDAY - timedelta(weeks=1)]
    assert hours[6] <= max(usual[last_before.start].hours, usual[MONDAY].hours) * 1.15 + 0.5
    done = []
    for i in range(3, 7):
        monday = MONDAY + timedelta(weeks=i)
        week, schedule = check(store, monday, back)
        done.append(minutes(schedule))
        assert not schedule.dropped, [s.name for s in schedule.dropped]
        if week.paused:
            assert not week.test
            assert abs(minutes(schedule) - week.hours * 60) <= 60, (minutes(schedule), week.hours)
    assert done == sorted(done)
    first = store.schedule(back)
    assert all(
        p.session.intensity is Intensity.EASY and not p.session.long for p in first.placements if p.session.endurance
    )
    # The thresholds are tested again after it.
    after = [
        w
        for w in weeks.values()
        if w.start > back and not w.paused and w.phase in (Phase.PREP, Phase.BASE, Phase.BUILD)
    ]
    assert any(w.test for w in after[:2])


def test_a_break_across_two_weeks(tmp_path):
    store = planned(tmp_path)
    friday, wednesday = MONDAY + timedelta(days=4), MONDAY + timedelta(days=9)
    start(store, friday)
    end(store, wednesday)
    _, first = check(store, MONDAY, wednesday)
    assert all(p.day < 4 for p in first.placements)
    week, second = check(store, MONDAY + timedelta(days=7), wednesday)
    assert second.placements and all(p.day >= 2 for p in second.placements)
    assert week.hours < week.sized
    check(store, MONDAY + timedelta(days=14), wednesday)


@pytest.mark.parametrize("days_before", [12, 4])
def test_a_break_close_to_the_race(tmp_path, days_before):
    race = Settings().race_date
    monday = race - timedelta(days=race.weekday() + 14)
    store = planned(tmp_path, weeks=3, monday=monday)
    first = race - timedelta(days=days_before)
    start(store, first)
    back = first + timedelta(days=3)
    end(store, back)
    for i in range(3):
        week, schedule = check(store, monday + timedelta(weeks=i), back)
        if week.race_week:
            assert [f for f in schedule.fixed if f.kind is FixedKind.RACE]


def test_a_break_still_on_over_race_day_leaves_the_race(tmp_path):
    race = Settings().race_date
    monday = race - timedelta(days=race.weekday())
    store = planned(tmp_path, weeks=1, monday=monday)
    start(store, monday)
    _, schedule = check(store, monday, monday)
    assert not schedule.placements and [f for f in schedule.fixed if f.kind is FixedKind.RACE]


def test_one_sport_out_leaves_the_others_as_they_were(tmp_path):
    monday = date(2027, 4, 19)  # Build: the long ride is a brick
    store = planned(tmp_path, weeks=5, monday=monday)
    before = store.schedule(monday + timedelta(days=7))
    assert any(p.session.sport is Sport.BRICK for p in before.placements)
    start(store, monday, kind=BreakKind.INJURED, sports=["run"])
    _, schedule = check(store, monday + timedelta(days=7), monday)
    kinds = [p.session.sport for p in schedule.placements]
    assert Sport.RUN not in kinds and Sport.BRICK not in kinds
    assert minutes(schedule, Sport.SWIM) == minutes(before, Sport.SWIM)
    assert Sport.STRENGTH in kinds
    assert any(p.session.long and p.session.sport is Sport.BIKE for p in schedule.placements)
    back = monday + timedelta(days=14)
    service.extend_break(store, monday + timedelta(days=7), at(monday + timedelta(days=7)), later=lambda *a: None)
    end(store, back)
    ran = []
    for i in (2, 3, 4):
        _, schedule = check(store, monday + timedelta(weeks=i), back)
        assert not schedule.dropped, [s.name for s in schedule.dropped]
        bricks = [brick_run(p.minutes) for p in schedule.placements if p.session.sport is Sport.BRICK]
        ran.append(minutes(schedule, Sport.RUN) + sum(bricks))
    assert 0 < ran[0] < ran[1] < ran[2]


def test_days_away_during_the_return_keep_what_is_there(tmp_path):
    from tri_planner.planning.planner import Away, AwayThing

    store = planned(tmp_path)
    monday = MONDAY + timedelta(days=7)
    edits = store.edits(monday)
    edits.away = [Away(days=[0, 1, 2], there=[AwayThing.RUN_OUTDOORS])]
    store.save_edits(monday, edits)
    start(store, MONDAY, kind=BreakKind.INJURED, sports=["run"])
    end(store, MONDAY + timedelta(days=5))
    week, schedule = solved(store, monday, MONDAY + timedelta(days=5))
    away = {d: frozenset({"run_outdoors"}) for d in (0, 1, 2)}
    assert_hard_rules(store.settings(), schedule, away=away, no_commute={0, 1, 2})


# Undo


def test_undoing_the_end_goes_back_to_the_break_and_undo_again_to_the_plan(tmp_path):
    store = planned(tmp_path)
    before = store.schedule(MONDAY)
    wednesday, thursday = MONDAY + timedelta(days=2), MONDAY + timedelta(days=3)
    start(store, wednesday)
    off = places(store.schedule(MONDAY))
    end(store, thursday)
    assert places(store.schedule(MONDAY)) != off
    undo(store, thursday)
    assert store.settings().breaks[0].end is None and places(store.schedule(MONDAY)) == off
    undo(store, thursday)
    # As if it never happened: Wednesday's sessions are where they were.
    assert {x for x in places(store.schedule(MONDAY)) if x[2] <= 2} == {x for x in places(before) if x[2] <= 2}
    assert {p.session.id for p in store.schedule(MONDAY).placements} == {p.session.id for p in before.placements}
    with pytest.raises(ValueError):
        undo(store, thursday)


def test_finished_weeks_go_back_too(tmp_path):
    store = planned(tmp_path)
    hours = {w.start: w.hours for w in season(store.settings())}
    start(store, MONDAY)
    later = MONDAY + timedelta(days=15)
    service.extend_break(store, later, at(later), later=lambda *a: None)
    assert week_for(store.settings(), MONDAY + timedelta(days=7)).hours == 0
    undo(store, later)
    assert {w.start: w.hours for w in season(store.settings())} == hours


# The race estimate and the goal


def test_the_estimate_and_the_goal_count_the_lost_training():
    settings = Settings(goal_seconds=5 * 3600, ftp_w=250, run_threshold_s_per_km=270, swim_css_s_per_100m=100)
    back = MONDAY + timedelta(days=21)
    b = TrainingBreak(kind="ill", start=MONDAY, end=back, through=back)
    ill = settings.model_copy(update={"breaks": [b]})
    assert detrained(ill, back).ftp_w == round(250 * 0.93) and detrained(ill, MONDAY).ftp_w == 250
    assert detrained(ill, back + timedelta(days=21)).ftp_w == 250
    race = race_type(settings)
    was = goal_check(race, settings, season(settings), back)
    now = goal_check(race, ill, season(ill), back)
    assert now.reached.ftp_w < was.reached.ftp_w
    assert all(n.now_seconds > w.now_seconds for n, w in zip(now.legs, was.legs, strict=True) if w.leg.km)
    # Thresholds tested after it stand for themselves.
    # A new result replaces the guess in its own sport only: a new CSS leaves the run's in place.
    swum = ill.model_copy(update={"threshold_dates": {"swim_css_s_per_100m": back}})
    assert detrained(swum, back).swim_css_s_per_100m == 100
    assert detrained(swum, back).run_threshold_s_per_km == detrained(ill, back).run_threshold_s_per_km > 270
    tested = ill.model_copy(update={"threshold_dates": {"ftp_w": back}})
    assert detrained(tested, back).ftp_w == 250
    assert detrained(tested, back).run_threshold_s_per_km == detrained(ill, back).run_threshold_s_per_km > 270
    every = dict.fromkeys(("ftp_w", "run_threshold_s_per_km", "swim_css_s_per_100m"), back)
    tested = ill.model_copy(update={"threshold_dates": every})
    assert detrained(tested, back) is tested
    hurt = settings.model_copy(update={"breaks": [b.model_copy(update={"kind": "injured", "sports": ["run"]})]})
    assert detrained(hurt, back).ftp_w == 250 and detrained(hurt, back).run_threshold_s_per_km > 270
