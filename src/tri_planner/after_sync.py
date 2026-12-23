"""The hourly Garmin sync and what follows it: the readiness of the days it brought, the weather of its activities, the
watch's effort from their files, then the rules that change the plan.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from . import garmin, readiness
from .jobs import Job
from .load import READ_AFTER_SYNC, read_fits
from .notices import watching
from .secret_box import SecretBox
from .service import adapt_after_sync
from .session_weather import keep_after
from .store import Store


def garmin_job(
    store: Store,
    secret_box: Callable[[], SecretBox | None],
    connect: garmin.Connect,
    today: Callable[[], date],
    now: Callable[[], datetime] | None = None,
) -> Job:
    def then() -> None:
        keep_after(store, now() if now else None)
        read_fits(store, store.unread_fits(READ_AFTER_SYNC))
        # The rules that change the plan read what the sync brought (`adaptation.py`).
        with watching(store, today(), now() if now else None, "sync"):
            adapt_after_sync(store, today(), now() if now else None)

    return garmin.sync_job(store, secret_box, connect, today, score=readiness.refresh, then=then)
