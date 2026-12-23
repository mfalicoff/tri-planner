"""The Nutrition page with data, in every engine on a desktop and a phone: its days and weeks are plain links that work
with the keyboard, without JavaScript and with the browser's back, and the page fits narrow phones. Synthetic only."""

from datetime import timedelta

import pytest
from conftest import MONDAY, TODAY
from pages import too_wide

from tri_planner.sources import health_import
from tri_planner.sources.health_import import NutritionDay

YESTERDAY = TODAY - timedelta(days=1)


@pytest.fixture
def eating(fresh):
    """Four weeks of food up to this morning, a day of them empty, at 74 kg."""
    store = fresh.store
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74.0}))
    days = [
        NutritionDay(
            health_import.SOURCE,
            TODAY - timedelta(days=ago),
            calories_kcal=400 if not ago else 1700 if ago in (1, 3, 5) else 2500,
            carbohydrate_g=60 if not ago else 230 + 20 * (ago % 6),
            protein_g=25 if not ago else 130,
            fat_g=12 if not ago else 85,
            weight_kg=74.0,
        )
        for ago in range(29)
        if ago != 9
    ]
    health_import.save_days(store, days, {d.day: set(health_import.FIELDS) for d in days})
    return fresh


def heading(page) -> str:
    return page.locator("#day-h").inner_text()


def test_days_are_links_and_back_returns(target, own_page, eating, capture):
    page = own_page
    page.goto(f"{eating.base}/nutrition")
    assert heading(page) == "Today"
    assert "to go" in page.locator(".day").inner_text() and "Under" not in page.locator(".day").inner_text()
    capture(page, "today")
    # A row of the week, with the keyboard; it is named with the day, the training and each figure.
    row = page.locator(f'a.day-row[href$="day={YESTERDAY}"]')
    for word in ("Tue", "Calories:", "Carbohydrate:", "Protein:", "Under"):
        assert word in row.text_content()
    row.focus()
    page.keyboard.press("Enter")
    page.wait_for_url(f"**/nutrition?day={YESTERDAY}")
    assert heading(page) == "Tuesday"
    assert page.locator('a.day-row[aria-current="date"]').count() == 1
    capture(page, "yesterday")
    # The warning's days, the week before, and a day in a chart.
    page.locator(".banner-warn a").first.click()
    page.wait_for_url(f"**/nutrition?day={TODAY - timedelta(days=5)}")
    page.go_back()
    page.wait_for_url(f"**/nutrition?day={YESTERDAY}")
    assert heading(page) == "Tuesday"
    page.get_by_role("link", name="Week before").click()
    page.wait_for_url(f"**/nutrition?day={YESTERDAY - timedelta(days=7)}#week")
    assert page.locator("#week-h").is_visible() and page.locator("#week-h").inner_text().startswith("Week of")
    hit = page.locator(f'svg.chart:visible a[href$="day={TODAY - timedelta(days=9)}"]').last
    hit.focus()
    page.keyboard.press("Enter")
    page.wait_for_url(f"**/nutrition?day={TODAY - timedelta(days=9)}")
    page.locator(".day .pager").get_by_role("link", name="Today").click()
    page.wait_for_url("**/nutrition")
    assert heading(page) == "Today"


def test_it_works_without_javascript(target, own_page, eating):
    context = target.browser.new_context(
        **target.options, java_script_enabled=False, storage_state=own_page.context.storage_state()
    )
    try:
        page = context.new_page()
        page.goto(f"{eating.base}/nutrition")
        page.get_by_role("link", name="Day before").click()
        page.wait_for_url(f"**/nutrition?day={YESTERDAY}")
        assert heading(page) == "Tuesday"
        page.get_by_role("link", name="Day after").click()
        page.wait_for_url("**/nutrition")
        assert heading(page) == "Today"
    finally:
        context.close()


@pytest.mark.devices("phone")
def test_every_day_fits_a_narrow_phone(target, own_page, eating):
    page, wide = own_page, {}
    for width in (390, 360, 320):
        page.set_viewport_size({"width": width, "height": 844})
        for path in ("", f"?day={YESTERDAY}", f"?day={TODAY - timedelta(days=9)}", f"?day={MONDAY}"):
            page.goto(f"{eating.base}/nutrition{path}")
            if problem := too_wide(page, width):
                wide[f"{path} at {width} px"] = problem
            # Each figure stays in its column.
            for cell in page.locator(".day-row .cell").all():
                if cell.evaluate("e => e.scrollWidth > e.clientWidth + 1"):
                    wide[f"{path} at {width} px, a figure"] = cell.inner_text()
    assert not wide, wide
