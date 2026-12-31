"""Add a session on top of the plan (docs/design/screens/week-add-session.html), in every engine: free time on the
calendar opens the dialog at the time pointed at, the builder draws only the dialog again, and Add session puts the
session on the week without moving the plan. What is pressed, picked or typed while the dialog is being drawn again
counts all the same (`dialog` holds its answers back)."""

import re
from datetime import date

import pytest
from conftest import MONDAY
from playwright.sync_api import expect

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

    def give(self, drawn: bool = True) -> None:
        """The oldest held answer, until the dialog is drawn anew; or, where it isn't yet, a moment to do so."""
        self.page.evaluate("document.querySelector('#sheet.add-layer')?.setAttribute('data-before', '')")
        route = self.held.pop(0)
        with self.page.expect_response(route.request.url) as got:
            route.continue_()
        got.value.finished()
        if drawn:
            self.page.locator("#sheet.add-layer:not([data-before])").wait_for()
        else:
            self.page.wait_for_timeout(150)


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
    answers.give(drawn=False)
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
    answers.give(drawn=False)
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
        answers.held.pop(0).continue_()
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
    answers.give(drawn=False)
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
    with page.expect_response(late.request.url) as got:
        late.continue_()
    got.value.finished()
    page.wait_for_timeout(150)
    assert options.nth(0).locator("input").is_checked()
    assert cancel.evaluate("el => el === document.activeElement")


def test_a_dialog_closed_meanwhile_stays_closed(dialog, target):
    if target.device == "desktop":
        pytest.skip("Cancel loads the week there")
    page, sheet, answers, _ = dialog
    sheet.locator("label.opt", has_text="Easy run with strides").click()
    answers.wait(1)
    sheet.locator("a[data-close]").click()
    answers.give(drawn=False)
    assert sheet.count() == 0 and "add=" not in page.url


@pytest.mark.parametrize("old", ["held", "failed"])
def test_a_dialog_opened_after_one_closed_mid_way_adds(dialog, target, fresh, old):
    if not target.phone:
        pytest.skip("the page loads again there")
    page, sheet, answers, point = dialog
    sheet.get_by_role("button", name="15 minutes shorter").click()
    answers.wait(1)
    sheet.locator("a[data-close]").click()
    if old == "failed":
        answers.held.pop(0).abort()
    page.unroute_all(behavior="ignoreErrors")
    y = point["y"] - page.evaluate(SCROLL_TO, point["y"])
    page.touchscreen.tap(point["x"], y)
    sheet.locator(".sheet").wait_for()
    with page.expect_navigation():
        sheet.locator(".sh-foot button.btn-primary").click()
    (added,) = fresh.store.edits(WEEK).added
    assert added.minutes == 45


def test_the_sport_already_on_changes_nothing_picked(dialog, fresh):
    page, sheet, answers, _ = dialog
    sheet.get_by_role("button", name="Run", exact=True).click()
    answers.wait(1)
    sheet.locator("label.opt", has_text="Easy run with strides").click()
    sheet.locator(".sh-foot button.btn-primary").click()
    with page.expect_navigation():
        answers.held.pop(0).continue_()
    (added,) = fresh.store.edits(WEEK).added
    assert added.name == "Easy run with strides"


def test_a_workout_not_offered_any_more_is_not_swapped_for_another(dialog, fresh):
    page, sheet, answers, _ = dialog
    shorter = sheet.get_by_role("button", name="15 minutes shorter")
    shorter.click()
    answers.wait(1)
    answers.give()
    shorter.click()
    answers.wait(2)
    names = sheet.locator("input[name=workout]").evaluate_all("(all) => all.map((x) => x.value)")
    sheet.locator("label.opt").last.click()
    sheet.locator(".sh-foot button.btn-primary").click()
    answers.give()
    left = sheet.locator("input[name=workout]").evaluate_all("(all) => all.map((x) => x.value)")
    assert names[-1] not in left, "a workout that needs more than 15 minutes"
    page.wait_for_timeout(300)
    assert fresh.store.edits(WEEK).added == [] and sheet.locator(".when-hint").count() == 1


def test_an_open_list_of_zones_stays_open(dialog, target):
    if target.engine != "chromium":
        pytest.skip("only Chromium says whether a list is open")
    page, sheet, answers, _ = dialog
    sheet.locator("button.opt.own").click()
    answers.wait(1)
    answers.give()
    sheet.get_by_role("button", name="One repeat more").click()
    answers.wait(2)
    zone = sheet.locator("select[name=z]").first
    zone.focus()
    page.keyboard.press("Space")
    assert zone.evaluate("(el) => el.matches(':open')")
    answers.give(drawn=False)
    page.wait_for_timeout(700)
    assert zone.evaluate("(el) => el.matches(':open')")
    page.keyboard.press("Escape")
    expect(sheet.locator(".reps .value")).to_contain_text("5")


def test_focus_follows_a_choice_and_the_tab_key(dialog):
    page, sheet, answers, _ = dialog
    sheet.get_by_role("button", name="15 minutes shorter").click()
    answers.wait(1)
    picked = sheet.locator("label.opt input").nth(1)
    picked.click()
    answers.give()
    answers.wait(2)
    answers.give()
    expect(sheet.locator("label.opt input").nth(1)).to_be_focused()
    sheet.locator("button.opt.own").click()
    answers.wait(3)
    answers.give()
    sheet.get_by_role("button", name="One repeat more").click()
    answers.wait(4)
    sheet.locator("input[name=a]").first.fill("7")
    answers.give(drawn=False)
    page.keyboard.press("Tab")
    answers.wait(5)
    expect(sheet.locator("select[name=z]").first).to_be_focused()
    answers.give()
    expect(sheet.locator("select[name=z]").first).to_be_focused()
    expect(sheet.locator("input[name=a]").first).to_have_value("7")


def test_cancel_takes_a_waiting_add_along(dialog, fresh, target):
    page, sheet, answers, _ = dialog
    sheet.get_by_role("button", name="15 minutes shorter").click()
    answers.wait(1)
    sheet.locator(".sh-foot button.btn-primary").click()
    if target.phone:
        sheet.locator("a[data-close]").click()
    else:  # the week is slow to come back: the dialog is still there when its answer comes
        page.evaluate("addEventListener('click', (e) => e.preventDefault())")
        sheet.locator("a[data-close]").click()
    answers.give(drawn=False)
    page.wait_for_timeout(300)
    assert fresh.store.edits(WEEK).added == []


def test_a_workout_of_the_sport_before_is_not_swapped_for_another(dialog, fresh):
    page, sheet, answers, _ = dialog
    sheet.get_by_role("button", name="15 minutes shorter").click()
    answers.wait(1)
    sheet.get_by_role("button", name="Bike", exact=True).click()
    sheet.locator("label.opt", has_text="Easy run with strides").click()
    sheet.locator(".sh-foot button.btn-primary").click()
    answers.give()
    answers.wait(2)
    answers.give()
    page.wait_for_timeout(300)
    assert fresh.store.edits(WEEK).added == [] and sheet.locator("input[name=sport]").input_value() == "bike"
    # The dialog now says what there is: pressed again, it is added.
    with page.expect_navigation():
        sheet.locator(".sh-foot button.btn-primary").click()
    (added,) = fresh.store.edits(WEEK).added
    assert (added.sport.value, added.minutes) == ("bike", 30)


def test_escape_takes_a_waiting_add_along(dialog, fresh, target):
    page, sheet, answers, point = dialog
    # The dialog as the page's own, on a phone too, and the week slow to come back.
    page.goto(f"{fresh.base}/week/{MONDAY}?view=calendar&add={point['day']}@{clock(point['at'])}&on={point['day']}")
    sheet.get_by_role("button", name="15 minutes shorter").click()
    answers.wait(1)
    sheet.locator(".sh-foot button.btn-primary").click()
    slow = []
    week = re.compile(rf"/week/{MONDAY}(\?(?!.*add=).*)?$")
    page.route(week, lambda route: slow.append(route) if route.request.method == "GET" else route.continue_())
    page.keyboard.press("Escape")
    answers.held.pop(0).continue_()
    page.wait_for_timeout(1000)
    assert slow and fresh.store.edits(WEEK).added == []
    for route in slow:
        route.continue_()
