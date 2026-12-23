"""Time zones: activities stay on the day and clock they were done in, days away can carry the place's time zone,
and activities that run past midnight keep the next morning (synthetic data only)."""

import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from rules import assert_hard_rules

from tri_planner.core.settings import ActivityIntensity, ActivityTime, OtherActivity, Settings, Window
from tri_planner.planning.activity import Activity, activity_time, local_day
from tri_planner.planning.plan import season
from tri_planner.planning.planner import Away, AwayThing, ChangeKind, WeekEdits, day_before, plan_week, zone_now
from tri_planner.planning.trade_offs import times_of
from tri_planner.planning.week_types import NIGHT_REST, FixedEvent, FixedKind, minute_of
from tri_planner.replanning.service import adapt, athlete_zone, ensure_solved
from tri_planner.sources import garmin
from tri_planner.storage.store import Store
from tri_planner.training.matching import actuals_for, match_week

LONDON = ZoneInfo("Europe/London")
NEW_YORK = ZoneInfo("America/New_York")
MONDAY = date(2027, 1, 11)


def garmin_row(local: str, gmt: str, type_key: str = "running") -> dict:
    return {
        "activityId": 1,
        "activityName": "Synthetic run",
        "activityType": {"typeKey": type_key},
        "startTimeLocal": local,
        "startTimeGMT": gmt,
        "duration": 3000.0,
    }


# The clock an activity was done in


def test_garmin_keeps_the_watchs_own_clock():
    # 19:30 in New York in winter is 0:30 the next day in London.
    a = garmin.parse_activity(garmin_row("2027-01-12 19:30:00", "2027-01-13 00:30:00"), LONDON)
    assert a.utc_offset_min == -300
    assert local_day(a, LONDON) == date(2027, 1, 12) and activity_time(a, LONDON) == time(19, 30)
    # Without the local start, Settings' zone reads it.
    row = garmin_row("", "2027-01-13 00:30:00")
    a = garmin.parse_activity(row, LONDON)
    assert a.utc_offset_min is None and local_day(a, LONDON) == date(2027, 1, 13)


def test_garmin_offsets_across_daylight_saving_changes():
    # London's clocks go forward on March 28, 2027: the same 7:00 is an hour less after it.
    before = garmin.parse_activity(garmin_row("2027-03-27 07:00:00", "2027-03-27 07:00:00"), LONDON)
    after = garmin.parse_activity(garmin_row("2027-03-28 07:00:00", "2027-03-28 06:00:00"), LONDON)
    assert (before.utc_offset_min, after.utc_offset_min) == (0, 60)
    assert activity_time(after, UTC) == time(7) and local_day(after, UTC) == date(2027, 3, 28)
    # New York is already on summer time (from March 14) while London isn't: four hours behind, not five.
    ny = garmin.parse_activity(garmin_row("2027-03-16 19:30:00", "2027-03-16 23:30:00"), LONDON)
    assert ny.utc_offset_min == -240
    # An offset no time zone has is ignored.
    odd = garmin.parse_activity(garmin_row("2027-03-16 19:31:00", "2027-03-16 23:30:00"), LONDON)
    assert odd.utc_offset_min is None


def test_changing_the_time_zone_moves_no_finished_activity(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(timezone="Europe/London"))
    # A ride at 0:30 on a Sunday in London, saved without a clock of its own (a workout import).
    ride = Activity("test", "ride", "bike", "cycling", "Synthetic ride", datetime(2027, 1, 17, 0, 30, tzinfo=UTC), 3600)
    store.save_activity(ride)
    store.save_settings(Settings(timezone="America/New_York"))
    (saved,) = store.activities()
    assert saved.utc_offset_min == 0
    assert local_day(saved, NEW_YORK) == date(2027, 1, 17) and activity_time(saved, NEW_YORK) == time(0, 30)
    assert store.activities_done(date(2027, 1, 17), date(2027, 1, 17), NEW_YORK) == [saved]
    assert store.activities_done(date(2027, 1, 16), date(2027, 1, 16), NEW_YORK) == []


def test_activities_saved_before_their_clock_was_kept_get_settings_zone_once(tmp_path):
    path = tmp_path / "t.db"
    store = Store(path)
    store.save_settings(Settings(timezone="Europe/London"))
    for sid, start in (("winter", "2027-03-27T23:30:00+00:00"), ("summer", "2027-03-28T23:30:00+00:00")):
        store.save_activity(Activity("test", sid, "run", "running", None, datetime.fromisoformat(start), 1800))
    store.close()
    # As an older version stored them: no offset.
    with sqlite3.connect(path) as db:
        db.execute("update activities set utc_offset_min = null")
    store = Store(path)
    by_id = {a.source_id: a for a in store.activities()}
    # The night London's clocks go forward: Saturday 23:30 stays Saturday, the next night is 0:30 on Monday.
    assert by_id["winter"].utc_offset_min == 0 and local_day(by_id["winter"], UTC) == date(2027, 3, 27)
    assert by_id["summer"].utc_offset_min == 60 and local_day(by_id["summer"], UTC) == date(2027, 3, 29)


# Days away in another time zone


def test_away_takes_only_a_real_time_zone():
    assert Away(days=[1], timezone="America/New_York").zone() == NEW_YORK
    assert Away(days=[1], timezone=" ").timezone is None
    with pytest.raises(ValidationError):
        Away(days=[1], timezone="Mars/Olympus_Mons")


def test_days_in_another_clock_are_elsewhere_and_a_same_offset_zone_is_not():
    edits = WeekEdits(away=[Away(days=[1, 2], timezone="America/New_York"), Away(days=[4], timezone="Europe/Lisbon")])
    assert edits.elsewhere(LONDON, MONDAY) == {1, 2}
    assert edits.zone_on(1, LONDON) == NEW_YORK and edits.zone_on(4, LONDON) == ZoneInfo("Europe/Lisbon")
    assert edits.zone_on(3, LONDON) == LONDON


def test_today_follows_the_trips_clock_while_there():
    trip = WeekEdits(away=[Away(days=[1], timezone="America/New_York")])

    def edits_for(monday: date) -> WeekEdits:
        return trip if monday == MONDAY else WeekEdits()

    # Wednesday 0:30 in London is still Tuesday evening at the hotel.
    late = datetime(2027, 1, 13, 0, 30, tzinfo=LONDON)
    assert zone_now(LONDON, edits_for, late) == NEW_YORK
    assert late.astimezone(NEW_YORK).date() == date(2027, 1, 12)
    # Once it's Wednesday in New York too, home's clock again (Wednesday isn't away).
    assert zone_now(LONDON, edits_for, datetime(2027, 1, 13, 6, tzinfo=LONDON)) == LONDON
    assert zone_now(LONDON, edits_for, datetime(2027, 1, 11, 12, tzinfo=LONDON)) == LONDON


def hotel_week(store: Store, start: time = time(19), end: time = time(21, 30)) -> None:
    """Tuesday of the week of ``MONDAY`` away in New York, everything there, one Hotel window on its clock."""
    edits = WeekEdits(
        away=[Away(days=[1], there=list(AwayThing), timezone="America/New_York")],
        windows={1: [Window(name="Hotel", start=start, end=end)]},
    )
    store.save_edits(MONDAY, edits)


def test_a_session_done_at_the_hotel_counts_on_its_day_and_isnt_missed(tmp_path):
    store = Store(tmp_path / "t.db")
    settings = Settings(timezone="Europe/London")
    store.save_settings(settings)
    hotel_week(store)
    ensure_solved(store, MONDAY)
    schedule = store.schedule(MONDAY)
    tuesday = [p for p in schedule.placements if p.day == 1 and p.minutes]
    assert tuesday and all(p.window == "Hotel" for p in tuesday)
    # Each done an hour after its planned start, hotel time: past midnight in London.
    for p in tuesday:
        local = datetime.combine(MONDAY + timedelta(days=1), p.start) + timedelta(hours=1)
        start = local.replace(tzinfo=NEW_YORK).astimezone(UTC)
        sport = "bike" if p.session.sport.value == "brick" else p.session.sport.value
        store.save_activity(
            Activity("garmin", p.session.id, sport, sport, None, start, p.minutes * 60.0, utc_offset_min=-300)
        )
        assert start.astimezone(LONDON).date() == MONDAY + timedelta(days=2)
    thursday = MONDAY + timedelta(days=3)
    actuals = actuals_for(store, schedule, thursday)
    for p in tuesday:
        assert actuals.session(p).done, p.session.name
    assert not [u for u in actuals.unplanned if u.day == 2]
    # Read in the hotel's clock, an hour after the planned start.
    (first,) = [a for a in actuals.session(tuesday[0]).activities]
    assert activity_time(first, LONDON).hour == tuesday[0].start.hour + 1
    # No rule calls them missed and moves them.
    adapt(store, thursday)
    retried = {c.session for c in store.edits(MONDAY).active(ChangeKind.RETRY)}
    assert not retried & {p.session.id for p in tuesday}


def test_the_trips_clock_is_now_in_the_app(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_settings(Settings(timezone="Europe/London"))
    hotel_week(store)
    now = datetime(2027, 1, 13, 1, 0, tzinfo=UTC)  # 1:00 Wednesday in London, 20:00 Tuesday at the hotel
    zone = athlete_zone(store, now)
    assert zone == NEW_YORK and now.astimezone(zone).date() == MONDAY + timedelta(days=1)


def test_a_match_reads_planned_and_done_times_on_one_clock(tmp_path):
    store = Store(tmp_path / "t.db")
    settings = Settings(timezone="Europe/London")
    store.save_settings(settings)
    hotel_week(store, time(6), time(7, 30))
    ensure_solved(store, MONDAY)
    schedule = store.schedule(MONDAY)
    morning = next(p for p in schedule.placements if p.day == 1 and p.minutes)
    # Started 5 minutes after the plan, on the hotel's clock: 11:05 in London.
    local = datetime.combine(MONDAY + timedelta(days=1), morning.start) + timedelta(minutes=5)
    start = local.replace(tzinfo=NEW_YORK).astimezone(UTC)
    sport = "bike" if morning.session.sport.value == "brick" else morning.session.sport.value
    done = Activity("garmin", "x", sport, sport, None, start, 1800, utc_offset_min=-300)
    actuals = match_week(schedule, [done], LONDON, MONDAY + timedelta(days=7))
    assert actuals.session(morning).done
    assert minute_of(activity_time(done, LONDON)) == minute_of(morning.start) + 5


# Activities past midnight


def late_game(weekday: int = 6, start: time = time(23, 30), minutes: int = 120) -> OtherActivity:
    return OtherActivity(
        id="late",
        name="Late-night football",
        intensity=ActivityIntensity.HARD,
        legs=True,
        minutes=minutes,
        times=[ActivityTime(weekday=weekday, start=start)],
    )


def test_an_activity_past_midnight_shows_its_real_end():
    settings = Settings(activities=[late_game()])
    week = season(settings)[3]
    schedule = plan_week(settings, week)
    (game,) = [f for f in schedule.fixed if f.kind is FixedKind.ACTIVITY and f.label == "Late-night football"]
    assert game.past_midnight == 90 and game.real_end == time(1, 30)
    assert times_of(game) == "23:30–1:30"


@pytest.mark.parametrize("weekday", [2, 6])
def test_the_morning_after_a_game_past_midnight_keeps_a_nights_rest(weekday):
    settings = Settings(activities=[late_game(weekday)])
    previous = None
    for week in season(settings)[:6]:
        schedule = plan_week(settings, week, previous_week=previous)
        before = day_before(previous, settings.changeover_minutes)
        assert_hard_rules(settings, schedule, before)
        morning = (weekday + 1) % 7
        if weekday == 6:
            assert previous is None or before.busy_until == 90 + NIGHT_REST
        firsts = [minute_of(t.start) for p in schedule.placements if p.day == morning for t in p.parts]
        if weekday < 6 or previous is not None:
            assert all(m >= 90 + NIGHT_REST for m in firsts), (week.number, firsts)
        previous = schedule


def test_the_rule_check_catches_a_session_right_after_a_game_past_midnight():
    settings = Settings()
    schedule = plan_week(settings, season(settings)[3])
    p = next(p for p in schedule.placements if p.day == 3 and p.minutes)
    assert_hard_rules(settings, schedule)
    # A game on Wednesday at 23:30 that ends half an hour too late for Thursday's first session.
    over = max(30, minute_of(p.start) - NIGHT_REST + 30)
    game = FixedEvent(2, time(23, 30), 30 + over, FixedKind.ACTIVITY, "Late game", ActivityIntensity.HARD)
    schedule.fixed = [*schedule.fixed, game]
    with pytest.raises(AssertionError, match="before the rest after something past midnight"):
        assert_hard_rules(settings, schedule)


def test_a_game_past_midnight_sits_in_the_last_row_with_its_real_end(tmp_path):
    from fastapi.testclient import TestClient
    from signin import sign_in

    from tri_planner.planning.planner import week_windows
    from tri_planner.web.app import create_app
    from tri_planner.web.week_view import week_grid

    settings = Settings(activities=[late_game()])
    schedule = plan_week(settings, season(settings)[3])
    windows = week_windows(settings, None)
    rows, left = week_grid(windows, schedule, [], timedelta(0))
    holding = [r["name"] for r in rows for c in r["cells"] for i in c["items"] if "Late-night" in str(i.get("item"))]
    last = max(rows, key=lambda r: max(minute_of(w.start) for ws in windows for w in ws if w.name == r["name"]))
    assert holding == [last["name"]] and not left

    week = season(settings)[3]
    app = create_app(tmp_path / "t.db", today=lambda: week.start)
    with TestClient(app) as client:
        sign_in(client)
        client.app.state.store.save_settings(settings)
        page = client.get(f"/week/{week.start.isoformat()}").text
        assert "23:30–1:30" in page and "Until 1:30 the next day" in page


# The trip editor's time zone


def test_a_trip_takes_a_time_zone_and_the_week_says_which_clock_its_times_are_in(tmp_path):
    from fastapi.testclient import TestClient
    from signin import sign_in
    from test_away import away_form

    from tri_planner.web.app import create_app

    app = create_app(tmp_path / "t.db", today=lambda: date(2027, 1, 12))
    with TestClient(app) as client:
        sign_in(client)
        store = client.app.state.store
        store.save_settings(store.settings().model_copy(update={"timezone": "Europe/London"}))
        page = client.get(f"/week/{MONDAY.isoformat()}?edit=2&away=1").text
        assert 'name="timezone"' in page and ">Same as home</option>" in page
        assert '<option value="America/New_York">New York (UTC−5), 5 h behind home</option>' in page
        form = away_form(client, 2, 2, 4, "run_outdoors", timezone="America/New_York")
        r = client.post(f"/week/{MONDAY.isoformat()}/away/2", data=form)
        assert r.status_code == 200
        (away,) = store.edits(MONDAY).away
        assert away.timezone == "America/New_York"
        assert "Wed to Fri in New York time (UTC−5)" in r.text
        assert "Hotel is 6:00–7:00 New York time this week." in r.text
        # Opened again, the editor shows the trip's zone.
        page = client.get(f"/week/{MONDAY.isoformat()}?edit=3").text
        assert '<option value="America/New_York" selected>' in page
        # A zone not on the list is refused next to its field, and nothing changes.
        bad = away_form(client, 2, 2, 4, "run_outdoors", timezone="Mars/Olympus_Mons")
        r = client.post(f"/week/{MONDAY.isoformat()}/away/2", data=bad)
        assert "Pick a time zone from the list" in r.text
        assert store.edits(MONDAY).away[0].timezone == "America/New_York"


def test_a_trip_on_homes_clock_says_nothing_about_clocks(tmp_path):
    from fastapi.testclient import TestClient
    from signin import sign_in
    from test_away import away_form

    from tri_planner.web.app import create_app

    app = create_app(tmp_path / "t.db", today=lambda: date(2027, 1, 12))
    with TestClient(app) as client:
        sign_in(client)
        r = client.post(f"/week/{MONDAY.isoformat()}/away/2", data=away_form(client, 2, 2, 4, "run_outdoors"))
        assert client.app.state.store.edits(MONDAY).away[0].timezone is None
        assert " time (UTC" not in r.text and "Hotel is 6:00–7:00 this week." in r.text
