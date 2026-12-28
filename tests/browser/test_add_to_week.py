"""Add a session on top of the plan (docs/design/screens/week-add-session.html), in every engine: free time on the
calendar opens the dialog at the time pointed at, the builder draws only the dialog again, and Add session puts the
session on the week without moving the plan."""

from datetime import date

from conftest import MONDAY

WEEK = date.fromisoformat(MONDAY)

# A point in a free stretch of a day ahead that the grid shows: the column, and where in it.
FREE_POINT = """() => {
  for (const col of document.querySelectorAll(".hg .col[data-free]")) {
    const box = col.getBoundingClientRect();
    if (!box.width || !box.height) continue;
    const band = col.closest(".band"), from = +band.dataset.from, to = +band.dataset.to;
    for (const span of col.dataset.free.split(" ")) {
      const [a, b] = span.split("-").map(Number);
      // Well inside the stretch: a tap near its edge can land on what is beside it (a folded hour's bar).
      const first = Math.ceil(a / 15) * 15;
      const at = b - first >= 120 ? first + 30 : first;
      if (b - at < 45 || at < from || at + 45 > to) continue;
      const y = box.top + ((at + 7 - from) / (to - from)) * box.height + scrollY;
      return { day: +col.dataset.day, at, x: box.left + box.width / 2, y };
    }
  }
  return null;
}"""


def open_on_free_time(page, base: str, phone: bool) -> dict:
    """The dialog, opened by a click (a tap) on free time; the day and minute it was opened at."""
    page.goto(f"{base}/week/{MONDAY}?view=calendar" + ("&on=4" if phone else ""))
    point = page.evaluate(FREE_POINT)
    assert point, "the seeded week has free time ahead"
    page.evaluate("y => scrollTo(0, y - innerHeight / 2)", point["y"])
    y = point["y"] - page.evaluate("scrollY")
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
