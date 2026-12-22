"""Fetching a calendar link (`calendar_fetch.py`): what it refuses, against a made-up server on this machine that the
tests' own connector reaches. No test looks up a real name or reaches the internet."""

import socket
import threading
import time
from contextlib import contextmanager
from ipaddress import ip_network

import pytest

from tri_planner.calendar_fetch import CalendarError, allowed_networks, fetch, reachable, target

PUBLIC = "93.184.216.34"
LINK = "http://calendar.example/private-abc123/basic.ics"


@contextmanager
def server(*answers: bytes, drip: float = 0):
    """Answers each connection in turn, and keeps what was asked."""
    sock = socket.create_server(("127.0.0.1", 0))
    asked: list[bytes] = []

    def run():
        for answer in answers:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with conn:
                asked.append(conn.recv(65536))
                try:
                    if drip:
                        for i in range(len(answer)):
                            conn.sendall(answer[i : i + 1])
                            time.sleep(drip)
                    else:
                        conn.sendall(answer)
                except OSError:
                    pass

    threading.Thread(target=run, daemon=True).start()
    try:
        yield sock.getsockname()[1], asked
    finally:
        sock.close()


def ok(body: bytes, *headers: str) -> bytes:
    return "\r\n".join(["HTTP/1.1 200 OK", f"Content-Length: {len(body)}", *headers, "", ""]).encode() + body


def to(where: str) -> bytes:
    return f"HTTP/1.1 302 Found\r\nLocation: {where}\r\nContent-Length: 0\r\n\r\n".encode()


def get(port, link=LINK, addresses=(PUBLIC,), networks=(), connected=None, **kw):
    names = addresses if callable(addresses) else lambda host, _: list(addresses)

    def connect(address, timeout):
        if connected is not None:
            connected.append(address)
        return socket.create_connection(("127.0.0.1", port), timeout)

    return fetch(link, networks, resolve=names, connect=connect, **kw)


def test_it_connects_to_the_address_it_checked():
    connected = []
    with server(ok(b"hello")) as (port, asked):
        assert get(port, connected=connected) == b"hello"
    assert connected == [(PUBLIC, 80)]
    assert asked[0].startswith(b"GET /private-abc123/basic.ics HTTP/1.1\r\nHost: calendar.example\r\n")
    assert b"tri" not in asked[0].lower()  # a generic client name


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.5", "192.168.1.4", "172.16.3.3", "169.254.169.254", "100.100.100.200", "0.0.0.0", "::1",
     "fe80::1", "fd00:ec2::254", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::",
     "fec0::1", "::127.0.0.1", "224.0.0.1", "nonsense"],
)  # fmt: skip
def test_private_and_special_addresses_are_refused(address):
    assert reachable("2606:4700::1111") and reachable("64:ff9b::808:808")
    assert not reachable(address)
    with pytest.raises(CalendarError, match="private network"):
        get(1, addresses=(PUBLIC, address))


def test_a_redirect_is_checked_again():
    def names(host, _):
        return ["10.0.0.1"] if host == "inside.example" else [PUBLIC]

    with server(to("http://inside.example/x.ics")) as (port, _), pytest.raises(CalendarError, match="private network"):
        get(port, addresses=names)
    with server(to("/moved.ics"), ok(b"there")) as (port, asked):
        assert get(port) == b"there"
    assert asked[1].startswith(b"GET /moved.ics ")
    with server(*[to("/again.ics")] * 7) as (port, _), pytest.raises(CalendarError, match="too many times"):
        get(port)
    with server(to("file:///etc/passwd")) as (port, _), pytest.raises(CalendarError, match="starts with"):
        get(port)


def test_a_home_network_only_when_the_server_allows_it():
    assert allowed_networks({}) == ()
    home = allowed_networks({"TRI_PLANNER_CALENDAR_NETWORKS": "192.168.1.0/24, nonsense"})
    assert home == (ip_network("192.168.1.0/24"),)
    assert reachable("192.168.1.20", home) and not reachable("192.168.2.20", home)
    # Where cloud servers keep their credentials: never.
    assert not reachable("169.254.169.254", (ip_network("0.0.0.0/0"),))
    with server(ok(b"mine")) as (port, _):
        assert get(port, addresses=("192.168.1.20",), networks=home) == b"mine"


def test_size_and_time_limits():
    with server(ok(b"x" * 5000)) as (port, _), pytest.raises(CalendarError, match="too large"):
        get(port, most=1000)
    began = time.perf_counter()
    with server(ok(b"x" * 5000), drip=0.05) as (port, _), pytest.raises(CalendarError, match="too long"):
        get(port, seconds=0.6)
    assert time.perf_counter() - began < 5
    with server(ok(b"short", "X: y").replace(b"Length: 5", b"Length: 50")) as (port, _), pytest.raises(CalendarError):
        get(port)


@pytest.mark.parametrize("link", ["ftp://a.example/x", "file:///etc/passwd", "calendar", "https://", "http://a b/", ""])
def test_links_that_are_not_calendar_links(link):
    with pytest.raises(CalendarError):
        target(link)


def test_webcal_is_https():
    assert (target("webcal://a.example/x").scheme, target("webcal://a.example/x").port) == ("https", 443)


def test_no_error_holds_the_link():
    def lost(host, port):
        raise OSError(f"no such host {host}")

    secret = "private-abc123"
    errors = []
    for answer, kw in (
        (b"HTTP/1.1 404 Not Found\r\n\r\n", {}),
        (b"HTTP/1.1 500 Oh\r\n\r\n", {}),
        (b"garbage", {}),
        (to(f"http://calendar.example:bad/{secret}"), {}),
        (b"", {"addresses": lost}),
        (b"", {"addresses": ("127.0.0.1",)}),
    ):
        with server(answer) as (port, _), pytest.raises(CalendarError) as e:
            get(port, **kw)
        errors.append(e.value)
    for e in errors:
        assert secret not in str(e) and "calendar.example" not in str(e)
        assert e.__cause__ is None and e.__suppress_context__ or e.__context__ is None
