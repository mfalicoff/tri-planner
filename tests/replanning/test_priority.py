"""One sport's priority for a few weeks (`service.set_priority`, `Settings.priorities`, `plan.season`). Synthetic data
only."""

from datetime import date, timedelta

import pytest
from rules import assert_hard_rules, assert_priority, assert_resumed_running

from tri_planner.core.settings import (
    BreakKind,
    RunLimit,
    RunResume,
    Settings,
    SportPriority,
    StartingVolume,
    TrainingBreak,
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
def test_with_running_held_to_what_was_done(sport):
    resume = [RunResume(start=MONDAYS[5], hours=1.0, ran=1.0, weeks=4)]
    s = favoured(sport, weeks=8, run_resumes=resume)
    weeks, plain = season(s), season(settings(run_resumes=resume))
    assert_priority(s, weeks)
    assert_resumed_running(s.model_copy(update={"priorities": []}), plain)
    for w, p in zip(weeks[5:13], plain[5:13], strict=True):
        assert w.run_hours is None or p.run_hours is None or w.run_hours <= p.run_hours
    if sport == "run":
        assert weeks[5:12] == plain[5:12]
    # Once the priority is over, running goes on from the ramp, not from a jump.
    assert weeks[13].run_hours == plain[13].run_hours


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
