"""Edit times on the Week page (docs/design/screens/hours-drag.html), in every engine, on a desktop and a phone: a
window's edge dragged by its grip and saved, the same edge moved with the arrow keys, a new window drawn, and the
page working from its fields alone. The week re-plans with the new times."""

from datetime import date

from conftest import MONDAY
from test_flows import go

WEEK = date.fromisoformat(MONDAY)
THURSDAY = 3
GRID = ".hg.editing"


def minute(text: str) -> int:
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def open_times(page, base: str, kind: str = "windows", day: int = THURSDAY) -> None:
    page.goto(f"{base}/week/{MONDAY}?times={kind}&day={day}")
    page.locator(f"{GRID} .grip").filter(visible=True).first.wait_for()


def point(page, day: int, at: int) -> dict:
    """Where a minute of a day is on the grid that shows."""
    return page.evaluate(
        """([day, minute]) => {
          const cols = [...document.querySelectorAll(`.hg.editing .col[data-day="${day}"]`)];
          const col = cols.find((c) => c.getClientRects().length);
          const [band, r] = [col.closest(".band"), col.getBoundingClientRect()];
          const px = r.height / (band.dataset.to - band.dataset.from);
          return { x: r.left + r.width / 2, y: r.top + (minute - band.dataset.from) * px };
        }""",
        [day, at],
    )


def field(page, name: str):
    return page.locator(f'#times-form [name="{name}"]')


def drag_to(page, day: int, to: int, value) -> None:
    """Move the pointer, already down, until the field being set holds the minute asked for (the bar above the grid
    gains a line with the first change, and the grid moves under the pointer)."""
    for _ in range(8):
        at = point(page, day, to)
        page.mouse.move(at["x"], at["y"], steps=4)
        page.wait_for_timeout(50)
        if minute(value()) == to:
            return
    raise AssertionError(f"the drag never reached {to // 60}:{to % 60:02d}: {value()}")


def save(page) -> None:
    go(page, page.locator('button[name="save"]').filter(visible=True).first)


def test_a_windows_edge_is_dragged_and_saved(target, own_page, fresh, capture):
    page = own_page
    open_times(page, fresh.base)
    end = field(page, f"w{THURSDAY}_0_end")
    was = minute(end.input_value())
    grip = page.locator(f'{GRID} .col[data-day="{THURSDAY}"] > .grip[data-edge="end"]').filter(visible=True).first
    grip.scroll_into_view_if_needed()
    box = grip.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    drag_to(page, THURSDAY, was - 30, end.input_value)
    capture(page, "dragging", whole=False)
    page.mouse.up()
    assert minute(end.input_value()) == was - 30, "the drag is in the field, in 15-minute steps"
    assert page.locator("#times-count, #times-count-phone").filter(visible=True).first.inner_text() == "1 day changed"
    assert fresh.store.edits(WEEK).windows == {}, "nothing is stored until Save"
    save(page)
    windows = fresh.store.edits(WEEK).windows
    assert list(windows) == [THURSDAY] and minute(f"{windows[THURSDAY][0].end:%H:%M}") == was - 30
    assert page.locator("#times-form").count() == 0, "the week is back, re-planned"


def test_a_window_is_drawn_in_an_empty_time(target, own_page, fresh, capture):
    if target.phone:
        return  # under a finger a new window is drawn after a hold; with a pointer the press draws at once
    page = own_page
    open_times(page, fresh.base)
    usual = fresh.store.settings().windows(THURSDAY)
    free = max(minute(f"{w.end:%H:%M}") for w in usual if w.end.hour < 16) + 60
    page.evaluate("(y) => window.scrollBy(0, y - 300)", point(page, THURSDAY, free)["y"])
    at = point(page, THURSDAY, free)
    page.mouse.move(at["x"] - 30, at["y"] + 1)
    page.mouse.down()
    rows = page.locator(f'.tm-day[data-kind="windows"][data-day="{THURSDAY}"] .tm[data-new]')
    for _ in range(8):
        to = point(page, THURSDAY, free + 60)
        page.mouse.move(to["x"] - 30, to["y"], steps=4)
        page.wait_for_timeout(50)
        if rows.count() and minute(rows.locator('[name$="_end"]').input_value()) == free + 60:
            break
    capture(page, "drawing", whole=False)
    page.mouse.up()
    assert minute(rows.locator('[name$="_start"]').input_value()) == free
    assert minute(rows.locator('[name$="_end"]').input_value()) == free + 60
    save(page)
    saved = fresh.store.edits(WEEK).windows[THURSDAY]
    assert len(saved) == len(usual) + 1 and any(minute(f"{w.start:%H:%M}") == free for w in saved)


def test_an_edge_is_a_slider_for_the_keyboard(target, own_page, fresh, capture):
    page = own_page
    open_times(page, fresh.base)
    start = field(page, f"w{THURSDAY}_0_start")
    was = minute(start.input_value())
    grip = page.locator(f'{GRID} .col[data-day="{THURSDAY}"] > .grip[data-edge="start"]').filter(visible=True).first
    assert grip.get_attribute("role") == "slider" and grip.get_attribute("tabindex") == "0"
    assert grip.get_attribute("aria-valuetext") == start.input_value()
    grip.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert minute(start.input_value()) == was + 30
    focused = page.evaluate("[document.activeElement.className, document.activeElement.getAttribute('aria-valuetext')]")
    assert "grip" in focused[0] and minute(focused[1]) == was + 30, "the edge keeps the focus as it moves"
    assert page.locator("#times-live").inner_text().strip(), "and each step is said"
    capture(page, "keys", whole=False)
    page.keyboard.press("PageUp")
    assert minute(start.input_value()) == was - 30
    page.keyboard.press("Escape")
    assert minute(start.input_value()) == was, "Escape puts it back"
    page.keyboard.press("ArrowDown")
    save(page)
    saved = fresh.store.edits(WEEK).windows[THURSDAY][0]
    assert minute(f"{saved.start:%H:%M}") == was + 15


def test_a_typed_time_that_overlaps_is_marked_and_refused(target, own_page, fresh):
    if target.phone:
        return  # a phone sets times on the grid and in the sheet: the fields are the page without a script
    page = own_page
    open_times(page, fresh.base)
    first_end = field(page, f"w{THURSDAY}_0_end").input_value()
    second = field(page, f"w{THURSDAY}_1_start")
    second.fill(f"{minute(first_end) // 60 - 1}:00")
    assert "invalid" in second.get_attribute("class")
    assert "overlap." in page.locator(".tm.bad .note").filter(visible=True).inner_text()
    assert page.locator("#times-count").inner_text() == "Fix 1 time to save"
    assert page.locator(f"{GRID} .sel.bad").filter(visible=True).count() == 1, "and drawn dashed on the grid"
    second.press("Enter")  # the form posts all the same: the server refuses it too
    page.wait_for_load_state("networkidle")
    assert page.locator("#times-form").count() == 1 and fresh.store.edits(WEEK).windows == {}
    assert "overlap." in page.locator(".tm.bad .note").filter(visible=True).inner_text()


def test_on_a_phone_a_stretch_opens_its_times_with_steps(target, own_page, fresh, capture):
    """Without a hold or a drag: the window is a button, and its sheet steps each time 15 minutes."""
    if not target.phone:
        return
    page = own_page
    open_times(page, fresh.base)
    end = field(page, f"w{THURSDAY}_0_end")
    was = minute(end.input_value())
    window = page.locator(f'{GRID} .col[data-day="{THURSDAY}"] .win.ed[role="button"]').filter(visible=True).first
    window.focus()
    page.keyboard.press("Enter")
    sheet = page.locator(".times-sheet")
    sheet.wait_for()
    later = sheet.locator(".stepper button").last
    box = later.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    later.click()
    later.click()
    capture(page, "sheet", whole=False)
    sheet.locator("button", has_text="Done").click()
    assert minute(end.input_value()) == was + 30
    save(page)
    assert minute(f"{fresh.store.edits(WEEK).windows[THURSDAY][0].end:%H:%M}") == was + 30
