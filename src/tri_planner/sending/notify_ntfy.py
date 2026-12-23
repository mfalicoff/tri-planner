"""Sending a notification through ntfy (https://docs.ntfy.sh/publish/), one kind of `notifications.Channel`.

The athlete types the server's address, so it is reached with the calendar reader's care (`calendar_fetch.py`): the
name looked up once, every address it has checked, the connection made to a checked one, and one time limit for it all.
It differs on purpose in three ways. A private address is fine, since a server at home is the private way to do this;
only link-local ones (where cloud servers keep their credentials) and multicast stay refused. Plain http is only for
those private addresses, so the topic and the token never cross the internet in the clear. And no redirect is
followed: it would take both somewhere the athlete didn't choose. What the server answers is never shown.

The message goes as JSON to the server's root, so the topic is in no address (servers and proxies log those). The
topic and the token are secrets: no error here holds them, nor the server's address.
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import ssl
import threading
from dataclasses import dataclass, field
from ipaddress import ip_network
from time import monotonic
from urllib.parse import urlsplit

from ..sources.calendar_fetch import (
    CalendarError,
    Connect,
    Resolve,
    Target,
    _connect,
    opened,
    reachable,
    resolve_host,
    target,
    too_long,
)
from .notifications import Message, NotSent

PUBLIC_SERVER = "https://ntfy.sh"
SECONDS = 15.0
MOST = 64 * 1024  # of the answer: it only repeats the message
TOPIC = re.compile(r"[-_A-Za-z0-9]{1,64}")  # ntfy's own rule
_ANYWHERE = (ip_network("0.0.0.0/0"), ip_network("::/0"))


def new_topic() -> str:
    """A topic nobody can guess (120 random bits): on a public server it is all that keeps the messages private."""
    return secrets.token_hex(15)


def clean_server(text: str) -> str:
    """The server's address as it is kept, or a ValueError that says what's wrong with it."""
    text = text.strip().rstrip("/")
    try:
        to = target(text)
        parts = urlsplit(text)
    except (CalendarError, ValueError):
        raise ValueError("Give the server's address, such as https://ntfy.sh.") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("The server's address starts with https:// or http://.")
    if parts.path or parts.query or parts.fragment:
        raise ValueError("Give only the server's address, such as https://ntfy.sh. The topic has a field of its own.")
    return f"{to.scheme}://{to.authority}"


def clean_topic(text: str) -> str:
    text = text.strip()
    if not TOPIC.fullmatch(text):
        raise ValueError("A topic has only letters, digits, - and _, and at most 64 of them.")
    return text


def clean_token(text: str) -> str:
    text = text.strip()
    if len(text) > 200 or not re.fullmatch(r"[\x21-\x7e]*", text):
        raise ValueError("That isn't an ntfy access token. It starts with tk_.")
    return text


@dataclass(frozen=True)
class Ntfy:
    server: str
    topic: str = field(repr=False)
    token: str | None = field(default=None, repr=False)
    resolve: Resolve = field(default=resolve_host, repr=False)
    connect: Connect = field(default=_connect, repr=False)
    context: ssl.SSLContext | None = field(default=None, repr=False)
    seconds: float = SECONDS

    def send(self, message: Message) -> None:
        """Send it, or raise `NotSent`."""
        until = monotonic() + self.seconds
        try:
            to = target(self.server)
        except CalendarError:
            raise NotSent("The server's address isn't right.", again=False) from None
        addresses = self._addresses(to)
        data: dict = {"topic": self.topic, "title": message.title, "message": message.text}
        if message.link:
            data["click"] = message.link
        body = json.dumps(data).encode()
        late, sent = threading.Event(), False
        try:
            with opened(to, addresses, until, late, self.connect, self.context) as http_:
                http_.putrequest("POST", "/", skip_host=True, skip_accept_encoding=True)
                http_.putheader("Host", to.authority)
                http_.putheader("User-Agent", "notifier")
                http_.putheader("Content-Type", "application/json")
                http_.putheader("Content-Length", str(len(body)))
                if self.token:
                    http_.putheader("Authorization", f"Bearer {self.token}")
                http_.putheader("Connection", "close")
                sent = True  # from here on the server may have it
                http_.endheaders(body)
                with http_.getresponse() as response:
                    status = response.status
                    answer = response.read(MOST) if status == 200 else b""
        except ssl.SSLError as e:
            if sent:
                raise NotSent(UNSURE, again=False, unsure=True) from None
            words = (
                "took too long to answer" if too_long(e, until, late) else "doesn't have a certificate the app trusts"
            )
            raise NotSent(f"The server {words}.", again=True) from None
        except (OSError, http.client.HTTPException, ValueError) as e:
            if sent:
                raise NotSent(UNSURE, again=False, unsure=True) from None
            words = "took too long to answer" if too_long(e, until, late) else "can't be reached"
            raise NotSent(f"The server {words}.", again=True) from None
        self._check(status, answer)

    def _addresses(self, to: Target) -> list[str]:
        try:
            addresses = self.resolve(to.host, to.port)
        except (OSError, UnicodeError):
            raise NotSent("The server wasn't found.", again=True) from None
        if not addresses or not all(reachable(a, _ANYWHERE) for a in addresses):
            raise NotSent("The server's address leads somewhere the app doesn't send to.", again=False)
        if to.scheme == "http" and any(reachable(a) for a in addresses):
            raise NotSent(
                "The server is on the internet, so its address has to start with https://. Plain http:// is only for "
                "a server on your own network.",
                again=False,
            )
        return addresses

    @staticmethod
    def _check(status: int, answer: bytes) -> None:
        if status == 200:
            try:
                kept = json.loads(answer)
            except ValueError:
                kept = None
            if isinstance(kept, dict) and kept.get("event") == "message":
                return
            raise NotSent("That address answered, but not as an ntfy server does.", again=False)
        if status in (401, 403):
            raise NotSent("The server refused it: check the topic, and whether it needs an access token.", again=False)
        if status in (301, 302, 303, 307, 308):
            raise NotSent("The server sent the app to another address. Use that address here instead.", again=False)
        if status == 429:
            raise NotSent("The server says there were too many messages for now (429).", again=True)
        raise NotSent(f"The server answered with an error ({status}).", again=status >= 500)


UNSURE = "The server didn't answer after it was sent, so it may not have arrived. It isn't sent again, to avoid two."
