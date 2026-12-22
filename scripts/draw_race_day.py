"""Draw docs/design/screens/race-day.html (the race-day plan) from the app, so the drawing and the page are one.

    uv run scripts/draw_race_day.py        # in the Nix dev shell; then: uv run docs/design/render.py race-day

Each race-day state in design_parity.STATES is seeded from its scenario (scripts/design_scenario.py) and its page
written into its section as the app serves it, with the app's stylesheets (see draw_decisions.py). Run it again after
a change to the page.
"""

from __future__ import annotations

import sys

from draw_decisions import ROOT, STATIC, pages

SCREEN = ROOT / "docs" / "design" / "screens" / "race-day.html"
TITLES = {
    "default": "Race week: targets with clock times, the forecast, eating and drinking, transitions and the checklist",
    "hot": "A hot forecast: more to drink, sodium with it, and slower targets",
    "missing": "No goal, thresholds, weight, race place or start time: typical times, food per kg, and where to set them",
    "edit": "Editing the checklist, one item a line",
    "not-open": "Before race week: when it opens",
}


def main() -> int:
    drawn = pages("race-day")
    css = "\n".join((STATIC / name).read_text(encoding="utf-8").strip() for name in ("app.css", "race.css"))
    sections = "\n".join(
        f'<section class="state" data-state="{state}" data-title="{TITLES[state]}">\n{body}\n</section>\n'
        for state, (body, _) in drawn.items()
    )
    other = (SCREEN.parent / "decisions.html").read_text(encoding="utf-8")
    script = other[other.index("<script>") :]  # opens the state the render asks for
    SCREEN.write_text(
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>Race-day plan · Tri Planner design</title>\n"
        '<link rel="stylesheet" href="../tokens.css">\n<style>\n'
        "/* The app's stylesheets (src/tri_planner/static): app.css and race.css. Drawn by scripts/draw_race_day.py. */\n"
        f"{css}\n</style>\n</head>\n<body>\n\n{sections}\n{script}",
        encoding="utf-8",
    )
    print(f"wrote {SCREEN.relative_to(ROOT)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
