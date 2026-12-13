"""Captures for the December 2026 UX audit (docs/ux/audit-2026-12.md).

    uv run docs/ux/audit-2026-12/capture.py OUT_DIR [screen or screen/state ...]
    uv run docs/ux/audit-2026-12/capture.py --engine webkit --connect ws://127.0.0.1:PORT/ OUT_DIR today week

--engine picks Chromium (TRI_PLANNER_DESIGN_CHROME, or Playwright's own), Firefox or WebKit; WebKit's phone captures
emulate an iPhone (390 x 844, touch, mobile Safari's user agent). --connect uses a Playwright server
(``npx playwright run-server``, for example in the mcr.microsoft.com/playwright container) for engines that don't run
on the machine itself.

Seeds throwaway instances with the design scenarios (scripts/design_scenario.py: the invented athlete, Lakeshore
70.3, synthetic activities, health, nutrition and forecast), runs the app on a free port with the clock frozen at
each scenario's date, and captures every built design state, plus the crowded week, at 390 px (phone, 2x) and
1440 px, in light and dark. Full-page PNGs go to OUT_DIR/<screen>/<state>-<phone|1440>-<light|dark>.png.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "docs" / "design"))

import design_parity as dp  # noqa: E402
import design_scenario  # noqa: E402

SIZES = {
    "phone": {"width": 390, "height": 844, "scale": 2},
    "1440": {"width": 1440, "height": 900, "scale": 1},
}
EXTRA = [
    dp.State("week", "crowded", "crowded", dp.W13),
    dp.State("week", "next", "base", "/week/2027-03-01"),
]


def main(out: Path, only: list[str], engine: str = "chromium", connect: str | None = None) -> None:
    import time_machine
    from playwright.sync_api import sync_playwright

    verdicts = dp.load()["states"]
    states = [s for s in dp.STATES if verdicts.get(s.key, {}).get("verdict") != "not-built" and s.state != "wide"]
    states += EXTRA
    if only:
        states = [s for s in states if any(s.key.startswith(o) for o in only)]
    groups: dict[str, list[dp.State]] = {}
    for s in states:
        groups.setdefault(s.scenario, []).append(s)
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        kind = getattr(p, engine)
        if connect:
            browser = kind.connect(connect)
        elif engine == "chromium":
            browser = kind.launch(executable_path=os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None)
        else:
            browser = kind.launch()
        # 2x, not the iPhone's 3x: a full-page capture of Settings at 3x is past the 32,767 px a screenshot can be.
        iphone = {k: v for k, v in p.devices["iPhone 13"].items() if k != "default_browser_type"} | {
            "device_scale_factor": 2
        }
        for name, group in groups.items():
            scenario = design_scenario.SCENARIOS[name]
            db = Path(tmp) / f"{name}.db"
            with time_machine.travel(scenario.now, tick=False):
                design_scenario.seed(db, name)
                with dp._Server(db) as base:
                    for width, size in SIZES.items():
                        for appearance in ("light", "dark"):
                            device = iphone if engine == "webkit" and width == "phone" else {}
                            context = browser.new_context(
                                **{
                                    "viewport": {"width": size["width"], "height": size["height"]},
                                    "device_scale_factor": size["scale"],
                                    **device,
                                },
                                color_scheme=appearance,
                                reduced_motion="reduce",
                                locale="en-US",
                                timezone_id=design_scenario.TZ.key,
                            )
                            page = context.new_page()
                            signed_in = False
                            for s in group:
                                if s.screen not in dp.SIGNED_OUT and scenario.set_up and not signed_in:
                                    page.goto(f"{base}/sign-in")
                                    page.fill("input[name=password]", design_scenario.PASSWORD)
                                    page.press("input[name=password]", "Enter")
                                    page.wait_for_load_state("networkidle")
                                    signed_in = True
                                if s.screen in dp.SIGNED_OUT and signed_in:
                                    context.clear_cookies()
                                    signed_in = False
                                page.set_viewport_size({"width": size["width"], "height": size["height"]})
                                page.goto(f"{base}{s.path}")
                                if s.action:
                                    try:
                                        s.action(page)
                                    except Exception as e:  # noqa: BLE001  a recipe drawn for 1280 px
                                        print(f"{s.key} {width}: {e}", file=sys.stderr)
                                page.evaluate("document.fonts.ready")
                                path = out / s.screen / f"{s.state}-{width}-{appearance}.png"
                                path.parent.mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=path, full_page=True, animations="disabled")
                                print(f"captured {s.key} {width}-{appearance}", file=sys.stderr)
                            context.close()
        browser.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("only", nargs="*")
    parser.add_argument("--engine", choices=("chromium", "firefox", "webkit"), default="chromium")
    parser.add_argument("--connect")
    args = parser.parse_args()
    main(args.out, args.only, args.engine, args.connect)
