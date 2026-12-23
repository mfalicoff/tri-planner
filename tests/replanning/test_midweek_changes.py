"""An other activity that counts as a sport (a club ride, a swim squad) changed midweek: what is done or over stays as
it was, and every later re-plan chooses the same (docs/training-science.md, "Club sessions count as their sport";
synthetic data only)."""

import json
from datetime import UTC, date, datetime, time, timedelta

import pytest
from rules import assert_hard_rules
from test_calendars import Calendar, add, event, refresh
from test_calendars import key as calendar_key
from test_tune_ups import BASE, SPRINT, do, midweek_week, race, recorded, week_of, with_races

from tri_planner.core.settings import ActivityIntensity, ActivitySport, ActivityTime, OtherActivity, Settings
from tri_planner.planning.calendars import Meaning
from tri_planner.planning.planner import Occurrence, WeekEdits, day_before, stand_ins, week_sessions
from tri_planner.planning.sessions import Sport
from tri_planner.planning.week_types import FixedKind
from tri_planner.replanning import calendar_sync
from tri_planner.replanning.service import after_week_edit, save_and_replan, solve_week
from tri_planner.storage.store import Store
from tri_planner.training.matching import actuals_for

HARD, EASY = ActivityIntensity.HARD, ActivityIntensity.EASY
CHANGES = ["added", "moved", "longer", "other sport", "easier", "removed"]


def club(sport: str, day: int | None = 5, minutes: int = 60, intensity=HARD, at=time(9)) -> OtherActivity:
    times = [] if day is None else [ActivityTime(weekday=day, start=at)]
    return OtherActivity(
        id="club", name="Club session", sport=ActivitySport(sport), minutes=minutes, intensity=intensity, times=times
    )


def versions(change: str, sport: str) -> tuple[OtherActivity | None, OtherActivity | None]:
    """The activity as it is on Monday, and from Thursday."""
    other = "run" if sport == "bike" else "bike"
    there = club(sport)
    return {
        "added": (None, there),
        "moved": (there, club(sport, day=6)),
        "longer": (there, club(sport, minutes=110)),
        "other sport": (there, club(other)),
        "easier": (there, club(sport, intensity=EASY)),
        "removed": (there, None),
    }[change]


def with_club(activity: OtherActivity | None, base: Settings = BASE) -> Settings:
    return Settings.model_validate(base.model_dump() | {"activities": [activity.model_dump()] if activity else []})


def moment(monday: date, day: int, hour: int) -> datetime:
    return datetime.combine(monday + timedelta(days=day), time(hour), UTC)


def as_done(store: Store, schedule, today: date) -> dict[str, tuple]:
    """The sessions done: what each is, and exactly where."""
    actuals = actuals_for(store, schedule, today)
    return {
        p.session.id: (p.session.name, p.day, p.start, p.session.minutes, p.minutes)
        for p in schedule.placements
        if actuals.session(p).done
    }


def check(store: Store, monday: date, day: int, was: dict[str, tuple]) -> tuple:
    """The stored week holds every hard rule and what was done, and the pages read it as it was solved. Returns what
    a later re-plan has to choose again: the sessions, and what each activity took the place of."""
    settings, today, schedule = store.settings(), monday + timedelta(days=day), store.schedule(monday)
    over = {p.session.id for p in schedule.placements if p.day < day}
    assert_hard_rules(settings, schedule, day_before(None, settings.changeover_minutes), locked=over | set(was))
    assert was.items() <= as_done(store, schedule, today).items()
    assert not actuals_for(store, schedule, today).unplanned
    week, edits = week_of(settings, monday), store.edits(monday)
    solved = {(p.session.id, p.session.sport, p.session.minutes) for p in schedule.placements}
    solved |= {(s.id, s.sport, s.minutes) for s in schedule.dropped}
    assert {(s.id, s.sport, s.minutes) for s in week_sessions(settings, week, edits)} == solved
    for f in schedule.fixed:
        if f.sport and not f.race and f.kind is FixedKind.ACTIVITY:
            assert [s.name for s, _ in stand_ins(settings, week, edits, f)] == ([f.counts_as] if f.counts_as else [])
            said = "counts as" if f.counts_as else "no planned session was left"
            assert any(f.label in n and said in n for n in schedule.tradeoffs), schedule.tradeoffs
    return sorted(solved), [(f.label, f.day, f.counts_as) for f in schedule.fixed if f.sport or f.race]


def later_replans(store: Store, monday: date, was: dict[str, tuple]) -> None:
    """The week again, as it is planned that evening, after Thursday is done, and after the activity itself is."""
    chosen = check(store, monday, 3, was)

    def again(day: int, hour: int) -> None:
        week = week_of(store.settings(), monday)
        solve_week(store, week, monday + timedelta(days=day), now=moment(monday, day, hour))
        assert check(store, monday, day, was) == chosen

    again(3, 20)
    do(store, store.schedule(monday), [3])
    again(4, 5)
    for f in store.schedule(monday).fixed:
        if f.day == 5 and f.sport:
            day = monday + timedelta(days=5)
            store.save_activity(recorded(day, f.sport, f.start.hour, f.minutes, name=f.label))
    again(6, 3)


def begin(store: Store, settings: Settings, monday: date) -> dict[str, tuple]:
    """The week planned on Monday, and done until Wednesday."""
    store.save_settings(settings)
    schedule = solve_week(store, week_of(settings, monday), monday)
    do(store, schedule, range(3))
    was = as_done(store, schedule, monday + timedelta(days=3))
    assert was
    return was


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
@pytest.mark.parametrize("priority", ["", "B", "C"])
def test_an_activity_changed_in_settings_midweek_keeps_what_is_done(tmp_path, priority, sport, change):
    monday = midweek_week("plain").start
    base = with_races(race(monday + timedelta(days=6), priority, SPRINT)) if priority else BASE
    before, after = (with_club(a, base) for a in versions(change, sport))
    store = Store(tmp_path / "db.sqlite")
    was = begin(store, before, monday)
    today = monday + timedelta(days=3)
    save_and_replan(store, before, after, today, moment(monday, 3, 5), later=lambda *a: None)
    later_replans(store, monday, was)


@pytest.mark.parametrize("change", ["added", "moved", "longer", "skipped", "put back"])
@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_an_activity_changed_in_the_week_keeps_what_is_done(tmp_path, sport, change):
    monday = midweek_week("plain").start
    there = Occurrence(activity="club", weekday=5, start=time(9))
    first, then = {
        "added": ([], [there]),
        "moved": ([there], [there.model_copy(update={"weekday": 6})]),
        "longer": ([there], [there.model_copy(update={"minutes": 110})]),
        "skipped": ([there], []),
        "put back": ([there], [there]),
    }[change]
    store = Store(tmp_path / "db.sqlite")
    store.save_edits(monday, WeekEdits(activities=first))
    was = begin(store, with_club(club(sport, day=None)), monday)
    now, week = moment(monday, 3, 5), week_of(store.settings(), monday)
    for activities in [[], then] if change == "put back" else [then]:
        store.save_edits(monday, store.edits(monday).model_copy(update={"activities": activities}))
        after_week_edit(store, week, now.date(), now)
    later_replans(store, monday, was)


@pytest.mark.parametrize("change", ["added", "moved", "longer", "hidden", "removed"])
@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_an_activity_changed_in_a_calendar_keeps_what_is_done(tmp_path, monkeypatch, sport, change):
    monday = midweek_week("plain").start

    def on(day: int, hours: int = 1) -> tuple[str, ...]:
        start = datetime.combine(monday + timedelta(days=day), time(9))
        return (event("c", start, start + timedelta(hours=hours), "Club session"),)

    first, then = {
        "added": ((), on(5)),
        "moved": (on(5), on(6)),
        "longer": (on(5), on(5, 2)),
        "hidden": (on(5), on(5)),
        "removed": (on(5), ()),
    }[change]
    store = Store(tmp_path / "db.sqlite")
    store.save_settings(BASE)
    solve_week(store, week_of(BASE, monday), monday)
    calendar = Calendar(*first)
    meaning = Meaning(what="activity", sport=ActivitySport(sport), intensity=HARD)
    add(store, calendar, meaning, today=monday, now=moment(monday, 0, 0))
    was = begin(store, BASE, monday)
    now = moment(monday, 3, 5)
    if change == "hidden":
        k = calendar_key(store, "Club session", monday)
        calendar_sync.hide(store, week_of(BASE, monday), k, False, now.date(), now)
    calendar.events = then
    refresh(store, calendar, now.date(), now)
    later_replans(store, monday, was)
    # Read again with nothing changed: no week is solved.
    monkeypatch.setattr(calendar_sync, "solve_week", lambda *a, **k: pytest.fail("solved"))
    refresh(store, calendar, monday + timedelta(days=6), moment(monday, 6, 4))


@pytest.mark.parametrize("sport", ["swim", "bike", "run"])
def test_an_activity_with_nothing_left_ahead_replaces_nothing(tmp_path, sport):
    """Added on Sunday, when every other session of its sport is over."""
    monday, sunday = midweek_week("plain").start, 6
    store = Store(tmp_path / "db.sqlite")
    store.save_settings(BASE)
    before = solve_week(store, week_of(BASE, monday), monday)
    wanted = Sport(sport)
    # The day's own sessions of the sport are done before the activity is added.
    do(store, before, range(7))
    was = as_done(store, before, monday + timedelta(days=sunday))
    activity = club(sport, day=sunday, at=time(21))
    now = moment(monday, sunday, 23)
    settings = with_club(activity)
    save_and_replan(store, BASE, settings, now.date(), now, later=lambda *a: None)
    after = store.schedule(monday)
    assert was.items() <= as_done(store, after, now.date()).items()
    assert {p.session.id for p in before.placements if p.session.sport is wanted} <= {
        p.session.id for p in after.placements
    }
    assert next(f for f in after.fixed if f.activity == "club").counts_as == ""
    assert any("no planned session was left" in n for n in after.tradeoffs), after.tradeoffs


@pytest.mark.parametrize("minutes", [60, 100])
def test_an_activity_that_is_over_keeps_the_place_it_took(tmp_path, minutes):
    """Tuesday's squad stays the swim it was, and its extra minutes come off once, when another swim is added; also
    for a week solved before the app kept what stood."""
    monday = midweek_week("plain").start
    squad = OtherActivity(
        id="squad",
        name="Squad",
        sport=ActivitySport.SWIM,
        minutes=minutes,
        times=[ActivityTime(weekday=1, start=time(5, 30))],
    )
    settings = Settings.model_validate(BASE.model_dump() | {"activities": [squad.model_dump()]})
    store = Store(tmp_path / "db.sqlite")
    begin(store, settings, monday)
    store.save_activity(recorded(monday + timedelta(days=1), "swim", 5, minutes, name="Squad"))
    before = store.schedule(monday)
    counts = next(f.counts_as for f in before.fixed if f.activity == "squad")
    ids = sorted((p.session.id, p.session.minutes) for p in before.placements)
    row = json.loads(store.db.execute("select json from schedules").fetchone()[0])
    assert row.pop("raced") is not None
    with store.db:
        store.db.execute("update schedules set json = ?", (json.dumps(row),))
    now = moment(monday, 3, 5)
    old = solve_week(store, week_of(settings, monday), now.date(), now=now)
    assert sorted((p.session.id, p.session.minutes) for p in old.placements) == ids

    both = settings.model_copy(update={"activities": [squad, club("run")]})
    save_and_replan(store, settings, both, now.date(), now, later=lambda *a: None)
    after = store.schedule(monday)
    assert next(f.counts_as for f in after.fixed if f.activity == "squad") == counts
    swims = [(p.session.id, p.session.minutes) for p in after.placements if p.session.sport is Sport.SWIM]
    assert sorted(swims) == [x for x in ids if x[0].startswith("swim")]
