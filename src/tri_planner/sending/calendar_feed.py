"""The planned training as a calendar subscription (iCalendar, RFC 5545), for Apple Calendar on the home network.

Settings, Calendar turns on a private link, ``webcal://<this instance>/cal/<token>.ics``. Apple Calendar fetches it
from the phone or Mac itself, about every hour, so the link only has to work where those devices reach the app: the
home network or a VPN such as Tailscale. Nothing here needs a public endpoint.

The feed holds the planned swim, bike, run and strength sessions (bricks, tests and commute legs, a session on the
commute as one event per part) from two weeks ago to the end of the season, and never other activities: they are the
schedule's fixed events, not its placements, and one that counts as a sport takes a session's place in the plan
rather than being one. Each event's UID is its week and session (and part), so a move or a re-plan updates the event
on the next refresh instead of adding another, and a dropped session disappears. Times are in UTC, from the clock each
day is planned in: home's, or a trip's on its days away (`WeekEdits.zone_on`).

The token: 256 random bits, stored encrypted with the server secret like the other keys (`secret_box`), so the link
can be shown again; compared in constant time; regenerated or forgotten from Settings. A wrong or missing token, a
request from a public address while "Only answer from your home network or VPN" is on (the default), or one over the
rate limit gets a bare 404 or 429 that says nothing about the app. The endpoint serves the feed and nothing else.

A reverse proxy in front hides the client's address: the app reads ``X-Forwarded-For`` only from the proxies named in
``TRI_PLANNER_TRUSTED_PROXIES`` (addresses or networks). A forwarded request from any other peer is refused while the
private-networks check is on, since its real client can't be known (docs/self-hosting.md, "Apple Calendar").
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
import threading
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response

from ..core.secret_box import SecretBox, SecretError
from ..core.settings import Settings
from ..planning import commute_view, places
from ..planning.places import place
from ..planning.plan import is_past, race_pace
from ..planning.planner import week_settings
from ..planning.sessions import Session, Sport
from ..planning.week_types import Placement
from ..planning.workouts import describe, for_session
from ..replanning.service import all_weeks, week_schedule
from ..storage.store import Store
from .send_workouts import when

SECRET = "calendar"
PREFIX = "/cal/"
SUFFIX = ".ics"
# 32 bytes: 256 random bits, 43 URL-safe characters.
TOKEN_BYTES = 32
PRIVATE_STATE = "calendar_private_only"  # "off" when the athlete turned the check off; on otherwise
FETCHED_STATE = "calendar_fetched"  # when a calendar last fetched the feed, how many events and which dates (JSON)
PAST_DAYS = 14
REFRESH = "PT1H"
TRUSTED_PROXIES_ENV = "TRI_PLANNER_TRUSTED_PROXIES"
# Requests per client address in a sliding window: a calendar fetches about hourly; this leaves room for a few
# devices and manual refreshes, and makes guessing pointless on top of the token's 256 bits.
RATE_LIMIT = 30
RATE_WINDOW = timedelta(minutes=10)
# Tailscale and other VPNs hand out addresses in the shared address space (RFC 6598), which `is_private` leaves out.
VPN_NETWORKS = (ipaddress.ip_network("100.64.0.0/10"),)
FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip")


class CalendarError(Exception):
    """The link can't be turned on: no server secret to encrypt it with."""


# The token


def is_on(store: Store) -> bool:
    return store.saved_secret(SECRET) is not None


def turn_on(store: Store, box: SecretBox | None) -> str:
    """A new link (Turn on, Regenerate): the old token, if any, stops working at once. The new token."""
    if box is None:
        raise CalendarError("Set TRI_PLANNER_SECRET_KEY on the server first: the link is stored encrypted with it.")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    store.save_secret(SECRET, box.encrypt(token), token[-4:], None)
    store.set_state(FETCHED_STATE, None)
    return token


def turn_off(store: Store) -> bool:
    """Forget the token: the link stops working. Whether it was on."""
    store.set_state(FETCHED_STATE, None)
    return store.delete_secret(SECRET)


def token(store: Store, box: SecretBox | None) -> str | None:
    """The saved token, to show the link again; None when off or unreadable (the server secret changed)."""
    ciphertext = store.secret_ciphertext(SECRET)
    if ciphertext is None or box is None:
        return None
    try:
        return box.decrypt(ciphertext)
    except SecretError:
        return None


def token_matches(store: Store, box: SecretBox | None, given: str) -> bool:
    saved = token(store, box)
    # compare_digest on bytes: constant time for equal lengths, and no early exit on the first differing character.
    return saved is not None and hmac.compare_digest(given.encode(), saved.encode())


def private_only(store: Store) -> bool:
    return store.state(PRIVATE_STATE) != "off"


def set_private_only(store: Store, on: bool) -> None:
    store.set_state(PRIVATE_STATE, None if on else "off")


def link(request: Request, token_: str) -> str:
    """``webcal://host/cal/<token>.ics`` on the address the athlete reached Settings at."""
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip() or request.headers.get("host", "")
    return f"webcal://{host}{PREFIX}{token_}{SUFFIX}"


# Who is asking


Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def trusted_proxies(value: str | None = None) -> tuple[Network, ...]:
    """``TRI_PLANNER_TRUSTED_PROXIES``: addresses or networks, separated by commas. Unreadable entries are an error at
    start, not a silently open check."""
    value = os.environ.get(TRUSTED_PROXIES_ENV, "") if value is None else value
    out = []
    for item in value.split(","):
        if item.strip():
            try:
                out.append(ipaddress.ip_network(item.strip(), strict=False))
            except ValueError as e:
                raise ValueError(f"{TRUSTED_PROXIES_ENV}: {item.strip()!r} is not an address or network.") from e
    return tuple(out)


def _address(text: str | None) -> Address | None:
    try:
        a = ipaddress.ip_address((text or "").strip().strip("[]"))
    except ValueError:
        return None
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        return a.ipv4_mapped
    return a


def _within(a: Address, networks: Iterable[Network]) -> bool:
    return any(a.version == n.version and a in n for n in networks)


def client_address(peer: str | None, headers, proxies: tuple[Network, ...]) -> Address | None:
    """The address a request came from: the peer, or behind trusted proxies the nearest address in
    ``X-Forwarded-For`` that isn't one of them. None when it can't be known: no peer address, or a forwarded request
    from a peer that isn't a trusted proxy."""
    a = _address(peer)
    if a is None:
        return None
    if not _within(a, proxies):
        forwarded = any(headers.get(h) for h in FORWARD_HEADERS)
        return None if forwarded else a
    chain = [_address(x) for x in ",".join(headers.getlist("x-forwarded-for")).split(",") if x.strip()]
    for hop in reversed(chain):
        if hop is None:
            return None
        if not _within(hop, proxies):
            return hop
    return chain[0] if chain else a


def is_private(a: Address | None) -> bool:
    """A home network, the machine itself, or a VPN: never an address on the internet."""
    if a is None:
        return False
    return a.is_private or a.is_loopback or a.is_link_local or _within(a, VPN_NETWORKS)


class RateLimit:
    """At most ``limit`` requests per address in ``window``."""

    def __init__(self, now: Callable[[], datetime], limit: int = RATE_LIMIT, window: timedelta = RATE_WINDOW) -> None:
        self.now, self.limit, self.window = now, limit, window
        self._seen: dict[str, deque[datetime]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        at = self.now()
        with self._lock:
            for k in [k for k, q in self._seen.items() if q and q[-1] <= at - self.window]:
                del self._seen[k]
            q = self._seen.setdefault(key, deque())
            while q and q[0] <= at - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(at)
            return True


# The events


@dataclass(frozen=True)
class Event:
    uid: str
    start: datetime  # aware
    minutes: int
    title: str
    description: str
    location: str = ""  # the saved place's name and address (`places.saved_place`), if any

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)


def _place(settings: Settings, p: Placement) -> str:
    """ "Outdoors", "Pool", "Indoor trainer at home": where Today says it happens."""
    label = place(settings, p)[0]
    label = f"{label} at home" if label in ("Indoor trainer", "Treadmill") else label
    return places.named(settings, p, label)


def _summary(settings: Settings, session: Session, minutes: int, day: date) -> str:
    sport = Sport.BIKE if session.sport is Sport.BRICK else session.sport
    workout = for_session(session, minutes, settings.swim_css_s_per_100m, settings.pool)
    return describe(workout, sport, settings, race_pace(settings, day)).summary


def _at(day: date, start: time, zone: tzinfo) -> datetime:
    return datetime.combine(day, start, tzinfo=zone).astimezone(UTC)


def placement_events(settings: Settings, monday: date, p: Placement, zone: tzinfo) -> list[Event]:
    """A planned session's events: one, or one per part of a session on the commute."""
    day = monday + timedelta(days=p.day)
    s = p.session
    uid = f"{monday.isoformat()}-{s.id}"
    saved = places.saved_place(settings, p)
    location = saved.text if saved else ""
    if not p.legs:
        lines = [f"{p.minutes} min · {_place(settings, p)}", _summary(settings, s, p.minutes, day)]
        return [Event(f"{uid}@tri-planner", _at(day, p.start, zone), p.minutes, s.name, _text(lines), location)]
    out = []
    word = "Easy ride" if s.sport is Sport.BIKE else "Easy run"
    for v in commute_view.parts(p):
        if v.leg is not None:
            # A leg is easy throughout, as on the watch (`send_workouts.commute_workouts`).
            session = replace(s, name=word, variant=0)
            where, part = f"Outdoors, {v.leg.label.lower()}", v.leg.direction.value
        else:
            session, where, part = s, _place(settings, p), "window"
        lines = [
            f"{v.label} · {commute_view.whole_line(p)}",
            f"{v.minutes} min · {where}",
            _summary(settings, session, v.minutes, day),
        ]
        title = f"{s.name} · {v.where}"
        at = "" if v.leg is not None else location  # a commute leg is on the way, not at a place
        out.append(Event(f"{uid}-{part}@tri-planner", _at(day, v.start, zone), v.minutes, title, _text(lines), at))
    return out


def _text(lines: list[str]) -> str:
    return "\n".join(line for line in lines if line)


def events(store: Store, today: date) -> list[Event]:
    """Every planned session from two weeks before ``today`` to the end of the season, in time order."""
    settings = store.settings()
    targets = store.session_settings()
    home = settings.zone()
    first = today - timedelta(days=PAST_DAYS)
    out: list[Event] = []
    for week in all_weeks(store):
        if week.start + timedelta(days=7) <= first:
            continue
        schedule = store.schedule(week.start) if is_past(week, today) else week_schedule(store, week, today)
        if schedule is None:
            continue
        edits = store.edits(week.start)
        for p in schedule.placements:
            if week.start + timedelta(days=p.day) < first:
                continue
            # Each session's summary at its own plan's goal (`plans.SessionSettings`).
            mine = targets.of(p.session, schedule.plan, week_settings(settings, edits))
            out.extend(placement_events(mine, week.start, p, edits.zone_on(p.day, home)))
    return sorted(out, key=lambda e: (e.start, e.uid))


# iCalendar (RFC 5545)


def _escape(text: str) -> str:
    """TEXT values (3.3.11): backslash, semicolon, comma and newline escaped."""
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\n", "\\n")


def _fold(line: str) -> list[str]:
    """Content lines of at most 75 octets (3.1), continued with a leading space, never splitting a UTF-8 character."""
    out, current, size = [], "", 0
    for ch in line:
        n = len(ch.encode())
        if size + n > 75:
            out.append(current)
            current, size = " ", 1
        current += ch
        size += n
    out.append(current)
    return out


def _utc(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def ics(found: list[Event], now: datetime, name: str = "Training") -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Tri Planner//Training calendar//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(name)}",
        f"REFRESH-INTERVAL;VALUE=DURATION:{REFRESH}",
        f"X-PUBLISHED-TTL:{REFRESH}",
    ]
    for e in found:
        lines += [
            "BEGIN:VEVENT",
            f"UID:{e.uid}",
            f"DTSTAMP:{_utc(now)}",
            f"DTSTART:{_utc(e.start)}",
            f"DTEND:{_utc(e.end)}",
            f"SUMMARY:{_escape(e.title)}",
            f"DESCRIPTION:{_escape(e.description)}",
            *([f"LOCATION:{_escape(e.location)}"] if e.location else []),
            "TRANSP:OPAQUE",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "".join(f"{part}\r\n" for line in lines for part in _fold(line))


# When a calendar last fetched it (Settings)


@dataclass(frozen=True)
class Fetched:
    at: datetime
    count: int
    first: date | None
    last: date | None


def save_fetched(store: Store, at: datetime, found: list[Event], zone: tzinfo) -> None:
    days = [e.start.astimezone(zone).date() for e in found]
    store.set_state(
        FETCHED_STATE,
        json.dumps(
            {
                "at": at.isoformat(),
                "count": len(found),
                "first": min(days).isoformat() if days else None,
                "last": max(days).isoformat() if days else None,
            }
        ),
    )


def fetched(store: Store) -> Fetched | None:
    raw = store.state(FETCHED_STATE)
    if not raw:
        return None
    try:
        d = json.loads(raw)
        return Fetched(
            datetime.fromisoformat(d["at"]),
            int(d["count"]),
            date.fromisoformat(d["first"]) if d.get("first") else None,
            date.fromisoformat(d["last"]) if d.get("last") else None,
        )
    except (ValueError, KeyError, TypeError):
        return None


# Settings, Calendar


@dataclass(frozen=True)
class SettingsView:
    on: bool
    link: str | None  # None while off, or when the server secret can't read the token
    private_only: bool
    # "Last fetched by a calendar today 6:58 · 112 sessions, Feb 8 – Jun 13"
    last_fetch: str | None


def _span(first: date, last: date) -> str:
    if (first.year, first.month) == (last.year, last.month):
        return f"{first:%b} {first.day}–{last.day}"
    return f"{first:%b} {first.day} – {last:%b} {last.day}"


def fetched_text(f: Fetched | None, now: datetime, zone: tzinfo) -> str | None:
    if f is None:
        return None
    text = f"Last fetched by a calendar {when(f.at, now, zone)} · {f.count} session{'s' if f.count != 1 else ''}"
    return f"{text}, {_span(f.first, f.last)}" if f.first and f.last else text


def settings_view(store: Store, box: SecretBox | None, request: Request, now: datetime) -> SettingsView:
    on = is_on(store)
    saved = token(store, box) if on else None
    return SettingsView(
        on=on,
        link=link(request, saved) if saved else None,
        private_only=private_only(store),
        last_fetch=fetched_text(fetched(store), now, store.settings().zone()) if on else None,
    )


# The endpoint


def _not_found() -> Response:
    # The same bare answer for every refusal: nothing about the app, the token or why.
    return PlainTextResponse("Not Found", status_code=404)


def install(
    app: FastAPI,
    store: Store,
    today: Callable[[], date],
    now: Callable[[], datetime],
    secret_box: Callable[[], SecretBox | None],
    proxies: tuple[Network, ...] | None = None,
) -> None:
    """Open ``/cal/`` to its own token and add the feed."""
    app.state.auth.open_prefixes.append(PREFIX)
    proxies = trusted_proxies() if proxies is None else proxies
    limit = RateLimit(now)
    app.state.calendar_rate_limit = limit

    def box() -> SecretBox | None:
        try:
            return secret_box()
        except SecretError:
            return None

    @app.api_route(PREFIX + "{name}", methods=["GET", "HEAD"], include_in_schema=False)
    def feed(request: Request, name: str) -> Response:
        client = client_address(request.client.host if request.client else None, request.headers, proxies)
        if private_only(store) and not is_private(client):
            return _not_found()
        if not limit.allow(str(client) if client else "?"):
            return PlainTextResponse("Too Many Requests", status_code=429, headers={"Retry-After": "600"})
        given = name.removesuffix(SUFFIX) if name.endswith(SUFFIX) else ""
        if not given or not token_matches(store, box(), given):
            return _not_found()
        found = events(store, today())
        at = now()
        save_fetched(store, at, found, store.settings().zone())
        return Response(
            ics(found, at),
            media_type="text/calendar; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'inline; filename="training.ics"',
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )
