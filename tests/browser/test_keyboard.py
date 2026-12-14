"""The keyboard, in every engine on a desktop: the Week menus' arrow keys and Escape, the skip link, and where focus
goes after a Settings save."""

from datetime import date

import pytest
from conftest import MONDAY
from playwright.sync_api import expect
from test_flows import slow

pytestmark = pytest.mark.devices("desktop")

ACTIVE = "document.activeElement"
MONDAY_DATE = date.fromisoformat(MONDAY)


def active(page, js: str):
    return page.evaluate(f"(() => {{ const a = {ACTIVE}; return {js}; }})()")


@pytest.mark.parametrize("menu", ["Thursday", "session"])
def test_week_menus_work_with_the_arrow_keys_and_escape(target, page, shared, menu):
    page.goto(f"{shared.base}/week/{MONDAY}")
    if menu == "session":
        summary = page.locator(".card-more > summary").filter(visible=True).first
    else:
        summary = page.locator(f'summary[aria-label="Menu for {menu}"]').filter(visible=True).first
    details = summary.locator("xpath=..")
    items = details.locator('[role="menuitem"]')
    n = items.count()
    assert n >= 2
    names = [items.nth(i).text_content().strip() for i in range(n)]

    def focused() -> str:
        return active(page, "a.textContent.trim()")

    summary.focus()
    assert summary.get_attribute("aria-haspopup") == "menu"
    page.keyboard.press("ArrowDown")
    # aria-expanded follows the menu's toggle event, which comes a moment after it opens or closes.
    expect(summary).to_have_attribute("aria-expanded", "true")
    assert focused() == names[0]
    page.keyboard.press("ArrowDown")
    assert focused() == names[1]
    page.keyboard.press("End")
    assert focused() == names[-1]
    page.keyboard.press("ArrowDown")
    assert focused() == names[0], "ArrowDown on the last item goes round to the first"
    page.keyboard.press("ArrowUp")
    assert focused() == names[-1]
    page.keyboard.press("Home")
    assert focused() == names[0]
    page.keyboard.press("Escape")
    assert not details.evaluate("d => d.open")
    expect(summary).to_have_attribute("aria-expanded", "false")
    assert active(page, "a.tagName") == "SUMMARY" and summary.evaluate(f"s => s === {ACTIVE}")
    # ArrowUp opens it on its last item.
    page.keyboard.press("ArrowUp")
    assert focused() == names[-1]
    page.keyboard.press("Escape")


def test_move_picks_a_time_with_the_arrow_keys(target, own_page, fresh):
    """Move…'s times are radio buttons: the arrow keys go from one quarter hour to the next, and Move into draft puts
    the session there, all without a mouse."""
    page = own_page
    page.goto(f"{fresh.base}/week/{MONDAY}")
    key = page.locator("[data-move^='s:']").first.get_attribute("data-move")
    page.goto(f"{fresh.base}/week/{MONDAY}?move={key}#move")
    picked = page.locator("#move input[name=where]:checked")
    picked.focus()
    was = picked.get_attribute("value")
    page.keyboard.press("ArrowRight")
    now = active(page, "a.value")
    assert now != was and active(page, "a.checked")
    while active(page, "a.tagName") != "BUTTON":
        page.keyboard.press("Tab")
    assert "Move into draft" in active(page, "a.textContent")
    with slow(page), page.expect_navigation():
        page.keyboard.press("Enter")
    window, at = now.split("@")
    assert fresh.store.draft(MONDAY_DATE)[0].moves[0].start.strftime("%-H:%M") == at


@pytest.mark.parametrize("path", ["/today", f"/week/{MONDAY}", "/settings"])
def test_the_skip_link_is_the_first_stop_and_goes_to_the_content(target, page, shared, path):
    page.goto(shared.base + path)
    page.keyboard.press("Tab")
    assert active(page, "a.className") == "skip-link", "Tab first reaches Skip to content"
    link = page.locator(".skip-link")
    box, size = link.bounding_box(), page.viewport_size
    assert box and 0 <= box["y"] and box["y"] + box["height"] <= size["height"], "shown once focused"
    page.keyboard.press("Enter")
    page.wait_for_function("location.hash === '#main'")
    assert active(page, "a.id") == "main"
    # The next Tab goes on inside the content, past the header and the tabs.
    page.keyboard.press("Tab")
    assert active(page, "!!a.closest('main')"), "Tab after the skip link stays in the content"


def test_focus_after_a_settings_save_starts_at_its_section(target, own_page, fresh):
    page = own_page
    page.goto(f"{fresh.base}/settings/thresholds")
    page.fill("#ftp", "236")
    page.locator('button[aria-label="Save Thresholds and zones"]').focus()
    with slow(page):
        page.keyboard.press("Enter")
        page.wait_for_url("**/settings/thresholds?saved=true*")
    note = page.locator("#thresholds .saved-note")
    box, size = note.bounding_box(), page.viewport_size
    assert box and 0 <= box["y"] and box["y"] + box["height"] <= size["height"], "the Saved note is on screen"
    page.keyboard.press("Tab")
    assert active(page, "a.closest('section.set') && a.closest('section.set').id") == "thresholds", (
        "the next Tab after a save is in the section that was saved"
    )
