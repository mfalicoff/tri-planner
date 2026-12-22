"""Synthetic calendar files for the tests: made-up events only, never a real calendar."""

from datetime import date, datetime

NEW_YORK = """BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:DAYLIGHT
DTSTART:20070311T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
END:DAYLIGHT
BEGIN:STANDARD
DTSTART:20071104T020000
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
END:STANDARD
END:VTIMEZONE"""


def stamp(name: str, t: date | datetime, tz: str | None) -> str:
    if not isinstance(t, datetime):
        return f"{name};VALUE=DATE:{t:%Y%m%d}"
    if tz == "UTC":
        return f"{name}:{t:%Y%m%dT%H%M%S}Z"
    return f"{name};TZID={tz}:{t:%Y%m%dT%H%M%S}" if tz else f"{name}:{t:%Y%m%dT%H%M%S}"


def event(uid: str, start, end, title: str = "Meeting", *lines: str, tz: str | None = "UTC", original=None) -> str:
    """One VEVENT; ``original`` makes it the changed occurrence of a series that was to start then."""
    out = ["BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20270101T000000Z", stamp("DTSTART", start, tz)]
    out += [stamp("DTEND", end, tz), f"SUMMARY:{title}"]
    if original is not None:
        out.append(stamp("RECURRENCE-ID", original, tz))
    return "\n".join([*out, *lines, "END:VEVENT"])


def ics(*events: str, prodid: str = "-//Made up//Calendar//EN") -> bytes:
    text = "\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{prodid}", NEW_YORK, *events, "END:VCALENDAR", ""])
    return text.replace("\n", "\r\n").encode()
