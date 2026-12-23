"""The effort given on the watch at the end of a workout, from the FIT file's session message (`load.watch_effort`):
used without asking, typed over in the app and taken back, and read from files synced before the app knew it.
Synthetic FIT files only; every test passes its own clock."""

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from fitfile import fit_file
from signin import sign_in
from test_feel import log_of
from test_links import MONDAY, activity, key, placed, session, week

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import PLANNED_EFFORT, Activity
from tri_planner.planning.actuals import Result, Status
from tri_planner.planning.sessions import Sport
from tri_planner.replanning.service import ensure_solved
from tri_planner.sources import hr_zones
from tri_planner.storage.store import Feel, Store
from tri_planner.storage.sync_status import job_rows
from tri_planner.training import feel, links, load
from tri_planner.web.app import create_app

NOW = datetime(2027, 1, 13, 20, tzinfo=UTC)
TODAY = NOW.date()
DAY = MONDAY + timedelta(days=1)
SPORTS = {"swim": 5, "bike": 2, "run": 1, "strength": 10}


@pytest.fixture
def store(tmp_path) -> Store:
    s = Store(tmp_path / "t.db")
    s.save_settings(Settings(plan_start=date(2027, 1, 4), race_date=date(2027, 5, 23)))
    return s


def recorded(a: Activity, rpe: int | None = None) -> bytes:
    """The activity's file: a few seconds of records and a session, with ``workout_rpe`` when given."""
    samples = [{"timestamp": a.start + timedelta(seconds=i)} for i in range(3)]
    summary = {"timestamp": a.start, "start_time": a.start, "sport": SPORTS.get(a.sport, 0)}
    return fit_file(samples, summary if rpe is None else {**summary, "workout_rpe": rpe})


def felt(store: Store) -> dict:
    return feel.feels(store, store.activities(), UTC)


def day_load(store: Store) -> float:
    return load.actual_by_day(store, store.settings(), TODAY, UTC)[0][DAY]


# Reading the file


@pytest.mark.parametrize(
    ("rpe", "effort"),
    [
        (70, 7),
        (65, 7),
        (64, 6),
        (100, 10),
        (10, 1),
        (5, 1),
        (None, None),
        (0, None),
        (255, None),
        (101, None),
        (3, None),
    ],
)
def test_the_rating_in_the_file(rpe, effort):
    run = activity("run", 1, 7, 40)
    assert load.read_fit(recorded(run, rpe), run).effort == effort


def test_a_file_with_only_a_session_still_has_its_rating():
    run = activity("run", 1, 7, 40)
    data = fit_file([], {"timestamp": run.start, "workout_rpe": 40})
    assert load.read_fit(data, run).effort == 4


def test_a_multisport_file_gives_each_leg_its_own():
    first, ride, last = activity("run", 1, 7, 20), activity("bike", 1, 8, 60), activity("run", 1, 9, 20)

    def leg(a: Activity, rpe: int) -> dict:
        return {"timestamp": a.start, "start_time": a.start, "sport": SPORTS[a.sport], "workout_rpe": rpe}

    data = fit_file([{"timestamp": first.start}], [leg(first, 40), leg(ride, 60), leg(last, 90)])
    assert [load.read_fit(data, a).effort for a in (first, ride, last)] == [4, 6, 9]
    # Which leg can't be told: another sport, a start that fits neither run, the whole race, no activity.
    assert load.read_fit(data, activity("swim", 1, 7, 20)).effort is None
    assert load.read_fit(data, activity("run", 1, 12, 20)).effort is None
    assert load.read_fit(data, activity("other", 1, 7, 100, type_key="multi_sport")).effort is None
    assert load.read_fit(data).effort is None


# With what the athlete types


def test_it_is_used_until_another_is_typed_and_comes_back(store):
    run = activity("run", 1, 7, 40)
    store.save_activity(run, recorded(run, 70))
    load.read_fits(store, [run])
    assert felt(store) == {key(run): Feel(7, None, 7)} and felt(store)[key(run)].from_watch
    feel.save(store, [run], Feel(4, "Easy really"), NOW)
    assert felt(store) == {key(run): Feel(4, "Easy really", 7)} and not felt(store)[key(run)].from_watch
    store.save_activity(run, recorded(run, 80))  # synced again, with another file
    load.read_fits(store, [run])
    assert felt(store) == {key(run): Feel(4, "Easy really", 8)}
    # Its effort taken back, the note stays; then nothing typed.
    feel.save(store, [run], feel.typed(Feel(8, "Easy really"), Feel(watch=8)), NOW)
    assert felt(store) == {key(run): Feel(8, "Easy really", 8)} and felt(store)[key(run)].from_watch
    feel.save(store, [run], Feel(), NOW)
    assert felt(store) == {key(run): Feel(8, None, 8)}


def test_a_link_doesnt_turn_it_into_a_typed_one(store):
    run = activity("run", 1, 7, 40)
    store.save_activity(run, recorded(run, 70))
    load.read_fits(store, [run])
    links.link(store, week(placed(session("swim", Sport.SWIM), 2, 7)), "swim", run, NOW)
    assert felt(store) == {key(run): Feel(7, None, 7)}
    assert not store.db.execute("select 1 from activity_feels").fetchone()


def test_another_recording_of_the_same_run_hands_it_over(store):
    watch = activity("run", 1, 7, 40, sid="watch")
    strap = replace(activity("run", 1, 7, 41, sid="strap"), avg_hr=140)
    store.save_activity(watch, recorded(watch, 60))
    store.save_activity(strap)
    load.read_fits(store, [watch])
    assert store.activities() == [strap] and felt(store) == {key(strap): Feel(6, None, 6)}


def test_a_bricks_two_legs():
    ride, run = activity("bike", 5, 8, 60), activity("run", 5, 9, 20)
    both = Result(Status.DONE, 80, (ride, run))
    watch = {key(ride): Feel(4, None, 4), key(run): Feel(8, None, 8)}
    assert feel.session_feel(both, watch) == Feel(5, None, 5)
    over = {key(ride): Feel(7, None, 4), key(run): Feel(7, None, 8)}
    assert feel.session_feel(both, over) == Feel(7, None, 5)


# With a log by hand the activity replaced


def test_only_an_effort_picked_in_the_log_beats_it(store):
    p = placed(session("run", Sport.RUN), 1, 7)
    run = activity("run", 1, 7, 60)
    store.save_log(log_of(p, effort=3, picked=False))
    store.save_activity(run)
    assert felt(store) == {key(run): Feel(3, "By hand", planned=True)}  # the watch gave none: the plan's, as before
    assert day_load(store) == pytest.approx(load.tss(3600, load.effort_factor(3)))
    store.save_activity(run, recorded(run, 80))
    load.read_fits(store, [run])
    assert felt(store) == {key(run): Feel(8, "By hand", 8)}
    assert day_load(store) == pytest.approx(81)
    store.save_log(log_of(p, effort=3))
    assert felt(store) == {key(run): Feel(3, "By hand", 8)}
    assert day_load(store) == pytest.approx(load.tss(3600, load.effort_factor(3)))


def test_a_brick_the_watch_rated_one_leg_of_takes_no_planned_effort(store):
    ride, run = activity("bike", 1, 8, 60), activity("run", 1, 9, 20)
    store.save_log(log_of(placed(session("brick", Sport.BRICK), 1, 8), effort=3, picked=False))
    store.save_activity(ride, recorded(ride, 70))
    store.save_activity(run)
    load.read_fits(store, [ride])
    both = feel.session_feel(Result(Status.DONE, 80, (ride, run)), felt(store))
    assert both == Feel(7, "By hand", 7) and both.from_watch


def test_a_changed_note_or_a_link_doesnt_make_the_planned_effort_a_picked_one(store):
    p = placed(session("run", Sport.RUN), 1, 7)
    run = activity("run", 1, 7, 60)
    store.save_log(log_of(p, effort=3, picked=False))
    store.save_activity(run)
    for note in ("Windy", None):
        feel.save(store, [run], feel.typed(Feel(3, note), felt(store)[key(run)]), NOW)
        assert felt(store) == {key(run): Feel(3, note, planned=True)}
    links.link(store, week(p), "run", run, NOW)
    store.save_activity(run, recorded(run, 80))
    load.read_fits(store, [run])
    [said] = felt(store).values()
    assert said.effort == said.watch == 8 and not said.note
    feel.save(store, [run], Feel(), NOW)  # removed: nothing of the log comes back
    assert felt(store) == {key(run): Feel(8, None, 8)}


def test_logs_saved_before_they_kept_who_picked_the_effort(tmp_path, store):
    runs = [placed(session(f"run-{n}", Sport.RUN), n, 7) for n in range(3)]  # easy: 3 of 10
    store.save_schedule(week(*runs[:2]))
    for p, effort in zip(runs, (3, 5, 3), strict=True):
        store.save_log(log_of(p, effort=effort))
    with store.db:
        store.db.execute("alter table session_logs drop column effort_picked")
    store.close()
    # The planned effort wasn't picked; another was, and one whose session is gone can't be told, so it stays theirs.
    assert [log.picked for log in Store(tmp_path / "t.db").logs()] == [False, True, True]


@pytest.mark.parametrize(
    ("posts", "wins"),
    [
        ([{"how": "planned"}], False),
        ([{"how": "done", "minutes": "30", "effort": "planned"}], False),  # only the time changed
        ([{"how": "done", "minutes": "30", "effort": "9"}], True),
        ([{"how": "done", "minutes": "30", "effort": "9"}, {"how": "done", "minutes": "35", "effort": "9"}], True),
        ([{"how": "done", "minutes": "30", "effort": "9"}, {"how": "planned"}], False),
        ([{"how": "planned"}, {"how": "done", "minutes": "35", "effort": "planned", "note": "Windy"}], False),
    ],
)
def test_the_page_says_you_changed_it_only_for_an_effort_picked(tmp_path, store, posts, wins):
    ensure_solved(store, MONDAY)
    p = next(p for p in store.schedule(MONDAY).placements if p.day < 2 and p.session.sport.value in SPORTS)
    planned = str(PLANNED_EFFORT[p.session.intensity.value])
    page = f"/session/{MONDAY}/{p.session.id}"
    start = datetime.combine(MONDAY + timedelta(days=p.day), p.start, tzinfo=UTC)
    done = Activity("test", "a", p.session.sport.value, "x", "Done", start, p.total_minutes * 60, utc_offset_min=0)
    with TestClient(create_app(tmp_path / "t.db", today=lambda: TODAY, now=lambda: NOW)) as c:
        sign_in(c)
        for data in posts:
            assert (
                c.post(
                    f"{page}/log", data={k: planned if v == "planned" and k == "effort" else v for k, v in data.items()}
                ).status_code
                == 200
            )
        assert store.logs()[0].picked is wins
        store.save_activity(done, recorded(done, 20))
        text = c.get(page).text
    assert ("You changed it: your watch said 2" in text) is wins
    assert ("From your watch" in text) is not wins
    assert f"Effort {9 if wins else 2} of 10" in text
    assert ("Windy" in text) is ("note" in posts[-1])


# Load


def test_it_feeds_the_load_only_when_nothing_measured_does(store):
    run = activity("run", 1, 7, 60)
    store.save_activity(run, recorded(run, 80))
    assert day_load(store) == pytest.approx(81)  # taken as easy, it was 42
    hr_zones.save_heart_rate_zones(store, {"default": hr_zones.HeartRateZones(threshold_hr=170, resting_hr=50)})
    store.save_activity(replace(run, avg_hr=150.0))
    measured = day_load(store)
    store.save_activity(replace(run, avg_hr=150.0), recorded(run, 20))
    assert day_load(store) == measured != pytest.approx(81)


# Files synced before the app read it


def old_summary(store: Store, a: Activity) -> None:
    kept = vars(load.read_fit(store.activity_fit(*key(a)), a))
    store.save_fit_summary(*key(a), {k: v for k, v in kept.items() if k != "effort"})


def test_an_old_cached_summary_is_read_again_in_the_background_not_by_a_page(store, monkeypatch):
    run, lift, plain = activity("run", 1, 7, 60), activity("strength", 1, 18, 60), activity("run", 2, 7, 60)
    for a, rpe in ((run, 80), (lift, 50), (plain, None)):
        store.save_activity(a, recorded(a, rpe))
    old_summary(store, run)
    broken, by_hand = activity("other", 2, 9, 30), activity("other", 2, 12, 30)
    store.save_activity(broken, b"not a FIT file")
    store.save_activity(by_hand)
    read = []
    real = load.read_fit
    monkeypatch.setattr(load, "read_fit", lambda data, a=None: read.append(key(a)) or real(data, a))
    load.fit_summaries(store, [run])
    assert read == [] and felt(store) == {}
    job = load.read_fits_job(store)
    monkeypatch.setattr(load.time, "sleep", lambda seconds: None)
    assert job.on()
    job.run()
    assert read == [key(broken), key(plain), key(lift), key(run)]  # the latest first, each once
    assert felt(store) == {key(run): Feel(8, None, 8), key(lift): Feel(5, None, 5)}
    assert not job.on() and load.fit_summary(store, broken) is None
    load.read_fits(store, [run, lift, plain, broken, by_hand])
    assert len(read) == 4


def test_the_job_stays_off_the_sync_status_page(tmp_path):
    app = create_app(tmp_path / "t.db", now=lambda: NOW)
    assert load.READ_FITS_JOB in app.state.jobs.jobs
    assert load.READ_FITS_JOB not in [r.name for r in job_rows(app.state.jobs, NOW, UTC)]
    assert asyncio.run(app.state.jobs.run(load.READ_FITS_JOB)).ok


# The page


def test_the_page_shows_it_without_asking(tmp_path, store):
    climb = activity("other", 1, 18, 60, type_key="climbing", sid="climb")
    store.save_activity(climb, recorded(climb, 60))
    store.save_fit_summary(*key(climb), {"laps": []})  # kept before the effort was read, the job not there yet
    page = "/activity/test/climb"
    with TestClient(create_app(tmp_path / "t.db", today=lambda: TODAY, now=lambda: NOW)) as c:
        sign_in(c)
        first = c.get(page).text
        assert "Effort 6 of 10 · Hard" in first and "From your watch" in first and 'name="effort"' not in first
        assert "Change or add a note" in first
        form = c.get(f"{page}?feel=1").text
        assert 'value="6" data-word="Hard" checked' in form
        assert "Use your watch" not in form and ">Remove<" not in form  # nothing typed to take back
        noted = c.post(f"{page}/feel", data={"effort": "6", "note": "New wall"}).text
        assert "From your watch" in noted and "New wall" in noted
        over = c.post(f"{page}/feel", data={"effort": "9", "note": "New wall"}).text
        assert "Effort 9 of 10" in over and "You changed it: your watch said 6" in over
        assert "Use your watch's 6" in c.get(f"{page}?feel=1").text
        back = c.post(f"{page}/feel", data={"effort": "9", "note": "New wall", "watch": "1"}).text
        assert "Effort 6 of 10" in back and "From your watch" in back and "New wall" in back
        c.post(f"{page}/feel", data={"effort": "9", "note": "x"})
        gone = c.post(f"{page}/feel", data={"effort": "9", "note": "x", "remove": "1"}).text
        assert "Effort 6 of 10" in gone and "feel-note" not in gone
