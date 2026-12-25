"""Writes `release_0_7_0.sql`: a database as release 0.7.0 leaves it, for `test_upgrade.py`.

Run it with the release's own code, never this tree's, so the file holds what an instance that upgrades really has:

    git archive v0.7.0 src | tar -x -C <somewhere>
    PYTHONPATH=<somewhere>/src uv run python tests/storage/make_release_db.py

Everything in it is invented: a season under way with finished weeks, a week with a blocked morning, an applied
draft and an open one, a session logged by hand, a synced run linked to its session, and a finished season before
it.
"""

import sqlite3
import tempfile
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from tri_planner.core.settings import Settings
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.plan import keep_finished_weeks, season
from tri_planner.planning.planner import BlockedTime
from tri_planner.replanning import draft, service
from tri_planner.storage.store import Store

TODAY = date(2027, 2, 10)  # a Wednesday, in the season's fourth week
OUT = Path(__file__).parent / "release_0_7_0.sql"


def main() -> None:
    if hasattr(Store, "plans"):
        raise SystemExit("this is not the release's code: put its source first on PYTHONPATH")
    path = Path(tempfile.mkdtemp()) / "release.db"
    store = Store(path)
    before = Settings(
        race_name="Harbour Olympic",
        race_type="olympic",
        race_date=date(2026, 9, 13),
        plan_start=date(2026, 7, 6),
        timezone="UTC",
    )
    store.save_settings(before)
    store.mark_set_up()
    last = season(before)[-1]
    service.solve_week(store, last, last.start)
    store.save_past_season(keep_finished_weeks(before, before, TODAY, store.schedules().keys()))

    settings = Settings(
        race_name="Lakeside 70.3",
        race_date=date(2027, 6, 20),
        plan_start=date(2027, 1, 18),
        goal_seconds=5 * 3600 + 45 * 60,
        timezone="UTC",
        ftp_w=240,
        run_threshold_s_per_km=285,
        swim_css_s_per_100m=112,
    )
    store.save_settings(settings)
    weeks = [w for w in season(settings) if w.start <= TODAY + timedelta(days=7)]
    for week in weeks:
        service.solve_week(store, week, min(week.start, TODAY))
    store.save_settings(keep_finished_weeks(settings, settings, TODAY, store.schedules().keys()))
    current, following = weeks[-2], weeks[-1]

    # This week: Monday's first session logged by hand, Tuesday's run synced and linked to its session.
    schedule = store.schedule(current.start)
    monday = next(p for p in schedule.placements if p.day == 0)
    start = datetime.combine(current.start, monday.start, UTC)
    store.save_log(
        SessionLog(
            current.start,
            monday.session.id,
            monday.session.sport.value,
            monday.session.name,
            start,
            "done",
            monday.minutes,
            4,
            start + timedelta(hours=2),
        )
    )
    run = next((p for p in schedule.placements if p.day == 1 and p.session.sport.value == "run"), None)
    if run is not None:
        when = datetime.combine(current.start + timedelta(days=1), run.start, UTC)
        activity = Activity("garmin", "1001", "run", "running", "Morning run", when, run.minutes * 60.0, 8000.0)
        store.save_activity(activity)
        store.link(activity, current.start, run.session.id, now=when + timedelta(hours=3))
    service.solve_week(store, current, TODAY)

    # Next week: a blocked morning, then a draft applied to it.
    edits = store.edits(following.start)
    edits.blocked.append(BlockedTime(weekday=2, start=time(6), end=time(9), label="Dentist"))
    store.save_edits(following.start, edits)
    service.after_week_edit(store, following, TODAY)
    _move_one(store, following)
    draft.apply(store, following, TODAY)

    # This week: a draft left open.
    _move_one(store, current, first_day=4)
    assert store.draft(current.start) is not None

    store.db.commit()
    OUT.parent.mkdir(exist_ok=True)
    with sqlite3.connect(path) as db:
        OUT.write_text("\n".join(db.iterdump()) + "\n")
    print(f"{OUT}: {OUT.stat().st_size // 1024} KB, {len(store.schedules())} weeks")


def _move_one(store: Store, week, first_day: int = 0) -> None:
    """Open the week's draft with the first move it takes: any session to another day's window."""
    schedule = store.schedule(week.start)
    for p in schedule.placements:
        if p.day < first_day:
            continue
        key = draft.session_key(p)
        try:
            _, found = draft.target_list(store, week, TODAY, key)
        except ValueError:
            continue  # done, or on a day that is over
        for target in found:
            if target.ok and target.day != p.day and target.day >= first_day and target.slots:
                draft.move(store, week, TODAY, key, target.day, target.window.name, target.slots[0].position)
                return
    raise SystemExit("no session of the week could be moved")


if __name__ == "__main__":
    main()
