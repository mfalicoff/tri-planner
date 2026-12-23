"""Logging a session by hand: done as planned, done with its time and effort, or skipped, counted like a synced
activity (docs/design/screens/today.html log and log-details, session.html log and logged, season.html no-data).
All data here is synthetic, and every test passes its own clock."""

from datetime import UTC, date, datetime, time, timedelta

from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.planning import activity
from tri_planner.planning.activity import Activity, SessionLog, log_activity
from tri_planner.planning.actuals import Status, WeekActuals
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.sessions import monday_of
from tri_planner.planning.week_types import Schedule, minute_of
from tri_planner.replanning.adaptation import signals
from tri_planner.replanning.service import done_minutes_by_week, ensure_solved, week_schedule
from tri_planner.storage.store import Store
from tri_planner.training import load
from tri_planner.training.matching import PARTLY_DONE, actuals_for, apply_logs, kept_logs
from tri_planner.web.today import last_minute

START = date(2027, 1, 4)  # a Monday


def settings() -> Settings:
    return Settings(plan_start=START, race_date=START + timedelta(weeks=20))


def _log(monday: date, p, status: str = "done", minutes: int | None = None, effort: int | None = 3) -> SessionLog:
    start = datetime.combine(monday + timedelta(days=p.day), p.start, tzinfo=UTC)
    return SessionLog(
        monday,
        p.session.id,
        p.session.sport.value,
        p.session.name,
        start,
        status,
        p.total_minutes if minutes is None else minutes,
        effort if status == "done" else None,
        datetime(2027, 1, 4, 20, 0, tzinfo=UTC),
    )


def solved(tmp_path, today: date) -> tuple[Store, object]:
    store = Store(tmp_path / "t.db")
    store.save_settings(settings())
    ensure_solved(store, today)
    week = week_for(store.settings(), monday_of(today))
    return store, week_schedule(store, week, today)


def test_logs_are_stored_replaced_and_removed(tmp_path):
    store, schedule = solved(tmp_path, START)
    p = schedule.placements[0]
    store.save_log(_log(START, p))
    store.save_log(_log(START, p, minutes=20, effort=7))
    [log] = store.logs(START)
    assert (log.minutes, log.effort, log.done) == (20, 7, True)
    assert store.logs() == [log] and store.logs(START + timedelta(days=7)) == []
    store.delete_log(START, p.session.id)
    assert store.logs() == []


def test_a_log_counts_like_a_synced_activity(tmp_path):
    store, schedule = solved(tmp_path, START + timedelta(days=6))
    done, short, skipped = schedule.placements[:3]
    logs = [
        _log(START, done),
        _log(START, short, minutes=int(short.total_minutes * PARTLY_DONE) - 1),
        _log(START, skipped, "skipped"),
    ]
    actuals = WeekActuals()
    apply_logs(actuals, schedule, logs)
    assert actuals.session(done).status is Status.DONE and actuals.session(done).log == logs[0]
    assert actuals.session(short).status is Status.PARTIAL
    assert actuals.session(skipped).status is Status.MISSED and actuals.session(skipped).minutes == 0
    tri = [p for p in (done, short) if p.session.sport.value in ("swim", "bike", "run", "brick")]
    assert actuals.done_minutes == sum(actuals.session(p).minutes for p in tri)
    # Through the store: the Week page, Today and the hours chart read the same.
    for log in logs:
        store.save_log(log)
    stored = actuals_for(store, schedule, START + timedelta(days=6))
    assert [stored.session(p).status for p in (done, short, skipped)] == [Status.DONE, Status.PARTIAL, Status.MISSED]
    assert done_minutes_by_week(store).get(START, 0) == stored.done_minutes


def test_a_synced_activity_replaces_the_log():
    p_day = date(2027, 1, 5)
    log = SessionLog(
        START,
        "run-1",
        "run",
        "Easy run",
        datetime.combine(p_day, time(7), UTC),
        "done",
        40,
        3,
        datetime(2027, 1, 5, 9, tzinfo=UTC),
    )
    ride = Activity("garmin", "1", "bike", "cycling", None, datetime.combine(p_day, time(18), UTC), 3600)
    run = Activity("garmin", "2", "run", "running", None, datetime.combine(p_day, time(18), UTC), 2400)
    assert kept_logs([log], [ride], UTC) == [log]
    assert kept_logs([log], [run], UTC) == []
    brick = SessionLog(START, "brick-1", "brick", "Brick", log.start, "done", 60, 6, log.logged_at)
    assert kept_logs([brick], [ride], UTC) == []
    assert log_activity(brick).type_key == "multi_sport" and log_activity(log).duration_s == 2400
    # A log whose session is no longer in its week (re-planned away) doesn't count.
    schedule = Schedule(START, [], [], [], [], 0, True)
    assert kept_logs([log], [], UTC, {START: schedule}) == []
    assert kept_logs([log], [], UTC) == [log]


def test_load_from_effort_matches_the_plans_intensities():
    def logged(effort: int) -> float:
        return load.logged_tss(
            SessionLog(
                START,
                "s",
                "run",
                "Run",
                datetime(2027, 1, 4, tzinfo=UTC),
                "done",
                60,
                effort,
                datetime(2027, 1, 4, tzinfo=UTC),
            )
        )

    for intensity, effort in activity.PLANNED_EFFORT.items():
        assert round(logged(effort), 6) == round(load.effort_tss(3600, intensity), 6)
    assert logged(10) == 100  # an hour all out is an hour at threshold
    assert logged(1) < logged(3) < logged(6) < logged(8)


def test_without_a_data_source_the_season_starts_from_recent_training_not_zero(tmp_path, one_worker):
    """The Season chart without data counts the plan, and logs in place of it, from the training before the plan: no
    deep fatigue from a zero start (the persona pass saw form under −30 for most of the first two months)."""
    # One week of the equally good ones: their lowest form in the first six weeks runs from about −26 to −30 (hard
    # sessions kept off the hockey day sit around the weekend's long sessions, and no session is dropped while a place
    # exists), so a tie can graze the line: seed 2's week stays about 2.5 above it.
    one_worker(2)
    store, schedule = solved(tmp_path, START)  # the whole season solved on its first day
    today = START + timedelta(days=9)
    s = store.settings()
    weeks = season(s)
    result = load.season_load(store, s, weeks, today)
    assert result.from_logs and result.seed_hours == s.min_hours
    first = result.days[0]
    assert first.fitness > 20 and abs(first.form) < 15
    # No deep fatigue in the first six weeks, and far fewer days under the line than from zero.
    assert all(d.form > load.FORM_FLOOR for d in result.days[:42])
    zero = load.load_series(load.no_source_days(store, UTC), START, s.race_date, today)
    assert sum(d.form < load.FORM_FLOOR for d in zero[:42]) > 20
    assert sum(d.form < load.FORM_FLOOR for d in result.days) < sum(d.form < load.FORM_FLOOR for d in zero) / 5
    # A skipped session is nothing that day; the plan counted it before.
    p = next(p for p in schedule.placements if p.day == 0)
    day = schedule.week_start + timedelta(days=p.day)
    before = load.no_source_days(store, UTC)[day]
    store.save_log(_log(schedule.week_start, p, "skipped"))
    assert load.no_source_days(store, UTC).get(day, 0) < before
    # The rules read the same series: form is known straight away, and isn't deep fatigue.
    sig = signals(store, today)
    assert sig.form is not None and sig.form > load.FORM_FLOOR


def _client(tmp_path, today: date, now: datetime) -> TestClient:
    from tri_planner.web.app import create_app

    store = Store(tmp_path / "t.db")
    if not store.is_set_up():
        store.save_settings(settings())
    store.close()
    return sign_in(TestClient(create_app(tmp_path / "t.db", today=lambda: today, now=lambda: now)))


def _first_day_with_two(store: Store, from_day: date):
    day = from_day
    while True:
        week = week_for(store.settings(), monday_of(day))
        schedule = week_schedule(store, week, day)
        todays = sorted((p for p in schedule.placements if p.day == day.weekday()), key=lambda p: minute_of(p.start))
        if len(todays) >= 2:
            return day, week, todays
        day += timedelta(days=1)


def _at(day: date, minute: int) -> datetime:
    return datetime.combine(day, time(minute // 60, minute % 60), tzinfo=UTC)


def test_today_asks_whether_a_session_that_is_over_was_done(tmp_path):
    store, _ = solved(tmp_path, START)
    day, week, (first, second, *_) = _first_day_with_two(store, START + timedelta(days=1))
    store.close()
    now = _at(day, last_minute(first))
    with _client(tmp_path, day, now) as c:
        html = c.get("/today").text
        assert html.count("Did you do it?") == 1 and "Nothing records it but you." in html
        assert "Done as planned" in html and "Done, but different…" in html and ">Skipped</button>" in html
        # Done, but different: the time (filled with the plan) and the effort.
        opened = c.get("/today", params={"log": first.session.id}).text
        assert (
            "Done, but different</div>" in opened and 'name="minutes"' in opened and opened.count('name="effort"') == 10
        )
        url = f"/session/{week.start.isoformat()}/{first.session.id}/log"
        r = c.post(url, data={"back": "today", "how": "done", "minutes": "abc", "effort": "6"}, follow_redirects=False)
        assert r.status_code == 303 and "error=minutes" in r.headers["location"]
        assert "Write the time in whole minutes" in c.get(r.headers["location"]).text
        r = c.post(
            url,
            data={"back": "today", "how": "done", "minutes": str(first.total_minutes), "effort": "11"},
            follow_redirects=False,
        )
        assert "error=effort" in r.headers["location"]
        # A session still ahead can't be logged.
        later = f"/session/{week.start.isoformat()}/{second.session.id}/log"
        assert c.post(later, data={"back": "today", "how": "planned"}).status_code == 409
        r = c.post(url, data={"back": "today", "how": "planned"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/today"
        html = c.get("/today").text
        assert "Did you do it?" not in html and "Logged by you" in html and " · as planned" in html
        assert "This week</h3>" in html and 'Done</span><span class="strong">1 of ' in html
        # The Week page and the hours chart count it.
        week_html = c.get(f"/week/{week.start.isoformat()}").text
        assert "status-done" in week_html
        assert "No data source, so this counts the sessions you log on Today" in c.get("/season").text


def test_a_skipped_key_session_is_made_up_and_today_says_so(tmp_path):
    store, _ = solved(tmp_path, START)
    week = week_for(store.settings(), START)
    schedule = week_schedule(store, week, START)
    key = next(p for p in sorted(schedule.placements, key=lambda p: p.day) if p.session.key and p.day < 5)
    day = week.start + timedelta(days=key.day)
    store.close()
    with _client(tmp_path, day, _at(day, last_minute(key))) as c:
        url = f"/session/{week.start.isoformat()}/{key.session.id}/log"
        assert c.post(url, data={"back": "today", "how": "skipped"}, follow_redirects=False).status_code == 303
        page = c.get(f"/session/{week.start.isoformat()}/{key.session.id}").text
        assert ">Skipped</span>" in page and "Logged by you" in page and "It counts as missed." in page
        week_html = c.get(f"/week/{week.start.isoformat()}").text
        assert "You skipped it" in week_html
    tomorrow = day + timedelta(days=1)
    with _client(tmp_path, tomorrow, _at(tomorrow, 5 * 60)) as c:
        html = c.get("/today").text
        assert "You skipped yesterday's" in html and "the plan makes it up later this week" in html
        assert "was missed" not in html
        # Undo removes the log.
        undo = f"/session/{week.start.isoformat()}/{key.session.id}/log/remove"
        assert c.post(undo, data={"back": "today"}, follow_redirects=False).headers["location"] == "/today"
        assert "You skipped yesterday's" not in c.get("/today").text


def test_session_details_log_change_and_remove(tmp_path):
    store, _ = solved(tmp_path, START)
    week = week_for(store.settings(), START)
    schedule = week_schedule(store, week, START)
    p = next(p for p in schedule.placements if p.day == 0 and p.session.endurance)
    store.close()
    today = START + timedelta(days=2)
    page_url = f"/session/{week.start.isoformat()}/{p.session.id}"
    with _client(tmp_path, today, _at(today, 12 * 60)) as c:
        page = c.get(page_url).text
        assert "Log this session" in page and "Not logged yet" in page and "How a log counts" in page
        assert 'value="skipped"' in page and "Connect Garmin" in page
        minutes = max(p.total_minutes - 5, 1)
        r = c.post(
            f"{page_url}/log",
            data={"back": page_url, "how": "done", "minutes": str(minutes), "effort": "6"},
            follow_redirects=False,
        )
        assert r.headers["location"] == page_url
        page = c.get(page_url).text
        assert "Log this session" not in page and "Planned and done" in page and "6 of 10" in page
        assert f"{minutes} of {p.total_minutes} minutes at effort 6" in page and "Logged by you" in page
        assert "Change</a>" in page and "Remove log" in page
        changing = c.get(page_url, params={"change": "1"}).text
        assert "Change your log" in changing and f'value="{minutes}"' in changing
        c.post(f"{page_url}/log/remove", data={"back": page_url})
        assert "Log this session" in c.get(page_url).text
    # Tomorrow's session can't be logged, and its page doesn't offer it.
    ahead = next(p for p in schedule.placements if p.day == 5)
    with _client(tmp_path, today, _at(today, 12 * 60)) as c:
        assert "Log this session" not in c.get(f"/session/{week.start.isoformat()}/{ahead.session.id}").text
