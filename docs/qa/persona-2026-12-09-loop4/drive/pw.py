# ruff: noqa: E501  (the page scripts are JavaScript in strings)
"""Playwright helpers for the persona QA loop (loop run 4, persona G on 8497).

Import from snippets: from pw import *
"""

import os
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

CHROME = os.environ.get("CHROME")
PORTS = {"g": 8497}
SHOTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
    state = f"/tmp/qaL4/{who}/state.json"
    kw = {
        "viewport": {"width": w, "height": h},
        "color_scheme": scheme,
        "base_url": base,
        "timezone_id": os.environ.get("QA_BROWSER_TZ") or None,
    }
    kw = {k: v for k, v in kw.items() if v is not None}
    zoom = float(os.environ.get("QA_ZOOM", "1"))
    if phone:
        kw.update(is_mobile=True, has_touch=True, device_scale_factor=2)
    elif zoom != 1:
        kw.update(device_scale_factor=zoom)
    if os.path.exists(state):
        kw["storage_state"] = state
    ctx = browser().new_context(**kw)
    page = ctx.new_page()
    now = now or (datetime.fromisoformat(os.environ["QA_NOW"]) if os.environ.get("QA_NOW") else None)
    if now:
        page.clock.install(time=now)
    page.set_default_timeout(int(os.environ.get("QA_TIMEOUT", "15000")))
    if os.environ.get("QA_SLOW"):  # a slow phone connection: latency ms, then kB/s down and up
        lat, down, up = (int(x) for x in os.environ["QA_SLOW"].split(","))
        cdp = ctx.new_cdp_session(page)
        cdp.send("Network.enable")
        cdp.send(
            "Network.emulateNetworkConditions",
            {"offline": False, "latency": lat, "downloadThroughput": down * 1024, "uploadThroughput": up * 1024},
        )
        page._qa_cdp = cdp
    if sign_in:
        page.goto("/today")
        if "/sign-in" in page.url:
            page.fill("input[type=password]", "persona-g-synthetic-pass")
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


def nxt(page, name="Next"):
    page.get_by_role("button", name=name, exact=True).click()
    page.wait_for_load_state("networkidle")


def errors(page):
    return [e.inner_text() for e in page.locator(".error:visible, [role=alert]:visible, .field-error:visible").all()]


# Keyboard-only helpers (from loop run 2).
FOCUSED = """() => { const e = document.activeElement; if (!e || e === document.body) return null;
  const cs = getComputedStyle(e);
  const ring = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || cs.boxShadow !== 'none';
  const lab = e.getAttribute('aria-label') || e.labels?.[0]?.innerText || e.innerText || e.value || e.name || e.title || '';
  const r = e.getBoundingClientRect();
  return {tag: e.tagName.toLowerCase(), type: e.type || '', name: e.name || '', label: lab.trim().replace(/\\s+/g, ' ').slice(0, 70),
          ring, visible: r.width > 0 && r.height > 0, y: Math.round(r.top + scrollY)}; }"""


def focused(page):
    return page.evaluate(FOCUSED)


def tab_to(page, want, limit=400, back=False, log=None):
    """Press Tab (or Shift+Tab) until the focused control's label or name contains `want`. Returns the presses."""
    for i in range(1, limit + 1):
        page.keyboard.press("Shift+Tab" if back else "Tab")
        f = focused(page)
        if log is not None:
            log.append(f)
        if f and (want.lower() in f["label"].lower() or want == f["name"]):
            return i
    raise AssertionError(f"Tab never reached {want!r}")


def walk(page, n=200):
    """Tab through the page n times (stopping when focus wraps) and return each stop."""
    stops, seen, first, left = [], set(), None, False
    for _ in range(n):
        page.keyboard.press("Tab")
        f = focused(page)
        key = f and (f["tag"], f["label"], f["name"], f["y"])
        if first is None:
            first = key
        elif key != first:
            left = True
        elif left:
            break
        if key in seen:  # a date field's day and year parts are the same element
            continue
        seen.add(key)
        stops.append(f)
    return stops


def date_type(page, mm, dd, yyyy):
    """Type a date into the focused date field part by part, as a keyboard user does, then leave it."""
    for part in (mm, dd, yyyy):
        page.keyboard.type(part, delay=40)
    return page.evaluate("document.activeElement.value")


def typ(page, text):
    """Select what is in the focused field and type over it."""
    page.keyboard.press("Control+a")
    page.keyboard.type(text)


def press(page, loc, key="Enter", timeout=60000):
    """Focus a button and press Enter (a tap can miss on a page wider than the screen), waiting for the next page."""
    t = time.time()
    with page.expect_navigation(timeout=timeout):
        loc.focus()
        page.keyboard.press(key)
    page.wait_for_load_state("networkidle")
    return round(time.time() - t, 2)
