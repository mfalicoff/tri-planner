"""Settings and setup: facilities open some days, no gym, home training hours and running limited after an injury
(docs/design/screens/settings.html facilities and running-limit, setup.html step-3-running and step-5-days).
Synthetic data only."""

from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from signin import sign_in
from starlette.datastructures import FormData
from test_settings_rejected import changed, page_form, save

from tri_planner.core.routine import facility_rows, home_hours_text
from tri_planner.core.settings import WEEKDAYS, Facility, FacilityHours, RunLimit, Settings, TimeRange
from tri_planner.web import settings_view, setup
from tri_planner.web.app import create_app
from tri_planner.web.settings_form import settings_from_form

TODAY = date(2027, 1, 6)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: TODAY)
    with TestClient(app) as c:
        yield sign_in(c)


def _form(client, path: str, **values) -> FormData:
    """The Settings form as Save posts it, with each named field set."""
    return FormData(changed(page_form(client, path), **values))


def _read(current: Settings, form: FormData, today: date) -> Settings:
    """What Save on the form's page saves: only that page's section is read."""
    return settings_from_form(current, form, today=today, sections={settings_view.PAGES[form["page"]].section})


def _r(a: str, b: str) -> TimeRange:
    h1, m1 = map(int, a.split(":"))
    h2, m2 = map(int, b.split(":"))
    return TimeRange(start=time(h1, m1), end=time(h2, m2))


# Facilities: day names, closed days, no gym


def test_a_pool_open_some_days_is_saved_by_day_and_shown_as_typed(client):
    s = client.app.state.store.settings()
    form = _form(
        client,
        "/settings/facilities?edit=pool",
        fac_pool_weekdays="Mon, Wed, Fri 6:00–7:30",
        fac_pool_weekends="Sat 8:00–10:00",
    )
    new = _read(s, form, today=TODAY)
    pool = new.facilities[Facility.POOL]
    assert pool.on(0) == [_r("6:00", "7:30")] and pool.on(1) == [] and pool.on(4) == [_r("6:00", "7:30")]
    assert pool.on(5) == [_r("8:00", "10:00")] and pool.on(6) == []
    row = next(r for r in facility_rows(new) if r["key"] == "pool")
    assert (row["weekdays"], row["weekends"]) == ("Mon, Wed, Fri 6:00–7:30", "Sat 8:00–10:00")
    assert row["named"] and not row["same"]


def test_a_day_in_the_wrong_group_is_refused_next_to_its_field(client):
    page, _ = save(
        client, changed(page_form(client, "/settings/facilities?edit=pool"), fac_pool_weekdays="Sat 6:00–7:30")
    )
    assert page.invalid() == ["fac_pool_weekdays"]
    assert page.error == "Pool: Saturday isn't one of the weekdays: write it with the other day group."


def test_the_edit_row_explains_day_names_and_no_gym_says_strength_is_body_weight(client):
    html = client.get("/settings/facilities?edit=pool").text
    assert "Name the days when a place isn't open every day: Mon, Wed, Fri 6:00–7:30." in html
    assert "No gym:" not in html
    store = client.app.state.store
    store.save_settings(
        store.settings().model_copy(
            update={"facilities": {**store.settings().facilities, Facility.GYM: FacilityHours()}}
        )
    )
    html = client.get("/settings/facilities").text
    assert "No gym: strength sessions are body weight at home, in your windows." in html


# Home training hours


def test_home_training_hours_are_saved_shown_and_emptied(client):
    s = client.app.state.store.settings()
    new = _read(s, _form(client, "/settings/facilities", home_weekdays="7:00–21:00", home_weekends="8-21"), today=TODAY)
    assert new.home_on(2) == [_r("7:00", "21:00")] and new.home_on(6) == [_r("8:00", "21:00")]
    assert home_hours_text(new) == ("7:00–21:00", "8:00–21:00")
    weekdays_only = _read(
        s, _form(client, "/settings/facilities", home_weekdays="7:00–21:00", home_weekends=""), today=TODAY
    )
    assert weekdays_only.home_on(5) is None, "an empty group: any time"
    assert home_hours_text(weekdays_only) == ("7:00–21:00", "")
    cleared = _read(new, _form(client, "/settings/facilities", home_weekdays="", home_weekends=""), today=TODAY)
    assert cleared.home_on(0) is None and home_hours_text(cleared) == ("", "")


def test_home_training_hours_by_day(client):
    s = client.app.state.store.settings()
    new = _read(
        s, _form(client, "/settings/facilities", home_weekdays="Mon–Thu 7:00–21:00", home_weekends=""), today=TODAY
    )
    assert new.home_on(0) == [_r("7:00", "21:00")] and new.home_on(4) == [], "Friday not named: no home training"
    assert home_hours_text(new)[0] == "Mon, Tue, Wed, Thu 7:00–21:00"


def test_bad_home_training_hours_are_refused_next_to_the_field(client):
    page, _ = save(client, changed(page_form(client, "/settings/facilities"), home_weekdays="after 7"))
    assert page.invalid() == ["home_weekdays"] and page.value("home_weekdays") == "after 7"
    assert page.error.startswith("Home training hours: ")
    assert page.field("home_weekdays")["section"] == "facilities"


def test_the_settings_page_shows_the_home_hours_field(client):
    html = client.get("/settings/facilities").text
    assert 'name="home_weekdays"' in html and 'name="home_weekends"' in html
    assert "Sessions on them start and end inside these hours. Empty: any time in your windows." in html


# Running limited after an injury


def test_limited_running_is_saved_from_today_and_normal_clears_it(client):
    s = client.app.state.store.settings()
    form = _form(client, "/settings/hours", run_limited="1", run_longest="20", run_run="4", run_walk="1")
    limited = _read(s, form, today=TODAY)
    assert limited.run_limit == RunLimit(longest_minutes=20, run_minutes=4, walk_minutes=1, since=TODAY)
    # The same longest run later keeps the day it was set; a new one starts again from the day it changes.
    later = date(2027, 1, 20)
    assert _read(limited, form, today=later).run_limit.since == TODAY
    longer = _form(client, "/settings/hours", run_limited="1", run_longest="25", run_run="4", run_walk="1")
    assert _read(limited, longer, today=later).run_limit.since == later
    assert _read(limited, _form(client, "/settings/hours", run_limited="0"), today=later).run_limit is None


def test_a_running_limit_out_of_range_is_refused_next_to_its_field(client):
    page, _ = save(client, changed(page_form(client, "/settings/hours"), run_limited="1", run_longest="200"))
    assert page.invalid() == ["run_longest"] and page.value("run_longest") == "200"
    assert page.error == "Longest run now: a whole number from 5 to 120 min."
    assert page.ticked("run_limited", "1"), "Limited stays picked"
    page, _ = save(client, changed(page_form(client, "/settings/hours"), run_limited="1", run_walk="lots"))
    assert page.invalid() == ["run_walk"]


def test_the_running_field_and_its_hints(client):
    store = client.app.state.store
    html = client.get("/settings/hours").text
    assert 'name="run_limited" value="0" checked' in html
    assert "Running's share follows the longest run" not in html
    store.save_settings(store.settings().model_copy(update={"run_limit": RunLimit(since=TODAY)}))
    html = client.get("/settings/hours").text
    assert 'name="run_limited" value="1" checked' in html
    assert "Repeated through each run: 4 × (4 min run, 1 min walk) in 20 minutes." in html
    assert "Grows about 10% a week from here: 29 min by week" in html
    assert "Running's share follows the longest run while running is limited." in html
    assert 'data-fixed="1"' in html


def test_the_split_bar_follows_the_longest_run_while_running_is_limited():
    s = Settings()
    limited = s.model_copy(update={"run_limit": RunLimit(since=TODAY)})
    normal, capped = setup.shown_split(s, TODAY), setup.shown_split(limited, TODAY)
    assert sum(capped) == 100
    assert capped[2] < normal[2] and capped[1] > normal[1], "running's share goes to the bike"


def test_the_run_walk_hint_without_walk_breaks():
    s = Settings(run_limit=RunLimit(walk_minutes=0, since=TODAY))
    assert setup.run_limit_hints(s, TODAY)["run_walk"] == "No walk breaks: easy running, 20 minutes at most."


# Setup steps 3 and 5


@pytest.fixture
def fresh(tmp_path):
    app = create_app(tmp_path / "setup.db", today=lambda: date(2026, 11, 26))
    with TestClient(app) as c:
        yield c


def step(client, n: int, data: dict):
    return client.post(f"/setup/{n}", data=data, follow_redirects=False)


def test_setup_step_3_saves_limited_running(fresh):
    page = fresh.get("/setup/3").text
    assert 'name="run_limited" value="0" checked' in page
    assert "Every run is easy run-walk. No run test and no hard runs until you switch back in Settings." in page
    data = {"weaker": "none", "strength_sessions": "2", "strength_split": "full_body", "run_limited": "1"}
    r = fresh.post(
        "/setup/3", follow_redirects=False, data={**data, "run_longest": "15", "run_run": "3", "run_walk": "2"}
    )
    assert r.status_code == 303
    draft = setup.load_draft(fresh.app.state.store)
    assert draft["run_limit"]["longest_minutes"] == 15 and draft["run_limit"]["walk_minutes"] == 2
    r = fresh.post(
        "/setup/3", follow_redirects=False, data={**data, "run_longest": "300", "run_run": "3", "run_walk": "2"}
    )
    assert r.status_code == 400 and "Longest run now: a whole number from 5 to 120 min." in r.text
    preview = fresh.get("/setup/preview", params={"weaker": "none", "run_limited": "1", "run_longest": "15"}).json()
    assert preview["split"] is not None and sum(preview["split"]) == 100


def test_setup_step_5_saves_days_home_hours_and_no_gym(fresh):
    r = step(
        fresh,
        5,
        {
            "fac_switches": "1",
            "fac_pool_on": "on",
            "fac_pool_weekdays": "Mon, Wed, Fri 6:00–7:30",
            "fac_pool_weekends": "Sat 8:00–10:00",
            "equipment": "1",
            "home_trainer": "on",
            "home_treadmill": "on",
            "home_weekdays": "7:00–21:00",
            "home_weekends": "8:00–21:00",
        },
    )
    assert r.status_code == 303
    s = setup.apply(fresh.app.state.store.settings(), setup.load_draft(fresh.app.state.store))
    assert not s.has_gym and s.facilities[Facility.POOL].on(1) == []
    assert s.home_on(0) == [_r("7:00", "21:00")]
    page = fresh.get("/setup/5").text
    assert 'value="Mon, Wed, Fri 6:00–7:30"' in page and 'value="Sat 8:00–10:00"' in page
    assert "Name the days when it isn't open every day. Days not named are closed." in page
    assert "No gym: strength sessions are body weight at home." in page
    assert 'value="7:00–21:00"' in page


def test_setup_usual_hours_with_day_names_cover_both_groups(fresh):
    r = step(
        fresh,
        5,
        {"fac_switches": "1", "fac_gym_on": "on", "fac_gym_all": "Mon, Wed, Sat 6:00–8:00", "equipment": "1"},
    )
    assert r.status_code == 303
    gym = setup.apply(fresh.app.state.store.settings(), setup.load_draft(fresh.app.state.store)).facilities[
        Facility.GYM
    ]
    assert [d for d in range(7) if gym.on(d)] == [0, 2, 5]
    assert gym.text(WEEKDAYS) == "Mon, Wed 6:00–8:00"


def test_the_setup_summary_says_running_is_limited_and_the_home_hours():
    s = Settings(
        run_limit=RunLimit(longest_minutes=25, since=TODAY),
        home_treadmill=True,
        home_hours=FacilityHours.from_text("7:00–21:00", ""),
    )
    lines = {title: text for _, title, text in setup.summary_lines(s, TODAY)}
    assert "running limited, longest run 25 min" in lines["Sports and strength"]
    assert lines["Facilities"].endswith("trainer and treadmill at home (7:00–21:00 weekdays)")
