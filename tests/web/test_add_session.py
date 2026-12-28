"""Add a session on top of the plan (docs/design/screens/week-add-session.html): the dialog and its builder as a
page, adding and removing, and that the plan neither counts the session nor moves for it until it is re-planned,
when it goes around it (synthetic data)."""

import re
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import season
from tri_planner.planning.sessions import Intensity, Sport
from tri_planner.replanning.service import added_sessions, after_week_edit
from tri_planner.sending.watch_workouts import for_session as watch_for
from tri_planner.sending.watch_workouts import is_sent
from tri_planner.training.matching import match_week
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 12)  # a Tuesday
MONDAY = date(2027, 1, 11)
WEEK = f"/week/{MONDAY.isoformat()}"
NOW = datetime(2027, 1, 12, 12, 0, tzinfo=UTC)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: TODAY, now=lambda: NOW)
    with TestClient(app) as c:
        sign_in(c)
        c.get(WEEK)  # the week is solved
        yield c


def store_of(client):
    return client.app.state.store


def free(client) -> dict[int, list[tuple[int, int]]]:
    """Each day's free time as the grid says it: minutes after midnight."""
    page = client.get(WEEK).text
    out: dict[int, list[tuple[int, int]]] = {}
    for spans, day in re.findall(r'data-free="([^"]*)" class="col[^"]*" data-day="(\d)"', page):
        out.setdefault(int(day), []).extend(tuple(map(int, s.split("-"))) for s in spans.split())
    return out


def a_time(client, least: int = 60) -> tuple[int, int]:
    """A day ahead and a quarter hour on it with ``least`` minutes free."""
    for day, spans in sorted(free(client).items()):
        if day <= 1:
            continue
        for a, b in spans:
            at = -(-a // 15) * 15
            if b - at >= least:
                return day, at
    raise AssertionError("the week has no free time")


def at_words(day: int, minute: int) -> str:
    return f"{day}@{minute // 60}:{minute % 60:02d}"


def sheet(response) -> str:
    assert response.status_code == 200, response.text[:500]
    return response.text[response.text.index('id="sheet"') :]


def test_the_grid_says_where_a_session_can_be_added_and_the_days_menu_opens_the_dialog(client):
    spans = free(client)
    assert spans and all(b - a >= 15 for day in spans.values() for a, b in day)
    assert 0 not in spans  # Monday is over
    page = client.get(WEEK).text
    assert "Add a session…" in page and '<script src="/static/week-add.js" defer></script>' in page


def test_the_dialog_lists_the_sports_workouts_at_the_length_and_another_sport_lists_its_own(client):
    day, at = a_time(client)
    s = sheet(client.get(WEEK, params={"add": at_words(day, at)}))
    assert "Add a session" in s and "Workouts for 45 minutes" in s
    assert 'value="Easy run" checked' in s and "Build your own" in s
    assert 'formaction="' + WEEK + '/added"' in s
    swim = sheet(client.get(WEEK, params={"add": at_words(day, at), "sport": "run", "go": "sport:swim"}))
    assert "Easy swim" in swim and "Easy run" not in swim
    longer = sheet(client.get(WEEK, params={"add": at_words(day, at), "sport": "run", "minutes": "45", "go": "len:15"}))
    assert "Workouts for 60 minutes" in longer


def test_a_session_is_added_without_moving_the_plan_or_its_hours(client):
    store = store_of(client)
    before = store.schedule(MONDAY)
    day, at = a_time(client)
    form = {"add": at_words(day, at), "sport": "run", "minutes": "45", "workout": "Easy run with strides"}
    r = client.post(f"{WEEK}/added", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{WEEK}?on={day}"
    after = store.schedule(MONDAY)
    assert after.placements == before.placements and after.planned_minutes == before.planned_minutes
    assert after.added_minutes == 45
    (a,) = store.edits(MONDAY).added
    assert (a.weekday, a.start, a.minutes, a.sport, a.name) == (
        day,
        time(at // 60, at % 60),
        45,
        Sport.RUN,
        "Easy run with strides",
    )
    page = client.get(WEEK).text
    assert "is-added" in page and "45 min added" in page and f"/session/{MONDAY.isoformat()}/added-{a.id}" in page
    # The time is taken: the same again is refused, and the dialog says why.
    again = client.post(f"{WEEK}/added", data=form)
    assert again.status_code == 400 and "isn&#39;t free any more" in again.text
    assert len(store.edits(MONDAY).added) == 1


def test_what_is_not_free_too_long_or_not_a_workout_is_refused(client):
    day, at = a_time(client)
    base = {"add": at_words(day, at), "sport": "run", "minutes": "45"}
    assert client.post(f"{WEEK}/added", data={**base, "add": "1@3:00", "workout": "Easy run"}).status_code == 400
    assert client.post(f"{WEEK}/added", data={**base, "workout": "No such workout"}).status_code == 400
    assert client.post(f"{WEEK}/added", data={**base, "minutes": "240", "workout": "Easy run"}).status_code == 400
    assert store_of(client).edits(MONDAY).added == []


def test_the_builder_adds_a_workout_as_long_as_its_steps(client):
    store = store_of(client)
    day, at = a_time(client)
    opened = sheet(client.get(WEEK, params={"add": at_words(day, at), "sport": "run", "minutes": "45", "go": "build"}))
    assert "Build your own run" in opened and "4 × 4 min at threshold" in opened and "45 min" in opened
    built = {
        "add": at_words(day, at),
        "sport": "run",
        "build": "1",
        "name": "Mine",
        "a": ["10", "3", "5"],
        "z": ["2", "5", "1"],
        "n": ["1", "5", "1"],
        "b": ["0", "2", "0"],
        "y": ["1", "1", "1"],
    }
    more = sheet(client.get(WEEK, params={**built, "go": "step"}))
    assert more.count('name="a"') == 4
    r = client.post(f"{WEEK}/added", data=built, follow_redirects=False)
    assert r.status_code == 303
    (a,) = store.edits(MONDAY).added
    assert (a.name, a.minutes, a.intensity, len(a.steps)) == ("Mine", 10 + 5 * 3 + 4 * 2 + 5, Intensity.HARD, 3)
    (p,) = added_sessions(store, MONDAY)
    assert p.session.built is not None and is_sent(p.session)
    assert watch_for(p.session, p.minutes, store.settings())
    page = client.get(f"/session/{MONDAY.isoformat()}/added-{a.id}")
    assert page.status_code == 200 and "Mine" in page.text and "You added it on top of the plan" in page.text


def test_an_added_session_is_removed_from_its_page(client):
    store = store_of(client)
    day, at = a_time(client)
    client.post(
        f"{WEEK}/added", data={"add": at_words(day, at), "sport": "bike", "minutes": "30", "workout": "Easy ride"}
    )
    (a,) = store.edits(MONDAY).added
    page = client.get(f"/session/{MONDAY.isoformat()}/added-{a.id}").text
    assert f'action="{WEEK}/added/{a.id}/remove"' in page
    r = client.post(f"{WEEK}/added/{a.id}/remove", follow_redirects=False)
    assert r.status_code == 303
    assert store.edits(MONDAY).added == [] and store.schedule(MONDAY).added_minutes == 0
    assert client.get(f"/session/{MONDAY.isoformat()}/added-{a.id}").status_code == 404


def test_a_re_plan_goes_around_an_added_session_and_keeps_every_hard_rule(client):
    store = store_of(client)
    day, at = a_time(client)
    client.post(
        f"{WEEK}/added", data={"add": at_words(day, at), "sport": "run", "minutes": "45", "workout": "Easy run"}
    )
    week = next(w for w in season(store.settings()) if w.start == MONDAY)
    schedule = after_week_edit(store, week, TODAY, NOW)
    (mine,) = [f for f in schedule.fixed if f.added]
    assert (mine.day, mine.start, mine.minutes) == (day, time(at // 60, at % 60), 45)
    end = at + 45
    for p in schedule.placements:
        if p.day == day and p.minutes:
            start = p.start.hour * 60 + p.start.minute
            assert start >= end or start + p.minutes <= at, p.session.name
    over = {p.session.id for p in schedule.placements if p.day < 1}
    assert_hard_rules(store.settings(), schedule, locked=over)


def test_an_activity_done_at_its_time_counts_for_the_added_session(client):
    store = store_of(client)
    day, at = a_time(client)
    form = {"add": at_words(day, at), "sport": "run", "minutes": "30", "workout": "Easy run"}
    client.post(f"{WEEK}/added", data=form)
    (a,) = store.edits(MONDAY).added
    zone = store.settings().zone()
    start = datetime.combine(MONDAY + timedelta(days=day), a.start, tzinfo=zone).astimezone(UTC)
    run = Activity("garmin", "synthetic 1", "run", "x", "Run", start, 30 * 60, utc_offset_min=0)
    actuals = match_week(store.schedule(MONDAY), [run], zone, MONDAY + timedelta(days=7))
    assert actuals.sessions[f"added-{a.id}"].done


def test_a_day_that_is_over_opens_no_dialog(client):
    assert 'id="sheet"' not in client.get(WEEK, params={"add": "0"}).text


def test_edit_times_offers_no_session_to_add_and_leaves_an_added_one_alone(client):
    from week_times import save, windows

    day, at = a_time(client)
    form = {"add": at_words(day, at), "sport": "run", "minutes": "45", "workout": "Easy run"}
    assert client.post(f"{WEEK}/added", data=form, follow_redirects=False).status_code == 303
    for kind in ("windows", "blocked", "activity", "hours"):
        page = client.get(f"{WEEK}?times={kind}&day={day}").text
        assert "data-free=" not in page and 'id="sheet"' not in page
        # The added session is drawn in its sport, and is not an other activity to drag or edit.
        tags = re.findall(r'<div class="ev s-run [^>]*>', page[page.index('id="times-form"') :])
        tags = [t for t in tags if "data-session" not in t]
        assert tags and not any("data-own" in t for t in tags)
    # With Add a session's own address too, Edit times is what opens.
    assert 'id="sheet"' not in client.get(f"{WEEK}?times=windows&day={day}&add={at_words(day, at)}").text
    # Windows that leave the added session outside them are saved: it stays where the athlete put it.
    r = save(client, MONDAY, windows(day, [("Late", "20:00", "21:30")]))
    assert r.status_code == 200 and "Not saved" not in r.text
    (added,) = store_of(client).edits(MONDAY).added
    assert (added.weekday, added.start) == (day, time(at // 60, at % 60))
    assert client.get(WEEK).status_code == 200 and client.get(f"{WEEK}?times=windows&day={day}").status_code == 200
