"""Design parity: every designed screen state, shown by the app, compared with its design render.

    uv run scripts/design_parity.py check                 # capture, compare, fail on regressions (CI)
    uv run scripts/design_parity.py check --only week     # one screen
    uv run scripts/design_parity.py update                # capture, compare, write the measured differences
    uv run scripts/design_parity.py lint                  # no browser: parity.json covers every state and page

For each screen and state in docs/design/screens/ (the renders in docs/design/renders/), STATES says which
scenario of scripts/design_scenario.py the app is seeded with and which page shows it. The app runs in this
process on a free port, with a throwaway database and its clock frozen at the scenario's date, and Chromium
captures the page at the design's widths (390 px at 2x, 1280 px, or the wide widths a state names) in light and
dark, like docs/design/render.py.

Each capture is compared with its render: both are padded to the same size, softened a little so
anti-aliasing doesn't count, and the share of pixels that differ clearly is the difference. docs/design/parity.json
holds one verdict per state:

- ``matches``: every capture is within the tolerance. From then on the check guards it.
- ``deviates``: the page differs from its design, by the recorded difference. Reported, not failed.
- ``accepted``: the owner accepted the deviation; guarded at the recorded difference. Only the owner sets it.
- ``not-built``: the app has no way to show this state yet.

``check`` fails when a state whose verdict on the base branch (``--base``, by default origin/master's parity.json)
is ``matches`` or ``accepted`` no longer is, when a design state has no verdict or a verdict has no design, and
when the app serves a page that parity.json doesn't map to a designed screen. It writes the captures, the
side-by-side images (design, app, difference) and summary.md to ``--out``.

Chromium: TRI_PLANNER_DESIGN_CHROME, which the Nix dev shell sets to the Chromium the renders were drawn with.
Playwright's own build places glyphs differently, so measurements made with it don't compare with the renders.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time as clock
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "docs" / "design"
PARITY = DESIGN / "parity.json"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(DESIGN))

import render as design_render  # noqa: E402  docs/design/render.py: screens, widths, render paths

WIDTHS = design_render.WIDTHS
APPEARANCES = design_render.APPEARANCES
VERDICTS = ("matches", "deviates", "accepted", "not-built")
# A pixel differs when a channel moves more than this (of 255) after softening.
PIXEL_THRESHOLD = 40


@dataclass(frozen=True)
class State:
    """How the app shows one design state: the scenario it is seeded with, the page, and what to do there."""

    screen: str
    state: str
    scenario: str
    path: str
    action: Callable | None = None

    @property
    def key(self) -> str:
        return f"{self.screen}/{self.state}"

    @property
    def widths(self) -> tuple[str, ...]:
        """The widths its design is drawn at: phone and desktop, or the wide ones the state names."""
        return design_render.state_widths()[(self.screen, self.state)]

    @property
    def variants(self) -> list[str]:
        return [f"{w}-{a}" for w in self.widths for a in APPEARANCES]


def _wrong_password(page) -> None:
    page.fill("input[name=password]", "not-the-password")
    page.press("input[name=password]", "Enter")
    page.wait_for_load_state("networkidle")
    # The mockup shows what was typed, without focus.
    page.fill("input[name=password]", "x" * 11)
    page.locator("input[name=password]").blur()


def _sso_unreachable(page) -> None:
    page.click("button[form=sso]")
    page.wait_for_selector(".banner-bad")


def _passwords(page) -> None:
    for name in ("password", "password_again"):
        page.fill(f"input[name={name}]", "correct horse battery")


def _thursday_menu(page) -> None:
    if page.viewport_size["width"] < 900:
        page.click('.days summary[aria-label="Menu for Thursday"]')
        return
    page.hover('.tg .dh[data-day="3"]')
    page.click('.tg summary[aria-label="Menu for Thursday"]')


def _wednesday_away(page) -> None:
    """Away from home Wednesday to Friday, with running outdoors and a treadmill: the usual windows removed and a
    Hotel window 6:00–7:00 added, in the grid on desktop and the sheet on phone."""
    editor = ".win-sheet" if page.viewport_size["width"] < 900 else ".tg .win-editor"
    for name in ("there_run_outdoors", "there_treadmill", "w_0_removed", "w_1_removed"):
        page.evaluate(
            f"(() => {{ const i = document.querySelector('{editor} input[name={name}]'); i.checked = true;"
            " i.dispatchEvent(new Event('change', {bubbles: true})); })()"
        )
    page.select_option(f"{editor} select[name=to]", "4")
    page.evaluate(f"document.querySelector('{editor} .we-add').open = true")
    page.fill(f"{editor} input[name=new_name]", "Hotel")
    page.fill(f"{editor} input[name=new_start]", "6:00")
    page.fill(f"{editor} input[name=new_end]", "7:00")
    page.evaluate("document.activeElement.blur()")  # as drawn: what was typed, without focus


def hold(page, key: str, day: int, minute: int, touch: bool = False) -> Callable[[], None]:
    """Pick up a session on the week by the hour and hold it where it would start at ``minute`` of ``day`` (0 is
    Monday), without letting go: with the mouse, or a finger on a phone's Calendar (over the day at the bottom until
    it opens, then back up). The grid must be on the screen. Returns what lets go of it."""
    card = page.locator(f'[data-move="{key}"]:visible').first
    box = card.bounding_box()
    at = int(card.get_attribute("data-at"))
    x, y = box["x"] + min(60, box["width"] / 2), box["y"] + box["height"] / 2
    client = page.context.new_cdp_session(page) if touch else None

    def finger(kind: str, *at_: float) -> None:
        points = [{"x": at_[0], "y": at_[1]}] if at_ else []
        client.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    if touch:
        finger("touchStart", x, y)
        page.wait_for_selector(".dockwrap")
        if page.locator(f'.hour-day[data-day="{day}"]').is_hidden():
            chip = page.locator(f'.dk[data-day="{day}"]').bounding_box()
            finger("touchMove", chip["x"] + chip["width"] / 2, chip["y"] + chip["height"] / 2)
            page.wait_for_selector(f'.hour-day[data-day="{day}"]:not([hidden])')
    else:
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 6, y + 6, steps=2)
    # Where the minute is: its band's place on the screen, at the grid's px a minute.
    to = page.evaluate(
        """([day, minute, was]) => {
          const cols = [...document.querySelectorAll(`.hg .col[data-day="${day}"]`)];
          const col = cols.find((c) => {
            const { from, to } = c.closest(".band").dataset;
            return c.getClientRects().length && minute >= +from && minute < +to;
          });
          const [band, r] = [col.closest(".band"), col.getBoundingClientRect()];
          const px = r.height / (band.dataset.to - band.dataset.from);
          return { x: r.left + Math.min(60, r.width / 2), y: r.top + (minute - band.dataset.from) * px };
        }""",
        [day, minute, at],
    )
    end = (to["x"], to["y"] + box["height"] / 2 + 1)
    if touch:
        finger("touchMove", *end)
    else:
        page.mouse.move(*end, steps=4)
    page.wait_for_timeout(50)
    return (lambda: finger("touchEnd")) if touch else page.mouse.up


def _undrawn(page, *more: str) -> None:
    """The week by the hour is drawn without what is under it, which week.html and week-phone.html draw; on a phone
    also without the row of decisions and the week's and the day's menus, which stay on the page as they were."""
    phone = (".ask-row", ".week-more", ".day-more") if page.viewport_size["width"] < 900 else ()
    hidden = ", ".join((".panels", *phone, *more))
    page.add_style_tag(content=f"{hidden} {{ display: none !important; }}")


def _dragging(key: str, day: int, minute: int) -> Callable:
    """The desktop grid with a session held somewhere, drawn without the row of decisions."""

    def action(page) -> None:
        _undrawn(page, ".ask-row")
        # The whole page on the screen first: near an edge of it the page scrolls under the block.
        _fit_viewport_to_page(page, page.viewport_size)
        hold(page, key, day, minute)

    return action


def _pointing(day: int, minute: int) -> Callable:
    """The desktop grid with the pointer over a minute of a day's free time (Add a session, free)."""

    def action(page) -> None:
        _undrawn(page)
        _fit_viewport_to_page(page, page.viewport_size)
        x, y = page.evaluate(
            """([day, minute]) => {
              for (const col of document.querySelectorAll(`.tg .col[data-day="${day}"]`)) {
                const band = col.closest(".band"), from = +band.dataset.from, to = +band.dataset.to;
                if (minute < from || minute >= to) continue;
                const box = col.getBoundingClientRect();
                return [box.left + box.width / 2, box.top + ((minute - from) / (to - from)) * box.height];
              }
            }""",
            [day, minute],
        )
        page.mouse.move(x, y)
        page.wait_for_selector(".hg .slot")

    return action


def _screen(page) -> None:
    """A phone's sheet over the week, drawn as the screen: 844 px tall, the week under it cut there (the body
    positioned, so what is placed out of the flow is cut too)."""
    _undrawn(page)
    page.add_style_tag(
        content="html, body { height: 844px !important; overflow: hidden !important; } body { position: relative; }"
    )
    page.evaluate("scrollTo(0, 0)")


def _no_hint(page) -> None:
    _undrawn(page, ".hold-hint")


def _held(day: int, minute: int) -> Callable:
    """Wednesday's swim held on a phone's Calendar, drawn as the screen a finger holds: the day's head and the hours
    from the top, 844 px tall, with a circle (design only) where the finger is."""

    def action(page) -> None:
        _undrawn(page, ".week-head", ".viewrow", "nav.strip", ".hold-hint", ".tabs")
        hold(page, "s:swim-2", day, minute, touch=True)
        page.evaluate(
            """() => {
              const block = document.querySelector(".is-lifted");
              const touch = document.createElement("span");
              const at = +block.style.getPropertyValue("--at") + 28;
              touch.style.cssText = `--at: ${at}; z-index: 9; left: 60%; right: auto;
                width: 46px; height: 46px; margin: -10px 0 0 -23px; border-radius: 50%;
                background: color-mix(in srgb, var(--ink) 22%, transparent);
                border: 2px solid color-mix(in srgb, var(--surface) 80%, transparent);`;
              block.parentElement.append(touch);
              // The screen and no more: 844 px with the header.
              const head = document.querySelector(".topbar").getBoundingClientRect().height;
              document.getElementById("main").style.cssText =
                `flex: none; height: ${844 - head}px; min-height: 0; box-sizing: border-box; overflow: hidden`;
              document.querySelector(".app").style.minHeight = "0";
            }"""
        )

    return action


def _point_at_chart(page) -> None:
    """The pointer over the workout's charts, 40% of the way across. The event is sent to the chart:
    the capture makes the viewport as tall as the page, which would move a real mouse off it."""
    page.locator(".chart-box.live").first.wait_for(state="attached")
    page.evaluate(
        """() => document.querySelectorAll(".chart-box").forEach((box) => {
          const r = box.querySelector("svg").getBoundingClientRect();
          const at = { clientX: r.left + r.width * 0.4, clientY: r.top + r.height * 0.3, bubbles: true };
          if (r.width) box.dispatchEvent(new PointerEvent("pointermove", at));
        })"""
    )


def _by_heart_rate(page) -> None:
    """Time in zones switched to heart rate."""
    page.locator(".zones-card").get_by_role("radio", name="Heart rate").check()


def _invented_tile(route) -> None:
    """The invented map service's answer: nothing real is asked."""
    import design_scenario

    route.fulfill(content_type="image/svg+xml", body=design_scenario.STREET_TILE)


def _streets(page) -> None:
    """The streets behind the route, all loaded: they load once on screen."""
    page.locator(".route-box:visible").scroll_into_view_if_needed()
    page.wait_for_function(
        """() => [...document.querySelectorAll(".route-tiles img")]
          .every((i) => !i.getClientRects().length || (i.complete && i.naturalWidth))"""
    )
    page.evaluate("window.scrollTo(0, 0)")


def _open_long_run(page) -> None:
    """Planner details with the long run's explanation open."""
    page.evaluate(
        """() => [...document.querySelectorAll("details.ex-session")]
          .find((d) => d.querySelector(".ex-title strong").textContent.trim() === "Long run").open = true"""
    )


def _explain(score: str):
    """The card on what a score means, open. Without moving the mouse, which would hover on the next page too."""
    return lambda page: page.locator(f"#score-{score}").dispatch_event("click")


def _week_menu(page) -> None:
    page.click(".week-more > summary")


# The page's timers set while `f` runs are kept instead of started, and those due in the next `ms` then run in order,
# as if that long had passed; the rest never run. The page's real timers are back afterwards (a capture uses them).
AFTER = """(f, ms) => {
  const real = [window.setTimeout, window.clearTimeout];
  const waiting = [];
  const FIRST = 1e9;  // their ids, clear of the real timers'
  let now = 0;
  window.setTimeout = (g, wait = 0) => waiting.push({ at: now + wait, g }) - 1 + FIRST;
  window.clearTimeout = (id) => (waiting[id - FIRST] ? void (waiting[id - FIRST].g = null) : real[1](id));
  f();
  for (;;) {
    const due = waiting.filter((t) => t.g && t.at <= ms).sort((a, b) => a.at - b.at)[0];
    if (!due) break;
    now = due.at;
    const g = due.g;
    due.g = null;
    g();
  }
  [window.setTimeout, window.clearTimeout] = real;
}"""


ACCEPT_ALL = 'form[action$="/decide/accept-all"] button'


def _replanning(button: str, after: int) -> Callable:
    """A form that re-plans, sent ``after`` ms ago and still without its answer (static/replan-busy.js). The
    page's timers run by hand, so the capture is the state at that moment whatever the machine's speed."""

    def action(page) -> None:
        def unanswered(route) -> None:
            # "No content" leaves the browser on the page, as while it waits (a capture can't be taken with a page
            # load pending), and the app never sees the request, so nothing is stored.
            if route.request.method == "POST":
                route.fulfill(status=204)
            else:
                route.continue_()

        page.route("**/*", unanswered)
        with page.expect_response(lambda r: r.request.method == "POST"):
            page.evaluate(
                f"""(selector) => {{
                  const button = [...document.querySelectorAll(selector)].find((b) => b.getClientRects().length);
                  ({AFTER})(() => button.click(), {after});
                  window.scrollTo(0, 0);
                }}""",
                button,
            )
        page.unroute("**/*", unanswered)

    return action


def _calendar_event(page) -> None:
    """The hockey's menu on the grid open; on a phone its sheet is the page's own (``?act=``)."""
    page.evaluate("document.querySelector('.tg .ev.s-other .card-more').open = true")


def _open_hidden(page) -> None:
    page.evaluate("document.querySelectorAll('.hidden-events').forEach((d) => (d.open = true))")


def _add_race(page) -> None:
    page.click("#tune-new > summary")


def _made_up_topic(page) -> None:
    """The topic the page makes up is another one each time: the drawing's."""
    page.evaluate("document.getElementById('notify-topic').setAttribute('value', '3f9a1c07be52d846a0c9e17f5b2d48')")


AGENT_TOKEN = "tp_read_Vb7QmT2xLr9ZsHc5WnE8jYd3GuPax4Kd"


def _agent_address(page) -> None:
    """The address has this run's port: the drawing's."""
    page.evaluate("document.getElementById('agent-url').textContent = 'http://127.0.0.1:53657/mcp'")


def _new_agent_token(page) -> None:
    """Create the token that only reads. It is another one each time: the drawing's."""
    revoke = page.locator("form[action='/settings/agents/read/revoke'] button")
    if revoke.count():  # made for the capture before this one
        revoke.click()
    page.locator("form[action='/settings/agents/read/token'] button").click()
    page.wait_for_selector("#agent-token")
    page.evaluate(
        """token => {
            const shown = document.getElementById("agent-token"), note = document.querySelector(".agent-token .notice");
            const last4 = text => text.slice(-4) + ", show";
            note.textContent = note.textContent.replace(last4(shown.textContent), last4(token));
            shown.textContent = token;
            document.activeElement.blur();
        }""",
        AGENT_TOKEN,
    )
    _agent_address(page)


def _change_calendar(page) -> None:
    page.evaluate("document.querySelector('#cal-personal details.act-edit').open = true")


def _injured_run(page) -> None:
    """Ill or injured, with an injury that keeps the athlete from running."""
    page.locator("input[name=kind][value=injured]").check(force=True)
    page.locator("input[name=sport_run]").check(force=True)
    page.evaluate("document.activeElement.blur()")


W13 = "/week/2027-02-22"

# Edit times (docs/design/screens/hours-drag.html): where a minute of a day is on the grid that is on the screen.
_TIMES_POINT = """([day, minute]) => {
  const cols = [...document.querySelectorAll(`.hg.editing .col[data-day="${day}"]`)];
  const col = cols.find((c) => c.getClientRects().length);
  const [band, r] = [col.closest(".band"), col.getBoundingClientRect()];
  const px = r.height / (band.dataset.to - band.dataset.from);
  return { x: r.left + r.width / 2, y: r.top + (minute - band.dataset.from) * px };
}"""


def _times_drag(page, day: int, start: int, end: int, let_go: bool = True, x: float = 0.3) -> None:
    """Press on the editing grid at a minute of a day and drag to another, with the mouse: an edge by its grip, a
    stretch by its middle, or an empty time to draw. The whole page is on the screen first."""
    _fit_viewport_to_page(page, page.viewport_size)
    a = page.evaluate(_TIMES_POINT, [day, start])
    grip = start != end and page.evaluate(
        """([day, minute]) => [...document.querySelectorAll(`.hg.editing .col[data-day="${day}"] > .grip`)]
          .some((g) => g.getClientRects().length && +g.getAttribute("aria-valuenow") === minute)""",
        [day, start],
    )
    dx = 0 if grip else (x - 0.5) * 80  # beside the grips, which are in the middle of the column
    page.mouse.move(a["x"] + dx, a["y"] + (0 if grip else 2))
    page.mouse.down()
    if start != end:
        # The bar above the grid gains or loses a line as the drag starts, and the grid moves with it: the pointer
        # goes on until the stretch held ends (or starts) at the minute asked for.
        b = page.evaluate(_TIMES_POINT, [day, end])
        y = b["y"] + (0 if grip else -2 if end > start else 2)
        for _ in range(6):
            page.mouse.move(b["x"] + dx, y, steps=3)
            page.wait_for_timeout(30)
            off = page.evaluate(
                """([end]) => {
                  const sel = [...document.querySelectorAll(".hg.editing .sel")].find((s) => s.getClientRects().length);
                  if (!sel) return 0;
                  const band = sel.closest(".band");
                  const px = band.getBoundingClientRect().height / (band.dataset.to - band.dataset.from);
                  const a = +sel.style.getPropertyValue("--at");
                  const b = a + +sel.style.getPropertyValue("--len");
                  return (end - (Math.abs(a - end) < Math.abs(b - end) ? a : b)) * px;
                }""",
                [end],
            )
            if not off:
                break
            y += off
    page.wait_for_timeout(50)
    if let_go:
        page.mouse.up()
        page.wait_for_timeout(50)


def _times_rest(page) -> None:
    """Nothing held any more: a press on the page outside the grid."""
    page.mouse.click(5, 5)
    page.evaluate("document.activeElement.blur()")


def _times(*steps: Callable) -> Callable:
    def action(page) -> None:
        for step in steps:
            step(page)

    return action


def _drag(day: int, start: int, end: int, let_go: bool = True) -> Callable:
    return lambda page: _times_drag(page, day, start, end, let_go)


def _times_keyboard(page) -> None:
    """Thursday's evening start reached with Tab and moved four steps later with the arrow keys."""
    page.focus(".tm-day:not([hidden]) .tm-add")
    page.keyboard.press("Tab")
    for _ in range(2):
        page.keyboard.press("Tab")
    for _ in range(4):
        page.keyboard.press("ArrowDown")


def _times_typed(page) -> None:
    """Friday's new evening typed from 6:30, over the morning."""
    field = page.locator('.tm-day:not([hidden]) .tm[data-new] input[name$="_start"]')
    field.fill("6:30")
    page.evaluate("document.activeElement.blur()")


def _times_closed(page) -> None:
    """Friday's pool closed: both of its stretches removed in their rows."""
    for _ in range(2):
        page.locator(".tm-day:not([hidden]) .tm:not(.closed) .xb:visible").first.click()
    page.evaluate("document.activeElement.blur()")


def _times_screen(start: int, finger: tuple[int, int] | None = None) -> Callable:
    """A phone's screen while a time is set, as the design draws it: the day's head and its hours from ``start``,
    844 px tall, with a circle (design only) where the finger is (a minute, and how far across in percent)."""

    def action(page) -> None:
        page.evaluate(
            """([start, finger]) => {
              const hide = ".ph-title, .editbar, nav.strip, .save-bar, .tabs, .times-note";
              document.head.append(Object.assign(document.createElement("style"), {
                textContent: `${hide} { display: none !important; } .dockwrap { position: absolute !important; }`,
              }));
              const band = [...document.querySelectorAll(".pg.editing .band")].find((b) => b.getClientRects().length);
              const px = band.getBoundingClientRect().height / (band.dataset.to - band.dataset.from);
              const cut = (start - band.dataset.from) * px;
              band.style.marginTop = `${-cut}px`;
              band.style.clipPath = `inset(${cut}px -12px -400px -12px)`;
              if (finger) {
                const touch = document.createElement("span");
                touch.style.cssText = `--at: ${finger[0]}; z-index: 9; left: ${finger[1]}%; right: auto;
                  width: 46px; height: 46px; margin: -10px 0 0 -23px; border-radius: 50%;
                  background: color-mix(in srgb, var(--ink) 22%, transparent);
                  border: 2px solid color-mix(in srgb, var(--surface) 80%, transparent);`;
                band.querySelector(".col").append(touch);
              }
              const head = document.querySelector(".topbar").getBoundingClientRect().height;
              document.getElementById("main").style.cssText =
                `flex: none; height: ${844 - head}px; min-height: 0; box-sizing: border-box; overflow: hidden`;
              const app = document.querySelector(".app");
              app.style.minHeight = "0";
              app.style.position = "relative";
              const over = document.querySelector(".dockwrap, .sheet-layer");
              if (over) app.append(over);
              if (over && over.classList.contains("sheet-layer")) over.style.position = "absolute";
            }""",
            [start, finger],
        )
        page.set_viewport_size({"width": page.viewport_size["width"], "height": 844})

    return action


def _times_tap(day: int, minute: int) -> Callable:
    """A finger's tap on the editing grid."""

    def action(page) -> None:
        at = page.evaluate(_TIMES_POINT, [day, minute])
        client = page.context.new_cdp_session(page)
        client.send(
            "Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": at["x"] + 40, "y": at["y"]}]}
        )
        client.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_selector(".times-sheet")

    return action


def _times_url(kind: str, day: int, place: str = "") -> str:
    return f"{W13}?times={kind}&day={day}" + (f"&place={place}" if place else "")


W14 = "2027-03-01"
STATES = [
    State("today", "default", "base", "/today"),
    State("today", "long-day", "long-day", "/today"),
    State("today", "low-readiness", "low-readiness", "/today"),
    State("today", "rest-day", "rest-day", "/today"),
    State("today", "commute", "commute", "/today"),
    State("today", "commute-whole", "commute-whole", "/today"),
    State("today", "log", "logged", "/today"),
    State("today", "log-details", "logged", "/today?log=run-3"),
    State("today", "unplanned", "link", "/today"),
    State("today", "linked", "linked", "/today"),
    # Days off ill or injured: the form, while they are on, coming back, and easing back in.
    State("today", "ill-start", "base", "/today?break=start"),
    State("today", "injured-start", "base", "/today?break=start", _injured_run),
    State("today", "ill", "example-ill", "/today"),
    State("today", "ill-end", "example-ill", "/today?break=end"),
    State("today", "easing-back", "example-ill-back", "/today"),
    State("week-days-off", "ill", "example-ill", W13),
    # A place's opening hours for single days of one week: where it opens from, the form, the week after.
    State("week-hours", "menu", "example", W13, _week_menu),
    State("week-hours", "changed", "example-hours", W13),
    # A re-plan is running: the pressed control, the veil and the note, and what a long one says.
    State("replanning", "pressed", "example", W13, _replanning(ACCEPT_ALL, 1)),
    State("replanning", "week", "example", W13, _replanning(ACCEPT_ALL, 500)),
    State("replanning", "settings", "base", "/settings/hours", _replanning(".save-bar .btn-primary", 500)),
    State("replanning", "longer", "example", W13, _replanning(ACCEPT_ALL, 9000)),
    State("replanning", "given-back", "example", W13, _replanning(ACCEPT_ALL, 61000)),
    State("today", "new-paces", "new-paces", "/today"),
    State("today", "paces-explained", "paces-explained", "/today"),
    State("today", "paces-used", "paces-used", "/today?pace=used-swim"),
    State("today", "step-up", "step-up", "/today"),
    State("today", "step-up-used", "step-up-used", "/today?step=used-bike"),
    State("today", "behind", "behind", "/today"),
    State("today", "behind-used", "behind-used", "/today?behind=used-swim"),
    State("today", "behind-run", "behind-run", "/today"),
    # The Week states show the example week (design_scenario.py), solved by the scheduler, as week.html draws it.
    State("week", "default", "example", W13),
    State("week", "overfull", "example-overfull", "/week/2027-03-08"),
    State("week", "day-menu", "example", W13, _thursday_menu),
    State("week", "windows-changed", "example-windows-changed", W13),
    State("week", "away", "example", f"{W13}?edit=2&away=1", _wednesday_away),
    State("week", "away-week", "example-away-week", W13),
    State("week", "move", "example", f"{W13}?move=s:strength-3&day=2"),
    State("week", "draft", "example-draft", W13),
    State("week", "not-kept", "example-not-kept", W13),
    State("week", "apply", "example-draft", f"{W13}?confirm=apply"),
    State("week", "discard", "example-draft", f"{W13}?confirm=discard"),
    State("week", "reset", "example", f"{W13}?confirm=reset#reset"),
    State("week", "commute", "example-commute", W13),
    State("week", "commute-off", "example-commute-off", W13),
    State("week", "wide", "example", W13),
    # The same week by the hour: what is under the grid is drawn in week.html, so it is left out here.
    State("hours-drag", "windows", "example", _times_url("windows", 4)),
    State("hours-drag", "windows-draw", "example", _times_url("windows", 4), _drag(4, 1020, 1155, False)),
    State("hours-drag", "windows-resize", "example", _times_url("windows", 3), _drag(3, 1050, 1140)),
    State("hours-drag", "windows-two", "example", _times_url("windows", 4), _times(_drag(4, 1020, 1155), _times_rest)),
    State(
        "hours-drag",
        "windows-remove",
        "example",
        _times_url("windows", 3),
        _times(_drag(3, 1050, 1140), _drag(3, 345, 510), _times_rest),
    ),
    State("hours-drag", "windows-overlap", "example", _times_url("windows", 5), _drag(5, 960, 660, False)),
    State("hours-drag", "windows-short", "example", _times_url("windows", 2), _drag(2, 720, 735, False)),
    State("hours-drag", "keyboard", "example", _times_url("windows", 3), _times_keyboard),
    State(
        "hours-drag",
        "typed-refused",
        "example",
        _times_url("windows", 4),
        _times(_drag(4, 1020, 1155), _times_rest, _times_typed),
    ),
    State("hours-drag", "blocked", "example", _times_url("blocked", 2), _drag(2, 1080, 1140, False)),
    State("hours-drag", "activity", "example", _times_url("activity", 5), _drag(5, 960, 960)),
    State("hours-drag", "hours", "example", _times_url("hours", 4, "pool")),
    State("hours-drag", "hours-cut", "example", _times_url("hours", 4, "pool"), _drag(4, 360, 405)),
    State("hours-drag", "hours-closed", "example", _times_url("hours", 4, "pool"), _times_closed),
    State("hours-drag", "phone-windows", "example", _times_url("windows", 3)),
    State(
        "hours-drag",
        "phone-resize",
        "example",
        _times_url("windows", 3),
        _times(_drag(3, 1050, 1140, False), _times_screen(900, (1147, 50))),
    ),
    State(
        "hours-drag",
        "phone-draw",
        "example",
        _times_url("windows", 4),
        _times(_drag(4, 1020, 1155, False), _times_screen(900, (1148, 55))),
    ),
    State(
        "hours-drag",
        "phone-steps",
        "example",
        _times_url("windows", 3),
        _times(_drag(3, 1050, 1140), _times_rest, _times_tap(3, 1230), _times_screen(1020)),
    ),
    State("hours-drag", "phone-hours", "example", _times_url("hours", 4, "pool"), _drag(4, 360, 405)),
    State("week-time-grid", "default", "example", W13, _undrawn),
    State("week-time-grid", "drag", "example", W13, _dragging("s:strength-3", 2, 1170)),
    State("week-time-grid", "drag-outdoors", "example", W13, _dragging("s:run-3", 2, 1080)),
    State("week-time-grid", "drag-refused", "example", W13, _dragging("s:swim-2", 5, 435)),
    State("week-time-grid", "draft", "example-draft", W13, _undrawn),
    State("week-time-grid", "not-kept", "example-not-kept", W13, _undrawn),
    State("week-time-grid", "commute", "example-commute", W13, _undrawn),
    State("week-time-grid", "away", "example-away-week", W13, _undrawn),
    State("week-add-session", "free", "example", W13, _pointing(5, 970)),
    State("week-add-session", "add", "example", f"{W13}?add=5@16:00", _undrawn),
    State("week-add-session", "add-hard", "example", f"{W13}?add=5@16:00&workout=Threshold+intervals", _undrawn),
    State("week-add-session", "build", "example", f"{W13}?add=5@16:00&go=build", _undrawn),
    State("week-add-session", "added", "example-added", W13, _undrawn),
    State("week-add-session", "phone-add", "example", f"{W13}?view=calendar&on=5&add=5@16:00", _screen),
    State("week-add-session", "phone-build", "example", f"{W13}?view=calendar&on=5&add=5@16:00&go=build", _screen),
    State("week-add-session", "phone-added", "example-added", f"{W13}?view=calendar&on=5", _no_hint),
    State("week-phone-time-grid", "day", "example", f"{W13}?view=calendar&on=1", _undrawn),
    State("week-phone-time-grid", "lift", "example", f"{W13}?view=calendar&on=2", _held(2, 360)),
    State("week-phone-time-grid", "drag-day", "example", f"{W13}?view=calendar&on=2", _held(3, 375)),
    State("week-phone-time-grid", "drag-refused", "example", f"{W13}?view=calendar&on=2", _held(3, 345)),
    State("week-phone-time-grid", "draft", "example-swim-moved", f"{W13}?view=calendar&on=3", _undrawn),
    State("week-phone-time-grid", "not-kept", "example-not-kept", f"{W13}?view=calendar&on=3", _undrawn),
    State("week-phone", "agenda", "base", W13),
    State("week-phone", "actions", "base", f"{W13}?act=s:bike-2"),
    State("week-phone", "move-day", "base", f"{W13}?move=s:bike-2"),
    State("week-phone", "move-time", "base", f"{W13}?move=s:bike-2&day=3"),
    State("week-phone", "draft", "draft-phone", W13),
    State("week-phone", "draft-review", "draft-phone", f"{W13}?review=1"),
    State("week-review", "default", "review", W13),
    State("week-review", "recovery", "base", "/week/2027-02-15"),
    State("week-review", "no-source", "review-logged", W13),
    State("week-review", "today", "review-today", "/today"),
    State("week", "link", "example-link", f"{W13}?link=garmin:w13-row#link"),
    State("week", "linked", "example-linked", W13),
    State("session", "upcoming", "base", "/session/2027-02-22/bike-2?from=week"),
    State("session", "done", "base", "/session/2027-02-22/swim-2?from=today"),
    State("session", "felt", "felt", "/session/2027-02-22/swim-2?from=today"),
    State("session", "felt-watch", "felt-watch", "/session/2027-02-22/swim-2?from=today"),
    State("session", "long", "base", "/session/2027-02-22/run-1?from=week"),
    State("session", "watch-failed", "base", "/session/2027-02-22/swim-3?from=week"),
    State("session", "commute", "commute", "/session/2027-02-22/run-3?from=week"),
    State("session", "commute-whole", "commute", "/session/2027-02-22/run-4?from=week"),
    State("session", "log", "logged", "/session/2027-02-22/run-3?from=today"),
    State("session", "logged", "logged-run", "/session/2027-02-22/run-3?from=today"),
    State("session", "after-dark", "after-dark", "/session/2027-02-22/run-5?from=week"),
    State("planner-details", "default", "details", f"/week/{W14}/details"),
    State("planner-details", "session", "details", f"/week/{W14}/details", _open_long_run),
    State("planner-details", "missing", "details", f"{W13}/details"),
    State("planner-details", "week-menu", "details", W13, _week_menu),
    State("session", "link", "link", "/session/2027-02-22/swim-1?link=1&from=week#link"),
    State("session", "linked", "linked", "/session/2027-02-22/swim-1?from=week"),
    State("workout", "swim", "workout", "/session/2027-02-22/swim-2?from=today"),
    State("workout", "ride", "workout", "/activity/garmin/w13-hills"),
    State("workout", "ride-point", "workout", "/activity/garmin/w13-hills", _point_at_chart),
    State("workout", "ride-streets", "workout-streets", "/activity/garmin/w13-hills", _streets),
    State("workout", "ride-heart", "workout", "/activity/garmin/w13-hills", _by_heart_rate),
    State("workout", "run-heart", "workout", "/activity/garmin/w12-trail", _by_heart_rate),
    State("season", "default", "base", "/season"),
    State("season", "explain-fitness", "base", "/season", _explain("fitness")),
    State("season", "explain-fatigue", "base", "/season", _explain("fatigue")),
    State("season", "explain-form", "base", "/season", _explain("form")),
    State("season", "course", "course", "/season"),
    State("season", "no-data", "logged", "/season"),
    State("season", "intensity", "intensity", "/season"),
    State("season", "intensity-few", "intensity-few", "/season"),
    State("tune-ups", "settings", "tune-ups", "/settings/race", _add_race),
    State("tune-ups", "season", "tune-ups", "/season"),
    State("tune-ups", "week", "tune-ups", "/week/2027-04-26"),
    State("race-day", "default", "race-day", "/race"),
    State("race-day", "hot", "race-day-hot", "/race"),
    State("race-day", "missing", "race-day-empty", "/race"),
    State("race-day", "edit", "race-day", "/race?edit=checklist"),
    State("race-day", "not-open", "base", "/race"),
    State("nutrition", "default", "nutrition", "/nutrition"),
    State("nutrition", "past-day", "nutrition", "/nutrition?day=2027-02-17"),
    State("nutrition", "not-logged", "nutrition", "/nutrition?day=2027-02-11"),
    State("nutrition", "empty", "no-nutrition", "/nutrition"),
    State("health", "default", "base", "/health"),
    State("health", "metric", "base", "/health/hrv?range=4w"),
    State("health", "readiness", "base", "/health/readiness"),
    State("health", "partial", "partial", "/health"),
    State("health", "gap", "partial", "/health/resting-hr?range=3m"),
    State("health", "no-garmin", "no-sources", "/health"),
    State("health", "aerobic", "aerobic", "/health"),
    State("health", "aerobic-few", "aerobic-few", "/health"),
    State("health", "patterns", "patterns", "/health"),
    State("health", "patterns-few", "patterns-few", "/health"),
    State("settings", "default", "base", "/settings/hours"),
    State("settings", "race", "course", "/settings/race"),
    State("settings", "confirm-delete", "base", "/settings/data/delete"),
    State("settings", "commute", "commute", "/settings/routine#commute"),
    State("settings", "facilities", "facilities", "/settings/facilities?edit=pool"),
    State("settings", "open-water", "open-water", "/settings/facilities"),
    State("settings", "running-limit", "running-limit", "/settings/hours"),
    State("settings", "other-sport", "other-sport", "/settings/activities?edit=club-ride"),
    State("settings", "calendar-off", "base", "/settings/connections/calendar"),
    State("settings", "calendar-on", "calendar", "/settings/connections/calendar"),
    State("settings", "calendar-regenerate", "calendar", "/settings/calendar/regenerate"),
    State("settings", "calendar-turned-off", "base", "/settings/connections/calendar?calendar_off=true"),
    State("settings", "runs-after-dark", "after-dark", "/settings/location"),
    State("navigation", "settings-index", "base", "/settings"),
    State("navigation", "settings-page", "base", "/settings/routine"),
    State("calendars", "week", "example-calendars", W13),
    # The hockey's key (calendars.event_key) is the scenario's calendar, UID and original start.
    State("calendars", "hide", "example-calendars", f"{W13}?act=c:0d3c833833ad9d1f", _calendar_event),
    State("calendars", "hidden", "example-calendar-hidden", W13, _open_hidden),
    State("calendars", "add", "base", "/settings/connections/calendars"),
    State("calendars", "connected", "example-calendar-hidden", "/settings/connections/calendars", _change_calendar),
    State("notifications", "off", "base", "/settings/connections/notifications", _made_up_topic),
    State("notifications", "on", "notify-on", "/settings/connections/notifications"),
    State("notifications", "failing", "notify-failing", "/settings/connections/notifications"),
    State("agents", "off", "base", "/settings/connections/agents"),
    State("agents", "created", "agents-new", "/settings/connections/agents", _new_agent_token),
    State("agents", "on", "agents", "/settings/connections/agents", _agent_address),
    State("agents", "connections", "base", "/settings/connections"),
    State("navigation", "settings-connections", "base", "/settings/connections"),
    State("navigation", "settings-app", "base", "/settings/app"),
    State("navigation", "tab-order", "base", "/today"),
    State("decisions", "week", "decisions", W13),
    State("decisions", "decide", "decisions", f"{W13}?decide=bike-2"),
    State("decisions", "decided", "decided", W13),
    State("decisions", "no-place", "no-place", "/week/2027-03-08?decide=swim-1"),
    State("decisions", "today", "decisions", "/today"),
    State("decisions", "settings", "base", "/settings/app#ask"),
    *[State("setup", f"step-{n}", "setup", f"/setup/{n}") for n in range(1, 8)],
    State("setup", "step-3-running", "setup-running", "/setup/3"),
    State("setup", "step-5-days", "setup-days", "/setup/5"),
    State("setup", "step-5-travel", "setup-travel", "/setup/5"),
    State("setup", "step-6-sport", "setup-sport", "/setup/6"),
    State("setup", "summary", "setup", "/setup/summary", _passwords),
    State("sign-in", "default", "base", "/sign-in"),
    State("sign-in", "wrong-password", "base", "/sign-in", _wrong_password),
    State("sign-in", "sso", "sso", "/sign-in"),
    State("sign-in", "sso-only", "sso-only", "/sign-in"),
    State("sign-in", "sso-failed", "sso", "/sign-in", _sso_unreachable),
    State("sign-in", "sso-off", "sso-off", "/sign-in"),
    State("states", "no-sources", "no-sources", "/today"),
    State("states", "key-expiring", "key-expiring", "/today"),
    State("states", "sync-failing", "sync-failing", "/settings"),
]
SIGNED_OUT = {"sign-in"}


@dataclass(frozen=True)
class Layout:
    """A page no design draws in this state, checked for its layout: every card in its day, none on another.
    One morning or evening of the desktop grid holds at least ``least`` blocks, so the scenario keeps testing a full
    one."""

    name: str
    scenario: str
    path: str
    least: int
    widths: tuple[str, ...] = ("phone", "desktop", "2560")


LAYOUTS = [
    # Monday evening: the strength session and three synced activities that weren't planned, one before the window.
    Layout("week/crowded", "crowded", W13, 4),
]

# Every block in its column of hours (the desktop grid) or card in its day (the phone list): inside it, and clear of
# the others.
CARDS_JS = """(least) => {
  const shown = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
  const name = (e) => (e.querySelector(".when, .time")?.textContent.trim() || "") + " " +
    (e.querySelector(".t, .session-title")?.textContent.trim() || e.textContent.trim().slice(0, 30));
  const problems = [];
  const groups = [[".hg .col", ".ev"], [".days .day", ".session, .blocked, .free-row, .leg-row"]];
  for (const [box, card] of groups) {
    for (const b of [...document.querySelectorAll(box)].filter(shown)) {
      const bb = b.getBoundingClientRect();
      const cards = [...b.querySelectorAll(card)].filter(shown).map((c) => [c, c.getBoundingClientRect()]);
      cards.forEach(([c, r], i) => {
        if (r.top < bb.top - 1 || r.bottom > bb.bottom + 1 || r.left < bb.left - 1 || r.right > bb.right + 1)
          problems.push(`${name(c)} sticks out of its ${box.includes("col") ? "day's hours" : "day"}`);
        for (const [d, q] of cards.slice(i + 1))
          if (r.top < q.bottom - 1 && q.top < r.bottom - 1 && r.left < q.right - 1 && q.left < r.right - 1)
            problems.push(`${name(c)} overlaps ${name(d)}`);
      });
    }
  }
  const cols = [...document.querySelectorAll(".tg .col")].filter(shown);
  if (cols.length) {
    const most = Math.max(...cols.map((c) => c.querySelectorAll(".ev").length));
    if (most < least) problems.push(`the crowded evening holds ${most} blocks, not ${least} or more`);
  }
  return problems;
}"""


def _open(page, url: str) -> None:
    """Go to a state's page; a server error there fails the check instead of being compared as a screenshot."""
    response = page.goto(url)
    if response is None or not response.ok:
        raise SystemExit(f"{url} answered {response.status if response else 'nothing'}, not the page")


def layout_problems(layouts: list[Layout]) -> list[str]:
    """What is wrong with each layout page at each of its widths: a card outside its day or over another."""
    import design_scenario
    import time_machine
    from playwright.sync_api import sync_playwright

    problems = []
    chrome = os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        browser = p.chromium.launch(executable_path=chrome)
        for layout in layouts:
            scenario = design_scenario.SCENARIOS[layout.scenario]
            db = Path(tmp) / f"{layout.scenario}.db"
            with time_machine.travel(scenario.now, tick=False):
                design_scenario.seed(db, layout.scenario)
                with _Server(db) as base:
                    for width in layout.widths:
                        size = WIDTHS[width]
                        context = browser.new_context(
                            viewport={"width": size["width"], "height": size["height"]},
                            locale="en-US",
                            timezone_id=design_scenario.TZ.key,
                        )
                        page = context.new_page()
                        page.goto(f"{base}/sign-in")
                        page.fill("input[name=password]", design_scenario.PASSWORD)
                        page.press("input[name=password]", "Enter")
                        page.wait_for_load_state("networkidle")
                        _open(page, f"{base}{layout.path}")
                        page.evaluate("document.fonts.ready")
                        least = layout.least if width != "phone" else 0
                        # The phone folds the days that are over: open them, so their cards are checked too.
                        page.evaluate("document.querySelectorAll('details.fold').forEach((d) => (d.open = true))")
                        for problem in page.evaluate(CARDS_JS, least):
                            problems.append(f"{layout.name} at {width}: {problem}")
                        context.close()
        browser.close()
    return problems


# parity.json


def load(path: Path = PARITY) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save(data: dict, path: Path = PARITY) -> None:
    """One line per page and per state, so a change shows as a one-line diff."""

    def block(items: dict) -> str:
        lines = [f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in items.items()]
        return "{\n" + ",\n".join(lines) + "\n }"

    head = {k: v for k, v in data.items() if k not in ("pages", "states")}
    parts = [f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in head.items()]
    parts += [f' "pages": {block(data["pages"])}', f' "states": {block(data["states"])}']
    path.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")


def design_states() -> list[str]:
    return [f"{screen}/{state}" for screen, states in design_render.screens().items() for state in states]


def app_pages() -> list[str]:
    """Every GET path the app serves."""
    os.environ.setdefault("TRI_PLANNER_JOBS", "0")
    from tri_planner.web.app import create_app

    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Path(tmp) / "routes.db", run_jobs=False)
        return sorted({r.path for r in app.routes if "GET" in (getattr(r, "methods", None) or ())})


def lint(data: dict) -> list[str]:
    """Problems with parity.json that need no browser."""
    problems = []
    designed = design_states()
    states = data.get("states", {})
    recipes = {s.key for s in STATES}
    for key in designed:
        if key not in states:
            problems.append(f"{key}: a design state with no verdict in parity.json")
    for key, entry in states.items():
        if key not in designed:
            problems.append(f"{key}: a verdict for a state no design draws (add a render first)")
        if entry.get("verdict") not in VERDICTS:
            problems.append(f"{key}: verdict must be one of {', '.join(VERDICTS)}")
        if entry.get("verdict") != "not-built" and key not in recipes:
            problems.append(f"{key}: no way to show it in scripts/design_parity.py STATES (or mark it not-built)")
    for key in recipes - set(designed):
        problems.append(f"{key}: STATES shows a state no design draws")
    pages = data.get("pages", {})
    for path in app_pages():
        if path not in pages:
            problems.append(
                f"{path}: the app serves a page parity.json doesn't map to a designed screen "
                "(design it in docs/design first, or say why it is not a screen)"
            )
        elif pages[path] not in design_render.screens() and not pages[path].startswith("not a screen"):
            problems.append(
                f"{path}: maps to {pages[path]!r}, which is neither a designed screen nor 'not a screen: ...'"
            )
    return problems


# Capture


# The port the designs draw in the calendar link (settings.html, calendar-on: webcal://127.0.0.1:53657/cal/…). The
# app builds the link from the address it is served on, so another port's digits alone moved that state past the
# tolerance on some runs.
DESIGN_PORT = 53657


def _free_port() -> int:
    """The designs' port when it is free, else any free one. Reusable as uvicorn binds it, so the server of the
    scenario before, closed a moment ago, doesn't keep the next one off it."""
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", DESIGN_PORT))
        except OSError:
            s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Server:
    """The app on a free port in a thread of this process, so it shares the frozen clock."""

    def __init__(self, db: Path) -> None:
        import uvicorn

        from tri_planner.web.app import create_app

        app = create_app(
            db,
            run_jobs=False,
            geocode=lambda name: None,
            forecast_fetch=lambda lat, lon: (_ for _ in ()).throw(RuntimeError("no network in the parity check")),
        )
        self.port = _free_port()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        while not self.server.started:
            clock.sleep(0.05)
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *exc) -> None:
        self.server.should_exit = True
        self.thread.join()


def _fit_viewport_to_page(page, size: dict) -> None:
    """Make the viewport as tall as the page before the full-page capture, so it compares like the renders.

    The phone tab bar is sticky at the bottom of the screen. In the renders it sits after the content, at the end of
    the page; in a full-page capture of a page taller than the screen, Chromium leaves it where the first screen
    ends, over the middle of the page. With the viewport as tall as the page, the bar sits at the end, as drawn.
    """
    height = page.evaluate("Math.ceil(document.documentElement.scrollHeight)")
    if height > size["height"]:
        page.set_viewport_size({"width": size["width"], "height": height})


# The page's own width, not window.innerWidth: on an emulated phone the browser widens the layout viewport to the
# content, so innerWidth grows with the overflow and never shows it.
PAGE_WIDTH = "Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0)"


def capture(states: list[State], out: Path, overflows: dict[str, int] | None = None) -> dict[str, Path]:
    """Screenshots of every state in every variant: {"<screen>/<state>/<variant>": path}.

    A page wider than its screen (it scrolls sideways) goes in ``overflows`` with its width in px."""
    import design_scenario
    import time_machine
    from playwright.sync_api import sync_playwright

    shots = {}
    by_scenario: dict[str, list[State]] = {}
    for s in states:
        by_scenario.setdefault(s.scenario, []).append(s)
    chrome = os.environ.get("TRI_PLANNER_DESIGN_CHROME") or None
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        browser = p.chromium.launch(executable_path=chrome)
        for name, group in by_scenario.items():
            scenario = design_scenario.SCENARIOS[name]
            db = Path(tmp) / f"{name}.db"
            with time_machine.travel(scenario.now, tick=False), patch.dict(os.environ, scenario.env):
                design_scenario.seed(db, name)
                with _Server(db) as base:
                    for width, size in WIDTHS.items():
                        at_width = [s for s in group if width in s.widths]
                        if not at_width:
                            continue
                        for appearance in APPEARANCES:
                            context = browser.new_context(
                                viewport={"width": size["width"], "height": size["height"]},
                                device_scale_factor=size["scale"],
                                color_scheme=appearance,
                                reduced_motion="reduce",
                                locale="en-US",
                                timezone_id=design_scenario.TZ.key,
                            )
                            context.route("https://tiles.invalid/**", _invented_tile)
                            page = context.new_page()
                            signed_in = False
                            for s in at_width:
                                if s.screen not in SIGNED_OUT and scenario.set_up and not signed_in:
                                    page.goto(f"{base}/sign-in")
                                    page.fill("input[name=password]", design_scenario.PASSWORD)
                                    page.press("input[name=password]", "Enter")
                                    page.wait_for_load_state("networkidle")
                                    signed_in = True
                                if s.screen in SIGNED_OUT and signed_in:
                                    context.clear_cookies()
                                    signed_in = False
                                page.set_viewport_size({"width": size["width"], "height": size["height"]})
                                _open(page, f"{base}{s.path}")
                                if s.action:
                                    s.action(page)
                                page.evaluate("document.fonts.ready")
                                wide = page.evaluate(PAGE_WIDTH)
                                if overflows is not None and wide > size["width"]:
                                    overflows[f"{s.key}/{width}-{appearance}"] = wide
                                _fit_viewport_to_page(page, size)
                                path = out / s.screen / f"{s.state}-{width}-{appearance}-app.png"
                                path.parent.mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=path, full_page=True, animations="disabled")
                                shots[f"{s.key}/{width}-{appearance}"] = path
                                print(f"captured {s.key} {width}-{appearance}", file=sys.stderr)
                            context.close()
        browser.close()
    return shots


# Compare


def difference(design: Path, app: Path, side_by_side: Path | None = None) -> float:
    """The share of pixels (0 to 1) that clearly differ, after padding both to the same size."""
    from PIL import Image, ImageChops, ImageFilter

    a = Image.open(design).convert("RGB")
    b = Image.open(app).convert("RGB")
    size = (max(a.width, b.width), max(a.height, b.height))

    def padded(img):
        canvas = Image.new("RGB", size, img.getpixel((0, img.height - 1)))
        canvas.paste(img, (0, 0))
        return canvas.filter(ImageFilter.BoxBlur(1))

    pa, pb = padded(a), padded(b)
    diff = ImageChops.difference(pa, pb)
    r, g, bl = diff.split()
    strongest = ImageChops.lighter(ImageChops.lighter(r, g), bl)
    mask = strongest.point(lambda v: 255 if v > PIXEL_THRESHOLD else 0)
    changed = mask.histogram()[255]
    if side_by_side is not None:
        _side_by_side(pa, pb, mask, side_by_side)
    return changed / (size[0] * size[1])


def _side_by_side(design, app, mask, path: Path) -> None:
    from PIL import Image

    tint = Image.new("RGB", design.size, (230, 30, 60))
    faded = Image.blend(design, Image.new("RGB", design.size, (255, 255, 255)), 0.7)
    overlay = Image.composite(tint, faded, mask)
    gap = 16
    sheet = Image.new("RGB", (design.width * 3 + gap * 2, design.height), (128, 128, 128))
    for i, img in enumerate((design, app, overlay)):
        sheet.paste(img, (i * (design.width + gap), 0))
    if sheet.width > 1800:
        sheet = sheet.resize((1800, round(sheet.height * 1800 / sheet.width)))
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path, quality=80, optimize=True)


def measure(states: list[State], out: Path, overflows: dict[str, int] | None = None) -> dict[str, dict[str, float]]:
    """{"<screen>/<state>": {"phone-light": difference in %, ...}}; a page wider than its screen goes in
    ``overflows`` ({"<screen>/<state>/<variant>": its width in px})."""
    shots = capture(states, out, overflows)
    results: dict[str, dict[str, float]] = {}
    for s in states:
        for variant in s.variants:
            width, appearance = variant.split("-")
            app = shots[f"{s.key}/{variant}"]
            render = design_render.render_path(s.screen, s.state, width, appearance)
            side = out / s.screen / f"{s.state}-{variant}-compare.jpg"
            results.setdefault(s.key, {})[variant] = round(100 * difference(render, app, side), 2)
    return results


def verdict(diffs: dict[str, float], tolerance: float, too_wide: bool = False) -> str:
    """A page wider than its screen never matches, even when its design is as wide."""
    return "matches" if max(diffs.values()) <= tolerance and not too_wide else "deviates"


def _too_wide(key: str, overflows: dict[str, int]) -> list[str]:
    return [
        f"{variant.rsplit('/', 1)[1]} is {px} px wide"
        for variant, px in overflows.items()
        if variant.startswith(f"{key}/")
    ]


# Check and update


def base_parity(ref: str) -> dict:
    """parity.json on the base branch; this branch's when the base has none yet."""
    if Path(ref).exists():
        return load(Path(ref))
    shown = subprocess.run(
        ["git", "show", f"{ref}:docs/design/parity.json"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return json.loads(shown.stdout) if shown.returncode == 0 else load()


def check(
    data: dict,
    base: dict,
    results: dict[str, dict[str, float]],
    no_new_accepted: bool,
    overflows: dict[str, int] | None = None,
) -> tuple[list[str], str]:
    """Failures, and a markdown summary. Any page wider than its screen (it scrolls sideways) fails, whatever its
    verdict: a design drawn as wide would otherwise let it match."""
    overflows = overflows or {}
    tolerance = data["tolerance_percent"]
    failures = []
    rows = []
    for key, entry in data["states"].items():
        was = base.get("states", {}).get(key, {})
        guarded = was.get("verdict") in ("matches", "accepted")
        diffs = results.get(key)
        if diffs is None:
            rows.append((key, entry["verdict"], "not captured", ""))
            continue
        worst = max(diffs.values())
        limit = tolerance
        if was.get("verdict") == "accepted":
            limit = max(was.get("difference", {}).values(), default=0) + tolerance
        status = "ok"
        if guarded and worst > limit:
            status = "**regressed**"
            failures.append(f"{key}: matched its design on the base branch, now {worst}% differs (limit {limit}%)")
        elif not guarded and worst <= tolerance:
            status = "now matches: run `update` to guard it"
        elif not guarded and max(entry.get("difference", {}).values(), default=0) > worst + 1:
            status = f"closer than recorded ({max(entry['difference'].values())}%)"
        if wide := _too_wide(key, overflows):
            status = "**wider than the screen**"
            failures.append(f"{key}: the page scrolls sideways ({', '.join(wide)})")
        rows.append((key, was.get("verdict", "new"), f"{worst}%", status))
        if no_new_accepted and entry["verdict"] == "accepted" and was.get("verdict") != "accepted":
            failures.append(f"{key}: only the owner can accept a deviation")
    guarded_count = sum(1 for _, v, _, _ in rows if v in ("matches", "accepted"))
    notable = [r for r in rows if r[3] not in ("ok", "")]
    table = ["| Screen and state | On the base branch | Largest difference | |", "| --- | --- | --- | --- |"]
    lines = [
        "### Design parity",
        "",
        "**Failed:**" if failures else f"Passed: the {guarded_count} screen states that match their design still do.",
        *[f"- {f}" for f in failures],
        "",
        *([*table, *[f"| {k} | {v} | {d} | {s} |" for k, v, d, s in notable], ""] if notable else []),
        "<details><summary>Every state</summary>",
        "",
        *table,
        *[f"| {k} | {v} | {d} | {s} |" for k, v, d, s in rows],
        "",
        "</details>",
        "",
        f"Tolerance {tolerance}% of pixels. The side-by-side images (design, app, difference) are in the "
        "`design-parity` artifact.",
    ]
    return failures, "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "update", "lint"))
    parser.add_argument("--only", nargs="*", default=[], help="screens or screen/state keys")
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "design-parity")
    parser.add_argument("--base", default="origin/master", help="git ref or file with the base parity.json")
    parser.add_argument("--no-new-accepted", action="store_true", help="fail when this change accepts a deviation")
    args = parser.parse_args()

    data = load()
    problems = lint(data)
    if args.command == "lint" or problems:
        print("\n".join(problems) or "parity.json covers every design state and page.", file=sys.stderr)
        return 1 if problems else 0

    wanted = [
        s
        for s in STATES
        if data["states"][s.key]["verdict"] != "not-built"
        and (not args.only or s.screen in args.only or s.key in args.only)
    ]
    args.out.mkdir(parents=True, exist_ok=True)
    overflows: dict[str, int] = {}
    results = measure(wanted, args.out, overflows)
    (args.out / "results.json").write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")

    if args.command == "update":
        for key, diffs in results.items():
            entry = data["states"][key]
            entry["difference"] = diffs
            if entry["verdict"] != "accepted":
                entry["verdict"] = verdict(diffs, data["tolerance_percent"], bool(_too_wide(key, overflows)))
        save(data)
        print(f"Updated {PARITY.relative_to(ROOT)} for {len(results)} states.", file=sys.stderr)
        for variant, px in overflows.items():
            print(f"Wider than the screen: {variant} is {px} px wide", file=sys.stderr)
        return 0

    failures, summary = check(data, base_parity(args.base), results, args.no_new_accepted, overflows)
    layouts = [lay for lay in LAYOUTS if not args.only or lay.name.split("/")[0] in args.only or lay.name in args.only]
    broken = layout_problems(layouts)
    if broken:
        failures += broken
        summary += "\n**Layout:**\n" + "".join(f"- {b}\n" for b in broken)
    elif layouts:
        names = ", ".join(lay.name for lay in layouts)
        summary += f"\nLayout: every card in its window, none over another ({names}).\n"
    (args.out / "summary.md").write_text(summary, encoding="utf-8")
    print(summary)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
