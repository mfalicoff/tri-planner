"""The usual strength length, one session's length and place on its page, and saved places with the calendar's
location. Synthetic athlete and made-up addresses."""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in
from test_settings_rejected import page_form

from tri_planner.core.settings import PlaceUse, SavedPlace, Settings
from tri_planner.planning import places
from tri_planner.planning.plan import season, sessions_for, week_for
from tri_planner.planning.planner import week_sessions
from tri_planner.planning.sessions import Phase, Sport, monday_of
from tri_planner.replanning.service import week_schedule
from tri_planner.sending import calendar_feed
from tri_planner.web.app import create_app

TODAY = date(2026, 12, 14)  # a Monday, early in the default season
NOW = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
WORK = SavedPlace(id="work", name="Work gym", address="12 Example Street, Springfield", usual_for=[PlaceUse.GYM])
CLUB = SavedPlace(id="club", name="Regular gym")
POOL = SavedPlace(id="pool", name="City pool", usual_for=[PlaceUse.POOL])


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db", today=lambda: TODAY, now=lambda: NOW)
    c = sign_in(TestClient(app))
    app.state.store.save_settings(Settings(saved_places=[WORK, CLUB, POOL]))
    return c


def strength_lengths(settings: Settings, week) -> set[int]:
    return {s.minutes for s in sessions_for(settings, week) if s.sport is Sport.STRENGTH}


def this_week(client, sport=Sport.STRENGTH):
    store = client.app.state.store
    week = week_for(store.settings(), monday_of(TODAY))
    schedule = week_schedule(store, week, TODAY, NOW)
    return week, schedule, [p for p in schedule.placements if p.session.sport is sport and p.minutes]


def post(client, path: str, **values):
    form: dict[str, list[str]] = {}
    for k, v in page_form(client, path):
        form.setdefault(k, []).append(v)
    form.update({k: v if isinstance(v, list) else [v] for k, v in values.items()})
    return client.post("/settings", data=form, follow_redirects=False)


# The usual length


def test_the_usual_length_holds_until_peak_and_empty_follows_the_phase():
    own, usual = Settings(strength_minutes=75), Settings()
    for week in season(own):
        if week.race_week:
            continue
        light = week.phase in (Phase.PEAK, Phase.TAPER)
        assert strength_lengths(own, week) == {30 if light else 75}
        by_phase = {Phase.PREP: 60, Phase.BASE: 60, Phase.BUILD: 45}
        assert strength_lengths(usual, week) == {by_phase.get(week.phase, 30)}


def test_without_a_gym_the_athletes_own_length_is_not_cut():
    base = Settings()
    closed = {f: h.model_copy(update={"weekdays": [], "weekends": [], "days": {}}) for f, h in base.facilities.items()}
    settings = Settings(strength_minutes=50, facilities=closed)
    assert not settings.has_gym
    lifts = [s for s in week_sessions(settings, season(settings)[1], None) if s.sport is Sport.STRENGTH]
    assert lifts and {s.minutes for s in lifts} == {50}


def test_settings_save_the_length_and_refuse_one_out_of_range(client):
    store = client.app.state.store
    assert post(client, "/settings/strength", strength_minutes="70").status_code == 303
    assert store.settings().strength_minutes == 70
    assert {p.minutes for p in this_week(client)[2]} == {70}
    assert post(client, "/settings/strength", strength_minutes="500").status_code == 400
    assert store.settings().strength_minutes == 70
    assert post(client, "/settings/strength", strength_minutes="").status_code == 303
    assert store.settings().strength_minutes is None


# One session


def test_one_sessions_length_and_place_change_for_its_week_only(client):
    week, _, lifts = this_week(client)
    url = f"/session/{week.start}/{lifts[-1].session.id}"
    assert "Change length or place" in client.get(url).text
    assert 'id="change-minutes"' in client.get(f"{url}?edit=1").text
    r = client.post(f"{url}/change", data={"minutes": "80", "place": "club"}, follow_redirects=False)
    assert r.headers["location"] == url
    _, schedule, after = this_week(client)
    changed = next(p for p in after if p.session.id == lifts[-1].session.id)
    assert changed.minutes == 80 and changed.session.place == "club"
    assert {p.minutes for p in after if p is not changed} == {60}
    assert_hard_rules(client.app.state.store.settings(), schedule)
    assert "Regular gym" in client.get(url).text
    client.post(f"{url}/change", data={"minutes": "", "place": ""})
    assert {p.minutes for p in this_week(client)[2]} == {60}
    assert "Work gym" in client.get(url).text


@pytest.mark.parametrize(("minutes", "error"), [("5", "minutes"), ("abc", "minutes"), ("180", "room")])
def test_a_length_that_cant_be_is_refused_and_changes_nothing(client, minutes, error):
    if error == "room":  # no window holds three hours
        store = client.app.state.store
        s = store.settings()
        short = [w.model_copy(update={"end": time(w.start.hour + 2)}) for w in s.routine.weekdays]
        store.save_settings(
            s.model_copy(update={"routine": s.routine.model_copy(update={"weekdays": short, "weekends": short})})
        )
    week, _, lifts = this_week(client)
    sid = lifts[-1].session.id
    r = client.post(f"/session/{week.start}/{sid}/change", data={"minutes": minutes}, follow_redirects=False)
    assert f"error={error}" in r.headers["location"]
    assert 'role="alert"' in client.get(r.headers["location"]).text
    assert client.app.state.store.edits(week.start).lengths == {}
    assert sid in {p.session.id for p in this_week(client)[2]}


def test_a_swim_takes_a_place_but_no_length(client):
    week, _, swims = this_week(client, Sport.SWIM)
    p = swims[-1]
    client.post(f"/session/{week.start}/{p.session.id}/change", data={"minutes": "90", "place": "club"})
    after = next(q for q in this_week(client, Sport.SWIM)[2] if q.session.id == p.session.id)
    assert after.minutes == p.minutes and after.session.place == "club"


# Saved places


def test_places_are_added_edited_and_deleted_in_settings(client):
    store = client.app.state.store
    r = post(client, "/settings/facilities", saved_new_name="River path", saved_new_use=["run", "ride"])
    assert r.status_code == 303
    assert [x.name for x in store.settings().saved_places] == ["Work gym", "Regular gym", "City pool", "River path"]
    assert store.settings().saved_places[-1].usual_for == [PlaceUse.RIDE, PlaceUse.RUN]
    assert store.settings().saved_places[0] == WORK
    assert post(client, "/settings/facilities", saved_1_delete="on").status_code == 303
    assert "Regular gym" not in [x.name for x in store.settings().saved_places]


def test_saving_a_facilitys_hours_keeps_the_saved_places(client):
    assert 'id="saved-places"' not in client.get("/settings/facilities?edit=pool").text
    assert post(client, "/settings/facilities?edit=pool", travel_pool="10").status_code == 303
    assert client.app.state.store.settings().saved_places == [WORK, CLUB, POOL]


def test_two_usual_places_for_one_thing_are_refused(client):
    r = post(client, "/settings/facilities", saved_1_use=["gym"])
    assert r.status_code == 400 and "Work gym is already the usual place for gym sessions" in r.text
    assert client.app.state.store.settings().saved_places == [WORK, CLUB, POOL]


def test_the_calendar_has_the_location(client):
    store = client.app.state.store
    settings = store.settings()
    week, _, lifts = this_week(client)
    client.post(f"/session/{week.start}/{lifts[0].session.id}/change", data={"place": "club"})
    found = {e.uid: e for e in calendar_feed.events(store, TODAY)}
    for p in this_week(client)[2]:
        want = "Regular gym" if p.session.id == lifts[0].session.id else WORK.text
        assert found[f"{week.start}-{p.session.id}@tri-planner"].location == want
    body = calendar_feed.ics(list(found.values()), NOW).replace("\r\n ", "")
    assert "LOCATION:Work gym\\, 12 Example Street\\, Springfield\r\n" in body
    assert "LOCATION:City pool\r\n" in body
    # A deleted place falls back to the usual one, and nothing saved means no location.
    p = next(p for p in this_week(client)[2] if p.session.place == "club")
    assert places.saved_place(settings.model_copy(update={"saved_places": [WORK]}), p) == WORK
    assert places.saved_place(settings.model_copy(update={"saved_places": []}), p) is None


def test_a_later_week_keeps_its_own_places(client):
    store = client.app.state.store
    week, _, lifts = this_week(client)
    client.post(f"/session/{week.start}/{lifts[0].session.id}/change", data={"place": "club", "minutes": "50"})
    later = week_for(store.settings(), week.start + timedelta(days=7))
    sessions = week_sessions(store.settings(), later, store.edits(later.start))
    assert not any(s.place for s in sessions)
    assert {s.minutes for s in sessions if s.sport is Sport.STRENGTH} == {60}
