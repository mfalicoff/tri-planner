"""Settings → Connections → Notifications: turning them on with a place to send them, what to be told, the quiet
hours, a test, and turning them off (`notifications.py`, `notify_ntfy.py`)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..core.secret_box import SecretBox, SecretError
from ..core.settings import parse_clock
from ..replanning import notices
from ..replanning.notices import Prefs
from ..sending import notifications, notify_ntfy
from ..storage.sync_status import when
from .site import Site

PATH = "/settings/connections/notifications"

SAVED = {
    "on": "Notifications are on. Send a test to see that they arrive.",
    "saved": "Saved.",
    "token": "Saved. The access token was the old server's, so it is forgotten. Paste the new one's if it needs one.",
    "test": "Test sent. It should be on your phone in a moment.",
    "off": "Notifications are off. The topic, the token and anything waiting are forgotten.",
}

# (preference, the switch's words, what it covers, the short words of the Connections row)
KINDS = (
    (
        "moved",
        "A session the app moved, made easy or dropped",
        "In the next 7 days, and why: the forecast, a missed session, your calendar. One message for one re-plan, "
        "never about a change you made yourself.",
        "moved sessions",
    ),
    (
        "readiness",
        "Low readiness on a day with a hard session",
        "Once that day, before the session, with what the plan did about it.",
        "low readiness",
    ),
    (
        "sync",
        "A sync that keeps failing, or a Garmin key about to expire",
        "After 6 hours of failures, and once more when it works again. The key, 14 days before.",
        "failing syncs",
    ),
)


def view(site: Site, saved: str | None = None, chosen: Prefs | None = None) -> dict:
    """What the page shows: never the saved topic or token. ``chosen`` is a refused form's."""
    store = site.store
    on = notices.is_on(store)
    p = chosen or notices.prefs(store) or Prefs(server=notify_ntfy.PUBLIC_SERVER)
    topic, token = (store.saved_secret(n) for n in (notices.TOPIC_NAME, notifications.TOKEN_NAME))
    last = notifications.last_send(store) if on else None
    at = when(last[0], site.now(), store.settings().zone()) if last else None
    return {
        "on": on,
        "saved": SAVED.get(saved or "") if on != (saved == "off") else None,
        "problem": None,
        "server": p.server,
        # A new one each time the page opens, until one is saved: the browser is the only place that has it.
        "topic": "" if on else notify_ntfy.new_topic(),
        "topic_last4": topic.last4 if topic else None,
        "has_token": token is not None,
        "token_last4": token.last4 if token else None,
        "kinds": [
            {"key": key, "label": label, "hint": hint, "short": short, "checked": p.wants(key)}
            for key, label, hint, short in KINDS
        ],
        "quiet": p.quiet,
        "quiet_from": f"{p.quiet_from:%H:%M}",
        "quiet_to": f"{p.quiet_to:%H:%M}",
        "last": at,
        "error": last[1] if last else None,
        "link": notifications.site_address(),
    }


def _typed(form) -> Prefs:
    """The form's choices as typed, for the page when something in it is refused."""
    p = Prefs(server=str(form.get("server") or "").strip()[:300], quiet="quiet" in form)
    for key, *_ in KINDS:
        setattr(p, key, key in form)
    for name in ("quiet_from", "quiet_to"):
        try:
            setattr(p, name, parse_clock(str(form.get(name) or "")))
        except ValueError:
            pass
    return p


def install(
    app: FastAPI,
    site: Site,
    box: Callable[[], tuple[SecretBox | None, str | None]],
    open_channel: notifications.Open,
    page: Callable[..., object],
) -> None:
    """``page`` renders the connection's page with what it shows changed (a refused form)."""
    store = site.store
    notices.ensure_tables(store)

    @app.post("/settings/notifications")
    async def save_notifications(request: Request):
        form = await request.form()
        was_on = notices.is_on(store)
        typed = _typed(form)
        topic, token = str(form.get("topic") or "").strip(), str(form.get("token") or "").strip()
        try:
            chosen = typed.model_copy(update={"server": notify_ntfy.clean_server(typed.server)})
            if chosen.quiet:
                for name in ("quiet_from", "quiet_to"):
                    try:
                        parse_clock(str(form.get(name) or ""))
                    except ValueError:
                        raise ValueError("Give the quiet hours as times, such as 22:00 and 7:00.") from None
            topic = notify_ntfy.clean_topic(topic) if topic else ""
            forgot = notifications.save(store, box()[0], chosen, topic, notify_ntfy.clean_token(token))
        except (ValueError, SecretError) as e:
            shown = view(site, chosen=typed)
            # The topic typed comes back to be corrected; the token has to be pasted again.
            return page(request, shown | {"problem": str(e), "topic": topic[:200] or shown["topic"]})
        saved = "token" if forgot else "saved" if was_on else "on"
        return RedirectResponse(f"{PATH}?notify={saved}", status_code=303)

    @app.post("/settings/notifications/test")
    async def test_notifications():
        if not notices.is_on(store):
            return RedirectResponse(PATH, status_code=303)
        error = await run_in_threadpool(notifications.send_test, store, lambda: box()[0], open_channel, site.now())
        return RedirectResponse(PATH if error else f"{PATH}?notify=test", status_code=303)

    @app.post("/settings/notifications/off")
    def notifications_off():
        notifications.turn_off(store)
        return RedirectResponse(f"{PATH}?notify=off", status_code=303)
