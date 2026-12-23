"""How a done session felt (`feel`): the effort out of 10 and the note on a synced activity or a log by hand. They
survive a sync, a link and an unlink, never change a load that something measured, and an effort well above the
session's intent is shown as such. Synthetic data only; every test passes its own clock."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_links import MONDAY, activity, key, placed, session, week

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import PLANNED_EFFORT, Activity, SessionLog
from tri_planner.planning.actuals import Result, Status
from tri_planner.planning.sessions import Sport
from tri_planner.sending import calendar_feed
from tri_planner.sources import hr_zones, macrofactor
from tri_planner.storage.store import Feel, Store
from tri_planner.training import feel, links, load
from tri_planner.training.load import EffortFelt, effort_felt
from tri_planner.web.app import create_app

NOW = datetime(2027, 1, 13, 20, tzinfo=UTC)
TODAY = NOW.date()
HARD = Feel(8, "Heavy legs from the start")


@pytest.fixture
def store(tmp_path) -> Store:
    s = Store(tmp_path / "t.db")
    s.save_settings(Settings(plan_start=date(2027, 1, 4), race_date=date(2027, 5, 23)))
    return s


def say(store: Store, a: Activity, said: Feel = HARD) -> None:
    store.save_feel(a.source, a.source_id, said, now=NOW)


def said_by(store: Store) -> list[tuple[Activity, Feel | None, int | None]]:
    return store.feels(MONDAY, MONDAY + timedelta(days=7))


def felt(store: Store) -> dict:
    return feel.feels(store, store.activities(), UTC)


def log_of(p, minutes=40, effort=6, note="By hand", monday=MONDAY, picked=True) -> SessionLog:
    start = datetime.combine(monday + timedelta(days=p.day), p.start, tzinfo=UTC)
    s = p.session
    return SessionLog(monday, s.id, s.sport.value, s.name, start, "done", minutes, effort, start, note, picked)


# Stored by activity


def test_it_survives_a_sync_a_link_and_an_unlink(store):
    schedule = week(placed(session("run", Sport.RUN), 1, 7), placed(session("swim", Sport.SWIM), 2, 7))
    run = activity("run", 1, 7, 40)
    store.save_activity(run)
    say(store, run)
    store.save_activity(replace(run, name="Renamed", avg_hr=141))  # synced again
    assert felt(store) == {key(run): HARD}
    links.link(store, schedule, "swim", run, NOW)
    assert felt(store) == {key(run): HARD}
    store.save_activity(run)
    store.unlink_session(MONDAY, "swim")
    assert felt(store) == {key(run): HARD}


def test_it_goes_with_its_activity(store):
    run = activity("run", 1, 7, 40)
    store.save_activity(run)
    say(store, run)
    with store.db:
        store.db.execute("delete from activities")
    assert said_by(store) == [] and not store.db.execute("select 1 from activity_feels").fetchone()


def test_a_strength_import_sent_again_keeps_it_and_the_link(store):
    macrofactor.ensure_tables(store)
    day = MONDAY + timedelta(days=1)
    csv = f"date,exercise,sets,reps,weight (kg)\n{day},Back Squat,3,5,80\n".encode()
    macrofactor.save(store, macrofactor.read_file(csv), UTC, NOW)
    [lift] = store.activities()
    say(store, lift)
    store.link(lift, MONDAY, "strength-1", now=NOW)
    macrofactor.save(store, macrofactor.read_file(csv), UTC, NOW)
    assert felt(store) == {key(lift): HARD} and store.links() == {key(lift): (MONDAY, "strength-1")}
    # A workout no longer in the file goes, and what was said with it.
    other = f"date,exercise,sets,reps,weight (kg)\n{day},Bench Press,3,5,60\n".encode()
    export = macrofactor.read_file(other)
    macrofactor.save(store, replace(export, workouts=[]), UTC, NOW)
    assert store.activities() == [] and said_by(store) == []


def test_a_better_recording_of_the_same_training_takes_it(store):
    phone = activity("run", 1, 7, 40, sid="phone")
    store.save_activity(phone)
    say(store, phone)
    watch = replace(activity("run", 1, 7, 41, sid="watch"), avg_hr=140)
    store.save_activity(watch)
    assert store.activities() == [watch] and felt(store) == {key(watch): HARD}
    say(store, watch, Feel(4))
    assert felt(store) == {key(watch): Feel(4)}


# A log by hand


def test_a_log_an_activity_replaced_hands_it_over(store):
    p = placed(session("run", Sport.RUN), 1, 7)
    store.save_log(log_of(p))
    assert store.logs() == [log_of(p)]
    evening, run = activity("run", 1, 18, 30), activity("run", 1, 8, 40)
    store.save_activity(evening)
    store.save_activity(run)
    assert felt(store) == {key(run): Feel(6, "By hand")}
    # Linked elsewhere, it takes it along.
    schedule = week(p, placed(session("swim", Sport.SWIM), 2, 7))
    links.link(store, schedule, "swim", run, NOW)
    assert felt(store)[key(run)] == Feel(6, "By hand")
    # Cleared on the activity, the log's doesn't come back.
    say(store, run, Feel())
    assert key(run) not in felt(store)


def test_a_link_to_a_logged_session_takes_its_log_and_an_unlink_gives_it_back(store):
    p = placed(session("swim", Sport.SWIM), 1, 7)
    store.save_log(log_of(p))
    row = activity("other", 2, 7, 40, type_key="indoor_rowing")
    store.save_activity(row)
    assert felt(store) == {}
    links.link(store, week(p), "swim", row, NOW)
    assert felt(store) == {key(row): Feel(6, "By hand")}
    store.unlink_session(MONDAY, "swim")
    assert felt(store) == {} and store.logs() == [log_of(p)]


def test_a_bricks_ride_and_run_have_one(store):
    ride, run = activity("bike", 5, 8, 60), activity("run", 5, 9, 20)
    both = Result(Status.DONE, 80, (ride, run))
    assert feel.session_feel(both, {key(ride): HARD, key(run): HARD}) == HARD
    apart = {key(ride): Feel(4, "Windy"), key(run): Feel(8, "Hot")}
    assert feel.session_feel(both, apart) == Feel(5, "Windy\nHot")
    assert feel.session_feel(both, {key(run): Feel(8)}) == Feel(8)
    assert feel.session_feel(both, {}) == Feel()


# Load


@pytest.mark.parametrize(
    ("sport", "measured", "method"),
    [
        ("bike", {"avg_power": 180.0}, "power"),
        ("run", {"distance_m": 8000.0}, "pace"),
        ("run", {"avg_hr": 150.0}, "heart rate"),
    ],
)
def test_the_effort_never_changes_a_measured_load(store, sport, measured, method):
    store.save_settings(
        store.settings().model_copy(update={"ftp_w": 250, "run_threshold_s_per_km": 280, "threshold_hr": 170})
    )
    hr_zones.save_heart_rate_zones(store, {"default": hr_zones.HeartRateZones(resting_hr=50)})
    a = replace(activity(sport, 1, 7, 40), **measured)
    store.save_activity(a)
    before = load.actual_by_day(store, store.settings(), TODAY, UTC)
    assert before[1] == {method: 1}
    say(store, a, Feel(10))
    assert load.actual_by_day(store, store.settings(), TODAY, UTC) == before


def test_the_effort_scores_an_activity_nothing_measured(store):
    run = activity("run", 1, 7, 60)
    store.save_activity(run)
    day = MONDAY + timedelta(days=1)
    assert load.actual_by_day(store, store.settings(), TODAY, UTC)[0][day] == pytest.approx(42.25)  # taken as easy
    say(store, run, Feel(None, "Only a note"))
    assert load.actual_by_day(store, store.settings(), TODAY, UTC)[0][day] == pytest.approx(42.25)
    say(store, run, Feel(8))
    # As the same hour logged by hand at 8.
    assert load.actual_by_day(store, store.settings(), TODAY, UTC)[0][day] == pytest.approx(81)


# The effort against the session's intent


def test_effort_against_the_sessions_intent():
    for intensity, planned in PLANNED_EFFORT.items():
        assert effort_felt(planned + 1, intensity) is EffortFelt.NORMAL
        assert effort_felt(planned + 2, intensity) is EffortFelt.ABOVE
        assert effort_felt(1, intensity) is EffortFelt.NORMAL
        assert effort_felt(None, intensity) is EffortFelt.UNKNOWN
    assert effort_felt(9, None) is EffortFelt.UNKNOWN
    assert effort_felt(10, "hard", all_out=True) is EffortFelt.NORMAL  # a threshold test


def test_reading_what_was_typed():
    assert feel.read_note("  one\r\ntwo\x00\x1b \n") == "one\ntwo"
    assert feel.read_note(" \n ") is None
    assert len(feel.read_note("é" * feel.NOTE_LENGTH)) == feel.NOTE_LENGTH
    with pytest.raises(ValueError, match="280"):
        feel.read_note("x" * (feel.NOTE_LENGTH + 1))
    assert feel.read_effort("") is None and feel.read_effort("10") == 10
    for bad in ("0", "11", "x", "²", "-1"):
        with pytest.raises(ValueError):
            feel.read_effort(bad)


# The pages


@pytest.fixture
def client(store, tmp_path):
    """The app on Wednesday evening of the plan's second week, its first swim, ride or run of Monday or Tuesday done."""
    from tri_planner.replanning.service import ensure_solved

    ensure_solved(store, MONDAY)
    schedule = store.schedule(MONDAY)
    p = next(p for p in schedule.placements if p.day < 2 and p.session.sport.value in ("swim", "bike", "run"))
    start = datetime.combine(MONDAY + timedelta(days=p.day), p.start, tzinfo=UTC)
    done = Activity("garmin", "a 1", p.session.sport.value, "x", "Done", start, p.total_minutes * 60, utc_offset_min=0)
    store.save_activity(done)
    extra = Activity("garmin", "x", "other", "climbing", "Climb", start + timedelta(hours=1), 3600, utc_offset_min=0)
    store.save_activity(extra)
    with TestClient(create_app(tmp_path / "t.db", today=lambda: TODAY, now=lambda: NOW)) as c:
        sign_in(c)
        c.placement, c.done, c.extra = p, done, extra
        yield c


def test_a_done_session_takes_an_effort_and_a_note(client, store):
    page = f"/session/{MONDAY}/{client.placement.session.id}"
    assert 'id="feel"' in client.get(page).text and "Well above" not in client.get(page).text
    r = client.post(
        f"{page}/feel", data={"effort": "10", "note": "Legs <script>alert(1)</script>\nheavy", "back": page}
    )
    assert r.status_code == 200 and "Effort 10 of 10 · All out" in r.text
    assert "Legs &lt;script&gt;alert(1)&lt;/script&gt;\nheavy" in r.text and "<script>alert" not in r.text
    assert "Well above what" in r.text and "early sign of fatigue" in r.text
    assert said_by(store)[0][1] == Feel(10, "Legs <script>alert(1)</script>\nheavy")
    # The form again, filled in, and what it refuses.
    assert 'value="10" data-word="All out" checked' in client.get(f"{page}?feel=1").text
    r = client.post(f"{page}/feel", data={"effort": "11", "back": f"{page}?from=today"}, follow_redirects=False)
    assert r.headers["location"] == f"{page}?from=today&feel=1&error=effort#feel"
    assert "Pick how hard it felt" in client.get(r.headers["location"]).text
    r = client.post(f"{page}/feel", data={"note": "x" * 281, "back": "https://example.com"}, follow_redirects=False)
    assert r.headers["location"] == f"{page}?feel=1&error=note#feel"
    assert said_by(store)[0][1].effort == 10
    client.post(f"{page}/feel", data={"effort": "10", "note": "x", "remove": "1", "back": page})
    assert not said_by(store)[0][1] and "Effort 10" not in client.get(page).text


def test_a_session_not_done_takes_none(client, store):
    ahead = next(p for p in store.schedule(MONDAY).placements if p.day > 2)
    page = f"/session/{MONDAY}/{ahead.session.id}"
    assert 'id="feel"' not in client.get(page).text
    assert client.post(f"{page}/feel", data={"effort": "5"}).status_code == 409
    assert client.post(f"/session/{MONDAY}/nothing-9/feel", data={"effort": "5"}).status_code == 404


def test_an_activity_that_wasnt_planned_takes_them_too(client, store):
    r = client.post("/activity/garmin/x/feel", data={"effort": "9", "note": "New wall"})
    assert "Effort 9 of 10 · Very, very hard" in r.text and "New wall" in r.text
    assert "Well above" not in r.text  # nothing planned to compare it with
    assert client.post("/activity/garmin/gone/feel", data={"effort": "9"}).status_code == 404
    # Done for a session, it is said on the session's page.
    r = client.get("/activity/garmin/a%201")
    assert "Counts for" in r.text and 'id="feel"' not in r.text


def test_a_log_by_hand_takes_a_note_and_todays_form_keeps_it(client, store):
    with store.db:
        store.db.execute("delete from activities")
    page = f"/session/{MONDAY}/{client.placement.session.id}"
    assert 'name="note"' in client.get(page).text
    r = client.post(f"{page}/log", data={"how": "done", "minutes": "30", "effort": "10", "note": "Hot & windy"})
    assert "Hot &amp; windy" in r.text and "Well above what" in r.text and "Effort 10 of 10" in r.text
    assert client.post(f"{page}/feel", data={"effort": "5"}).status_code == 409  # it has its own form
    client.post(f"{page}/log", data={"how": "done", "minutes": "35", "effort": "4"})  # Today's form has no note
    assert store.logs()[0].note == "Hot & windy" and store.logs()[0].effort == 4
    long = client.post(f"{page}/log", data={"how": "done", "minutes": "35", "effort": "4", "note": "x" * 281})
    assert "Keep the note to 280 characters" in long.text and store.logs()[0].note == "Hot & windy"
    client.post(f"{page}/log", data={"how": "skipped"})
    assert store.logs()[0].note is None


def test_notes_stay_out_of_the_calendar(client, store):
    say(store, client.done, Feel(8, "Private words"))
    text = calendar_feed.ics(calendar_feed.events(store, TODAY), NOW)
    assert "BEGIN:VEVENT" in text and "Private words" not in text
    assert "Private words" not in client.get("/today").text


def test_logs_saved_before_notes_are_read(tmp_path):
    path = tmp_path / "old.db"
    s = Store(path)
    p = placed(session("run", Sport.RUN), 1, 7)
    s.save_log(log_of(p, note=None))
    with s.db:
        s.db.execute("alter table session_logs drop column note")
    s.close()
    assert Store(path).logs() == [log_of(p, note=None)]
