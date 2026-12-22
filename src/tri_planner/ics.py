"""Reading a calendar file (iCalendar, RFC 5545): the events and every occurrence of the repeating ones between two
moments, as plain values.

The file comes from outside, so it is read in a process of its own (`read`), with a limit on its time, memory and
processor use: a broken or hostile file fails that process, never the app. The recurrence rules (RRULE, RDATE, EXDATE,
RECURRENCE-ID) and the time zones are the `recurring-ical-events` and `icalendar` libraries' work. Only what the plan
needs comes out: the times, the title, whether the event marks the athlete free, and which event it is; never its
description, place or guests.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta

# The largest file read, the most events in it and the most occurrences kept: far above a busy person's calendar of
# many years, and a bound on what one file can cost.
MAX_BYTES = 10 * 1024 * 1024
MAX_EVENTS = 30_000
MAX_OCCURRENCES = 5_000
SECONDS = 30
MEMORY = 1024 * 1024 * 1024
TITLE = 200
# Rules that repeat within a day: no calendar app makes them, and one line of them is millions of occurrences.
TOO_OFTEN = {"SECONDLY", "MINUTELY", "HOURLY"}
# The app's own calendar feed (`calendar_feed.py`): its events are the plan itself, so they never count as busy.
OWN_PRODID = "tri planner//training calendar"
OWN_UID = re.compile(r"^\d{4}-\d{2}-\d{2}-.+@tri-planner$")
_BEGINS = re.compile(r"^BEGIN:VEVENT\s*$", re.MULTILINE | re.IGNORECASE)
# Google gives the rest of a series changed from one date on the same UID with that date in it.
_SPLIT = re.compile(r"_R\d{8}(T\d{6}Z?)?(?=@|$)")


class CalendarFileError(Exception):
    """The file isn't a calendar the app can read. Its message is for the athlete, without anything from the file."""


@dataclass(frozen=True)
class Occurrence:
    """One event, or one occurrence of a repeating one. ``occurrence`` is its original start (RECURRENCE-ID: UTC with
    a time zone, else as written; empty for an event that doesn't repeat), which stays the same when it is moved.
    ``start`` and ``end`` are ISO: UTC, a wall-clock time without a zone (the same clock wherever the athlete is), or
    for an all-day event dates, the end not included."""

    uid: str
    occurrence: str
    start: str
    end: str
    title: str
    all_day: bool = False
    free: bool = False
    repeats: bool = False


@dataclass(frozen=True)
class CalendarFile:
    events: list[Occurrence]
    # Events of the app's own feed left out, and events that couldn't be read.
    own: int = 0
    unread: int = 0


def _iso(t: date | datetime) -> str:
    if isinstance(t, datetime):
        t = t.astimezone(UTC) if t.tzinfo is not None else t
        return t.replace(microsecond=0).isoformat()
    return t.isoformat()


def _title(event) -> str:
    text = "".join(c if c.isprintable() else " " for c in str(event.get("SUMMARY") or ""))
    return " ".join(text.split())[:TITLE]


def _uid(event) -> str:
    return _SPLIT.sub("", str(event.get("UID") or ""))[:500]


def _often(event) -> bool:
    rules = event.get("RRULE")
    for rule in rules if isinstance(rules, list) else [rules] if rules is not None else []:
        if {str(f).upper() for f in rule.get("FREQ", [])} & TOO_OFTEN:
            return True
        if any(rule.get(part) for part in ("BYHOUR", "BYMINUTE", "BYSECOND")):
            return True
    return False


def _usable(event) -> bool:
    """Whether an event's times and rule can be read, and it doesn't repeat within a day."""
    try:
        times = [event.get(p) for p in ("DTSTART", "DTEND", "RECURRENCE-ID")]
        return all(t is None or t.dt is not None for t in times) and times[0] is not None and not _often(event)
    except (ValueError, AttributeError, KeyError, TypeError):
        return False


def _free(event) -> bool:
    busy = str(event.get("X-MICROSOFT-CDO-BUSYSTATUS") or "").upper()
    return str(event.get("TRANSP") or "").upper() == "TRANSPARENT" or busy == "FREE"


def parse(data: bytes, first: date, last: date) -> CalendarFile:
    """The events from ``first`` to ``last`` (both included). Raises `CalendarFileError` when it isn't a whole
    calendar file."""
    import icalendar
    import recurring_ical_events

    if len(data) > MAX_BYTES:
        raise CalendarFileError("The calendar is too large to read.")
    text = data.decode("utf-8-sig", errors="replace").strip()
    if not text[:15].upper().startswith("BEGIN:VCALENDAR"):
        raise CalendarFileError("The link doesn't give a calendar file.")
    # Half a file would read as events taken out of the calendar.
    if not text[-15:].upper().endswith("END:VCALENDAR"):
        raise CalendarFileError("The calendar file is cut short.")
    written = len(_BEGINS.findall(text))
    if written > MAX_EVENTS:
        raise CalendarFileError("The calendar has too many events to read.")
    try:
        calendars = icalendar.Calendar.from_ical(text, multiple=True)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise CalendarFileError("The calendar file is broken.") from None
    if sum(1 for c in calendars for e in c.subcomponents if e.name == "VEVENT") < written:
        raise CalendarFileError("The calendar file is broken.")
    start = datetime.combine(first, time(), tzinfo=UTC) - timedelta(days=1)
    end = datetime.combine(last, time(), tzinfo=UTC) + timedelta(days=2)
    found: dict[tuple[str, str], Occurrence] = {}
    own = unread = 0
    for calendar in calendars:
        mine = OWN_PRODID in str(calendar.get("PRODID") or "").lower()
        events = [c for c in calendar.subcomponents if c.name == "VEVENT"]
        keep, repeating = [], set()
        for e in events:
            if mine or OWN_UID.match(str(e.get("UID") or "")):
                own += 1
            elif not _usable(e):
                unread += 1
            else:
                keep.append(e)
                if any(e.get(p) is not None for p in ("RRULE", "RDATE", "RECURRENCE-ID")):
                    repeating.add(str(e.get("UID") or ""))
        calendar.subcomponents = [c for c in calendar.subcomponents if c.name != "VEVENT"] + keep
        query = recurring_ical_events.of(calendar, keep_recurrence_attributes=True, skip_bad_series=True)
        for e in query.between(start, end):
            if str(e.get("STATUS") or "").upper() == "CANCELLED":
                continue
            try:
                begins, ends = e.start, e.end
                repeats = str(e.get("UID") or "") in repeating
                original = e["RECURRENCE-ID"].dt if repeats and e.get("RECURRENCE-ID") is not None else begins
                got = Occurrence(
                    _uid(e),
                    _iso(original) if repeats else "",
                    _iso(begins),
                    _iso(ends),
                    _title(e),
                    not isinstance(begins, datetime),
                    _free(e),
                    repeats,
                )
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                unread += 1
                continue
            if got.end <= got.start:
                continue  # a reminder: it takes no time
            found[(got.uid, got.occurrence)] = got
            if len(found) > MAX_OCCURRENCES:
                raise CalendarFileError("The calendar has too many events to read.")
    return CalendarFile(sorted(found.values(), key=lambda o: (o.start, o.uid, o.occurrence)), own, unread)


def read(data: bytes, first: date, last: date, seconds: float = SECONDS) -> CalendarFile:
    """`parse` in a process of its own, stopped after ``seconds``. It starts without the app's environment, so it
    holds none of its secrets."""
    if len(data) > MAX_BYTES:
        raise CalendarFileError("The calendar is too large to read.")
    command = [sys.executable, "-I", "-m", "tri_planner.ics", first.isoformat(), last.isoformat(), str(int(seconds))]
    try:
        done = subprocess.run(command, input=data, capture_output=True, timeout=seconds, env={}, check=False)
    except subprocess.TimeoutExpired:
        raise CalendarFileError("The calendar took too long to read.") from None
    try:
        out = json.loads(done.stdout)
    except ValueError:
        # Out of memory or time, or a crash: what it printed may hold the calendar's text, so it isn't passed on.
        raise CalendarFileError("The calendar file couldn't be read.") from None
    if "error" in out:
        raise CalendarFileError(out["error"])
    return CalendarFile([Occurrence(**o) for o in out["events"]], out["own"], out["unread"])


def _limit(seconds: int) -> None:
    try:
        import resource
    except ImportError:  # Windows: the time limit in `read` still holds
        return
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))


def main() -> None:
    first, last, seconds = date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2]), int(sys.argv[3])
    _limit(seconds)
    try:
        out = asdict(parse(sys.stdin.buffer.read(MAX_BYTES + 1), first, last))
    except CalendarFileError as e:
        out = {"error": str(e)}
    except Exception:  # anything else a file can do to a parser: worded, without its text
        out = {"error": "The calendar file is broken."}
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
