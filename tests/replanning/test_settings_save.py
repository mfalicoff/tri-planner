"""A settings save re-plans only what it can change, the next weeks at once and the rest in the background."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_app import _settings_form
from test_settings_rejected import _multi, changed, page_form

from tri_planner.core.settings import DistanceUnit, Settings
from tri_planner.planning.plan import is_past, season
from tri_planner.replanning import service
from tri_planner.replanning.service import REPLAN_NOW_WEEKS, after_settings_change, ensure_solved, weeks_to_replan
from tri_planner.storage.store import Store
from tri_planner.web import settings_view
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 5)


@pytest.fixture
def solved(tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    store.save_settings(Settings())
    ensure_solved(store, TODAY)
    calls: list[date] = []
    real = service.solve_week
    monkeypatch.setattr(
        service, "solve_week", lambda s, week, *a, **k: calls.append(week.start) or real(s, week, *a, **k)
    )
    return store, calls


def open_weeks(settings: Settings) -> list[date]:
    return [w.start for w in season(settings) if not is_past(w, TODAY)]


def test_thresholds_units_and_the_body_fat_move_no_session(solved):
    store, calls = solved
    old = store.settings()
    new = old.model_copy(
        update={
            "ftp_w": 250,
            "run_threshold_s_per_km": 280,
            "swim_css_s_per_100m": 105,
            "distance_unit": DistanceUnit.MILES,
            "body_fat_percent": 15.0,
        }
    )
    store.save_settings(new)
    assert after_settings_change(store, TODAY, old=old) == 0
    assert calls == []


def test_a_new_race_name_re_solves_the_race_week_only(solved):
    store, calls = solved
    old = store.settings()
    store.save_settings(old.model_copy(update={"race_name": "Lakeside 70.3"}))
    assert after_settings_change(store, TODAY, old=old) == 1
    race = season(old)[-1]
    assert calls == [race.start]
    assert any(f.label == "Lakeside 70.3" for f in store.schedule(race.start).fixed)


def test_thresholds_that_move_the_split_toward_a_goal_re_solve(solved):
    store, _ = solved
    old = store.settings().model_copy(update={"goal_seconds": 5 * 3600, "run_threshold_s_per_km": 260})
    store.save_settings(old)
    # A much lower FTP puts the bike furthest behind the goal: the split leans toward it, and the weeks change.
    new = old.model_copy(update={"ftp_w": 120})
    assert weeks_to_replan(store, old, new, TODAY), "the split moved, so the weeks re-plan"


def test_a_change_that_moves_sessions_re_solves_the_next_weeks_now_and_the_rest_later(solved):
    store, calls = solved
    old = store.settings()
    store.save_settings(old.model_copy(update={"max_sessions_per_day": 2}))
    later = []
    n = after_settings_change(store, TODAY, old=old, later=lambda *a: later.append(a))
    weeks = open_weeks(old)
    assert n == len(weeks)
    assert calls == weeks[:REPLAN_NOW_WEEKS]
    (fn, *args) = later[0]
    fn(*args)
    assert calls == weeks


def test_a_later_save_takes_over_the_weeks_the_background_hadnt_reached(solved):
    store, calls = solved
    old = store.settings()
    store.save_settings(old.model_copy(update={"max_sessions_per_day": 2}))
    first = []
    after_settings_change(store, TODAY, old=old, later=lambda *a: first.append(a))
    # Before the background runs, a thresholds-only save: nothing of its own to re-plan, but it takes over the rest.
    between = store.settings()
    store.save_settings(between.model_copy(update={"ftp_w": 250}))
    second = []
    after_settings_change(store, TODAY, old=between, later=lambda *a: second.append(a))
    fn, *args = first[0]
    fn(*args)  # stops: a later save took over
    weeks = open_weeks(old)
    assert calls == weeks[: 2 * REPLAN_NOW_WEEKS]
    fn, *args = second[0]
    fn(*args)
    assert calls == weeks[: 2 * REPLAN_NOW_WEEKS] + weeks[2 * REPLAN_NOW_WEEKS :]


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "app.db", today=lambda: date(2026, 12, 8))
    with TestClient(app) as c:
        yield sign_in(c)


def test_the_page_says_whether_the_weeks_were_re_planned(client):
    form = changed(page_form(client, "/settings/thresholds"), ftp="240")
    r = client.post("/settings", data=_multi(form), follow_redirects=False)
    assert r.headers["location"] == "/settings/thresholds?saved=true&replanned=0#saved"
    assert "Nothing you changed moves a session" in client.get(r.headers["location"]).text
    assert client.app.state.store.settings().ftp_w == 240
    form = changed(page_form(client, "/settings/routine"), max_sessions_per_day="2")
    r = client.post("/settings", data=_multi(form), follow_redirects=False)
    assert r.headers["location"] == "/settings/routine?saved=true#saved"
    page = client.get(r.headers["location"]).text
    assert "The remaining weeks were re-solved." in page
    assert '<script src="/static/replan-busy.js" defer></script>' in page  # the save holds the page while it re-plans


def test_a_save_comes_back_to_its_page_with_saved_beside_its_save(client):
    # Each page's Save names it ("Save Strength") and brings the athlete back to that page, the Saved message
    # beside that Save, not at the top of the page.
    for page in settings_view.PAGES.values():
        if page.section is None or page.slug == "app":
            continue
        html = client.get(page.path).text
        assert f'name="section" value="{page.section}" aria-label="Save {page.title}"' in html
        assert html.count('name="section"') == 1
    form = changed(page_form(client, "/settings/strength"), strength_sessions="2")
    r = client.post("/settings", data=_multi(form), follow_redirects=False)
    assert r.headers["location"] == "/settings/strength?saved=true#saved"
    page = client.get(r.headers["location"]).text
    bar = page[page.index('class="save-bar"') : page.index("</form>")]
    assert '<p class="saved-note" role="status" id="saved">' in bar and "Saved." in bar
    assert page.count("Saved. The remaining weeks") + page.count("Saved. Nothing you changed") == 1
    # A form naming no page goes back to its section's page, and an unknown section is ignored.
    form = _settings_form(client)
    form.update(strength_sessions="3", section="strength")
    assert client.post("/settings", data=form, follow_redirects=False).headers["location"] == (
        "/settings/strength?saved=true#saved"
    )
    form.update(strength_sessions="2", section="nowhere")
    assert client.post("/settings", data=form, follow_redirects=False).headers["location"] == "/settings?saved=true"
