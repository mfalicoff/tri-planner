"""Who may use the address for agents (`agent_routes.py`): two tokens the athlete makes in Settings, one that only
reads and one that also changes the plan. Off until there is one.

Only a token's SHA-256 hash and its last 4 characters are stored, with when it was last used and what it changed last;
the token itself is shown for a few minutes after it is made (`TokenRequests`, as Apple Health's: a double-click makes
one). Revoke deletes it, and it stops at once. "Only answer from your home network or VPN" is on until turned off, and
reads the address as the calendar link does (`calendar_feed.client_address`).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum

from ..sources.health_import import SHOW_TOKEN_FOR
from ..storage.store import Store

PATH = "/mcp"
PRIVATE_STATE = "agents_private_only"
_FORM_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
# "Last used" is written at most this often: an agent reads several things in a row.
USED_EVERY = timedelta(minutes=1)

SCHEMA = """
create table if not exists agent_tokens (
    name text primary key,
    token_hash text not null,
    last4 text not null,
    created_at text not null,
    used_at text,
    changed_at text,
    changed text
);
"""


class Scope(StrEnum):
    READ = "read"
    CHANGE = "change"


@dataclass(frozen=True)
class Token:
    scope: Scope
    last4: str
    created_at: datetime
    used_at: datetime | None
    changed_at: datetime | None
    changed: str | None


def ensure_tables(store: Store) -> None:
    store.db.executescript(SCHEMA)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(store: Store, scope: Scope, now: datetime) -> str:
    """Make a token for ``scope``, in place of any it had, and return it."""
    token = f"tp_{scope.value}_{secrets.token_urlsafe(32)}"
    with store.db:
        revoke(store, scope)
        store.db.execute(
            "insert into agent_tokens (name, token_hash, last4, created_at) values (?, ?, ?, ?)",
            (scope.value, _hash(token), token[-4:], now.isoformat()),
        )
    return token


def revoke(store: Store, scope: Scope) -> None:
    with store.db:
        store.db.execute("delete from agent_tokens where name = ?", (scope.value,))


def check(store: Store, presented: str | None) -> Scope | None:
    """What ``presented`` may do, or None. Every hash is compared, each in constant time."""
    given, found = _hash(presented or ""), None
    for name, token_hash in store.db.execute("select name, token_hash from agent_tokens").fetchall():
        if hmac.compare_digest(given, token_hash):
            found = Scope(name)
    return found


def used(store: Store, scope: Scope, now: datetime) -> None:
    token = tokens(store).get(scope)
    if token is not None and (token.used_at is None or abs(now - token.used_at) >= USED_EVERY):
        with store.db:
            store.db.execute("update agent_tokens set used_at = ? where name = ?", (now.isoformat(), scope.value))


def changed(store: Store, what: str, now: datetime) -> None:
    """The change token's last change, for Settings."""
    with store.db:
        store.db.execute(
            "update agent_tokens set changed_at = ?, changed = ? where name = ?",
            (now.isoformat(), what, Scope.CHANGE.value),
        )


def tokens(store: Store) -> dict[Scope, Token]:
    def at(text: str | None) -> datetime | None:
        return datetime.fromisoformat(text) if text else None

    rows = store.db.execute("select name, last4, created_at, used_at, changed_at, changed from agent_tokens").fetchall()
    return {Scope(r[0]): Token(Scope(r[0]), r[1], at(r[2]), at(r[3]), at(r[4]), r[5]) for r in rows}


def private_only(store: Store) -> bool:
    return store.state(PRIVATE_STATE) != "off"


def set_private_only(store: Store, on: bool) -> None:
    store.set_state(PRIVATE_STATE, None if on else "off")


class TokenRequests:
    """One token per Create token form, however often it is posted (a double-click, a resubmitted form). It is kept in
    this process's memory for `SHOW_TOKEN_FOR`, so the page the post redirects to can show it: the address carries
    the form's id, never the token."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._made: dict[str, tuple[Scope, str, datetime]] = {}

    def create(self, store: Store, scope: Scope, form_id: str, now: datetime) -> str:
        """Make the form's token unless it was already, and return the id to show it under."""
        if not _FORM_ID.fullmatch(form_id):
            form_id = secrets.token_urlsafe(16)
        with self._lock:
            self._forget(now)
            if form_id not in self._made:
                self._made[form_id] = (scope, new_token(store, scope, now), now)
        return form_id

    def shown(self, store: Store, form_id: str | None, now: datetime) -> tuple[Scope, str] | None:
        """The token made under ``form_id`` while it is recent and still in force."""
        with self._lock:
            self._forget(now)
            made = self._made.get(form_id or "")
        return made[:2] if made is not None and check(store, made[1]) is made[0] else None

    def _forget(self, now: datetime) -> None:
        for key, (_, _, at) in list(self._made.items()):
            if not timedelta(0) <= now - at <= SHOW_TOKEN_FOR:
                del self._made[key]


@dataclass(frozen=True)
class Shown:
    """One token's row in Settings: its last 4 characters and a line about its use, or the token just made."""

    scope: str
    title: str
    text: str
    request: str  # a fresh id for its Create token form
    last4: str = ""
    use: str = ""
    token: str = ""


@dataclass(frozen=True)
class View:
    on: bool
    url: str
    private_only: bool
    rows: list[Shown]

    @property
    def secret(self) -> bool:
        return any(r.token for r in self.rows)


ROWS = (
    (
        Scope.READ,
        "Read only",
        "The season, each week and why it is as it is, what you did, and your load and readiness.",
    ),
    (
        Scope.CHANGE,
        "Read and change",
        "Also moves and adds sessions, gives a sport priority and sets days off. It shows you the week before and "
        "after first, the rules of the plan still hold, and every change has Undo on the Week page.",
    ),
)


def _when(t: datetime, now: datetime, tz: tzinfo) -> str:
    """ "today 7:12", or the day: "Feb 21"."""
    local = t.astimezone(tz)
    if local.date() == now.astimezone(tz).date():
        return f"today {local.hour}:{local.minute:02d}"
    return f"{local:%b} {local.day}"


def view(store: Store, url: str, now: datetime, tz: tzinfo, made: tuple[Scope, str] | None = None) -> View:
    found = tokens(store)
    rows = []
    for scope, title, text in ROWS:
        t = found.get(scope)
        use = ""
        if t is not None:
            use = f"Last used {_when(t.used_at, now, tz)}" if t.used_at else "Not used yet"
            if t.changed_at:
                use += f" · last change {_when(t.changed_at, now, tz)}: {t.changed}"
        new = made[1] if made is not None and made[0] is scope else ""
        rows.append(Shown(scope.value, title, text, secrets.token_urlsafe(16), t.last4 if t else "", use, new))
    return View(bool(found), url, private_only(store), rows)
