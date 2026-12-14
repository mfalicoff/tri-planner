"""The Week page on a phone (docs/design/screens/week-phone.html), in every engine: the agenda opening on today, the
day strip, a finished day folded, a session's actions and Move… in sheets (focus kept inside, Escape, focus back on
the "…"), Move… as pages without JavaScript, and the draft bar."""

import re

import pytest
from conftest import MONDAY, PASSWORD, TODAY, open_page
from pages import pressable, too_wide
from test_flows import go

pytestmark = pytest.mark.devices("phone")

ACTIVE = "document.activeElement"
TODAY_ID = TODAY.strftime("%a").lower()  # the default plan's Wednesday: "wed"


def in_sheet(page) -> bool:
    return page.evaluate(f"!!({ACTIVE} && {ACTIVE}.closest('#sheet .sheet'))")


def strip_bottom(page) -> float:
    box = page.locator("nav.strip").bounding_box()
    return box["y"] + box["height"]


def test_the_week_opens_on_today_under_the_day_strip(target, page, shared, capture):
    page.goto(f"{shared.base}/week/{MONDAY}")
    # Today's day settles right under the strip (the page scrolls there once its fonts are in).
    page.wait_for_function(
        f"""() => {{
          const s = document.querySelector("nav.strip").getBoundingClientRect().bottom;
          const t = document.getElementById("{TODAY_ID}").getBoundingClientRect().top;
          return window.scrollY > 0 && t >= s - 1 && t <= s + 40;
        }}"""
    )
    assert page.locator("nav.strip a.today").get_attribute("aria-current") == "true"
    capture(page, "agenda")
    # The days that are over fold to one line, which opens them.
    fold = page.locator("#mon details.fold")
    assert not fold.evaluate("d => d.open")
    fold.locator("summary").click()
    assert fold.evaluate("d => d.open")
    assert too_wide(page, page.viewport_size["width"]) is None


def test_a_day_in_the_strip_scrolls_to_it_and_is_filled(target, page, shared):
    page.goto(f"{shared.base}/week/{MONDAY}")
    sunday = page.locator('nav.strip a[href="#sun"]')
    sunday.click()
    page.wait_for_function("location.hash === '#sun'")
    page.wait_for_timeout(200)
    head = page.locator("#sun .day-head")
    assert pressable(page, head) is None, "Sunday's heading is on screen, not under the strip"
    assert head.bounding_box()["y"] >= strip_bottom(page) - 1
    assert sunday.get_attribute("aria-current") == "true"
    assert pressable(page, page.locator('nav.strip a[href="#mon"]')) is None, "the strip stays on screen"


def test_sheets_keep_focus_close_with_escape_and_give_it_back(target, page, shared, capture):
    page.goto(f"{shared.base}/week/{MONDAY}")
    more = page.locator(".days a.card-more").filter(visible=True).first
    key = more.get_attribute("data-key")
    more.focus()
    page.keyboard.press("Enter")
    page.locator("#sheet .acts-list").wait_for()
    assert in_sheet(page), "focus moves into the sheet"
    assert page.locator("#sheet .sheet").get_attribute("role") == "dialog"
    n = page.locator("#sheet .sheet a[href], #sheet .sheet button").count()
    for _ in range(n + 2):
        page.keyboard.press("Tab")
        assert in_sheet(page), "Tab stays in the sheet"
    for _ in range(n + 2):
        page.keyboard.press("Shift+Tab")
        assert in_sheet(page), "Shift+Tab stays in the sheet"
    capture(page, "actions")
    page.keyboard.press("Escape")
    page.locator("#sheet").wait_for(state="detached")
    assert page.evaluate(f"{ACTIVE}.dataset.key") == key, "focus is back on the … that opened it"

    # Move… goes on in the same sheet; Escape there gives focus back to the same "…".
    more.focus()
    page.keyboard.press("Enter")
    page.locator("#sheet a", has_text="Move to another day or time…").click()
    page.locator("#sheet .days-list").wait_for()
    assert in_sheet(page)
    rows = page.locator("#sheet .days-list li")
    assert rows.count() >= 1
    assert page.locator("#sheet .sh-note").inner_text().startswith(("Monday and Tuesday are over", "Monday is over"))
    capture(page, "move day")
    page.keyboard.press("Escape")
    page.locator("#sheet").wait_for(state="detached")
    assert page.evaluate(f"{ACTIVE}.dataset.key") == key
    # A tap outside the sheet closes it too.
    more.click()
    page.locator("#sheet .acts-list").wait_for()
    page.mouse.click(page.viewport_size["width"] / 2, 80)
    page.locator("#sheet").wait_for(state="detached")


def test_move_works_as_pages_without_javascript(target, fresh, capture):
    context = target.browser.new_context(timezone_id="UTC", locale="en-US", java_script_enabled=False, **target.options)
    try:
        page = context.new_page()
        page.goto(f"{fresh.base}/sign-in")
        page.fill("input[name=password]", PASSWORD)
        page.locator("button").first.click()
        page.wait_for_url(re.compile(r".*/today$"))
        page.goto(f"{fresh.base}/week/{MONDAY}")
        more = page.locator(".days a.card-more").filter(visible=True).first
        go(page, more)
        assert "?act=" in page.url
        go(page, page.locator("#sheet a", has_text="Move to another day or time…"))
        assert "?move=" in page.url
        capture(page, "move day, a page")
        go(page, page.locator("#sheet a.dl:not(.here)").first)
        assert "&day=" in page.url
        assert pressable(page, page.locator("#sheet button", has_text="Move into draft")) is None
        go(page, page.locator("#sheet button", has_text="Move into draft"))
        assert page.locator(".draft-bar").is_visible()
        go(page, page.locator(".draft-bar a", has_text="Review"))
        assert "review=1" in page.url
        assert page.locator("#sheet .chg").count() >= 1
        capture(page, "review, a page")
    finally:
        context.close()


def test_the_draft_bar_sits_over_the_tabs(target, fresh, capture):
    page = open_page(target, fresh.base)
    try:
        page.goto(f"{fresh.base}/week/{MONDAY}")
        page.locator(".days a.card-more").filter(visible=True).first.click()
        page.locator("#sheet a", has_text="Move to another day or time…").click()
        page.locator("#sheet a.dl:not(.here)").first.click()
        go(page, page.locator("#sheet button", has_text="Move into draft"))
        bar = page.locator(".draft-bar")
        tabs = page.locator("nav.tabs").bounding_box()
        box = bar.bounding_box()
        assert abs(box["y"] + box["height"] - tabs["y"]) <= 2, "the bar sits right above the tabs"
        assert pressable(page, bar.locator("a", has_text="Review")) is None
        assert pressable(page, bar.locator("button", has_text="Apply")) is None
        # No This week / Draft switch: the draft's days come first, with the move marked.
        assert page.locator(".draft-switch").count() == 0
        # The move is marked where the draft put it: placed, or not kept (or dropped there) when a rule refused it.
        moved = ".draft-days .mark.placed, .draft-days .mark.not-kept, .draft-days .dropped-here"
        assert page.locator(moved).filter(visible=True).count() >= 1
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        page.wait_for_timeout(100)
        box = bar.bounding_box()
        assert abs(box["y"] + box["height"] - tabs["y"]) <= 2, "and stays there at the end of the page"
        capture(page, "draft")
        assert not page.js_errors, page.js_errors
    finally:
        page.context.close()


def whole(page, capture, name: str) -> None:
    """A capture of the whole page as it reads from the top: the screen as tall as the page, so the sticky header,
    day strip and draft bar sit where they rest instead of where the screen ends."""
    size = dict(page.viewport_size)
    page.evaluate("window.scrollTo(0, 0)")
    height = page.evaluate("Math.ceil(document.documentElement.scrollHeight)")
    page.set_viewport_size({"width": size["width"], "height": max(height, size["height"])})
    capture(page, name)
    page.set_viewport_size(size)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_phone_state_fits_in_light_and_dark(target, fresh, capture, scheme):
    """The agenda, a session's actions, Move…'s two steps, the draft and its Review, each fitting the screen in light
    and dark (whole-page captures of each, when captures are asked for)."""
    page = open_page(target, fresh.base)
    try:
        page.emulate_media(color_scheme=scheme)
        width = page.viewport_size["width"]
        base = f"{fresh.base}/week/{MONDAY}"
        page.goto(base)
        key = page.locator(".days a.card-more").filter(visible=True).first.get_attribute("data-key")
        day = None
        steps = [("agenda", base), ("actions", f"{base}?act={key}"), ("move day", f"{base}?move={key}")]
        problems = {}
        for name, url in steps:
            page.goto(url)
            if name == "move day":
                day = page.locator("#sheet a.dl:not(.here)").first.get_attribute("href")
            if problem := too_wide(page, width):
                problems[name] = problem
            whole(page, capture, f"{name} {scheme}")
        page.goto(fresh.base + day)
        whole(page, capture, f"move time {scheme}")
        go(page, page.locator("#sheet button", has_text="Move into draft"))
        page.locator(".draft-bar").wait_for()
        whole(page, capture, f"draft {scheme}")
        page.goto(f"{base}?review=1")
        if problem := too_wide(page, width):
            problems["review"] = problem
        whole(page, capture, f"draft review {scheme}")
        assert not problems, problems
        assert not page.js_errors, page.js_errors
    finally:
        page.context.close()
