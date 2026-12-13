"""No page is wider than a phone: at 390 px, on a small phone at 360 px and at 320 px (200% zoom), nothing scrolls
sideways.

Every page the app serves as a screen (``docs/design/parity.json``'s ``pages``) is opened in Chromium at 390 px with
the default settings (a pool open twice on weekdays, two other activities), and in the states that widened pages
before: a facility being edited, the setup's Add an activity form open, a rejected step 4. The page's own width
(``scrollWidth``) is measured, not ``window.innerWidth``, which a phone browser widens to the content. Skipped
without Chromium; the Design parity check measures every designed state in CI too.
"""

import json
import os
import re
import socket
import threading
from datetime import date
from pathlib import Path

import pytest
from signin import PASSWORD

from tri_planner.app import create_app

PHONE = 390
# The widths measured: the designs' phone, a small Android phone, and a phone (or laptop) at 200% zoom.
PHONES = (PHONE, 360, 320)
TODAY = date(2026, 11, 25)  # a Wednesday
MONDAY = "2026-11-23"
PAGE_WIDTH = "Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0)"
PARITY = Path(__file__).parents[1] / "docs" / "design" / "parity.json"
# Each page the app serves as a screen, and where to open it. A page parity.json maps to a screen must be here.
PAGES = {
    "/today": ["/today"],
    "/week/{monday}": [f"/week/{MONDAY}", f"/week/{MONDAY}?edit=3", f"/week/{MONDAY}?edit=2&away=1"],
    "/session/{monday}/{session_id}": [],  # the first session on the week page
    "/season": ["/season"],
    "/nutrition": ["/nutrition"],
    "/health": ["/health"],
    "/health/readiness": ["/health/readiness"],
    "/health/{key}": ["/health/hrv", "/health/resting-hr?range=3m"],
    "/settings": ["/settings", "/settings?edit=pool"],
    # Off with the default settings, it leads back to Settings; Design parity measures it with the link on.
    "/settings/calendar/regenerate": ["/settings/calendar/regenerate"],
    "/settings/data/delete": ["/settings/data/delete"],
    "/settings/data/reset": ["/settings/data/reset"],
    "/setup/{step}": [f"/setup/{n}" for n in range(1, 8)],
    "/setup/summary": ["/setup/summary"],
    "/sign-in": ["/sign-in"],
}


def test_every_screen_page_is_measured():
    pages = json.loads(PARITY.read_text(encoding="utf-8"))["pages"]
    screens = {path for path, screen in pages.items() if not screen.startswith("not a screen")}
    assert screens == set(PAGES), "measure each page the app serves as a screen at phone width"


def _chromium(playwright):
    try:
        return playwright.chromium.launch(executable_path=os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None)
    except Exception as e:  # noqa: BLE001 - no browser on this machine
        pytest.skip(f"no Chromium: {str(e).splitlines()[0]}")


@pytest.fixture(scope="module")
def phone(tmp_path_factory):
    """A signed-in page at 390 px on a running instance with the default settings, and the instance's address."""
    import uvicorn
    from playwright.sync_api import sync_playwright

    app = create_app(
        tmp_path_factory.mktemp("phone") / "t.db", today=lambda: TODAY, run_jobs=False, geocode=lambda name: None
    )
    app.state.auth.failure_delay = 0
    app.state.auth.set_password(PASSWORD)
    app.state.store.mark_set_up()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        with sync_playwright() as p:
            browser = _chromium(p)
            page = browser.new_page(viewport={"width": PHONE, "height": 844})
            page.goto(f"{base}/sign-in")
            page.fill("input[name=password]", PASSWORD)
            page.press("input[name=password]", "Enter")
            page.wait_for_url(re.compile(r".*/(today|setup.*)$"))
            yield page, base
            browser.close()
    finally:
        server.should_exit = True
        thread.join()


def _too_wide(page, width: int = PHONE) -> str | None:
    """None when the page fits the screen, else its width and the elements that stick out."""
    wide = page.evaluate(PAGE_WIDTH)
    if wide <= width:
        return None
    out = page.evaluate(
        f"""[...document.querySelectorAll("body *")].filter(e => {{
              const r = e.getBoundingClientRect();
              return r.right > {width} + 1 && r.width > 0
                && ![...e.children].some(c => c.getBoundingClientRect().right > {width} + 1);
            }}).slice(0, 5).map(e => e.tagName.toLowerCase() + (e.className ? "." + e.className : ""))"""
    )
    return f"{wide} px wide ({', '.join(out)})"


def test_no_page_is_wider_than_a_phone(phone):
    page, base = phone
    wide = {}
    paths = [path for paths in PAGES.values() for path in paths]
    page.goto(f"{base}/week/{MONDAY}")
    session = page.locator('a[href^="/session/"]').first.get_attribute("href")
    for width in PHONES:
        page.set_viewport_size({"width": width, "height": 844})
        for path in [*paths, session]:
            page.goto(base + path)
            if path.startswith("/settings"):
                # The Advanced split table and every activity's editor open, as an athlete opens them.
                page.evaluate("document.querySelectorAll('#split-advanced, .act-edit').forEach(d => d.open = true)")
            if problem := _too_wide(page, width):
                wide[f"{path} at {width} px"] = problem
    page.set_viewport_size({"width": PHONE, "height": 844})
    assert not wide, wide


@pytest.mark.parametrize("width", PHONES)
def test_setup_forms_fit_a_phone_when_open_or_rejected(phone, width):
    page, base = phone
    page.set_viewport_size({"width": width, "height": 844})
    wide = {}
    # Step 6 with every activity and the Add an activity form open.
    page.goto(f"{base}/setup/6")
    page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    if problem := _too_wide(page, width):
        wide["step 6, open"] = problem
    # Step 4 rejected: an emptied time.
    page.goto(f"{base}/setup/4")
    page.fill('input[name="rt_wd_1_start"]', "")
    page.locator('footer button[value="next"]').click()
    page.wait_for_load_state("networkidle")
    assert "not a time of day" in page.content()
    if problem := _too_wide(page, width):
        wide["step 4, rejected"] = problem
    page.set_viewport_size({"width": PHONE, "height": 844})
    assert not wide, wide


@pytest.mark.parametrize("width", PHONES)
def test_running_limited_and_home_hours_fit_a_phone(phone, width):
    """Running limited (its fields shown once Limited is picked) and the home training hours, in Settings and setup
    steps 3 and 5."""
    page, base = phone
    page.set_viewport_size({"width": width, "height": 844})
    wide = {}
    for path in ("/settings", "/setup/3", "/setup/5"):
        page.goto(base + path)
        if page.locator('input[name=run_limited][value="1"]').count():
            page.check('input[name=run_limited][value="1"]', force=True)
            assert page.locator("input[name=run_longest]").is_visible()
        for name in ("home_weekdays", "home_weekends"):
            if page.locator(f"input[name={name}]").count():
                page.fill(f"input[name={name}]", "Mon, Wed, Fri 7:00–21:00")
        if problem := _too_wide(page, width):
            wide[path] = problem
    page.set_viewport_size({"width": PHONE, "height": 844})
    assert not wide, wide
