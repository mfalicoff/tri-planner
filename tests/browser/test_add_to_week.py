"""Add a session on top of the plan (docs/design/screens/week-add-session.html), in every engine: free time on the
calendar opens the dialog at the time pointed at, the builder draws only the dialog again, and Add session puts the
session on the week without moving the plan. What is pressed, picked or typed while the dialog is being drawn again
counts all the same (`dialog` holds its answers back)."""

import re
from datetime import date

import pytest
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


class Answers:
    """The dialog's own requests, each answered when the test says so."""

    def __init__(self, page):
        self.page, self.held, self.asked = page, [], []
        page.route(re.compile(r"/week/[^/?]+\?.*add="), self.hold)

    def hold(self, route):
        if route.request.resource_type != "fetch":
            route.continue_()
            return
        self.held.append(route)
        self.asked.append(route.request.url)

    def wait(self, count: int) -> None:
        """Until the dialog has asked for this many in all."""
        for _ in range(100):
            if len(self.asked) >= count:
                break
            self.page.wait_for_timeout(50)
        assert len(self.asked) == count

    def give(self) -> None:
        """The oldest held answer, with time for the script to have drawn it."""
        route = self.held.pop(0)
        with self.page.expect_response(route.request.url) as got:
            route.continue_()
        got.value.finished()
        self.page.wait_for_timeout(100)


@pytest.fixture
def dialog(own_page, target, fresh):
    """The dialog, opened on free time, its later answers held back; marked, to tell one drawn anew."""
    point = open_on_free_time(own_page, fresh.base, target.device != "desktop")
    own_page.wait_for_load_state("networkidle")
    answers = Answers(own_page)
    return own_page, own_page.locator("#sheet.add-layer"), answers, point


def middle(locator) -> tuple[float, float]:
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


@pytest.mark.parametrize("by", ["pointer", "key"])
def test_a_button_held_down_while_the_dialog_is_drawn_again_still_works(dialog, by):
    page, sheet, answers, _ = dialog
    sheet.locator("label.opt", has_text="Easy run with strides").click()
    answers.wait(1)
    own = sheet.locator("button.opt.own")
    if by == "key":
        own.focus()
        page.keyboard.down(" ")
    else:
        page.mouse.move(*middle(own))
        page.mouse.down()
    answers.give()
    if by == "key":
        page.keyboard.up(" ")
    else:
        page.mouse.up()
    answers.wait(2)
    assert "go=build" in answers.asked[1] and "strides" in answers.asked[1]
    answers.give()
    sheet.locator(".steps").wait_for()


def test_a_finger_down_while_the_dialog_is_drawn_again_still_presses(dialog, target):
    if target.device == "desktop" or target.engine != "chromium":
        pytest.skip("only Chromium's touches can be scripted")
    page, sheet, answers, _ = dialog
    sheet.locator("label.opt", has_text="Easy run with strides").tap()
    answers.wait(1)
    x, y = middle(sheet.locator("button.opt.own"))
    touch = page.context.new_cdp_session(page)
    touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    answers.give()
    touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    answers.wait(2)
    assert "go=build" in answers.asked[1]
    answers.give()
    sheet.locator(".steps").wait_for()


def test_quick_presses_all_count(dialog, fresh):
    page, sheet, answers, point = dialog
    shorter = sheet.get_by_role("button", name="15 minutes shorter")
    shorter.click()
    shorter.click()
    sheet.get_by_role("button", name="Bike", exact=True).click()
    answers.wait(1)
    for count in (2, 3):
        answers.give()
        answers.wait(count)
    answers.give()
    assert sheet.locator("input[name=sport]").input_value() == "bike"
    assert sheet.locator("input[name=minutes]").input_value() == str(max(45 - 30, 15))


def test_add_session_after_a_press_adds_what_was_pressed(dialog, fresh):
    page, sheet, answers, point = dialog
    sheet.get_by_role("button", name="15 minutes shorter").click()
    answers.wait(1)
    sheet.locator("label.opt", has_text="Easy run with strides").click()
    sheet.locator(".sh-foot button.btn-primary").click()
    assert fresh.store.edits(WEEK).added == []
    with page.expect_navigation():
        answers.give()
    (added,) = fresh.store.edits(WEEK).added
    assert (added.weekday, added.minutes, added.name) == (point["day"], 30, "Easy run with strides")


def test_what_is_typed_while_the_dialog_is_drawn_again_stays(dialog):
    page, sheet, answers, _ = dialog
    sheet.locator("button.opt.own").click()
    answers.wait(1)
    answers.give()
    sheet.get_by_role("button", name="One repeat more").click()
    answers.wait(2)
    first = sheet.locator("input[name=a]").first
    first.fill("7")
    answers.give()
    assert first.input_value() == "7" and first.evaluate("el => el === document.activeElement")
    page.keyboard.press("Enter")
    answers.wait(3)
    assert "a=7" in answers.asked[2] and "n=5" in answers.asked[2]
    answers.give()
    assert first.input_value() == "7" and "5" in sheet.locator(".reps .value").inner_text()


def test_a_step_removed_takes_only_the_presses_on_it_along(dialog):
    page, sheet, answers, _ = dialog
    sheet.locator("button.opt.own").click()
    answers.wait(1)
    answers.give()
    before = sheet.locator("ol.steps > li").count()
    remove = sheet.get_by_role("button", name=re.compile("^Remove")).first
    remove.click()
    remove.click()
    sheet.get_by_role("button", name="One repeat more").click()
    answers.wait(2)
    answers.give()
    answers.wait(3)
    assert "go=n%3A0%3A1" in answers.asked[2]
    answers.give()
    assert sheet.locator("ol.steps > li").count() == before - 1
    assert "5" in sheet.locator(".reps .value").inner_text()


def test_the_last_choice_wins_and_focus_stays_where_it_went(dialog):
    page, sheet, answers, _ = dialog
    options = sheet.locator("label.opt")
    options.nth(1).click()
    options.nth(0).click()
    answers.wait(2)
    cancel = sheet.locator("a[data-close]")
    cancel.focus()
    late = answers.held.pop(0)
    answers.give()
    late.continue_()
    page.wait_for_timeout(200)
    assert options.nth(0).locator("input").is_checked()
    assert cancel.evaluate("el => el === document.activeElement")


def test_a_dialog_closed_meanwhile_stays_closed(dialog, target):
    if target.device == "desktop":
        pytest.skip("Cancel loads the week there")
    page, sheet, answers, _ = dialog
    sheet.locator("label.opt", has_text="Easy run with strides").click()
    answers.wait(1)
    sheet.locator("a[data-close]").click()
    answers.give()
    page.wait_for_timeout(200)
    assert sheet.count() == 0 and "add=" not in page.url
