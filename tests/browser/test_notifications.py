"""Settings → Connections → Notifications in every engine: turned on with the topic the page makes up, a refused form,
and off again. Nothing is sent."""

from conftest import PHONE_WIDTH
from pages import too_wide

from tri_planner import notifications


def test_notifications_on_refused_and_off(target, own_page, fresh, capture, monkeypatch):
    monkeypatch.setenv("TRI_PLANNER_SECRET_KEY", "a-made-up-server-secret-for-tests-only-0123456789")
    page = own_page
    page.goto(f"{fresh.base}/settings/connections")
    page.get_by_role("link", name="Notifications").click()
    page.get_by_role("heading", name="Notifications", level=1).wait_for()
    assert len(page.get_by_label("Topic").input_value()) == 30
    for width in (PHONE_WIDTH, 320) if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        assert too_wide(page, width) is None
    capture(page, "off")
    page.get_by_role("checkbox", name="Low readiness on a day").uncheck()
    page.get_by_label("Server", exact=True).fill("https://ntfy.example/topic")
    page.get_by_role("button", name="Turn on notifications").click()
    assert "has a field of its own" in page.get_by_role("alert").inner_text()
    assert not page.get_by_role("checkbox", name="Low readiness on a day").is_checked()
    page.get_by_label("Server", exact=True).fill("https://ntfy.example")
    page.get_by_role("button", name="Turn on notifications").click()
    page.get_by_text("Notifications are on.").wait_for()
    chosen = notifications.prefs(fresh.store)
    assert chosen.server == "https://ntfy.example" and chosen.moved and not chosen.readiness
    capture(page, "on")
    page.get_by_role("button", name="Turn off").click()
    page.get_by_text("Notifications are off.").wait_for()
    assert not notifications.is_on(fresh.store)
