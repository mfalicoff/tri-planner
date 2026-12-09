# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright>=1.50"]
# ///
"""Render every design screen to PNG, or check that the renders match the HTML.

    uv run docs/design/render.py                 # render every screen and state
    uv run docs/design/render.py today week      # render only these screens
    python docs/design/render.py --check         # no browser: renders match the HTML (CI)

Each screen in screens/*.html holds one or more states (<section class="state" data-state="...">).
Every state is rendered at phone width (390 px, at 2x) and desktop width (1280 px), in light and
dark, as a full-page PNG in renders/<screen>/<state>-<width>-<appearance>.png. A state drawn for
wide screens names its widths instead (data-widths="1920 2560 3440") and is rendered only at those.

renders/manifest.json records, for each render, a hash of what it was drawn from (the screen's
HTML, tokens.css, the font and the render settings) and a hash of the PNG. --check recomputes the
source hashes and fails when a screen changed without being rendered again, when a PNG was edited
or is missing, or when a render has no screen any more. It needs no browser, so it runs in CI.

A screen is never wider than the screen it is drawn for: rendering refuses a state that scrolls sideways
(its page wider than 390 px on a phone), and --check fails on a PNG wider than its width, so a design can't
draw (and Design parity can't match) a page that overflows.

Playwright's own Chromium doesn't start on NixOS: set TRI_PLANNER_DESIGN_CHROME to another
Chromium binary (for example `$(nix build --no-link --print-out-paths nixpkgs#chromium)/bin/chromium`).
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import http.server
import json
import os
import re
import sys
import threading
from pathlib import Path

DESIGN = Path(__file__).resolve().parent
SCREENS = DESIGN / "screens"
RENDERS = DESIGN / "renders"
MANIFEST = RENDERS / "manifest.json"
SHARED = [DESIGN / "tokens.css", DESIGN / "fonts" / "InterVariable.woff2"]

WIDTHS = {
    "phone": {"width": 390, "height": 844, "scale": 2},
    "desktop": {"width": 1280, "height": 800, "scale": 1},
    # Wide screens: 1080p, 1440p and ultrawide 1440p, for the states that name them in data-widths.
    "1920": {"width": 1920, "height": 1080, "scale": 1},
    "2560": {"width": 2560, "height": 1440, "scale": 1},
    "3440": {"width": 3440, "height": 1440, "scale": 1},
}
DEFAULT_WIDTHS = ("phone", "desktop")
APPEARANCES = ("light", "dark")
# Bump when the way renders are made changes, so every render is redone.
RENDER_VERSION = "1"

STATE = re.compile(r'<section class="state"[^>]*>')
STATE_NAME = re.compile(r'\bdata-state="([a-z0-9-]+)"')
STATE_WIDTHS = re.compile(r'\bdata-widths="([^"]*)"')


def _state_tags(path: Path) -> list[str]:
    return [tag for tag in STATE.findall(path.read_text(encoding="utf-8")) if STATE_NAME.search(tag)]


def screens() -> dict[str, list[str]]:
    """Screen name -> its states, in file order."""
    found = {}
    for path in sorted(SCREENS.glob("*.html")):
        states = [STATE_NAME.search(tag).group(1) for tag in _state_tags(path)]
        if not states:
            raise SystemExit(f'{path.relative_to(DESIGN)} has no <section class="state" data-state=...>')
        if len(states) != len(set(states)):
            raise SystemExit(f"{path.relative_to(DESIGN)} repeats a state name")
        found[path.stem] = states
    return found


def state_widths() -> dict[tuple[str, str], tuple[str, ...]]:
    """(screen, state) -> the widths it is drawn at: phone and desktop, or the wide ones it names."""
    found = {}
    for path in sorted(SCREENS.glob("*.html")):
        for tag in _state_tags(path):
            state = STATE_NAME.search(tag).group(1)
            named = STATE_WIDTHS.search(tag)
            widths = tuple(named.group(1).split()) if named else DEFAULT_WIDTHS
            unknown = [w for w in widths if w not in WIDTHS]
            if unknown:
                raise SystemExit(f"{path.relative_to(DESIGN)} {state}: unknown width {', '.join(unknown)}")
            found[(path.stem, state)] = widths
    return found


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_hash(screen: str, state: str, width: str, appearance: str) -> str:
    h = hashlib.sha256()
    h.update(f"v{RENDER_VERSION} {state} {width} {appearance} {json.dumps(WIDTHS[width])}\n".encode())
    for path in [SCREENS / f"{screen}.html", *SHARED]:
        h.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def render_path(screen: str, state: str, width: str, appearance: str) -> Path:
    return RENDERS / screen / f"{state}-{width}-{appearance}.png"


def expected() -> list[tuple[str, str, str, str]]:
    widths = state_widths()
    return [
        (screen, state, width, appearance)
        for screen, states in screens().items()
        for state in states
        for width in widths[(screen, state)]
        for appearance in APPEARANCES
    ]


def load_manifest() -> dict[str, dict[str, str]]:
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {}


# The page's own width, not window.innerWidth, which a phone browser widens to the content.
PAGE_WIDTH = "Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0)"


def png_width(path: Path) -> int:
    """A PNG's width in pixels, from its header."""
    with path.open("rb") as f:
        head = f.read(24)
    return int.from_bytes(head[16:20], "big")


def check() -> int:
    manifest = load_manifest()
    problems = []
    wanted = set()
    for screen, state, width, appearance in expected():
        path = render_path(screen, state, width, appearance)
        key = path.relative_to(RENDERS).as_posix()
        wanted.add(key)
        entry = manifest.get(key)
        if entry is None or not path.exists():
            problems.append(f"missing render: {key}")
        elif entry["source"] != source_hash(screen, state, width, appearance):
            problems.append(f"out of date: {key} (screens/{screen}.html or tokens.css changed)")
        elif entry["png"] != sha256(path.read_bytes()):
            problems.append(f"edited by hand: {key}")
        elif png_width(path) != WIDTHS[width]["width"] * WIDTHS[width]["scale"]:
            size = WIDTHS[width]
            problems.append(
                f"wider than the screen: {key} is {png_width(path) // size['scale']} px wide for {size['width']} px"
            )
    on_disk = {p.relative_to(RENDERS).as_posix() for p in RENDERS.rglob("*.png")}
    for key in sorted((on_disk | set(manifest)) - wanted):
        problems.append(f"no screen for render: {key}")
    if problems:
        print("Design renders don't match the HTML:", *problems, sep="\n  ", file=sys.stderr)
        print("Render them again: uv run docs/design/render.py", file=sys.stderr)
        return 1
    print(f"{len(wanted)} renders match their HTML.")
    return 0


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


@contextlib.contextmanager
def serve_design():
    """Serve docs/design over HTTP on a free local port. From file:// pages Chromium sometimes fails to load the
    font, and the render then has no text at all (no fallback font is installed where the renders are made)."""
    handler = functools.partial(_Quiet, directory=str(DESIGN))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()


def show(page, url: str, attempts: int = 3) -> None:
    """Open a state and wait until Inter is in use and two frames are drawn."""
    for _ in range(attempts):
        page.goto(url)
        page.evaluate("document.fonts.ready")
        page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        if page.evaluate("document.fonts.check('16px Inter')"):
            return
    raise SystemExit(f"{url}: Inter didn't load")


def render(only: list[str]) -> int:
    from playwright.sync_api import sync_playwright

    all_screens = screens()
    unknown = [name for name in only if name not in all_screens]
    if unknown:
        raise SystemExit(f"unknown screen: {', '.join(unknown)} (have {', '.join(all_screens)})")
    manifest = load_manifest()
    jobs = [job for job in expected() if not only or job[0] in only]
    chrome = os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None
    too_wide = []
    with serve_design() as base, sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome)
        for width in WIDTHS:
            if not any(w == width for _, _, w, _ in jobs):
                continue
            size = WIDTHS[width]
            for appearance in APPEARANCES:
                context = browser.new_context(
                    viewport={"width": size["width"], "height": size["height"]},
                    device_scale_factor=size["scale"],
                    color_scheme=appearance,
                    reduced_motion="reduce",
                )
                page = context.new_page()
                for screen, state, w, a in jobs:
                    if (w, a) != (width, appearance):
                        continue
                    show(page, f"{base}/screens/{screen}.html?state={state}")
                    wide = page.evaluate(PAGE_WIDTH)
                    if wide > size["width"]:
                        too_wide.append(f"{screen}/{state} {width}-{appearance}: {wide} px for {size['width']} px")
                        continue
                    path = render_path(screen, state, width, appearance)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=path, full_page=True, animations="disabled")
                    manifest[path.relative_to(RENDERS).as_posix()] = {
                        "source": source_hash(screen, state, width, appearance),
                        "png": sha256(path.read_bytes()),
                    }
                    print(path.relative_to(DESIGN))
                context.close()
        browser.close()
    # Drop renders whose screen or state no longer exists.
    wanted = {render_path(*job).relative_to(RENDERS).as_posix() for job in expected()}
    for key in list(manifest):
        if key not in wanted:
            del manifest[key]
            (RENDERS / key).unlink(missing_ok=True)
    MANIFEST.write_text(json.dumps(dict(sorted(manifest.items())), indent=1) + "\n", encoding="utf-8")
    if too_wide:
        print(
            "Not rendered, wider than the screen (the page scrolls sideways):", *too_wide, sep="\n  ", file=sys.stderr
        )
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("screens", nargs="*", help="screens to render (default: all)")
    parser.add_argument("--check", action="store_true", help="check the renders match the HTML, without a browser")
    args = parser.parse_args()
    return check() if args.check else render(args.screens)


if __name__ == "__main__":
    sys.exit(main())
