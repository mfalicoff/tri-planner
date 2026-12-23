"""Days away from home for one week: the day editor's Away section, the week after, and no commute while away
(synthetic data only)."""

from dataclasses import replace
from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from rules import assert_hard_rules
from signin import sign_in
from test_commute import MONDAY as MONDAY_DATE
from test_commute import design_settings

from tri_planner.core.settings import Window
from tri_planner.planning.plan import season
from tri_planner.planning.planner import BODY_WEIGHT, Away, AwayThing, WeekEdits, away_swaps, plan_week, week_windows
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import ScheduleRequest
from tri_planner.web.app import create_app

MONDAY = "2027-01-11"


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 12))  # a Tuesday
    with TestClient(app) as c:
        yield sign_in(c)


def away_form(client, day: int, start: int, end: int, *there: str, keep: tuple[str, ...] = (), **extra) -> dict:
    """The editor's form for ``day``: away from ``start`` to ``end`` with ``there``, the usual windows removed but
    ``keep``, and a Hotel window 6:00–7:00."""
    form = {"away": "1", "from": str(start), "to": str(end)}
    for i, w in enumerate(client.app.state.store.settings().windows(day)):
        form.update({f"w_{i}_name": w.name, f"w_{i}_start": str(w.start), f"w_{i}_end": str(w.end)})
        if w.name not in keep:
            form[f"w_{i}_removed"] = "on"
    form.update({"new_name": "Hotel", "new_start": "6:00", "new_end": "7:00"})
    form.update({f"there_{t}": "1" for t in there})
    form.update(extra)
    return form


def test_the_days_menu_opens_away_from_home(client):
    r = client.get(f"/week/{MONDAY}")
    assert "Away from home…" in r.text and f"/week/{MONDAY}?edit=2&amp;away=1" in r.text
    r = client.get(f"/week/{MONDAY}?edit=2&away=1")
    assert "Away from home" in r.text and "What's there" in r.text and "Running outdoors" in r.text
    assert f'action="/week/{MONDAY}/away/2"' in r.text and "Windows Wed" in r.text
    # Days already over aren't offered: the editor's own day is the first it can start.
    assert '<option value="1"' in r.text and '<option value="0"' not in r.text
    # Without Away from home…, the editor is the day's windows alone.
    r = client.get(f"/week/{MONDAY}?edit=2")
    assert "What's there" not in r.text and f'action="/week/{MONDAY}/windows/2"' in r.text


def test_days_away_with_whats_there_and_a_window_only_on_those_days(client):
    store = client.app.state.store
    r = client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4, "run_outdoors", "treadmill"))
    assert r.status_code == 200
    edits = store.edits(date(2027, 1, 11))
    assert [(a.days, a.there) for a in edits.away] == [([2, 3, 4], [AwayThing.RUN_OUTDOORS, AwayThing.TREADMILL])]
    for d in (2, 3, 4):
        assert [(w.name, str(w.start), str(w.end)) for w in edits.windows[d]] == [("Hotel", "06:00:00", "07:00:00")]
    assert store.settings().windows(2) != edits.windows[2]  # the usual routine stays as it is
    page = r.text
    assert "You&#39;re away Wednesday to Friday" in page and "Away Wednesday to Friday" in page
    assert "Running outdoors, treadmill · Hotel 6:00–7:00" in page
    assert page.count('<div class="win" style="--at: 360; --len: 60"></div>') == 3
    assert "Hotel 6:00–7:00<br>Running outdoors, treadmill" in page
    # The Hotel window is only on its days: no "No hotel window on Mondays".
    assert "No hotel window" not in page
    assert page.count('class="away-tag"') >= 6  # desktop heads and phone days
    assert "Away: running outdoors, treadmill. Hotel is 6:00–7:00 this week." in page
    # Nothing is placed in a removed window on a day away.
    schedule = store.schedule(date(2027, 1, 11))
    assert all(p.window == "Hotel" for p in schedule.placements if p.day in (2, 3, 4) and p.minutes)
    # The editor opened on a day away shows its days and what's there.
    r = client.get(f"/week/{MONDAY}?edit=3")
    assert "What's there" in r.text and 'name="there_treadmill" value="1" checked' in r.text
    assert 'name="there_pool" value="1">' in r.text


def test_undo_brings_back_the_usual_days(client):
    store = client.app.state.store
    client.post(f"/week/{MONDAY}/blocked/add", data={"weekday": "3", "start": "18:00", "end": "19:00"})
    client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4, "run_outdoors"))
    edits = store.edits(date(2027, 1, 11))
    assert not [b for b in edits.blocked if b.weekday == 3]  # Thursday's evening is gone while away
    r = client.post(f"/week/{MONDAY}/away/3/undo")
    assert r.status_code == 200 and "You&#39;re away" not in r.text
    edits = store.edits(date(2027, 1, 11))
    assert not edits.away and not edits.windows
    assert [(str(b.start), str(b.end)) for b in edits.blocked if b.weekday == 3] == [("18:00:00", "19:00:00")]
    r = client.post(f"/week/{MONDAY}/away/3/undo", follow_redirects=False)
    assert r.headers["location"] == f"/week/{MONDAY}?notice=undone"  # undone already, in another tab


def thursday_changed(client) -> list[Window]:
    """Thursday's windows changed for the week before any trip: the morning removed, the evening from 17:30."""
    form = {}
    for i, w in enumerate(client.app.state.store.settings().windows(3)):
        form.update({f"w_{i}_name": w.name, f"w_{i}_start": str(w.start), f"w_{i}_end": str(w.end)})
        if w.name == "Morning":
            form[f"w_{i}_removed"] = "on"
        elif w.name == "Evening":
            form[f"w_{i}_start"] = "17:30"
    r = client.post(f"/week/{MONDAY}/windows/3", data=form)
    assert r.status_code == 200
    windows = client.app.state.store.edits(date(2027, 1, 11)).windows[3]
    assert [(w.name, str(w.start)) for w in windows] == [("Midday", "12:00:00"), ("Evening", "17:30:00")]
    return windows


def test_undo_of_a_trip_brings_back_a_window_change_made_before_it(client):
    store = client.app.state.store
    changed = thursday_changed(client)
    client.post(f"/week/{MONDAY}/blocked/add", data={"weekday": "4", "start": "18:00", "end": "19:00"})
    r = client.post(f"/week/{MONDAY}/away/3", data=away_form(client, 3, 3, 5, "run_outdoors", "gym"))
    assert r.status_code == 200
    edits = store.edits(date(2027, 1, 11))
    assert [w.name for w in edits.windows[3]] == ["Hotel"]
    # The row says Undo brings back Thursday as changed, not the usual week.
    assert "Undo brings back the days as they were before, with the windows you changed for Thursday." in r.text
    assert "Undo brings back your usual days" not in r.text
    r = client.post(f"/week/{MONDAY}/away/3/undo")
    assert r.status_code == 200 and "You&#39;re away" not in r.text
    edits = store.edits(date(2027, 1, 11))
    assert not edits.away and not edits.before_away
    assert edits.windows == {3: changed}  # Thursday as changed; Friday and Saturday usual
    assert [(str(b.start), str(b.end)) for b in edits.blocked if b.weekday == 4] == [("18:00:00", "19:00:00")]
    assert f"/week/{MONDAY}/windows/3/undo" in r.text  # its own Undo row is back
    # Undo of the window change itself still gives the usual Thursday back.
    client.post(f"/week/{MONDAY}/windows/3/undo")
    assert not store.edits(date(2027, 1, 11)).windows


def test_undo_of_a_trip_without_an_earlier_change_brings_back_the_usual_days(client):
    store = client.app.state.store
    r = client.post(f"/week/{MONDAY}/away/3", data=away_form(client, 3, 3, 5, "treadmill"))
    assert "Undo brings back your usual days and what they changed." in r.text
    assert sorted(store.edits(date(2027, 1, 11)).before_away) == [3, 4, 5]
    client.post(f"/week/{MONDAY}/away/4/undo")
    edits = store.edits(date(2027, 1, 11))
    assert not edits.away and not edits.windows and not edits.before_away and not edits.replaced_blocked


def test_editing_a_trip_keeps_the_days_as_they_were_before_it(client):
    store = client.app.state.store
    changed = thursday_changed(client)
    client.post(f"/week/{MONDAY}/away/3", data=away_form(client, 3, 3, 5, "run_outdoors"))
    # Saved again, with other things there and a day less: the trip's own Hotel isn't taken as Thursday's before.
    r = client.post(f"/week/{MONDAY}/away/3", data=away_form(client, 3, 3, 4, "gym", keep=("Evening",)))
    assert r.status_code == 200
    edits = store.edits(date(2027, 1, 11))
    assert [(a.days, a.there) for a in edits.away] == [([3, 4], [AwayThing.GYM])]
    assert sorted(edits.windows) == [3, 4] and sorted(edits.before_away) == [3, 4]
    assert edits.before_away[3].windows == changed
    # Moved to Friday and Saturday: Thursday is at home again, as changed.
    client.post(f"/week/{MONDAY}/away/4", data=away_form(client, 4, 4, 5))
    edits = store.edits(date(2027, 1, 11))
    assert edits.windows[3] == changed and sorted(edits.before_away) == [4, 5]
    client.post(f"/week/{MONDAY}/away/4/undo")
    assert store.edits(date(2027, 1, 11)).windows == {3: changed}


def test_switching_away_off_or_saving_other_days_replaces_the_away(client):
    store = client.app.state.store
    client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4))
    # Thursday to Saturday instead: Wednesday is at home again.
    client.post(f"/week/{MONDAY}/away/3", data=away_form(client, 3, 3, 5, "gym"))
    edits = store.edits(date(2027, 1, 11))
    assert [(a.days, a.there) for a in edits.away] == [([3, 4, 5], [AwayThing.GYM])]
    assert sorted(edits.windows) == [3, 4, 5]
    # The switch off ends it.
    client.post(f"/week/{MONDAY}/away/4", data={"from": "4", "to": "4"})
    edits = store.edits(date(2027, 1, 11))
    assert not edits.away and not edits.windows


def test_days_away_must_hold_the_day_and_not_be_over(client):
    assert client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 0, 2)).status_code == 400
    assert client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 3, 4)).status_code == 400
    with pytest.raises(ValidationError):
        Away(days=[1, 3])


def test_no_commute_on_a_day_away():
    settings = design_settings()
    week = season(settings)[3]
    home = plan_week(settings, week, WeekEdits())
    commuted = {p.day for p in home.placements if p.legs}
    assert commuted
    day = min(commuted)
    edits = WeekEdits(away=[Away(days=[day], there=[AwayThing.RUN_OUTDOORS])])
    away = plan_week(settings, week, edits)
    assert not [p for p in away.placements if p.legs and p.day == day]


HOTEL = [Window(name="Hotel", start=time(6), end=time(7))]


def away_week(*there: AwayThing, days=(2, 3, 4), **extra) -> WeekEdits:
    return WeekEdits(away=[Away(days=list(days), there=list(there))], windows={d: HOTEL for d in days}, **extra)


def test_days_away_take_only_what_is_there_and_keep_every_hard_rule():
    settings = design_settings()
    for week in season(settings)[2:20:3]:
        home = plan_week(settings, week, WeekEdits())
        edits = away_week(AwayThing.RUN_OUTDOORS, AwayThing.TREADMILL)
        schedule = plan_week(settings, week, edits, last_solve=home)
        assert_hard_rules(settings, schedule, windows=week_windows(settings, edits), away=edits.away_map())
        there = [p for p in schedule.placements if p.day in (2, 3, 4)]
        assert all(p.window == "Hotel" and p.away for p in there)
        assert not [p for p in there if p.session.sport in (Sport.SWIM, Sport.BIKE, Sport.BRICK)]
        assert all(p.session.swapped_from for p in there if p.session.sport is Sport.STRENGTH)


def test_a_pool_session_moves_home_and_gym_strength_becomes_body_weight():
    settings = design_settings()
    edits = away_week(AwayThing.RUN_OUTDOORS, AwayThing.TREADMILL)
    # A week with a swim on the days away (which weeks have one depends on how the planner arranges them).
    for week in season(settings)[12:]:
        home = plan_week(settings, week, WeekEdits())
        was_away = {p.session.id for p in home.placements if p.day in (2, 3, 4) and p.session.sport is Sport.SWIM}
        if was_away:
            break
    assert was_away
    schedule = plan_week(settings, week, edits, last_solve=home)
    for p in schedule.placements:
        if p.session.id in was_away:
            assert p.day not in (2, 3, 4) and p.mark == "Moved" and p.mark_from.startswith("was ")
    body = [p for p in schedule.placements if p.session.name == BODY_WEIGHT]
    assert body and all(p.mark == "Swapped" and p.mark_from.startswith("was gym, ") for p in body)
    assert all(p.minutes < s.minutes for p in body for s in home_sessions(home, p.session.id))


def home_sessions(schedule, sid):
    return [p.session for p in schedule.placements if p.session.id == sid]


def test_a_ride_becomes_a_run_where_there_is_no_bike():
    settings = design_settings()
    session = Session("bike-9", Sport.BIKE, "Cadence and recovery", 60, Intensity.EASY, priority=20)
    swaps = away_swaps([session], away_week(AwayThing.RUN_OUTDOORS))
    run = swaps["bike-9"]
    assert (run.sport, run.name, run.minutes, run.swapped_from) == (
        Sport.RUN,
        "Easy run",
        45,
        "cadence and recovery, 60 min",
    )
    hard = Session("bike-8", Sport.BIKE, "Sweet-spot intervals", 75, Intensity.HARD, key=True)
    assert "bike-8" not in away_swaps([hard], away_week(AwayThing.RUN_OUTDOORS))
    # Put back as it was (Undo): no swap.
    assert not away_swaps([session], away_week(AwayThing.RUN_OUTDOORS, unswapped=["bike-9"]))
    # The solver picks the run on a day away when no day at home has room for the ride.
    req = ScheduleRequest(
        MONDAY_DATE,
        [session],
        windows=[[] if d != 3 else HOTEL for d in range(7)],
        away={3: frozenset({"run_outdoors"})},
        swaps=swaps,
    )
    placed = solve(settings, req).placements
    assert [(p.day, p.session.name, p.minutes, p.indoor) for p in placed] == [(3, "Easy run", 45, False)]


def test_nothing_there_means_no_training():
    settings = design_settings()
    week = season(settings)[12]
    edits = away_week()
    schedule = plan_week(settings, week, edits)
    assert not [p for p in schedule.placements if p.day in (2, 3, 4)]
    assert_hard_rules(settings, schedule, windows=week_windows(settings, edits), away=edits.away_map())


def test_a_pool_where_you_are_takes_a_swim_at_any_time_of_the_window():
    settings = design_settings()
    session = Session("swim-9", Sport.SWIM, "Endurance swim", 45, Intensity.EASY)
    late = [Window(name="Hotel", start=time(21), end=time(22))]  # the home pool is closed then
    req = ScheduleRequest(
        MONDAY_DATE, [session], windows=[[] if d != 3 else late for d in range(7)], away={3: frozenset({"pool"})}
    )
    assert [(p.day, p.start) for p in solve(settings, req).placements] == [(3, time(21))]


def test_each_swap_is_a_change_with_undo(client):
    store = client.app.state.store
    client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4, "run_outdoors", "treadmill"))
    schedule = store.schedule(date(2027, 1, 11))
    swapped = [p for p in schedule.placements if p.mark == "Swapped"]
    assert swapped, "a gym session on a day away becomes body-weight strength"
    page = client.get(f"/week/{MONDAY}").text
    p = swapped[0]
    assert f"/week/{MONDAY}/away/swap/{p.session.id}/undo" in page and "Swapped" in page
    assert "No gym where you are." in page or "No bike where you are." in page
    r = client.post(f"/week/{MONDAY}/away/swap/{p.session.id}/undo")
    assert r.status_code == 200
    assert p.session.id in store.edits(date(2027, 1, 11)).unswapped
    after = {q.session.id: q for q in store.schedule(date(2027, 1, 11)).placements}
    assert p.session.id not in after or not after[p.session.id].session.swapped_from
    # Ending the away forgets the swaps put back.
    client.post(f"/week/{MONDAY}/away/2/undo")
    assert not store.edits(date(2027, 1, 11)).unswapped


def test_undo_of_a_trip_puts_every_session_back_where_it_was_tests_too(tmp_path, one_worker):
    """Undo of days away re-solves around where each session was before the trip: sessions don't trade days
    (a test week's threshold tests especially), even with a window change made before the trip kept."""
    from tri_planner.core.settings import Settings

    one_worker(0)  # a week with a session alone in an evening
    test_week = next(w for w in season(Settings()) if w.test and w.index > 2)
    monday = test_week.start
    app = create_app(tmp_path / "test.db", today=lambda: monday)
    with TestClient(app) as client:
        sign_in(client)
        store = client.app.state.store
        page = f"/week/{monday.isoformat()}"
        client.get(page)
        thursday = {}
        for i, w in enumerate(store.settings().windows(3)):
            thursday.update({f"w_{i}_name": w.name, f"w_{i}_start": str(w.start), f"w_{i}_end": str(w.end)})
        assert client.post(f"{page}/windows/3", data=thursday).status_code == 200
        # One session starts later than the planner would start it, a place as good: Undo goes back to the minute.
        schedule = store.schedule(monday)
        alone = next(
            i
            for i, p in enumerate(schedule.placements)
            if p.window == "Evening"
            and p.day > 0
            and not any(
                q.day == p.day and q.start >= p.start for q in [*schedule.placements, *schedule.fixed] if q != p
            )
        )
        p = schedule.placements[alone]
        schedule.placements[alone] = replace(p, start=time(p.start.hour, p.start.minute + 15))
        store.save_schedule(schedule)
        before = {p.session.id: (p.day, p.window, p.start) for p in store.schedule(monday).placements}
        assert any(p.session.test for p in store.schedule(monday).placements)
        form = {"away": "1", "from": "3", "to": "5", "there_run_outdoors": "1", "there_gym": "1"}
        for i, w in enumerate(store.settings().windows(3)):
            form.update({f"w_{i}_name": w.name, f"w_{i}_start": str(w.start), f"w_{i}_end": str(w.end)})
            form[f"w_{i}_removed"] = "on"
        form.update({"new_name": "Hotel", "new_start": "6:00", "new_end": "7:00"})
        assert client.post(f"{page}/away/3", data=form).status_code == 200
        during = {p.session.id: (p.day, p.window, p.start) for p in store.schedule(monday).placements}
        assert during != before, "the trip moved something"
        assert store.edits(monday).away[0].placed_before
        assert client.post(f"{page}/away/3/undo").status_code == 200
        after = store.schedule(monday)
        assert {p.session.id: (p.day, p.window, p.start) for p in after.placements} == before
        assert_hard_rules(store.settings(), after)


# Other activities on days away (the usual ones happen at home)


def game_on(schedule, day: int) -> bool:
    return any(f.label == "Hockey game" and f.day == day for f in schedule.fixed)


def test_days_away_drop_the_other_activities_on_them_and_undo_brings_them_back(client):
    store = client.app.state.store
    monday = date(2027, 1, 11)
    # The editor lists the week's other activities on the days chosen, none kept to start with.
    page = client.get(f"/week/{MONDAY}?edit=2&away=1").text
    assert "Hockey game · Thu 17:00" in page and 'name="keep_hockey-game_3_1700" value="1">' in page
    assert "Pick one to keep it on the trip." in page
    client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4, "run_outdoors"))
    edits = store.edits(monday)
    assert [(o.activity, o.weekday) for o in edits.away[0].dropped] == [("hockey-game", 3)]
    assert not any(o.activity == "hockey-game" for o in edits.activities)
    assert any(o.activity == "hockey-practice" for o in edits.activities)  # Tuesday is at home
    assert not game_on(store.schedule(monday), 3)
    assert "off: you are away" in client.get(f"/week/{MONDAY}").text
    # Undo of the trip brings the game back.
    client.post(f"/week/{MONDAY}/away/3/undo")
    edits = store.edits(monday)
    assert any(o.activity == "hockey-game" and o.weekday == 3 for o in edits.activities)
    assert game_on(store.schedule(monday), 3)


def test_an_activity_kept_on_the_trip_stays_and_shows_in_the_row_of_its_time(client):
    from tri_planner.web.week_view import week_grid

    store = client.app.state.store
    monday = date(2027, 1, 11)
    form = away_form(client, 2, 2, 4, "run_outdoors", **{"keep_hockey-game_3_1700": "1"})
    client.post(f"/week/{MONDAY}/away/2", data=form)
    edits = store.edits(monday)
    assert edits.away[0].dropped == [] and edits.activities is None  # the usual activities, game included
    schedule = store.schedule(monday)
    assert game_on(schedule, 3)
    # Thursday has only the Hotel window (6:00–7:00): the 17:00 game goes in the Evening row, not under Hotel.
    rows, _ = week_grid(week_windows(store.settings(), edits), schedule, [], date(2027, 1, 12) - monday)
    where = [
        r["name"]
        for r in rows
        if any(getattr(i.get("item"), "label", "") == "Hockey game" for i in r["cells"][3]["items"])
    ]
    assert where == ["Evening"]
    # Editing the trip shows the game as kept.
    assert 'name="keep_hockey-game_3_1700" value="1" checked' in client.get(f"/week/{MONDAY}?edit=3").text


def test_a_trip_left_with_no_windows_says_there_is_no_time_not_that_nothing_is_there(client):
    things = ("run_outdoors", "treadmill", "gym", "pool", "indoor_bike", "bike")
    client.get(f"/week/{MONDAY}")
    form = away_form(client, 2, 2, 4, *things, new_name="", new_start="", new_end="")
    r = client.post(f"/week/{MONDAY}/away/2", data=form)
    assert r.status_code == 200
    page = r.text
    assert "· no windows" in page
    assert "No time to train Wednesday to Friday: the trip has no windows." in page
    assert "where you are." not in page
    # The week can't fit everything: the banner points at the trip's Change, where Restore brings the windows back.
    if "This week doesn&#39;t fit everything" in page:
        assert f'href="/week/{MONDAY}?edit=2&amp;away=1#editor">Change the trip</a>' in page
