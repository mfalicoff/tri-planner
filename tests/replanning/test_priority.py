"""One sport's priority for a few weeks (`service.set_priority`, `Settings.priorities`, `plan.season`). Synthetic data
only."""

from datetime import date, timedelta

import pytest
from rules import assert_hard_rules, assert_priority, assert_resumed_running

from tri_planner.core.settings import (
    BreakKind,
    PostRace,
    RacePriority,
    RunLimit,
    RunResume,
    Settings,
    SportPriority,
    StartingVolume,
    TrainingBreak,
    TuneUpRace,
)
from tri_planner.planning import plans
from tri_planner.planning.plan import keep_finished_weeks, season, sessions_for
from tri_planner.planning.planner import plan_week
from tri_planner.planning.races import race_type
from tri_planner.planning.sessions import Phase, Sport
from tri_planner.replanning import plan_changes, service
from tri_planner.storage.store import Store

START = date(2027, 1, 4)  # a Monday
MONDAYS = [START + timedelta(weeks=i) for i in range(21)]
TODAY = MONDAYS[4] + timedelta(days=1)
RACE = START + timedelta(weeks=20, days=6)


def settings(**changes) -> Settings:
    return Settings(plan_start=START, race_date=RACE, timezone="UTC", **changes)


def favoured(sport: str, at: int = 5, weeks: int = 4, ended: date | None = None, **changes) -> Settings:
    return settings(priorities=[SportPriority(sport=sport, start=MONDAYS[at], weeks=weeks, ended=ended)], **changes)


def minutes(s: Settings, week) -> dict[Sport, int]:
    out: dict[Sport, int] = {}
    for x in sessions_for(s, week):
        out[x.sport] = out.get(x.sport, 0) + x.minutes
    return out


@pytest.fixture
def store(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    store.save_settings(settings())
    for week in season(store.settings())[:7]:
        service.solve_week(store, week, week.start)
    return store


@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_only_the_weeks_in_the_range_change_and_none_gets_longer(sport):
    s, plain = favoured(sport), season(settings())
    weeks = season(s)
    assert_priority(s, weeks)
    assert [w.index for w in weeks if w.priority] and {w.index for w in weeks if w.priority} <= {5, 6, 7, 8}
    assert [w for w in weeks if w.index not in range(5, 9)] == [w for w in plain if w.index not in range(5, 9)]
    mine = Sport(sport)
    a, b = minutes(s, weeks[6]), minutes(settings(), plain[6])
    assert a[mine] > b[mine]
    assert sum(a[x] for x in race_type(s).sports) < sum(b[x] for x in race_type(s).sports) + 20


@pytest.mark.parametrize("weeks", [1, 8])
def test_the_range_starts_and_ends_on_its_own_weeks(weeks):
    s = favoured("swim", weeks=weeks)
    assert [w.index for w in season(s) if w.priority] == list(range(5, 5 + weeks))


def test_ended_early_the_weeks_from_that_one_on_are_the_plans_own():
    s = favoured("swim", weeks=6, ended=MONDAYS[7] + timedelta(days=3))
    assert [w.index for w in season(s) if w.priority] == [5, 6]
    before = favoured("swim", weeks=6, ended=MONDAYS[4])
    assert season(before) == season(settings())


def test_it_does_not_reach_into_the_taper_or_race_week():
    for sport in ("swim", "bike", "run"):
        s = favoured(sport, at=15, weeks=6)
        weeks = season(s)
        assert_priority(s, weeks)
        assert any(w.priority for w in weeks)
        assert not any(w.priority for w in weeks if w.phase is Phase.TAPER or w.race_week)


@pytest.mark.parametrize(
    "changes",
    [
        {"weaker_sports": ["run"]},
        {"weaker_sports": ["swim", "bike"]},
        {"goal_seconds": 5 * 3600, "ftp_w": 220, "run_threshold_s_per_km": 330, "swim_css_s_per_100m": 110},
        {"split_base": (0.3, 0.4, 0.3), "split_build": (0.3, 0.4, 0.3), "split_peak": (0.3, 0.4, 0.3)},
    ],
)
@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_it_goes_on_top_of_the_split_the_plan_has(sport, changes):
    s = favoured(sport, **changes)
    weeks = season(s)
    assert_priority(s, weeks)
    week = weeks[6]
    race, mine = race_type(s), Sport(sport)
    usual = race.shares(s, week.phase)
    now = race.shares(s, week.phase, week.priority, week.priority_points)
    assert sum(now.values()) == pytest.approx(1)
    assert now[mine] == pytest.approx(usual[mine] + week.priority_points / 100)
    assert all(now[x] < usual[x] for x in race.sports if x is not mine)
    assert mine is Sport.RUN or week.priority_points == 4


def test_running_takes_only_what_its_ramp_has_room_for():
    s = favoured("run", weeks=8)
    weeks = season(s)
    assert_priority(s, weeks)
    assert any(0 < w.priority_points < 4 for w in weeks)


@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
@pytest.mark.parametrize("race", ["70.3", "ironman"])
def test_with_running_held_to_what_was_done(sport, race):
    """No week gets longer, and running holds no more in any week: not in the range, nor in the easier weeks after."""
    for at, hours in ((5, 1.0), (5, 2.0), (9, 1.6)):
        resume = {"race_type": race, "run_resumes": [RunResume(start=MONDAYS[at], hours=hours, ran=hours, weeks=4)]}
        plain = season(settings(**resume))
        for start, weeks in ((at, 8), (10, 3), (14, 4), (15, 3)):
            s = favoured(sport, at=start, weeks=weeks, **resume)
            now = season(s)
            assert_priority(s, now)
            assert_resumed_running(s, now)
            assert [(w.hours, w.run_hours) for w in now] == [(w.hours, w.run_hours) for w in plain]


def test_finished_weeks_do_not_change_the_weeks_ahead():
    for sport in ("swim", "bike", "run"):
        for changes in ({}, {"run_resumes": [RunResume(start=MONDAYS[5], hours=2.0, ran=2.0, weeks=4)]}):
            s = favoured(sport, weeks=8, **changes)
            for done in (7, 10, 14):
                kept = keep_finished_weeks(s, s, MONDAYS[done], MONDAYS)
                now, was = season(kept)[done:], season(s)[done:]
                for a, b in zip(now, was, strict=True):
                    assert a.priority == b.priority and a.hours == pytest.approx(b.hours, abs=0.03)
                    assert a.priority_points == pytest.approx(b.priority_points, abs=0.21)
                    assert (a.run_hours or 0) == pytest.approx(b.run_hours or 0, abs=0.03)


def test_with_a_starting_volume_ramp():
    volume = StartingVolume(hours=6, weeks=6, before=START, run_hours=0.8)
    for sport in ("swim", "bike", "run"):
        s = favoured(sport, at=2, weeks=6, starting_volume=volume)
        plain = season(settings(starting_volume=volume))
        assert_priority(s, season(s))
        for w, p in zip(season(s)[8:], plain[8:], strict=True):
            assert w.run_hours == p.run_hours


def test_not_for_running_limited_after_an_injury_nor_on_the_return_from_days_off():
    limit = RunLimit(longest_minutes=30, since=START)
    assert season(favoured("run", run_limit=limit)) == season(settings(run_limit=limit))
    off = TrainingBreak(
        id="b", kind=BreakKind.ILL, start=MONDAYS[6], end=MONDAYS[7] + timedelta(days=4), through=MONDAYS[8]
    )
    weeks = season(favoured("swim", breaks=[off]))
    assert weeks[5].priority and not weeks[7].priority


@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_every_week_keeps_the_hard_rules(sport):
    s = favoured(sport, weeks=8)
    for week in season(s)[5:13:2]:
        assert_hard_rules(s, plan_week(s, week))


def test_setting_it_replans_its_weeks_only_and_ending_it_puts_them_back(store):
    this, following = store.schedule(MONDAYS[4]), store.schedule(MONDAYS[5])
    p = service.set_priority(store, Sport.SWIM, 3, TODAY)
    assert (p.start, p.until) == (MONDAYS[5], MONDAYS[8])
    assert store.schedule(MONDAYS[4]) == this
    more = service.planned_by_sport(store.schedule(MONDAYS[5]))["swim"]
    assert more > service.planned_by_sport(following)["swim"]
    week = service.week_at(store, MONDAYS[5])
    service.undo(store, week, f"priority-{MONDAYS[5]}", TODAY)
    assert season(store.settings()) == season(settings())
    assert service.planned_by_sport(store.schedule(MONDAYS[5])) == service.planned_by_sport(following)
    with pytest.raises(ValueError, match="no such change"):
        service.end_priority(store, TODAY, MONDAYS[5])
    assert service.set_priority(store, Sport.BIKE, 2, TODAY).start == MONDAYS[5]  # and another can follow


def test_ended_weeks_later_the_finished_weeks_stay(store):
    service.set_priority(store, Sport.SWIM, 6, TODAY)
    service.end_priority(store, MONDAYS[6] + timedelta(days=2), MONDAYS[5])
    assert [w.index for w in season(store.settings()) if w.priority] == [5]


def test_what_it_refuses(store):
    before = store.settings()
    refused = [
        (Sport.SWIM, 0, None, "1 to 8"),
        (Sport.SWIM, 9, None, "1 to 8"),
        (Sport.SWIM, 2, MONDAYS[3], "over"),
        (Sport.STRENGTH, 2, None, "no strength"),
        (Sport.SWIM, 2, MONDAYS[20], "changes nothing"),
    ]
    for sport, weeks, start, why in refused:
        with pytest.raises(ValueError, match=why):
            service.set_priority(store, sport, weeks, TODAY, start)
    assert store.settings() == before
    service.set_priority(store, Sport.SWIM, 3, TODAY)
    with pytest.raises(ValueError, match="already"):
        service.set_priority(store, Sport.RUN, 3, TODAY, MONDAYS[7])


def test_a_plan_without_one_never_takes_the_primary_plans():
    athlete = favoured("swim")
    other = plans.Plan(id="plan-2", kind=plans.PlanKind.TRIATHLON, own=plans.own_of(settings()))
    assert plans.settings_of(other, athlete).priorities == []


def test_starting_the_plan_over_ends_it(store):
    service.set_priority(store, Sport.SWIM, 6, TODAY)
    plan_changes.pause_plan(store, store.plans()[0].id, TODAY)
    with pytest.raises(ValueError, match="isn't running"):
        service.set_priority(store, Sport.SWIM, 2, TODAY, MONDAYS[12])
    plan_changes.resume_plan(store, store.plans()[0].id, TODAY + timedelta(days=2))
    assert store.settings().priorities == []


@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_a_hold_that_ended_never_comes_back_with_a_priority(sport):
    s = settings(run_resumes=[RunResume(start=MONDAYS[5], hours=1.58, ran=1.58, weeks=4)])
    kept = keep_finished_weeks(s, s, MONDAYS[8], MONDAYS)
    small = StartingVolume(hours=8, weeks=6, before=MONDAYS[8], run_hours=1.0)
    favour = [SportPriority(sport=sport, start=MONDAYS[9], weeks=8)]
    moved = kept.model_copy(
        update={"starting_volume": small, "race_date": RACE + timedelta(weeks=4), "priorities": favour}
    )
    for done in (8, 12, 15, 18):
        weeks = season(keep_finished_weeks(moved, moved, MONDAYS[done], MONDAYS))
        assert not any(w.run_held for w in weeks[8:])


def test_the_taper_is_the_plans_own_after_a_priority_in_the_biggest_weeks():
    for sport in ("swim", "bike", "run"):
        s = favoured(sport, at=10, weeks=8)
        weeks, plain = season(s), season(settings())
        assert_priority(s, weeks)
        for w, p in zip(weeks[18:], plain[18:], strict=True):
            assert minutes(s, w) == minutes(settings(), p)


def test_an_extreme_split_leaves_every_sport_something():
    split = {"split_base": (0, 0.96, 0.04), "split_build": (0, 0.96, 0.04), "split_peak": (0, 0.96, 0.04)}
    for resumes in ([], [RunResume(start=MONDAYS[5], hours=0.33, ran=0.3, weeks=4)]):
        s = favoured("bike", run_resumes=resumes, **split)
        weeks = season(s)
        assert_priority(s, weeks)
        shares = race_type(s).shares(s, weeks[6].phase, weeks[6].priority, weeks[6].priority_points)
        assert shares[Sport.RUN] == pytest.approx(0.02)


@pytest.mark.parametrize("hours", [(4, 7), (6, 9), (8, 12)])
@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_the_sport_never_gets_less_time_with_priority(sport, hours):
    changes = {"race_type": "ironman", "min_hours": hours[0], "max_hours": hours[1]}
    s, mine = favoured(sport, at=8, weeks=8, **changes), Sport(sport)
    assert_priority(s, season(s))
    for w, p in zip(season(s), season(settings(**changes)), strict=True):
        if w.priority:
            now, was = minutes(s, w), minutes(settings(**changes), p)
            brick = Sport.BRICK if mine is not Sport.SWIM else mine
            assert now[mine] + now.get(brick, 0) >= was[mine] + was.get(brick, 0)


def test_running_ramps_from_the_weeks_as_they_are_kept():
    """A week that drops its priority, as its running would get less time, isn't what the next one ramps up from."""
    s = favoured("run", at=10, weeks=8, min_hours=4, max_hours=7)
    weeks = season(s)
    assert_priority(s, weeks)
    assert any(w.priority is None for w in weeks[11:16]) and any(w.priority for w in weeks[11:18])


def test_a_dropped_priority_stays_dropped_once_the_week_is_over():
    s = favoured("run", at=10, weeks=8, min_hours=4, max_hours=7)
    weeks = season(s)
    after = keep_finished_weeks(s, s, weeks[15].start, {w.start for w in weeks})
    assert [w.priority for w in season(after)] == [w.priority for w in weeks]


def test_finished_weeks_keep_the_priority_they_were_planned_with(monkeypatch):
    """A finished week isn't judged again: it is stored with less than it was planned from (its held running)."""
    s = favoured("bike", at=5, weeks=8)
    weeks = season(s)
    s = keep_finished_weeks(s, s, MONDAYS[9], MONDAYS)
    monkeypatch.setattr("tri_planner.planning.plan._priority_helps", lambda *_: False)
    now = season(s)
    assert [(w.priority, w.priority_points) for w in now[:9]] == [(w.priority, w.priority_points) for w in weeks[:9]]
    assert any(w.priority for w in now[:9]) and not any(w.priority for w in now[9:])


def test_a_week_with_days_off_is_judged_by_the_sessions_it_has():
    off = TrainingBreak(
        id="b", kind=BreakKind.ILL, start=MONDAYS[11], end=MONDAYS[11] + timedelta(days=2), through=MONDAYS[11]
    )
    changes = {"race_type": "ironman", "min_hours": 4, "max_hours": 7, "breaks": [off]}
    s = favoured("swim", at=11, weeks=1, **changes)
    now, was = (minutes(x, season(x)[11]) for x in (s, settings(**changes)))
    assert now[Sport.SWIM] >= was[Sport.SWIM]


def test_a_priority_that_changes_no_session_is_refused(store):
    held = settings(run_resumes=[RunResume(start=MONDAYS[5], hours=2.0, ran=2.0, weeks=4)])
    store.save_settings(held)
    with pytest.raises(ValueError, match="changes nothing in those weeks. Running builds up at its own pace now"):
        service.set_priority(store, Sport.RUN, 8, TODAY, MONDAYS[9])
    assert store.settings() == held


def test_not_in_the_recovery_after_a_race():
    after = PostRace(race_date=START - timedelta(days=1), weeks=2)
    s = favoured("swim", at=0, weeks=4, post_race=after)
    weeks = season(s)
    assert weeks[0].after_race and not any(w.priority for w in weeks if w.after_race)
    assert any(w.priority for w in weeks[:4])


def test_running_ramps_from_less_after_a_long_break():
    off = TrainingBreak(
        id="b", kind=BreakKind.ILL, start=MONDAYS[5], end=MONDAYS[7] + timedelta(days=4), through=MONDAYS[7]
    )
    s = favoured("run", at=8, weeks=8, breaks=[off])
    assert_priority(s, season(s))


def test_the_next_season_starts_without_it(store):
    service.set_priority(store, Sport.SWIM, 6, TODAY)
    old = store.settings()
    new = old.model_copy(update={"race_date": RACE + timedelta(weeks=30)})
    following, finished = service.next_season(store, old, new, RACE + timedelta(days=2))
    assert finished is not None and following.priorities == []


@pytest.mark.parametrize("race_type_, sport, at", [("sprint", "run", 6), ("ironman", "bike", 13)])
def test_a_week_a_b_race_makes_lighter_keeps_the_plans_split(race_type_, sport, at):
    """Whole sessions come off such a week after its split: with another one, they were the favoured sport's own."""
    b = TuneUpRace(id="b", name="B", day=MONDAYS[at] + timedelta(days=5), priority=RacePriority.B)
    hours = {"race_type": race_type_, "min_hours": 12, "max_hours": 15, "tune_ups": [b]}
    s, plain = favoured(sport, at=at - 1, weeks=2, **hours), settings(**hours)
    weeks = season(s)
    assert weeks[at - 1].priority is Sport(sport) and weeks[at] == season(plain)[at]
    assert_priority(s, weeks)


def test_priority_only_around_a_b_race_is_refused(store):
    b = TuneUpRace(id="b", name="B", day=MONDAYS[5] + timedelta(days=5), priority=RacePriority.B)
    store.save_settings(settings(tune_ups=[b]))
    with pytest.raises(ValueError, match="changes nothing"):
        service.set_priority(store, Sport.SWIM, 1, TODAY)
    assert not store.settings().priorities
