import asyncio
import threading
import time as clock
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from signin import sign_in

from tri_planner.core.settings import Settings
from tri_planner.sources.garmin import GarminSyncError
from tri_planner.storage.jobs import AlreadyRunning, Job, JobRunner, UnknownJob
from tri_planner.storage.store import JobRun, Store
from tri_planner.storage.sync_status import error_text
from tri_planner.web.app import create_app

MONTREAL = ZoneInfo("America/Toronto")


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def last(started: datetime) -> JobRun:
    return JobRun("j", started, started + timedelta(seconds=1), ok=True, error=None)


def noop() -> None:
    pass


# When a job is due


def test_a_job_needs_exactly_one_schedule():
    with pytest.raises(ValueError):
        Job("j", noop)
    with pytest.raises(ValueError):
        Job("j", noop, every=timedelta(hours=1), at=time(18))
    with pytest.raises(ValueError):
        Job("j", noop, every=timedelta(0))


def test_interval_job_runs_at_once_then_every_interval():
    job = Job("j", noop, every=timedelta(hours=3))
    now = utc(2027, 1, 6, 12)
    assert job.next_run(None, now, UTC) == now
    assert job.next_run(last(utc(2027, 1, 6, 11)), now, UTC) == utc(2027, 1, 6, 14)
    # Overdue (the app was down): due now.
    assert job.next_run(last(utc(2027, 1, 5, 1)), now, UTC) == now


def test_time_of_day_job_uses_the_athletes_time_zone():
    job = Job("j", noop, at=time(18))
    # 22:00 UTC is 17:00 in Montreal in January: today's 18:00 is still ahead.
    assert job.next_run(None, utc(2027, 1, 6, 22), MONTREAL) == utc(2027, 1, 6, 23)
    # Just after 18:00 local: tomorrow.
    assert job.next_run(None, utc(2027, 1, 6, 23, 1), MONTREAL) == utc(2027, 1, 7, 23)
    # Ran today at 18:00: next is tomorrow, not now.
    assert job.next_run(last(utc(2027, 1, 6, 23)), utc(2027, 1, 7, 2), MONTREAL) == utc(2027, 1, 7, 23)


def test_time_of_day_job_follows_daylight_saving():
    job = Job("j", noop, at=time(18))
    # Clocks go forward on 14 March 2027: 18:00 is 23:00 UTC before and 22:00 UTC after.
    assert job.next_run(last(utc(2027, 3, 13, 23)), utc(2027, 3, 14, 1), MONTREAL) == utc(2027, 3, 14, 22)


def test_a_missed_time_of_day_run_catches_up_once():
    job = Job("j", noop, at=time(18))
    now = utc(2027, 1, 9, 12)
    assert job.next_run(last(utc(2027, 1, 6, 23)), now, MONTREAL) == now


def test_timezone_setting_must_be_known():
    assert Settings(timezone="Europe/Paris").zone() == ZoneInfo("Europe/Paris")
    with pytest.raises(ValidationError):
        Settings(timezone="Mars/Olympus")


# Running jobs


def runner_with(*jobs: Job) -> JobRunner:
    return JobRunner(Store(":memory:"), jobs, tz=lambda: UTC)


def test_a_run_is_recorded():
    calls = []
    runner = runner_with(Job("j", lambda: calls.append(1), every=timedelta(hours=1)))
    record = asyncio.run(runner.run("j"))
    assert calls == [1] and record.ok and record.error is None
    assert runner.store.job_run("j") == record


def test_a_failed_job_is_logged_recorded_and_retried_at_its_next_time(caplog):
    def broken() -> None:
        raise RuntimeError("source unavailable\nwith more detail")

    runner = runner_with(Job("j", broken, every=timedelta(hours=1)))
    record = asyncio.run(runner.run("j"))
    assert not record.ok and record.error == "RuntimeError: source unavailable"
    assert "Job j failed" in caplog.text
    assert runner.next_run("j") == record.started_at + timedelta(hours=1)
    assert "j" not in runner.running


def test_a_job_never_runs_twice_at_once():
    release = threading.Event()
    runner = runner_with(Job("j", lambda: release.wait(5), every=timedelta(hours=1)))

    async def scenario() -> None:
        first = asyncio.create_task(runner.run("j"))
        await asyncio.sleep(0.05)
        with pytest.raises(AlreadyRunning):
            await runner.run("j")
        release.set()
        assert (await first).ok

    asyncio.run(scenario())


def test_an_inactive_job_waits_on_its_schedule_and_runs_once_active(monkeypatch):
    import tri_planner.storage.jobs as jobs

    monkeypatch.setattr(jobs, "MAX_SLEEP_SECONDS", 0.01)
    connected = {"on": False}
    calls = []
    job = Job("j", lambda: calls.append(1), every=timedelta(hours=1), active=lambda: connected["on"])
    runner = JobRunner(Store(":memory:"), [job], tz=lambda: UTC, now=lambda: utc(2027, 1, 6, 12))

    async def scenario() -> None:
        runner.start()
        await asyncio.sleep(0.1)
        assert calls == [] and runner.status()[0]["active"] is False and runner.status()[0]["next_run"] is None
        connected["on"] = True
        for _ in range(100):
            if calls:
                break
            await asyncio.sleep(0.01)
        await runner.stop()

    asyncio.run(scenario())
    assert calls == [1]
    # Run now still runs an inactive job.
    connected["on"] = False
    asyncio.run(runner.run("j"))
    assert calls == [1, 1]


def test_unknown_job():
    with pytest.raises(UnknownJob):
        asyncio.run(runner_with().run("nope"))


def test_job_runs_survive_a_restart(tmp_path):
    started = utc(2027, 1, 6, 12)
    Store(tmp_path / "db").save_job_run(JobRun("j", started, started, ok=False, error="Boom"))
    assert Store(tmp_path / "db").job_run("j") == JobRun(
        "j", started, started, ok=False, error="Boom", failing_since=started, failures=1
    )


def test_the_store_keeps_the_last_good_run_and_the_run_of_failures(tmp_path):
    store = Store(tmp_path / "db")
    t = [utc(2027, 1, 6, h) for h in range(9, 14)]
    store.save_job_run(JobRun("j", t[0], t[0], ok=True, error=None))
    store.save_job_run(JobRun("j", t[1], t[1], ok=False, error="401"))
    store.save_job_run(JobRun("j", t[2], t[2], ok=False, error="401"))
    run = store.job_run("j")
    assert (run.last_ok_at, run.failing_since, run.failures) == (t[0], t[1], 2)
    store.save_job_run(JobRun("j", t[3], t[3], ok=True, error=None))
    run = store.job_run("j")
    assert (run.last_ok_at, run.failing_since, run.failures) == (t[3], None, 0)


def test_an_older_jobs_table_gets_the_new_columns(tmp_path):
    import sqlite3

    db = sqlite3.connect(tmp_path / "old.db")
    db.execute(
        "create table jobs (name text primary key, started_at text not null, finished_at text not null, "
        "ok integer not null, error text)"
    )
    started = utc(2027, 1, 6, 12)
    db.execute("insert into jobs values ('j', ?, ?, 1, null)", (started.isoformat(), started.isoformat()))
    db.commit()
    db.close()
    run = Store(tmp_path / "old.db").job_run("j")
    assert run.ok and run.failures == 0 and run.last_ok_at is None


# In the app


def test_jobs_are_off_in_tests(tmp_path):
    calls = []
    app = create_app(tmp_path / "t.db", jobs=[Job("j", lambda: calls.append(1), every=timedelta(hours=1))])
    with TestClient(app) as client:
        sign_in(client)
        body = client.get("/api/jobs").json()
    assert body["scheduled"] is False and calls == []
    assert body["jobs"] == [
        {
            "name": "j",
            "every_seconds": 3600,
            "at": None,
            "running": False,
            "last_run": None,
            "active": True,
            "next_run": None,
        }
    ]


def test_the_default_app_syncs_garmin_and_the_forecast_replans_in_the_evening_and_sends_workouts(tmp_path):
    with TestClient(create_app(tmp_path / "t.db")) as client:
        sign_in(client)
        jobs = client.get("/api/jobs").json()["jobs"]
    assert [(j["name"], j["every_seconds"], j["at"]) for j in jobs] == [
        ("garmin", 3600, None),
        ("forecast", 3 * 3600, None),
        ("calendars", 3600, None),
        ("replan", None, "18:00"),
        ("send-workouts", None, "06:00"),
        ("watch-efforts", 3600, None),
        ("workout-laps", 3600, None),
        ("aerobic-readings", 3600, None),
        ("notifications", 300, None),
    ]


def test_run_now(tmp_path):
    def broken() -> None:
        raise ValueError("bad data")

    app = create_app(tmp_path / "t.db", jobs=[Job("ok", noop, at=time(18)), Job("broken", broken, at=time(6))])
    with TestClient(app) as client:
        sign_in(client)
        r = client.post("/api/jobs/ok/run")
        assert r.status_code == 200 and r.json()["result"] == "ok"
        r = client.post("/api/jobs/broken/run")
        assert r.status_code == 200 and r.json() | {"started_at": 0, "finished_at": 0} == {
            "name": "broken",
            "started_at": 0,
            "finished_at": 0,
            "result": "failed",
            "error": "ValueError: bad data",
        }
        assert client.post("/api/jobs/nope/run").status_code == 404
        jobs = {j["name"]: j for j in client.get("/api/jobs").json()["jobs"]}
    assert jobs["ok"]["at"] == "18:00" and jobs["ok"]["last_run"]["result"] == "ok"
    assert jobs["broken"]["last_run"]["error"] == "ValueError: bad data"


def test_a_test_can_turn_the_schedule_on(tmp_path):
    ran = threading.Event()
    app = create_app(tmp_path / "t.db", jobs=[Job("j", ran.set, every=timedelta(hours=1))], run_jobs=True)
    with TestClient(app) as client:
        sign_in(client)
        assert ran.wait(5)
        deadline = clock.monotonic() + 5
        while (status := client.get("/api/jobs").json())["jobs"][0]["last_run"] is None:
            assert clock.monotonic() < deadline
            clock.sleep(0.02)
        assert status["scheduled"] is True
        job = status["jobs"][0]
        started = datetime.fromisoformat(job["last_run"]["started_at"])
        assert datetime.fromisoformat(job["next_run"]) == started + timedelta(hours=1)
    assert not app.state.jobs.started


def test_a_worded_failure_is_logged_with_its_message_and_any_other_without(caplog):
    def refused() -> None:
        raise GarminSyncError("Garmin refused the key (401).")

    heart_rate = 140 + 11

    def broken() -> None:
        raise ValueError(f"unexpected heart rate {heart_rate}")

    runner = runner_with(
        Job("worded", refused, every=timedelta(hours=1)), Job("other", broken, every=timedelta(hours=1))
    )
    asyncio.run(runner.run("worded"))
    asyncio.run(runner.run("other"))
    assert "Job worded failed: GarminSyncError: Garmin refused the key (401).\n" in caplog.text
    assert "Job other failed: ValueError\n" in caplog.text
    assert "151" not in caplog.text


def test_sync_status_words_a_failure_inside_tri_planner_as_its_own():
    assert error_text("GarminSyncError: Garmin refused the key (401).") == "Garmin refused the key (401)."
    text = error_text("InterfaceError: bad parameter or other API misuse")
    assert (
        text == "Stopped on an error inside Tri Planner (InterfaceError), not at the source. The next run tries again."
    )
    assert error_text(None) is None
