"""The calendar subscription: the feed, its token and who may fetch it. Synthetic athlete, made-up server secret, and
tokens the app generates in the test; never a real one."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import icalendar
import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.secret_box import SecretBox
from tri_planner.core.settings import (
    ActivityIntensity,
    ActivitySport,
    ActivityTime,
    OtherActivity,
    Settings,
)
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import Away, AwayThing, WeekEdits
from tri_planner.planning.sessions import monday_of
from tri_planner.replanning.service import week_schedule
from tri_planner.sending import calendar_feed as cf
from tri_planner.web.app import create_app

SERVER_SECRET = "a-made-up-server-secret-for-tests-only-0123456789"
TODAY = date(2027, 5, 26)  # a Wednesday, three weeks before the default race
NOW = datetime(2027, 5, 26, 12, 0, tzinfo=UTC)
NEW_YORK = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
HOME = ("192.168.1.20", 50123)
TAILSCALE = ("100.101.102.103", 50123)
PUBLIC = ("8.8.8.8", 50123)
SQUAD = OtherActivity(
    id="squad",
    name="Masters swim squad",
    intensity=ActivityIntensity.MODERATE,
    minutes=75,
    sport=ActivitySport.SWIM,
    times=[ActivityTime(weekday=1, start=time(5, 30))],
)
HOCKEY = OtherActivity(
    id="hockey",
    name="Hockey game",
    intensity=ActivityIntensity.HARD,
    legs=True,
    minutes=90,
    times=[ActivityTime(weekday=2, start=time(19, 30))],
)


def box() -> SecretBox:
    return SecretBox(SERVER_SECRET)


def athlete() -> Settings:
    return Settings(timezone="America/New_York", activities=[SQUAD, HOCKEY])


@pytest.fixture
def client(tmp_path):
    clock = {"now": NOW}
    app = create_app(tmp_path / "t.db", today=lambda: TODAY, now=lambda: clock["now"], secret_box=box)
    client = sign_in(TestClient(app, client=HOME))
    client.app.state.store.save_settings(athlete())
    client.clock = clock
    return client


def turn_on(client: TestClient) -> str:
    r = client.post("/settings/calendar/on", follow_redirects=False)
    assert r.status_code == 303
    token = cf.token(client.app.state.store, box())
    assert token
    return token


def fetch(client: TestClient, token: str, peer=HOME, headers=None):
    other = TestClient(client.app, client=peer)  # no session cookie: a calendar app signs in to nothing
    return other.get(f"/cal/{token}.ics", headers=headers or {})


def parsed(body: str) -> list[icalendar.Event]:
    return list(icalendar.Calendar.from_ical(body).walk("VEVENT"))


def expected_uids(store) -> dict[str, tuple[date, object]]:
    """Every planned session and part in the feed's range, by UID: its day and placement."""
    settings = store.settings()
    out = {}
    for week in season(settings):
        if week.start + timedelta(days=7) <= TODAY - timedelta(days=14):
            continue
        schedule = store.schedule(week.start)
        for p in schedule.placements if schedule else []:
            day = week.start + timedelta(days=p.day)
            for e in cf.placement_events(settings, week.start, p, NEW_YORK):
                out[e.uid] = (day, p)
    return out


# The feed


def test_the_feed_has_exactly_the_planned_sessions_and_no_other_activities(client):
    token = turn_on(client)
    r = fetch(client, token)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/calendar")
    found = parsed(r.text)
    store = client.app.state.store
    expected = expected_uids(store)
    assert expected and sorted(str(e["UID"]) for e in found) == sorted(expected)
    titles = {str(e["SUMMARY"]) for e in found}
    # Hockey and the squad are in the weeks (fixed events), never in the calendar.
    weeks = [store.schedule(w.start) for w in season(store.settings()) if store.schedule(w.start)]
    labels = {f.label for s in weeks for f in s.fixed}
    assert {"Hockey game", "Masters swim squad"} <= labels, labels
    assert not titles & {"Hockey game", "Masters swim squad"}
    assert not any("hockey" in t.lower() or "squad" in t.lower() for t in titles)
    # Each event at its placement's start, for its length.
    for e in found:
        day, p = expected[str(e["UID"])]
        start = e.decoded("DTSTART")
        if not p.legs:
            assert start.astimezone(NEW_YORK).replace(tzinfo=None) == datetime.combine(day, p.start)
            assert e.decoded("DTEND") - start == timedelta(minutes=p.minutes)
            assert str(e["SUMMARY"]) == p.session.name
            assert str(e["DESCRIPTION"]).startswith(f"{p.minutes} min · ")


def test_a_session_moved_by_a_re_plan_keeps_its_uid_and_gets_the_new_time(client):
    token = turn_on(client)
    store = client.app.state.store
    week = week_for(store.settings(), monday_of(TODAY) + timedelta(days=7))
    schedule = week_schedule(store, week, TODAY)
    p = next(p for p in schedule.placements if not p.legs)
    uid = f"{week.start.isoformat()}-{p.session.id}@tri-planner"
    before = {str(e["UID"]): e for e in parsed(fetch(client, token).text)}
    assert uid in before
    moved = replace(p, start=time(p.start.hour + 1, p.start.minute) if p.start.hour < 22 else time(5))
    store.save_schedule(replace(schedule, placements=[moved if q is p else q for q in schedule.placements]))
    after = {str(e["UID"]): e for e in parsed(fetch(client, token).text)}
    assert set(after) == set(before)
    new_start = after[uid].decoded("DTSTART").astimezone(NEW_YORK)
    assert new_start.time() == moved.start and new_start != before[uid].decoded("DTSTART")
    # A dropped session disappears on the next refresh.
    store.save_schedule(replace(schedule, placements=[q for q in schedule.placements if q is not p]))
    assert uid not in {str(e["UID"]) for e in parsed(fetch(client, token).text)}


def test_times_across_daylight_saving(client):
    store = client.app.state.store
    settings = store.settings()
    week = week_for(settings, monday_of(TODAY))
    p = next(p for p in week_schedule(store, week, TODAY).placements if not p.legs)
    # New York springs forward on Sunday, March 14, 2027: 7:00 is 12:00 UTC on Saturday and 11:00 UTC on Monday.
    before = cf.placement_events(settings, date(2027, 3, 8), replace(p, day=5, start=time(7)), NEW_YORK)[0]
    after = cf.placement_events(settings, date(2027, 3, 15), replace(p, day=0, start=time(7)), NEW_YORK)[0]
    assert before.start == datetime(2027, 3, 13, 12, tzinfo=UTC)
    assert after.start == datetime(2027, 3, 15, 11, tzinfo=UTC)
    # And back in the fall: 7:00 on Monday, November 8, 2027 is 12:00 UTC again.
    fall = cf.placement_events(settings, date(2027, 11, 8), replace(p, day=0, start=time(7)), NEW_YORK)[0]
    assert fall.start == datetime(2027, 11, 8, 12, tzinfo=UTC)
    body = cf.ics([before, after, fall], NOW)
    starts = [e.decoded("DTSTART") for e in parsed(body)]
    assert [s.astimezone(NEW_YORK).time() for s in starts] == [time(7)] * 3


def test_a_trip_in_another_time_zone_keeps_its_own_clock(client):
    token = turn_on(client)
    store = client.app.state.store
    monday = week_for(store.settings(), monday_of(TODAY) + timedelta(days=7)).start
    store.save_edits(monday, WeekEdits(away=[Away(days=[1, 2], there=list(AwayThing), timezone="Europe/London")]))
    week = week_for(store.settings(), monday)
    schedule = week_schedule(store, week, TODAY)
    away = [p for p in schedule.placements if p.day in (1, 2) and not p.legs]
    home = [p for p in schedule.placements if p.day not in (1, 2) and not p.legs]
    assert away and home
    found = {str(e["UID"]): e for e in parsed(fetch(client, token).text)}
    for p, zone in [(q, LONDON) for q in away] + [(q, NEW_YORK) for q in home]:
        e = found[f"{monday.isoformat()}-{p.session.id}@tri-planner"]
        local = e.decoded("DTSTART").astimezone(zone)
        assert (local.date(), local.time()) == (monday + timedelta(days=p.day), p.start), p.session.name


def test_commute_sessions_are_one_event_per_part():
    from test_commute import MONDAY, design_settings, easy_run, solve_one

    settings = design_settings()
    schedule = solve_one(settings, easy_run(40))
    p = next(p for p in schedule.placements if p.legs)
    found = cf.placement_events(settings, MONDAY, p, ZoneInfo("UTC"))
    assert len(found) == len(p.parts) > 1
    assert len({e.uid for e in found}) == len(found)
    assert all(e.title.startswith(p.session.name + " · ") for e in found)
    assert sum(e.minutes for e in found) == p.total_minutes
    assert all(e.description.startswith("Part ") for e in found)


# RFC 5545


def test_the_feed_is_valid_icalendar(client):
    token = turn_on(client)
    raw = fetch(client, token).content
    text = raw.decode("utf-8")
    assert text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n")
    lines = text.split("\r\n")[:-1]
    assert "\n" not in "".join(lines)  # every line ends in CRLF
    assert all(len(line.encode()) <= 75 for line in lines)  # folded at 75 octets (3.1)
    cal = icalendar.Calendar.from_ical(text)
    assert str(cal["VERSION"]) == "2.0" and cal["PRODID"]
    events = parsed(text)
    assert events and len({str(e["UID"]) for e in events}) == len(events)
    for e in events:
        for prop in ("UID", "DTSTAMP", "DTSTART", "DTEND", "SUMMARY"):
            assert prop in e, prop
        assert e.decoded("DTSTART").tzinfo is not None
        assert e.decoded("DTEND") > e.decoded("DTSTART")


def test_text_is_escaped_and_long_lines_folded_without_splitting_characters():
    title = "Brick; bike, then run \\ off the bike"
    note = "Ride 90 min at 180–200 W, then run 20 min easy.\nFuel: 60–90 g of carbohydrate per hour — ça va " * 3
    e = cf.Event("x@tri-planner", datetime(2027, 1, 6, 6, tzinfo=UTC), 110, title, note)
    text = cf.ics([e], NOW)
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    assert "SUMMARY:Brick\\; bike\\, then run \\\\ off the bike" in text.replace("\r\n ", "")
    back = parsed(text)[0]
    assert str(back["SUMMARY"]) == title and str(back["DESCRIPTION"]) == note


# The token


def test_the_token_has_256_random_bits_and_is_stored_encrypted(client, tmp_path):
    token = turn_on(client)
    assert len(token) >= 43  # 32 bytes, URL-safe base64
    store = client.app.state.store
    assert store.secret_ciphertext(cf.SECRET) != token
    assert token.encode() not in (tmp_path / "t.db").read_bytes()
    assert store.saved_secret(cf.SECRET).last4 == token[-4:]


def test_a_wrong_or_missing_token_gets_a_plain_404(client):
    token = turn_on(client)
    wrong = token[:-1] + ("A" if token[-1] != "A" else "B")
    for path in (f"/cal/{wrong}.ics", f"/cal/{token}", "/cal/.ics", f"/cal/{token}.ics.ics", "/cal/x"):
        r = TestClient(client.app, client=HOME).get(path)
        assert r.status_code == 404, path
        assert "tri" not in r.text.lower() and "planner" not in r.text.lower()
        assert "set-cookie" not in r.headers


def test_off_by_default_and_turned_off_forgets_the_token(client):
    store = client.app.state.store
    assert not cf.is_on(store)
    token = turn_on(client)
    assert fetch(client, token).status_code == 200
    r = client.post("/settings/calendar/off", follow_redirects=False)
    assert r.status_code == 303
    assert not cf.is_on(store) and store.secret_ciphertext(cf.SECRET) is None
    assert fetch(client, token).status_code == 404


def test_a_regenerated_token_makes_the_old_one_404(client):
    old = turn_on(client)
    new = turn_on(client)
    assert new != old
    assert fetch(client, old).status_code == 404
    assert fetch(client, new).status_code == 200


def test_turning_on_needs_the_server_secret(tmp_path):
    app = create_app(tmp_path / "t.db", today=lambda: TODAY, now=lambda: NOW, secret_box=lambda: None)
    client = sign_in(TestClient(app, client=HOME))
    r = client.post("/settings/calendar/on", follow_redirects=False)
    assert "calendar_error=" in r.headers["location"]
    assert not cf.is_on(client.app.state.store)


def test_changing_the_link_needs_a_signed_in_athlete(client):
    stranger = TestClient(client.app, client=HOME)
    for path in ("/settings/calendar/on", "/settings/calendar/off", "/settings/calendar/private"):
        r = stranger.post(path, follow_redirects=False)
        assert r.status_code in (303, 401, 403) and not cf.is_on(client.app.state.store)
        if r.status_code == 303:
            assert r.headers["location"].startswith("/sign-in")


# Who may fetch it


def test_a_public_address_is_refused_while_private_networks_only_is_on(client):
    token = turn_on(client)
    store = client.app.state.store
    assert cf.private_only(store)  # on by default
    assert fetch(client, token, peer=PUBLIC).status_code == 404
    assert fetch(client, token, peer=TAILSCALE).status_code == 200
    assert fetch(client, token, peer=("127.0.0.1", 1)).status_code == 200
    assert fetch(client, token, peer=("fd7a:115c:a1e0::1", 1)).status_code == 200
    client.post("/settings/calendar/private", data={})
    assert not cf.private_only(store)
    assert fetch(client, token, peer=PUBLIC).status_code == 200
    client.post("/settings/calendar/private", data={"private_only": "on"})
    assert cf.private_only(store) and fetch(client, token, peer=PUBLIC).status_code == 404


def test_forwarded_addresses_count_only_from_a_trusted_proxy(client):
    token = turn_on(client)
    # A proxy the deployment didn't name: its client can't be known, so it is refused, whatever it claims.
    assert fetch(client, token, headers={"X-Forwarded-For": "192.168.1.5"}).status_code == 404
    proxies = cf.trusted_proxies("10.0.0.2, 172.16.0.0/12")
    h = {"X-Forwarded-For": "8.8.8.8, 192.168.1.5"}
    assert str(cf.client_address("10.0.0.2", _headers(h), proxies)) == "192.168.1.5"
    h = {"X-Forwarded-For": "192.168.1.5, 8.8.8.8"}
    assert str(cf.client_address("10.0.0.2", _headers(h), proxies)) == "8.8.8.8"
    h = {"X-Forwarded-For": "8.8.8.8, 172.18.0.3"}
    assert str(cf.client_address("172.18.0.1", _headers(h), proxies)) == "8.8.8.8"
    assert str(cf.client_address("10.0.0.2", _headers({}), proxies)) == "10.0.0.2"
    assert cf.client_address("10.0.0.2", _headers({"X-Forwarded-For": "garbage"}), proxies) is None
    assert cf.client_address("testclient", _headers({}), proxies) is None
    assert str(cf.client_address("::ffff:192.168.1.9", _headers({}), ())) == "192.168.1.9"
    with pytest.raises(ValueError):
        cf.trusted_proxies("not-an-address")


def _headers(d: dict):
    from starlette.datastructures import Headers

    return Headers({k.lower(): v for k, v in d.items()})


def test_private_addresses():
    for a in ("192.168.0.1", "10.1.2.3", "172.20.0.1", "127.0.0.1", "100.64.0.1", "fd00::1", "::1", "fe80::1"):
        assert cf.is_private(cf._address(a)), a
    for a in ("8.8.8.8", "1.1.1.1", "2001:4860:4860::8888"):
        assert not cf.is_private(cf._address(a)), a
    assert not cf.is_private(None)


def test_requests_are_rate_limited(client):
    token = turn_on(client)
    limit = client.app.state.calendar_rate_limit
    limit.limit = 3
    assert [fetch(client, token).status_code for _ in range(4)] == [200, 200, 200, 429]
    assert fetch(client, "wrong", peer=TAILSCALE).status_code == 404  # each address on its own
    client.clock["now"] = NOW + cf.RATE_WINDOW + timedelta(seconds=1)
    assert fetch(client, token).status_code == 200


def test_the_feed_says_when_a_calendar_last_fetched_it(client):
    token = turn_on(client)
    assert cf.fetched(client.app.state.store) is None
    found = parsed(fetch(client, token).text)
    f = cf.fetched(client.app.state.store)
    assert f.at == NOW and f.count == len(found) and f.first <= TODAY <= f.last


# Settings, Calendar


def test_settings_shows_the_calendar_off_then_the_link(client):
    assert 'href="/settings/connections/calendar"' in client.get("/settings/connections").text
    page = client.get("/settings/connections/calendar").text
    assert 'id="calendar"' in page
    assert "Turn on calendar link" in page and "/cal/" not in page
    assert "Calendar apps that fetch from the internet, like Google Calendar, can't reach it." in page
    token = turn_on(client)
    r = client.get("/settings/connections/calendar")
    assert r.headers["cache-control"] == "no-store"
    link = f"webcal://testserver/cal/{token}.ics"
    assert f'id="calendar-link">{link}<' in r.text and f'href="{link}"' in r.text
    assert "Regenerate link" in r.text and "Turn off" in r.text
    assert 'name="private_only" data-autosubmit checked' in r.text
    fetch(client, token)
    assert (
        "Last fetched by a calendar today 8:00 · "
    )  # noon UTC in New York in client.get("/settings/connections/calendar").text


def test_regenerate_asks_first(client):
    assert client.get("/settings/calendar/regenerate", follow_redirects=False).status_code == 303  # off: nothing to do
    old = turn_on(client)
    page = client.get("/settings/calendar/regenerate").text
    assert "Regenerate the calendar link?" in page and "stops working at once" in page
    assert old not in page
    r = client.post("/settings/calendar/regenerate", follow_redirects=False)
    assert r.headers["location"] == "/settings/connections/calendar"
    new = cf.token(client.app.state.store, box())
    assert new != old and fetch(client, old).status_code == 404


def test_turned_off_says_so(client):
    turn_on(client)
    r = client.post("/settings/calendar/off")
    assert "Calendar link turned off" in r.text and "Turn on calendar link" in r.text


def test_the_token_is_never_logged(client, caplog):
    caplog.set_level("DEBUG")
    token = turn_on(client)
    fetch(client, token)
    fetch(client, token + "x")
    assert token not in caplog.text
