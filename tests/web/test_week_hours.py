"""Opening hours for one week, from the Week page: set in Edit times, a save that re-plans, what the week says
afterwards, Undo, and the weeks around it untouched (synthetic data only)."""

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in
from week_times import hours, save

from tri_planner.core.settings import Facility, parse_ranges
from tri_planner.planning.plan import week_for
from tri_planner.planning.sessions import Sport
from tri_planner.replanning import draft as drafts
from tri_planner.web import hours_form
from tri_planner.web.app import create_app

MONDAY = "2027-01-11"
WEEK = date(2027, 1, 11)
TODAY = date(2027, 1, 12)  # a Tuesday: Monday is over


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: TODAY)
    with TestClient(app) as c:
        yield sign_in(c)


def swim_days(store, monday: date = WEEK) -> dict[int, object]:
    return {p.day: p for p in store.schedule(monday).placements if p.session.sport is Sport.SWIM}


def a_swim_ahead(client):
    """A swim on a day still to come (planning the week first)."""
    client.get(f"/week/{MONDAY}")
    return next(p for d, p in sorted(swim_days(client.app.state.store).items()) if d >= 2)


def set_hours(client, text: dict[str, str], monday: str = MONDAY):
    """Save a place's hours on single days in Edit times, each given as the text Settings reads
    (``{"h_pool_3": "Closed", "h_gym_5": "9:00–12:00"}``); an empty one is the day's usual hours."""
    settings = client.app.state.store.settings()
    forms = []
    for name, value in text.items():
        _, place, day = name.split("_")
        ranges = hours_form._read(place, value)
        if ranges is None:
            ranges = hours_form.usual_hours(settings, place, int(day))
        forms.append(hours(place, int(day), *[(r.start, r.end) for r in ranges]))
    return save(client, monday, *forms)


def field(page: str, name: str) -> str:
    """The value the form shows in a field."""
    tag = re.search(rf'<input[^>]*\bname="{name}"[^>]*>', page)
    assert tag, f"no field {name}"
    return re.search(r'\bvalue="([^"]*)"', tag.group(0)).group(1)


def test_the_weeks_menu_opens_edit_times_with_the_hours_in_force(client):
    page = client.get(f"/week/{MONDAY}").text
    assert f'href="/week/{MONDAY}?times=hours#times-form"' in page and "Opening hours this week…" in page
    assert 'id="times-form"' not in page
    page = client.get(f"/week/{MONDAY}?times=hours&day=3").text
    assert f'action="/week/{MONDAY}/times"' in page and "Thursday&#39;s pool hours" in page
    # Every place the athlete uses, each day still to come with the hours in force.
    assert (field(page, "h3_pool_0_start"), field(page, "h3_pool_0_end")) == ("6:00", "8:30")
    assert (field(page, "h3_pool_1_start"), field(page, "h3_pool_1_end")) == ("11:30", "13:30")
    assert (field(page, "h5_pool_0_start"), field(page, "h5_pool_0_end")) == ("7:00", "10:00")
    assert (field(page, "h3_gym_0_start"), field(page, "h3_gym_0_end")) == ("5:30", "22:00")
    assert (field(page, "h6_track_0_start"), field(page, "h6_track_0_end")) == ("11:00", "14:00")
    assert 'name="h2_home_rows"' in page and "Home trainer" in page
    # Monday is over: its hours can't change.
    assert 'name="h0_pool_rows"' not in page
    # The address of the card that went leads here too.
    assert 'id="times-form"' in client.get(f"/week/{MONDAY}?hours=1").text


def test_only_the_places_the_athlete_uses_are_listed(client):
    store = client.app.state.store
    settings = store.settings()
    facilities = {
        **settings.facilities,
        Facility.TRACK: settings.facilities[Facility.TRACK].model_copy(
            update={"weekdays": [], "weekends": [], "days": {}}
        ),
    }
    store.save_settings(settings.model_copy(update={"facilities": facilities, "home_trainer": False}))
    page = client.get(f"/week/{MONDAY}?times=hours").text
    assert 'name="h3_pool_rows"' in page and 'name="h3_gym_rows"' in page
    assert 'name="h3_track_rows"' not in page and 'name="h3_home_rows"' not in page


def test_a_closed_day_is_saved_for_that_date_only_and_the_week_is_planned_again(client):
    store = client.app.state.store
    was = a_swim_ahead(client)
    following = WEEK + timedelta(days=7)
    client.get(f"/week/{following.isoformat()}")
    next_before = store.schedule(following)
    usual = store.settings().model_dump_json()
    r = set_hours(client, {f"h_pool_{was.day}": "Closed"})
    assert r.status_code == 200 and "Not saved" not in r.text
    edits = store.edits(WEEK)
    assert edits.hours == {"pool": {was.day: []}}
    # The pattern in Settings stays as it is, and the next week has no change and the same plan.
    assert store.settings().model_dump_json() == usual
    assert store.edits(following).hours == {}
    assert [(p.session.id, p.day, p.start) for p in store.schedule(following).placements] == [
        (p.session.id, p.day, p.start) for p in next_before.placements
    ]
    schedule = store.schedule(WEEK)
    assert was.day not in swim_days(store)
    moved = next(p for p in schedule.placements if p.session.id == was.session.id)
    assert moved.mark == "Moved"
    assert_hard_rules(
        store.settings(), schedule, hours=edits.hours, locked={p.session.id for p in schedule.placements if p.day < 1}
    )
    # The day says so, the change says why and what it moved, with Undo, and it is listed with Change.
    day = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][was.day]
    page = r.text
    assert "Pool closed</span>" in page and "Pool closed <span" in page
    assert f"Pool closed on {day}: " in page and " moved to " in page
    assert "You changed the pool&#39;s hours for this week. Usually " in page
    assert f'action="/week/{MONDAY}/hours/pool/undo"' in page
    change = f'href="/week/{MONDAY}?times=hours&amp;place=pool#times-form" aria-label="Change pool hours this week"'
    assert "Pool hours" in page and change in page
    # Edit times now shows the day closed, and the way back.
    page = client.get(f"/week/{MONDAY}?times=hours&day={was.day}").text
    assert "data-closed" in page and "Back to the usual hours" in page


def test_several_days_and_places_take_one_save(client):
    store = client.app.state.store
    client.get(f"/week/{MONDAY}")
    form = {"h_pool_2": "closed", "h_pool_3": "12:00 to 13:00", "h_gym_4": "6-9, 17:00–20:00", "h_home_5": "Off"}
    r = set_hours(client, form)
    assert r.status_code == 200 and "Not saved" not in r.text
    edits = store.edits(WEEK)
    assert edits.hours == {
        "pool": {2: [], 3: parse_ranges("12:00–13:00")},
        "gym": {4: parse_ranges("6:00–9:00, 17:00–20:00")},
        "home": {5: []},
    }
    schedule = store.schedule(WEEK)
    done = {p.session.id for p in schedule.placements if p.day < 1}
    assert_hard_rules(store.settings(), schedule, hours=edits.hours, locked=done)
    page = r.text
    assert "Pool hours changed on Wednesday and Thursday" in page
    assert "Wednesday closed, Thursday 12:00–13:00" in page
    assert "Gym open 6:00–9:00, 17:00–20:00 on Friday" in page and "Home trainer off on Saturday" in page
    assert page.count("/hours/pool/undo") == 1


def test_a_field_emptied_or_holding_the_usual_hours_changes_nothing(client):
    store = client.app.state.store
    client.get(f"/week/{MONDAY}")
    before = [(p.session.id, p.day, p.start) for p in store.schedule(WEEK).placements]
    form = {"h_pool_3": "", "h_pool_4": "6:00–8:30, 11:30–13:30", "h_home_4": "any time", "h_track_5": "11-14"}
    assert set_hours(client, form).status_code == 200
    assert store.edits(WEEK).hours == {}
    assert [(p.session.id, p.day, p.start) for p in store.schedule(WEEK).placements] == before
    # And an emptied field takes a day's own hours off again.
    set_hours(client, {"h_pool_3": "Closed", "h_gym_3": "Closed"})
    set_hours(client, {"h_pool_3": "", "h_gym_3": "Closed"})
    assert store.edits(WEEK).hours == {"gym": {3: []}}


def test_days_that_are_over_cant_change(client):
    store = client.app.state.store
    client.get(f"/week/{MONDAY}")
    set_hours(client, {"h_pool_0": "Closed", "h_gym_0": "Closed"})
    assert store.edits(WEEK).hours == {}


def test_hours_that_cant_be_read_save_nothing_and_say_so_at_their_field(client):
    store = client.app.state.store
    client.get(f"/week/{MONDAY}")
    r = save(client, MONDAY, hours("pool", 3), hours("gym", 4, ("6:00", "noon")))
    assert r.status_code == 400
    assert store.edits(WEEK).hours == {}
    assert "Gym on Friday: noon is not a time of day" in r.text
    # What was typed is still in the form, the field in error marked.
    assert 'name="h3_pool_rows"' in r.text and 'name="h3_pool_0_start"' not in r.text
    assert field(r.text, "h4_gym_0_end") == "noon"
    assert re.search(r'<input[^>]*name="h4_gym_0_end"[^>]*aria-invalid="true"', r.text)


def test_undo_puts_the_usual_hours_and_the_week_back(client):
    store = client.app.state.store
    was = a_swim_ahead(client)
    before = [(p.session.id, p.day, p.start) for p in store.schedule(WEEK).placements]
    set_hours(client, {f"h_pool_{was.day}": "Closed", "h_gym_5": "Closed"})
    assert [(p.session.id, p.day, p.start) for p in store.schedule(WEEK).placements] != before
    # The gym's Undo leaves the pool's change; the pool's, the last one, puts every session back where it was.
    client.post(f"/week/{MONDAY}/hours/gym/undo")
    assert store.edits(WEEK).hours == {"pool": {was.day: []}}
    r = client.post(f"/week/{MONDAY}/hours/pool/undo")
    assert r.status_code == 200
    edits = store.edits(WEEK)
    assert edits.hours == {} and edits.hours_before == []
    schedule = store.schedule(WEEK)
    assert [(p.session.id, p.day, p.start) for p in schedule.placements] == before
    assert not [p for p in schedule.placements if p.mark]
    assert "/hours/pool/undo" not in r.text and "hours-tag" not in r.text and "Pool hours" not in r.text
    # Undone again, from a page left open: nothing to undo, said plainly.
    assert "already undone" in client.post(f"/week/{MONDAY}/hours/pool/undo").text


def test_back_to_the_usual_hours_takes_every_change_off(client):
    store = client.app.state.store
    client.get(f"/week/{MONDAY}")
    set_hours(client, {"h_pool_3": "Closed", "h_gym_5": "9:00–12:00"})
    # Back to the usual hours fills a day's fields with them; saved, the day has none of its own any more.
    r = set_hours(client, {"h_pool_3": "", "h_gym_5": ""})
    assert r.status_code == 200 and store.edits(WEEK).hours == {}


def test_reset_this_week_says_it_takes_the_hours_off(client):
    store = client.app.state.store
    client.get(f"/week/{MONDAY}")
    set_hours(client, {"h_pool_3": "Closed", "h_gym_5": "9:00–12:00"})
    assert "Changed opening hours: Thursday, Saturday" in client.get(f"/week/{MONDAY}?confirm=reset").text
    assert client.post(f"/week/{MONDAY}/reset").status_code == 200
    assert store.edits(WEEK).hours == {}


def test_moving_a_session_is_checked_against_the_days_own_hours(client):
    store = client.app.state.store
    swim = a_swim_ahead(client)
    week = week_for(store.settings(), WEEK)
    _, targets = drafts.target_list(store, week, TODAY, f"s:{swim.session.id}")
    could = {t.day for t in targets if t.ok and t.day != swim.day and t.day >= 2}
    assert could, "the swim can go to another day while the pool keeps its usual hours"
    # The pool closed on one of those days, this week only: Move… and dragging refuse it, saying why.
    shut = min(could)
    set_hours(client, {f"h_pool_{shut}": "Closed"})
    _, targets = drafts.target_list(store, week, TODAY, f"s:{swim.session.id}")
    there = [t for t in targets if t.day == shut]
    assert there and not any(t.ok for t in there)
    assert any("pool is closed" in (t.reason or "").lower() for t in there)
    # Move… says so on the Week page too.
    page = client.get(f"/week/{MONDAY}?move=s:{swim.session.id}&day={shut}").text
    assert "pool is closed" in page.lower()


def test_a_session_the_athlete_placed_stays_when_the_new_hours_allow_it(client):
    store = client.app.state.store
    was = a_swim_ahead(client)
    week = week_for(store.settings(), WEEK)
    other = next(p for p in store.schedule(WEEK).placements if p.session.sport is Sport.STRENGTH and p.day >= 2)
    _, targets = drafts.target_list(store, week, TODAY, f"s:{other.session.id}")
    target = next(t for t in targets if t.ok and t.day != other.day and t.day >= 2 and t.day != was.day)
    data = {"key": f"s:{other.session.id}", "day": str(target.day), "window": target.window.name, "position": "0"}
    assert client.post(f"/week/{MONDAY}/draft/move", data=data).status_code == 200
    assert client.post(f"/week/{MONDAY}/draft/apply").status_code == 200
    kept = next(p for p in store.schedule(WEEK).placements if p.session.id == other.session.id)
    assert kept.day == target.day
    set_hours(client, {f"h_pool_{was.day}": "Closed"})
    after = next(p for p in store.schedule(WEEK).placements if p.session.id == other.session.id)
    assert (after.day, after.start) == (kept.day, kept.start)


def test_a_finished_week_has_no_form_and_takes_no_change(tmp_path):
    clock = {"today": TODAY}
    app = create_app(tmp_path / "test.db", today=lambda: clock["today"])
    with TestClient(app) as c:
        sign_in(c)
        c.get(f"/week/{MONDAY}")
        clock["today"] = TODAY + timedelta(days=14)
        page = c.get(f"/week/{MONDAY}?times=hours").text
        assert 'id="times-form"' not in page and "Opening hours this week…" not in page
        set_hours(c, {"h_pool_3": "Closed"})
        assert app.state.store.edits(WEEK).hours == {}
