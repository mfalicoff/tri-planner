"""Reading a calendar file (`ics.py`): synthetic files only."""

import time
from datetime import date, datetime

import pytest
from icsfile import event, ics

from tri_planner.sources.ics import CalendarFileError, parse, read

FIRST, LAST = date(2027, 4, 26), date(2027, 6, 27)
D = datetime


def found(*events, **kw):
    return parse(ics(*events, **kw), FIRST, LAST).events


def test_a_repeating_event_with_a_moved_a_cancelled_and_a_left_out_occurrence():
    ny = "America/New_York"
    got = found(
        event("h", D(2027, 4, 27, 19, 30), D(2027, 4, 27, 21), "Hockey", "RRULE:FREQ=WEEKLY;COUNT=5",
              "EXDATE;TZID=America/New_York:20270504T193000", tz=ny),
        event("h", D(2027, 5, 12, 20), D(2027, 5, 12, 21), "Hockey, moved", tz=ny, original=D(2027, 5, 11, 19, 30)),
        event("h", D(2027, 5, 18, 19, 30), D(2027, 5, 18, 21), "Hockey", "STATUS:CANCELLED", tz=ny,
              original=D(2027, 5, 18, 19, 30)),
    )  # fmt: skip
    assert [(e.start, e.title) for e in got] == [
        ("2027-04-27T23:30:00+00:00", "Hockey"),
        ("2027-05-13T00:00:00+00:00", "Hockey, moved"),
        ("2027-05-25T23:30:00+00:00", "Hockey"),
    ]
    # Each keeps its original start as its identity, moved or not.
    assert [e.occurrence for e in got] == [
        "2027-04-27T23:30:00+00:00",
        "2027-05-11T23:30:00+00:00",
        "2027-05-25T23:30:00+00:00",
    ]
    assert all(e.repeats and e.uid == "h" for e in got)


def test_a_series_keeps_its_wall_clock_through_the_clocks_changing():
    got = parse(
        ics(
            event("s", D(2027, 3, 8, 7), D(2027, 3, 8, 8), "Early", "RRULE:FREQ=WEEKLY;COUNT=2", tz="America/New_York")
        ),
        date(2027, 3, 1),
        date(2027, 3, 31),
    ).events
    assert [e.start for e in got] == ["2027-03-08T12:00:00+00:00", "2027-03-15T11:00:00+00:00"]


def test_all_day_free_floating_and_windows_zone_names():
    got = {
        e.uid: e
        for e in found(
            event("day", date(2027, 5, 3), date(2027, 5, 5), "Conference"),
            event("free", D(2027, 5, 3, 9), D(2027, 5, 3, 10), "Maybe", "TRANSP:TRANSPARENT"),
            event("ms", D(2027, 5, 3, 9), D(2027, 5, 3, 10), "Maybe", "X-MICROSOFT-CDO-BUSYSTATUS:FREE"),
            event("float", D(2027, 5, 3, 9), D(2027, 5, 3, 10), tz=None),
            event("win", D(2027, 5, 3, 9), D(2027, 5, 3, 10), tz="Eastern Standard Time"),
        )
    }
    assert got["day"].all_day and (got["day"].start, got["day"].end) == ("2027-05-03", "2027-05-05")
    assert got["free"].free and got["ms"].free and not got["float"].free
    assert got["float"].start == "2027-05-03T09:00:00"
    assert got["win"].start == "2027-05-03T13:00:00+00:00"
    assert got["day"].occurrence == ""


def test_only_the_times_the_title_and_the_identity_come_out():
    e = event("x", D(2027, 5, 3, 9), D(2027, 5, 3, 10), "Doctor", "DESCRIPTION:private words", "LOCATION:a place")
    assert "private" not in repr(parse(ics(e), FIRST, LAST)) and "a place" not in repr(parse(ics(e), FIRST, LAST))


def test_the_apps_own_feed_is_left_out():
    own = event("2027-04-26-run-1@tri-planner", D(2027, 4, 27, 6), D(2027, 4, 27, 7), "Easy run")
    other = event("x", D(2027, 4, 27, 9), D(2027, 4, 27, 10))
    got = parse(ics(own, other), FIRST, LAST)
    assert [e.uid for e in got.events] == ["x"] and got.own == 1
    assert parse(ics(other, prodid="-//Tri Planner//Training calendar//EN"), FIRST, LAST).events == []


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"<html>Sign in</html>",
        ics(event("x", D(2027, 5, 3, 9), D(2027, 5, 3, 10)))[:-40],
        b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nEND:VCALENDAR\r\n",
        b"\xff\xfe\x00BEGIN:VCALENDAR",
    ],
)
def test_a_broken_file_is_refused_rather_than_read_as_empty(data):
    with pytest.raises(CalendarFileError):
        parse(data, FIRST, LAST)


def test_one_bad_event_does_not_lose_the_others():
    bad = event("bad", D(2027, 5, 3, 9), D(2027, 5, 3, 10)).replace("DTSTART:20270503T090000Z", "DTSTART:someday")
    often = event("often", D(2027, 5, 3, 9), D(2027, 5, 3, 10), "Spam", "RRULE:FREQ=SECONDLY")
    got = parse(ics(bad, often, event("ok", D(2027, 5, 3, 9), D(2027, 5, 3, 10))), FIRST, LAST)
    assert [e.uid for e in got.events] == ["ok"] and got.unread == 2


def test_a_file_that_would_never_end_is_stopped():
    never = event("n", D(1, 1, 1), D(1, 1, 1, 1), "x", "RRULE:FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30").replace(
        "DTSTART:10101", "DTSTART:00010101"
    )
    began = time.perf_counter()
    try:
        assert read(ics(never), FIRST, LAST, seconds=2).events == []
    except CalendarFileError:
        pass
    assert time.perf_counter() - began < 10


def test_reading_happens_in_a_process_without_the_apps_secrets(monkeypatch):
    monkeypatch.setenv("TRI_PLANNER_SECRET_KEY", "made-up")
    seen = {}
    import subprocess

    real = subprocess.run

    def run(*args, **kw):
        seen.update(kw)
        return real(*args, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    assert len(read(ics(event("x", D(2027, 5, 3, 9), D(2027, 5, 3, 10))), FIRST, LAST).events) == 1
    assert seen["env"] == {}
