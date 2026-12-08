"""Playwright helpers for the persona QA third pass (persona B). Import from snippets: from pw import *"""

import os
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

CHROME = os.environ.get("CHROME")
PORTS = {"b": 8591}
SHOTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DUMP = """() => [...document.querySelectorAll('form input, form select, form textarea, form button')]
  .filter(e => e.type !== 'hidden')
  .map(e => [e.tagName, e.type || '', e.name || '', (e.value || '').slice(0, 30),
             (e.innerText || e.labels?.[0]?.innerText || '').trim().replace(/\\n/g, ' ').slice(0, 60),
             e.checked ? 'X' : '', e.offsetParent === null ? '(hidden)' : ''].join(' | '))
  .join('\\n')"""
_p = None
_b = None


def browser():
    global _p, _b
    if _b is None:
        _p = sync_playwright().start()
        _b = _p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
    return _b


def open_page(who, w=1280, h=900, scheme="light", now=None, phone=False, sign_in=True):
    base = f"http://127.0.0.1:{PORTS[who]}"
    state = "/tmp/qa355-b9/state.json"
    kw = {
        "viewport": {"width": w, "height": h},
        "color_scheme": scheme,
        "base_url": base,
        "timezone_id": os.environ.get("QA_BROWSER_TZ") or None,
    }
    kw = {k: v for k, v in kw.items() if v is not None}
    if phone:
        kw.update(is_mobile=True, has_touch=True, device_scale_factor=2)
    if os.path.exists(state):
        kw["storage_state"] = state
    ctx = browser().new_context(**kw)
    page = ctx.new_page()
    now = now or (datetime.fromisoformat(os.environ["QA_NOW"]) if os.environ.get("QA_NOW") else None)
    if now:
        page.clock.install(time=now)
    page.set_default_timeout(15000)
    if sign_in:
        page.goto("/today")
        if "/sign-in" in page.url:
            page.fill("input[type=password]", "persona-b-synthetic-pass")
            page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle")
            ctx.storage_state(path=state)
    return page


def shot(page, name, full=True):
    page.screenshot(path=os.path.join(SHOTS, name + ".png"), full_page=full)
    return name


def timed(fn):
    t = time.time()
    r = fn()
    return r, round(time.time() - t, 2)


def text(page, sel="main"):
    return page.locator(sel).first.inner_text()


def vis(page, sel):
    return page.locator(sel + ":visible").first


def daymenu(page, day, item):
    th = page.locator(f'th[data-day="{day}"]').first
    th.hover()
    vis(page, f'th[data-day="{day}"] summary.more').click()
    page.get_by_role("menuitem", name=item).first.click()
    page.wait_for_load_state("networkidle")


def drag(page, src, dst_sel, mid_shot=None, steps=25):
    """Real mouse drag from a locator to the drop cell matching dst_sel; screenshot while hovering."""
    src.scroll_into_view_if_needed()
    b = src.bounding_box()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + 10)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] / 2 + 5, b["y"] + 15, steps=3)
    page.wait_for_timeout(300)
    d = page.locator(dst_sel + ":visible").first
    d.scroll_into_view_if_needed()
    db = d.bounding_box()
    page.mouse.move(db["x"] + db["width"] / 2, db["y"] + db["height"] / 2, steps=steps)
    page.wait_for_timeout(300)
    db = d.bounding_box()
    page.mouse.move(db["x"] + db["width"] / 2, db["y"] + db["height"] / 2 + 2, steps=3)
    page.wait_for_timeout(300)
    if mid_shot:
        shot(page, mid_shot, full=False)
    tip = d.inner_text()
    page.mouse.up()
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    return tip
