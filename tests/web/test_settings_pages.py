"""Settings as an index and pages (docs/design/screens/navigation.html): the index's current values and badges, a
page per section saving only its own section, Connections, the old one-page links, and the header's Tab order."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from test_settings_rejected import Page, page_form

from tri_planner.core.settings import ActivityIntensity, ActivityTime, Location, OtherActivity, Settings
from tri_planner.storage.store import JobRun
from tri_planner.storage.sync_status import JobRow
from tri_planner.web import settings_view
from tri_planner.web.app import create_app

TODAY = date(2026, 12, 8)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "app.db", today=lambda: TODAY)
    with TestClient(app) as c:
        yield sign_in(c)


def _post(client, path: str, **values):
    """A page's form as its Save posts it, with each named field set."""
    form: dict[str, list[str]] = {}
    for k, v in page_form(client, path):
        form.setdefault(k, []).append(v)
    for k, v in values.items():
        form[k] = [v]
    return client.post("/settings", data=form, follow_redirects=False)


# The index


def test_the_index_shows_four_groups_each_row_with_its_current_value(client):
    page = client.get("/settings").text
    groups = re.findall(r'<h2 class="group-head" id="g-\w+">([^<]+)</h2>', page)
    assert groups == ["Your plan", "Your week", "Connections", "You and the app"]
    for p in settings_view.PAGES.values():
        assert f'href="{p.path}"' in page
    s = client.app.state.store.settings()
    assert settings_view.race_value(s) in page
    assert f"{s.min_hours:g}–{s.max_hours:g} h a week" in page
    # Sign out is last, and a form: signing out is a POST.
    assert page.rindex('action="/sign-out"') > page.rindex('href="/settings/app"')


def test_index_values_read_as_the_design_writes_them():
    s = Settings(
        race_name="Lakeshore 70.3",
        race_date=date(2027, 6, 13),
        goal_seconds=5 * 3600 + 45 * 60,
        min_hours=10,
        max_hours=15,
        weaker_sports=["bike", "swim"],
        ftp_w=245,
        run_threshold_s_per_km=285,
        swim_css_s_per_100m=112,
        location=Location(name="Springfield", latitude=44.6, longitude=-79.4),
        timezone="America/Toronto",
        activities=[
            OtherActivity(
                name="Hockey game", intensity=ActivityIntensity.HARD, times=[ActivityTime(weekday=1, start="19:30")]
            ),
            OtherActivity(
                name="Hockey practice", intensity=ActivityIntensity.HARD, times=[ActivityTime(weekday=3, start="20:00")]
            ),
        ],
    )
    assert settings_view.race_value(s) == "Lakeshore 70.3 · June 13, 2027 · goal 5:45"
    assert settings_view.hours_value(s) == "10–15 h a week · weaker: swim, bike"
    assert settings_view.thresholds_value(s) == "FTP 245 W · run 4:45 /km · CSS 1:52 /100 m"
    assert settings_view.activities_value(s) == "Hockey game Tue · hockey practice Thu"
    assert settings_view.location_value(s) == "Springfield · km, °C, kg · America/Toronto"
    assert settings_view.rules_value(s).startswith("Rules as suggested")
    assert settings_view.thresholds_value(Settings()).startswith("Not set yet")


def _src(**kw) -> dict:
    """The sources context the Connections rows read, with nothing connected unless given."""
    from tri_planner.sending.calendar_feed import SettingsView as CalendarView
    from tri_planner.sending.send_workouts import SettingsView as WatchView
    from tri_planner.sources.health_import import ImportStatus
    from tri_planner.sources.macrofactor import UploadStatus

    base = {
        "garmin_key": None,
        "garmin_job": None,
        "job_rows": [],
        "health": ImportStatus(token=None, last_received=None, receiving=False),
        "health_last": None,
        "macrofactor": UploadStatus(None, False, None),
        "weather_job": None,
        "weather_place": None,
        "watch": WatchView("fit", None, None),
        "watch_job": None,
        "calendar": CalendarView(on=False, link=None, private_only=True, last_fetch=None),
    }
    return {**base, **kw}


def _job(name="garmin_sync", ok=True) -> JobRow:
    at = datetime(2026, 12, 8, 7, tzinfo=UTC)
    run = JobRun(name, at, at, ok, None if ok else "401 Unauthorized")
    return JobRow(name, "Garmin sync", False, run, "7:00", "7:00" if ok else None, None, "8:00", run.error)


def test_the_connections_row_badges_what_needs_attention():
    from tri_planner.sources.garmin import KeyStatus

    value, badge = settings_view.connections_value(_src())
    assert value == "Garmin not connected · FIT files only · calendar off" and badge is None
    key = KeyStatus("7c2a", TODAY + timedelta(days=200), 200)
    value, badge = settings_view.connections_value(_src(garmin_key=key, garmin_job=_job(), job_rows=[_job()]))
    assert value.endswith("synced 7:00") and badge.text == "Working"
    soon = KeyStatus("7c2a", TODAY + timedelta(days=14), 14)
    assert settings_view.connections_value(_src(garmin_key=soon))[1].text == "Expires in 14 days"
    failing = _job(ok=False)
    badge = settings_view.connections_value(_src(garmin_key=key, garmin_job=failing, job_rows=[failing]))[1]
    assert badge.text == "Failing" and badge.kind == "bad"


def test_new_test_results_badge_thresholds(client, monkeypatch):
    import tri_planner.web.settings_routes as settings_routes

    monkeypatch.setattr(settings_routes, "test_results_view", lambda *a: {"week": 8, "words": "FTP 250 W"})
    assert "New from tests" in client.get("/settings").text


# Pages


@pytest.mark.parametrize("slug", [p.slug for p in settings_view.PAGES.values() if p.section])
def test_each_section_has_its_own_page_with_a_back_link_and_one_save(client, slug):
    page = client.get(f"/settings/{slug}").text
    assert '<a class="back" href="/settings">' in page
    assert f'<a href="/settings/{slug}" aria-current="page">' in page  # the side menu marks it
    assert '<input type="hidden" name="page" value="' + slug + '">' in page
    if slug == "app":
        assert 'class="save-bar"' not in page and 'name="section" value="rules"' in page
    else:
        assert page.count('class="save-bar"') == 1
    if settings_view.PAGES[slug].week_note:
        assert "To change one week only" in page


def test_connections_has_every_service_and_the_sync_status(client):
    page = client.get("/settings/connections").text
    for service in settings_view.SERVICES.values():
        assert f'href="{service.path}"' in page
        assert client.get(service.path).status_code == 200
    assert "Sync status" in page and 'action="/settings/jobs/' in page
    assert client.get("/settings/connections/nowhere").status_code == 404
    assert client.get("/settings/nowhere").status_code == 404


def test_saving_a_page_changes_only_its_section(client):
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"goal_seconds": 6 * 3600}))
    before = store.settings()
    r = _post(client, "/settings/strength", strength_sessions="1", section="strength")
    assert r.headers["location"] == "/settings/strength?saved=true#saved"
    after = store.settings()
    assert after.strength_sessions == 1
    # Nothing on other pages moved: the activities, the goal, the start, the rules.
    assert after.activities == before.activities and after.goal_seconds == before.goal_seconds
    assert after.plan_start == before.plan_start and after.penalties == before.penalties
    page = client.get(r.headers["location"]).text
    bar = page[page.index('class="save-bar"') :]
    assert '<p class="saved-note" role="status" id="saved">' in bar


def test_a_race_page_save_keeps_the_start_and_the_hours_page_keeps_the_goal(client):
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"goal_seconds": 6 * 3600}))
    start = store.settings().plan_start
    _post(client, "/settings/race", race_name="Harbour 70.3", section="race")
    assert store.settings().race_name == "Harbour 70.3" and store.settings().plan_start == start
    _post(client, "/settings/hours", max_hours="13", section="training")
    assert store.settings().max_hours == 13 and store.settings().goal_seconds == 6 * 3600


def test_a_rejected_save_is_shown_again_on_its_page(client):
    before = client.app.state.store.settings()
    r = _post(client, "/settings/strength", strength_sessions="9", section="strength")
    assert r.status_code == 400 and client.app.state.store.settings() == before
    page = Page(r.text)
    assert '<h1 id="page-h">Strength</h1>' in r.text
    assert page.value("strength_sessions") == "9"
    assert 'id="form-error"' in r.text


def test_the_rules_page_saves_from_an_open_row(client):
    r = _post(client, "/settings/app", pen_indoor="9", section="rules")
    assert r.headers["location"] == "/settings/app?saved=true"
    assert client.app.state.store.settings().penalties.indoor == 9


# The old one-page Settings


def test_old_links_with_a_query_go_to_their_page(client):
    for old, new in (
        ("/settings?edit=pool", "/settings/facilities?edit=pool"),
        ("/settings?section=routine", "/settings/routine"),
        ("/settings?garmin_error=bad", "/settings/connections/garmin?garmin_error=bad"),
        ("/settings?calendar_off=true", "/settings/connections/calendar?calendar_off=true"),
        ("/settings?deleted=true", "/settings/app?deleted=true"),
    ):
        r = client.get(old, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, new), old
    activity = client.app.state.store.settings().activities[0].id
    assert (
        client.get(f"/settings?edit={activity}", follow_redirects=False)
        .headers["location"]
        .startswith("/settings/activities?edit=")
    )


def test_every_old_anchor_goes_to_a_page_the_app_serves(client):
    page = client.get("/settings").text
    assert "data-anchors=" in page and "/static/settings-nav.js" in page
    for anchor, target in settings_view.ANCHORS.items():
        path = target.split("#")[0]
        assert client.get(path).status_code == 200, anchor
        if "#" in target:
            assert f'id="{target.split("#")[1]}"' in client.get(path).text, anchor


def test_no_page_links_to_the_one_page_settings(client):
    for path in ("/today", "/week", "/season", "/nutrition", "/health", "/settings/app", "/settings/connections"):
        assert not re.search(r'href="/settings[#?]', client.get(path).text), path


# The header


def test_the_header_reaches_the_tabs_before_settings(client):
    page = client.get("/today").text
    order = [
        page.index('class="skip-link"'),
        page.index('class="brand"'),
        page.index('<nav class="tabs"'),
        page.index('class="icon-button settings-link"'),
        page.index('<main class="page"'),
    ]
    assert order == sorted(order)
    # Named on a phone too: the label is text, not only an icon with an aria-label.
    assert '<span class="label">Settings</span>' in page and 'aria-label="Settings"' not in page


def test_adjusting_a_day_comes_back_with_days_that_differ_open(client):
    r = _post(client, "/settings/routine", rt_new_day="1")
    assert r.status_code == 303 and r.headers["location"].endswith("#days-differ")
    page = client.get(r.headers["location"].split("#")[0]).text
    assert 'id="days-differ"' in page and "Tuesday" in page[page.index('id="days-differ"') :]
