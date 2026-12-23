"""Linking a planned session to the activity actually done, by hand (`links`, `matching.match_week`'s links): from a
session or from an activity that wasn't planned, across days and sports, a brick's two, Unlink, and what reads done
sessions (load, the Season's hours, the missed-session rule). Synthetic activities only; every test passes its own
clock."""

from datetime import UTC, date, datetime, time, timedelta

from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.actuals import Status
from tri_planner.planning.plan import week_for
from tri_planner.planning.sessions import Intensity, Session, Sport, monday_of
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.replanning.adaptation import missed_sessions
from tri_planner.replanning.service import done_minutes_by_week, ensure_solved, week_schedule
from tri_planner.storage.store import Store
from tri_planner.training import links, load
from tri_planner.training.matching import actuals_for, match_week

MONDAY = date(2027, 1, 11)
AFTER_WEEK = MONDAY + timedelta(days=7)
START = date(2027, 1, 4)  # a Monday, the plan's first day


def session(id: str, sport: Sport, minutes: int = 60, key: bool = False) -> Session:
    return Session(id, sport, f"{sport.value} {id}", minutes, Intensity.EASY, key=key)


def placed(s: Session, day: int, hour: int) -> Placement:
    return Placement(s, day, "Morning", time(hour), s.minutes, indoor=False, shortened=False)


def week(*placements: Placement) -> Schedule:
    return Schedule(MONDAY, list(placements), [], [], [], 0, True)


def activity(sport: str, day: int, hour: int, minutes: float, *, type_key=None, sid=None, monday=MONDAY) -> Activity:
    start = datetime.combine(monday + timedelta(days=day), time(hour), tzinfo=UTC)
    return Activity(
        "test", sid or f"{sport}-{day}-{hour}", sport, type_key or sport, None, start, minutes * 60, utc_offset_min=0
    )


def key(a: Activity) -> tuple[str, str]:
    return (a.source, a.source_id)


# Matching honours links first


def test_a_link_across_days_and_sports_counts_the_session_done():
    swim, run = session("swim", Sport.SWIM, 45), session("run", Sport.RUN, 40)
    schedule = week(placed(swim, 0, 6), placed(run, 2, 7))
    # Monday's swim missed; a run on Tuesday instead, which nothing planned.
    tuesday_run = activity("run", 1, 12, 40)
    plain = match_week(schedule, [tuesday_run], UTC, AFTER_WEEK, MONDAY)
    assert plain.sessions["swim"].status is Status.MISSED and len(plain.unplanned) == 1
    linked = match_week(schedule, [tuesday_run], UTC, AFTER_WEEK, MONDAY, {key(tuesday_run): "swim"})
    result = linked.sessions["swim"]
    assert result.status is Status.DONE and result.linked and result.activities == (tuesday_run,)
    assert result.minutes == 40
    assert linked.unplanned == []  # no longer "Not planned"
    assert linked.sessions["run"].status is Status.MISSED  # Wednesday's run doesn't take it either
    assert linked.done_minutes == plain.done_minutes == 40
    # Another sport linked to a swim counts as its training too.
    row = activity("other", 1, 18, 30, type_key="indoor_rowing")
    rowed = match_week(schedule, [row], UTC, AFTER_WEEK, MONDAY, {key(row): "swim"})
    assert rowed.done_minutes == 30 and match_week(schedule, [row], UTC, AFTER_WEEK, MONDAY).done_minutes == 0


def test_automatic_matching_never_overrides_a_link():
    am, pm = session("am", Sport.RUN, 30), session("pm", Sport.RUN, 60)
    schedule = week(placed(am, 3, 6), placed(pm, 3, 18))
    early, late = activity("run", 3, 6, 30), activity("run", 3, 18, 55)
    # The athlete says the morning run was the evening one's: the evening's 55 minutes count for the morning.
    actuals = match_week(schedule, [early, late], UTC, AFTER_WEEK, MONDAY, {key(late): "am"})
    assert actuals.sessions["am"].activities == (late,) and actuals.sessions["am"].linked
    # The linked session takes nothing by itself: the early run goes to the evening session, the one left.
    assert actuals.sessions["pm"].activities == (early,) and not actuals.sessions["pm"].linked
    assert actuals.sessions["pm"].status is Status.PARTIAL
    # A linked activity is never another session's or unplanned, whatever its sport and day.
    swim = session("swim", Sport.SWIM)
    other = week(placed(swim, 3, 6), placed(am, 4, 6))
    actuals = match_week(other, [early], UTC, AFTER_WEEK, MONDAY, {key(early): "am"})
    assert actuals.sessions["am"].linked and actuals.sessions["swim"].status is Status.MISSED
    assert actuals.unplanned == []


def test_a_brick_takes_its_ride_and_its_run():
    brick = session("brick", Sport.BRICK, 90)
    schedule = week(placed(brick, 5, 8))
    # Done a day early and with an hour between: automatic matching takes neither.
    ride, run = activity("bike", 4, 8, 60), activity("run", 4, 10, 25)
    assert match_week(schedule, [ride, run], UTC, AFTER_WEEK, MONDAY).sessions["brick"].status is Status.MISSED
    both = {key(ride): "brick", key(run): "brick"}
    result = match_week(schedule, [ride, run], UTC, AFTER_WEEK, MONDAY, both).sessions["brick"]
    assert result.status is Status.DONE and result.minutes == 85 and set(result.activities) == {ride, run}


def test_a_link_to_a_session_no_longer_in_the_week_counts_for_nothing():
    run = session("run", Sport.RUN)
    schedule = week(placed(run, 0, 7))
    done = activity("run", 0, 7, 60)
    actuals = match_week(schedule, [done], UTC, AFTER_WEEK, MONDAY, {key(done): "gone"})
    assert actuals.sessions["run"].activities == (done,) and not actuals.sessions["run"].linked


# The pickers


def test_link_an_activity_lists_a_few_days_around_the_same_sport_first():
    swim = session("swim", Sport.SWIM)
    schedule = week(placed(swim, 2, 6))
    near_run = activity("run", 2, 7, 30)
    far_swim = activity("swim", 0, 18, 40)
    too_far = activity("swim", 6, 6, 40)  # four days after
    tomorrow = activity("run", 3, 6, 30)
    acts = [near_run, far_swim, too_far, tomorrow]
    actuals = match_week(schedule, acts, UTC, MONDAY + timedelta(days=3), MONDAY)
    choices = links.activity_choices(schedule, schedule.placements[0], acts, actuals, UTC, MONDAY + timedelta(days=3))
    assert [c.activity for c in choices] == [far_swim, near_run, tomorrow]
    assert choices[0].same_sport and not choices[1].same_sport
    # Wednesday's swim took Monday's? No: Monday's swim is Monday's, unplanned, and the run too.
    assert all(c.linked_to is None for c in choices)
    # Not after today.
    early = links.activity_choices(schedule, schedule.placements[0], acts, actuals, UTC, MONDAY + timedelta(days=2))
    assert tomorrow not in [c.activity for c in early]


def test_link_to_a_planned_session_lists_the_ones_not_done_first():
    swim, run, bike = session("swim", Sport.SWIM), session("run", Sport.RUN), session("bike", Sport.BIKE)
    schedule = week(placed(swim, 0, 6), placed(run, 1, 7), placed(bike, 4, 18))
    done_run, extra = activity("run", 1, 7, 60), activity("other", 1, 12, 45, type_key="indoor_rowing")
    actuals = match_week(schedule, [done_run, extra], UTC, MONDAY + timedelta(days=2), MONDAY)
    choices = links.session_choices(schedule, extra, actuals, UTC)
    assert [c.placement.session.id for c in choices] == ["swim", "bike", "run"]
    assert choices[0].missed and not choices[1].missed and choices[2].done
    assert links.sport_word(extra) == "Indoor rowing"


# Storage: kept across syncs, gone with the activity, in the export


def test_links_are_kept_across_syncs_and_go_with_their_activity(tmp_path):
    store = Store(tmp_path / "t.db")
    a = activity("run", 1, 12, 40)
    store.save_activity(a)
    now = datetime(2027, 1, 12, 13, tzinfo=UTC)
    store.link(a, MONDAY, "swim", now=now)
    assert store.links(MONDAY) == {key(a): (MONDAY, "swim")}
    store.save_activity(a)  # synced again
    assert store.linked_sessions() == {(MONDAY, "swim")}
    # One session per activity: linking it again moves it.
    store.link(a, MONDAY, "bike", now=now)
    assert store.links() == {key(a): (MONDAY, "bike")}
    with store.db:
        store.db.execute("delete from activities")  # deleted in Garmin, or synced data deleted
    assert store.links() == {}
    assert store.db.execute("select count(*) from activity_links").fetchone()[0] == 0


def test_a_session_takes_one_activity_and_a_brick_two(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings())
    run, brick = session("run", Sport.RUN), session("brick", Sport.BRICK, 90)
    schedule = week(placed(run, 1, 7), placed(brick, 5, 8))
    acts = [activity("run", 1, 7, 40), activity("bike", 4, 8, 60), activity("run", 4, 10, 25)]
    for a in acts:
        store.save_activity(a)
    times = iter(datetime(2027, 1, 16, h, tzinfo=UTC) for h in range(8, 20))
    links.link(store, schedule, "run", acts[0], next(times))
    links.link(store, schedule, "run", acts[2], next(times))
    assert store.links(MONDAY) == {key(acts[2]): (MONDAY, "run")}
    for a in acts:
        links.link(store, schedule, "brick", a, next(times))
    # The latest two.
    assert store.links(MONDAY) == {key(acts[1]): (MONDAY, "brick"), key(acts[2]): (MONDAY, "brick")}
    other_week = activity("run", 8, 7, 30)
    store.save_activity(other_week)
    try:
        links.link(store, schedule, "run", other_week, next(times))
    except ValueError as e:
        assert "another week" in str(e)
    else:
        raise AssertionError("an activity from another week was linked")


# The app: link and unlink from both sides


def _client(tmp_path, today: date, now: datetime) -> TestClient:
    from tri_planner.web.app import create_app

    return sign_in(TestClient(create_app(tmp_path / "t.db", today=lambda: today, now=lambda: now)))


def _solved(tmp_path, today: date):
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(plan_start=START, race_date=START + timedelta(weeks=20)))
    ensure_solved(store, monday_of(today))  # planned from its Monday, so its first days hold sessions
    week = week_for(store.settings(), monday_of(today))
    return store, week, week_schedule(store, week, today)


def _first(schedule: Schedule) -> Placement:
    """The week's first swim, ride or run on Monday or Tuesday."""
    return min((p for p in schedule.placements if p.day <= 1 and p.session.endurance), key=lambda p: (p.day, p.start))


def rowing(day: int, hour: int, minutes: float, sid: str, monday: date) -> Activity:
    """Another sport, which no session takes by itself."""
    return activity("other", day, hour, minutes, type_key="indoor_rowing", sid=sid, monday=monday)


def test_link_and_unlink_from_the_session(tmp_path):
    today = START + timedelta(days=9)  # week 2's Wednesday
    store, week, schedule = _solved(tmp_path, today)
    monday = week.start
    p = _first(schedule)
    # Done the next day as another sport: automatic matching leaves the session missed, the activity not planned.
    done = rowing(p.day + 1, 13, p.total_minutes, "instead", monday)
    store.save_activity(done)
    store.save_activity(activity("bike", 0, 5, 1, sid="tracked-from", monday=START))
    assert actuals_for(store, schedule, today).session(p).status is Status.MISSED
    store.close()
    now = datetime.combine(today, time(12), tzinfo=UTC)
    page = f"/session/{monday.isoformat()}/{p.session.id}"
    with _client(tmp_path, today, now) as c:
        missed = c.get(page).text
        assert "Link an activity…" in missed and "?link=1" in missed
        picker = c.get(page, params={"link": "1"}).text
        assert "Link an activity</h3>" in picker and 'value="test:instead"' in picker and "Not planned" in picker
        r = c.post(f"{page}/link", data={"activity": "test:instead", "back": page}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == page
        linked = c.get(page).text
        assert "Linked by you" in linked and "You linked" in linked and "Unlink</button>" in linked
        assert ">Sport</td>" in linked  # another sport: no pace or distance against the plan's
        week_html = c.get(f"/week/{monday.isoformat()}").text
        assert "Linked by you" in week_html and "link=test%3Ainstead" not in week_html
        # An activity from another week, or none, is refused.
        assert c.post(f"{page}/link", data={"activity": "test:nothing"}).status_code == 400
        r = c.post(f"{page}/unlink", data={"back": page}, follow_redirects=False)
        assert r.headers["location"] == page
        assert "Linked by you" not in c.get(page).text
        assert "link=test%3Ainstead" in c.get(f"/week/{monday.isoformat()}").text  # not planned again


def test_link_from_an_activity_on_the_week_and_today(tmp_path):
    today = START + timedelta(days=9)
    store, week, schedule = _solved(tmp_path, today)
    monday = week.start
    p = _first(schedule)
    done = rowing(2, 5, 30, "today", monday)  # this morning, before any session
    store.save_activity(done)
    store.save_activity(activity("bike", 0, 5, 1, sid="tracked-from", monday=START))
    store.close()
    now = datetime.combine(today, time(12), tzinfo=UTC)
    with _client(tmp_path, today, now) as c:
        html = c.get("/today").text
        assert "Done but not planned" in html and "Link to a planned session…" in html
        assert f"/week/{monday.isoformat()}?link=test:today&amp;from=today#link" in html
        week_url = f"/week/{monday.isoformat()}"
        assert "Link to a planned session…" in c.get(week_url).text  # the unplanned card's menu
        panel = c.get(week_url, params={"link": "test:today", "from": "today"}).text
        assert "to a planned session</h2>" in panel and f'value="{p.session.id}"' in panel and "Missed" in panel
        # On a phone, the same list in a sheet (the desktop's dialog is hidden there).
        assert 'id="sheet"' in panel and "Pick the planned session it counts as" in panel
        # A session of today in its actions sheet: Link an activity….
        todays = [q for q in schedule.placements if q.day == 2]
        sheets = [c.get(week_url, params={"act": f"s:{q.session.id}"}).text for q in todays]
        assert any("Link an activity…" in html for html in sheets if "acts-list" in html) or not any(
            "acts-list" in html for html in sheets
        )
        r = c.post(
            f"{week_url}/link",
            data={"activity": "test:today", "session": p.session.id, "back": "today"},
            follow_redirects=False,
        )
        assert r.headers["location"] == "/today"
        assert "Done but not planned" not in c.get("/today").text
        week_html = c.get(week_url).text
        assert "Linked by you" in week_html and "Unlink activity" in week_html
        # Unlink from the week card's menu.
        unlink = f"/session/{monday.isoformat()}/{p.session.id}/unlink"
        r = c.post(unlink, data={"back": "week"}, follow_redirects=False)
        assert r.headers["location"] == week_url
        assert "Done but not planned" in c.get("/today").text


# What reads done sessions uses the link


def test_a_link_replaces_a_log_in_load_and_the_seasons_hours(tmp_path):
    today = START + timedelta(days=9)
    store, week, schedule = _solved(tmp_path, today)
    monday = week.start
    p = _first(schedule)
    store.save_activity(activity("bike", 0, 5, 1, sid="tracked-from", monday=START))
    start = datetime.combine(monday, p.start, tzinfo=UTC)
    store.save_log(SessionLog(monday, p.session.id, p.session.sport.value, p.session.name, start, "done", 90, 6, start))
    s = store.settings()
    tz = s.zone()
    logged_hours = done_minutes_by_week(store)[monday]
    logged_load, _ = load.actual_by_day(store, s, today, tz)
    # The athlete links what they really did, the next day: the log stops counting, the activity counts once.
    done = activity("swim" if p.session.sport is not Sport.SWIM else "run", p.day + 1, 21, 40, sid="x", monday=monday)
    store.save_activity(done)
    assert done_minutes_by_week(store)[monday] == logged_hours + 40  # the log and the activity, before the link
    links.link(store, schedule, p.session.id, done, datetime.combine(today, time(12), tzinfo=UTC))
    hours = done_minutes_by_week(store)
    linked_load, _ = load.actual_by_day(store, s, today, tz)
    assert hours[monday] == logged_hours + 40 - 90
    assert linked_load.get(monday, 0) < logged_load.get(monday, 0)  # the log's load is gone
    result = actuals_for(store, schedule, today).session(p)
    assert result.linked and result.log is None and result.activities == (done,)


def test_the_missed_session_rule_does_not_make_up_a_linked_key_session(tmp_path):
    today = START + timedelta(days=13)  # week 2's Sunday: every key session but Sunday's is over
    store, week, schedule = _solved(tmp_path, today)
    monday = week.start
    key_session = next(p for p in sorted(schedule.placements, key=lambda p: p.day) if p.session.key and p.day < 6)
    store.save_activity(activity("bike", 0, 5, 1, sid="tracked-from", monday=START))
    edits = store.edits(monday)
    missed = missed_sessions(week, schedule, actuals_for(store, schedule, today), edits)
    assert key_session.session.id in {a.change.session for a in missed}
    done = rowing(key_session.day, 20, key_session.total_minutes, "instead", monday)
    store.save_activity(done)
    links.link(store, schedule, key_session.session.id, done, datetime.combine(today, time(12), tzinfo=UTC))
    missed = missed_sessions(week, schedule, actuals_for(store, schedule, today), edits)
    assert key_session.session.id not in {a.change.session for a in missed}


def test_planner_details_say_done_linked_by_you(tmp_path):
    today = START + timedelta(days=9)
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(plan_start=START, race_date=START + timedelta(weeks=20), show_planner_details=True))
    ensure_solved(store, monday_of(today))
    week = week_for(store.settings(), monday_of(today))
    schedule = week_schedule(store, week, today)
    p = _first(schedule)
    store.save_activity(activity("bike", 0, 5, 1, sid="tracked-from", monday=START))
    done = rowing(p.day + 1, 13, p.total_minutes, "instead", week.start)
    store.save_activity(done)
    links.link(store, schedule, p.session.id, done, datetime.combine(today, time(12), tzinfo=UTC))
    store.close()
    with _client(tmp_path, today, datetime.combine(today, time(12), tzinfo=UTC)) as c:
        page = c.get(f"/week/{week.start.isoformat()}/details").text
        assert "sessions-h" in page  # the week's stored details
        assert "Done, linked by you</span>" in page and "Done, linked by you: Indoor rowing." in page
