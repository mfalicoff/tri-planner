"""Draw docs/design/screens/planner-details.html from the app's Planner details page in the design scenario.

Planner details is a debugging view built and designed together (MAZ-469): its design is the built page with the
design scenario's invented data (the `details` scenario, the parity check's own seeding and frozen clock), its app
chrome and stylesheets inlined, and the closed sessions' hidden bodies left out. After a change to the page, run it
again, then render the screen and update its parity verdicts:

    nix develop --command uv run scripts/design_planner_details.py
    nix develop --command uv run docs/design/render.py planner-details
    nix develop --command uv run scripts/design_parity.py update --only planner-details
"""

import os
import re
import tempfile
from pathlib import Path

import design_parity as dp
import design_scenario
import time_machine
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]

TITLES = {
    "default": "Planner details for week 14: the cost, each session closed, the commute, the inputs and the weights",
    "session": "One session open: where it went, its costs, the rules that ruled out places and every alternative",
    "missing": "A week planned before Show planner details was on: no details yet, and Re-plan this week",
    "week-menu": "The Week page's week menu (…) with Planner details, shown with Show planner details on",
}
# What a design needn't hold: the bodies of closed sessions (never shown) and the text Copy as text copies.
HIDDEN = """
  document.querySelectorAll("details.ex-session:not([open]) > .ex-body").forEach((e) => e.remove());
  document.querySelectorAll("pre#details-text").forEach((e) => e.remove());
"""
states = [s for s in dp.STATES if s.screen == "planner-details"]
html = {}
scenario = design_scenario.SCENARIOS["details"]
with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
    b = p.chromium.launch(executable_path=os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None)
    db = Path(tmp) / "d.db"
    with time_machine.travel(scenario.now, tick=False):
        design_scenario.seed(db, "details")
        with dp._Server(db) as base:
            page = b.new_page(
                viewport={"width": 1280, "height": 800}, locale="en-US", timezone_id=design_scenario.TZ.key
            )
            page.goto(f"{base}/sign-in")
            page.fill("input[name=password]", design_scenario.PASSWORD)
            page.press("input[name=password]", "Enter")
            page.wait_for_load_state("networkidle")
            for s in states:
                dp._open(page, f"{base}{s.path}")
                if s.action:
                    s.action(page)
                # The DOM as shown (open <details> included), the app chrome only.
                page.evaluate(HIDDEN)
                html[s.state] = page.evaluate("document.querySelector('.app').outerHTML")
    b.close()

static = ROOT / "src/tri_planner/static"
css = "\n".join(
    f"/* {name} (the app's static/{name}) */\n" + (static / name).read_text()
    for name in ("app.css", "week.css", "details.css")
)


def clean(h: str) -> str:
    h = re.sub(r"<script\b.*?</script>", "", h, flags=re.S)
    h = h.replace(' tabindex="-1"', "")
    return h


out = [
    '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    '<title>Planner details · Tri Planner design</title>\n<link rel="stylesheet" href="../tokens.css">\n<style>\n',
    css,
    "\n</style>\n</head>\n<body>\n",
]
for s in states:
    out.append(
        f'\n<section class="state" data-state="{s.state}" data-title="{TITLES[s.state]}">\n'
        f"{clean(html[s.state])}\n</section>\n"
    )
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
(ROOT / "docs/design/screens/planner-details.html").write_text("".join(out))
print("ok", {k: len(v) for k, v in html.items()})
