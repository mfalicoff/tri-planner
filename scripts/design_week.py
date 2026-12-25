"""Draw docs/design/screens/week.html from the app's Week page showing the example week.

The Week states are drawn from the design scenario's example week (`design_scenario.py`: week 13 solved by the
scheduler with one worker and a fixed seed, and the athlete's changes made through the app's own forms), so the
drawings and the Design parity capture show the same week. Each state is the page as the parity check shows it (its
scenario, page and action from `design_parity.STATES`), with the app's stylesheets inlined and its scripts left out.
A state whose action differs on a phone (the desktop grid's menu or drag, the phone's sheet) holds both, each shown
at its own width. The states' titles stay as week.html has them. After a change to the Week page, run it again, then
render the screen and update its parity verdicts:

    nix develop --command uv run scripts/design_week.py
    nix develop --command uv run docs/design/render.py week
    nix develop --command uv run scripts/design_parity.py update --only week

The Week states drawn in a screen file of their own, so week.html's renders stay as they are, are drawn the same way:
name the screen (`uv run scripts/design_week.py week-hours`). Its file holds each state's section with its title first.
"""

from __future__ import annotations

import html as markup
import os
import re
import sys
import tempfile
from pathlib import Path

import design_parity as dp
import design_scenario
import time_machine
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ROOT / "docs/design/screens"
STYLESHEETS = ("app.css", "week.css")

# The page as shown: what was typed or picked written into the markup, the scripts left out.
AS_SHOWN = """() => {
  for (const e of document.querySelectorAll("input")) {
    if (e.type === "checkbox" || e.type === "radio") e.toggleAttribute("checked", e.checked);
    else if (e.type !== "file") e.setAttribute("value", e.value);
  }
  for (const e of document.querySelectorAll("textarea")) e.textContent = e.value;
  for (const e of document.querySelectorAll("option")) e.toggleAttribute("selected", e.selected);
  for (const e of document.querySelectorAll("script")) e.remove();
  return document.body.innerHTML;
}"""
# Each width's own copy of a state whose action differs by width: the app's breakpoint (week.css).
BY_WIDTH = """
  /* Design only: a state drawn twice, the desktop page and the phone's, each shown at its own width. */
  .on-desktop, .on-phone { display: contents; }
  @media (max-width: 899px) { .on-desktop { display: none; } }
  @media (min-width: 900px) { .on-phone { display: none; } }
  /* A full-page render can't show what sits on the screen in place: the design draws a sheet over the whole page
     and the draft bar where it rests, at the end (the app keeps them on the screen while the page scrolls). */
  html.single-state .state { position: relative; }
  html.single-state .sheet-layer { position: absolute; }
  html.single-state .draft-bar { position: static; }
"""


def titles(screen: str) -> dict[str, str]:
    """Each state's title as the screen's file has it."""
    text = (SCREENS / f"{screen}.html").read_text(encoding="utf-8")
    found = re.findall(r'<section class="state" data-state="([a-z0-9-]+)"[^>]*?data-title="([^"]*)"', text)
    return {name: markup.unescape(title) for name, title in found}


def capture(screen: str) -> dict[str, dict[str, str]]:
    """{state: {"desktop": body, "phone": body}}, each the page after its action at that width."""
    states = [s for s in dp.STATES if s.screen == screen]
    by_scenario: dict[str, list] = {}
    for s in states:
        by_scenario.setdefault(s.scenario, []).append(s)
    shown: dict[str, dict[str, str]] = {}
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        browser = p.chromium.launch(executable_path=os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None)
        for name, group in by_scenario.items():
            scenario = design_scenario.SCENARIOS[name]
            db = Path(tmp) / f"{name}.db"
            with time_machine.travel(scenario.now, tick=False):
                design_scenario.seed(db, name)
                with dp._Server(db) as base:
                    for width in ("desktop", "phone"):
                        size = dp.WIDTHS[width]
                        context = browser.new_context(
                            viewport={"width": size["width"], "height": size["height"]},
                            device_scale_factor=size["scale"],
                            reduced_motion="reduce",
                            locale="en-US",
                            timezone_id=design_scenario.TZ.key,
                        )
                        page = context.new_page()
                        page.goto(f"{base}/sign-in")
                        page.fill("input[name=password]", design_scenario.PASSWORD)
                        page.press("input[name=password]", "Enter")
                        page.wait_for_load_state("networkidle")
                        for s in group:
                            page.set_viewport_size({"width": size["width"], "height": size["height"]})
                            dp._open(page, f"{base}{s.path}")
                            if s.action:
                                s.action(page)
                            # As the parity check captures it: the viewport as tall as the page, the day strip's
                            # day in view following.
                            dp._fit_viewport_to_page(page, size)
                            page.wait_for_timeout(200)
                            shown.setdefault(s.state, {})[width] = clean(page.evaluate(AS_SHOWN))
                            print(f"drew {screen}/{s.state} {width}")
                        context.close()
        browser.close()
    return shown


def clean(body: str) -> str:
    body = body.replace(' tabindex="-1"', "")
    body = re.sub(r"\n\s*\n+", "\n", body)
    return body.strip()


def write(screen: str, shown: dict[str, dict[str, str]]) -> None:
    path = SCREENS / f"{screen}.html"
    page_title = re.search(r"<title>(.*?)</title>", path.read_text(encoding="utf-8")).group(1)
    static = ROOT / "src/tri_planner/static"
    css = "\n".join(f"/* {name} (the app's static/{name}) */\n" + (static / name).read_text() for name in STYLESHEETS)
    named = titles(screen)
    out = [
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{page_title}</title>\n<link rel="stylesheet" href="../tokens.css">\n<style>\n'
        "/* Drawn from the app's Week page by scripts/design_week.py, showing the design scenario's example week.\n"
        "   From here to the end marker: the app's own stylesheets. */\n",
        css,
        "/* End of the app's stylesheets. */\n",
        BY_WIDTH,
        "</style>\n</head>\n<body>\n",
    ]
    for state, title in named.items():  # in week.html's order
        widths = shown[state]
        extra = ' data-widths="1920 2560 3440"' if state == "wide" else ""
        title = markup.escape(title, quote=True)
        out.append(f'\n<section class="state" data-state="{state}"{extra} data-title="{title}">\n')
        if widths["desktop"] == widths["phone"] or state == "wide":
            out.append(widths["desktop"])
        else:
            desktop, phone = widths["desktop"], widths["phone"]
            out.append(f'<div class="on-desktop">\n{desktop}\n</div>\n<div class="on-phone">\n{phone}\n</div>')
        out.append("\n</section>\n")
    out.append("""
<script>
  // Design only: ?state=<name> shows one state (the render script uses it); without it every state shows.
  const only = new URLSearchParams(location.search).get("state");
  if (only) {
    document.documentElement.classList.add("single-state");
    for (const s of document.querySelectorAll(".state")) s.hidden = s.dataset.state !== only;
  }
</script>
</body>
</html>
""")
    path.write_text("".join(out), encoding="utf-8")


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "week"
    write(name, capture(name))
