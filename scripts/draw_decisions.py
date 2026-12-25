"""Draw docs/design/screens/decisions.html (Your call) from the app, so the drawing and the page are one. Your
calendars (calendars.html), Notifications (notifications.html), Nutrition (nutrition.html) and A re-plan is running
(replanning.html) are drawn the same way.

    uv run scripts/draw_decisions.py            # in the Nix dev shell; then: uv run docs/design/render.py decisions
    uv run scripts/draw_decisions.py calendars  # Your calendars, its states' names and titles taken from the file

Each Your call state in design_parity.STATES is seeded from its scenario (scripts/design_scenario.py: week 13 with
three decisions, the same accepted, week 15 with two sessions with no place), opened in the app with its clock
frozen, and its page written into its state's section as the app serves it (but the states in KEPT, drawn on
another screen). The style is the app's stylesheets:
app.css, then each page's own (week.css, today.css, settings.css) scoped to the states drawn from that page. A sheet
or dialog covers the whole page, as the parity capture shows it with its screen as tall as the page.

Run it again after a change to these pages, and check the drawing still says what the feature does.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import design_parity as dp  # noqa: E402
import design_scenario  # noqa: E402

STATIC = ROOT / "src" / "tri_planner" / "static"
NAME = sys.argv[1] if len(sys.argv) > 1 else "decisions"
SCREEN = ROOT / "docs" / "design" / "screens" / f"{NAME}.html"
SHARED = ("tokens.css", "app.css")
# States drawn another way, kept as they are with their styles: settings is navigation.html's settings-app with When
# to ask you open, its styles in the drawing's last block, from KEPT_STYLE to the end.
KEPT = {"settings"} if NAME == "decisions" else set()
KEPT_STYLE = "  /* Settings, Rules: When to ask you open"
# Design only: the layer of a sheet or dialog over the whole page, as tall as the page rounded to the pixel as the
# capture's screen is, rather than over the first screen.
OVER_PAGE = """/* Design only: a sheet or dialog over the whole page, as the parity capture shows it (its screen
   as tall as the page), rather than over the first screen. */
.state { position: relative; }
.state .sheet-layer { position: absolute; bottom: auto; height: round(nearest, 100%, 1px); }
/* Design only: a sticky Save where it rests, at the end of its section. */
html.single-state .save-bar { position: static; }"""
# The page under a sheet doesn't scroll on a phone (week.css): here the state is drawn whole instead.
# Design only, for one screen: what the app keeps on the screen, drawn over the whole page and at its top.
EXTRA = {
    "replanning": """/* Design only: the veil over the whole page and the note at its top, as the parity capture
   shows them (its screen as tall as the page), rather than over the first screen. */
.state .replan-veil { position: absolute; }
.state .replan-note { position: absolute; }"""
}
NO_SCROLL = "@media (max-width: 899px) { html:has(.sheet-layer) body { overflow: hidden; } }"
BODY = """() => { const b = document.body.cloneNode(true);
  b.querySelectorAll('script').forEach((x) => x.remove());
  return b.innerHTML; }"""
LINKS = "[...document.querySelectorAll('link[rel=stylesheet]')].map((l) => l.getAttribute('href'))"


def pages(screen: str = "decisions") -> dict[str, tuple[str, list[str]]]:
    """Each state's page body and its own stylesheets, as the app serves them."""
    import time_machine
    from playwright.sync_api import sync_playwright

    states = [s for s in dp.STATES if s.screen == screen]
    by_scenario: dict[str, list] = {}
    for s in states:
        by_scenario.setdefault(s.scenario, []).append(s)
    out = {}
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        browser = p.chromium.launch(executable_path=os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None)
        for name, group in by_scenario.items():
            scenario = design_scenario.SCENARIOS[name]
            db = Path(tmp) / f"{name}.db"
            with time_machine.travel(scenario.now, tick=False):
                design_scenario.seed(db, name)
                with dp._Server(db) as base:
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 800},
                        locale="en-US",
                        timezone_id=design_scenario.TZ.key,
                        reduced_motion="reduce",
                    )
                    page = context.new_page()
                    page.goto(f"{base}/sign-in")
                    page.fill("input[name=password]", design_scenario.PASSWORD)
                    page.press("input[name=password]", "Enter")
                    page.wait_for_load_state("networkidle")
                    for s in group:
                        dp._open(page, f"{base}{s.path}")
                        if s.action:
                            s.action(page)
                        page.evaluate("document.activeElement && document.activeElement.blur()")
                        own = [Path(h).name for h in page.evaluate(LINKS) if h.startswith("/static/")]
                        body = page.evaluate(BODY).replace(base, "").strip()
                        out[s.state] = (body, [c for c in own if c not in SHARED])
                        print(f"drew {screen}/{s.state}", file=sys.stderr)
                    context.close()
        browser.close()
    return {s.state: out[s.state] for s in states}


def main() -> int:
    old = SCREEN.read_text(encoding="utf-8")
    titles = dict(re.findall(r'<section class="state" data-state="([a-z-]+)" data-title="([^"]*)"', old))
    drawn = pages(NAME)
    scoped: dict[str, list[str]] = {}
    for state, (_, own) in drawn.items():
        for name in [] if state in KEPT else own:
            scoped.setdefault(name, []).append(state)
    mine = ", ".join(f'.state[data-state="{x}"]' for x in drawn if x not in KEPT)
    style = [
        "/* The app's stylesheets (src/tri_planner/static), as the pages these states are drawn from load them: "
        "app.css, then each page's own, scoped to its states. Drawn by scripts/draw_decisions.py. */",
        f"@scope ({mine}) {{\n{(STATIC / 'app.css').read_text(encoding='utf-8').strip()}\n}}",
    ]
    for name, states in scoped.items():
        roots = ", ".join(f'.state[data-state="{x}"]' for x in states)
        text = (STATIC / name).read_text(encoding="utf-8").strip().replace(NO_SCROLL, "")
        style.append(f"/* {name} */\n@scope ({roots}) {{\n{text}\n}}")
    style.append(OVER_PAGE)
    if NAME in EXTRA:
        style.append(EXTRA[NAME])
    css = old[old.index("<style>") + len("<style>") : old.index("</style>")]
    if KEPT:
        style.append(css[css.index(KEPT_STYLE) :].rstrip())
    kept = {
        m.group(1): m.group(0)
        for m in re.finditer(
            r'<section class="state" data-state="([a-z-]+)".*?(?=<section class="state"|<script>)', old, re.S
        )
        if m.group(1) in KEPT
    }
    sections = [
        kept[state]
        if state in KEPT
        else f'<section class="state" data-state="{state}" data-title="{titles[state]}">\n{body}\n</section>\n'
        for state, (body, _) in drawn.items()
    ]
    head, tail = old[: old.index("<style>")], old[old.index("<script>") :]
    SCREEN.write_text(
        head + "<style>\n" + "\n".join(style) + "\n</style>\n</head>\n<body>\n\n" + "\n".join(sections) + "\n" + tail,
        encoding="utf-8",
    )
    print(f"wrote {SCREEN.relative_to(ROOT)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
