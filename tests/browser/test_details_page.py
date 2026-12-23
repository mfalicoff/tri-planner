"""Planner details in every engine, on a desktop and a phone: with Show planner details on, the Week page's week menu
opens it; it fits the screen, a session opens to its alternatives, and the text and JSON exports answer."""

from datetime import date

import pytest
from conftest import MONDAY, NOW, TODAY, open_page
from pages import too_wide
from test_flows import go

from tri_planner.planning.plan import season
from tri_planner.replanning import service


@pytest.fixture
def explained(fresh):
    """The seeded instance with Show planner details on and its week planned again, so it has its details."""
    store = fresh.store
    settings = store.settings().model_copy(update={"show_planner_details": True})
    store.save_settings(settings)
    week = next(w for w in season(settings) if w.start == date.fromisoformat(MONDAY))
    service.solve_week(store, week, TODAY, now=NOW)
    assert store.planner_details(week.start) is not None
    return fresh


def test_the_week_menu_opens_the_planner_details(target, explained, capture):
    page = open_page(target, explained.base)
    try:
        page.goto(f"{explained.base}/week/{MONDAY}")
        page.locator(".week-more > summary").click()
        go(page, page.get_by_role("menuitem", name="Planner details"))
        assert page.locator("h1").inner_text() == "Planner details"
        width = page.viewport_size["width"]
        assert too_wide(page, width) is None, too_wide(page, width)
        capture(page, "closed")

        session = page.locator("details.ex-session.is-placed").first
        session.locator("summary").click()
        assert session.evaluate("d => d.open")
        rows = session.locator(".alts > li")
        assert rows.count() > 0
        assert rows.first.locator(".alt-cost").inner_text()
        assert too_wide(page, width) is None, too_wide(page, width)
        capture(page, "open")

        text = page.request.get(f"{explained.base}/week/{MONDAY}/details.txt")
        assert text.ok and text.text().startswith("# Planner details")
        data = page.request.get(f"{explained.base}/week/{MONDAY}/details.json").json()
        assert {e["id"] for e in data["sessions"]}
        assert page.locator("#details-text").text_content().startswith("# Planner details")
    finally:
        page.context.close()
    assert not page.js_errors, page.js_errors


def test_without_the_switch_the_week_menu_has_no_details(target, page, shared):
    page.goto(f"{shared.base}/week/{MONDAY}")
    assert page.locator(f'.week-more a[href="/week/{MONDAY}/details"]').count() == 0
    page.goto(f"{shared.base}/week/{MONDAY}/details")
    assert page.url.endswith(f"/week/{MONDAY}")
