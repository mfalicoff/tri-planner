"""The athlete's own calendars (work, hockey, outings), added by link under Settings → Connections: what each event
means for the plan, and a week's events as the plan sees them.

A calendar has a meaning, and rules by event name for the exceptions: busy (nothing planned then), an other activity
(as in Settings: its intensity, whether it loads the legs, what it counts as) or ignored. A week's events become the
solver's existing fixed events (`planner.fixed_events`), blocked time or an other activity, so every rule applies to
them as it does to those entered by hand. A hidden event (`Hide`) has no effect at all until it is shown again.
Reading the link is `calendar_fetch.py` and `ics.py`; keeping the week's plan in step is `calendar_sync.py`. Pure.

`week_items` makes the week's events; an activity in the calendar takes the place of the same one entered by hand
(`instead`). On days off ill or injured, activities are off by the same rule as the others, busy time isn't
(`planner.held_calendar`); on the return's easy days they are named on the card, with Hide in place of Skip.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from ..core.settings import DAY_NAMES, ActivityIntensity, ActivitySport, OtherActivity
from ..core.wording import format_clock
from .calendar_event import Occurrence

DAY = 24 * 60
# An other activity's longest (`settings.OtherActivity.minutes`): a longer event is time taken, not one effort.
LONGEST_ACTIVITY = 600
# A hide of every occurrence of a repeating event.
SERIES = "*"
MOST_CALENDARS = 10
MOST_RULES = 20


class Meaning(BaseModel):
    """What an event is for the plan. ``same`` is the id of the activity in Settings it is, whose intensity, legs and
    sport count; without one (or once that activity is deleted) its own do."""

    what: Literal["busy", "activity", "ignored"] = "busy"
    same: str = ""
    intensity: ActivityIntensity = ActivityIntensity.MODERATE
    legs: bool = False
    sport: ActivitySport | None = None


class NameRule(Meaning):
    """An exception: the meaning of the events whose name has ``contains`` in it."""

    contains: str = Field(min_length=1, max_length=80)

    @field_validator("contains")
    @classmethod
    def _trim(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("a rule needs a word from the event's name")
        return value


class CalendarSource(BaseModel):
    """One of the athlete's calendars. Its link is a secret, kept encrypted apart from this (`calendar_sync`)."""

    id: str = Field(default_factory=lambda: secrets.token_hex(4))
    name: str = Field(min_length=1, max_length=60)
    meaning: Meaning = Field(default_factory=Meaning)
    rules: list[NameRule] = Field(default_factory=list, max_length=MOST_RULES)
    # All-day events and events marked free say something about the day, not that it is taken: left out unless asked.
    all_day: bool = False
    free: bool = False

    def meaning_of(self, event: Occurrence) -> Meaning:
        if (event.all_day and not self.all_day) or (event.free and not self.free):
            return Meaning(what="ignored")
        name = event.title.casefold()
        return next((r for r in self.rules if r.contains.casefold() in name), self.meaning)


@dataclass(frozen=True)
class SourceStatus:
    """How a calendar's last read went. ``error`` is in words, None when it worked."""

    read_at: datetime | None = None
    error: str | None = None
    failing_since: datetime | None = None
    # Events left out as the app's own feed, and ones that couldn't be read.
    own: int = 0
    unread: int = 0


@dataclass(frozen=True)
class Hide:
    """An event the athlete hid: one event, one occurrence of a repeating one, or its whole series (`SERIES`), known
    by its identity in the calendar, so it stays hidden when its title or time changes. ``start`` is when it was
    then."""

    calendar: str
    uid: str
    occurrence: str
    title: str
    start: str
    hidden_at: datetime

    @property
    def series(self) -> bool:
        return self.occurrence == SERIES

    def hides(self, calendar: str, e: Occurrence) -> bool:
        return (calendar, e.uid) == (self.calendar, self.uid) and self.occurrence in (SERIES, e.occurrence)


class Item(BaseModel):
    """An event on one day of a week, as the plan sees it: blocked time, or an other activity."""

    key: str
    calendar: str
    source: str
    title: str
    weekday: int = Field(ge=0, le=6)
    start: time
    minutes: int
    activity: bool = False
    intensity: ActivityIntensity | None = None
    legs: bool = False
    sport: ActivitySport | None = None
    # The activity in Settings it is.
    same: str = ""
    repeats: bool = False
    # The same for every occurrence of a repeating event.
    series: str = ""
    # Hidden: with its whole series, and the day it was on when it was hidden if it has moved to another since.
    series_hidden: bool = False
    moved_from: str = ""

    @property
    def hard(self) -> bool:
        return self.intensity is ActivityIntensity.HARD

    @property
    def at(self) -> int:
        return self.start.hour * 60 + self.start.minute

    @property
    def end(self) -> int:
        return self.at + self.minutes

    @property
    def times(self) -> str:
        if self.minutes >= DAY:
            return "all day"
        end = self.end % DAY
        return f"{format_clock(self.start)}–{format_clock(time(end // 60, end % 60))}"

    @property
    def when(self) -> str:
        """ "Wed 19:30–21:00"."""
        return f"{DAY_NAMES[self.weekday]} {self.times}"


class Note(BaseModel):
    """A row under "Changes the app made": what changed in the athlete's calendars, and what the re-plan moved."""

    text: str
    detail: str = ""
    # The calendars it is about: it goes with them.
    calendars: list[str] = Field(default_factory=list)


def event_key(calendar: str, uid: str, occurrence: str) -> str:
    """What the pages and a solved week call an event: opaque, and the same after its title or time changes."""
    return hashlib.sha256("\0".join((calendar, uid, occurrence)).encode()).hexdigest()[:16]


def _read(iso: str) -> datetime:
    """A stored time: aware, wall clock, or a date's midnight."""
    return datetime.fromisoformat(iso)


def wall(iso: str, zone: tzinfo) -> datetime:
    """A stored time on the clock of ``zone``, without its zone."""
    t = _read(iso)
    return t.astimezone(zone).replace(tzinfo=None) if t.tzinfo is not None else t


def moment(iso: str, zone: tzinfo) -> datetime:
    """A stored time as a moment: one without a zone is on the clock of ``zone``."""
    t = _read(iso)
    return (t if t.tzinfo is not None else t.replace(tzinfo=zone)).astimezone(UTC)


def spans(
    e: Occurrence, monday: date, zone_on: Callable[[int], tzinfo], *, whole: bool = False
) -> list[tuple[int, int, int]]:
    """The parts of a week an event takes: weekday, first minute and minutes, each day on its own clock (a trip's on
    days away). ``whole`` keeps one that runs past midnight together, on the day it starts."""
    out = []
    for d in range(7):
        zone = zone_on(d)
        starts, ends = wall(e.start, zone), wall(e.end, zone)
        real = moment(e.end, zone) - moment(e.start, zone)
        if ends <= starts:  # the night the clocks go back
            ends = starts + real
        midnight = datetime.combine(monday + timedelta(days=d), time())
        if whole:
            if starts.date() == midnight.date():
                return [(d, starts.hour * 60 + starts.minute, max(1, round(real.total_seconds() / 60)))]
            continue
        a, b = max(starts, midnight), min(ends, midnight + timedelta(days=1))
        if a < b:
            first = int((a - midnight).total_seconds() // 60)
            last = int(-(-(b - midnight).total_seconds() // 60))
            out.append((d, first, last - first))
    return out


def _items(
    source: CalendarSource,
    e: Occurrence,
    meaning: Meaning,
    known: dict[str, OtherActivity],
    monday: date,
    zone_on: Callable[[int], tzinfo],
    hide: Hide | None,
) -> list[Item]:
    zone = zone_on(0)
    length = (moment(e.end, zone) - moment(e.start, zone)).total_seconds() / 60
    activity = meaning.what == "activity" and not e.all_day and length <= LONGEST_ACTIVITY
    like = known.get(meaning.same) or meaning
    base = Item(
        key=event_key(source.id, e.uid, e.occurrence),
        calendar=source.id,
        source=source.name,
        title=e.title or "Busy",
        weekday=0,
        start=time(),
        minutes=1,
        activity=activity,
        intensity=like.intensity if activity else None,
        legs=like.legs if activity else False,
        sport=like.sport if activity else None,
        same=meaning.same if activity and meaning.same in known else "",
        repeats=e.repeats,
        series=event_key(source.id, e.uid, SERIES),
        series_hidden=hide is not None and hide.series,
    )
    out = []
    for day, at, minutes in spans(e, monday, zone_on, whole=activity):
        moved = ""
        if hide is not None and not hide.series:
            was, now = wall(hide.start, zone_on(day)), wall(e.start, zone_on(day))
            if was.date() != now.date():
                moved = f"{was:%a} {was:%b} {was.day}"
        out.append(
            base.model_copy(
                update={"weekday": day, "start": time(at // 60, at % 60), "minutes": minutes, "moved_from": moved}
            )
        )
    return out


def week_items(
    sources: Iterable[CalendarSource],
    events: dict[str, list[Occurrence]],
    hides: list[Hide],
    activities: list[OtherActivity],
    monday: date,
    zone_on: Callable[[int], tzinfo],
) -> tuple[list[Item], list[Item]]:
    """A week's events that count, and its hidden ones, in time order. Ignored events are in neither. The same
    activity in two calendars at one time counts once."""
    known = {a.id: a for a in activities}
    shown: list[Item] = []
    hidden: list[Item] = []
    for source in sources:
        for e in events.get(source.id, []):
            meaning = source.meaning_of(e)
            if meaning.what == "ignored":
                continue
            hide = next((h for h in hides if h.hides(source.id, e)), None)
            (hidden if hide else shown).extend(_items(source, e, meaning, known, monday, zone_on, hide))

    def order(i: Item):
        return (i.weekday, i.start, i.title, i.key)

    out: list[Item] = []
    for i in sorted(shown, key=order):
        twin = i.same and any(
            o.same == i.same and o.weekday == i.weekday and o.at < i.end and i.at < o.end and o.calendar != i.calendar
            for o in out
        )
        if not twin:
            out.append(i)
    return out, sorted(hidden, key=order)


def instead(
    activity: str, weekday: int, at: int, minutes: int, items: list[Item], hidden: list[Item], over: int
) -> bool:
    """Whether an other activity entered by hand is left out because it is in a calendar: the calendar's event at the
    same time, or, for an activity a calendar says when it is, any event of it that week. A hidden event still says
    the calendar has it: hiding a game doesn't bring back the one entered by hand. On a day that is over (before
    ``over``) that already had the activity, only that day's own events count, so what is behind the athlete stays as
    it was."""
    for i in [*items, *hidden]:
        if not i.activity:
            continue
        same_day = i.weekday == weekday
        if i.same == activity and (same_day or weekday >= over):
            return True
        if same_day and i.at < at + minutes and at < i.end:
            return True
    return False
