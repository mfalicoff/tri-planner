"""Planned against done: matching synced activities to sessions (synthetic activities only)."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from tri_planner.core.settings import ActivityIntensity
from tri_planner.planning.activity import Activity, activity_time
from tri_planner.planning.actuals import Status
from tri_planner.planning.plan import season
from tri_planner.planning.planner import plan_week
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import FixedEvent, FixedKind, Placement, Schedule
from tri_planner.training.matching import match_week, tri_minutes_by_week

MONDAY = date(2027, 1, 11)
TORONTO = ZoneInfo("America/Toronto")
AFTER_WEEK = MONDAY + timedelta(days=7)


def session(id: str, sport: Sport, minutes: int = 60) -> Session:
    return Session(id, sport, f"{sport.value} {id}", minutes, Intensity.EASY)


WINDOWS = {"am": ("Morning", time(6)), "mid": ("Midday", time(12)), "pm": ("Evening", time(17))}


def placed(s: Session, day: int, when: str) -> Placement:
    window, start = WINDOWS[when]
    return Placement(s, day, window, start, s.minutes, indoor=False, shortened=False)


def week(*placements: Placement, fixed: list[FixedEvent] | None = None) -> Schedule:
    return Schedule(MONDAY, list(placements), fixed or [], [], [], 0, True)


def activity(
    sport: str, day: int, hour: int, minutes: float, tz=UTC, *, name=None, type_key=None, minute=0
) -> Activity:
    local = datetime(MONDAY.year, MONDAY.month, MONDAY.day, hour, minute, tzinfo=tz) + timedelta(days=day)
    return Activity(
        "test", f"{sport}-{day}-{hour}-{minute}", sport, type_key or sport, name, local.astimezone(UTC), minutes * 60
    )


def test_an_activity_matches_the_session_of_its_sport_on_the_same_day():
    swim, run = session("swim", Sport.SWIM, 60), session("run", Sport.RUN, 40)
    schedule = week(placed(swim, 0, "am"), placed(run, 1, "pm"))
    acts = [activity("swim", 0, 7, 58), activity("run", 2, 18, 40)]  # the run was a day late
    actuals = match_week(schedule, acts, UTC, AFTER_WEEK, MONDAY)
    assert actuals.session(schedule.placements[0]).status is Status.DONE
    assert actuals.session(schedule.placements[0]).minutes == 58
    assert actuals.session(schedule.placements[1]).status is Status.MISSED
    assert [u.activity.sport for u in actuals.unplanned] == ["run"]
    assert (actuals.unplanned[0].day, actuals.unplanned[0].start) == (2, time(18))
    assert actuals.done_minutes == 98


def test_under_70_percent_is_partly_done():
    run = session("run", Sport.RUN, 60)
    schedule = week(placed(run, 0, "am"))
    assert match_week(schedule, [activity("run", 0, 7, 41)], UTC, AFTER_WEEK).sessions["run"].status is Status.PARTIAL
    assert match_week(schedule, [activity("run", 0, 7, 42)], UTC, AFTER_WEEK).sessions["run"].status is Status.DONE


def test_missed_only_once_the_day_is_over_and_activities_are_synced():
    run = session("run", Sport.RUN)
    schedule = week(placed(run, 2, "pm"))
    wednesday = MONDAY + timedelta(days=2)
    assert match_week(schedule, [], UTC, wednesday, MONDAY).sessions["run"].status is None  # still today
    assert match_week(schedule, [], UTC, wednesday + timedelta(days=1), MONDAY).sessions["run"].status is Status.MISSED
    # No data source: nothing can be called missed.
    assert match_week(schedule, [], UTC, AFTER_WEEK, None).sessions["run"].status is None
    # Synced only from after that day.
    assert match_week(schedule, [], UTC, AFTER_WEEK, wednesday + timedelta(days=1)).sessions["run"].status is None


def test_two_of_a_sport_on_one_day_each_take_the_nearest():
    morning, evening = session("am", Sport.RUN, 30), session("pm", Sport.RUN, 60)
    schedule = week(placed(morning, 3, "am"), placed(evening, 3, "pm"))
    acts = [activity("run", 3, 18, 55), activity("run", 3, 6, 30)]
    actuals = match_week(schedule, acts, UTC, AFTER_WEEK)
    assert actuals.sessions["am"].minutes == 30 and actuals.sessions["pm"].minutes == 55
    assert actuals.unplanned == []


def test_a_session_saved_in_two_parts_adds_up():
    ride = session("ride", Sport.BIKE, 90)
    schedule = week(placed(ride, 5, "am"))
    acts = [activity("bike", 5, 8, 50), activity("bike", 5, 9, 40)]
    result = match_week(schedule, acts, UTC, AFTER_WEEK).sessions["ride"]
    assert result.status is Status.DONE and result.minutes == 90 and len(result.activities) == 2


def test_a_brick_is_a_ride_then_a_run_within_30_minutes():
    brick = session("brick", Sport.BRICK, 150)
    schedule = week(placed(brick, 5, "am"))
    ride = activity("bike", 5, 7, 120)
    run = activity("run", 5, 9, 30, minute=20)  # 20 minutes after the ride
    actuals = match_week(schedule, [ride, run], UTC, AFTER_WEEK)
    assert actuals.sessions["brick"].status is Status.DONE and actuals.sessions["brick"].minutes == 150

    late_run = activity("run", 5, 10, 30)  # an hour after the ride: not a brick
    actuals = match_week(schedule, [ride, late_run], UTC, AFTER_WEEK, MONDAY)
    assert actuals.sessions["brick"].status is Status.MISSED
    assert len(actuals.unplanned) == 2


def test_a_multisport_activity_matches_a_brick():
    brick = session("brick", Sport.BRICK, 150)
    schedule = week(placed(brick, 6, "am"))
    multi = activity("other", 6, 8, 145, type_key="multi_sport")
    actuals = match_week(schedule, [multi], UTC, AFTER_WEEK)
    assert actuals.sessions["brick"].status is Status.DONE
    assert actuals.done_minutes == 145


def test_other_activities_match_their_fixed_event():
    game = FixedEvent(1, time(19), 90, FixedKind.ACTIVITY, "Hockey game", ActivityIntensity.HARD)
    climb = FixedEvent(3, time(18), 60, FixedKind.ACTIVITY, "Climbing")
    schedule = week(fixed=[game, climb])
    acts = [
        activity("other", 1, 19, 88, type_key="ice_hockey"),
        activity("other", 3, 18, 70, name="Bouldering gym"),  # no name match, but at the event's time
        activity("other", 4, 18, 30, type_key="yoga"),
        activity("other", 1, 7, 30, type_key="yoga"),  # the game's day, but the morning
    ]
    actuals = match_week(schedule, acts, UTC, AFTER_WEEK)
    assert actuals.event(game).status is Status.DONE and actuals.event(game).minutes == 88
    assert actuals.event(climb).status is Status.DONE
    assert [(u.day, u.activity.type_key) for u in actuals.unplanned] == [(1, "yoga"), (4, "yoga")]
    assert actuals.done_minutes == 0  # other activities don't count as triathlon hours


def test_names_decide_between_two_other_activities_on_one_day():
    practice = FixedEvent(2, time(7), 60, FixedKind.ACTIVITY, "Hockey practice")
    coaching = FixedEvent(2, time(19), 60, FixedKind.ACTIVITY, "Coaching")
    schedule = week(fixed=[practice, coaching])
    acts = [activity("other", 2, 7, 60, name="Coaching session"), activity("other", 2, 19, 60, type_key="hockey")]
    actuals = match_week(schedule, acts, UTC, AFTER_WEEK)
    assert actuals.event(practice).activities[0].type_key == "hockey"
    assert actuals.event(coaching).activities[0].name == "Coaching session"


def test_an_activity_that_crosses_midnight_counts_on_the_day_it_started():
    ride = session("ride", Sport.BIKE, 120)
    schedule = week(placed(ride, 4, "pm"))
    late = activity("bike", 4, 23, 120, tz=TORONTO)  # Friday 23:00 to Saturday 01:00
    actuals = match_week(schedule, [late], TORONTO, AFTER_WEEK)
    assert actuals.sessions["ride"].status is Status.DONE


def test_the_local_day_decides_not_utc():
    run = session("run", Sport.RUN, 40)
    schedule = week(placed(run, 0, "pm"))
    # Monday 20:00 in Toronto is Tuesday 01:00 UTC.
    evening = activity("run", 0, 20, 40, tz=TORONTO)
    assert evening.start.date() == MONDAY + timedelta(days=1)
    assert match_week(schedule, [evening], TORONTO, AFTER_WEEK).sessions["run"].status is Status.DONE
    assert match_week(schedule, [evening], UTC, AFTER_WEEK).sessions["run"].status is not Status.DONE
    assert activity_time(evening, TORONTO) == time(20)


def test_activities_outside_the_week_are_ignored():
    schedule = week()
    acts = [activity("run", -1, 8, 30), activity("run", 7, 8, 30)]
    actuals = match_week(schedule, acts, UTC, AFTER_WEEK)
    assert actuals.unplanned == [] and actuals.done_minutes == 0


def test_race_day_activities_count_as_the_race():
    race = FixedEvent(6, time(7), 330, FixedKind.RACE, "Lakeshore 70.3")
    schedule = week(fixed=[race])
    acts = [activity("other", 6, 7, 320, type_key="triathlon")]
    actuals = match_week(schedule, acts, UTC, AFTER_WEEK)
    assert actuals.event(race).status is Status.DONE and actuals.unplanned == []


def test_done_minutes_by_week():
    acts = [
        activity("swim", 0, 7, 60),
        activity("run", 6, 22, 30, tz=TORONTO),  # Sunday night local, Monday UTC
        activity("strength", 2, 7, 45),
        activity("run", 7, 7, 40),
    ]
    assert tri_minutes_by_week(acts, TORONTO) == {MONDAY: 90, AFTER_WEEK: 40}


def test_a_session_done_today_stays_put_when_the_week_is_solved_again(settings):
    plan_weeks = season(settings)
    w = plan_weeks[3]
    first = plan_week(settings, w)
    # Pick a session placed on Wednesday and pretend today is Wednesday, with it done this morning.
    target = next(p for p in first.placements if p.day == 2)
    today = w.start + timedelta(days=2)
    sport = "bike" if target.session.sport is Sport.BRICK else target.session.sport.value
    done = Activity(
        "test",
        "x",
        sport,
        sport,
        None,
        datetime.combine(today, datetime.min.time(), tzinfo=UTC) + timedelta(hours=6),
        target.minutes * 60,
    )
    actuals = match_week(first, [done], UTC, today, w.start)
    assert actuals.session(target).done
    again = plan_week(settings, w, last_solve=first, today=today, actuals=actuals)
    kept = next(p for p in again.placements if p.session.id == target.session.id)
    assert (kept.day, kept.window, kept.start) == (target.day, target.window, target.start)
    # Days that are over keep every session where it was, done or missed.
    for p in first.placements:
        if p.day < 2:
            assert any(
                q.session.id == p.session.id and (q.day, q.window, q.start) == (p.day, p.window, p.start)
                for q in again.placements
            )


def test_week_and_season_pages_show_planned_against_done(tmp_path):
    from fastapi.testclient import TestClient
    from signin import sign_in

    from tri_planner.web.app import create_app

    today = date(2027, 1, 6)  # Wednesday of week 5 (Jan 4)
    app = create_app(tmp_path / "t.db", today=lambda: today)
    with TestClient(app) as c:
        client = sign_in(c)
        from tri_planner.replanning.service import ensure_solved

        # planned ahead, from its Monday, as weeks are: a first solve on its Wednesday leaves Monday and Tuesday empty
        ensure_solved(app.state.store, date(2027, 1, 4), through=date(2027, 1, 4))
        page = client.get("/week/2027-01-04").text
        assert "h done" not in page and "Missed" not in page  # no data source: no done or missed states
        store = app.state.store
        schedule = store.schedule(date(2027, 1, 4))
        monday = [
            p for p in schedule.placements if p.day == 0 and p.session.sport in (Sport.SWIM, Sport.BIKE, Sport.RUN)
        ]
        assert monday, "the default week has a Monday session"
        target = monday[0]
        start = datetime(2027, 1, 4, 7, tzinfo=UTC)
        store.save_activity(
            Activity(
                "test", "a1", target.session.sport.value, target.session.sport.value, None, start, target.minutes * 30
            )
        )
        store.save_activity(Activity("test", "a2", "other", "yoga", "Yoga flow", start + timedelta(days=1), 1800))
        page = client.get("/week/2027-01-04").text
        assert "Partly ·" in page  # half the planned time
        assert "Yoga flow" in page
        assert "h done" in page and '<span class="muted">Planned</span>' in page  # the sport figures are planned
        tuesday = [p for p in schedule.placements if p.day == 1]
        if tuesday:
            assert "Missed" in page
        season_page = client.get("/season").text
        assert '<rect class="seg done s-' in season_page and '<span class="sw planned"></span>Planned' in season_page
        assert "Week 5, Jan 4: " in season_page and ". Done " in season_page  # its hours by sport, in its title
