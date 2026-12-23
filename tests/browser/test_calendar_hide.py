"""The athlete's own calendars in every engine: Hide from an event's "…" (a menu on a desktop, a sheet on a phone),
the hidden events with Show again, and the connection's page. A made-up calendar; nothing is fetched."""

from datetime import datetime, timedelta

import pytest
from conftest import MONDAY, NOW, PHONE_WIDTH, TODAY
from icsfile import event, ics
from pages import too_wide

from tri_planner.core.secret_box import SecretBox
from tri_planner.planning.calendars import CalendarSource
from tri_planner.replanning import calendar_sync


@pytest.fixture
def calendar(fresh):
    friday = datetime.fromisoformat(MONDAY) + timedelta(days=4)
    file = ics(event("dinner", friday.replace(hour=17), friday.replace(hour=19), "Dinner", "RRULE:FREQ=WEEKLY;COUNT=3"))
    source = CalendarSource(name="A calendar with quite a long name of its own")
    box = SecretBox("a-made-up-server-secret-for-tests-only-0123456789")
    calendar_sync.add(fresh.store, box, source, "https://calendar.example/k3Vd", TODAY, NOW, lambda link: file)
    calendar_sync.replan(fresh.store, TODAY, NOW)
    return fresh


def test_hiding_an_event_and_showing_it_again(target, own_page, calendar, capture):
    page = own_page
    page.goto(f"{calendar.base}/week/{MONDAY}")
    if target.phone:
        page.locator(".days .card-slot", has_text="Dinner").locator("a.card-more").click()
        page.locator("#sheet .acts-list").wait_for()
        capture(page, "sheet", whole=False)
        page.locator("#sheet").get_by_role("button", name="Hide this event").click()
    else:
        busy = page.locator(".tg .busy", has_text="Dinner")
        busy.locator("summary").focus()  # the keyboard's way: the "…" shows once it has the focus
        page.keyboard.press("Enter")
        capture(page, "menu")
        busy.get_by_role("menuitem", name="Hide this event").click()
    line = page.locator(".hidden-events")
    line.wait_for()
    assert "1 hidden event" in line.inner_text()
    assert calendar.store.calendar_hides()
    line.locator("summary").click()
    capture(page, "hidden")
    assert too_wide(page, page.viewport_size["width"]) is None
    line.get_by_role("button", name="Show Dinner again").click()
    page.locator(".hidden-events").wait_for(state="detached")
    assert calendar.store.calendar_hides() == []


def test_the_connections_page_shows_the_fields_a_meaning_needs(target, own_page, calendar, capture):
    page = own_page
    page.goto(f"{calendar.base}/settings/connections/calendars")
    page.locator("details.act-edit > summary").click()
    own = page.locator(".act-fields .meaning-own").first
    assert not own.is_visible()
    page.locator("select[name=cal_what]").first.select_option("activity")
    assert own.is_visible()
    page.locator("select[name=rule_0_what]").select_option("activity")
    capture(page, "change")
    for width in (PHONE_WIDTH, 320) if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        assert too_wide(page, width) is None
