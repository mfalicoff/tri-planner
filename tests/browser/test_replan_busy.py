"""A re-plan is running (`static/replan-busy.js`, docs/design/screens/replanning.html), in every engine, on a desktop
and a phone: the pressed control says so at once, the page is held, the veil and the note come only when the answer
takes a while, a long one gives the page back, and leaving mid-way loses nothing.

The answer is slowed here, never in the app. For what the page does while it waits, the form's request gets "no
content" instead of reaching the app (``unanswered``): the browser stays on the page as it does while an answer is on
its way, and the page's clock is run by hand, so nothing depends on the machine's speed. (With an answer really
pending, a browser test can't ask the page anything: Playwright waits for the page that is coming.) For a re-plan
from end to end the solve itself waits for the test (``slow_solve``), and the page reports what it shows."""

import threading
import time
from datetime import date, timedelta

import pytest
from conftest import MONDAY, NOW, PASSWORD, close, open_page

from tri_planner.planning.planner import occurrences_for
from tri_planner.replanning import service

WEEK = date.fromisoformat(MONDAY)
REMOVE = 'form[action$="/activities/0/remove"] button'
PARTS = ".skip-link, .topbar, nav.tabs, .settings-link, #main"


def unanswered(page) -> list[str]:
    """From here on the forms the page posts get no answer: what was sent, one entry a request."""
    sent: list[str] = []
    page.answered = 0

    def handler(route) -> None:
        if route.request.method == "POST":
            route.fulfill(status=204)
            page.answered += 1
        else:
            route.continue_()

    page.on("request", lambda r: sent.append(r.post_data or "") if r.method == "POST" else None)
    page.route("**/*", handler)
    return sent


def press(page, selector: str):
    """Presses a button from the keyboard, as Enter on it does, and waits until its form is sent and the browser
    has its "no content": only then does the page answer again and its clock run (an answer still on its way holds
    whatever a test asks the page)."""
    button = page.locator(selector).filter(visible=True).first
    button.focus()
    before = page.answered
    with page.expect_request(lambda r: r.method == "POST"):
        page.keyboard.press("Enter")
    deadline = time.monotonic() + 30
    while page.answered == before and time.monotonic() < deadline:
        page.context.cookies()  # anything that lets the request's handler run
    assert page.answered > before, "the form's request never came"
    # The page says it is held, asked until it answers: the browser has dropped the page load by then.
    while not page.evaluate("document.querySelector('[aria-busy=true]') !== null"):
        assert time.monotonic() < deadline, "the page isn't held"
        time.sleep(0.05)
    return button


class SlowSolve:
    """Once armed, a solve waits for the test: ``started`` is set when one begins, and it goes on at ``go``."""

    def __init__(self) -> None:
        self.armed = False
        self.started, self.go = threading.Event(), threading.Event()

    def press(self, page, selector: str) -> None:
        """Arms it and presses a button; back once the solve has begun."""
        button = page.locator(selector).filter(visible=True).first
        self.armed = True
        button.click(no_wait_after=True)
        assert self.started.wait(30), "the re-plan didn't start"


@pytest.fixture
def slow_solve(monkeypatch):
    slow = SlowSolve()
    solve = service.plan_week

    def waiting(*args, **kwargs):
        if slow.armed:
            slow.started.set()
            slow.go.wait(60)
        return solve(*args, **kwargs)

    monkeypatch.setattr(service, "plan_week", waiting)
    yield slow
    slow.go.set()


def by_hand(page, url: str) -> None:
    """Opens a page with its clock stopped: time passes only with ``page.clock.run_for``."""
    page.clock.install(time=NOW)
    page.goto(url)
    page.clock.pause_at(NOW + timedelta(hours=1))


def activities(instance) -> int:
    store = instance.store
    return len(occurrences_for(store.settings(), store.edits(WEEK)))


def state(page) -> dict:
    return page.evaluate(
        f"""() => ({{
          veil: document.querySelectorAll(".replan-veil").length,
          note: document.querySelector(".replan-note")?.textContent.trim() || "",
          role: document.querySelector(".replan-note")?.getAttribute("role"),
          busy: document.getElementById("main").getAttribute("aria-busy"),
          inert: [...document.querySelectorAll("{PARTS}")].map((e) => e.inert),
        }})"""
    )


@pytest.fixture
def week_page(request, target, fresh, capture):
    page = open_page(target, fresh.base)
    by_hand(page, f"{fresh.base}/week/{MONDAY}")
    yield page
    close(request, page, capture)


def test_a_slow_replan_holds_the_page_and_a_second_press_does_nothing(target, fresh, week_page):
    page = week_page
    sent = unanswered(page)
    button = press(page, REMOVE)
    page.clock.run_for(50)
    # At once: the pressed control says so, and nothing else can be pressed.
    assert button.inner_text().strip() == "Re-planning…"
    assert button.get_attribute("aria-disabled") == "true"
    now = state(page)
    assert now["busy"] == "true" and all(now["inert"]) and len(now["inert"]) == 5, now
    assert now["veil"] == 0 and now["note"] == "", "a fast re-plan shows no veil and no note"
    # A second press, by any way: nothing more is sent.
    page.evaluate(f"document.querySelector('{REMOVE}').closest('form').requestSubmit()")
    page.evaluate("document.querySelector('form[action$=\"/blocked/add\"]')?.requestSubmit()")
    for _ in range(4):
        page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement === document.body || !document.activeElement.closest('[inert]')")
    page.clock.run_for(300)
    assert state(page)["veil"] == 0, "the veil waits 0.4 s"
    page.clock.run_for(100)
    now = state(page)
    assert now["veil"] == 1 and now["note"] == "Re-planning this week…" and now["role"] == "status", now
    # The tabs are under the veil: a tap on one lands on it.
    tab = page.locator("nav.tabs a").first.bounding_box()
    over = page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y)?.className", [tab["x"] + 10, tab["y"] + tab["height"] / 2]
    )
    assert over == "replan-veil", over
    assert len(sent) == 1, "one press, one request"
    assert page.url.endswith(f"/week/{MONDAY}")


def test_a_long_replan_says_so_then_gives_the_page_back(target, fresh, week_page):
    page = week_page
    unanswered(page)
    button = press(page, REMOVE)
    page.clock.run_for(8100)
    now = state(page)
    assert "taking longer than usual" in now["note"] and now["veil"] == 1 and all(now["inert"]), now
    page.clock.run_for(52000)
    now = state(page)
    assert "taking too long" in now["note"] and now["veil"] == 0 and now["busy"] is None, now
    assert not any(now["inert"]), "the page is given back"
    assert button.inner_text().strip() == "Remove" and button.get_attribute("aria-disabled") is None
    assert page.evaluate("document.activeElement.textContent.trim()") == "Remove", "focus is back on the control"
    reload = page.locator(".replan-note a", has_text="Reload")
    assert reload.get_attribute("href").endswith(f"/week/{MONDAY}")
    page.get_by_role("button", name="Close").click()
    assert state(page)["note"] == "", "the note can be put away"


def test_back_from_the_browsers_cache_the_page_works_again(target, fresh, week_page):
    page = week_page
    sent = unanswered(page)
    button = press(page, REMOVE)
    page.clock.run_for(500)
    assert state(page)["veil"] == 1
    # What the browser sends a page it shows again from its back/forward cache.
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
    now = state(page)
    assert now["veil"] == 0 and now["note"] == "" and now["busy"] is None and not any(now["inert"]), now
    assert button.inner_text().strip() == "Remove"
    press(page, REMOVE)
    assert len(sent) == 2, "and its forms post again"


def test_saving_settings_says_saving_and_replanning(request, target, fresh, capture):
    page = open_page(target, fresh.base)
    try:
        by_hand(page, f"{fresh.base}/settings/routine")
        sent = unanswered(page)
        save = press(page, ".save-bar button.btn-primary")
        page.clock.run_for(50)
        assert save.inner_text().strip() == "Saving…"
        assert save.get_attribute("aria-label") == "Saving…", "its name says the same to a screen reader"
        page.clock.run_for(450)
        assert state(page)["note"] == "Saving and re-planning your weeks…"
        assert len(sent) == 1 and "section" in sent[0], "the pressed button's value goes with the form"
    finally:
        close(request, page, capture)


# What the page shows, said every 100 ms: read from its console while an answer is pending.
REPORT = """setInterval(() => console.log("shows:" + JSON.stringify([
  document.querySelectorAll(".replan-veil").length,
  document.querySelector(".replan-note")?.textContent.trim() || "",
  document.querySelector(".is-working")?.textContent.trim() || "",
  document.querySelector("nav.tabs").inert,
])), 100)"""


def test_a_replan_from_end_to_end(request, target, fresh, capture, slow_solve):
    page, before = open_page(target, fresh.base), activities(fresh)
    shown: list[str] = []
    page.on("console", lambda m: shown.append(m.text) if m.text.startswith("shows:") else None)
    try:
        page.goto(f"{fresh.base}/week/{MONDAY}")
        page.evaluate(REPORT)
        slow_solve.press(page, REMOVE)
        threading.Timer(1.5, slow_solve.go.set).start()
        page.wait_for_event("framenavigated")
        page.wait_for_load_state()
        assert 'shows:[0,"","Re-planning…",true]' in shown, "pressed, before the veil"
        assert 'shows:[1,"Re-planning this week…","Re-planning…",true]' in shown, "veiled, with the note"
        now = state(page)
        assert now["veil"] == 0 and now["note"] == "" and now["busy"] is None and not any(now["inert"]), now
        assert activities(fresh) == before - 1
    finally:
        close(request, page, capture)


def test_leaving_mid_way_loses_nothing(request, target, fresh, capture, slow_solve):
    """The re-plan runs on the server whether or not the page stays: the browser's own ways out are not held, and
    the change is stored all the same."""
    page, before = open_page(target, fresh.base), activities(fresh)
    try:
        page.goto(f"{fresh.base}/week/{MONDAY}")
        slow_solve.press(page, REMOVE)
        threading.Timer(1.0, slow_solve.go.set).start()
        page.goto(f"{fresh.base}/season")  # as typed in the address bar: no prompt, nothing in the way
        assert page.url.endswith("/season") and page.locator(".replan-veil").count() == 0
        assert activities(fresh) == before - 1, "the re-plan finished on the server"
    finally:
        close(request, page, capture)


def test_without_javascript_the_form_posts_as_ever(target, fresh):
    context = target.browser.new_context(
        timezone_id="UTC", locale="en-US", **{**target.options, "java_script_enabled": False}
    )
    context.set_default_navigation_timeout(120_000)
    page, before = context.new_page(), activities(fresh)
    try:
        page.goto(f"{fresh.base}/sign-in")
        page.fill("input[name=password]", PASSWORD)
        page.press("input[name=password]", "Enter")
        page.goto(f"{fresh.base}/week/{MONDAY}")
        with page.expect_navigation():
            page.locator(REMOVE).filter(visible=True).first.click()
        assert activities(fresh) == before - 1
    finally:
        context.close()
