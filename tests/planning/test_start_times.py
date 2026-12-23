"""Start times stay where they are when a week is planned again, unless a rule, a better place or the athlete moves
them (`solver._nothing_moves`). The old start only decides between weeks that cost the same."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from forecasts import forecast_json
from icsfile import event, ics
from rules import assert_hard_rules

from tri_planner.core.secret_box import SecretBox
from tri_planner.core.settings import (
    ActivityIntensity,
    ActivitySport,
    ActivityTime,
    Commute,
    Facility,
    FacilityHours,
    Location,
    OtherActivity,
    Settings,
    Window,
    parse_ranges,
)
from tri_planner.planning.calendars import CalendarSource, Meaning, NameRule
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import Away, AwayThing, BlockedTime
from tri_planner.planning.sessions import Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import FixedEvent, FixedKind, Pin, ScheduleRequest, minute_of
from tri_planner.replanning import calendar_sync, forecast_replan, notices
from tri_planner.replanning.notices import Prefs
from tri_planner.replanning.service import adapt_after_sync, solve_week
from tri_planner.sending import notifications
from tri_planner.sources import weather
from tri_planner.storage.store import Store

MONDAY = date(2027, 4, 26)
BOX = SecretBox("a-made-up-server-secret-for-tests-only-0123456789")


def exact(schedule) -> dict:
    return {
        p.session.id: (p.day, p.window, p.start, p.minutes, p.indoor, p.legs, p.session.name)
        for p in schedule.placements
    }


def busy_athlete() -> Settings:
    game = ActivityTime(weekday=2, start=time(18))
    return Settings(
        commute=Commute(bike=True, days=[0, 1, 2, 3]),
        activities=[
            OtherActivity(id="game", name="Game", minutes=75, intensity=ActivityIntensity.HARD, legs=True, times=[game])
        ],
    )


def with_calendar(store: Store) -> None:
    weeks = season(store.settings())
    events = []
    for i, w in enumerate(weeks):
        a = datetime.combine(w.start + timedelta(days=i % 5), time(17))
        events.append(event(f"d{i}", a, a + timedelta(hours=1), "Dentist"))
        b = datetime.combine(w.start + timedelta(days=5), time(8))
        events += [event(f"c{i}", b, b + timedelta(hours=1), "Club ride")] if i % 2 else []
    ride = NameRule(contains="club", what="activity", sport=ActivitySport.BIKE, intensity=ActivityIntensity.HARD)
    source = CalendarSource(name="Work", meaning=Meaning(), rules=[ride])
    now = datetime.combine(weeks[0].start, time(4), tzinfo=UTC)
    calendar_sync.add(
        store, BOX, source, "https://calendar.example/x.ics", weeks[0].start, now, lambda link: ics(*events)
    )


@pytest.mark.parametrize("part", range(4))
@pytest.mark.parametrize("busy", [False, True], ids=["default", "busy"])
def test_a_re_plan_with_nothing_changed_changes_nothing(tmp_path, one_worker, busy, part):
    """Every week of the season, each re-plan with another seed: the solver picks another of the equally good weeks."""
    settings = busy_athlete() if busy else Settings()
    store = Store(tmp_path / "t.db")
    store.save_settings(settings)
    if busy:
        with_calendar(store)
    for i, week in list(enumerate(season(settings)))[part::4]:
        if busy and i % 5 == 3:
            edits = store.edits(week.start)
            edits.away = [Away(days=[2, 3], there=[AwayThing.RUN_OUTDOORS, AwayThing.GYM])]
            store.save_edits(week.start, edits)
        one_worker(0)
        first = solve_week(store, week, week.start)
        for seed, steady in ((1, True), (2, False), (3, True)):
            one_worker(seed)
            again = solve_week(store, week, week.start, steady=steady)
            assert exact(again) == exact(first), (week.number, seed)
        edits = store.edits(week.start)
        assert_hard_rules(settings, again, again.before, away=edits.away_map(), no_commute=edits.no_commute(settings))


# The old start decides only between weeks that cost the same


EVENING = Window(name="Evening", start=time(17), end=time(21))
RUN = Session("run", Sport.RUN, "Easy run", 45)
BIKE = Session("bike", Sport.BIKE, "Easy ride", 45)


def one_evening(*sessions, settings=None, **kw) -> ScheduleRequest:
    """A week with one window, Tuesday evening."""
    windows = [[EVENING] if d == 1 else [] for d in range(7)]
    return ScheduleRequest(MONDAY, list(sessions), windows=windows, **kw)


def at(hour: int, minute: int = 0, **kw) -> Pin:
    return Pin(1, "Evening", time(hour, minute), **kw)


def starts(schedule) -> dict:
    return {p.session.id: p.start for p in schedule.placements}


def test_either_order_stays_and_costs_the_same():
    s = Settings()
    free = solve(s, one_evening(BIKE, RUN))
    for first, second in (("bike", "run"), ("run", "bike")):
        stood = {first: at(17), second: at(18)}
        again = solve(s, one_evening(BIKE, RUN, stood=stood))
        assert starts(again) == {first: time(17), second: time(18)} and again.cost == free.cost


def test_a_later_start_stays_when_earlier_is_free_now():
    again = solve(Settings(), one_evening(BIKE, stood={"bike": at(18, 30)}))
    assert starts(again) == {"bike": time(18, 30)}


def test_only_the_session_in_the_way_moves():
    event_ = FixedEvent(1, time(17), 60, FixedKind.BLOCKED, "Dentist")
    stood = {"bike": at(17), "run": at(18, 15)}
    again = solve(Settings(), one_evening(BIKE, RUN, stood=stood, fixed=[event_]))
    assert starts(again)["run"] == time(18, 15) and starts(again)["bike"] >= time(19, 10)


def test_bad_weather_at_the_old_start_moves_it():
    free = solve(Settings(), one_evening(RUN, weather={(1, 17): 20}))
    again = solve(Settings(), one_evening(RUN, weather={(1, 17): 20}, stood={"run": at(17, indoor=False)}))
    [p] = again.placements
    assert again.cost == free.cost and p.weather_penalty == 0 and (p.indoor or p.start >= time(18))


def test_a_better_place_wins_over_the_old_start():
    windows = [[EVENING] if d in (1, 2) else [] for d in range(7)]
    req = ScheduleRequest(MONDAY, [RUN], windows=windows, weather={(1, h): 20 for h in range(17, 21)})
    s = Settings()
    s.penalties.indoor = 5
    free = solve(s, req)
    again = solve(s, replace(req, stood={"run": at(17, indoor=False)}))
    assert [p.day for p in again.placements] == [p.day for p in free.placements] == [2]


def test_where_the_athlete_put_or_kept_it_wins():
    s = Settings()
    s.penalties.moved = 0  # then another start in the window costs a drag nothing
    stood = {"bike": at(17), "run": at(18)}
    pinned = solve(s, one_evening(BIKE, RUN, stood=stood, pinned={"run": at(17)}))
    assert starts(pinned)["run"] == time(17) and not pinned.not_kept
    kept = solve(s, one_evening(BIKE, RUN, stood=stood, kept={"run": at(17)}))
    assert starts(kept)["run"] == time(17)


def test_an_old_start_the_trip_no_longer_allows_moves():
    s = Settings()
    s.travel_minutes = {Facility.POOL: 20}
    s.facilities[Facility.POOL] = FacilityHours(weekdays=parse_ranges("5:00–22:00"))
    swim_ = Session("swim", Sport.SWIM, "Easy swim", 45)
    again = solve(s, one_evening(swim_, RUN, stood={"swim": at(17), "run": at(18)}))
    [swim] = [p for p in again.placements if p.session.id == "swim"]
    [run] = [p for p in again.placements if p.session.id == "run"]
    assert minute_of(swim.start) >= 17 * 60 + 20
    # The trips around the swim are clear of the run.
    assert (
        minute_of(run.start) + 45 + 10 <= minute_of(swim.start) - 20
        or minute_of(run.start) >= minute_of(swim.start) + 45 + 10 + 20
    )


def test_a_long_session_still_goes_before_strength():
    """A soft rule on the order (`Penalties`), not on either start."""
    long = Session("bike", Sport.BIKE, "Long ride", 60, key=True, long=True)
    strength = Session("strength", Sport.STRENGTH, "Strength: upper body and core", 45)
    free = solve(Settings(), one_evening(long, strength))
    again = solve(Settings(), one_evening(long, strength, stood={"strength": at(17), "bike": at(18)}))
    assert again.cost == free.cost
    assert starts(again)["bike"] < starts(again)["strength"]


def test_a_blocked_time_moves_what_it_covers_and_no_other_start(tmp_path, one_worker):
    """A week of the season: the sessions that stay in their window keep their start."""
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings())
    week = week_for(store.settings(), MONDAY)
    one_worker(0)
    first = solve_week(store, week, MONDAY)
    p = next(p for p in first.placements if p.day >= 1 and p.minutes and not p.session.long)
    edits = store.edits(MONDAY)
    end = (datetime.combine(MONDAY, p.start) + timedelta(minutes=p.minutes)).time()
    edits.blocked = [BlockedTime(weekday=p.day, start=p.start, end=end)]
    store.save_edits(MONDAY, edits)
    one_worker(1)
    after = solve_week(store, week, MONDAY, steady=True)
    was, now = exact(first), exact(after)
    touched = {was[p.session.id][:2], now[p.session.id][:2]}
    same = [k for k in was if k in now and was[k][:2] == now[k][:2] and was[k][:2] not in touched]
    assert len(same) >= 5 and all(was[k] == now[k] for k in same)
    assert now[p.session.id][:3] != was[p.session.id][:3]


# What the app does on its own


def test_a_sync_the_evening_and_the_calendar_say_nothing_when_nothing_changed(tmp_path, one_worker):
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(location=Location(name="Testville", latitude=10.0, longitude=20.0)))
    store.mark_set_up()
    week = week_for(store.settings(), MONDAY)
    tuesday = MONDAY + timedelta(days=1)
    evening = datetime.combine(tuesday, time(18, 10), tzinfo=UTC)
    morning = datetime.combine(MONDAY, time(3), tzinfo=UTC)
    weather.refresh(store, lambda lat, lon: forecast_json(MONDAY), now=morning)
    one_worker(0)
    for start in (MONDAY, MONDAY + timedelta(days=7)):
        solve_week(store, week_for(store.settings(), start), MONDAY, now=morning)
    notices.ensure_tables(store)
    notifications.save(store, BOX, Prefs(server="https://ntfy.example"), "madeuptopicfortests00", "")
    first = exact(store.schedule(MONDAY))
    for seed in range(1, 5):
        one_worker(seed)
        with notices.watching(store, MONDAY, morning, "sync"):
            solve_week(store, week, MONDAY, now=morning)
        with notices.watching(store, MONDAY, morning, "calendar"):
            calendar_sync.replan(store, MONDAY, morning)
        adapt_after_sync(store, MONDAY, morning)
        assert exact(store.schedule(MONDAY)) == first
    forecast_replan.replan_job(store, lambda: tuesday, lambda: evening).run()
    assert notices.notices(store) == [] and exact(store.schedule(MONDAY)) == first
