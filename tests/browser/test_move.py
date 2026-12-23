"""Move… on a phone (the sheet: the day, then the time) and on a desktop (the dialog), in every engine: the session goes
to the day and time picked. Review shows that place, and Apply keeps it there. Three moves: to another day, to another
time on the same day, and one the owner reported, a session that started earlier today (not done) to a later day."""

import re
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import quote

import pytest
from conftest import MONDAY, _make_app, copy_db, open_page, serve
from test_flows import go

from tri_planner.core.settings import DAY_NAMES
from tri_planner.core.wording import format_clock
from tri_planner.storage.store import Store

WEEK = date.fromisoformat(MONDAY)
WEDNESDAY = 2  # the seeded instance's today


def placed(store, sid: str):
    return next(p for p in store.schedule(WEEK).placements if p.session.id == sid)


def sheet_days(page, base: str, key: str) -> list[int]:
    """The days Move… offers, from the week's own page (the sheet's links)."""
    html = page.request.get(f"{base}/week/{MONDAY}?move={quote(key, safe='')}").text()
    return [int(d) for d in re.findall(rf"\?move={re.escape(quote(key, safe=''))}&amp;day=(\d)\" data-sheet", html)]


def offered_times(page, base: str, key: str, day: int) -> list[str]:
    """The times Move… offers on ``day`` ("Evening@17:15"), as its form posts them; none on a day it doesn't offer
    (the sheet then stays on its days)."""
    html = page.request.get(f"{base}/week/{MONDAY}?move={quote(key, safe='')}&day={day}").text()
    if '<form class="sh-form"' not in html:
        return []
    form = html[html.index('<form class="sh-form"') :]
    return re.findall(r'name="where" value="([^"]+)"', form[: form.index("</form>")])


def move_through_the_page(page, base: str, key: str, day: int, where: str, phone: bool) -> None:
    """Move… as the athlete does it: the session's menu, the day, the time, then Move into draft."""
    page.goto(f"{base}/week/{MONDAY}")
    if phone:
        page.locator(f'a.card-more[data-key="{key}"]').filter(visible=True).first.click()
        sheet = page.locator("#sheet .sheet")
        sheet.locator("a", has_text="Move to another day or time…").click()
        sheet.locator(".days-list").wait_for()
        sheet.locator(f'a.dl[href$="day={day}"]').click()
        sheet.locator(".tpick").wait_for()
        sheet.locator(f'label.q:has(input[value="{where}"])').click()
        go(page, sheet.locator("button", has_text="Move into draft"))
    else:
        # The card's menu, from the keyboard: its button shows only while the card is hovered or focused.
        summary = page.locator(f'details.card-more[data-key="{key}"] > summary').filter(visible=True).first
        summary.focus()
        page.keyboard.press("Enter")
        go(page, summary.locator("xpath=..").locator('[role="menuitem"]', has_text="Move…"))
        panel = page.locator("#move")
        go(page, panel.locator(f'a.chip[href$="day={day}#move"]'))
        # The page under a phone's sheet goes inert; the desktop's dialog never does (WebKit once ran the script first).
        assert panel.evaluate("e => !e.closest('[inert]')"), "the Move… dialog is inert"
        panel.locator(f'label.q:has(input[value="{where}"])').click()
        go(page, panel.locator("button", has_text="Move into draft"))


def review_then_apply(page, capture, route: str, phone: bool) -> None:
    """Review (the phone's sheet, the desktop's draft) shows the move to the place picked; then Apply."""
    if phone:
        bar = page.locator(".draft-bar")
        bar.locator("a", has_text="Review").click()
        rows = page.locator("#sheet .chg .m")
        rows.first.wait_for()
        assert any(t.startswith(route + " · ") for t in rows.all_inner_texts()), (route, rows.all_inner_texts())
        capture(page, "review")
        go(page, page.locator('#sheet form[action$="/draft/apply"] button'))
    else:
        draft = page.locator("#draft")
        draft.wait_for()
        texts = [re.sub(r"\s+", " ", t) for t in draft.locator(".move-item .route").all_text_contents()]
        start, end = route.split(" → ")
        assert f"{start}{end}" in [t.strip() for t in texts], (route, texts)
        capture(page, "draft")
        go(page, page.locator("a.btn-primary", has_text="Apply draft").filter(visible=True).first)
        go(page, page.locator('form[action$="/draft/apply"] button').filter(visible=True).first)
    assert page.locator(".draft-bar, .draft-actions").count() == 0


def check_move(target, base: str, store, capture, sid: str, day: int, where: str) -> None:
    page = open_page(target, base)
    try:
        was = placed(store, sid)
        key = f"s:{sid}"
        at = time.fromisoformat(where.split("@")[1].zfill(5))
        move_through_the_page(page, base, key, day, where, target.phone)
        route = f"{DAY_NAMES[was.day]} {format_clock(was.start)} → {DAY_NAMES[day]} {format_clock(at)}"
        review_then_apply(page, capture, route, target.phone)
        now = placed(store, sid)
        assert (now.day, now.start) == (day, at), f"{sid} is on {DAY_NAMES[now.day]} {format_clock(now.start)}"
        assert not page.js_errors, page.js_errors
    finally:
        page.context.close()


def candidates(store) -> list:
    return [p for p in store.schedule(WEEK).placements if p.day >= WEDNESDAY and p.minutes]


def test_move_to_another_day(target, fresh, capture):
    page = open_page(target, fresh.base)
    try:
        for p in candidates(fresh.store):
            key = f"s:{p.session.id}"
            other = [d for d in sheet_days(page, fresh.base, key) if d != p.day]
            if other and (times := offered_times(page, fresh.base, key, other[0])):
                day, where = other[0], times[-1]
                break
        else:
            pytest.fail("no session can go to another day")
    finally:
        page.context.close()
    check_move(target, fresh.base, fresh.store, capture, p.session.id, day, where)


def test_move_to_another_time_the_same_day(target, fresh, capture):
    page = open_page(target, fresh.base)
    try:
        for p in candidates(fresh.store):
            key = f"s:{p.session.id}"
            # The solved week varies between solves: only a session whose own day Move… still offers (one that
            # started before the fixed now, say, isn't) can go to another time on it.
            if p.day not in sheet_days(page, fresh.base, key):
                continue
            times = [
                w for w in offered_times(page, fresh.base, key, p.day) if not w.endswith(f"@{format_clock(p.start)}")
            ]
            if times:
                where = times[-1]
                break
        else:
            pytest.fail("no session can go to another time on its day")
    finally:
        page.context.close()
    check_move(target, fresh.base, fresh.store, capture, p.session.id, p.day, where)


@pytest.fixture
def started(seeded_db, tmp_path):
    """The seeded instance a quarter hour after Wednesday's first session started, not done: the owner's case."""
    db = copy_db(seeded_db, tmp_path / "t.db")
    store = Store(db)
    first = min((p for p in store.schedule(WEEK).placements if p.day == WEDNESDAY), key=lambda p: p.start)
    store.close()
    now = datetime.combine(WEEK + timedelta(days=WEDNESDAY), first.start, tzinfo=UTC) + timedelta(minutes=15)
    with serve(_make_app(db, today=now.date(), now=now)) as instance:
        yield instance, first


def test_move_a_session_that_started_today_to_a_later_day(target, started, capture):
    instance, first = started
    key = f"s:{first.session.id}"
    page = open_page(target, instance.base)
    try:
        days = [d for d in sheet_days(page, instance.base, key) if d > WEDNESDAY]
        assert days, "Move… offers a later day for a session that started and isn't done"
        day = days[0]
        where = offered_times(page, instance.base, key, day)[-1]
    finally:
        page.context.close()
    check_move(target, instance.base, instance.store, capture, first.session.id, day, where)
