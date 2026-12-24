"""The athlete's own calendars in the plan: what events mean, hiding them, reading them again, and the weeks they
change. Synthetic calendars only (`icsfile.py`), and links the tests make up; nothing is fetched."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from icsfile import event, ics
from rules import assert_hard_rules

from tri_planner.core.secret_box import SecretBox
from tri_planner.core.settings import ActivityIntensity, ActivitySport, ActivityTime, BreakKind, OtherActivity, Settings
from tri_planner.planning.activity import Activity
from tri_planner.planning.calendars import CalendarSource, Meaning, NameRule
from tri_planner.planning.options import GRID
from tri_planner.planning.plan import race_pace, season, week_for
from tri_planner.planning.planner import Away, BlockedTime, Draft, DraftMove, Keep, fixed_events
from tri_planner.planning.week_types import FixedKind, Placement, Schedule, ScheduleRequest, minute_of
from tri_planner.replanning import calendar_sync, draft, service
from tri_planner.replanning.service import after_week_edit, reset_week, resettable, solve_week, undo_choice
from tri_planner.sending import calendar_feed
from tri_planner.sources.calendar_fetch import CalendarError
from tri_planner.storage.store import Store
from tri_planner.training import load, matching
from tri_planner.web import break_view, intensity_page, personal_data, review_view

D = datetime
MONDAY = date(2027, 4, 26)  # a Build week
NEXT = MONDAY + timedelta(days=7)
TODAY = MONDAY
NOW = datetime(2027, 4, 26, 4, 0, tzinfo=UTC)
LINK = "https://calendar.example/private-abc123/basic.ics"
BOX = SecretBox("a-made-up-server-secret-for-tests-only-0123456789")
HOCKEY = OtherActivity(
    id="hockey", name="Hockey game", intensity=ActivityIntensity.HARD, legs=True, minutes=90,
    times=[ActivityTime(weekday=1, start=time(19, 30))],
)  # fmt: skip
HARD = Meaning(what="activity", intensity=ActivityIntensity.HARD, legs=True)
BUSY = Meaning()


class Calendar:
    """A made-up calendar behind a link: what it holds now, and whether it answers."""

    def __init__(self, *events: str) -> None:
        self.events = events
        self.error: str | None = None
        self.raw: bytes | None = None
        self.reads = 0

    def __call__(self, link: str) -> bytes:
        assert link.startswith("https://calendar.example/")
        self.reads += 1
        if self.error:
            raise CalendarError(self.error)
        return self.raw if self.raw is not None else ics(*self.events)


def plan(tmp_path, *activities, timezone="UTC", **update) -> Store:
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(timezone=timezone, activities=list(activities), **update))
    for monday in (MONDAY, NEXT):
        solve_week(store, week_for(store.settings(), monday), TODAY, now=NOW)
    return store


def add(store, calendar, meaning=BUSY, *rules, name="Work", today=TODAY, now=NOW, link=LINK, **options):
    source = CalendarSource(name=name, meaning=meaning, rules=list(rules), **options)
    calendar_sync.add(store, BOX, source, link, today, now, calendar)
    calendar_sync.replan(store, today, now, lead=f"{name} was added to your calendars.")
    return source


def refresh(store, calendar, today=TODAY, now=NOW):
    calendar_sync.refresh(store, BOX, today, now, calendar)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(MONDAY + timedelta(days=day), time(hour, minute))


def theirs(store, monday=MONDAY):
    return [(f.label, f.day, f.start, f.minutes, f.kind) for f in store.schedule(monday).fixed if f.calendar]


def key(store, title, monday=MONDAY, hidden=False):
    edits = store.edits(monday)
    return next(i.key for i in (edits.calendar_hidden if hidden else edits.calendar) if i.title == title)


def week(store, monday=MONDAY):
    return week_for(store.settings(), monday)


def check(store, monday=MONDAY, **kw):
    """Every hard rule on the stored week, with the events the plan has for it now."""
    settings, schedule = store.settings(), store.schedule(monday)
    assert_hard_rules(settings, schedule, schedule.before, **kw)
    for p in schedule.placements:
        a, b = minute_of(p.start), minute_of(p.start) + p.minutes
        for f in schedule.fixed:
            if f.day == p.day and p.minutes:
                assert b <= minute_of(f.start) or a >= minute_of(f.start) + f.minutes, (p.session.name, f.label)


def places(store, monday=MONDAY):
    return {p.session.id: (p.day, p.window, p.start) for p in store.schedule(monday).placements}


# What events mean


def test_busy_other_activity_and_ignored_with_exceptions_by_name(tmp_path):
    store = plan(tmp_path)
    calendar = Calendar(
        event("w", at(2, 17), at(2, 19), "Late meeting"),
        event("h", at(1, 19, 30), at(1, 21), "HOCKEY vs. Rovers"),
        event("l", at(3, 12), at(3, 13), "Lunch"),
        event("d", MONDAY + timedelta(days=4), MONDAY + timedelta(days=5), "Birthday"),
        event("f", at(4, 17), at(4, 19), "Maybe", "TRANSP:TRANSPARENT"),
    )
    source = add(
        store, calendar, BUSY, NameRule(contains="hockey", **HARD.model_dump()),
        NameRule(contains="lunch", what="ignored"),
    )  # fmt: skip
    assert theirs(store) == [
        ("HOCKEY vs. Rovers", 1, time(19, 30), 90, FixedKind.ACTIVITY),
        ("Late meeting", 2, time(17), 120, FixedKind.BLOCKED),
    ]
    hockey = next(f for f in store.schedule(MONDAY).fixed if f.kind is FixedKind.ACTIVITY)
    assert hockey.hard and hockey.legs
    check(store)
    # The athlete can count all-day and free events too.
    store.save_calendar(source.model_copy(update={"all_day": True, "free": True}))
    calendar_sync.replan(store, TODAY, NOW)
    assert ("Birthday", 4, time(0), 1440, FixedKind.BLOCKED) in theirs(store)
    assert all(p.day != 4 for p in store.schedule(MONDAY).placements)
    check(store)


def test_an_activity_in_the_calendar_replaces_the_one_entered_by_hand(tmp_path):
    store = plan(tmp_path, HOCKEY)
    calendar = Calendar(event("h", at(1, 20), at(1, 21, 30), "League game"))
    add(store, calendar, Meaning(what="activity", same="hockey"), name="Team")
    games = [f for f in store.schedule(MONDAY).fixed if f.kind is FixedKind.ACTIVITY]
    assert [(f.label, f.start, f.hard, f.legs) for f in games] == [("League game", time(20), True, True)]
    # A week the calendar says nothing about keeps its usual game.
    assert [f.label for f in store.schedule(NEXT).fixed if f.kind is FixedKind.ACTIVITY] == ["Hockey game"]
    # One that isn't linked replaces the one at the same time.
    store.save_calendar(store.calendars()[0].model_copy(update={"meaning": HARD}))
    calendar_sync.replan(store, TODAY, NOW)
    assert len([f for f in store.schedule(MONDAY).fixed if f.kind is FixedKind.ACTIVITY]) == 1
    # Hidden, the one by hand doesn't come back: the athlete isn't going.
    calendar_sync.hide(store, week(store), key(store, "League game"), False, TODAY, NOW)
    assert [f for f in store.schedule(MONDAY).fixed if f.kind is FixedKind.ACTIVITY] == []
    check(store)


def test_a_club_ride_counts_as_the_weeks_ride(tmp_path):
    store = plan(tmp_path)
    bikes = [p for p in store.schedule(MONDAY).placements if p.session.sport.value == "bike"]
    ride = Meaning(what="activity", sport=ActivitySport.BIKE)
    add(store, Calendar(event("r", at(5, 8), at(5, 11), "Club ride")), ride)
    now = store.schedule(MONDAY)
    club = next(f for f in now.fixed if f.calendar)
    assert club.counts_as and len([p for p in now.placements if p.session.sport.value == "bike"]) < len(bikes) + 1
    assert any("Club ride on Sat counts as" in t for t in now.tradeoffs)
    check(store)


def test_time_zones_midnight_and_days_away(tmp_path):
    store = plan(tmp_path, timezone="America/New_York")
    now = datetime(2027, 4, 26, 8, tzinfo=UTC)
    calendar = Calendar(
        event("p", at(0, 18), at(0, 19), "Paris call", tz="Europe/Paris"),
        event("m", at(2, 23), at(3, 1), "Night shift", tz="America/New_York"),
        event("g", at(4, 23), at(5, 0, 30), "Late game", tz="America/New_York"),
        event("f", at(3, 18), at(3, 19), "Wherever I am", tz=None),
        event("c", at(5, 12), at(6, 12), "Wedding", tz="America/New_York"),
    )
    add(store, calendar, BUSY, NameRule(contains="game", **HARD.model_dump()), now=now)
    assert sorted(theirs(store), key=lambda f: (f[1], f[2])) == [
        ("Paris call", 0, time(12), 60, FixedKind.BLOCKED),
        ("Night shift", 2, time(23), 60, FixedKind.BLOCKED),
        ("Night shift", 3, time(0), 60, FixedKind.BLOCKED),
        ("Wherever I am", 3, time(18), 60, FixedKind.BLOCKED),
        # An activity stays one event, on the day it starts, so the night's rest after it counts.
        ("Late game", 4, time(23), 90, FixedKind.ACTIVITY),
        ("Wedding", 5, time(12), 720, FixedKind.BLOCKED),
        ("Wedding", 6, time(0), 720, FixedKind.BLOCKED),
    ]
    check(store)
    # On a trip the times are the trip's; one with no zone stays at its own hour.
    edits = store.edits(MONDAY)
    edits.away = [Away(days=[3, 4], there=[], timezone="America/Los_Angeles")]
    store.save_edits(MONDAY, edits)
    assert {(i.title, i.weekday, i.start) for i in store.edits(MONDAY).calendar if i.weekday in (3, 4)} == {
        ("Wherever I am", 3, time(18)),
        ("Late game", 4, time(20)),
    }


def test_a_long_work_day_says_what_it_leaves_no_room_for(tmp_path):
    store = plan(tmp_path)
    work = [event(f"w{d}", at(d, 0), at(d, 23), "Work") for d in range(7)]
    add(store, Calendar(*work))
    schedule = store.schedule(MONDAY)
    assert schedule.dropped and not schedule.placements
    assert any("Work, from your calendar, leaves no room" in t for t in schedule.tradeoffs)


def test_the_race_week_keeps_race_day(tmp_path):
    store = plan(tmp_path)
    race = next(w for w in season(store.settings()) if w.race_week)
    solve_week(store, race, TODAY, now=NOW)
    day = datetime.combine(store.settings().race_date, time(6))
    add(store, Calendar(event("x", day, day + timedelta(hours=8), "Brunch")))
    fixed = store.schedule(race.start).fixed
    assert [f.kind for f in fixed if f.day == day.weekday()] == [FixedKind.RACE]


# Reading them again


def test_a_change_replans_only_its_week_and_says_so(tmp_path):
    store = plan(tmp_path)
    calendar = Calendar()
    add(store, calendar)
    before, after = store.schedule(MONDAY), store.schedule(NEXT)
    p = next(p for p in before.placements if p.day == 3 and p.minutes)
    calendar.events = (event("d", at(3, p.start.hour, p.start.minute), at(3, 22), "Dinner"),)
    refresh(store, calendar)
    now = store.schedule(MONDAY)
    assert places(store)[p.session.id] != (p.day, p.window, p.start) or any(s.id == p.session.id for s in now.dropped)
    assert store.schedule(NEXT) == after
    note = store.edits(MONDAY).calendar_notes[-1]
    assert note.text.startswith("Your calendar changed: new Dinner, Thu ") and p.session.name in note.detail
    check(store)
    # What didn't have to move stays: every other session on its day, but one that made room.
    was = {q.session.id: q.day for q in before.placements}
    moved = [q.session.id for q in now.placements if was.get(q.session.id) != q.day]
    assert len(moved) <= 3


def test_nothing_relevant_changed_solves_nothing(tmp_path, monkeypatch):
    store = plan(tmp_path)
    calendar = Calendar(event("d", at(3, 17), at(3, 19), "Dinner"), event("n", at(3, 2), at(3, 3), "Backup"))
    add(store, calendar)
    notes = store.edits(MONDAY).calendar_notes
    monkeypatch.setattr(calendar_sync, "solve_week", lambda *a, **k: pytest.fail("solved"))
    refresh(store, calendar)
    # A new title, and something in the middle of the night: the week is up to date without a solve.
    calendar.events = (
        event("d", at(3, 17), at(3, 19), "Dinner with friends"),
        event("n", at(3, 2, 15), at(3, 3), "Backup"),
    )
    was = places(store)
    refresh(store, calendar)
    assert {f[0] for f in theirs(store)} == {"Dinner with friends", "Backup"} and places(store) == was
    assert store.edits(MONDAY).calendar_notes == notes


def test_finished_days_and_what_was_done_never_change(tmp_path):
    store = plan(tmp_path)
    calendar = Calendar(event("a", at(0, 17), at(0, 18), "Early week"), event("b", at(4, 17), at(4, 19), "Later"))
    add(store, calendar)
    thursday, now = MONDAY + timedelta(days=3), NOW + timedelta(days=3)
    before = store.schedule(MONDAY)
    # What is over is taken out, moved into the past or added there; what is ahead changes too.
    calendar.events = (event("b", at(5, 7), at(5, 12), "Later"), event("c", at(1, 6), at(1, 20), "Backdated"))
    refresh(store, calendar, thursday, now)
    after = store.schedule(MONDAY)

    def past(schedule):
        return [p for p in schedule.placements if p.day < 3], [f for f in schedule.fixed if f.day < 3]

    assert past(after) == past(before)
    assert ("Later", 5, time(7), 300, FixedKind.BLOCKED) in theirs(store)
    # A week that is over isn't touched at all.
    calendar.events = ()
    refresh(store, calendar, NEXT, NOW + timedelta(days=7))
    assert store.schedule(MONDAY) == after


def test_a_session_the_athlete_placed_moves_only_when_it_has_to_and_the_row_says_so(tmp_path):
    store = plan(tmp_path)
    calendar = Calendar()
    add(store, calendar)
    p = next(p for p in store.schedule(MONDAY).placements if p.day >= 2 and p.minutes and not p.session.long)
    edits = store.edits(MONDAY)
    edits.keep_session(Keep.of(p))
    store.save_edits(MONDAY, edits)
    free = next(d for d in range(1, 7) if d != p.day)
    calendar.events = (event("x", at(free, 17), at(free, 19), "Dinner"),)
    refresh(store, calendar)
    assert places(store)[p.session.id] == (p.day, p.window, p.start)
    a = at(p.day, p.start.hour, p.start.minute)
    calendar.events = (*calendar.events, event("y", a, a + timedelta(hours=1), "Dentist"))
    refresh(store, calendar)
    assert places(store).get(p.session.id) != (p.day, p.window, p.start)
    detail = store.edits(MONDAY).calendar_notes[-1].detail
    assert f"You had put {p.session.name} on" in detail and "Dentist is there now" in detail
    check(store)


def test_a_link_that_stops_working_keeps_the_last_events(tmp_path):
    store = plan(tmp_path)
    calendar = Calendar(event("d", at(3, 17), at(3, 19), "Dinner"))
    source = add(store, calendar)
    before = store.schedule(MONDAY)
    calendar.error = "The link no longer works. Copy a new one from the calendar."
    with pytest.raises(CalendarError, match="couldn't be read. The link no longer works.*last events are kept"):
        refresh(store, calendar)
    assert store.schedule(MONDAY) == before and key(store, "Dinner")
    assert store.calendar_status(source.id).failing_since == NOW
    calendar.error, calendar.raw = None, b"<html>Sign in</html>"
    with pytest.raises(CalendarError):
        refresh(store, calendar)
    assert store.schedule(MONDAY) == before
    calendar.raw = None
    refresh(store, calendar)
    assert store.calendar_status(source.id).error is None


def test_one_failing_calendar_does_not_hold_up_the_others(tmp_path):
    store = plan(tmp_path)
    broken, good = Calendar(), Calendar()
    add(store, broken, name="Broken")
    add(store, good, name="Good", link=LINK.replace("abc", "def"))
    good.events = (event("d", at(3, 17), at(3, 19), "Dinner"),)
    broken.error = "The calendar's server didn't answer."

    def fetch(link):
        return (good if "def" in link else broken)(link)

    with pytest.raises(CalendarError, match="1 of your 2 calendars"):
        refresh(store, fetch)
    assert [f[0] for f in theirs(store)] == ["Dinner"]


def room_beside(store: Store, p: Placement, minutes: int) -> bool:
    """Whether the window of ``p`` has room for it before or after something of ``minutes`` that takes its start."""
    w = next(w for w in store.settings().windows(p.day) if w.name == p.window)
    start, gap = minute_of(p.start), ScheduleRequest.changeover
    after = -(-(start + minutes + gap) // GRID) * GRID
    return max(start - gap - minute_of(w.start), minute_of(w.end) - after) >= p.minutes


def clash(store: Store, calendar: Calendar, p: Placement) -> Schedule:
    """The draft's week once an hour in the calendar takes the time the athlete put ``p`` at in an open draft."""
    move = DraftMove(session=p.session.id, weekday=p.day, window=p.window, start=p.start, from_weekday=p.day,
                     from_start=p.start)  # fmt: skip
    store.save_draft(MONDAY, Draft(moves=[move]), None, None)
    draft.current(store, week(store), TODAY, NOW)
    a = at(p.day, p.start.hour, p.start.minute)
    calendar.events = (event("y", a, a + timedelta(hours=1), "Dentist"),)
    refresh(store, calendar)
    found, schedule = draft.current(store, week(store), TODAY, NOW)
    assert found.moves == [move]  # still the athlete's draft
    assert any(f.label == "Dentist" for f in schedule.fixed)
    return schedule


def movable(store: Store) -> list[Placement]:
    return [p for p in store.schedule(MONDAY).placements if p.day >= 1 and p.minutes and not p.session.long]


def test_a_draft_open_while_the_calendar_changes(tmp_path):
    """An event that leaves the session no room in its window: the draft says it wasn't kept there."""
    store, calendar = plan(tmp_path), Calendar()
    add(store, calendar)
    p = next(p for p in movable(store) if not room_beside(store, p, 60))
    assert p.session.id in clash(store, calendar, p).not_kept


def test_a_draft_session_goes_beside_a_new_event_in_its_window(tmp_path, one_worker):
    """With room left in the window, the session starts at another time in it, which keeps the athlete's move."""
    one_worker()  # a week with a session alone in a window that has room
    store, calendar = plan(tmp_path), Calendar()
    add(store, calendar)
    alone = [p for p in movable(store) if sum((q.day, q.window) == (p.day, p.window)
             for q in store.schedule(MONDAY).placements) == 1]  # fmt: skip
    p = next(p for p in alone if room_beside(store, p, 60))
    schedule = clash(store, calendar, p)
    now = next(q for q in schedule.placements if q.session.id == p.session.id)
    assert (now.day, now.window) == (p.day, p.window) and now.start != p.start
    assert p.session.id not in schedule.not_kept


# Hiding


def rich(tmp_path):
    store = plan(tmp_path)
    series = "RRULE:FREQ=WEEKLY;COUNT=6"
    calendar = Calendar(event("h", at(4, 19), at(4, 21), "Hockey", series), event("d", at(2, 17), at(2, 19), "Dinner"))
    add(store, calendar, BUSY, NameRule(contains="hockey", **HARD.model_dump()))
    return store, calendar


def test_hiding_one_event_with_undo(tmp_path):
    store, _ = rich(tmp_path)
    k = key(store, "Dinner")
    calendar_sync.hide(store, week(store), k, False, TODAY, NOW)
    assert "Dinner" not in {f[0] for f in theirs(store)}
    assert [i.title for i in store.edits(MONDAY).calendar_hidden] == ["Dinner"]
    check(store)
    calendar_sync.show(store, week(store), k, TODAY, NOW)
    assert "Dinner" in {f[0] for f in theirs(store)} and store.edits(MONDAY).calendar_hidden == []
    check(store)
    with pytest.raises(calendar_sync.CantHide):
        calendar_sync.show(store, week(store), k, TODAY, NOW)


def test_hiding_one_occurrence_or_the_whole_series(tmp_path):
    store, _ = rich(tmp_path)
    k = key(store, "Hockey")
    calendar_sync.hide(store, week(store), k, False, TODAY, NOW)
    assert "Hockey" not in {f[0] for f in theirs(store)} and "Hockey" in {f[0] for f in theirs(store, NEXT)}
    calendar_sync.show(store, week(store), k, TODAY, NOW)
    calendar_sync.hide(store, week(store), k, True, TODAY, NOW)
    assert "Hockey" not in {f[0] for f in theirs(store)} | {f[0] for f in theirs(store, NEXT)}
    assert store.edits(NEXT).calendar_hidden[0].series_hidden
    # Show again on any of them brings the series back.
    calendar_sync.show(store, week(store, NEXT), key(store, "Hockey", NEXT, hidden=True), TODAY, NOW)
    assert "Hockey" in {f[0] for f in theirs(store)} & {f[0] for f in theirs(store, NEXT)}


def test_a_hidden_hard_activity_has_no_effect_around_it(tmp_path):
    store = plan(tmp_path)
    before = store.schedule(MONDAY)
    game = Calendar(event("h", at(4, 19), at(4, 21), "Hockey"))
    add(store, game, HARD)
    with_game = store.schedule(MONDAY)
    settings = store.settings()
    friday = MONDAY + timedelta(days=4)
    assert load.planned_by_day([with_game], settings).get(friday, 0) > 0
    tired = [f for f in with_game.fixed if f.legs]
    assert tired
    calendar_sync.hide(store, week(store), key(store, "Hockey"), False, TODAY, NOW)
    after = store.schedule(MONDAY)
    assert after.fixed == before.fixed  # no event: no load, no hard day, no tired legs, no hours
    assert fixed_events(settings, week(store), store.edits(MONDAY)) == before.fixed
    assert not any("Hockey" in t for t in after.tradeoffs)
    total = {d: load.planned_by_day([after], settings).get(d, 0) for d in (friday,)}
    assert total[friday] == sum(
        load.placement_tss(p.total_minutes, p.session.intensity) for p in after.placements if p.day == 4
    )
    check(store)


def test_a_hidden_event_stays_hidden_when_its_title_time_or_day_changes(tmp_path):
    store, calendar = rich(tmp_path)
    calendar_sync.hide(store, week(store), key(store, "Dinner"), False, TODAY, NOW)
    calendar_sync.hide(store, week(store), key(store, "Hockey"), False, TODAY, NOW)
    calendar.events = (
        # The whole series an hour later, with another name: each occurrence has a new original start.
        event("h", at(4, 20), at(4, 22), "Hockey (rink 2)", "RRULE:FREQ=WEEKLY;COUNT=6"),
        event("d", at(2, 18), at(2, 20), "Dinner, new place"),
    )
    was = places(store)
    refresh(store, calendar)
    assert theirs(store) == [] and places(store) == was
    hidden = {i.title: i for i in store.edits(MONDAY).calendar_hidden}
    assert set(hidden) == {"Dinner, new place", "Hockey (rink 2)"}
    assert not any(i.moved_from for i in hidden.values())
    assert "Hockey (rink 2)" in {f[0] for f in theirs(store, NEXT)}
    # Moved to another day: still hidden, and it says where it was.
    calendar.events = (event("d", at(3, 18), at(3, 20), "Dinner"),)
    refresh(store, calendar)
    (dinner,) = store.edits(MONDAY).calendar_hidden
    assert dinner.weekday == 3 and dinner.moved_from == "Wed Apr 28"
    assert theirs(store) == []


def test_an_event_that_is_over_cannot_be_hidden(tmp_path):
    store, _ = rich(tmp_path)
    friday, now = MONDAY + timedelta(days=4), NOW + timedelta(days=4)
    before = store.schedule(MONDAY)
    with pytest.raises(calendar_sync.CantHide, match="is over"):
        calendar_sync.hide(store, week(store), key(store, "Dinner"), False, friday, now)
    assert store.schedule(MONDAY) == before
    # A series hidden after one of it was: what is behind stays as it was.
    saturday, late = MONDAY + timedelta(days=5), NOW + timedelta(days=5)
    calendar_sync.hide(store, week(store), key(store, "Hockey"), True, saturday, late)
    assert "Hockey" in {f[0] for f in theirs(store)} and "Hockey" not in {f[0] for f in theirs(store, NEXT)}
    after_week_edit(store, week(store), saturday, late)
    assert "Hockey" in {f[0] for f in theirs(store)}


def test_the_same_event_in_two_calendars_is_hidden_once(tmp_path):
    store = plan(tmp_path)
    dinner = event("d", at(2, 17), at(2, 19), "Dinner")
    add(store, Calendar(dinner), name="Mine")
    add(store, Calendar(dinner.replace("UID:d", "UID:other")), name="Shared", link=LINK.replace("abc", "def"))
    assert [f[0] for f in theirs(store)] == ["Dinner"]
    calendar_sync.hide(store, week(store), key(store, "Dinner"), False, TODAY, NOW)
    assert theirs(store) == []
    calendar_sync.show(store, week(store), key(store, "Dinner", hidden=True), TODAY, NOW)
    assert [f[0] for f in theirs(store)] == ["Dinner"] and store.calendar_hides() == []


def test_reset_this_week_leaves_the_calendar_and_its_hidden_events(tmp_path):
    store, _ = rich(tmp_path)
    calendar_sync.hide(store, week(store), key(store, "Dinner"), False, TODAY, NOW)
    assert not resettable(store, week(store), TODAY, NOW)  # hiding isn't a change of the week's own
    edits = store.edits(MONDAY)
    edits.blocked = [BlockedTime(weekday=5, start=time(17), end=time(19))]
    store.save_edits(MONDAY, edits)
    after_week_edit(store, week(store), TODAY, NOW)
    reset_week(store, week(store), TODAY, NOW)
    assert {f[0] for f in theirs(store)} == {"Hockey"} and store.calendar_hides()
    undo_choice(store, week(store), 0, TODAY, NOW)
    assert store.edits(MONDAY).blocked and {f[0] for f in theirs(store)} == {"Hockey"}


# Adding, removing, and what is kept of it


def test_adding_refuses_what_it_cannot_use(tmp_path):
    store = plan(tmp_path)
    calendar = Calendar()
    add(store, calendar)
    for link, why in (
        (LINK, "already here, as Work"),
        ("https://home.example/cal/abcdef.ics", "own calendar"),
        ("nonsense", "starts with"),
    ):
        with pytest.raises(CalendarError, match=why):
            calendar_sync.add(store, BOX, CalendarSource(name="X"), link, TODAY, NOW, calendar)
    assert len(store.calendars()) == 1
    own = Calendar(event("2027-04-26-run-1@tri-planner", at(1, 6), at(1, 7), "Easy run"))
    with pytest.raises(CalendarError, match="own training"):
        calendar_sync.add(store, BOX, CalendarSource(name="X"), LINK + "?2", TODAY, NOW, own)


def test_removing_a_calendar_forgets_it(tmp_path):
    store = plan(tmp_path)
    before = store.schedule(MONDAY)
    source = add(store, Calendar(event("d", at(2, 17), at(2, 19), "Dinner")))
    assert store.edits(MONDAY).calendar_notes
    calendar_sync.remove(store, source.id)
    calendar_sync.replan(store, TODAY, NOW, quiet=True)
    assert store.schedule(MONDAY).fixed == before.fixed
    assert store.edits(MONDAY).calendar_notes == []
    assert "Dinner" not in "\n".join(store.db.iterdump())
    assert calendar_sync.saved_link(store, source.id) is None


def test_the_link_is_a_secret_and_titles_stay_here(tmp_path):
    store, _ = rich(tmp_path)
    dump = "\n".join(store.db.iterdump())
    assert "private-abc123" not in dump and "calendar.example" not in dump
    copy = "".join(personal_data.export_chunks(personal_data._snapshot(store), NOW))
    assert "private-abc123" not in copy and "calendar.example" not in copy
    assert {"Hockey", "Dinner"} <= {e["title"] for e in json.loads(copy)["tables"]["calendar_events"]}
    text = calendar_feed.ics(calendar_feed.events(store, TODAY), NOW)
    assert "BEGIN:VEVENT" in text
    assert "Hockey" not in text and "Dinner" not in text
    # Deleting synced data keeps the plan, and so what it is planned around; removing the calendar deletes that.
    personal_data.delete_synced(store)
    assert {e.title for events in store.calendar_events().values() for e in events} == {"Hockey", "Dinner"}


def test_without_a_calendar_nothing_is_different(tmp_path):
    store = plan(tmp_path, HOCKEY)
    was = store.schedule(MONDAY)
    assert store.edits(MONDAY).calendar == [] and calendar_sync.replan(store, TODAY, NOW) == 0
    assert store.schedule(MONDAY) == was
    assert not calendar_sync.job(store, lambda: BOX, lambda: TODAY, lambda: NOW, Calendar()).on()


# The weekly review


def reviewed(tmp_path):
    """A finished week with a club ride from the calendar, done, and a dinner the athlete hid: its store and review."""
    store = plan(tmp_path)
    ride = {"what": "activity", "sport": ActivitySport.BIKE, "intensity": ActivityIntensity.HARD}
    calendar = Calendar(event("r", at(5, 8), at(5, 9), "Club ride"), event("d", at(3, 17), at(3, 19), "Dinner"))
    add(store, calendar, BUSY, NameRule(contains="club", **ride))
    calendar_sync.hide(store, week(store), key(store, "Dinner"), False, TODAY, NOW)
    store.save_activity(Activity("garmin", "a0", "run", "running", "Run", NOW - timedelta(days=40), 1800))
    start = at(5, 8).replace(tzinfo=UTC)
    store.save_activity(Activity("garmin", "a1", "bike", "cycling", "Club ride", start, 3600))
    schedule, edits = store.schedule(MONDAY), store.edits(MONDAY)
    actuals = matching.actuals_for(store, schedule, NEXT)
    return store, review_view.review(store, week(store), schedule, actuals, edits, [], NEXT)


def test_the_review_says_what_the_calendars_changed(tmp_path):
    store, r = reviewed(tmp_path)
    assert [c.what for c in r.changes] == [n.text for n in store.edits(MONDAY).calendar_notes] != []
    assert not any("Dinner" in c.what for c in r.changes)  # the athlete hid it: not the app's change


def test_the_review_lists_the_key_ride_a_club_ride_took_the_place_of(tmp_path):
    store, r = reviewed(tmp_path)
    club = next(f for f in store.schedule(MONDAY).fixed if f.label == "Club ride")
    assert {k.name: (k.when, k.words) for k in r.keys}[club.counts_as] == ("Sat", "Done, as Club ride")
    assert next(h for h in r.hours if h.sport == "bike").done == "1" and not r.extra


# Days off ill or injured

ALL = ["swim", "bike", "run", "strength"]


def morning(day: int) -> datetime:
    return NOW + timedelta(days=day)


def out(store, day: int, today: int | None = None, kind=BreakKind.ILL, sports=ALL):
    today = day if today is None else today
    first = MONDAY + timedelta(days=day)
    service.start_break(store, kind, first, sports, morning(today).date(), morning(today), later=lambda *a: None)


def undo_out(store, day: int):
    service.undo_break(store, morning(day).date(), morning(day), later=lambda *a: None)


def names(store, monday=MONDAY):
    return [f.label for f in store.schedule(monday).fixed]


def came_off(store):
    return break_view.came_off(store.settings(), MONDAY, store.edits(MONDAY), store.schedule(MONDAY))


def team(*more: str) -> Calendar:
    return Calendar(
        event("g", at(1, 19, 30), at(1, 21), "Game"),
        event("y", at(2, 19), at(2, 20), "Yoga"),
        event("w", at(3, 17), at(3, 19), "Work"),
        event("p", at(4, 19), at(4, 20), "Practice"),
        *more,
    )


EXCEPTIONS = (
    NameRule(contains="yoga", what="activity", intensity=ActivityIntensity.EASY),
    NameRule(contains="work", what="busy"),
)


def test_a_game_comes_off_on_days_off_and_busy_time_stays(tmp_path, monkeypatch):
    store = plan(tmp_path)
    calendar = team(event("n", at(8, 19, 30), at(8, 21), "Next game"))
    add(store, calendar, HARD, *EXCEPTIONS)
    assert names(store) == ["Game", "Yoga", "Work", "Practice"]
    out(store, 1)
    assert names(store) == ["Yoga", "Work"] and names(store, NEXT) == []
    check(store)
    # It came off by itself: nothing is hidden, and the card says what came off.
    assert not store.calendar_hides() and not store.edits(MONDAY).calendar_hidden
    assert {"Tue: Game", "Fri: Practice"} <= set(came_off(store))
    # The hourly read doesn't take it for a change in the calendar.
    notes = store.edits(MONDAY).calendar_notes
    with monkeypatch.context() as m:
        m.setattr(calendar_sync, "solve_week", lambda *a, **k: pytest.fail("solved"))
        for day in (1, 2, 3):
            assert not calendar_sync.touched(store, week(store), morning(day).date(), morning(day))[0]
            refresh(store, calendar, morning(day).date(), morning(day))
    assert store.edits(MONDAY).calendar_notes == notes
    undo_out(store, 2)
    assert names(store) == ["Game", "Yoga", "Work", "Practice"] and names(store, NEXT) == ["Next game"]
    check(store)


def test_a_finished_day_keeps_its_events_through_days_off(tmp_path):
    store = plan(tmp_path)
    calendar = team()
    add(store, calendar, HARD, *EXCEPTIONS)
    out(store, 2)
    assert names(store) == ["Game", "Yoga", "Work"]
    # Gone from the calendar since, and a new one on a day off: the finished day stays, the new one stays off.
    calendar.events = (*calendar.events[1:], event("x", at(5, 10), at(5, 12), "Tournament"))
    refresh(store, calendar, morning(3).date(), morning(3))
    assert names(store) == ["Game", "Yoga", "Work"]
    service.end_break(store, morning(4).date(), morning(4).date(), morning(4), later=lambda *a: None)
    assert names(store) == ["Game", "Yoga", "Work", "Practice", "Tournament"]


def test_an_injury_takes_off_only_what_counts_as_a_sport_that_is_out(tmp_path):
    store = plan(tmp_path)
    calendar = team(event("r", at(5, 9), at(5, 10), "Run club"), event("s", at(4, 6), at(4, 7), "Squad"))
    run = {"what": "activity", "intensity": ActivityIntensity.EASY}
    add(
        store, calendar, HARD, *EXCEPTIONS, NameRule(contains="run club", sport=ActivitySport.RUN, **run),
        NameRule(contains="squad", sport=ActivitySport.SWIM, **run),
    )  # fmt: skip
    assert "Run club" in names(store)
    out(store, 1, kind=BreakKind.INJURED, sports=["run"])
    assert names(store) == ["Game", "Yoga", "Work", "Squad", "Practice"]
    check(store)
    undo_out(store, 1)
    assert "Run club" in names(store)


def test_a_game_off_does_not_bring_back_the_one_entered_by_hand(tmp_path):
    store = plan(tmp_path, HOCKEY)
    add(store, Calendar(event("h", at(3, 20), at(3, 21, 30), "League game")), Meaning(what="activity", same="hockey"))
    assert names(store) == ["League game"]
    out(store, 1)
    assert names(store) == []
    undo_out(store, 2)
    assert names(store) == ["League game"]


def test_a_finished_day_does_not_bring_back_a_game_the_calendar_moved(tmp_path):
    store = plan(tmp_path, HOCKEY)
    add(store, Calendar(event("h", at(3, 20), at(3, 21, 30), "League game")), Meaning(what="activity", same="hockey"))
    after_week_edit(store, week(store), morning(2).date(), morning(2))
    assert names(store) == ["League game"]


def test_a_game_hidden_while_out_stays_hidden_after_undo(tmp_path):
    store = plan(tmp_path)
    add(store, team(), HARD, *EXCEPTIONS)
    out(store, 1)
    for title in ("Game", "Practice"):
        calendar_sync.hide(store, week(store), key(store, title), False, morning(1).date(), morning(1))
    assert not any("Game" in line or "Practice" in line for line in came_off(store))
    # The game's day is over by then: it still doesn't come back.
    undo_out(store, 2)
    assert names(store) == ["Yoga", "Work"]


def test_a_club_ride_is_in_the_plans_easy_share_as_the_session_it_replaced_wherever_it_was_entered(tmp_path):
    club = {"intensity": ActivityIntensity.HARD, "legs": True, "sport": ActivitySport.BIKE}
    entered = OtherActivity(
        id="club", name="Club ride", minutes=60, times=[ActivityTime(weekday=3, start=time(18))], **club
    )
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    by_hand = plan(tmp_path / "a", entered)
    imported = plan(tmp_path / "b")
    add(imported, Calendar(event("r", at(3, 18), at(3, 19), "Club ride")), Meaning(what="activity", **club))

    def split(store: Store, without: bool = False):
        settings, schedule = store.settings(), store.schedule(MONDAY)
        effort = race_pace(settings, TODAY)
        ride = next(f for f in schedule.fixed if f.label == "Club ride")
        assert ride.counts_as
        if without:
            schedule = replace(schedule, fixed=[])
        return intensity_page._planned_week(store, week_for(settings, MONDAY), schedule, settings, effort)["bike"]

    assert split(by_hand) == split(imported)
    added = split(imported).total - split(imported, without=True).total
    assert added == pytest.approx(3600, abs=60)  # its own hour
    # It took a hard ride's place, so the plan keeps that ride's hard minutes to hold against the recording.
    assert split(imported).easy_share < split(imported, without=True).easy_share
