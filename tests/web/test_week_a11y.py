"""The Week page by keyboard and screen reader, long names, and the heading's year (synthetic data)."""

import re
from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import ActivityTime, OtherActivity
from tri_planner.web.app import create_app

TODAY = date(2027, 1, 6)  # a Wednesday
LONG = "X" * 60  # the longest name the field keeps, with no space to break at


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "w.db", today=lambda: TODAY, run_jobs=False)
    store = app.state.store
    s = store.settings()
    long = OtherActivity(name=LONG, minutes=60, times=[ActivityTime(weekday=0, start=time(19))])
    store.save_settings(s.model_copy(update={"activities": [*s.activities, long]}))
    with TestClient(app) as c:
        yield sign_in(c)


def test_each_button_in_other_activities_names_its_activity(client):
    page = client.get("/week/2027-01-04").text
    assert f'aria-label="Remove {LONG}"' in page
    names = [a.name for a in client.app.state.store.settings().activities]
    for name in names:
        assert f'aria-label="Remove {name}"' in page.replace("&#39;", "'")


def test_long_names_wrap_inside_their_card_and_row(client):
    css = client.get("/static/app.css").text
    assert ".activity-row .name" in css and "overflow-wrap: anywhere" in css
    assert re.search(r"\.hg \.ev \.t \{[^}]*overflow-wrap: anywhere", client.get("/static/week.css").text)
    assert ".activity-row > :not(:first-child) { flex-shrink: 0; }" in css


def test_the_menus_skip_link_and_headings(client):
    page = client.get("/week/2027-01-04").text
    assert '<script src="/static/menus.js" defer></script>' in page
    assert page.index('<a class="skip-link" href="#main">Skip to content</a>') < page.index('class="topbar"')
    assert '<main class="page" id="main" tabindex="-1">' in page
    # No jump from the page's h1 to an h3: the panels' headings are level 2 to a screen reader.
    assert '<h3 id="other-h" aria-level="2">' in page and '<h3 id="changes-h" aria-level="2">' in page
    js = client.get("/static/menus.js").text
    assert all(key in js for key in ("ArrowDown", "ArrowUp", "Home", "End", "Escape", "aria-expanded"))


def test_a_week_across_new_year_names_each_years_end(client):
    def text(path: str) -> str:
        return re.sub(r"<[^>]+>", "", client.get(path).text)

    assert "December 28, 2026 – January 3, 2027 ·" in text("/week/2026-12-28")
    assert "January 4–10 ·" in text("/week/2027-01-04")
