"""The key flows, in every engine on a desktop and a phone: the setup end to end, Today, the Week page (drag and drop
on a desktop and in a phone's calendar, Move… on a phone, a draft applied and undone), a session page with a session
logged by hand, Settings saves with an error next to its field, and days away. Each flow that changes something has an
instance of its own."""

import json
import re
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

import pytest
from conftest import ACTION, MONDAY, open_page
from fake_provider import FakeProvider
from pages import pressable

from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import week_for
from tri_planner.replanning import draft as drafts
from tri_planner.web import oidc

WEEK = date.fromisoformat(MONDAY)
SOLVE = 120_000  # a save that re-plans, or the setup's Create my plan, solves weeks: slower than a page


@contextmanager
def slow(page):
    """Waits as long as a save that re-plans takes, for the action that sends it and the page that comes back."""
    page.set_default_timeout(SOLVE)
    try:
        yield
    finally:
        page.set_default_timeout(ACTION)


def go(page, locator) -> None:
    """Clicks a link or a form's button and waits for the page it leads to (often the same address)."""
    with page.expect_navigation():
        locator.click()


def test_signing_in_with_an_identity_provider(target, fresh, capture):
    """The button, the provider on another site, and back to the page asked for: the cookies survive the way back in
    every engine. The app is on localhost here, so that 127.0.0.1, where the provider is, is another site."""
    provider = FakeProvider()
    app = fresh.base.replace("127.0.0.1", "localhost")
    fresh.app.state.auth.sso = oidc.Provider(oidc.from_env(provider.env(PUBLIC_URL=app)))
    page = open_page(target, app, signed_in=False)
    try:
        page.goto(f"{app}/season")
        capture(page, "sign in")
        page.get_by_role("button", name="Sign in with Fake ID").click()
        page.wait_for_url(f"{app}/season")
        page.context.clear_cookies()
        provider.claims = {"sub": "someone-else"}
        page.goto(f"{app}/season")
        page.get_by_role("button", name="Sign in with Fake ID").click()
        page.wait_for_selector("[role=alert]")
        assert "isn't on this instance's list. Its ID is someone-else." in page.inner_text("[role=alert]")
        capture(page, "refused")
        page.goto(f"{app}/season")
        assert "/sign-in" in page.url
    finally:
        page.context.close()
        provider.stop()


def test_setup_end_to_end(target, blank, capture):
    """A new instance: the seven steps with what each suggests, a password, and Create my plan lands on Today."""
    page = open_page(target, blank.base, signed_in=False)
    try:
        page.goto(blank.base)
        page.wait_for_url("**/setup/1")
        for step in range(1, 8):
            assert f"Step {step} of 7" in page.content()
            capture(page, f"step {step}")
            page.locator('footer button[value="next"]').click()
            page.wait_for_url(f"**/setup/{step + 1}" if step < 7 else "**/setup/summary")
        capture(page, "summary")
        page.fill("input[name=password]", "a synthetic password for the setup")
        page.fill("input[name=password_again]", "a synthetic password for the setup")
        with slow(page):
            page.locator("button", has_text="Create my plan").click()
            page.wait_for_url("**/today")
        assert page.locator("h1").inner_text() == "Today"
        assert blank.store.is_set_up()
        capture(page, "today")
        assert not page.js_errors, page.js_errors
    finally:
        page.context.close()


def test_today(target, page, shared, capture):
    page.goto(f"{shared.base}/today")
    assert page.locator("h1").inner_text() == "Today"
    session = page.locator('main a[href^="/session/"]').filter(visible=True).first
    assert session.is_visible()
    capture(page, "today")
    session.click()
    page.wait_for_url("**/session/**")
    assert page.locator("h1").is_visible()


def things(page) -> dict:
    """What can be dragged and where it can go, as the page tells its script."""
    return json.loads(page.locator("#drag-data").text_content())["things"]


def where(page, key: str) -> list[int]:
    """Where a session is on the hours showing: its day and the minute it starts."""
    card = page.locator(f'.hg [data-move="{key}"]').filter(visible=True).first
    return card.evaluate("(e) => [+e.closest('.col').dataset.day, +e.dataset.at]")


def days_to_go(page, key: str, day: int) -> int:
    """How far a day is from the session's own, by the page's grid (or the phone's, whose other days are hidden)."""
    own = page.locator(f'.hg [data-move="{key}"]').first
    return abs(day - own.evaluate("(e) => +e.closest('.col').dataset.day"))


def places(page, ok: bool = True, only: str | None = None) -> tuple[str, int, int]:
    """Sessions (or the one with key ``only``) with a quarter hour on another day that can (or can't) take them:
    (key, day, minute), the nearest day first. No swap."""
    found = []
    for key, thing in things(page).items():
        if only is not None and key != only:
            continue
        for name, t in thing["targets"].items():
            day = int(name.split("|")[0])
            if not key.startswith("s:") or not (far := days_to_go(page, key, day)) or t.get("swap") or not t["ok"]:
                continue
            for first, last, can, _ in t["times"]:
                if can == ok:
                    found.append((far, key, day, last if ok else first))
    assert found, f"no {'open' if ok else 'refused'} quarter hour in the week"
    return min(found)[1:]


# The middle of a block of a height at a minute of a day, on the screen.
POINT = """([day, minute, height]) => {
  const cols = [...document.querySelectorAll(`.hg .col[data-day="${day}"]`)].filter((c) => c.getClientRects().length);
  const col = cols.find((c) => {
    const b = c.closest(".band").dataset;
    return minute >= +b.from && minute < +b.to;
  });
  const [b, r] = [col.closest(".band").dataset, col.getBoundingClientRect()];
  return { x: r.left + r.width / 2, y: r.top + ((minute - b.from) / (b.to - b.from)) * r.height + height / 2 + 1 };
}"""


def pick_up(page, key: str) -> dict:
    """The mouse pressed on a session and moved enough to pick it up. The whole grid is on the screen, so nothing
    scrolls under the pointer."""
    page.set_viewport_size({"width": 1280, "height": 2400})
    card = page.locator(f'.hg [data-move="{key}"]').filter(visible=True).first
    card.hover()
    box = card.bounding_box()
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2 + 8, box["y"] + box["height"] / 2 + 8, steps=2)
    page.locator(".is-lifted").wait_for()
    return box


def drag_over(page, box: dict, day: int, minute: int) -> None:
    to = page.evaluate(POINT, [day, minute, box["height"]])
    page.mouse.move(to["x"], to["y"], steps=6)
    page.mouse.move(to["x"] + 2, to["y"], steps=2)


def held_at(page) -> list[int]:
    """Where the block in the hand is: its day and minute."""
    return page.locator(".is-lifted").evaluate(
        "(e) => [+e.closest('.col').dataset.day, Math.round(+e.style.getPropertyValue('--at'))]"
    )


def open_menu(page, name: str):
    """Opens a Week menu with a tap or a click: on a desktop a day's menu button shows while its header is hovered."""
    summary = page.locator(f'summary[aria-label="Menu for {name}"]').filter(visible=True).first
    summary.locator("xpath=ancestor::*[self::th or self::div][1]").hover()
    summary.click()
    return summary


def apply_then_undo(page, capture) -> None:
    """The open draft applied (on a desktop after its confirmation, on a phone from the draft bar), then its change
    undone from the week's changes."""
    bar = page.locator(".draft-bar")
    if bar.is_visible():
        go(page, bar.locator("button", has_text="Apply"))
    else:
        go(page, page.locator("a.btn-primary", has_text="Apply draft").filter(visible=True).first)
        capture(page, "apply confirm")
        go(page, page.locator('form[action$="/draft/apply"] button').filter(visible=True).first)
    assert page.locator(".draft-actions").count() == 0
    assert page.locator(".draft-bar").count() == 0
    undo = page.locator('form[action*="/applied/"] button').filter(visible=True).first
    capture(page, "applied")
    go(page, undo)
    assert page.locator('form[action*="/applied/"]').count() == 0


def around(instance, over: bool) -> tuple[str, datetime]:
    """A session of the seeded week and a clock on its day: before it starts, or half an hour after (``over``). The
    first in the week that another day can take, so the test drags the same kind of session whatever week was
    seeded."""
    store = instance.store
    week = week_for(store.settings(), date.fromisoformat(MONDAY))
    for p in store.schedule(week.start).placements:
        day = week.start + timedelta(days=p.day)
        start = datetime.combine(day, p.start, tzinfo=store.settings().zone())
        now = start + timedelta(minutes=30) if over else start - timedelta(minutes=30)
        key = f"s:{p.session.id}"
        if p.legs or not 1 <= p.day <= 4 or key not in drafts.movable_now(store, week, day, now)[1]:
            continue
        opens = drafts.opens_at(week, day, now)
        if any(
            t.ok and t.swap is None and t.day != p.day for t in drafts.target_list(store, week, day, key, opens, now)[1]
        ):
            return key, now
    raise AssertionError("no session of the week can go to another day")


@pytest.mark.parametrize("over", [False, True], ids=["still-ahead", "time-is-over"])
@pytest.mark.devices("desktop")
def test_drag_a_session_to_another_day_then_apply_and_undo(target, own_page, fresh, capture, over):
    """Undo puts it back exactly where it was, whether its time today is still ahead or was already over."""
    page = own_page
    key, now = around(fresh, over)
    fresh.set_clock(now)
    page.goto(f"{fresh.base}/week/{MONDAY}")
    key, day, minute = places(page, only=key)
    before = where(page, key)
    page.evaluate("window.samePage = true")
    box = pick_up(page, key)
    drag_over(page, box, day, minute)
    page.mouse.up()
    page.locator("#draft").wait_for()
    assert page.evaluate("window.samePage"), "the drop re-plans without leaving the page"
    assert page.locator(".drag-note a", has_text=re.compile("Review and apply|See why")).is_visible()
    capture(page, "draft")
    assert where(page, key) == [day, minute]
    # The switch shows this week as it is, and back.
    page.locator("label", has=page.locator("#show-week")).click()
    assert page.locator(".of-week").is_visible() and not page.locator(".of-draft").is_visible()
    assert page.locator(f'.of-week .col[data-day="{before[0]}"] .ev[data-at="{before[1]}"]').is_visible()
    page.locator("label", has=page.locator("#show-draft")).click()
    apply_then_undo(page, capture)
    assert where(page, key) == before


@pytest.mark.devices("desktop")
def test_a_drag_snaps_to_the_quarter_hour_keeps_the_grid_still_and_esc_cancels(target, page, shared, capture):
    """As in a calendar: the block itself is at the quarter hour nearest the pointer with its times on it and its
    start on the axis, nothing else moves, and Esc puts everything back."""
    page.goto(f"{shared.base}/week/{MONDAY}")
    key, day, minute = places(page)
    address = page.url
    boxes = """() => [...document.querySelectorAll(".hg .col")].map((c) => {
      const r = c.getBoundingClientRect(); return [r.left, r.top + scrollY, r.width, r.height].map(Math.round) })"""
    box = pick_up(page, key)
    still = page.evaluate(boxes)
    drag_over(page, box, day, minute)
    assert held_at(page) == [day, minute]
    # A few pixels on are still that quarter hour; half a quarter hour and more, the next.
    step = page.evaluate(POINT, [day, minute + 15, 0])["y"] - page.evaluate(POINT, [day, minute, 0])["y"]
    at = page.evaluate(POINT, [day, minute, box["height"]])
    page.mouse.move(at["x"], at["y"] + step * 0.3)
    assert held_at(page) == [day, minute]
    page.mouse.move(at["x"], at["y"] + step * 0.7)
    assert held_at(page) == [day, minute + 15]
    page.mouse.move(at["x"], at["y"])
    clock = f"{minute // 60}:{minute % 60:02d}"
    assert clock in page.locator(".is-lifted .time").inner_text()
    assert page.locator(".axis .flag").filter(visible=True).inner_text() == clock
    assert page.evaluate(boxes) == still
    capture(page, "dragging")
    page.keyboard.press("Escape")
    for left in (".is-lifted", ".is-source", ".is-dragging", ".axis .flag"):
        page.locator(left).filter(visible=True).wait_for(state="detached")
    page.mouse.up()
    assert page.url == address and page.locator("#draft").count() == 0


@pytest.mark.devices("desktop")
def test_a_drop_at_a_time_that_cant_work_goes_back_and_says_why(target, page, shared, capture):
    page.goto(f"{shared.base}/week/{MONDAY}")
    key, day, minute = places(page, ok=False)
    before = where(page, key)
    posted = []
    page.on("request", lambda r: posted.append(r.url) if r.method == "POST" else None)
    box = pick_up(page, key)
    drag_over(page, box, day, minute)
    assert held_at(page) == [day, minute]
    says = page.locator(".says.no")
    assert says.inner_text().startswith(f"Not at {minute // 60}:{minute % 60:02d}")
    capture(page, "refused")
    page.mouse.up()
    page.wait_for_timeout(300)
    assert where(page, key) == before
    assert not posted and page.locator("#draft").count() == 0


@pytest.mark.devices("phone")
def test_hold_a_session_in_the_phones_calendar_and_put_it_on_another_day(target, own_page, fresh, capture):
    """A swipe over a session scrolls; holding it still picks it up, the days take the tabs' place, and held over one
    it opens there. The drop re-plans on that day, and the calendar stays the view."""
    if target.engine != "chromium":
        pytest.skip("only Chromium's touches can be scripted")
    page = own_page
    page.goto(f"{fresh.base}/week/{MONDAY}")
    assert page.locator(".hour-days").count() == 0, "the list is the default"
    go(page, page.locator(".viewrow a", has_text="Calendar"))
    key, day, minute = places(page)
    source = page.locator(f'.hg [data-move="{key}"]').first.evaluate("(e) => +e.closest('.col').dataset.day")
    page.locator(f'nav.strip [data-show-day="{source}"]').click()
    card = page.locator(f'.hg [data-move="{key}"]').filter(visible=True).first
    card.evaluate("(e) => scrollTo(0, e.getBoundingClientRect().top + scrollY - 300)")
    client = page.context.new_cdp_session(page)

    def finger(kind: str, *at: float) -> None:
        points = [{"x": at[0], "y": at[1]}] if at else []
        client.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    box = card.bounding_box()
    x, y = box["x"] + 60, box["y"] + box["height"] / 2
    scrolled = page.evaluate("scrollY")
    finger("touchStart", x, y)
    for i in range(1, 9):
        finger("touchMove", x, y + 12 * i)
    finger("touchEnd")
    page.wait_for_timeout(400)
    assert page.locator(".is-lifted").count() == 0 and page.evaluate("scrollY") < scrolled

    page.evaluate("window.samePage = true")
    box = card.bounding_box()
    x, y = box["x"] + 60, box["y"] + box["height"] / 2
    finger("touchStart", x, y)
    page.locator(".dockwrap").wait_for()
    capture(page, "lifted", whole=False)
    chip = page.locator(f'.dk[data-day="{day}"]').bounding_box()
    finger("touchMove", chip["x"] + chip["width"] / 2, chip["y"] + chip["height"] / 2)
    page.locator(f'.hour-day[data-day="{day}"]').wait_for()
    # The time is brought under the finger, which stays in the middle of the screen: near the top or bottom the page
    # scrolls by itself, and goes on to another quarter hour.
    middle = 460
    finger("touchMove", x, middle)
    to = page.evaluate(POINT, [day, minute, box["height"]])
    page.evaluate("(by) => scrollBy({ top: by, behavior: 'instant' })", to["y"] - middle)
    to = page.evaluate(POINT, [day, minute, box["height"]])
    finger("touchMove", x, to["y"])
    page.wait_for_timeout(100)
    assert held_at(page) == [day, minute]
    capture(page, "over another day", whole=False)
    finger("touchEnd")
    page.locator(".draft-bar").wait_for()
    assert page.evaluate("window.samePage")
    assert where(page, key) == [day, minute]
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    capture(page, "draft")
    # Opened again, the week is still the calendar.
    page.goto(f"{fresh.base}/week/{MONDAY}")
    assert page.locator(".hour-days").is_visible()
    go(page, page.locator(".viewrow a", has_text="List"))
    page.goto(f"{fresh.base}/week/{MONDAY}")
    assert page.locator(".hour-days").count() == 0


def test_reset_this_week_asks_first_and_can_be_undone(target, own_page, fresh, capture):
    page = own_page
    p = next(p for p in fresh.store.schedule(WEEK).placements if p.day == 5)
    posted = page.request.post(
        f"{fresh.base}/week/{MONDAY}/sessions/{p.session.id}/skip", headers={"Origin": fresh.base}
    )
    assert posted.ok, posted.status
    page.goto(f"{fresh.base}/week/{MONDAY}")
    page.locator(".week-more > summary").click()
    go(page, page.locator('.week-more [role="menuitem"]', has_text="Reset this week…"))
    ask = page.locator("#reset")
    assert p.session.name in ask.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    capture(page, "reset")
    go(page, ask.locator("button", has_text="Reset this week"))
    assert not fresh.store.edits(WEEK).skipped()
    assert any(x.session.id == p.session.id for x in fresh.store.schedule(WEEK).placements)
    row = page.locator(".change-item", has_text="You reset the week")
    go(page, row.locator("button", has_text="Undo"))
    assert fresh.store.edits(WEEK).skipped() == {p.session.id}


@pytest.mark.devices("phone")
def test_move_a_session_on_a_phone_then_apply_and_undo(target, own_page, fresh, capture):
    """A session's "…" opens its actions in a sheet over the week; Move… goes on in the sheet, the day then the time;
    Move into draft opens the draft with its bar, whose Review lists the move before Apply."""
    page = own_page
    page.goto(f"{fresh.base}/week/{MONDAY}")
    address = page.url
    page.locator(".days a.card-more").filter(visible=True).first.click()
    sheet = page.locator("#sheet .sheet")
    sheet.wait_for()
    assert page.url == address, "the sheet opens over the week, not as a page"
    capture(page, "actions")
    sheet.locator("a", has_text="Move to another day or time…").click()
    sheet.locator(".days-list").wait_for()
    capture(page, "move day")
    sheet.locator("a.dl:not(.here)").first.click()
    sheet.locator(".tpick").wait_for()
    capture(page, "move time")
    # Another time that day, if there is one; a day with one time has it chosen already.
    others = sheet.locator("label.q:not(:has(input:checked))")
    if others.count():
        others.first.click()
    go(page, sheet.locator("button", has_text="Move into draft"))
    bar = page.locator(".draft-bar")
    bar.wait_for()
    assert re.search(r"\b\d+ moves?\b", bar.inner_text())
    capture(page, "draft")
    bar.locator("a", has_text="Review").click()
    review = page.locator("#sheet .sheet")
    review.locator(".chg").first.wait_for()
    assert review.locator(".chg form button", has_text="Undo").count() >= 1
    capture(page, "review")
    page.keyboard.press("Escape")
    page.locator("#sheet").wait_for(state="detached")
    apply_then_undo(page, capture)


def test_log_a_session_by_hand(target, own_page, fresh, capture):
    """A session from Monday, which is over: logged as done with its time and how hard it felt."""
    page = own_page
    # Monday's session from the solved week: every session's address starts with the week's Monday, so the Week
    # page's first one can be a later day, not over yet and without the form, depending on the week the solver chose.
    monday = next(p for p in fresh.store.schedule(date.fromisoformat(MONDAY)).placements if p.day == 0)
    page.goto(f"{fresh.base}/session/{MONDAY}/{monday.session.id}")
    form = page.locator("form.log-form")
    form.locator("input[name=minutes]").fill("41")
    form.locator(".effort label.chip", has_text=re.compile(r"^\s*7\s*$")).click()
    assert form.locator(".effort-word").inner_text().startswith("7 · ")
    capture(page, "log form")
    go(page, form.locator("button", has_text="Save"))
    assert page.get_by_text("Logged by you at").first.is_visible()
    assert page.get_by_text("41 of").first.is_visible()
    capture(page, "logged")


def test_say_how_a_synced_session_felt(target, own_page, fresh, capture):
    """An effort and a note on a session done with a synced activity, then changed and removed."""
    page = own_page
    schedule = fresh.store.schedule(date.fromisoformat(MONDAY))
    p = next(p for p in schedule.placements if p.day == 0)
    sport = "bike" if p.session.sport.value == "brick" else p.session.sport.value
    start = datetime.combine(date.fromisoformat(MONDAY), p.start, UTC)
    done = Activity("garmin", "felt", sport, "synced", "Synced", start, p.total_minutes * 60.0, utc_offset_min=0)
    fresh.store.save_activity(done)
    fresh.store.link(done, date.fromisoformat(MONDAY), p.session.id, now=start)
    page.goto(f"{fresh.base}/session/{MONDAY}/{p.session.id}")
    card = page.locator("#feel")
    card.locator(".effort label.chip", has_text=re.compile(r"^\s*10\s*$")).click()
    assert card.locator(".hint").first.inner_text().startswith("10 · All out. How hard the whole session felt")
    card.get_by_label("Note").fill("Slept badly")
    capture(page, "how it felt form")
    go(page, card.locator("button", has_text="Save"))
    assert card.get_by_text("Effort 10 of 10 · All out").is_visible()
    assert card.get_by_text("Slept badly").is_visible()
    capture(page, "how it felt")
    go(page, card.locator("a", has_text="Change"))
    assert card.get_by_label("Note").input_value() == "Slept badly"
    go(page, card.locator("button", has_text="Remove"))
    assert card.get_by_label("Note").input_value() == ""


def test_settings_saves_and_shows_an_error_by_its_field(target, own_page, fresh, capture):
    page = own_page
    page.goto(f"{fresh.base}/settings/thresholds")
    page.fill("#ftp", "231")
    with slow(page):
        page.locator('button[aria-label="Save Thresholds and zones"]').click()
        page.wait_for_url("**/settings/thresholds?saved=true*")
    note = page.locator("#thresholds .saved-note")
    assert note.is_visible() and note.inner_text().startswith("Saved")
    assert page.locator("#ftp").input_value() == "231"
    assert fresh.store.settings().ftp_w == 231
    capture(page, "saved")

    page.fill("#run-pace", "fast")
    page.locator('button[aria-label="Save Thresholds and zones"]').click()
    page.locator("#not-saved").wait_for()
    field = page.locator("#run-pace")
    assert field.get_attribute("aria-invalid") == "true" and field.input_value() == "fast"
    error = page.locator("#form-error")
    assert error.is_visible() and "m:ss" in error.inner_text()
    # The error is next to its field: in the same field box, right under it.
    assert error.evaluate("(e, f) => e.closest('.field') === f.closest('.field')", field.element_handle())
    capture(page, "rejected")
    page.locator("#not-saved a", has_text="See what to change").click()
    page.wait_for_timeout(300)
    assert pressable(page, error) is None, "See what to change shows the error, under the header"
    assert pressable(page, field) is None, "and its field"
    assert fresh.store.settings().ftp_w == 231, "nothing more was saved"


def test_days_away(target, own_page, fresh, capture):
    """Away from home… from Thursday's menu, to Friday, with only somewhere to run: the week re-plans with the days
    away marked, and Undo brings the usual days back."""
    page = own_page
    page.goto(f"{fresh.base}/week/{MONDAY}")
    open_menu(page, "Thursday")
    go(page, page.locator('a[role="menuitem"]', has_text="Away from home…").filter(visible=True).first)
    editor = page.locator("form.win-editor").filter(visible=True).first
    editor.locator("select[name=to]").select_option("4")
    for chip in editor.locator('.chips[aria-label="What\'s there"] input:checked').all():
        chip.evaluate("e => e.closest('label').click()")
    capture(page, "editor")
    go(page, editor.locator(".we-save"))
    assert fresh.store.edits(date.fromisoformat(MONDAY)).away_days(), "the days away are saved"
    assert page.locator(".away-tag:not(.preview-tag)").filter(visible=True).count() == 2
    capture(page, "away")
    go(page, page.locator('form[action*="/away/"][action$="/undo"] button').filter(visible=True).first)
    assert not fresh.store.edits(date.fromisoformat(MONDAY)).away_days()


def test_opening_hours_for_one_week(target, own_page, fresh, capture):
    """Opening hours this week… from the week's menu: the pool closed on a swim's day in Edit times and saved,
    the week planned again around it, the day and the change saying so, and Undo putting the hours back."""
    page = own_page
    # The week's last swim: its day is still ahead whatever the instance's clock says.
    swim = max(
        (p for p in fresh.store.schedule(WEEK).placements if p.session.sport.value == "swim"), key=lambda p: p.day
    )
    page.goto(f"{fresh.base}/week/{MONDAY}")
    page.locator(".week-more > summary").click()
    go(page, page.locator('.week-more [role="menuitem"]', has_text="Opening hours this week…"))
    # Edit times, on Opening hours: the pool is the place shown. The swim's day is picked, and its hours removed.
    assert page.locator("#times-form").get_attribute("data-kind") == "hours"
    page.goto(f"{fresh.base}/week/{MONDAY}?times=hours&day={swim.day}&place=pool")
    rows = page.locator(f'.tm-day[data-kind="hours"][data-place="pool"][data-day="{swim.day}"] .tm-gone')
    assert rows.count(), "the pool is open that day"
    if target.phone:
        stretches = page.locator(f'.hg.editing .col[data-day="{swim.day}"] .oh.ed[role="button"]').filter(visible=True)
        for _ in range(rows.count()):
            stretches.first.focus()  # the stretch is a button: the swim lies over it
            page.keyboard.press("Enter")
            page.locator(".times-sheet button", has_text="Remove these hours").click()
            page.locator(".times-sheet").wait_for(state="detached")
    else:
        for i in range(rows.count()):
            rows.nth(i).focus()
            page.keyboard.press("Space")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    capture(page, "hours")
    with slow(page), page.expect_navigation():
        page.locator('button[name="save"]').filter(visible=True).first.click()
    assert fresh.store.edits(WEEK).hours == {"pool": {swim.day: []}}
    assert not [
        p for p in fresh.store.schedule(WEEK).placements if p.session.sport.value == "swim" and p.day == swim.day
    ]
    assert page.locator(".hours-tag, .hours-note").filter(visible=True).first.inner_text().startswith("Pool closed")
    capture(page, "hours changed")
    row = page.locator(".change-item", has_text="Pool closed on")
    with slow(page):
        go(page, row.locator("button", has_text="Undo"))
    assert fresh.store.edits(WEEK).hours == {}
    assert page.locator(".hours-tag, .hours-note").count() == 0


def test_your_call_keep_a_decision_then_undo(target, own_page, fresh, capture):
    """Your call: the week's decisions grouped, the sheet (a dialog on a desktop) with Keep it here chosen, Use this,
    then the answer under Changes the app made with Undo."""
    page = own_page
    page.goto(f"{fresh.base}/week/{MONDAY}")
    decide = page.locator('a[href*="?decide="]')
    if not decide.count():
        pytest.skip("this week has no decision")
    before = decide.count()
    go(page, decide.first)
    sheet = page.locator("#decide")
    assert sheet.is_visible()
    assert pressable(page, sheet.locator("button", has_text="Use this")) is None
    assert sheet.locator('input[value="keep"]').is_checked()
    capture(page, "decide")
    with slow(page):
        go(page, sheet.locator("button", has_text="Use this"))
    assert page.locator('a[href*="?decide="]').count() < before
    undo = page.locator('form[action*="/choices/"] button')
    assert undo.count() == 1
    with slow(page):
        go(page, undo)
    # The answer is taken back and the week re-planned; which equally good week the solver returns (and so how many
    # decisions it holds) can differ, so the count isn't compared.
    assert page.locator('form[action*="/choices/"]').count() == 0
    assert page.locator('a[href*="?decide="]').count() >= 1
    assert not page.js_errors, page.js_errors


def test_a_course_from_a_gpx_file_reaches_the_race_estimate(target, own_page, fresh, capture):
    """Settings → Race takes a GPX file: a bad one is refused beside its field, a good one is in Season's estimate."""
    page = own_page
    page.goto(f"{fresh.base}/settings/race")
    save = page.locator('button[aria-label="Save Race"]')
    upload = page.locator('input[name="course_bike_gpx"]')
    upload.set_input_files({"name": "lap.gpx", "mimeType": "application/gpx+xml", "buffer": b"not a course"})
    save.click()
    page.locator("#not-saved").wait_for()
    error = page.locator("#form-error")
    assert "isn't a GPX file" in error.inner_text()
    assert error.evaluate("(e) => !!e.closest('.field').querySelector('[name=course_bike_climb]')")
    capture(page, "rejected file")

    points = "".join(
        f'<trkpt lat="0" lon="{5 + i / 1000}"><ele>{100 + 3 * min(i, 200 - i)}</ele></trkpt>' for i in range(201)
    )
    lap = f"<gpx><trk><trkseg>{points}</trkseg></trk></gpx>".encode()
    upload.set_input_files({"name": "lap.gpx", "mimeType": "application/gpx+xml", "buffer": lap})
    with slow(page):
        save.click()
        page.wait_for_url("**/settings/race?saved=true*")
    assert page.get_by_text("From your GPX file").is_visible()
    assert int(page.locator("#course-bike").input_value()) > 0
    capture(page, "saved")
    page.goto(f"{fresh.base}/season")
    assert "of climbing on the bike" in page.locator(".estimate-notes").inner_text()


def test_injured_and_back(target, own_page, fresh, capture):
    """Ill or injured? on Today: the sports show only for an injury, the card says what is off, and Undo ends it."""
    page = own_page
    page.goto(f"{fresh.base}/today")
    go(page, page.locator("a", has_text="Ill or injured?"))
    sport = page.locator("label.chip", has_text="Running")
    assert not sport.is_visible()
    page.locator("label", has_text="I'm injured").click()
    sport.click()
    capture(page, "injured")
    with slow(page):
        go(page, page.locator("button", has_text="Take the days off"))
    assert page.locator("#break-now").is_visible() and "Running is off." in page.locator("#break-now").inner_text()
    capture(page, "off")
    with slow(page):
        go(page, page.locator("#break-now button", has_text="Undo"))
    assert not page.locator("#break-now").count()
    assert not page.js_errors, page.js_errors
