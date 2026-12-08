"""Screenshot every page at several sizes and colour schemes, timing each load. Needs a signed-in storage state.

uv run python docs/qa/persona-2026-12-09-a/sweep.py STATE.json OUT_DIR
"""

import json
import os
import sys
import time

from playwright.sync_api import sync_playwright

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8555")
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
    "phone-light": (390, 844, "light", True),
    "phone-dark": (390, 844, "dark", True),
    "desktop-light": (1280, 900, "light", True),
    "desktop-dark": (1280, 900, "dark", True),
    "1080p": (1920, 1080, "light", False),
    "1440p": (2560, 1440, "light", False),
    "half-ultrawide": (1720, 1440, "light", False),
    "ultrawide": (3440, 1440, "light", False),
    "4k": (3840, 2160, "light", False),
}

state, out = sys.argv[1], sys.argv[2]
timings = {}
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ["TRI_PLANNER_DESIGN_CHROME"], args=["--no-sandbox"])
    for size, (w, h, scheme, full) in SIZES.items():
        kw = {"viewport": {"width": w, "height": h}, "color_scheme": scheme}
        if w < 500:
            kw.update(is_mobile=True, has_touch=True, device_scale_factor=2)
        for name, path in PAGES.items():
            ctx = browser.new_context(**kw, **({} if name == "sign-in" else {"storage_state": state}))
            page = ctx.new_page()
            t = time.time()
            page.goto(BASE + path)
            page.wait_for_load_state("networkidle")
            timings.setdefault(name, []).append(round(time.time() - t, 2))
            # Against the device width: on an emulated phone innerWidth grows with the content and hides overflow.
            overflow = page.evaluate("document.documentElement.scrollWidth") > w + 1
            if overflow:
                print(f"horizontal overflow: {name} at {size}")
            page.screenshot(path=os.path.join(out, f"{name}-{size}.png"), full_page=full)
            ctx.close()
    browser.close()
print(json.dumps({k: {"min": min(v), "max": max(v)} for k, v in timings.items()}, indent=1))
