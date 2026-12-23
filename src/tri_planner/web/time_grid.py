"""The Week page by the hour (docs/design/screens/week-time-grid.html and week-phone-time-grid.html): the hours it
shows, the stretches no day uses, and each day's windows, sessions and other things as blocks at their time, as tall
as they are long. Pure: it reads the solved week (or a draft) and says nothing the planner doesn't.

Things at the same time are side by side: windows, sessions, activities, blocked time, commute legs and a draft's
outlines. For dragging it has what each day says and the quarter hours open to a session, from `draft.py`'s targets.
`templates/_time_grid.html` draws it (seven days on a desktop, one at a time in a phone's Calendar), and
`static/week-drag.js` drags on it in 15-minute steps.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from ..core.settings import DAY_FULL, DAY_NAMES, Window
from ..planning.week_types import FixedEvent, FixedKind, Schedule, minute_of
from ..replanning.draft import lower_first
from . import calendar_view

HOUR = 60
STEP = 15  # minutes: what a drag snaps to, and the shortest block drawn
FOLD = 2 * HOUR  # a stretch this long that no day of the week uses is folded to one line
DAY = 24 * HOUR
QUIET = [(6 * HOUR, 20 * HOUR)]  # the hours of a week with nothing in it


def clock_text(minute: int) -> str:
    """ "17:30" (24:00 at the end of a day)."""
    return f"{minute // 60}:{minute % 60:02d}"


def tier(minutes: int) -> str:
    """How much a block has room for, by its length: one line under 30 minutes, two under 45, then the name on a line
    of its own, two lines of it from 60, and badges with words from 75."""
    for least in (75, 60, 45, 30):
        if minutes >= least:
            return f"t{least}"
    return "t15"


@dataclass(frozen=True)
class Band:
    """A stretch of hours: shown, or folded because nothing is on any day in it."""

    start: int
    end: int
    folded: bool = False

    @property
    def hours(self) -> list[int]:
        """The hours the axis names: the end only at the end of the grid (`Grid.hours_of`)."""
        return list(range(self.start, self.end, HOUR))

    @property
    def text(self) -> str:
        return f"{clock_text(self.start)}–{clock_text(self.end)}"


def bands(spans: Iterable[tuple[int, int]]) -> list[Band]:
    """The grid's hours: from the hour the first span starts to the hour the last ends, with each stretch of two whole
    hours or more between spans folded."""
    spans = sorted((max(0, a), min(DAY, max(a, b))) for a, b in spans) or QUIET
    out: list[Band] = []
    start = spans[0][0] // HOUR * HOUR
    end = spans[0][1]
    for a, b in spans[1:]:
        free, busy = -(-end // HOUR) * HOUR, a // HOUR * HOUR
        if busy - free >= FOLD:
            out += [Band(start, free), Band(free, busy, folded=True)]
            start = busy
        end = max(end, b)
    out.append(Band(start, max(-(-end // HOUR) * HOUR, start + HOUR)))
    return out


@dataclass
class Block:
    """Something at a time on a day. ``kind``: a session, a commute leg (``leg``) or ``transit``, an other activity or
    the race (``event``), an activity that wasn't planned (``extra``), blocked time (``busy``), a training ``window``,
    and words in an empty place: ``free``, ``none`` (no window there), ``ghost`` (a draft moved a session off it) and
    ``dropped`` (a move the draft couldn't keep)."""

    kind: str
    at: int
    minutes: int
    item: object = None
    text: str = ""
    sub: str = ""
    # What a commute leg shows (`commute_view.leg_cells`), with its row's icon.
    cell: dict = field(default_factory=dict)
    icon: str = ""
    lane: int = 0
    lanes: int = 1

    @property
    def end(self) -> int:
        return self.at + self.minutes

    @property
    def tier(self) -> str:
        return tier(self.minutes)

    @property
    def times(self) -> str:
        return f"{clock_text(self.at)}–{clock_text(self.end)}"

    @property
    def style(self) -> str:
        """Its place, in minutes, for the stylesheet; and its share of the day's width beside what overlaps it."""
        lanes = f"; --lane: {self.lane}; --lanes: {self.lanes}" if self.lanes > 1 else ""
        return f"--at: {self.at}; --len: {self.minutes}{lanes}"


# What takes up a day's time: two of these at once stand side by side.
SOLID = ("session", "leg", "transit", "event", "extra", "busy", "dropped")


def side_by_side(blocks: list[Block]) -> None:
    """Gives blocks that overlap a lane each, the same number of lanes for all that touch one another."""
    group: list[Block] = []
    ends: list[int] = []  # the end of the last block in each lane

    def close() -> None:
        for b in group:
            b.lanes = len(ends)

    for b in sorted((b for b in blocks if b.kind in SOLID), key=lambda b: (b.at, -b.minutes)):
        if ends and b.at >= max(ends):
            close()
            group, ends = [], []
        lane = next((i for i, end in enumerate(ends) if end <= b.at), len(ends))
        ends[lane : lane + 1] = [b.end]
        b.lane = lane
        group.append(b)
    close()


@dataclass
class Day:
    index: int
    blocks: list[Block]
    # Sunrise and sunset, in minutes after midnight; None without a location.
    light: tuple[int, int] | None = None

    def within(self, band: Band) -> list[Block]:
        """The day's blocks in a band: windows first, under the rest; one that runs past the band is cut there."""
        out = []
        for b in self.blocks:
            at, end = max(b.at, band.start), min(b.end, band.end)
            if at < end:
                out.append(b if (at, end) == (b.at, b.end) else replace(b, at=at, minutes=end - at))
        return out


@dataclass
class Grid:
    bands: list[Band]
    days: list[Day]
    # The minute it is now, on today's column; None on another week.
    now: int | None = None
    # The day whose sunrise and sunset the axis shows.
    sun: tuple[int, int] | None = None

    def hours_of(self, band: Band) -> list[tuple[int, str, str]]:
        """The hours on a band's axis: (minute, "6:00", its class). The first and the last keep inside the grid."""
        shown = [b for b in self.bands if not b.folded]
        out = [(h, clock_text(h), "first" if h == band.start else "") for h in band.hours]
        if band == shown[-1]:
            out.append((band.end, clock_text(band.end), "last"))
        return out

    def suns(self, band: Band, day: int | None = None) -> list[tuple[int, str]]:
        """Sunrise and sunset on a band's axis: those of ``day`` where it shows one day, else the week's."""
        sun = self.sun if day is None else self.days[day].light
        if sun is None:
            return []
        return [(m, w) for m, w in zip(sun, ("Sunrise", "Sunset"), strict=True) if band.start <= m < band.end]


def drawn(at: int, minutes: int) -> int:
    """How long a block is drawn: at least a quarter hour, and no further than midnight."""
    return min(max(minutes, STEP), max(DAY - at, STEP))


def _overlaps(blocks: list[Block], at: int, end: int) -> bool:
    return any(b.at < end and b.end > at for b in blocks)


def _busy(event: FixedEvent, windows: list[Window]) -> Block | None:
    """Blocked time, no further than the day's training windows: a whole blocked day doesn't stretch the grid."""
    at, end = minute_of(event.start), min(DAY, minute_of(event.start) + event.minutes)
    if event.calendar:  # from the athlete's calendar: at its own times (`build` keeps it from stretching the grid)
        return Block("busy", at, drawn(at, event.minutes), event, event.label, calendar_view.times(event))
    if windows:
        at = max(at, min(minute_of(w.start) for w in windows))
        end = min(end, max(minute_of(w.end) for w in windows))
    if end <= at:
        return None
    label = "Busy" if event.label == "Blocked" else event.label
    return Block("busy", at, end - at, event, label, f"{clock_text(at)}–{clock_text(end)}")


def _from_calendar(b: Block) -> bool:
    return b.kind == "busy" and bool(b.item.calendar)


def _no_window(windows: list[list[Window]], day: int, usual: set[str]) -> list[tuple[Window, str]]:
    """The usual windows a day has none of, each at the time it has on the nearest day before that has it (else after):
    [(that window, its name)]."""
    names = {w.name for w in windows[day]}
    out = []
    for name in dict.fromkeys(w.name for ws in windows for w in ws):
        if name in names or name not in usual:
            continue
        order = [*range(day - 1, -1, -1), *range(day + 1, 7)]
        out.append((next(w for d in order for w in windows[d] if w.name == name), name))
    return out


def build(
    windows: list[list[Window]],
    schedule: Schedule,
    *,
    unplanned: Iterable = (),
    legs: list[dict] | None = None,
    leg_minutes: int = 0,
    usual: set[str] | None = None,
    first_open: int = 0,
    changed: set[int] | frozenset[int] = frozenset(),
    away: dict[int, str] | None = None,
    light: list[tuple[int, int] | None] | None = None,
    now: int | None = None,
    was: Schedule | None = None,
    dropped: Iterable[dict] = (),
    also: Iterable[tuple[int, int]] = (),
) -> Grid:
    """The week's grid. ``legs`` are the commute's rows (`commute_view.commute_rows`), ``away`` the days away with what
    is there, ``changed`` the days whose windows are this week's only, ``usual`` the names of the usual windows. In a
    draft, ``was`` is the week it started from (for the places its moves left empty) and ``dropped`` the moves it
    couldn't keep (`draft.view`'s ghosts). ``also`` are spans the hours cover besides, so two grids share them."""
    away = away or {}
    usual = usual if usual is not None else {w.name for ws in windows for w in ws}
    days: list[list[Block]] = [[] for _ in range(7)]
    for p in schedule.placements:
        if p.minutes:
            at = minute_of(p.start)
            days[p.day].append(Block("session", at, drawn(at, p.minutes), p))
    for f in schedule.fixed:
        at = minute_of(f.start)
        if f.kind is not FixedKind.BLOCKED:
            days[f.day].append(Block("event", at, drawn(at, f.minutes), f))
        elif (b := _busy(f, windows[f.day])) is not None:
            days[f.day].append(b)
    for u in unplanned:
        at = minute_of(u.start)
        days[u.day].append(Block("extra", at, drawn(at, u.minutes), u))
    for row in legs or []:
        for d, cell in enumerate(row["cells"]):
            if cell.get("placement") is not None:
                part = cell["part"]
                at = minute_of(part.start)
                block = Block("leg", at, drawn(at, part.minutes), cell["placement"], cell=cell, icon=row["icon"])
            elif cell.get("transit"):
                block = Block("transit", row["at"], drawn(row["at"], leg_minutes), text=cell["transit"], cell=cell)
                block.icon = "rain" if cell.get("weather") else row["icon"]
                block.sub = cell.get("why") or ""
            else:
                continue
            days[d].append(block)
    for g in dropped:
        at = minute_of(g["start"])
        days[g["day"]].append(Block("dropped", at, drawn(at, g["minutes"]), text=g["name"], sub=g["went"]))
    for blocks in days:
        side_by_side(blocks)

    if was is not None:
        _ghosts(days, was, schedule, first_open)
    # Blocked time is inside the windows; the words below are in the hours there are anyway. A calendar's busy time
    # is drawn whole, and the hours it has outside the windows stay folded.
    solid = [(b.at, b.end) for blocks in days for b in blocks if not _from_calendar(b)]
    shown = bands([*((minute_of(w.start), minute_of(w.end)) for ws in windows for w in ws), *solid, *also])
    for d, blocks in enumerate(days):
        spans = [Block("window", minute_of(w.start), minute_of(w.end) - minute_of(w.start), w) for w in windows[d]]
        words: list[Block] = []
        if d in away:
            words += _away_words(windows[d], away[d], shown, blocks)
        for w, name in _no_window(windows, d, usual):
            at, end = minute_of(w.start), minute_of(w.end)
            if _overlaps([*blocks, *spans, *words], at, end):
                continue
            if d in away:
                text = f"Away: no {name.lower()} window"
            elif d in changed:
                text = f"No {name.lower()} window this {DAY_FULL[d]}"
            else:
                text = f"No {name.lower()} window on {DAY_FULL[d]}s"
            words.append(Block("none", at, end - at, text=text))
        if d >= first_open:
            words += [replace(w, kind="free", text="Free") for w in spans if not _overlaps(blocks, w.at, w.end)]
        days[d] = [*spans, *words, *blocks]
    light = light or [None] * 7
    return Grid(shown, [Day(d, blocks, light[d]) for d, blocks in enumerate(days)], now, light[min(first_open, 6)])


def _away_words(windows: list[Window], there: str, shown: list[Band], blocks: list[Block]) -> list[Block]:
    """What is there on a day away, after its first window ("Hotel 6:00–7:00 / Running outdoors, treadmill"), or at
    the top of a day with none."""
    first = min(windows, key=lambda w: minute_of(w.start), default=None)
    if first is None:
        return [Block("none", shown[0].start, shown[0].end - shown[0].start, text="Away: no window", sub=there)]
    at = minute_of(first.end)
    band = next((b for b in shown if b.start <= at < b.end), None)
    if band is None:
        return []
    ahead = [minute_of(w.start) for w in windows if minute_of(w.start) >= at] + [b.at for b in blocks if b.at >= at]
    end = min([band.end, *ahead])
    if end - at < HOUR:
        return []
    names = ", ".join(f"{w.name} {w}" for w in windows)
    return [Block("none", at, end - at, text=names, sub=there, icon="top")]


def _ghosts(days: list[list[Block]], was: Schedule, schedule: Schedule, first_open: int) -> None:
    """Where a session is this week and nothing is in the draft: an outline naming where it went."""
    now = {p.session.id: p for p in schedule.placements}
    for w in was.placements:
        p = now.get(w.session.id)
        at = minute_of(w.start)
        moved = p is None or (p.day, p.start) != (w.day, w.start)
        if w.day < first_open or not w.minutes or not moved or _overlaps(days[w.day], at, at + w.minutes):
            continue
        went = f"now {DAY_NAMES[p.day]} {clock_text(minute_of(p.start))}" if p is not None else "dropped"
        days[w.day].append(Block("ghost", at, drawn(at, w.minutes), text=f"{w.session.name}, {went}"))


# While dragging (`#drag-data`): what each day says under its name


def short_reason(reason: str | None) -> str:
    """Why a day or a window can't take a session, in the few words a day's head has room for: "Has a run",
    "3 sessions already", "No room, 60 min", "Pool closed"; any other reason as it is."""
    text = (reason or "No time free").strip()
    for pattern, short in (
        (r".* already has (\d+ sessions).*", r"\1 already"),
        (r".* already has (an? [\w-]+)$", r"Has \1"),
        (r"Strength is already on .*", "Has strength"),
        (r"No room for (\d+ min).*", r"No room, \1"),
        (r"The (\w+) (?:closes|opens|is closed).*", r"\1 closed"),
        (r".* is already a hard session on .*", "Has a hard session"),
        (r".*, and a day holds one long session", "Has a long session"),
    ):
        if m := re.fullmatch(pattern, text):
            out = m.expand(short)
            return out[:1].upper() + out[1:]
    return text


def verdicts(targets: list, first_open: int) -> list[dict]:
    """Per day, whether a session can go there (`draft.targets`): {"kind": "ok", "swap" or "no", "text": "Can go"}."""
    out = []
    for d in range(7):
        mine = [t for t in targets if t.day == d]
        can = [t for t in mine if t.ok and any(c.ok for c in t.times)]
        if d < first_open:
            out.append({"kind": "no", "text": "Past"})
        elif any(t.swap is None for t in can):
            out.append({"kind": "ok", "text": "Can go"})
        elif can:
            name = re.sub(r" \(.*\)$", "", can[0].swap.placement.session.name)
            out.append({"kind": "swap", "text": f"Swaps {lower_first(name)}"})
        elif mine:
            # A window that is over or closed says less than what keeps the session off the day.
            why = next((t.reason for t in mine if t.reason and t.reason != "Already over"), mine[0].reason)
            out.append({"kind": "no", "text": short_reason(why)})
        else:
            out.append({"kind": "no", "text": "No window"})
    return out


def open_ranges(times: list, start: int, end: int, minutes: int) -> list[tuple[int, int]]:
    """The stretches of a window (``start`` to ``end``) a session of ``minutes`` can be in, from its quarter hours
    (`draft.times`): each from a start that works to the end it reaches. Less than a quarter hour over at the
    window's edge belongs to it."""
    out: list[tuple[int, int]] = []
    for c in times:
        if not c.ok:
            continue
        a = minute_of(c.start)
        b = min(a + minutes, end)
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    if out and out[0][0] - start < STEP:
        out[0] = (start, out[0][1])
    if out and end - out[-1][1] < STEP:
        out[-1] = (out[-1][0], end)
    return out
