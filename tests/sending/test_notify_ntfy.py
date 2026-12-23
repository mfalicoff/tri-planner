"""Sending through ntfy (`notify_ntfy.py`) to a made-up server on this machine: what is sent, where it may go, and what
counts as sent. No test looks up a real name or reaches the internet."""

import json
import re
import socket
import threading
import time
from contextlib import contextmanager

import pytest
from test_calendar_fetch import NoTimer, certificate, https_server  # noqa: F401  (the certificate is a fixture)

from tri_planner.sending.notifications import Message, NotSent
from tri_planner.sending.notify_ntfy import Ntfy, clean_server, new_topic

TOPIC, TOKEN = "madeuptopicfortests00Wxyz", "tk_madeuptokenfortests9876"
HOME, PUBLIC = "192.168.1.20", "93.184.216.34"
MESSAGE = Message("Long ride moved – now", "Saturday 8:00 → Sunday", "https://tri.example.com/week/2027-04-26")
KEPT = json.dumps({"id": "a", "event": "message", "topic": TOPIC}).encode()


def answer(status="200 OK", body=KEPT, *headers) -> bytes:
    return "\r\n".join([f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *headers, "", ""]).encode() + body


@contextmanager
def server(*answers: bytes, drip: float = 0, context=None):
    """Reads each request whole, answers it, and keeps it."""
    sock = socket.create_server(("127.0.0.1", 0))
    asked: list[bytes] = []

    def serve(conn, said: bytes) -> None:
        got = b""
        while b"\r\n\r\n" not in got or len(got.partition(b"\r\n\r\n")[2]) < _length(got):
            more = conn.recv(65536)
            if not more:
                break
            got += more
        asked.append(got)
        for part in [said[i : i + 1] for i in range(len(said))] if drip else [said]:
            conn.sendall(part)
            time.sleep(drip)

    def run() -> None:
        for said in answers:
            try:
                conn, _ = sock.accept()
                with conn:
                    if context is None:
                        serve(conn, said)
                    else:
                        with context.wrap_socket(conn, server_side=True) as tls:
                            serve(tls, said)
            except OSError:
                pass

    threading.Thread(target=run, daemon=True).start()
    try:
        yield sock.getsockname()[1], asked
    finally:
        sock.close()


def _length(got: bytes) -> int:
    return int(re.search(rb"Content-Length: (\d+)", got).group(1))


def ntfy(port, address="http://ntfy.example:8080", addresses=(HOME,), connected=None, **kw):
    def connect(at, timeout):
        if connected is not None:
            connected.append(at)
        return socket.create_connection(("127.0.0.1", port), timeout)

    return Ntfy(address, TOPIC, TOKEN, resolve=lambda host, p: list(addresses), connect=connect, **kw)


def failed(channel) -> NotSent:
    with pytest.raises(NotSent) as e:
        channel.send(MESSAGE)
    for secret in (TOPIC, TOKEN, "ntfy.example"):
        assert secret not in str(e.value)
    assert e.value.__cause__ is None
    return e.value


def test_it_posts_json_to_the_root_with_the_topic_in_no_address():
    connected = []
    with server(answer()) as (port, asked):
        ntfy(port, connected=connected).send(MESSAGE)
    head, _, body = asked[0].partition(b"\r\n\r\n")
    assert connected == [(HOME, 8080)]
    assert head.startswith(b"POST / HTTP/1.1\r\nHost: ntfy.example:8080\r\n") and TOPIC.encode() not in head
    assert f"Authorization: Bearer {TOKEN}".encode() in head and b"tri" not in head.lower()
    assert json.loads(body) == {
        "topic": TOPIC, "title": MESSAGE.title, "message": MESSAGE.text, "click": MESSAGE.link,
    }  # fmt: skip


@pytest.mark.parametrize("address", ["169.254.169.254", "fe80::1", "224.0.0.1", "0.0.0.0", "nonsense"])
def test_special_addresses_are_refused_and_home_ones_arent(address):
    connected = []
    e = failed(ntfy(1, addresses=(HOME, address), connected=connected))
    assert "doesn't send to" in str(e) and not e.again and connected == []
    for home in ("127.0.0.1", "10.0.0.5", "100.64.0.3", "fd12::5"):
        with server(answer()) as (port, _):
            ntfy(port, addresses=(home,)).send(MESSAGE)


def test_plain_http_never_crosses_the_internet():
    connected = []
    e = failed(ntfy(1, addresses=(PUBLIC,), connected=connected))
    assert "https://" in str(e) and not e.again and connected == []


def test_https_checks_the_certificate(certificate):  # noqa: F811
    server_side, trusted = certificate
    with server(answer(), context=server_side) as (port, asked):
        ntfy(port, "https://calendar.example", (PUBLIC,), context=trusted).send(MESSAGE)
        assert len(asked) == 1
    with server(answer(), context=server_side) as (port, asked):
        e = failed(ntfy(port, "https://calendar.example", (PUBLIC,)))
    assert "certificate" in str(e) and e.again and asked == []


@pytest.mark.parametrize(
    ("said", "words", "again"),
    [
        (answer("401 Unauthorized"), "refused", False),
        (answer("403 Forbidden"), "refused", False),
        (answer("429 Too Many Requests"), "too many", True),
        (answer("500 Oh"), "500", True),
        (answer("404 Not Found"), "404", False),
        (answer("302 Found", b"", "Location: http://10.0.0.1/"), "another address", False),
        (answer(body=b"<html>hello</html>"), "not as an ntfy server", False),
    ],
)
def test_what_the_server_says(said, words, again):
    with server(said, answer()) as (port, asked):
        e = failed(ntfy(port))
    assert words in str(e) and (e.again, e.unsure) == (again, False)
    assert len(asked) == 1  # a redirect isn't followed


def test_no_answer_after_sending_isnt_tried_again_and_no_connection_is():
    with server(b"") as (port, asked):
        e = failed(ntfy(port))
    assert asked and e.unsure and not e.again
    with server(answer(), drip=0.05) as (port, _):
        e = failed(ntfy(port, seconds=0.5))
    assert e.unsure
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    e = failed(ntfy(port))
    assert e.again and not e.unsure

    def lost(host, port):
        raise OSError(f"no such host {host}")

    assert failed(Ntfy("https://ntfy.example", TOPIC, resolve=lost)).again


@pytest.mark.parametrize(
    ("error", "wait", "words"),
    [
        (TimeoutError(), 0, "took too long to answer"),
        (ConnectionResetError(), 0.2, "took too long to answer"),  # dropped after the time limit
        (ConnectionRefusedError(), 0, "can't be reached"),
    ],
)
def test_a_connection_that_fails_says_why_and_is_tried_again(error, wait, words):
    def connect(at, timeout):
        time.sleep(wait)
        raise error

    e = failed(Ntfy("https://ntfy.example", TOPIC, TOKEN, lambda host, port: [PUBLIC], connect, seconds=0.1))
    assert words in str(e) and e.again and not e.unsure


@pytest.mark.parametrize("timer", [True, False])
def test_a_handshake_that_runs_out_of_time_is_too_long_whichever_limit_ends_it(certificate, monkeypatch, timer):  # noqa: F811
    server_side, trusted = certificate
    if not timer:  # the socket's own timeout comes first
        monkeypatch.setattr("tri_planner.sources.calendar_fetch.threading.Timer", NoTimer)
    with https_server(server_side, "handshake") as port:
        e = failed(ntfy(port, "https://calendar.example", (PUBLIC,), context=trusted, seconds=0.6))
    assert "took too long to answer" in str(e) and e.again and not e.unsure


def test_addresses_and_topics():
    assert clean_server(" https://ntfy.sh/ ") == "https://ntfy.sh"
    assert clean_server("http://192.168.1.20:8080") == "http://192.168.1.20:8080"
    for bad in ("https://me:pw@ntfy.example", "https://ntfy.sh/topic", "https://ntfy.sh/?x=1", "file:///etc", ""):
        with pytest.raises(ValueError):
            clean_server(bad)
    assert new_topic() != new_topic() and len(new_topic()) == 30
    assert TOPIC not in repr(Ntfy("https://ntfy.sh", TOPIC, TOKEN)) and TOKEN not in repr(Ntfy("x", TOPIC, TOKEN))
