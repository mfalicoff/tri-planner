"""Screenshot every page at several sizes and colour schemes, timing each load. Needs a signed-in storage state.

uv run python docs/qa/persona-2026-12-08-loop1/sweep.py STATE.json OUT_DIR
"""

import json
import os
import sys
import time

from playwright.sync_api import sync_playwright

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8471")
PAGES = {
    "today": "/today",
    "week": "/week",
    "session": os.environ.get("QA_SESSION", "/session/2026-12-21/bike-2"),
    "season": "/season",
    "nutrition": "/nutrition",
    "health": "/health",
    "settings": "/settings",
    "sign-in": "/sign-in",
}
# name: (width, height, scheme, full page)
SIZES = {
    "phone360-light": (360, 740, "light", True),
    "phone360-dark": (360, 740, "dark", True),
    "ipad-portrait-light": (744, 1133, "light", True),
    "ipad-portrait-dark": (744, 1133, "dark", True),
    "ipad-landscape": (1133, 744, "light", False),
    "desktop-dark": (1280, 900, "dark", True),
}

state, out = sys.argv[1], sys.argv[2]
timings = {}
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ["TRI_PLANNER_DESIGN_CHROME"], args=["--no-sandbox"])
    for size, (w, h, scheme, full) in SIZES.items():
        kw = {"viewport": {"width": w, "height": h}, "color_scheme": scheme}
        if w < 800:
            kw.update(is_mobile=True, has_touch=True, device_scale_factor=2)
        for name, path in PAGES.items():
            ctx = browser.new_context(**kw, **({} if name == "sign-in" else {"storage_state": state}))
            page = ctx.new_page()
            t = time.time()
            page.goto(BASE + path)
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                print(f"never network-idle: {name} at {size}")
            timings.setdefault(name, []).append(round(time.time() - t, 2))
            overflow = (
                page.evaluate("document.documentElement.scrollWidth") > w + 1
            )  # the device width: on an emulated phone innerWidth grows with the content
            if overflow:
                print(f"horizontal overflow: {name} at {size}")
            page.screenshot(path=os.path.join(out, f"{name}-{size}.png"), full_page=full)
            ctx.close()
    browser.close()
print(json.dumps({k: {"min": min(v), "max": max(v)} for k, v in timings.items()}, indent=1))
