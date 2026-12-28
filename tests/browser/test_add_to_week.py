"""Add a session on top of the plan (docs/design/screens/week-add-session.html), in every engine: free time on the
calendar opens the dialog at the time pointed at, the builder draws only the dialog again, and Add session puts the
session on the week without moving the plan."""

from datetime import date

from conftest import MONDAY

WEEK = date.fromisoformat(MONDAY)

# The points in the free stretches of the days ahead that the grid shows: the column's day, the quarter hour, and
# where it is on the page. Those furthest inside their stretch come first: WebKit gives a tap a few pixels from a
# session to the session, and where the sessions are differs between solves.
FREE_POINTS = """() => {
  const out = [];
  for (const col of document.querySelectorAll(".hg .col[data-free]")) {
    const box = col.getBoundingClientRect();
    if (!box.width || !box.height || box.left < 0 || box.right > innerWidth + 1) continue;
    const band = col.closest(".band"), from = +band.dataset.from, to = +band.dataset.to;
    for (const span of col.dataset.free.split(" ")) {
      const [a, b] = span.split("-").map(Number);
      // Up to half an hour in, with room for the 45 minutes a session takes.
      const first = Math.ceil(a / 15) * 15;
      const inside = Math.min(30, Math.floor((b - first - 45) / 15) * 15);
      const at = first + inside;
      if (inside < 0 || at < from || at + 45 > to) continue;
      const y = box.top + ((at + 7 - from) / (to - from)) * box.height + scrollY;
      out.push({ day: +col.dataset.day, at, inside, x: box.left + box.width / 2, y });
    }
  }
  return out.sort((p, q) => q.inside - p.inside);
}"""

# Bring a height of the page to the middle of the screen, at once, and say where the page then is: a scroll still
# under way would move the point from under the tap.
SCROLL_TO = """async (y) => {
  scrollTo({ top: y - innerHeight / 2, behavior: "instant" });
  let last = -1;
  while (last !== scrollY) {
    last = scrollY;
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
  }
  return scrollY;
}"""

# Whether a point of the screen is the free time of a day's column itself: nothing of the page is over it.
IS_FREE = """([x, y]) => {
  const el = document.elementFromPoint(x, y);
  return !!el && !!el.closest(".hg .col[data-free]") && !el.closest(".ev, .busy, a, button, summary");
}"""


def open_on_free_time(page, base: str, phone: bool) -> dict:
    """The dialog, opened by a click (a tap) on free time; the day and minute it was opened at."""
    page.goto(f"{base}/week/{MONDAY}?view=calendar" + ("&on=4" if phone else ""))
    page.wait_for_load_state("networkidle")
    for point in page.evaluate(FREE_POINTS):
        y = point["y"] - page.evaluate(SCROLL_TO, point["y"])
        if page.evaluate(IS_FREE, [point["x"], y]):
            break
    else:
        raise AssertionError("the seeded week has free time ahead that the screen shows")
    if phone:
        page.touchscreen.tap(point["x"], y)
    else:
        page.mouse.move(point["x"], y)
        page.locator(".hg .slot").wait_for()
        page.mouse.click(point["x"], y)
    page.locator("#sheet.add-layer .sheet").wait_for()
    return point


def clock(minute: int) -> str:
    return f"{minute // 60}:{minute % 60:02d}"


def test_free_time_on_the_calendar_opens_the_dialog_and_the_session_is_added(target, fresh, own_page):
    page = own_page
    before = fresh.store.schedule(WEEK)
    point = open_on_free_time(page, fresh.base, target.device != "desktop")
    sheet = page.locator("#sheet.add-layer")
    assert sheet.get_attribute("data-at") == str(point["at"])
    assert clock(point["at"]) in sheet.locator(".when").inner_text()
    # Another workout, then the builder and back: only the dialog is drawn again.
    sheet.locator("label.opt", has_text="Easy run with strides").click()
    page.locator('#sheet.add-layer input[value="Easy run with strides"]:checked').wait_for(state="attached")
    page.locator("#sheet.add-layer button.opt.own").click()
    page.locator("#sheet.add-layer .steps").wait_for()
    assert "Build your own run" in page.locator("#sheet.add-layer h2").inner_text()
    page.locator("#sheet.add-layer a.back").click()
    page.locator("#sheet.add-layer .opts").wait_for()
    with page.expect_navigation():
        page.locator("#sheet.add-layer .sh-foot button.btn-primary").click()
    (added,) = fresh.store.edits(WEEK).added
    start = added.start.hour * 60 + added.start.minute
    assert (added.weekday, start, added.minutes) == (point["day"], point["at"], 45)
    assert fresh.store.schedule(WEEK).placements == before.placements
    page.locator(".ev.is-added").filter(visible=True).first.wait_for()
