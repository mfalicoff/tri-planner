"""Fetching a calendar link safely.

The athlete pastes the link, so the server must not become a way into its own network: only http and https (webcal is
https), the name looked up once, every address it has checked, and the connection made to the address that was checked,
again on every redirect. Private, loopback, link-local and other special addresses are refused, unless the server's
owner listed their network in `TRI_PLANNER_CALENDAR_NETWORKS` (a calendar served at home); link-local ones, where cloud
servers keep their credentials, always are. The answer has a size limit and the whole fetch a time limit.

The link is a secret: no error here holds any part of it, and none keeps the exception that did.

`ics.py` reads the file it gets.
"""

from __future__ import annotations

import http.client
import ipaddress
import logging
import os
import socket
import ssl
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urljoin, urlsplit

from .ics import MAX_BYTES

NETWORKS_VAR = "TRI_PLANNER_CALENDAR_NETWORKS"
SECONDS = 25.0
REDIRECTS = 5
MAX_LINK = 4000
SCHEMES = {"http": "http", "https": "https", "webcal": "https", "webcals": "https"}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_GLOBAL_V6 = ipaddress.ip_network("2000::/3")  # the public IPv6 addresses; old site-local and others aren't in it

log = logging.getLogger(__name__)

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class CalendarError(Exception):
    """A calendar that couldn't be read. The message is worded for the athlete and never holds the link."""


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str
    port: int
    path: str

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == (443 if self.scheme == "https" else 80) else f"{host}:{self.port}"


def allowed_networks(environ=os.environ) -> tuple[Network, ...]:
    """The networks the server's owner lets calendar links reach, from `TRI_PLANNER_CALENDAR_NETWORKS` ("192.168.1.20,
    10.0.0.0/24"). None by default."""
    out = []
    for part in environ.get(NETWORKS_VAR, "").replace(";", ",").split(","):
        if part.strip():
            try:
                out.append(ipaddress.ip_network(part.strip(), strict=False))
            except ValueError:
                log.warning("%s has an entry that isn't a network: it is ignored", NETWORKS_VAR)
    return tuple(out)


def target(link: str) -> Target:
    """The link's parts, or a `CalendarError` that says what's wrong with it."""
    link = (link or "").strip()
    if len(link) > MAX_LINK or any(c.isspace() or not c.isprintable() for c in link):
        raise CalendarError("That isn't a calendar link.")
    try:
        parts = urlsplit(link)
        host, port = parts.hostname, parts.port
        scheme = SCHEMES.get(parts.scheme.lower())
        name = host.encode("idna").decode() if host and not host.isascii() else host
    except (ValueError, UnicodeError):
        raise CalendarError("That isn't a calendar link.") from None
    if scheme is None or not name:
        raise CalendarError("A calendar link starts with https://, http:// or webcal://.")
    if parts.username is not None or parts.password is not None:
        raise CalendarError("The link has a user name or password in it. Use the calendar's own private link.")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if not path.isascii():
        raise CalendarError("That isn't a calendar link.")
    return Target(scheme, name, port or (443 if scheme == "https" else 80), path)


def _inner(address: Address) -> list[Address]:
    """The address, and any IPv4 address it carries (mapped, 6to4, Teredo, NAT64): each has to pass."""
    out = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return [address.ipv4_mapped]
        if address.sixtofour:
            out.append(address.sixtofour)
        if address.teredo:
            out.extend(address.teredo)
        if address in _NAT64:
            out.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return out


def reachable(address: str, networks: tuple[Network, ...] = ()) -> bool:
    """Whether a calendar link may connect to ``address``: a public address, or one in ``networks``. Never a
    link-local, multicast or unspecified one."""
    try:
        found = _inner(ipaddress.ip_address(address.partition("%")[0]))
    except ValueError:
        return False
    for a in found:
        if a.is_link_local or a.is_multicast or a.is_unspecified:
            return False
        public = a.is_global and (a.version == 4 or a in _GLOBAL_V6 or a in _NAT64)
        if not public and not any(a.version == n.version and a in n for n in networks):
            return False
    return True


Resolve = Callable[[str, int], list[str]]
Connect = Callable[[tuple[str, int], float], socket.socket]


def resolve_host(host: str, port: int) -> list[str]:
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(f[4][0]) for f in found))


def _connect(address: tuple[str, int], timeout: float) -> socket.socket:
    return socket.create_connection(address, timeout)


class _Checked(http.client.HTTPConnection):
    """A connection to an address already checked: the name is only for the Host header and the certificate."""

    def __init__(self, to: Target, sock: socket.socket, timeout: float) -> None:
        super().__init__(to.host, to.port, timeout=timeout)
        self.sock = sock

    def connect(self) -> None:  # never by name again
        raise OSError("not connected")


def fetch(
    link: str,
    networks: tuple[Network, ...] | None = None,
    *,
    seconds: float = SECONDS,
    most: int = MAX_BYTES,
    resolve: Resolve = resolve_host,
    connect: Connect = _connect,
    context: ssl.SSLContext | None = None,
) -> bytes:
    """What the link gives. Raises `CalendarError` in words."""
    networks = allowed_networks() if networks is None else networks
    until = monotonic() + seconds
    to = target(link)
    where = f"{to.scheme}://{to.authority}{to.path}"
    for _ in range(REDIRECTS + 1):
        status, body, location = _get(to, networks, until, most, resolve, connect, context)
        if status == 200:
            return body
        if status not in (301, 302, 303, 307, 308) or not location:
            raise CalendarError(_refused(status))
        try:
            where = urljoin(where, location)
        except ValueError:
            raise CalendarError("The calendar's server sent the app somewhere it can't go.") from None
        after = target(where)
        if to.scheme == "https" and after.scheme == "http":
            raise CalendarError("The calendar's server sent the app to a page that isn't encrypted.")
        to = after
    raise CalendarError("The link redirects too many times.")


def _refused(status: int) -> str:
    if status in (404, 410):
        return "The link no longer works. Copy a new one from the calendar."
    if status in (401, 403):
        return "The calendar refused the link. Copy its private link again."
    return f"The calendar's server answered with an error ({status})."


def too_long(e: Exception, until: float, late: threading.Event) -> bool:
    """Whether a connection from `opened` failed for running out of time. The socket's own timeout ends at the same
    moment as the timer there, and either can come first."""
    return late.is_set() or isinstance(e, TimeoutError) or monotonic() >= until


@contextmanager
def opened(
    to: Target,
    addresses: list[str],
    until: float,
    late: threading.Event,
    connect: Connect = _connect,
    context: ssl.SSLContext | None = None,
) -> Iterator[http.client.HTTPConnection]:
    """A connection to the first of the ``addresses`` (already checked) that answers, closed at ``until`` (monotonic)
    whatever the server does, the TLS handshake included; ``late`` says it was. `notify_ntfy.py` sends through it."""
    sock = timer = None
    try:
        for i, address in enumerate(addresses):
            try:
                sock = connect((address, to.port), max(0.1, min(until - monotonic(), 10)))
                break
            except OSError:
                if i == len(addresses) - 1:
                    raise
        assert sock is not None
        if to.scheme == "https":
            # The handshake waits until the time limit below is on. Wrapping takes the connection over from the plain
            # socket, so the limit has to end the wrapped one.
            sock = (context or ssl.create_default_context()).wrap_socket(
                sock, server_hostname=to.host, do_handshake_on_connect=False
            )
        open_ = sock

        def stop() -> None:
            # A server that sends a byte at a time never trips the socket's own timeout. The connection itself is shut
            # down (not `SSLSocket.shutdown`, which also drops the TLS state being read), which wakes a waiting read.
            late.set()
            try:
                socket.socket.shutdown(open_, socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(max(0.1, until - monotonic()), stop)
        timer.daemon = True
        timer.start()
        sock.settimeout(max(0.1, until - monotonic()))
        if isinstance(sock, ssl.SSLSocket):
            sock.do_handshake()
        yield _Checked(to, sock, max(0.1, until - monotonic()))
    finally:
        if timer is not None:
            timer.cancel()
        if sock is not None:
            sock.close()


def _get(to: Target, networks, until, most, resolve, connect, context) -> tuple[int, bytes, str | None]:
    try:
        addresses = resolve(to.host, to.port)
    except (OSError, UnicodeError):
        raise CalendarError("The calendar's server wasn't found.") from None
    if not addresses or not all(reachable(a, networks) for a in addresses):
        raise CalendarError(
            "The link points into a private network, which the app doesn't read. The server's owner can allow it "
            "(see the self-hosting guide)."
        )
    if until - monotonic() <= 0:
        raise CalendarError("The calendar's server took too long to answer.")
    late = threading.Event()
    try:
        with opened(to, addresses, until, late, connect, context) as http_:
            http_.putrequest("GET", to.path, skip_host=True, skip_accept_encoding=True)
            http_.putheader("Host", to.authority)
            http_.putheader("User-Agent", "calendar-reader")
            http_.putheader("Accept", "text/calendar, */*;q=0.5")
            http_.putheader("Accept-Encoding", "identity")
            http_.putheader("Connection", "close")
            http_.endheaders()
            with http_.getresponse() as response:
                if response.status != 200:
                    return response.status, b"", response.getheader("Location")
                if (response.getheader("Content-Encoding") or "identity").lower() != "identity":
                    raise CalendarError("The calendar's server answered in a form the app can't read.")
                body = response.read(most + 1)
                length = response.getheader("Content-Length")
                if late.is_set():
                    raise CalendarError("The calendar's server took too long to answer.")
                if len(body) > most:
                    raise CalendarError("The calendar is too large to read.")
                if length and length.isdigit() and len(body) < int(length):
                    raise CalendarError("The calendar's server stopped before the end of the calendar.")
                return 200, body, None
    except CalendarError:
        raise
    except ssl.SSLError as e:
        words = "took too long to answer" if too_long(e, until, late) else "doesn't have a certificate the app trusts"
        raise CalendarError(f"The calendar's server {words}.") from None
    except (OSError, http.client.HTTPException, ValueError) as e:
        words = "took too long to answer" if too_long(e, until, late) else "didn't answer"
        raise CalendarError(f"The calendar's server {words}.") from None
