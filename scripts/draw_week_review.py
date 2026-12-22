"""Draw docs/design/screens/week-review.html (a finished week's review) from the app, so the drawing and the page are
one.

    uv run scripts/draw_week_review.py        # in the Nix dev shell; then: uv run docs/design/render.py week-review

Each week-review state in design_parity.STATES is seeded from its scenario (scripts/design_scenario.py) and its page
written into its section as the app serves it, with the app's stylesheets, each page's own scoped to its states (see
draw_decisions.py). Run it again after a change to the review.
"""

from __future__ import annotations

import sys

from draw_decisions import ROOT, STATIC, pages

SCREEN = ROOT / "docs" / "design" / "screens" / "week-review.html"
TITLES = {
    "default": "A finished week: its hours, key sessions, changes, fitness and the one thing to watch next week",
    "recovery": "A recovery and test week: fewer hours, on purpose",
    "no-source": "No data source: what was logged by hand, and the plan for the rest",
    "today": "Today on Monday morning: last week's review, until it is opened",
}


def main() -> int:
    drawn = pages("week-review")
    css = [(STATIC / "app.css").read_text(encoding="utf-8").strip()]
    for name in dict.fromkeys(n for _, own in drawn.values() for n in own):
        roots = ", ".join(f'.state[data-state="{state}"]' for state, (_, own) in drawn.items() if name in own)
        css.append(f"/* {name} */\n@scope ({roots}) {{\n{(STATIC / name).read_text(encoding='utf-8').strip()}\n}}")
    sections = "\n".join(
        f'<section class="state" data-state="{state}" data-title="{TITLES[state]}">\n{body}\n</section>\n'
        for state, (body, _) in drawn.items()
    )
    other = (SCREEN.parent / "decisions.html").read_text(encoding="utf-8")
    script = other[other.index("<script>") :]  # opens the state the render asks for
    SCREEN.write_text(
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>Week review · Tri Planner design</title>\n"
        '<link rel="stylesheet" href="../tokens.css">\n<style>\n'
        "/* The app's stylesheets, each page's own scoped to its states. Drawn by scripts/draw_week_review.py. */\n"
        + "\n".join(css)
        + f"\n</style>\n</head>\n<body>\n\n{sections}\n{script}",
        encoding="utf-8",
    )
    print(f"wrote {SCREEN.relative_to(ROOT)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
